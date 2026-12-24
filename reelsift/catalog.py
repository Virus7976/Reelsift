"""The catalog: one incremental index of every file in your sources (and archive).

Read-only for your files. Re-running only looks at what changed: a file whose size and modified time are the
same is never read again. Everything is keyed by SHA-256, so a file that moves keeps its analysis.

Buckets every source file ends up in:
  keep       unique, worth keeping                 decide     needs a look (big movie rips, previews ...)
  archived   identical file already in archive     duplicate  identical copy kept elsewhere in sources
  junk       caches, installers, temp files        system     operating system / programs / app data
"""
from __future__ import annotations

import csv
import hashlib
import os
import re
import sqlite3
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .config import cfg
from .util import catalog_db, log, norm, now, review_db, wpath, WINDOWS, MAC

QUICK_BYTES = 64 * 1024
CHUNK = 4 * 1024 * 1024
ARCHIVE_SMALL = 1024 * 1024   # archive files under 1 MB are only fingerprinted if the name matches too

KIND: dict[str, str] = {}
for _k, _exts in {
    "video": ".mp4 .mov .avi .mkv .wmv .m4v .mts .m2ts .3gp .mpg .mpeg .webm .insv .360 .vob .flv .lrv",
    "photo": ".jpg .jpeg .png .heic .heif .gif .bmp .tif .tiff .cr2 .cr3 .nef .arw .dng .raf .orf .rw2 .webp .avif",
    "audio": ".mp3 .m4a .wav .flac .aac .wma .ogg .opus .aiff .aup3",
    "doc": ".pdf .doc .docx .xls .xlsx .ppt .pptx .txt .odt .ods .odp .rtf .csv .md .pages .numbers .key .epub",
    "archive": ".zip .7z .rar .tar .gz .iso .img .dmg",
    "project": ".drp .prproj .aep .veg .fcpbundle .kdenlive .blend .psd .xcf .afphoto .procreate",
}.items():
    for _e in _exts.split():
        KIND[_e] = _k

# Built-in rules: regex on the lower-case path with forward slashes.
BUILTIN_JUNK = [
    (r"/davinci ?resolve/(proxymedia|cacheclip|optimizedmedia|render ?cache)/", "DaVinci Resolve cache (rebuilds itself)"),
    (r"\.dvcc$", "DaVinci Resolve cache file"),
    (r"/(media cache files|media cache|peak files)/", "Premiere / After Effects cache"),
    (r"/render files/|/analysis files/|/transcoded media/", "Final Cut cache (rebuilds itself)"),
    (r"/capcut/user data/cache/", "CapCut cache"),
    (r"(^|/)(thumbs\.db|desktop\.ini|\.ds_store)$", "Thumbnail / folder settings file"),
    (r"(^|/)\._[^/]+$", "macOS resource-fork file"),
    (r"\.(lnk|tmp|crdownload|part|partial)$", "Shortcut / temp / unfinished download"),
    (r"\.thm$", "Camera thumbnail"),
    (r"\.(exe|msi|msix|appx|dmg|pkg|deb|rpm|apk)$", "Installer (can be downloaded again)"),
    (r"/(cache|caches|\.cache|cachestorage|code cache|gpucache|shadercache)/", "App cache"),
    (r"/node_modules/|/__pycache__/|/\.git/objects/|/\.gradle/", "Developer cache (rebuilds itself)"),
]
BUILTIN_DECIDE = [
    (r"/torrents?/", "Downloaded movie / TV"),
    (r"\b(1080p|720p|2160p)\b.*(webrip|web-dl|bluray|x26[45])", "Downloaded movie / TV"),
    (r"/steamapps/|/saved games/|/\.minecraft/", "Game files"),
    (r"\.lrv$", "Low-res camera preview (the full file is usually kept too)"),
    (r"/takeout-\d{8}t\d+z-[^/]*\.zip$", "Google Takeout zip (check against the extracted copy)"),
]


def system_prefixes() -> tuple[str, ...]:
    if WINDOWS:
        return ("c:/windows/", "c:/program files", "c:/programdata/", "c:/$", "c:/recovery/", "c:/perflogs/",
                "c:/config.msi/", "c:/pagefile.sys", "c:/hiberfil.sys", "c:/swapfile.sys")
    if MAC:
        return ("/system/", "/library/", "/applications/", "/private/", "/usr/", "/bin/", "/sbin/", "/opt/")
    return ("/usr/", "/bin/", "/sbin/", "/lib", "/etc/", "/var/", "/proc/", "/sys/", "/dev/", "/run/", "/snap/", "/boot/", "/opt/")


APPDATA_RX = re.compile(r"/appdata/|/library/(application support|caches|containers)/|/\.local/share/|/\.config/|/\.cache/")


def is_system(lp: str) -> bool:
    return lp.startswith(system_prefixes())


def is_appdata(lp: str) -> bool:
    return bool(APPDATA_RX.search(lp))


def excluded(path: str, root: str | None) -> str | None:
    """'system' / 'appdata' for operating-system and program files, judged only below the source folder you chose:
    a source that is itself inside such a place (say, a folder in AppData) is still scanned."""
    lp = norm(path); rl = norm(root or "").rstrip("/") + "/"
    rel = lp[len(rl) - 1:] if root and lp.startswith(rl) else lp
    if is_system(lp) and not is_system(rl):
        return "system"
    if is_appdata(rel):
        return "appdata"
    return None


def rules(kind: str) -> list[tuple[re.Pattern, str]]:
    r = cfg()["rules"]
    own = [(re.compile(x["pattern"]), x.get("reason") or f"Your {kind} rule") for x in r.get(kind, []) if x.get("pattern")]
    builtin = {"junk": BUILTIN_JUNK, "decide": BUILTIN_DECIDE}.get(kind, []) if r.get("use_builtin", True) else []
    return own + [(re.compile(p), w) for p, w in builtin]


_JUNK_CACHE = None


def is_junk(lp: str) -> bool:
    """Junk that isn't worth even a checksum (installers still get one: they may be in the archive)."""
    global _JUNK_CACHE
    if _JUNK_CACHE is None:
        _JUNK_CACHE = [rx for rx, _ in rules("junk") if "exe|msi" not in rx.pattern]
    return any(rx.search(lp) for rx in _JUNK_CACHE)


def db() -> sqlite3.Connection:
    con = sqlite3.connect(catalog_db(), timeout=300)
    con.execute("PRAGMA journal_mode=WAL"); con.execute("PRAGMA synchronous=NORMAL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS files(
      path TEXT PRIMARY KEY COLLATE NOCASE,
      side TEXT, root TEXT, size INTEGER, mtime REAL, ext TEXT, name TEXT COLLATE NOCASE,
      present INTEGER DEFAULT 1, scan_id INTEGER, quick TEXT, sha256 TEXT,
      bucket TEXT, kind TEXT, reason TEXT, ref TEXT);
    CREATE INDEX IF NOT EXISTS ix_size ON files(size);
    CREATE INDEX IF NOT EXISTS ix_name_size ON files(name, size);
    CREATE INDEX IF NOT EXISTS ix_sha ON files(sha256);
    CREATE INDEX IF NOT EXISTS ix_side ON files(side, present);
    CREATE TABLE IF NOT EXISTS scans(id INTEGER PRIMARY KEY, side TEXT, root TEXT, started TEXT, finished TEXT,
      files INTEGER, errors INTEGER);
    """)
    return con


def write_retry(con, sql, rows, tries=30):
    for i in range(tries):
        try:
            con.executemany(sql, rows); con.commit(); return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or i == tries - 1:
                raise
            con.rollback(); time.sleep(10)


# ---------------------------------------------------------------- scan
def walk(root: str, skip: set[str], errors: list[int], skip_paths: set[str] = frozenset()):
    """skip: folder names left out anywhere; skip_paths: whole folders left out (normcased, as app.skipped)."""
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            errors[0] += 1; continue
        with it:
            for e in it:
                try:
                    if e.is_symlink():
                        continue
                    st = e.stat(follow_symlinks=False)
                    if getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if e.name.lower() not in skip and not (skip_paths and os.path.normcase(e.path) in skip_paths):
                            stack.append(e.path)
                    else:
                        yield e.path, st.st_size, st.st_mtime, e.name
                except OSError:
                    errors[0] += 1


def scan(side: str = "src") -> None:
    """side 'src' = your sources, 'arc' = the archive."""
    from .config import expand, sources
    lib = cfg()["library"]
    roots = [expand(r) for r in (sources() if side == "src" else lib["archive"])]
    if not roots:
        if side == "src":
            raise SystemExit("No sources set. Add folders to [library] sources in reelsift.toml (reelsift init), or import a device: reelsift import")
        return
    skip = {s.lower() for s in cfg()["scan"]["skip_dirs"]}
    from .app import chosen
    skip_paths = {os.path.normcase(os.path.abspath(p)).rstrip("\\/") for p in chosen()["skip"]} if side == "src" else set()
    con = db()
    for root in roots:
        if not os.path.exists(root):
            log(f"skip {root}: not reachable"); continue
        sid = con.execute("INSERT INTO scans(side,root,started) VALUES(?,?,?)", (side, root, now())).lastrowid
        con.commit(); log(f"scan {root} ...")
        n = 0; batch = []; errors = [0]
        sql = """INSERT INTO files(path,side,root,size,mtime,ext,name,present,scan_id) VALUES(?,?,?,?,?,?,?,1,?)
                 ON CONFLICT(path) DO UPDATE SET present=1, scan_id=excluded.scan_id, side=excluded.side, root=excluded.root,
                   quick = CASE WHEN files.size=excluded.size AND files.mtime=excluded.mtime THEN files.quick ELSE NULL END,
                   sha256= CASE WHEN files.size=excluded.size AND files.mtime=excluded.mtime THEN files.sha256 ELSE NULL END,
                   size=excluded.size, mtime=excluded.mtime"""
        for p, sz, mt, nm in walk(root, skip, errors, skip_paths):
            batch.append((p, side, root, sz, round(mt, 2), os.path.splitext(nm)[1].lower(), nm, sid)); n += 1
            if len(batch) >= 20000:
                con.executemany(sql, batch); con.commit(); batch.clear()
                if n % 100000 == 0:
                    log(f"  {root} {n:,} files")
        con.executemany(sql, batch)
        gone = con.execute("UPDATE files SET present=0 WHERE root=? AND side=? AND scan_id<>?", (root, side, sid)).rowcount
        con.execute("UPDATE scans SET finished=?, files=?, errors=? WHERE id=?", (now(), n, errors[0], sid))
        con.commit()
        log(f"scan {root} done: {n:,} files, {errors[0]} unreadable, {gone:,} no longer there")


# ---------------------------------------------------------------- checksums
def quick_hash(path: str, size: int) -> str:
    h = hashlib.sha256(); h.update(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(QUICK_BYTES))
        if size > 2 * QUICK_BYTES:
            f.seek(size - QUICK_BYTES); h.update(f.read(QUICK_BYTES))
    return h.hexdigest()[:32]


def both_hashes(path: str, size: int) -> tuple[str, str]:
    """One read -> (quick fingerprint identical to quick_hash, full SHA-256)."""
    h = hashlib.sha256(); q = hashlib.sha256(); q.update(str(size).encode())
    head = None; tail = b""
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            if head is None:
                head = b[:QUICK_BYTES]
            h.update(b); tail = (tail + b)[-QUICK_BYTES:]
    q.update(head or b"")
    if size > 2 * QUICK_BYTES:
        q.update(tail)
    return q.hexdigest()[:32], h.hexdigest()


def full_hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def _pool(con, rows, fn, sql, label, workers):
    """Run fn over (path, size) rows in threads; fn returns a tuple of column values for `sql` (path goes last)."""
    tot = sum(r[1] for r in rows); done = 0; bdone = 0; t0 = time.time(); pending = []
    ncols = sql.count("?") - 1

    def work(r):
        try:
            return fn(r)
        except OSError:
            return ("ERR",) * ncols
    with ThreadPoolExecutor(workers) as ex:
        for res, r in zip(ex.map(work, rows), rows):
            pending.append(tuple(res) + (r[0],))
            done += 1; bdone += r[1]
            if len(pending) >= 500 or done == len(rows):
                write_retry(con, sql, pending); pending.clear()
            if done % 5000 == 0 or done == len(rows):
                el = time.time() - t0; rate = bdone / max(el, 1e-6)
                log(f"  {label}: {done:,}/{len(rows):,} files, {bdone / 1e9:,.1f}/{tot / 1e9:,.1f} GB, "
                    f"{rate / 1e6:.0f} MB/s, ~{(tot - bdone) / max(rate, 1) / 60:.0f} min left")


def hash_sources() -> None:
    con = db()
    rows = [(p, s) for p, s, root in con.execute(
        "SELECT path, size, root FROM files WHERE side='src' AND present=1 AND sha256 IS NULL AND size>0")
        if not (excluded(p, root) or is_junk(norm(p)))]
    rows.sort(key=lambda r: r[0].lower())
    log(f"checksums: {len(rows):,} files ({sum(r[1] for r in rows) / 1e9:,.1f} GB) to read")
    if rows:
        _pool(con, rows, lambda r: both_hashes(r[0], r[1]), "UPDATE files SET quick=?, sha256=? WHERE path=?",
              "checksums", int(cfg()["scan"]["hash_workers"]))


def hash_archive() -> None:
    """Archive files that could be copies of a source file: quick fingerprint first, full checksum only on a match."""
    con = db()
    con.execute("DROP TABLE IF EXISTS cand")
    con.execute("CREATE TEMP TABLE cand(path TEXT PRIMARY KEY COLLATE NOCASE)")
    con.execute("""INSERT INTO cand SELECT g.path FROM files g WHERE g.side='arc' AND g.present=1 AND g.size>0 AND EXISTS
                   (SELECT 1 FROM files f WHERE f.side='src' AND f.present=1 AND f.sha256 IS NOT NULL AND f.sha256<>'ERR'
                    AND f.size=g.size AND (g.size>=? OR f.name=g.name))""", (ARCHIVE_SMALL,))
    rows = con.execute("SELECT f.path, f.size FROM cand JOIN files f USING(path) WHERE f.quick IS NULL ORDER BY f.path").fetchall()
    if rows:
        log(f"archive: {len(rows):,} files need a quick fingerprint")
        _pool(con, rows, lambda r: (quick_hash(r[0], r[1]),), "UPDATE files SET quick=? WHERE path=?", "archive quick", 8)
    rows = con.execute("""SELECT g.path, g.size FROM cand JOIN files g USING(path) WHERE g.sha256 IS NULL AND g.quick<>'ERR'
                          AND EXISTS (SELECT 1 FROM files f WHERE f.side='src' AND f.size=g.size AND f.quick=g.quick)
                          ORDER BY g.path""").fetchall()
    if rows:
        log(f"archive: {len(rows):,} files need a full checksum")
        _pool(con, rows, lambda r: (full_hash(r[0]),), "UPDATE files SET sha256=? WHERE path=?", "archive checksums", 4)


# ---------------------------------------------------------------- classify
def keeper_score(p: str):
    lp = norm(p); r = cfg()["rules"]
    s = 10 * sum(w in lp for w in r["prefer_words"]) - 10 * sum(w in lp for w in r["avoid_words"])
    return (s, -len(lp))


def media_rules(con, arc_by_sha, src_by_sha) -> dict:
    """Findings from the media index, keyed by SHA-256 -> (bucket, reason, ref). Empty without AI analysis."""
    out = {}
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='media'").fetchone():
        return out
    info = {r[0]: r[1:] for r in con.execute(
        "SELECT key, path, kind, error, duration, width, height, coalesce(vbitrate, bitrate), make, n_faces, black_frac FROM media")}

    def where(k):
        if k.startswith("arc:"):
            return "arc", k[4:]
        if k in arc_by_sha:
            return "arc", arc_by_sha[k]
        ps = src_by_sha.get(k)
        return ("src", ps[0]) if ps else (None, info.get(k, (None,))[0])

    def quality(k):
        p, kind, err, d, w, h, br, make, nf, black = info[k]
        return ((w or 0) * (h or 0), 0 if (make or "") == "edited/exported" else 1, br or 0,
                0 if (p or "").lower().endswith(".lrv") else 1)
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='similar'").fetchone():
        for a, b, kind, score in con.execute("SELECT a, b, kind, score FROM similar"):
            if a not in info or b not in info:
                continue
            lo, hi = sorted((a, b), key=quality)
            if lo.startswith("arc:"):
                continue
            side, ref = where(hi)
            what = "footage" if kind == "video" else "picture"
            if side == "arc":
                out[lo] = ("archived", f"Same {what} already in your archive in equal or better quality", ref)
            elif side == "src":
                out.setdefault(lo, ("duplicate", f"Same {what}, lower-quality copy (re-encode / preview / resize)", ref))
    for k, (p, kind, err, d, w, h, br, make, nf, black) in info.items():
        if k.startswith("arc:") or k in out:
            continue
        if err:
            out[k] = ("decide", "Broken / unplayable file", None)
        elif kind == "video" and black is not None and black >= 0.8:
            out[k] = ("decide", "Video is mostly black (pocket / lens cap?)", None)
        elif kind == "video" and d is not None and d < 3 and not nf:
            out[k] = ("decide", "Very short clip (under 3 s) with nobody in it", None)
    return out


def classify() -> None:
    con = db()
    junk, decide, keep = rules("junk"), rules("decide"), rules("keep")
    arc_by_sha = dict(con.execute("SELECT sha256, min(path) FROM files WHERE side='arc' AND present=1 AND sha256 IS NOT NULL "
                                  "AND sha256<>'ERR' GROUP BY sha256"))
    src_by_sha: dict[str, list[str]] = {}
    for sha, p in con.execute("SELECT sha256, path FROM files WHERE side='src' AND present=1 AND sha256 IS NOT NULL AND sha256<>'ERR'"):
        src_by_sha.setdefault(sha, []).append(p)
    keeper = {sha: max(ps, key=keeper_score) for sha, ps in src_by_sha.items() if len(ps) > 1}
    arc_namesize = {r[0] for r in con.execute("SELECT lower(name)||'|'||size FROM files WHERE side='arc' AND present=1")}
    review = {}
    if os.path.exists(review_db()):
        rc = sqlite3.connect(review_db(), timeout=60)
        try:
            review = {p.lower(): (a, t, s) for p, a, t, s in rc.execute("SELECT path, action, trim, source FROM review_files")}
        except sqlite3.OperationalError:
            pass
        rc.close()
    mrule = media_rules(con, arc_by_sha, src_by_sha)
    min_dup = int(cfg()["scan"]["min_dup_size_kb"]) * 1024
    rows = con.execute("SELECT path, size, ext, sha256, name, root FROM files WHERE side='src' AND present=1").fetchall()
    log(f"sorting {len(rows):,} files ({len(mrule):,} findings from the footage)")
    upd = []
    for p, size, ext, sha, name, root in rows:
        lp = norm(p); kind = KIND.get(ext, "other"); ref = None; b = why = None; forced = False; ex = excluded(p, root)
        for rx, w in keep:
            if rx.search(lp):
                b, why, forced = "keep", w, True; break
        if not b and ex == "system":
            b, why = "system", "Operating system / installed programs"
        if not b:
            for rx, w in junk:
                if rx.search(lp):
                    b, why = "junk", w; break
        if not b and sha and sha != "ERR" and sha in arc_by_sha:
            b, why, ref = "archived", "Identical file already in your archive", arc_by_sha[sha]
        if not b and sha in keeper and keeper[sha].lower() != p.lower():
            b, why, ref = "duplicate", "Identical copy kept elsewhere", keeper[sha]
        if not b:
            for rx, w in decide:
                if rx.search(lp):
                    b, why = "decide", w; break
        if not b and ex == "appdata":
            b, why = "system", "App settings / caches"
        if not b and size < min_dup and f"{name.lower()}|{size}" in arc_namesize:
            b, why = "archived", "Small file with the same name and size in your archive"
        if not b:
            b, why = "keep", "Unique"
        if b in ("keep", "decide") and not forced and sha in mrule:
            b, why, r2 = mrule[sha]; ref = r2 or ref
        rv = review.get(p.lower())
        if rv and b != "system":
            a, trim, src = rv
            who = "Your choice" if src == "you" else ("Handled automatically" if src == "auto" else "Suggestion you accepted")
            if a == "delete":
                b, why = "junk", who
            elif a in ("keep", "trim", "best"):
                b, why = "keep", who + (" (keeping only the chosen parts)" if trim else "")
        upd.append((b, kind, why, ref, p))
    con.executemany("UPDATE files SET bucket=?, kind=?, reason=?, ref=? WHERE path=?", upd); con.commit()
    for b, n, s in con.execute("SELECT bucket, count(*), sum(size) FROM files WHERE side='src' AND present=1 "
                               "GROUP BY bucket ORDER BY sum(size) DESC"):
        log(f"  {b:10} {n:>10,} files {s / 1e9:>9,.1f} GB")


def status() -> None:
    con = db()
    for side, n, gb, q, s in con.execute("SELECT side, count(*), sum(size)/1e9, sum(quick IS NOT NULL), "
                                         "sum(sha256 IS NOT NULL) FROM files WHERE present=1 GROUP BY side"):
        print(f"{'sources' if side == 'src' else 'archive'}: {n:,} files, {gb or 0:,.1f} GB, {s:,} checksummed")
    for b, n, s in con.execute("SELECT bucket, count(*), sum(size) FROM files WHERE side='src' AND present=1 AND bucket IS NOT NULL "
                               "GROUP BY bucket ORDER BY sum(size) DESC"):
        print(f"  {b:10} {n:>10,} files {s / 1e9:>9,.1f} GB")


def export() -> str:
    """Write every source file with its bucket and your choice to <workdir>/export/plan.csv."""
    con = db(); out = wpath("export", "plan.csv"); os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f); w.writerow(["path", "size_bytes", "kind", "bucket", "reason", "same_as"])
        for r in con.execute("SELECT path, size, kind, bucket, reason, ref FROM files WHERE side='src' AND present=1 ORDER BY path"):
            w.writerow(r)
    log(f"plan written: {out}")
    return out
