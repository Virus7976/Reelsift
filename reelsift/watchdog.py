"""Keep the hub worker running, and make sure its hub hears why when it doesn't.

`reelsift worker` runs this watchdog. It starts the real worker as a child process and waits for it:

- a clean stop (exit 0) ends the watchdog too;
- RESTART (a restart, or an update that installed new code) starts everything again, the watchdog included, so
  both run the newest code;
- UPDATE: the worker handed over a version to install. With the worker gone, the watchdog stops the other Reelsift
  programs from this install (Windows won't let pip replace a file one of them has open), installs it, starts them
  again and then itself and the worker, on the new version (or the old one, put back, if it failed);
- FATAL (the hub doesn't know this computer, ffmpeg is missing) stops at once: trying again can't help;
- anything else is a crash: start the worker again after a wait that grows (10 s up to 30 min). After
  GIVE_UP_AFTER crashes within an hour, tell the hub and stop the worker. The watchdog itself stays, checking in
  with the hub every PARK_BEAT seconds, so the hub can still: Restart (try again), Update now (install the version
  the hub asks for: an older one to go back, or a newer one with the fix) or Get log.

Crash reports are written to an outbox on disk *before* anything is sent, then sent to the hub until it confirms,
so a crash while the hub is unreachable still arrives later. The worker writes one itself when it can (with the
traceback); when it can't (killed, out of memory, a crash inside a native library), the watchdog writes one from
outside with the exit code, the error output and the end of the log. The hub can also ask for the log at any time.
"""
from __future__ import annotations

import faulthandler
import json
import os
import re
import signal
import subprocess
import sys
import time
import traceback
import uuid

from . import __version__, status
from .util import NO_WINDOW, WINDOWS, log, wpath

RESTART = 75                # "start me again" (restart, or an update installed new code)
UPDATE = 77                 # "install the version I handed over, with nothing of Reelsift running, then start again"
FATAL = 78                  # "don't start me again": nothing will change by trying
STALLED = 76                # the watchdog stopped a stuck worker (counted like a crash: started again after a wait)
ENV = "REELSIFT_WATCHED"    # set for the worker the watchdog starts
WAITS = (10, 60, 300, 900, 1800)
GIVE_UP_AFTER = 5           # crashes within WINDOW
WINDOW = 3600
CALM = 3600                 # running this long without crashing starts the waits from the beginning again
OUTBOX_MAX = 30             # reports kept while the hub can't take them (oldest dropped first)
OUTBOX_DAYS = 14
TEXT_MAX = 150_000
LOG_LINES = 400
PARK_BEAT = 120             # how often a stopped watchdog checks in with the hub
STALL_SEC = 1800            # the worker's progress mark hasn't moved this long: it's stuck, start it again
WATCH_POLL = 30             # how often the watchdog looks at that mark
PROGRESS = "progress"       # the mark: a file the worker touches whenever real work happens (worker.alive)


def say(*a):
    log(*a, file="worker.log")


def watched() -> bool:
    return os.environ.get(ENV) == "1"


# ---- reports: written to disk first, then sent until the hub confirms
def outbox() -> str:
    d = wpath("reports")
    os.makedirs(d, exist_ok=True)
    return d


def tail(name: str, lines: int = LOG_LINES) -> str:
    try:
        with open(wpath(name), "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400_000))
            return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-lines:])
    except OSError:
        return ""


def hide_secrets(text: str) -> str:
    from .worker import load_key
    tok = load_key().get("token")
    if tok:
        text = text.replace(tok, "[hidden]")
    return re.sub(r"(?i)(bearer\s+)\S+", r"\1[hidden]", text)


def logs_text(lines: int = LOG_LINES) -> str:
    parts = []
    for name, title in (("worker.log", "worker.log"), ("worker-errors.log", "error output"),
                        ("faults.log", "hard crashes")):
        t = tail(name, lines if name == "worker.log" else 80)
        if t.strip():
            parts.append(f"===== {title} (last lines) =====\n{t}")
    return "\n\n".join(parts)


def write_report(kind: str, summary: str, text: str = "") -> str:
    """kind: crash | fatal | gave_up | log. Returns its id. Never raises."""
    rid = uuid.uuid4().hex
    try:
        body = {"id": rid, "kind": kind, "at": time.time(), "version": f"reelsift {__version__}",
                "summary": hide_secrets(summary)[:300], "text": hide_secrets(text)[-TEXT_MAX:]}
        d = outbox()
        tmp = os.path.join(d, f".{rid}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(body, f)
        os.replace(tmp, os.path.join(d, f"{int(time.time())}-{rid}.json"))
        prune_outbox()
    except Exception:  # noqa: BLE001 - reporting must never be what breaks
        pass
    return rid


def prune_outbox() -> None:
    d = outbox()
    files = sorted(f for f in os.listdir(d) if f.endswith(".json"))
    old = time.time() - OUTBOX_DAYS * 86400
    for i, f in enumerate(files):
        p = os.path.join(d, f)
        try:
            if i < len(files) - OUTBOX_MAX or os.path.getmtime(p) < old:
                os.remove(p)
        except OSError:
            pass


def send_outbox(hub=None) -> int:
    """Send waiting reports, oldest first; each is removed once the hub confirms it. Returns how many went."""
    try:
        if hub is None:
            from .worker import Hub, load_key
            k = load_key()
            if not k.get("token"):
                return 0
            hub = Hub(k["hub"], k["token"])
        d = outbox()
        sent = 0
        for f in sorted(f for f in os.listdir(d) if f.endswith(".json")):
            p = os.path.join(d, f)
            try:
                with open(p, encoding="utf-8") as fh:
                    body = json.load(fh)
            except (OSError, ValueError):
                os.remove(p)
                continue
            code, _ = hub.call("POST", "/api/v1/worker/report", body, timeout=30, wait_busy=False)
            if code == 200:
                os.remove(p)
                sent += 1
            elif code in (400, 413, 422):
                os.remove(p)                # the hub will never take this one
            else:
                break                       # not reachable, or an older hub: keep them for later
        return sent
    except Exception:  # noqa: BLE001
        return 0


# ---- inside the worker the watchdog started
def child_setup() -> None:
    """Hard crashes (inside a native library) leave a traceback in faults.log; other crashes write a report."""
    try:
        faulthandler.enable(open(wpath("faults.log"), "a"))     # noqa: SIM115 - must stay open
    except OSError:
        pass
    old = sys.excepthook

    def hook(t, e, tb):
        text = "".join(traceback.format_exception(t, e, tb))
        say("the worker crashed:\n" + text)
        write_report("crash", f"{t.__name__}: {e}", text + "\n\n" + logs_text())
        mark_reported()
        old(t, e, tb)
    sys.excepthook = hook


def mark_reported() -> None:
    mark_reported_for(os.getpid())


def mark_reported_for(pid: int) -> None:
    try:
        open(wpath(f"reported-{pid}"), "w").close()
    except OSError:
        pass


def kill_tree(p: subprocess.Popen) -> None:
    """Stop the worker and whatever it started (ffmpeg), so nothing is left holding files or the graphics card."""
    try:
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=30,
                           creationflags=NO_WINDOW)
        else:
            os.killpg(p.pid, 9)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        p.kill()
    except OSError:
        pass
    try:
        p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        pass


def child_exit(code: int) -> None:
    """Leave now, handing `code` to the watchdog (the worker lock is let go first)."""
    from .compress import SingleInstance
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            try:
                stream.flush()
            except (OSError, ValueError):
                pass
    SingleInstance("worker").release()
    os._exit(code)


def run_child() -> None:
    """The worker, under the watchdog: map how it ended onto an exit code."""
    from . import worker
    child_setup()
    try:
        worker.main()
    except SystemExit as e:
        if isinstance(e.code, str):         # a reason to stop for good: tell the hub, don't start again
            say(e.code)
            status.note_stopped(e.code)
            write_report("fatal", e.code, logs_text())
            mark_reported()
            send_outbox()
            return child_exit(FATAL)
        raise
    except KeyboardInterrupt:
        child_exit(0)


# ---- the watchdog itself
def console_ok() -> bool:
    """True when this process has a console (or other output) worth passing on to the worker."""
    try:
        return sys.stdout is not None and sys.stdout.fileno() >= 0
    except (OSError, ValueError, AttributeError):
        return False


def tray_icon(do: str) -> None:
    """tray.start or tray.ask_quit. Whatever is wrong with the icon, even its code not loading, stays in here."""
    try:
        from . import tray
        getattr(tray, do)()
    except Exception as e:  # noqa: BLE001
        say(f"watchdog: no tray icon ({do}: {type(e).__name__}: {e}); work goes on")


# ---- the watchdog itself
def child_cmd() -> list[str]:
    from .autostart import _cmd
    return _cmd("worker")


class Watchdog:
    def __init__(self, cmd=None, waits=WAITS, clock=time.time, sleep=time.sleep):
        self.cmd = cmd or child_cmd()
        self.waits, self.clock, self.sleep = waits, clock, sleep
        self.crashes: list[float] = []
        self.streak = 0                     # crashes since the worker last ran calmly

    def start(self) -> subprocess.Popen:
        errs = wpath("worker-errors.log")
        try:
            if os.path.getsize(errs) > 1_000_000:
                os.replace(errs, errs + ".old")
        except OSError:
            pass
        env = {**os.environ, ENV: "1"}
        # its own process group off Windows, so a stuck worker can be stopped together with its ffmpeg (kill_tree)
        kw = {"creationflags": NO_WINDOW} if WINDOWS else {"start_new_session": True}
        # Without a console (Windows, started in the background) the worker must not inherit our missing one:
        # printing to it fails with "Invalid argument". Give it nowhere instead; worker.log has everything.
        out = None if console_ok() else subprocess.DEVNULL
        return subprocess.Popen(self.cmd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=open(errs, "ab"),  # noqa: SIM115
                                **kw)

    def wait_before_next(self, seconds: float) -> bool:
        """Wait, unless asked to stop (False) or to start again now (True, early)."""
        end = self.clock() + seconds
        while self.clock() < end:
            if os.path.exists(wpath("STOP")):
                return False
            if os.path.exists(wpath("RESTART")):
                try:
                    os.remove(wpath("RESTART"))
                except OSError:
                    pass
                return True
            self.sleep(1)
        return True

    def run(self) -> int:
        """Returns RESTART when everything should start again on new code, else 0."""
        while True:
            code = self.watch()
            if code != "parked":
                return code
            code = self.park()
            if code != "again":
                return code
            self.crashes, self.streak = [], 0

    def watch(self):
        while True:
            if os.path.exists(wpath("STOP")):
                try:
                    os.remove(wpath("STOP"))
                except OSError:
                    pass
                return 0
            started = self.clock()
            p = self.start()
            code = self.wait_child(p, started)
            ran = self.clock() - started
            if code == 0:
                return 0
            if code == RESTART:
                return RESTART
            if code == UPDATE:
                from . import selfupdate
                if self.update(selfupdate.handed_over()) == RESTART:
                    return RESTART
                continue                    # not installed: the worker starts again on what it was (not a crash)
            if code == FATAL:
                send_outbox()
                return 0
            self.crashed(p.pid, code, ran)
            if self.give_up():
                return "parked"
            wait = self.waits[min(self.streak - 1, len(self.waits) - 1)]
            if code == STALLED:
                say(f"watchdog: starting the worker again in {wait} s")
            else:
                say(f"watchdog: the worker stopped unexpectedly (exit code {code}); starting it again in {wait} s")
            status.note_stopped("It was stuck." if code == STALLED else "It stopped unexpectedly. The log says more.",
                                again_at=time.time() + wait)
            if not self.wait_before_next(wait):
                return 0

    def wait_child(self, p: subprocess.Popen, started: float) -> int:
        """The worker's exit code. A worker whose progress mark stops moving is stuck (a hung download or ffmpeg, a
        frozen library): its stacks are already in faults.log (it arms that itself), so report it, stop it and
        everything it started, and hand back an exit code like a crash's."""
        while True:
            try:
                return p.wait(timeout=WATCH_POLL)
            except subprocess.TimeoutExpired:
                pass
            except KeyboardInterrupt:       # Ctrl+C reaches only us (the worker has its own group): pass it on
                if not WINDOWS:
                    try:
                        os.killpg(p.pid, signal.SIGINT)
                        p.wait(timeout=60)
                    except (OSError, subprocess.TimeoutExpired):
                        kill_tree(p)
                raise
            try:
                last = max(started, os.path.getmtime(wpath(PROGRESS)))
            except OSError:
                last = started
            idle = self.clock() - last
            if idle < STALL_SEC:
                continue
            say(f"watchdog: the worker has made no progress for {idle / 60:.0f} minutes: stopping it and starting "
                "it again")
            write_report("stalled", f"the worker was stuck (no progress for {idle / 60:.0f} minutes): started again",
                         logs_text())
            mark_reported_for(p.pid)
            kill_tree(p)
            return STALLED

    def crashed(self, pid: int, code: int, ran: float) -> None:
        now = self.clock()
        if ran >= CALM:
            self.streak = 0
        self.streak += 1
        self.crashes = [t for t in self.crashes if now - t < WINDOW] + [now]
        marker = wpath(f"reported-{pid}")
        if os.path.exists(marker):          # the worker wrote its own report, with its traceback
            try:
                os.remove(marker)
            except OSError:
                pass
        else:
            how = f"exit code {code}" + (" (killed)" if code < 0 or code in (137, 143, -9, 3221225477) else "")
            write_report("crash", f"the worker stopped unexpectedly: {how}, after {ran:.0f} s", logs_text())
        send_outbox()

    def give_up(self) -> bool:
        if len(self.crashes) < GIVE_UP_AFTER:
            return False
        msg = (f"stopped after {len(self.crashes)} crashes within an hour. From the hub: Restart tries again, "
               "Update now installs the version the hub asks for (an older one to go back)")
        self.parked_why = msg
        status.note_stopped(msg[0].upper() + msg[1:])
        say("watchdog: " + msg)
        write_report("gave_up", msg, logs_text())
        send_outbox()
        return True


    def update(self, version: str):
        """Install `version` with no worker and no other Reelsift program running; start the others again either
        way. RESTART when it's installed, else "again"."""
        from . import selfupdate
        if not version:
            return "again"
        tray_icon("ask_quit")               # it leaves by itself, so no dead icon stays behind
        saved = selfupdate.stop_others()
        try:
            ok = selfupdate.apply(version)
        finally:
            selfupdate.start_again(saved)
            tray_icon("start")              # a second one (the new watchdog starts it too) finds the first and leaves
        return RESTART if ok else "again"

    def park(self, hub=None):
        """The worker is stopped: check in with the hub and do what it asks. Returns "again" (start the worker
        again), RESTART (a different version is installed: start everything again) or 0 (stop)."""
        from . import selfupdate
        from .worker import Hub, load_key
        if hub is None:
            k = load_key()
            hub = Hub(k.get("hub", ""), k.get("token"))
        why = getattr(self, "parked_why", "stopped after repeated crashes")
        while True:
            code, r = hub.call("POST", "/api/v1/worker/heartbeat",
                               {"version": f"reelsift {__version__}", "state": "paused", "state_reason": why[:200],
                                "done_command": selfupdate.done_command(), "caps": {"problem": why}},
                               timeout=30, wait_busy=False)
            if code == 401:
                return 0
            send_outbox(hub)
            c = r.get("command") if code == 200 and isinstance(r, dict) else None
            if isinstance(c, dict) and isinstance(c.get("id"), int) and c["id"] != selfupdate.done_command():
                selfupdate.note_command(c["id"])
                if c.get("do") == "restart":
                    say("watchdog: the hub asked to try again")
                    return "again"
                if c.get("do") == "send_log":
                    write_report("log", "the log, as the hub asked (the worker is stopped)", logs_text())
                    send_outbox(hub)
                    continue
                if c.get("do") == "update":
                    selfupdate.forget_latest()
                    v = selfupdate.target(r.get("reelsift"))
                    if not v:
                        why = f"{why.split(' | ')[0]} | Update now: nothing to install (the hub asks for " \
                              f"{r.get('reelsift') or 'nothing'}, this is {__version__})"
                        continue
                    say(f"watchdog: the hub asked for {v}: installing it")
                    if self.update(v) == RESTART:
                        return RESTART
                    why = f"{why.split(' | ')[0]} | update to {v} failed: {selfupdate.status() or 'see the log'}"
                    continue
            end = self.clock() + PARK_BEAT
            while self.clock() < end:
                if os.path.exists(wpath("STOP")):
                    try:
                        os.remove(wpath("STOP"))
                    except OSError:
                        pass
                    return 0
                if os.path.exists(wpath("RESTART")):
                    try:
                        os.remove(wpath("RESTART"))
                    except OSError:
                        pass
                    return "again"
                self.sleep(1)


def main() -> None:
    """`reelsift worker`: run the worker under the watchdog (one watchdog per computer)."""
    from .compress import SingleInstance
    lock = SingleInstance("watchdog")
    if not lock.acquire():
        print("The worker is already running on this computer (`reelsift worker status` shows it)."); return
    try:
        tray_icon("start")                  # the icon on this computer: its own process, and never our problem
        send_outbox()                       # anything left from last time
        code = Watchdog().run()
    finally:
        lock.release()
    if code == RESTART:
        from . import selfupdate
        selfupdate.restart()                # the watchdog starts again too, on the new code
