"""The last step, and the only one that changes anything: move what you chose to drop into a holding folder.

Nothing is deleted. Files are moved (same folder structure) into the folder you name, and every move is logged
so `reelsift tidy --undo` puts each one back. Empty the holding folder yourself once you are happy.

Moved: files you (or the automatic copy handling) marked to drop, plus the bulk buckets you approved
(already in your archive / duplicates / junk). A file whose kept copy is missing is never moved.
"""
from __future__ import annotations

import csv
import os
import shutil
import sqlite3

from .config import expand
from .util import catalog_db, human, log, now, review_db, wpath

UNDO = "tidy-undo.csv"


def plan():
    con = sqlite3.connect(catalog_db()); rc = sqlite3.connect(review_db())
    files = {p.lower(): (p, size, bucket, ref) for p, size, bucket, ref in
             con.execute("SELECT path, size, bucket, ref FROM files WHERE side='src' AND present=1")}
    approved = {b for b, a in rc.execute("SELECT bucket, approved FROM review_bulk") if a}
    chosen = {p.lower(): a for p, a in rc.execute("SELECT path, action FROM review_files")}
    out = []
    for lp, (p, size, bucket, ref) in files.items():
        a = chosen.get(lp)
        if a in ("keep", "trim", "best"):
            continue
        why = "your choice" if a == "delete" else (f"approved: {bucket}" if bucket in approved and bucket in ("archived", "duplicate", "junk") else None)
        if not why:
            continue
        if bucket in ("archived", "duplicate") and a != "delete" and not (ref and os.path.exists(ref)):
            continue   # the copy we would rely on isn't there: leave it
        out.append((p, size, why))
    return out


def run(dest: str | None, apply: bool):
    items = plan()
    print(f"{len(items):,} files, {human(sum(s for _, s, _ in items))} would be moved")
    for p, s, w in sorted(items, key=lambda x: -x[1])[:15]:
        print(f"  {human(s):>9}  {w:<22} {p}")
    if not apply:
        print("\nNothing moved. Run again with --to FOLDER --apply to move them (undo with --undo).")
        return
    if not dest:
        raise SystemExit("--to FOLDER is needed with --apply")
    dest = expand(dest); os.makedirs(dest, exist_ok=True); undo = wpath(UNDO); moved = 0
    with open(undo, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        for p, s, why in items:
            drive, rest = os.path.splitdrive(p)
            target = os.path.join(dest, drive.replace(":", "").strip("\\/"), rest.lstrip("\\/"))
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.move(p, target); w.writerow([now(), p, target]); moved += 1
            except OSError as e:
                log(f"could not move {p}: {e}")
    log(f"moved {moved:,} files into {dest}. Undo: reelsift tidy --undo")


def undo():
    path = wpath(UNDO)
    if not os.path.exists(path):
        print("nothing to undo"); return
    rows = list(csv.reader(open(path, encoding="utf-8"))); back = 0; left = []
    for ts, src, target in reversed(rows):
        try:
            if os.path.exists(target) and not os.path.exists(src):
                os.makedirs(os.path.dirname(src), exist_ok=True); shutil.move(target, src); back += 1
            else:
                left.append([ts, src, target])
        except OSError:
            left.append([ts, src, target])
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(reversed(left))
    log(f"put back {back:,} files" + (f"; {len(left)} could not be (see {path})" if left else ""))
