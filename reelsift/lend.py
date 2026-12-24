"""Lending (the hub's N9b): other workers on the home network fetch one original from this computer, so they can
compress it for a PC too full to do it all itself.

- A file is only served with a ticket the hub signed for it: its path, size and date, and how long the ticket lasts.
  The hub signs with the hash of this computer's key, which only the hub and this computer know.
- Only to addresses on the home network, only if the file hasn't changed since the hub looked, and read-only.
- On Windows, other computers can only reach it once a firewall rule lets them in. `reelsift lan allow` adds one
  narrow rule (Reelsift's ports, home network, Private networks only) after one admin prompt; it checks first, so
  it never asks twice.
- When the hub asks (another worker couldn't reach this one), the file is uploaded to the hub instead.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import cfg
from .util import NO_WINDOW, WINDOWS, lan_ip

RULE = "Reelsift (home network)"
MAX_AT_ONCE = 3                 # files served at the same time
PIECE = 1024 ** 2


def page_port() -> int:
    return int(cfg()["review"]["port"])


def lend_port() -> int:
    """The worker serves originals on the page's port + 1 (8771 by default)."""
    return page_port() + 1


# ---------- tickets ----------
def _key(token: str) -> bytes:
    return hashlib.sha256(token.encode()).hexdigest().encode()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_ticket(token: str, path: str, size: int, mtime: float, until: float) -> str:
    """What the hub makes (here for the tests and for symmetry): body.signature."""
    body = _b64(json.dumps({"path": path, "size": int(size), "mtime": float(mtime), "until": float(until)},
                           separators=(",", ":"), sort_keys=True).encode())
    return body + "." + hmac.new(_key(token), body.encode(), hashlib.sha256).hexdigest()


def read_ticket(token: str, ticket: str, now: float | None = None) -> tuple[dict | None, str]:
    """(what it allows, '') or (None, why not)."""
    try:
        body, sig = ticket.split(".", 1)
    except ValueError:
        return None, "not a ticket"
    good = hmac.new(_key(token), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(good, sig):
        return None, "not signed by the hub"
    try:
        t = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None, "not a ticket"
    if not isinstance(t, dict) or not isinstance(t.get("path"), str):
        return None, "not a ticket"
    if float(t.get("until") or 0) < (now if now is not None else time.time()):
        return None, "the ticket ran out"
    return t, ""


def still_same(t: dict) -> tuple[bool, str]:
    """The file the ticket names is there, unchanged since the hub looked."""
    try:
        st = os.stat(t["path"])
    except OSError:
        return False, "the file isn't there any more"
    if not os.path.isfile(t["path"]):
        return False, "not a file"
    if st.st_size != int(t.get("size") or -1) or abs(st.st_mtime - float(t.get("mtime") or 0)) > 2:
        return False, "the file changed"
    return True, ""


def home_address(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_loopback or a.is_link_local


# ---------- the server ----------
class Lender:
    """Serves ticketed originals on lend_port() while the worker runs."""

    def __init__(self, token: str, say=print, port: int | None = None):
        self.token, self.say = token, say
        self.port = port or lend_port()
        self.server = None
        self.error = ""
        self.serving = 0
        self.served = 0
        self.lock = threading.Lock()

    def start(self) -> bool:
        lender = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "reelsift-lend"

            def log_message(self, *a):          # quiet: the worker's log says what matters
                pass

            def do_GET(self):  # noqa: N802
                lender.handle(self)

            do_HEAD = do_GET

        try:
            self.server = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)
        except OSError as e:
            self.error = f"port {self.port}: {e}"
            self.say(f"can't lend files to other computers ({self.error})")
            return False
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return True

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def status(self) -> dict:
        return {"port": self.port, "ip": lan_ip(), "up": self.server is not None, "rule": rule_there(),
                **({"error": self.error} if self.error else {})}

    def handle(self, h: BaseHTTPRequestHandler) -> None:
        def no(code, why):
            body = json.dumps({"error": why}).encode()
            h.send_response(code)
            h.send_header("Content-Type", "application/json")
            h.send_header("Content-Length", str(len(body)))
            h.end_headers()
            if h.command != "HEAD":
                h.wfile.write(body)

        if not home_address(h.client_address[0]):
            return no(403, "home network only")
        if h.path == "/lend/hello":
            return no(200, "") if False else self._hello(h)
        if not h.path.startswith("/lend/"):
            return no(404, "nothing here")
        t, why = read_ticket(self.token, h.path[len("/lend/"):])
        if not t:
            return no(403, why)
        ok, why = still_same(t)
        if not ok:
            return no(410, why)
        with self.lock:
            if self.serving >= MAX_AT_ONCE:
                return no(503, "busy")
            self.serving += 1
        try:
            self._send(h, t["path"], int(t["size"]))
        finally:
            with self.lock:
                self.serving -= 1

    def _hello(self, h) -> None:
        body = b'{"reelsift": "lend"}'
        h.send_response(200)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        if h.command != "HEAD":
            h.wfile.write(body)

    def _send(self, h, path: str, size: int) -> None:
        start = 0
        rng = h.headers.get("Range") or ""
        if rng.startswith("bytes=") and rng[6:].split("-")[0].isdigit():
            start = min(int(rng[6:].split("-")[0]), size)
        h.send_response(206 if start else 200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Content-Length", str(size - start))
        h.send_header("Accept-Ranges", "bytes")
        if start:
            h.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
        h.end_headers()
        if h.command == "HEAD":
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = size - start
                while left > 0:
                    b = f.read(min(PIECE, left))
                    if not b:
                        break
                    h.wfile.write(b)
                    left -= len(b)
            if not start:
                self.served += 1
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                                # the other computer went away: it resumes or tries again


# ---------- the Windows firewall rule ----------
def _netsh(*args, timeout=30) -> subprocess.CompletedProcess:
    return subprocess.run(["netsh", "advfirewall", "firewall", *args], capture_output=True, text=True,
                          errors="replace", timeout=timeout, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)


def rule_there() -> bool | None:
    """True/False on Windows; None elsewhere (no rule needed)."""
    if not WINDOWS:
        return None
    try:
        r = _netsh("show", "rule", f"name={RULE}")
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and RULE in (r.stdout or "")


def rule_args() -> str:
    """netsh's arguments for the rule: Reelsift's two ports, from the home network, on Private networks."""
    return (f'advfirewall firewall add rule name="{RULE}" dir=in action=allow protocol=TCP '
            f"localport={page_port()},{lend_port()} remoteip=localsubnet profile=private")


def allow(ask=True) -> tuple[bool, str]:
    """Add the rule (one Windows admin prompt). Returns (there now, what happened)."""
    if not WINDOWS:
        return True, "No rule is needed on this computer."
    if rule_there():
        return True, "Other computers on the home network can already reach Reelsift here."
    if not ask:
        return False, "Not allowed yet."
    ps = f"Start-Process -FilePath netsh -ArgumentList '{rule_args()}' -Verb RunAs -Wait -WindowStyle Hidden"
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                       timeout=600, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"Couldn't ask Windows: {e}"
    if rule_there():
        return True, "Done: other computers on the home network can reach Reelsift here."
    return False, "Windows didn't add it (the prompt was closed, or this account can't approve it)."
