"""A worker never gets stuck on one job (#47): it checks in during a batch and stops when the hub takes it back,
gives up on a file that takes too long, reads big videos from the hub instead of downloading them, and the watchdog
starts a worker again when its progress mark stops moving. Also #48: updates write the `reelsift` launcher for
python.exe, and one written for pythonw.exe is repaired."""
import os
import subprocess
import sys
import time

from reelsift import selfupdate, watchdog, worker
from reelsift.util import wpath

from test_worker_analyse import FILES, StandIn, setup  # noqa: F401 - the fixture


# ---- the progress mark
def test_real_work_moves_the_progress_mark(setup):  # noqa: F811
    setup()
    worker._mark["at"] = 0.0
    worker.alive()
    first = os.path.getmtime(wpath(watchdog.PROGRESS))
    worker.alive()                                           # at most every MARK_EVERY seconds
    assert os.path.getmtime(wpath(watchdog.PROGRESS)) == first
    worker.alive(force=True)
    assert open(wpath(watchdog.PROGRESS)).read().strip()


def test_a_batch_moves_the_mark(setup):  # noqa: F811
    setup()
    worker._mark["at"] = 0.0
    worker.main(once=True)
    assert os.path.exists(wpath(watchdog.PROGRESS))


# ---- the hub takes a batch back while a file is coming in
def test_the_heartbeat_names_the_batch_and_hears_it_was_taken_back(setup, monkeypatch):  # noqa: F811
    hub = setup()
    w = worker.Worker()
    w.batch = 7
    hub.batch_gone = 7
    w.heartbeat()
    assert hub.heartbeats[-1]["batch"] == 7
    assert w.batch_gone == 7


def test_a_download_stops_when_the_batch_is_gone(setup, monkeypatch):  # noqa: F811
    hub = setup()
    w = worker.Worker()
    w.batch, w.batch_gone = 7, 7
    try:
        w.fetch("/api/v1/worker/analyse/7/files/11", wpath("x.jpg"), jid=7)
        raise AssertionError("should have stopped")
    except worker.Cancelled:
        pass


def test_a_file_that_takes_too_long_is_given_up_and_the_rest_goes_on(setup, monkeypatch):  # noqa: F811
    hub = setup()
    real = worker.Worker.fetch

    def slow(self, path, dst, jid=None, deadline=None):
        if path.endswith("/11"):
            return real(self, path, dst, jid, time.time() - 1)   # its time is already up
        return real(self, path, dst, jid, deadline)
    monkeypatch.setattr(worker.Worker, "fetch", slow)
    worker.main(once=True)
    assert "given up" in hub.results[0]["error"] and hub.results[0]["file_id"] == 11
    assert hub.results[1]["file_id"] == 12 and "error" not in hub.results[1]
    assert hub.done


# ---- big videos are read from the hub, not downloaded
class Recorder(StandIn):
    def look(self, path, kind, thumb_px, options=None):
        Recorder.calls.append((path, kind, options))
        return {"faces": [], "clip": [{"t": 0, "emb": "AAAA"}], "thumb": ""}


def test_a_big_video_is_read_from_the_hub(setup, monkeypatch):  # noqa: F811
    hub = setup(files=(11,))
    Recorder.calls = []
    monkeypatch.setattr(worker, "Analyser", Recorder)
    monkeypatch.setattr(worker, "STREAM_OVER", 10)          # FILES[11] is 900 bytes: "big" here
    orig = worker.Worker.do_batch

    def as_video(self, job):
        for f in job["files"]:
            f["kind"] = "video"
        return orig(self, job)
    monkeypatch.setattr(worker.Worker, "do_batch", as_video)
    worker.main(once=True)
    path, kind, options = Recorder.calls[0]
    assert path == hub.url + "/api/v1/worker/analyse/7/files/11" and kind == "video"
    assert "Authorization: Bearer secret-token" in options["headers"] and options["rw_timeout"]
    assert not any(c.endswith("/files/11") for c in hub.calls)   # nothing downloaded by the worker itself
    assert "sha256" not in hub.results[0] and hub.done


# ---- the watchdog starts a stuck worker again
def test_the_watchdog_restarts_a_stuck_worker(setup, monkeypatch):  # noqa: F811
    hub = setup()
    monkeypatch.setattr(watchdog, "STALL_SEC", 1)
    monkeypatch.setattr(watchdog, "WATCH_POLL", 0.2)
    runs = wpath("runs")
    stuck_then_done = [sys.executable, "-c", f"""
import os, sys, time
p = {runs!r}
n = int(open(p).read()) if os.path.exists(p) else 0
open(p, 'w').write(str(n + 1))
if n == 0:
    time.sleep(120)          # stuck: never touches the progress mark
sys.exit(0)
"""]
    d = watchdog.Watchdog(cmd=stuck_then_done, waits=(0,))
    t0 = time.time()
    assert d.run() == 0
    assert time.time() - t0 < 60                              # it didn't wait for the stuck one to finish
    assert open(runs).read() == "2"                           # started again, and the second run ended cleanly
    kinds = [r["kind"] for r in hub.reports]                 # sent to the hub (and only one report, not a crash too)
    assert kinds == ["stalled"]
    assert "no progress" in hub.reports[0]["summary"]


def test_a_worker_making_progress_is_left_alone(setup, monkeypatch):  # noqa: F811
    hub = setup()
    monkeypatch.setattr(watchdog, "STALL_SEC", 1)
    monkeypatch.setattr(watchdog, "WATCH_POLL", 0.2)
    mark = wpath(watchdog.PROGRESS)
    busy = [sys.executable, "-c", f"""
import time
for _ in range(15):
    open({mark!r}, 'w').write('x'); time.sleep(0.2)
"""]
    d = watchdog.Watchdog(cmd=busy, waits=(0,))
    assert d.run() == 0
    assert hub.reports == [] and not [f for f in os.listdir(watchdog.outbox()) if f.endswith(".json")]


# ---- #48: the launcher
def test_pip_runs_under_the_console_python(tmp_path, monkeypatch):
    (tmp_path / "python.exe").write_text("")
    (tmp_path / "pythonw.exe").write_text("")
    monkeypatch.setattr(selfupdate, "WINDOWS", True)
    monkeypatch.setattr(selfupdate.sys, "executable", str(tmp_path / "pythonw.exe"))
    assert selfupdate.console_python() == str(tmp_path / "python.exe")
    seen = []
    monkeypatch.setattr(selfupdate.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or
                        subprocess.CompletedProcess(cmd, 0, "", ""))
    selfupdate._pip("1.3.6")
    assert seen[0][0] == str(tmp_path / "python.exe")


def test_a_launcher_for_pythonw_is_repaired(tmp_path, monkeypatch):
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (scripts / "reelsift.exe").write_bytes(b"MZ launcher...#!C:\\venv\\Scripts\\pythonw.exe\nPK zip")
    monkeypatch.setattr(selfupdate, "WINDOWS", True)
    monkeypatch.setattr(selfupdate, "_scripts_dir", lambda: str(scripts))
    monkeypatch.setattr(selfupdate, "install_kind", lambda: "pip")
    assert selfupdate.launcher_needs_repair()
    calls = []

    def pip(v, *extra):
        calls.append((v, extra))
        (scripts / "reelsift.exe").write_bytes(b"MZ launcher...#!C:\\venv\\Scripts\\python.exe\nPK zip")
        return subprocess.CompletedProcess([], 0, "", "")
    monkeypatch.setattr(selfupdate, "_pip", pip)
    assert selfupdate.repair_launcher()
    assert calls == [(selfupdate.__version__, ("--force-reinstall", "--no-deps"))]
    assert not selfupdate.launcher_needs_repair()
    assert not selfupdate.repair_launcher()                    # nothing to do the next time
    assert len(calls) == 1
