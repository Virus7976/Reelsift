"""Shrink this computer's own videos when the media hub asks (the hub's plan, N9a).

The hub picks folders on this computer (from the folder list this sends it), and this computer does the rest:

1. **The look.** Walks those folders read-only and sends each video's size, date and ffprobe output. Nothing changes.
2. After the hub's owner approves the list, the hub hands out this computer's own videos one at a time. Each one is
   encoded into the worker's scratch folder with the hub's command. The new file's probe, frame counts and a full
   decode go to the hub, which checks them with its own rules.
3. Only when the hub says it is good: the new file is copied next to the original under a hidden name and read back,
   the original moves to `_media_holding` at the top of the drive the hub chose (the same drive, or another with room
   when this one is nearly full: then it is copied there and read back before it leaves), and the new file takes
   its place with the original's date. Originals are never deleted or written over here (copyback.py can, when the hub's owner
   chose that for a full computer).

**A journal** (local.db in the worker's folder) records each step before it is taken, with every path involved. After
a crash, power cut or restart the worker reads it before anything else and finishes the half-done step, or throws
away a half-made encode and starts that file again. Every step can be redone safely: a file is never missing,
doubled, or half-written.

Put back and Empty come from the hub too (an admin's press): put back returns the original and moves the shrunk
file to holding; empty deletes originals from holding, only those the hub was told about and only while the file
there still has the original's size.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time

from .util import NO_WINDOW, WINDOWS, find_tool, wpath

BATCH = 50                      # files per report during the look
BATCH_SEC = 20                  # ...or this often
PROBE_TIMEOUT = 120
TREE_DEPTH = 5
TREE_MAX = 40000
SHRUNK_DIR = "_shrunk"          # inside holding: shrunk files that were put back
SKIP_NAMES = {"windows", "program files", "program files (x86)", "programdata", "appdata", "$recycle.bin",
              "system volume information", "recovery", "perflogs", "msocache", "config.msi", "node_modules",
              "_media_holding", "$windows.~bt", "$windows.~ws", "$winreagent", "windows.old", "onedrivetemp",
              # Linux and macOS system folders (on the drive's root)
              "proc", "sys", "dev", "run", "usr", "bin", "sbin", "lib", "lib32", "lib64", "libx32", "etc", "var",
              "boot", "snap", "tmp", "lost+found", "opt", "srv", "system", "library", "applications", "private",
              "volumes", "cores"}
ROOT_ONLY = {"proc", "sys", "dev", "run", "usr", "bin", "sbin", "lib", "lib32", "lib64", "libx32", "etc", "var",
             "boot", "snap", "tmp", "opt", "srv", "system", "library", "applications", "private", "volumes", "cores"}


class Stop(Exception):
    """The hub took the job back, or the worker is stopping, before anything was touched."""


# ---------- paths ----------
def drive_of(path: str, drives: list[dict]) -> str:
    """The drive name (as the heartbeat names it: "D:" or a mount point) that holds `path`: the drive whose top
    folder is the longest start of the path."""
    p = os.path.normcase(os.path.abspath(path))
    best, best_len = "", -1
    for d in drives:
        top = os.path.normcase(root_of(d["name"])).rstrip("\\/")
        if (p == top or p.startswith(top + os.sep)) and len(top) > best_len:
            best, best_len = d["name"], len(top)
    if best:
        return best
    return os.path.splitdrive(os.path.abspath(path))[0].upper() if WINDOWS else "/"


def root_of(drive: str) -> str:
    return drive + "\\" if len(drive) == 2 and drive[1] == ":" else drive


def rel_on_drive(path: str, drive: str) -> str:
    return os.path.relpath(os.path.abspath(path), root_of(drive))


def free_name(path: str) -> str:
    """`path`, or "name (2).ext" ... when something is already there."""
    if not os.path.lexists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.lexists(f"{stem} ({n}){ext}"):
        n += 1
    return f"{stem} ({n}){ext}"


def free_bytes(path: str) -> int:
    while path and not os.path.exists(path):
        path = os.path.dirname(path)
    return shutil.disk_usage(path or ".").free


def same_device(a: str, b_dir: str) -> bool:
    while b_dir and not os.path.exists(b_dir):
        b_dir = os.path.dirname(b_dir)
    try:
        return os.stat(a).st_dev == os.stat(b_dir).st_dev
    except OSError:
        return False


def fsync_dir(path: str) -> None:
    if WINDOWS:
        return
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def sha256(path: str, alive=None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(8 * 1024 ** 2), b""):
            h.update(b)
            if alive:
                alive()
    return h.hexdigest()


def copy_checked(src: str, dst: str, alive=None) -> str:
    """Copy src to dst (which must not exist), flushed to disk and read back and compared, under a temporary name
    first: dst only ever appears whole. Returns the SHA-256."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.lexists(dst):
        raise FileExistsError(dst)
    tmp = dst + ".copy"
    _rm(tmp)                    # left by a copy that was cut off
    h = hashlib.sha256()
    try:
        with open(src, "rb") as fi, open(tmp, "xb") as fo:
            for b in iter(lambda: fi.read(8 * 1024 ** 2), b""):
                fo.write(b)
                h.update(b)
                if alive:
                    alive()
            fo.flush()
            os.fsync(fo.fileno())
        if sha256(tmp, alive) != h.hexdigest():
            raise OSError(f"the copy of {src} doesn't match it")
    except BaseException:
        _rm(tmp)
        raise
    os.rename(tmp, dst)
    fsync_dir(os.path.dirname(dst))
    return h.hexdigest()


def move_noclobber(src: str, dst: str) -> None:
    """Rename on one drive, never over an existing file."""
    if os.path.lexists(dst):
        raise FileExistsError(dst)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.rename(src, dst)
    fsync_dir(os.path.dirname(dst))
    fsync_dir(os.path.dirname(src))


def hidden_name(final: str) -> str:
    return os.path.join(os.path.dirname(final), "." + os.path.basename(final) + ".reelsift-part")


def _hide(path: str) -> None:
    if WINDOWS:
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(path, 0x02)      # hidden
        except Exception:  # noqa: BLE001 - only cosmetic
            pass


# ---------- the folder list ----------
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts", ".m2ts", ".mpg", ".mpeg", ".wmv", ".3gp", ".webm",
              ".flv", ".ts", ".vob", ".lrv", ".insv", ".360"}
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".tif", ".tiff", ".bmp", ".gif", ".dng", ".cr2",
              ".cr3", ".nef", ".arw", ".orf", ".rw2", ".raf", ".srw", ".avif"}


def folder_tree(drives: list[dict], skip_paths=(), alive=None) -> tuple[list[str], list[list[int]]]:
    """Folders on these drives, TREE_DEPTH deep, and each one's size: [bytes of everything under it, bytes of videos
    under it, number of videos, number of photos], counted all the way down. System and hidden folders are left
    out (and not counted). More than TREE_MAX folders: the biggest are kept."""
    skip = {os.path.normcase(os.path.abspath(p)) for p in skip_paths if p}
    found = []                                  # [path, depth, total, video, n videos, n photos]
    for d in drives:
        root = root_of(d["name"])
        # depth-first, children before their parent's sizes are known: (path, depth, index in found or -1, entered)
        stack = [(root, 0, -1, False)]
        parents = {}
        while stack:
            path, depth, idx, entered = stack.pop()
            if entered:                         # all of its children are counted: add it to its parent
                if idx >= 0 and parents.get(idx, -1) >= 0:
                    p = parents[idx]
                    for i in (2, 3, 4, 5):
                        found[p][i] += found[idx][i]
                continue
            stack.append((path, depth, idx, True))
            try:
                entries = list(os.scandir(path))
            except OSError:
                continue
            files_total = files_video = n_video = n_photo = 0
            for e in entries:
                try:
                    if e.is_file(follow_symlinks=False):
                        n = e.stat(follow_symlinks=False).st_size
                        files_total += n
                        ext = os.path.splitext(e.name)[1].lower()
                        if ext in VIDEO_EXTS:
                            files_video += n
                            n_video += 1
                        elif ext in PHOTO_EXTS:
                            n_photo += 1
                        continue
                    if not e.is_dir(follow_symlinks=False) or e.is_symlink() or _junction(e):
                        continue
                except OSError:
                    continue
                n = e.name.lower()
                if n.startswith((".", "$", "~")) or n in SKIP_NAMES and (depth == 0 or n not in ROOT_ONLY):
                    continue
                if os.path.normcase(e.path) in skip:
                    continue
                found.append([e.path, depth + 1, 0, 0, 0, 0])
                child = len(found) - 1
                parents[child] = idx
                stack.append((e.path, depth + 1, child, False))
            if idx >= 0:
                found[idx][2] += files_total
                found[idx][3] += files_video
                found[idx][4] += n_video
                found[idx][5] += n_photo
            if alive and len(found) % 2000 == 0:
                alive()
    shown = [f for f in found if f[1] <= TREE_DEPTH]
    if len(shown) > TREE_MAX:
        shown = sorted(shown, key=lambda f: -f[2])[:TREE_MAX]
    shown.sort(key=lambda f: f[0].lower())
    return [f[0] for f in shown], [f[2:6] for f in shown]


def _junction(e) -> bool:
    try:
        return bool(getattr(e, "is_junction", lambda: False)())
    except OSError:
        return True


# ---------- the look ----------
def walk_videos(folders, skip, exts, stopping=lambda: False):
    """Every video under the folders (no symlinks or junctions, nothing under a skipped folder)."""
    skip_n = {os.path.normcase(os.path.abspath(s)) for s in skip if os.path.isabs(s) or os.sep in s or "/" in s}
    skip_names = {s.lower() for s in skip if not (os.path.isabs(s) or os.sep in s or "/" in s)}
    exts = {e.lower() for e in exts}
    seen = set()
    for top in folders:
        stack = [top]
        while stack:
            if stopping():
                return
            path = stack.pop()
            try:
                entries = list(os.scandir(path))
            except OSError:
                continue
            for e in entries:
                try:
                    if e.is_symlink() or _junction(e):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if e.name.lower() in skip_names or e.name.lower().startswith("$") or \
                                os.path.normcase(e.path) in skip_n:
                            continue
                        stack.append(e.path)
                    elif os.path.splitext(e.name)[1].lower() in exts and not e.name.startswith("."):
                        key = os.path.normcase(e.path)
                        if key not in seen:
                            seen.add(key)
                            yield e.path, e.stat(follow_symlinks=False)
                except OSError:
                    continue


def probe(path: str) -> dict:
    r = subprocess.run([find_tool("ffprobe"), "-v", "error", "-of", "json", "-show_format", "-show_streams", path],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=PROBE_TIMEOUT,
                       stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "ffprobe failed").strip()[-300:])
    return json.loads(r.stdout)


def count_packets(path: str, timeout: float) -> int | None:
    r = subprocess.run([find_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-count_packets",
                        "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path],
                       capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    try:
        return int(r.stdout.strip().split(",")[0])
    except ValueError:
        return None


def frame_times(path: str, timeout: float) -> list[float] | None:
    """When each frame is shown, in seconds, in order. None when the file doesn't say it for every frame."""
    r = subprocess.run(_times_cmd(path), capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    return _times(r.stdout)


def _times_cmd(path: str) -> list[str]:
    return [find_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", path]


def _times(out: str) -> list[float] | None:
    try:
        return sorted(float(x.strip().strip(",")) for x in out.splitlines() if x.strip()) or None
    except ValueError:                      # "N/A"
        return None


def time_shift(src: str, new: str, timeout: float) -> float | None:
    """The most any frame of the new file is shown too early or too late, in milliseconds, compared with the original
    (both counted from their first frame). A file can have every frame and still stutter. None when it can't be told."""
    a, b = frame_times(src, timeout), frame_times(new, timeout)
    if not a or not b or len(a) != len(b):
        return None
    return round(max(abs((y - b[0]) - (x - a[0])) for x, y in zip(a, b)) * 1000, 2)


# ---------- the journal ----------
class Journal:
    """One row per file being shrunk, with the step reached and every path. Written (and flushed) before each step."""

    def __init__(self, path: str | None = None):
        self.path = path or wpath("local.db")
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS jobs (fid INTEGER PRIMARY KEY, job TEXT NOT NULL, step TEXT NOT NULL, "
                        "data TEXT NOT NULL DEFAULT '{}', at REAL)")
        self.lock = threading.Lock()

    def rows(self) -> list[dict]:
        with self.lock:
            return [{"fid": r[0], "job": json.loads(r[1]), "step": r[2], "data": json.loads(r[3])}
                    for r in self.db.execute("SELECT fid, job, step, data FROM jobs ORDER BY fid")]

    def set(self, fid: int, job: dict, step: str, data: dict) -> None:
        with self.lock:
            self.db.execute("INSERT INTO jobs(fid, job, step, data, at) VALUES (?,?,?,?,?) ON CONFLICT(fid) DO UPDATE "
                            "SET step=excluded.step, data=excluded.data, at=excluded.at",
                            (fid, json.dumps(job), step, json.dumps(data), time.time()))

    def drop(self, fid: int) -> None:
        with self.lock:
            self.db.execute("DELETE FROM jobs WHERE fid=?", (fid,))

    def close(self) -> None:
        self.db.close()


# ---------- the work ----------
class Local:
    """This computer's own videos, for a Worker (worker.py): `w` gives the hub, encoding, progress and stopping."""

    CRASH_AT = None             # tests: raise at this step, as if the power went

    def __init__(self, w, journal: Journal | None = None):
        from . import worker as wk
        self.w = w
        self.say, self.alive = wk.say, wk.alive
        self.journal = journal or Journal()
        self.asks: list = []
        self.tree_wanted = False

    def _crash(self, step: str) -> None:
        if self.CRASH_AT == step:
            raise SystemExit(f"test crash at {step}")

    # ---- the folder list
    def send_tree(self, drives: list[dict]) -> int:
        from .worker import scratch
        from .worker import alive
        folders, sizes = folder_tree(drives, skip_paths=[scratch(), wpath("")], alive=alive)
        code, r = self.w.hub.call("POST", "/api/v1/worker/local/tree", {"folders": folders, "sizes": sizes},
                                  timeout=300)
        if code == 200:
            self.tree_wanted = False
        return len(folders)

    # ---- the look
    def scan(self, job: dict, drives: list[dict]) -> None:
        rid = job["run_id"]
        self.say(f"looking at {', '.join(job['folders'])} for the hub (read-only)")
        batch, last, n = [], time.time(), 0

        def send(final=False):
            nonlocal batch, last
            if batch or final:
                code, r = self.w.hub.call("POST", job["files"], {"files": batch}, timeout=120)
                if code == 404:
                    raise Stop()
                if code != 200:
                    raise RuntimeError(f"the hub answered {code}: {r}")
            batch, last = [], time.time()

        if job.get("source") == "reelsift":    # what was kept in Reelsift's review, not every video there
            from .app import kept_videos
            self.say("the hub's look is Reelsift's kept videos")
            kept = kept_videos(job["folders"], [s for s in job["skip"] if os.path.isabs(s)])

            def videos():
                for p, _, _ in kept:
                    if self.w.stopping:
                        return
                    try:
                        yield p, os.stat(p)
                    except OSError:
                        continue
        else:
            def videos():
                yield from walk_videos(job["folders"], job["skip"], job["exts"], lambda: self.w.stopping)
        try:
            for path, st in videos():
                self.alive()
                item = {"path": path, "drive": drive_of(path, drives), "size": st.st_size, "mtime": st.st_mtime}
                try:
                    item["probe"] = probe(path)
                except Exception as e:  # noqa: BLE001 - an unreadable video: the hub shows it, nothing more
                    item["error"] = f"{type(e).__name__}: {e}"[:300]
                batch.append(item)
                n += 1
                if len(batch) >= BATCH or time.time() - last > BATCH_SEC:
                    send()
            if self.w.stopping:
                return                  # the hub hands the look out again; what was sent is kept
            send(final=True)
            self.w.hub.call("POST", job["done"], {})
            self.say(f"look done: {n} videos")
        except Stop:
            self.say("the hub cancelled the look")

    # ---- when each picture of an original is shown
    def times(self, job: dict, go_on=lambda: True) -> int:
        """The hub has copies of these videos that were never compared picture by picture. Reads when each picture of the
        original is shown and sends only that. Nothing here writes, moves or removes a video. How many were answered;
        what was not, the hub asks again."""
        n, files = 0, job["files"]
        for f in files:
            if not go_on():
                break
            body = self._times_of(f, go_on)
            if body is None:                    # a game started, paused, stopping: later again
                break
            code, r = self.w.hub.call("POST", job["result"].format(file_id=f["id"]), body, timeout=300)
            if code == 404 or (code == 200 and (r or {}).get("cancel")):
                self.say("the hub doesn't need the picture times any more")
                break
            if code != 200:                     # with a pause before the next try: never the same file over and over
                raise RuntimeError(f"the hub didn't take the picture times ({code})")
            n += 1
            self.w.now.progress(n / len(files) * 100, "times")
            self.alive(force=True)
        return n

    def _times_of(self, f: dict, go_on) -> dict | None:
        try:
            st = os.stat(f["path"])
        except OSError:
            return {"error": "the original isn't there any more"}
        if st.st_size != f["size"] or abs(st.st_mtime - float(f["mtime"] or 0)) > 2:
            return {"error": "the original changed since the list was made"}
        limit = time.time() + max(3600, float(f.get("duration") or 0) * 10)
        p = subprocess.Popen(_times_cmd(f["path"]), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        try:
            while True:
                try:
                    out, _ = p.communicate(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    if not go_on():
                        return None
                    if time.time() > limit:
                        return {"error": "reading the original took too long"}
                    self.alive()
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        t = _times(out) if p.returncode == 0 else None
        return {"times": [round(x * 1_000_000) for x in t]} if t else {"error": "the original doesn't say when its pictures are shown"}

    # ---- encodes
    def encode(self, job: dict, drives: list[dict]) -> None:
        fid, path = job["job_id"], job["path"]
        try:
            st = os.stat(path)
        except OSError:
            self.fail(job, "the file isn't there any more", changed=True); return
        if st.st_size != job["size"] or abs(st.st_mtime - float(job["mtime"] or 0)) > 2:
            self.fail(job, "the file changed since the look: left alone", changed=True); return
        from .worker import scratch
        sc = scratch()
        need = job["size"] + job["margin"]
        if free_bytes(sc) < need:
            self.fail(job, "not enough room to encode", space={"drive": drive_of(sc, drives), "need": need}); return
        guess = int(job["size"] * 0.7)          # the new file is staged next to the original: about this much
        if free_bytes(path) < guess + job["margin"]:
            self.fail(job, f"{job['drive']} is too full", space={"drive": job["drive"], "need": guess + job["margin"]})
            return
        tmp = os.path.join(sc, f"L{fid}-out{job['ext']}")
        self.journal.set(fid, job, "encoding", {"tmp": tmp})
        self.say(f"own video {fid}: {path} ({job.get('reason', '')}) with {job['encoder']}")
        _rm(tmp)
        self.w.encode(job, path, tmp)
        self._crash("encoded")
        self.check_and_place(job, tmp, drives)

    def check_and_place(self, job: dict, tmp: str, drives: list[dict]) -> None:
        fid, path = job["job_id"], job["path"]
        self.journal.set(fid, job, "checking", {"tmp": tmp})
        body = self.checks(job, path, tmp)
        code, r = self.w.hub.call("POST", job["check"], body, timeout=120)
        if code != 200:
            raise RuntimeError(f"the hub couldn't check it ({code})")
        if not r.get("ok"):
            self.say(f"own video {fid}: left as it is ({'; '.join(r.get('problems') or [])[:200]})")
            self._note(job, "skipped", "Left as it is: " + "; ".join(r.get("problems") or ["the copy wasn't good enough"]))
            self.journal.drop(fid)
            _rm(tmp)
            return
        self._crash("checked")
        self.journal.set(fid, job, "checked", {"tmp": tmp, "new_size": body["size"]})
        self.place(job, drives)

    def checks(self, job, path, tmp) -> dict:
        """What the hub needs to judge the new file: its probe, both frame counts, and a full decode."""
        dur = float(job.get("duration") or 0)
        limit = max(3600, dur * 10)
        self.w.progress(job["job_id"], 99, "check", url=job["progress"])
        try:
            op = probe(tmp)
        except Exception:  # noqa: BLE001 - the hub says it can't be read
            op = None
        done = {}

        def decode():
            cmd = [find_tool("ffmpeg"), "-nostdin", "-hide_banner", "-v", "error", "-hwaccel", "auto", "-i", tmp,
                   "-map", "0:v:0", "-progress", "pipe:1", "-nostats", "-f", "null", "-"]
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=limit,
                               stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
            frames = None
            for line in r.stdout.splitlines():
                if line.startswith("frame="):
                    try:
                        frames = int(line.split("=", 1)[1])
                    except ValueError:
                        pass
            done.update(rc=r.returncode, frames=frames, err=(r.stderr or "")[-500:])
            done["src"] = count_packets(path, limit)
            done["out"] = count_packets(tmp, limit)
            done["shift"] = time_shift(path, tmp, limit)

        t = threading.Thread(target=decode, daemon=True)
        t.start()
        last = 0.0
        while t.is_alive():
            self.alive()
            if time.time() - last > 15:
                self.w.progress(job["job_id"], 99, "check", url=job["progress"])
                last = time.time()
            t.join(1)
        return {"size": os.path.getsize(tmp), "probe": op, "src_packets": done.get("src"),
                "out_packets": done.get("out"), "decode_rc": done.get("rc", 1), "frames": done.get("frames"),
                "decode_err": done.get("err", ""), "shift_ms": done.get("shift")}

    def place(self, job: dict, drives: list[dict]) -> None:
        """After the hub's OK: stage the new file, move the original to holding, put the new file in its place.
        Each step is in the journal first, and each can be run again after a crash."""
        fid, path = job["job_id"], job["path"]
        row = next(r for r in self.journal.rows() if r["fid"] == fid)
        data = dict(row["data"])
        step = row["step"]
        alive = self.alive
        prog = lambda: self.w.progress(fid, 99, "move", url=job["progress"])   # noqa: E731

        if step == "checked":
            stem = os.path.splitext(path)[0]
            final = path if os.path.splitext(path)[1].lower() == job["ext"].lower() else free_name(stem + job["ext"])
            hold_root = os.path.join(root_of(job["holding_drive"]), job["holding_dir"])
            held = free_name(os.path.join(hold_root, rel_on_drive(path, job["drive"])))
            new_size = data["new_size"]
            cross = not same_device(path, hold_root) if os.path.exists(path) else job["holding_drive"] != job["drive"]
            # room: the new file goes next to the original first; a cross-drive holding needs room for the original
            # room: the new file goes next to the original first (both ways); originals going to another drive
            # need room there too. Not enough: nothing is touched, and the file waits until there is.
            if free_bytes(path) < new_size + job["margin"]:
                self.journal.drop(fid); _rm(data["tmp"])
                self.fail(job, f"{job['drive']} is too full", space={"drive": job["drive"], "need": new_size + job["margin"]})
                return
            if cross and free_bytes(hold_root) < job["size"] + job["margin"]:
                self.journal.drop(fid); _rm(data["tmp"])
                self.fail(job, f"{job['holding_drive']} is too full for the originals",
                          space={"drive": job["holding_drive"], "need": job["size"] + job["margin"]})
                return
            data.update(final=final, staged=hidden_name(final), held=held, cross=cross)
            step = "staging"
            self.journal.set(fid, job, step, data)

        if step == "staging":
            prog()
            if os.path.exists(data["staged"]):  # it got there before a crash (it only ever appears whole)
                data["new_sha"] = sha256(data["staged"], alive)
            elif same_device(data["tmp"], os.path.dirname(data["staged"])):
                os.rename(data["tmp"], data["staged"])
                fsync_dir(os.path.dirname(data["staged"]))
                data["new_sha"] = sha256(data["staged"], alive)
            else:
                data["new_sha"] = copy_checked(data["tmp"], data["staged"], alive)
            _hide(data["staged"])
            self._crash("staged")
            step = "staged"
            self.journal.set(fid, job, step, data)

        if step == "staged":
            step = "holding"
            self.journal.set(fid, job, step, data)

        if step == "holding":
            prog()
            path_there, held_there = os.path.exists(path), os.path.exists(data["held"])
            if not data["cross"]:
                if path_there and not held_there:
                    move_noclobber(path, data["held"])
                elif not held_there:
                    raise RuntimeError(f"neither {path} nor {data['held']} is there: stopped, nothing more done")
            else:
                if not held_there:
                    if not path_there:
                        raise RuntimeError(f"neither {path} nor {data['held']} is there: stopped, nothing more done")
                    data["orig_sha"] = copy_checked(path, data["held"], alive)
                    self.journal.set(fid, job, step, data)
                    self._crash("held_part")
                step = "held_copied"
                self.journal.set(fid, job, step, data)
            self._crash("held")
            if not data["cross"]:
                step = "held"
                self.journal.set(fid, job, step, data)

        if step == "held_copied":
            if os.path.exists(path):
                if not data.get("orig_sha"):
                    data["orig_sha"] = sha256(data["held"], alive)
                if sha256(path, alive) != data["orig_sha"] or sha256(data["held"], alive) != data["orig_sha"]:
                    raise RuntimeError(f"the copy of {path} in holding doesn't match it: stopped, nothing removed")
                os.remove(path)
                fsync_dir(os.path.dirname(path))
            self._crash("original_left")
            step = "held"
            self.journal.set(fid, job, step, data)

        if step == "held":
            if os.path.exists(data["staged"]) and not os.path.lexists(data["final"]):
                try:
                    st = os.stat(data["held"])
                    os.utime(data["staged"], (st.st_atime, st.st_mtime))       # keeps the original's date
                except OSError:
                    pass
                move_noclobber(data["staged"], data["final"])
                if WINDOWS:
                    try:
                        import ctypes
                        ctypes.windll.kernel32.SetFileAttributesW(data["final"], 0x80)     # normal (not hidden)
                    except Exception:  # noqa: BLE001
                        pass
            elif not os.path.exists(data["final"]):
                raise RuntimeError(f"the new file for {path} is missing: its original is safe in {data['held']}")
            self._crash("placed")
            step = "placed"
            self.journal.set(fid, job, step, data)

        if step == "placed":
            self.report_done(job, data)

    def report_done(self, job: dict, data: dict) -> bool:
        """Tell the hub where everything is. False when it isn't answering (the journal keeps it for next time)."""
        fid = job["job_id"]
        code, r = self.w.hub.call("POST", job["done"], {"new_path": data["final"], "new_size": data["new_size"],
                                                        "held": data["held"]}, timeout=60)
        if code not in (200, 409):      # 409: the hub doesn't know it as this computer's checked file; nothing to add
            return False
        self.journal.drop(fid)
        _rm(data.get("tmp"))
        self._note(job, "ok", before=job["size"], after=data["new_size"])
        self.say(f"own video {fid}: done, {job['size'] / 1e6:.0f} MB -> {data['new_size'] / 1e6:.0f} MB; "
                 f"original in {data['held']}" + ("" if code == 200 else f" (the hub said: {(r or {}).get('error')})"))
        return True

    def _note(self, job: dict, result: str, note: str = "", **kw) -> None:
        """For the tray icon on this computer (a finished step after a restart has no job in hand)."""
        now = getattr(self.w, "now", None)
        if now:
            now.done(result, note, job={"kind": "own", "name": os.path.basename(job["path"].replace("\\", "/"))}, **kw)

    def fail(self, job: dict, error: str, space: dict | None = None, changed: bool = False) -> None:
        self.say(f"own video {job['job_id']}: {error}")
        if not self.w.stopping:
            grew = error.startswith("NotSmaller")
            self._note(job, "skipped" if space or changed or grew else "failed",
                       "Left as it is: a copy wouldn't be smaller" if grew else error)
        body = {"error": error[:400]}
        if space:
            body["space"] = space
        if changed:
            body["changed"] = True
        self.w.hub.call("POST", job["fail"], body)

    # ---- after a crash
    def recover(self, drives: list[dict]) -> None:
        """Before anything else: finish (or throw away) what a crash, power cut or restart left half done."""
        for row in self.journal.rows():
            fid, job, step, data = row["fid"], row["job"], row["step"], row["data"]
            try:
                if step.startswith("t_"):       # a copy taking its original's place (copyback.py)
                    from .copyback import CopyBack
                    self.say(f"copy back of video {fid}: finishing what was cut off ({step})")
                    CopyBack(self).go_on(job)
                elif step in ("encoding", "checking"):
                    _rm(data.get("tmp"))        # a half-made (or unchecked) encode: done again from the start
                    self.journal.drop(fid)
                    self.say(f"own video {fid}: the worker stopped while encoding it; it'll be done again")
                    self.w.hub.call("POST", job["fail"], {"error": "the worker stopped while encoding it"})
                elif step == "checked" and not os.path.exists(data.get("tmp", "")) and \
                        not (data.get("staged") and os.path.exists(data["staged"])):
                    self.journal.drop(fid)
                    self.w.hub.call("POST", job["fail"], {"error": "the encoded file was lost before it was used"})
                else:
                    self.say(f"own video {fid}: finishing what was cut off ({step})")
                    self.place(job, drives)
            except Exception as e:  # noqa: BLE001 - leave it in the journal; tell the hub; try again next start
                msg = f"couldn't finish after a restart ({step}): {type(e).__name__}: {e}"
                self.say(f"own video {fid}: {msg}")
                self.w.problem = msg[:300]

    def pending(self) -> bool:
        return bool(self.journal.rows())

    # ---- put back and empty
    def do_asks(self, drives: list[dict]) -> None:
        asks, self.asks = self.asks, []
        for a in asks:
            if self.w.stopping:
                return
            try:
                if a["do"] not in ("put_back", "empty"):        # never guess what is meant with somebody's original
                    raise RuntimeError("this Reelsift doesn't know that request: nothing was done")
                extra = self.put_back(a, drives) if a["do"] == "put_back" else self.empty(a)
                self.w.hub.call("POST", f"/api/v1/worker/local/files/{a['id']}/asked", {"ok": True, **extra})
            except Exception as e:  # noqa: BLE001 - tell the hub; nothing more is done to that file
                self.say(f"own video {a['id']}: couldn't {a['do'].replace('_', ' ')}: {e}")
                self.w.hub.call("POST", f"/api/v1/worker/local/files/{a['id']}/asked",
                                {"ok": False, "error": f"{type(e).__name__}: {e}"[:400]})

    def put_back(self, a: dict, drives: list[dict]) -> dict:
        """The original back where it was; the shrunk file to holding (never deleted). Safe to run again."""
        path, new, held = a["path"], a.get("new_path") or a["path"], a["held"]
        hold_root = held[:held.lower().rfind("_media_holding") + len("_media_holding")]
        shrunk = os.path.join(hold_root, SHRUNK_DIR, rel_on_drive(new, drive_of(new, drives)))
        if os.path.exists(new) and os.path.exists(held):
            if os.path.getsize(new) == a["size"] and new == path:
                raise RuntimeError(f"{new} already has the original's size: is it already back?")
            shrunk = free_name(shrunk)
            if same_device(new, os.path.dirname(shrunk)):
                move_noclobber(new, shrunk)
            else:
                copy_checked(new, shrunk, self.alive)
                os.remove(new)
        if os.path.exists(held):
            if os.path.lexists(path):
                raise RuntimeError(f"something is already at {path}: the original stays in {held}")
            if same_device(held, os.path.dirname(path)):
                move_noclobber(held, path)
            else:
                copy_checked(held, path, self.alive)
                os.remove(held)
        elif not (os.path.exists(path) and os.path.getsize(path) == a["size"]):
            raise RuntimeError(f"the original isn't in {held}")
        return {"shrunk_held": shrunk if os.path.exists(shrunk) else ""}

    def empty(self, a: dict) -> dict:
        """Delete one original from holding: only the file the hub was told about, only at the original's size."""
        held = a["held"]
        if not held or "_media_holding" not in held.replace("\\", "/"):
            raise RuntimeError("not in a holding folder: left alone")
        if os.path.exists(held):
            if os.path.getsize(held) != a["size"]:
                raise RuntimeError(f"{held} isn't the original's size any more: left alone")
            os.remove(held)
            d = os.path.dirname(held)
            stop = held[:held.lower().rfind("_media_holding") + len("_media_holding")]
            while len(d) > len(stop) and os.path.isdir(d) and not os.listdir(d):
                os.rmdir(d)
                d = os.path.dirname(d)
        return {}


def _rm(p) -> None:
    if not p:
        return
    try:
        os.remove(p)
    except OSError:
        pass
