"""Errors are counted and sent to the hub, and photos that keep failing are not tried every two seconds."""
import urllib.error

from reelsift import health, worker

from test_worker_analyse import setup  # noqa: F401 - the fixture


def test_counts_by_kind_and_when_it_works_again():
    t = [1000.0]
    h = health.Health(lambda: t[0])
    assert h.report() == {}
    for _ in range(3):
        h.bad("video", r"RuntimeError: ffmpeg failed: C:\Users\Someone\Trip 2024\a b.mp4: out of memory (10)"); t[0] += 60
    r = h.report()
    assert (r["video"]["hour"], r["video"]["row"], r["video"]["bad_ago"], r["memory"]["row"]) == (3, 3, 60, 3)
    assert "Someone" not in str(r) and "Trip" not in str(r)
    h.good("video"); t[0] += 5
    r = h.report()
    assert (r["video"]["row"], r["video"]["total"], r["video"]["good_ago"], r["memory"]["row"]) == (0, 3, 5, 0)
    t[0] += 4000
    assert h.report()["video"]["hour"] == 0


def test_names_are_left_out():
    for x in (r"Load model from C:\Users\Anna\x\m.onnx failed:bad allocation", "/home/anna/Videos/a.mp4: no such file", r"\\nas\anna\b.mp4 is gone"):
        assert "nna" not in health.clean(x), health.clean(x)
    assert health.clean("the hub answered 503") == "the hub answered 503"


def test_photos_that_keep_failing_wait_longer_each_time():
    t = [0.0]
    h = health.Health(lambda: t[0])
    waits = []
    for _ in range(7):
        h.bad("photos", "bad allocation")
        waits.append(max(0, h.photos_until - t[0]))
    assert waits == [0, 0, 600, 1200, 2400, 3600, 3600]
    assert h.photos_wait() and "photos" in h.report() and "memory" in h.report()
    t[0] += 3601
    assert not h.photos_wait()
    h.good("photos")
    h.bad("photos", "x")
    assert not h.photos_wait()


def test_the_worker_stops_asking_for_photos(setup, monkeypatch):  # noqa: F811
    hub = setup()

    class Broken:
        def __init__(self):
            raise RuntimeError("Load model from C:\\Users\\Anna\\m.onnx failed:bad allocation")
    monkeypatch.setattr(worker, "Analyser", Broken)
    w = worker.Worker()
    w.heartbeat()
    assert hub.heartbeats[-1]["caps"].get("analyse")
    job = {"job_id": 7, "files": [], "file": "/f/{file_id}", "result": "/r", "done": "/api/v1/worker/analyse/7/done"}
    for _ in range(3):
        w.do_batch(job)
    caps = hub.heartbeats[-1]["caps"]
    assert "analyse" not in caps and caps["health"]["photos"]["row"] == 3 and "Anna" not in str(caps["health"])


def test_what_counts_as_the_network():
    assert health.is_network(urllib.error.URLError("x")) and health.is_network(ConnectionResetError()) and health.is_network(worker.HubDown("x"))
    assert not health.is_network(RuntimeError("ffmpeg failed")) and not health.is_network(OSError(28, "No space left"))
