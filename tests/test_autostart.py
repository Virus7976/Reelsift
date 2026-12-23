"""autostart on: starts it now as well as at log-in, and only one worker runs per computer."""
import os
import subprocess
import sys

import pytest

from reelsift import autostart, config, util
from reelsift.compress import SingleInstance


@pytest.fixture
def work(tmp_path):
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")}})
    os.makedirs(tmp_path / "work", exist_ok=True)
    return tmp_path


def test_windows_starts_the_worker_now_too(work, monkeypatch):
    started, ran = [], []
    monkeypatch.setattr(autostart, "WINDOWS", True)
    monkeypatch.setattr(autostart, "MAC", False)
    monkeypatch.setenv("APPDATA", str(work / "appdata"))
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw)))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: ran.append(a))
    autostart.enable("worker")
    script = work / "appdata" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "reelsift-worker.cmd"
    assert script.exists() and "worker" in script.read_text()          # still starts at each sign-in
    assert len(started) == 1                                           # and now, in the background
    cmd, kw = started[0]
    assert cmd[-1] == "worker" and cmd[1:3] == ["-m", "reelsift"]
    assert kw["creationflags"] & 0x00000008                            # detached from this window
    assert not ran


def test_one_worker_per_computer(work):
    first = SingleInstance("worker")
    assert first.acquire()
    other = subprocess.run([sys.executable, "-c",
                            "import sys; from reelsift import config; from reelsift.compress import SingleInstance;"
                            f"config.set_for_tests({{'library': {{'workdir': {str(work / 'work')!r}}}}});"
                            "sys.exit(0 if SingleInstance('worker').acquire() else 3)"], capture_output=True, text=True)
    assert other.returncode == 3, other.stderr                          # a second process is turned away
    assert SingleInstance("compress").acquire()                        # compression has its own lock
    first.release()
    assert not os.path.exists(util.wpath("worker.lock"))
    again = subprocess.run(other.args, capture_output=True, text=True)
    assert again.returncode == 0, again.stderr                          # free again once the first one stops


def test_release_leaves_another_process_lock_alone(work):
    path = util.wpath("worker.lock")
    with open(path, "w") as f:
        f.write(str(os.getpid() + 999999))
    SingleInstance("worker").release()
    assert os.path.exists(path)
