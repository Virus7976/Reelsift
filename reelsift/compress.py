"""Compress the videos you chose to keep. Never touches a source file.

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
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

from .config import cfg, expand
from .util import (NO_WINDOW, WINDOWS, catalog_db, compress_db, day_of, find_tool, keep_awake, log, now, review_db,
                   wpath)


def say(*a):
    log(*a, file="compress.log")


def settings_tag():
    c = cfg()["compress"]
    return f"{c['video_codec']} crf{c['crf']} {c['preset']} fit{c['max_long_side']}x{c['max_short_side']} {c['audio_codec']}{c['audio_bitrate']}"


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
    return con


def probe(p):
    r = subprocess.run([find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "json", p],
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    try:
        j = json.loads(r.stdout)
        return float(j["format"].get("duration") or 0), any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    except Exception:
        return 0.0, False


def todo(log_con):
    """Videos you (or the automatic copy handling) chose to keep, one per recording, not done yet. Your own choices first."""
    if not os.path.exists(review_db()):
        return []
    rc = sqlite3.connect(f"file:{review_db()}?mode=ro", uri=True, timeout=60)
    rows = rc.execute("SELECT path, action, trim, source FROM review_files WHERE action IN ('keep','trim','best')").fetchall(); rc.close()
    cc = sqlite3.connect(f"file:{catalog_db()}?mode=ro", uri=True, timeout=300)
    vids = {p.lower(): (sha, size, mt) for p, sha, size, mt in cc.execute(
        "SELECT path, sha256, size, mtime FROM files WHERE side='src' AND present=1 AND kind='video'")}
    created = dict(cc.execute("SELECT key, created FROM media WHERE key NOT LIKE 'arc:%'")) if cc.execute(
        "SELECT 1 FROM sqlite_master WHERE name='media'").fetchone() else {}
    cc.close()
    done = {s for (s,) in log_con.execute("SELECT sha FROM done WHERE status IN ('done','copied')")}
    out, seen = [], set()
    for p, a, trim, src in sorted(rows, key=lambda r: (r[3] != "you", r[0].lower())):
        v = vids.get(p.lower())
        if not v or not v[0] or v[0] in done or v[0] in seen or not os.path.exists(p):
            continue
        seen.add(v[0])
        out.append(dict(path=p, sha=v[0], size=v[1], day=day_of(created.get(v[0]), v[2]) or "0000-00-00",
                        keep=json.loads(trim) if (a in ("trim", "best") and trim) else None))
    return out


def quality_args(vcodec: str, crf) -> list[str]:
    """`crf` means "quality, lower is better" for every encoder; each hardware encoder spells it differently."""
    q = str(crf)
    if "nvenc" in vcodec:
        return ["-rc", "vbr", "-cq", q, "-b:v", "0"]
    if "qsv" in vcodec:
        return ["-global_quality", q]
    if "amf" in vcodec:
        return ["-rc", "cqp", "-qp_i", q, "-qp_p", q]
    if "videotoolbox" in vcodec:   # 0-100, higher is better
        return ["-q:v", str(max(1, min(100, round(100 - 2 * float(crf)))))]
    if "vaapi" in vcodec:
        return ["-qp", q]
    return ["-crf", q]


def rel_name(job):
    d = job["day"]; stem = re.sub(r'[<>:"/\\|?*]+', "_", os.path.splitext(os.path.basename(job["path"]))[0]).strip(" .") or "video"
    name = cfg()["compress"]["name"].format(yyyy=d[:4], mm=d[5:7], dd=d[8:10], date=d, stem=stem)
    return os.path.join(*re.split(r"[\\/]", name))


def out_path(job):
    """A path under staging that is free both there and in the output folder."""
    rel = rel_name(job); base = rel; n = 2
    taken = lambda r: any(os.path.exists(os.path.join(root, r + ext)) for root in (out_root(), staging())
                          for ext in (".mp4", os.path.splitext(job["path"])[1].lower()))
    while taken(rel):
        rel = f"{base}_{n}"; n += 1
    return os.path.join(staging(), rel + ".mp4")


def encode(job, dst):
    c = cfg()["compress"]; src = job["path"]; dur, has_a = probe(src)
    L, S = int(c["max_long_side"]), int(c["max_short_side"])
    vf = (f"scale=w='min(iw,if(gt(iw,ih),{L},{S}))':h='min(ih,if(gt(iw,ih),{S},{L}))'"
          ":force_original_aspect_ratio=decrease:force_divisible_by=2,format=yuv420p")
    vcodec = c["video_codec"]
    qual = quality_args(vcodec, c["crf"])
    # the default extra arguments are x265 ones: only used with libx265 (your own are always used)
    from .config import DEFAULTS
    extra = list(c["extra_video_args"])
    if vcodec != "libx265" and extra == DEFAULTS["compress"]["extra_video_args"]:
        extra = []
    enc = ["-c:v", vcodec, *qual, "-preset", str(c["preset"]), *extra, "-c:a", c["audio_codec"], "-b:a", c["audio_bitrate"], "-ac", "2"]
    meta = ["-map_metadata", "0", "-metadata", f"comment=Original: {src}", "-movflags", "+faststart+use_metadata_tags"]
    keep = [r for r in (job["keep"] or []) if r[1] - r[0] > 0.5]
    if keep:
        parts = []; fc = []
        for i, (a, b) in enumerate(keep):
            fc.append(f"[0:v:0]trim={a}:{b},setpts=PTS-STARTPTS,{vf}[v{i}]")
            if has_a:
                fc.append(f"[0:a:0]atrim={a}:{b},asetpts=PTS-STARTPTS[a{i}]")
            parts.append(f"[v{i}]" + (f"[a{i}]" if has_a else ""))
        fc.append("".join(parts) + f"concat=n={len(keep)}:v=1:a={1 if has_a else 0}[v]" + ("[a]" if has_a else ""))
        maps = ["-filter_complex", ";".join(fc), "-map", "[v]"] + (["-map", "[a]"] if has_a else []); want = sum(b - a for a, b in keep)
    else:
        maps = ["-map", "0:v:0", "-map", "0:a:0?", "-vf", vf]; want = dur
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".part.mp4"
    rc, err = run_polite([find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", src] + maps + enc + meta + [tmp])
    if rc != 0 or not os.path.exists(tmp):
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RuntimeError((err or "ffmpeg failed").strip()[-400:])
    got, _ = probe(tmp)
    if want and abs(got - want) > max(1.5, 0.01 * want):
        os.remove(tmp); raise RuntimeError(f"length check failed: expected {want:.1f}s, got {got:.1f}s")
    return tmp, dur, got


def staged_files():
    root = staging()
    return [p for p in glob.glob(os.path.join(root, "**", "*"), recursive=True)
            if os.path.isfile(p) and ".part." not in os.path.basename(p)]


def copier():
    """Moves finished files from staging to the output, waiting while it is unreachable. The staged copy is removed
    only after the copy's size has been checked (and it is only ever our own compressed copy)."""
    con = sqlite3.connect(compress_db(), timeout=60); out = out_root()
    while True:
        for f in staged_files():
            if time.time() - os.path.getmtime(f) < 60:
                continue
            rel = os.path.relpath(f, staging()); dst = os.path.join(out, rel)
            try:
                if not os.path.isdir(out):   # NAS / drive not there right now: wait, keep compressing meanwhile
                    break
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if os.path.exists(dst) and os.path.getsize(dst) != os.path.getsize(f):
                    b, e = os.path.splitext(dst); n = 2
                    while os.path.exists(f"{b}_{n}{e}"):
                        n += 1
                    dst = f"{b}_{n}{e}"
                if not os.path.exists(dst):
                    tmp = dst + ".part" + os.path.splitext(dst)[1]
                    shutil.copy2(f, tmp)
                    if os.path.getsize(tmp) != os.path.getsize(f):
                        os.remove(tmp); raise RuntimeError("copy size mismatch")
                    os.replace(tmp, dst)
                con.execute("UPDATE done SET out=? WHERE out=?", (dst, f)); con.commit()
                os.remove(f); say(f"copied to output: {rel}")
            except Exception as e:
                say(f"copy will retry {rel}: {str(e)[:200]}"); break
        time.sleep(30)


def staged_size():
    return sum(os.path.getsize(p) for p in staged_files())


class SingleInstance:
    def __init__(self):
        self.path = wpath("compress.lock")

    def acquire(self) -> bool:
        try:
            import psutil
            if os.path.exists(self.path):
                pid = int(open(self.path).read().strip() or 0)
                if pid and psutil.pid_exists(pid) and pid != os.getpid():
                    try:
                        if "python" in psutil.Process(pid).name().lower() or "reelsift" in psutil.Process(pid).name().lower():
                            return False
                    except Exception:
                        pass
        except (ImportError, ValueError):
            pass
        with open(self.path, "w") as f:
            f.write(str(os.getpid()))
        return True


def main(plan=False, once=False):
    if not find_tool("ffmpeg") or not find_tool("ffprobe"):
        raise SystemExit("ffmpeg and ffprobe are needed: https://ffmpeg.org/download.html (or: winget install ffmpeg / brew install ffmpeg / apt install ffmpeg)")
    c = cfg()["compress"]; log_con = logdb()
    if plan:
        jobs = todo(log_con)
        print(f"{len(jobs)} videos to compress ({sum(j['size'] for j in jobs) / 1e9:.1f} GB of originals) -> {out_root()}")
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
        say(f"{len(jobs)} videos to do ({sum(j['size'] for j in jobs) / 1e9:.1f} GB of originals)")
        for job in jobs:
            if os.path.exists(stop_file()):
                say("STOP found - stopping"); return
            limit = float(c["staging_max_gb"]) * 1e9
            if staged_size() > limit:
                say("staging is full - waiting for the copier to catch up")
                while staged_size() > limit / 2:
                    time.sleep(60)
            t0 = time.time(); started = now()
            try:
                dst = out_path(job); tmp, sdur, odur = encode(job, dst); osz = os.path.getsize(tmp); status = "done"
                if not job["keep"] and osz >= float(c["copy_if_ratio_above"]) * job["size"]:
                    os.remove(tmp); dst = os.path.splitext(dst)[0] + os.path.splitext(job["path"])[1].lower()
                    tmp = dst + ".part" + os.path.splitext(dst)[1]
                    shutil.copy2(job["path"], tmp); osz = os.path.getsize(tmp); status = "copied"
                    if osz != job["size"]:
                        os.remove(tmp); raise RuntimeError("copy size mismatch")
                os.replace(tmp, dst); os.utime(dst, None)   # fresh time: the copier leaves it until the log row is written
                log_con.execute("INSERT OR REPLACE INTO done VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (job["sha"], job["path"], dst, status, job["size"], osz, sdur, odur, json.dumps(job["keep"]), settings_tag(),
                                 started, now(), round(time.time() - t0, 1), None)); log_con.commit()
                say(f"{status}: {os.path.basename(job['path'])} {job['size'] / 1e6:.0f} MB -> {osz / 1e6:.0f} MB "
                    f"({100 * osz / max(job['size'], 1):.0f}%) in {time.time() - t0:.0f}s")
            except Exception as e:
                log_con.execute("INSERT OR REPLACE INTO done(sha, src, status, src_size, keep, settings, started, finished, secs, err) "
                                "VALUES(?,?,?,?,?,?,?,?,?,?)", (job["sha"], job["path"], "failed", job["size"], json.dumps(job["keep"]),
                                                                settings_tag(), started, now(), round(time.time() - t0, 1), str(e)[:500]))
                log_con.commit(); say(f"FAILED: {job['path']}: {str(e)[:300]}")
        if once:
            # let the copier finish what is staged
            while staged_files():
                time.sleep(10)
            return


if __name__ == "__main__":
    main("--plan" in sys.argv, "--once" in sys.argv)
