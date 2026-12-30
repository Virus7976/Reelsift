"""`reelsift worker` putting a checked copy in its original's place (copyback.py): holding, deleting, and above all when not to."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from reelsift import config, copyback, localjobs, worker
from tests.test_worker_local import parts, sha

DAY = 1_600_000_000


class Hub:
    def __init__(self, copy: bytes):
        self.copy, self.token, self.sent = copy, "t", copy
        self.jobs, self.done, self.fails, self.sure, self.calls = [], {}, {}, [], []
        self.says, self.sure_code, self.done_code, self.source_code = {"ok": True}, 200, 200, 200
        self.before_yes = lambda: None
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body=b""):
                body = json.dumps(body).encode() if not isinstance(body, bytes) else body
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                hub.calls.append(self.path)
                assert self.headers["Authorization"] == "Bearer t"
                self.reply(hub.source_code, hub.sent if hub.source_code == 200 else b"")

            def do_POST(self):
                b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                p = self.path
                hub.calls.append(p)
                if p == "/api/v1/workers/enroll":
                    return self.reply(200, {"worker_id": 9, "token": hub.token})
                if p == "/api/v1/worker/lease":
                    return self.reply(200, hub.jobs.pop(0)) if hub.jobs else self.reply(204)
                fid = p.split("/")[-2]
                if p.endswith("/sure"):
                    hub.sure.append(b)
                    hub.before_yes()
                    return self.reply(hub.sure_code, hub.says)
                if p.endswith("/done"):
                    if hub.done_code == 200:
                        hub.done[fid] = b
                    return self.reply(hub.done_code, {"ok": True})
                if p.endswith("/fail"):
                    hub.fails[fid] = b
                self.reply(200, {"ok": True})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


@pytest.fixture
def pc(tmp_path, monkeypatch):
    D = tmp_path / "D"
    (D / "Videos").mkdir(parents=True)
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")},
                          "compress": {"pause_for_games": False, "keep_awake": False, "resume_after_sec": 0},
                          "worker": {"encoders": ["libx265"], "scratch": str(tmp_path / "scratch")}})
    monkeypatch.setattr(worker, "find_encoders", lambda *a, **k: ["libx265"])
    monkeypatch.setattr(worker, "drives", lambda: [{"name": str(D), "free": 10 ** 12, "total": 10 ** 12}])
    monkeypatch.setattr(localjobs.Local, "CRASH_AT", None)

    class PC:
        pass
    p = PC()
    p.D, p.video, p.hub = D, D / "Videos" / "party.mp4", Hub(b"small copy" * 5000)
    p.video.write_bytes(b"the original" * 20000)
    os.utime(p.video, (DAY, DAY))
    p.orig, p.copy = sha(p.video), localjobs.hashlib.sha256(p.hub.copy).hexdigest()
    p.held = D / "_media_holding" / "Videos" / "party.mp4"
    worker.enroll(p.hub.url, "code", "test computer")

    def job(how="delete", path=None, fid=1, **more):
        path, at = str(path or p.video), f"/api/v1/worker/local/files/{fid}"
        return {"kind": "local_copyback", "job_id": fid, "path": path, "drive": str(D), "size": os.path.getsize(path), "mtime": os.path.getmtime(path),
                "ext": ".mp4", "new_size": len(p.hub.copy), "sha256": p.copy, "how": how, "holding_dir": "_media_holding", "margin": 0,
                "source": at + "/copy", "sure": at + "/sure", "progress": at + "/progress", "done": at + "/copied_back", "fail": at + "/fail", **more}

    def run(j=None):
        w = worker.Worker()
        w.local_recovered = 0.0
        if j:
            p.hub.jobs.append({**j, "done": j["done"].replace("/copied_back", "/done")})
        w.loop(once=True)
        return w
    p.job, p.run = job, run
    yield p
    p.hub.srv.shutdown()


def untouched(pc):
    assert sha(pc.video) == pc.orig and os.path.getmtime(pc.video) == DAY
    assert not pc.held.exists() and not parts(pc.D) and not localjobs.Journal().rows()
    assert not os.listdir(worker.scratch())
    assert "1" not in pc.hub.done


@pytest.mark.parametrize("how", ["delete", "holding"])
def test_the_copy_takes_the_originals_place(pc, how):
    pc.run(pc.job(how))
    assert sha(pc.video) == pc.copy and int(os.path.getmtime(pc.video)) == DAY
    assert pc.held.exists() == (how == "holding") and (how == "delete" or sha(pc.held) == pc.orig)
    assert pc.hub.sure == [{"sha256": pc.copy, "how": how}]
    assert pc.hub.done["1"] == {"new_path": str(pc.video), "new_size": len(pc.hub.copy), "held": str(pc.held) if how == "holding" else "", "kept": False}
    assert not localjobs.Journal().rows() and not parts(pc.D) and not os.listdir(worker.scratch())


@pytest.mark.parametrize("how", ["delete", "holding"])
def test_another_extension(pc, how):
    avi = pc.D / "Videos" / "old.avi"
    avi.write_bytes(b"an old one" * 20000)
    (pc.D / "Videos" / "old.mp4").write_bytes(b"somebody else's file")
    pc.run(pc.job(how, avi))
    assert not avi.exists() and sha(pc.D / "Videos" / "old (2).mp4") == pc.copy
    assert (pc.D / "Videos" / "old.mp4").read_bytes() == b"somebody else's file"
    assert (pc.D / "_media_holding" / "Videos" / "old.avi").exists() == (how == "holding")


def test_anything_wrong_leaves_the_original(pc, monkeypatch):
    pc.hub.sent = b"other bytes" + pc.hub.copy[11:]                     # damaged on the way, the same length
    pc.run(pc.job()); untouched(pc)
    assert "isn't the copy the hub checked" in pc.hub.fails["1"]["error"] and not pc.hub.sure
    pc.hub.sent = pc.hub.copy
    for says, code in (({"ok": False, "why": "the run was taken back"}, 200), ({}, 404)):
        pc.hub.says, pc.hub.sure_code = says, code
        pc.run(pc.job()); untouched(pc)
        assert "taken back" in pc.hub.fails["1"]["error"] or "took it back" in pc.hub.fails["1"]["error"]
    pc.hub.says, pc.hub.sure_code = {"ok": True}, 200
    for how in ("", "trash", None):                                     # an order this Reelsift doesn't know
        pc.run(pc.job(how)); untouched(pc)
    pc.run(pc.job(size=5)); untouched(pc)
    assert pc.hub.fails["1"]["changed"]
    pc.run(pc.job(mtime=DAY - 60)); untouched(pc)
    assert pc.hub.fails["1"]["changed"]
    pc.hub.source_code = 404                                            # stopped on the hub
    pc.run(pc.job()); untouched(pc)
    pc.hub.source_code = 200
    monkeypatch.setattr(localjobs, "free_bytes", lambda p: 100)
    pc.run(pc.job()); untouched(pc)
    assert pc.hub.fails["1"]["space"]["drive"] == str(pc.D)


@pytest.mark.parametrize("how", ["delete", "holding"])
def test_an_original_that_changes_at_the_last_moment_stays(pc, how):
    def change():
        pc.video.write_bytes(b"edited just now")
    pc.hub.before_yes = change
    pc.run(pc.job(how))
    assert pc.video.read_bytes() == b"edited just now" and pc.hub.fails["1"]["changed"]
    assert not pc.held.exists() and not parts(pc.D) and not localjobs.Journal().rows() and "1" not in pc.hub.done


def test_a_link_or_an_open_file_stays(pc, monkeypatch):
    link = pc.D / "Videos" / "link.mp4"
    os.symlink(pc.video, link)
    pc.run(pc.job(path=link)); untouched(pc)
    assert link.is_symlink()
    link.unlink()

    def busy(a, b):
        raise PermissionError(13, "in use")
    real = os.replace
    monkeypatch.setattr(copyback.os, "replace", lambda a, b: busy(a, b) if str(b) == str(pc.video) else real(a, b))
    pc.run(pc.job()); untouched(pc)
    assert "open in another program" in pc.hub.fails["1"]["error"]


@pytest.mark.parametrize("how,ext,step", [(h, e, s) for h in ("delete", "holding") for e in (".mp4", ".avi")
                                          for s in ("fetched", "staged", "held", "beside", "swapped")
                                          if not (s == "held" and h == "delete") and not (s == "beside" and (h, e) != ("delete", ".avi"))])
def test_a_crash_at_every_step(pc, monkeypatch, how, ext, step):
    v = pc.D / "Videos" / ("clip" + ext)
    v.write_bytes(b"the original" * 20000)
    os.utime(v, (DAY, DAY))
    orig, final, held = sha(v), v.with_suffix(".mp4"), pc.D / "_media_holding" / "Videos" / v.name
    j = pc.job(how, v)
    monkeypatch.setattr(localjobs.Local, "CRASH_AT", step)
    with pytest.raises(SystemExit):
        pc.run(j)
    whole = [p for p in (v, final, held) if p.exists() and sha(p) in (orig, pc.copy)]
    assert whole                                                        # at every moment there is a whole one with a name
    if step in ("fetched", "staged"):
        assert sha(v) == orig
    monkeypatch.setattr(localjobs.Local, "CRASH_AT", None)
    pc.run()
    if step == "fetched":                                               # nothing done yet: the hub hands it out again
        assert sha(v) == orig and not parts(pc.D) and "stopped while fetching" in pc.hub.fails["1"]["error"]
        pc.run(j)
    assert sha(final) == pc.copy and (ext == ".mp4" or not v.exists())
    assert held.exists() == (how == "holding") and (how == "delete" or sha(held) == orig)
    assert "1" in pc.hub.done and not localjobs.Journal().rows() and not parts(pc.D) and not os.listdir(worker.scratch())


def test_no_answer_before_the_last_step_waits(pc):
    pc.hub.sure_code = 500
    pc.run(pc.job())
    assert sha(pc.video) == pc.orig and localjobs.Journal().rows()[0]["step"] == "t_ready"
    pc.hub.sure_code = 200
    j = pc.job()
    pc.run(j)                                                           # begun before: it is finished, not started over
    assert sha(pc.video) == pc.copy and len([c for c in pc.hub.calls if c.endswith("/copy")]) == 1


def test_done_is_told_later_when_the_hub_is_away(pc):
    pc.hub.done_code = 500
    pc.run(pc.job())
    assert sha(pc.video) == pc.copy and localjobs.Journal().rows()[0]["step"] == "t_placed"
    pc.hub.done_code = 200
    pc.run()
    assert "1" in pc.hub.done and not localjobs.Journal().rows()
