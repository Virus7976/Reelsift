"""Every frame of a copy at the original's time (localjobs.time_shift): counting frames doesn't show a stutter."""
import subprocess

from reelsift import localjobs
from reelsift.util import find_tool
from tests.conftest import needs_ffmpeg

UNEVEN = "settb=1/90000,setpts='N*3020+mod(N*37\\,400)+if(gte(N\\,40)\\,2000\\,0)'"


def ff(*args):
    subprocess.run([find_tool("ffmpeg"), "-nostdin", "-y", "-v", "error", *map(str, args)], check=True)


@needs_ffmpeg
def test_a_grid_shows_and_the_exact_times_dont(tmp_path):
    src, grid, exact, short = (tmp_path / n for n in ("src.mp4", "grid.mp4", "exact.mp4", "short.mp4"))
    x264 = ["-c:v", "libx264", "-preset", "ultrafast"]
    ff("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=4", "-vf", UNEVEN, "-fps_mode", "passthrough", "-enc_time_base", "1/90000", *x264, "-bf", "0", src)
    ff("-i", src, "-fps_mode", "passthrough", "-enc_time_base", "1/30", *x264, grid)
    ff("-i", src, "-fps_mode", "passthrough", "-enc_time_base", "1/90000", *x264, exact)       # with B-frames: stored out of order
    ff("-i", src, "-frames:v", "50", "-fps_mode", "passthrough", *x264, short)
    assert localjobs.time_shift(str(src), str(exact), 60) < 1
    assert localjobs.time_shift(str(src), str(grid), 60) > 10
    assert localjobs.time_shift(str(src), str(short), 60) is None           # frames missing: the counts say so
    assert localjobs.time_shift(str(src), str(tmp_path / "none.mp4"), 60) is None
