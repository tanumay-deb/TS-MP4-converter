<div align="center">

<img src="assets/icon.png" alt="" width="96">

# TS to MP4 Converter

**Batch-convert TV recordings and other videos to MP4, MKV, MOV or WebM, or pull out just the audio.**<br>
Fast, free, and nothing else to install.

[![Latest release](https://img.shields.io/github/v/release/tanumay-deb/TS-MP4-converter?label=latest&color=2563eb)](https://github.com/tanumay-deb/TS-MP4-converter/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/tanumay-deb/TS-MP4-converter/total?color=7c3aed)](https://github.com/tanumay-deb/TS-MP4-converter/releases)
[![Tests](https://github.com/tanumay-deb/TS-MP4-converter/actions/workflows/ci.yml/badge.svg)](https://github.com/tanumay-deb/TS-MP4-converter/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-16a34a)](LICENSE)
![Runs on Windows, macOS and Linux](https://img.shields.io/badge/runs%20on-Windows%20%7C%20macOS%20%7C%20Linux-64748b)

<a href="https://apps.microsoft.com/detail/9P46DT0NLVWV?referrer=appbadge&mode=direct"><img src="https://get.microsoft.com/images/en-us%20dark.svg" width="200" alt="Get it from Microsoft"></a>

[Installer or portable zip](https://github.com/tanumay-deb/TS-MP4-converter/releases/latest) · [What's new](CHANGELOG.md) · [Report a problem](https://github.com/tanumay-deb/TS-MP4-converter/issues) · [Send feedback](https://docs.google.com/forms/d/e/1FAIpQLSfWqDBaixb86yIZpCTIWi7qgdc51QH50MmLIRZjrljdROA5mQ/viewform)

<img src="assets/screenshot.png" alt="The app converting a batch of recordings: two done with their new sizes, two converting, five waiting, with the time left at the bottom" width="900">

</div>

## ✨ Highlights

- ⚡ **Seconds, not hours.** Fast mode copies the video instead of re-encoding it: 100–500× realtime, nothing lost.
- 🛟 **Copes with broken recordings.** Auto mode re-encodes when a copy fails, and `.ts` files with junk glued to the front convert anyway.
- 🎮 **Uses your graphics card.** NVIDIA NVENC, Intel Quick Sync and AMD AMF are found and used for re-encoding.
- 🗂️ **Built for big batches.** Drop in whole folders, convert several files at once, reorder the list mid-batch and see the total time left.
- 🎧 **Your choice of audio.** Keep one language of a TV recording, or extract the sound to MP3, M4A, WAV, FLAC or Opus.
- 📦 **Nothing else to install.** ffmpeg and ffprobe are built in, and the installed app updates itself in one click.

## 📥 Install

### Microsoft Store (recommended)

Get **TS-Converter** from the [Microsoft Store](https://apps.microsoft.com/detail/9P46DT0NLVWV). Microsoft signs it, so Windows shows no warning, and the Store keeps it up to date. Or from a terminal:

```powershell
winget install TS-Converter
```

If winget finds more than one app, use the Store ID: `winget install 9P46DT0NLVWV`.

### Windows installer

1. Download **`TSConverter-<version>-setup.exe`** from the [latest release](https://github.com/tanumay-deb/TS-MP4-converter/releases/latest).
2. Run it. It adds a Start Menu (and optional desktop) shortcut and an uninstaller. The installer isn't signed yet, so Windows may say "Windows protected your PC": click **More info → Run anyway**.
3. That's it: no Python, no ffmpeg. The app keeps itself up to date from then on.

> [!NOTE]
> `winget install tsconverter`, which installs this version, is waiting for Microsoft's review
> ([microsoft/winget-pkgs#508375](https://github.com/microsoft/winget-pkgs/pull/508375)).
> Until then, use the Store command above.

### Portable

Grab **`TSConverter-<version>-portable.zip`** from the same page, unzip it anywhere and run `TSConverter.exe`.

### With pipx (Windows, macOS, Linux)

Needs Python 3.9+ and [pipx](https://pipx.pypa.io/):

```bash
pipx install git+https://github.com/tanumay-deb/TS-MP4-converter.git
ts-mp4-converter
```

### From source

```bash
git clone https://github.com/tanumay-deb/TS-MP4-converter.git
cd TS-MP4-converter
pip install -r requirements.txt
python app.py
```

On Windows you can also just double-click `run.bat`.

## 🧰 Features

**Converting**

- **Presets** in **Convert to**: a fast copy to MP4 (same quality), a smaller MP4 (H.265), an MP4 for phones (720p), the smallest MP4 (AV1) or MP3. **Custom…** shows every choice below
- **Inputs:** `.ts`, `.m2ts`, `.mts`, `.mkv`, `.mp4`, `.mov`, `.avi`, `.flv`, `.webm`, `.wmv`, `.m4v`, `.mpg`, `.mpeg`
- **Outputs:** MP4, MKV, MOV or WebM, or audio only: MP3, M4A, WAV, FLAC or Opus (the **Format** dropdown)
- **Three modes:** Fast (copy only), Auto (copy, re-encode if needed) or Re-encode
- **Re-encoding:** H.264, H.265 or AV1, five quality levels or a size each file must fit in, and an optional resolution (1080p, 720p, 480p)
- **Join** a recording's parts (00001.ts, 00002.ts…) into one file: select them, then Convert → **Join** (Ctrl+J)
- **GPU acceleration**, auto-detected: NVENC / Quick Sync / AMF
- **Broken sources:** Auto re-encodes when a copy stalls or fails
- **Junk-prefixed `.ts` files** (e.g. a 1×1 PNG glued in front of the real stream) are detected and converted anyway
- **Output check:** every conversion is probed with ffprobe, so silently broken files are flagged

**Managing a batch**

- **Drag and drop** files or whole folders, or use **Add files** / **Add folder** (searches subfolders), or Explorer's **Open with** / **Send to**
- **Watch a folder** (Settings): new recordings there convert by themselves
- **Converted before:** files the history says you converted already are marked and skipped (**Convert again** redoes one)
- **Parallel conversion**, 1–8 files at once
- **Sort** by clicking a column header, **drag to reorder**, or right-click → **Convert next**. Files convert in list order, even when you change it mid-batch
- **Remove files mid-batch**, also while paused
- **Pause / Resume** (running files are suspended, waiting ones held), **Cancel** any time (partial files are cleaned up), **Retry failed** in one click
- **Per-file stats:** length (as soon as a file is added), progress, speed, time left, and the size after converting ("1.2 GB (-74%)"). The bottom bar shows the number of files, their total size and length, and the time left for the whole batch; the taskbar button and the window title show the progress
- **When a batch is done:** a notification when you're in another app, a sound when you're not
- **Free-space check** before starting
- **When conversions finish:** sleep or shut down the PC (Settings menu), with a minute to cancel
- **Crash-safe queue:** unfinished files come back on the next launch
- Optional: **delete the source** after a successful conversion

**Audio tracks**

- Right-click → **Audio tracks…** keeps only the tracks you pick (e.g. one language of a TV recording). With several files selected, the choice goes to those with the same tracks as the first; audio-only formats keep one track

**Comfort**

- **Thumbnails** beside every file (**Show thumbnails**), a **Preview** of any file (right-click), and a **Thumbnail gallery** of the whole list (File menu)
- **Conversion history** and **analytics**: success rate, output size, media processed, formats and encoders (File menu)
- **Adjustable columns** (widths are remembered), **dark / light theme** (or the same as Windows), optional **system tray** (close to tray, conversions keep running, with a notification when done)
- **Languages:** English, German, Spanish, Hindi and Portuguese (Settings → Language; it follows Windows by default). The translations are machine-made: corrections are welcome in `tsconverter/locales/`
- **Keyboard and reading:** every action works from the keyboard (Shift+F10 or the Menu key opens the right-click menu, Alt+Up/Down moves files, Ctrl+Enter starts, Ctrl+P pauses; the menus list the rest), a **Text size** setting, colours readable in both themes, and sharp text on scaled screens
- **Updates itself:** checks GitHub Releases (Help → **Check for updates**). Installed Windows copies download the new setup over HTTPS, install it and reopen; the portable and source versions open the download page, and the Microsoft Store version updates through the Store. **What's new** shows once after each update (Help → **What's new** to reread)
- **Send feedback** from the status bar or Help → **Send feedback…**: a short anonymous form with the app and Windows version filled in. Uninstalling opens it too, asking why
- **Per-file logs** (right-click → **Open log**), in a `logs\` folder next to the app, or in `%TEMP%\TSConverter_logs` for the installed version
- **Settings** are kept in `%APPDATA%\TSConverter\settings.json`

## ⚙️ How it works

| Mode | What ffmpeg does | Speed | Quality | Handles corruption |
|---|---|---|---|---|
| **Fast** | `-c copy` (stream copy) | 100–500× realtime | Lossless | Poorly |
| **Auto** | Try copy, re-encode if it fails | Mixed | Lossless or near-lossless | Yes |
| **Re-encode** | `-c:v h264_nvenc -c:a aac` | 5–30× realtime (GPU) | Slight loss | Yes |

The modes apply per output format: video targets re-encode to the container's codecs
(H.264/AAC for MP4/MKV/MOV, VP9/Opus for WebM); audio targets drop the video and
encode to the chosen codec (e.g. `-vn -c:a libmp3lame` for MP3). Remux is used
automatically when a stream copy is valid (e.g. AAC → M4A).

The installed / portable app bundles a pinned **GPL [ffmpeg](https://ffmpeg.org/) + ffprobe**
shared build ([gyan.dev](https://www.gyan.dev/ffmpeg/builds/), with libx264 / libmp3lame),
so nothing needs to be installed. ffprobe powers structured probing (`ffprobe -print_format json`);
if it is ever unavailable the app falls back to parsing ffmpeg output. Running from source instead
uses [imageio-ffmpeg](https://pypi.org/project/imageio-ffmpeg/) for ffmpeg.

> ffmpeg is licensed under the **GPL v3**; its corresponding source is available from the build
> provider linked above. The rest of this project is MIT (see `LICENSE`).

## 🛠️ For developers

<details>
<summary><b>Build it yourself</b></summary>

Everything is driven by `build.ps1` (PowerShell). It fetches a pinned shared
**ffmpeg + ffprobe** build, builds from `TSConverter.spec`, and runs
`TSConverter.exe --selftest` as a smoke check before packaging.

Just the app folder:

```powershell
pip install -r requirements.txt pyinstaller pillow
.\build.ps1            # or: build.bat   (delegates to build.ps1)
```

The app folder **and** the zero-setup installer (needs [Inno Setup 6](https://jrsoftware.org/isdl.php)):

```powershell
.\build.ps1 -Installer
```

Output: `dist\TSConverter\` (an app folder: `TSConverter.exe` plus an `_internal\`
folder with ffmpeg, ffprobe and the rest) and `dist\installer\TSConverter-<version>-setup.exe`.
The onedir layout launches instantly (no per-run extraction).

Pushing a `vX.Y.Z` tag builds both on GitHub Actions and attaches them to the release automatically.

</details>

<details>
<summary><b>Run the tests</b></summary>

```bash
pip install -r requirements-dev.txt
python -m pytest        # fast, mostly mocked; engine/thumbnail tests skip without ffmpeg
python app.py           # run from source
python app.py --selftest    # headless smoke check (ffmpeg, ffprobe, detection, deps)
```

</details>

<details>
<summary><b>Architecture</b></summary>

The engine is decoupled from the UI: `Converter.convert(request)` returns a
`ConversionResult` (streaming `ProgressEvent`s) and never touches the UI; the
`QueueController` is the single owner that maps results onto the `Job` view-model.

```
app.py                       # Tkinter UI / view (wires callbacks + buttons)
converter.py                 # engine: Converter.convert(request) -> ConversionResult
tsconverter/
  models.py                  # ConversionRequest / ProgressEvent / ConversionResult / Job / enums
  queue.py                   # QueueController — worker pool, pause/cancel, result -> Job mapping
  history.py                 # persistent conversion history store
  updater.py                 # GitHub Releases update check (stdlib)
  tray.py                    # optional system-tray icon (pystray)
  feedback.py                # "Send feedback" link: a Google Form with version + OS filled in
  storage.py                 # crash-safe JSON writes, pruning of old cache files
  media/
    ffmpeg.py                # ffmpeg / ffprobe binary resolution
    probe.py                 # ffprobe -print_format json -> MediaInfo (ffmpeg fallback)
    hwaccel.py               # real test-encode HW-encoder detection (+ videotoolbox)
    handlers.py              # output-format registry (mp4/mkv/mov/webm/mp3/m4a/wav/flac/opus)
    thumbnail.py             # frame extraction for previews
    procctl.py               # suspend/resume a running ffmpeg (psutil)
tests/                       # pytest suite
```

</details>

<details>
<summary><b>Packaging / CI</b></summary>

- `TSConverter.spec`: PyInstaller build spec (onedir; bundles ffmpeg+ffprobe, no UPX: packed DLLs made every ffmpeg launch ~3s slower)
- `build.ps1`: fetches ffmpeg/ffprobe, builds, runs `--selftest`; `-Installer` (Inno Setup), `-Sign`
- `build.bat`: delegates to `build.ps1`
- `installer.iss`: Inno Setup script for the zero-setup installer
- `.github/workflows/ci.yml`: runs the test suite on every push/PR
- `.github/workflows/build.yml`: on a `vX.Y.Z` tag, builds the installer + portable zip and attaches them to the release

</details>

## 🔏 Code signing policy

Free code signing provided by [SignPath.io](https://signpath.io), certificate by [SignPath Foundation](https://signpath.org).

Signing starts with the first release after SignPath approves the project.

- Committers and reviewers: [tanumay-deb](https://github.com/tanumay-deb)
- Approvers: [tanumay-deb](https://github.com/tanumay-deb)

## 🔒 Privacy

TS-Converter collects no data, except what you choose to send in the feedback form.
It goes online by itself in only two cases: at startup it
asks GitHub for the latest version (turn this off with Help → Check for updates on startup),
and after you uninstall the version from the GitHub installer, it opens the feedback form in
your browser with the app version filled in. Your answers are sent only if you press Submit.
Anything else happens only when you ask: downloading an update, opening the feedback form
or opening the Microsoft Store.

## 📄 License

MIT (this project). The bundled ffmpeg/ffprobe are GPL; see "How it works" above.
