"""What the hub is told about transfers and the graphics card, and what a crash leaves behind (#80)."""
import os

from reelsift import lend, worker
from tests.test_lend import TOKEN, free_port, helping, needs_ffmpeg, ticket_for  # noqa: F401


def test_the_busiest_part_of_the_card_counts():
    n = worker.gpu_numbers("6, 2048, 4096, 100, 18")
    assert (n["gpu"], n["gpu_general"], n["gpu_enc"], n["gpu_dec"]) == (100, 6, 100, 18)
    assert (n["gpu_mem_used"], n["gpu_mem_total"]) == (2048 * 2 ** 20, 4096 * 2 ** 20)
    old = worker.gpu_numbers("30, 100, 200, [N/A], [N/A]")
    assert old["gpu"] == 30 and "gpu_enc" not in old
    assert worker.gpu_numbers("[N/A], [N/A], [N/A], [N/A], [N/A]") == {} == worker.gpu_numbers("")


def test_pace():
    t = [100.0]
    p = worker.Pace(1000, "pc", clock=lambda: t[0])
    assert p.at(0) == {"done": 0, "size": 1000, "rate": None, "from": "pc"}
    t[0] += 10
    assert p.at(100)["rate"] == 10
    for _ in range(10):                             # it got faster: only the last half minute counts
        t[0] += 10
        last = p.at(p.points[-1][1] + 80)
    assert last["rate"] == 8 and p.pct(900) == 90 and p.pct(1000) == 99
    assert p.at(0)["rate"] is None                  # started over
    assert worker.Pace(0).pct(0) == 0


@needs_ffmpeg
def test_transfers_are_reported(helping):  # noqa: F811
    start, src = helping
    L = lend.Lender(TOKEN, say=lambda *a: None, port=free_port())
    assert L.start()
    try:
        hub = start({"direct": {"url": f"http://127.0.0.1:{L.port}/lend/" + ticket_for(src)}})
        worker.main(once=True)
    finally:
        L.stop()
    down = [p for p in hub.progress if p["phase"] == "download"]
    up = [p for p in hub.progress if p["phase"] == "upload"]
    assert down and down[-1]["move"]["done"] == src.stat().st_size == down[-1]["move"]["size"] and down[-1]["percent"] == 99
    assert down[-1]["move"]["from"] == "pc"
    assert up and up[-1]["move"]["done"] == up[-1]["move"]["size"] == len(hub.upload)
    assert set(hub.completed["checks"]["times"]) == {"download", "encode", "check"}
    assert all("move" not in p for p in hub.progress if p["phase"] == "encode")


@needs_ffmpeg
def test_waiting_for_a_busy_computer_is_reported(helping, monkeypatch):  # noqa: F811
    start, src = helping
    L = lend.Lender(TOKEN, say=lambda *a: None, port=free_port())
    assert L.start()
    L.serving = lend.MAX_AT_ONCE                    # it is sending to three others

    def wait(headers):
        L.serving = 0
        return 0
    monkeypatch.setattr(worker, "busy_wait", wait)
    try:
        hub = start({"direct": {"url": f"http://127.0.0.1:{L.port}/lend/" + ticket_for(src)}})
        worker.main(once=True)
    finally:
        L.stop()
    waits = [p for p in hub.progress if p["phase"] == "download (waiting)"]
    assert waits and waits[0]["move"]["waiting"] is True and hub.completed


def test_what_a_crash_left_is_removed_and_nothing_else(tmp_path):
    ours = ["D12-in.mp4", "D12-out.mp4", "77-in.MOV", "77-out.mkv", "a5-9.jpg"]
    others = ["L12-out.mp4", "holiday.mp4", "12-in-paris.mp4", "D12-in.mp4.bak", "in.mp4", "2024-12.mp4", "notes.txt"]
    for n in ours + others:
        (tmp_path / n).write_bytes(b"x" * 10)
    (tmp_path / "D13-in.mp4").mkdir()               # a folder with such a name stays
    assert worker.clear_scratch(str(tmp_path)) == 10 * len(ours)
    assert sorted(os.listdir(tmp_path)) == sorted(others + ["D13-in.mp4"])
    assert worker.clear_scratch(str(tmp_path / "missing")) == 0
