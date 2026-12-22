"""Compression keeps what matters: 10-bit / HDR, every audio track and channel, extra tracks, and doesn't re-encode
video that is already compressed."""
import os
import subprocess

import pytest

from reelsift import compress, config
from reelsift.util import find_tool

from conftest import needs_ffmpeg


def ff(*args):
    subprocess.run([find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def setup(tmp_path, **over):
    c = {"output": str(tmp_path / "out"), "video_codec": "libx265", "preset": "ultrafast",
         "pause_for_games": False, "keep_awake": False}
    c.update(over)
    config.set_for_tests({"library": {"workdir": str(tmp_path / "work")}, "compress": c})


def job(path, keep=None):
    return {"path": str(path), "keep": keep, "size": os.path.getsize(path), "sha": "x", "day": "2024-07-14"}


def run(tmp_path, src, keep=None):
    j = job(src, keep)
    tmp, sdur, odur = compress.encode(j, str(tmp_path / "stage" / "out.mp4"))
    return compress.streams(tmp), tmp


def hlg_clip(path, seconds=2):
    """A 10-bit HLG clip, like a 4K iPhone video (smaller)."""
    ff("-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:duration={seconds}", "-f", "lavfi", "-i",
       f"sine=duration={seconds}", "-vf",
       "format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc",
       "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error", "-c:a", "aac", "-shortest", str(path))


@needs_ffmpeg
def test_ten_bit_hdr_stays_ten_bit_with_colour(tmp_path):
    setup(tmp_path, max_long_side=320, max_short_side=180)   # force a re-encode (it needs shrinking)
    src = tmp_path / "hlg.mov"; hlg_clip(src)
    info = compress.streams(str(src))
    assert compress.is_ten_bit(info["video"]) and compress.copy_reason(job(src), info) is None
    out, _ = run(tmp_path, src)
    v = out["video"]
    assert v["pix_fmt"] == "yuv420p10le" and v["width"] == 320
    assert v["color_transfer"] == "arib-std-b67" and v["color_primaries"] == "bt2020"


@needs_ffmpeg
def test_ten_bit_options(tmp_path):
    src = tmp_path / "hlg.mov"; hlg_clip(src)
    setup(tmp_path, max_long_side=320, max_short_side=180, ten_bit="8bit")
    out, _ = run(tmp_path, src)
    assert out["video"]["pix_fmt"] == "yuv420p"
    setup(tmp_path, max_long_side=320, max_short_side=180, ten_bit="copy")
    assert "10-bit" in compress.copy_reason(job(src), compress.streams(str(src)))
    setup(tmp_path, max_long_side=320, max_short_side=180, video_codec="libx264")   # H.264 can't keep 10 bits
    assert "can't keep 10 bits" in compress.copy_reason(job(src), compress.streams(str(src)))


@needs_ffmpeg
def test_already_compressed_is_copied_not_reencoded(tmp_path):
    setup(tmp_path)
    src = tmp_path / "small.mp4"
    ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=1", "-c:v", "libx265", "-preset", "ultrafast",
       "-x265-params", "log-level=error:crf=40", str(src))
    assert compress.bits_per_pixel(compress.streams(str(src))) < 0.1
    assert "already hevc" in compress.copy_reason(job(src), compress.streams(str(src)))
    setup(tmp_path, max_long_side=320, max_short_side=180)     # too big for the limits: shrink it after all
    assert compress.copy_reason(job(src), compress.streams(str(src))) is None
    setup(tmp_path)
    assert compress.copy_reason(job(src, keep=[[0, 0.8]]), compress.streams(str(src))) is None   # a cut needs an encode


@needs_ffmpeg
def test_big_hevc_from_a_camera_is_still_compressed(tmp_path):
    """Action cameras and phones record HEVC at a high bitrate: that is worth shrinking, so it is not copied."""
    setup(tmp_path)
    src = tmp_path / "camera.mp4"
    ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=1", "-c:v", "libx265", "-preset", "ultrafast",
       "-x265-params", "log-level=error:crf=4", str(src))
    info = compress.streams(str(src))
    assert compress.bits_per_pixel(info) > 0.1
    assert compress.copy_reason(job(src), info) is None
    setup(tmp_path, copy_max_bpp=50)                           # a looser limit copies it after all
    assert "already hevc" in compress.copy_reason(job(src), info)


def test_bits_per_pixel_without_a_stream_bitrate():
    """MKV and WebM give no per-stream bitrate: the file's own size and length are used instead."""
    info = {"video": {"width": 1920, "height": 1080, "avg_frame_rate": "60000/1001"}, "size": 750_000_000, "duration": 100}
    assert abs(compress.bits_per_pixel(info) - 60e6 / (1920 * 1080 * 59.94)) < 1e-3
    assert compress.bits_per_pixel({"video": {"width": 1920, "height": 1080}}) is None


@needs_ffmpeg
def test_every_audio_track_and_channel_kept(tmp_path):
    setup(tmp_path)
    src = tmp_path / "surround.mov"
    ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=2",
       "-f", "lavfi", "-i", "sine=duration=2", "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
       "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast",
       "-c:a:0", "aac", "-ac:a:0", "6", "-c:a:1", "pcm_s16le", "-ac:a:1", "2", "-shortest", str(src))
    out, _ = run(tmp_path, src)
    a = out["audio"]
    assert [x["channels"] for x in a] == [6, 2]
    assert [x["codec_name"] for x in a] == ["aac", "aac"]          # AAC copied, PCM (not allowed in .mp4) re-encoded
    # a cut keeps both tracks too
    out, _ = run(tmp_path, src, keep=[[0, 0.8], [1.2, 2]])
    assert [x["channels"] for x in out["audio"]] == [6, 2]


@needs_ffmpeg
def test_stereo_mixdown_when_asked(tmp_path):
    setup(tmp_path, audio_channels=2)
    src = tmp_path / "surround.mp4"
    ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=1", "-f", "lavfi", "-i", "sine=duration=1",
       "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-ac", "6", "-shortest", str(src))
    out, _ = run(tmp_path, src)
    assert out["audio"][0]["channels"] == 2


@needs_ffmpeg
def test_data_tracks_dont_break_an_encode(tmp_path):
    setup(tmp_path)
    src = tmp_path / "timecode.mov"     # a timecode track, like many cameras write
    ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=2", "-c:v", "libx264", "-preset", "ultrafast",
       "-timecode", "01:00:00:00", str(src))
    assert compress.streams(str(src))["data"]
    out, _ = run(tmp_path, src)
    assert abs(out["duration"] - 2) < 0.5


def tag(path, key):
    r = subprocess.run([find_tool("ffprobe"), "-v", "error", "-show_entries", f"format_tags={key}", "-of",
                        "default=nw=1:nk=1", path], capture_output=True, text=True)
    return r.stdout.strip()


@needs_ffmpeg
def test_original_note_has_no_full_path_by_default(tmp_path):
    src = tmp_path / "Private Folder" / "clip.mp4"; src.parent.mkdir()
    ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=1", "-c:v", "libx264", "-preset", "ultrafast", str(src))
    setup(tmp_path)
    _, tmp = run(tmp_path, src)
    assert tag(tmp, "comment") == "Original: clip.mp4"
    setup(tmp_path, original_note="none")
    _, tmp = run(tmp_path, src)
    assert "Original" not in tag(tmp, "comment")


def test_hardware_encoders_use_their_own_quality(tmp_path):
    setup(tmp_path)
    assert compress.quality_for("hevc_nvenc") == 28 and compress.quality_for("hevc_qsv") == 28
    assert compress.quality_for("libx265") == 24
    args = compress.quality_args("hevc_nvenc", 28)
    assert args[args.index("-cq") + 1] == "28" and "-spatial-aq" in args
    assert compress.family("hevc_nvenc") == "hevc" and compress.family("libsvtav1") == "av1"


def test_xmp_record_follows_original_note(tmp_path):
    from reelsift import filing
    rec = {"file": "/stage/2024/x.mp4", "original": "/home/someone/Private/x.mov", "merged_from": ["/a/b/1.jpg", "/a/b/2.jpg"],
           "date": "2024-07-14"}
    setup(tmp_path)
    e = filing.embedded(rec)
    assert e["original"] == "x.mov" and e["merged_from"] == ["1.jpg", "2.jpg"] and "file" not in e
    setup(tmp_path, original_note="none")
    assert "original" not in filing.embedded(rec)
    setup(tmp_path, original_note="path")
    assert filing.embedded(rec)["original"] == rec["original"]
