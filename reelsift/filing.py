"""Filing what you keep: photos, bracketed shots, file names and metadata.

* **Photos** are copied as they are (never re-encoded or shrunk), named and filed like videos.
* **Bracketed shots** (a drone or camera's auto exposure bracketing: the same scene at 3 exposures) can be merged
  into one 16-bit TIFF with exposure fusion. Sky and shadows both keep detail, and the TIFF has room for editing.
  The original shots are never changed.
* **Names** come from `[compress] name`. Besides the date fields it can use `{subject}`, `{what}` (from
  `reelsift describe`), `{people}` (the names you gave), `{take}` (1, 2, 3 ... when a name is already taken) and
  `{stem}` (the original file name). Each part is lower case with dashes; empty parts are dropped.
* **Metadata**: title, description, keywords, people, what is said and the original path are written into each
  file (XMP, with ExifTool), and one line per file goes into `reelsift-index.jsonl` in the output folder, so any
  program (or an AI) can read the whole library later.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime

from .config import cfg
from .util import NO_WINDOW, find_tool, log

# DJI: DJI_20241120123526_0435_D_AEB.JPG, dji_fly_20241120_123526_435_1732502956667_aeb.jpg
_BRACKET = [re.compile(r"^dji_fly_(\d{8})_(\d{6})_(\d+)_\d+_aeb\.jpe?g$", re.I),
            re.compile(r"^dji_(\d{8})(\d{6})_(\d{4})_[a-z]_aeb\.jpe?g$", re.I)]


# ---------------------------------------------------------------- bracketed shots
def bracket_sets(photos: list[dict], size: int = 3) -> list[list[dict]]:
    """Groups of `size` bracketed shots: running numbers in a row, in one folder, taken within 10 s."""
    shots = []
    for p in photos:
        name = os.path.basename(p["path"])
        for rx in _BRACKET:
            m = rx.match(name)
            if m:
                shots.append((int(m[3]), datetime.strptime(m[1] + m[2], "%Y%m%d%H%M%S"), p)); break
    shots.sort(key=lambda s: (os.path.dirname(s[2]["path"]).lower(), s[1], s[0]))
    sets, run = [], []
    for s in shots:
        if run and (s[0] != run[-1][0] + 1 or (s[1] - run[-1][1]).total_seconds() > 10
                    or os.path.dirname(s[2]["path"]).lower() != os.path.dirname(run[-1][2]["path"]).lower()):
            run = []
        run.append(s)
        if len(run) == size:
            sets.append([r[2] for r in run]); run = []
    return sets


def merge_brackets(paths: list[str], out: str) -> None:
    import cv2
    import numpy as np
    imgs = []
    for p in paths:
        img = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_COLOR)   # imread fails on non-ASCII Windows paths
        if img is None:
            raise RuntimeError(f"could not read {os.path.basename(p)}")
        imgs.append(img)
    if any(i.shape[:2] != imgs[0].shape[:2] for i in imgs):
        raise RuntimeError("the bracketed shots are not the same size")
    cv2.createAlignMTB().process(imgs, imgs)
    fused = cv2.createMergeMertens().process(imgs)
    img16 = np.clip(fused * 65535.0, 0, 65535).astype(np.uint16)
    ok, buf = cv2.imencode(".tif", img16, [cv2.IMWRITE_TIFF_COMPRESSION, 8])   # Deflate: lossless
    if not ok:
        raise RuntimeError("could not write the TIFF")
    buf.tofile(out)
    if find_tool("exiftool"):   # carry the date, camera and GPS over from the middle exposure
        subprocess.run([find_tool("exiftool"), "-q", "-overwrite_original", "-TagsFromFile", paths[len(paths) // 2],
                        "-all:all", "-ThumbnailImage=", out], capture_output=True, creationflags=NO_WINDOW)


# ---------------------------------------------------------------- names
def slug(s, words: int | None = None) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")
    if words:
        s = "-".join(s.split("-")[:words])
    return s


def name_fields(job: dict) -> dict:
    """What a [compress] name can use, for one job."""
    d = job["day"]; info = job.get("info") or {}
    stem = re.sub(r'[<>:"/\\|?*]+', "_", os.path.splitext(os.path.basename(job["path"]))[0]).strip(" .") or "file"
    ppl = info.get("people") or []
    most = int(cfg()["compress"]["name_max_people"])
    people = "-".join(slug(p) for p in ppl[:most]) + ("-and-more" if len(ppl) > most else "")
    return dict(yyyy=d[:4], mm=d[5:7], dd=d[8:10], date=d, stem=stem, kind=job.get("kind", "video"),
                subject=slug(info.get("subject"), 3), what=slug(info.get("what"), 6), people=people)


def render(job: dict, take: int = 1) -> str:
    """The relative output path, without extension. Empty fields and their separators are dropped."""
    f = name_fields(job); f["take"] = take
    name = cfg()["compress"]["name"].format(**f)
    parts = []
    for seg in re.split(r"[\\/]", name):
        seg = re.sub(r"_{2,}", "_", seg).strip("_- .")
        parts.append(seg or "_")
    return os.path.join(*parts)


def uses_description() -> bool:
    return bool(re.search(r"\{(subject|what)\}", cfg()["compress"]["name"]))


# ---------------------------------------------------------------- metadata
def meta_record(job: dict, out_path: str) -> dict:
    info = job.get("info") or {}
    rec = dict(file=out_path, original=job["path"], sha256=job.get("sha"), kind=job.get("kind", "video"), date=job["day"],
               people=info.get("people") or [])
    if job.get("members"):
        rec["merged_from"] = job["members"]
    for k in ("subject", "what", "title", "description", "setting", "activity", "objects", "text_seen", "mood", "tags",
              "speech", "language"):
        if info.get(k):
            rec[k] = info[k]
    if job.get("keep"):
        rec["kept_parts"] = job["keep"]
    if job.get("gps"):
        rec["gps"] = job["gps"]
    if job.get("duration"):
        rec["duration"] = job["duration"]
    return rec


def embedded(rec: dict) -> dict:
    """The record as written into the file itself. Original paths follow `original_note` (by default only the file
    name: full paths leak folder and user names into every copy you share); the staging path is left out."""
    mode = cfg()["compress"]["original_note"]
    out = {k: v for k, v in rec.items() if k != "file"}
    if mode == "none":
        out.pop("original", None); out.pop("merged_from", None)
    elif mode == "name":
        if out.get("original"):
            out["original"] = os.path.basename(out["original"])
        if out.get("merged_from"):
            out["merged_from"] = [os.path.basename(m) for m in out["merged_from"]]
    return out


def write_metadata(path: str, rec: dict) -> bool:
    """XMP inside the file (or a .xmp sidecar where the format cannot hold it). Needs ExifTool; skipped without it."""
    if not cfg()["compress"]["write_metadata"]:
        return False
    et = find_tool("exiftool")
    if not et:
        return False
    kw = list(dict.fromkeys([*(rec.get("tags") or []), *rec.get("people", []), *([rec["subject"]] if rec.get("subject") else [])]))
    one = lambda v: re.sub(r"\s+", " ", str(v)).strip()   # an args file holds one value per line
    desc = one(rec.get("description", ""))
    if rec.get("speech"):
        desc = (desc + " Said: " if desc else "Said: ") + one(rec["speech"])
    tags = []
    if rec.get("title"):
        tags.append(f"-XMP-dc:Title={one(rec['title'])}")
    if desc:
        tags.append(f"-XMP-dc:Description={desc}")
    tags += [f"-XMP-dc:Subject+={one(k)}" for k in kw]
    for p in rec.get("people", []):
        tags += [f"-XMP-iptcExt:PersonInImage+={one(p)}", f"-XMP-digiKam:TagsList+=People/{one(p)}",
                 f"-XMP-lr:HierarchicalSubject+=People|{one(p)}"]
    rec = embedded(rec)
    if rec.get("original"):
        tags.append(f"-XMP-dc:Source={one(rec['original'])}")
    if rec.get("what"):
        tags.append(f"-XMP-photoshop:Headline={one(rec['what'])}")
    # Everything as one JSON value too, for programs that want it all from one field.
    tags.append(f"-XMP-dc:Relation={json.dumps(rec, ensure_ascii=False)[:30000]}")
    base = [et, "-q", "-m", "-overwrite_original", "-charset", "filename=utf8"]
    argfile = os.path.join(os.path.dirname(path), f".exif-args-{os.getpid()}.txt")
    with open(argfile, "w", encoding="utf-8") as f:
        f.write("\n".join(tags) + "\n")
    try:
        r = subprocess.run(base + ["-@", argfile, path], capture_output=True, creationflags=NO_WINDOW, timeout=300)
        if r.returncode == 0:
            return True
        side = os.path.splitext(path)[0] + ".xmp"   # this format cannot hold XMP: write it next to the file
        subprocess.run(base + ["-@", argfile, "-o", side, path], capture_output=True, creationflags=NO_WINDOW, timeout=300)
        return os.path.exists(side)
    finally:
        os.remove(argfile)


def write_index(out_root: str, rows) -> str | None:
    """reelsift-index.jsonl in the output folder: one JSON line per filed file, its path relative to that folder."""
    if not os.path.isdir(out_root):
        return None
    p = os.path.join(out_root, "reelsift-index.jsonl"); tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for out, meta in rows:
            if not meta or not out or not os.path.abspath(out).lower().startswith(os.path.abspath(out_root).lower()):
                continue
            rec = json.loads(meta); rec["file"] = os.path.relpath(out, out_root).replace("\\", "/")
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.replace(tmp, p)
    return p


def copy_photo(src: str, dst: str) -> None:
    tmp = dst + ".part" + os.path.splitext(dst)[1]
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, tmp)
    if os.path.getsize(tmp) != os.path.getsize(src):
        os.remove(tmp); raise RuntimeError("copy size mismatch")
    os.replace(tmp, dst)


def log_wait(n: int) -> None:
    if n:
        log(f"{n} files wait for `reelsift describe` before they are named", file="compress.log")
