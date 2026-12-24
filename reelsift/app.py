"""Reelsift's page, always on, and the scan started from it: nobody has to type commands.

- The page (`reelsift web`) runs in the background with no window. The Start-menu shortcut and sign-in start it;
  `reelsift web` on its own starts it if needed and opens it in the browser.
- Folders are picked on the page (the Folders page: drives and folders with their sizes, biggest first) and kept
  in the work folder (folders.json), on top of any [library] sources in reelsift.toml.
- The scan runs as its own process, started and stopped from the page (or by the hub, through the worker). A scan
  that is cut off starts again where it left off: the catalog keeps what it has done.
- On a hub worker, `Keeper` looks after both: it does what the hub asks (page on or off, scan start or stop),
  remembers it (app-state.json) so a restart or power cut puts things back the way they were, restarts them after a
  crash (waiting longer each time, with a crash report to the hub), and gives up after repeated crashes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

from .config import cfg, path as config_path
from .util import NO_WINDOW, WINDOWS, lan_ip, wpath

FOLDERS = "folders.json"
TREE = "folder-sizes.json"
STATE = "app-state.json"
WAITS = [10, 60, 300, 900]          # seconds before starting a crashed page or scan again
GIVE_UP_AFTER = 5                   # crashes within WINDOW
WINDOW = 3600
PAGE_START_MAX = 600                # a page that hasn't answered this long after starting is stuck


# ---------- the folders picked on the page ----------
def _read(name: str, default):
    try:
        with open(wpath(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(name: str, data) -> None:
    p = wpath(name)
    with open(p + ".new", "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(p + ".new", p)


def chosen() -> dict:
    """{"folders": [...], "skip": [...]}: what the Folders page picked (full paths)."""
    d = _read(FOLDERS, {})
    return {"folders": [f for f in d.get("folders", []) if isinstance(f, str)],
            "skip": [f for f in d.get("skip", []) if isinstance(f, str)]}


def _np(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/")


def inside(p: str, folder: str) -> bool:
    a, b = _np(p), _np(folder)
    return a == b or a.startswith(b + os.sep)


def save_chosen(folders: list[str], skip: list[str]) -> dict:
    """Keep the folders that exist; a left-out folder must be inside a picked one. Returns what was kept."""
    folders = list(dict.fromkeys(os.path.abspath(f) for f in folders if isinstance(f, str) and f.strip()))
    folders = [f for f in folders if os.path.isdir(f)]
    skip = list(dict.fromkeys(os.path.abspath(s) for s in skip if isinstance(s, str) and s.strip()))
    skip = [s for s in skip if any(inside(s, f) and _np(s) != _np(f) for f in folders)]
    _write(FOLDERS, {"folders": folders, "skip": skip})
    return {"folders": folders, "skip": skip}


def skipped(path: str) -> bool:
    """Is this folder left out on the Folders page?"""
    return any(inside(path, s) for s in chosen()["skip"])


# ---------- the PC's folders with their sizes ----------
_tree_lock = threading.Lock()
_tree_busy = threading.Event()


def drives() -> list[dict]:
    from .worker import drives as d
    return d()


def build_tree() -> None:
    """Count every folder's size (all files, and videos) on every drive: minutes on a big drive, so in the
    background. The page shows the last list meanwhile."""
    if not _tree_lock.acquire(blocking=False):
        return
    _tree_busy.set()
    try:
        from .localjobs import folder_tree
        ds = drives()
        folders, sizes = folder_tree(ds, skip_paths=[wpath("")])
        _write(TREE, {"at": time.time(), "drives": ds,
                      "folders": [[f, *s] for f, s in zip(folders, sizes)]})
    finally:
        _tree_busy.clear()
        _tree_lock.release()


def refresh_tree() -> None:
    threading.Thread(target=build_tree, daemon=True).start()


def tree() -> dict:
    """{"at", "drives", "folders": [[path, bytes, video bytes, videos, photos]], "counting"}."""
    t = _read(TREE, {})
    return {"at": t.get("at"), "drives": t.get("drives") or [], "folders": t.get("folders") or [],
            "counting": _tree_busy.is_set()}


# ---------- processes we start in the background ----------
def _python() -> str:
    exe = sys.executable
    if WINDOWS and exe.lower().endswith("python.exe") and os.path.exists(exe[:-10] + "pythonw.exe"):
        exe = exe[:-10] + "pythonw.exe"
    return exe


def _cmd(*args: str) -> list[str]:
    cmd = [_python(), "-m", "reelsift"]
    if config_path():
        cmd += ["--config", config_path()]
    return cmd + list(args)


def _spawn(cmd: list[str], log: str, env=None) -> int:
    kw = {"creationflags": NO_WINDOW | 0x00000200} if WINDOWS else {"start_new_session": True}
    with open(wpath(log), "ab") as out:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, close_fds=True,
                             env={**os.environ, **(env or {})}, **kw)
    return p.pid


def _alive(info: dict | None, word: str) -> int | None:
    """The pid in `info` if that process is still ours (a Reelsift process with `word` on its command line)."""
    if not info or not isinstance(info.get("pid"), int):
        return None
    try:
        import psutil
        p = psutil.Process(info["pid"])
        if p.status() == psutil.STATUS_ZOMBIE:
            return None
        cl = " ".join(p.cmdline()).lower()
        if "reelsift" in cl and word in cl:
            return info["pid"]
    except Exception:  # noqa: BLE001 - gone, or not ours to look at
        return None
    return None


def _stop(pid: int | None) -> None:
    if not pid:
        return
    try:
        import psutil
        p = psutil.Process(pid)
        kids = p.children(recursive=True)
        for x in [p, *kids]:
            try:
                x.terminate()
            except psutil.Error:
                pass
        _, left = psutil.wait_procs([p, *kids], timeout=15)
        for x in left:
            try:
                x.kill()
            except psutil.Error:
                pass
    except Exception:  # noqa: BLE001 - already gone
        pass


# ---------- the page ----------
def port() -> int:
    return int(cfg()["review"]["port"])


def page_pid() -> int | None:
    return _alive(_read("page.pid", None), "web")


def page_answers(timeout: float = 2) -> dict | None:
    """What the page on this PC's port says about itself, or None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port()}/api/hello", timeout=timeout) as r:
            d = json.loads(r.read() or b"{}")
            return d if d.get("app") == "reelsift" else None
    except Exception:  # noqa: BLE001 - not running
        return None


def start_page(lan: bool = False) -> int:
    """The page writes page.pid itself once it runs (whoever started it), so it can always be stopped."""
    return _spawn(_cmd("web", "--serve", *(["--lan"] if lan else [])), "page.log")


def page_started(lan: bool) -> None:
    _write("page.pid", {"pid": os.getpid(), "lan": lan, "started": time.time()})


def stop_page() -> None:
    _stop(page_pid())
    try:
        os.remove(wpath("page.pid"))
    except OSError:
        pass


def page_url(lan: bool) -> str:
    if lan:
        from .review import phone_key
        return f"http://{lan_ip()}:{port()}/?k={phone_key()}"
    return f"http://127.0.0.1:{port()}/"


# ---------- the scan ----------
def scan_pid() -> int | None:
    return _alive(_read("scan.pid", None), "scan")


def start_scan() -> int:
    if scan_pid():
        return scan_pid()
    try:
        os.remove(wpath("scan.result"))
    except OSError:
        pass
    with open(wpath("scan.log"), "w", encoding="utf-8"):
        pass                            # a fresh log: its last line is the progress
    pid = _spawn(_cmd("scan"), "scan.log", env={"REELSIFT_SCAN_RESULT": wpath("scan.result")})
    _write("scan.pid", {"pid": pid, "started": time.time()})
    return pid


def stop_scan() -> None:
    _stop(scan_pid())
    _write("scan.result", {"ok": False, "stopped": True, "at": time.time()})


def write_scan_result(ok: bool, error: str = "") -> None:
    """Called by the scan itself at its end (REELSIFT_SCAN_RESULT set)."""
    p = os.environ.get("REELSIFT_SCAN_RESULT")
    if p:
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"ok": ok, "error": error[-500:], "at": time.time()}, f)


def _last_line(name: str) -> str:
    try:
        with open(wpath(name), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 4096))
            lines = [x for x in f.read().decode("utf-8", "replace").splitlines() if x.strip()]
        return lines[-1][:300] if lines else ""
    except OSError:
        return ""


def scan_status() -> dict:
    """{"running", "started", "line" (the latest progress line), "result": {"ok", "at", ...} of the last scan}."""
    info = _read("scan.pid", None) or {}
    running = bool(scan_pid())
    return {"running": running, "started": info.get("started"), "line": _last_line("scan.log"),
            "result": None if running else _read("scan.result", None)}


# ---------- what was kept in the review ----------
VIDEO_KINDS = ("video",)
_kept_cache = {"at": 0.0, "v": None}


def kept_videos(folders=None, skip=None) -> list[tuple[str, int, float]]:
    """Videos kept in the review (keep, best or trim) that are still there, inside `folders` (default: the sources)
    and not in `skip`: [(path, size, mtime)], biggest first. Dropped, duplicate and not yet reviewed files are not
    in it: only what someone (or the suggestions they accepted) chose to keep."""
    import sqlite3
    from .config import sources
    from .util import catalog_db, review_db
    if not os.path.exists(review_db()) or not os.path.exists(catalog_db()):
        return []
    folders = list(folders) if folders is not None else sources()
    skip = list(skip or []) + chosen()["skip"]
    rc = sqlite3.connect(f"file:{review_db()}?mode=ro", uri=True, timeout=60)
    try:
        kept = {p.lower() for (p,) in rc.execute("SELECT path FROM review_files WHERE action IN ('keep','trim','best')")}
    except sqlite3.Error:
        kept = set()
    finally:
        rc.close()
    if not kept:
        return []
    cc = sqlite3.connect(f"file:{catalog_db()}?mode=ro", uri=True, timeout=60)
    try:
        rows = cc.execute("SELECT path FROM files WHERE side='src' AND present=1 AND kind='video'").fetchall()
    finally:
        cc.close()
    out = []
    for (p,) in rows:
        if p.lower() not in kept or not any(inside(p, f) for f in folders) or any(inside(p, x) for x in skip if x):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append((p, st.st_size, st.st_mtime))
    return sorted(out, key=lambda x: -x[1])


def kept_summary(max_age: float = 300) -> dict:
    """{"videos", "bytes"} kept and ready to compress, worked out at most every few minutes (for the heartbeat)."""
    if _kept_cache["v"] is None or time.time() - _kept_cache["at"] > max_age:
        k = kept_videos()
        _kept_cache.update(at=time.time(), v={"videos": len(k), "bytes": sum(x[1] for x in k)})
    return _kept_cache["v"]


def ask_compress() -> float:
    """From the page on a hub worker: ask the hub to compress what was kept (the hub decides and an admin approves)."""
    at = time.time()
    _write("compress-asked.json", {"at": at})
    return at


def compress_asked() -> float | None:
    return (_read("compress-asked.json", {}) or {}).get("at")


def hub_joined() -> bool:
    try:
        from .worker import load_key
        return bool(load_key().get("token"))
    except Exception:  # noqa: BLE001
        return False


# ---------- compression on its own (no hub): `reelsift compress` in the background ----------
def compress_pid() -> int | None:
    return _alive(_read("compress.pid", None), "compress")


def start_compress() -> int:
    if compress_pid():
        return compress_pid()
    with open(wpath("compress.log"), "w", encoding="utf-8"):
        pass
    pid = _spawn(_cmd("compress", "--once"), "compress.log")
    _write("compress.pid", {"pid": pid, "started": time.time()})
    return pid


def stop_compress() -> None:
    _stop(compress_pid())


def compress_status() -> dict:
    info = _read("compress.pid", None) or {}
    return {"running": bool(compress_pid()), "started": info.get("started"), "line": _last_line("compress.log")}


# ---------- a hub worker looks after both ----------
class Keeper:
    """Keeps the page and the scan the way the hub wants them on this worker, across crashes and restarts."""

    def __init__(self, report=None, clock=time.time):
        self.report = report or (lambda kind, summary, text: None)
        self.clock = clock
        self.crashes = {"page": [], "scan": []}
        self.next_try = {"page": 0.0, "scan": 0.0}
        self.gave_up = {"page": "", "scan": ""}
        self.page_seen, self.page_started = False, 0.0
        self.scan_seen = False          # this worker started the scan or saw it running (so its end is news)
        self.lock = threading.Lock()

    # what's wanted, remembered across restarts and power cuts
    def wanted(self) -> dict:
        s = _read(STATE, {})
        return {"page": bool(s.get("page")), "scan": bool(s.get("scan"))}

    def want(self, **kw) -> None:
        s = self.wanted()
        s.update(kw)
        _write(STATE, s)

    def command(self, do: str) -> str:
        """The hub's page_on / page_off / scan_start / scan_stop. Returns what happened, for the log."""
        with self.lock:
            if do == "page_on":
                self.gave_up["page"], self.crashes["page"], self.next_try["page"] = "", [], 0
                self.want(page=True)
                self._page()
                return "turned Reelsift's page on"
            if do == "page_off":
                self.want(page=False)
                self.page_seen = False
                stop_page()
                return "turned Reelsift's page off"
            if do == "scan_start":
                self.gave_up["scan"], self.crashes["scan"], self.next_try["scan"] = "", [], 0
                self.want(scan=True)
                start_scan()
                self.scan_seen = True
                return "started Reelsift's scan"
            if do == "scan_stop":
                self.want(scan=False)
                stop_scan()
                return "stopped Reelsift's scan"
        return ""

    def tick(self) -> None:
        """Every heartbeat: start what should be running and isn't (after a crash, a restart or a power cut)."""
        with self.lock:
            w = self.wanted()
            if w["page"]:
                self._page()
            if w["scan"]:
                self._scan()

    def _page(self) -> None:
        if page_answers():
            self.page_seen, self.page_started = True, 0.0
            return
        if self.page_seen:              # it was answering and stopped by itself
            self.page_seen = False
            self._crashed("page", "Reelsift's page stopped unexpectedly", "page.log")
        pid = page_pid()
        if pid and self.page_started and self.clock() - self.page_started > PAGE_START_MAX:
            _stop(pid)                  # started long ago and still not answering: stuck
            self.page_started = 0.0
            self._crashed("page", "Reelsift's page didn't start (no answer for 10 minutes)", "page.log")
            return
        if pid:
            return                      # still starting (loading the catalog)
        if self.gave_up["page"] or self.clock() < self.next_try["page"]:
            return
        start_page(lan=True)
        self.page_started = self.clock()

    def _scan(self) -> None:
        if scan_pid():
            self.scan_seen = True
            return
        r = _read("scan.result", None)
        if r and r.get("ok"):
            self.want(scan=False)       # finished
            return
        if r and r.get("stopped"):
            self.want(scan=False)
            return
        if _read("scan.pid", None) and not self.scan_seen:
            pass                        # cut off before this worker started (a restart, a power cut): carry on now
        elif _read("scan.pid", None):   # it was running and ended without saying it finished
            self._crashed("scan", "Reelsift's scan stopped unexpectedly" + (f": {r['error']}" if r and r.get("error") else ""),
                          "scan.log")
            try:
                os.remove(wpath("scan.pid"))
            except OSError:
                pass
        if self.gave_up["scan"] or self.clock() < self.next_try["scan"]:
            return
        start_scan()                    # picks up where it left off: the catalog keeps what's done

    def _crashed(self, what: str, summary: str, log: str) -> None:
        now = self.clock()
        self.crashes[what] = [t for t in self.crashes[what] if now - t < WINDOW] + [now]
        n = len(self.crashes[what])
        self.report("crash", summary, _tail(log))
        if n >= GIVE_UP_AFTER:
            self.gave_up[what] = f"stopped after {n} crashes within an hour; turn it on again from the hub to retry"
            self.report("gave_up", f"Reelsift's {what}: {self.gave_up[what]}", "")
        else:
            self.next_try[what] = now + WAITS[min(n - 1, len(WAITS) - 1)]

    def status(self) -> dict:
        """For the heartbeat: what the hub shows on the worker's page."""
        w = self.wanted()
        info = _read("page.pid", None) or {}
        hello = page_answers(timeout=1)
        on = bool(hello)
        lan = bool(hello and hello.get("lan"))
        c = chosen()
        from .config import sources
        try:
            kept = kept_summary()
        except Exception as e:  # noqa: BLE001 - the rest still goes
            kept = {"videos": 0, "bytes": 0, "error": f"{type(e).__name__}: {e}"[:200]}
        out = {"page": {"wanted": w["page"], "running": on, "lan": lan,
                        **({"url": page_url(True)} if lan else {}), "problem": self.gave_up["page"]},
               "scan": {"wanted": w["scan"], **scan_status(), "problem": self.gave_up["scan"]},
               "folders": len(c["folders"]), "skip": len(c["skip"]),
               "folder_paths": sources(), "skip_paths": c["skip"], "kept": kept,
               "compress_asked": compress_asked()}
        if info.get("started"):
            out["page"]["started"] = info["started"]
        return out


def _tail(name: str, lines: int = 80) -> str:
    try:
        with open(wpath(name), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 32768))
            return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-lines:])
    except OSError:
        return ""
