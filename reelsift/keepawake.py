"""Keeping a worker's computer awake while it has hub work (and for a while after, if the hub says so).

The hub sends `keep_awake` with each heartbeat answer: {"on": true, "after_min": 30} means stay awake while working
and for 30 minutes after the last job, so the next batch can arrive; {"on": true, "always": true} keeps it awake
whenever the worker runs, work or not (1.3.6); {"on": false} lets the computer sleep even in
the middle of a job. An older hub sends nothing: then the computer is kept awake during each job, as before.

Never on battery power, never the screen, and nothing is left holding the computer awake after the worker ends:
- Windows: SetThreadExecutionState, held by this module's own thread (it ends with the process);
- macOS: `caffeinate -i -w <pid>` (ends with the worker);
- Linux: `systemd-inhibit --what=sleep:idle tail --pid=<pid> -f /dev/null` (ends with the worker).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time

WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
CHECK_SEC = 15

KEPT, OFF, IDLE, BATTERY, CANT = "kept awake", "off", "sleep allowed", "on battery", "not possible here"


def on_battery() -> bool:
    try:
        import psutil
        b = psutil.sensors_battery()
        return bool(b) and b.power_plugged is False
    except Exception:  # noqa: BLE001 - no battery, or no way to tell: treat as plugged in
        return False


class Holder:
    """Holds the computer awake or lets it go, the way this operating system does it. Called from one thread."""

    def __init__(self):
        self.proc = None
        self.held = False
        self.why = ""

    def hold(self) -> bool:
        if self.held:
            if self.proc is not None and self.proc.poll() is not None:     # the helper ended by itself
                self.proc, self.held = None, False
            else:
                return True
        try:
            if WINDOWS:
                import ctypes
                ok = ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)   # CONTINUOUS|SYSTEM
                if not ok:
                    self.why = "Windows refused"
                    return False
            elif MAC:
                self.proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                inhibit, tail = shutil.which("systemd-inhibit"), shutil.which("tail")
                if not inhibit or not tail:
                    self.why = "no systemd-inhibit"
                    return False
                self.proc = subprocess.Popen(
                    [inhibit, "--what=sleep:idle", "--who=Reelsift worker", "--why=working for the hub",
                     "--mode=block", tail, f"--pid={os.getpid()}", "-f", "/dev/null"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(0.3)
                if self.proc.poll() is not None:            # refused (no permission), or not a systemd computer
                    self.proc, self.why = None, "the system refused"
                    return False
        except Exception as e:  # noqa: BLE001 - never stop working over this
            self.proc, self.why = None, f"{type(e).__name__}"
            return False
        self.held, self.why = True, ""
        return True

    def release(self) -> None:
        if not self.held:
            return
        try:
            if WINDOWS:
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            elif self.proc is not None:
                self.proc.terminate()
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        except Exception:  # noqa: BLE001
            pass
        self.proc, self.held = None, False


class KeepAwake:
    """Decides, every few seconds, whether the computer should be kept awake, and holds or lets go."""

    def __init__(self, allowed_here: bool = True, holder: Holder | None = None, battery=on_battery,
                 clock=time.time):
        self.allowed_here = allowed_here        # reelsift.toml [compress] keep_awake: the PC owner's own choice
        self.holder = holder or Holder()
        self.battery, self.clock = battery, clock
        self.hub = None                         # the hub's {"on": bool, "after_min": int}; None: an older hub
        self.needed = False                     # the hub: others still need this computer (its files)
        self.working = 0
        self.last_work = 0.0
        self.status = IDLE
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        self._poke = threading.Event()

    # the worker tells it what's going on
    def set_hub(self, v) -> None:
        if isinstance(v, dict) and isinstance(v.get("on"), bool):
            try:
                after = max(0, min(24 * 60, int(v.get("after_min") or 0)))
            except (TypeError, ValueError):
                after = 0
            self.hub = {"on": v["on"], "after_min": after, "always": v.get("always") is True}

    def work_started(self) -> None:
        with self._lock:
            self.working += 1
            self.last_work = self.clock()
        self.poke()         # at once: a job shouldn't wait up to CHECK_SEC to be protected

    def work_ended(self) -> None:
        with self._lock:
            self.working = max(0, self.working - 1)
            self.last_work = self.clock()
        self.poke()

    def poke(self) -> None:
        if self._thread is not None:
            self._poke.set()
        else:
            self.check()

    def wanted(self) -> str:
        """What should happen now: KEPT, or the reason it isn't."""
        if not self.allowed_here:
            return OFF
        h = self.hub
        if h is not None and not h["on"]:
            return OFF
        after = h["after_min"] * 60 if h else 0
        always = bool(h and h.get("always"))     # "always on": awake whenever the worker runs, work or not
        if not (always or self.working or self.needed or (after and self.clock() - self.last_work < after)):
            return IDLE
        if self.battery():
            return BATTERY
        return KEPT

    def check(self) -> str:
        with self._lock:
            want = self.wanted()
            if want == KEPT:
                self.status = KEPT if self.holder.hold() else f"{CANT} ({self.holder.why})" if self.holder.why else CANT
            else:
                self.holder.release()
                self.status = want
            return self.status

    # its own thread: on Windows the hold belongs to the thread that asked, so every hold and release happens here
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="keep-awake", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.check()
            self._poke.wait(CHECK_SEC)
            self._poke.clear()
        with self._lock:
            self.holder.release()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._poke.set()
            self._thread.join(6)
        else:
            with self._lock:
                self.holder.release()
