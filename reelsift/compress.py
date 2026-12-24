"""Compress the videos you chose to keep, and file the photos. Never touches a source file.

Each video is encoded on this computer (the staging folder), checked, and then copied to your output folder by a
background copier that waits whenever the output is unreachable (a NAS that drops out, an unplugged drive).
Runs until stopped and picks up new choices as you make them. Pauses while a game runs and goes on a few
minutes after it closes. One copy at a time; safe to stop and start again: nothing finished is redone.

  reelsift compress           run until stopped
  reelsift compress --once    stop when nothing is left
  reelsift compress --plan    list what would be done
Stop it cleanly: create a file named STOP in the workdir (it finishes the current video first).
"""
from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time

from .config import cfg, expand
from .util import (NO_WINDOW, WINDOWS, catalog_db, compress_db, day_of, find_tool, keep_awake, log, now, review_db,
                   sha256_file, verified_copy, wpath)


def say(*a):
    log(*a, file="compress.log")


def settings_tag():
    c = cfg()["compress"]
    return (f"{c['video_codec']} q{quality_for(c['video_codec'])} {c['preset']} fit{c['max_long_side']}x{c['max_short_side']} "
            f"10bit:{c['ten_bit']} audio:{'copy' if c['audio_copy'] else c['audio_codec']}")


def out_root(): return expand(cfg()["compress"]["output"])
def staging(): return expand(cfg()["compress"]["staging"]) or wpath("outbox")
def stop_file(): return wpath("STOP")


# ---- pause while someone is gaming
GAME_DIRS = ("/steamapps/common/", "/epic games/", "/riot games/", "/xboxgames/", "/battle.net/", "/ea games/",
             "/ubisoft game launcher/games/", "/gog galaxy/games/", "/origin games/", "/rockstar games/", "/minecraft",
             "/heroic/", "/lutris/", "/steam/steamapps/")
GAME_SKIP = ("/steamworks shared/", "crashhandler", "launcher", "helper", "webhelper", "overlay")
MINECRAFT_JAVA_DIRS = ("/polyfrost/", "/.minecraft/", "modrinth", "prismlauncher", "curseforge", "lunarclient", "feather", "multimc", "atlauncher")


def running_game() -> str | None:
    """Name of a running game, or None: a full-screen game (Windows), anything run from a game library, a Minecraft
    Java process, or a program from your `pause_processes` list."""
    c = cfg()["compress"]
    if WINDOWS:
        try:
            import ctypes
            st = ctypes.c_int(0); ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(st))
            if st.value == 3:   # QUNS_RUNNING_D3D_FULL_SCREEN
                return "a full-screen game"
        except Exception:
            pass
    try:
        import psutil
    except ImportError:
        return None
    extra = [x.lower() for x in c.get("pause_processes", [])]
    for p in psutil.process_iter(["name", "exe"]):
        try:
            exe = (p.info.get("exe") or "").replace("\\", "/").lower(); name = (p.info.get("name") or "").lower()
        except Exception:
            continue
        if extra and any(x in exe or x == name for x in extra):
            return p.info.get("name")
        if any(d in exe for d in GAME_DIRS) and not any(s in exe for s in GAME_SKIP):
            return p.info.get("name")
        if name in ("java", "javaw", "java.exe", "javaw.exe") and any(d in exe for d in MINECRAFT_JAVA_DIRS):
            return "Minecraft"
    return None


def set_priority(proc):
    try:
        import psutil
        p = psutil.Process(proc.pid); level = cfg()["compress"]["priority"]
        if WINDOWS:
            p.nice({"idle": psutil.IDLE_PRIORITY_CLASS, "below_normal": psutil.BELOW_NORMAL_PRIORITY_CLASS}.get(level, psutil.NORMAL_PRIORITY_CLASS))
        else:
            p.nice({"idle": 19, "below_normal": 10}.get(level, 0))
    except Exception:
        pass


def wait_for_games(tell=None) -> None:
    """Block while a game runs, and until it has been closed for `resume_after_sec`. For work between files (the
    local AI in `describe`), which can't be frozen mid-way like ffmpeg."""
    if not cfg()["compress"]["pause_for_games"]:
        return
    tell = tell or say
    g = running_game()
    if not g:
        return
    tell(f"paused: {g} is running")
    after = cfg()["compress"]["resume_after_sec"]; clear_since = None
    while True:
        if running_game():
            clear_since = None
        else:
            clear_since = clear_since or time.time()
            if time.time() - clear_since >= after:
                tell("game closed - going on"); return
        time.sleep(5)


def run_polite(cmd):
    """Run ffmpeg at low priority; freeze it while a game runs and continue a few minutes after the game closes."""
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    set_priority(p)
    errs = []
    threading.Thread(target=lambda: errs.append(p.stderr.read().decode("utf-8", "replace")), daemon=True).start()
    paused = False; clear_since = None; pause = cfg()["compress"]["pause_for_games"]; after = cfg()["compress"]["resume_after_sec"]
    try:
        import psutil
        ps = psutil.Process(p.pid)
    except Exception:
        ps = None; pause = False
    while p.poll() is None:
        g = running_game() if pause else None
        if g:
            clear_since = None
            if not paused:
                ps.suspend(); paused = True; say(f"paused: {g} is running")
        elif paused:
            clear_since = clear_since or time.time()
            if time.time() - clear_since >= after:
                ps.resume(); paused = False; say("game closed - compressing again")
        time.sleep(5)
    for _ in range(20):
        if errs:
            break
        time.sleep(0.1)
    return p.returncode, (errs[0] if errs else "")


def logdb():
    con = sqlite3.connect(compress_db(), timeout=60); con.execute("PRAGMA journal_mode=WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS done(sha TEXT PRIMARY KEY, src TEXT, out TEXT, status TEXT, src_size INT, out_size INT,
                   src_dur REAL, out_dur REAL, keep TEXT, settings TEXT, started TEXT, finished TEXT, secs REAL, err TEXT)""")
    if "meta" not in {r[1] for r in con.execute("PRAGMA table_info(done)")}:
        con.execute("ALTER TABLE done ADD COLUMN meta TEXT")   # what was written into the file (see filing.py)
    return con


def probe(p):
    r = subprocess.run([find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "json", p],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    try:
        j = json.loads(r.stdout)
        return float(j["format"].get("duration") or 0), any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    except Exception:
        return 0.0, False


def streams(p) -> dict:
    """What is inside a file: duration, the first real video stream, every audio stream, and data streams."""
    r = subprocess.run([find_tool("ffprobe"), "-v", "error", "-show_entries",
                        "format=duration,size:stream=index,codec_type,codec_name,codec_tag_string,width,height,pix_fmt,"
                        "avg_frame_rate,r_frame_rate,bit_rate,"
                        "color_primaries,color_transfer,color_space,color_range,channels:stream_disposition=attached_pic",
                        "-of", "json", p], capture_output=True, text=True, creationflags=NO_WINDOW)
    try:
        j = json.loads(r.stdout)
    except Exception:
        j = {}
    ss = j.get("streams", [])
    vids = [x for x in ss if x.get("codec_type") == "video" and not (x.get("disposition") or {}).get("attached_pic")]
    fmt = j.get("format") or {}
    return {"duration": float(fmt.get("duration") or 0), "size": int(fmt.get("size") or 0), "video": vids[0] if vids else None,
            "audio": [x for x in ss if x.get("codec_type") == "audio"],
            "data": [x for x in ss if x.get("codec_type") == "data"]}


HDR_TRANSFERS = ("smpte2084", "arib-std-b67")   # HDR10 / Dolby Vision base layer, and HLG (iPhone)


def is_ten_bit(v: dict | None) -> bool:
    """10-bit (or more) or HDR video: squeezing it into 8 bits causes banding and washed-out colour."""
    if not v:
        return False
    pf = v.get("pix_fmt") or ""
    return bool(re.search(r"(p010|p012|p016|10|12|16)(le|be)?$", pf)) or v.get("color_transfer") in HDR_TRANSFERS


def family(codec: str) -> str:
    """hevc_nvenc / libx265 -> hevc, libsvtav1 / av1_nvenc -> av1, libx264 / h264_qsv -> h264."""
    c = codec.lower()
    if "265" in c or "hevc" in c:
        return "hevc"
    if "av1" in c:
        return "av1"
    if "264" in c or "h264" in c:
        return "h264"
    return c


HARDWARE = ("nvenc", "qsv", "amf", "videotoolbox", "vaapi")


def is_hardware(vcodec: str) -> bool:
    return any(h in vcodec for h in HARDWARE)


def needs_resize(v: dict | None) -> bool:
    c = cfg()["compress"]
    if not v or not v.get("width") or not v.get("height"):
        return False
    w, h = int(v["width"]), int(v["height"])
    return max(w, h) > int(c["max_long_side"]) or min(w, h) > int(c["max_short_side"])


def fps(v: dict) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        n, _, d = (v.get(key) or "").partition("/")
        try:
            f = float(n) / float(d or 1)
        except (ValueError, ZeroDivisionError):
            continue
        if 0 < f < 1000:
            return f
    return 0.0


def bits_per_pixel(info: dict) -> float | None:
    """Video bits per pixel per frame: how hard a file is already compressed. Camera HEVC is around 0.3-0.5,
    x265 at CRF 24 around 0.05. None when it can't be worked out."""
    v = info.get("video") or {}
    w, h, f = int(v.get("width") or 0), int(v.get("height") or 0), fps(v)
    rate = float(v.get("bit_rate") or 0)
    if not rate and info.get("size") and info.get("duration"):
        rate = info["size"] * 8 / info["duration"]      # no per-stream figure (MKV, WebM): the whole file, audio included
    if not (w and h and f and rate):
        return None
    return rate / (w * h * f)


def copy_reason(job, info: dict) -> str | None:
    """Why this video should be copied as it is instead of compressed, or None to compress it."""
    c = cfg()["compress"]; v = info.get("video")
    if job.get("keep"):
        return None                                     # a trim always needs an encode
    if v and (v.get("codec_name") or "").lower() in [x.lower() for x in c["copy_if_already"]] and not needs_resize(v):
        bpp = bits_per_pixel(info); limit = float(c["copy_max_bpp"])
        if bpp is not None and bpp <= limit:
            return (f"already {v['codec_name']} at {v.get('width')}x{v.get('height')}, {bpp:.3f} bits per pixel: "
                    f"compressing again would only lose quality")
    if is_ten_bit(v):
        if c["ten_bit"] == "copy":
            return "10-bit / HDR video, kept as it is (ten_bit = \"copy\")"
        if c["ten_bit"] == "keep" and family(c["video_codec"]) not in ("hevc", "av1"):
            return f"10-bit / HDR video and {c['video_codec']} can't keep 10 bits: kept as it is"
    return None


def todo(log_con):
    """What you (or the automatic copy handling) chose to keep, one per recording, not done yet. Your own choices first.
    Videos are compressed; photos are copied as they are; bracketed shots can be merged (see filing.py)."""
    from . import filing
    if not os.path.exists(review_db()):
        return []
    C = cfg()["compress"]
    kinds = ("video", "photo") if C["photos"] == "copy" else ("video",)
    rc = sqlite3.connect(f"file:{review_db()}?mode=ro", uri=True, timeout=60)
    rows = rc.execute("SELECT path, action, trim, source FROM review_files WHERE action IN ('keep','trim','best')").fetchall(); rc.close()
    cc = sqlite3.connect(f"file:{catalog_db()}?mode=ro", uri=True, timeout=300)
    files = {p.lower(): (sha, size, mt, kind) for p, sha, size, mt, kind in cc.execute(
        "SELECT path, sha256, size, mtime, kind FROM files WHERE side='src' AND present=1 AND kind IN ('video','photo')")}
    has_media = cc.execute("SELECT 1 FROM sqlite_master WHERE name='media'").fetchone()
    created = dict(cc.execute("SELECT key, created FROM media WHERE key NOT LIKE 'arc:%'")) if has_media else {}
    gps = {k: (la, lo) for k, la, lo in cc.execute("SELECT key, gps_lat, gps_lon FROM media WHERE gps_lat IS NOT NULL")} if has_media else {}
    dur = dict(cc.execute("SELECT key, duration FROM media WHERE duration IS NOT NULL")) if has_media else {}
    done = {s for (s,) in log_con.execute("SELECT sha FROM done WHERE status IN ('done','copied','merged')")}
    out, seen, photos = [], set(), []
    for p, a, trim, src in sorted(rows, key=lambda r: (r[3] != "you", r[0].lower())):
        v = files.get(p.lower())
        if not v or not v[0] or v[3] not in kinds or v[0] in seen or not os.path.exists(p):
            continue
        seen.add(v[0])
        job = dict(path=p, sha=v[0], size=v[1], kind=v[3], day=day_of(created.get(v[0]), v[2]) or "0000-00-00",
                   keep=json.loads(trim) if (v[3] == "video" and a in ("trim", "best") and trim) else None,
                   gps=gps.get(v[0]), duration=dur.get(v[0]))
        (photos if v[3] == "photo" else out).append(job)
    # Bracketed shots: one merged image instead of the separate exposures.
    if C["merge_brackets"]:
        for group in filing.bracket_sets(photos):
            ids = {id(j) for j in group}
            photos = [j for j in photos if id(j) not in ids]
            first = group[len(group) // 2]
            out.append(dict(first, kind="hdr", sha="hdr:" + "+".join(j["sha"][:16] for j in group),
                            members=[j["path"] for j in group], member_shas=[j["sha"] for j in group],
                            size=sum(j["size"] for j in group)))
    out += photos
    out = [j for j in out if j["sha"] not in done]
    # Names that use the description wait until `reelsift describe` has looked at the file.
    if filing.uses_description() and cfg()["describe"]["enabled"]:
        from . import describe as dsc
        ready = [j for j in out if dsc.ready(j["sha"] if j["kind"] != "hdr" else j["member_shas"][len(j["member_shas"]) // 2], cc)]
        filing.log_wait(len(out) - len(ready)); out = ready
    from . import describe as dsc
    for j in out:
        j["info"] = dsc.info(j["sha"] if j["kind"] != "hdr" else j["member_shas"][len(j["member_shas"]) // 2], cc)
    cc.close()
    shoot_subjects(out)
    return out


def shoot_subjects(jobs: list[dict]) -> None:
    """One subject per shoot (same day, same folder), so a day of footage files together under one name."""
    if not cfg()["describe"].get("subject_per_shoot", True):
        return
    from . import subjects
    pick = subjects.per_shoot(jobs)
    for j in jobs:
        s = pick.get(subjects.shoot_of(j))
        if s and j.get("info") is not None:
            j["info"]["subject"] = s


def quality_for(vcodec: str):
    """`crf` is for software encoders; hardware encoders use `hw_crf`: the same number gives them bigger files."""
    c = cfg()["compress"]
    return c["hw_crf"] if is_hardware(vcodec) and c.get("hw_crf") not in (None, "") else c["crf"]


def quality_args(vcodec: str, crf) -> list[str]:
    """`crf` means "quality, lower is better" for every encoder; each hardware encoder spells it differently."""
    q = str(crf)
    if "nvenc" in vcodec:
        # adaptive quantisation and look-ahead: clearly better detail at the same size, at almost no speed cost
        return ["-rc", "vbr", "-cq", q, "-b:v", "0", "-spatial-aq", "1", "-temporal-aq", "1", "-rc-lookahead", "32"]
    if "qsv" in vcodec:
        return ["-global_quality", q]
    if "amf" in vcodec:
        return ["-rc", "cqp", "-qp_i", q, "-qp_p", q]
    if "videotoolbox" in vcodec:   # 0-100, higher is better
        return ["-q:v", str(max(1, min(100, round(100 - 2 * float(crf)))))]
    if "vaapi" in vcodec:
        return ["-qp", q]
    return ["-crf", q]


def rel_name(job, take=1):
    from . import filing
    return filing.render(job, take)


def out_ext(job):
    return {"video": ".mp4", "hdr": ".tif"}.get(job.get("kind", "video"), os.path.splitext(job["path"])[1].lower())


def out_path(job):
    """A path under staging that is free both there and in the output folder. With {take} in the name the next take
    number is used (..._v2); without it, _2, _3 ... is added."""
    exts = {out_ext(job), os.path.splitext(job["path"])[1].lower()}
    taken = lambda r: any(os.path.exists(os.path.join(root, r + ext)) for root in (out_root(), staging()) for ext in exts)
    take = 1; rel = rel_name(job, take); base = rel; n = 2
    while taken(rel):
        if "{take}" in cfg()["compress"]["name"]:
            take += 1; rel = rel_name(job, take)
        else:
            rel = f"{base}_{n}"; n += 1
    return os.path.join(staging(), rel + out_ext(job))


MP4_AUDIO = ("aac", "mp3", "ac3", "eac3", "alac", "opus")   # can be copied into .mp4 as they are


def audio_args(info: dict, encode_all: bool) -> list[str]:
    """Every audio track is kept with all its channels. Copied when the .mp4 can hold it (no quality lost), otherwise
    re-encoded with enough bitrate for its channels (128k for stereo, more for surround)."""
    c = cfg()["compress"]; out = []
    base = int(re.sub(r"\D", "", str(c["audio_bitrate"])) or 128)
    for i, a in enumerate(info["audio"]):
        ch = int(c["audio_channels"] or 0) or int(a.get("channels") or 2)
        if not encode_all and c["audio_copy"] and (a.get("codec_name") or "") in MP4_AUDIO and not c["audio_channels"]:
            out += [f"-c:a:{i}", "copy"]
        else:
            out += [f"-c:a:{i}", c["audio_codec"], f"-b:a:{i}", f"{max(base, base * ch // 2)}k"]
            if c["audio_channels"]:
                out += [f"-ac:a:{i}", str(c["audio_channels"])]
    return out


def video_args(vcodec: str, v: dict | None) -> tuple[list[str], str]:
    """Encoder arguments and the pixel format to convert to. 10-bit and HDR sources stay 10-bit with their colour
    information (unless ten_bit = "8bit"); everything else is 8-bit 4:2:0 as before."""
    c = cfg()["compress"]
    from .config import DEFAULTS
    extra = list(c["extra_video_args"])
    default_extra = extra == DEFAULTS["compress"]["extra_video_args"]
    if vcodec != "libx265" and default_extra:
        extra = []   # the default extra arguments are x265 ones: only used with libx265 (your own are always used)
    ten = is_ten_bit(v) and c["ten_bit"] == "keep" and family(vcodec) in ("hevc", "av1")
    if ten:
        pix = "p010le" if is_hardware(vcodec) else "yuv420p10le"
        if vcodec == "libx265" and default_extra:
            extra = ["-profile:v", "main10", "-x265-params", "log-level=error"]
        elif family(vcodec) == "hevc" and "-profile:v" not in extra and "amf" not in vcodec:
            extra += ["-profile:v", "main10"]
    else:
        pix = "yuv420p"
    colour = []
    if v:
        for key, opt in (("color_primaries", "-color_primaries"), ("color_transfer", "-color_trc"),
                         ("color_space", "-colorspace"), ("color_range", "-color_range")):
            val = v.get(key)
            if val and val not in ("unknown", "reserved"):
                colour += [opt, val]   # newer ffmpeg carries these on the frames anyway; older ones need them here
    return ["-c:v", vcodec, *quality_args(vcodec, quality_for(vcodec)), "-preset", str(c["preset"]), *extra, *colour], pix


def original_note(src: str) -> list[str]:
    """What the "comment" tag says about where the file came from. The full path is only written when asked for:
    it leaks folder and user names into every copy you share."""
    mode = cfg()["compress"]["original_note"]
    if mode == "path":
        return ["-metadata", f"comment=Original: {src}"]
    if mode == "name":
        return ["-metadata", f"comment=Original: {os.path.basename(src)}"]
    return []


def encode(job, dst, info: dict | None = None):
    c = cfg()["compress"]; src = job["path"]; info = info or streams(src); dur = info["duration"]; v = info["video"]
    L, S = int(c["max_long_side"]), int(c["max_short_side"])
    venc, pix = video_args(c["video_codec"], v)
    vf = (f"scale=w='min(iw,if(gt(iw,ih),{L},{S}))':h='min(ih,if(gt(iw,ih),{S},{L}))'"
          f":force_original_aspect_ratio=decrease:force_divisible_by=2,format={pix}")
    meta = ["-map_metadata", "0", *original_note(src), "-movflags", "+faststart+use_metadata_tags"]
    keep = [r for r in (job["keep"] or []) if r[1] - r[0] > 0.5]
    na = len(info["audio"])
    if keep:
        # cuts: every audio track is cut with the picture (data tracks such as GoPro telemetry can't be cut: dropped)
        parts = []; fc = []
        for i, (a, b) in enumerate(keep):
            fc.append(f"[0:v:0]trim={a}:{b},setpts=PTS-STARTPTS,{vf}[v{i}]")
            for k in range(na):
                fc.append(f"[0:a:{k}]atrim={a}:{b},asetpts=PTS-STARTPTS[a{i}_{k}]")
            parts.append(f"[v{i}]" + "".join(f"[a{i}_{k}]" for k in range(na)))
        fc.append("".join(parts) + f"concat=n={len(keep)}:v=1:a={na}[v]" + "".join(f"[a{k}]" for k in range(na)))
        maps = ["-filter_complex", ";".join(fc), "-map", "[v]"] + [x for k in range(na) for x in ("-map", f"[a{k}]")]
        attempts = [maps + audio_args(info, encode_all=True)]; want = sum(b - a for a, b in keep)
    else:
        maps = ["-map", "0:v:0", "-map", "0:a?", "-vf", vf] + audio_args(info, encode_all=False)
        # data tracks (GoPro telemetry, timecode) are kept when the .mp4 can hold them; if it can't, ffmpeg refuses
        # at the start and the encode is tried again without them
        attempts = ([maps + ["-map", "0:d?", "-c:d", "copy", "-copy_unknown"]] if info["data"] else []) + [maps]
        want = dur
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".part.mp4"
    for n, m in enumerate(attempts):
        rc, err = run_polite([find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", src] + m + venc + meta + [tmp])
        if rc == 0 and os.path.exists(tmp):
            if n:
                say(f"data tracks dropped (the .mp4 can't hold them): {os.path.basename(src)}")
            break
        if os.path.exists(tmp):
            os.remove(tmp)
    else:
        raise RuntimeError((err or "ffmpeg failed").strip()[-400:])
    got = streams(tmp)["duration"]
    if want and abs(got - want) > max(1.5, 0.01 * want):
        os.remove(tmp); raise RuntimeError(f"length check failed: expected {want:.1f}s, got {got:.1f}s")
    return tmp, dur, got


def copy_original(job, dst):
    """The original, copied as it is into staging, read back and checked against its checksum."""
    dst = os.path.splitext(dst)[0] + os.path.splitext(job["path"])[1].lower()
    tmp = dst + ".part" + os.path.splitext(dst)[1]
    got = verified_copy(job["path"], tmp)
    if job.get("sha") and not str(job["sha"]).startswith("hdr:") and got != job["sha"]:
        os.remove(tmp); raise RuntimeError("the original changed since it was scanned (checksum differs): scan again")
    return tmp, dst


def staged_files():
    root = staging()
    return [p for p in glob.glob(os.path.join(root, "**", "*"), recursive=True)
            if os.path.isfile(p) and ".part." not in os.path.basename(p)]


def copier():
    """Moves finished files from staging to the output, waiting while it is unreachable. The staged copy is removed
    only after the copy has been read back off the output and its checksum matches (and it is only ever our own copy)."""
    con = sqlite3.connect(compress_db(), timeout=60); out = out_root()
    while True:
        moved = False
        for f in staged_files():
            if time.time() - os.path.getmtime(f) < 60:
                continue
            rel = os.path.relpath(f, staging()); dst = os.path.join(out, rel)
            try:
                if not os.path.isdir(out):   # NAS / drive not there right now: wait, keep compressing meanwhile
                    break
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                # Already there from an earlier run that stopped before tidying up? Only if it is the same bytes.
                if os.path.exists(dst) and not (os.path.getsize(dst) == os.path.getsize(f) and sha256_file(dst) == sha256_file(f)):
                    b, e = os.path.splitext(dst); n = 2
                    while os.path.exists(f"{b}_{n}{e}"):
                        n += 1
                    dst = f"{b}_{n}{e}"
                if not os.path.exists(dst):
                    tmp = dst + ".part" + os.path.splitext(dst)[1]
                    verified_copy(f, tmp)
                    os.replace(tmp, dst)
                con.execute("UPDATE done SET out=? WHERE out=?", (dst, f)); con.commit()
                os.remove(f); say(f"copied to output: {rel}"); moved = True
            except Exception as e:
                say(f"copy will retry {rel}: {str(e)[:200]}"); break
        if moved:
            write_index(con)
        time.sleep(30)


def write_index(con=None):
    from . import filing
    con = con or sqlite3.connect(compress_db(), timeout=60)
    try:
        filing.write_index(out_root(), con.execute("SELECT out, meta FROM done WHERE status IN ('done','copied','merged') ORDER BY out"))
    except OSError as e:
        say(f"could not write the index: {e}")


def staged_size():
    return sum(os.path.getsize(p) for p in staged_files())


_held: dict = {}             # lock file path -> the open file this process holds its lock through
_LOCK_AT = 1 << 20          # Windows: lock a byte far past the process id, so others can still read it


def _os_lock(f) -> bool:
    """Take the operating system's lock on an open file, without waiting. Held until the file is closed or this
    process ends (also by a crash), so a lock is never left behind."""
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(_LOCK_AT)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


class SingleInstance:
    """One of these per computer (compress, the hub worker, its watchdog): a second one finds the first and stops.
    The operating system's lock decides, in one step, so two started at the same moment can't both run. The file also
    holds the process id, for `reelsift worker status` and for a worker from before 1.3.7 that holds no lock."""
    def __init__(self, name: str = "compress"):
        self.path = wpath(f"{name}.lock")

    def _old_one_running(self) -> bool:
        try:
            import psutil
            pid = int(open(self.path).read().strip() or 0)
            if pid and pid != os.getpid() and psutil.pid_exists(pid):
                name = psutil.Process(pid).name().lower()
                return "python" in name or "reelsift" in name
        except Exception:  # noqa: BLE001 - no file, no psutil, process gone: nothing old is running
            pass
        return False

    def _still_there(self, f) -> bool:
        """The locked file is still the one at the path (the last holder may have removed it while letting go)."""
        if os.name == "nt":
            return True
        try:
            a, b = os.fstat(f.fileno()), os.stat(self.path)
            return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
        except OSError:
            return False

    def acquire(self, wait: float = 0.0) -> bool:
        """True when this process now runs alone. `wait`: seconds to keep trying (a restart hands over)."""
        if self.path in _held:
            return True
        end = time.time() + wait
        while True:
            f = open(self.path, "a+")
            if _os_lock(f) and self._still_there(f):
                break
            f.close()
            if time.time() >= end:
                return False
            time.sleep(0.2)
        if self._old_one_running():         # 1.3.6 or older wrote only its process id
            f.close()
            return False
        f.seek(0)
        f.truncate()
        f.write(str(os.getpid()))
        f.flush()
        _held[self.path] = f
        return True

    def release(self) -> None:
        """Let a new process take over (a restart after an update on Windows starts the new one first)."""
        f = _held.pop(self.path, None)
        try:
            if int(open(self.path).read().strip() or 0) == os.getpid():
                if f is not None:
                    f.seek(0)
                    f.truncate()
                    f.flush()
                if os.name != "nt" or f is None:
                    os.remove(self.path)
        except (OSError, ValueError):
            pass
        if f is not None:
            f.close()
            if os.name == "nt":
                try:
                    if not open(self.path).read().strip():
                        os.remove(self.path)
                except OSError:
                    pass


def do_job(job, log_con):
    """Make one output file in staging (compress, copy or merge), write its metadata, and log it."""
    c = cfg()["compress"]
    t0 = time.time(); started = now()
    try:
        from . import filing
        dst = out_path(job); sdur = odur = job.get("duration")
        if job["kind"] == "photo":
            filing.copy_photo(job["path"], dst); tmp = dst; osz = os.path.getsize(dst); status = "copied"
        elif job["kind"] == "hdr":
            tmp = dst + ".part.tif"; os.makedirs(os.path.dirname(dst), exist_ok=True)
            filing.merge_brackets(job["members"], tmp); osz = os.path.getsize(tmp); status = "merged"
        else:
            info = streams(job["path"]); why = copy_reason(job, info)
            if why:
                say(f"copying as it is: {os.path.basename(job['path'])}: {why}")
                tmp, dst = copy_original(job, dst); sdur = odur = info["duration"]; osz = job["size"]; status = "copied"
            else:
                tmp, sdur, odur = encode(job, dst, info); osz = os.path.getsize(tmp); status = "done"
                if not job["keep"] and osz >= float(c["copy_if_ratio_above"]) * job["size"]:
                    os.remove(tmp); tmp, dst = copy_original(job, dst); osz = job["size"]; status = "copied"
        if tmp != dst:
            os.replace(tmp, dst)
        rec = filing.meta_record(job, dst); filing.write_metadata(dst, rec)
        os.utime(dst, None)   # fresh time: the copier leaves it until the log row is written
        log_con.execute("INSERT OR REPLACE INTO done(sha, src, out, status, src_size, out_size, src_dur, out_dur, keep, settings, "
                        "started, finished, secs, err, meta) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (job["sha"], job["path"], dst, status, job["size"], osz, sdur, odur, json.dumps(job["keep"]), settings_tag(),
                         started, now(), round(time.time() - t0, 1), None, json.dumps(rec, ensure_ascii=False)))
        for ms in job.get("member_shas") or []:   # the separate exposures are done: they live on in the merge
            log_con.execute("INSERT OR REPLACE INTO done(sha, src, out, status, src_size, finished) VALUES(?,?,?,?,?,?)",
                            (ms, job["path"], dst, "merged", 0, now()))
        log_con.commit()
        say(f"{status}: {os.path.basename(job['path'])} {job['size'] / 1e6:.0f} MB -> {osz / 1e6:.0f} MB "
            f"({100 * osz / max(job['size'], 1):.0f}%) in {time.time() - t0:.0f}s")
    except Exception as e:
        log_con.execute("INSERT OR REPLACE INTO done(sha, src, status, src_size, keep, settings, started, finished, secs, err) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)", (job["sha"], job["path"], "failed", job["size"], json.dumps(job["keep"]),
                                                        settings_tag(), started, now(), round(time.time() - t0, 1), str(e)[:500]))
        log_con.commit(); say(f"FAILED: {job['path']}: {str(e)[:300]}")


def main(plan=False, once=False):
    if not find_tool("ffmpeg") or not find_tool("ffprobe"):
        raise SystemExit("ffmpeg and ffprobe are needed: https://ffmpeg.org/download.html (or: winget install ffmpeg / brew install ffmpeg / apt install ffmpeg)")
    c = cfg()["compress"]; log_con = logdb()
    for key, ok in (("ten_bit", ("keep", "copy", "8bit")), ("original_note", ("name", "path", "none"))):
        if c[key] not in ok:
            raise SystemExit(f"[compress] {key} = {c[key]!r}: use one of {', '.join(ok)}")
    if plan:
        jobs = todo(log_con)
        print(f"{len(jobs)} files to file ({sum(j['size'] for j in jobs) / 1e9:.1f} GB of originals) -> {out_root()}")
        for j in jobs[:30]:
            print("  ", rel_name(j), " <- ", j["path"], "(cut)" if j["keep"] else "")
        return
    if not SingleInstance().acquire():
        print("already running"); return
    for f in glob.glob(os.path.join(staging(), "**", "*.part.*"), recursive=True):
        try:
            os.remove(f)
        except OSError:
            pass
    out = out_root()
    if not os.path.isdir(out) and os.path.isdir(os.path.dirname(out.rstrip("\\/"))):
        os.makedirs(out, exist_ok=True)
    if not os.path.isdir(out):
        say(f"output folder {out} is not reachable yet - compressing anyway; files wait in {staging()}")
    threading.Thread(target=copier, daemon=True).start()
    if c["keep_awake"]:
        keep_awake(True)
    say(f"compress started ({settings_tag()}) -> {out_root()}")
    if os.path.exists(stop_file()):
        os.remove(stop_file())
    while True:
        jobs = todo(log_con)
        if not jobs:
            if once:
                say("nothing left"); return
            say(f"nothing to do right now; checking for new choices in {c['recheck_minutes']} min")
            for _ in range(int(c["recheck_minutes"]) * 6):
                if os.path.exists(stop_file()):
                    say("STOP found - stopping"); return
                time.sleep(10)
            continue
        say(f"{len(jobs)} files to do ({sum(j['size'] for j in jobs) / 1e9:.1f} GB of originals)")
        for job in jobs:
            if os.path.exists(stop_file()):
                say("STOP found - stopping"); return
            limit = float(c["staging_max_gb"]) * 1e9
            if staged_size() > limit:
                say("staging is full - waiting for the copier to catch up")
                while staged_size() > limit / 2:
                    time.sleep(60)
            do_job(job, log_con)
        if once:
            # let the copier finish what is staged
            while staged_files():
                time.sleep(10)
            return


if __name__ == "__main__":
    main("--plan" in sys.argv, "--once" in sys.argv)
