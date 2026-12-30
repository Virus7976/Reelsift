"""What the worker writes for the tray icon, and what is shown for it."""
import json
import os
import threading
import time

import pytest

from reelsift import config, status


@pytest.fixture
def work(tmp_path):
    config.set_for_tests({"library": {"workdir": str(tmp_path)}})
    return tmp_path


def here(n, **kw):
    n.checked_in(200, state="available", name="Test PC", **kw)
    return n


def test_a_job_from_start_to_end(work):
    n = here(status.Now())
    assert status.view()["state"] == "idle"
    n.job("help", "D:\\videos\\Beach & sea.mp4", "Office PC", 1000)
    n.progress(41.7, "encode")
    v = status.view()
    assert (v["state"], v["title"]) == ("working", "Compressing")
    assert (v["job"]["name"], v["job"]["whose"], v["job"]["pct"]) == ("Beach & sea.mp4", "Helping Office PC", 41)
    assert v["hub"]["ok"] and v["name"] == "Test PC"
    n.done("ok", before=2_000_000, after=1_000_000)
    v = status.view()
    assert v["state"] == "idle" and v["job"] is None
    assert v["recent"][0]["text"] == "2.0 MB → 1.0 MB"
    # a new worker (a restart) keeps the results
    assert status.view(status.Now().d, True)["recent"][0]["name"] == "Beach & sea.mp4"


def test_own_videos_and_photos_say_so(work):
    n = here(status.Now())
    n.job("own", "/v/a.mov")
    assert status.view()["job"]["whose"] == "This computer's own video"
    n.job("photos")
    n.progress(50, "photos")
    v = status.view()
    assert v["title"] == "Looking at photos" and v["job"]["pct"] == 50
    n.done("ok", count=20)
    n.job("photos"); n.done("ok", count=5)
    r = status.view()["recent"]
    assert len(r) == 1 and r[0]["text"] == "25 looked at"          # batches in a row are one line


def test_paused_by_the_person_a_game_or_the_hub(work):
    n = here(status.Now(), settings={"paused": True})
    assert status.view()["title"] == "Paused"
    n.job("own", "a.mp4")
    v = status.view()
    assert v["state"] == "working" and v["detail"] == "It pauses after this job."
    n.progress(10, "paused (game)")
    assert (status.view()["state"], status.view()["title"]) == ("paused", "Paused while a game runs")
    n.clear()
    n.switches(False, True)
    assert status.view()["title"] == "Editing mode is on"
    n.switches(False, False)
    n.checked_in(200, state="gaming", reason="x is running")
    assert status.view()["state"] == "paused"
    n.checked_in(200, state="memory", reason="memory is almost full (93%)")
    assert (status.view()["state"], status.view()["title"]) == ("attention", "Memory is almost full")


def test_the_hub_is_only_unreachable_after_a_few_tries(work):
    n = here(status.Now())
    n.checked_in(0, "timed out"); n.checked_in(503, "busy"); n.checked_in(0, "timed out"); n.checked_in(502, "bad")
    assert status.view()["state"] == "idle"                 # 503: it's there, only busy
    n.checked_in(0, "timed out")
    v = status.view()
    assert (v["state"], v["title"]) == ("attention", "Can't reach the media hub")
    assert not v["hub"]["ok"] and v["hub"]["problem"] == "timed out"
    here(n)
    assert status.view()["state"] == "idle"


def test_not_running_not_answering_and_failing(work):
    assert status.view()["state"] == "attention"            # never ran
    n = here(status.Now())
    v = status.view(n.d, running=False)
    assert v["state"] == "attention" and v["title"] == "The worker isn't running"
    assert status.view(n.d, True, now=time.time() + status.STALE + 5)["title"] == "The worker isn't answering"
    for _ in range(status.FAILED_ROW):
        n.job("own", "a.mp4"); n.done("failed", "RuntimeError: ffmpeg failed: no")
    v = status.view()
    assert v["state"] == "attention" and v["detail"] == "ffmpeg failed: no"
    assert status.view(n.d, True, now=time.time() + 90000)["title"] != v["title"]
    status.note_stopped("It stopped unexpectedly.", again_at=time.time() + 60)
    v = status.view(running=False)
    assert "start again by itself" in v["title"] and v["detail"] == "It stopped unexpectedly."


def test_another_process_with_the_same_number_is_not_the_worker(work):
    n = here(status.Now())
    assert status._running(n.d)
    n.d["started"] = time.time() - 10 * 86400               # written long before this process existed
    assert not status._running(n.d)


def test_transfers_for_other_computers_dont_move_this_job(work):
    n = here(status.Now())
    n.job("own", "a.mp4"); n.progress(10, "encode")
    t = threading.Thread(target=n.progress, args=(99, "upload")); t.start(); t.join()
    assert status.view()["job"]["pct"] == 10


def test_trouble_writing_never_reaches_the_worker(work, monkeypatch):
    n = here(status.Now())
    real = os.replace
    monkeypatch.setattr(status.os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError("in use")))
    n.job("own", "a.mp4"); n.progress(5, "encode"); n.done("ok"); n.stopped("x"); status.note_stopped("y")
    assert not [f for f in os.listdir(work) if f.endswith(".tmp")]
    monkeypatch.setattr(status.os, "replace", real)
    n.save()                                                # and it catches up with the next change
    assert json.loads((work / "now.json").read_text())["recent"][0]["result"] == "ok"
    monkeypatch.setattr(status, "_write", lambda d: 1 / 0)
    n.job("own", "b.mp4"); n.checked_in(200); n.clear()


def test_a_broken_file_is_no_file(work):
    (work / "now.json").write_text("{half")
    assert status.view()["state"] == "attention"
    (work / "now.json").write_text("[]")
    assert status.read() == {}


def test_the_tooltip_fits_windows(work):
    n = here(status.Now())
    n.job("help", "x" * 300 + ".mp4", "Office PC"); n.progress(7, "encode")
    t = status.tooltip(status.view())
    assert len(t) <= 127 and t.startswith("Reelsift: Compressing 7%\n") and t.endswith("Helping Office PC")
