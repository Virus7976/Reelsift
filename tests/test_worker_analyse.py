"""`reelsift worker` looking at photos for a hub: batches, results, and the ways a batch ends early.

The models are replaced by a stand-in (the real ones are a 750 MB download); the HTTP side is real.
"""
import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest

from reelsift import config, worker

FILES = {11: b"photo one" * 100, 12: b"photo two" * 100, 13: b"broken"}


class FakeHub:
    def __init__(self, files=(11, 12)):
        self.token = "secret-token"
        self.files = list(files)
        self.batch_given = False
        self.cancel_after = None
        self.results, self.calls, self.heartbeats, self.reports = [], [], [], []
        self.takes_reports = True       # an older hub doesn't know /report (404)
        self.done = False
        self.want = None                # the Reelsift version this hub asks its workers for
        self.command = None             # {"id": n, "do": "restart"|"update"}, sent with every heartbeat reply
        self.batch_gone = None          # a batch this hub has taken back: the heartbeat reply says so
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body=None, raw=None):
                data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def authed(self):
                return self.headers.get("Authorization") == "Bearer " + hub.token

            def do_GET(self):
                hub.calls.append(self.path)
                if not self.authed():
                    return self.reply(401, {})
                fid = int(self.path.rsplit("/", 1)[1])
                return self.reply(200, raw=FILES[fid]) if fid in FILES else self.reply(404, {})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                data = self.rfile.read(n) if n else b""
                hub.calls.append(self.path)
                if self.path == "/api/v1/workers/enroll":
                    hub.enrolled = json.loads(data)
                    return self.reply(200, {"worker_id": 3, "token": hub.token})
                if not self.authed():
                    return self.reply(401, {})
                if self.path == "/api/v1/worker/heartbeat":
                    hub.heartbeats.append(json.loads(data))
                    return self.reply(200, {"ok": True, **({"reelsift": hub.want} if hub.want else {}),
                                            **({"command": hub.command} if hub.command else {}),
                                            **({"batch_gone": hub.batch_gone} if hub.batch_gone else {})})
                if self.path == "/api/v1/worker/report":
                    if not hub.takes_reports:
                        return self.reply(404, {})
                    hub.reports.append(json.loads(data))
                    return self.reply(200, {"ok": True})
                if self.path == "/api/v1/worker/lease":
                    if hub.batch_given:
                        return self.reply(204)
                    hub.batch_given = True
                    return self.reply(200, {"kind": "analyse", "job_id": 7, "thumb_px": 384, "ver": 1,
                                            "models": {"faces": "buffalo_l", "clip": "ViT-B-32__openai"},
                                            "files": [{"id": f, "name": f"{f}.jpg", "kind": "photo",
                                                       "size": len(FILES.get(f, b""))} for f in hub.files],
                                            "file": "/api/v1/worker/analyse/7/files/{file_id}",
                                            "result": "/api/v1/worker/analyse/7/result",
                                            "done": "/api/v1/worker/analyse/7/done"})
                if self.path == "/api/v1/worker/analyse/7/result":
                    hub.results.append(json.loads(data))
                    cancel = hub.cancel_after is not None and len(hub.results) >= hub.cancel_after
                    return self.reply(200, {"cancel": cancel})
                if self.path == "/api/v1/worker/analyse/7/done":
                    hub.done = True; return self.reply(200, {"ok": True})
                self.reply(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


class StandIn:
    """Answers like worker.Analyser, without the models."""
    seen = []

    def look(self, path, kind, thumb_px):
        with open(path, "rb") as f:
            data = f.read()
        StandIn.seen.append((os.path.basename(path), os.path.exists(path)))
        if data == b"broken":
            raise ValueError("cannot identify image file")
        return {"faces": [{"t": 0, "x": .1, "y": .1, "w": .2, "h": .2, "score": .9, "emb": "AAAA", "crop": ""}],
                "clip": [{"t": 0, "emb": "AAAA"}], "thumb": ""}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")},
                          "compress": {"pause_for_games": False, "keep_awake": False, "resume_after_sec": 0},
                          "worker": {"encoders": ["no_such_encoder"], "analyse": True}})
    monkeypatch.setattr(worker, "IDLE_POLL_SEC", 0)
    monkeypatch.setattr(worker, "analyse_caps", lambda: {"models": ["buffalo_l", "ViT-B-32__openai"], "ver": 1,
                                                         "device": "CPUExecutionProvider"})
    monkeypatch.setattr(worker, "Analyser", StandIn)
    StandIn.seen = []
    hubs = []

    def start(**kw):
        h = FakeHub(**kw)
        hubs.append(h)
        worker.enroll(h.url, "good-code", "test computer")
        return h
    yield start
    for h in hubs:
        h.close()


def test_a_batch_of_photos(setup):
    hub = setup()
    assert hub.enrolled["caps"]["analyse"]["models"] == ["buffalo_l", "ViT-B-32__openai"]
    worker.main(once=True)                                   # no encoder here: it only looks at photos
    assert [r["file_id"] for r in hub.results] == [11, 12]
    assert hub.results[0]["sha256"] == hashlib.sha256(FILES[11]).hexdigest()
    assert len(hub.results[0]["faces"]) == 1 and hub.results[0]["clip"]
    assert hub.done
    assert not os.listdir(worker.scratch())                 # each photo is deleted once looked at
    assert hub.heartbeats[0]["caps"]["analyse"]["device"] == "CPUExecutionProvider"


def test_an_unreadable_photo_is_reported_and_the_rest_goes_on(setup):
    hub = setup(files=(13, 11))
    worker.main(once=True)
    assert "cannot identify" in hub.results[0]["error"] and hub.results[1]["file_id"] == 11
    assert hub.done


def test_a_missing_file_ends_the_batch(setup):
    hub = setup(files=(99, 11))                             # the hub answers 404: the batch isn't ours any more
    worker.main(once=True)
    assert hub.results == [] and not hub.done


def test_taken_back_by_the_hub(setup):
    hub = setup()
    hub.cancel_after = 1
    worker.main(once=True)
    assert len(hub.results) == 1 and not hub.done            # it stops; the hub already freed the rest


def test_a_game_starting_ends_the_batch_early(setup, monkeypatch):
    hub = setup()
    monkeypatch.setattr(worker, "state",                     # a game starts after the first photo
                        lambda: ("gaming", "Minecraft is running") if hub.results else ("available", ""))
    worker.main(once=True)
    assert len(hub.results) == 1 and hub.done                # the rest goes back to the hub straight away


def test_switched_off_in_settings(setup, monkeypatch):
    config.set_for_tests({"library": {"workdir": config.cfg()["library"]["workdir"]},
                          "worker": {"encoders": ["libx265"], "analyse": False}})
    monkeypatch.undo()
    assert worker.analyse_caps() is None


def test_the_hub_turns_reelsifts_page_on_and_sees_it(setup, monkeypatch):
    from reelsift import app
    hub = setup()
    done = []
    monkeypatch.setattr(app.Keeper, "command", lambda self, do: done.append(do) or f"did {do}")
    monkeypatch.setattr(app.Keeper, "status", lambda self: {"page": {"running": True, "url": "http://pc:8770/?k=x"}})
    hub.command = {"id": 41, "do": "page_on"}
    w = worker.Worker()
    w.heartbeat()
    assert done == ["page_on"]                               # right away, not after a job
    assert hub.heartbeats[-1]["caps"]["app"]["page"]["running"]
    w.heartbeat()
    assert done == ["page_on"]                               # once per command
    assert hub.heartbeats[-1]["done_command"] == 41
