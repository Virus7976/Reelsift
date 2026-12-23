"""Small shared helpers: where things live, logging, and the few places the operating system matters."""
from __future__ import annotations

import datetime
import os
import re
import shutil
import ssl
import subprocess
import sys

from .config import cfg

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
NO_WINDOW = 0x08000000 if WINDOWS else 0


def workdir() -> str:
    d = cfg()["library"]["workdir"]
    os.makedirs(d, exist_ok=True)
    return d


def wpath(*parts: str) -> str:
    return os.path.join(workdir(), *parts)


def catalog_db() -> str: return wpath("catalog.db")
def review_db() -> str: return wpath("review.db")
def compress_db() -> str: return wpath("compress.db")
def thumbs_dir() -> str: return wpath("thumbs")
def models_dir() -> str: return wpath("models")


def log(*msg, file: str = "reelsift.log") -> None:
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  " + " ".join(str(m) for m in msg)
    try:
        with open(wpath(file), "a", encoding="utf-8") as f:     # the file first: it's what matters
            f.write(line + "\n")
    except OSError:
        pass
    try:
        print(line, flush=True)
    except (OSError, ValueError):   # no usable console (started in the background on Windows): the file has it
        pass


def norm(p: str) -> str:
    """Lower-case path with forward slashes: what every rule and pattern is matched against."""
    return p.replace("\\", "/").lower()


def now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or u == "TB":
            return f"{n:.0f} {u}" if u in ("B", "KB") else f"{n:.1f} {u}"
        n /= 1000
    return str(n)


def fmt_time(s: float | None) -> str:
    s = int(round(s or 0))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


DATE_RX = re.compile(r"(19|20)\d\d-\d\d-\d\d")


def day_of(created, mtime) -> str:
    """Capture day: the date the camera wrote into the file, else the file's modified date."""
    s = str(created or "").replace(":", "-")[:10]
    if DATE_RX.match(s) and not s.startswith("1970"):
        return s
    try:
        return datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d") if mtime else ""
    except (OSError, ValueError, OverflowError):
        return ""


def find_tool(name: str) -> str | None:
    """ffmpeg / ffprobe / exiftool / ollama: $REELSIFT_FFMPEG_DIR, then PATH, then the usual install places (so a
    tool installed while Reelsift was running, whose PATH entry this process has not seen yet, is still found)."""
    exe = name + (".exe" if WINDOWS else "")
    d = os.environ.get("REELSIFT_FFMPEG_DIR")
    if d and os.path.isfile(os.path.join(d, exe)):
        return os.path.join(d, exe)
    hit = shutil.which(name)
    if hit:
        return hit
    if WINDOWS:
        import glob
        local = os.environ.get("LOCALAPPDATA", "")
        pf = [os.environ.get(v, "") for v in ("ProgramFiles", "ProgramFiles(x86)")]
        places = [os.path.join(local, "Microsoft", "WinGet", "Links", exe),
                  os.path.join(local, "Microsoft", "WinGet", "Packages", f"*{name}*", "*", "bin", exe),
                  os.path.join(local, "Microsoft", "WinGet", "Packages", f"*{name}*", "**", exe),
                  os.path.join(local, "Programs", "*", exe)] + [os.path.join(p, "*", exe) for p in pf if p]
        for pat in places:
            hits = sorted(glob.glob(pat, recursive=True))
            if hits:
                return hits[-1]
    for d in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"):
        if os.path.isfile(os.path.join(d, name)):
            return os.path.join(d, name)
    return None


def sha256_file(path: str, chunk: int = 8 << 20) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb", buffering=0) as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def verified_copy(src: str, dst: str, chunk: int = 8 << 20) -> str:
    """Copy src to dst and prove it arrived: hash while reading the source, flush the copy to disk, then read the copy
    back off the destination and hash it again. A mismatch removes the copy and raises. Returns the checksum.
    Timestamps are carried over like shutil.copy2."""
    import hashlib
    h = hashlib.sha256()
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    try:
        with open(src, "rb", buffering=0) as fi, open(dst, "wb") as fo:
            while True:
                b = fi.read(chunk)
                if not b:
                    break
                h.update(b); fo.write(b)
            fo.flush(); os.fsync(fo.fileno())
        shutil.copystat(src, dst)
        want = h.hexdigest()
        if os.path.getsize(dst) != os.path.getsize(src):
            raise OSError(f"copy is {os.path.getsize(dst)} bytes, the original {os.path.getsize(src)}")
        got = sha256_file(dst, chunk)
        if got != want:
            raise OSError("the copy read back differs from the original (checksum mismatch)")
        return want
    except BaseException:
        try:
            os.remove(dst)
        except OSError:
            pass
        raise


def open_file(path: str) -> None:
    if WINDOWS:
        os.startfile(path)  # type: ignore[attr-defined]
    elif MAC:
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


_awake = None


def keep_awake(on: bool = True) -> None:
    """Stop the computer idle-sleeping while a long job runs (like a video player does)."""
    global _awake
    try:
        if WINDOWS:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))
        elif MAC and on and _awake is None:
            _awake = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        elif MAC and not on and _awake is not None:
            _awake.terminate(); _awake = None
    except Exception:
        pass


def lan_ip() -> str:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.0.1", 9))
        return s.getsockname()[0]
    except OSError:
        return socket.gethostbyname(socket.gethostname())
    finally:
        s.close()


_TLS = None


def tls() -> ssl.SSLContext:
    """Certificates checked the way the operating system checks them (truststore), like pip does. Python's own
    list can miss what Windows fetches on demand, which made https lookups fail on some PCs."""
    global _TLS
    if _TLS is None:
        try:
            import truststore
            _TLS = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except Exception:  # noqa: BLE001 - not installed, or this system can't: Python's own certificates
            _TLS = ssl.create_default_context()
    return _TLS
