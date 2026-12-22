"""Work between files (the local AI) waits while a game runs, and until it has been closed for a while."""
from reelsift import compress, config


def test_waits_until_the_game_has_been_closed_long_enough(monkeypatch, tmp_path):
    config.set_for_tests({"library": {"workdir": str(tmp_path)}, "compress": {"resume_after_sec": 10}})
    clock = [0.0]
    playing = iter([True, True, True, False, True, False, False, False, False])   # closed, reopened, closed for good
    monkeypatch.setattr(compress, "running_game", lambda: "Minecraft" if next(playing, False) else None)
    monkeypatch.setattr(compress.time, "time", lambda: clock[0])
    monkeypatch.setattr(compress.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    said = []
    compress.wait_for_games(said.append)
    assert said == ["paused: Minecraft is running", "game closed - going on"]
    assert clock[0] >= 30          # it did not go on the moment the game first closed


def test_no_game_no_wait(monkeypatch, tmp_path):
    config.set_for_tests({"library": {"workdir": str(tmp_path)}})
    monkeypatch.setattr(compress, "running_game", lambda: None)
    said = []
    compress.wait_for_games(said.append)
    assert said == []


def test_pausing_can_be_turned_off(monkeypatch, tmp_path):
    config.set_for_tests({"library": {"workdir": str(tmp_path)}, "compress": {"pause_for_games": False}})
    monkeypatch.setattr(compress, "running_game", lambda: "Minecraft")
    compress.wait_for_games(lambda m: (_ for _ in ()).throw(AssertionError(m)))
