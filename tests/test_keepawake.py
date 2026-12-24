import os
import shutil
import subprocess
import sys
import time

import pytest

from reelsift import keepawake as ka


class FakeHolder:
    def __init__(self, ok=True):
        self.ok, self.held, self.why, self.holds, self.releases = ok, False, "", 0, 0

    def hold(self):
        self.holds += 1
        if not self.ok:
            self.why = "the system refused"
            return False
        self.held = True
        return True

    def release(self):
        if self.held:
            self.releases += 1
        self.held = False


def make(battery=False, allowed=True, hub=None, ok=True):
    t = [1000.0]
    k = ka.KeepAwake(allowed_here=allowed, holder=FakeHolder(ok), battery=lambda: battery, clock=lambda: t[0])
    if hub is not None:
        k.set_hub(hub)
    return k, t


def test_an_older_hub_keeps_awake_only_during_a_job():
    k, t = make()
    assert k.check() == ka.IDLE
    k.work_started()
    assert k.status == ka.KEPT and k.holder.held
    k.work_ended()
    assert k.status == ka.IDLE and not k.holder.held          # let go at once, as before


def test_the_hub_turning_it_off_lets_the_computer_sleep_even_mid_job():
    k, t = make(hub={"on": False})
    k.work_started()
    assert k.status == ka.OFF and not k.holder.held


def test_while_working_then_the_time_the_hub_says():
    k, t = make(hub={"on": True, "after_min": 30})
    k.work_started()
    t[0] += 3600                                               # a long encode
    assert k.check() == ka.KEPT
    k.work_ended()
    t[0] += 29 * 60
    assert k.check() == ka.KEPT and k.holder.releases == 0     # still waiting for the next batch: one hold throughout
    k.work_started(); k.work_ended()                           # the next batch came: the half hour starts again
    t[0] += 29 * 60
    assert k.check() == ka.KEPT
    t[0] += 2 * 60
    assert k.check() == ka.IDLE and not k.holder.held          # nothing more came: sleep allowed


def test_never_on_battery_and_never_when_the_owner_said_no():
    k, t = make(battery=True, hub={"on": True, "after_min": 30})
    k.work_started()
    assert k.status == ka.BATTERY and not k.holder.held
    k, t = make(allowed=False, hub={"on": True, "after_min": 30})
    k.work_started()
    assert k.status == ka.OFF and not k.holder.held


def test_a_refusal_is_reported_and_bad_hub_values_are_ignored():
    k, t = make(ok=False, hub={"on": True, "after_min": 0})
    k.work_started()
    assert k.status.startswith(ka.CANT) and "refused" in k.status
    k, t = make()
    k.set_hub({"on": "yes"}); k.set_hub("on"); k.set_hub(None)
    assert k.hub is None
    k.set_hub({"on": True, "after_min": 10 ** 9})
    assert k.hub == {"on": True, "after_min": 24 * 60, "always": False}


def test_the_thread_holds_and_lets_go_by_itself():
    k, t = make(hub={"on": True, "after_min": 0})
    k.start()
    k.work_started()
    for _ in range(50):
        if k.holder.held:
            break
        time.sleep(0.02)
    assert k.holder.held
    k.stop()
    assert not k.holder.held and not k._thread.is_alive()


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("systemd-inhibit"), reason="Linux with systemd")
def test_the_linux_helper_ends_when_it_is_let_go():
    h = ka.Holder()
    if not h.hold():
        pytest.skip(f"this computer refuses sleep inhibitors here: {h.why}")
    pid = h.proc.pid
    listed = subprocess.run(["systemd-inhibit", "--list", "--no-pager"], capture_output=True, text=True).stdout
    assert "Reelsift worker" in listed
    h.release()
    with pytest.raises(OSError):
        os.kill(pid, 0)                      # gone
    assert not h.held


def test_always_on_keeps_awake_with_no_work_at_all():
    k, t = make(hub={"on": True, "after_min": 1440, "always": True})
    assert k.check() == ka.KEPT and k.holder.held             # before any job
    t[0] += 3 * 86400
    assert k.check() == ka.KEPT                                # days later, still nothing to do
    k.set_hub({"on": True, "after_min": 0})                    # changed back on the hub
    assert k.check() == ka.IDLE and not k.holder.held


def test_always_on_still_never_on_battery():
    k, t = make(battery=True, hub={"on": True, "after_min": 1440, "always": True})
    assert k.check() == ka.BATTERY and not k.holder.held
