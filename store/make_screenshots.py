"""Microsoft Store screenshots (1366 x 768 or larger): the real app with a demo batch (made-up
files in a made-up folder, none on disk), the same in the dark theme with the H.265 preset,
then the Audio tracks dialog and What's new.
Run from the repo:  python store\make_screenshots.py   (Windows; the window shows briefly)."""
import ctypes
import json
import sys
import tempfile
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import app as A  # noqa: E402
import tsconverter.updater as U  # noqa: E402
from PIL import ImageGrab  # noqa: E402
from tkinterdnd2 import TkinterDnD  # noqa: E402

OUT = REPO / "store" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)
U.check_for_update = lambda *a, **k: None
A.probe_duration = lambda src: 0.0
A.audio_tracks = lambda src: [
    {"lang": "eng", "codec": "aac", "channels": 2, "title": ""},
    {"lang": "spa", "codec": "aac", "channels": 2, "title": ""},
    {"lang": "eng", "codec": "ac3", "channels": 6, "title": "Audio description"}]
tmp = Path(tempfile.mkdtemp())
A.get_config_dir = lambda: tmp           # an empty history: no "Converted before" rows
A.App._queue_path = lambda self: tmp / "queue.json"
A.Settings.PATH = tmp / "settings.json"
A.Settings.PATH.write_text(json.dumps({"check_updates": False, "theme": "light",
                                       "last_seen_version": A.APP_VERSION,
                                       "concurrency": 2}), encoding="utf-8")
GB = 1024 ** 3
# name, folder, size, length, status, stage, %, speed, ETA, encoder used, output size
DEMO = [
    ("Wildlife special.ts", r"D:\Recordings", 3.1 * GB, 3520, "Done", "", 100, 0, 0, "remux",
     2.9 * GB),
    ("Cup final - 2nd half.ts", r"D:\Recordings\Sport", 4.6 * GB, 3735, "Done", "", 100, 0, 0,
     "remux", 4.3 * GB),
    ("Cooking show S02E05.ts", r"D:\Recordings", 2.2 * GB, 2670, "Running", "Remuxing", 64,
     186.4, 5, "", 0),
    ("Late night movie.m2ts", r"D:\Recordings", 7.9 * GB, 6680, "Running",
     "Re-encoding (GPU: h264_nvenc)", 38, 9.6, 436, "", 0),
    ("Concert recording.mkv", r"E:\Videos", 5.3 * GB, 5045, "Queued", "", 0, 0, 0, "", 0),
    ("Nature documentary 4K.ts", r"D:\Recordings", 11.2 * GB, 3130, "Queued", "", 0, 0, 0, "",
     0),
    ("Travel vlog.mp4", r"E:\Videos", 1.4 * GB, 1122, "Queued", "", 0, 0, 0, "", 0),
    ("Quiz night S11E08.ts", r"D:\Recordings", 1.9 * GB, 2915, "Queued", "", 0, 0, 0, "", 0),
    ("Family wedding.m2ts", r"E:\Videos\Camcorder", 6.4 * GB, 4210, "Queued", "", 0, 0, 0, "",
     0),
]
# The dark-theme shot: the "Smaller MP4 (H.265)" preset, re-encoding on the graphics card.
DEMO_H265 = [
    ("Wildlife special.ts", r"D:\Recordings", 3.1 * GB, 3520, "Done", "", 100, 0, 0,
     "hevc_nvenc", 1.1 * GB),
    ("Cup final - 2nd half.ts", r"D:\Recordings\Sport", 4.6 * GB, 3735, "Done", "", 100, 0, 0,
     "hevc_nvenc", 1.6 * GB),
    ("Cooking show S02E05.ts", r"D:\Recordings", 2.2 * GB, 2670, "Running",
     "Re-encoding (GPU: hevc_nvenc)", 71, 11.8, 64, "", 0),
    ("Late night movie.m2ts", r"D:\Recordings", 7.9 * GB, 6680, "Running",
     "Re-encoding (GPU: hevc_nvenc)", 23, 10.9, 470, "", 0),
    *[d[:4] + ("Queued", "", 0, 0, 0, "", 0) for d in DEMO[4:]],
]

root = TkinterDnD.Tk()
a = A.App(root)
root.geometry("1366x768+20+20")       # the app sets its own icon now, dialogs included


def shoot(name):
    root.update()
    rect = wintypes.RECT()                    # the visible window, title bar included
    ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(int(root.wm_frame(), 16)), 9, ctypes.byref(rect), ctypes.sizeof(rect))
    img = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom), all_screens=True)
    img.save(OUT / name, optimize=True)
    print(f"{name}: {img.size[0]} x {img.size[1]}")


def newest_dialog():
    win = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)][-1]
    win.update_idletasks()
    x = root.winfo_rootx() + (root.winfo_width() - win.winfo_reqwidth()) // 2
    y = root.winfo_rooty() + (root.winfo_height() - win.winfo_reqheight()) // 3
    win.geometry(f"+{x}+{y}")
    win.attributes("-topmost", True)
    return win


def show(rows, left, progress):
    if not a.jobs:
        a._add_paths([str(Path(folder) / name) for name, folder, *_ in rows])
    for job, (_, _, size, length, status, stage, pct, speed, eta, used, out) in zip(a.jobs, rows):
        job.file_size, job.duration, job.status, job.stage = int(size), length, status, stage
        job.progress_pct, job.speed, job.eta_seconds, job.actually_used = pct, speed, eta, used
        job.out_size = int(out)
        tag = a._STATUS_TAGS.get(status)
        a.tree.item(str(id(job)), values=a._row_values(job), tags=(tag,) if tag else ())
    a._update_totals()
    a.status_label.config(text=f"Converting...  •  about {left} left")
    a.overall_progress.config(value=progress)
    a.start_btn.config(state="disabled")
    a.pause_btn.config(state="normal")
    a.cancel_btn.config(state="normal")
    root.attributes("-topmost", True)
    root.lift()


def pick(preset):
    a.preset_var.set(A.PRESETS[preset][0])
    a._on_preset_change()


def stage_demo():
    pick("fast-mp4")
    show(DEMO, "34 min", 28)
    root.after(1200, step1)


def step1():
    shoot("1-converting.png")
    a.theme_var.set("dark")
    a._on_theme_change()
    pick("small-mp4")
    show(DEMO_H265, "1 h 52 min", 31)
    root.after(1200, step2)


def step2():
    shoot("2-dark-h265.png")
    a.theme_var.set("light")
    a._on_theme_change()
    pick("fast-mp4")
    show(DEMO, "34 min", 28)
    a.tree.selection_set(str(id(a.jobs[3])))
    a.choose_audio_tracks()
    root.after(100, step2b)


def step2b():
    if not [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]:
        root.after(100, step2b)          # Audio tracks opens once the files are read
        return
    newest_dialog()
    root.after(900, step3)


def step3():
    shoot("3-audio-tracks.png")
    newest_dialog().destroy()
    # A 768-pixel-high screen, like the shot: long notes scroll inside the window.
    tk.Misc.winfo_screenheight = lambda self: 768
    a.show_whats_new(auto=False)
    newest_dialog()
    root.after(900, step4)


def step4():
    shoot("4-whats-new.png")
    root.destroy()


root.after(400, stage_demo)
root.mainloop()
