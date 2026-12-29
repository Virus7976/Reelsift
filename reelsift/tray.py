"""The icon by the clock: what the worker is doing on this computer, at a glance, and a small window with more.

It is a process of its own, started by the worker's watchdog (`reelsift tray` starts it by hand). It only reads the
file the worker writes (status.py) and never touches the worker: hiding the icon, closing the window or a crash in
here changes nothing about the work. No desktop, no place for tray icons or no library for them: it leaves quietly.

- tray_windows.py and tray_linux.py draw the icon and its menu, with what `Model` says to show.
- The window is one page (web/status.html) that this process serves to this computer only, behind a random key, and
  opens as a small window of its own (Edge, Chrome ...) or, without one of those, in the browser.
- Pause and Resume run `reelsift worker pause | resume`: a job in hand is finished first.
"""
from __future__ import annotations

import functools
import json
import os
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import status
from .config import cfg
from .util import NO_WINDOW, WINDOWS, log, wpath

LINUX = sys.platform.startswith("linux")
SIGNIN = "REELSIFT_SIGNIN"      # one id from sign-in to sign-out: it survives restarts of the worker
OFF = "REELSIFT_NO_TRAY"        # set to 1: never start it (tests, servers)
HIDDEN, QUIT = "tray.hidden", "tray.quit"
POLL = 2.0                      # seconds between two looks at the worker's file
GRACE = 20                      # the worker may be away this long (a restart) before that is worth a look
STALE_LOOKS = 30                # looks in a row at a file without news (after sleep, the first ones always are)
ASKED = 90                      # Pause was pressed: how long to say so before the worker shows it


def say(*a):
    log(*a, file="tray.log")


# ---------- started and stopped by the watchdog ----------
def _session() -> int:
    """Windows: the desktop session this runs in (0: none, started as a service or over a remote shell)."""
    import ctypes
    n = ctypes.c_ulong(0)
    ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(n))
    return n.value


def possible() -> str:
    """"" when an icon could be shown here, else why not."""
    if os.environ.get(OFF):
        return f"{OFF} is set"
    if WINDOWS:
        return "" if _session() else "this isn't a desktop session"
    if not LINUX:
        return "there is no icon for this system yet"
    if not (os.environ.get("DBUS_SESSION_BUS_ADDRESS") or
            os.path.exists(os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "/nonexistent", "bus"))):
        return "there is no desktop session"
    try:
        import jeepney  # noqa: F401
    except ImportError:
        return "the jeepney package is missing (pip install jeepney)"
    return ""


def hide() -> None:
    """Not again until the next sign-in."""
    with open(wpath(HIDDEN), "w", encoding="utf-8") as f:
        f.write(os.environ.get(SIGNIN) or "?")


def hidden() -> bool:
    try:
        with open(wpath(HIDDEN), encoding="utf-8") as f:
            return f.read().strip() == os.environ.get(SIGNIN)
    except OSError:
        return False


def start() -> None:
    """From the watchdog: in the background, and never its problem."""
    try:
        os.environ.setdefault(SIGNIN, uuid.uuid4().hex)
        if cfg()["worker"].get("tray", True) and not hidden() and not possible():
            threading.Thread(target=_start, daemon=True).start()
    except Exception as e:  # noqa: BLE001
        say(f"no icon: {type(e).__name__}: {e}")


def _start() -> None:
    try:
        from .app import _cmd, _spawn
        cmd = _cmd("tray", "--serve")
        run = shutil.which("systemd-run") if LINUX and os.environ.get("INVOCATION_ID") else None
        if run:         # the worker is a systemd service: on its own, or stopping the worker would take the icon along
            r = subprocess.run([run, "--user", "--collect", "--quiet", f"--unit=reelsift-tray-{os.getpid()}-{int(time.time())}",
                                f"--working-directory={os.getcwd()}", f"--setenv={SIGNIN}={os.environ[SIGNIN]}", *cmd],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
            if r.returncode == 0:
                return
        _spawn(cmd, "tray.log")
    except Exception as e:  # noqa: BLE001 - no icon, then
        say(f"couldn't start the icon: {type(e).__name__}: {e}")


def show() -> str:
    """`reelsift tray`: bring it back now. Returns what to print."""
    why = possible()
    if why:
        return f"No icon: {why}."
    try:
        os.remove(wpath(HIDDEN))
    except OSError:
        pass
    os.environ.setdefault(SIGNIN, uuid.uuid4().hex)
    _start()
    return "Reelsift's icon is by the clock (on Windows perhaps behind the ^ arrow: drag it out to always see it)."


def _pid() -> int | None:
    from .worker import running_pid
    return running_pid("tray")


def ask_quit(wait: float = 6.0) -> None:
    """Before an update, or `reelsift tray hide`: ask a running icon to leave by itself, and give it a moment."""
    try:
        if not _pid():
            return
        with open(wpath(QUIT), "w", encoding="utf-8"):
            pass
        end = time.time() + wait
        while time.time() < end and _pid():
            time.sleep(0.2)
    except Exception:  # noqa: BLE001
        pass


# ---------- the icon's picture ----------
GREEN, GREY, SLATE, ORANGE = (46, 125, 50), (107, 115, 128), (69, 80, 95), (232, 137, 43)
COLOURS = {status.WORKING: GREEN, status.IDLE: GREY, status.PAUSED: SLATE, status.ATTENTION: ORANGE}


def _glyph(state: str, x: float, y: float) -> bool:
    """Is this point (0..1) part of the white shape? A different shape for each state, not only a colour."""
    if state == status.WORKING:                                     # play
        return 0.32 <= x <= 0.76 and abs(y - 0.5) <= 0.28 * (0.76 - x) / 0.44
    if state == status.PAUSED:                                      # two bars
        return 0.25 <= y <= 0.75 and (0.29 <= x <= 0.43 or 0.57 <= x <= 0.71)
    if state == status.ATTENTION:                                   # !
        return 0.42 <= x <= 0.58 and (0.18 <= y <= 0.60 or 0.68 <= y <= 0.83)
    return 0.24 <= x <= 0.76 and any(a <= y <= a + 0.1 for a in (0.27, 0.45, 0.63))       # a stack of clips


def _inside(x: float, y: float, r: float = 0.24) -> bool:
    dx, dy = max(r - x, x - (1 - r), 0), max(r - y, y - (1 - r), 0)
    return dx * dx + dy * dy <= r * r


@functools.lru_cache(maxsize=32)
def rgba(state: str, size: int) -> bytes:
    """The icon as size*size RGBA bytes, smoothed by looking at 16 points in every pixel."""
    col, out, n = COLOURS[state], bytearray(), 4
    for py in range(size):
        for px in range(size):
            back = white = 0
            for i in range(n * n):
                x, y = (px + (i % n + 0.5) / n) / size, (py + (i // n + 0.5) / n) / size
                if _inside(x, y):
                    back += 1
                    white += _glyph(state, x, y)
            w = white / back if back else 0
            out += bytes(round(c + (255 - c) * w) for c in col) + bytes([round(255 * back / (n * n))])
    return bytes(out)


@functools.lru_cache(maxsize=32)
def png(state: str, size: int) -> bytes:
    raw, row = rgba(state, size), size * 4
    rows = b"".join(b"\0" + raw[i * row:(i + 1) * row] for i in range(size))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


# ---------- what to show, and what the menu does ----------
def menu(v: dict) -> list[tuple[str, str]]:
    """[(what it does, text)]: "" for a line that tells something (it opens the window), "-" for a divider."""
    j, out = v["job"], []
    head = v["title"]
    if j and j["pct"] is not None and head == j["what"]:
        head += f", {j['pct']}%"
    out.append(("", head))
    if j:
        if v["title"] != j["what"]:
            out.append(("", j["what"] + (f", {j['pct']}%" if j["pct"] is not None else "")))
        out += [("", _short(t)) for t in (j["name"], j["whose"]) if t]
    if v["detail"]:
        out.append(("", _short(v["detail"])))
    out += [("-", ""), ("window", "Show status"), ("web", "Open Reelsift"), ("-", "")]
    if v.get("asked"):
        out.append(("", v["asked"]))
    elif not v["running"]:
        out.append(("start", "Start the worker"))
    elif v["paused"]:
        out.append(("resume", "Resume work"))
    else:
        out.append(("pause", "Pause after this job" if j else "Pause work"))
    out.append(("hide", "Hide this icon (work goes on)"))
    return out


def _short(t: str, most: int = 60) -> str:
    return t if len(t) <= most else t[:most - 1] + "…"


class Model:
    def __init__(self):
        self.away_since = None          # the worker hasn't been there since
        self.stale = 0
        self.asked = None               # ("pause" | "resume" | "start", until)
        self.window = None              # the window's page, started when it's first wanted
        self.quit = lambda: None        # set by the icon

    def look(self) -> dict:
        d = status.read()
        now, mono = time.time(), time.monotonic()
        v = status.view(d)
        if v["running"]:
            self.away_since = None
            self.stale = self.stale + 1 if now - d["at"] > status.STALE else 0
            if 0 < self.stale < STALE_LOOKS:            # this computer just woke up, most likely
                v = status.view(d, True, d["at"])
        else:
            self.away_since = self.away_since or mono
            if d and not d.get("stopped") and mono - self.away_since < GRACE:
                v.update(state=status.IDLE, title="Starting again", detail="")
        if self.asked:
            what, until = self.asked
            there = {"pause": v["paused"], "resume": v["running"] and not v["paused"], "start": v["running"]}[what]
            if there or mono > until:
                self.asked = None
            else:
                v["asked"] = {"pause": "Pausing …", "resume": "Resuming …", "start": "Starting …"}[what]
        return v

    def leaving(self) -> bool:
        """Asked to leave (an update, or hidden from a terminal)?"""
        if os.path.exists(wpath(QUIT)):
            _remove(QUIT)
            return True
        return False

    def do(self, what: str) -> None:
        """A menu item or a button. Anything slow runs in the background: the icon never hangs."""
        if what == "hide":
            hide()
            self.quit()
            return
        if what in ("pause", "resume", "start"):
            self.asked = (what, time.monotonic() + ASKED)
        threading.Thread(target=self._do, args=(what,), daemon=True).start()

    def _do(self, what: str) -> None:
        try:
            if what == "window":
                self.window = self.window or Window(self)
                open_window(self.window.url)
            elif what == "web":
                _run("web")
            elif what == "pause":
                self._switch(("pause",))
            elif what == "resume":
                v = status.view()
                if v["editing"]:
                    self._switch(("editing", "off"))
                if v["switch_paused"] or not v["editing"]:
                    self._switch(("resume",))
            elif what == "start":
                unit = os.path.expanduser("~/.config/systemd/user/reelsift-worker.service")
                if LINUX and os.path.exists(unit):
                    subprocess.run(["systemctl", "--user", "start", "reelsift-worker"], timeout=60, check=True)
                else:
                    _run("worker", "start")
        except Exception as e:  # noqa: BLE001 - the icon stays, and the log says why
            say(f"couldn't {what}: {type(e).__name__}: {e}")
            self.asked = None

    @staticmethod
    def _switch(args: tuple) -> None:
        for i in range(3):              # Windows: the worker may be using its key file at this very moment
            r = _run("worker", *args)
            if r.returncode == 0:
                return
            time.sleep(1 + i)
        raise RuntimeError((r.stderr or "").strip().splitlines()[-1:] or r.returncode)


def _env() -> dict:
    """Linux: a worker started before the desktop doesn't know where the screen is; the session's manager does."""
    env = dict(os.environ)
    if LINUX and not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        try:
            for line in subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True,
                                       timeout=10).stdout.splitlines():
                k, _, val = line.partition("=")
                if k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE",
                         "DESKTOP_SESSION", "KDE_FULL_SESSION", "KDE_SESSION_VERSION"):
                    env[k] = val
        except (OSError, subprocess.SubprocessError):
            pass
    return env


def _run(*args: str) -> subprocess.CompletedProcess:
    from .app import _cmd
    return subprocess.run(_cmd(*args), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180, creationflags=NO_WINDOW, env=_env())


# ---------- the window ----------
class Window:
    """Serves the status page to this computer only. The address holds a random key, so other programs and websites
    can't read it or press its buttons."""

    def __init__(self, model: Model):
        self.key = secrets.token_urlsafe(18)
        handler = type("H", (_Handler,), {"model": model, "key": self.key})
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/{self.key}/"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


class _Handler(BaseHTTPRequestHandler):
    model: Model
    key = ""

    def log_message(self, *a):
        pass

    def reply(self, code: int, body: bytes = b"", ctype: str = "text/plain") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def rest(self) -> str | None:
        """The path after the key, or None when the key (or the name it was asked by) is wrong."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        parts = self.path.split("?", 1)[0].split("/", 2)
        if host not in ("127.0.0.1", "localhost") or len(parts) != 3 or \
                not secrets.compare_digest(parts[1].encode(), self.key.encode()):
            return None
        return parts[2]

    def do_GET(self):
        what = self.rest()
        if what == "":
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "status.html"), "rb") as f:
                return self.reply(200, f.read(), "text/html; charset=utf-8")
        if what == "now":
            return self.reply(200, json.dumps(self.model.look()).encode(), "application/json")
        if what and what.endswith(".png") and what[:-4] in COLOURS:
            return self.reply(200, png(what[:-4], 64), "image/png")
        self.reply(404)

    def do_POST(self):
        what = self.rest()
        if what in ("do/pause", "do/resume", "do/start", "do/web"):
            self.model.do(what[3:])
            return self.reply(200, b"{}", "application/json")
        self.reply(404)


def app_browser() -> str | None:
    """A browser that can show a page as a small window of its own."""
    if WINDOWS:
        for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
                p = os.path.join(os.environ.get(base) or "", rel)
                if os.environ.get(base) and os.path.isfile(p):
                    return p
        return None
    for name in ("microsoft-edge-stable", "microsoft-edge", "google-chrome-stable", "google-chrome", "chromium",
                 "chromium-browser", "brave", "brave-browser"):
        if shutil.which(name):
            return shutil.which(name)
    return None


def open_window(url: str) -> None:
    exe = app_browser()
    if exe:
        kw = {"creationflags": 0x00000008 | 0x00000200} if WINDOWS else {"start_new_session": True}
        subprocess.Popen([exe, f"--app={url}", "--window-size=440,700", "--no-first-run"], env=_env(), close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    elif LINUX:
        subprocess.Popen(["xdg-open", url], env=_env(), start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        import webbrowser
        webbrowser.open(url)


def _remove(name: str) -> None:
    try:
        os.remove(wpath(name))
    except OSError:
        pass


def run() -> None:
    """The process itself (`reelsift tray --serve`)."""
    why = possible()
    if why:
        say(f"no icon: {why}")
        return
    from .compress import SingleInstance
    lock = SingleInstance("tray")
    if not lock.acquire(wait=3):
        return                          # one is there already
    _remove(QUIT)
    try:
        if WINDOWS:
            from .tray_windows import show_icon
        else:
            from .tray_linux import show_icon
        show_icon(Model())
    except Exception as e:  # noqa: BLE001 - the worker doesn't need us
        say(f"no icon: {type(e).__name__}: {e}")
    finally:
        lock.release()
