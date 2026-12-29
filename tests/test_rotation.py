import subprocess
import threading

import pytest

from reelsift import rotation, worker
from reelsift.localjobs import probe
from reelsift.util import find_tool
from tests.conftest import make_video, needs_ffmpeg


def turn(path):
    v = next(s for s in probe(str(path))["streams"] if s["codec_type"] == "video")
    return next((int(x["rotation"]) for x in v.get("side_data_list", []) if "rotation" in x), 0)


def ff(*args):
    subprocess.run([find_tool("ffmpeg"), "-v", "error", "-y", *map(str, args)], check=True)


def rotated(tmp_path, deg, *more, ext=".mp4"):
    a, b = tmp_path / "a.mp4", tmp_path / f"r{deg}{ext}"
    make_video(a)
    ff("-display_rotation", deg, "-i", a, "-c", "copy", *more, b)
    if not turn(b):
        pytest.skip("this ffmpeg can't make a turned clip")
    return a, b


@needs_ffmpeg
@pytest.mark.parametrize("deg", [180, 90, -90])
@pytest.mark.parametrize("fast", [True, False])
def test_a_lost_rotation_is_put_back(tmp_path, deg, fast):
    plain, src = rotated(tmp_path, deg)
    out = tmp_path / "out.mp4"
    ff("-i", plain, "-c", "copy", *(["-movflags", "+faststart"] if fast else []), out)
    before = out.read_bytes()
    assert turn(out) == 0
    assert rotation.keep(str(src), str(out))
    assert turn(out) == turn(src)
    after = out.read_bytes()
    assert len(after) == len(before) and sum(x != y for x, y in zip(before, after)) <= 36       # nothing else changed
    assert not rotation.keep(str(src), str(out))            # it has it now
    ff("-i", out, "-f", "null", "-")


@needs_ffmpeg
@pytest.mark.parametrize("turned_by", ["hflip,vflip", "hflip", "vflip"])
def test_a_picture_that_was_turned_already_gets_no_note(tmp_path, turned_by):
    plain, src = rotated(tmp_path, 180)
    out = tmp_path / "out.mp4"
    ff("-i", plain, "-vf", turned_by, "-c:v", "libx264", "-crf", "28", out)
    was = out.read_bytes()
    assert not rotation.keep(str(src), str(out)) and out.read_bytes() == was
    ff("-i", plain, "-c:v", "libx264", "-crf", "35", out)       # compressed hard, but the right way up
    assert rotation.keep(str(src), str(out)) and abs(turn(out)) == 180
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.mp4", "out.mp4", "r180.mp4"]


def test_pictures_that_do_not_say_which_way_up():
    n = rotation.N
    grey, noise = bytes([90]) * n * n, bytes((i * 37 + i // n * 11) % 256 for i in range(n * n))
    assert not rotation.same_way_up([], []) and not rotation.same_way_up([grey], [grey])
    assert rotation.same_way_up([noise] * 3, [noise] * 3)
    assert not rotation.same_way_up([noise] * 3, [noise] * 2)
    assert not rotation.same_way_up([noise], [noise[::-1]])


@needs_ffmpeg
def test_nothing_to_do_is_left_alone(tmp_path):
    plain, src = rotated(tmp_path, 180)
    for a, b in ((plain, src), (src, src), (plain, plain)):
        was = b.read_bytes()
        assert not rotation.keep(str(a), str(b)) and b.read_bytes() == was


def test_files_it_does_not_understand_are_left_alone(tmp_path):
    for i, data in enumerate((b"", b"x" * 5, b"\0\0\0\x08moov", b"\xff\xff\xff\xffmoov" + b"\0" * 40, b"\0\0\0\x01mdat" + b"\0" * 3, b"\0" * 100)):
        p = tmp_path / str(i)
        p.write_bytes(data)
        assert rotation.matrix(str(p)) is None
        assert not rotation.keep(str(p), str(p)) and p.read_bytes() == data
    assert not rotation.keep(str(tmp_path / "gone"), str(tmp_path / "gone"))


def bare(monkeypatch):
    monkeypatch.setattr(worker, "load_key", lambda: {})
    w = worker.Worker.__new__(worker.Worker)
    w.stopping, w.proc, w.progress = False, None, lambda *a, **k: None
    return w


@needs_ffmpeg
def test_the_worker_puts_it_back_after_an_encode(tmp_path, monkeypatch):
    plain, src = rotated(tmp_path, 180)
    out = tmp_path / "out.mp4"
    # an ffmpeg that loses it, stood in for: the picture comes from the clip without the note
    w = bare(monkeypatch)
    w.encode_with({"job_id": 1}, str(src), str(out), ["-v", "error", "-y", "-noautorotate", "-i", str(plain), "-c", "copy", "{out}"])
    assert abs(turn(out)) == 180
    ff("-y", "-i", plain, "-c", "copy", out)
    w.encode_with({"job_id": 1}, str(src), str(out), ["-v", "error", "-y", "-i", str(plain), "-c", "copy", "{out}"])
    assert turn(out) == 0                                   # a command that turns the picture itself: hands off


@needs_ffmpeg
def test_a_failed_encode_always_says_why(tmp_path, monkeypatch):
    w = bare(monkeypatch)
    real = threading.Thread

    class Slow(real):                                       # what ffmpeg says arrives late, as on a busy computer
        def run(self):
            import time
            time.sleep(1.5)
            super().run()
    monkeypatch.setattr(worker.threading, "Thread", Slow)
    with pytest.raises(RuntimeError, match="No such file"):
        w.encode_with({"job_id": 1}, "gone.mp4", str(tmp_path / "o.mp4"), ["-v", "error", "-i", "{in}", "{out}"])
    with pytest.raises(RuntimeError, match="said nothing, exit code 0x"):
        w.encode_with({"job_id": 1}, "gone.mp4", str(tmp_path / "o.mp4"), ["-v", "quiet", "-i", "{in}", "{out}"])
