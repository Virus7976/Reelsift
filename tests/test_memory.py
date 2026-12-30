"""Memory that is running out: said to the hub in time, and no new work then."""
from types import SimpleNamespace

import psutil
import pytest

from reelsift import memory, worker

from test_worker_analyse import setup  # noqa: F401 - the fixture

GB = 1 << 30


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(memory, "_last", (-1e9, {}))
    monkeypatch.setattr(memory, "_who", (-1e9, {}))
    monkeypatch.setattr(memory, "_full", False)


def use(monkeypatch, pct):
    monkeypatch.setattr(memory, "read", lambda: {"used": pct * GB, "limit": 100 * GB})


def test_this_computer_can_say():
    r = memory.read()
    assert 0 < r["used"] and r["limit"] >= psutil.virtual_memory().total * .5
    assert memory.read() is r                               # good for a few seconds


def test_how_big_the_page_file_can_get():
    drive = lambda letter: (800 * GB, 200 * GB)             # noqa: E731
    assert memory.page_file_max(["C:\\pagefile.sys 1024 49152"], 16 * GB, 48 * GB, drive) == 48 * GB
    assert memory.page_file_max(["?:\\pagefile.sys"], 16 * GB, 2 * GB, drive) == 48 * GB         # Windows decides: three times the memory
    assert memory.page_file_max(["C:\\PageFile.SYS 0 0"], 16 * GB, 2 * GB, lambda x: (800 * GB, 10 * GB)) == 12 * GB    # the drive is nearly full
    assert memory.page_file_max([], 16 * GB, 0, drive) == 0                                      # switched off


def test_no_work_when_full_until_there_is_room_again(monkeypatch):
    got = []
    for pct in (80, 89, 90, 86, 84, 86):
        use(monkeypatch, pct)
        got.append(memory.full())
    assert got == [False, False, True, True, False, False]
    monkeypatch.setattr(memory, "read", dict)
    assert not memory.full() and memory.report() == {}      # can't say: it works as before


def test_programs_are_named_only_when_it_gets_tight(monkeypatch):
    def prog(pid, name, private, handles):
        return SimpleNamespace(pid=pid, name=lambda: name, memory_info=lambda: SimpleNamespace(rss=1, private=private), num_handles=lambda: handles)

    def gone():
        raise psutil.NoSuchProcess(9)
    monkeypatch.setattr(memory, "WINDOWS", True)
    monkeypatch.setattr(psutil, "process_iter", lambda: [
        prog(4, "System", 9e9, 99999), prog(5, "browser.exe", 2e9, 900), prog(6, "browser.exe", 2e9, 800), prog(7, "helper.exe", 3e6, 21757),
        SimpleNamespace(pid=9, name=gone)])
    use(monkeypatch, 60)
    assert set(memory.report()) == {"used", "limit"}
    use(monkeypatch, 81)
    r = memory.report()
    assert (r["top"], r["handles"]) == ([{"name": "browser.exe", "bytes": 4e9}], [{"name": "helper.exe", "n": 21757}])


def test_the_worker_asks_for_nothing_and_lets_its_models_go(setup, monkeypatch):  # noqa: F811
    hub = setup()
    use(monkeypatch, 93)
    assert worker.state() == ("memory", "memory is almost full (93%)")
    assert worker.load()["mem"]["used"] == 93 * GB
    w = worker.Worker()
    w.analyser = object()
    w.loop(once=True)
    assert w.analyser is None and not hub.results
