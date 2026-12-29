import os
import shutil
import subprocess
import threading

import pytest

os.environ["REELSIFT_NO_TRAY"] = "1"        # tests never put an icon on a real desktop (nor do workers they start)

from reelsift import config  # noqa: E402
from reelsift.util import find_tool  # noqa: E402


@pytest.fixture(autouse=True)
def nothing_left_over(monkeypatch):
    """A worker started by a test checks in with its hub on a thread of its own. Without this it went on during the tests
    after it (a check-in to a hub that is gone takes a while to give up), and wrote its state and load over theirs."""
    from reelsift import worker
    made, threads, init, beats = [], [], worker.Worker.__init__, worker.Worker.heartbeats

    def new(self, *a, **k):
        made.append(self)
        init(self, *a, **k)

    def heartbeats(self):
        threads.append(threading.current_thread())
        beats(self)
    monkeypatch.setattr(worker.Worker, "__init__", new)
    monkeypatch.setattr(worker.Worker, "heartbeats", heartbeats)
    monkeypatch.setattr(worker, "_last_load", (0.0, {}))
    yield
    for w in made:
        w.stopping = True
        if hasattr(w, "now"):
            w.now.save = lambda: None           # one that is still waiting for an answer writes nothing any more
    for t in threads:
        t.join(3)


@pytest.fixture
def lib(tmp_path):
    """A small library: sources with a duplicate, junk and a file already in the archive."""
    src = tmp_path / "src"; arc = tmp_path / "archive"; work = tmp_path / "work"
    (src / "Trip").mkdir(parents=True); (src / "Copies").mkdir(); (src / "cache").mkdir(); arc.mkdir()
    big = os.urandom(200_000)
    (src / "Trip" / "clip.mp4").write_bytes(big)
    (src / "Copies" / "clip copy.mp4").write_bytes(big)             # exact duplicate
    (src / "Trip" / "notes.txt").write_bytes(os.urandom(70_000))
    (src / "cache" / "thing.bin").write_bytes(os.urandom(70_000))   # junk: app cache
    (src / "Trip" / "setup.exe").write_bytes(os.urandom(70_000))    # junk: installer
    safe = os.urandom(150_000)
    (src / "Trip" / "already.jpg").write_bytes(safe); (arc / "already.jpg").write_bytes(safe)
    config.set_for_tests({"library": {"sources": [str(src)], "archive": [str(arc)], "workdir": str(work)},
                          "compress": {"output": str(tmp_path / "out"), "video_codec": "libx264", "preset": "ultrafast",
                                       "pause_for_games": False, "keep_awake": False}})
    return tmp_path


def make_video(path, seconds=3):
    ff = find_tool("ffmpeg")
    subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=640x360:rate=25:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", "-shortest", str(path)], check=True)


needs_ffmpeg = pytest.mark.skipif(not (find_tool("ffmpeg") and find_tool("ffprobe")), reason="ffmpeg not installed")
