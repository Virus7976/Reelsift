<div align="center">

<img src="docs/icon.svg" width="112" alt="Reelsift icon">

# Reelsift

**Keep the moments. Lose the rest.**

Point it at years of videos and photos. It finds the footage worth keeping, the copies you forgot you made,<br>
and the hours of pocket footage in between. You decide, from your desk or your couch. Nothing leaves your computer.

[![Release](https://img.shields.io/github/v/release/Virus7976/Reelsift?style=for-the-badge&color=7C4DFF&labelColor=000000&label=release)](https://github.com/Virus7976/Reelsift/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/Virus7976/Reelsift/total?style=for-the-badge&color=7C4DFF&labelColor=000000)](https://github.com/Virus7976/Reelsift/releases)
[![Tests](https://img.shields.io/github/actions/workflow/status/Virus7976/Reelsift/ci.yml?branch=main&style=for-the-badge&color=7C4DFF&labelColor=000000&label=tests)](https://github.com/Virus7976/Reelsift/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-GPL--3.0-7C4DFF?style=for-the-badge&labelColor=000000)](LICENSE)
<br>
[![Windows](https://img.shields.io/badge/Windows-000000?style=for-the-badge&logo=windows&logoColor=white)](#install)
[![macOS](https://img.shields.io/badge/macOS-000000?style=for-the-badge&logo=apple&logoColor=white)](#install)
[![Linux](https://img.shields.io/badge/Linux-000000?style=for-the-badge&logo=linux&logoColor=white)](#install)
[![Android](https://img.shields.io/badge/Android_app-000000?style=for-the-badge&logo=android&logoColor=white)](https://github.com/Virus7976/Reelsift/releases/tag/v1.9.1)

[**Install**](#install) · [**Quick start**](#quick-start) · [**How it decides**](#how-it-decides) · [**Settings**](#settings) · [**Phone app**](#the-phone-app) · [**FAQ**](#faq)

</div>

<br>

## Why

Every camera, phone, drone and editor leaves a trail: the original, the phone copy, the WhatsApp copy, the export, the re-export, the "compressed" version, a proxy, a cache. Some of it is the best day of your year. A lot of it is ten minutes of the inside of a bag.

Duplicate finders only catch files that are byte-for-byte the same. Reelsift looks at **what is in the frame**. It knows a 4K original and its 1080p export are one recording, that six takes of the same jump are one moment, and that a 40-minute clip has four minutes worth keeping. Then it lets you go through all of it in an afternoon, with the obvious calls already made.

<br>

## What you get

<table>
<tr>
<td width="50%" valign="top">

### 🗂️ Every file, sorted
Each file lands in one bucket, with the reason written next to it:

| | |
|---|---|
| **Keep** | Your footage and photos |
| **Decide** | Worth a look: big downloads, rips, archives |
| **Already safe** | An identical copy is in your archive |
| **Duplicate** | A copy of something you're keeping |
| **Junk** | Editor caches, proxies, installers, temp files |
| **System** | Programs and settings: never touched |

</td>
<td width="50%" valign="top">

### 🎞️ Repeats, by what's in the frame
Re-exports, phone copies and near-identical takes are grouped **even with different names, sizes, resolutions and formats**. You see them side by side, with the best take picked for you.

### ✂️ The good parts
Long clips are scored second by second. It finds the highlights, and the dead runs (pocket, floor, covered lens) worth trimming. A good clip is never cut.

</td>
</tr>
<tr>
<td valign="top">

### 📱 Review from your phone
A full-screen, swipe-through view: watch, keep, drop, next. It learns from your choices and stops asking about the obvious ones.

</td>
<td valign="top">

### 🗜️ Compress what you keep
x265 at 1080p by default (any ffmpeg encoder you like), named by date and filed by month. It works locally first and copies to your NAS once it's reachable. It pauses while you game.

</td>
</tr>
</table>

<br>

## How it works

```mermaid
flowchart LR
    A["📁 Your folders<br><sub>read-only</sub>"] --> B["Scan<br><sub>sizes, dates, checksums</sub>"]
    N["🗄️ Your archive / NAS<br><sub>read-only</sub>"] -.-> B
    B --> C["Look<br><sub>scenes, faces,<br>good parts</sub>"]
    C --> D["Sort<br><sub>six buckets,<br>repeat sets</sub>"]
    D --> E["👆 You review<br><sub>computer or phone</sub>"]
    E --> F["Compress<br><sub>what you kept</sub>"]
    E --> G["Tidy<br><sub>move the rest aside,<br>with undo</sub>"]
```

1. **Scan.** Walks your folders and records every file. It only reads, and a re-scan only re-reads what changed.
2. **Look.** Optional, local AI. It samples frames from every video and photo, embeds them with CLIP, finds faces, and scores each second of footage against "a moment worth keeping" vs "nothing happening". Both lists are plain-English phrases you can edit.
3. **Sort.** Combines checksums, your rules, the built-in rules and what the footage looks like into one bucket per file, plus sets of repeats.
4. **Review.** A local web app with a desktop view and a phone view. Every choice is saved instantly and can be undone.
5. **Act.** Nothing happens to your files until you run `compress` (writes new files elsewhere) or `tidy --apply` (moves the files you dropped to a folder you choose, with a one-command undo). **Reelsift never deletes anything.**

<br>

## Install

<table>
<tr><td><b>Windows</b><br><sub>PowerShell</sub></td><td>

```powershell
irm https://raw.githubusercontent.com/Virus7976/Reelsift/main/install.ps1 | iex
```
</td></tr>
<tr><td><b>macOS · Linux</b></td><td>

```sh
curl -fsSL https://raw.githubusercontent.com/Virus7976/Reelsift/main/install.sh | sh
```
</td></tr>
<tr><td><b>Phone</b><br><sub>Android 8+</sub></td><td>

Download **`Reelsift-vX.Y.Z.apk`** from [release 1.9.1](https://github.com/Virus7976/Reelsift/releases/tag/v1.9.1) and open it. It is 44 KB. Newer releases don't include the app for now; it keeps working, and so does [any phone browser](#the-phone-app).
</td></tr>
</table>

The installer finds or installs Python 3.10+ and ffmpeg. It puts Reelsift in its own folder, so nothing else on your machine is affected, and adds `reelsift` to your PATH. Run it again to update.

<details>
<summary><b>Install options and manual install</b></summary>

<br>

| You want | Windows | macOS / Linux |
|---|---|---|
| Default (AI on GPU where possible) | `install.ps1` | `install.sh` |
| Smallest: checksums and rules only, no AI | `install.ps1 -NoAI` | `sh -s -- --no-ai` |
| AI on the CPU only | `install.ps1 -Cpu` | (default on Linux) |
| NVIDIA CUDA | `pip install "reelsift[ai-cuda]"` | `sh -s -- --cuda` |
| Plus names and descriptions: speech to text, Ollama and a vision model (a few GB) | `install.ps1 -Describe` | `pip install "reelsift[describe]"`, then [Ollama](https://ollama.com) and `ollama pull qwen3.5:4b` |

Or with pip / pipx yourself, from a release file or straight from GitHub:

```sh
pipx install "reelsift[ai] @ https://github.com/Virus7976/Reelsift/archive/refs/heads/main.zip"
```

| Extra | Adds | Runs on |
|---|---|---|
| *(none)* | numpy, psutil: about 30 MB | anything with Python |
| `ai` | onnxruntime, PyAV, OpenCV, Pillow (+HEIC) | CPU, or Apple Neural Engine on a Mac |
| `ai-directml` | the same, GPU build | any DirectX 12 GPU on Windows: NVIDIA, AMD, Intel |
| `ai-cuda` | the same, CUDA build | NVIDIA on Linux / Windows |

The AI models (about 750 MB) download on the first scan that needs them, or ahead of time with `reelsift models`.

**Uninstall:** delete `%LOCALAPPDATA%\Programs\Reelsift` (Windows) or `~/.local/share/reelsift` (macOS / Linux), and your work folder `~/.reelsift` if you are done with it.
</details>

<br>

## Quick start

The installer opens Reelsift's page in your browser (later: **Reelsift** in the Start menu, or
`http://127.0.0.1:8770`). Nothing to type:

1. **Folders:** find the folders with your footage. Every folder shows its size, how much of it is video and how many
   videos and photos it holds, biggest first, so the project folders that fill your drives are at the top. **Add** them; **Leave out** skips a folder
   inside one you added.
2. **Scan:** press **Scan now**. It reads (never changes) the folders, finds copies and similar takes, the good parts
   and who's in them. Stop it any time; scanning again carries on where it left off.
3. **Review:** keep, trim or drop, on the computer or your phone.

The page runs in the background, starts when you sign in, and needs no window open. On a computer that encodes for a
media hub, the hub can turn the page and the scan on and off, and keeps them running.

The same from a terminal, if you prefer:

```sh
reelsift import                                # optional: copy a phone, SD card or drone in (never changes the device)
reelsift init "D:/Videos" "D:/Phone backup"   # writes reelsift.toml in this folder: your settings
reelsift scan                                  # index, look, sort (resumable: stop and re-run any time)
reelsift review --phone                        # opens the review app, and prints a link + key for your phone
```

When you're done reviewing:

```sh
reelsift compress            # compress what you kept into ~/Reelsift/Kept (Ctrl+C any time, it resumes)
reelsift tidy                # dry run: shows what would move
reelsift tidy --to "E:/Removed" --apply    # move what you dropped there
reelsift tidy --undo         # changed your mind: everything goes back
```

<br>

## Devices, people and descriptions

<details open>
<summary><b>Import from your phone, cards and drones</b></summary>

<br>

`reelsift import` copies everything it finds into `~/Reelsift/Imports`, one folder per device, and checks every file's size against the device. It never changes or deletes anything on the device, and a second run only copies what is new. The import folder is then scanned like any source.

| Device | How |
|---|---|
| Android phone, USB | Turn on USB debugging, plug in, tap **Allow**. Needs `adb` (`winget install Google.PlatformTools` · `brew install android-platform-tools` · `apt install adb`) |
| Android phone, Wi-Fi | **Wireless debugging** on the phone. Once: `reelsift import --pair HOST:PORT CODE`. Then `reelsift import --connect HOST:PORT` |
| SD card, drone, action camera | Anything mounted with a `DCIM` folder is found by itself |
| Android phone, the app | **Upload** in the Reelsift app (or **Share** to Reelsift from your gallery) sends photos and videos over Wi-Fi while `reelsift review --phone` runs. **Send everything new** skips what your computer already has |
| Anything else | `reelsift import --from "E:/Old phone" --name "Old phone"` |

`reelsift import --list` shows what it finds and what was imported. Which phone folders are copied is `[devices] phone_folders`.
</details>

<details>
<summary><b>Name the people once</b></summary>

<br>

Faces are grouped into people during `scan`. Open the review app and go to **People** (also on the phone): each group shows its faces and a guess. Type a name once and every file with that person gets it. **Stranger** keeps someone out of names; the **×** on a face takes it out of a group that is not them.

Guesses come from your **known people**: a folder with one sub-folder per person and a few photos of each (`[people] known`). Clear matches are named for you. Already named everyone in digiKam? `reelsift people --from-digikam path/to/digikam4.db` fills that folder from your digiKam face tags.
</details>

<details>
<summary><b>Describe what you keep</b> (speech and a local vision model)</summary>

<br>

`reelsift describe` writes down what is said in each video (faster-whisper: `pip install "reelsift[describe]"`) and asks a vision model running in [Ollama](https://ollama.com) on your computer what is happening (`ollama pull qwen3.5:4b`). The people you named are passed in, so it uses their names and never invents any. Each file gets a subject, what is happening, a title, a description, the setting, objects, text in view, mood and search tags. Turn it on with `[describe] enabled = true`.
</details>

<details>
<summary><b>Names and metadata</b></summary>

<br>

`[compress] name` can use what Reelsift learned about each file:

```toml
name = "{yyyy}/{yyyy}-{mm}/{date}_{subject}_{people}_{what}_v{take}"
# 2024/2024-07/2024-07-14_hockey_alex-ben_alex-scores-a-goal_v1.mp4
```

`{subject}` and `{what}` come from `describe`, `{people}` from the names you gave, `{take}` counts up when a name is taken. Empty parts are left out.

**Subjects come from a list**, so your library groups instead of scattering. Left to invent one per file, a vision model gives nearly every file its own subject, and half of them describe the shot (`person-sitting-couch`) rather than what the footage is for. Reelsift offers the model a short list (family, birthday, camping, sports, lawn-care, travel … and `other`) and snaps whatever it answers onto that list: `lawn mowing` becomes `lawn-care`, and anything that fits nothing becomes `other`, where it is easy to spot. Files from the same day and folder share their most common subject, so one shoot files together. Use your own list with `[describe] subjects = [...]`; `reelsift subjects` shows the list and what is in use.

Changed your naming, or described files after they were filed? `reelsift refile --plan` shows what the current settings would call every file already in `output`, and `reelsift refile` renames them there and writes their metadata. It never overwrites a file and never deletes one.

Every filed file gets XMP metadata ([ExifTool](https://exiftool.org) needed): title, description, what was said, keywords, `PersonInImage`, digiKam and Lightroom people tags, and the original path. The output folder also gets `reelsift-index.jsonl`: one JSON line per file with all of it, so any program (or an AI) can read your whole library later.

Photos you keep are filed whole: never re-encoded, never shrunk. With `merge_brackets = true`, a drone's bracketed shots (3 exposures of one scene) become one 16-bit HDR TIFF, and the original shots are left as they were.
</details>

<br>

## How it decides

<details open>
<summary><b>The buckets</b></summary>

<br>

The first matching rule wins, in this order:

1. **Your `keep` rules.** These are always kept, whatever else matches.
2. **System.** Operating-system folders, installed programs, app data. They are never offered for removal.
3. **Your `junk` and `decide` rules**, then the built-in ones:
   - **Junk:** DaVinci Resolve / Premiere / Final Cut / CapCut caches and proxies, `.lrv` and `.thm` GoPro previews, `Thumbs.db`, `.DS_Store`, `._` files, partial downloads, installers.
   - **Decide:** torrents, movie rips, game folders, Google Takeout archives.
4. **Already safe.** The same checksum exists in your `archive`, or the same photo or video by what it shows when AI is on.
5. **Duplicate.** The same checksum is elsewhere in your sources. The copy kept is the one with the best path: `prefer_words` add points (`/projects/`, `/final`), and `avoid_words` take points away (`copy`, `(1)`, `/downloads`, `compressed`).
6. **What the footage looks like** (AI): junk if it is all dead footage, or a suggested trim.
7. Everything else: **Keep**.

Your choices in the review app override all of it.
</details>

<details>
<summary><b>Repeats: when two videos count as "the same"</b></summary>

<br>

Every video gets a visual fingerprint: the average CLIP embedding of its frames. Two videos are a **repeat** when:

| Rule | Default | Setting |
|---|---|---|
| They look nearly identical, whenever they were filmed | similarity ≥ **0.95** | `repeats.same_look` |
| They look very similar **and** were filmed close together | ≥ **0.92** within **3 days** | `repeats.similar_look`, `repeats.similar_days` |

Within a set, Reelsift separates **copies** from **takes**. A *copy* is the same recording saved twice: the same length (within 0.3%), every sampled frame matching at the same moment (≥ 0.86), and a different encoding (resolution, bitrate or format). A copy is always safe to drop; the original is kept.

What it suggests keeping from each set:
- **the best take of each day:** originals beat exports and compressed copies; then resolution, then how good the footage is (score, people in it), then bitrate.
- **every chapter** of a GoPro recording it keeps (`GX01xxxx`, `GX02xxxx` …), because chapters are one continuous recording split by the camera.
- Takes that are all dead footage are never picked.

A set with only one viable take is handled automatically, and you can still re-open it.
</details>

<details>
<summary><b>Good parts and trims</b></summary>

<br>

Each sampled second is compared with your `good_scenes` and `dead_scenes`. Sharpness, motion, brightness and faces count too. From that:

- **Highlights:** the best few moments, shown first in review and on the phone.
- **Trim suggestion:** made only when a clip is mostly nothing. It needs a dead run of at least 30 s, at least 60 s cut in total, and at least 30 % of the clip. A good video is always kept whole.
- **Junk:** the whole clip is dead footage.

All three thresholds are in `[trim]`, and the scene lists are in `[ai]`. Write your own in plain English: `"a surfer riding a wave"`, `"a birthday cake with candles"`, `"a dashcam view of an empty road"`.
</details>

<details>
<summary><b>It learns from you</b></summary>

<br>

After 20 choices (`review.learn_after`), a small model trained only on your choices, on your machine, starts predicting the rest. Where it's at least 85 % sure (`sure_keep` / `sure_delete`), it offers bulk suggestions. You see each one and accept or reject it. The review queue puts the folders it's *least* sure about first, so your time goes where it matters.
</details>

<br>

## The review app

`reelsift review` opens it in your browser at `http://127.0.0.1:8770`.

- **Repeats first:** each set side by side, with the suggested keeper and the space you'd save.
- **Folders:** filmstrip thumbnails, highlights you can play, keep / drop / trim per file or per folder.
- **Bulk approvals:** "Already in your archive", "Duplicate copies", "Junk, caches, installers", each with a sample to check before approving.
- **Undo:** every choice, any time.

### The phone app

Run `reelsift review --phone`. Your computer prints a link and a short key, and it serves only your own Wi-Fi.

1. Open **Reelsift** on your phone and tap **Find my computer**. It checks your Wi-Fi in a few seconds (or paste the link instead).
2. Enter the key. The phone remembers it.
3. Swipe through: each clip plays its best moment, and you tap **Keep** or **Drop**. A long-press on the app icon offers **Change computer**.

No app? The same link works in any phone browser. The app adds discovery, remembers your computer, plays clips without an extra tap, and keeps the screen on.

> The phone only streams short previews. Your footage stays on your computer, the page needs the key, and the server can only be reached from your network.

<br>

## Compression

| | Default | Setting |
|---|---|---|
| Video | x265 (HEVC), CRF 24, `medium`; hardware encoders use 28 | `video_codec`, `crf`, `hw_crf`, `preset`, `extra_video_args` |
| Size | Scaled down to fit 1920 × 1080; never scaled up | `max_long_side`, `max_short_side` |
| 10-bit and HDR | Stay 10-bit, with their colour information (HDR10, HLG, iPhone) | `ten_bit` |
| Audio | Every track and every channel kept; copied when the .mp4 can hold it, otherwise AAC | `audio_copy`, `audio_channels`, `audio_codec`, `audio_bitrate` |
| Extra tracks | GoPro telemetry and timecode kept when the .mp4 can hold them | |
| Metadata | Dates, place and camera tags kept; the comment says which file it came from | `original_note` |
| Name | `2024/2024-07/2024-07-14_GX010042.mp4` | `name`: `{yyyy}` `{mm}` `{dd}` `{date}` `{stem}` |
| Already compressed | HEVC, AV1 or VP9 that is already small enough is copied, never re-encoded. Camera and phone HEVC is usually not: it still shrinks a lot | `copy_if_already`, `copy_max_bpp` |
| Not worth it | If the result is over 95 % of the original, the original is copied instead | `copy_if_ratio_above` |

It is built to run unattended for days:

- **Local first.** It encodes into a staging folder on your computer, and a separate thread copies finished files to `output` (a NAS, say) whenever it's reachable. A dropped network never fails a job. Staging pauses encoding at 150 GB until the copier catches up.
- **Polite.** Runs at below-normal priority, pauses while a game is running (Steam, Epic, Riot, Minecraft and more, plus your own `pause_processes`), and resumes 3 minutes after the game closes.
- **Proven copies.** Every copy, into staging and out to `output`, is read back off the disk and checked against its checksum. The staged file is removed only once its copy matches.
- **Resumable.** Stop it any time. Partial files are cleaned up, and nothing is ever written over an original.
- **Starts itself:** `reelsift autostart on` starts it now and at every log-in (Windows Startup, a macOS LaunchAgent, or a systemd user service).
- **Hardware encoders:** set `video_codec = "hevc_nvenc"`, `"hevc_qsv"`, `"hevc_amf"` or `"hevc_videotoolbox"`. Quality then comes from `hw_crf` (default 28), passed with the right flag for that encoder. NVENC also gets adaptive quantisation and look-ahead.

Something different? `video_codec = "libsvtav1"` and `crf = 32` give you AV1. `max_long_side = 3840` keeps 4K. `preset = "slow"` gives smaller files.

### Encoding for a media hub

`reelsift worker` lends this computer's graphics card to a media hub: a home server that keeps the family's
photos and videos and has videos to shrink. The hub hands out one video at a time; this computer downloads it,
encodes it with the command the hub sends (decoding on the graphics card too, so the CPU stays almost idle), and
uploads the result. The hub checks every result before it replaces anything, and does the work itself when no
computer is free.

```
reelsift worker enroll --hub https://hub.example.com --code <one-time code from the hub>
reelsift worker                  # take jobs until stopped (reelsift autostart on --worker: now and at log-in)
reelsift worker editing on       # no jobs while you edit; the hub sends them to other computers
reelsift worker pause | resume   # no new jobs / jobs again
reelsift worker status | log     # what it's doing, its settings, and its recent log
reelsift worker update           # install the version the hub asks for, after the current job
```

It is as polite as `reelsift compress`: same priority, frozen while a game runs (the hub sees it as "gaming" and
waits), and it resumes downloads and uploads after a dropped connection. Settings: `[worker]`.

**An icon by the clock shows what it is doing here** (Windows, and Linux desktops with tray icons: KDE, Cinnamon,
Xfce, GNOME with its AppIndicator extension). A green play sign: working. Grey lines: nothing to do. Two bars: paused.
An orange exclamation mark: something needs a look, like a worker that isn't running or a hub that can't be reached.
Hover for the current job and how far it is; click for a small window with the job, the latest results and errors, the
connection to the hub, and Pause; right-click for the menu, which also opens Reelsift's page. The icon is a program of
its own that only reads what the worker writes down: hiding it or closing the window never stops work. Windows 11 puts
new icons behind the **^** arrow; drag it out to always see it. `reelsift tray hide` hides it until the next sign-in,
`tray = false` in `[worker]` for good.

**It makes way for you.** On Windows, while you are using the computer (keyboard or mouse in the last 2 minutes)
and other programs need more than 50% of the CPU or 30% of an NVIDIA graphics card for half a minute, the encode is
frozen, not cancelled. It goes on when they've been quiet for 2 minutes, or 2 minutes after you stop. Browsing the
web doesn't come near that.

**Its settings are the same here and on the hub.** Paused, editing, pausing for games, making way for you (and its
two levels) and looking at photos can be changed on the hub's page for this computer, or here with the commands
above; a change here reaches the hub within a minute, and a change on the hub gets here at once (media hub 0.33+).
A hub that doesn't keep them leaves everything as set here.

**The hub can wake it for work, and it goes back to sleep after** (media hub 0.33+; both are set on the hub).
Waking needs Wake-on-LAN switched on in the computer, and another worker on the same network that is awake to send
the signal. It goes to sleep only after 10 minutes without work and 15 without anyone using it, and not while a film
or game keeps it awake or other computers still need its files.

With the AI extra installed, it also looks at photos for the hub when there's nothing to encode: a small batch at a
time, the same faces and CLIP models as `reelsift scan`, each file deleted once looked at, and only the results sent
back (faces, a CLIP embedding for search, a thumbnail). The hub groups the faces into people and makes the library
searchable. `analyse = false` in `[worker]` turns it off.

**It can shrink its own videos too.** A hub that knows this (media hub 0.18+) can pick folders on this computer
from its page for it. This computer first only looks: it walks those folders and sends each video's size, date and
ffprobe output, and changes nothing. Once the hub's owner approves the list, it shrinks them one at a time, before
any of the hub's own jobs:

- It encodes into its scratch folder, then sends the new file's details, frame counts and a full decode's result to
  the hub, which checks them with its own rules.
- Only when the hub says the result is good, the original moves to `_media_holding` at the top of a drive the hub
  chose. That's the same drive, or another one with room when this one is nearly full; then the original is copied
  there and read back before it leaves, so the full drive gets space back. The new file takes its place with the
  original's date. A different extension (an `.avi` becomes an `.mp4`) goes beside it, never over another file.
- **It picks up where it left off.** A journal records each step before it is taken. After a crash, a power cut or
  a restart, the worker finishes the half-done step (or throws away a half-made encode and starts that video again)
  before anything else. A file is never missing, doubled or half written.
- A drive too full for the next step makes that video wait, and the hub shows how much room it needs. Nothing is
  half done.
- **Put back** and **Empty** come from the hub: put back returns the original and moves the shrunk file to holding.
  Empty deletes originals from holding, only those the hub was told about, and only while each still has the
  original's size.
- `reelsift worker local off` (or the switch on the hub's page) means the hub never reads or changes files on this
  computer. `local on` allows it again.

**Helping a full computer.** A computer too full to hold an original and its compressed copy can have every worker
help: the hub writes each checked copy to a destination folder, in the same folders, and the computer's originals
aren't touched (deleting them is a separate step later). Another worker fetches an original straight from that
computer, with a ticket the hub signed for that one file, served only to the home network and only if the file
hasn't changed (on the page's port + 1). If it can't reach it, the computer sends that file to the hub instead.
`lend = false` in `[worker]` turns lending off.

On Windows, other computers can only reach Reelsift (its page, and files for helping) once a firewall rule lets
them in. `reelsift lan allow`, the installer, or the button on the Folders page adds one narrow rule after one
Windows admin prompt: Reelsift's two ports, home network only, Private networks only. Updates never ask again.

It also keeps itself up to date. The hub says which Reelsift its workers should run (`latest`, a version, or
`off`); between jobs the worker installs that release from this repo's GitHub releases, with the extras it already
has, checks the new version starts, and restarts on it. If it doesn't start, the old version is copied back and that
version isn't tried again. Code only ever comes from these releases, never from the hub. A developer install
(`pip install -e`) never updates itself. `auto_update = false` in `[worker]` turns it off.

<br>

## Settings

Everything lives in one `reelsift.toml`. Every key is optional: an empty file works. `reelsift init` writes a commented starter, and [`reelsift.example.toml`](reelsift.example.toml) lists every key with its default.

Reelsift looks for the file here: `--config FILE`, then `$REELSIFT_CONFIG`, then `./reelsift.toml`, then `~/.config/reelsift/reelsift.toml`. Keep one per project, or a single global one.

<details>
<summary><b><code>[library]</code>: what to look at</b></summary>

| Key | Default | |
|---|---|---|
| `sources` | `[]` | Folders to sort. Read-only. |
| `archive` | `[]` | Where your good copies already live (NAS, backup drive). Read-only, never written to. |
| `workdir` | `~/.reelsift` | The index, thumbnails, previews, your choices and logs. |
</details>

<details>
<summary><b><code>[scan]</code></b></summary>

| Key | Default | |
|---|---|---|
| `skip_dirs` | recycle bins, snapshots, `.git`, `node_modules` … | Folder names never entered |
| `min_dup_size_kb` | `64` | Smaller files aren't worth de-duplicating |
| `hash_workers` | `4` | Parallel readers (raise for SSDs, lower for one spinning disk) |
</details>

<details>
<summary><b><code>[rules]</code>: your own rules</b></summary>

| Key | Default | |
|---|---|---|
| `junk` / `decide` / `keep` | `[]` | `{pattern, reason}` regex rules; run before the built-in ones |
| `use_builtin` | `true` | Turn the built-in rules off entirely |
| `prefer_words` | `/projects/`, `/edits/`, `/final` | Which duplicate to keep: these paths win |
| `avoid_words` | `copy`, `(1)`, `/downloads`, `compressed` … | ...and these lose |

Patterns are regular expressions matched against the **lower-case path with forward slashes**, so one rule works on every OS:

```toml
[[rules.keep]]
pattern = "/clients/"
reason  = "Client work"

[[rules.junk]]
pattern = "/screen recordings/.*\\.mov$"
reason  = "Old screen recordings"

[[rules.decide]]
pattern = "\\.(braw|r3d)$"
reason  = "Camera raw: decide by hand"
```
</details>

<details>
<summary><b><code>[ai]</code></b></summary>

| Key | Default | |
|---|---|---|
| `enabled` | `true` | `false` = checksums and rules only: tiny and fast |
| `device` | `auto` | `auto` · `cpu` · `cuda` · `directml` · `coreml` |
| `faces` | `true` | Find faces and group people |
| `decode_threads` | `6` | Videos decoded in parallel |
| `model_url` | Immich's model mirror | Point at your own mirror for offline installs |
| `good_scenes` | 15 phrases | What a moment worth keeping looks like |
| `dead_scenes` | 10 phrases | What "nothing" looks like |
</details>

<details>
<summary><b><code>[repeats]</code> · <code>[trim]</code> · <code>[review]</code></b></summary>

| Key | Default | |
|---|---|---|
| `repeats.same_look` | `0.95` | Always a repeat at or above this similarity |
| `repeats.similar_look` | `0.92` | A repeat at or above this, if filmed within... |
| `repeats.similar_days` | `3` | ...this many days |
| `repeats.copy_frame_match` | `0.86` | Frame-by-frame match for "same recording, saved twice" |
| `repeats.copy_length_tolerance` | `0.003` | Length difference allowed for a copy (0.3 %) |
| `trim.min_dead_run_sec` | `30` | Shortest dead stretch worth cutting |
| `trim.min_cut_sec` | `60` | Smallest total cut worth suggesting |
| `trim.min_cut_fraction` | `0.30` | Smallest share of the clip worth suggesting |
| `review.port` | `8770` | |
| `review.host` | `127.0.0.1` | `--phone` opens it to your network |
| `review.learn_after` | `20` | Choices before bulk suggestions start |
| `review.sure_keep` / `sure_delete` | `0.85` / `0.15` | How sure a suggestion has to be |
| `review.preview_height` | `720` | Size of phone previews |
</details>

<details>
<summary><b><code>[compress]</code></b></summary>

| Key | Default | |
|---|---|---|
| `output` | `~/Reelsift/Kept` | Where compressed files end up (a NAS share works) |
| `staging` | `<workdir>/outbox` | Local folder they are made in first |
| `staging_max_gb` | `150` | Pause encoding above this |
| `name` | `{yyyy}/{yyyy}-{mm}/{date}_{stem}` | Folder and file name template |
| `video_codec` | `libx265` | Any ffmpeg video encoder |
| `crf` | `24` | Quality for software encoders (lower = better, bigger) |
| `hw_crf` | `28` | Quality for hardware encoders (NVENC, Quick Sync, AMF, VideoToolbox) |
| `preset` | `medium` | Encoder speed / size trade-off |
| `extra_video_args` | x265 profile + quiet log | Passed to ffmpeg as-is (x265 only) |
| `max_long_side` / `max_short_side` | `1920` / `1080` | Fit within; never upscaled |
| `audio_codec` / `audio_bitrate` | `aac` / `128k` | For audio that has to be re-encoded; surround gets more |
| `audio_copy` | `true` | Copy audio the .mp4 can hold, untouched |
| `audio_channels` | `0` | `0` keeps every channel; `2` mixes down to stereo |
| `ten_bit` | `keep` | 10-bit / HDR: `keep` (10-bit, colour kept) · `copy` (as it is) · `8bit` |
| `copy_if_already` | `["hevc", "av1", "vp9"]` | Already efficient and small enough: copy, don't re-encode |
| `copy_max_bpp` | `0.1` | What "small enough" means: video bits per pixel per frame. Action-camera HEVC is around 0.3–0.5, x265 at CRF 24 around 0.05 |
| `original_note` | `name` | Where a file came from, in its comment and XMP tags: `name` · `path` (full path) · `none` |
| `copy_if_ratio_above` | `0.95` | Keep the original when compression barely helps |
| `priority` | `below_normal` | `below_normal` · `idle` · `normal` |
| `pause_for_games` | `true` | |
| `pause_processes` | `[]` | More program names (or path parts) that pause it |
| `resume_after_sec` | `180` | Wait after the game closes |
| `keep_awake` | `true` | Stop the computer sleeping mid-job |
| `recheck_minutes` | `10` | How often a running job picks up new choices |
</details>

<details>
<summary><b>Recipes</b></summary>

<br>

**Just find duplicates, as fast as possible:**
```toml
[ai]
enabled = false
```

**A photographer's library, NAS as the archive:**
```toml
[library]
sources = ["~/Pictures", "E:/Card dumps"]
archive = ["//nas/photos"]

[rules]
avoid_words = ["/export", "/lightroom previews", "(1)", "copy"]
```

**GoPro / drone shooter, keep 4K, NVIDIA encoder:**
```toml
[compress]
video_codec = "hevc_nvenc"
hw_crf = 26
max_long_side = 3840
max_short_side = 2160
output = "//nas/video/Kept"
```

**Feeding a photo library that files by month (`2024/2024_07/`), such as an Immich or NAS library:**
```toml
[compress]
video_codec = "hevc_nvenc"
output = "//nas/photos/inbox"
name = "{yyyy}/{yyyy}_{mm}/{stem}"
```
If something on the NAS files incoming videos itself, point `output` at its drop folder and use `name = "{stem}"`.

**Dashcam: only keep moments with something happening:**
```toml
[ai]
faces = false
good_scenes = ["a near miss with another car", "an animal on the road", "a beautiful mountain road"]
dead_scenes = ["an empty highway", "a parked car view of a car park", "a dark night road"]
```
</details>

<br>

## Commands

| Command | What it does |
|---|---|
| `reelsift web` | Open Reelsift's page (starts it in the background if needed). `stop`; `install` adds the Start-menu shortcut and starts it at sign-in |
| `reelsift init [folders…]` | Write a starter `reelsift.toml` (`--global` for `~/.config/reelsift/`) |
| `reelsift import` | Copy phones, cards and drones in. `--list`, `--from DIR`, `--connect`/`--pair` for Wi-Fi |
| `reelsift scan` | Index, look and sort. `--no-ai` for checksums and rules only |
| `reelsift review` | Open the review app. `--phone` to use it from your phone too |
| `reelsift status` | Counts and sizes per bucket |
| `reelsift search "words"` | Find moments by describing them |
| `reelsift people` | List the people found. `--from-digikam DB` fills your known-people folder |
| `reelsift describe` | Speech to text and a description of each kept file. `--speech`, `--limit N` |
| `reelsift run` | Everything that needs no one at the keyboard: import, scan, describe, file what you already kept |
| `reelsift compress` | Compress what you kept. `--plan` to see the list, `--once` to stop when done |
| `reelsift refile` | Rename files already in `output` to the current naming and write their metadata. `--plan` to see it first |
| `reelsift subjects` | The subject list names are chosen from, what is in use, and answers that described the shot |
| `reelsift tidy` | Show what you dropped. `--to DIR --apply` moves it, `--undo` puts it back |
| `reelsift export` | The whole plan as a CSV, for a spreadsheet or your own scripts |
| `reelsift models` | Download the AI models now (for offline use later) |
| `reelsift worker` | Encode videos for a media hub. `enroll --hub URL --code CODE`, `editing on\|off`, `pause`, `resume`, `status`, `log`, `update`, `start`, `stop`, `restart`, `--once` |
| `reelsift tray` | Show the icon by the clock (it starts with the worker). `hide` hides it until the next sign-in |
| `reelsift autostart on\|off` | Run compression now and at log-in (`--worker`: the hub worker); only one of each runs at a time |
| `reelsift doctor` | Check the install: Python, ffmpeg, GPU, settings, folders |

<br>

## Privacy and safety

- **Local.** Scanning, AI, review and compression all run on your computer. Network traffic is limited to a one-time model download and, if you turn it on, your phone on your Wi-Fi.
- **Read-only until you act.** Sources and archives are only read. `compress` writes new files to `output`. `tidy` moves files only with `--apply`, into a folder you choose, logging every move so `--undo` can put each one back.
- **Never deletes.** There is no delete command. Emptying the tidy folder is up to you, whenever you're sure.
- **Private review.** By default the review app only answers your own computer. With `--phone`, every other device needs a random key (compared in constant time, stored in your work folder). Opening a file in your file manager works only from the computer itself.
- **Your data stays in one folder:** `~/.reelsift`. Delete it and Reelsift has forgotten everything.

<br>

## FAQ

<details><summary><b>How long does a scan take?</b></summary><br>

Checksums run at about your disk's read speed. With AI on, a modern GPU gets through several hours of footage per hour; a CPU is slower but works. Every stage is resumable, so you can stop and re-run `reelsift scan` any time, and it only does new or changed files. `--limit 200` tries it on a few files first.
</details>

<details><summary><b>Will it work without a GPU, or on a small machine?</b></summary><br>

Yes. Without the AI extra it needs only numpy and psutil, and it runs anywhere Python 3.10 does (a Raspberry Pi or a NAS included). With AI on a CPU it is slower but gives the same results.
</details>

<details><summary><b>Which formats?</b></summary><br>

Anything ffmpeg reads: MP4, MOV, MKV, AVI, MTS, 360 and GoPro files, and more. Photos: JPEG, PNG, HEIC/HEIF, WebP, TIFF, plus camera raw for checksums and rules.
</details>

<details><summary><b>Can I sort a NAS directly?</b></summary><br>

Yes. Add the share to `sources` (`//nas/share/...` or a mapped drive). For speed, put `workdir` on a local disk.
</details>

<details><summary><b>Is there an iPhone app?</b></summary><br>

Not yet. The same review link works in Safari, though: run `reelsift review --phone` and open the link on your iPhone.
</details>

<details><summary><b>I approved something by mistake.</b></summary><br>

Undo it in the review app. If you already ran `tidy --apply`, `reelsift tidy --undo` moves everything back to where it was.
</details>

<br>

## Under the hood

| Part | Built with |
|---|---|
| Core | Python 3.10+, SQLite, numpy. No server, no database to install |
| Vision | [CLIP ViT-B/32](https://github.com/openai/CLIP) and [InsightFace buffalo_l](https://github.com/deepinsight/insightface) as ONNX, from [Immich](https://github.com/immich-app/immich)'s model mirror, on ONNX Runtime |
| Video | PyAV for frames, ffmpeg for previews and compression |
| Review app | One self-contained HTML page each for desktop and phone, served by Python's standard library |
| Phone app | Kotlin, the platform WebView and nothing else: 44 KB, no libraries, no tracking |

> **Model licences:** CLIP is MIT-licensed. InsightFace's `buffalo_l` face models are released for **non-commercial research use**. For commercial use, set `ai.faces = false` and everything else still works.

<br>

## Building and releasing

```sh
pip install -e ".[dev,ai]" && pytest      # the Python side
cd android && ./gradlew :app:testDebugUnitTest :app:assembleDebug   # the phone app (JDK 17+, Android SDK 36)
```

Releases are built by GitHub Actions. To make one:

1. Once: `scripts/make-signing-key.ps1` makes the app's signing key and walks you through saving it as two repository secrets.
2. Write `docs/releases/vX.Y.Z.md`.
3. `scripts/release.ps1 -Version X.Y.Z` bumps every version, tags and pushes.

The workflow runs every test, builds the APK, wheel and source package, attests them, and publishes the release. Check any download with `gh attestation verify <file> -R Virus7976/Reelsift`.

<br>

<div align="center">

**[GPL-3.0](LICENSE)** · Made for everyone with a drive full of footage they'll "sort out one day".

</div>
