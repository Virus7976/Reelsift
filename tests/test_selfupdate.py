"""`reelsift worker` keeping itself up to date: which version, when, and putting the old one back on trouble.

pip, GitHub and the restart are stood in; nothing is installed for real.
"""
import json
import os
import subprocess
import time

import pytest

from reelsift import config, selfupdate, worker
from test_worker_analyse import setup  # noqa: F401 - the fake hub fixture


@pytest.fixture
def work(tmp_path, monkeypatch):
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")}})
    monkeypatch.setattr(selfupdate, "latest", lambda: "1.3.0")
    monkeypatch.setattr(selfupdate, "_backup", lambda: "")       # never touch the real install in tests
    monkeypatch.setattr(selfupdate, "_scripts_dir", lambda: str(tmp_path / "no-scripts"))   # nor its launchers
    return tmp_path


def test_which_version(work):
    t = selfupdate.target
    assert t(None, "1.2.0") == "" and t("off", "1.2.0") == "" and t("", "1.2.0") == ""
    assert t("latest", "1.2.0") == "1.3.0"
    assert t("latest", "1.3.0") == ""
    assert t("latest", "1.4.0") == ""                # "latest" never goes backwards
    assert t("1.1.0", "1.2.0") == "1.1.0"            # a pinned version is followed either way
    assert t("main", "1.2.0") == "" and t("1.2; rm", "1.2.0") == ""   # never a branch or anything odd


def test_keeps_the_extras(monkeypatch):
    have = {"onnxruntime-gpu", "faster-whisper", "onnxruntime"}

    def version(name):
        if name in have:
            return "1"
        raise selfupdate.metadata.PackageNotFoundError(name)
    monkeypatch.setattr(selfupdate.metadata, "version", version)
    assert selfupdate.extras() == "[ai-cuda,describe]"
    have.clear()
    assert selfupdate.extras() == ""


def test_a_developer_install_never_updates(monkeypatch):
    class Dist:
        def read_text(self, name):
            return json.dumps({"url": "file:///src", "dir_info": {"editable": True}})
    monkeypatch.setattr(selfupdate.metadata, "distribution", lambda n: Dist())
    assert selfupdate.install_kind() == "editable" and not selfupdate.can_update()
    assert "developer" in selfupdate.status()


def ok(*a, **k):
    return subprocess.CompletedProcess([], 0, "", "")


def test_update_that_works(work, monkeypatch):
    pips = []
    monkeypatch.setattr(selfupdate, "_pip", lambda v: pips.append(v) or ok())
    monkeypatch.setattr(selfupdate, "_runs", lambda v, worker=True: True)
    assert selfupdate.apply("1.3.0", current="1.2.0")
    assert pips == ["1.3.0"]


def test_update_that_breaks_puts_the_old_version_back(work, monkeypatch):
    pips = []
    monkeypatch.setattr(selfupdate, "_pip", lambda v: pips.append(v) or ok())
    monkeypatch.setattr(selfupdate, "_runs", lambda v, worker=True: v == "1.2.0")     # 1.3.0 doesn't start
    monkeypatch.setattr(selfupdate, "install_kind", lambda: "pip")
    assert not selfupdate.apply("1.3.0", current="1.2.0")
    assert pips == ["1.3.0", "1.2.0"]
    assert selfupdate.target("latest", "1.2.0") == ""                     # not tried again
    assert "1.3.0 failed" in selfupdate.status(current="1.2.0")


def test_pip_failing_is_reported(work, monkeypatch):
    monkeypatch.setattr(selfupdate, "_pip", lambda v: subprocess.CompletedProcess([], 1, "", "x\nERROR: HTTP error 404 Not Found")
                        if v == "1.3.0" else ok())
    monkeypatch.setattr(selfupdate, "_runs", lambda v, worker=True: True)
    monkeypatch.setattr(selfupdate, "install_kind", lambda: "pip")
    assert not selfupdate.apply("1.3.0", current="1.2.0")
    assert selfupdate.status(current="1.2.0") == "update to 1.3.0 failed: there's no release v1.3.0 on GitHub"


def test_the_copy_goes_back_without_the_internet(tmp_path, monkeypatch):
    """A pretend site-packages: the old files come back from the copy, with no download."""
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")}})
    site = tmp_path / "site"
    pkg, info = site / "reelsift", site / "reelsift-1.2.0.dist-info"
    pkg.mkdir(parents=True); info.mkdir()
    (pkg / "__init__.py").write_text("old")
    (info / "RECORD").write_text("old")
    monkeypatch.setattr(selfupdate, "_installed_dirs", lambda: [str(pkg), str(info)])
    monkeypatch.setattr(selfupdate, "install_kind", lambda: "pip")
    pips = []

    def pip(v):                                   # the "new" version replaces the files
        pips.append(v)
        (pkg / "__init__.py").write_text("new")
        return ok()
    monkeypatch.setattr(selfupdate, "_pip", pip)
    monkeypatch.setattr(selfupdate, "_runs", lambda v, worker=True: (pkg / "__init__.py").read_text() == "old")
    assert not selfupdate.apply("1.3.0", current="1.2.0")
    assert pips == ["1.3.0"]                      # nothing downloaded to go back
    assert (pkg / "__init__.py").read_text() == "old" and (info / "RECORD").read_text() == "old"


def test_never_copies_a_checkout(tmp_path, monkeypatch):
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")}})
    monkeypatch.setattr(selfupdate, "install_kind", lambda: "editable")
    monkeypatch.setattr(selfupdate, "_installed_dirs", lambda: [str(tmp_path / "src" / "reelsift"), str(tmp_path / "x")])
    assert selfupdate._backup() == ""


# ---- in the worker: only between jobs, the version the hub asks for, then a restart
def stand_in(monkeypatch, works=True):
    done = {"applied": [], "restarted": 0}
    monkeypatch.setattr(selfupdate, "can_update", lambda: True)
    monkeypatch.setattr(selfupdate, "latest", lambda: "99.0.0")

    def apply(v):
        done["applied"].append(v)
        if not works:
            open(worker.wpath("STOP"), "w").close()      # end the test's loop after the failed try
        return works
    monkeypatch.setattr(selfupdate, "apply", apply)
    monkeypatch.setattr(selfupdate, "restart", lambda: done.__setitem__("restarted", done["restarted"] + 1))
    return done


def test_worker_updates_when_idle(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    hub.batch_given = True                                # nothing to do
    hub.want = "latest"
    done = stand_in(monkeypatch)
    worker.main()
    assert done == {"applied": ["99.0.0"], "restarted": 1}


def test_worker_waits_for_its_batch_first(setup, monkeypatch):  # noqa: F811
    hub = setup()
    hub.want = "latest"
    seen = []
    done = stand_in(monkeypatch)
    real = selfupdate.apply
    monkeypatch.setattr(selfupdate, "apply", lambda v: seen.append(len(hub.results)) or real(v))
    worker.main()
    assert seen == [2] and done["restarted"] == 1         # both photos were finished before updating


def test_worker_off_switches(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    hub.batch_given = True
    done = stand_in(monkeypatch)
    hub.want = None                                       # a hub that doesn't ask: nothing happens
    worker.main(once=True)
    hub.want = "latest"
    config.set_for_tests({**config.cfg(), "worker": {**config.cfg()["worker"], "auto_update": False}})
    open(worker.wpath("STOP"), "w").close()
    worker.main()
    assert done["applied"] == []
    assert worker.caps([])["update"] == "automatic updates are off here"


def test_a_failed_update_is_told_to_the_hub(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    hub.batch_given = True
    hub.want = "latest"
    monkeypatch.setattr(selfupdate, "status", lambda: "update to 99.0.0 failed: the new version didn't start")
    done = stand_in(monkeypatch, works=False)
    worker.main()
    assert done == {"applied": ["99.0.0"], "restarted": 0}
    assert "failed" in hub.heartbeats[-1]["caps"]["update"]


def test_a_failed_lookup_waits_before_trying_again(monkeypatch):
    calls = []

    def boom(*a, **kw):
        calls.append(kw.get("context"))
        raise OSError("certificate verify failed")
    monkeypatch.setattr(selfupdate.urllib.request, "urlopen", boom)
    monkeypatch.setattr(selfupdate, "_latest", (0.0, ""))
    assert selfupdate.latest() == "" and selfupdate.latest() == ""
    assert len(calls) == 1                                    # not every loop: once, then after LATEST_RETRY
    assert calls[0] is not None                               # with the system's certificates
    monkeypatch.setattr(selfupdate, "_latest", (time.time() - selfupdate.LATEST_RETRY - 1, ""))
    selfupdate.latest()
    assert len(calls) == 2


@pytest.fixture
def windows_venv(work, monkeypatch):
    """A Windows venv whose reelsift.exe is running: pip may not overwrite it, but it may be renamed."""
    scripts = work / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "reelsift.exe").write_text("old launcher")
    (scripts / "python.exe").write_text("python")
    monkeypatch.setattr(selfupdate, "WINDOWS", True)
    monkeypatch.setattr(selfupdate, "_scripts_dir", lambda: str(scripts))
    monkeypatch.setattr(selfupdate, "install_kind", lambda: "pip")
    monkeypatch.setattr(selfupdate, "_put_back", lambda backup, v: True)
    return scripts


def test_windows_update_moves_the_running_launcher_aside(windows_venv, monkeypatch):
    def pip(v):
        assert not (windows_venv / "reelsift.exe").exists()          # out of pip's way
        (windows_venv / "reelsift.exe").write_text("new launcher")
        return ok()
    monkeypatch.setattr(selfupdate, "_pip", pip)
    monkeypatch.setattr(selfupdate, "_runs", lambda v, worker=True: True)
    assert selfupdate.apply("1.3.0", current="1.2.0")
    assert (windows_venv / "reelsift.exe").read_text() == "new launcher"
    assert (windows_venv / "python.exe").exists()                     # nothing else touched
    assert len(list(windows_venv.glob("reelsift.exe.old-*"))) == 1    # still in use until this process ends
    selfupdate.clean_old_exes()                                       # the next start tidies it
    assert not list(windows_venv.glob("*.old-*"))


def test_windows_failed_update_brings_the_launcher_back(windows_venv, monkeypatch):
    err = "ERROR: Could not install packages due to an OSError: [WinError 5] Access is denied: 'x'\nCheck the permissions."
    monkeypatch.setattr(selfupdate, "_pip", lambda v: subprocess.CompletedProcess([], 1, "", err))
    monkeypatch.setattr(selfupdate, "_runs", lambda v, worker=True: True)
    assert not selfupdate.apply("1.3.0", current="1.2.0")
    assert (windows_venv / "reelsift.exe").read_text() == "old launcher"
    assert not list(windows_venv.glob("*.old-*"))
    assert "Access is denied" in selfupdate.status(current="1.2.0")                  # the real reason, not "Check the permissions."


def test_old_failures_are_forgotten(work, monkeypatch):
    monkeypatch.setattr(selfupdate, "install_kind", lambda: "pip")
    selfupdate._save({"failed": {"1.2.1": "Check the permissions.", "1.4.0": "pip took too long"}})
    assert selfupdate.status(current="1.2.3") == "update to 1.4.0 failed: pip took too long"
    selfupdate._save({"failed": {"1.2.1": "Check the permissions."}})
    assert selfupdate.status(current="1.2.3") == ""                     # installed past it another way
    selfupdate.forget_old_failures(current="1.2.3")
    assert "failed" not in selfupdate._state()
    selfupdate._save({"failed": {"1.2.1": "x", "1.4.0": "y"}})
    selfupdate.forget_old_failures(current="1.2.3")
    assert selfupdate._state()["failed"] == {"1.4.0": "y"}             # still skipped until it's fixed


def test_restart_works_without_a_console(monkeypatch):
    """Started at sign-in on Windows there is no console: sys.stdout and sys.stderr are None (#36)."""
    started = []
    monkeypatch.setattr(selfupdate.sys, "stdout", None)
    monkeypatch.setattr(selfupdate.sys, "stderr", None)
    monkeypatch.setattr(selfupdate, "WINDOWS", True)
    monkeypatch.setattr(selfupdate.subprocess, "Popen", lambda argv, **kw: started.append(argv))

    class Exited(Exception):
        pass

    def fake_exit(code):
        raise Exited(code)
    monkeypatch.setattr(selfupdate.os, "_exit", fake_exit)
    import reelsift.compress as compress
    monkeypatch.setattr(compress.SingleInstance, "release", lambda self: None)
    with pytest.raises(Exited):
        selfupdate.restart()
    assert started and started[0][1:3] == ["-m", "reelsift"]


# ---- commands from the hub (Restart, Update now) and from this computer (reelsift worker restart)
def test_the_hub_can_restart_a_worker(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    hub.batch_given = True
    hub.command = {"id": 7, "do": "restart"}
    done = stand_in(monkeypatch)
    monkeypatch.setattr(selfupdate, "latest", lambda: selfupdate.__version__)    # nothing newer
    worker.main()
    assert done["restarted"] == 1 and done["applied"] == []
    assert selfupdate.done_command() == 7                  # remembered before restarting
    # the restarted worker tells the hub it's done, and doesn't restart again
    done["restarted"] = 0
    open(worker.wpath("STOP"), "w").close()
    worker.main()
    assert hub.heartbeats[-1]["done_command"] == 7 and done["restarted"] == 0


def test_update_now_looks_again_at_once(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    hub.batch_given = True
    hub.want = "latest"
    looked = []
    done = stand_in(monkeypatch)
    monkeypatch.setattr(selfupdate, "forget_latest", lambda: looked.append(1))
    hub.command = {"id": 8, "do": "update"}
    worker.main()
    assert looked == [1] and done == {"applied": ["99.0.0"], "restarted": 1}


def test_a_failed_restart_carries_on(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    hub.batch_given = True
    hub.command = {"id": 9, "do": "restart"}
    stand_in(monkeypatch)
    monkeypatch.setattr(selfupdate, "latest", lambda: selfupdate.__version__)
    calls = []

    def broken():
        calls.append(1)
        open(worker.wpath("STOP"), "w").close()           # end the loop after the failed restart
        raise OSError("no way to start a process")
    monkeypatch.setattr(selfupdate, "restart", broken)
    worker.main()
    assert calls == [1]
    assert not os.path.exists(worker.wpath("STOP"))        # the STOP file is used up, so the next start runs


def test_restart_from_this_computer(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    hub.batch_given = True
    done = stand_in(monkeypatch)
    monkeypatch.setattr(selfupdate, "latest", lambda: selfupdate.__version__)
    open(worker.wpath("RESTART"), "w").close()
    worker.main()
    assert done["restarted"] == 1 and not os.path.exists(worker.wpath("RESTART"))


def test_console_start_stop_restart(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(worker, "wpath", lambda name: str(tmp_path / name))
    started = []
    monkeypatch.setattr(worker, "start_background", lambda: started.append(1))
    monkeypatch.setattr(worker, "running_pid", lambda lock="worker": None)
    worker.console("restart")                               # not running: just start it
    worker.console("start")
    assert started == [1, 1]
    worker.console("stop")
    assert "isn't running" in capsys.readouterr().out
    monkeypatch.setattr(worker, "running_pid", lambda lock="worker": 4242)
    worker.console("start")
    worker.console("restart")
    worker.console("stop")
    assert started == [1, 1] and (tmp_path / "RESTART").exists() and (tmp_path / "STOP").exists()


# ---- updating with nothing of Reelsift running (#62)
def test_under_the_watchdog_the_worker_hands_the_update_over(setup, monkeypatch):  # noqa: F811
    from reelsift import watchdog
    hub = setup(files=())
    hub.batch_given = True
    hub.want = "latest"
    done = stand_in(monkeypatch)
    monkeypatch.setenv(watchdog.ENV, "1")
    left = []

    def leave(code):
        left.append(code)
        open(worker.wpath("STOP"), "w").close()           # end the test's loop
    monkeypatch.setattr(watchdog, "child_exit", leave)
    worker.main()
    assert left == [watchdog.UPDATE] and done["applied"] == []   # pip never runs inside the worker
    assert selfupdate.handed_over() == "99.0.0"
    assert selfupdate.handed_over() == ""                 # once


def test_an_old_hand_over_is_ignored(work):
    selfupdate.hand_over("1.4.0")
    st = selfupdate._state()
    st["hand_over"]["at"] -= 7200
    selfupdate._save(st)
    assert selfupdate.handed_over() == ""


def test_what_counts_as_reelsift():
    yes = (["python.exe", "-m", "reelsift", "compress"], [r"C:\R\Scripts\reelsift.exe", "review"],
           ["/v/bin/python3", "/v/bin/reelsift", "worker"], ["pythonw.exe", "-m", "reelsift.cli", "x"])
    no = (["python.exe", "-m", "pip", "install", "reelsift"], ["python", "tests/test_reelsift_things.py"],
          ["notepad.exe", "reelsift.toml"])
    assert all(selfupdate._is_reelsift(c) for c in yes)
    assert not any(selfupdate._is_reelsift(c) for c in no)


def test_others_are_stopped_and_started_again_as_they_were(work, tmp_path):
    import sys
    import psutil
    mark = f"rs-test-{os.getpid()}-{time.time_ns()}"        # never touches a real Reelsift on this computer
    script = tmp_path / "reelsift"
    script.write_text("import time\ntime.sleep(120)\n")
    not_ours = tmp_path / "not-ours"
    not_ours.write_text("import time\ntime.sleep(120)\n")
    sleeper = [sys.executable, str(script), "compress", mark]
    status = [sys.executable, str(script), "worker", "status", mark]
    other = [sys.executable, str(not_ours), "reelsift", mark]
    ps = [subprocess.Popen(c, cwd=str(tmp_path)) for c in (sleeper, status, other)]
    try:
        time.sleep(0.5)
        saved = selfupdate.stop_others_here(mark=mark)
        for p in ps[:2]:
            assert p.wait(timeout=30) is not None          # both Reelsift programs were stopped
        assert ps[2].poll() is None                       # a program that isn't Reelsift is left alone
        assert [s["cmd"] for s in saved] == [sleeper]     # `worker status` isn't started again
        assert os.path.samefile(saved[0]["cwd"], str(tmp_path))
        selfupdate.start_again(saved)
        time.sleep(0.5)
        again = [p for p in psutil.process_iter(["cmdline"]) if (p.info["cmdline"] or [])[-2:] == ["compress", mark]]
        assert len(again) == 1
        again[0].kill()
    finally:
        for p in ps:
            if p.poll() is None:
                p.kill()


def test_off_windows_nothing_is_stopped(work):
    assert selfupdate.stop_others() == [] or selfupdate.WINDOWS
