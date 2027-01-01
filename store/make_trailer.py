"""Microsoft Store trailer: the real app shrinking a batch of demo recordings with the
"Smaller MP4 (H.265)" preset, recorded with ffmpeg (gdigrab) and fitted into 1920 x 1080,
plus the 1920 x 1080 thumbnail Partner Center asks for. The recordings are made-up test
clips; the Folder column shows a made-up folder, as in the screenshots.
Run from the repo:  python store\\make_trailer.py   (Windows; the window shows for ~20 s)."""
import ctypes
import json
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path
from tkinter import ttk

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import app as A  # noqa: E402
import tsconverter.updater as U  # noqa: E402
from converter import CREATE_NO_WINDOW, FFMPEG_PATH  # noqa: E402
from tkinterdnd2 import TkinterDnD  # noqa: E402

OUT = REPO / "store"
NAMES = ["Wildlife special.ts", "Cup final - 2nd half.ts", "Cooking show S02E05.ts",
         "Late night movie.ts"]
U.check_for_update = lambda *a, **k: None
tmp = Path(tempfile.mkdtemp())
A.get_config_dir = lambda: tmp
A.App._queue_path = lambda self: tmp / "queue.json"
A.Settings.PATH = tmp / "settings.json"
A.Settings.PATH.write_text(json.dumps({"check_updates": False, "theme": "dark",
                                       "last_seen_version": A.APP_VERSION,
                                       "concurrency": 2}), encoding="utf-8")
row_values = A.App._row_values
A.App._row_values = lambda self, job: (lambda v: v[:2] + (r"D:\Recordings",) + v[3:])(
    row_values(self, job))

print("making demo recordings…")
for n, name in enumerate(NAMES):
    subprocess.run([FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", f"testsrc2=size=1920x1080:rate=25:duration={30 + 10 * n}",
                    "-f", "lavfi", "-i", f"sine=frequency={300 + 100 * n}:duration={30 + 10 * n}",
                    "-c:v", "libx264", "-preset", "veryfast", "-b:v", "12M", "-c:a", "aac",
                    "-f", "mpegts", str(tmp / name)],
                   creationflags=CREATE_NO_WINDOW, check=True)

root = TkinterDnD.Tk()
a = A.App(root)
root.geometry("1366x768+40+40")
raw = tmp / "raw.mkv"
recorder = None


def window_rect():
    rect = wintypes.RECT()                    # the visible window, title bar included
    ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(int(root.wm_frame(), 16)), 9, ctypes.byref(rect), ctypes.sizeof(rect))
    return rect.left, rect.top, (rect.right - rect.left) // 2 * 2, (rect.bottom - rect.top) // 2 * 2


def record():
    global recorder
    root.attributes("-topmost", True)
    root.lift()
    root.update()
    x, y, w, h = window_rect()
    recorder = subprocess.Popen(
        [FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error", "-f", "gdigrab",
         "-framerate", "30", "-draw_mouse", "0", "-offset_x", str(x), "-offset_y", str(y),
         "-video_size", f"{w}x{h}", "-i", "desktop", "-c:v", "libx264", "-preset",
         "ultrafast", "-crf", "10", str(raw)],
        stdin=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
    root.after(1800, add_files)


def add_files():
    a._add_paths([str(tmp / name) for name in NAMES])
    root.after(1800, open_presets)


def preset_combo():
    return next(w for w in all_widgets(root) if isinstance(w, ttk.Combobox)
                and str(w.cget("textvariable")) == str(a.preset_var))


def all_widgets(w):
    yield w
    for c in w.winfo_children():
        yield from all_widgets(c)


def open_presets():
    root.tk.call("ttk::combobox::Post", preset_combo())
    root.after(1500, pick_h265)


def pick_h265():
    a.preset_var.set(A.PRESETS["small-mp4"][0])
    root.tk.call("ttk::combobox::Unpost", preset_combo())
    a._on_preset_change()
    root.after(1200, a.start)
    root.after(1500, wait_done)


def wait_done():
    if a.is_running:
        root.after(300, wait_done)
    else:
        root.after(3500, stop)


def stop():
    recorder.communicate(b"q")
    root.destroy()


root.after(1500, record)
root.mainloop()

print("fitting into 1920 x 1080…")
fit = "scale=-2:1080:flags=lanczos,pad=1920:1080:(ow-iw)/2:0:color=0x1c1c1c"
# Partner Center's trailer spec: H.264 High, 2 B-frames, a closed GOP of half the frame rate
# (recorded at 30), and AAC stereo at 48 kHz: a silent track, as the recording has no sound.
subprocess.run([FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw),
                "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                "-map", "0:v:0", "-map", "1:a:0", "-shortest",
                "-vf", fit, "-c:v", "libx264", "-preset", "slow", "-crf", "18",
                "-profile:v", "high", "-pix_fmt", "yuv420p", "-bf", "2", "-g", "15",
                "-keyint_min", "15", "-sc_threshold", "0", "-flags", "+cgop",
                "-c:a", "aac", "-b:a", "384k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart", "-use_editlist", "0", str(OUT / "trailer.mp4")],
               creationflags=CREATE_NO_WINDOW, check=True)
subprocess.run([FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error", "-sseof", "-1.5",
                "-i", str(raw), "-vf", fit, "-frames:v", "1", str(OUT / "trailer-thumbnail.png")],
               creationflags=CREATE_NO_WINDOW, check=True)
for f in ("trailer.mp4", "trailer-thumbnail.png"):
    print(f, f"{(OUT / f).stat().st_size / 1e6:.1f} MB")
