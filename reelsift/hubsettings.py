"""The worker's settings, kept the same on this computer and on the media hub, and making way for the person at
the PC.

Settings: paused, editing, pause_for_games, back_off (with back_off_cpu and back_off_gpu), analyse and local_files
(shrinking this computer's own videos when the hub asks). They live in
the worker's key file next to its hub key. A change made here (`reelsift worker pause`, `resume`, `editing`) is
kept as a change to send; every heartbeat sends the settings as they are, the hub's revision this computer applied,
and those changes. A hub that keeps settings answers with its settings and revision, which are applied when the
revision is newer. No clocks are compared. A hub that doesn't (older) never answers with settings, and nothing
changes.
"""
from __future__ import annotations

from .config import cfg

DEFAULTS = {"paused": False, "editing": False, "pause_for_games": True, "back_off": True, "back_off_cpu": 50,
            "back_off_gpu": 30, "analyse": True, "local_files": True}
RANGE = {"back_off_cpu": (10, 95), "back_off_gpu": (5, 95)}


def clean(values) -> dict:
    """Only known settings, with values of the right kind (numbers kept in range)."""
    out = {}
    if not isinstance(values, dict):
        return out
    for k, v in values.items():
        if k not in DEFAULTS:
            continue
        if isinstance(DEFAULTS[k], bool):
            if isinstance(v, bool):
                out[k] = v
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            lo, hi = RANGE.get(k, (0, 100))
            out[k] = int(min(hi, max(lo, v)))
    return out


def now(k: dict) -> dict:
    """The settings in force, from the key file `k`: what the hub (or this computer) set, else reelsift.toml."""
    c = cfg()
    s = dict(DEFAULTS, pause_for_games=bool(c["compress"]["pause_for_games"]), analyse=bool(c["worker"]["analyse"]),
             local_files=bool(c["worker"].get("local_files", True)))
    s.update(clean(k.get("settings")))
    s["paused"], s["editing"] = bool(k.get("paused")), bool(k.get("editing"))   # the switches kept since 1.0
    return s


def change(k: dict, name: str, value) -> None:
    """A setting changed on this computer: in force now, and sent to the hub with the next heartbeat."""
    if name in ("paused", "editing"):
        k[name] = bool(value)
    else:
        k.setdefault("settings", {})[name] = value
    k.setdefault("changes", {})[name] = value


def heartbeat_part(k: dict) -> dict:
    """What the heartbeat carries: the settings, the hub revision applied, and the changes not yet sent."""
    out = {"settings": now(k), "settings_rev": int(k.get("settings_rev") or 0)}
    if k.get("changes"):
        out["changes"] = dict(k["changes"])
    return out


def apply(k: dict, reply, sent: dict | None) -> bool:
    """The hub's answer to a heartbeat that carried `sent` changes. Changes the hub has now are no longer sent;
    newer settings from the hub are applied (except changes made here since, which go with the next heartbeat).
    True when `k` changed and needs saving."""
    if not isinstance(reply, dict) or not isinstance(reply.get("settings"), dict):
        return False
    rev = reply.get("settings_rev")
    if not isinstance(rev, int) or isinstance(rev, bool):
        return False
    pending = dict(k.get("changes") or {})
    for name, v in (sent or {}).items():
        if name in pending and pending[name] == v:
            del pending[name]
    if rev <= int(k.get("settings_rev") or 0) and pending == (k.get("changes") or {}):
        return False
    if rev > int(k.get("settings_rev") or 0) or sent:
        vals = clean(reply["settings"])
        vals.update(pending)                       # changed here after that heartbeat left: still ours to send
        for name in ("paused", "editing"):
            if name in vals:
                k[name] = bool(vals.pop(name))
        k["settings"] = vals
        k["settings_rev"] = rev
    k["changes"] = pending
    return True


class BackOff:
    """Make way for the person at the PC. While the keyboard or mouse was used in the last 2 minutes and other
    programs use more than `cpu`% CPU or `gpu`% of the graphics card for 30 seconds: hold the job (suspend it, not
    cancel). Let it go on when they drop under 25% CPU and 15% GPU for 2 minutes, or 2 minutes after the person
    stops. Browsing the web doesn't come near those numbers, so it doesn't pause anything. Where the time since the
    last input can't be read (not Windows), nobody is known to be there and this never holds a job."""
    PRESENT = 120        # input this recently: someone is using the PC
    BUSY_FOR = 30        # others over the limit this long: make way
    QUIET_CPU, QUIET_GPU, QUIET_FOR = 25, 15, 120

    def __init__(self):
        self.held = False
        self.busy_since = None
        self.quiet_since = None

    def step(self, t: float, idle: float | None, others_cpu: float, gpu: float | None, cpu_limit: int,
             gpu_limit: int, on: bool = True) -> bool:
        """One look (about every second): True while the job should be held."""
        here = idle is not None and idle < self.PRESENT
        gpu = gpu or 0.0
        if not self.held:
            busy = on and here and (others_cpu > cpu_limit or gpu > gpu_limit)
            self.busy_since = (t if self.busy_since is None else self.busy_since) if busy else None
            if busy and t - self.busy_since >= self.BUSY_FOR:
                self.held, self.busy_since, self.quiet_since = True, None, None
        else:
            quiet = others_cpu < self.QUIET_CPU and gpu < self.QUIET_GPU
            if not on or not here:
                self.held = False                  # switched off, or the person has stopped for 2 minutes
            else:
                self.quiet_since = (t if self.quiet_since is None else self.quiet_since) if quiet else None
                if quiet and t - self.quiet_since >= self.QUIET_FOR:
                    self.held = False
            if not self.held:
                self.quiet_since = None
        return self.held
