"""`reelsift worker` against a small fake hub: enrol, take a job, encode, upload, and the ways a job ends early."""
import hashlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from reelsift import config, worker
from tests.conftest import make_video, needs_ffmpeg

pytestmark = needs_ffmpeg


class FakeHub:
    """Just enough of the media hub's worker API (see the hub's /api/openapi.json, tag "worker")."""

    def __init__(self, src, args, fallback=None):
        self.src, self.args, self.fallback = src, args, fallback
        self.token = "secret-token"
        self.job_taken = False
        self.cancel = False
        self.calls, self.progress, self.heartbeats = [], [], []
        self.settings_reply = None       # a hub that keeps the worker's settings answers heartbeats with these
        self.upload = bytearray()
        self.completed = self.failed = None
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body=None, raw=None, headers=None):
                data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def authed(self):
                return self.headers.get("Authorization") == "Bearer " + hub.token

            def do_POST(self):
                path, data = self.path, self.body()
                hub.calls.append(path)
                if path == "/api/v1/workers/enroll":
                    b = json.loads(data)
                    if b["code"] != "good-code":
                        return self.reply(403, {"detail": "wrong code"})
                    hub.enrolled = b
                    return self.reply(200, {"worker_id": 3, "token": hub.token})
                if not self.authed():
                    return self.reply(401, {"detail": "no"})
                if path == "/api/v1/worker/heartbeat":
                    hub.heartbeats.append(json.loads(data))
                    return self.reply(200, {"ok": True, **(hub.settings_reply or {})})
                if path == "/api/v1/worker/lease":
                    if hub.job_taken:
                        return self.reply(204)
                    hub.job_taken = True
                    return self.reply(200, {"job_id": 5, "encoder": "libx265", "args": hub.args, "fallback_args": hub.fallback,
                                            "ext": ".mp4", "src_size": os.path.getsize(hub.src), "src_name": "clip.mp4",
                                            "duration": 3, "reason": "test", "source": "/api/v1/worker/jobs/5/source",
                                            "result": "/api/v1/worker/jobs/5/result"})
                if path == "/api/v1/worker/jobs/5/progress":
                    hub.progress.append(json.loads(data)); return self.reply(200, {"cancel": hub.cancel})
                if path == "/api/v1/worker/jobs/5/complete":
                    b = json.loads(data)
                    ok = b["size"] == len(hub.upload) and b["sha256"] == hashlib.sha256(hub.upload).hexdigest()
                    hub.completed = b if ok else None
                    return self.reply(200 if ok else 409, {"ok": ok, "error": None if ok else "checksum"})
                if path == "/api/v1/worker/jobs/5/fail":
                    hub.failed = json.loads(data); return self.reply(200, {"ok": True, "next": "queued again"})
                self.reply(404, {})

            def do_GET(self):
                if not self.authed():
                    return self.reply(401, {})
                if self.path == "/api/v1/worker/jobs/5/source":
                    raw = open(hub.src, "rb").read()
                    rng = self.headers.get("Range", "bytes=0-")
                    start = int(rng.split("=")[1].split("-")[0] or 0)
                    return self.reply(206 if start else 200, raw=raw[start:])
                if self.path == "/api/v1/worker/jobs/5/result":
                    return self.reply(200, {"received": len(hub.upload)})
                self.reply(404, {})

            def do_PUT(self):
                if not self.authed():
                    return self.reply(401, {})
                off = int(self.path.split("offset=")[1])
                data = self.body()
                if off != len(hub.upload):
                    return self.reply(409, {"received": len(hub.upload)})
                hub.upload += data
                self.reply(200, {"received": len(hub.upload)})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


ENCODE = ["-nostdin", "-hide_banner", "-v", "error", "-y", "-i", "{in}", "-vf", "scale=160:90", "-c:v", "libx265",
          "-preset", "ultrafast", "-crf", "30", "-x265-params", "log-level=error", "-c:a", "copy", "-f", "mp4", "{out}"]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")},
                          "compress": {"pause_for_games": False, "keep_awake": False, "resume_after_sec": 0},
                          "worker": {"encoders": ["libx265"], "lend": False}})
    if "libx265" not in worker.find_encoders():
        pytest.skip("this ffmpeg has no libx265")
    monkeypatch.setattr(worker, "PROGRESS_SEC", 0)
    monkeypatch.setattr(worker, "IDLE_POLL_SEC", 0)
    src = tmp_path / "clip.mp4"
    make_video(src, seconds=3)
    hubs = []

    def start(args=ENCODE, fallback=None):
        h = FakeHub(str(src), args, fallback)
        hubs.append(h)
        worker.enroll(h.url, "good-code", "test computer")
        return h
    yield start
    for h in hubs:
        h.close()


def test_enrol_take_a_job_and_upload_it(setup):
    hub = setup()
    assert hub.enrolled["name"] == "test computer" and hub.enrolled["caps"]["encoders"] == ["libx265"]
    worker.main(once=True)
    assert hub.completed and hub.completed["size"] == len(hub.upload) > 0
    assert hub.failed is None
    assert hub.heartbeats[0]["state"] == "available"
    assert not os.listdir(worker.scratch())            # temporary files are gone
    from reelsift import status                        # and the tray icon on this computer knows
    v = status.view()
    assert v["recent"][0]["result"] == "ok" and "→" in v["recent"][0]["text"] and v["job"] is None
    assert v["name"] == "test computer" and v["hub"]["ok"]


def test_wrong_code_is_refused(setup, tmp_path):
    hub = setup()
    with pytest.raises(SystemExit):
        worker.enroll(hub.url, "bad-code")


def test_falls_back_to_the_cpu_command(setup):
    broken = [a if a != "libx265" else "no_such_encoder" for a in ENCODE]
    hub = setup(args=broken, fallback=ENCODE)
    worker.main(once=True)
    assert hub.completed and hub.failed is None


def test_a_failed_encode_is_handed_back(setup):
    broken = [a if a != "libx265" else "no_such_encoder" for a in ENCODE]
    hub = setup(args=broken, fallback=broken)
    worker.main(once=True)
    assert hub.completed is None and "ffmpeg failed" in hub.failed["error"]
    from reelsift import status
    assert status.view()["recent"][0]["result"] == "failed"


def test_cancelled_by_the_hub(setup):
    hub = setup(args=["-re"] + ENCODE)        # real-time speed, so the hub can cancel half-way
    hub.cancel = True
    worker.main(once=True)
    assert hub.completed is None and hub.failed is None     # nothing to report: the hub already knows


def test_editing_and_pause_take_no_jobs(setup):
    hub = setup()
    worker.switch("editing", True)
    assert worker.state() == ("editing", "editing on this computer")
    worker.main(once=True)
    assert "/api/v1/worker/lease" not in hub.calls and hub.heartbeats[-1]["state"] == "editing"
    worker.switch("editing", False)
    worker.switch("paused", True)
    assert worker.state()[0] == "paused"
    worker.switch("paused", False)
    worker.main(once=True)
    assert hub.completed


def test_pauses_while_a_game_runs(setup, monkeypatch):
    from reelsift import compress
    config.set_for_tests({"library": {"workdir": config.cfg()["library"]["workdir"]},
                          "compress": {"pause_for_games": True, "keep_awake": False, "resume_after_sec": 0},
                          "worker": {"encoders": ["libx265"]}})
    import time
    hub = setup(args=["-re"] + ENCODE)
    monkeypatch.setattr(compress, "running_game", lambda: "Minecraft")
    assert worker.state() == ("gaming", "Minecraft is running")     # the hub sends no jobs while gaming
    # a game starts just after the job does, and is closed two seconds later
    started = {}
    monkeypatch.setattr(compress, "running_game",
                        lambda: "Minecraft" if hub.job_taken and time.time() - started.setdefault("t", time.time()) < 2 else None)
    worker.main(once=True)
    assert any(p["phase"] == "paused (game)" for p in hub.progress)
    assert hub.completed


def test_settings_kept_the_same_as_the_hubs(setup):
    hub = setup()
    worker.main(once=True)                                   # an older hub: settings are sent, nothing comes back
    assert hub.heartbeats[0]["settings"]["paused"] is False and hub.heartbeats[0]["settings_rev"] == 0
    assert hub.completed
    # paused on the hub
    hub.job_taken, hub.completed = False, None
    hub.settings_reply = {"settings": {**hub.heartbeats[0]["settings"], "paused": True, "back_off_cpu": 70},
                          "settings_rev": 2}
    worker.main(once=True)
    assert worker.state()[0] == "paused" and not hub.job_taken
    k = worker.load_key()
    assert k["settings_rev"] == 2 and k["settings"]["back_off_cpu"] == 70
    # resumed on this computer: the change goes to the hub, which takes it
    hub.settings_reply = {"settings": {**hub.settings_reply["settings"], "paused": False}, "settings_rev": 3}
    n = len(hub.heartbeats)
    worker.switch("paused", False)          # (a heartbeat thread from the last run may also send one meanwhile)
    assert {"paused": False} in [h.get("changes") for h in hub.heartbeats[n:]]
    assert worker.load_key()["changes"] == {} and worker.load_key()["settings_rev"] == 3
    worker.main(once=True)
    assert hub.completed and "changes" not in hub.heartbeats[-1]
    # "look at photos" off on the hub: the heartbeat no longer offers to look at photos
    hub.settings_reply = {"settings": {**hub.settings_reply["settings"], "analyse": False}, "settings_rev": 4}
    worker.Worker().heartbeat()
    worker.Worker().heartbeat()
    assert "analyse" not in hub.heartbeats[-1]["caps"] and hub.heartbeats[-1]["settings"]["analyse"] is False


def test_makes_way_for_the_person_at_the_pc(setup, monkeypatch):
    import time
    from reelsift import hubsettings
    hub = setup(args=["-re"] + ENCODE)
    monkeypatch.setattr(hubsettings.BackOff, "BUSY_FOR", 0)
    monkeypatch.setattr(hubsettings.BackOff, "QUIET_FOR", 0)
    monkeypatch.setattr(worker, "idle_seconds", lambda: 5)               # someone is at the keyboard
    started = {}

    def others(self, ps, t):                                              # a big program for the first 2 seconds
        return (90.0 if time.time() - started.setdefault("t", time.time()) < 2 else 3.0), None
    monkeypatch.setattr(worker.Looking, "others", others)
    worker.main(once=True)
    assert any(p["phase"] == "paused (someone is using the PC)" for p in hub.progress)
    assert hub.completed and hub.failed is None                          # held, then finished: nothing lost


def test_a_copy_that_grows_is_stopped_early():
    f = worker.Worker.wont_shrink
    job = {"size": 1000_000_000, "max_bytes": 800_000_000}
    assert not f(job, 0, 0) and not f(job, 200_000_000, 24)          # too early to tell
    assert "1300 MB" in f(job, 390_000_000, 30)
    assert not f(job, 360_000_000, 30) and not f(job, 540_000_000, 50)   # over, but a quiet part may follow
    assert f(job, 560_000_000, 50)
    assert not f(job, 800_000_000, 99) and f(job, 800_000_001, 60)   # past what's worth keeping: certain
    assert not f({"size": 1000}, 10 ** 9, 60)                        # a job without a limit


def test_the_load_goes_along_with_progress(setup, monkeypatch):
    hub, w = setup(), worker.Worker()
    monkeypatch.setattr(worker, "load", lambda: {"cpu": 42.0})
    monkeypatch.setattr(worker, "_last_load", (0.0, {}))
    w.progress(5, 1, "download")
    w.progress(5, 2, "download")
    assert [p.get("load") for p in hub.progress] == [{"cpu": 42.0}, None]       # not measured again right away
    w.load_at -= worker.LOAD_SEC
    w.progress(5, 3, "encode")
    assert hub.progress[-1]["load"] == {"cpu": 42.0}
    w.load_at -= worker.LOAD_SEC
    w.heartbeat()                                                               # that one takes it along: the next note needn't
    w.progress(5, 4, "encode")
    assert "load" not in hub.progress[-1] and hub.progress[-1]["percent"] == 4


def test_a_slow_or_broken_reading_never_holds_up_a_job(setup, monkeypatch):
    hub, w = setup(), worker.Worker()
    monkeypatch.setattr(worker, "LOAD_WAIT", 0.05)
    monkeypatch.setattr(worker, "_last_load", (0.0, {}))
    monkeypatch.setattr(worker, "load", lambda: time.sleep(0.6) or {"cpu": 1.0})
    t = time.monotonic()
    w.progress(5, 1, "encode")
    assert time.monotonic() - t < 0.5 and "load" not in hub.progress[-1]
    time.sleep(0.7)
    monkeypatch.setattr(worker, "_last_load", (0.0, {}))
    monkeypatch.setattr(worker, "load", lambda: 1 / 0)
    w.load_at -= worker.LOAD_SEC
    w.progress(5, 2, "encode")
    assert hub.progress[-1]["percent"] == 2 and "load" not in hub.progress[-1]
