"""reelsift: the command line."""
from __future__ import annotations

import argparse
import os
import sys

from . import __version__, config

HELP = """\
  reelsift init [FOLDER ...]       write reelsift.toml here (the folders become your sources)
  reelsift scan                    index, checksum, analyse and sort everything (re-runs only do what changed)
  reelsift review [--phone]        open the review app (--phone: also on your phone, same Wi-Fi)
  reelsift compress                compress what you kept, until stopped (--once, --plan)
  reelsift tidy                    show what would be moved aside (--to FOLDER --apply, --undo)
  reelsift status | export | search "text" | doctor | models | autostart on|off
"""


def cmd_init(a):
    target = os.path.join(os.path.expanduser("~"), ".config", "reelsift", "reelsift.toml") if a.global_ else os.path.join(os.getcwd(), "reelsift.toml")
    if os.path.exists(target) and not a.force:
        raise SystemExit(f"{target} already exists (use --force to replace it)")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    folders = [os.path.abspath(f) for f in a.folders] or [os.path.join(os.path.expanduser("~"), "Videos")]
    with open(target, "w", encoding="utf-8") as f:
        f.write(config.starter(folders))
    print(f"Wrote {target}\nNext: reelsift scan")


def cmd_scan(a):
    from . import catalog
    from .util import log
    catalog.scan("src"); catalog.scan("arc"); catalog.hash_sources(); catalog.hash_archive()
    ai = config.cfg()["ai"]["enabled"] and not a.no_ai
    if ai:
        from . import media, moments
        if media.ort is None:
            log("AI extra not installed: sorting by checksums only (pip install \"reelsift[ai]\" for the rest)")
        else:
            media.analyse(a.limit)
            if config.cfg()["library"]["archive"]:
                media.analyse_archive()
            media.similar()
            if config.cfg()["ai"]["faces"]:
                media.people()
            catalog.classify()   # good parts are scored on what is worth keeping
            moments.run(a.limit)
    catalog.classify()
    log("scan done. Next: reelsift review")


def cmd_review(a):
    from . import review
    review.serve(phone=a.phone, open_browser=not a.no_browser, port=a.port)


def cmd_compress(a):
    from . import compress
    compress.main(plan=a.plan, once=a.once)


def cmd_tidy(a):
    from . import tidy
    tidy.undo() if a.undo else tidy.run(a.to, a.apply)


def cmd_status(a):
    from . import catalog
    print(f"config: {config.path() or '(defaults: no reelsift.toml found)'}\nworkdir: {config.cfg()['library']['workdir']}")
    catalog.status()


def cmd_export(a):
    from . import catalog
    catalog.export()


def cmd_search(a):
    from . import media
    media.need_ai(); media.search(" ".join(a.text), a.top)


def cmd_models(a):
    from . import media
    media.need_ai(); media.fetch_models()
    print("models ready")


def cmd_autostart(a):
    from . import autostart
    autostart.enable() if a.state == "on" else autostart.disable()


def cmd_doctor(a):
    from .util import find_tool
    ok = lambda b: "ok " if b else "-- "
    print(f"reelsift {__version__}, Python {sys.version.split()[0]}")
    print(f"{ok(config.path())} config: {config.path() or 'none found (reelsift init)'}")
    srcs = config.cfg()["library"]["sources"]
    print(f"{ok(srcs)} sources: {', '.join(srcs) or 'none set'}")
    for s in srcs + config.cfg()["library"]["archive"]:
        if not os.path.exists(config.expand(s)):
            print(f"--  not reachable: {s}")
    print(f"{ok(find_tool('ffmpeg'))} ffmpeg: {find_tool('ffmpeg') or 'not found (needed for previews and compression)'}")
    try:
        import onnxruntime as ort
        from . import media
        print(f"ok  AI extra installed; will run on: {media.providers()[0]}")
    except ImportError:
        print("--  AI extra not installed (checksum duplicates only): pip install \"reelsift[ai]\"")
    try:
        import psutil  # noqa: F401
        print("ok  psutil (pause for games, low priority)")
    except ImportError:
        print("--  psutil missing")


def cmd_test_moments(a):
    from . import moments
    moments.test(a.paths)


def main(argv=None):
    p = argparse.ArgumentParser(prog="reelsift", description="Find the footage worth keeping, drop the copies, compress the rest.",
                                epilog=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="settings file (default: ./reelsift.toml, then ~/.config/reelsift/reelsift.toml)")
    p.add_argument("--version", action="version", version=f"reelsift {__version__}")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("init", help="write a starter reelsift.toml"); s.add_argument("folders", nargs="*")
    s.add_argument("--global", dest="global_", action="store_true", help="write ~/.config/reelsift/reelsift.toml")
    s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_init)
    s = sub.add_parser("scan", help="index, analyse and sort"); s.add_argument("--no-ai", action="store_true")
    s.add_argument("--limit", type=int); s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("review", help="open the review app"); s.add_argument("--phone", action="store_true")
    s.add_argument("--no-browser", action="store_true"); s.add_argument("--port", type=int); s.set_defaults(fn=cmd_review)
    s = sub.add_parser("compress", help="compress what you kept"); s.add_argument("--once", action="store_true")
    s.add_argument("--plan", action="store_true"); s.set_defaults(fn=cmd_compress)
    s = sub.add_parser("tidy", help="move what you dropped aside (never deletes)"); s.add_argument("--to")
    s.add_argument("--apply", action="store_true"); s.add_argument("--undo", action="store_true"); s.set_defaults(fn=cmd_tidy)
    sub.add_parser("status", help="counts and buckets").set_defaults(fn=cmd_status)
    sub.add_parser("export", help="write the plan as CSV").set_defaults(fn=cmd_export)
    s = sub.add_parser("search", help="find moments by describing them"); s.add_argument("text", nargs="+")
    s.add_argument("--top", type=int, default=30); s.set_defaults(fn=cmd_search)
    sub.add_parser("models", help="download the AI models now").set_defaults(fn=cmd_models)
    s = sub.add_parser("autostart", help="start compression at log-in"); s.add_argument("state", choices=["on", "off"]); s.set_defaults(fn=cmd_autostart)
    sub.add_parser("doctor", help="check the install").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("test-moments", help="score files and print the result"); s.add_argument("paths", nargs="+"); s.set_defaults(fn=cmd_test_moments)
    a = p.parse_args(argv)
    if a.cmd != "init":
        config.load(a.config)
    if not a.cmd:
        p.print_help(); return
    a.fn(a)
