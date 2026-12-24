"""The watchdog: start the worker again after a crash (waiting longer each time), give up and tell the hub after
too many, leave clean stops alone; crash reports kept on disk until the hub confirms them; the log on request."""
import json
import os
import sys

from reelsift import config, watchdog, worker
from reelsift.util import wpath

from test_worker_analyse import setup  # noqa: F401 - the fixture


def script(codes):
    """A stand-in worker: each run exits with the next code from `codes`."""
    return [sys.executable, "-c", f"""
import os, sys
p = {wpath('runs')!r}
n = int(open(p).read()) if os.path.exists(p) else 0
open(p, 'w').write(str(n + 1))
sys.stderr.write('boom %d\\n' % n)
sys.exit({list(codes)!r}[n])
"""]


def dog(codes, waited=None):
    waited = [] if waited is None else waited
    clock = [1000.0]

    def sleep(s):
        clock[0] += s
        waited.append(s)
    return watchdog.Watchdog(cmd=script(codes), clock=lambda: clock[0], sleep=sleep)


def reports():
    d = watchdog.outbox()
    return [json.load(open(os.path.join(d, f))) for f in sorted(os.listdir(d)) if f.endswith(".json")]


def test_crash_then_carries_on(setup):  # noqa: F811
    setup(files=())
    waited = []
    assert dog([1, 0], waited).run() == 0
    assert int(open(wpath("runs")).read()) == 2
    assert sum(waited) == watchdog.WAITS[0]
    assert "boom 0" in open(wpath("worker-errors.log")).read()


def test_crash_reports_reach_the_hub(setup):  # noqa: F811
    hub = setup(files=())
    dog([1, 0]).run()
    assert [r["kind"] for r in hub.reports] == ["crash"]
    assert "exit code 1" in hub.reports[0]["summary"] and "boom 0" in hub.reports[0]["text"]
    assert reports() == []                                  # removed once the hub confirmed it


def test_kept_until_the_hub_takes_them(setup):  # noqa: F811
    hub = setup(files=())
    hub.takes_reports = False                               # an older hub, or one that's down
    dog([3, 0]).run()
    assert len(reports()) == 1 and "exit code 3" in reports()[0]["summary"]
    hub.takes_reports = True
    assert watchdog.send_outbox() == 1 and reports() == [] and len(hub.reports) == 1


def test_gives_up_and_says_why(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    waited = []
    monkeypatch.setattr(watchdog.Watchdog, "park", lambda self, hub=None: 0)
    assert dog([1] * 9, waited).run() == 0
    assert int(open(wpath("runs")).read()) == watchdog.GIVE_UP_AFTER
    assert [r["kind"] for r in hub.reports] == ["crash"] * 5 + ["gave_up"]
    assert sum(waited) == sum(watchdog.WAITS[:4])            # 10 s, 1 min, 5 min, 15 min between the five


def test_clean_ends(setup):  # noqa: F811
    hub = setup(files=())
    assert dog([watchdog.RESTART]).run() == watchdog.RESTART
    os.remove(wpath("runs"))
    assert dog([watchdog.FATAL]).run() == 0                 # not started again
    assert int(open(wpath("runs")).read()) == 1
    open(wpath("STOP"), "w").close()
    os.remove(wpath("runs"))
    assert dog([1]).run() == 0 and not os.path.exists(wpath("runs"))
    assert hub.reports == []


def test_no_second_report_when_the_worker_wrote_its_own(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    d = dog([1, 0])
    real = d.start

    def start():
        p = real()
        open(wpath(f"reported-{p.pid}"), "w").close()      # as the crashing worker's hook does
        return p
    d.start = start
    d.run()
    assert hub.reports == []


def test_the_crash_hook_writes_a_report(setup, monkeypatch):  # noqa: F811
    setup(files=())
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    watchdog.child_setup()
    try:
        raise RuntimeError("the GPU went away")
    except RuntimeError:
        sys.excepthook(*sys.exc_info())
    r = reports()
    assert r[0]["kind"] == "crash" and r[0]["summary"] == "RuntimeError: the GPU went away"
    assert "Traceback" in r[0]["text"] and os.path.exists(wpath(f"reported-{os.getpid()}"))


def test_secrets_never_leave(setup):  # noqa: F811
    hub = setup(files=())
    worker.say(f"calling with Authorization: Bearer {hub.token} and token {hub.token}")
    watchdog.write_report("log", "log", watchdog.logs_text())
    assert hub.token not in json.dumps(reports())


def test_the_hub_can_ask_for_the_log(setup):  # noqa: F811
    hub = setup(files=())
    worker.say("something worth seeing")
    hub.command = {"id": 41, "do": "send_log"}
    w = worker.Worker()
    w.heartbeat()
    assert [r["kind"] for r in hub.reports] == ["log"]
    assert "something worth seeing" in hub.reports[0]["text"]
    assert w.command is None                                # nothing to do between jobs
    w.heartbeat()
    assert len(hub.reports) == 1                            # done once
    assert hub.heartbeats[-1]["done_command"] == 41


def test_restart_under_the_watchdog_hands_over(setup, monkeypatch):  # noqa: F811
    setup(files=())
    monkeypatch.setenv(watchdog.ENV, "1")
    left = []
    monkeypatch.setattr(watchdog, "child_exit", lambda code: left.append(code))
    monkeypatch.setattr(os, "execv", lambda *a: left.append("execv"))
    from reelsift import selfupdate
    selfupdate.restart()
    assert left[0] == watchdog.RESTART


def test_fatal_stops_for_good(setup, monkeypatch):  # noqa: F811
    hub = setup(files=())
    left = []
    monkeypatch.setattr(watchdog, "child_setup", lambda: None)
    monkeypatch.setattr(watchdog, "child_exit", lambda code: left.append(code))
    def gone(once=False):
        raise SystemExit("The hub doesn't know this computer any more: enrol it again.")
    monkeypatch.setattr(worker, "main", gone)
    watchdog.run_child()
    assert left == [watchdog.FATAL] and hub.reports[0]["kind"] == "fatal"


def test_stopped_but_the_hub_can_try_again(setup):  # noqa: F811
    hub = setup(files=())
    hub.command = {"id": 50, "do": "restart"}
    assert dog([1] * 5 + [0]).run() == 0                       # five crashes, parked, Restart, then a clean run
    assert int(open(wpath("runs")).read()) == 6
    beat = [h for h in hub.heartbeats if h["state"] == "paused"][0]
    assert "5 crashes" in beat["state_reason"]


def test_stopped_but_the_hub_can_change_the_version(setup, monkeypatch):  # noqa: F811
    from reelsift import selfupdate
    hub = setup(files=())
    hub.want = "1.3.1"                                          # go back to the one that worked
    hub.command = {"id": 51, "do": "update"}
    got = []
    monkeypatch.setattr(selfupdate, "apply", lambda v: got.append(v) or True)
    assert dog([1] * 9).run() == watchdog.RESTART              # main() then starts everything on 1.3.1
    assert got == ["1.3.1"]


def test_stopped_but_the_hub_can_get_the_log(setup):  # noqa: F811
    hub = setup(files=())
    hub.command = {"id": 52, "do": "send_log"}
    d = dog([1] * 9)

    def sleep(s):                                               # after the log went, stop from this computer
        open(wpath("STOP"), "w").close()
    d.sleep = sleep
    d.waits = (0,)
    assert d.run() == 0
    assert "log" in [r["kind"] for r in hub.reports]


# ---- no console (Windows, started in the background at sign-in)
def test_logging_survives_a_broken_console(setup, monkeypatch):  # noqa: F811
    setup(files=())

    class Broken:
        def write(self, s):
            raise OSError(22, "Invalid argument")

        def flush(self):
            raise OSError(22, "Invalid argument")
    monkeypatch.setattr(sys, "stdout", Broken())
    worker.say("still written down")
    assert "still written down" in open(wpath("worker.log")).read()


def test_no_console_is_passed_on_as_nowhere(setup, monkeypatch):  # noqa: F811
    setup(files=())
    seen = {}
    real = watchdog.subprocess.Popen

    def popen(cmd, **kw):
        seen.update(kw)
        return real(cmd, **kw)
    monkeypatch.setattr(watchdog.subprocess, "Popen", popen)
    monkeypatch.setattr(sys, "stdout", None)
    assert dog([0]).run() == 0
    assert seen["stdout"] == watchdog.subprocess.DEVNULL


def test_an_update_handed_over_is_installed_with_the_others_stopped(setup, monkeypatch):  # noqa: F811
    from reelsift import selfupdate
    setup(files=())
    selfupdate.hand_over("1.9.0")
    steps = []
    monkeypatch.setattr(selfupdate, "stop_others", lambda: steps.append("stop") or [{"cmd": ["reelsift", "compress"]}])
    monkeypatch.setattr(selfupdate, "apply", lambda v: steps.append(("apply", v)) or True)
    monkeypatch.setattr(selfupdate, "start_again", lambda saved: steps.append(("start", len(saved))))
    assert dog([watchdog.UPDATE]).run() == watchdog.RESTART    # main() then starts everything on 1.9.0
    assert steps == ["stop", ("apply", "1.9.0"), ("start", 1)]


def test_a_failed_handed_over_update_starts_everything_again(setup, monkeypatch):  # noqa: F811
    from reelsift import selfupdate
    hub = setup(files=())
    selfupdate.hand_over("1.9.0")
    steps = []
    monkeypatch.setattr(selfupdate, "stop_others", lambda: [{"cmd": ["reelsift", "compress"]}])
    monkeypatch.setattr(selfupdate, "apply", lambda v: steps.append(v) and False)
    monkeypatch.setattr(selfupdate, "start_again", lambda saved: steps.append("started again"))
    assert dog([watchdog.UPDATE, 0]).run() == 0                # the worker runs again on the old version
    assert steps == ["1.9.0", "started again"]
    assert int(open(wpath("runs")).read()) == 2
    assert not hub.reports                                     # not a crash
