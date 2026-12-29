"""The tray icon's own process: the menu, the window's page, and never being in the worker's way."""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from reelsift import config, status, tray, watchdog

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")


@pytest.fixture
def work(tmp_path, monkeypatch):
    config.set_for_tests({"library": {"workdir": str(tmp_path)}})
    monkeypatch.setenv(tray.SIGNIN, "today")
    return tmp_path


@pytest.fixture
def now(work):
    n = status.Now()
    n.checked_in(200, state="available", name="Test PC")
    return n


def ask(url, method="GET", **headers):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method, headers=headers), timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def doings(v):
    return [what for what, _ in tray.menu(v) if what not in ("", "-")]


def test_the_menu_says_what_happens_and_what_it_does(now):
    m = tray.Model()
    assert doings(m.look()) == ["window", "web", "pause", "hide"]
    now.job("own", "a.mp4"); now.progress(30, "encode")
    items = tray.menu(m.look())
    assert items[0] == ("", "Compressing, 30%") and ("", "This computer's own video") in items
    assert ("pause", "Pause after this job") in items           # and not: stop it now
    now.clear(); now.switches(True, False)
    assert "resume" in doings(m.look())
    v = status.view(now.d, running=False)
    assert "start" in doings(v) and "pause" not in doings(v)


def test_pause_shows_at_once_and_until_the_worker_says_so(now, monkeypatch):
    ran = []
    monkeypatch.setattr(tray, "_run", lambda *a: ran.append(a) or type("R", (), {"returncode": 0, "stderr": ""}))
    m = tray.Model()
    m.do("pause")
    assert m.look()["asked"] == "Pausing …" and "pause" not in doings(m.look())
    now.switches(True, False)
    assert "asked" not in m.look()
    end = time.time() + 5
    while not ran and time.time() < end:
        time.sleep(0.01)
    assert ran == [("worker", "pause")]
    now.switches(True, True)
    m._do("resume")
    assert ran[1:] == [("worker", "editing", "off"), ("worker", "resume")]


def test_a_restart_or_waking_up_is_no_alarm(now, monkeypatch):
    m = tray.Model()
    monkeypatch.setattr(status, "_running", lambda d: False)
    assert m.look()["title"] == "Starting again"
    m.away_since = time.monotonic() - tray.GRACE - 1
    assert m.look()["state"] == "attention"
    monkeypatch.setattr(status, "_running", lambda d: True)
    now.d["at"] = time.time() - 8 * 3600                        # the computer slept all night
    status._write(now.d)
    assert m.look()["state"] == "idle"
    for _ in range(tray.STALE_LOOKS):
        v = m.look()
    assert v["title"] == "The worker isn't answering"


def test_the_window_only_answers_with_its_key(now, monkeypatch):
    m, did = tray.Model(), []
    monkeypatch.setattr(m, "do", did.append)
    w = tray.Window(m)
    assert w.srv.server_address[0] == "127.0.0.1"
    code, page = ask(w.url)
    assert code == 200 and b"Closing this window doesn't stop any work" in page
    assert json.loads(ask(w.url + "now")[1])["state"] == "idle"
    assert ask(w.url + "attention.png")[1].startswith(b"\x89PNG")
    base = f"http://127.0.0.1:{w.port}/"
    for url in (base, base + "now", base + "wrong/now", base + "wrong/do/pause", w.url + "nothing", w.url + "../x.png"):
        assert ask(url)[0] == 404
    assert ask(w.url + "now", Host="evil.example")[0] == 404    # a website that points its name at this computer
    assert ask(base + "wrong/do/pause", "POST")[0] == 404 and ask(w.url + "do/hide", "POST")[0] == 404
    assert not did
    assert ask(w.url + "do/pause", "POST")[0] == 200 and did == ["pause"]
    w.srv.shutdown()


def test_hidden_until_the_next_sign_in(work, monkeypatch):
    started = []
    monkeypatch.setattr(tray, "possible", lambda: "")
    monkeypatch.setattr(tray, "_start", lambda: started.append(1))

    def go():
        tray.start()
        for t in threading.enumerate():
            if t is not threading.current_thread() and "_start" in t.name:
                t.join(5)
        time.sleep(0.05)
        return len(started)
    assert go() == 1
    tray.hide()
    assert go() == 1                        # the worker restarts: still hidden
    monkeypatch.setenv(tray.SIGNIN, "tomorrow")
    assert go() == 2
    config.set_for_tests({"library": {"workdir": str(work)}, "worker": {"tray": False}})
    assert go() == 2


def test_without_a_desktop_or_with_trouble_the_worker_goes_on(work, monkeypatch):
    assert tray.possible()                  # tests: switched off
    tray.start(); tray.run(); tray.ask_quit()
    monkeypatch.setattr(tray, "possible", lambda: 1 / 0)
    tray.start()
    monkeypatch.setattr(tray, "possible", lambda: "")
    monkeypatch.setattr("reelsift.app._spawn", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(tray.shutil, "which", lambda n: None)
    tray._start()                           # couldn't even be started
    assert "couldn't start the icon" in (work / "tray.log").read_text()


def test_an_icon_that_cant_be_drawn_lets_go(work, monkeypatch):
    name = "reelsift.tray_windows" if sys.platform == "win32" else "reelsift.tray_linux"
    monkeypatch.setattr(tray, "possible", lambda: "")
    monkeypatch.setitem(sys.modules, name, None)            # its library is missing
    tray.run()
    assert "no icon" in (work / "tray.log").read_text() and not tray._pid()


def test_the_watchdog_starts_it_and_makes_way_for_updates(work, monkeypatch):
    did = []
    monkeypatch.setattr(tray, "start", lambda: did.append("start"))
    monkeypatch.setattr(tray, "ask_quit", lambda: did.append("quit"))
    monkeypatch.setattr("reelsift.selfupdate.stop_others", lambda: did.append("stop others") or [])
    monkeypatch.setattr("reelsift.selfupdate.apply", lambda v: did.append("install") or True)
    monkeypatch.setattr(watchdog.Watchdog, "run", lambda self: did.append("run") or 0)
    monkeypatch.setattr(watchdog, "send_outbox", lambda *a: 0)
    watchdog.main()
    assert did == ["start", "run"]
    did.clear()
    assert watchdog.Watchdog(cmd=["x"]).update("9.9.9") == watchdog.RESTART
    assert did == ["quit", "stop others", "install", "start"]


def _broken(how, monkeypatch):
    """The icon, failing in every way we can think of (with real processes where there is one)."""
    monkeypatch.setattr(tray, "possible", lambda: "")
    monkeypatch.setattr(tray.shutil, "which", lambda n: None)
    code = {"crashes at once": "import os; os.abort()", "ends with an error": "raise SystemExit(3)",
            "hangs": "import time; time.sleep(30)"}.get(how)
    if code:
        monkeypatch.setattr("reelsift.app._cmd", lambda *a: [sys.executable, "-c", code])
    elif how == "code doesn't load":
        import reelsift
        monkeypatch.delattr(reelsift, "tray")
        monkeypatch.setitem(sys.modules, "reelsift.tray", None)
    elif how == "can't be started":
        monkeypatch.setattr("reelsift.app._cmd", lambda *a: ["/nonexistent/python"])
    elif how == "starting it hangs":
        monkeypatch.setattr(tray, "_start", lambda: time.sleep(30))
    elif how == "raises":
        monkeypatch.setattr(tray, "start", lambda: 1 / 0)
        monkeypatch.setattr(tray, "ask_quit", lambda: 1 / 0)


BROKEN = ["crashes at once", "ends with an error", "hangs", "code doesn't load", "can't be started",
          "starting it hangs", "raises"]


@pytest.fixture
def processes(monkeypatch):
    """Stops whatever the broken icons left running."""
    import subprocess
    made, real = [], subprocess.Popen

    def popen(*a, **k):
        p = real(*a, **k); made.append(p); return p
    monkeypatch.setattr("reelsift.app.subprocess.Popen", popen)
    yield made
    for p in made:
        if p.poll() is None:
            p.kill()
        p.wait(10)


@pytest.mark.parametrize("how", BROKEN)
def test_a_broken_icon_never_stops_or_delays_the_worker(work, monkeypatch, processes, how):
    """The real watchdog with a real child: it starts at once, is started again after a crash, and ends cleanly."""
    runs = work / "runs"
    child = (f"import os, time; f = open({str(runs)!r}, 'a'); f.write(repr(time.time()) + chr(10)); f.close(); "
             f"os._exit(1 if len(open({str(runs)!r}).readlines()) < 2 else 0)")
    monkeypatch.setattr(watchdog, "child_cmd", lambda: [sys.executable, "-c", child])
    monkeypatch.setattr(watchdog.Watchdog.__init__, "__defaults__", (None, (0,), time.time, time.sleep))
    monkeypatch.setattr(watchdog, "send_outbox", lambda *a: 0)
    _broken(how, monkeypatch)
    began = time.time()
    watchdog.main()
    times = [float(x) for x in runs.read_text().split()]
    assert len(times) == 2                                  # crashed once, started again, then stopped cleanly
    assert times[0] - began < 10 and time.time() - began < 20


@pytest.mark.parametrize("how", BROKEN)
def test_a_broken_icon_never_stops_an_update(work, monkeypatch, processes, how):
    did = []
    monkeypatch.setattr("reelsift.selfupdate.stop_others", lambda: did.append("stop others") or [])
    monkeypatch.setattr("reelsift.selfupdate.apply", lambda v: did.append("install") or True)
    _broken(how, monkeypatch)
    began = time.time()
    assert watchdog.Watchdog(cmd=["x"]).update("9.9.9") == watchdog.RESTART
    assert did == ["stop others", "install"] and time.time() - began < 10


def test_an_icon_that_wont_leave_holds_an_update_up_for_seconds_only(work, monkeypatch):
    monkeypatch.setattr(tray, "_pid", lambda: 12345)        # there, and deaf
    began = time.time()
    tray.ask_quit(wait=1)
    assert 0.9 < time.time() - began < 5


@pytest.mark.parametrize("state", list(tray.COLOURS))
@pytest.mark.parametrize("size", [16, 20, 32])
def test_the_picture(state, size):
    import io
    from PIL import Image
    im = Image.open(io.BytesIO(tray.png(state, size))).convert("RGBA")
    assert im.size == (size, size) and im.tobytes() == tray.rgba(state, size)
    assert im.getpixel((0, 0))[3] < 80 and im.getpixel((size // 2, 1))[3] == 255
    assert max(min(p[:3]) for p in [im.getpixel((x, y)) for x in range(size) for y in range(size)]) > 240
    r, g, b = tray.COLOURS[state]
    assert not (r > 150 and g < 90)                         # no red


# ---------- each system's own part ----------
@linux
def test_linux_answers_the_desktop(now):
    pytest.importorskip("jeepney")
    from jeepney import DBusAddress, HeaderFields, Parser, new_method_call
    from reelsift import tray_linux as tl

    class Conn:
        def __init__(self): self.out = []
        def send(self, m, serial=None):                     # really written out and read back: the types must fit
            p = Parser(); p.add_data(m.serialise(serial or len(self.out) + 1)); self.out.append(p.get_next_message())
    m, did, c = tray.Model(), [], Conn()
    m.do = did.append
    icon = tl.Icon(m, c)

    def call(path, iface, member, sig=None, body=()):
        q = new_method_call(DBusAddress(path, "org.x", iface), member, sig, body)
        q.header.serial = 7; q.header.fields[HeaderFields.sender] = ":1.1"
        icon.answer(q)
        return c.out[-1].body
    props = call("/StatusNotifierItem", tl.PROPS, "GetAll", "s", (tl.ITEM,))[0]
    assert props["ToolTip"][1][2] == "Reelsift: Nothing to do right now" and props["Status"] == ("s", "Active")
    w, h, px = props["IconPixmap"][1][0]
    assert len(px) == w * h * 4
    assert "clicked" not in call("/MenuBar", tl.PROPS, "GetAll", "s", (tl.MENU,))[0]
    rev, (_, _, kids) = call("/MenuBar", tl.MENU, "GetLayout", "iias", (0, -1, []))
    by_text = {k[1][1]["label"][1]: k[1][0] for k in kids if "label" in k[1][1]}
    call("/MenuBar", tl.MENU, "Event", "isvu", (by_text["Show status"], "hovered", ("s", ""), 0))
    assert did == []
    call("/MenuBar", tl.MENU, "Event", "isvu", (by_text["Show status"], "clicked", ("s", ""), 0))
    call("/StatusNotifierItem", tl.ITEM, "Activate", "ii", (0, 0))
    assert did == ["window", "window"]
    call("/MenuBar", tl.MENU, "Event", "isvu", (by_text["Nothing to do right now"], "clicked", ("s", ""), 0))
    assert did.pop() == "window" and len(did) == 2
    # the menu changes under the pointer: "Pause work" is still that number, or nothing
    now.job("own", "a_b.mp4"); now.switches(True, False); icon.refresh()
    call("/MenuBar", tl.MENU, "Event", "isvu", (by_text["Pause work"], "clicked", ("s", ""), 0))
    assert did == ["window", "window"]
    assert call("/MenuBar", tl.MENU, "GetLayout", "iias", (0, -1, []))[0] == rev + 1
    call("/MenuBar", tl.MENU, "GetGroupProperties", "aias", ([], []))
    call("/MenuBar", tl.MENU, "Unheard")
    assert c.out[-1].header.message_type.name == "error"


@windows
def test_windows_makes_a_real_icon(now):
    import ctypes
    from reelsift import tray_windows as tw
    m, did = tray.Model(), []
    m.do = did.append
    icon = tw.Icon(m)
    print("added to the taskbar:", icon.added)              # False where nobody has a desktop
    for state in tray.COLOURS:
        assert tw.make_icon(state, 16) and tw.make_icon(state, 32)
    icon.message(icon.hwnd, tw.WM_ICON, 1, tw.WM_LBUTTONUP)
    assert did == ["window"]
    now.job("own", "\U0001f3d6" * 90 + ".mp4"); now.progress(3, "encode")
    icon.refresh()
    assert icon.shown[0] == "working" and len(icon.shown[1].encode("utf-16-le")) <= 254
    icon.message(icon.hwnd, icon.taskbar, 0, 0)             # Explorer started again
    (config.cfg() and open(status.wpath(tray.QUIT), "w")).close()
    msg = ctypes.wintypes.MSG()
    end = time.time() + 10
    while time.time() < end and tw.GetMessage(ctypes.byref(msg), None, 0, 0) > 0:
        tw.DispatchMessage(ctypes.byref(msg))
    assert time.time() < end and not os.path.exists(status.wpath(tray.QUIT))
