"""Copies are proven by reading them back; files already filed can be renamed to the current naming."""
import json
import os
import sqlite3

import pytest

from reelsift import compress, config, refile, util


def test_verified_copy_reads_the_copy_back(tmp_path):
    src = tmp_path / "a.bin"; src.write_bytes(os.urandom(300_000))
    dst = tmp_path / "out" / "a.bin"
    got = util.verified_copy(str(src), str(dst))
    assert dst.read_bytes() == src.read_bytes() and got == util.sha256_file(str(src))


def test_verified_copy_removes_a_bad_copy(tmp_path, monkeypatch):
    src = tmp_path / "a.bin"; src.write_bytes(os.urandom(100_000))
    dst = tmp_path / "out" / "a.bin"
    monkeypatch.setattr(util, "sha256_file", lambda p, chunk=0: "0" * 64)   # what comes back off the disk differs
    with pytest.raises(OSError, match="checksum"):
        util.verified_copy(str(src), str(dst))
    assert not dst.exists()


def test_copy_original_refuses_a_changed_original(tmp_path):
    config.set_for_tests({"library": {"workdir": str(tmp_path / "w")}, "compress": {"output": str(tmp_path / "o")}})
    src = tmp_path / "v.mov"; src.write_bytes(os.urandom(50_000))
    job = {"path": str(src), "sha": "not-the-checksum", "size": 50_000}
    with pytest.raises(RuntimeError, match="changed"):
        compress.copy_original(job, str(tmp_path / "stage" / "v.mp4"))
    job["sha"] = util.sha256_file(str(src))
    tmp, dst = compress.copy_original(job, str(tmp_path / "stage" / "v.mp4"))
    assert open(tmp, "rb").read() == src.read_bytes() and dst.endswith(".mov")


def library(tmp_path, name, described=True):
    out = tmp_path / "out"; work = tmp_path / "work"
    config.set_for_tests({"library": {"workdir": str(work)},
                          "compress": {"output": str(out), "name": name, "write_metadata": False},
                          "describe": {"enabled": True}})
    work.mkdir(parents=True, exist_ok=True)
    cat = sqlite3.connect(util.catalog_db())
    cat.execute("CREATE TABLE described(key TEXT PRIMARY KEY, data TEXT, people TEXT, model TEXT, at TEXT, error TEXT)")
    rows = [("s1", "D:/cam/2022-12-01/GX01.MP4", "camping", "setting up the tent"),
            ("s2", "D:/cam/2022-12-01/GX02.MP4", "nature", "a lake at dusk"),
            ("s3", "D:/cam/2022-12-01/GX03.MP4", "camping-trip", "cooking dinner")]
    con = compress.logdb()
    for sha, src, subject, what in rows:
        f = out / "2022" / "2022-12" / f"2022-12-01_{os.path.basename(src)[:-4]}.mp4"
        f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(os.urandom(1000))
        con.execute("INSERT INTO done(sha, src, out, status, meta) VALUES(?,?,?,?,?)",
                    (sha, src, str(f), "done", json.dumps({"date": "2022-12-01", "kind": "video", "original": src})))
        if described:
            cat.execute("INSERT INTO described VALUES(?,?,?,?,?,NULL)",
                        (sha, json.dumps({"subject": subject, "what": what}), "[]", "m", "t"))
    con.commit(); cat.commit(); cat.close()
    return out, con


def test_refile_plan_changes_nothing(tmp_path, capsys):
    out, con = library(tmp_path, "{yyyy}/{yyyy}-{mm}/{date}_{subject}_{what}_v{take}")
    before = sorted(p.name for p in out.rglob("*.mp4"))
    r = refile.run(plan=True)
    assert r["renamed"] == 3 and sorted(p.name for p in out.rglob("*.mp4")) == before
    assert "2022-12-01_camping_setting-up-the-tent_v1.mp4" in capsys.readouterr().out


def test_refile_renames_with_one_subject_per_shoot(tmp_path):
    out, con = library(tmp_path, "{yyyy}/{yyyy}-{mm}/{date}_{subject}_{what}_v{take}")
    # a file of someone else's already holds one of the names: it is never overwritten
    blocker = out / "2022" / "2022-12" / "2022-12-01_camping_a-lake-at-dusk_v1.mp4"; blocker.write_bytes(b"theirs")
    r = refile.run()
    names = sorted(p.name for p in out.rglob("*.mp4"))
    assert r["renamed"] == 3 and r["failed"] == 0
    assert names == ["2022-12-01_camping_a-lake-at-dusk_v1.mp4", "2022-12-01_camping_a-lake-at-dusk_v2.mp4",
                     "2022-12-01_camping_cooking-dinner_v1.mp4", "2022-12-01_camping_setting-up-the-tent_v1.mp4"]
    assert blocker.read_bytes() == b"theirs"
    outs = {o for (o,) in con.execute("SELECT out FROM done")}
    assert all(os.path.exists(o) for o in outs) and str(blocker) not in outs
    meta = json.loads(con.execute("SELECT meta FROM done WHERE sha='s2'").fetchone()[0])
    assert meta["subject"] == "camping" and meta["original"] == "D:/cam/2022-12-01/GX02.MP4"
    assert (out / "reelsift-index.jsonl").exists()
    assert refile.run()["renamed"] == 0                       # running it again changes nothing


def test_refile_waits_for_descriptions(tmp_path):
    out, con = library(tmp_path, "{yyyy}/{yyyy}-{mm}/{date}_{subject}_{what}_v{take}", described=False)
    r = refile.run()
    assert r["waiting"] == 3 and r["renamed"] == 0
