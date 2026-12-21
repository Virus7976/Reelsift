"""Names for the people Reelsift finds.

`media.people()` groups faces into recurring people. This module puts names on those groups:

* **Known people.** A folder with one sub-folder per person (`[people] known = "~/Reelsift/People"`), each holding a
  few photos of that person. Every face in them is learned. A group that clearly matches one person gets the name.
  `reelsift people --from-digikam` fills that folder from the faces you already named in digiKam.
* **The People page** in the review app. Each unnamed group is shown once with its faces and a guess. You type a
  name (or "stranger"), and every file with that person gets it. A face in the wrong group can be taken out.

Names live in the catalog (people.name). Re-running a scan keeps them: `media.people()` matches the new groups to
the old ones by their average face.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3

import numpy as np

from .config import cfg, expand
from .util import catalog_db, log, now

PHOTO_EXT = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff")


def known_root() -> str:
    return expand(cfg()["people"]["known"])


def schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS known_faces(path TEXT, name TEXT, mtime REAL, emb BLOB, PRIMARY KEY(path));
    CREATE TABLE IF NOT EXISTS face_not(face INTEGER, person_name TEXT, at TEXT, PRIMARY KEY(face, person_name));
    """)
    cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    for col, typ in (("guess", "TEXT"), ("guess_score", "REAL"), ("named_by", "TEXT")):
        if col not in cols:
            con.execute(f"ALTER TABLE people ADD COLUMN {col} {typ}")


def learn_known(faces_model=None) -> int:
    """Embed every face in the known-people folder (only new or changed photos). Returns how many people."""
    root = known_root()
    if not os.path.isdir(root):
        return 0
    from . import media
    media.need_ai()
    con = sqlite3.connect(catalog_db(), timeout=600); media.schema(con); schema(con)
    have = {p: m for p, m in con.execute("SELECT path, mtime FROM known_faces")}
    seen = set(); fm = faces_model
    for person in sorted(os.listdir(root)):
        d = os.path.join(root, person)
        if not os.path.isdir(d) or person.startswith("."):
            continue
        for fn in os.listdir(d):
            p = os.path.join(d, fn)
            if not fn.lower().endswith(PHOTO_EXT):
                continue
            seen.add(p); mt = round(os.path.getmtime(p), 2)
            if have.get(p) == mt:
                continue
            fm = fm or media.Faces()
            try:
                rgb = media.photo_load(p)
                found = fm.detect(rgb) if rgb is not None else []
            except Exception as e:
                log(f"people: could not read {p}: {e}"); found = []
            # A known-person photo should show that person biggest: take the largest face.
            if found:
                box, score, kps = max(found, key=lambda f: (f[0][2] - f[0][0]) * (f[0][3] - f[0][1]))
                emb, _ = fm.embed(rgb, kps)
                con.execute("INSERT OR REPLACE INTO known_faces VALUES(?,?,?,?)", (p, person, mt, emb.astype(np.float32).tobytes()))
            else:
                con.execute("INSERT OR REPLACE INTO known_faces VALUES(?,?,?,NULL)", (p, person, mt))
    gone = [p for p in have if p not in seen]
    con.executemany("DELETE FROM known_faces WHERE path=?", [(p,) for p in gone])
    con.commit()
    n = con.execute("SELECT count(DISTINCT name) FROM known_faces WHERE emb IS NOT NULL").fetchone()[0]
    con.close()
    return n


def suggest() -> None:
    """Guess a name for every unnamed group from the known people; take it outright when it is clear."""
    P = cfg()["people"]
    con = sqlite3.connect(catalog_db(), timeout=600); schema(con)
    known = [(n, np.frombuffer(e, np.float32)) for n, e in con.execute("SELECT name, emb FROM known_faces WHERE emb IS NOT NULL")]
    if not known:
        con.close(); return
    names = sorted({n for n, _ in known})
    K = np.stack([e for _, e in known]); who = np.array([n for n, _ in known])
    nots = {}
    for face, nm in con.execute("SELECT f.person, n.person_name FROM face_not n JOIN faces f ON f.id=n.face WHERE f.person IS NOT NULL"):
        nots.setdefault(face, set()).add(nm)
    auto = 0
    for pid, name, by in con.execute("SELECT id, name, named_by FROM people").fetchall():
        E = [np.frombuffer(e, np.float16).astype(np.float32) for (e,) in
             con.execute("SELECT emb FROM faces WHERE person=? ORDER BY score DESC LIMIT 40", (pid,))]
        if not E:
            continue
        S = np.stack(E) @ K.T
        # per person: mean of the 3 closest known faces, then the median over this group's faces
        per = np.array([np.median(np.sort(S[:, who == n], axis=1)[:, -3:].mean(1)) for n in names])
        for n in nots.get(pid, ()):
            if n in names:
                per[names.index(n)] = -1
        order = np.argsort(-per); top = float(per[order[0]]); second = float(per[order[1]]) if len(order) > 1 else -1
        guess = names[order[0]] if top >= P["guess_at"] and top - second >= P["margin"] else None
        con.execute("UPDATE people SET guess=?, guess_score=? WHERE id=?", (guess, round(top, 3), pid))
        if guess and not name and top >= P["sure_at"] and len(E) >= 2:
            con.execute("UPDATE people SET name=?, named_by='known' WHERE id=?", (guess, pid)); auto += 1
    con.commit(); con.close()
    if auto:
        log(f"people: {auto} groups named from your known-people folder")


def run() -> None:
    """After media.people(): learn the known folder, then guess names."""
    n = learn_known()
    if n:
        log(f"people: {n} known people learned from {known_root()}")
    suggest()


# ---------------------------------------------------------------- the People page
def listing(min_files: int = 1) -> list[dict]:
    con = sqlite3.connect(f"file:{catalog_db()}?mode=ro", uri=True, timeout=60)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
        if "guess" not in cols:
            con.close(); con = sqlite3.connect(catalog_db(), timeout=60); schema(con); con.commit()
        out = []
        for pid, name, nf, nfile, cover, guess, gs, by in con.execute(
                "SELECT id, name, n_faces, n_files, cover, guess, guess_score, named_by FROM people WHERE n_files>=? "
                "ORDER BY (name IS NOT NULL), n_files DESC", (min_files,)):
            crops = [dict(id=i, crop=c) for i, c in con.execute(
                "SELECT id, crop FROM faces WHERE person=? AND crop IS NOT NULL ORDER BY score DESC LIMIT 12", (pid,))]
            out.append(dict(id=pid, name=name, faces=nf, files=nfile, cover=cover, guess=guess, guess_score=gs,
                            named_by=by, crops=crops))
        return out
    finally:
        con.close()


def set_name(pid: int, name: str | None) -> None:
    """name '' = a stranger (kept out of file names); None = forget the name."""
    con = sqlite3.connect(catalog_db(), timeout=60); schema(con)
    con.execute("UPDATE people SET name=?, named_by=? WHERE id=?", (name, "you" if name is not None else None, pid))
    con.commit(); con.close()


def not_this(face_id: int) -> None:
    """This face is not the person its group is named after: take it out and remember."""
    con = sqlite3.connect(catalog_db(), timeout=60); schema(con)
    r = con.execute("SELECT p.name FROM faces f JOIN people p ON p.id=f.person WHERE f.id=?", (face_id,)).fetchone()
    if r and r[0]:
        con.execute("INSERT OR IGNORE INTO face_not VALUES(?,?,?)", (face_id, r[0], now()))
    con.execute("UPDATE faces SET person=NULL WHERE id=?", (face_id,))
    con.commit(); con.close()


def names_for(key: str, con=None) -> list[str]:
    """Named people in one file (strangers left out), most faces first."""
    own = con is None
    con = con or sqlite3.connect(f"file:{catalog_db()}?mode=ro", uri=True, timeout=60)
    try:
        return [n for (n,) in con.execute(
            "SELECT p.name FROM faces f JOIN people p ON p.id=f.person WHERE f.key=? AND p.name IS NOT NULL AND p.name<>'' "
            "GROUP BY p.name ORDER BY count(*) DESC", (key,))]
    except sqlite3.OperationalError:
        return []
    finally:
        if own:
            con.close()


# ---------------------------------------------------------------- digiKam
def from_digikam(db_path: str, per_person: int = 40) -> None:
    """Fill the known-people folder from digiKam: crop each named face region (up to per_person a person)."""
    from . import media
    media.need_ai()
    import cv2
    root = known_root(); os.makedirs(root, exist_ok=True)
    con = sqlite3.connect(f"file:{expand(db_path)}?mode=ro", uri=True)
    # Face rectangles are image tag properties named tagRegion; the tag is the person.
    rows = con.execute("""
        SELECT t.name, al.albumRoot, al.relativePath, i.name, i.fileSize, p.value
        FROM ImageTagProperties p
        JOIN Tags t ON t.id = p.tagid
        JOIN Images i ON i.id = p.imageid
        JOIN Albums al ON al.id = i.album
        WHERE p.property = 'tagRegion' AND t.name NOT IN ('Unknown', 'Unconfirmed', 'Ignored')
        ORDER BY t.name, i.id DESC""").fetchall()
    roots = {}
    for rid, ident, spec in con.execute("SELECT id, identifier, specificPath FROM AlbumRoots"):
        m = re.search(r"mountpath=([^&]+)", ident or "")
        if m:
            roots[rid] = m.group(1)
        elif os.name == "nt" and spec.startswith("/") and not re.match(r"^/[A-Za-z]:", spec):
            roots[rid] = os.environ.get("SystemDrive", "C:") + spec
        else:
            roots[rid] = spec.lstrip("/") if re.match(r"^/[A-Za-z]:", spec) else spec
    con.close()
    moved: dict | None = None   # (name, size) -> path, built once if digiKam's paths are out of date

    def find(root_id, rel, fname, size):
        nonlocal moved
        path = os.path.normpath(roots[root_id].rstrip("/") + "/" + rel.strip("/") + "/" + fname)
        if os.path.isfile(path):
            return path
        if moved is None:   # the photos were moved since digiKam last looked: find them by name and size
            log("people: some of digiKam's paths are out of date; looking for those photos by name and size (one pass) ...")
            moved = {}
            for r in set(roots.values()):
                for d, _, fs in os.walk(r):
                    for f in fs:
                        if f.lower().endswith(PHOTO_EXT):
                            try:
                                moved.setdefault((f.lower(), os.path.getsize(os.path.join(d, f))), os.path.join(d, f))
                            except OSError:
                                pass
        return moved.get((fname.lower(), size))

    done = {}
    for name, root_id, rel, fname, size, region in rows:
        if done.get(name, 0) >= per_person or root_id not in roots:
            continue
        m = re.search(r'x="(\d+)"\s+y="(\d+)"\s+width="(\d+)"\s+height="(\d+)"', region or "")
        path = find(root_id, rel, fname, size) if m else None
        if not path:
            continue
        x, y, w, h = map(int, m.groups())
        rgb = media.photo_load(path)
        if rgb is None:
            continue
        pad = int(0.6 * max(w, h)); H, W = rgb.shape[:2]
        crop = rgb[max(0, y - pad):min(H, y + h + pad), max(0, x - pad):min(W, x + w + pad)]
        if crop.size == 0:
            continue
        d = os.path.join(root, name); os.makedirs(d, exist_ok=True)
        out = os.path.join(d, "digikam_" + hashlib.md5(f"{path}|{x}|{y}".encode()).hexdigest()[:12] + ".jpg")   # same name every run
        if not os.path.exists(out):
            ok, buf = cv2.imencode(".jpg", cv2.cvtColor(crop, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 92])
            if ok:
                buf.tofile(out)
        done[name] = done.get(name, 0) + 1
    log(f"people: {sum(done.values())} face crops from digiKam for {len(done)} people in {root}")
    for n, c in sorted(done.items()):
        log(f"   {n}: {c}")
