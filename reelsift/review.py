"""The review app: decide what stays, a set at a time, and let it learn from your choices.

Read-only for your files. Your choices go to review.db (and are mirrored to <workdir>/export/choices.csv).
Nothing is moved or deleted here.

  Repeats    sets of videos that show the same thing. Copies of one recording and empty takes are handled
             for you; you only choose between real, different takes.
  Folders    one card per folder (split by day when a big folder spans many days). After ~20 choices a small
             model suggests the rest; you approve its sure ones in bulk.
  Memories   a short reel per day, from the best moments of that day's videos.
  Bulk       one click each: files already in your archive, exact duplicates, junk.

`reelsift review --phone` also serves your phone (same Wi-Fi), behind a private key.
"""
from __future__ import annotations

import csv
import datetime
import json
import math
import mimetypes
import os
import queue as _queue
import re
import secrets
import sqlite3
import subprocess
import threading
import time
import webbrowser
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import numpy as np

from . import __version__
from .config import cfg
from .util import (MAC, NO_WINDOW, catalog_db, find_tool, fmt_time, keep_awake, lan_ip, now, open_file,
                   review_db, thumbs_dir, workdir, wpath, day_of)

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
LOCK = threading.Lock()
KEEP_ACTIONS = ("keep", "trim", "best")
PHONE_KEY: str | None = None
DATA = None
DATA_AT = [0.0]          # when DATA was loaded


def db():
    return sqlite3.connect(catalog_db(), timeout=300, check_same_thread=False)


def rdb():
    con = sqlite3.connect(review_db(), timeout=60, check_same_thread=False); con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS review_groups(id TEXT PRIMARY KEY, action TEXT, source TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS review_files(path TEXT PRIMARY KEY COLLATE NOCASE, action TEXT, trim TEXT, source TEXT, grp TEXT, ts TEXT);
    CREATE TABLE IF NOT EXISTS review_bulk(bucket TEXT PRIMARY KEY, approved INTEGER, ts TEXT);
    """)
    return con


def has(con, t):
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (t,)).fetchone())


def retrim(c):
    """A good video is kept whole. A cut is only suggested when a clip is mostly nothing (camera left running)."""
    T = cfg()["trim"]; dur = c["dur"] or 0
    big = [[a, b] for a, b in c["cut"] if b - a >= T["min_dead_run_sec"]]; bs = sum(b - a for a, b in big)
    if c["verdict"] == "trim" and not (dur and bs >= T["min_cut_sec"] and bs / dur >= T["min_cut_fraction"]):
        c["verdict"], c["why"] = "keep", "Worth keeping whole"
    if c["verdict"] == "trim":
        keep, last = [], 0.0
        for a, b in big:
            if a > last + 0.05:
                keep.append([last, a])
            last = b
        if dur - last > 0.05:
            keep.append([last, dur])
        c["save"] = int(c["save"] * bs / max(c["cut_sec"], 1e-6)); c["keep"] = keep; c["cut"] = big; c["cut_sec"] = bs
        c["why"] = f"{fmt_time(bs)} of nothing ({bs / dur:.0%}) – camera left running? Cut that, keep the rest"
    else:
        c["save"] = 0


GOOD_CACHE: dict = {}


def good_parts(con, key):
    """Every stretch that stands out in a clip: smoothed score above an absolute floor and the clip's own
    65th percentile, gaps under ~6 s merged, at least 4 s long."""
    if key in GOOD_CACHE:
        return GOOD_CACHE[key]
    rows = con.execute("SELECT t, score, dead FROM samples WHERE key=? ORDER BY t", (key,)).fetchall() if has(con, "samples") else []
    out = []
    if len(rows) >= 3:
        t = np.array([r[0] for r in rows]); s = np.array([r[1] for r in rows]); d = np.array([bool(r[2]) for r in rows])
        step = float(np.median(np.diff(t))) or 2.0
        sm = np.convolve(np.where(d, 0, s), np.ones(3) / 3, "same")
        alive = sm[~d]; thr = max(0.45, float(np.percentile(alive, 65))) if len(alive) else 1
        good = (sm >= thr) & ~d; gap = max(1, int(round(6 / step))); i = 0; n = len(good)
        while i < n:
            if good[i]:
                j = i
                while True:
                    nxt = [x for x in range(j + 1, min(n, j + 1 + gap)) if good[x]]
                    if not nxt:
                        break
                    j = nxt[-1]
                a, b = float(t[i]), float(t[j] + step)
                if b - a >= 4:
                    out.append([round(a, 1), round(b, 1), round(float(sm[i:j + 1].mean()), 3)])
                i = j + 1
            else:
                i += 1
    GOOD_CACHE[key] = out
    return out


def logreg(X, y, w, C=0.05, iters=400, lr=0.2):
    """Tiny class-balanced, L2-regularised logistic regression (keeps scikit-learn out of the install)."""
    n, d = X.shape
    cw = np.where(y == 1, n / (2 * max((y == 1).sum(), 1)), n / (2 * max((y == 0).sum(), 1)))
    sw = w * cw; sw = sw / sw.mean(); beta = np.zeros(d); b = 0.0; lam = 1 / (C * n)
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(X @ beta + b, -30, 30))); g = sw * (p - y)
        beta -= lr * (X.T @ g / n + lam * beta); b -= lr * g.mean()
    return lambda Z: 1 / (1 + np.exp(-np.clip(Z @ beta + b, -30, 30)))


def is_copyish(path, make):
    p = path.lower()
    return "compress" in p or p.endswith(".lrv") or (make or "") == "edited/exported"


class Data:
    def __init__(self):
        self.load()

    def load(self):
        from .catalog import db as make_catalog
        make_catalog().close()          # a PC that has never scanned: an empty catalog, so the page still opens
        con = db(); self.con = con; self.rcon = rdb()
        files = con.execute("""SELECT path, size, ext, sha256, bucket, kind, reason, mtime FROM files
                               WHERE side='src' AND present=1 AND (bucket IN ('keep','decide') OR reason LIKE 'Your choice%'
                               OR reason LIKE 'Suggestion you accepted%' OR reason LIKE 'Handled automatically%')""").fetchall()
        media = {}
        if has(con, "media"):
            for k, kind, d, cr, mk, la, lo, nf, w, h, br in con.execute(
                    "SELECT key, kind, duration, created, make, gps_lat, gps_lon, n_faces, width, height, coalesce(vbitrate, bitrate) "
                    "FROM media WHERE error IS NULL AND key NOT LIKE 'arc:%'"):
                media[k] = dict(kind=kind, dur=d, created=cr, make=mk, gps=(la, lo) if la is not None else None, faces=nf or 0, w=w, h=h, br=br)
        clips = {}
        if has(con, "clips"):
            for k, sc, v, why, keep, cut, cs, sb, hl, sp, tl, dur in con.execute(
                    "SELECT key, score, verdict, why, keep, cut, cut_sec, save_bytes, highlights, sprite, tiles, duration FROM clips WHERE error IS NULL"):
                c = clips[k] = dict(score=sc, verdict=v, why=why, keep=json.loads(keep or "[]"), cut=json.loads(cut or "[]"), cut_sec=cs or 0,
                                    save=sb or 0, hl=json.loads(hl or "[]"), sprite=sp, tiles=json.loads(tl or "[]"), dur=dur)
                retrim(c)
        thumbs = {}; cm = {}; self.fe = defaultdict(list)
        if has(con, "frames"):
            acc = {}
            for k, idx, th, e in con.execute("SELECT key, idx, thumb, clip FROM frames WHERE clip IS NOT NULL ORDER BY key, idx"):
                v = np.frombuffer(e, np.float16).astype(np.float32)
                self.fe[k].append(v / max(np.linalg.norm(v), 1e-6))
                a = acc.get(k)
                if a is None:
                    acc[k] = [v.copy(), 1]
                else:
                    a[0] += v; a[1] += 1
                if th:
                    thumbs.setdefault(k, []).append((idx, th))
            for k, (s, n) in acc.items():
                cm[k] = s / max(np.linalg.norm(s), 1e-6)
        people = defaultdict(Counter); self.person_crop = {}; self.person_name = {}
        if has(con, "people"):
            for pid, name, cover in con.execute("SELECT id, name, cover FROM people"):
                self.person_crop[pid] = cover; self.person_name[pid] = name
            for k, pid, n in con.execute("SELECT key, person, count(*) FROM faces WHERE person IS NOT NULL GROUP BY key, person"):
                people[k][pid] = n
        self.media, self.clips, self.thumbs, self.cm, self.people = media, clips, thumbs, cm, people
        byfolder = defaultdict(list)
        for p, size, ext, sha, b, kind, why, mt in files:
            m = media.get(sha)
            byfolder[os.path.dirname(p)].append(dict(path=p, size=size, ext=ext, sha=sha, bucket=b, kind=kind, why=why,
                                                      day=day_of(m["created"] if m else None, mt)))
        groups = {}
        for folder, fs in byfolder.items():
            days = Counter(f["day"] for f in fs if f["kind"] in ("video", "photo"))
            split = len(days) > 1 and len(fs) > 30
            for f in fs:
                gid = folder + ("|" + f["day"] if split and f["kind"] in ("video", "photo") and f["day"] else "")
                groups.setdefault(gid, dict(id=gid, folder=folder, day=f["day"] if split else "", files=[]))["files"].append(f)
        self.groups = groups
        self.build_repeats(byfolder)
        self.tot = {}; reasons = defaultdict(lambda: [0, 0])
        for b, why, n, s in con.execute("SELECT bucket, reason, count(*), sum(size) FROM files WHERE side='src' AND present=1 GROUP BY bucket, reason"):
            self.tot[b] = self.tot.get(b, 0) + (s or 0)
            r = reasons[(b, why or "")]; r[0] += n; r[1] += s or 0
        self.reasons = reasons
        self.decided = {g: (a, s) for g, a, s in self.rcon.execute("SELECT id, action, source FROM review_groups")}
        self.auto_repeats()
        self.bulk = {b: a for b, a in self.rcon.execute("SELECT bucket, approved FROM review_bulk")}
        self.features(); self.train()

    def vq(self, k):
        """Which take to suggest: an original over a compressed/preview copy, then resolution, then how good the
        footage is (score, people in it), then bitrate."""
        m = self.media[k]; c = self.clips.get(k) or {}
        return (0 if is_copyish(self.byk[k][0]["path"], m["make"]) else 1, (m["w"] or 0) * (m["h"] or 0),
                (c.get("score") or 0) + 0.03 * min(m["faces"], 10), m["br"] or 0)

    def is_copy(self, a, b):
        """The same recording saved twice (re-encoded, compressed, preview), not two takes that look alike: same length,
        every sampled frame matches at the same point, and a clearly different encoding."""
        R = cfg()["repeats"]; ma, mb = self.media[a], self.media[b]; da, db_ = ma["dur"] or 0, mb["dur"] or 0
        if not da or abs(da - db_) > max(1.0, R["copy_length_tolerance"] * max(da, db_)):
            return False
        fa, fb = self.fe.get(a, []), self.fe.get(b, [])
        if not fa or len(fa) != len(fb) or sum(float(x @ y) for x, y in zip(fa, fb)) / len(fa) < R["copy_frame_match"]:
            return False
        ba, bb = ma["br"] or 0, mb["br"] or 0
        return ((ma["w"], ma["h"]) != (mb["w"], mb["h"]) or abs(ba - bb) > 0.15 * max(ba, bb, 1)
                or os.path.splitext(self.byk[a][0]["path"])[1].lower() != os.path.splitext(self.byk[b][0]["path"])[1].lower())

    def build_repeats(self, byfolder):
        """Sets of videos that show the same thing: nearly identical look, or very similar and filmed within a few days."""
        R = cfg()["repeats"]; self.byk = defaultdict(list)
        for fs in byfolder.values():
            for f in fs:
                if f["kind"] == "video" and f["sha"] in self.media and f["sha"] in self.cm:
                    self.byk[f["sha"]].append(f)
        keys = list(self.byk); self.repeats = {}; self.rep_of = {}; self.days = defaultdict(list)
        if len(keys) >= 2:
            E = np.stack([self.cm[k] for k in keys]).astype(np.float32)

            def ordinal(k):
                try:
                    return datetime.date.fromisoformat(self.byk[k][0]["day"]).toordinal()
                except (ValueError, TypeError):
                    return None
            day = np.array([ordinal(k) or -10 ** 6 for k in keys], np.float64); known = day > 0
            S = E @ E.T
            near = (np.abs(day[:, None] - day[None, :]) <= R["similar_days"]) & known[:, None] & known[None, :]
            Mx = (S >= R["same_look"]) | ((S >= R["similar_look"]) & near); del S, near
            taken = np.zeros(len(keys), bool)
            for i in sorted(range(len(keys)), key=lambda i: self.vq(keys[i]), reverse=True):
                if taken[i]:
                    continue
                mem = np.where(Mx[i] & ~taken)[0]; taken[mem] = True
                if len(mem) < 2:
                    continue
                ks = sorted((keys[j] for j in mem), key=self.vq, reverse=True); rid = "repeat:" + ks[0][:16]
                recs = []
                for k in ks:
                    for r in recs:
                        if self.is_copy(k, r["key"]):
                            r["copies"].append(k); break
                    else:
                        recs.append(dict(key=k, copies=[]))
                for r in recs:
                    allk = [r["key"]] + r["copies"]
                    cq = lambda k: (0 if is_copyish(self.byk[k][0]["path"], self.media[k]["make"]) else 1,
                                    (self.media[k]["w"] or 0) * (self.media[k]["h"] or 0), self.media[k]["br"] or 0)
                    r["key"] = max(allk, key=cq); r["copies"] = [k for k in allk if k != r["key"]]
                    r["day"] = min((self.byk[k][0]["day"] for k in allk if self.byk[k][0]["day"]), default="")
                recs.sort(key=lambda r: self.vq(r["key"]), reverse=True)
                for r in recs:
                    r["junk"] = (self.clips.get(r["key"]) or {}).get("verdict") == "junk"
                viable = [r for r in recs if not r["junk"]] or recs[:1]
                seen = set(); keep = set()
                for r in viable:
                    if r["day"] not in seen:
                        seen.add(r["day"]); keep.add(r["key"])
                chap = lambda k: (lambda m: (os.path.dirname(self.byk[k][0]["path"]).lower(), m.group(1)) if m else None)(
                    re.match(r"g[xhp]\d\d(\d{4})\.mp4$", os.path.basename(self.byk[k][0]["path"]).lower()))
                kept_ch = {chap(k) for k in keep} - {None}
                for r in viable:
                    if chap(r["key"]) in kept_ch:
                        keep.add(r["key"])
                tot = sum(f["size"] for k in ks for f in self.byk[k])
                self.repeats[rid] = dict(id=rid, keys=ks, recs=recs, keep=keep, size=tot, save=tot - sum(self.byk[k][0]["size"] for k in keep),
                                         sim={k: float(self.cm[ks[0]] @ self.cm[k]) for k in ks}, auto=len(viable) == 1, nviable=len(viable))
                for k in ks:
                    self.rep_of[k] = rid
        copies = {ck for r in self.repeats.values() for rec in r["recs"] for ck in rec["copies"]}
        for k, fs in self.byk.items():
            if k not in copies and fs[0]["day"] and self.media[k]["dur"]:
                self.days[fs[0]["day"]].append(k)

    def auto_repeats(self):
        """Sets with nothing to choose (one real take plus copies / empty takes): keep the original, drop the rest.
        Listed under 'handled for you' and undoable. A set you have touched is never re-marked."""
        rows = []; grp = []
        for rid, r in self.repeats.items():
            if not r["auto"] or rid in self.decided:
                continue
            for rec in r["recs"]:
                k = rec["key"]; fs = self.byk[k]
                rows.append((fs[0]["path"], "keep" if k in r["keep"] else "delete", None, "auto", rid, now()))
                rows += [(f["path"], "delete", None, "auto", rid, now()) for f in fs[1:]]
                rows += [(f["path"], "delete", None, "auto", rid, now()) for ck in rec["copies"] for f in self.byk[ck]]
            grp.append((rid, "auto", "auto", now())); self.decided[rid] = ("auto", "auto")
        if grp:
            with LOCK:
                self.rcon.executemany("INSERT OR REPLACE INTO review_files VALUES(?,?,?,?,?,?)", rows)
                self.rcon.executemany("INSERT OR REPLACE INTO review_groups VALUES(?,?,?,?)", grp); self.rcon.commit()

    def gsum(self, g):
        fs = g["files"]; size = sum(f["size"] for f in fs); kinds = Counter()
        for f in fs:
            kinds[f["kind"]] += f["size"]
        ppl = Counter(); makes = Counter(); days = []; gps = []; embs = []; scores = []; faces = junk = trim_save = vids = 0
        for f in fs:
            k = f["sha"]; m = self.media.get(k)
            if f["day"]:
                days.append(f["day"])
            if not m:
                continue
            ppl.update(self.people.get(k, {})); faces += m["faces"]
            if m["make"]: makes[m["make"]] += 1
            if m["gps"]: gps.append(m["gps"])
            if k in self.cm: embs.append(self.cm[k])
            c = self.clips.get(k)
            if m["kind"] == "video": vids += 1
            if c:
                scores.append(c["score"] or 0); junk += c["verdict"] == "junk"; trim_save += c["save"] if c["verdict"] == "trim" else 0
        g.update(size=size, n=len(fs), kinds=dict(kinds), people=ppl, makes=makes, days=sorted(days), gps=gps,
                 emb=(np.mean(embs, 0) if embs else None), score=float(np.mean(scores)) if scores else None,
                 faces=faces, junk=junk, vids=vids, trim_save=trim_save,
                 topv=sorted({f["sha"] for f in fs if (self.clips.get(f["sha"]) or {}).get("verdict") in ("keep", "trim")},
                             key=lambda k: -(self.clips[k]["score"] or 0))[:4],
                 nrep=sum(1 for f in fs if f["sha"] in self.rep_of),
                 decide_frac=sum(f["size"] for f in fs if f["bucket"] == "decide") / max(size, 1))

    def features(self):
        for g in self.groups.values():
            self.gsum(g)
        allp = Counter(); allm = Counter()
        for g in self.groups.values():
            allp.update(set(g["people"])); allm.update(g["makes"].keys())
        self.top_people = [p for p, _ in allp.most_common(40)]; self.top_makes = [m for m, _ in allm.most_common(10)]
        this_year = datetime.date.today().year; years = list(range(this_year - 20, this_year + 2)); self.ids = list(self.groups)
        X = []
        for gid in self.ids:
            g = self.groups[gid]; sz = max(g["size"], 1)
            emb = g["emb"] if g["emb"] is not None else np.zeros(512, np.float32)
            y = Counter(d[:4] for d in g["days"])
            meta = [math.log1p(sz / 1e6), math.log1p(g["n"]), *(g["kinds"].get(k, 0) / sz for k in ("video", "photo", "doc", "project", "audio", "archive", "other")),
                    1.0 if g["emb"] is not None else 0.0, math.log1p(g["faces"] / max(g["n"], 1)), g["score"] or 0, g["junk"] / max(g["vids"], 1),
                    g["trim_save"] / sz, g["decide_frac"], 1.0 if g["people"] else 0.0,
                    *(1.0 if p in g["people"] else 0.0 for p in self.top_people), *(1.0 if m in g["makes"] else 0.0 for m in self.top_makes),
                    *(y.get(str(yy), 0) / max(len(g["days"]), 1) for yy in years)]
            X.append(np.concatenate([emb * 3, np.array(meta, np.float32)]))
        self.X = np.array(X, np.float32) if X else np.zeros((0, 600), np.float32)
        mu, sd = (self.X.mean(0), self.X.std(0) + 1e-6) if len(self.X) else (0, 1)
        self.Xs = (self.X - mu) / sd
        E = self.X[:, :512] if len(self.X) else np.zeros((0, 512), np.float32)
        self.has_emb = np.linalg.norm(E, axis=1) > 1e-3
        self.En = E / (np.linalg.norm(E, axis=1, keepdims=True) + 1e-6)

    def prior(self, g):
        p = 0.6 + (0.1 if g["faces"] else 0) + (0.05 if g["people"] else 0)
        if g["score"] is not None: p += (g["score"] - 0.35) * 0.6
        if g["vids"]: p -= 0.4 * g["junk"] / g["vids"]
        return float(min(0.8, max(0.2, p - 0.25 * g["decide_frac"])))

    def train(self):
        """Cautious: a folder only counts as 'sure' once you have made enough choices AND it closely resembles
        folders you already decided."""
        labels = {gid: (1 if a in KEEP_ACTIONS else 0) for gid, (a, s) in self.decided.items()
                  if s == "you" and a in KEEP_ACTIONS + ("delete",) and gid in self.groups}
        L = self.n_labels = len(labels); self.model_ready = False; self.cv = None; self.nn_top = None
        ys = list(labels.values())
        if ys.count(1) >= 3 and ys.count(0) >= 3:
            idx = {gid: i for i, gid in enumerate(self.ids)}; li = np.array([idx[g] for g in labels]); y = np.array(ys, float)
            w = np.array([math.log1p(self.groups[g]["size"] / 1e6) + 1 for g in labels])
            P = logreg(self.Xs[li], y, w)(self.Xs)
            S = self.En @ self.En[li].T
            k = min(3, len(li)); top = np.argpartition(-S, k - 1, axis=1)[:, :k]
            St = np.take_along_axis(S, top, 1); Wt = np.maximum(St, 1e-3)
            nn = (y[top] * Wt).sum(1) / Wt.sum(1)
            trust = min(1.0, L / 40) * np.where(self.has_emb, np.clip((St.max(1) - 0.7) / 0.2, 0, 1), 0.4)
            self.P = 0.5 + (0.5 * P + 0.5 * nn - 0.5) * trust
            self.model_ready = L >= int(cfg()["review"]["learn_after"])
            if L >= 10:
                Sl = self.En[li] @ self.En[li].T; np.fill_diagonal(Sl, -1); self.cv = float(np.mean(y[Sl.argmax(1)] == y))
            self.nn_top = np.take_along_axis(top, np.argsort(-St, 1), 1); self.label_ids = list(labels)
        else:
            self.P = np.array([self.prior(self.groups[g]) for g in self.ids])
        for i, gid in enumerate(self.ids):
            self.groups[gid]["p"] = float(self.P[i])

    def why(self, gid):
        g = self.groups[gid]; out = []
        if self.nn_top is not None:
            for j in self.nn_top[self.ids.index(gid)][:2]:
                lg = self.label_ids[j]
                out.append(f"looks like “{short(lg)}” ({'kept' if self.decided[lg][0] in KEEP_ACTIONS else 'deleted'})")
        if g["people"]:
            named = [self.person_name.get(p) for p in g["people"] if self.person_name.get(p)]
            out.append(f"{len(g['people'])} recurring {'person' if len(g['people']) == 1 else 'people'}" + (f" incl. {', '.join(named[:3])}" if named else ""))
        if g["vids"] and g["junk"]:
            out.append(f"{g['junk']} of {g['vids']} videos look like nothing (pocket / dark / frozen)")
        if g["score"] is not None:
            out.append(f"footage score {g['score']:.2f}")
        return out


def short(gid):
    f, _, d = gid.partition("|"); parts = re.split(r"[\\/]", f)
    return ("/".join(parts[-2:]) if len(parts) > 2 else f) + (f" · {d}" if d else "")


def thumb_url(rel):
    return "/t/" + rel.replace("\\", "/") if rel else None


def group_card(gid):
    d = DATA; g = d.groups[gid]
    ks = sorted({f["sha"] for f in g["files"] if f["sha"] in d.thumbs},
                key=lambda k: -((d.clips.get(k) or {}).get("score") or 0) - d.media.get(k, {}).get("faces", 0) * 0.01)
    samples = [thumb_url(d.thumbs[k][len(d.thumbs[k]) // 2][1]) for k in ks[:12]]
    samples = samples[::max(1, len(samples) // 6)][:6]
    a, s = d.decided.get(gid, (None, None))
    lat = [p[0] for p in g["gps"]]; lon = [p[1] for p in g["gps"]]
    segs = []; ngood = 0; good_sec = 0
    for k in g["topv"]:
        gp = good_parts(d.con, k); ngood += len(gp); good_sec += sum(b - a_ for a_, b, _ in gp)
        for a_, b, _ in sorted(sorted(gp, key=lambda x: -x[2])[:3]):
            mid = (a_ + b) / 2
            segs.append([k, round(max(a_, mid - 4), 1), round(min(b, mid + 4), 1), os.path.basename(d.byk[k][0]["path"]) if k in d.byk else ""])
    return dict(id=gid, title=short(gid), folder=g["folder"], day=g["day"], size=g["size"], n=g["n"], kinds=g["kinds"], segs=segs[:10],
                ngood=ngood, good_sec=good_sec, nrep=g["nrep"],
                top=[[os.path.basename(f["path"]), f["size"]] for f in sorted(g["files"], key=lambda f: -f["size"])[:4]],
                days=[g["days"][0], g["days"][-1]] if g["days"] else None, makes=[m for m, _ in g["makes"].most_common(3)],
                people=[[p, n, thumb_url(d.person_crop.get(p)), d.person_name.get(p)] for p, n in g["people"].most_common(6)],
                gps=[float(np.mean(lat)), float(np.mean(lon))] if lat else None, samples=samples,
                p=g["p"], why=d.why(gid), trim_save=g["trim_save"], junk=g["junk"], vids=g["vids"], action=a, source=s)


def reel_segs(k, n=3, ln=5):
    gp = good_parts(DATA.con, k) if k in DATA.clips else []
    out = []
    for a, b, _ in sorted(sorted(gp, key=lambda x: -x[2])[:n]):
        mid = (a + b) / 2; t0 = max(a, mid - ln / 2); out.append([round(t0, 1), round(min(b, t0 + ln), 1)])
    if not out:
        dur = DATA.media.get(k, {}).get("dur") or ln; t0 = min(dur * 0.2, max(dur - ln, 0))
        out = [[round(t0, 1), round(t0 + min(ln, dur), 1)]]
    return out


def repeat_card(rid):
    d = DATA; r = d.repeats[rid]; a, s = d.decided.get(rid, (None, None))
    chosen = {p.lower(): act for p, act in d.rcon.execute("SELECT path, action FROM review_files WHERE grp=?", (rid,))}
    mem = []
    for rec in r["recs"]:
        k = rec["key"]; fs = d.byk[k]; f = fs[0]; m = d.media[k]; c = d.clips.get(k) or {}; th = d.thumbs.get(k) or []
        act = chosen.get(f["path"].lower())
        cps = [dict(path=x["path"], size=x["size"]) for ck in rec["copies"] for x in d.byk[ck]] + [dict(path=x["path"], size=x["size"]) for x in fs[1:]]
        mem.append(dict(key=k, path=f["path"], name=os.path.basename(f["path"]), folder=os.path.dirname(f["path"]), copies=cps,
                        size=f["size"], copies_size=sum(x["size"] for x in cps), dur=m["dur"], res=f"{m['w']}×{m['h']}" if m["w"] else "",
                        day=rec.get("day") or f["day"], faces=m["faces"], score=c.get("score"), verdict=c.get("verdict"), sim=round(r["sim"][k], 3),
                        thumbs=[thumb_url(t) for _, t in th[::max(1, len(th) // 3)][:3]],
                        people=[thumb_url(d.person_crop.get(p)) for p, _ in d.people.get(k, Counter()).most_common(3)],
                        good=len(good_parts(d.con, k)) if c else None, segs=reel_segs(k, 3, 5),
                        suggested=k in r["keep"], keep=(act != "delete") if act else k in r["keep"], junk=rec.get("junk", False)))
    days = sorted(x["day"] for x in mem if x["day"])
    return dict(id=rid, n=len(mem), ncopies=sum(len(x["copies"]) for x in mem), size=r["size"], save=r["save"], members=mem, action=a, source=s,
                nviable=r["nviable"], njunk=sum(1 for x in mem if x["junk"]), auto=r["auto"],
                days=[days[0], days[-1]] if days else None, folders=len({x["folder"] for x in mem}))


# ---- previews: short H.264 clips cut on demand, cached on disk, fast to start on a phone
CLIP_SEM = threading.Semaphore(3); CLIP_LOCKS: dict = {}; FFMPEG = None


def h264_encoders():
    gpu = [["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "27"]]
    if MAC:
        gpu = [["-c:v", "h264_videotoolbox", "-b:v", "3M"]]
    return gpu + [["-c:v", "libx264", "-preset", "veryfast", "-crf", "26"]]


def make_clip(path, key, a, b):
    global FFMPEG
    d = wpath("previews"); os.makedirs(d, exist_ok=True)
    out = os.path.join(d, f"{key[:16]}_{a:.1f}_{b:.1f}.mp4")
    if os.path.exists(out) and os.path.getsize(out) > 0:
        return out
    with CLIP_LOCKS.setdefault(out, threading.Lock()), CLIP_SEM:
        if os.path.exists(out) and os.path.getsize(out) > 0:
            return out
        FFMPEG = FFMPEG or find_tool("ffmpeg")
        if not FFMPEG:
            return None
        tmp = out + ".part.mp4"; hgt = int(cfg()["review"]["preview_height"])
        base = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{a:.2f}", "-t", f"{max(b - a, 0.5):.2f}", "-i", path,
                "-map", "0:v:0", "-map", "0:a:0?", "-vf", f"scale='if(gt(iw,ih),-2,{hgt})':'if(gt(iw,ih),{hgt},-2)'", "-pix_fmt", "yuv420p"]
        tail = ["-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart", tmp]
        for enc in h264_encoders():
            r = subprocess.run(base + enc + tail, capture_output=True, creationflags=NO_WINDOW)
            if r.returncode == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 0:
                break
        if not (os.path.exists(tmp) and os.path.getsize(tmp) > 0):
            return None
        os.replace(tmp, out)
        return out


WARM_Q: _queue.Queue = _queue.Queue()


def _warm_worker():
    while True:
        k, a, b = WARM_Q.get()
        try:
            fs = DATA.byk.get(k)
            if fs:
                make_clip(fs[0]["path"], k, float(a), float(b))
        except Exception:
            pass


def warm(k, a, b):
    if WARM_Q.qsize() < 200:
        WARM_Q.put((k, a, b))


REEL_CACHE: dict = {}


def day_reel(day):
    """A short reel to remember a day by: stand-out moments across its videos, people favoured, no two shots alike,
    at most 3 from one video, in the order they happened."""
    if day in REEL_CACHE:
        return REEL_CACHE[day]
    d = DATA; con = d.con; cands = []
    keys = [k for k in d.days.get(day, []) if (d.clips.get(k) or {}).get("verdict") in ("keep", "trim")]
    total = sum(d.media[k]["dur"] or 0 for k in d.days.get(day, []))
    for k in keys:
        gp = good_parts(con, k)
        rows = con.execute("SELECT t, score, faces, clip FROM samples WHERE key=? ORDER BY t", (k,)).fetchall() if gp else []
        if not rows:
            continue
        ts = np.array([r[0] for r in rows])
        for a, b, s in gp:
            idx = [i for i in range(len(rows)) if a <= ts[i] < b] or [int(np.argmin(abs(ts - a)))]
            bi = max(idx, key=lambda i: (rows[i][1] or 0) + 0.15 * min(rows[i][2] or 0, 2))
            e = np.frombuffer(rows[bi][3], np.float16).astype(np.float32) if rows[bi][3] else None
            if e is not None:
                e = e / max(np.linalg.norm(e), 1e-6)
            faces = max(rows[i][2] or 0 for i in idx); t0 = max(a, ts[bi] - 3); t1 = min(b, t0 + 6)
            cands.append(dict(key=k, a=round(float(t0), 1), b=round(float(t1), 1), s=s + 0.12 * min(faces, 2) + 0.02 * min((b - a) / 10, 3), e=e, faces=faces))
    n_want = int(min(14, max(6, 4 + total / 600))); picked = []; per = Counter()
    for c in sorted(cands, key=lambda c: -c["s"]):
        if len(picked) >= n_want:
            break
        if per[c["key"]] >= 3 or (c["e"] is not None and any(p["e"] is not None and float(c["e"] @ p["e"]) > 0.9 for p in picked)):
            continue
        picked.append(c); per[c["key"]] += 1
    out = []
    for c in sorted(picked, key=lambda c: (str(d.media[c["key"]]["created"] or "") or d.byk[c["key"]][0]["path"], c["a"])):
        k = c["key"]; cl = d.clips[k]; tiles = cl["tiles"] or [[], 0]
        ti = int(np.argmin([abs(t - (c["a"] + c["b"]) / 2) for t in tiles[0]])) if tiles[0] else 0
        out.append(dict(key=k, a=c["a"], b=c["b"], name=os.path.basename(d.byk[k][0]["path"]), faces=c["faces"],
                        sprite=thumb_url(cl["sprite"]), tile=ti, tw=tiles[1]))
    REEL_CACHE[day] = out
    return out


def days_queue(offset=0, limit=6):
    d = DATA; rows = []
    for day, ks in d.days.items():
        rows.append((day, ks, sum(d.byk[k][0]["size"] for k in ks), sum(d.media[k]["dur"] or 0 for k in ks), sum(1 for k in ks if k in d.clips)))
    rows.sort(key=lambda r: -r[2]); items = []
    for day, ks, size, dur, scanned in rows[offset:offset + limit]:
        folders = Counter(os.path.dirname(d.byk[k][0]["path"]) for k in ks); ppl = Counter()
        for k in ks:
            ppl.update(d.people.get(k, {}))
        reel = day_reel(day) if scanned else []
        for s in reel:
            warm(s["key"], s["a"], s["b"])
        items.append(dict(day=day, n=len(ks), size=size, dur=dur, scanned=scanned, reel=reel,
                          folders=[[f, n] for f, n in folders.most_common(4)], nfolders=len(folders),
                          people=[thumb_url(d.person_crop.get(p)) for p, _ in ppl.most_common(6)]))
    return dict(total=len(rows), items=items)


def repeats_queue(mode, offset=0, limit=10):
    d = DATA; rs = sorted(d.repeats.values(), key=lambda r: -r["save"])
    st = lambda r: d.decided.get(r["id"], (None,))[0]
    if mode == "auto": rs = [r for r in rs if st(r) == "auto"]
    elif mode == "decided": rs = [r for r in rs if st(r) not in (None, "auto", "choose")]
    else: rs = [r for r in rs if st(r) in (None, "choose")]
    items = [repeat_card(r["id"]) for r in rs[offset:offset + limit]]
    for it in (items if limit <= 12 else []):
        ms = sorted(it["members"], key=lambda x: not x["suggested"])
        for a, b in (ms[0]["segs"] if ms else []):
            warm(ms[0]["key"], a, b)
        for x in ms[1:]:
            warm(x["key"], *x["segs"][0])
    return dict(total=len(rs), items=items)


def decide_repeat(rid, keep_keys, action="apply"):
    d = DATA; r = d.repeats[rid]
    with LOCK:
        d.rcon.execute("DELETE FROM review_files WHERE grp=?", (rid,)); d.rcon.execute("DELETE FROM review_groups WHERE id=?", (rid,))
        d.decided.pop(rid, None)
        if action == "undo" and r["auto"]:
            d.rcon.commit(); d.auto_repeats(); return
        if action != "undo":
            if action == "keepall":
                d.rcon.executemany("INSERT OR REPLACE INTO review_files VALUES(?,?,?,?,?,?)",
                                   [(f["path"], "keep", None, "you", rid, now()) for k in r["keys"] for f in d.byk[k]])
            elif action not in ("skip", "choose"):
                rows = []
                for rec in r["recs"]:
                    k = rec["key"]; fs = d.byk[k]
                    rows.append((fs[0]["path"], "keep" if k in keep_keys else "delete", None, "you", rid, now()))
                    rows += [(f["path"], "delete", None, "you", rid, now()) for f in fs[1:]]
                    rows += [(f["path"], "delete", None, "you", rid, now()) for ck in rec["copies"] for f in d.byk[ck]]
                d.rcon.executemany("INSERT OR REPLACE INTO review_files VALUES(?,?,?,?,?,?)", rows)
            d.rcon.execute("INSERT OR REPLACE INTO review_groups VALUES(?,?,?,?)", (rid, action, "you", now()))
            d.decided[rid] = (action, "you")
        d.rcon.commit()


BULK = (("archived", "Already in your archive"), ("duplicate", "Duplicate copies"), ("junk", "Junk, caches, installers"))


def summary():
    d = DATA; bulk = []
    for b, title in BULK:
        rs = sorted([(w, v[0], v[1]) for (bb, w), v in d.reasons.items() if bb == b], key=lambda x: -x[2])
        bulk.append(dict(bucket=b, title=title, n=sum(r[1] for r in rs), size=sum(r[2] for r in rs), approved=bool(d.bulk.get(b)), reasons=rs[:6]))
    R = cfg()["review"]; und = [g for gid, g in d.groups.items() if gid not in d.decided]
    auto_keep = [g for g in und if g["p"] >= R["sure_keep"]]; auto_del = [g for g in und if g["p"] <= R["sure_delete"]]
    dec = Counter(); decs = Counter()
    for gid, (a, s) in d.decided.items():
        if gid in d.groups:
            dec[a] += 1; decs[a] += d.groups[gid]["size"]
    st = lambda r: d.decided.get(r["id"], (None,))[0]
    rep_todo = [r for r in d.repeats.values() if st(r) in (None, "choose")]; rep_auto = [r for r in d.repeats.values() if st(r) == "auto"]
    dels = {p.lower(): s for p, s in d.rcon.execute("SELECT path, source FROM review_files WHERE grp LIKE 'repeat:%' AND action='delete'")}
    rep_freed = auto_freed = 0
    for r in d.repeats.values():
        for k in r["keys"]:
            for f in d.byk[k]:
                s = dels.get(f["path"].lower())
                if s == "auto": auto_freed += f["size"]
                elif s: rep_freed += f["size"]
    return dict(totals=d.tot, bulk=bulk, groups=len(d.groups), decided=sum(1 for g in d.decided if g in d.groups), decided_by=dict(dec),
                decided_size=dict(decs), repeats=dict(todo=len(rep_todo), todo_save=sum(r["save"] for r in rep_todo), total=len(d.repeats),
                                                      freed=rep_freed, auto=len(rep_auto), auto_freed=auto_freed),
                todo_size=sum(g["size"] for g in und), todo=len(und), n_labels=d.n_labels, model_ready=d.model_ready, cv=d.cv,
                auto=dict(keep=[len(auto_keep), sum(g["size"] for g in auto_keep)], delete=[len(auto_del), sum(g["size"] for g in auto_del)]),
                gen=datetime.datetime.now().strftime("%H:%M"))


def queue(mode, offset=0, limit=20):
    d = DATA; R = cfg()["review"]; gs = list(d.groups.values())
    if mode == "decided":
        gs = sorted([g for g in gs if g["id"] in d.decided], key=lambda g: d.decided[g["id"]][0])
    else:
        gs = [g for g in gs if g["id"] not in d.decided]
        if mode == "uncertain": gs.sort(key=lambda g: -(g["size"] * (1 - abs(g["p"] - 0.5) * 2) + 1))
        elif mode == "auto-keep": gs = sorted([g for g in gs if g["p"] >= R["sure_keep"]], key=lambda g: -g["size"])
        elif mode == "auto-delete": gs = sorted([g for g in gs if g["p"] <= R["sure_delete"]], key=lambda g: -g["size"])
        elif mode == "sample-auto":
            import random
            gs = [g for g in gs if g["p"] >= R["sure_keep"] or g["p"] <= R["sure_delete"]]; random.shuffle(gs)
        else: gs.sort(key=lambda g: -g["size"])
    items = [group_card(g["id"]) for g in gs[offset:offset + limit]]
    for it in (items if limit <= 12 else []):
        for k, a, b, _ in it["segs"][:4]:
            warm(k, a, b)
    return dict(total=len(gs), items=items)


def group_files(gid):
    d = DATA; g = d.groups[gid]; out = []
    fa = {p.lower(): (a, t, gr) for p, a, t, gr in d.rcon.execute("SELECT path, action, trim, grp FROM review_files")}
    for f in sorted(g["files"], key=lambda f: -f["size"]):
        k = f["sha"]; c = d.clips.get(k); m = d.media.get(k) or {}; th = d.thumbs.get(k); rec = fa.get(f["path"].lower())
        out.append(dict(path=f["path"], name=os.path.basename(f["path"]), size=f["size"], kind=f["kind"], bucket=f["bucket"], why=f["why"], key=k,
                        thumb=thumb_url(th[len(th) // 2][1]) if th else None, dur=m.get("dur"), faces=m.get("faces"),
                        clip=dict(verdict=c["verdict"], why=c["why"], cut=c["cut"], save=c["save"], score=c["score"], good=good_parts(d.con, k),
                                  sprite=thumb_url(c["sprite"]), tiles=c["tiles"]) if c else None,
                        action=rec[0] if rec else None, repeat=(rec[2] or "").startswith("repeat:") if rec else None, in_repeats=k in d.rep_of))
    return out[:400]


def timeline(key):
    return [[r[0], r[1], r[2]] for r in DATA.con.execute("SELECT t, score, dead FROM samples WHERE key=? ORDER BY t", (key,))] if has(DATA.con, "samples") else []


def decide(gid, action, source="you"):
    d = DATA; g = d.groups[gid]
    with LOCK:
        if action == "undo":
            d.rcon.execute("DELETE FROM review_groups WHERE id=?", (gid,)); d.rcon.execute("DELETE FROM review_files WHERE grp=?", (gid,))
            d.decided.pop(gid, None)
        else:
            d.rcon.execute("INSERT OR REPLACE INTO review_groups VALUES(?,?,?,?)", (gid, action, source, now()))
            # a per-clip choice from Repeats is more specific than this folder-level one, so it stands
            in_rep = {p.lower() for (p,) in d.rcon.execute("SELECT path FROM review_files WHERE grp LIKE 'repeat:%' AND (source='you' OR action='delete')")}
            rows = []
            for f in g["files"]:
                if f["path"].lower() in in_rep:
                    continue
                c = d.clips.get(f["sha"]); trim = None; a = action
                if action == "trim" and f["kind"] == "video" and c and c["verdict"] == "trim": trim = json.dumps(c["keep"])
                if action == "best" and f["kind"] == "video" and c:
                    trim = json.dumps([[x, y] for x, y, _ in c["hl"]]) if c["hl"] else None
                    if not c["hl"]: a = "delete" if c["verdict"] == "junk" else "keep"
                if action in ("trim", "best") and f["kind"] != "video": a = "keep"
                if action == "trim" and trim is None: a = "keep"
                rows.append((f["path"], a, trim, source, gid, now()))
            d.rcon.execute("DELETE FROM review_files WHERE grp=?", (gid,))
            d.rcon.executemany("INSERT OR REPLACE INTO review_files VALUES(?,?,?,?,?,?)", rows)
            d.decided[gid] = (action, source)
        d.rcon.commit()


def decide_file(gid, path, action):
    with LOCK:
        if action == "undo":
            DATA.rcon.execute("DELETE FROM review_files WHERE path=?", (path,))
        else:
            DATA.rcon.execute("INSERT OR REPLACE INTO review_files VALUES(?,?,?,?,?,?)", (path, action, None, "you", gid, now()))
        DATA.rcon.commit()


def export_csv():
    p = wpath("export", "choices.csv"); os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f); w.writerow(["path", "action", "keep_ranges_seconds", "decided_by", "group", "when"])
        for r in DATA.rcon.execute("SELECT path, action, trim, source, grp, ts FROM review_files ORDER BY path"):
            w.writerow(r)
        for b, a in DATA.rcon.execute("SELECT bucket, approved FROM review_bulk"):
            w.writerow([f"[bucket] {b}", "approved" if a else "not approved", "", "you", "", ""])
    return p


def src_path(key):
    r = DATA.con.execute("SELECT path FROM files INDEXED BY ix_sha WHERE sha256=? AND side='src' AND present=1 LIMIT 1", (key,)).fetchone()
    return r[0] if r else None


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", extra=None):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, default=str).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)

    def remote(self):
        return self.client_address[0] not in ("127.0.0.1", "::1")

    def allowed(self, q=None):
        if not self.remote():
            return True
        if q and PHONE_KEY and secrets.compare_digest(q.get("k", ""), PHONE_KEY):
            return True
        m = re.search(r"(?:^|;\s*)rk=([^;]+)", self.headers.get("Cookie") or "")
        return bool(PHONE_KEY and m and secrets.compare_digest(m.group(1), PHONE_KEY))

    def page(self, mobile, cookie=False):
        with open(os.path.join(WEB, "mobile.html" if mobile else "review.html"), "rb") as f:
            body = f.read()
        extra = {"Set-Cookie": f"rk={PHONE_KEY}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax"} if cookie else None
        return self.send(200, body, "text/html; charset=utf-8", extra)

    def do_GET(self):
        u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/api/hello":   # lets the phone app find this computer; says nothing about your files
            import platform
            return self.send(200, {"app": "reelsift", "version": __version__, "name": platform.node(), "lan": bool(PHONE_KEY)})
        if not self.allowed(q):
            return self.send(403, b"Use the link shown on your computer.", "text/plain")
        ua = self.headers.get("User-Agent") or ""
        mobile_ua = "Mobi" in ua or "ReelsiftApp" in ua
        try:
            if u.path in ("/", "/m") and PHONE_KEY and q.get("k") == PHONE_KEY:
                return self.page(u.path == "/m" or mobile_ua, cookie=True)
            if u.path == "/" and not cfg_sources():
                return self.send(302, b"", "text/plain", {"Location": "/folders"})     # first visit: pick folders
            if u.path == "/folders":
                with open(os.path.join(WEB, "folders.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            if u.path == "/api/folders":
                from . import app
                t = app.tree()
                return self.send(200, {"tree": t["folders"], "at": t["at"], "drives": t["drives"], "counting": t["counting"],
                                       **app.chosen(), "toml": cfg()["library"]["sources"]})
            if u.path == "/api/scan":
                from . import app
                st = app.scan_status()
                if st["result"] and st["result"].get("ok") and st["result"].get("at", 0) > DATA_AT[0]:
                    reload_data()           # the scan finished: show what it found
                return self.send(200, {**st, "summary": summary()})
            if u.path == "/api/compress":
                from . import app, lend
                return self.send(200, {"hub": app.hub_joined(), "asked": app.compress_asked(), **app.compress_status(),
                                       "kept": app.kept_summary(max_age=5), "lan_rule": lend.rule_there()})
            if u.path in ("/", "/m", "/desktop"):
                return self.page(u.path == "/m" or (u.path == "/" and mobile_ua))
            if u.path == "/clip":
                p = src_path(q["key"])
                if not p:
                    return self.send(404, {})
                c = make_clip(p, q["key"], float(q["a"]), float(q["b"]))
                return self.stream(c) if c else self.send(500, {"error": "could not make a preview (is ffmpeg installed?)"})
            if u.path == "/people":
                with open(os.path.join(WEB, "people.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            if u.path == "/api/people":
                from . import names
                return self.send(200, names.listing(int(q.get("min_files", 1))))
            if u.path == "/api/summary": return self.send(200, summary())
            if u.path == "/api/queue": return self.send(200, queue(q.get("mode", "uncertain"), int(q.get("offset", 0)), int(q.get("limit", 20))))
            if u.path == "/api/group": return self.send(200, group_files(q["id"]))
            if u.path == "/api/days": return self.send(200, days_queue(int(q.get("offset", 0)), int(q.get("limit", 6))))
            if u.path == "/api/repeats": return self.send(200, repeats_queue(q.get("mode", "todo"), int(q.get("offset", 0)), int(q.get("limit", 10))))
            if u.path == "/api/timeline": return self.send(200, timeline(q["key"]))
            if u.path == "/api/bulkfiles":
                return self.send(200, DATA.con.execute("SELECT path, size, reason, ref FROM files WHERE side='src' AND present=1 AND bucket=? "
                                                       "ORDER BY size DESC LIMIT 200", (q["bucket"],)).fetchall())
            if u.path.startswith("/t/"):
                root = os.path.realpath(thumbs_dir())
                p = os.path.realpath(os.path.join(workdir(), *unquote(u.path[3:]).split("/")))
                if not p.startswith(root + os.sep):
                    return self.send(403, {})
                with open(p, "rb") as f:
                    return self.send(200, f.read(), "image/jpeg")
            if u.path in ("/video", "/open"):
                p = src_path(q["key"])
                if not p:
                    return self.send(404, {})
                if u.path == "/open":
                    if self.remote():
                        return self.send(200, {"ok": False})
                    open_file(p); return self.send(200, {"ok": True})
                return self.stream(p)
        except Exception as e:
            return self.send(500, {"error": f"{type(e).__name__}: {e}"})
        self.send(404, {})

    def stream(self, path):
        size = os.path.getsize(path); rng = self.headers.get("Range"); start, end = 0, size - 1
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1): start = int(m.group(1))
                if m.group(2): end = min(int(m.group(2)), size - 1)
                elif not m.group(1): start = size - int(m.group(2) or 0)
            end = min(end, start + 8 * 1024 * 1024 - 1)
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "video/mp4"); self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start); left = end - start + 1
                while left > 0:
                    b = f.read(min(1 << 20, left))
                    if not b:
                        break
                    self.wfile.write(b); left -= len(b)
        except (ConnectionError, OSError):
            pass

    def do_POST(self):
        global DATA
        if not self.allowed():
            return self.send(403, {})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
        u = urlparse(self.path).path
        try:
            if u == "/api/decide":
                decide(body["id"], body["action"]); DATA.train(); export_csv()
                return self.send(200, {"summary": summary(), "card": group_card(body["id"])})
            if u == "/api/repeat":
                decide_repeat(body["id"], set(body.get("keep") or []), body.get("action", "apply")); export_csv()
                return self.send(200, {"summary": summary(), "card": repeat_card(body["id"])})
            if u == "/api/decide_file":
                decide_file(body["id"], body["path"], body["action"]); export_csv(); return self.send(200, {"ok": True})
            if u == "/api/bulk":
                with LOCK:
                    DATA.rcon.execute("INSERT OR REPLACE INTO review_bulk VALUES(?,?,?)", (body["bucket"], 1 if body["approve"] else 0, now()))
                    DATA.rcon.commit(); DATA.bulk[body["bucket"]] = 1 if body["approve"] else 0
                export_csv(); return self.send(200, summary())
            if u == "/api/accept_auto":
                R = cfg()["review"]; side = body["side"]; n = 0
                for gid, g in list(DATA.groups.items()):
                    if gid not in DATA.decided and ((side == "keep" and g["p"] >= R["sure_keep"]) or (side == "delete" and g["p"] <= R["sure_delete"])):
                        decide(gid, side, source="model"); n += 1
                export_csv(); return self.send(200, {"n": n, "summary": summary()})
            if u == "/api/upload/have":
                from . import devices
                return self.send(200, {"need": devices.upload_needed(body.get("device", ""), body.get("files", [])),
                                      "folders": list(cfg()["devices"]["phone_folders"]) + ["Uploads"]})
            if u == "/api/person_name":
                from . import names
                names.set_name(int(body["id"]), body.get("name")); return self.send(200, {"ok": True})
            if u == "/api/face_not":
                from . import names
                names.not_this(int(body["face"])); return self.send(200, {"ok": True})
            if u == "/api/reload":
                reload_data(); return self.send(200, summary())
            if u == "/api/folders":
                from . import app
                return self.send(200, app.save_chosen(body.get("folders") or [], body.get("skip") or []))
            if u == "/api/folders/refresh":
                from . import app
                app.refresh_tree(); return self.send(200, {"ok": True})
            if u == "/api/lan/allow":
                from . import lend
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    return self.send(403, {"error": "Only on this computer: Windows asks its admin."})
                ok, msg = lend.allow()
                return self.send(200, {"ok": ok, "message": msg})
            if u == "/api/compress":
                from . import app
                if body.get("do") == "stop":
                    app.stop_compress()
                elif app.hub_joined():
                    app.ask_compress()      # the hub decides what's worth it and where it runs; an admin approves
                else:
                    app.start_compress()
                return self.send(200, {"hub": app.hub_joined(), "asked": app.compress_asked(), **app.compress_status()})
            if u == "/api/scan":
                from . import app
                if body.get("do") == "stop":
                    app.stop_scan()
                elif not cfg_sources():
                    return self.send(400, {"error": "Add a folder first."})
                else:
                    app.start_scan()
                return self.send(200, app.scan_status())
        except Exception as e:
            return self.send(500, {"error": f"{type(e).__name__}: {e}"})
        self.send(404, {})


def _do_put(self):
    """The phone app uploads one file per PUT /api/upload?device=..&rel=..&mtime=.. (body = the file)."""
    if not self.allowed(): return self.send(403, {})
    u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
    if u.path != "/api/upload":
        return self.send(404, {})
    try:
        from . import devices
        size = int(self.headers.get("Content-Length", -1))
        if size < 0:
            return self.send(411, {"error": "Content-Length needed"})
        dst = devices.receive_upload(q.get("device", ""), q.get("rel", ""), size, int(q["mtime"]) if q.get("mtime") else None, self.rfile)
        return self.send(200, {"ok": True, "saved": os.path.basename(dst)})
    except Exception as e:
        return self.send(500, {"error": f"{type(e).__name__}: {e}"})


H.do_PUT = _do_put


def phone_key():
    kp = wpath("phone_key.txt")
    if not os.path.exists(kp):
        with open(kp, "w") as f:
            f.write(secrets.token_urlsafe(9))
    return open(kp).read().strip()


def cfg_sources():
    from .config import sources
    return sources()


def reload_data():
    global DATA
    DATA = Data(); DATA_AT[0] = time.time(); GOOD_CACHE.clear(); REEL_CACHE.clear()


def serve(phone=False, open_browser=True, port=None, lan=False, background=False):
    """phone/lan: open to the home network too (with the phone key). background: started by `reelsift web` (no
    console): records its pid so it can be stopped, and leaves quietly when a page is already running."""
    global DATA, PHONE_KEY
    port = int(port or cfg()["review"]["port"]); host = cfg()["review"]["host"]
    if background:
        from . import app
        if app.page_answers():
            print("Reelsift's page is already running."); return
        app.page_started(bool(phone or lan))
    print("loading the catalog ...")
    DATA = Data(); DATA_AT[0] = time.time()
    for _ in range(2):
        threading.Thread(target=_warm_worker, daemon=True).start()
    print(f"{len(DATA.groups):,} folders and {len(DATA.repeats):,} repeat sets to review.  http://127.0.0.1:{port}   (Ctrl+C to stop)")
    if phone or lan:
        PHONE_KEY = phone_key(); host = "0.0.0.0"
        print(f"\n  Phone (same Wi-Fi):  http://{lan_ip()}:{port}/?k={PHONE_KEY}")
        print(f"  Phone app: tap Find my computer, then enter the key  {PHONE_KEY}\n")
    if phone:
        keep_awake(True)
    srv = ThreadingHTTPServer((host, port), H)
    if open_browser:
        webbrowser.open(f"http://127.0.0.1:{port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        keep_awake(False)
