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


def _try_lock(work, hold=0.0):
    return subprocess.Popen([sys.executable, "-c",
                             "import sys, time; from reelsift import config; from reelsift.compress import SingleInstance;"
                             f"config.set_for_tests({{'library': {{'workdir': {str(work / 'work')!r}}}}});"
                             f"ok = SingleInstance('worker').acquire(); time.sleep({hold} if ok else 0);"
                             "sys.exit(0 if ok else 3)"])


def test_many_started_at_once_only_one_runs(work):
    procs = [_try_lock(work, hold=3) for _ in range(8)]                 # autostart, the service, a hand-typed one...
    codes = [p.wait(60) for p in procs]
    assert codes.count(0) == 1 and codes.count(3) == 7


def test_the_lock_holds_without_psutil(work, monkeypatch):
    import builtins
    real = builtins.__import__
    monkeypatch.setattr(builtins, "__import__",
                        lambda n, *a, **k: (_ for _ in ()).throw(ImportError(n)) if n == "psutil" else real(n, *a, **k))
    first = SingleInstance("worker")
    assert first.acquire()
    p = _try_lock(work)
    assert p.wait(60) == 3
    first.release()


def test_a_crash_leaves_no_lock_behind(work):
    p = subprocess.Popen([sys.executable, "-c",
                          "import os, time; from reelsift import config; from reelsift.compress import SingleInstance;"
                          f"config.set_for_tests({{'library': {{'workdir': {str(work / 'work')!r}}}}});"
                          "assert SingleInstance('worker').acquire(); print('held', flush=True); time.sleep(60)"],
                         stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    assert _try_lock(work).wait(60) == 3
    p.kill(); p.wait(30)                                                 # killed, lock file still there
    assert SingleInstance("worker").acquire()                            # the operating system let go of the lock
    SingleInstance("worker").release()


def test_a_restart_hands_over(work):
    first = SingleInstance("worker")
    assert first.acquire()
    assert first.acquire()                                               # asking again in the same process is fine
    p = subprocess.Popen([sys.executable, "-c",
                          "import sys; from reelsift import config; from reelsift.compress import SingleInstance;"
                          f"config.set_for_tests({{'library': {{'workdir': {str(work / 'work')!r}}}}});"
                          "sys.exit(0 if SingleInstance('worker').acquire(wait=20) else 3)"])
    import time
    time.sleep(1)
    first.release()                                                      # the old one lets go; the new one takes over
    assert p.wait(60) == 0


def test_status_still_reads_the_process_id(work):
    from reelsift import worker
    lock = SingleInstance("worker")
    assert lock.acquire()
    assert open(util.wpath("worker.lock")).read().strip() == str(os.getpid())
    lock.release()
