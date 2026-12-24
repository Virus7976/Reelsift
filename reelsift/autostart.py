"""Start compression (or the hub worker) by itself when you log in, so a long job carries on after restarts.

Windows: a shortcut script in your Startup folder.  macOS: a LaunchAgent.  Linux: a systemd user service.
"""
from __future__ import annotations

import os
import subprocess
import sys

from . import config
from .util import MAC, WINDOWS

NAME = "reelsift-compress"
WHAT = {"compress": ("reelsift-compress", "compress the videos you chose to keep", "Compression"),
        "worker": ("reelsift-worker", "encode videos for the media hub", "The hub worker"),
        "web": ("reelsift-web", "keep Reelsift's page running", "Reelsift's page")}
ARGS = {"web": ["web", "--serve"]}


def _cmd(what: str = "compress") -> list[str]:
    exe = sys.executable
    if WINDOWS and exe.lower().endswith("python.exe") and os.path.exists(exe[:-10] + "pythonw.exe"):
        exe = exe[:-10] + "pythonw.exe"
    cmd = [exe, "-m", "reelsift"]
    if config.path():
        cmd += ["--config", config.path()]
    return cmd + ARGS.get(what, [what])


def _paths(what: str = "compress") -> str:
    NAME = WHAT[what][0]
    if WINDOWS:
        return os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", "Startup", f"{NAME}.cmd")
    if MAC:
        return os.path.expanduser(f"~/Library/LaunchAgents/app.{NAME}.plist")
    return os.path.expanduser(f"~/.config/systemd/user/{NAME}.service")


def enable(what: str = "compress") -> None:
    NAME, desc, label = WHAT[what]
    p = _paths(what); os.makedirs(os.path.dirname(p), exist_ok=True); cmd = _cmd(what)
    if WINDOWS:
        line = " ".join(f'"{c}"' for c in cmd)
        open(p, "w").write(f'@echo off\r\nrem Reelsift: {desc}\r\nstart "" /min {line}\r\n')
        # the Startup folder only runs at the next sign-in: start it now too (a second copy stops by itself)
        subprocess.Popen(cmd, creationflags=0x00000008 | 0x00000200 | 0x08000000, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif MAC:
        args = "".join(f"<string>{c}</string>" for c in cmd)
        open(p, "w").write(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>app.{NAME}</string>
<key>ProgramArguments</key><array>{args}</array><key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
<key>LowPriorityIO</key><true/><key>ProcessType</key><string>Background</string></dict></plist>
""")
        subprocess.run(["launchctl", "load", "-w", p], check=False)
    else:
        open(p, "w").write(f"""[Unit]
Description=Reelsift: {desc}

[Service]
ExecStart={' '.join(cmd)}
Restart=on-failure
Nice=10

[Install]
WantedBy=default.target
""")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        subprocess.run(["systemctl", "--user", "enable", "--now", NAME], check=False)
    print(f"{label} is starting now, and starts by itself at log-in ({p}).")


def disable(what: str = "compress") -> None:
    NAME, _, label = WHAT[what]
    p = _paths(what)
    if MAC and os.path.exists(p):
        subprocess.run(["launchctl", "unload", "-w", p], check=False)
    if not WINDOWS and not MAC:
        subprocess.run(["systemctl", "--user", "disable", "--now", NAME], check=False)
    if os.path.exists(p):
        os.remove(p)
    print(f"{label} no longer starts by itself.")


def menu_shortcut(on: bool = True) -> str:
    """A "Reelsift" entry in the Start menu (Windows) or the applications menu (Linux) that opens the page."""
    exe = sys.executable
    if WINDOWS and exe.lower().endswith("python.exe") and os.path.exists(exe[:-10] + "pythonw.exe"):
        exe = exe[:-10] + "pythonw.exe"
    args = ["-m", "reelsift"] + (["--config", config.path()] if config.path() else []) + ["web"]
    if WINDOWS:
        p = os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", "Reelsift.lnk")
        if not on:
            if os.path.exists(p):
                os.remove(p)
            return p
        arg_line = " ".join(f'"{a}"' if " " in a else a for a in args).replace("'", "''")
        q = lambda x: x.replace("'", "''")  # noqa: E731
        ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(p)}');$s.TargetPath='{q(exe)}';"
              f"$s.Arguments='{arg_line}';$s.Description='Open Reelsift';$s.Save()")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False, creationflags=0x08000000)
    elif MAC:
        return ""                       # macOS: open http://127.0.0.1:8770 (an app bundle comes later)
    else:
        p = os.path.expanduser("~/.local/share/applications/reelsift.desktop")
        if not on:
            if os.path.exists(p):
                os.remove(p)
            return p
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write("[Desktop Entry]\nType=Application\nName=Reelsift\nComment=Open Reelsift\n"
                    f"Exec={exe} {' '.join(args)}\nTerminal=false\nCategories=AudioVideo;Video;\n")
    print(f"Shortcut {'added' if on else 'removed'}: {p}")
    return p
