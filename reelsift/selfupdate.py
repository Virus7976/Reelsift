"""Keep `reelsift worker` up to date: the hub says which version it wants, the release comes from GitHub.

The hub's heartbeat reply carries `reelsift`: "latest", a version like "1.2.0", or "off". Between jobs the worker
compares that with what it runs. To change, it installs the release's tag archive from this repo (the same one
install.sh / install.ps1 use) with the extras already installed, checks the new version starts, and restarts on it.
If it doesn't start, the old version goes back and the failed one isn't tried again. Code never comes from the hub.
A developer (editable) install never updates itself.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from importlib import metadata

from . import __version__
from .util import NO_WINDOW, WINDOWS, log, tls, wpath

REPO = "Virus7976/Reelsift"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
LATEST_EVERY = 3600              # look up "latest" at most this often
LATEST_RETRY = 600               # after a failed look-up, try again this much later (not every loop)
PIP_TIMEOUT = 15 * 60
_VERSION = re.compile(r"^\d+(\.\d+){1,3}$")
_latest: tuple[float, str] = (0.0, "")


def say(*a):
    log(*a, file="worker.log")


def parse(v: str) -> tuple:
    return tuple(int(x) for x in v.split(".")) if _VERSION.match(v or "") else ()


def install_kind() -> str:
    """"editable" for a developer checkout, "pip" for a normal install, "" if Reelsift isn't installed as a package."""
    try:
        dist = metadata.distribution("reelsift")
    except metadata.PackageNotFoundError:
        return ""
    try:
        direct = json.loads(dist.read_text("direct_url.json") or "{}")
    except ValueError:
        direct = {}
    return "editable" if direct.get("dir_info", {}).get("editable") else "pip"


def extras() -> str:
    """The extras installed now, so an update keeps them: "[ai-cuda,describe]" or ""."""
    def have(name):
        try:
            metadata.version(name)
            return True
        except metadata.PackageNotFoundError:
            return False
    out = []
    if have("onnxruntime-gpu"):
        out.append("ai-cuda")
    elif have("onnxruntime-directml"):
        out.append("ai-directml")
    elif have("onnxruntime"):
        out.append("ai")
    if have("faster-whisper"):
        out.append("describe")
    return f"[{','.join(out)}]" if out else ""


def latest() -> str:
    """The newest release's version, looked up at most hourly ("" when GitHub can't be reached)."""
    global _latest
    at, v = _latest
    if at and time.time() - at < (LATEST_EVERY if v else LATEST_RETRY):
        return v
    try:
        req = urllib.request.Request(LATEST_URL, headers={"Accept": "application/vnd.github+json",
                                                          "User-Agent": f"reelsift/{__version__}"})
        with urllib.request.urlopen(req, timeout=20, context=tls()) as r:
            tag = json.load(r).get("tag_name", "")
    except Exception as e:  # noqa: BLE001 - try again next hour
        say(f"update: couldn't look up the latest release: {e}")
        _latest = (time.time(), "")
        return ""
    v = tag[1:] if tag.startswith("v") else tag
    _latest = (time.time(), v if parse(v) else "")
    return _latest[1]


def hint(v) -> None:
    """The hub says this release is out: when it's newer than what we know, look it up again now, not within the hour."""
    global _latest
    if isinstance(v, str) and parse(v) and _latest[0] and parse(v) > (parse(_latest[1]) or parse(__version__)):
        if time.time() - _latest[0] > 60:       # GitHub is asked once a minute at most
            _latest = (0.0, "")


def _state() -> dict:
    try:
        with open(wpath("update.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(st: dict) -> None:
    tmp = wpath("update.json") + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, wpath("update.json"))


def target(want: str | None, current: str = __version__) -> str:
    """The version to change to now, or "". "latest" only ever moves forward; a pinned version is followed either way."""
    want = (want or "").strip()
    if not want or want == "off":
        return ""
    v = latest() if want == "latest" else want
    if not parse(v) or v == current:
        return ""
    if want == "latest" and parse(v) <= parse(current):
        return ""
    if v in _state().get("failed", {}):
        return ""
    return v


def status(current: str = __version__) -> str:
    """For the hub's Workers page: why this computer isn't updating, or what went wrong last."""
    kind = install_kind()
    if kind == "editable":
        return "developer install: updates by pulling"
    if kind != "pip":
        return "not installed as a package: can't update itself"
    failed = {v: why for v, why in _state().get("failed", {}).items() if parse(v) and parse(v) > parse(current)}
    if failed:
        v = max(failed, key=parse)
        return f"update to {v} failed: {failed[v]}"[:300]
    return ""


def forget_old_failures(current: str = __version__) -> None:
    """Failures for versions at or below the installed one no longer matter (it got past them another way):
    drop them, so the hub stops showing them and they no longer block anything."""
    st = _state()
    failed = st.get("failed", {})
    keep = {v: why for v, why in failed.items() if parse(v) and parse(v) > parse(current)}
    if keep != failed:
        if keep:
            st["failed"] = keep
        else:
            st.pop("failed", None)
        _save(st)


def forget_latest() -> None:
    """Look the newest release up again at the next chance, instead of waiting out the hour (the hub's Update now)."""
    global _latest
    _latest = (0, "")


def done_command() -> int | None:
    """The id of the last command from the hub this computer carried out (kept across restarts)."""
    v = _state().get("done_command")
    return v if isinstance(v, int) else None


def note_command(cid: int) -> None:
    """Remember a hub command as done *before* acting on it, so a restart doesn't repeat it."""
    st = _state()
    st["done_command"] = cid
    _save(st)


def can_update() -> bool:
    return install_kind() == "pip"


def console_python() -> str:
    """The Python to run pip with. The worker started at sign-in runs under pythonw.exe (no console), and pip writes
    the `reelsift` launcher for whichever Python runs it: under pythonw.exe every `reelsift ...` typed in a terminal
    afterwards printed nothing. So pip always runs under python.exe."""
    exe = sys.executable
    if WINDOWS and os.path.basename(exe).lower() == "pythonw.exe":
        console = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.exists(console):
            return console
    return exe


def _pip(version: str, *extra: str) -> subprocess.CompletedProcess:
    src = f"reelsift{extras()} @ https://github.com/{REPO}/archive/refs/tags/v{version}.zip"
    return subprocess.run([console_python(), "-m", "pip", "install", "-q", "--disable-pip-version-check",
                           "--upgrade", *extra, src], capture_output=True, text=True, timeout=PIP_TIMEOUT,
                          creationflags=NO_WINDOW)


def launcher_needs_repair() -> bool:
    """True when the `reelsift` launcher was written for pythonw.exe (by an update run from the worker before
    1.3.6): then commands typed in a terminal print nothing."""
    if not WINDOWS:
        return False
    exe = os.path.join(_scripts_dir(), "reelsift.exe")
    try:
        with open(exe, "rb") as f:
            return b"pythonw.exe" in f.read().lower()
    except OSError:
        return False


def repair_launcher() -> bool:
    """Write the launcher again for python.exe (the same version, nothing else changes). True when it was repaired."""
    if not launcher_needs_repair() or install_kind() != "pip":
        return False
    say("the reelsift command was set up for the no-console Python (commands printed nothing): repairing it")
    moved = _move_exes_aside()
    try:
        r = _pip(__version__, "--force-reinstall", "--no-deps")
    except (OSError, subprocess.TimeoutExpired) as e:
        _exes_back(moved)
        say(f"couldn't repair the reelsift command ({type(e).__name__}: {e}); trying again next start")
        return False
    _exes_back(moved)
    if r.returncode or launcher_needs_repair():
        say(f"couldn't repair the reelsift command: {_pip_error(r.stderr) or r.returncode}; trying again next start")
        return False
    say("the reelsift command works in a terminal again")
    return True


def _runs(version: str, worker: bool = True) -> bool:
    """Does the installed Reelsift start, and is it the version we wanted? (A fresh process: new code.)
    worker: also check the worker loads (always for an update; going back, the old version just has to run)."""
    try:
        r = subprocess.run([sys.executable, "-m", "reelsift", "--version"], capture_output=True, text=True,
                           timeout=120, creationflags=NO_WINDOW)
        if r.returncode or r.stdout.split()[-1:] != [version]:
            return False
        if not worker:
            return True
        r = subprocess.run([sys.executable, "-c", "import reelsift.worker"], capture_output=True, text=True,
                           timeout=120, creationflags=NO_WINDOW)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _installed_dirs() -> list[str]:
    """Reelsift's package folder and its .dist-info folder, as installed now."""
    dist = metadata.distribution("reelsift")
    pkg = str(dist.locate_file("reelsift"))
    info = {str(dist.locate_file(f).parent) for f in (dist.files or []) if f.parent.name.endswith(".dist-info")}
    return [d for d in [pkg, *sorted(info)] if os.path.isdir(d)]


def _backup() -> str:
    """Copy the installed Reelsift aside, so it can go back without the internet. "" if that isn't possible."""
    dst = wpath("update-backup")
    shutil.rmtree(dst, ignore_errors=True)
    try:
        dirs = _installed_dirs()
        # only a normal install, whose package and .dist-info sit side by side in site-packages (never a checkout)
        if install_kind() != "pip" or len(dirs) != 2 or os.path.dirname(dirs[0]) != os.path.dirname(dirs[1]):
            return ""
        os.makedirs(dst)
        for d in dirs:
            shutil.copytree(d, os.path.join(dst, os.path.basename(d)),
                            ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(dst, "from.json"), "w", encoding="utf-8") as f:
            json.dump(dirs, f)
        return dst
    except (OSError, metadata.PackageNotFoundError):
        shutil.rmtree(dst, ignore_errors=True)
        return ""


def _restore(backup: str) -> None:
    """Put the copied Reelsift back in place of whatever is installed now."""
    with open(os.path.join(backup, "from.json"), encoding="utf-8") as f:
        dirs = json.load(f)
    try:
        now = _installed_dirs()
    except metadata.PackageNotFoundError:
        now = []
    for d in now:
        shutil.rmtree(d, ignore_errors=True)
    for d in dirs:
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(os.path.join(backup, os.path.basename(d)), d)


def _put_back(backup: str, current: str) -> bool:
    if backup:
        try:
            _restore(backup)
            if _runs(current, worker=False):
                return True
        except OSError as e:
            say(f"update: copying {current} back failed ({e}); downloading it again")
    try:
        r = _pip(current)
        return not r.returncode and _runs(current, worker=False)
    except (OSError, subprocess.TimeoutExpired):
        return False


def _scripts_dir() -> str:
    return os.path.join(sys.prefix, "Scripts")


def _move_exes_aside() -> list[tuple[str, str]]:
    """Windows won't let pip overwrite reelsift.exe while it runs (`reelsift worker` started from a terminal), but a
    running program may be renamed. Move them aside first, the way pip updates itself; they're deleted next start."""
    if not WINDOWS:
        return []
    moved, stamp = [], int(time.time())
    for name in os.listdir(_scripts_dir()) if os.path.isdir(_scripts_dir()) else []:
        if name.lower().startswith("reelsift") and name.lower().endswith(".exe"):
            src = os.path.join(_scripts_dir(), name)
            dst = f"{src}.old-{stamp}"
            try:
                os.replace(src, dst)
                moved.append((src, dst))
            except OSError:
                pass
    return moved


def _exes_back(moved: list[tuple[str, str]]) -> None:
    """After a failed update: any launcher pip didn't write again comes back."""
    for src, dst in moved:
        if not os.path.exists(src):
            try:
                os.replace(dst, src)
            except OSError:
                pass


def clean_old_exes() -> None:
    """Launchers moved aside by an earlier update (in use then, free now)."""
    if WINDOWS and os.path.isdir(_scripts_dir()):
        for name in os.listdir(_scripts_dir()):
            if ".exe.old-" in name.lower():
                try:
                    os.remove(os.path.join(_scripts_dir(), name))
                except OSError:
                    pass


def _pip_error(stderr: str) -> str:
    """The line of pip's output that says what went wrong (its last line is often just advice)."""
    lines = [ln.strip() for ln in stderr.strip().splitlines() if ln.strip()]
    for ln in lines:
        if "Error" in ln or "denied" in ln or ln.startswith("ERROR"):
            return ln
    return lines[-1] if lines else "pip failed"


def apply(version: str, current: str = __version__) -> bool:
    """Install `version`; True if it's installed and starts. On any trouble the old version is put back."""
    st = _state()
    say(f"update: {current} -> {version} (from GitHub, {REPO} v{version}{', ' + extras() if extras() else ''})")
    why = ""
    backup = _backup()
    moved = _move_exes_aside()
    try:
        r = _pip(version)
        if r.returncode:
            why = _pip_error(r.stderr)
            if "404" in r.stderr:
                why = f"there's no release v{version} on GitHub"
        elif not _runs(version):
            why = "the new version didn't start"
    except subprocess.TimeoutExpired:
        why = "pip took too long"
    except OSError as e:
        why = str(e)
    if not why:
        st.pop("failed", None)
        st["updated"] = {"from": current, "to": version, "at": time.time()}
        _save(st)
        if backup:
            shutil.rmtree(backup, ignore_errors=True)
        say(f"update: {version} installed and starts")
        return True
    say(f"update: {version} failed ({why}); putting {current} back")
    st.setdefault("failed", {})[version] = why[:200]
    _save(st)
    ok = _put_back(backup, current)
    _exes_back(moved)
    say(f"update: {current} {'is back' if ok else 'could NOT be put back: reinstall Reelsift by hand'}")
    return False


# ---- updating with nothing of Reelsift running
# Windows won't let pip replace a file a running program has open: a DLL the worker loaded for photo analysis
# (onnxruntime), or one another Reelsift program from this install holds (`reelsift compress`, the review page). So
# the worker doesn't run pip itself: it hands the version to its watchdog and leaves; the watchdog stops the other
# Reelsift programs (noting how each was started), installs, and starts them all again.
STOP_WAIT = 20                   # seconds a program gets to end after being asked, before it's ended outright


def hand_over(version: str) -> None:
    """The worker, before leaving: the version its watchdog should install."""
    st = _state()
    st["hand_over"] = {"to": version, "at": time.time()}
    _save(st)


def handed_over() -> str:
    """The watchdog: the version the worker handed over (once; an old one from long ago is ignored)."""
    st = _state()
    h = st.pop("hand_over", None)
    _save(st)
    if isinstance(h, dict) and time.time() - float(h.get("at") or 0) < 3600 and parse(str(h.get("to") or "")):
        return str(h["to"])
    return ""


def _is_reelsift(cmd: list[str]) -> bool:
    """A command line that runs Reelsift: the `reelsift` launcher, a Python running the `reelsift` script, or
    `python -m reelsift ...`. Only the program and the script it runs count, so `pip install reelsift` doesn't."""
    import ntpath

    def name(a: str) -> str:
        n = ntpath.basename(a).lower()           # splits both \\ and / paths
        for end in (".exe", "-script.pyw", "-script.py", ".pyw", ".py"):
            if n.endswith(end):
                return n[: -len(end)]
        return n
    if not cmd:
        return False
    if name(cmd[0]) == "reelsift":
        return True
    if len(cmd) > 1 and not cmd[1].startswith("-") and name(cmd[1]) == "reelsift":
        return True
    for i, a in enumerate(cmd[1:3], start=1):    # python [-u] -m reelsift[.x]
        if a == "-m":
            return i + 1 < len(cmd) and cmd[i + 1].split(".")[0] == "reelsift"
    return False


def _from_here(exe: str) -> bool:
    """A program started from this install: its Python (or a launcher) under this install's folder."""
    if not exe:
        return False
    try:
        if os.path.samefile(exe, sys.executable) or os.path.samefile(exe, console_python()):
            return True
    except OSError:
        pass
    top = os.path.normcase(os.path.abspath(sys.prefix))
    return os.path.normcase(os.path.abspath(exe)).startswith(top + os.sep)


def stop_others_here(mark: str = "") -> list[dict]:
    """Stop every other Reelsift program from this install (not this process or the ones that started it), and
    return how to start each again: [{"cmd": [...], "cwd": ...}]. `mark`: only command lines containing it (tests)."""
    import psutil
    me = psutil.Process()
    skip = {me.pid, *(p.pid for p in me.parents())}
    found = []
    for p in psutil.process_iter(["pid", "ppid", "exe", "cmdline", "cwd"]):
        i = p.info
        cmd = i.get("cmdline") or []
        if i["pid"] in skip or not cmd or not _is_reelsift(cmd) or not _from_here(i.get("exe") or ""):
            continue
        if mark and not any(mark in a for a in cmd):
            continue
        found.append(p)
    pids = {p.pid for p in found}
    tops = [p for p in found if p.info["ppid"] not in pids]   # a launcher and the Python it started: start one
    saved, victims = [], []
    for p in tops:
        cmd = p.info["cmdline"]
        if not any(a in ("worker", "update") for a in cmd[1:]):      # the worker is ours; `worker status` etc. end
            saved.append({"cmd": cmd, "cwd": p.info.get("cwd") or None})
        try:
            victims += p.children(recursive=True)
        except psutil.Error:
            pass
        victims.append(p)
    for p in victims:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(victims, timeout=STOP_WAIT)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=STOP_WAIT)
    return saved


def stop_others() -> list[dict]:
    """Before an update on Windows: stop the other Reelsift programs from this install. It runs in a short-lived
    process of its own, so the library that finds and stops them isn't loaded here while pip runs."""
    if not WINDOWS or install_kind() != "pip":
        return []
    try:
        r = subprocess.run([console_python(), "-c", "import json; from reelsift import selfupdate as s; "
                            "print(json.dumps(s.stop_others_here()))"],
                           capture_output=True, text=True, timeout=STOP_WAIT * 3 + 30, creationflags=NO_WINDOW)
        saved = json.loads((r.stdout or "").strip().splitlines()[-1]) if r.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        saved = []
    for s in saved:
        say(f"update: stopped for now: {' '.join(s['cmd'][1:])}")
    return saved


def start_again(saved: list[dict]) -> None:
    """After an update (or a failed one): start the programs stop_others stopped, as they were started."""
    for s in saved:
        try:
            kw = {"creationflags": 0x00000008 | 0x00000200 | NO_WINDOW} if WINDOWS else {"start_new_session": True}
            subprocess.Popen(s["cmd"], cwd=s.get("cwd") or None, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True, **kw)
            say(f"update: started again: {' '.join(s['cmd'][1:])}")
        except OSError as e:
            say(f"update: couldn't start again ({e}): {' '.join(s['cmd'])}")


def restart() -> None:
    """Start again on the newly installed code, with the same arguments."""
    argv = [sys.executable, "-m", "reelsift", *sys.argv[1:]]
    for stream in (sys.stdout, sys.stderr):     # None when started without a console (Windows, at sign-in)
        if stream is not None:
            try:
                stream.flush()
            except (OSError, ValueError):
                pass
    from . import watchdog
    if watchdog.watched():      # the watchdog starts everything again, itself included, on the new code
        watchdog.child_exit(watchdog.RESTART)
    say("starting again")
    if WINDOWS:     # no exec on Windows: start the new one detached, then leave
        from .compress import SingleInstance
        SingleInstance("worker").release()      # the new one must be able to take the worker lock
        SingleInstance("watchdog").release()
        subprocess.Popen(argv, creationflags=0x00000008 | 0x00000200 | NO_WINDOW, close_fds=True)
        os._exit(0)
    os.execv(sys.executable, argv)
