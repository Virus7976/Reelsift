"""What the worker is doing right now, for the person at this computer (the tray icon and its window, tray.py).

The worker writes one small file, now.json, in the work folder: at every check-in with the hub, when a job starts,
moves on or ends, and when the worker stops. The tray icon is another process that only ever reads that file. So
nothing here can hold up the worker: every method swallows its own trouble, and a file that can't be written now
(Windows, while it is being read) is written again with the next change.

`Now` is the writing side. `view` turns the file into what is shown: one of four states, a sentence, the job in
hand and the latest results.
"""
from __future__ import annotations

import functools
import json
import os
import threading
import time

from . import __version__
from .util import human, wpath

FILE = "now.json"
RECENT = 20                 # results kept
WRITE_EVERY = 2.0           # progress alone is written at most this often
HUB_FAILS = 3               # check-ins in a row without an answer before it counts as "can't reach the hub"
STALE = 360                 # no sign from a running worker for this long: it isn't answering
FAILED_ROW = 3              # this many failed jobs in a row (the last within a day) is worth a look

WORKING, IDLE, PAUSED, ATTENTION = "working", "idle", "paused", "attention"


def _quiet(f):
    @functools.wraps(f)
    def g(self, *a, **k):
        try:
            with self.lock:
                return f(self, *a, **k)
        except Exception:  # noqa: BLE001 - only a display: never the worker's problem
            return None
    return g


def read() -> dict:
    try:
        with open(wpath(FILE), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(d: dict) -> bool:
    p = wpath(FILE)
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    for i in range(4):
        try:
            os.replace(tmp, p)
            return True
        except OSError:                 # Windows: being read at this very moment
            time.sleep(0.01 * (i + 1))
    os.remove(tmp)
    return False


def note_stopped(why: str, again_at: float | None = None) -> None:
    """The watchdog: there is no worker now, and why (`again_at`: when it starts it again)."""
    try:
        d = read()
        d.update(stopped={"why": why[:300], "at": time.time(), "again_at": again_at}, job=None)
        _write(d)
    except Exception:  # noqa: BLE001
        pass


class Now:
    """The worker's side."""

    def __init__(self):
        self.lock = threading.RLock()
        self.wrote = 0.0
        self.thread = None                  # the thread the job in hand runs in (transfers for others run elsewhere)
        old = read()
        recent = old.get("recent")
        self.d = {"pid": os.getpid(), "version": __version__, "started": time.time(), "at": time.time(),
                  "state": "starting", "reason": "", "paused": False, "editing": False, "name": "",
                  "hub": {"fails": 0, "problem": "", "ok_at": None}, "job": None, "scan": "", "update": "",
                  "stopped": None, "recent": recent[:RECENT] if isinstance(recent, list) else []}
        self.save()

    @_quiet
    def save(self) -> None:
        self.d["at"] = time.time()
        if _write(self.d):
            self.wrote = time.time()

    @_quiet
    def checked_in(self, code: int, why: str = "", state: str = "", reason: str = "", settings=None, name: str = "",
                   scan="", update: str = "") -> None:
        """After every check-in: the hub's answer (0: none), and this computer's own switches."""
        h = self.d["hub"]
        if code == 0 or (code >= 500 and code != 503):      # 503: there, only busy
            h["fails"] += 1
            h["problem"] = str(why)[:300]
        else:
            h.update(fails=0, problem="", ok_at=time.time())
        s = settings or {}
        self.d.update(state=state, reason=reason, paused=bool(s.get("paused")), editing=bool(s.get("editing")),
                      name=name or "", scan=str(scan or "")[:200], update=str(update or "")[:300])
        self.save()

    @_quiet
    def switches(self, paused, editing) -> None:
        """The hub changed them with its answer."""
        if (bool(paused), bool(editing)) != (self.d["paused"], self.d["editing"]):
            self.d.update(paused=bool(paused), editing=bool(editing))
            self.save()

    @_quiet
    def job(self, kind: str, name: str = "", source: str = "", size: int = 0) -> None:
        """A job starts. kind: own (this computer's video), help (another computer's, `source`), hub (one of the
        hub's), photos, scan (making the list of this computer's videos), times (when each picture of them is shown)."""
        self.thread = threading.get_ident()
        self.d["job"] = {"kind": kind, "name": os.path.basename(str(name).replace("\\", "/")), "from": source,
                         "size": size or 0, "since": time.time(), "phase": "", "pct": None, "rate": None}
        self.save()

    @_quiet
    def progress(self, pct=None, phase: str = "", rate=None) -> None:
        j = self.d["job"]
        if not j or threading.get_ident() != self.thread:
            return
        moved_on = phase != j["phase"]
        j.update(pct=pct, phase=phase, rate=rate)
        if moved_on or time.time() - self.wrote >= WRITE_EVERY:
            self.save()

    @_quiet
    def done(self, result: str, note: str = "", before: int = 0, after: int = 0, count: int = 0, job=None) -> None:
        """The job ended. result: ok, failed, or skipped (nothing wrong, and nothing changed)."""
        j = job or self.d["job"]
        if not j:
            return
        r = {"at": time.time(), "result": result, "kind": j["kind"], "name": j.get("name", ""),
             "from": j.get("from", ""), "note": str(note)[:300], "before": before, "after": after, "count": count}
        rec = self.d["recent"]
        if rec and j["kind"] in ("photos", "times") and result == "ok" and (rec[0]["kind"], rec[0]["result"]) == (j["kind"], "ok"):
            r["count"] += rec[0].get("count") or 0      # many small batches in a row: one line
            rec.pop(0)
        self.d["recent"] = [r, *rec][:RECENT]
        self.d["job"] = None
        self.save()

    @_quiet
    def clear(self) -> None:
        """No job in hand (ended without a result worth keeping: taken back by the hub, or the worker is stopping)."""
        if self.d["job"]:
            self.d["job"] = None
            self.save()

    @_quiet
    def stopped(self, why: str) -> None:
        self.d.update(stopped={"why": why[:300], "at": time.time(), "again_at": None}, job=None)
        self.save()


# ---------- the reading side ----------
def _running(d: dict) -> bool:
    """The worker that wrote the file is still there (the same process, not a newer one with its number)."""
    try:
        import psutil
        p = psutil.Process(int(d["pid"]))
        return p.status() != psutil.STATUS_ZOMBIE and p.create_time() <= float(d["started"]) + 5
    except Exception:  # noqa: BLE001 - gone, or no file yet
        return False


PHASES = {"download": "Downloading", "download (waiting)": "Waiting for the file", "encode": "Compressing",
          "upload": "Sending it back", "check": "Checking the copy", "move": "Putting it in place",
          "paused (game)": "Paused while a game runs", "paused (someone is using the PC)": "Paused while you use this computer"}


def whose(kind: str, source: str = "") -> str:
    return {"own": "This computer's own video", "help": f"Helping {source or 'another computer'}",
            "hub": "For the media hub", "photos": "For the media hub",
            "scan": "For the media hub", "times": "For the media hub"}.get(kind, "")


def _job(j: dict) -> dict:
    phase, pct = j.get("phase") or "", j.get("pct")
    if j["kind"] == "photos":
        what = "Looking at photos"
    elif j["kind"] == "scan":
        what = "Making a list of this computer's videos"
    elif j["kind"] == "times":
        what = "Comparing copies with this computer's videos"
    else:
        what = PHASES.get(phase, "Starting" if not phase else phase.capitalize())
    if phase in ("check", "move"):
        pct = None                      # no real progress in these
    return {"what": what, "name": j.get("name") or "", "whose": whose(j["kind"], j.get("from", "")),
            "pct": None if pct is None else int(pct), "since": j.get("since"), "size": j.get("size") or 0,
            "rate": f"{human(j['rate'])}/s" if j.get("rate") else "", "held": phase.startswith("paused")}


def _result(r: dict) -> dict:
    if r["kind"] == "photos":
        name, text = "Photos", f"{r['count']:,} looked at" if r["result"] == "ok" else r["note"]
    elif r["kind"] == "times":
        name, text = "Copies", f"{r['count']:,} originals read"
    else:
        name = r["name"] or "Video"
        text = r["note"].removeprefix("RuntimeError: ")
        if r["result"] == "ok" and r.get("before") and r.get("after"):
            text = f"{human(r['before'])} → {human(r['after'])}"
    return {"at": r["at"], "result": r["result"], "name": name, "text": text, "whose": whose(r["kind"], r.get("from", ""))}


def view(d: dict | None = None, running: bool | None = None, now: float | None = None) -> dict:
    """What to show. state: working, idle, paused or attention; title and detail say it in words."""
    d = read() if d is None else d
    now = time.time() if now is None else now
    running = _running(d) if running is None else running
    hub = d.get("hub") or {}
    job = _job(d["job"]) if d.get("job") and running else None
    recent = [_result(r) for r in d.get("recent") or []]
    paused, editing = bool(d.get("paused")), bool(d.get("editing"))
    row = 0
    for r in recent:
        if r["result"] != "failed":
            break
        row += 1
    state, title, detail = IDLE, "Nothing to do right now", "Reelsift is waiting for work."
    stop = d.get("stopped") or {}
    if not d:
        state, title, detail = ATTENTION, "The worker hasn't run here yet", ""
    elif not running:
        title, detail = "The worker isn't running", stop.get("why") or "It stopped without saying why."
        if stop.get("again_at") and stop["again_at"] > now - 60:
            title = "The worker stopped and will start again by itself"
        state = ATTENTION
    elif now - d["at"] > STALE:
        state, title = ATTENTION, "The worker isn't answering"
        detail = "If it is stuck, it is started again by itself within half an hour."
    elif hub.get("fails", 0) >= HUB_FAILS:
        state, title = ATTENTION, "Can't reach the media hub"
        detail = "Reelsift keeps trying. Check that this computer is online."
    elif row >= FAILED_ROW and now - recent[0]["at"] < 86400:
        state, title, detail = ATTENTION, f"The last {row} jobs failed", recent[0]["text"]
    elif job and job["held"]:
        state, title, detail = PAUSED, job["what"], "It goes on by itself afterwards."
    elif job:
        state, title = WORKING, job["what"]
        detail = "It pauses after this job." if paused or editing else ""
    elif paused:
        state, title, detail = PAUSED, "Paused", "No new work until you resume."
    elif editing:
        state, title, detail = PAUSED, "Editing mode is on", "No new work until you resume."
    elif d.get("state") == "gaming":
        state, title, detail = PAUSED, "Paused while a game runs", "It goes on by itself afterwards."
    elif d.get("state") == "memory":
        state, title, detail = ATTENTION, "Memory is almost full", "No new work until programs give some back. Close what you don't need, or restart this computer."
    elif d.get("state") == "starting":
        title, detail = "Starting", ""
    elif d.get("scan"):
        state, title, detail = WORKING, "Scanning this computer's folders", d["scan"]
    return {"state": state, "title": title, "detail": detail, "job": job, "recent": recent, "running": running,
            "paused": paused or editing, "editing": editing, "switch_paused": paused, "name": d.get("name") or "",
            "version": d.get("version") or "", "started": d.get("started"), "update": d.get("update") or "",
            "hub": {"ok": running and bool(hub.get("ok_at")) and not hub.get("fails"), "at": hub.get("ok_at"),
                    "problem": hub.get("problem") or ""}}


def tooltip(v: dict, most: int = 127) -> str:
    """A few short lines for hovering over the icon (Windows shows 127 characters)."""
    lines = [f"Reelsift: {v['title']}"]
    j = v["job"]
    if j:
        if v["title"] != j["what"]:
            lines.append(j["what"])
        if j["pct"] is not None:
            lines[-1] += f" {j['pct']}%"
        lines.append(j["whose"])
        room = most - len("\n".join(lines)) - 1
        if j["name"] and room >= 8:
            lines.insert(-1, j["name"] if len(j["name"]) <= room else j["name"][:room - 1] + "…")
    elif v["state"] == IDLE and v["recent"]:
        r = v["recent"][0]
        lines.append(f"Last: {r['name']}")
    text = "\n".join(lines)
    return text if len(text) <= most else text[:most - 1] + "…"
