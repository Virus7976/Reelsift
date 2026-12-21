import json
import os
import sqlite3
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import numpy as np
import pytest

from reelsift import catalog, config, review, tidy
from reelsift.util import catalog_db, review_db
from conftest import make_video, needs_ffmpeg


def buckets():
    con = sqlite3.connect(catalog_db())
    return {os.path.basename(p): (b, why) for p, b, why in con.execute("SELECT path, bucket, reason FROM files WHERE side='src'")}


def index():
    catalog.scan("src"); catalog.scan("arc"); catalog.hash_sources(); catalog.hash_archive(); catalog.classify()


def test_config_defaults_and_merge(tmp_path):
    c = config.set_for_tests({"compress": {"crf": 30}, "library": {"workdir": str(tmp_path)}})
    assert c["compress"]["crf"] == 30 and c["compress"]["preset"] == "medium"
    assert c["repeats"]["same_look"] == 0.95
    assert 'sources = ["/a/b"]' in config.starter(["/a/b"])


def test_scan_and_sort(lib):
    index(); b = buckets()
    assert b["already.jpg"][0] == "archived"
    assert b["thing.bin"][0] == "junk" and b["setup.exe"][0] == "junk"
    dup = [b["clip.mp4"][0], b["clip copy.mp4"][0]]
    assert sorted(dup) == ["duplicate", "keep"]
    assert b["clip copy.mp4"][0] == "duplicate"   # "copy" in the name loses
    assert b["notes.txt"][0] == "keep"


def test_rescan_reads_only_changes(lib):
    index()
    con = sqlite3.connect(catalog_db())
    before = dict(con.execute("SELECT path, sha256 FROM files"))
    (lib / "src" / "Trip" / "notes.txt").write_bytes(os.urandom(80_000))
    index()
    after = dict(sqlite3.connect(catalog_db()).execute("SELECT path, sha256 FROM files"))
    changed = [p for p in after if after[p] != before.get(p)]
    assert [os.path.basename(p) for p in changed] == ["notes.txt"]


def test_own_rules_win(lib):
    config.cfg()["rules"]["keep"] = [{"pattern": r"/cache/", "reason": "mine"}]
    catalog._JUNK_CACHE = None
    index()
    assert buckets()["thing.bin"] == ("keep", "mine")


def test_review_decide_and_summary(lib):
    index()
    review.DATA = review.Data()
    gid = next(g for g in review.DATA.groups if g.endswith("Trip"))
    review.decide(gid, "delete")
    rows = dict(sqlite3.connect(review_db()).execute("SELECT path, action FROM review_files"))
    assert set(rows.values()) == {"delete"} and len(rows) >= 2
    s = review.summary()
    assert s["decided"] == 1 and {b["bucket"] for b in s["bulk"]} == {"archived", "duplicate", "junk"}
    review.decide(gid, "undo")
    assert not sqlite3.connect(review_db()).execute("SELECT count(*) FROM review_files").fetchone()[0]


def test_logreg_learns():
    rng = np.random.default_rng(0); X = rng.normal(size=(200, 5)); y = (X[:, 0] > 0).astype(float)
    p = review.logreg(X, y, np.ones(200))(X)
    assert ((p > 0.5) == (y == 1)).mean() > 0.9


def test_http_hello_and_key(lib):
    index(); review.DATA = review.Data(); review.PHONE_KEY = "secretkey"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), review.H); port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        hello = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hello"))
        assert hello["app"] == "reelsift"
        s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/summary"))   # this computer: no key needed
        assert "repeats" in s
        h = review.H.__new__(review.H)
        h.client_address = ("192.168.1.20", 5000); h.headers = {"Cookie": ""}
        assert not h.allowed({}) and h.allowed({"k": "secretkey"})
        h.headers = {"Cookie": "a=1; rk=secretkey"}
        assert h.allowed({})
    finally:
        srv.shutdown(); review.PHONE_KEY = None


def test_tidy_moves_and_undoes(lib, tmp_path):
    index()
    con = sqlite3.connect(review_db()) if os.path.exists(review_db()) else None
    review.DATA = review.Data()
    with sqlite3.connect(review_db()) as rc:
        rc.execute("INSERT OR REPLACE INTO review_bulk VALUES('junk', 1, 'now')")
        rc.execute("INSERT OR REPLACE INTO review_bulk VALUES('archived', 1, 'now')")
    names = {os.path.basename(p) for p, _, _ in tidy.plan()}
    assert names == {"thing.bin", "setup.exe", "already.jpg"}
    tidy.run(str(tmp_path / "holding"), apply=True)
    assert not (lib / "src" / "cache" / "thing.bin").exists()
    tidy.undo()
    assert (lib / "src" / "cache" / "thing.bin").exists() and (lib / "src" / "Trip" / "already.jpg").exists()


@needs_ffmpeg
def test_compress_kept_video(lib):
    from reelsift import compress
    make_video(lib / "src" / "Trip" / "real.mp4", 3)
    index()
    with sqlite3.connect(review_db()) as rc:
        review.rdb().close()
        rc.execute("INSERT INTO review_files VALUES(?, 'keep', NULL, 'you', 'g', 'now')", (str(lib / "src" / "Trip" / "real.mp4"),))
    log = compress.logdb(); jobs = compress.todo(log)
    assert [os.path.basename(j["path"]) for j in jobs] == ["real.mp4"]
    dst = compress.out_path(jobs[0]); tmp, sdur, odur = compress.encode(jobs[0], dst)
    assert abs(sdur - odur) < 0.5 and os.path.getsize(tmp) > 0
    assert dst.startswith(compress.staging())
