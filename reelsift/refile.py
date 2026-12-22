"""Bring files already filed up to date: the name your settings would give them now, and their metadata.

  reelsift refile --plan    show what would be renamed (changes nothing)
  reelsift refile           rename and write metadata

Useful after `reelsift describe` has run (or `[compress] name` changed): files compressed before that keep plain
names like 2022-12-01_GX043441.mp4 until refiled. Only files Reelsift itself put in the output folder are touched,
they are renamed inside that folder, an existing file is never overwritten, and nothing is ever deleted. The log
(compress.db) and the index follow each file.
"""
from __future__ import annotations

import json
import os
import sqlite3

from .config import cfg
from .util import catalog_db, day_of, log


def say(*a):
    log(*a, file="compress.log")


def _inside(path: str, root: str) -> bool:
    p, r = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(root))
    return p.startswith(r.rstrip("\\/") + os.sep)


def jobs(con) -> list[dict]:
    """Every file Reelsift filed that is still in the output folder, as a job the namer understands."""
    from . import compress, describe as dsc
    root = compress.out_root()
    rows = con.execute("SELECT sha, src, out, status, meta FROM done WHERE status IN ('done','copied','merged') "
                       "AND out IS NOT NULL AND sha NOT LIKE 'hdr:%'").fetchall()
    cc = sqlite3.connect(f"file:{catalog_db()}?mode=ro", uri=True, timeout=300) if os.path.exists(catalog_db()) else None
    has_media = bool(cc and cc.execute("SELECT 1 FROM sqlite_master WHERE name='media'").fetchone())
    out, seen = [], set()
    for sha, src, dst, status, meta in rows:
        if dst in seen or not dst or not _inside(dst, root) or not os.path.exists(dst):
            continue
        seen.add(dst)
        try:
            rec = json.loads(meta) if meta else {}
        except ValueError:
            rec = {}
        day = rec.get("date")
        if not day and cc is not None:
            created = cc.execute("SELECT created FROM media WHERE key=?", (sha,)).fetchone() if has_media else None
            mt = cc.execute("SELECT mtime FROM files WHERE sha256=? LIMIT 1", (sha,)).fetchone()
            day = day_of(created[0] if created else None, mt[0] if mt else None)
        kind = rec.get("kind") or ("photo" if status == "copied" and not dst.lower().endswith((".mp4", ".mov", ".mkv"))
                                   else "video")
        job = dict(path=src, sha=sha, kind=kind, day=day or "0000-00-00", out=dst, rec=rec,
                   keep=rec.get("kept_parts"), gps=rec.get("gps"), duration=rec.get("duration"))
        job["info"] = dsc.info(sha, cc) if cc is not None else {}
        job["described"] = bool(cc is not None and dsc.ready(sha, cc))
        out.append(job)
    if cc is not None:
        cc.close()
    compress.shoot_subjects(out)
    return out


def target(job: dict, root: str, claimed: set) -> str:
    """Where the current settings put this file. Its own path if that is already right; otherwise a free name
    (next take, or _2, _3 ...) that no other file - on disk or earlier in this run - holds."""
    from . import filing
    ext = os.path.splitext(job["out"])[1]
    with_take = "{take}" in cfg()["compress"]["name"]
    take, n = 1, 2
    base = filing.render(job, 1)
    rel = base
    while True:
        p = os.path.join(root, rel + ext)
        key = os.path.normcase(os.path.abspath(p))
        if key == os.path.normcase(os.path.abspath(job["out"])):
            return job["out"]
        if key not in claimed and not os.path.exists(p):
            return p
        if with_take:
            take += 1; rel = filing.render(job, take)
        else:
            rel = f"{base}_{n}"; n += 1


def run(plan: bool = False) -> dict:
    from . import compress, filing
    con = compress.logdb()
    root = compress.out_root()
    if not os.path.isdir(root):
        raise SystemExit(f"the output folder {root} is not reachable")
    waits = filing.uses_description() and cfg()["describe"]["enabled"]
    todo = jobs(con)
    claimed = {os.path.normcase(os.path.abspath(j["out"])) for j in todo}
    renamed = same = waiting = failed = tagged = 0
    for j in todo:
        if waits and not j["described"]:
            waiting += 1
            continue
        claimed.discard(os.path.normcase(os.path.abspath(j["out"])))
        new = target(j, root, claimed)
        claimed.add(os.path.normcase(os.path.abspath(new)))
        if plan:
            if new != j["out"]:
                print(f"  {os.path.relpath(j['out'], root)}\n    -> {os.path.relpath(new, root)}")
                renamed += 1
            else:
                same += 1
            continue
        try:
            if new != j["out"]:
                os.makedirs(os.path.dirname(new), exist_ok=True)
                if os.path.exists(new):   # appeared since we looked: never overwrite
                    raise OSError(f"{new} already exists")
                os.rename(j["out"], new)
                renamed += 1
                say(f"refiled: {os.path.relpath(j['out'], root)} -> {os.path.relpath(new, root)}")
            else:
                same += 1
            rec = filing.meta_record(j, new)
            rec.update({k: v for k, v in (j["rec"] or {}).items() if k not in rec and k != "file"})
            if filing.write_metadata(new, rec):
                tagged += 1
            con.execute("UPDATE done SET out=?, meta=? WHERE out=?", (new, json.dumps(rec, ensure_ascii=False), j["out"]))
            con.commit()
        except Exception as e:
            failed += 1
            say(f"refile FAILED for {j['out']}: {str(e)[:200]}")
    if plan:
        print(f"{renamed} would be renamed, {same} already right, {waiting} wait for `reelsift describe`")
    else:
        compress.write_index(con)
        say(f"refile: {renamed} renamed, {same} already right, {tagged} got metadata, {waiting} wait for describe, "
            f"{failed} failed")
    return dict(renamed=renamed, same=same, waiting=waiting, failed=failed, tagged=tagged)


def subjects_report() -> None:
    """`reelsift subjects`: the list files are named from, what is in use, and any subject that names the shot."""
    from . import subjects
    listed = subjects.allowed(cfg()["describe"].get("subjects"))
    print("Subjects files are named from" + (" (your list):" if cfg()["describe"].get("subjects") else " (the standing list):"))
    print("  " + ", ".join(listed))
    if not os.path.exists(catalog_db()):
        return
    con = sqlite3.connect(f"file:{catalog_db()}?mode=ro", uri=True, timeout=60)
    try:
        data = [json.loads(d) for (d,) in con.execute("SELECT data FROM described WHERE error IS NULL")]
    except sqlite3.OperationalError:
        data = []
    con.close()
    said = [d.get("subject_said") or d.get("subject") for d in data]   # what the model answered, before snapping
    rows = subjects.in_use(subjects.snap(s, listed) for s in said if s)
    if not rows:
        print("Nothing described yet: run `reelsift describe`.")
        return
    print(f"\nIn use ({len(said)} files described):")
    for r in rows:
        print(f"  {r['files']:6d}  {r['subject']}" + (f"   ({r['why']})" if r["why"] else ""))
    raw = subjects.in_use(said)
    odd = [r for r in raw if r["shot_like"]]
    if odd:
        print("\nWhat the model said that describes the shot rather than the job (snapped as above):")
        for r in odd[:20]:
            print(f"  {r['files']:6d}  {r['subject']}")
