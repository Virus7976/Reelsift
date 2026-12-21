import numpy as np

from reelsift import moments, review


def series(n, **over):
    S = {"t": np.arange(n) * 2.0, "luma": np.full(n, 120.0), "p5": np.full(n, 20.0), "p95": np.full(n, 220.0),
         "sharp": np.full(n, 200.0), "motion": np.full(n, 10.0), "loud": np.full(n, -20.0), "faces": np.full(n, 1.0),
         "good": np.full(n, 0.28), "dead_sim": np.full(n, 0.20)}
    S.update(over); return S


def test_good_clip_is_kept_whole():
    score, dead, s = moments.score_file(series(60), 120.0, 2.0)
    assert s["verdict"] == "keep" and not dead.any() and s["highlights"]


def test_pocket_footage_is_junk():
    n = 60
    S = series(n, p95=np.full(n, 10.0), faces=np.zeros(n), good=np.full(n, 0.18), dead_sim=np.full(n, 0.30))
    _, dead, s = moments.score_file(S, 120.0, 2.0)
    assert s["verdict"] == "junk" and dead.all()


def test_camera_left_running_is_trimmed():
    n = 150; dark = np.arange(n) >= 30   # 1 minute of good footage, then 4 minutes in a pocket
    S = series(n, p95=np.where(dark, 10.0, 220.0), faces=np.where(dark, 0.0, 1.0))
    _, _, s = moments.score_file(S, 300.0, 2.0)
    assert s["verdict"] == "trim" and s["cut_sec"] > 200
    c = dict(dur=300.0, cut=s["cut"], cut_sec=s["cut_sec"], verdict="trim", why="", save=1000, keep=s["keep"])
    review.retrim(c)
    assert c["verdict"] == "trim" and c["keep"][0][0] == 0.0 and c["keep"][0][1] < 70


def test_short_quiet_bits_are_not_cut():
    c = dict(dur=300.0, cut=[[100.0, 120.0]], cut_sec=20.0, verdict="trim", why="", save=1000, keep=[])
    review.retrim(c)
    assert c["verdict"] == "keep" and c["save"] == 0
