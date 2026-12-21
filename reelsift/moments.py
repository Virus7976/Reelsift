"""Good parts: score every video every ~2 s and find what's worth watching (needs the `ai` extra).

Each sample is scored on picture quality (sharp, exposed), motion (frozen vs. something happening), sound
(louder than the rest of the clip), people (faces), and scene (CLIP: like your `good_scenes`, or like your
`dead_scenes`). From that, per video: the stand-out moments, any long dead stretch (camera left running),
and a verdict: keep whole / trim / nothing worth keeping.
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import media as M
from .config import cfg
from .util import catalog_db, fmt_time, log, now

VER = 1
STEP = 2.0; MAX_SAMPLES = 600; FRAME_W = 448
MIN_CUT = 15.0; PAD = 1.0; HL_LEN = 15.0
SPRITE_N = 40; SPRITE_H = 90


def schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS samples(key TEXT, t REAL, luma REAL, sharp REAL, motion REAL, loud REAL, faces INTEGER,
      good REAL, dead_sim REAL, score REAL, dead INTEGER, clip BLOB, PRIMARY KEY(key, t));
    CREATE TABLE IF NOT EXISTS clips(key TEXT PRIMARY KEY, ver INTEGER, analysed TEXT, error TEXT, duration REAL,
      score REAL, verdict TEXT, why TEXT, keep TEXT, cut TEXT, cut_sec REAL, save_bytes INTEGER, highlights TEXT,
      sprite TEXT, tiles TEXT);
    """)


def decode_job(item):
    key, path, dur, rot = item
    step = max(STEP, (dur or 0) / MAX_SAMPLES)
    try:
        fh = open(path, "rb", buffering=8 << 20); c = M.av.open(fh, buffer_size=4 << 20)
    except Exception as e:
        return dict(key=key, error=f"{type(e).__name__}: {e}"[:300])
    frames, bins = [], {}
    try:
        vs = next(iter(c.streams.video), None); as_ = next(iter(c.streams.audio), None)
        if vs is None:
            return dict(key=key, error="no video stream")
        vs.codec_context.thread_type = "SLICE"
        tb = vs.time_base; v0 = vs.start_time or 0
        a0 = (as_.start_time or 0) * as_.time_base if as_ is not None and as_.time_base else 0
        next_t = 0.0

        def take(fr):
            nonlocal next_t
            if fr.pts is None:
                return
            t = float((fr.pts - v0) * tb)
            if t + 0.01 < next_t - step * 0.5 and frames:
                return
            h = max(2, int(round(FRAME_W * fr.height / max(1, fr.width) / 2) * 2))
            frames.append((t, fr.reformat(width=FRAME_W, height=h, format="rgb24").to_ndarray())); next_t = t + step
        try:
            for pkt in c.demux(*([vs] + ([as_] if as_ is not None else []))):
                if pkt.pts is None and pkt.size == 0:
                    continue
                if pkt.stream.index == vs.index:
                    if not pkt.is_keyframe or pkt.pts is None or float((pkt.pts - v0) * tb) + 0.01 < next_t:
                        continue
                    for fr in vs.decode(pkt):
                        take(fr)
                else:
                    for fr in as_.decode(pkt):
                        if fr.pts is None:
                            continue
                        a = fr.to_ndarray()
                        if np.issubdtype(a.dtype, np.integer):
                            a = a.astype(np.float32) / np.iinfo(a.dtype).max
                        a = a.astype(np.float32, copy=False)
                        b = bins.setdefault(int(float(fr.pts * as_.time_base) - float(a0)), [0.0, 0])
                        b[0] += float(np.square(a).sum()); b[1] += a.size
            for fr in vs.decode(None):
                take(fr)
        except Exception as e:
            if not frames:
                return dict(key=key, error=f"{type(e).__name__}: {e}"[:300])
    finally:
        c.close(); fh.close()
    r = abs(int(rot or 0)) % 360
    if r in (90, 180, 270):
        k = {90: -1, 180: 2, 270: 1}[r]; frames = [(t, np.ascontiguousarray(np.rot90(f, k))) for t, f in frames]
    loud = {s: 10 * math.log10(max(v[0] / max(v[1], 1), 1e-10)) for s, v in bins.items()}
    return dict(key=key, frames=frames, loud=loud, step=step, dur=dur)


def ham(a, b):
    return bin((a ^ b) & 0xFFFFFFFFFFFFFFFF).count("1")


def score_file(S, dur, step):
    """S: arrays t, luma, p5, p95, sharp, motion, loud, faces, good, dead_sim. Returns score[], dead[], summary."""
    n = len(S["t"])
    q = np.clip(np.log1p(S["sharp"]) / np.log1p(300), 0.15, 1) * np.clip((S["p95"] - 20) / 40, 0, 1) * np.clip((245 - S["p5"]) / 20, 0, 1)
    sem = 1 / (1 + np.exp(-(S["good"] - S["dead_sim"]) * 60))
    face = np.clip(S["faces"] / 2, 0, 1)
    loud = S["loud"]; has_audio = np.isfinite(loud).any()
    med = np.nanmedian(loud) if has_audio else 0
    lt = np.clip((np.nan_to_num(loud, nan=med) - med) / 12 + 0.5, 0, 1) if has_audio else np.full(n, 0.5)
    mo = S["motion"]; mt = np.where(mo <= 1.5, 0.0, np.where(mo > 40, 0.6, 1.0))
    score = q * (0.45 * sem + 0.25 * face + 0.15 * mt + 0.15 * lt)
    still = mo <= 1.5
    run = np.array([still[max(0, i - 1):i + 2].all() for i in range(n)], bool)
    nobody = S["faces"] == 0
    dead = (S["p95"] < 20) | (S["p5"] > 240) | ((S["sharp"] < 12) & nobody) | ((S["dead_sim"] > S["good"] + 0.015) & nobody) | (run & (lt <= 0.55) & nobody)
    t = S["t"]; cut = []; i = 0
    while i < n:
        if dead[i]:
            j = i
            while j + 1 < n and dead[j + 1]:
                j += 1
            a = 0.0 if i == 0 else t[i]; b = dur if j == n - 1 else t[j] + step
            a2 = a if i == 0 else a + PAD; b2 = b if j == n - 1 else b - PAD
            if b2 - a2 >= MIN_CUT:
                cut.append([round(float(a2), 1), round(float(b2), 1)])
            i = j + 1
        else:
            i += 1
    keep, last = [], 0.0
    for a, b in cut:
        if a > last + 0.05:
            keep.append([round(last, 1), round(a, 1)])
        last = b
    if dur - last > 0.05:
        keep.append([round(last, 1), round(float(dur), 1)])
    cut_sec = sum(b - a for a, b in cut)
    win = max(1, int(round(min(HL_LEN, dur) / step))); hl = []
    if n:
        sc = np.where(dead, 0, score)
        avg = np.convolve(sc, np.ones(win) / win, mode="valid") if n >= win else np.array([sc.mean()])
        used = np.zeros(len(avg), bool)
        for j in np.argsort(-avg):
            if len(hl) >= 3 or avg[j] < 0.35:
                break
            if used[max(0, j - win + 1):j + win].any():
                continue
            used[j] = True
            hl.append([round(float(t[j]), 1), round(float(min(dur, t[min(n - 1, j + win - 1)] + step)), 1), round(float(avg[j]), 3)])
    alive = score[~dead]
    vscore = float(np.mean(np.sort(alive)[-max(1, len(alive) // 3):])) if len(alive) else 0.0
    dead_frac = cut_sec / dur if dur else 0
    if n and dead.mean() >= 0.85 and (S["faces"] > 0).mean() < 0.1:
        verdict, why = "junk", "Nothing worth keeping found (dark / blurry / pocket / frozen the whole time)"
    elif cut_sec >= 10 and dead_frac >= 0.15:
        verdict, why = "trim", f"{fmt_time(cut_sec)} of dead footage can be cut ({dead_frac:.0%})"
    else:
        verdict, why = "keep", "Worth keeping whole"
    return score, dead, dict(score=round(vscore, 3), verdict=verdict, why=why, keep=keep, cut=cut, cut_sec=round(cut_sec, 1),
                             highlights=hl, dead_frac=dead_frac)


class Scorer:
    def __init__(self):
        M.need_ai(); self.clip = M.Clip(); self.faces = M.Faces() if cfg()["ai"]["faces"] else None
        self.G = np.stack([self.clip.text(s) for s in cfg()["ai"]["good_scenes"]])
        self.D = np.stack([self.clip.text(s) for s in cfg()["ai"]["dead_scenes"]])

    def run(self, r):
        cv2 = M.cv2
        frames, loud, step = r["frames"], r["loud"], r["step"]
        dur = r["dur"] or (frames[-1][0] + step if frames else 0)
        cols = {k: [] for k in ("t", "luma", "p95", "p5", "sharp", "motion", "loud", "faces", "good", "dead_sim")}; embs = []; prev = None
        for t, rgb in frames:
            g, luma, sharp = M.frame_stats(rgb); dh = M.dhash(g)
            small = cv2.resize(g, (32, 18), interpolation=cv2.INTER_AREA).astype(np.float32)
            motion = 99.0 if prev is None else ham(dh, prev[0]) + float(np.abs(small - prev[1]).mean()); prev = (dh, small)
            e = self.clip.image(rgb); ef = e.astype(np.float32); embs.append(e)
            nf = sum(1 for b, s, k in self.faces.detect(rgb) if s >= 0.6 and min(b[2] - b[0], b[3] - b[1]) >= 12) if self.faces else 0
            secs = [loud[s] for s in range(int(t), int(t + step) + 1) if s in loud]
            p5, p95 = np.percentile(g[::4, ::4], [5, 95])
            for k, v in (("t", t), ("luma", luma), ("p95", float(p95)), ("p5", float(p5)), ("sharp", sharp), ("motion", motion),
                         ("loud", max(secs) if secs else np.nan), ("faces", nf), ("good", float((self.G @ ef).max())),
                         ("dead_sim", float((self.D @ ef).max()))):
                cols[k].append(v)
        if cols["motion"]:
            cols["motion"][0] = cols["motion"][1] if len(cols["motion"]) > 1 else 10.0
        S = {k: np.array(v, np.float64) for k, v in cols.items()}
        if frames:
            score, dead, summ = score_file(S, dur, step)
        else:
            score, dead = np.zeros(0), np.zeros(0, bool)
            summ = dict(score=0, verdict="junk", why="No readable frames", keep=[], cut=[[0, dur]], cut_sec=dur, highlights=[], dead_frac=1)
        return S, embs, score, dead, summ


def sprite(key, frames):
    cv2 = M.cv2
    if not frames:
        return None, []
    idx = sorted({int(round(i * (len(frames) - 1) / max(1, SPRITE_N - 1))) for i in range(min(SPRITE_N, len(frames)))})
    tiles = []; times = []
    for i in idx:
        t, f = frames[i]; h, w = f.shape[:2]
        tiles.append(cv2.resize(f, (max(1, int(w * SPRITE_H / h)), SPRITE_H), interpolation=cv2.INTER_AREA)); times.append(round(t, 1))
    p = M.thumb_path(key, "", "sprite")
    cv2.imwrite(p, cv2.cvtColor(np.hstack(tiles), cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 72])
    return M.rel(p), [times, tiles[0].shape[1]]


def todo(con, limit=None):
    rows = con.execute("""SELECT m.key, min(f.path), m.duration, m.rotation, max(f.size) FROM media m
        JOIN files f INDEXED BY ix_sha ON f.sha256=m.key AND f.side='src' AND f.present=1
        LEFT JOIN clips c ON c.key=m.key
        WHERE m.kind='video' AND m.error IS NULL AND m.duration >= 5 AND c.key IS NULL
          AND f.bucket IN ('keep','decide') AND lower(f.path) NOT LIKE '%.lrv'
        GROUP BY m.key ORDER BY max(f.size) DESC""").fetchall()
    return rows[:limit] if limit else rows


def run(limit=None):
    M.need_ai()
    con = sqlite3.connect(catalog_db(), timeout=300); con.execute("PRAGMA journal_mode=WAL"); M.schema(con); schema(con)
    items = todo(con, limit)
    log(f"good parts: {len(items):,} videos to score ({sum(r[2] or 0 for r in items) / 3600:,.1f} h of footage)")
    if not items:
        return
    size = {r[0]: r[4] for r in items}; sc = Scorer(); t0 = time.time()
    with ThreadPoolExecutor(4) as ex:
        for done, r in enumerate(ex.map(decode_job, [(k, p, d, rot) for k, p, d, rot, s in items]), 1):
            key = r["key"]; ts = now()
            if "error" in r:
                con.execute("INSERT OR REPLACE INTO clips(key,ver,analysed,error) VALUES(?,?,?,?)", (key, VER, ts, r["error"]))
            else:
                S, embs, score, dead, s = sc.run(r)
                rows = [(key, float(S["t"][i]), float(S["luma"][i]), float(S["sharp"][i]), float(S["motion"][i]),
                         None if np.isnan(S["loud"][i]) else float(S["loud"][i]), int(S["faces"][i]), float(S["good"][i]),
                         float(S["dead_sim"][i]), float(score[i]), int(dead[i]), embs[i].tobytes()) for i in range(len(embs))]
                sp, tiles = sprite(key, r["frames"]); dur = r["dur"] or 0
                con.execute("DELETE FROM samples WHERE key=?", (key,))
                con.executemany("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                con.execute("""INSERT OR REPLACE INTO clips(key,ver,analysed,error,duration,score,verdict,why,keep,cut,cut_sec,save_bytes,
                               highlights,sprite,tiles) VALUES(?,?,?,NULL,?,?,?,?,?,?,?,?,?,?,?)""",
                            (key, VER, ts, dur, s["score"], s["verdict"], s["why"], json.dumps(s["keep"]), json.dumps(s["cut"]), s["cut_sec"],
                             int(size[key] * (s["cut_sec"] / dur)) if dur else 0, json.dumps(s["highlights"]), sp, json.dumps(tiles)))
            r.clear()
            if done % 10 == 0 or done == len(items):
                con.commit()
            if done % 50 == 0 or done == len(items):
                el = time.time() - t0
                log(f"  good parts: {done:,}/{len(items):,} videos, ~{(len(items) - done) / max(done / el, 1e-6) / 60:.0f} min left")
    con.commit()


def test(paths):
    """Score the given files and print what it found (writes nothing)."""
    sc = Scorer()
    for p in paths:
        c, vs, m = M.video_meta(p); c.close()
        t0 = time.time(); r = decode_job(("test", p, m.get("duration"), m.get("rotation")))
        if "error" in r:
            print(p, "ERROR", r["error"]); continue
        S, embs, score, dead, s = sc.run(r)
        print(f"\n{os.path.basename(p)}  {fmt_time(m['duration'])}  {len(embs)} samples  {time.time() - t0:.1f}s")
        print(f"  -> {s['verdict']}: {s['why']}  (score {s['score']})\n  cut {s['cut']}\n  best {s['highlights']}")
