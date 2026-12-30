"""The worker never stops over a busy or missing hub: it retries, idles after many problems, and reports them."""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from reelsift import config, worker


class Hub:
    """Answers the lease with whatever `mode` says: slow (times out), 500, or 204 (no work)."""

    def __init__(self):
        self.mode, self.beats, self.leases = "slow", [], 0
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                if self.path.endswith("/heartbeat"):
                    hub.beats.append(body); code, out = 200, {"reelsift": "off"}
                else:
                    hub.leases += 1
                    if hub.mode == "slow":
                        time.sleep(1.5); code, out = 200, None
                    elif hub.mode == "500":
                        code, out = 500, {"detail": "busy"}
                    else:
                        code, out = 204, None
                data = json.dumps(out).encode() if out is not None else b""
                try:
                    self.send_response(code); self.send_header("Content-Length", str(len(data))); self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")}, "worker": {"auto_update": False}})
    (tmp_path / "work").mkdir()
    h = Hub()
    monkeypatch.setattr(worker, "load_key", lambda: {"hub": h.url, "token": "t", "name": "test"})
    monkeypatch.setattr(worker, "find_encoders", lambda: ["libx265"])
    monkeypatch.setattr(worker, "analyse_caps", lambda: None)
    monkeypatch.setattr(worker, "HEARTBEAT_SEC", 3600)
    yield h
    h.close()


def test_a_slow_or_missing_hub_is_an_answer_not_a_crash(hub):
    code, r = worker.Hub(hub.url, "t").call("POST", "/api/v1/worker/lease", timeout=0.3)
    assert code == 0 and "not reachable" in r["error"]
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    code, r = worker.Hub(f"http://127.0.0.1:{port}", "t").call("POST", "/x", timeout=2)
    assert code == 0 and "not reachable" in r["error"]                   # nothing listening


def test_keeps_trying_then_idles_then_recovers(hub, monkeypatch):
    waits = []
    w = worker.Worker()
    real_call = w.hub.call
    monkeypatch.setattr(w.hub, "call", lambda m, p, body=None, timeout=60, **kw: real_call(m, p, body, timeout=0.3, **kw))
    monkeypatch.setattr(worker, "IDLE_AFTER", 4)

    def pause(sec):
        waits.append(sec)
        if len(waits) == 3:
            hub.mode = "500"                    # still failing, differently
        if len(waits) == 5:
            hub.mode = "ok"                     # the hub is back
        if len(waits) >= 6:
            w.stopping = True
    monkeypatch.setattr(w, "pause", pause)
    w.run()
    assert waits[:4] == [5, 10, 20, worker.IDLE_WAIT]                   # waits grow, then it idles
    assert waits[5] == worker.IDLE_POLL_SEC                             # and back to normal once it answers
    assert w.errors == 0 and w.problem == ""
    reported = [b["caps"].get("problem") for b in hub.beats]
    assert any(p and "1 problem in a row" in p and "timed out" in p for p in reported)
    assert any(p and "4 problems in a row" in p and "500" in p for p in reported)
    assert reported[-1] is None                                          # cleared once the hub answers again


def test_an_unexpected_error_does_not_end_the_worker(hub, monkeypatch):
    runs = []

    def run(self, once=False):
        runs.append(1)
        if len(runs) == 1:
            raise KeyError("surprise")
        self.stopping = True
    monkeypatch.setattr(worker.Worker, "run", run)
    monkeypatch.setattr(worker.Worker, "pause", lambda self, s: None)
    monkeypatch.setattr(worker, "find_tool", lambda name: "/bin/true")
    worker.main()
    assert len(runs) == 2                                                # it carried on after the surprise


def test_a_busy_hub_is_waited_for_quietly(hub, monkeypatch):
    """503 + Retry-After: wait as asked and ask again; it isn't a problem and doesn't fail the request."""
    answers = [503, 503, 200]
    calls = []

    def fake(self, method, path, body=None, data=None, headers=None, timeout=60):
        calls.append(time.time())
        code = answers.pop(0)
        return (code, {"retry_after": 1} if code == 503 else {"ok": True}, {"Retry-After": "1"})
    # on this Hub only: heartbeat threads left over from earlier tests use the class, and took these answers
    h = worker.Hub(hub.url, "t")
    h._call = fake.__get__(h)
    t = time.monotonic()
    code, r = h.call("POST", "/api/v1/worker/lease")
    assert code == 200 and r == {"ok": True} and len(calls) == 3
    assert time.monotonic() - t >= 1.9                                   # it waited as told, twice
    answers[:] = [503]
    code, _ = h.call("POST", "/x", wait_busy=False)
    assert code == 503                                                   # progress notes don't wait


def test_check_in_says_how_the_computer_is_doing(tmp_path):
    from reelsift import config, worker
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")}})
    t0 = __import__("time").time()
    c = worker.caps(["libx265"])
    assert __import__("time").time() - t0 < 5
    ld = c["load"]
    assert ld["ram_total"] > ld["ram_used"] > 0 and ld["disk_total"] >= ld["disk_free"] > 0
    assert 0 <= ld["cpu"] <= 100
    assert all(isinstance(v, (int, float)) for k, v in ld.items() if k not in ("drives", "mem"))   # numbers only
    assert set(ld["mem"]) <= {"used", "limit", "top", "handles"} and ld["mem"]["limit"] > 0
    for dr in ld.get("drives", []):                                         # and each drive: a name and sizes
        assert set(dr) <= {"name", "free", "total", "scratch"} and dr["total"] >= dr["free"] >= 0


def test_the_hub_says_whether_to_keep_the_computer_awake(hub, monkeypatch):
    w = worker.Worker()
    sent = []

    def call(m, p, body=None, **kw):
        sent.append(body)
        return 200, {"ok": True, "keep_awake": {"on": True, "after_min": 45}}
    monkeypatch.setattr(w.hub, "call", call)
    w.heartbeat()
    assert w.awake.hub == {"on": True, "after_min": 45, "always": False}
    assert sent[0]["caps"]["awake"] == "sleep allowed"
