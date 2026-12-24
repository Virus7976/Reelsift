"""The worker's settings kept the same as the hub's, and making way for the person at the PC."""
from reelsift import config, hubsettings as hs


def test_values_are_checked():
    assert hs.clean({"paused": True, "back_off_cpu": 500, "back_off_gpu": 1, "analyse": "yes", "x": 1}) == \
        {"paused": True, "back_off_cpu": 95, "back_off_gpu": 5}
    assert hs.clean(None) == {}


def test_changes_here_and_answers_from_the_hub(tmp_path):
    config.set_for_tests({"library": {"workdir": str(tmp_path)}, "compress": {"pause_for_games": False}})
    k = {}
    assert hs.now(k)["pause_for_games"] is False and hs.now(k)["back_off"] is True    # reelsift.toml, then defaults
    assert "changes" not in hs.heartbeat_part(k)
    assert not hs.apply(k, {"ok": True}, None)                       # an older hub: nothing happens
    # the hub's first answer
    assert hs.apply(k, {"settings": {"pause_for_games": True, "paused": True}, "settings_rev": 1}, None)
    assert k["paused"] is True and hs.now(k)["pause_for_games"] is True and k["settings_rev"] == 1
    assert not hs.apply(k, {"settings": {"paused": False}, "settings_rev": 1}, None)   # same revision: kept
    # resumed here; another change made while that heartbeat is on its way stays to be sent
    hs.change(k, "paused", False)
    part = hs.heartbeat_part(k)
    assert part["changes"] == {"paused": False}
    hs.change(k, "back_off", False)
    assert hs.apply(k, {"settings": {"paused": False, "back_off": True}, "settings_rev": 2}, part["changes"])
    assert k["changes"] == {"back_off": False} and hs.now(k)["back_off"] is False and k["settings_rev"] == 2


def test_back_off_rule():
    b = hs.BackOff()
    step = lambda t, idle, cpu, gpu=None, on=True: b.step(t, idle, cpu, gpu, 50, 30, on)
    assert not step(0, 5, 90)                 # busy, someone here: not yet
    assert not step(20, 5, 90)
    assert step(31, 5, 90)                    # 30 s: make way
    assert step(100, 5, 10)                   # quiet, but not for 2 minutes yet
    assert step(150, 5, 40)                   # busy again: the quiet time starts over
    assert step(160, 5, 10) and step(279, 5, 10)
    assert not step(281, 5, 10)               # quiet for 2 minutes: go on
    b = hs.BackOff()
    assert not step(0, 5, 10, gpu=90) and step(30, 5, 10, gpu=90)     # the graphics card counts too
    assert not step(40, 300, 90, gpu=90)      # nobody's touched it for 5 minutes: go on even if busy
    assert not step(50, 300, 90) and not step(200, 300, 90)    # a busy PC nobody is using: never held
    b = hs.BackOff()
    assert not step(0, None, 99) and not step(100, None, 99)   # can't tell if anyone's there: never held
    assert not step(0, 5, 99, on=False) and not step(100, 5, 99, on=False)   # switched off
