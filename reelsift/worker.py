"""Encode videos and look at photos for a media hub on this computer's graphics card, in the background.

A media hub (a home server that keeps the family library) hands out encodes; this computer takes one at a time
while nobody needs it: it downloads the video, runs the ffmpeg command the hub sent with this computer's encoder,
and uploads the result. The hub checks the result before it replaces anything, so nothing here can damage the
library. Like `reelsift compress`, it runs at low priority and pauses while a game runs.

When there's nothing to encode, the hub can send a small batch of photos (or one video) to look at instead: the same
faces and CLIP code as `reelsift scan` runs on each one, the file is deleted, and only the results go back (face
boxes, embeddings and crops, a CLIP embedding, a thumbnail). Needs the AI extra; [worker] analyse turns it off.

  reelsift worker enroll --hub URL --code CODE [--name NAME]   join a hub (one-time code from its Workers page)
  reelsift worker                                             take jobs until stopped
  reelsift worker --once                                      one job (or none), then stop
  reelsift worker editing on | off                            no jobs while you edit (the hub sends them elsewhere)
  reelsift worker pause | resume                              no jobs for now
  reelsift worker local on | off                              let the hub shrink this computer's own videos (or not)
  reelsift worker status                                      what the hub and this computer know

The hub's worker API (/api/openapi.json on the hub, tag "worker") is the contract: register, heartbeat, lease a
job, download, progress, upload in pieces, complete or fail. Settings: [worker] in reelsift.toml.
"""
from __future__ import annotations

import faulthandler
import gc
import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from . import __version__, power, rotation, selfupdate
from .config import cfg, expand
from . import health, hubsettings, keepawake, memory, status as nowfile, watchdog
from .util import NO_WINDOW, WINDOWS, find_tool, log, tls, wpath

ENCODERS = ["hevc_nvenc", "hevc_qsv", "hevc_amf", "libx265"]    # best first; the hub decides which it allows
CHUNK = 64 * 1024 ** 2          # upload pieces (under Cloudflare's 100 MB limit, for a hub behind a tunnel)
HEARTBEAT_SEC = 60
APP_COMMANDS = ("page_on", "page_off", "scan_start", "scan_stop")      # Reelsift's page and scan, from the hub
IDLE_POLL_SEC = 30
WAIT_SEC = 20               # the hub holds "anything new for me?" this long; asked again until the next check-in is due
PROGRESS_SEC = 15
LOAD_SEC = 14                # with progress, the load goes along at most this often
LOAD_WAIT = 2.0              # a progress note waits this long for it, then goes without
TROUBLE_MAX_WAIT = 300      # waits between tries grow to this while the hub keeps failing
IDLE_AFTER = 10             # this many failures in a row: idle, and only try every IDLE_WAIT seconds
IDLE_WAIT = 600
BUSY_WAIT_MAX = 120         # the longest one "busy, come back in N seconds" from the hub is obeyed for
BUSY_GIVE_UP = 900          # after this long of "busy" answers to one request, treat it as a problem
STREAM_OVER = 100 * 1024 ** 2   # videos bigger than this are read straight from the hub (only the frames needed), not downloaded
FILE_MAX_SEC = 1800         # downloading one file to look at (photo or video) may take this long; then it's given up
MARK_EVERY = 20             # the progress mark is written at most this often


class TooLong(Exception):
    """One file took longer than FILE_MAX_SEC: reported to the hub as failed, and on to the next."""


_mark = {"at": 0.0, "faults": None}


def alive(force: bool = False) -> None:
    """Real work just happened (bytes moved, a frame encoded, a result sent, an idle check with the hub). The
    watchdog starts a worker again when this mark stops moving for watchdog.STALL_SEC, and just before that, the
    stacks of every thread go to faults.log, so the log says where it was stuck. Only the worker's own work calls
    this: never the heartbeat thread, which would keep a stuck worker looking alive."""
    now = time.time()
    if not force and now - _mark["at"] < MARK_EVERY:
        return
    _mark["at"] = now
    try:
        with open(wpath(watchdog.PROGRESS), "w", encoding="utf-8") as f:
            f.write(f"{now:.0f}\n")
    except OSError:
        pass
    try:
        if _mark["faults"] is None:
            _mark["faults"] = open(wpath("faults.log"), "a")   # noqa: SIM115 - stays open for faulthandler
        faulthandler.dump_traceback_later(max(60, watchdog.STALL_SEC - 120), exit=False, file=_mark["faults"])
    except (OSError, ValueError, RuntimeError):
        pass


def busy_wait(headers, body=None) -> float:
    """Seconds the hub asked us to wait (503 with Retry-After or retry_after), within sensible bounds."""
    v = (body or {}).get("retry_after") if isinstance(body, dict) else None
    try:
        v = float(v if v is not None else (headers.get("Retry-After") if headers else None) or 10)
    except (TypeError, ValueError):
        v = 10.0
    return max(1.0, min(BUSY_WAIT_MAX, v))


class HubDown(Exception):
    """The hub didn't answer (timed out, refused, or a 5xx): stop what we're doing and try again later."""


def say(*a):
    log(*a, file="worker.log")


def version() -> str:
    return f"reelsift {__version__}"


# ---- this computer's identity (the key the hub gave it) and its own switches (pause, editing)
def key_file() -> str:
    return wpath("worker.json")


def load_key() -> dict:
    try:
        with open(key_file(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


_KEY_LOCK = threading.Lock()


def save_key(d: dict) -> None:
    # the heartbeat thread and the loop can both save: one at a time, each with its own temporary file
    with _KEY_LOCK:
        tmp = f"{key_file()}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2)
        os.replace(tmp, key_file())
    try:
        os.chmod(key_file(), 0o600)
    except OSError:
        pass


def scratch() -> str:
    d = expand(cfg()["worker"]["scratch"]) or wpath("worker")
    os.makedirs(d, exist_ok=True)
    return d


LEFT_BEHIND = re.compile(r"(D?\d+-(in|out)|a\d+-\d+)(\.\w{1,5})?")      # do_job, do_dest, do_batch (not localjobs' L...: its journal)


def clear_scratch(folder: str) -> int:
    """At the start, before any job: remove the copies a crash or a power cut left in the scratch folder. Only names this
    worker gives its own copies, only right in that folder. Returns the bytes freed."""
    freed = 0
    try:
        with os.scandir(folder) as entries:
            for e in list(entries):
                if LEFT_BEHIND.fullmatch(e.name) and e.is_file(follow_symlinks=False):
                    size = e.stat(follow_symlinks=False).st_size
                    try:
                        os.remove(e.path)
                        freed += size
                    except OSError:
                        pass
    except OSError:
        pass
    return freed


class Hub:
    """The hub's HTTP API. Standard library only."""

    def __init__(self, url: str, token: str | None = None):
        self.url, self.token = url.rstrip("/"), token
        self.stopping = lambda: False       # the worker sets this, so waiting on a busy hub ends when it stops
        self.last_busy_note = 0.0

    def call(self, method, path, body=None, data=None, headers=None, timeout=60, wait_busy=True):
        """One request. A busy hub (503 + Retry-After) is waited for and asked again, quietly; an unreachable
        one gives code 0. Never raises for network trouble."""
        t0 = time.time()
        while True:
            code, r, hdrs = self._call(method, path, body, data, headers, timeout)
            if code != 503 or not wait_busy or time.time() - t0 > BUSY_GIVE_UP or self.stopping():
                return code, r
            wait = busy_wait(hdrs, r)
            if time.time() - self.last_busy_note > 300:
                say(f"the hub is busy: waiting as it asks ({wait:.0f}s at a time)")
                self.last_busy_note = time.time()
            end = time.time() + wait
            while time.time() < end and not self.stopping():
                time.sleep(min(1.0, end - time.time()))

    def _call(self, method, path, body=None, data=None, headers=None, timeout=60):
        h = {"User-Agent": version(), **(headers or {})}
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=tls()) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else None), r.headers
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            except (OSError, http.client.HTTPException):
                raw = b""
            try:
                return e.code, json.loads(raw), e.headers
            except ValueError:
                return e.code, {"error": raw.decode("utf-8", "replace")[:300]}, e.headers
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            # timed out, refused, dropped, or half an answer: code 0, never an exception (a busy hub must
            # not stop the worker)
            return 0, {"error": f"hub not reachable: {type(e).__name__}: {getattr(e, 'reason', e)}"}, None


# ---- what this computer can do
def find_encoders() -> list[str]:
    """HEVC encoders ffmpeg lists AND that really work here (a driver or the card itself can be missing)."""
    ff = find_tool("ffmpeg")
    if not ff:
        return []
    try:
        listed = subprocess.run([ff, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30,
                                creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    want = [e for e in (cfg()["worker"]["encoders"] or ENCODERS) if e in ENCODERS]
    ok = []
    for enc in want:
        if not re.search(rf"\b{enc}\b", listed):
            continue
        try:
            r = subprocess.run([ff, "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                                "-t", "1", "-pix_fmt", "yuv420p", "-c:v", enc, "-f", "null", "-"],
                               capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0:
            ok.append(enc)
    return ok


def gpu_name() -> str:
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            return subprocess.run([smi, "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True,
                                  timeout=10, creationflags=NO_WINDOW).stdout.strip().splitlines()[0]
        except (OSError, IndexError, subprocess.TimeoutExpired):
            pass
    return ""


def idle_seconds() -> float | None:
    """Seconds since the last keyboard or mouse input (Windows only; None elsewhere or if it can't be read)."""
    if not WINDOWS:
        return None
    try:
        import ctypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
        li = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
            return None
        return max(0.0, ((ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000)
    except Exception:  # noqa: BLE001
        return None


_DRIVES = (0.0, [])
DRIVES_EVERY = 600          # read the drives at most every 10 minutes: reading one wakes a sleeping disk
_SKIP_FS = {"squashfs", "tmpfs", "devtmpfs", "overlay", "proc", "sysfs", "cgroup", "cgroup2", "autofs", "devfs",
            "iso9660", "udf", "efivarfs", "fuse.portal", "nsfs", "tracefs", "ramfs"}


def drives() -> list[dict]:
    """Every local drive: [{"name": "C:" or "/home", "free": bytes, "total": bytes, "scratch": True for the one the
    worker uses}], biggest first. Network shares, CD/DVD drives, system and tiny partitions are left out, and a drive
    mounted in several places (btrfs subvolumes, macOS's system volumes) counts once."""
    global _DRIVES
    at, cached = _DRIVES
    if at and time.time() - at < DRIVES_EVERY:
        return cached
    out = []
    try:
        import psutil
        try:
            sc = os.path.realpath(scratch())
        except OSError:
            sc = ""
        seen, best = set(), None
        for p in psutil.disk_partitions(all=False):
            opts = (p.opts or "").lower()
            if WINDOWS and ("cdrom" in opts or "remote" in opts or not p.fstype):
                continue
            if not WINDOWS and (p.fstype in _SKIP_FS or not p.device.startswith("/dev/")
                                or p.mountpoint.startswith(("/boot", "/snap", "/System/Volumes/", "/private/var/vm"))
                                or "/.snapshots" in p.mountpoint):
                continue
            try:
                du = shutil.disk_usage(p.mountpoint)
            except OSError:
                continue
            if du.total < 2 * 1024 ** 3:
                continue
            key = (p.device, du.total) if not WINDOWS else p.mountpoint
            if key in seen:
                continue
            seen.add(key)
            name = p.mountpoint.rstrip("\\") if WINDOWS else p.mountpoint
            out.append({"name": name, "free": du.free, "total": du.total})
            norm = lambda x: x.replace("\\", "/").rstrip("/").lower() + "/"
            if sc and norm(sc).startswith(norm(p.mountpoint)) and (best is None or len(p.mountpoint) > len(best["mp"])):
                best = {"mp": p.mountpoint, "i": len(out) - 1}
        if best is not None:
            out[best["i"]]["scratch"] = True
        out.sort(key=lambda x: -x["total"])
        out = out[:12]
    except Exception:  # noqa: BLE001 - no psutil, or a drive that can't be read: send what we have
        pass
    _DRIVES = (time.time(), out)
    return out


def load() -> dict:
    """How the computer is doing, for the hub's pages: CPU %, memory, network, scratch disk, GPU (NVIDIA), idle time.
    Only numbers (and names of programs when memory gets tight); anything that can't be read is left out."""
    out = {}
    try:
        import psutil
        out["cpu"] = psutil.cpu_percent(interval=None)       # since the last check-in (the first one says 0)
        vm = psutil.virtual_memory()
        out["ram_used"], out["ram_total"] = vm.total - vm.available, vm.total
        out["cores"] = psutil.cpu_count()
    except Exception:  # noqa: BLE001
        pass
    mem = memory.report()
    if mem:
        out["mem"] = mem
    try:
        net = power.network(power.ip_towards(load_key().get("hub") or ""))
        if net:
            out["net"] = net
    except Exception:  # noqa: BLE001
        pass
    try:
        du = shutil.disk_usage(scratch())
        out["disk_free"], out["disk_total"] = du.free, du.total
    except OSError:
        pass
    d = drives()
    if d:
        out["drives"] = d
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            line = subprocess.run([smi, "--query-gpu=utilization.gpu,memory.used,memory.total,utilization.encoder,utilization.decoder",
                                   "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
                                  creationflags=NO_WINDOW).stdout.strip().splitlines()[0]
            out.update(gpu_numbers(line))
        except (OSError, IndexError, ValueError, subprocess.TimeoutExpired):
            pass
    idle = idle_seconds()
    if idle is not None:
        out["idle_s"] = round(idle)
    return out


_reader = ThreadPoolExecutor(1, thread_name_prefix="load")
_last_load = (0.0, {})


def load_now(wait: float | None = None) -> dict:
    """load(), always read by the same thread: psutil counts the processor's use since that thread's last look. Two that ask
    at about the same time get one reading. {} when it takes longer than `wait` seconds (a disk that has to wake up first)."""
    def look():
        global _last_load
        if not _last_load[1] or time.monotonic() - _last_load[0] > 2:
            _last_load = (time.monotonic(), load())
        return _last_load[1]
    try:
        return _reader.submit(look).result(wait)
    except FutureTimeout:
        return {}


def gpu_numbers(line: str) -> dict:
    """One line of nvidia-smi as numbers. "gpu" is the busiest of the card's three parts: encoding video hardly shows in
    the general load (6% with the encoder at 100%). A part the card can't tell ("[N/A]") is left out."""
    def num(x):
        try:
            return float(x)
        except ValueError:
            return None
    g, used, total, enc, dec = ([num(x) for x in line.split(",")] + [None] * 5)[:5]
    out = {}
    if any(x is not None for x in (g, enc, dec)):
        out["gpu"] = max(x for x in (g, enc, dec) if x is not None)
    out.update({k: v for k, v in (("gpu_general", g), ("gpu_enc", enc), ("gpu_dec", dec)) if v is not None})
    if used is not None and total is not None:
        out["gpu_mem_used"], out["gpu_mem_total"] = used * 2 ** 20, total * 2 ** 20
    return out


_FFMPEG = {}


def ffmpeg_version() -> str:
    """Which ffmpeg is here, asked once: what a computer can and can't do often depends on it."""
    ff = find_tool("ffmpeg")
    if ff and ff not in _FFMPEG:
        try:
            r = subprocess.run([ff, "-version"], capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW).stdout
            _FFMPEG[ff] = r.split("Copyright")[0].replace("ffmpeg version", "").strip()[:80]
        except (OSError, subprocess.TimeoutExpired):
            return ""
    return _FFMPEG.get(ff, "")


def caps(encoders: list[str], analyse: dict | None = None) -> dict:
    c = {"encoders": encoders, "ffmpeg": ffmpeg_version(), "gpu": gpu_name(), "os": f"{platform.system()} {platform.release()}",
         "scratch_free": shutil.disk_usage(scratch()).free, "app": version()}
    if analyse:
        c["analyse"] = analyse
    c["update"] = selfupdate.status() if cfg()["worker"]["auto_update"] else "automatic updates are off here"
    c["load"] = load_now()
    return c


def analyse_caps() -> dict | None:
    """What this computer can look at: the models the hub needs (all workers must use the same ones)."""
    if not cfg()["worker"]["analyse"]:
        return None
    from . import media
    if media.ort is None:
        return None
    return {"models": list(media.MODEL_FILES), "ver": media.VER, "device": media.providers()[0]}


def state() -> tuple[str, str]:
    """What this computer tells the hub: editing and pause are the user's switches; a running game pauses too."""
    k = load_key()
    if k.get("editing"):
        return "editing", "editing on this computer"
    if k.get("paused"):
        return "paused", "paused on this computer or from the hub"
    if hubsettings.now(k)["pause_for_games"]:
        from .compress import running_game
        g = running_game()
        if g:
            return "gaming", f"{g} is running"
    if memory.full():
        return "memory", f"memory is almost full ({memory.percent():.0f}%)"
    return "available", ""


class Looking:
    """How busy the other programs are, for making way for the person at the PC: CPU % of the whole computer
    without the encode (and what it started), and the graphics card % (NVIDIA; read at most every 5 seconds)."""
    def __init__(self):
        self.at, self.gpu = 0.0, None
        try:
            import psutil
            psutil.cpu_percent(interval=None)
            self.cores = psutil.cpu_count() or 1
        except Exception:  # noqa: BLE001
            self.cores = 1

    def others(self, ps, t: float) -> tuple[float, float | None]:
        try:
            import psutil
            total = psutil.cpu_percent(interval=None)
            mine = ps.cpu_percent(interval=None) + sum(c.cpu_percent(interval=None) for c in ps.children(recursive=True))
            cpu = max(0.0, total - mine / self.cores)
        except Exception:  # noqa: BLE001
            cpu = 0.0
        if t - self.at >= 5:
            self.at = t
            self.gpu = load_gpu()
        return cpu, self.gpu


def load_gpu() -> float | None:
    """The graphics card's use in % (NVIDIA only), or None."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return None
    try:
        out = subprocess.run([smi, "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"], capture_output=True,
                             text=True, timeout=5, creationflags=NO_WINDOW).stdout.strip().splitlines()
        return float(out[0])
    except (OSError, IndexError, ValueError, subprocess.TimeoutExpired):
        return None


class Pace:
    """How far a transfer is and how fast it goes (over the last half minute)."""
    SPAN = 30.0

    def __init__(self, size: int, source: str = "", clock=time.time):
        self.size, self.source, self.clock = size, source, clock
        self.points = []

    def at(self, done: int) -> dict:
        """What the hub is told: {"done", "size", "rate" (bytes a second, or None), "from"}."""
        t = self.clock()
        if self.points and done < self.points[-1][1]:       # it started over
            self.points = []
        self.points.append((t, done))
        while len(self.points) > 2 and t - self.points[1][0] >= self.SPAN:
            self.points.pop(0)
        (t0, d0), rate = self.points[0], None
        if t - t0 >= 1:
            rate = round((done - d0) / (t - t0))
        return {"done": done, "size": self.size, "rate": rate, **({"from": self.source} if self.source else {})}

    def pct(self, done: int) -> float:
        return round(min(99.0, done / self.size * 100), 1) if self.size else 0.0


class Cancelled(Exception):
    """The hub took the job back (the NAS is doing it, or it was given to someone else)."""


class NotSmaller(Exception):
    """The copy won't be (enough) smaller than the original. Not a RuntimeError: encoding it another way won't help."""


class Worker:
    def __init__(self):
        k = load_key()
        if not k.get("token"):
            raise SystemExit("Not joined to a hub yet: reelsift worker enroll --hub URL --code CODE")
        self.now = nowfile.Now()    # what we're doing, for the tray icon on this computer
        self.hub = Hub(k["hub"], k["token"])
        self.hub.stopping = lambda: self.stopping
        self.encoders = find_encoders()
        self.analyse = analyse_caps()
        self.analyser = None
        self.stopping = False
        self.proc = None
        self.gaming_since_clear = None
        self.want = None            # the Reelsift version the hub wants here ("latest", "1.2.0", "off")
        self.command = None         # a command from the hub, carried out between jobs: {"id": n, "do": "restart"|"update"}
        self.errors = 0             # hub problems in a row
        self.problem = ""           # the latest one, sent with the heartbeat until the hub answers again
        self.beating = False
        self.seen = None            # what the hub last told us is current; None: this hub can't say when it changes
        self.nudged = threading.Event()     # the hub has something new: stop waiting, ask for work now
        self.sleeper = power.Sleeper()
        self.health = health.Health()
        self.batch = None           # the analysis batch in hand: the heartbeat names it, so the hub keeps it ours
        self.batch_gone = None      # a batch the hub says it has taken back (the heartbeat's answer)
        self.awake = keepawake.KeepAwake(allowed_here=bool(cfg()["compress"]["keep_awake"]))
        self.local = None           # this computer's own videos (localjobs.Local), made when first needed
        self.local_tree_wanted = False
        self.local_asks = []        # put back / empty, from the heartbeat's answer
        self.local_recovered = 0.0  # when the journal was last gone through
        self.lender = None          # serves originals to other workers (lend.py), started with the loop
        self.lend_uploads = {}      # file id -> thread: originals the hub asked for (another worker couldn't reach us)
        from .app import Keeper
        self.load_at = -LOAD_SEC * 2.0
        self.keeper = Keeper(report=lambda kind, summary, text: watchdog.write_report(kind, summary, text))

    # ---- heartbeats (a thread, so the hub sees this computer even during a long encode)
    def heartbeat(self, asleep=False) -> None:
        st, why = state()
        k = load_key()
        part = hubsettings.heartbeat_part(k)
        app = self.app_status()
        self.load_at = time.monotonic()         # this one takes the load along too
        looks = self.analyse if part["settings"]["analyse"] and not self.health.photos_wait() else None    # "look at photos" off, or it keeps failing: no batches
        code, r = self.hub.call("POST", "/api/v1/worker/heartbeat",
                                {"version": version(), "state": st, "state_reason": why,
                                 "done_command": selfupdate.done_command(),
                                 "caps": {**caps(self.encoders, looks), "awake": self.awake.status,
                                          "app": app, "power": self.power_status(asleep), "health": self.health.report(),
                                          **({"lend": self.lender.status()} if self.lender else {}),
                                          **({"problem": self.problem} if self.problem else {})},
                                 **part, **({"batch": self.batch} if self.batch else {})},
                                wait_busy=False)
        scan = (app or {}).get("scan")
        self.now.checked_in(code, (r or {}).get("error") if isinstance(r, dict) else "", st, why, part["settings"],
                            k.get("name"), scan.get("line") or "Scanning" if isinstance(scan, dict) and scan.get("running") else "",
                            selfupdate.status() if cfg()["worker"]["auto_update"] else "")
        if code == 200 and isinstance(r, dict):
            settle(r, part.get("changes"))
            k = load_key()
            self.now.switches(k.get("paused"), k.get("editing"))
            if r.get("batch_gone") and r.get("batch_gone") == self.batch:
                self.batch_gone = self.batch    # do_batch and fetch stop at their next step
            self.want = r.get("reelsift")
            selfupdate.hint(r.get("reelsift_latest"))
            self.seen = r["seen"] if isinstance(r.get("seen"), str) else None
            self.sleeper.set_hub(r.get("sleep"))
            self.awake.needed = r.get("needed") is True
            if r.get("wake"):
                n = power.wake(r["wake"])
                say(f"sent the wake-up packet for {n} computer{'s' if n != 1 else ''} (the hub asked)")
            if r.get("local_tree_wanted"):
                self.local_tree_wanted = True
            if isinstance(r.get("local_asks"), list) and r["local_asks"]:
                self.local_asks = [a for a in r["local_asks"] if isinstance(a, dict) and a.get("do") in ("put_back", "empty")]
            if isinstance(r.get("lend_uploads"), list):
                self.start_lend_uploads(r["lend_uploads"])
            self.awake.set_hub(r.get("keep_awake"))
            c = r.get("command")
            if isinstance(c, dict) and isinstance(c.get("id"), int) and c.get("do") in ("restart", "update", "send_log",
                                                                                     *APP_COMMANDS) \
                    and c["id"] != selfupdate.done_command():
                if c["do"] == "send_log":       # right away, even during a job: it doesn't disturb it
                    selfupdate.note_command(c["id"])
                    watchdog.write_report("log", "the log, as the hub asked", watchdog.logs_text())
                elif c["do"] in APP_COMMANDS:   # Reelsift's page and scan: right away, they don't touch jobs
                    selfupdate.note_command(c["id"])
                    try:
                        say(self.keeper.command(c["do"]) + " (the hub asked)")
                    except Exception as e:  # noqa: BLE001 - reported, never stops the worker
                        say(f"couldn't {c['do']}: {type(e).__name__}: {e}")
                        watchdog.write_report("crash", f"Reelsift's {c['do']} failed: {type(e).__name__}: {e}",
                                              watchdog.logs_text())
                else:
                    self.command = c
            watchdog.send_outbox(self.hub)      # crash reports from before, until the hub confirms them
        if code == 401:
            self.stopping = True
            raise SystemExit("The hub doesn't know this computer any more (removed or disabled): enrol it again.")

    def app_status(self) -> dict | None:
        try:
            return self.keeper.status()
        except Exception as e:  # noqa: BLE001 - the heartbeat must still go
            return {"error": f"{type(e).__name__}: {e}"}

    def heartbeats(self) -> None:
        while not self.stopping:
            try:
                self.keeper.tick()      # Reelsift's page and scan back the way the hub wants (crash, restart, power cut)
            except Exception as e:  # noqa: BLE001
                say(f"Reelsift's page or scan: {type(e).__name__}: {e}")
            try:
                self.heartbeat()
            except SystemExit as e:
                say(str(e))
                return
            except Exception as e:  # noqa: BLE001 - network trouble: try again next time
                say(f"hub not reachable: {e}")
            self.until_next(HEARTBEAT_SEC)

    def until_next(self, seconds: float) -> None:
        """Wait for the next heartbeat, or for the hub to say something changed (then the main loop asks for work too)."""
        end = time.monotonic() + seconds
        wall = time.time() + seconds            # goes on during sleep: check in soon after waking up
        time.sleep(1)                           # never more than one a second, whatever the hub answers
        while not self.stopping and time.monotonic() < end and time.time() < wall:
            if self.seen is None:               # an older hub, or it didn't answer: just wait
                time.sleep(1); continue
            code, r = self.hub.call("POST", "/api/v1/worker/wait", {"seen": self.seen}, timeout=WAIT_SEC + 15, wait_busy=False)
            if code != 200 or not isinstance(r, dict):
                self.seen = None
            elif r.get("changed") is True:
                self.nudged.set()
                return

    def power_status(self, asleep=False) -> dict:
        return {**power.info(power.ip_towards(self.hub.url)), **({"asleep": True} if asleep else {}), **({"stays": self.sleeper.why} if self.sleeper.why else {})}

    def maybe_sleep(self) -> bool:
        """No work now: back to sleep, when the hub allows it and nothing speaks against it."""
        if self.awake.needed or self.awake.working:
            self.sleeper.worked()
            return False
        scan = (self.app_status() or {}).get("scan")
        if self.awake.status == keepawake.KEPT or not self.sleeper.due(
                sending=bool(self.lender and self.lender.serving) or any(t.is_alive() for t in self.lend_uploads.values()),
                scanning=bool(isinstance(scan, dict) and scan.get("running"))):
            return False
        say("no more work: this computer goes to sleep")
        self.heartbeat(asleep=True)             # so the hub shows it as asleep, not as gone. It may also have news
        if self.sleeper.hub is None or self.awake.needed or self.command:
            self.heartbeat()
            return False
        slept = self.sleeper.go()
        alive()
        say("awake again" if slept else f"couldn't sleep: {self.sleeper.why}")
        self.heartbeat()
        return slept

    def stop(self) -> None:
        self.stopping = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    # ---- the loop
    def run(self, once=False) -> None:
        if not self.encoders and not self.analyse:
            raise SystemExit("No working HEVC encoder found in ffmpeg on this computer (looked for "
                             + ", ".join(ENCODERS) + "), and no AI extra to look at photos with. "
                             "`reelsift doctor` checks the install.")
        say(f"worker started ({version()}); encoders here: {', '.join(self.encoders) or 'none'}; "
            f"looks at photos: {'yes (' + self.analyse['device'] + ')' if self.analyse else 'no'}; hub: {self.hub.url}")
        freed = clear_scratch(scratch())
        if freed:
            say(f"removed {freed / 1e6:.0f} MB of copies left in the scratch folder by a crash")
        if self.lender is None and cfg()["worker"].get("lend", True):
            from .lend import Lender
            self.lender = Lender(self.hub.token, say)
            if not self.lender.start():
                pass                            # status() tells the hub why; jobs still run
        self.heartbeat()
        if not self.beating:
            self.beating = True
            threading.Thread(target=self.heartbeats, daemon=True).start()
        self.awake.start()
        try:
            self.loop(once)
        finally:
            self.awake.stop()

    def loop(self, once=False) -> None:
        while not self.stopping:
            alive()
            if os.path.exists(wpath("STOP")):
                _remove(wpath("STOP"))      # done with it: the next start (or sign-in) must not stop again
                say("STOP found - stopping")
                self.now.stopped("Stopped on this computer."); break
            if os.path.exists(wpath("RESTART")):
                _remove(wpath("RESTART"))
                if self.restart("asked from this computer (reelsift worker restart)"):
                    return
            if os.path.exists(wpath("UPDATE")):
                _remove(wpath("UPDATE"))
                say("asked from this computer to update now (reelsift worker update)")
                selfupdate.forget_latest()
                if self.update_now():
                    return
            job = None
            try:
                self.local_housekeeping()
                if state()[0] == "available":
                    code, job = self.hub.call("POST", "/api/v1/worker/lease")
                    if code == 401:
                        raise SystemExit("The hub doesn't know this computer any more: enrol it again.")
                    if code == 0 or code >= 500:
                        raise HubDown((job or {}).get("error") or f"the hub answered {code}")
                    if code != 200:
                        job = None
                    self.trouble_over()
                elif self.analyser is not None and state()[0] == "memory":
                    say(f"{state()[1]}: no new work until programs give some back")
                    self.analyser = None        # what it holds itself (the models) goes first
                    gc.collect()
                if job and job.get("kind") == "analyse":
                    self.do_batch(job)
                elif job and job.get("kind") == "local_scan":
                    self.now.job("scan")
                    try:
                        self.own().scan(job, drives())
                    finally:
                        self.now.clear()
                elif job and job.get("kind") == "local_times":
                    self.do_times(job)
                elif job and job.get("kind") == "local_encode":
                    self.do_local(job)
                elif job and job.get("kind") == "local_copyback":
                    self.do_copyback(job)
                elif job and job.get("kind") == "dest_encode":
                    self.do_dest(job)
                elif job:
                    self.do_job(job)
            except SystemExit:
                raise
            except Exception as e:  # noqa: BLE001 - never stop over a hub or network problem: wait, try again
                if once:
                    raise
                self.pause(self.trouble(e))
                continue
            if once:
                break
            if self.do_command():
                return
            if self.update_now():           # between any two jobs, so a busy worker still updates
                return
            if job:
                self.sleeper.worked()
            elif not self.maybe_sleep():
                self.pause(IDLE_POLL_SEC)

    def do_command(self) -> bool:
        """Carry out the hub's command, if there is one. True when this worker is going away (restarting)."""
        c, self.command = self.command, None
        if not c:
            return False
        selfupdate.note_command(c["id"])
        if c["do"] == "restart":
            return self.restart("the hub asked for it")
        say("the hub asked to update now")
        selfupdate.forget_latest()
        if self.update_now():
            return True
        why = selfupdate.status() if cfg()["worker"]["auto_update"] else "automatic updates are off here"
        say(f"update: nothing to install ({why or 'already on the version the hub wants'})")
        self.heartbeat()
        return False

    def restart(self, why: str) -> bool:
        """Start again (same code, or newly installed code). If starting again fails, carry on as we are."""
        say(f"restarting: {why}")
        self.stopping = True
        self.awake.stop()               # let go first: the new process decides again (a restart may replace this one)
        try:
            selfupdate.restart()
        except Exception as e:  # noqa: BLE001 - never end up stopped because a restart went wrong
            say(f"couldn't restart ({type(e).__name__}: {e}); carrying on")
            self.stopping = False
            hub, self.awake = self.awake.hub, keepawake.KeepAwake(allowed_here=self.awake.allowed_here)
            self.awake.hub = hub
            self.awake.start()
            return False
        return True                     # only reached in tests, where restart is stood in

    def pause(self, seconds: float) -> None:
        for _ in range(int(seconds)):
            alive()                         # waiting on purpose is not being stuck
            if self.nudged.is_set():
                self.nudged.clear(); break
            if self.stopping or self.command or any(os.path.exists(wpath(f)) for f in ("STOP", "RESTART", "UPDATE")):
                break
            time.sleep(1)

    def trouble(self, e: Exception) -> int:
        """Something went wrong talking to the hub: remember it, tell the hub when it answers, wait longer each time."""
        self.errors += 1
        msg = str(e) if isinstance(e, HubDown) else f"{type(e).__name__}: {e}"
        self.problem = f"{self.errors} problem{'s' if self.errors > 1 else ''} in a row, last: {msg}"[:300]
        if self.errors in (1, IDLE_AFTER):
            self.heartbeat()        # tell the hub now (if it's answering heartbeats at all), not in a minute
        if self.errors >= IDLE_AFTER:
            if self.errors == IDLE_AFTER:
                say(f"{self.errors} problems in a row ({msg}): idling, trying again every {IDLE_WAIT // 60} minutes")
            return IDLE_WAIT
        wait = min(TROUBLE_MAX_WAIT, 5 * 2 ** (self.errors - 1))
        say(f"problem ({msg}): trying again in {wait}s")
        return wait

    def trouble_over(self) -> None:
        if self.errors:
            say(f"the hub is answering again (after {self.errors} problem{'s' if self.errors > 1 else ''})")
            self.errors, self.problem = 0, ""
            self.heartbeat()

    def update_now(self) -> bool:
        """Between jobs: change to the version the hub wants. Restarts (doesn't return) when it worked."""
        if not cfg()["worker"]["auto_update"] or not selfupdate.can_update():
            return False
        v = selfupdate.target(self.want)
        if not v:
            return False
        if watchdog.watched():          # pip can't replace files this process has open (Windows): the watchdog does it
            say(f"update: {v}: handing over to the watchdog, which installs it with nothing of Reelsift running")
            selfupdate.hand_over(v)
            self.stopping = True
            self.awake.stop()
            watchdog.child_exit(watchdog.UPDATE)
            return True                 # only reached in tests, where child_exit is stood in
        if selfupdate.apply(v):
            return self.restart(f"{v} is installed")
        self.heartbeat()        # tell the hub it failed (caps.update)
        return False

    # ---- this computer's own videos (localjobs.py)
    def own(self):
        if self.local is None:
            from .localjobs import Local
            self.local = Local(self)
        return self.local

    def local_on(self) -> bool:
        return bool(hubsettings.now(load_key()).get("local_files", True))

    def local_housekeeping(self) -> None:
        """Between jobs: finish what a crash left half done (first, always, even when switched off since: it only
        ever completes a step that was already approved), then the folder list and put back / empty."""
        L = None
        if self.local is not None or os.path.exists(wpath("local.db")):
            L = self.own()
            if L.pending() and (not self.local_recovered or time.time() - self.local_recovered > 600):
                self.local_recovered = time.time()
                L.recover(drives())
            self.local_recovered = self.local_recovered or time.time()
        if not self.local_on():
            self.local_tree_wanted, self.local_asks = False, []
            return
        if self.local_tree_wanted:
            self.local_tree_wanted = False
            n = self.own().send_tree(drives())
            say(f"sent the hub this computer's folder list ({n} folders)")
        if self.local_asks:
            L = self.own()
            L.asks, self.local_asks = self.local_asks, []
            L.do_asks(drives())

    def do_times(self, job: dict) -> None:
        """When each picture of this computer's own videos is shown, for the hub to compare with its copies. Only reads."""
        n = len(job["files"])
        say(f"comparing copies: reading the picture times of {n} original{'s' if n != 1 else ''} (read-only)")
        self.awake.work_started()
        self.now.job("times")
        try:
            done = self.own().times(job, lambda: not self.stopping and state()[0] == "available" and self.local_on())
            if done:
                self.now.done("ok", count=done)
        finally:
            self.awake.work_ended()
            self.now.clear()

    def do_local(self, job: dict) -> None:
        L = self.own()
        self.awake.work_started()
        self.now.job("own", job["path"], size=job["size"])
        try:
            L.encode(job, drives())
        except Cancelled:
            say(f"own video {job['job_id']}: the hub took it back")
            self._local_forget(job)
        except Exception as e:  # noqa: BLE001
            msg = "worker stopped" if self.stopping else f"{type(e).__name__}: {e}"
            row = next((r for r in L.journal.rows() if r["fid"] == job["job_id"]), None)
            if row is None or row["step"] in ("encoding", "checking"):
                self._local_forget(job)                 # nothing touched yet: the hub hands it out again
                L.fail(job, msg)
            else:                                       # past the hub's check: the journal finishes it later
                say(f"own video {job['job_id']}: stopped at {row['step']} ({msg}); it's finished at the next start")
                self.problem = f"own video {job['job_id']}: {msg}"[:300]
                if not self.stopping:
                    L.fail(job, msg)
        finally:
            self.awake.work_ended()
            self.now.clear()

    def do_copyback(self, job: dict) -> None:
        """A checked copy takes the place of this computer's original (copyback.py)."""
        from .copyback import CopyBack
        L = self.own()
        self.awake.work_started()
        self.now.job("own", job["path"], size=job["new_size"])
        try:
            CopyBack(L).run(job)
        except Cancelled:
            say(f"copy back of video {job['job_id']}: the hub took it back; the original is as it was")
        except Exception as e:  # noqa: BLE001
            msg = "worker stopped" if self.stopping else f"{type(e).__name__}: {e}"
            if L.pending():                         # past the fetch: the journal finishes it later
                say(f"copy back of video {job['job_id']}: stopped ({msg}); it's finished later")
                self.local_recovered = time.time()  # not at once: whatever is wrong needs a moment
                if not self.stopping:
                    self.problem = f"video {job['job_id']}: {msg}"[:300]
            else:
                L.fail(job, msg)
        finally:
            self.awake.work_ended()
            self.now.clear()

    def _local_forget(self, job: dict) -> None:
        L = self.own()
        row = next((r for r in L.journal.rows() if r["fid"] == job["job_id"]), None)
        if row and row["step"] in ("encoding", "checking"):
            from .localjobs import _rm
            _rm(row["data"].get("tmp"))
            L.journal.drop(job["job_id"])

    def do_job(self, job: dict) -> None:
        jid = job["job_id"]
        d = scratch()
        src = os.path.join(d, f"{jid}-in{job['ext']}")
        out = os.path.join(d, f"{jid}-out{job['ext']}")
        say(f"job {jid}: {job['src_name']} ({job.get('reason', '')}) with {job['encoder']}")
        self.awake.work_started()
        self.now.job("hub", job["src_name"], size=job["src_size"])
        t0 = time.time()
        try:
            self.download(job, src)
            self.encode(job, src, out)
            size = self.upload(job, out)
            self.health.good("video")
            self.now.done("ok", before=job["src_size"], after=size)
            say(f"job {jid}: done, {job['src_size'] / 1e6:.0f} MB -> {size / 1e6:.0f} MB in {time.time() - t0:.0f}s")
        except Cancelled:
            say(f"job {jid}: the hub took it back")
        except Exception as e:  # noqa: BLE001 - tell the hub; another computer or the NAS does it
            msg = "worker stopped" if self.stopping else f"{type(e).__name__}: {e}"
            say(f"job {jid}: failed: {msg}")
            self.count_failed(e)
            self.hub.call("POST", f"/api/v1/worker/jobs/{jid}/fail", {"error": msg[:400]})
        finally:
            self.awake.work_ended()
            self.now.clear()
            for p in (src, out):
                try:
                    os.remove(p)
                except OSError:
                    pass

    def load_part(self) -> dict:
        """How the computer is doing, to go along with a progress note: so the hub sees it every 15 seconds during a job, not
        once a minute."""
        if time.monotonic() - self.load_at < LOAD_SEC:
            return {}
        self.load_at = time.monotonic()
        try:
            now = load_now(LOAD_WAIT)
        except Exception:  # noqa: BLE001 - never stop a job over this
            return {}
        return {"load": now} if now else {}

    def progress(self, jid, pct, phase, url=None, move=None) -> None:
        self.now.progress(pct, phase, (move or {}).get("rate"))
        code, r = self.hub.call("POST", url or f"/api/v1/worker/jobs/{jid}/progress",
                                {"percent": pct, "phase": phase, **({"move": move} if move else {}), **self.load_part()},
                                wait_busy=False)    # never hold up an encode for a progress note
        if code == 404 or (r or {}).get("cancel"):
            raise Cancelled()

    # ---- download (resumes after a dropped connection)
    def download(self, job, dst) -> None:
        self.fetch_url(self.hub.url + job["source"], {"Authorization": "Bearer " + self.hub.token}, job["src_size"],
                       dst, job["job_id"], source="hub")

    def fetch_url(self, url, headers, size, dst, jid, progress_url=None, tries_max=20, connect_timeout=120, source="") -> None:
        """Download `size` bytes to dst, resuming after a dropped connection. 404/410: Cancelled. 503: waits as
        asked (the hub is busy, or still fetching the file), without counting as a try."""
        have = os.path.getsize(dst) if os.path.exists(dst) else 0
        last = 0.0
        tries = 0
        pace = Pace(size, source)
        while have < size:
            if self.stopping:
                raise RuntimeError("stopping")
            req = urllib.request.Request(url, headers={**headers, "User-Agent": version(), "Range": f"bytes={have}-"})
            try:
                with urllib.request.urlopen(req, timeout=connect_timeout,
                                            context=tls() if url.startswith("https") else None) as r, \
                        open(dst, "ab") as f:
                    if have and r.status != 206:
                        f.truncate(0); have = 0
                    for b in iter(lambda: r.read(1024 ** 2), b""):
                        f.write(b); have += len(b)
                        alive()
                        if time.time() - last > PROGRESS_SEC:
                            self.progress(jid, pace.pct(have), "download", url=progress_url, move=pace.at(have)); last = time.time()
                        if self.stopping:
                            raise RuntimeError("stopping")
            except urllib.error.HTTPError as e:
                if e.code in (404, 410):
                    raise Cancelled() from e
                if e.code == 503:                  # busy, or not there yet: wait as it asks, doesn't count as a try
                    self.progress(jid, pace.pct(have), "download (waiting)", url=progress_url,
                                  move={**pace.at(have), "rate": None, "waiting": True})
                    time.sleep(busy_wait(e.headers)); continue
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                tries += 1
                if tries > tries_max:
                    raise
                self.health.bad("network", e)
                say(f"download interrupted ({e}); going on from {have / 1e6:.0f} MB")
                time.sleep(min(60, 5 * tries))
        self.health.good("network")
        if have != size:
            raise RuntimeError(f"downloaded {have} bytes, expected {size}")

    # ---- helping a full PC: its original from that PC (or through the hub), the result to the hub (N9b)
    def do_dest(self, job: dict) -> None:
        jid = job["job_id"]
        d = scratch()
        own = bool(job.get("local"))                    # this computer's own file: read straight from its disk
        src = job["path"] if own else os.path.join(d, f"D{jid}-in{job['ext_in']}")
        out = os.path.join(d, f"D{jid}-out{job['ext']}")
        say(f"helping job {jid}: {os.path.basename(job['path'].replace(chr(92), '/'))} "
            f"({'here' if own else job.get('from', 'another computer')}, {job.get('reason', '')}) with {job['encoder']}")
        self.awake.work_started()
        self.now.job("own" if own else "help", job["path"], "" if own else job.get("from") or "", job["size"])
        t0 = time.time()
        try:
            if own:
                from .lend import still_same
                ok, why = still_same({"path": src, "size": job["size"], "mtime": job["mtime"]})
                if not ok:
                    self.hub.call("POST", job["fail"], {"error": why, "changed": True}); return
            else:
                self.fetch_original(job, src)
            t1 = time.time()
            _rm_quiet(out)
            # a hub before 0.33.0 doesn't say how big a copy may be: this is what it accepts
            job.setdefault("max_bytes", int(job["size"] * 1.1) + 16 * 1024 ** 2)
            self.encode(job, src, out)
            if os.path.getsize(out) > job["max_bytes"]:
                raise NotSmaller(self.wont_shrink(job, os.path.getsize(out), 100))
            t2 = time.time()
            body = self.own().checks(job, src, out)
            body["times"] = {**({} if own else {"download": round(t1 - t0)}), "encode": round(t2 - t1),
                             "check": round(time.time() - t2)}
            size = self.upload(job, out, extra={"checks": body})
            self.health.good("video")
            self.now.done("ok", before=job["size"], after=size)
            say(f"helping job {jid}: done, {job['size'] / 1e6:.0f} MB -> {size / 1e6:.0f} MB in {time.time() - t0:.0f}s")
        except Cancelled:
            say(f"helping job {jid}: the hub took it back")
        except Exception as e:  # noqa: BLE001 - tell the hub; another computer does it
            msg = "worker stopped" if self.stopping else f"{type(e).__name__}: {e}"
            say(f"helping job {jid}: failed: {msg}")
            self.count_failed(e)
            self.hub.call("POST", job["fail"], {"error": msg[:400]})
        finally:
            self.awake.work_ended()
            self.now.clear()
            _rm_quiet(out)
            if not own:
                _rm_quiet(src)

    def fetch_original(self, job: dict, dst: str) -> None:
        """Straight from the other computer if it can be reached; otherwise the hub has it uploaded and we fetch it
        from there."""
        jid = job["job_id"]
        direct = job.get("direct") or {}
        if direct.get("url"):
            try:
                self.fetch_url(direct["url"], {}, job["size"], dst, jid, job.get("progress"), tries_max=3,
                               connect_timeout=15, source="pc")
                return
            except Cancelled:
                raise                               # 410: the file changed or is gone there
            except Exception as e:  # noqa: BLE001 - can't reach it: through the hub instead
                say(f"helping job {jid}: can't fetch it from {job.get('from', 'the other computer')} directly ({e}); "
                    "through the hub instead")
        if not job.get("relay"):
            raise RuntimeError("the other computer can't be reached")
        code, _ = self.hub.call("POST", job["relay"] + "/want", {})
        if code not in (200, 202):
            raise RuntimeError(f"the hub can't fetch it ({code})")
        self.fetch_url(self.hub.url + job["relay"], {"Authorization": "Bearer " + self.hub.token}, job["size"], dst,
                       jid, job.get("progress"), source="hub")

    def start_lend_uploads(self, asks: list) -> None:
        """The hub asked for some of this computer's originals (another worker couldn't reach this one)."""
        for a in asks:
            if not isinstance(a, dict) or not isinstance(a.get("id"), int) or not a.get("url") or not a.get("path"):
                continue
            t = self.lend_uploads.get(a["id"])
            if t and t.is_alive():
                continue
            t = threading.Thread(target=self.lend_upload, args=(a,), daemon=True)
            self.lend_uploads[a["id"]] = t
            t.start()

    def lend_upload(self, a: dict) -> None:
        from .lend import still_same
        ok, why = still_same(a)
        if not ok:
            self.hub.call("POST", a["url"] + "/gone", {"error": why}); return
        try:
            self.upload({"job_id": a["id"], "result": a["url"], "complete": a["url"] + "/done",
                         "progress": a["url"] + "/progress"}, a["path"])
            say(f"sent an original to the hub for another computer ({a['size'] / 1e6:.0f} MB)")
        except Exception as e:  # noqa: BLE001 - the hub asks again
            say(f"couldn't send an original to the hub: {type(e).__name__}: {e}")

    # ---- encode (low priority, frozen while a game runs)
    @staticmethod
    def wont_shrink(job, written: int, pct: float) -> str:
        """Why this copy will be no use because of its size, or "" to go on. Only for jobs that say how big it may get."""
        most, size = job.get("max_bytes"), job.get("size") or 0
        if not most:
            return ""
        if written > most:
            return f"{written / 1e6:.0f} MB at {pct:.0f}%, and only {most / 1e6:.0f} MB would be worth keeping"
        # Quiet parts can still follow, so early on it has to be well over the original, not just a little.
        if (pct >= 25 and written * 100 / pct > size * 1.25) or (pct >= 50 and written * 100 / pct > size * 1.1):
            return f"about {written / pct / 1e4:.0f} MB in the end, from an original of {size / 1e6:.0f} MB"
        return ""

    def encode(self, job, src, out) -> None:
        """The hub's command first (it decodes on the graphics card where it can), then its CPU-decode fallback."""
        try:
            self.encode_with(job, src, out, job["args"])
        except RuntimeError as e:
            fb = job.get("fallback_args")
            if self.stopping or not fb or fb == job["args"]:
                raise
            say(f"job {job['job_id']}: {e}; trying again with CPU decoding")
            if health.MEMORY.search(str(e)):
                self.health.bad("memory", e)    # the second try may work: still worth knowing
            self.encode_with(job, src, out, fb)

    def encode_with(self, job, src, out, template) -> None:
        from .compress import running_game, set_priority
        jid = job["job_id"]
        args = [a.replace("{in}", src).replace("{out}", out) for a in template]
        cmd = [find_tool("ffmpeg"), "-progress", "pipe:1", "-nostats"] + args
        dur = float(job.get("duration") or 0)
        c = cfg()["compress"]
        after = c["resume_after_sec"]
        hs = hubsettings.now(load_key())
        pause = hs["pause_for_games"]
        back, look = hubsettings.BackOff(), Looking()
        self.proc = p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                         text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        set_priority(p)
        try:
            import psutil
            ps = psutil.Process(p.pid)
        except Exception:
            ps = None; pause = False; hs["back_off"] = False
        errs, pct, written = [], [0.0], [0]
        reader = threading.Thread(target=lambda: errs.extend([x for x in p.stderr.read().splitlines() if x.strip()][-20:]), daemon=True)
        reader.start()

        def read_progress():
            for line in p.stdout:
                alive()
                if line.startswith("out_time_us=") and dur:
                    try:
                        pct[0] = min(99.0, int(line.split("=", 1)[1]) / 1e6 / dur * 100)
                    except ValueError:
                        pass
                elif line.startswith("total_size="):
                    try:
                        written[0] = int(line.split("=", 1)[1])
                    except ValueError:
                        pass                    # "N/A" before the first frame
        threading.Thread(target=read_progress, daemon=True).start()
        paused, clear_since, last, held, why = False, None, 0.0, False, ""
        try:
            while p.poll() is None:
                if hs["back_off"] and ps is not None:
                    t = time.time()
                    if t - look.at >= 5:
                        hs = hubsettings.now(load_key())       # the hub may change the levels while a job runs
                    was = back.held
                    others, gpu = look.others(ps, t)
                    held = back.step(t, idle_seconds(), others, gpu, hs["back_off_cpu"], hs["back_off_gpu"],
                                     on=hs["back_off"])
                    if held != was:
                        say(f"job {jid}: " + ("making way for the person at this computer" if held else
                                              "the person at this computer is done - encoding again"))
                g = running_game() if pause else None
                g = g or ("someone is using this computer" if held else None)
                if g:
                    clear_since = None
                    if not paused:
                        ps.suspend(); paused = True; why = g
                        if not held:
                            say(f"job {jid}: paused, {g} is running")
                elif paused:
                    clear_since = clear_since or time.time()
                    if time.time() - clear_since >= after or why == "someone is using this computer":
                        ps.resume(); paused = False
                        if why != "someone is using this computer":
                            say(f"job {jid}: game closed - encoding again")
                big = self.wont_shrink(job, written[0], pct[0])
                if big:
                    if paused:
                        ps.resume()
                    p.terminate()
                    raise NotSmaller(big)
                if paused:
                    alive()                 # held for a game on purpose: not stuck
                if time.time() - last > PROGRESS_SEC:
                    try:
                        self.progress(jid, pct[0], ("paused (someone is using the PC)" if why == "someone is using this computer"
                                                    else "paused (game)") if paused else "encode", url=job.get("progress"))
                    except Cancelled:
                        if paused:
                            ps.resume()
                        p.terminate(); raise
                    last = time.time()
                if self.stopping:
                    if paused:
                        ps.resume()
                    p.terminate()
                time.sleep(1)
        finally:
            if p.poll() is None:
                p.kill()
            p.wait()
            self.proc = None
        if self.stopping:
            raise RuntimeError("stopping")
        if p.returncode != 0 or not os.path.exists(out):
            reader.join(10)                     # ffmpeg is gone, but what it said may still be on its way
            why = " | ".join(errs[:2] + errs[2:][-2:]) or f"it said nothing, exit code {p.returncode & 0xFFFFFFFF:#x}"
            raise RuntimeError(f"ffmpeg failed: {why}"[:400])       # the first lines say why
        if "-noautorotate" in args and rotation.keep(src, out):
            say(f"job {jid}: this ffmpeg left out the rotation; put back from the original")

    # ---- upload in pieces (resumes from what the hub already has)
    def upload(self, job, path, extra: dict | None = None) -> int:
        jid = job["job_id"]
        size = os.path.getsize(path)
        sha = hashlib.sha256()
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(4 * 1024 ** 2), b""):
                sha.update(b)
        code, r = self.hub.call("GET", job["result"])
        sent = (r or {}).get("received", 0) if code == 200 else 0
        sent = 0 if sent > size else sent
        pace = Pace(size)
        pace.at(sent)
        tries = 0
        with open(path, "rb") as f:
            while sent < size:
                if self.stopping:
                    raise RuntimeError("stopping")
                f.seek(sent)
                data = f.read(CHUNK)
                code, r = self.hub.call("PUT", f"{job['result']}?offset={sent}", data=data,
                                        headers={"Content-Type": "application/octet-stream"}, timeout=180)
                if code == 0 or code >= 500:
                    tries += 1
                    if tries > 20:
                        raise HubDown((r or {}).get("error") or f"the hub answered {code}")
                    self.health.bad("network", (r or {}).get("error") or code)
                    say(f"upload interrupted ({(r or {}).get('error') or code}); trying again")
                    time.sleep(min(60, 5 * tries))
                    code, r = self.hub.call("GET", job["result"])
                    sent = (r or {}).get("received", sent) if code == 200 else sent
                    continue
                if code == 200 or (code == 409 and "received" in (r or {})):
                    sent = r["received"]           # 409: out of step, carry on from what the hub has
                elif code in (404, 409):
                    raise Cancelled()
                else:
                    raise RuntimeError(f"upload refused ({code}): {r}")
                self.progress(jid, pace.pct(sent), "upload", url=job.get("progress"), move=pace.at(sent))
                alive()
        code, r = self.hub.call("POST", job.get("complete") or f"/api/v1/worker/jobs/{jid}/complete",
                                {"size": size, "sha256": sha.hexdigest(), **(extra or {})}, timeout=600)
        if code != 200:
            raise RuntimeError(f"the hub refused the result: {(r or {}).get('error')}")
        return size


    # ---- analysis: a batch of photos (or one video) to look at
    def do_batch(self, job: dict) -> None:
        jid, files = job["job_id"], job["files"]
        say(f"batch {jid}: looking at {len(files)} {'file' if len(files) == 1 else 'files'}")
        self.batch, self.batch_gone = jid, None
        self.awake.work_started()
        self.now.job("photos")
        t0, done, nfaces = time.time(), 0, 0
        try:
            if self.analyser is None:
                self.analyser = Analyser()
            for f in files:
                if self.stopping or state()[0] != "available":
                    break                    # the rest goes back to the hub (a game started, editing, stopping)
                if self.batch_gone == jid:
                    raise Cancelled()
                path = os.path.join(scratch(), f"a{jid}-{f['id']}{os.path.splitext(f['name'])[1]}")
                try:
                    body = {"file_id": f["id"]}
                    try:
                        url = job["file"].format(file_id=f["id"])
                        if f["kind"] == "video" and int(f.get("size") or 0) > STREAM_OVER:
                            # a big video: only the frames it needs, read from the hub (a few MB, not the whole file)
                            body.update(self.analyser.look(self.hub.url + url, "video", int(job.get("thumb_px") or 384),
                                                           options=self.stream_options()))
                        else:
                            body["sha256"] = self.fetch(url, path, jid, time.time() + FILE_MAX_SEC)
                            body.update(self.analyser.look(path, f["kind"], int(job.get("thumb_px") or 384)))
                        nfaces += len(body["faces"])
                    except Cancelled:
                        raise
                    except Exception as e:  # noqa: BLE001 - an unreadable file: tell the hub, go on
                        body = {"file_id": f["id"], "error": f"{type(e).__name__}: {e}"[:300]}
                    code, r = self.hub.call("POST", job["result"], body, timeout=120)
                    if code == 404 or (r or {}).get("cancel"):
                        raise Cancelled()
                    if code == 0 or code >= 500:
                        raise HubDown((r or {}).get("error") or f"the hub answered {code}")
                    if code != 200:
                        say(f"batch {jid}: the hub refused {f['name']} ({code}): {r}")
                    if "error" in body:
                        say(f"batch {jid}: {f['name']}: {body['error']}")
                    done += 1
                    self.now.progress(done / len(files) * 100, "photos")
                    alive(force=True)
                finally:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            say(f"batch {jid}: {done} looked at, {nfaces} faces, in {time.time() - t0:.0f}s")
            if done:
                self.health.good("photos")
                self.now.done("ok", count=done)
        except Cancelled:
            say(f"batch {jid}: the hub took it back")
            return
        except HubDown:
            say(f"batch {jid}: stopped, the hub isn't answering; it hands the rest out again")
            raise
        except Exception as e:  # noqa: BLE001 - the models wouldn't load, say: the rest goes back to the hub
            say(f"batch {jid}: stopped: {type(e).__name__}: {e}")
            self.health.bad("photos", f"{type(e).__name__}: {e}")
            self.now.done("failed", f"{type(e).__name__}: {e}")
            if self.health.photos_wait():
                say(f"looking at photos failed {self.health.row['photos']} times in a row: trying again in {(self.health.photos_until - time.time()) / 60:.0f} minutes")
        finally:
            self.awake.work_ended()
            self.now.clear()
            self.batch = None
        self.hub.call("POST", job["done"])
        if self.health.photos_wait():
            self.heartbeat()                    # the hub gives no batches until a check-in says photos are fine again

    def count_failed(self, e: Exception) -> None:
        """A video failed here (not: this worker was stopped, or the copy only grew, which is the video's doing)."""
        if not self.stopping:
            if isinstance(e, NotSmaller):
                self.now.done("skipped", "Left as it is: a copy wouldn't be smaller")
            else:
                self.now.done("failed", f"{type(e).__name__}: {e}")
        if not self.stopping and not isinstance(e, NotSmaller):
            self.health.bad("network" if health.is_network(e) else "video", f"{type(e).__name__}: {e}")

    def stream_options(self) -> dict:
        """FFmpeg's options for reading a video from the hub: this worker's key, a time limit on every read, and
        reconnecting (also when the hub says it's busy) rather than failing."""
        return {"headers": f"Authorization: Bearer {self.hub.token}\r\nUser-Agent: {version()}\r\n",
                "rw_timeout": "60000000", "reconnect": "1", "reconnect_on_network_error": "1",
                "reconnect_on_http_error": "503,502,504", "reconnect_delay_max": "30"}

    def fetch(self, path_on_hub, dst, jid=None, deadline=None) -> str:
        """Download one file to look at (no resume, just a few tries). Returns its SHA-256. Stops when the hub
        takes the batch back, and gives up (TooLong) past `deadline`: a huge or endless file must never hold this
        computer for hours."""
        tries = busy = 0
        while True:
            if deadline and time.time() > deadline:
                raise TooLong(f"downloading it took over {FILE_MAX_SEC // 60} minutes: given up")
            sha = hashlib.sha256()
            req = urllib.request.Request(self.hub.url + path_on_hub, headers={
                "Authorization": "Bearer " + self.hub.token, "User-Agent": version()})
            try:
                with urllib.request.urlopen(req, timeout=120, context=tls()) as r, open(dst, "wb") as f:
                    for b in iter(lambda: r.read(1024 ** 2), b""):
                        f.write(b); sha.update(b)
                        alive()
                        if self.stopping:
                            raise RuntimeError("stopping")
                        if jid is not None and self.batch_gone == jid:
                            raise Cancelled()
                        if deadline and time.time() > deadline:
                            raise TooLong(f"downloading it took over {FILE_MAX_SEC // 60} minutes: given up")
                return sha.hexdigest()
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise Cancelled() from e
                if e.code == 503 and busy < 60:     # the hub is busy: wait as it asks, doesn't count as a try
                    busy += 1; time.sleep(busy_wait(e.headers)); continue
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                tries += 1
                if tries == 5:
                    raise
                time.sleep(5 * tries)


class Analyser:
    """Reelsift's own models (media.py): CLIP for what's in the picture, InsightFace buffalo_l for faces."""

    def __init__(self):
        from . import media
        from .util import WINDOWS
        media.need_ai()
        try:                         # the models run in this process: lower its priority, as [compress] says
            import psutil
            level = cfg()["compress"]["priority"]
            p = psutil.Process()
            if WINDOWS:
                p.nice({"idle": psutil.IDLE_PRIORITY_CLASS, "below_normal": psutil.BELOW_NORMAL_PRIORITY_CLASS}
                       .get(level, psutil.NORMAL_PRIORITY_CLASS))
            else:
                p.nice(max(0, {"idle": 19, "below_normal": 10}.get(level, 0) - p.nice()))
        except Exception:  # noqa: BLE001
            pass
        self.m = media
        self.clip = media.Clip()
        self.faces = media.Faces()

    def look(self, path, kind, thumb_px, options=None) -> dict:
        """Faces, CLIP and a thumbnail for one file: a path, or (a video only) a web address with FFmpeg `options`."""
        import base64
        m = self.m
        if kind == "video":
            c, vs, meta = m.video_meta(path, options, timeout=(30, 60) if options else None)
            try:
                frames = m.video_frames(c, vs, meta.get("duration") or 0, m.n_samples(meta.get("duration")),
                                        on_frame=alive)
            finally:
                c.close()
            if not frames:
                raise RuntimeError("no frames could be read")
        else:
            rgb, _ = m.photo_load(path)
            frames = [(0.0, rgb)]
        b64 = lambda a: base64.b64encode(a.tobytes() if hasattr(a, "tobytes") else a).decode()
        out = {"faces": [], "clip": []}
        for t, rgb in frames:
            out["clip"].append({"t": t, "emb": b64(self.clip.image(rgb))})
            H, W = rgb.shape[:2]
            for (b, sc, kps) in self.faces.detect(rgb):
                w, h = b[2] - b[0], b[3] - b[1]
                if sc < m.FACE_MIN_SCORE or min(w, h) < m.FACE_MIN_PX:
                    continue
                emb, crop = self.faces.embed(rgb, kps)
                out["faces"].append({"t": t, "x": float(b[0] / W), "y": float(b[1] / H), "w": float(w / W),
                                     "h": float(h / H), "score": float(sc), "emb": b64(emb), "crop": b64(_jpeg(crop, 112))})
        out["thumb"] = b64(_jpeg(frames[len(frames) // 2][1], thumb_px))
        if kind != "video":
            try:                             # for the hub's duplicates and bursts; never fails the result
                out["fingerprint"] = m.fingerprint(path)
            except Exception:  # noqa: BLE001
                pass
        return out


def _jpeg(rgb, px) -> bytes:
    from .media import cv2
    h, w = rgb.shape[:2]; s = px / max(h, w)
    if s < 1:
        rgb = cv2.resize(rgb, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise RuntimeError("couldn't make a JPEG")
    return buf.tobytes()


# ---- commands
def enroll(hub: str, code: str, name: str | None = None) -> None:
    name = name or cfg()["worker"]["name"] or platform.node()
    encs = find_encoders()
    status, r = Hub(hub).call("POST", "/api/v1/workers/enroll",
                              {"code": code, "name": name, "version": version(), "caps": caps(encs, analyse_caps())})
    if status != 200:
        raise SystemExit(f"The hub refused: {(r or {}).get('detail') or r}")
    k = load_key()
    k.update(hub=hub.rstrip("/"), token=r["token"], worker_id=r["worker_id"], name=name)
    save_key(k)
    print(f"Joined the hub as '{name}'. Encoders here: {', '.join(encs) or 'none found'}.")
    print("Start taking jobs with: reelsift worker      (or at log-in: reelsift autostart on --worker)")


def settle(reply, sent) -> None:
    """Apply the hub's settings from a heartbeat's answer (see hubsettings)."""
    k = load_key()
    if hubsettings.apply(k, reply, sent):
        save_key(k)
        s = hubsettings.now(k)
        if (reply or {}).get("settings") and sent is None:
            say(f"settings from the hub: {', '.join(f'{n}={v}' for n, v in sorted(s.items()))}")


def switch(what: str, on: bool) -> None:
    k = load_key()
    if not k.get("token"):
        raise SystemExit("Not joined to a hub yet: reelsift worker enroll --hub URL --code CODE")
    hubsettings.change(k, what, on)
    save_key(k)
    st, why = state()
    part = hubsettings.heartbeat_part(k)
    code, r = Hub(k["hub"], k["token"]).call("POST", "/api/v1/worker/heartbeat", {"version": version(), "state": st,
                                                                                  "state_reason": why, **part})
    if code == 200:
        settle(r, part.get("changes"))
    print({("editing", True): "Editing: no jobs on this computer until 'reelsift worker editing off'.",
           ("editing", False): "Editing off: taking jobs again.",
           ("paused", True): "Paused: no new jobs until 'reelsift worker resume'.",
           ("paused", False): "Resumed: taking jobs again.",
           ("local_files", True): "The hub may shrink videos in folders picked for this computer (after approval).",
           ("local_files", False): "The hub won't read or change files on this computer (what it already started is "
                                   "finished safely)."}[(what, on)])


def _rm_quiet(p) -> None:
    try:
        os.remove(p)
    except OSError:
        pass


def _remove(p) -> None:
    try:
        os.remove(p)
    except OSError:
        pass


def running_pid(lock: str = "worker") -> int | None:
    """The worker (or its watchdog) running on this computer, if any (from its lock file)."""
    try:
        import psutil
        pid = int(open(wpath(f"{lock}.lock")).read().strip() or 0)
        if pid and psutil.pid_exists(pid):
            name = psutil.Process(pid).name().lower()
            if "python" in name or "reelsift" in name:
                return pid
    except (ImportError, OSError, ValueError, Exception):  # noqa: BLE001 - no lock, no psutil, process gone
        pass
    return None


def start_background() -> None:
    """Start the worker detached from this console (it keeps running when the window closes)."""
    from .autostart import _cmd
    _remove(wpath("STOP"))
    cmd = _cmd("worker")
    if WINDOWS:
        subprocess.Popen(cmd, creationflags=0x00000008 | 0x00000200 | NO_WINDOW, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(cmd, start_new_session=True, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def console(action: str) -> None:
    """reelsift worker start | stop | restart, from any console on this computer. The STOP and RESTART files reach
    the worker between jobs, or its watchdog while it waits to start the worker again after a crash."""
    pid = running_pid() or running_pid("watchdog")
    if action == "start":
        if pid:
            print(f"The worker is already running (process {pid})."); return
        start_background(); print("The worker is starting in the background. `reelsift worker status` shows it.")
    elif action == "stop":
        if not pid:
            print("The worker isn't running."); return
        open(wpath("STOP"), "w").close()
        print("The worker stops after its current job (it gives the rest back to the hub).")
    elif action == "restart":
        if not pid:
            start_background(); print("The worker wasn't running: starting it in the background."); return
        open(wpath("RESTART"), "w").close()
        print("The worker restarts after its current job.")
    elif action == "update":
        if not pid:
            print("The worker isn't running: `reelsift worker start` starts it, and it updates when it starts."); return
        open(wpath("UPDATE"), "w").close()
        print("The worker installs the version the hub asks for after its current job (if there is a newer one).")
    elif action == "log":
        print(watchdog.logs_text() or "No log yet.")


def status() -> None:
    k = load_key()
    if not k.get("token"):
        print("Not joined to a hub yet: reelsift worker enroll --hub URL --code CODE"); return
    st, why = state()
    print(f"Hub: {k['hub']}  (this computer: '{k.get('name')}', worker {k.get('worker_id')})")
    print(f"State: {st}{' - ' + why if why else ''}")
    hs = hubsettings.now(k)
    print("Settings: " + ", ".join(f"{n}={v}" for n, v in hs.items())
          + ("  (kept the same as the hub's)" if k.get("settings_rev") else ""))
    print(f"Encoders here: {', '.join(find_encoders()) or 'none found'}")
    a = analyse_caps()
    print(f"Looks at photos: {'yes, on ' + a['device'] if a else 'no (needs the AI extra, and [worker] analyse = true)'}")
    code, r = Hub(k["hub"], k["token"]).call("POST", "/api/v1/worker/heartbeat",
                                             {"version": version(), "state": st, "state_reason": why})
    print("Hub: reachable" if code == 200 else f"Hub: not reachable or refused ({code}: {r})")


def main(once=False) -> None:
    if not find_tool("ffmpeg"):
        say("ffmpeg not found: the worker can't start")
        raise SystemExit("ffmpeg is needed: https://ffmpeg.org/download.html (or: winget install ffmpeg)")
    from .compress import SingleInstance
    selfupdate.clean_old_exes()
    try:
        selfupdate.repair_launcher()        # after an update from 1.3.5 or older, `reelsift` printed nothing
    except Exception as e:  # noqa: BLE001 - never stop the worker over this
        say(f"couldn't check the reelsift command: {type(e).__name__}: {e}")
    selfupdate.forget_old_failures()
    lock = SingleInstance("worker")
    if not lock.acquire():
        print("The worker is already running on this computer (`reelsift worker status` shows it)."); return
    w = Worker()
    try:
        while True:
            try:
                w.run(once=once)
                break
            except (SystemExit, KeyboardInterrupt):
                raise
            except Exception:  # noqa: BLE001 - a bug or a surprise: log it, wait, carry on rather than stop
                if once:
                    raise
                say("unexpected problem, carrying on in a minute:\n" + traceback.format_exc())
                w.problem = "unexpected problem: " + traceback.format_exc().strip().splitlines()[-1][:250]
                w.pause(60)
                if w.stopping:
                    break
    except KeyboardInterrupt:
        say("stopping: giving the current job back to the hub")
        w.stop()
    finally:
        lock.release()
