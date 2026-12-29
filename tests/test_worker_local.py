"""`reelsift worker` shrinking this computer's own videos for a hub (localjobs.py): the folder list, the look, the
encode, the hub's check, holding, and picking up after a crash at every step. Two folders stand in for two drives."""
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from reelsift import config, localjobs, worker
from tests.conftest import make_video, needs_ffmpeg

pytestmark = needs_ffmpeg

ENCODE = ["-nostdin", "-hide_banner", "-v", "error", "-y", "-i", "{in}", "-vf", "scale=160:90", "-c:v", "libx265",
          "-preset", "ultrafast", "-crf", "30", "-x265-params", "log-level=error", "-c:a", "copy",
          "-map_metadata", "0", "-f", "mp4", "{out}"]


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


class Hub:
    """The hub's worker API for a computer's own videos (the hub's hub/localjobs.py), just enough of it."""

    def __init__(self):
        self.token = "t"
        self.jobs = []                  # handed out in order by /lease
        self.calls, self.posted, self.trees, self.done, self.fails, self.checks, self.asked = [], [], [], {}, {}, {}, {}
        self.check_ok = True
        self.tree_wanted = False
        self.times, self.times_code, self.times_cancel = {}, 200, False
        self.asks = []
        self.down = False               # done reports fail (the hub isn't answering)
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body=None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                b = json.loads(self.rfile.read(n) or b"{}")
                p = self.path
                hub.calls.append(p)
                if p == "/api/v1/workers/enroll":
                    return self.reply(200, {"worker_id": 9, "token": hub.token})
                if p == "/api/v1/worker/heartbeat":
                    r = {"ok": True, "local_tree_wanted": hub.tree_wanted, "local_asks": hub.asks}
                    hub.asks = []
                    return self.reply(200, r)
                if p == "/api/v1/worker/lease":
                    return self.reply(200, hub.jobs.pop(0)) if hub.jobs else self.reply(204)
                if p == "/api/v1/worker/local/tree":
                    hub.trees.append(b["folders"]); hub.sizes = b.get("sizes"); return self.reply(200, {"ok": True})
                if p.endswith("/files"):
                    hub.posted += b["files"]; return self.reply(200, {"ok": True})
                if p.endswith("/scanned"):
                    hub.scanned = True; return self.reply(200, {"ok": True})
                fid = p.split("/")[-2] if "/local/files/" in p else None
                if p.endswith("/times"):
                    hub.times[fid] = b
                    return self.reply(hub.times_code, {"ok": True, "cancel": hub.times_cancel})
                if p.endswith("/progress"):
                    return self.reply(200, {"cancel": False})
                if p.endswith("/check"):
                    hub.checks[fid] = b
                    return self.reply(200, {"ok": True} if hub.check_ok else {"ok": False, "problems": ["decoded 3 of 9"]})
                if p.endswith("/done"):
                    if hub.down:
                        return self.reply(500, {"error": "down"})
                    hub.done[fid] = b; return self.reply(200, {"ok": True})
                if p.endswith("/fail"):
                    hub.fails[fid] = b; return self.reply(200, {"ok": True})
                if p.endswith("/asked"):
                    hub.asked[fid] = b; return self.reply(200, {"ok": True})
                self.reply(404, {})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def pc(tmp_path, monkeypatch):
    D, C = tmp_path / "D", tmp_path / "C"
    (D / "Videos" / "2024").mkdir(parents=True)
    (D / "Videos" / "old").mkdir()
    (D / ".hidden").mkdir()
    (D / "_media_holding").mkdir()
    C.mkdir()
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")},
                          "compress": {"pause_for_games": False, "keep_awake": False, "resume_after_sec": 0},
                          "worker": {"encoders": ["libx265"], "scratch": str(C / "scratch")}})
    if "libx265" not in worker.find_encoders():
        pytest.skip("this ffmpeg has no libx265")
    drives = [{"name": str(D), "free": 10 ** 12, "total": 2 * 10 ** 12}, {"name": str(C), "free": 10 ** 12, "total": 10 ** 12}]
    monkeypatch.setattr(worker, "drives", lambda: drives)
    monkeypatch.setattr(worker, "PROGRESS_SEC", 0)
    monkeypatch.setattr(localjobs.Local, "CRASH_AT", None)
    hub = Hub()
    worker.enroll(hub.url, "code", "test computer")
    video = D / "Videos" / "2024" / "party.mp4"
    make_video(video, seconds=2)
    os.utime(video, (1_600_000_000, 1_600_000_000))

    class PC:
        pass
    p = PC()
    p.D, p.C, p.hub, p.video, p.drives = D, C, hub, video, drives
    p.orig = sha(video)

    def job(fid=1, path=None, holding=None, ext=".mp4"):
        path = str(path or video)
        return {"kind": "local_encode", "job_id": fid, "run_id": 1, "path": path, "drive": str(D),
                "size": os.path.getsize(path), "mtime": os.path.getmtime(path), "ext": ext, "encoder": "libx265",
                "args": ENCODE, "fallback_args": ENCODE, "duration": 2, "reason": "test",
                "holding_drive": str(holding or D), "holding_dir": "_media_holding", "margin": 0, "lease_seconds": 300,
                "progress": f"/api/v1/worker/local/files/{fid}/progress", "check": f"/api/v1/worker/local/files/{fid}/check",
                "done": f"/api/v1/worker/local/files/{fid}/done", "fail": f"/api/v1/worker/local/files/{fid}/fail"}
    p.job = job

    def fresh():
        """A worker as if just started (a new process): its journal is read from disk."""
        w = worker.Worker()
        w.local_recovered = 0.0
        return w
    p.fresh = fresh
    yield p
    hub.close()


def parts(root):
    return [os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs if f.endswith((".reelsift-part", ".copy"))]


def test_folder_list_and_the_look(pc):
    pc.hub.tree_wanted = True
    w = pc.fresh()
    w.heartbeat()
    w.local_housekeeping()
    tree = pc.hub.trees[-1]
    assert str(pc.D / "Videos" / "2024") in tree
    assert not any(".hidden" in f or "_media_holding" in f for f in tree)
    assert len(pc.hub.sizes) == len(tree) and all(t >= v >= 0 and nv >= 0 and np_ >= 0 for t, v, nv, np_ in pc.hub.sizes)
    make_video(pc.D / "Videos" / "old" / "skip.mp4", seconds=1)
    (pc.D / "Videos" / "2024" / "broken.mov").write_bytes(b"not a video")
    (pc.D / "Videos" / "2024" / "notes.txt").write_text("x")
    pc.hub.jobs.append({"kind": "local_scan", "run_id": 1, "folders": [str(pc.D / "Videos")],
                        "skip": [str(pc.D / "Videos" / "old"), "_media_holding"], "exts": [".mp4", ".mov"],
                        "files": "/api/v1/worker/local/runs/1/files", "done": "/api/v1/worker/local/runs/1/scanned"})
    w.loop(once=True)
    got = {os.path.basename(f["path"]): f for f in pc.hub.posted}
    assert set(got) == {"party.mp4", "broken.mov"}
    assert got["party.mp4"]["probe"]["streams"][0]["codec_type"] in ("video", "audio")
    assert got["party.mp4"]["drive"] == str(pc.D)
    assert got["broken.mov"]["error"]
    assert pc.hub.scanned
    assert sha(pc.video) == pc.orig                                 # the look changes nothing


def test_shrink_on_the_same_drive(pc):
    pc.hub.jobs.append(pc.job())
    pc.fresh().loop(once=True)
    held = pc.D / "_media_holding" / "Videos" / "2024" / "party.mp4"
    assert sha(held) == pc.orig                                     # the original, untouched, in holding
    assert pc.video.exists() and sha(pc.video) != pc.orig           # the new file in its place
    assert os.path.getsize(pc.video) < os.path.getsize(held)
    assert int(os.path.getmtime(pc.video)) == 1_600_000_000          # with the original's date
    b = pc.hub.checks["1"]
    assert b["probe"]["streams"] and b["src_packets"] and b["out_packets"] and b["decode_rc"] == 0 and b["frames"]
    assert pc.hub.done["1"] == {"new_path": str(pc.video), "new_size": os.path.getsize(pc.video), "held": str(held)}
    assert not localjobs.Journal().rows() and not parts(pc.D)
    assert not os.listdir(pc.C / "scratch")
    from reelsift import status
    r = status.view()["recent"]
    assert [(x["result"], x["name"], x["whose"]) for x in r] == [("ok", "party.mp4", "This computer's own video")]


def test_a_new_extension_goes_beside_and_originals_to_another_drive(pc, monkeypatch):
    mkv = pc.D / "Videos" / "2024" / "old.mkv"
    make_video(mkv, seconds=2)
    orig = sha(mkv)
    (pc.D / "Videos" / "2024" / "old.mp4").write_bytes(b"someone else's file")      # the name is taken
    monkeypatch.setattr(localjobs, "same_device", lambda a, b: False)               # really another drive
    pc.hub.jobs.append(pc.job(path=mkv, holding=pc.C))
    pc.fresh().loop(once=True)
    assert not mkv.exists()
    assert sha(pc.C / "_media_holding" / "Videos" / "2024" / "old.mkv") == orig
    assert (pc.D / "Videos" / "2024" / "old.mp4").read_bytes() == b"someone else's file"
    assert (pc.D / "Videos" / "2024" / "old (2).mp4").exists()
    assert not parts(pc.D) and not parts(pc.C)


def test_a_refused_check_leaves_everything(pc):
    pc.hub.check_ok = False
    pc.hub.jobs.append(pc.job())
    pc.fresh().loop(once=True)
    assert sha(pc.video) == pc.orig
    assert not (pc.D / "_media_holding" / "Videos").exists()
    assert "1" not in pc.hub.done and not localjobs.Journal().rows() and not os.listdir(pc.C / "scratch")
    from reelsift import status
    assert status.view()["recent"][0]["result"] == "skipped"


def test_a_changed_file_or_a_full_drive_is_left_alone(pc, monkeypatch):
    j = pc.job()
    j["size"] += 1
    pc.hub.jobs.append(j)
    pc.fresh().loop(once=True)
    assert pc.hub.fails["1"]["changed"]
    monkeypatch.setattr(localjobs, "free_bytes", lambda p: 1000)
    pc.hub.jobs.append(pc.job(fid=2))
    pc.fresh().loop(once=True)
    assert pc.hub.fails["2"]["space"]["need"] > 1000
    assert sha(pc.video) == pc.orig and not (pc.D / "_media_holding" / "Videos").exists()


SAME = ["encoded", "checked", "staged", "held", "placed"]
CROSS = ["staged", "held_part", "held", "original_left", "placed"]


@pytest.mark.parametrize("cross,step", [(False, s) for s in SAME] + [(True, s) for s in CROSS])
def test_a_crash_at_every_step_is_picked_up(pc, monkeypatch, cross, step):
    if cross:
        monkeypatch.setattr(localjobs, "same_device", lambda a, b: False)
    hold_root = (pc.C if cross else pc.D) / "_media_holding"
    held = hold_root / "Videos" / "2024" / "party.mp4"
    pc.hub.jobs.append(pc.job(holding=pc.C if cross else pc.D))
    monkeypatch.setattr(localjobs.Local, "CRASH_AT", step)
    with pytest.raises(SystemExit):
        pc.fresh().loop(once=True)                                  # the power goes
    # never lost: the original is in one piece at one of its two places
    assert any(p.exists() and sha(p) == pc.orig for p in (pc.video, held))
    monkeypatch.setattr(localjobs.Local, "CRASH_AT", None)
    w = pc.fresh()
    w.local_housekeeping()                                          # the next start: the journal first
    if step in ("encoded", "checked"):                              # not approved yet: done again from the start
        assert sha(pc.video) == pc.orig and not held.exists()
        assert "stopped while encoding" in pc.hub.fails["1"]["error"]
    else:
        assert sha(held) == pc.orig
        assert pc.video.exists() and sha(pc.video) != pc.orig
        assert pc.hub.done["1"]["held"] == str(held)
    assert not localjobs.Journal().rows()
    assert not parts(pc.D) and not parts(pc.C)
    assert not os.listdir(pc.C / "scratch")


def test_the_hub_away_when_done_is_reported_later(pc):
    pc.hub.down = True
    pc.hub.jobs.append(pc.job())
    w = pc.fresh()
    w.loop(once=True)
    assert localjobs.Journal().rows()[0]["step"] == "placed"
    pc.hub.down = False
    w2 = pc.fresh()
    w2.local_housekeeping()
    assert pc.hub.done["1"]["new_path"] == str(pc.video)
    assert not localjobs.Journal().rows()


def test_put_back_then_empty(pc):
    pc.hub.jobs.append(pc.job())
    pc.fresh().loop(once=True)
    held = pc.D / "_media_holding" / "Videos" / "2024" / "party.mp4"
    new = sha(pc.video)
    size = os.path.getsize(held)
    pc.hub.asks = [{"id": 1, "do": "put_back", "path": str(pc.video), "new_path": str(pc.video), "held": str(held),
                    "size": size, "new_size": 1}]
    w = pc.fresh()
    w.heartbeat()
    w.local_housekeeping()
    assert pc.hub.asked["1"]["ok"]
    assert sha(pc.video) == pc.orig and not held.exists()
    shrunk = pc.hub.asked["1"]["shrunk_held"]
    assert sha(shrunk) == new and "_shrunk" in shrunk               # the shrunk file is kept, not deleted

    # empty: only the reported file, only at the original's size
    pc.hub.jobs.append(pc.job(fid=2))
    w.loop(once=True)
    held_size = os.path.getsize(held)
    pc.hub.asks = [{"id": 2, "do": "empty", "path": str(pc.video), "new_path": str(pc.video), "held": str(held),
                    "size": held_size + 1, "new_size": 1}]
    w.heartbeat(); w.local_housekeeping()
    assert not pc.hub.asked["2"]["ok"] and held.exists()            # not the size it should be: left alone
    pc.hub.asks = [{"id": 2, "do": "empty", "path": str(pc.video), "new_path": str(pc.video), "held": str(held),
                    "size": held_size, "new_size": 1}]
    w.heartbeat(); w.local_housekeeping()
    assert pc.hub.asked["2"]["ok"] and not held.exists()
    assert not (pc.D / "_media_holding" / "Videos" / "2024").exists()  # empty folders tidied
    assert (pc.D / "_media_holding").exists()


def test_an_ask_it_does_not_know_is_refused(pc):
    pc.hub.jobs.append(pc.job())
    pc.fresh().loop(once=True)
    held = pc.D / "_media_holding" / "Videos" / "2024" / "party.mp4"
    L = pc.fresh().own()
    L.asks = [{"id": 1, "do": "something new", "path": str(pc.video), "new_path": str(pc.video), "held": str(held),
               "size": os.path.getsize(held)}]
    L.do_asks(pc.drives)
    assert not pc.hub.asked["1"]["ok"] and sha(held) == pc.orig


def times_job(*files):
    return {"kind": "local_times", "run_id": 1, "result": "/api/v1/worker/local/files/{file_id}/times",
            "files": [{"id": i, "path": str(p), "size": size, "mtime": mtime, "duration": 2} for i, p, size, mtime in files]}


def test_the_picture_times_of_originals(pc, monkeypatch):
    """It says when each picture is shown, and touches nothing."""
    st = os.stat(pc.video)
    bad = pc.D / "Videos" / "broken.mp4"
    bad.write_bytes(b"not a video")
    b = os.stat(bad)
    before = sorted(os.path.join(d, f) for d, _, fs in os.walk(pc.D) for f in fs)
    pc.hub.jobs.append(times_job((1, pc.video, st.st_size, st.st_mtime), (2, pc.video, st.st_size + 1, st.st_mtime),
                                 (3, pc.D / "gone.mp4", 5, 0), (4, bad, b.st_size, b.st_mtime)))
    w = pc.fresh()
    w.loop(once=True)
    t = pc.hub.times["1"]["times"]
    assert len(t) == localjobs.count_packets(str(pc.video), 60) and t == sorted(t) and all(type(x) is int for x in t)
    assert [round(x / 1e6, 3) for x in t] == [round(x, 3) for x in localjobs.frame_times(str(pc.video), 60)]
    assert "changed" in pc.hub.times["2"]["error"] and "isn't there" in pc.hub.times["3"]["error"] and pc.hub.times["4"]["error"]
    assert sorted(os.path.join(d, f) for d, _, fs in os.walk(pc.D) for f in fs) == before
    assert sha(pc.video) == pc.orig and os.stat(pc.video).st_mtime == st.st_mtime
    assert w.now.d["job"] is None and w.now.d["recent"][0]["count"] == 4


def test_picture_times_stop_when_asked(pc, monkeypatch):
    st = os.stat(pc.video)
    two = times_job(*((i, pc.video, st.st_size, st.st_mtime) for i in (1, 2)))
    pc.hub.times_cancel = True                                  # stopped on the hub
    pc.hub.jobs.append(two)
    pc.fresh().loop(once=True)
    assert set(pc.hub.times) == {"1"}
    pc.hub.times.clear(); pc.hub.times_cancel = False
    w = pc.fresh()
    assert w.own().times(two, lambda: False) == 0 and not pc.hub.times       # a game, a pause, stopping
    answers = iter([True, False])                               # and in the middle of a long file
    monkeypatch.setattr(localjobs, "_times_cmd", lambda p: ["sleep", "30"] if os.name != "nt" else ["ping", "-n", "30", "127.0.0.1"])
    assert w.own().times(two, lambda: next(answers, False)) == 0 and not pc.hub.times


def test_picture_times_the_hub_refuses_are_not_sent_forever(pc):
    st = os.stat(pc.video)
    pc.hub.times_code = 422
    with pytest.raises(RuntimeError):
        pc.fresh().own().times(times_job((1, pc.video, st.st_size, st.st_mtime)))


def test_switched_off_here(pc):
    worker.switch("local_files", False)
    pc.hub.tree_wanted = True
    pc.hub.asks = [{"id": 1, "do": "empty", "path": "x", "new_path": "x", "held": "y/_media_holding/x", "size": 1}]
    w = pc.fresh()
    w.heartbeat()
    w.local_housekeeping()
    assert not pc.hub.trees and not pc.hub.asked
    assert w.heartbeat is not None
    assert pc.hub.calls.count("/api/v1/worker/heartbeat") >= 2
