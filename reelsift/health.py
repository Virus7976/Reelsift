"""What goes wrong here, counted by kind and sent with each check-in, so the hub can tell somebody while it happens.

Kinds: video (encodes), photos (batches), network (dropped transfers; not the hub being down, which is no fault of this computer) and memory (said by any of them).
One bad file is not trouble: the hub decides from how often, and whether anything of the kind still works (`row`).
"""
from __future__ import annotations

import collections
import re
import threading
import time

KINDS = ("video", "photos", "network", "memory")
HOUR = 3600
MEMORY = re.compile(r"out of memory|bad.?alloc|cannot allocate memory|memory allocation fail|MemoryError|not enough memory|insufficient memory|"
                    r"paging file is too small", re.I)
_PATH = re.compile(r"""(?:[A-Za-z]:[\\/]|\\\\|(?<![\w:/.])/(?=[\w.]+/))[^|"'<>:*?\n]*""")
PHOTO_TRIES = 3             # batches failed in a row before it waits
PHOTO_WAIT, PHOTO_WAIT_MAX = 600, 3600


def clean(text) -> str:
    """An error without folder and file names."""
    return " ".join(_PATH.sub("<file> ", str(text)).split())[:300]


class Health:
    def __init__(self, clock=time.time):
        self.clock, self.lock = clock, threading.Lock()
        self.at = {k: collections.deque(maxlen=1000) for k in KINDS}
        self.row, self.total = dict.fromkeys(KINDS, 0), dict.fromkeys(KINDS, 0)
        self.why, self.good_at = {}, {}
        self.photos_until = 0.0

    def bad(self, kind: str, why) -> None:
        why = str(why)
        with self.lock:
            for k in dict.fromkeys((kind, *(("memory",) if MEMORY.search(why) else ()))):
                self.at[k].append(self.clock())
                self.row[k] += 1
                self.total[k] += 1
                self.why[k] = clean(why)
            if kind == "photos" and self.row[kind] >= PHOTO_TRIES:
                self.photos_until = self.clock() + min(PHOTO_WAIT_MAX, PHOTO_WAIT * 2 ** (self.row[kind] - PHOTO_TRIES))

    def good(self, kind: str) -> None:
        with self.lock:
            for k in (kind, *(("memory",) if kind in ("video", "photos") else ())):     # work that needs memory got it
                self.row[k], self.good_at[k] = 0, self.clock()
            if kind == "photos":
                self.photos_until = 0.0

    def photos_wait(self) -> bool:
        """Looking at photos failed several times in a row: not now."""
        return self.clock() < self.photos_until

    def report(self) -> dict:
        with self.lock:
            t, out = self.clock(), {}
            for k in KINDS:
                hour = [x for x in self.at[k] if t - x < HOUR]
                out[k] = {**({"hour": len(hour), "row": self.row[k], "total": self.total[k], "bad_ago": round(t - self.at[k][-1]), "why": self.why[k],
                              **({"since_ago": round(t - hour[0])} if hour else {})} if self.at[k] else {}),
                          **({"good_ago": round(t - self.good_at[k])} if k in self.good_at else {})}
            return {k: v for k, v in out.items() if v}


def is_network(e: BaseException) -> bool:
    import urllib.error
    return isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError)) or type(e).__name__ == "HubDown"
