"""Lending (N9b): tickets, the file server, the Windows rule, and helping a full PC against a small fake hub."""
import hashlib
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from reelsift import config, lend, worker
from tests.conftest import make_video, needs_ffmpeg

TOKEN = "secret-token"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def clip(tmp_path):
    p = tmp_path / "clip.bin"
    p.write_bytes(os.urandom(3 * 1024 * 1024 + 17))
    return p


def ticket_for(p, until=None, token=TOKEN):
    st = os.stat(p)
    return lend.make_ticket(token, str(p), st.st_size, st.st_mtime, until or time.time() + 600)


# ---------- tickets ----------
def test_a_ticket_allows_only_what_the_hub_signed(clip):
    t, why = lend.read_ticket(TOKEN, ticket_for(clip))
    assert why == "" and t["path"] == str(clip) and lend.still_same(t)[0]
    assert lend.read_ticket("another-key", ticket_for(clip))[1] == "not signed by the hub"
    body, sig = ticket_for(clip).split(".")
    forged = lend._b64(json.dumps({"path": "/etc/passwd", "size": 1, "mtime": 0, "until": time.time() + 600}).encode())
    assert lend.read_ticket(TOKEN, forged + "." + sig)[1] == "not signed by the hub"
    assert lend.read_ticket(TOKEN, ticket_for(clip, until=time.time() - 1))[1] == "the ticket ran out"
    assert lend.read_ticket(TOKEN, "nonsense")[0] is None


def test_a_changed_or_missing_file_is_not_served(clip):
    t, _ = lend.read_ticket(TOKEN, ticket_for(clip))
    clip.write_bytes(b"changed")
    assert lend.still_same(t) == (False, "the file changed")
    clip.unlink()
    assert lend.still_same(t) == (False, "the file isn't there any more")


def test_home_addresses_only():
    for ip in ("192.168.1.20", "10.0.0.3", "172.16.4.4", "127.0.0.1", "::1", "::ffff:192.168.1.9", "fe80::1"):
        assert lend.home_address(ip), ip
    for ip in ("8.8.8.8", "1.1.1.1", "::ffff:8.8.8.8", "2001:4860::1", "junk"):
        assert not lend.home_address(ip), ip


# ---------- the server ----------
@pytest.fixture
def lender():
    L = lend.Lender(TOKEN, say=lambda *a: None, port=free_port())
    assert L.start()
    yield L
    L.stop()


def get(url, headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_serves_the_file_and_resumes(lender, clip):
    base = f"http://127.0.0.1:{lender.port}/lend/"
    code, data = get(base + ticket_for(clip))
    assert code == 200 and data == clip.read_bytes()
    code, data = get(base + ticket_for(clip), {"Range": "bytes=1000-"})
    assert code == 206 and data == clip.read_bytes()[1000:]
    assert get(base + "nonsense")[0] == 403
    assert get(base + ticket_for(clip, token="another-key"))[0] == 403
    assert get(f"http://127.0.0.1:{lender.port}/elsewhere")[0] == 404
    t = ticket_for(clip)
    clip.write_bytes(b"x" * 10)
    assert get(base + t)[0] == 410                  # changed since the hub looked: never served
    assert get(f"http://127.0.0.1:{lender.port}/lend/hello")[0] == 200
    assert lender.status()["up"] and lender.status()["port"] == lender.port


def test_a_taken_port_is_reported_not_fatal(lender):
    other = lend.Lender(TOKEN, say=lambda *a: None, port=lender.port)
    assert other.start() is False and "port" in other.status()["error"]


# ---------- the Windows rule ----------
def test_the_rule_is_narrow(monkeypatch):
    config.set_for_tests({"review": {"port": 8770}})
    a = lend.rule_args()
    assert 'name="Reelsift (home network)"' in a and "dir=in" in a and "action=allow" in a
    assert "localport=8770,8771" in a and "remoteip=localsubnet" in a and "profile=private" in a


def test_asks_only_when_the_rule_is_missing(monkeypatch):
    monkeypatch.setattr(lend, "WINDOWS", True)
    asked = []
    monkeypatch.setattr(lend.subprocess, "run", lambda *a, **k: asked.append(a) or type("R", (), {"returncode": 0})())
    monkeypatch.setattr(lend, "rule_there", lambda: True)
    assert lend.allow()[0] and not asked                    # there already: no prompt
    there = iter([False, True])
    monkeypatch.setattr(lend, "rule_there", lambda: next(there))
    ok, msg = lend.allow()
    assert ok and len(asked) == 1 and "RunAs" in " ".join(asked[0][0])
    monkeypatch.setattr(lend, "rule_there", lambda: False)
    assert lend.allow()[0] is False                         # the prompt was closed
    monkeypatch.setattr(lend, "WINDOWS", False)
    assert lend.allow()[0]                                  # not Windows: nothing to allow


# ---------- helping a full PC, against a fake hub ----------
ENCODE = ["-nostdin", "-hide_banner", "-v", "error", "-y", "-i", "{in}", "-vf", "scale=160:90", "-c:v", "libx265",
          "-preset", "ultrafast", "-crf", "30", "-x265-params", "log-level=error", "-c:a", "copy", "-f", "mp4", "{out}"]


class DestHub:
    """The hub's side of a destination job: hands out one dest_encode, serves the original through the hub when
    asked, takes the result and its checks."""

    def __init__(self, job_extra, src):
        self.src = src
        self.job_extra = job_extra
        self.taken = False
        self.wanted = 0
        self.upload = bytearray()
        self.completed = self.failed = None
        self.progress = []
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

            def body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def do_POST(self):
                p, data = self.path, self.body()
                if p == "/api/v1/workers/enroll":
                    return self.reply(200, {"worker_id": 3, "token": TOKEN})
                if self.headers.get("Authorization") != "Bearer " + TOKEN:
                    return self.reply(401, {})
                if p == "/api/v1/worker/heartbeat":
                    return self.reply(200, {"ok": True})
                if p == "/api/v1/worker/lease":
                    if hub.taken:
                        return self.reply(204)
                    hub.taken = True
                    st = os.stat(hub.src)
                    return self.reply(200, {"kind": "dest_encode", "job_id": 9, "path": hub.src, "size": st.st_size,
                                            "mtime": st.st_mtime, "ext": ".mp4", "ext_in": ".mp4",
                                            "encoder": "libx265", "args": ENCODE, "fallback_args": ENCODE,
                                            "duration": 3, "reason": "test", "from": "the full PC",
                                            "progress": "/d/9/progress", "result": "/d/9/result",
                                            "complete": "/d/9/complete", "fail": "/d/9/fail", "relay": "/d/9/source",
                                            **hub.job_extra})
                if p == "/d/9/progress":
                    hub.progress.append(json.loads(data)); return self.reply(200, {"cancel": False})
                if p == "/d/9/source/want":
                    hub.wanted += 1; return self.reply(202, {"ok": True})
                if p == "/d/9/complete":
                    b = json.loads(data)
                    ok = b["size"] == len(hub.upload) and b["sha256"] == hashlib.sha256(hub.upload).hexdigest()
                    hub.completed = b if ok else None
                    return self.reply(200 if ok else 409, {"ok": ok})
                if p == "/d/9/fail":
                    hub.failed = json.loads(data); return self.reply(200, {"ok": True})
                self.reply(404, {})

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer " + TOKEN:
                    return self.reply(401, {})
                if self.path == "/d/9/source":
                    raw = open(hub.src, "rb").read()
                    start = int((self.headers.get("Range") or "bytes=0-").split("=")[1].split("-")[0] or 0)
                    return self.reply(206 if start else 200, raw=raw[start:])
                if self.path == "/d/9/result":
                    return self.reply(200, {"received": len(hub.upload)})
                self.reply(404, {})

            def do_PUT(self):
                off = int(self.path.split("offset=")[1])
                data = self.body()
                if off != len(hub.upload):
                    return self.reply(409, {"received": len(hub.upload)})
                hub.upload += data
                self.reply(200, {"received": len(hub.upload)})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


@pytest.fixture
def helping(tmp_path, monkeypatch):
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")}, "review": {"port": free_port()},
                          "compress": {"pause_for_games": False, "keep_awake": False, "resume_after_sec": 0},
                          "worker": {"encoders": ["libx265"], "lend": False}})
    if "libx265" not in worker.find_encoders():
        pytest.skip("this ffmpeg has no libx265")
    monkeypatch.setattr(worker, "PROGRESS_SEC", 0)
    monkeypatch.setattr(worker, "IDLE_POLL_SEC", 0)
    src = tmp_path / "full pc" / "clip.mp4"
    src.parent.mkdir()
    make_video(src, seconds=3)
    hubs = []

    def start(job_extra):
        h = DestHub(job_extra, str(src))
        hubs.append(h)
        worker.enroll(h.url, "good-code", "helper")
        return h
    yield start, src
    for h in hubs:
        h.srv.shutdown()


@needs_ffmpeg
def test_helps_with_the_original_straight_from_the_other_pc(helping):
    start, src = helping
    L = lend.Lender(TOKEN, say=lambda *a: None, port=free_port())     # the full PC, lending its original
    assert L.start()
    try:
        url = f"http://127.0.0.1:{L.port}/lend/" + ticket_for(src)
        hub = start({"direct": {"url": url}})
        worker.main(once=True)
    finally:
        L.stop()
    assert hub.completed and hub.failed is None and hub.wanted == 0 and L.served == 1
    c = hub.completed["checks"]
    assert c["probe"]["streams"] and c["src_packets"] == c["out_packets"] == 75 and c["decode_rc"] == 0
    assert c["shift_ms"] is not None and c["shift_ms"] < 5
    assert src.exists() and not os.listdir(worker.scratch())         # the original untouched, scratch empty


@needs_ffmpeg
def test_through_the_hub_when_the_other_pc_cant_be_reached(helping):
    start, src = helping
    hub = start({"direct": {"url": f"http://127.0.0.1:{free_port()}/lend/x"}})   # nobody there
    worker.main(once=True)
    assert hub.completed and hub.wanted == 1 and hub.failed is None


@needs_ffmpeg
def test_its_own_file_is_read_from_its_disk(helping):
    start, src = helping
    hub = start({"local": True})
    worker.main(once=True)
    assert hub.completed and hub.wanted == 0 and src.exists()


@needs_ffmpeg
def test_its_own_file_changed_is_left_alone(helping):
    start, src = helping
    hub = start({"local": True, "size": 1})
    worker.main(once=True)
    assert hub.completed is None and hub.failed["changed"] is True


@needs_ffmpeg
@pytest.mark.parametrize("live", [True, False])
def test_a_copy_that_gets_too_big_is_given_up_and_never_sent(helping, monkeypatch, live):
    """While it encodes (at the video's own speed, so there is time to look) or, when it is over quickly, right after."""
    start, src = helping
    before, tries = src.read_bytes(), []
    run = worker.Worker.encode_with
    monkeypatch.setattr(worker.Worker, "encode_with", lambda self, job, *a: (tries.append(1), run(self, job, *a))[1])
    args = [x for a in ENCODE for x in ((["-re"] if live and a == "-i" else []) + [a])]
    if live:                                                          # written as it comes, not all at the end
        args = args[:-1] + ["-tune", "zerolatency", "-movflags", "+frag_every_frame", "-flush_packets", "1", args[-1]]
    hub = start({"local": True, "max_bytes": 1500, "args": args, "fallback_args": ENCODE})
    bad = []
    monkeypatch.setattr(worker.health.Health, "bad", lambda self, *a: bad.append(a))
    worker.main(once=True)
    assert not bad                                                    # says nothing about this computer
    assert hub.failed["error"].startswith("NotSmaller: ") and hub.completed is None and not hub.upload
    assert tries == [1]                                               # not once more on the CPU
    assert src.read_bytes() == before and not os.listdir(worker.scratch())
