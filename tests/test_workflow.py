"""Device import, filing photos, names, people and metadata."""
import json
import os
import sqlite3
import subprocess

import numpy as np
import pytest

from reelsift import config, devices, filing, names
from reelsift.util import catalog_db, find_tool, review_db
from conftest import make_video, needs_ffmpeg


def test_import_folder_copies_checks_and_resumes(lib, tmp_path):
    card = tmp_path / "card"; (card / "DCIM" / "100MEDIA").mkdir(parents=True); (card / "MISC").mkdir()
    a = os.urandom(5000); b = os.urandom(7000)
    (card / "DCIM" / "100MEDIA" / "DJI_0001.MP4").write_bytes(a)
    (card / "DCIM" / "100MEDIA" / "DJI_0002.JPG").write_bytes(b)
    (card / "MISC" / "settings.bin").write_bytes(b"x" * 10)
    config.cfg()["devices"]["import_to"] = str(tmp_path / "imports")
    assert devices.import_folder(str(card), "Drone", ["DCIM", "PRIVATE"], "card")
    dest = tmp_path / "imports" / "Drone"
    assert (dest / "DCIM" / "100MEDIA" / "DJI_0001.MP4").read_bytes() == a
    assert not (dest / "MISC").exists()                       # only the card folders asked for
    assert (card / "DCIM" / "100MEDIA" / "DJI_0002.JPG").read_bytes() == b   # the device is untouched
    m = json.loads((dest / devices.MANIFEST).read_text())
    assert m["files"] == 2 and m["failed"] == []
    # a second run copies nothing; a file that went wrong is copied again
    (dest / "DCIM" / "100MEDIA" / "DJI_0002.JPG").write_bytes(b"broken")
    assert devices._missing({"DCIM/100MEDIA/DJI_0002.JPG": len(b)}, str(dest)) == ["DCIM/100MEDIA/DJI_0002.JPG"]
    assert devices.import_folder(str(card), "Drone", ["DCIM"], "card")
    assert (dest / "DCIM" / "100MEDIA" / "DJI_0002.JPG").read_bytes() == b
    # the import folder is now a source
    assert str(tmp_path / "imports") in [config.expand(s) for s in config.sources()]


def test_import_refuses_to_copy_into_itself(lib, tmp_path):
    config.cfg()["devices"]["import_to"] = str(tmp_path / "src" / "imports")
    with pytest.raises(SystemExit):
        devices.import_folder(str(tmp_path / "src"), "Loop")


def test_bracket_sets():
    ph = lambda n, d="/c/DCIM": {"path": f"{d}/{n}"}
    shots = [ph("dji_fly_20241120_123526_435_1732502956667_aeb.jpg"), ph("dji_fly_20241120_123527_436_1732502956668_aeb.jpg"),
             ph("dji_fly_20241120_123528_437_1732502956669_aeb.jpg"), ph("dji_fly_20241120_133000_500_1_aeb.jpg"),
             ph("IMG_0001.jpg")]
    sets = filing.bracket_sets(shots)
    assert len(sets) == 1 and [os.path.basename(p["path"]).split("_")[4] for p in sets[0]] == ["435", "436", "437"]


def test_names_from_the_template(lib):
    c = config.cfg()["compress"]; c["name"] = "{yyyy}/{yyyy}-{mm}/{date}_{subject}_{people}_{what}_v{take}"
    job = dict(path="/x/PXL_20240714_1.mp4", day="2024-07-14",
               info=dict(subject="Hockey Game", what="Alex scores a goal!", people=["Alex", "Sam", "Jo", "Kim"]))
    assert filing.render(job).replace("\\", "/") == "2024/2024-07/2024-07-14_hockey-game_alex-sam-jo-and-more_alex-scores-a-goal_v1"
    assert filing.render(job, 2).endswith("_v2")
    bare = dict(path="/x/clip.mp4", day="2024-07-14", info={})
    assert filing.render(bare).replace("\\", "/") == "2024/2024-07/2024-07-14_v1"   # empty parts leave no __


def _people_db():
    con = sqlite3.connect(catalog_db())
    from reelsift import media
    media.schema(con); names.schema(con)
    e = np.ones(512, np.float16).tobytes()
    con.execute("INSERT INTO people(id, name, n_faces, n_files, cover) VALUES(1, NULL, 2, 2, NULL)")
    con.executemany("INSERT INTO faces(id, key, idx, score, crop, emb, person) VALUES(?,?,0,0.9,'c.jpg',?,1)",
                    [(1, "k1", e), (2, "k2", e)])
    con.commit(); con.close()


def test_people_naming(lib):
    _people_db()
    assert names.listing()[0]["name"] is None
    names.set_name(1, "Alex")
    assert names.names_for("k1") == ["Alex"]
    names.not_this(2)                       # face 2 is not Alex
    assert names.names_for("k2") == []
    con = sqlite3.connect(catalog_db())
    assert con.execute("SELECT person_name FROM face_not WHERE face=2").fetchone()[0] == "Alex"
    names.set_name(1, "")                   # a stranger: kept out of names
    assert names.names_for("k1") == []


@needs_ffmpeg
def test_photos_are_filed_whole_with_names_and_index(lib):
    from reelsift import catalog, compress, review
    trip = lib / "src" / "Trip"
    subprocess.run([find_tool("ffmpeg"), "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x48", "-frames:v", "1",
                    str(trip / "IMG_20240714_101010.jpg")], check=True)
    make_video(trip / "real.mp4", 2)
    before = (trip / "IMG_20240714_101010.jpg").read_bytes()
    catalog.scan("src"); catalog.hash_sources(); catalog.classify()
    with sqlite3.connect(review_db()) as rc:
        review.rdb().close()
        for n in ("IMG_20240714_101010.jpg", "real.mp4"):
            rc.execute("INSERT INTO review_files VALUES(?, 'keep', NULL, 'you', 'g', 'now')", (str(trip / n),))
    config.cfg()["compress"]["name"] = "{yyyy}/{date}_{stem}_v{take}"
    log = compress.logdb(); jobs = compress.todo(log)
    assert sorted(j["kind"] for j in jobs) == ["photo", "video"]
    for j in jobs:
        compress.do_job(j, log)
    rows = log.execute("SELECT src, out, status, meta FROM done").fetchall()
    assert {r[2] for r in rows} == {"copied", "done"} or {r[2] for r in rows} == {"copied"}
    photo = next(r for r in rows if r[0].endswith(".jpg"))
    try:
        from PIL import Image
        with Image.open(photo[1]) as a, Image.open(photo[0]) as b:          # the picture itself is never re-encoded
            assert a.size == b.size and a.tobytes() == b.tobytes()
    except ImportError:                                                     # no Pillow: without ExifTool nothing is added
        if not find_tool("exiftool"):
            assert open(photo[1], "rb").read() == open(photo[0], "rb").read()
    assert os.path.getsize(photo[1]) >= os.path.getsize(photo[0])            # never shrunk (metadata may be added)
    assert os.path.basename(photo[1]).endswith("_IMG_20240714_101010_v1.jpg")
    assert json.loads(photo[3])["original"] == photo[0]
    assert compress.todo(log) == []                                            # done is done
    assert (trip / "IMG_20240714_101010.jpg").read_bytes() == before            # the original is untouched
    p = filing.write_index(compress.staging(), log.execute("SELECT out, meta FROM done"))
    lines = [json.loads(x) for x in open(p, encoding="utf-8")]
    assert len(lines) == 2 and all(not os.path.isabs(x["file"]) for x in lines)


@needs_ffmpeg
@pytest.mark.skipif(not find_tool("exiftool"), reason="exiftool not installed")
def test_metadata_written_into_the_file(lib, tmp_path):
    p = str(tmp_path / "a.jpg")
    subprocess.run([find_tool("ffmpeg"), "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=32x32", "-frames:v", "1", p], check=True)
    rec = dict(original="C:/phone/a.jpg", people=["Alex", "Zoë"], title="Hockey", description="Two kids.\nOn ice.",
               tags=["hockey", "ice"], speech="Go Alex go", subject="hockey", what="alex scores")
    assert filing.write_metadata(p, rec)
    out = json.loads(subprocess.run([find_tool("exiftool"), "-j", "-XMP:all", p], capture_output=True).stdout)[0]
    assert out["PersonInImage"] == ["Alex", "Zoë"] and out["Title"] == "Hockey"
    assert "Said: Go Alex go" in out["Description"] and "\n" not in out["Description"]


def test_phone_app_upload(lib, monkeypatch):
    """The phone app sends files over Wi-Fi: they land in the import folder, are never written over, and stay put."""
    import io
    from reelsift import devices
    imp = lib / "imports"
    monkeypatch.setitem(config.cfg()["devices"], "import_to", str(imp))
    files = [{"rel": "DCIM/Camera/a.mp4", "size": 5}, {"rel": "DCIM/Camera/b.jpg", "size": 3}]
    assert devices.upload_needed("My phone", files) == ["DCIM/Camera/a.mp4", "DCIM/Camera/b.jpg"]
    out = devices.receive_upload("My phone", "DCIM/Camera/a.mp4", 5, 1_700_000_000_000, io.BytesIO(b"hello"))
    assert open(out, "rb").read() == b"hello" and abs(os.path.getmtime(out) - 1_700_000_000) < 2
    assert devices.upload_needed("My phone", files) == ["DCIM/Camera/b.jpg"]
    # same name, other file: the first keeps its place, the new one gets " (2)", and is then known as here
    out2 = devices.receive_upload("My phone", "DCIM/Camera/a.mp4", 3, None, io.BytesIO(b"new"))
    assert out2.endswith("a (2).mp4") and open(out, "rb").read() == b"hello"
    assert devices.upload_needed("My phone", [{"rel": "DCIM/Camera/a.mp4", "size": 3}]) == []
    # a cut-off upload leaves nothing behind
    with pytest.raises(IOError):
        devices.receive_upload("My phone", "DCIM/c.mp4", 10, None, io.BytesIO(b"short"))
    assert not any(n.startswith("c.mp4") for n in os.listdir(imp / "My phone" / "DCIM"))
    # only the chosen phone folders come in: never Documents or Music, where notes apps keep their files
    assert devices.upload_needed("My phone", [{"rel": "Documents/Vault/Attachments/x.jpg", "size": 1},
                                              {"rel": "Music/a.mp3", "size": 1}, {"rel": "Uploads/picked.jpg", "size": 1}]) == ["Uploads/picked.jpg"]
    with pytest.raises(ValueError):
        devices.receive_upload("My phone", "Documents/Vault/x.jpg", 1, None, io.BytesIO(b"x"))
    # a path can never climb out of the phone's folder
    p = devices.receive_upload("My phone", "DCIM/../../evil.txt", 1, None, io.BytesIO(b"x"))
    assert os.path.realpath(p).startswith(os.path.realpath(imp / "My phone"))
    # a phone also imported over USB keeps one folder: "Pixel-8" from the app finds "Pixel 8 4F2QA" from adb
    (imp / "Pixel 8 4F2QA").mkdir()
    assert "Pixel 8 4F2QA" in devices.receive_upload("Pixel-8", "DCIM/y.jpg", 1, None, io.BytesIO(b"y"))
