"""Describe what you keep, so it can be found again: what is said (speech to text) and what is happening (a local
vision model). Nothing leaves your computer.

  reelsift describe            both, for every file you chose to keep (resumable; only new files)
  reelsift describe --speech   speech only
  reelsift describe --limit 20 try it on a few first

Speech uses faster-whisper (`pip install "reelsift[describe]"`). Descriptions use a vision model served by
Ollama on this computer (https://ollama.com, then `ollama pull qwen3.5:4b`, or any vision model you set in
[describe] model). Each file gets: a subject, what is happening, a title, a description, the setting, the
activity, objects, readable text, mood and search tags. People you named are passed in, so it uses their names
and never invents any.

These feed file names (`{subject}`, `{what}` in [compress] name) and the metadata written into every file.
"""
from __future__ import annotations

import base64
import io
import json
import os
import sqlite3
import subprocess
import time
import urllib.request

from .config import cfg
from .util import NO_WINDOW, catalog_db, find_tool, log, now, review_db

ASK = """You are filing someone's photos and videos into a searchable archive.
{context}
Reply with JSON only, in this shape:
{{"subject": "exactly one of: {subjects}. Pick what the photo or video is FOR (the occasion or job), not what is in frame. Use other only if nothing fits",
 "what": "what is happening, 3-6 words, lower case, use people's names if known",
 "title": "a short title",
 "description": "3-5 factual sentences: who is there, what they are doing, where, anything notable. Use the names given. Do not guess names.",
 "setting": "where it is, e.g. backyard, arena, kitchen, highway, church",
 "activity": "the main activity",
 "objects": ["main things seen"],
 "text_seen": "readable text, if any, else empty",
 "mood": "one or two words",
 "tags": ["8-15 search words"]}}"""

FIELDS = ("subject", "what", "title", "description", "setting", "activity", "objects", "text_seen", "mood", "tags")


def schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS speech(key TEXT PRIMARY KEY, text TEXT, language TEXT, lang_prob REAL, model TEXT, at TEXT, error TEXT);
    CREATE TABLE IF NOT EXISTS described(key TEXT PRIMARY KEY, data TEXT, people TEXT, model TEXT, at TEXT, error TEXT);
    """)


def kept(kinds=("video", "photo")) -> list[dict]:
    """Files you chose to keep (one per checksum), with what the catalog knows about them."""
    if not os.path.exists(review_db()):
        return []
    rc = sqlite3.connect(f"file:{review_db()}?mode=ro", uri=True, timeout=60)
    paths = {p.lower() for (p,) in rc.execute("SELECT path FROM review_files WHERE action IN ('keep','trim','best')")}
    rc.close()
    con = sqlite3.connect(f"file:{catalog_db()}?mode=ro", uri=True, timeout=300)
    has_media = con.execute("SELECT 1 FROM sqlite_master WHERE name='media'").fetchone()
    out, seen = [], set()
    for p, sha, kind, name in con.execute("SELECT path, sha256, kind, name FROM files WHERE side='src' AND present=1 AND sha256 IS NOT NULL"):
        if kind not in kinds or p.lower() not in paths or sha in seen or not os.path.exists(p):
            continue
        seen.add(sha)
        m = con.execute("SELECT duration, created FROM media WHERE key=?", (sha,)).fetchone() if has_media else None
        out.append(dict(key=sha, path=p, kind=kind, name=name, duration=(m[0] if m else None) or 0, created=m[1] if m else None))
    con.close()
    return out


# ---------------------------------------------------------------- speech
def speech(limit=None) -> None:
    D = cfg()["describe"]
    try:
        import numpy as np
        from faster_whisper import WhisperModel
    except ImportError:
        raise SystemExit('Speech needs faster-whisper: pip install "reelsift[describe]"')
    ff = find_tool("ffmpeg")
    if not ff:
        raise SystemExit("ffmpeg is needed for speech")
    con = sqlite3.connect(catalog_db(), timeout=600); schema(con)
    done = {k for (k,) in con.execute("SELECT key FROM speech WHERE error IS NULL")}
    todo = [f for f in kept(("video",)) if f["key"] not in done][:limit]
    if not todo:
        log("speech: nothing new"); return
    log(f"speech: {len(todo)} videos to listen to ({D['whisper_model']}, {D['whisper_device']})")
    model = WhisperModel(D["whisper_model"], device=D["whisper_device"],
                         compute_type="int8" if D["whisper_device"] == "cpu" else "float16", cpu_threads=4)
    chunk = 600   # seconds at a time: an hour of audio does not fit in memory at once
    t0 = time.time()
    from .compress import wait_for_games
    for n, f in enumerate(todo, 1):
        wait_for_games(log)
        parts, lang, prob, start, err = [], "", 0.0, 0, None
        try:
            while True:
                raw = subprocess.run([ff, "-v", "error", "-ss", str(start), "-t", str(chunk), "-i", f["path"], "-vn", "-ac", "1",
                                      "-ar", "16000", "-f", "f32le", "-"], capture_output=True, creationflags=NO_WINDOW).stdout
                if len(raw) >= 16000 * 4:
                    segs, info = model.transcribe(np.frombuffer(raw, dtype=np.float32), vad_filter=True, beam_size=1,
                                                  language=D["language"] or None)
                    t = " ".join(s.text.strip() for s in segs).strip()
                    if t:
                        parts.append(t)
                        if not lang:
                            lang, prob = info.language, round(info.language_probability, 2)
                if len(raw) < chunk * 16000 * 4 * 0.99:
                    break
                start += chunk
        except Exception as e:
            err = str(e)[:300]
        text = " ".join(parts)
        con.execute("INSERT OR REPLACE INTO speech VALUES(?,?,?,?,?,?,?)",
                    (f["key"], text, lang if text else "", prob if text else 0, D["whisper_model"], now(), err))
        if n % 10 == 0 or n == len(todo):
            con.commit(); r = (time.time() - t0) / n
            log(f"speech: {n}/{len(todo)}, {r:.1f}s a video, about {r * (len(todo) - n) / 60:.0f} min left")
    con.commit(); con.close()


# ---------------------------------------------------------------- descriptions
def _b64_jpeg(img, size: int) -> str:
    img = img.copy(); img.thumbnail((size, size))
    b = io.BytesIO(); img.convert("RGB").save(b, "JPEG", quality=85)
    return base64.b64encode(b.getvalue()).decode()


def pictures(f: dict, con) -> list[str]:
    from PIL import Image
    if f["kind"] == "photo":
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        with Image.open(f["path"]) as im:
            from PIL import ImageOps
            return [_b64_jpeg(ImageOps.exif_transpose(im), 896)]
    thumbs = [t for (t,) in con.execute("SELECT thumb FROM frames WHERE key=? AND thumb IS NOT NULL ORDER BY idx", (f["key"],))]
    from .util import workdir   # thumb paths are stored relative to the work folder
    full = [t if os.path.isabs(t) else os.path.join(workdir(), t) for t in thumbs]
    full = [t for t in full if os.path.exists(t)]
    if len(full) > 4:
        full = [full[round(i * (len(full) - 1) / 3)] for i in range(4)]
    out = []
    for t in full:
        with Image.open(t) as im:
            out.append(_b64_jpeg(im, 640))
    return out


def ollama_ok() -> bool:
    try:
        urllib.request.urlopen(cfg()["describe"]["ollama_url"].rstrip("/") + "/api/tags", timeout=5).read()
        return True
    except Exception:
        return False


def prompt(ctx: list[str], listed: list[str]) -> str:
    return ASK.format(context="\n".join(ctx), subjects=", ".join(listed))


def ask_model(text: str, images: list[str]) -> dict:
    D = cfg()["describe"]
    body = {"model": D["model"], "prompt": text, "images": images,
            "stream": False, "think": False, "format": "json", "options": {"temperature": 0.2, "num_ctx": 8192}}
    req = urllib.request.Request(D["ollama_url"].rstrip("/") + "/api/generate", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.loads(json.loads(urllib.request.urlopen(req, timeout=600).read())["response"])


def clean(ans: dict, listed: list[str]) -> dict:
    """Keep the known fields, and put the subject onto the list whatever the model said (the prompt asks; this
    enforces). What it actually said is kept as subject_said when it differs."""
    from . import subjects
    out = {k: ans.get(k) for k in FIELDS if ans.get(k) not in (None, "", [])}
    said = subjects.normalise(out.get("subject"))
    out["subject"] = subjects.snap(said, listed)
    if said and said != out["subject"]:
        out["subject_said"] = said
    return out


def describe(limit=None) -> None:
    D = cfg()["describe"]
    if not ollama_ok():
        raise SystemExit(f"Ollama is not running at {D['ollama_url']}. Install it from https://ollama.com, then: ollama pull {D['model']}")
    from . import names, subjects
    listed = subjects.allowed(D.get("subjects"))
    con = sqlite3.connect(catalog_db(), timeout=600); schema(con)
    done = {k for (k,) in con.execute("SELECT key FROM described WHERE error IS NULL")}
    todo = [f for f in kept() if f["key"] not in done][:limit]
    if not todo:
        log("describe: nothing new"); return
    log(f"describe: {len(todo)} files ({D['model']})")
    t0 = time.time()
    from .compress import wait_for_games
    for n, f in enumerate(todo, 1):
        wait_for_games(log)   # the vision model loads the graphics card: never while someone is playing
        who = names.names_for(f["key"], con)
        ctx = [f"This is a {f['kind']}" + (f" from {f['created'][:10]}." if f.get("created") else ".")]
        if f["kind"] == "video":
            ctx.append(f"It is {f['duration']:.0f} seconds long. The pictures are moments from it, in order.")
        ctx.append(f"People recognised in it: {', '.join(who)}." if who else "Nobody in it has been recognised; do not invent names.")
        r = con.execute("SELECT text FROM speech WHERE key=?", (f["key"],)).fetchone()
        if r and r[0]:
            ctx.append(f'What is said in it: "{r[0][:1500]}"')
        ctx.append(f"Its file name was {f['name']} in the folder {os.path.basename(os.path.dirname(f['path']))}.")
        err, ans = None, {}
        try:
            ans = clean(ask_model(prompt(ctx, listed), pictures(f, con)), listed)
        except Exception as e:
            err = str(e)[:300]
        con.execute("INSERT OR REPLACE INTO described VALUES(?,?,?,?,?,?)",
                    (f["key"], json.dumps(ans), json.dumps(who), D["model"], now(), err))
        if n % 10 == 0 or n == len(todo):
            con.commit(); rate = (time.time() - t0) / n
            log(f"describe: {n}/{len(todo)}, {rate:.1f}s a file, about {rate * (len(todo) - n) / 60:.0f} min left")
    con.commit(); con.close()


def info(key: str, con=None) -> dict:
    """Everything known about one file's content: the description fields, speech and people."""
    own = con is None
    con = con or sqlite3.connect(f"file:{catalog_db()}?mode=ro", uri=True, timeout=60)
    out = {}
    try:
        r = con.execute("SELECT data FROM described WHERE key=? AND error IS NULL", (key,)).fetchone()
        if r:
            out.update(json.loads(r[0]))
            if out.get("subject"):   # described before subjects came from a list: put it on the list now
                from . import subjects
                out["subject"] = subjects.snap(out["subject"], subjects.allowed(cfg()["describe"].get("subjects")))
        r = con.execute("SELECT text, language FROM speech WHERE key=?", (key,)).fetchone()
        if r and r[0]:
            out["speech"], out["language"] = r[0], r[1]
    except sqlite3.OperationalError:
        pass
    from . import names
    out["people"] = names.names_for(key, con)
    if own:
        con.close()
    return out


def ready(key: str, con) -> bool:
    """Has this file been through describe (done or failed)? Used so names wait for descriptions."""
    try:
        return bool(con.execute("SELECT 1 FROM described WHERE key=?", (key,)).fetchone())
    except sqlite3.OperationalError:
        return False


def run(limit=None, speech_only=False) -> None:
    if cfg()["describe"]["speech"]:
        speech(limit)
    if not speech_only:
        describe(limit)
