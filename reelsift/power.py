"""Waking computers for hub work, and putting them back to sleep when it's done.

Waking: a sleeping computer listens for a "magic packet" (Wake-on-LAN) with its network card's address. The hub
often runs in a container that can't send one to the home network, so it asks a worker that is awake to send it.

Sleeping: only what the hub allows (`sleep` in the heartbeat's answer), only after a while without work, and never
while anything speaks against it (reason_to_stay): someone used the computer in the last 15 minutes or that can't be
told, a game runs, another program keeps the computer or its screen on (a film), another computer is getting files
from here, or it runs on battery (then the computer's own settings decide).
"""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import time

WINDOWS = os.name == "nt"
LINUX = sys.platform.startswith("linux")
MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
UNUSED_SEC = 15 * 60        # nobody touched the computer for this long
NO_WORK_SEC = 10 * 60       # and there was no work for this long (the hub may ask for longer)
FAILED_WAIT = 3600          # it wouldn't sleep: not again for this long


def _net(ip: str) -> dict:
    """The network card that has this address: {"name", "mac", "broadcast"} or {}."""
    import psutil
    for name, addrs in psutil.net_if_addrs().items():
        v4 = next((a for a in addrs if a.family == socket.AF_INET and a.address == ip), None)
        if not v4:
            continue
        mac = next((a.address for a in addrs if a.family == psutil.AF_LINK), "").replace("-", ":").lower()
        if not MAC_RE.match(mac) or mac == "00:00:00:00:00:00":
            return {}
        net = ipaddress.ip_network(f"{ip}/{v4.netmask or '255.255.255.0'}", strict=False)
        return {"name": name, "mac": mac, "broadcast": str(net.broadcast_address)}
    return {}


def ip_towards(url: str) -> str:
    """This computer's address on the way to the hub, when the hub is on the home network: with a VPN on, the usual look
    (util.lan_ip) can find the VPN instead of the network card."""
    from urllib.parse import urlsplit
    from .util import lan_ip
    try:
        host = socket.gethostbyname(urlsplit(url).hostname or "")
        if ipaddress.ip_address(host).is_private and not host.startswith("127."):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((host, 9))            # (sends nothing)
                return s.getsockname()[0]
    except (OSError, ValueError):
        pass
    return lan_ip()


def _wifi(name: str) -> bool:
    return os.path.isdir(f"/sys/class/net/{name}/wireless") if LINUX else bool(re.search(r"wi-?fi|wireless|wlan", name, re.I))


def _speed(name: str) -> int | None:
    """How fast this card's connection is, in Mbps, or None. Linux says it for a cable; for Wi-Fi, `iw` does."""
    import psutil
    st = psutil.net_if_stats().get(name)
    if st and 0 < st.speed < 1_000_000:         # (Windows says 4 billion when it doesn't know)
        return st.speed
    if LINUX and _wifi(name) and shutil.which("iw"):
        try:
            r = subprocess.run(["iw", "dev", name, "link"], capture_output=True, text=True, timeout=5).stdout
            m = re.search(r"tx bitrate:\s*([\d.]+)", r)
            return round(float(m[1])) if m else None
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


_traffic = None             # (card, time, bytes in, bytes out) at the last look
_rates = {}


def network(ip: str, t: float | None = None) -> dict:
    """The network card the hub is reached through: {"down", "up": bytes a second since the last look, "mbps": the speed of
    its connection or None when the system can't tell, "wifi"}. {} at the first look, or when it can't be read."""
    global _traffic, _rates
    import psutil
    t = time.monotonic() if t is None else t
    name = next((n for n, addrs in psutil.net_if_addrs().items() if any(a.family == socket.AF_INET and a.address == ip for a in addrs)), None)
    c = psutil.net_io_counters(pernic=True).get(name) if name else None
    if not c:
        _traffic, _rates = None, {}
        return {}
    last = _traffic
    if last and last[0] == name and t - last[1] < 1:
        return _rates                           # asked twice at once: too short to say anything
    _traffic, _rates = (name, t, c.bytes_recv, c.bytes_sent), {}
    if last and last[0] == name and c.bytes_recv >= last[2] and c.bytes_sent >= last[3]:
        _rates = {"down": round((c.bytes_recv - last[2]) / (t - last[1])), "up": round((c.bytes_sent - last[3]) / (t - last[1])),
                  "mbps": _speed(name), "wifi": _wifi(name)}
    return _rates


def info(ip: str) -> dict:
    """What the hub needs to wake this computer later: part of the heartbeat."""
    out = {"v": 1, "can_sleep": bool(WINDOWS or (LINUX and shutil.which("systemctl")))}
    try:
        import psutil
        n = _net(ip) if ip else {}
        if n:
            out.update(mac=n["mac"], broadcast=n["broadcast"], ip=ip, wifi=_wifi(n["name"]))
        b = psutil.sensors_battery()
        out["battery"] = bool(b) and b.power_plugged is False
    except Exception:  # noqa: BLE001 - the heartbeat must still go
        pass
    return out


def packet(mac: str) -> bytes:
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16


def wake(targets, sock=None) -> int:
    """Send the wake-up packet for each {"mac", "broadcast"}: to home network addresses only. How many were sent."""
    n = 0
    for t in targets if isinstance(targets, list) else ():
        mac = str(t.get("mac") or "").lower() if isinstance(t, dict) else ""
        if not MAC_RE.match(mac):
            continue
        to = ["255.255.255.255"]
        try:
            b = ipaddress.ip_address(str(t.get("broadcast") or ""))
            if b.version == 4 and b.is_private and str(b) not in to:
                to.append(str(b))
        except ValueError:
            pass
        s = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sent = False
            for addr in to:
                for port in (9, 7):
                    try:
                        s.sendto(packet(mac), (addr, port)); sent = True
                    except OSError:
                        pass
            n += sent
        finally:
            if sock is None:
                s.close()
    return n


# ---- may it sleep now?
def unused_seconds() -> float | None:
    """Seconds since someone used this computer, or None when that can't be told."""
    if WINDOWS:
        from .worker import idle_seconds
        return idle_seconds()
    if LINUX:                   # the desktop tells the system when it's idle; one that doesn't always counts as in use
        idle, since = _logind("IdleHint"), _logind("IdleSinceHintMonotonic")
        if idle != "true":
            return None if idle is None else 0.0
        try:
            return max(0.0, time.clock_gettime(time.CLOCK_MONOTONIC) - int(since) / 1e6)
        except (TypeError, ValueError):
            return None
    return None


def _logind(name: str) -> str | None:
    """One value from the Linux service that manages sleep, or None."""
    try:
        r = subprocess.run(["busctl", "get-property", "org.freedesktop.login1", "/org/freedesktop/login1",
                            "org.freedesktop.login1.Manager", name], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip().split(" ", 1)[1].strip('"') if not r.returncode and " " in r.stdout.strip() else None


def held_awake() -> bool | None:
    """Another program keeps the computer or its screen on (None: can't tell). Asked when Reelsift itself doesn't."""
    if WINDOWS:
        try:
            import ctypes
            st = ctypes.c_ulong(0)
            if ctypes.windll.powrprof.CallNtPowerInformation(16, None, 0, ctypes.byref(st), ctypes.sizeof(st)):
                return None                         # 16: SystemExecutionState
            return bool(st.value & 0x3)             # SYSTEM_REQUIRED | DISPLAY_REQUIRED
        except Exception:  # noqa: BLE001
            return None
    if LINUX:
        v = _logind("BlockInhibited")
        return None if v is None else bool({"sleep", "idle"} & set(v.split(":")))
    return None


def reason_to_stay(sending: bool = False, scanning: bool = False) -> str:
    """Why this computer must not be put to sleep now, or "" when nothing speaks against it."""
    from . import keepawake
    from .compress import running_game
    if sending:
        return "another computer is getting files from here"
    if scanning:
        return "Reelsift is scanning"
    if keepawake.on_battery():
        return "on battery: the computer decides"
    s = unused_seconds()
    if s is None:
        return "can't tell whether someone is using it"
    if s < UNUSED_SEC:
        return "someone used it a moment ago"
    g = running_game()
    if g:
        return f"{g} is running"
    h = held_awake()
    if h is None:
        return "can't tell whether another program needs it on"
    return "another program keeps it on" if h else ""


# ---- sleep
def _windows_sleep() -> bool:
    import ctypes
    from ctypes import wintypes

    class LUID_ATTR(ctypes.Structure):
        _pack_ = 4
        _fields_ = [("count", wintypes.DWORD), ("low", wintypes.DWORD), ("high", wintypes.LONG), ("attr", wintypes.DWORD)]
    adv, k32 = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p]
    adv.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                          ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    tok, p = wintypes.HANDLE(), LUID_ATTR(1, 0, 0, 2)
    if adv.OpenProcessToken(k32.GetCurrentProcess(), 0x28, ctypes.byref(tok)):      # the right to sleep must be switched on
        if adv.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(p, 4)):
            adv.AdjustTokenPrivileges(tok, False, ctypes.byref(p), 0, None, None)
        k32.CloseHandle(tok)
    return bool(ctypes.WinDLL("powrprof").SetSuspendState(False, False, False))     # returns after waking up


def sleep_now() -> tuple[bool, str]:
    """Put the computer to sleep; returns after it woke up: (it slept, why not)."""
    wall, mono = time.time(), time.monotonic()
    try:
        if WINDOWS:
            if not _windows_sleep():
                return False, "Windows wouldn't sleep (some PCs only have the kind of sleep a program can't start)"
            return True, ""
        r = subprocess.run(["systemctl", "suspend", "--check-inhibitors=yes"], capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL)
        if r.returncode:
            return False, (r.stderr.strip().splitlines() or ["the system refused"])[-1][:200]
    except Exception as e:  # noqa: BLE001 - never stop working over this
        return False, f"{type(e).__name__}: {e}"[:200]
    for _ in range(60):             # suspend answers at once and sleeps a moment later: then the clock jumps
        time.sleep(1)
        if (time.time() - wall) - (time.monotonic() - mono) > 5:
            return True, ""
    return False, "it didn't go to sleep"


class Sleeper:
    """Decides when: the worker says when it had work and when it had none."""

    def __init__(self, clock=time.time, stay=reason_to_stay, sleep=sleep_now):
        self.clock, self.stay, self.sleep = clock, stay, sleep
        self.hub = None                 # the hub's {"ok": bool, "after_min": int}; None: an older hub, never sleep
        self.last_work = clock()        # starting counts: not to sleep right after someone switched it on
        self.not_before = 0.0
        self.why = ""                   # what keeps it from sleeping, for the hub's page

    def set_hub(self, v) -> None:
        if isinstance(v, dict) and v.get("ok") is True:
            m = v.get("after_min")
            m = m if isinstance(m, (int, float)) and not isinstance(m, bool) else 0
            self.hub = {"after": max(NO_WORK_SEC, min(1440, m) * 60)}
        else:
            self.hub, self.why = None, ""

    def worked(self) -> None:
        self.last_work = self.clock()

    def due(self, **now) -> bool:
        t = self.clock()
        if self.hub is None or t < self.not_before or t - self.last_work < self.hub["after"]:
            return False
        self.why = self.stay(**now)
        return not self.why

    def go(self) -> bool:
        ok, self.why = self.sleep()
        self.worked()                   # awake again (or it wouldn't): a fresh wait either way
        if not ok:
            self.not_before = self.clock() + FAILED_WAIT
        return ok
