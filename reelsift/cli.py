"""reelsift: the command line."""
from __future__ import annotations

import argparse
import os
import time
import sys

from . import __version__, config

HELP = """\
  reelsift init [FOLDER ...]       write reelsift.toml here (the folders become your sources)
  reelsift import                  copy phones, camera cards and drones in (USB or Wi-Fi); never changes the device
  reelsift scan                    index, checksum, analyse and sort everything (re-runs only do what changed)
  reelsift review [--phone]        open the review app (--phone: also on your phone, same Wi-Fi)
  reelsift people                  name the people it found (--from-digikam DB fills your known-people folder)
  reelsift describe                what is said and what is happening, for everything you keep (local AI)
  reelsift compress                compress what you kept, until stopped (--once, --plan)
  reelsift refile                  rename what is already filed to the current naming, add metadata (--plan)
  reelsift subjects                the subject list names are chosen from, and what is in use
  reelsift tidy                    show what would be moved aside (--to FOLDER --apply, --undo)
  reelsift run                     all of it, unattended: import, scan, describe, file what you already kept
  reelsift status | export | search "text" | doctor | models | autostart on|off
  reelsift worker [start | stop | restart | status | pause | resume]
  reelsift tray [hide]             the icon by the clock: what the worker is doing on this computer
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
    from . import app
    try:
        _scan(a)
    except BaseException as e:
        app.write_scan_result(False, f"{type(e).__name__}: {e}")
        raise
    app.write_scan_result(True)


def cmd_web(a):
    """Reelsift's page in the background. With no options: start it if it isn't running, then open it."""
    from . import app
    if a.serve:
        from . import review
        from .worker import load_key
        review.serve(open_browser=False, lan=a.lan or bool(load_key().get("token")), background=True)
        return
    if a.action == "stop":
        app.stop_page(); print("Reelsift's page is stopped."); return
    if a.action in ("install", "uninstall"):
        from . import autostart
        (autostart.enable if a.action == "install" else autostart.disable)("web")
        autostart.menu_shortcut(a.action == "install")
        return
    if not app.page_answers():
        app.start_page()
        for _ in range(120):
            if app.page_answers():
                break
            time.sleep(0.5)
    url = app.page_url(False)
    if a.no_open:
        print(url)
    else:
        import webbrowser
        webbrowser.open(url)


def _scan(a):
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
                from . import names
                names.run()
            catalog.classify()   # good parts are scored on what is worth keeping
            moments.run(a.limit)
    catalog.classify()
    log("scan done. Next: reelsift review")


def cmd_import(a):
    from . import devices
    if a.pair:
        devices.connect(a.pair[0], a.pair[1]); return
    if a.connect:
        devices.connect(a.connect)
    if a.list:
        devices.listing(); return
    raise SystemExit(devices.run(a.source, a.name, a.only))


def cmd_people(a):
    from . import names
    if a.from_digikam:
        names.from_digikam(a.from_digikam, a.per_person)
        names.run(); return
    names.run()
    ppl = names.listing()
    unnamed = [p for p in ppl if p["name"] is None]
    print(f"{len(ppl)} people found: {len(ppl) - len(unnamed)} named, {len(unnamed)} to name on the People page "
          f"(reelsift review, then People).")
    for p in ppl[:40]:
        state = p["name"] if p["name"] else (f"guess: {p['guess']} ({p['guess_score']})" if p["guess"] else "?")
        print(f"  #{p['id']:<5} {p['files']:>5} files  {state}" + ("  (stranger)" if p["name"] == "" else ""))


def cmd_describe(a):
    from . import describe
    describe.run(a.limit, a.speech)


def cmd_run(a):
    """Everything that needs no one at the keyboard, in order. Review stays yours: only what you kept is filed."""
    from . import devices
    from .util import log
    if devices.phones() or devices.cards():
        devices.run()
    cmd_scan(argparse.Namespace(no_ai=False, limit=None))
    if config.cfg()["describe"]["enabled"]:
        from . import describe
        try:
            describe.run()
        except SystemExit as e:
            log(f"describe skipped: {e}")
    from . import compress
    compress.main(once=True)
    log("run done. Review anything new: reelsift review --phone")


def cmd_review(a):
    from . import review
    review.serve(phone=a.phone, open_browser=not a.no_browser, port=a.port)


def cmd_compress(a):
    from . import compress
    compress.main(plan=a.plan, once=a.once)


def cmd_refile(a):
    from . import refile
    refile.run(plan=a.plan)


def cmd_subjects(a):
    from . import refile
    refile.subjects_report()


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
    what = "worker" if a.worker else "compress"
    autostart.enable(what) if a.state == "on" else autostart.disable(what)


def cmd_worker(a):
    from . import worker
    if a.action == "enroll":
        if not (a.hub and a.code):
            raise SystemExit("reelsift worker enroll --hub URL --code CODE (the code is on the hub's Workers page)")
        worker.enroll(a.hub, a.code, a.name)
    elif a.action == "editing":
        if a.value not in ("on", "off"):
            raise SystemExit("reelsift worker editing on | off")
        worker.switch("editing", a.value == "on")
    elif a.action in ("pause", "resume"):
        worker.switch("paused", a.action == "pause")
    elif a.action == "local":
        if a.value not in ("on", "off"):
            raise SystemExit("reelsift worker local on | off   (let the hub shrink this computer's own videos)")
        worker.switch("local_files", a.value == "on")
    elif a.action == "status":
        worker.status()
    elif a.action in ("start", "stop", "restart", "update", "log"):
        worker.console(a.action)
    elif a.once:
        worker.main(once=True)
    else:
        from . import watchdog      # the worker runs under a watchdog that starts it again after a crash
        watchdog.run_child() if watchdog.watched() else watchdog.main()


def cmd_tray(a):
    from . import tray
    if a.serve:
        tray.run()
    elif a.action == "hide":
        tray.hide(); tray.ask_quit()
        print("The icon is hidden until you sign in again (`reelsift tray` brings it back). Work goes on.")
    else:
        print(tray.show())


def cmd_lan(a):
    from . import lend
    if a.action == "allow":
        ok, msg = lend.allow()
        print(msg)
        raise SystemExit(0 if ok else 1)
    r = lend.rule_there()
    print({None: "No firewall rule is needed on this computer.",
           True: "Other computers on the home network can reach Reelsift here.",
           False: "Windows blocks other computers from reaching Reelsift here: run `reelsift lan allow` "
                  "(one admin prompt)."}[r])


def cmd_doctor(a):
    from .util import find_tool
    ok = lambda b: "ok " if b else "-- "
    print(f"reelsift {__version__}, Python {sys.version.split()[0]}")
    print(f"{ok(config.path())} config: {config.path() or 'none found (reelsift init)'}")
    srcs = config.sources()
    print(f"{ok(srcs)} sources: {', '.join(srcs) or 'none set'}")
    for s in srcs + config.cfg()["library"]["archive"]:
        if not os.path.exists(config.expand(s)):
            print(f"--  not reachable: {s}")
    print(f"{ok(find_tool('ffmpeg'))} ffmpeg: {find_tool('ffmpeg') or 'not found (needed for previews and compression)'}")
    try:
        import onnxruntime as ort
        from . import media
        print(f"ok  AI extra installed; will run on: {media.providers()[0]}")
        from importlib import metadata
        have = set()
        for d in ("onnxruntime", "onnxruntime-directml", "onnxruntime-gpu"):
            try:
                metadata.version(d); have.add(d)
            except metadata.PackageNotFoundError:
                pass
        gpu = have - {"onnxruntime"}
        if "onnxruntime" in have and gpu:   # e.g. speech to text pulled in the CPU build over the graphics-card one
            g = sorted(gpu)[0]
            print(f"--  the CPU onnxruntime is installed next to {g} and may hide the graphics card. Fix: "
                  f"pip uninstall onnxruntime && pip install --force-reinstall --no-deps {g}")
    except ImportError:
        print("--  AI extra not installed (checksum duplicates only): pip install \"reelsift[ai]\"")
    from . import devices
    print(f"{ok(devices.find_adb())} adb (phones): {devices.find_adb() or 'not found (only needed to import Android phones)'}")
    how = {"exiftool": "winget install OliverBetz.ExifTool / brew install exiftool / apt install libimage-exiftool-perl",
           "ollama": "winget install Ollama.Ollama / brew install ollama / https://ollama.com/download"}
    print(f"{ok(find_tool('exiftool'))} exiftool (metadata in files): "
          f"{find_tool('exiftool') or 'not found, so files get no title, description or people. Install: ' + how['exiftool']}")
    from . import describe
    up = describe.ollama_ok()
    D = config.cfg()["describe"]
    if up:
        print(f"ok  Ollama at {D['ollama_url']}" + ("" if D["enabled"] else " (describe is off: [describe] enabled = true)"))
    elif D["enabled"] or find_tool("ollama"):
        print(f"--  Ollama not answering at {D['ollama_url']}: start it, or install: {how['ollama']}; then: ollama pull {D['model']}")
    if D["enabled"]:
        try:
            import faster_whisper  # noqa: F401
            print("ok  faster-whisper (speech)")
        except ImportError:
            print('--  faster-whisper missing: pip install "reelsift[describe]"')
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
    s = sub.add_parser("import", help="copy phones, cards and cameras in (never changes the device)")
    s.add_argument("--from", dest="source", metavar="FOLDER", help="import this folder (a mounted phone, an old drive ...)")
    s.add_argument("--name", help="folder name for --from (default: the folder's own name)")
    s.add_argument("--only", metavar="SERIAL|LABEL", help="only this phone or card")
    s.add_argument("--list", action="store_true", help="show phones and cards found, and what was imported")
    s.add_argument("--connect", metavar="HOST:PORT", help="phone over Wi-Fi (Wireless debugging)")
    s.add_argument("--pair", nargs=2, metavar=("HOST:PORT", "CODE"), help="pair a phone for Wi-Fi once, with its code")
    s.set_defaults(fn=cmd_import)
    s = sub.add_parser("scan", help="index, analyse and sort"); s.add_argument("--no-ai", action="store_true")
    s.add_argument("--limit", type=int); s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("web", help="Reelsift's page: start it in the background (if needed) and open it; "
                                   "stop; install (Start-menu shortcut, start at sign-in); uninstall")
    s.add_argument("action", nargs="?", default="open", choices=["open", "stop", "install", "uninstall"])
    s.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--lan", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--no-open", action="store_true", help="print the address instead of opening it")
    s.set_defaults(fn=cmd_web)
    s = sub.add_parser("review", help="open the review app"); s.add_argument("--phone", action="store_true")
    s.add_argument("--no-browser", action="store_true"); s.add_argument("--port", type=int); s.set_defaults(fn=cmd_review)
    s = sub.add_parser("people", help="name the people found")
    s.add_argument("--from-digikam", metavar="DIGIKAM4_DB", help="copy the faces you named in digiKam into your known-people folder")
    s.add_argument("--per-person", type=int, default=40); s.set_defaults(fn=cmd_people)
    s = sub.add_parser("describe", help="speech to text and a description of each kept file (local)")
    s.add_argument("--speech", action="store_true", help="speech only"); s.add_argument("--limit", type=int)
    s.set_defaults(fn=cmd_describe)
    sub.add_parser("run", help="import, scan, describe and file, unattended").set_defaults(fn=cmd_run)
    s = sub.add_parser("compress", help="compress what you kept"); s.add_argument("--once", action="store_true")
    s.add_argument("--plan", action="store_true"); s.set_defaults(fn=cmd_compress)
    s = sub.add_parser("refile", help="rename files already filed to the current naming, and write their metadata")
    s.add_argument("--plan", action="store_true", help="only show what would change"); s.set_defaults(fn=cmd_refile)
    sub.add_parser("subjects", help="the subject list, what is in use, and subjects that name the shot").set_defaults(fn=cmd_subjects)
    s = sub.add_parser("tidy", help="move what you dropped aside (never deletes)"); s.add_argument("--to")
    s.add_argument("--apply", action="store_true"); s.add_argument("--undo", action="store_true"); s.set_defaults(fn=cmd_tidy)
    sub.add_parser("status", help="counts and buckets").set_defaults(fn=cmd_status)
    sub.add_parser("export", help="write the plan as CSV").set_defaults(fn=cmd_export)
    s = sub.add_parser("search", help="find moments by describing them"); s.add_argument("text", nargs="+")
    s.add_argument("--top", type=int, default=30); s.set_defaults(fn=cmd_search)
    sub.add_parser("models", help="download the AI models now").set_defaults(fn=cmd_models)
    s = sub.add_parser("autostart", help="start compression at log-in"); s.add_argument("state", choices=["on", "off"])
    s.add_argument("--worker", action="store_true", help="the hub worker instead of compression"); s.set_defaults(fn=cmd_autostart)
    s = sub.add_parser("worker", help="encode videos for a media hub (enroll, editing on|off, pause, resume, status, "
                                      "start, stop, restart, update, log, local on|off)")
    s.add_argument("action", nargs="?", default="run",
                   choices=["run", "enroll", "editing", "pause", "resume", "status", "start", "stop", "restart",
                            "update", "log", "local"])
    s.add_argument("value", nargs="?", help="on | off (for editing and local)")
    s.add_argument("--hub", help="the hub's address, e.g. https://hub.example.com"); s.add_argument("--code", help="one-time code from the hub")
    s.add_argument("--name", help="what this computer is called on the hub (default: its name)")
    s.add_argument("--once", action="store_true", help="one job, then stop"); s.set_defaults(fn=cmd_worker)
    s = sub.add_parser("tray", help="the icon by the clock that shows what the worker is doing here (hide: not until "
                                    "the next sign-in)")
    s.add_argument("action", choices=["show", "hide"], nargs="?", default="show")
    s.add_argument("--serve", action="store_true", help=argparse.SUPPRESS); s.set_defaults(fn=cmd_tray)
    s = sub.add_parser("lan", help="let other computers on the home network reach Reelsift here (Windows: one "
                                   "admin prompt, once)")
    s.add_argument("action", choices=["allow", "status"], nargs="?", default="status"); s.set_defaults(fn=cmd_lan)
    sub.add_parser("doctor", help="check the install").set_defaults(fn=cmd_doctor)
    s = sub.add_parser("test-moments", help="score files and print the result"); s.add_argument("paths", nargs="+"); s.set_defaults(fn=cmd_test_moments)
    a = p.parse_args(argv)
    if a.cmd != "init":
        config.load(a.config)
    if not a.cmd:
        p.print_help(); return
    a.fn(a)
