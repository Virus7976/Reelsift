"""Import from devices: Android phones (USB or Wi-Fi, through ADB), and camera cards, drones and action
cameras (anything with a DCIM folder). Also any folder you point it at.

Everything is copied into one folder per device under `[devices] import_to`, keeping the device's own folder
layout. Every file is checked by size against the device, and copied again if it is missing or wrong.
Nothing on the device is changed or deleted. Run it again any time: only new files are copied.

The import folder is a source automatically, so `reelsift scan` picks it up.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time

from .config import cfg, expand
from .util import NO_WINDOW, MAC, WINDOWS, human, log, now

MANIFEST = ".reelsift-import.json"


def import_root() -> str:
    return expand(cfg()["devices"]["import_to"])


def safe_name(s: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", s).strip(" .") or "device"


def _manifest(folder: str) -> dict:
    try:
        with open(os.path.join(folder, MANIFEST), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_manifest(folder: str, m: dict) -> None:
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, MANIFEST + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f, indent=1)
    os.replace(tmp, os.path.join(folder, MANIFEST))


def _missing(files: dict[str, int], dest: str) -> list[str]:
    """Device files (relative path -> size) not yet in dest at the right size."""
    out = []
    for rel, size in files.items():
        p = os.path.join(dest, *rel.split("/"))
        try:
            if os.path.getsize(p) != size:
                out.append(rel)
        except OSError:
            out.append(rel)
    return out


def _finish(name: str, dest: str, files: dict[str, int], kind: str, ident: str) -> bool:
    bad = _missing(files, dest)
    m = _manifest(dest)
    m.update(device=name, kind=kind, id=ident, last_import=now(), files=len(files),
             bytes=sum(files.values()), failed=bad[:500])
    _save_manifest(dest, m)
    if bad:
        log(f"{name}: NOT complete. {len(bad)} of {len(files)} files could not be copied. Run reelsift import again.")
        for r in bad[:20]:
            log(f"   {r}")
        return False
    log(f"{name}: all {len(files):,} files are in {dest} ({human(sum(files.values()))}), each one checked. "
        "Nothing on the device was changed.")
    return True


# ---------------------------------------------------------------- Android, through ADB
def find_adb() -> str | None:
    home = os.path.expanduser("~")
    for p in (shutil.which("adb"),
              os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe") if WINDOWS else None,
              os.path.join(home, "Library", "Android", "sdk", "platform-tools", "adb") if MAC else None,
              os.path.join(home, "Android", "Sdk", "platform-tools", "adb")):
        if p and os.path.isfile(p):
            return p
    return None


def _adb(*args, serial: str | None = None, timeout: float | None = None) -> subprocess.CompletedProcess:
    adb = find_adb()
    if not adb:
        raise SystemExit("adb not found. Install Android platform tools: Windows `winget install Google.PlatformTools`, "
                         "macOS `brew install android-platform-tools`, Linux `sudo apt install adb`.")
    cmd = [adb] + (["-s", serial] if serial else []) + list(args)
    return subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)


def phones() -> list[dict]:
    """Phones that trust this computer. Emulators are left out."""
    if not find_adb():
        return []
    out = _adb("devices", "-l", timeout=30).stdout.decode("utf-8", "replace")
    found = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2 or parts[0].startswith("emulator-"):
            continue
        info = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        found.append(dict(serial=parts[0], state=parts[1], model=info.get("model", "").replace("_", " ")))
    return found


def connect(address: str, pair_code: str | None = None) -> None:
    """Wi-Fi: Android 11+ 'Wireless debugging'. Pair once with the code the phone shows, then connect."""
    if pair_code:
        r = _adb("pair", address, pair_code, timeout=60)
        log((r.stdout + r.stderr).decode("utf-8", "replace").strip())
        return
    r = _adb("connect", address, timeout=60)
    msg = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
    log(msg)
    if "connected" not in msg:
        raise SystemExit("Could not connect. On the phone: Settings > Developer options > Wireless debugging. "
                         "Pair first with: reelsift import --pair HOST:PORT CODE")


def _phone_list(serial: str, folders: list[str]) -> dict[str, int]:
    """Every file under the folders, as relative path -> size. One adb call per folder, with an end marker:
    a long listing sent in one go was cut short over Wi-Fi and lost whole folders without an error."""
    files = {}
    for r in folders:
        cmd = (f'if [ -d "/sdcard/{r}" ]; then find "/sdcard/{r}" -type f -exec stat -c "%s|%n" {{}} + 2>/dev/null; '
               f'echo "@@END"; else echo "@@NONE"; fi')
        out = _adb("shell", cmd, serial=serial, timeout=1800).stdout.decode("utf-8", "replace")
        if "@@NONE" in out:
            continue
        if "@@END" not in out:
            raise SystemExit(f"Listing /sdcard/{r} was cut short. Nothing more was copied. Run reelsift import again.")
        n = 0
        for line in out.splitlines():
            size, _, path = line.strip().partition("|")
            if path.startswith("/sdcard/") and size.isdigit():
                files[path[len("/sdcard/"):]] = int(size); n += 1
        log(f"  {r}: {n:,} files")
    return files


def import_phone(serial: str, model: str = "") -> bool:
    folders = cfg()["devices"]["phone_folders"]
    name = safe_name(f"{model or 'Phone'} {serial[-5:]}")
    dest = os.path.join(import_root(), name)
    log(f"{name}: listing {', '.join(folders)} ...")
    files = _phone_list(serial, folders)
    todo = _missing(files, dest)
    log(f"{name}: {len(files):,} files ({human(sum(files.values()))}), {len(todo):,} to copy")
    # A folder with much to copy goes in one pull (full USB speed); the rest file by file.
    for r in folders:
        n_all = sum(1 for f in files if f.startswith(r + "/"))
        n_todo = sum(1 for f in todo if f.startswith(r + "/"))
        if n_todo and n_todo > 50 and n_todo > n_all * 0.3:
            target = os.path.join(dest, *r.split("/")[:-1])
            os.makedirs(target, exist_ok=True)
            log(f"  copying {r} ({n_todo:,} files) ...")
            t0 = time.time()
            p = _adb("pull", "-a", f"/sdcard/{r}", target, serial=serial)
            if p.returncode != 0 and time.time() - t0 < 5:
                log("  adb stopped at once: " + (p.stdout + p.stderr).decode("utf-8", "replace").strip()[-300:])
                return _finish(name, dest, files, "android", serial)
    for attempt in (1, 2, 3):
        todo = _missing(files, dest)
        if not todo:
            break
        log(f"  {len(todo):,} files to copy one by one (pass {attempt})")
        for rel in todo:
            p = os.path.join(dest, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            _adb("pull", "-a", "/sdcard/" + rel, p, serial=serial)
    return _finish(name, dest, files, "android", serial)


# ---------------------------------------------------------------- cards, drones, cameras, any folder
def cards() -> list[dict]:
    """Mounted drives that look like a camera card: removable (or under /Volumes, /media) with a DCIM folder."""
    try:
        import psutil
    except ImportError:
        return []
    found = []
    for part in psutil.disk_partitions(all=False):
        mp = part.mountpoint
        removable = "removable" in part.opts or mp.startswith(("/Volumes/", "/media/", "/run/media/"))
        if not removable or not os.path.isdir(os.path.join(mp, "DCIM")):
            continue
        label = ""
        if WINDOWS:
            try:
                import ctypes
                buf = ctypes.create_unicode_buffer(261)
                ctypes.windll.kernel32.GetVolumeInformationW(mp, buf, 261, None, None, None, None, 0)
                label = buf.value
            except Exception:
                pass
        else:
            label = os.path.basename(mp.rstrip("/"))
        found.append(dict(path=mp, label=label or "Card"))
    return found


def _list_folder(root: str, folders: list[str] | None) -> dict[str, int]:
    files = {}
    tops = [os.path.join(root, f) for f in folders if os.path.isdir(os.path.join(root, f))] if folders else [root]
    for top in tops:
        for d, dirs, names in os.walk(top):
            dirs[:] = [x for x in dirs if not x.startswith(".") and x.lower() not in ("$recycle.bin", "system volume information")]
            for n in names:
                if n == MANIFEST or n.startswith("._"):
                    continue
                p = os.path.join(d, n)
                try:
                    files[os.path.relpath(p, root).replace("\\", "/")] = os.path.getsize(p)
                except OSError:
                    pass
    return files


def import_folder(root: str, name: str, folders: list[str] | None = None, kind: str = "folder") -> bool:
    root = expand(root)
    dest = os.path.join(import_root(), safe_name(name))
    if os.path.abspath(dest).lower().startswith(os.path.abspath(root).lower()):
        raise SystemExit("The import folder is inside the folder being imported. Pick another import_to.")
    files = _list_folder(root, folders)
    todo = _missing(files, dest)
    log(f"{name}: {len(files):,} files ({human(sum(files.values()))}), {len(todo):,} to copy")
    for i, rel in enumerate(todo, 1):
        src = os.path.join(root, *rel.split("/")); dst = os.path.join(dest, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        part = dst + ".part"
        try:
            shutil.copy2(src, part)
            if os.path.getsize(part) == files[rel]:
                os.replace(part, dst)
        except OSError as e:
            log(f"  could not copy {rel}: {e}")
        finally:
            if os.path.exists(part):
                os.remove(part)
        if i % 200 == 0:
            log(f"  {i:,}/{len(todo):,}")
    return _finish(name, dest, files, kind, root)


# ---------------------------------------------------------------- command
def listing() -> None:
    print(f"Imports go to: {import_root()}")
    ps = phones()
    for p in ps:
        note = {"unauthorized": "  (tap Allow on the phone)", "offline": "  (reconnect the cable)"}.get(p["state"], "")
        print(f"  phone  {p['model'] or '?':<20} {p['serial']}{note}")
    for c in cards():
        print(f"  card   {c['label']:<20} {c['path']}")
    if not ps and not find_adb():
        print("  (adb is not installed, so phones are not looked for)")
    if os.path.isdir(import_root()):
        for d in sorted(os.listdir(import_root())):
            m = _manifest(os.path.join(import_root(), d))
            if m:
                print(f"  imported  {d}: {m.get('files', 0):,} files, last {m.get('last_import', '?')}"
                      + (f", {len(m['failed'])} FAILED" if m.get("failed") else ""))


def run(source: str | None = None, name: str | None = None, only: str | None = None) -> int:
    ok = True
    if source:
        ok = import_folder(source, name or os.path.basename(os.path.abspath(expand(source))) or "Folder")
        return 0 if ok else 3
    did = False
    for p in phones():
        if only and only not in (p["serial"], p["model"]):
            continue
        if p["state"] != "device":
            log(f"{p['serial']}: {p['state']}. Unlock the phone and tap Allow for USB debugging, then run this again.")
            ok = False; continue
        ok = import_phone(p["serial"], p["model"]) and ok; did = True
    for c in cards():
        if only and only not in (c["label"], c["path"]):
            continue
        ok = import_folder(c["path"], c["label"], cfg()["devices"]["card_folders"], "card") and ok; did = True
    if not did:
        log("No phone or camera card found. Plug one in (phone: USB debugging on), or: reelsift import --from FOLDER")
        return 1
    log("import done. Next: reelsift scan")
    return 0 if ok else 3


# ---------------------------------------------------------------- uploads from the phone app
def _device_folder(device: str) -> str:
    """The import folder for a phone that uploads from the app. A phone also imported over USB gets the same
    folder ("Pixel-8" from the app finds "Pixel 8 4F2QA" from adb), so its files stay together."""
    root = import_root(); name = safe_name(device or "Phone")
    if not os.path.isdir(os.path.join(root, name)) and os.path.isdir(root):
        want = name.replace("-", " ").lower() + " "
        same = [d for d in os.listdir(root) if d.replace("-", " ").lower().startswith(want) and os.path.isdir(os.path.join(root, d))]
        if len(same) == 1:
            return os.path.join(root, same[0])
    return os.path.join(root, name)


def _upload_target(device: str, rel: str) -> str:
    """Where an uploaded file goes: the import folder, one folder per device, the phone's own layout below it.
    The path can never leave that device's folder."""
    base = os.path.realpath(_device_folder(device))
    parts = [safe_name(p) for p in re.split(r"[\\/]+", rel or "") if p not in ("", ".", "..")]
    if not parts:
        raise ValueError("empty file name")
    dst = os.path.realpath(os.path.join(base, *parts))
    if not dst.startswith(base + os.sep):
        raise ValueError("bad file name")
    return dst


def _have(dst: str, size: int) -> bool:
    """Is this file here already at this size, under its own name or a ' (2)' name given on a clash?"""
    if os.path.isfile(dst) and os.path.getsize(dst) == size:
        return True
    b, e = os.path.splitext(dst); n = 2
    while os.path.exists(f"{b} ({n}){e}"):
        if os.path.getsize(f"{b} ({n}){e}") == size:
            return True
        n += 1
    return False


def upload_allowed(rel: str) -> bool:
    """Only the phone folders you chose ([devices] phone_folders) come in on their own; files you picked or
    shared by hand arrive under Uploads/. Anything else (Documents, Music: notes apps keep files there) is refused."""
    first = re.split(r"[\\/]+", (rel or "").strip("/\\"))
    allowed = [f.strip("/").lower() for f in cfg()["devices"]["phone_folders"]] + ["uploads"]
    path = "/".join(first).lower()
    return any(path == a or path.startswith(a + "/") for a in allowed)


def upload_needed(device: str, files: list[dict]) -> list[str]:
    """Of the files the phone offers ({rel, size}), the ones allowed and not here yet at that size."""
    need = []
    for f in files:
        if not upload_allowed(f.get("rel", "")):
            continue
        try:
            p = _upload_target(device, f["rel"])
        except ValueError:
            continue
        if not _have(p, int(f["size"])):
            need.append(f["rel"])
    return need


def receive_upload(device: str, rel: str, size: int, mtime_ms: int | None, stream) -> str:
    """Write one uploaded file: into .part first, size-checked, then put in place. Never writes over a different
    file of the same name: that one keeps its place and the new one gets ' (2)'."""
    if not upload_allowed(rel):
        raise ValueError(f"not a folder this computer takes from phones: {rel}")
    dst = _upload_target(device, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if _have(dst, size):
        while size > 0:   # already here: drain the body so the connection stays usable
            chunk = stream.read(min(1 << 20, size))
            if not chunk:
                break
            size -= len(chunk)
        return dst
    part = dst + ".part"
    got = 0
    try:
        with open(part, "wb") as f:
            while got < size:
                chunk = stream.read(min(1 << 20, size - got))
                if not chunk:
                    break
                f.write(chunk); got += len(chunk)
        if got != size:
            raise IOError(f"upload cut short: {got} of {size} bytes")
        if mtime_ms:
            os.utime(part, (mtime_ms / 1000, mtime_ms / 1000))
        final = dst; n = 2
        b, e = os.path.splitext(dst)
        while os.path.exists(final):
            final = f"{b} ({n}){e}"; n += 1
        os.replace(part, final)
        folder = _device_folder(device)
        m = _manifest(folder)
        m.update(device=device, kind="app upload", last_import=now(), failed=[])
        m["files"] = int(m.get("files", 0)) + 1; m["bytes"] = int(m.get("bytes", 0)) + size
        _save_manifest(folder, m)
        return final
    finally:
        if os.path.exists(part):
            os.remove(part)
