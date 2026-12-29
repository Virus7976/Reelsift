import threading
import time

import pytest

from reelsift import keepawake, power, selfupdate, worker


class Sock:
    def __init__(self):
        self.sent = []

    def setsockopt(self, *a):
        pass

    def sendto(self, data, to):
        self.sent.append((data, to))


def test_the_wake_up_packet_goes_to_the_home_network_only():
    s = Sock()
    assert power.wake([{"mac": "AA:bb:cc:dd:ee:0f", "broadcast": "192.168.1.255"}], s) == 1
    assert {a for _, (a, _) in s.sent} == {"192.168.1.255", "255.255.255.255"}
    data = s.sent[0][0]
    assert len(data) == 102 and data[:6] == b"\xff" * 6 and data[6:12] == bytes.fromhex("aabbccddee0f")
    s = Sock()
    assert power.wake([{"mac": "aa:bb:cc:dd:ee:0f", "broadcast": "8.8.8.8"}], s) == 1
    assert {a for _, (a, _) in s.sent} == {"255.255.255.255"}       # never out of the house
    for bad in (None, "x", [None], [{}], [{"mac": "no"}], [{"mac": "aa:bb:cc:dd:ee"}]):
        assert power.wake(bad, Sock()) == 0


def test_what_the_hub_is_told():
    i = power.info("203.0.113.9")           # not this computer's address: no card, but still an answer
    assert i["v"] == 1 and "mac" not in i and isinstance(i["can_sleep"], bool)
    assert isinstance(power.info("")["battery"], bool)


@pytest.fixture
def quiet(monkeypatch):
    """Nothing speaks against sleeping."""
    monkeypatch.setattr(keepawake, "on_battery", lambda: False)
    monkeypatch.setattr(power, "unused_seconds", lambda: 3600.0)
    monkeypatch.setattr(power, "held_awake", lambda: False)
    monkeypatch.setattr("reelsift.compress.running_game", lambda: None)


def test_reasons_to_stay_awake(quiet, monkeypatch):
    assert power.reason_to_stay() == ""
    assert "getting files" in power.reason_to_stay(sending=True)
    assert "scanning" in power.reason_to_stay(scanning=True)
    for name, value, say in (("unused_seconds", 60.0, "someone used"), ("unused_seconds", None, "can't tell"),
                             ("held_awake", True, "another program"), ("held_awake", None, "can't tell")):
        with monkeypatch.context() as m:
            m.setattr(power, name, lambda v=value: v)
            assert say in power.reason_to_stay()
    with monkeypatch.context() as m:
        m.setattr(keepawake, "on_battery", lambda: True)
        assert "battery" in power.reason_to_stay()
    with monkeypatch.context() as m:
        m.setattr("reelsift.compress.running_game", lambda: "a full-screen game")
        assert "game" in power.reason_to_stay()


def sleeper(stay="", slept=(True, "")):
    t, went = [1000.0], []
    s = power.Sleeper(clock=lambda: t[0], stay=lambda **k: stay, sleep=lambda: went.append(1) or slept)
    return s, t, went


def test_sleeps_only_when_the_hub_allows_it_and_after_a_while_without_work():
    s, t, _ = sleeper()
    t[0] += 90000
    assert not s.due()                      # an older hub: never
    s.set_hub({"ok": False})
    assert not s.due()
    s.set_hub({"ok": True})
    assert s.due()
    s.worked()
    t[0] += power.NO_WORK_SEC - 1
    assert not s.due()
    t[0] += 1
    assert s.due()
    s.set_hub({"ok": True, "after_min": 60})
    assert not s.due()
    s.set_hub({"ok": True, "after_min": "x"})
    assert s.due()
    s, t, _ = sleeper(stay="someone used it a moment ago")
    s.set_hub({"ok": True})
    t[0] += 9000
    assert not s.due() and s.why == "someone used it a moment ago"


def test_after_sleeping_and_when_it_would_not_sleep():
    s, t, went = sleeper()
    s.set_hub({"ok": True})
    t[0] += 700
    assert s.go() and went and not s.due()          # awake again: a fresh wait
    t[0] += 700
    assert s.due()
    s, t, _ = sleeper(slept=(False, "Windows wouldn't sleep"))
    s.set_hub({"ok": True})
    t[0] += 700
    assert not s.go() and s.why == "Windows wouldn't sleep"
    t[0] += 700
    assert not s.due()                              # not again within the hour
    t[0] += power.FAILED_WAIT
    assert s.due()


def test_stays_awake_while_others_need_its_files():
    k = keepawake.KeepAwake(holder=None, battery=lambda: False)
    k.set_hub({"on": True, "after_min": 0})
    assert k.wanted() == keepawake.IDLE
    k.needed = True
    assert k.wanted() == keepawake.KEPT
    k.battery = lambda: True
    assert k.wanted() == keepawake.BATTERY
    k.set_hub({"on": False})
    assert k.wanted() == keepawake.OFF


class Hub:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def call(self, method, path, body=None, **k):
        self.asked.append((path, body))
        return self.answers.pop(0) if self.answers else (200, {"changed": False, "seen": "a"})


def bare(hub):
    w = worker.Worker.__new__(worker.Worker)
    w.hub, w.stopping, w.seen, w.nudged, w.command = hub, False, "a", threading.Event(), None
    return w


def test_a_change_on_the_hub_ends_the_waiting(monkeypatch):
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    w = bare(Hub([(200, {"changed": False}), (200, {"changed": True})]))
    w.until_next(60)
    assert w.nudged.is_set() and w.hub.asked == [("/api/v1/worker/wait", {"seen": "a"})] * 2
    t0 = time.time()
    w.pause(30)                                 # the main loop asks for work at once
    assert time.time() - t0 < 5 and not w.nudged.is_set()


def test_an_older_hub_or_a_broken_connection_means_waiting_as_before():
    for answer in ((404, {"error": "x"}), (0, {"error": "gone"}), (200, None)):
        w = bare(Hub([answer]))
        w.until_next(2.5)
        assert len(w.hub.asked) == 1 and not w.nudged.is_set()


def test_the_hub_says_a_release_is_out(monkeypatch):
    old = time.time() - 600
    monkeypatch.setattr(selfupdate, "_latest", (old, "1.2.0"))
    monkeypatch.setattr(selfupdate, "__version__", "1.2.0")
    for v in (None, "x", "1.1.0", "1.2.0"):
        selfupdate.hint(v)
        assert selfupdate._latest == (old, "1.2.0")
    selfupdate.hint("1.3.0")
    assert selfupdate._latest[0] == 0
    now = time.time()
    monkeypatch.setattr(selfupdate, "_latest", (now, "1.2.0"))
    selfupdate.hint("1.3.0")                    # just looked: GitHub isn't asked over and over
    assert selfupdate._latest == (now, "1.2.0")


class Awake:
    needed, working, status = False, 0, keepawake.IDLE


@pytest.mark.parametrize("news", ["", "command", "needed", "no"])
def test_going_to_sleep(news, monkeypatch):
    w = bare(Hub([]))
    s, t, went = sleeper()
    s.set_hub({"ok": True})
    t[0] += 700
    w.sleeper, w.awake, w.lender, w.lend_uploads, beats = s, Awake(), None, {}, []

    def beat(asleep=False):
        beats.append(asleep)
        if asleep and news == "command":
            w.command = {"id": 1, "do": "restart"}
        if asleep and news == "needed":
            w.awake.needed = True
        if asleep and news == "no":
            s.set_hub({"ok": False})
    w.heartbeat, w.app_status = beat, lambda: {}
    assert w.maybe_sleep() is (not news)
    assert beats == [True, False]                   # "asleep", and awake again (or staying after all)
    assert bool(went) is (not news)
    assert not w.maybe_sleep()                      # not straight away again


def test_network_use(monkeypatch):
    import socket
    from types import SimpleNamespace as N
    import psutil
    count, speed = {"lan": N(bytes_recv=1000, bytes_sent=50)}, {"lan": N(speed=100)}
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {"vpn": [N(family=socket.AF_INET, address="10.8.0.2")], "lan": [N(family=socket.AF_INET, address="10.0.0.5")]})
    monkeypatch.setattr(psutil, "net_io_counters", lambda pernic: count)
    monkeypatch.setattr(psutil, "net_if_stats", lambda: speed)
    monkeypatch.setattr(power, "_wifi", lambda name: False)
    monkeypatch.setattr(power, "_traffic", None)
    monkeypatch.setattr(power, "_rates", {})
    assert power.network("10.0.0.5", 100) == {}                                     # nothing to compare with yet
    count["lan"] = N(bytes_recv=601000, bytes_sent=6050)
    want = {"down": 10000, "up": 100, "mbps": 100, "wifi": False}
    assert power.network("10.0.0.5", 160) == want == power.network("10.0.0.5", 160.2)
    speed["lan"] = N(speed=4294967295)                                              # Windows, when it doesn't know
    assert power.network("10.0.0.5", 170)["mbps"] is None
    count["lan"] = N(bytes_recv=5, bytes_sent=5)                                    # the counters started again
    assert power.network("10.0.0.5", 180) == {} == power.network("10.0.0.9", 190)
