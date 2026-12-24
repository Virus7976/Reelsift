"""Reelsift's page, always on: folders picked on the page, the scan started from it, and a hub worker keeping both
running (the hub's commands, crashes, giving up, and putting things back after a restart or power cut).

The processes are real where it's quick (the page and a scan, started and stopped); the crash and back-off rules
are tested with stand-ins, on a clock the test moves.
"""
import json
import os
import sys
import time
import urllib.request

import pytest

from reelsift import app, catalog, config


@pytest.fixture
def work(tmp_path):
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")}})
    return tmp_path


def test_folders_picked_on_the_page_are_scanned_and_left_out_ones_are_not(work):
    src = work / "footage"
    (src / "Project" / "clips").mkdir(parents=True)
    (src / "Project" / "cache").mkdir()
    (src / "Project" / "clips" / "a.mp4").write_bytes(os.urandom(70_000))
    (src / "Project" / "cache" / "b.mp4").write_bytes(os.urandom(70_000))
    kept = app.save_chosen([str(src), str(work / "not-there"), str(src)],
                           [str(src / "Project" / "cache"), str(work / "elsewhere")])
    assert kept == {"folders": [str(src)], "skip": [str(src / "Project" / "cache")]}   # missing / outside dropped
    assert str(src) in config.sources()
    catalog.scan("src")
    names = [os.path.basename(p) for (p,) in catalog.db().execute("SELECT path FROM files")]
    assert names == ["a.mp4"]


def test_folder_sizes_for_the_page(work, monkeypatch):
    (work / "big" / "deep").mkdir(parents=True)
    (work / "big" / "deep" / "v.mov").write_bytes(b"1" * 5000)
    (work / "big" / "deep" / "p.JPG").write_bytes(b"1" * 10)
    (work / "big" / "notes.txt").write_bytes(b"1" * 100)
    (work / "small").mkdir()
    monkeypatch.setattr(app, "drives", lambda: [{"name": str(work), "free": 1, "total": 2}])
    app.build_tree()
    t = {os.path.relpath(r[0], work): tuple(r[1:]) for r in app.tree()["folders"]}
    assert t["big"] == (5110, 5000, 1, 1)                        # bytes, video bytes, videos, photos
    assert t[os.path.join("big", "deep")] == (5010, 5000, 1, 1) and t["small"] == (0, 0, 0, 0)


class Fake:
    """Stand-ins for the page and the scan processes."""

    def __init__(self, monkeypatch):
        self.page_up = False
        self.page_proc = False
        self.scan_proc = False
        self.starts = {"page": 0, "scan": 0}
        monkeypatch.setattr(app, "page_answers", lambda timeout=2: {"app": "reelsift", "lan": True} if self.page_up else None)
        monkeypatch.setattr(app, "page_pid", lambda: 123 if self.page_proc else None)
        monkeypatch.setattr(app, "start_page", self.start_page)
        monkeypatch.setattr(app, "stop_page", lambda: setattr(self, "page_up", False) or setattr(self, "page_proc", False))
        monkeypatch.setattr(app, "scan_pid", lambda: 456 if self.scan_proc else None)
        monkeypatch.setattr(app, "start_scan", self.start_scan)

    def start_page(self, lan=False):
        self.starts["page"] += 1
        self.page_up = self.page_proc = True

    def start_scan(self):
        self.starts["scan"] += 1
        self.scan_proc = True
        app._write("scan.pid", {"pid": 456, "started": time.time()})
        try:
            os.remove(app.wpath("scan.result"))
        except OSError:
            pass


@pytest.fixture
def keeper(work, monkeypatch):
    f = Fake(monkeypatch)
    now = [1000.0]
    reports = []
    k = app.Keeper(report=lambda kind, summary, text: reports.append((kind, summary)), clock=lambda: now[0])
    return k, f, now, reports


def test_the_hub_turns_the_page_on_and_a_crashed_page_comes_back(keeper):
    k, f, now, reports = keeper
    k.command("page_on")
    assert f.starts["page"] == 1 and k.wanted()["page"]
    k.tick()
    assert f.starts["page"] == 1                         # running: nothing to do
    f.page_up = f.page_proc = False                      # it crashes
    k.tick()
    assert reports[-1] == ("crash", "Reelsift's page stopped unexpectedly")
    assert f.starts["page"] == 1                         # waits before starting again
    now[0] += app.WAITS[0] + 1
    k.tick()
    assert f.starts["page"] == 2
    st = k.status()
    assert st["page"]["running"] and st["page"]["wanted"] and "url" in st["page"]


def test_it_gives_up_after_repeated_crashes_until_the_hub_turns_it_on_again(keeper):
    k, f, now, reports = keeper
    k.command("page_on")
    for i in range(app.GIVE_UP_AFTER):
        k.tick()                                         # notices it running
        f.page_up = f.page_proc = False
        k.tick()                                         # notices the crash
        now[0] += app.WAITS[min(i, len(app.WAITS) - 1)] + 1     # waits longer each time
        k.tick()                                         # starts it again (until it gives up)
    assert reports[-1][0] == "gave_up" and "5 crashes" in k.status()["page"]["problem"]
    starts = f.starts["page"]
    now[0] += 99999
    k.tick()
    assert f.starts["page"] == starts                    # given up: stays off
    k.command("page_on")
    assert f.starts["page"] == starts + 1 and not k.status()["page"]["problem"]


def test_the_page_stays_off_when_turned_off(keeper):
    k, f, now, reports = keeper
    k.command("page_on")
    k.command("page_off")
    assert not f.page_up and not k.wanted()["page"]
    now[0] += 99999
    k.tick()
    assert f.starts["page"] == 1 and not reports         # turning it off isn't a crash


def test_a_scan_cut_off_starts_again_and_a_finished_one_is_left_alone(keeper):
    k, f, now, reports = keeper
    k.command("scan_start")
    assert f.starts["scan"] == 1
    f.scan_proc = False                                  # killed (no result written)
    k.tick()
    assert reports[-1] == ("crash", "Reelsift's scan stopped unexpectedly")
    now[0] += app.WAITS[0] + 1
    k.tick()
    assert f.starts["scan"] == 2                         # picks up where it left off
    f.scan_proc = False
    app._write("scan.result", {"ok": True, "at": time.time()})
    k.tick()
    assert not k.wanted()["scan"] and f.starts["scan"] == 2 and len(reports) == 1


def test_after_a_power_cut_things_go_back_the_way_they_were(keeper):
    k, f, now, reports = keeper
    k.command("page_on")
    k.command("scan_start")
    f.page_up = f.page_proc = f.scan_proc = False        # power cut: nothing running, a new worker starts
    k2 = app.Keeper(report=lambda kind, summary, text: reports.append((kind, summary)), clock=lambda: now[0])
    k2.tick()
    assert f.page_up and f.starts["page"] == 2
    assert f.starts["scan"] == 2                         # the scan carries on
    assert k2.wanted() == {"page": True, "scan": True}


def test_a_stopped_scan_stays_stopped(keeper):
    k, f, now, reports = keeper
    k.command("scan_start")
    f.scan_proc = False
    app._write("scan.result", {"ok": False, "stopped": True, "at": time.time()})
    k.command("scan_stop")
    k.tick()
    assert f.starts["scan"] == 1 and not reports


# ---- the real processes: the page in the background, a scan started and finished from it
def _get(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read())


def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def test_the_page_in_the_background_picks_folders_and_scans(tmp_path):
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    work = tmp_path / "work"
    src = tmp_path / "footage" / "trip"
    src.mkdir(parents=True)
    blob = os.urandom(80_000)
    (src / "a.mp4").write_bytes(blob)
    (src / "a copy.mp4").write_bytes(blob)
    toml = tmp_path / "reelsift.toml"
    toml.write_text(f'[library]\nworkdir = "{work.as_posix()}"\n[review]\nport = {port}\n[ai]\nenabled = false\n')
    config.load(str(toml))
    try:
        app.start_page()
        base = f"http://127.0.0.1:{port}"
        for _ in range(120):
            if app.page_answers():
                break
            time.sleep(0.25)
        assert app.page_answers()["app"] == "reelsift" and app.page_pid()
        with urllib.request.urlopen(base + "/", timeout=10) as r:           # first visit: the Folders page
            assert r.url.endswith("/folders")
        assert _post(base + "/api/folders", {"folders": [str(tmp_path / "footage")], "skip": []})["folders"]
        assert _post(base + "/api/scan", {"do": "start"})["running"]
        for _ in range(240):
            st = _get(base + "/api/scan")
            if not st["running"]:
                break
            time.sleep(0.25)
        assert st["result"]["ok"], st
        assert "scan done" in st["line"]
        assert catalog.db().execute("SELECT count(*) FROM files WHERE bucket='duplicate'").fetchone()[0] == 1
        app.stop_page()
        for _ in range(40):
            if not app.page_answers():
                break
            time.sleep(0.25)
        assert not app.page_answers()
    finally:
        app.stop_page()
        app.stop_scan()
        config.set_for_tests({})


# ---- what was kept: the hub's look on a worker, and the page's Compress button
def _kept_library(work):
    import sqlite3
    from reelsift.util import review_db
    src = work / "footage"
    src.mkdir()
    for n in ("keep.mp4", "drop.mp4", "unreviewed.mp4", "best.mov"):
        (src / n).write_bytes(os.urandom(70_000 if n != "best.mov" else 90_000))
    (src / "photo.jpg").write_bytes(os.urandom(70_000))
    app.save_chosen([str(src)], [])
    catalog.scan("src")
    con = catalog.db()
    con.execute("UPDATE files SET kind='video' WHERE ext IN ('.mp4', '.mov')")
    con.commit()
    rc = sqlite3.connect(review_db())
    rc.execute("CREATE TABLE IF NOT EXISTS review_files(path TEXT PRIMARY KEY COLLATE NOCASE, action TEXT, trim TEXT, "
               "source TEXT, grp TEXT, ts TEXT)")
    for n, a in (("keep.mp4", "keep"), ("drop.mp4", "delete"), ("best.mov", "best"), ("photo.jpg", "keep")):
        rc.execute("INSERT INTO review_files VALUES(?,?,NULL,'you','g',NULL)", (str(src / n), a))
    rc.commit()
    rc.close()
    return src


def test_only_kept_videos_are_offered(work):
    src = _kept_library(work)
    got = [os.path.basename(p) for p, _, _ in app.kept_videos()]
    assert got == ["best.mov", "keep.mp4"]                       # biggest first; dropped, unreviewed, photos out
    assert app.kept_videos(skip=[str(src)]) == []
    assert app.kept_summary(max_age=0) == {"videos": 2, "bytes": 160_000}


def test_the_hubs_look_on_a_worker_is_the_kept_videos(work, monkeypatch):
    from reelsift import localjobs
    src = _kept_library(work)
    sent = []

    class W:
        stopping = False

        class hub:
            @staticmethod
            def call(method, path, body=None, timeout=60):
                sent.append((path, body))
                return 200, {}
    loc = localjobs.Local.__new__(localjobs.Local)
    loc.w = W()
    loc.say = lambda *a: None
    loc.alive = lambda: None
    monkeypatch.setattr(localjobs, "probe", lambda p: {"format": {}})
    loc.scan({"run_id": 1, "folders": [str(src)], "skip": ["_media_holding"], "exts": [".mp4", ".mov"],
              "source": "reelsift", "files": "/files", "done": "/done"}, [{"name": str(work)}])
    files = [os.path.basename(f["path"]) for p, b in sent if p == "/files" for f in b["files"]]
    assert files == ["best.mov", "keep.mp4"] and sent[-1][0] == "/done"


def test_compress_on_a_worker_asks_the_hub(work, monkeypatch):
    monkeypatch.setattr(app, "hub_joined", lambda: True)
    assert app.compress_asked() is None
    at = app.ask_compress()
    assert app.compress_asked() == at
