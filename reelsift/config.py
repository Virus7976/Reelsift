"""Settings. One TOML file; every value has a default, so an empty file works.

Look-up order for the file: --config PATH, $REELSIFT_CONFIG, ./reelsift.toml, ~/.config/reelsift/reelsift.toml.
`reelsift init` writes a commented starter file.
"""
from __future__ import annotations

import copy
import os
import sys

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

DEFAULTS: dict = {
    "library": {
        # Folders to clean up. Reelsift only ever reads them.
        "sources": [],
        # Read-only places where your good copies already live (a NAS, a backup drive). Files found
        # there are "already safe". Reelsift never writes to them.
        "archive": [],
        # Where the index, thumbnails, previews and your choices are kept.
        "workdir": "~/.reelsift",
    },
    "devices": {
        # `reelsift import` copies phones, cards and cameras here, one folder per device. It is a source
        # automatically (set scan_imports = false to stop that).
        "import_to": "~/Reelsift/Imports",
        "scan_imports": True,
        # Android: folders under the phone's storage to copy (through ADB).
        "phone_folders": ["DCIM", "Pictures", "Movies", "Recordings", "Download",
                          "Android/media/com.whatsapp/WhatsApp/Media"],
        # Camera cards, drones, action cameras: folders at the top of the card to copy.
        "card_folders": ["DCIM", "PRIVATE"],
    },
    "scan": {
        "skip_dirs": ["$recycle.bin", "system volume information", "@recently-snapshot", "@recycle",
                      ".@__thumb", "@eadir", ".streams", ".trash", ".trashes", ".spotlight-v100",
                      ".fseventsd", "lost+found", "node_modules", "__pycache__", ".git"],
        "min_dup_size_kb": 64,
        "hash_workers": 4,
    },
    "rules": {
        # Regular expressions, matched against the lower-case path written with forward slashes.
        # Your own rules run before the built-in ones.
        "junk": [],      # [{pattern = "...", reason = "..."}]  never worth keeping
        "decide": [],    # [{pattern = "...", reason = "..."}]  ask me
        "keep": [],      # [{pattern = "...", reason = "..."}]  always keep
        "use_builtin": True,
        # When the same file is in several places, the copy kept is the one whose path scores best:
        # each prefer word adds, each avoid word subtracts.
        "prefer_words": ["/projects/", "/edits/", "/final"],
        "avoid_words": ["/temp", "/tmp", "copy", "(1)", "(2)", "backup", "/downloads", "compressed",
                        "new folder", "/test"],
    },
    "ai": {
        "enabled": True,
        "device": "auto",          # auto | cpu | cuda | directml | coreml
        "faces": True,
        "decode_threads": 6,
        "model_url": "https://huggingface.co/immich-app",
        # What a moment worth keeping looks like, and what "nothing" looks like. Edit freely.
        "good_scenes": ["people smiling and having fun", "friends laughing together", "a group of people at a party",
                        "a beautiful scenic landscape", "an aerial drone view of scenery", "a sunset over the water",
                        "an exciting action sports moment", "a person doing a jump or a trick", "kids playing",
                        "a dog playing", "a family gathering", "a person talking to the camera",
                        "people at the beach", "a city skyline", "a concert or a live show"],
        "dead_scenes": ["the inside of a pocket", "a close-up of the ground", "a blurry dark image", "a black screen",
                        "a ceiling", "a carpet or floor up close", "a blurry photo of a car interior", "a wall up close",
                        "a finger covering the camera lens", "a blurry out of focus image"],
    },
    "repeats": {
        "same_look": 0.95,         # always the same thing, whatever the date
        "similar_look": 0.92,      # the same thing if filmed close together ...
        "similar_days": 3,         # ... within this many days
        "copy_frame_match": 0.86,  # frame-by-frame match for "the same recording saved twice"
        "copy_length_tolerance": 0.003,
    },
    "trim": {
        # A good video is kept whole. A cut is only suggested when a clip is mostly nothing.
        "min_dead_run_sec": 30,
        "min_cut_sec": 60,
        "min_cut_fraction": 0.30,
    },
    "review": {
        "port": 8770,
        "host": "127.0.0.1",
        "learn_after": 20,         # choices before the model offers bulk suggestions
        "sure_keep": 0.85,
        "sure_delete": 0.15,
        "preview_height": 720,
    },
    "compress": {
        "output": "~/Reelsift/Kept",
        "staging": "",             # compress here first, then copy to output. Empty: <workdir>/outbox
        "staging_max_gb": 150,
        "name": "{yyyy}/{yyyy}-{mm}/{date}_{stem}",
        "video_codec": "libx265",  # libx265 | libx264 | libsvtav1 | hevc_nvenc | ...
        "crf": 24,                 # quality for software encoders (x265, x264, SVT-AV1)
        "hw_crf": 28,              # quality for hardware encoders (NVENC, Quick Sync, AMF, VideoToolbox): they need a higher number for the same size
        "preset": "medium",
        "extra_video_args": ["-profile:v", "main", "-x265-params", "log-level=error"],
        "max_long_side": 1920,
        "max_short_side": 1080,
        "audio_codec": "aac",          # used when a track can't be copied (or audio_copy = false)
        "audio_bitrate": "128k",       # for stereo; surround gets the same per pair of channels
        "audio_copy": True,            # copy audio tracks the .mp4 can hold (AAC, MP3, AC-3, ALAC, Opus): no quality lost
        "audio_channels": 0,           # 0 = keep every channel; 2 = mix down to stereo
        "ten_bit": "keep",             # 10-bit / HDR video: keep (stay 10-bit with its colour info) | copy (as it is) | 8bit
        "copy_if_already": ["hevc", "av1", "vp9"],   # already in an efficient format and small enough: copy, don't re-encode
        "copy_max_bpp": 0.10,          # "small enough": video bits per pixel per frame at most this (camera HEVC ~0.3-0.5, x265 CRF 24 ~0.05)
        "original_note": "name",       # where a file came from, in its comment and XMP tags: name (file name) | path (full path) | none
        "copy_if_ratio_above": 0.95,   # compressing didn't help: copy the original as it is
        "priority": "below_normal",    # below_normal | idle | normal
        "pause_for_games": True,
        "pause_processes": [],         # extra program names (or path parts) that should pause compression
        "resume_after_sec": 180,
        "keep_awake": True,
        "recheck_minutes": 10,
        "photos": "copy",          # copy: photos you keep are filed as they are (never shrunk) | skip
        "merge_brackets": False,   # merge bracketed shots (drone AEB) into one 16-bit HDR TIFF
        "name_max_people": 3,      # {people} lists this many names, then "-and-more"
        "write_metadata": True,    # title, description, people, speech ... into each file (needs ExifTool)
    },
    "worker": {
        # `reelsift worker`: encode videos for a media hub. Join with `reelsift worker enroll --hub URL --code CODE`;
        # the key it gets is kept in the workdir, not here. Priority, game pause and keep-awake come from [compress].
        "name": "",                # what this computer is called on the hub (empty: the computer's name)
        "encoders": [],            # only these, best first (empty: every HEVC encoder that works here)
        "scratch": "",             # temporary files (empty: <workdir>/worker); needs room for one video and its encode
        "analyse": True,           # also look at photos for the hub (faces, search) when there's nothing to encode;
                                   # needs the AI extra (pip install "reelsift[ai-cuda]", or [ai] for the CPU)
        "auto_update": True,       # install the Reelsift version the hub asks for (from GitHub releases), between jobs
        "local_files": True,       # let the hub shrink videos in folders picked for this computer on its hub page
                                   # (after its owner approves the list); also `reelsift worker local on | off`
        "lend": True,              # serve an original to another worker on the home network when the hub signed a
                                   # ticket for it (page port + 1), so they can help compress a full PC
        "tray": True,              # an icon by the clock that shows what the worker is doing here (Windows, and Linux
                                   # desktops with tray icons); it starts with the worker
    },
    "people": {
        # One sub-folder per person, with a few photos of them. Groups that clearly match are named for you.
        # `reelsift people --from-digikam DB` fills it from digiKam.
        "known": "~/Reelsift/People",
        "guess_at": 0.40,          # a group is offered this name from here ...
        "margin": 0.08,            # ... if no other person is this close
        "sure_at": 0.50,           # and named outright from here
    },
    "describe": {
        # `reelsift describe`: speech to text, and a local vision model (Ollama) for what is happening.
        "enabled": False,          # true: names that use {subject} / {what} wait for it
        "speech": True,
        "whisper_model": "small",  # tiny | base | small | medium | large-v3
        "whisper_device": "cpu",   # cpu | cuda
        "language": "",            # empty: detect it
        "model": "qwen3.5:4b",     # any Ollama vision model
        "ollama_url": "http://localhost:11434",
        "subjects": [],            # what {subject} is chosen from; empty: the standing list (see subjects.py)
        "subject_per_shoot": True, # files from the same day and folder share their most common subject
    },
}

_CFG: dict | None = None
_PATH: str | None = None


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def find_file(explicit: str | None = None) -> str | None:
    for p in (explicit, os.environ.get("REELSIFT_CONFIG"), os.path.join(os.getcwd(), "reelsift.toml"),
              os.path.join(os.path.expanduser("~"), ".config", "reelsift", "reelsift.toml")):
        if p and os.path.isfile(p):
            return os.path.abspath(p)
    return None


def load(explicit: str | None = None) -> dict:
    global _CFG, _PATH
    _PATH = find_file(explicit)
    if explicit and not _PATH:
        raise SystemExit(f"config file not found: {explicit}")
    user = {}
    if _PATH:
        with open(_PATH, "rb") as f:
            text = f.read().decode("utf-8-sig")   # Notepad / PowerShell may save with a byte-order mark
        try:
            user = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise SystemExit(f"{_PATH}: {e}\nTip: Windows paths need forward slashes or single quotes: 'D:\\Videos' or \"D:/Videos\"")
    _CFG = _merge(DEFAULTS, user)
    _CFG["library"]["workdir"] = expand(_CFG["library"]["workdir"])
    return _CFG


def cfg() -> dict:
    return _CFG if _CFG is not None else load()


def path() -> str | None:
    return _PATH


def set_for_tests(over: dict) -> dict:
    global _CFG
    _CFG = _merge(DEFAULTS, over)
    _CFG["library"]["workdir"] = expand(_CFG["library"]["workdir"])
    return _CFG


def sources() -> list[str]:
    """Your sources, plus the device import folder once something has been imported."""
    c = cfg()
    out = list(c["library"]["sources"])
    try:                                # folders picked on the page's Folders page
        from .app import chosen
        out += [f for f in chosen()["folders"] if expand(f) not in [expand(s) for s in out]]
    except Exception:  # noqa: BLE001 - no work folder yet
        pass
    imp = expand(c["devices"]["import_to"])
    if c["devices"]["scan_imports"] and os.path.isdir(imp) and imp not in [expand(s) for s in out]:
        out.append(imp)
    return out


def expand(p: str) -> str:
    return os.path.abspath(os.path.expanduser(os.path.expandvars(p))) if p else p


STARTER = r'''# Reelsift settings. Every line is optional: delete what you don't need.
# Paths may use ~ for your home folder. Full reference: https://github.com/Virus7976/Reelsift#settings

[library]
# Folders to clean up. Reelsift only reads them; nothing is moved or deleted until you say so.
sources = [{sources}]
# Where your good copies already live (NAS, backup drive). Read-only: used to spot "already safe" files.
archive = []
# Index, thumbnails and your choices.
workdir = "~/.reelsift"

[ai]
enabled = true          # false = duplicates by checksum only: tiny, fast, no models
device = "auto"         # auto | cpu | cuda | directml | coreml
faces = true

[review]
port = 8770

[compress]
output = "~/Reelsift/Kept"
video_codec = "libx265"
crf = 24                # quality for x265 / x264 / SVT-AV1 (lower = better, bigger)
hw_crf = 28             # quality for hevc_nvenc / hevc_qsv / hevc_amf / hevc_videotoolbox
preset = "medium"
max_long_side = 1920
max_short_side = 1080
pause_for_games = true

# Your own rules (regex on the lower-case path, with / separators). Examples:
# [[rules.junk]]
# pattern = "/davinci resolve/cache/"
# reason = "Editor cache"
# [[rules.keep]]
# pattern = "/weddings/"
# reason = "Client work"
'''


def starter(sources: list[str]) -> str:
    return STARTER.replace("{sources}", ", ".join('"' + s.replace("\\", "/") + '"' for s in sources))
