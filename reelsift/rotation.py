"""The "rotate this when you play it" note of an MP4 or MOV file (the matrix in its video track's header).

Some versions of ffmpeg leave it out when they encode, and a clip filmed upside down then plays upside down. It is 36
bytes at a fixed place, so it can be copied from the original, without writing the rest of the file again.
"""
from __future__ import annotations

import os
import struct
import subprocess
import tempfile

N = 32              # pictures are compared this small, in grey
PLAIN = struct.pack(">9i", 1 << 16, 0, 0, 0, 1 << 16, 0, 0, 0, 1 << 30)


def _boxes(f, start: int, end: int):
    """(type, where its contents start, where it ends) of each box between start and end."""
    at = start
    while at + 8 <= end:
        f.seek(at)
        head = f.read(16)
        if len(head) < 8:
            return
        size, kind, body = struct.unpack(">I", head[:4])[0], head[4:8], at + 8
        if size == 1 and len(head) == 16:
            size, body = struct.unpack(">Q", head[8:])[0], at + 16
        elif size == 0:
            size = end - at
        if size < body - at or at + size > end:
            return                              # not a file we understand: leave it
        yield kind, body, at + size
        at += size


def _child(f, start, end, kind):
    return next(((b, e) for k, b, e in _boxes(f, start, end) if k == kind), None)


def matrix(path: str) -> tuple[int, bytes] | None:
    """(where it is in the file, its 36 bytes) for the first video track, or None."""
    with open(path, "rb") as f:
        moov = _child(f, 0, os.path.getsize(path), b"moov")
        for kind, b, e in _boxes(f, *moov) if moov else ():
            if kind != b"trak":
                continue
            mdia, tkhd = _child(f, b, e, b"mdia"), _child(f, b, e, b"tkhd")
            hdlr = _child(f, *mdia, b"hdlr") if mdia else None
            if not hdlr or not tkhd:
                continue
            f.seek(hdlr[0] + 8)
            if f.read(4) != b"vide":
                continue
            f.seek(tkhd[0])
            at = tkhd[0] + (52 if f.read(1) == b"\x01" else 40)
            if at + 36 > tkhd[1]:
                return None
            f.seek(at)
            m = f.read(36)
            return (at, m) if len(m) == 36 else None
    return None


def turned(m: bytes) -> bool:
    """Whether this matrix turns or mirrors the picture (where it's put doesn't count)."""
    a, b, _, c, d = struct.unpack(">5i", m[:20])
    return (a, b, c, d) != (1 << 16, 0, 0, 1 << 16)


def pictures(path: str) -> list[bytes]:
    """A few small grey pictures from the first seconds, exactly as they are stored. The video is taken out of its file
    first, so no version of ffmpeg can turn them by the note."""
    from .util import NO_WINDOW, find_tool
    ff = find_tool("ffmpeg")
    if not ff:
        return []
    fd, raw = tempfile.mkstemp(suffix=".nut", dir=os.path.dirname(os.path.abspath(path)))
    os.close(fd)
    run = {"stdin": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "timeout": 120, "creationflags": NO_WINDOW}
    try:
        for kind in ("hevc", "h264"):           # only the video's own kind can be written as such
            if subprocess.run([ff, "-v", "error", "-y", "-i", path, "-map", "0:v:0", "-c", "copy", "-frames:v", "90", "-f", kind, raw],
                              stdout=subprocess.DEVNULL, **run).returncode or not os.path.getsize(raw):
                continue
            r = subprocess.run([ff, "-v", "error", "-noautorotate", "-f", kind, "-i", raw, "-vf",
                                f"select='not(mod(n\\,30))',scale={N}:{N},format=gray", "-fps_mode", "passthrough", "-frames:v", "3",
                                "-f", "rawvideo", "-"], stdout=subprocess.PIPE, **run)
            if not r.returncode and r.stdout:
                return [r.stdout[k:k + N * N] for k in range(0, len(r.stdout) - N * N + 1, N * N)]
        return []
    except (OSError, subprocess.TimeoutExpired):
        return []
    finally:
        try:
            os.unlink(raw)
        except OSError:
            pass


def same_way_up(a: list[bytes], b: list[bytes]) -> bool:
    """The pictures clearly match as they are, and clearly not when one is turned or mirrored. Not sure: False."""
    if not a or len(a) != len(b):
        return False

    def off(x, y):
        return sum(abs(p - q) for p, q in zip(x, y)) / len(x)

    def ways(x):
        rows = [x[k * N:(k + 1) * N] for k in range(N)]
        up, side = x[::-1], b"".join(bytes(r[k] for r in reversed(rows)) for k in range(N))
        return up, side, side[::-1], b"".join(r[::-1] for r in rows), b"".join(reversed(rows))
    sure = 0
    for x, y in zip(a, b):
        straight, other = off(x, y), min(off(w, y) for w in ways(x))
        if other <= straight:
            return False
        sure += other > 3 and straight < other / 2
    return sure * 2 > len(a)


def keep(src: str, out: str) -> bool:
    """Give `out` the original's note when it was lost. True when it was put back. Only when the pictures in both are
    the same way up: an ffmpeg that turned the picture itself has done the work already."""
    try:
        s, o = matrix(src), matrix(out)
        if not s or not o or not turned(s[1]) or turned(o[1]) or not same_way_up(pictures(src), pictures(out)):
            return False
        with open(out, "r+b") as f:
            f.seek(o[0])
            f.write(s[1])
        return True
    except (OSError, struct.error):
        return False
