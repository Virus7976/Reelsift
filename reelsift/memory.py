"""How much memory is promised to programs here, and how much can be: what really runs out.

Windows promises memory before it is used ("committed"), up to a limit: the memory plus the page file. At the limit every
program fails, while the physical memory can look half free. On Linux and macOS it is the memory plus the swap in use.
"""
from __future__ import annotations

import collections
import shutil
import threading
import time

from .util import WINDOWS

FULL, AGAIN = 90, 85        # %: no new work from here; work again below that
TIGHT = 75                  # %: from here it is worth knowing which programs use it
MANY_HANDLES = 10_000       # a program that holds more is usually leaking
LOOK, WHO = 5, 600          # seconds an answer is good for: the figures, the programs (looking at each takes a while)

_lock = threading.Lock()
_last: tuple[float, dict] = (-1e9, {})
_who: tuple[float, dict] = (-1e9, {})
_full = False


def page_file_max(entries, physical: int, now: int, drive) -> int:
    """How big the page files can get, from Windows' own list of them ("C:\\pagefile.sys 1024 4096" in MB; without sizes, or
    0 0, Windows manages it). `now`: how big they are together. `drive(letter)`: that drive's (total, free) bytes."""
    most = 0
    for e in entries:
        path, _, sizes = str(e).strip().lower().partition(".sys")
        if not path:
            continue
        n = [int(x) for x in sizes.split() if x.isdigit()]
        total, free = drive(path[:1])
        big = n[1] << 20 if len(n) > 1 and n[1] else min(max(3 * physical, 4 << 30), total // 8)
        most += min(big, now + free)
    return max(most, now)


def _windows() -> dict:
    import ctypes
    import os
    import winreg

    class Info(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32)] + [(n, ctypes.c_size_t) for n in (
            "total", "limit", "peak", "physical", "available", "cache", "kernel", "paged", "nonpaged", "page")] + [
            (n, ctypes.c_uint32) for n in ("handles", "processes", "threads")]
    i = Info()
    i.cb = ctypes.sizeof(i)
    if not ctypes.windll.kernel32.K32GetPerformanceInfo(ctypes.byref(i), i.cb):
        return {}
    used, limit, physical = i.total * i.page, i.limit * i.page, i.physical * i.page
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management") as k:
            entries = winreg.QueryValueEx(k, "PagingFiles")[0]

        def drive(letter):
            du = shutil.disk_usage((letter + ":" if letter.isalpha() else os.environ.get("SystemDrive", "C:")) + "\\")
            return du.total, du.free
        limit = max(limit, physical + page_file_max(entries, physical, max(0, limit - physical), drive))
    except (OSError, ValueError):
        pass                                    # then what it is now
    return {"used": used, "limit": limit}


def _other() -> dict:
    import psutil
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    return {"used": vm.total - vm.available + sw.used, "limit": vm.total + sw.total}


def read() -> dict:
    """{"used", "limit"} in bytes; {} when this computer can't say."""
    global _last
    with _lock:
        if time.monotonic() - _last[0] < LOOK:
            return _last[1]
        try:
            r = _windows() if WINDOWS else _other()
        except Exception:  # noqa: BLE001 - only a figure
            r = {}
        _last = (time.monotonic(), r if r.get("limit") else {})
        return _last[1]


def percent() -> float | None:
    r = read()
    return 100 * r["used"] / r["limit"] if r else None


def full() -> bool:
    """Too little is left to start something. Once full, it takes a bit more than one freed program to go on."""
    global _full
    p = percent()
    _full = p is not None and p >= (AGAIN if _full else FULL)
    return _full


def programs() -> dict:
    """{"top": [{name, bytes}], "handles": [{name, n}]}: who uses most, and who holds far too much open. Names of programs only."""
    global _who
    import psutil
    if time.monotonic() - _who[0] < WHO:
        return _who[1]
    size, many = collections.Counter(), collections.Counter()
    for p in psutil.process_iter():
        try:
            name = p.name()[:40]
            if not name or p.pid in (0, 4):     # Windows itself
                continue
            m = p.memory_info()
            size[name] += getattr(m, "private", None) or m.rss
            if WINDOWS:
                many[name] = max(many[name], p.num_handles())
        except (psutil.Error, OSError):
            continue
    _who = (time.monotonic(), {"top": [{"name": n, "bytes": b} for n, b in size.most_common(3) if b > 300e6],
                               "handles": [{"name": n, "n": c} for n, c in many.most_common(3) if c >= MANY_HANDLES]})
    return _who[1]


def report() -> dict:
    """For the hub, with the other load figures."""
    r, p = read(), percent()
    if not r:
        return {}
    if p >= TIGHT:
        try:
            return {**r, **programs()}
        except Exception:  # noqa: BLE001 - the figures matter more
            pass
    return dict(r)
