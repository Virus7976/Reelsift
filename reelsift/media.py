"""One-pass media analysis (needs the `ai` extra). Read-only for your files; writes to the catalog and thumbs/.

For every photo and video in your sources, once:
  - metadata: length, size, frame rate, codecs, bitrate, rotation, capture date, camera, GPS, all raw tags
  - a handful of frames (about one per 10 s, 4 to 24 per video) kept as small JPEGs
  - per frame: perceptual hash, brightness, sharpness, and a CLIP scene embedding
  - faces: box, confidence, crop, and a face embedding (to find the same person again)
Keyed by SHA-256: a file that is moved or copied is never analysed twice.
Models: CLIP ViT-B/32 and InsightFace buffalo_l in ONNX form (the ones Immich uses), downloaded on first use.
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import catalog as C
from .config import cfg
from .util import catalog_db, log, models_dir, norm, now, thumbs_dir, tls, workdir

VER = 1
THUMB_PX = 384; DET_PX = 640; FACE_MIN_PX = 28; FACE_MIN_SCORE = 0.6

MODEL_FILES = {
    "ViT-B-32__openai": ["visual/model.onnx", "textual/model.onnx", "textual/tokenizer.json"],
    "buffalo_l": ["detection/model.onnx", "recognition/model.onnx"],
}


def _quiet(av):
    """No messages from FFmpeg. Not set_level(PANIC): PyAV then still passes every error to Python, and a decoder thread
    reporting one while its video is being closed waits for Python's lock, which the closing holds: the whole program
    freezes (#102)."""
    if int(av.__version__.split(".")[0]) >= 13:
        av.logging.set_level(None)
    else:                               # before 13 there is no "none": FFmpeg's own handler, which doesn't need Python
        av.logging.restore_default_callback()


def _imports():
    global cv2, av, Image, ImageOps, ExifTags, ort
    import av  # noqa: F811
    import cv2  # noqa: F811
    import onnxruntime as ort  # noqa: F811
    from PIL import ExifTags, Image, ImageOps  # noqa: F811
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    _quiet(av)


try:
    _imports()
except ImportError:  # the core install (no `ai` extra): only the catalog works
    cv2 = av = ort = None


def need_ai():
    if ort is None:
        raise SystemExit("This step needs the AI extra:  pip install \"reelsift[ai]\"")


def schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS media(
      key TEXT PRIMARY KEY, path TEXT, kind TEXT, ver INTEGER, error TEXT, analysed TEXT,
      duration REAL, width INTEGER, height INTEGER, fps REAL, vcodec TEXT, vbitrate INTEGER, bitrate INTEGER,
      acodec TEXT, has_audio INTEGER, rotation INTEGER, created TEXT, make TEXT, model TEXT,
      gps_lat REAL, gps_lon REAL, tags TEXT, n_frames INTEGER, n_faces INTEGER,
      luma REAL, sharp REAL, black_frac REAL);
    CREATE TABLE IF NOT EXISTS frames(
      key TEXT, idx INTEGER, t REAL, thumb TEXT, dhash INTEGER, luma REAL, sharp REAL, clip BLOB, PRIMARY KEY(key, idx));
    CREATE TABLE IF NOT EXISTS faces(
      id INTEGER PRIMARY KEY, key TEXT, idx INTEGER, x REAL, y REAL, w REAL, h REAL, score REAL,
      crop TEXT, emb BLOB, person INTEGER);
    CREATE INDEX IF NOT EXISTS ix_faces_key ON faces(key);
    CREATE INDEX IF NOT EXISTS ix_faces_person ON faces(person);
    CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY, name TEXT, n_faces INTEGER, n_files INTEGER, cover TEXT, centroid BLOB);
    CREATE TABLE IF NOT EXISTS similar(a TEXT, b TEXT, kind TEXT, score REAL, PRIMARY KEY(a,b));
    """)


# ------------------------------------------------------------------ models
def fetch_models(quiet=False) -> None:
    """Download the ONNX models once (about 750 MB in all) into <workdir>/models."""
    base = cfg()["ai"]["model_url"].rstrip("/")
    for repo, files in MODEL_FILES.items():
        if repo == "buffalo_l" and not cfg()["ai"]["faces"]:
            continue
        for rel in files:
            dst = os.path.join(models_dir(), repo, *rel.split("/"))
            if os.path.exists(dst) and os.path.getsize(dst) > 0:
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            url = f"{base}/{repo}/resolve/main/{rel}"
            if not quiet:
                log(f"downloading {repo}/{rel} ...")
            tmp = dst + ".part"
            with urllib.request.urlopen(url, timeout=60, context=tls()) as r, open(tmp, "wb") as f:
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
            os.replace(tmp, dst)


def providers() -> list[str]:
    have = ort.get_available_providers(); want = cfg()["ai"]["device"]
    order = {"cuda": ["CUDAExecutionProvider"], "directml": ["DmlExecutionProvider"], "coreml": ["CoreMLExecutionProvider"],
             "cpu": [], "auto": ["CUDAExecutionProvider", "DmlExecutionProvider", "CoreMLExecutionProvider"]}[want]
    return [p for p in order if p in have] + ["CPUExecutionProvider"]


def session(*rel):
    fetch_models(quiet=True)
    return ort.InferenceSession(os.path.join(models_dir(), *rel), providers=providers())


class Clip:
    MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32)
    STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32)

    def __init__(self):
        need_ai(); self.v = session("ViT-B-32__openai", "visual", "model.onnx"); self.t = None

    def image(self, rgb):
        h, w = rgb.shape[:2]; s = 224 / min(h, w)
        im = cv2.resize(rgb, (max(224, round(w * s)), max(224, round(h * s))), interpolation=cv2.INTER_CUBIC)
        h, w = im.shape[:2]; y, x = (h - 224) // 2, (w - 224) // 2
        im = (im[y:y + 224, x:x + 224].astype(np.float32) / 255 - self.MEAN) / self.STD
        e = self.v.run(None, {self.v.get_inputs()[0].name: im.transpose(2, 0, 1)[None]})[0][0]
        return (e / np.linalg.norm(e)).astype(np.float16)

    def text(self, s):
        if self.t is None:
            self.t = session("ViT-B-32__openai", "textual", "model.onnx")
            self.tok = ClipTokenizer(os.path.join(models_dir(), "ViT-B-32__openai", "textual", "tokenizer.json"))
        ids = self.tok.encode(s)[:77]
        arr = np.zeros((1, 77), np.int32); arr[0, :len(ids)] = ids
        e = self.t.run(None, {self.t.get_inputs()[0].name: arr})[0][0]
        return (e / np.linalg.norm(e)).astype(np.float32)


class ClipTokenizer:
    """CLIP's byte-level BPE, read from the model's tokenizer.json (no extra package needed)."""
    PAT = re.compile(r"<\|startoftext\|>|<\|endoftext\|>|'s|'t|'re|'ve|'m|'ll|'d|[^\W\d_]+|\d|[^\s\w]+|_", re.IGNORECASE)

    def __init__(self, path):
        with open(path, encoding="utf-8") as f:
            m = json.load(f)["model"]
        self.vocab = m["vocab"]
        merges = [tuple(x.split(" ")) if isinstance(x, str) else tuple(x) for x in m["merges"]]
        self.rank = {p: i for i, p in enumerate(merges)}
        bs = list(range(ord("!"), ord("~") + 1)) + list(range(ord("¡"), ord("¬") + 1)) + list(range(ord("®"), ord("ÿ") + 1))
        cs = bs[:]; n = 0
        for b in range(256):
            if b not in bs:
                bs.append(b); cs.append(256 + n); n += 1
        self.byte = {b: chr(c) for b, c in zip(bs, cs)}
        self.sot, self.eot = self.vocab["<|startoftext|>"], self.vocab["<|endoftext|>"]

    def bpe(self, word):
        parts = list(word[:-1]) + [word[-1] + "</w>"]
        while len(parts) > 1:
            pairs = [(self.rank.get((a, b), 1 << 30), i) for i, (a, b) in enumerate(zip(parts, parts[1:]))]
            r, i = min(pairs)
            if r == 1 << 30:
                break
            parts = parts[:i] + [parts[i] + parts[i + 1]] + parts[i + 2:]
        return parts

    def encode(self, text):
        text = re.sub(r"\s+", " ", text).strip().lower(); ids = [self.sot]
        for tok in self.PAT.findall(text):
            word = "".join(self.byte[b] for b in tok.encode("utf-8"))
            ids += [self.vocab[p] for p in self.bpe(word) if p in self.vocab]
        return ids[:76] + [self.eot]


ARC_DST = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]], np.float32)


class Faces:
    """SCRFD face detector + ArcFace recogniser (InsightFace buffalo_l)."""

    def __init__(self):
        need_ai()
        self.det = session("buffalo_l", "detection", "model.onnx"); self.rec = session("buffalo_l", "recognition", "model.onnx")
        self.inp = self.det.get_inputs()[0].name; self.outs = [o.name for o in self.det.get_outputs()]; self.centers = {}

    def detect(self, rgb, thresh=0.5, size=DET_PX):
        h, w = rgb.shape[:2]; s = size / max(h, w)
        nh, nw = int(round(h * s)), int(round(w * s))
        canvas = np.zeros((size, size, 3), np.uint8); canvas[:nh, :nw] = cv2.resize(rgb, (nw, nh))
        out = self.det.run(self.outs, {self.inp: ((canvas.astype(np.float32) - 127.5) / 128.0).transpose(2, 0, 1)[None]})
        boxes, scores, kpss = [], [], []
        for i, stride in enumerate((8, 16, 32)):
            sc = out[i][:, 0]; bb = out[i + 3] * stride; kp = out[i + 6] * stride; n = size // stride
            if (stride, size) not in self.centers:
                yy, xx = np.mgrid[:n, :n]
                self.centers[(stride, size)] = np.repeat(np.stack([xx, yy], -1).reshape(-1, 2).astype(np.float32) * stride, 2, axis=0)
            c = self.centers[(stride, size)]; keep = sc >= thresh
            if not keep.any():
                continue
            c, sc, bb, kp = c[keep], sc[keep], bb[keep], kp[keep]
            boxes.append(np.stack([c[:, 0] - bb[:, 0], c[:, 1] - bb[:, 1], c[:, 0] + bb[:, 2], c[:, 1] + bb[:, 3]], -1))
            kpss.append(np.stack([c[:, 0:1] + kp[:, 0::2], c[:, 1:2] + kp[:, 1::2]], -1)); scores.append(sc)
        if not boxes:
            return []
        boxes = np.concatenate(boxes) / s; scores = np.concatenate(scores); kpss = np.concatenate(kpss) / s
        idx = np.array(cv2.dnn.NMSBoxes([[float(b[0]), float(b[1]), float(b[2] - b[0]), float(b[3] - b[1])] for b in boxes],
                                        scores.tolist(), thresh, 0.4)).reshape(-1)
        return [(boxes[i], float(scores[i]), kpss[i]) for i in idx]

    def embed(self, rgb, kps):
        M, _ = cv2.estimateAffinePartial2D(kps.astype(np.float32), ARC_DST, method=cv2.LMEDS)
        face = cv2.warpAffine(rgb, M, (112, 112), borderValue=0)
        e = self.rec.run(None, {self.rec.get_inputs()[0].name: ((face.astype(np.float32) - 127.5) / 127.5).transpose(2, 0, 1)[None]})[0][0]
        return (e / np.linalg.norm(e)).astype(np.float16), face


# ------------------------------------------------------------------ helpers
def dhash(gray) -> int:
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    v = 0
    for b in (small[:, 1:] > small[:, :-1]).flatten():
        v = (v << 1) | int(b)
    return v - (1 << 64) if v >= (1 << 63) else v


def frame_stats(rgb):
    g = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    sm = cv2.resize(g, (480, int(480 * g.shape[0] / g.shape[1]) or 1))
    return g, float(g.mean()), float(cv2.Laplacian(sm, cv2.CV_64F).var())


def thumb_path(key, idx, sub="f"):
    d = os.path.join(thumbs_dir(), key[:2]); os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{key[:16]}_{sub}{idx}.jpg")


def rel(p):
    return os.path.relpath(p, workdir()).replace("\\", "/")


def save_jpg(rgb, path, px):
    h, w = rgb.shape[:2]; s = px / max(h, w)
    im = cv2.resize(rgb, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA) if s < 1 else rgb
    cv2.imwrite(path, cv2.cvtColor(im, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 78])


def iso6709(s):
    m = re.match(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", s or "")
    return (float(m.group(1)), float(m.group(2))) if m else (None, None)


def video_meta(path, options=None, timeout=None):
    """Open a video (a file, or a web address with FFmpeg `options` such as headers) and read its details."""
    c = av.open(path, options=options or {}, timeout=timeout) if options or timeout else av.open(path)
    try:
        tags = dict(c.metadata); vs = next(iter(c.streams.video), None); as_ = next(iter(c.streams.audio), None)
        m = {"duration": (c.duration / 1e6) if c.duration else None, "bitrate": c.bit_rate}
        if vs is not None:
            cc = vs.codec_context
            m.update(width=cc.width, height=cc.height, vcodec=cc.name, vbitrate=cc.bit_rate or vs.bit_rate,
                     fps=float(vs.average_rate) if vs.average_rate else None)
            st = dict(vs.metadata); tags.update({"v:" + k: v for k, v in st.items()})
            rot = st.get("rotate")
            try:
                for sd in getattr(vs, "side_data", []) or []:
                    if "DISPLAYMATRIX" in str(getattr(sd, "type", "")).upper():
                        rot = getattr(sd, "rotation", rot)
            except Exception:
                pass
            m["rotation"] = int(float(rot)) if rot not in (None, "") else 0
            if m["duration"] is None and vs.duration and vs.time_base:
                m["duration"] = float(vs.duration * vs.time_base)
        m["has_audio"] = 1 if as_ is not None else 0
        if as_ is not None:
            m["acodec"] = as_.codec_context.name
        m["created"] = tags.get("creation_time") or tags.get("com.apple.quicktime.creationdate") or tags.get("date")
        m["gps_lat"], m["gps_lon"] = iso6709(tags.get("location") or tags.get("com.apple.quicktime.location.ISO6709") or tags.get("location-eng"))
        make = tags.get("com.android.manufacturer") or tags.get("com.apple.quicktime.make") or tags.get("make")
        model = tags.get("com.android.model") or tags.get("com.apple.quicktime.model") or tags.get("model")
        blob = " ".join(str(v) for v in tags.values()).lower()
        if not make:
            if "gopro" in blob: make = "GoPro"
            elif "dji" in blob: make = "DJI"
            elif any(x in blob for x in ("clipchamp", "capcut", "davinci", "premiere", "handbrake")) or "lavf" in str(tags.get("encoder", "")).lower():
                make = "edited/exported"
        m.update(make=make, model=model, tags=json.dumps(tags, default=str)[:20000])
        return c, vs, m
    except Exception:
        c.close(); raise


def video_frames(c, vs, duration, n, on_frame=None):
    out = []
    if vs is None:
        return out
    vs.thread_type = "AUTO"; tb = vs.time_base
    for i in range(n):
        t = duration * (i + 0.5) / n
        try:
            c.seek(int(t / tb) + (vs.start_time or 0), stream=vs, backward=True, any_frame=False)
            for fr in c.decode(vs):
                rgb = fr.to_ndarray(format="rgb24")
                if max(rgb.shape[:2]) > 1280:
                    s = 1280 / max(rgb.shape[:2]); rgb = cv2.resize(rgb, (int(rgb.shape[1] * s), int(rgb.shape[0] * s)), interpolation=cv2.INTER_AREA)
                out.append((float(fr.pts * tb) if fr.pts is not None else t, rgb))
                if on_frame:
                    on_frame()
                break
        except Exception:
            continue
    return out


FP_SIDE = 512


def fingerprint(path) -> dict:
    """A photo's fingerprint for finding copies and bursts: 64-bit difference hash of the EXIF-rotated photo
    (shrunk to FP_SIDE, then 9x8 LANCZOS, grey), sharpness (variance of the Laplacian with the photo at FP_SIDE:
    smaller photos are enlarged first, so a thumbnail doesn't look sharper than its original), size in pixels and
    the EXIF capture time (local time as if UTC, with subseconds) or None."""
    import datetime as dt
    from PIL import Image, ImageOps   # Pillow only (with HEIC if pillow-heif is there): no models needed
    with Image.open(path) as im:
        w, h = im.size
        taken = None
        try:
            ex = im.getexif()
            sub = ex.get_ifd(0x8769) if ex else {}
            s = sub.get(36867) or sub.get(36868) or ex.get(306)
            if s:
                t = dt.datetime.strptime(str(s).strip()[:19], "%Y:%m:%d %H:%M:%S")
                frac = str(sub.get(37521) or "").strip()
                taken = t.replace(tzinfo=dt.timezone.utc).timestamp() + (float("0." + frac) if frac.isdigit() else 0.0)
        except Exception:
            pass
        try:
            im.draft("RGB", (FP_SIDE, FP_SIDE))
        except Exception:
            pass
        small = ImageOps.exif_transpose(im).convert("RGB")
        small.thumbnail((FP_SIDE, FP_SIDE), Image.LANCZOS)
    g = small.convert("L")
    a = np.asarray(g.resize((9, 8), Image.LANCZOS), dtype=np.int16)
    v = 0
    for bit in (a[:, 1:] > a[:, :-1]).flatten():
        v = (v << 1) | int(bit)
    if max(g.size) < FP_SIDE:
        f = FP_SIDE / max(g.size)
        g = g.resize((round(g.size[0] * f), round(g.size[1] * f)), Image.BICUBIC)
    sharp = laplacian_var(np.asarray(g, dtype=np.float64))
    return {"dhash": v - (1 << 64) if v >= (1 << 63) else v, "sharp": sharp, "w": w, "h": h, "taken": taken}


def laplacian_var(g) -> float:
    """Variance of the 3x3 Laplacian, edges mirrored without repeating the edge pixel: the same number as
    OpenCV's Laplacian(g, CV_64F).var(), without needing OpenCV."""
    p = np.pad(g, 1, mode="reflect")
    lap = p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:] - 4 * p[1:-1, 1:-1]
    return float(lap.var())


def n_samples(duration):
    return int(min(24, max(4, round((duration or 0) / 10))))


def photo_load(path):
    im = Image.open(path); exif = {}; gps = {}
    try:
        ex = im.getexif()
        for k, v in ex.items(): exif[ExifTags.TAGS.get(k, str(k))] = v
        try:
            for k, v in ex.get_ifd(0x8769).items(): exif[ExifTags.TAGS.get(k, str(k))] = v
        except Exception: pass
        try:
            for k, v in ex.get_ifd(0x8825).items(): gps[ExifTags.GPSTAGS.get(k, str(k))] = v
        except Exception: pass
    except Exception:
        pass
    w, h = im.size
    rgb = np.asarray(ImageOps.exif_transpose(im).convert("RGB"))
    if max(rgb.shape[:2]) > 1600:
        s = 1600 / max(rgb.shape[:2]); rgb = cv2.resize(rgb, (int(rgb.shape[1] * s), int(rgb.shape[0] * s)), interpolation=cv2.INTER_AREA)

    def dms(v, ref):
        try:
            d = float(v[0]) + float(v[1]) / 60 + float(v[2]) / 3600
            return -d if ref in ("S", "W") else d
        except Exception:
            return None
    created = exif.get("DateTimeOriginal") or exif.get("DateTimeDigitized") or exif.get("DateTime")
    tags = {k: (v.decode(errors="ignore") if isinstance(v, bytes) else str(v)) for k, v in exif.items()
            if k not in ("MakerNote", "UserComment", "PrintImageMatching") and len(str(v)) < 300}
    return rgb, dict(width=w, height=h, created=str(created) if created else None,
                     make=str(exif.get("Make") or "").strip("\x00 ") or None, model=str(exif.get("Model") or "").strip("\x00 ") or None,
                     gps_lat=dms(gps.get("GPSLatitude"), gps.get("GPSLatitudeRef")) if gps else None,
                     gps_lon=dms(gps.get("GPSLongitude"), gps.get("GPSLongitudeRef")) if gps else None, tags=json.dumps(tags)[:20000])


VIDEO_EXT = {e for e, k in C.KIND.items() if k == "video"}
PHOTO_EXT = {e for e, k in C.KIND.items() if k == "photo"}


def todo(con, limit=None):
    rows = con.execute("""SELECT f.sha256, min(f.path), f.ext, max(f.size), min(f.root) FROM files f
        LEFT JOIN media m ON m.key = f.sha256
        WHERE f.side='src' AND f.present=1 AND f.sha256 IS NOT NULL AND f.sha256<>'ERR' AND m.key IS NULL
        GROUP BY f.sha256""").fetchall()
    out = []
    for sha, p, ext, size, root in rows:
        if C.excluded(p, root) or C.is_junk(norm(p)):
            continue
        if ext in VIDEO_EXT and size >= 100_000: out.append((sha, p, "video"))
        elif ext in PHOTO_EXT and size >= 30_000: out.append((sha, p, "photo"))
    out.sort(key=lambda r: r[1].lower())
    return out[:limit] if limit else out


def decode_job(item):
    key, path, kind = item
    try:
        if kind == "video":
            c, vs, meta = video_meta(path)
            try:
                frames = video_frames(c, vs, meta.get("duration") or 0, n_samples(meta.get("duration")))
            finally:
                c.close()
        else:
            rgb, meta = photo_load(path); frames = [(0.0, rgb)]
        return dict(key=key, path=path, kind=kind, meta=meta, frames=frames)
    except Exception as e:
        return dict(key=key, path=path, kind=kind, error=f"{type(e).__name__}: {e}"[:500])


def analyse(limit=None):
    need_ai()
    con = sqlite3.connect(catalog_db(), timeout=600); con.execute("PRAGMA journal_mode=WAL"); schema(con)
    items = todo(con, limit); nv = sum(1 for i in items if i[2] == "video")
    log(f"analysing {len(items):,} files ({nv:,} videos, {len(items) - nv:,} photos)")
    if not items:
        return
    clip = Clip(); faces = Faces() if cfg()["ai"]["faces"] else None
    t0 = time.time(); done = nfaces = errors = 0
    with ThreadPoolExecutor(int(cfg()["ai"]["decode_threads"])) as ex:
        for r in ex.map(decode_job, items):
            done += 1; ts = now()
            if "error" in r:
                errors += 1
                con.execute("INSERT OR REPLACE INTO media(key,path,kind,ver,error,analysed) VALUES(?,?,?,?,?,?)",
                            (r["key"], r["path"], r["kind"], VER, r["error"], ts))
            else:
                key = r["key"]; lumas = []; sharps = []; fr_rows = []; fc_rows = []
                for idx, (t, rgb) in enumerate(r["frames"]):
                    g, luma, sharp = frame_stats(rgb); lumas.append(luma); sharps.append(sharp)
                    tp = thumb_path(key, idx); save_jpg(rgb, tp, THUMB_PX)
                    fr_rows.append((key, idx, t, rel(tp), dhash(g), luma, sharp, clip.image(rgb).tobytes()))
                    for (b, sc, kps) in (faces.detect(rgb) if faces else []):
                        w, h = b[2] - b[0], b[3] - b[1]
                        if sc < FACE_MIN_SCORE or min(w, h) < FACE_MIN_PX:
                            continue
                        femb, crop = faces.embed(rgb, kps)
                        cp = thumb_path(key, f"{idx}_{len(fc_rows)}", "p"); save_jpg(crop, cp, 112)
                        H, W = rgb.shape[:2]
                        fc_rows.append((key, idx, float(b[0] / W), float(b[1] / H), float(w / W), float(h / H), float(sc), rel(cp), femb.tobytes()))
                m = r["meta"]; nfaces += len(fc_rows)
                con.execute("DELETE FROM frames WHERE key=?", (key,)); con.execute("DELETE FROM faces WHERE key=?", (key,))
                con.executemany("INSERT INTO frames VALUES(?,?,?,?,?,?,?,?)", fr_rows)
                con.executemany("INSERT INTO faces(key,idx,x,y,w,h,score,crop,emb) VALUES(?,?,?,?,?,?,?,?,?)", fc_rows)
                con.execute("""INSERT OR REPLACE INTO media(key,path,kind,ver,error,analysed,duration,width,height,fps,vcodec,vbitrate,bitrate,
                    acodec,has_audio,rotation,created,make,model,gps_lat,gps_lon,tags,n_frames,n_faces,luma,sharp,black_frac)
                    VALUES(?,?,?,?,NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (key, r["path"], r["kind"], VER, ts, m.get("duration"), m.get("width"), m.get("height"), m.get("fps"), m.get("vcodec"),
                     m.get("vbitrate"), m.get("bitrate"), m.get("acodec"), m.get("has_audio"), m.get("rotation"), m.get("created"),
                     m.get("make"), m.get("model"), m.get("gps_lat"), m.get("gps_lon"), m.get("tags"), len(fr_rows), len(fc_rows),
                     float(np.mean(lumas)) if lumas else None, float(np.median(sharps)) if sharps else None,
                     float(np.mean([v < 16 for v in lumas])) if lumas else None))
            if done % 25 == 0 or done == len(items):
                con.commit()
            if done % 200 == 0 or done == len(items):
                el = time.time() - t0
                log(f"  analysed {done:,}/{len(items):,} files, {nfaces:,} faces, {errors} unreadable, "
                    f"~{(len(items) - done) / max(done / el, 1e-6) / 60:.0f} min left")
    con.commit()


def analyse_archive():
    """Catch earlier copies of source footage in the archive (re-encoded, renamed): metadata for every archive
    video, then a visual fingerprint of the ones whose length matches a source video. Read-only."""
    need_ai()
    con = sqlite3.connect(catalog_db(), timeout=600); con.execute("PRAGMA journal_mode=WAL"); schema(con)
    vids = [(p, sha) for p, sha, ext in con.execute("SELECT path, sha256, ext FROM files WHERE side='arc' AND present=1 AND size>=100000")
            if ext in VIDEO_EXT]
    have = {k for (k,) in con.execute("SELECT key FROM media")}
    jobs = [(sha if sha and sha != "ERR" else "arc:" + p, p) for p, sha in vids]
    jobs = [j for j in jobs if j[0] not in have]
    log(f"archive: {len(vids):,} videos, {len(jobs):,} need a length check")

    def meta_job(kp):
        k, p = kp
        try:
            c, vs, m = video_meta(p); c.close(); return k, p, m, None
        except Exception as e:
            return k, p, None, f"{type(e).__name__}: {e}"[:300]
    ts = now()
    with ThreadPoolExecutor(8) as ex:
        for i, (k, p, m, err) in enumerate(ex.map(meta_job, jobs), 1):
            if err:
                con.execute("INSERT OR REPLACE INTO media(key,path,kind,ver,error,analysed) VALUES(?,?,?,?,?,?)", (k, p, "video", VER, err, ts))
            else:
                con.execute("""INSERT OR REPLACE INTO media(key,path,kind,ver,analysed,duration,width,height,fps,vcodec,vbitrate,bitrate,acodec,
                               has_audio,rotation,created,make,model,gps_lat,gps_lon,tags,n_frames) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
                            (k, p, "video", VER, ts, m.get("duration"), m.get("width"), m.get("height"), m.get("fps"), m.get("vcodec"),
                             m.get("vbitrate"), m.get("bitrate"), m.get("acodec"), m.get("has_audio"), m.get("rotation"), m.get("created"),
                             m.get("make"), m.get("model"), m.get("gps_lat"), m.get("gps_lon"), m.get("tags")))
            if i % 500 == 0:
                con.commit()
    con.commit()
    src_d = np.array(sorted(d for (d,) in con.execute("""SELECT m.duration FROM media m WHERE m.kind='video' AND m.key NOT LIKE 'arc:%'
                   AND m.duration>2 AND m.n_frames>0 AND NOT EXISTS (SELECT 1 FROM files g WHERE g.side='arc' AND g.sha256=m.key)""")))
    cands = []
    for k, p, d in con.execute("SELECT key, path, duration FROM media WHERE kind='video' AND n_frames=0 AND error IS NULL AND duration>2"):
        if not len(src_d):
            break
        i = np.searchsorted(src_d, d)
        if any(0 <= j < len(src_d) and abs(src_d[j] - d) <= 1.0 for j in (i - 1, i)):
            cands.append((k, p, d))
    log(f"archive: {len(cands):,} videos have a length matching a source video; fingerprinting them")
    clip = Clip()

    def fr_job(kpd):
        k, p, d = kpd
        try:
            c = av.open(p); vs = next(iter(c.streams.video), None)
            try:
                return k, video_frames(c, vs, d, n_samples(d))
            finally:
                c.close()
        except Exception:
            return k, []
    with ThreadPoolExecutor(6) as ex:
        for i, (k, frames) in enumerate(ex.map(fr_job, cands), 1):
            rows = []
            for idx, (t, rgb) in enumerate(frames):
                g, luma, sharp = frame_stats(rgb)
                rows.append((k, idx, t, None, dhash(g), luma, sharp, clip.image(rgb).tobytes()))
            con.execute("DELETE FROM frames WHERE key=?", (k,)); con.executemany("INSERT INTO frames VALUES(?,?,?,?,?,?,?,?)", rows)
            con.execute("UPDATE media SET n_frames=? WHERE key=?", (len(rows), k))
            if i % 100 == 0:
                con.commit()
    con.commit()


# ------------------------------------------------------------------ people
def people(threshold=0.55, merge=0.68, attach=0.6, min_faces=3):
    """Group faces into recurring people. Names you give survive re-runs (matched by the group's average face)."""
    con = sqlite3.connect(catalog_db(), timeout=600); schema(con)
    old = [(n, np.frombuffer(c, np.float32)) for n, c in con.execute("SELECT name, centroid FROM people WHERE name IS NOT NULL AND centroid IS NOT NULL")]
    rows = con.execute("""SELECT f.id, f.key, f.score, f.w*f.h, f.emb, coalesce(m.width,1), coalesce(m.height,1)
                          FROM faces f LEFT JOIN media m ON m.key=f.key""").fetchall()
    if not rows:
        log("people: no faces yet"); return
    ids = np.array([r[0] for r in rows]); keys = [r[1] for r in rows]
    px = np.array([math.sqrt(max(r[3], 1e-9)) * min(max(r[5], r[6]), 1280) for r in rows], np.float32)
    score = np.array([r[2] for r in rows], np.float32); qual = score * np.sqrt(px); good = (score >= 0.75) & (px >= 48)
    E = np.stack([np.frombuffer(r[4], np.float16) for r in rows]).astype(np.float32)
    cent = np.zeros((0, E.shape[1]), np.float32); csum = []; ccount = []; label = np.full(len(rows), -1)
    for j in [j for j in np.argsort(-qual) if good[j]]:
        e = E[j]
        if len(cent):
            s = cent @ e; b = int(np.argmax(s))
            if s[b] >= threshold:
                label[j] = b; csum[b] += e; ccount[b] += 1; cent[b] = csum[b] / np.linalg.norm(csum[b]); continue
        label[j] = len(ccount); csum.append(e.copy()); ccount.append(1); cent = np.vstack([cent, e[None]])
    weak = np.where(~good)[0]
    if len(weak) and len(cent):
        S = E[weak] @ cent.T; b = S.argmax(1); ok = S[np.arange(len(weak)), b] >= attach; label[weak[ok]] = b[ok]
    parent = list(range(len(ccount)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x
    big = [i for i, n in enumerate(ccount) if n >= 2]
    if big:
        S = cent[big] @ cent[big].T
        for a, b in zip(*np.where(np.triu(S, 1) >= merge)):
            parent[find(big[a])] = find(big[b])
    label = np.array([find(v) if v >= 0 else -1 for v in label])
    groups: dict[int, list[int]] = {}
    for j, v in enumerate(label):
        if v >= 0:
            groups.setdefault(int(v), []).append(j)
    gl = sorted([g for g in groups.values() if len(g) >= min_faces], key=len, reverse=True)
    con.execute("UPDATE faces SET person=NULL"); con.execute("DELETE FROM people")
    for pid, g in enumerate(gl, 1):
        c = E[g].mean(0); c /= np.linalg.norm(c)
        name = next((n for n, oc in old if float(oc @ c) >= 0.6), None)
        cover = con.execute("SELECT crop FROM faces WHERE id=?", (int(ids[g[int(np.argmax(qual[g]))]]),)).fetchone()[0]
        con.execute("INSERT INTO people(id,name,n_faces,n_files,cover,centroid) VALUES(?,?,?,?,?,?)",
                    (pid, name, len(g), len({keys[j] for j in g}), cover, c.astype(np.float32).tobytes()))
        con.executemany("UPDATE faces SET person=? WHERE id=?", [(pid, int(ids[j])) for j in g])
    con.commit()
    log(f"people: {len(gl):,} recurring people")


# ------------------------------------------------------------------ near-duplicates
def similar():
    con = sqlite3.connect(catalog_db(), timeout=600); schema(con); con.execute("DELETE FROM similar")
    fr: dict[str, list] = {}
    for k, idx, dh, e in con.execute("SELECT key, idx, dhash, clip FROM frames ORDER BY key, idx"):
        fr.setdefault(k, []).append((dh, np.frombuffer(e, np.float16).astype(np.float32)))
    meta = {k: (kind, d) for k, kind, d in con.execute("SELECT key, kind, duration FROM media WHERE error IS NULL")}
    ham = lambda a, b: bin((a ^ b) & 0xFFFFFFFFFFFFFFFF).count("1")
    out = []
    vids = sorted([(d, k) for k, (kind, d) in meta.items() if kind == "video" and d and d > 2 and k in fr])
    for i, (d, k) in enumerate(vids):
        a = fr[k]
        for d2, k2 in vids[i + 1:]:
            if d2 - d > 1.0:
                break
            b = fr[k2]
            if len(a) != len(b):
                continue
            cs = float(np.mean([x[1] @ y[1] for x, y in zip(a, b)])); hm = float(np.mean([ham(x[0], y[0]) for x, y in zip(a, b)]))
            if cs >= 0.93 and hm <= 16:
                out.append((k, k2, "video", round(cs, 4)))
    ph = [k for k, (kind, d) in meta.items() if kind == "photo" and k in fr]
    if ph:
        P = np.stack([fr[k][0][1] for k in ph]); H = [fr[k][0][0] for k in ph]
        for s in range(0, len(ph), 2000):
            S = P[s:s + 2000] @ P.T
            for a, b in zip(*np.where(S >= 0.965)):
                a += s
                if a < b and ham(H[a], H[b]) <= 8:
                    out.append((ph[a], ph[b], "photo", round(float(S[a - s, b]), 4)))
    con.executemany("INSERT OR IGNORE INTO similar VALUES(?,?,?,?)", out); con.commit()
    log(f"near-duplicates: {sum(o[2] == 'video' for o in out):,} video pairs, {sum(o[2] == 'photo' for o in out):,} photo pairs")


def search(text, top=30):
    """Find photos and moments by describing them, from the stored embeddings."""
    con = sqlite3.connect(catalog_db()); q = Clip().text(text)
    rows = con.execute("SELECT key, t, clip FROM samples").fetchall() if con.execute(
        "SELECT 1 FROM sqlite_master WHERE name='samples'").fetchone() else []
    rows += con.execute("SELECT key, t, clip FROM frames WHERE clip IS NOT NULL").fetchall()
    if not rows:
        print("nothing analysed yet"); return
    sims = np.stack([np.frombuffer(r[2], np.float16) for r in rows]).astype(np.float32) @ q
    seen = set()
    for j in np.argsort(-sims):
        k, t = rows[j][0], rows[j][1]
        if k in seen:
            continue
        seen.add(k)
        p = con.execute("SELECT path FROM media WHERE key=?", (k,)).fetchone()
        print(f"{sims[j]:.3f}  at {int(t or 0) // 60}:{int(t or 0) % 60:02d}  {p[0] if p else k}")
        if len(seen) >= top:
            break
