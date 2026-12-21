"""TS to MP4 Converter — desktop app."""
from __future__ import annotations

import concurrent.futures
import ctypes
import heapq
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
from collections import Counter
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk
from typing import Optional

from tsconverter import feedback, history, i18n, storage, tray, updater, winui
from tsconverter.i18n import _


def N_(text: str) -> str:
    """Marks English text that _() translates where it is shown (tests/test_i18n.py)."""
    return text


# Texts the engine and the job model write in English, translated where they are shown.
ENGINE_TEXTS = (
    N_("Queued"), N_("Running"), N_("Paused"), N_("Done"), N_("Failed"), N_("Cancelled"),
    N_("Skipped"), N_("Probing"), N_("Remuxing"), N_("Re-encoding (CPU)"),
    N_("Re-encoding (remux failed, retrying)"), N_("Verifying output"), N_("Finishing…"),
    N_("Waiting to retry alone (drive was full)"), N_("Source deleted"),
    N_("Fast (remux only)"), N_("Auto (remux, re-encode if needed)"),
    N_("Re-encode (most compatible)"),
    N_("MP4"), N_("MKV"), N_("MOV"), N_("WebM"), N_("MP3 (audio)"), N_("M4A / AAC (audio)"),
    N_("WAV (audio)"), N_("FLAC (audio)"), N_("Opus (audio)"), N_("(same folder as source)"),
)
from tsconverter.media import thumbnail
from tsconverter.media.handlers import REGISTRY
from tsconverter.queue import QueueController

from converter import (
    ConflictPolicy,
    Converter,
    Job,
    MODE_LABELS,
    Mode,
    get_logs_dir,
    probe_duration,
)
from tsconverter.media.hwaccel import working_hw_encoders
from tsconverter.media.probe import audio_tracks

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    _HAS_DND = True
except ImportError:
    _HAS_DND = False

try:
    import sv_ttk
    _HAS_SVTTK = True
except ImportError:
    _HAS_SVTTK = False

APP_NAME = "TS to MP4 Converter"
APP_VERSION = "1.8.0"
SAME_AS_SOURCE = "(same folder as source)"      # a settings value; shown through _()

# Status and note colours per theme. Each reaches 4.5:1 against its theme's background
# ("bg", sv_ttk's), the WCAG AA minimum for text; tests/test_palette.py checks them.
PALETTE = {
    "light": {"bg": "#fafafa", "text": "#1c1c1c", "failed": "#b00020", "done": "#0a7d29",
              "cancelled": "#996600", "running": "#0a4d9e", "muted": "#666666"},
    "dark": {"bg": "#1c1c1c", "text": "#fafafa", "failed": "#ff7b72", "done": "#56d364",
             "cancelled": "#e3b341", "running": "#79b8ff", "muted": "#a0a0a0"},
}
TEXT_SIZES = (100, 125, 150, 200)       # Settings > Text size, besides "Same as Windows"

# "Convert to:" presets: id -> (label, mode, format, codec, quality, max height). The one
# shown is whichever matches the settings; none does: "Custom…", which shows every choice.
PRESETS = {
    "fast-mp4": (N_("MP4, fast copy (same quality)"), Mode.AUTO, "mp4", "h264", "balanced", 0),
    "small-mp4": (N_("Smaller MP4 (H.265)"), Mode.REENCODE, "mp4", "hevc", "balanced", 0),
    "phone-mp4": (N_("MP4 for phones (720p)"), Mode.REENCODE, "mp4", "h264", "balanced", 720),
    "av1-mp4": (N_("Smallest MP4 (AV1, newer devices)"), Mode.REENCODE, "mp4", "av1", "balanced", 0),
    "mp3": (N_("MP3, audio only"), Mode.AUTO, "mp3", "h264", "balanced", 0),
}
CUSTOM = N_("Custom…")
# A file the history says was converted already (since its last change): Start skips it
# until "Convert again".
CONVERTED_BEFORE = "Converted before"
FINISHED = ("Done", CONVERTED_BEFORE)       # statuses Start leaves alone
CODEC_LABELS = {"h264": N_("H.264 (plays everywhere)"), "hevc": N_("H.265 (smaller files)"),
                "av1": N_("AV1 (smallest, newer devices)")}
QUALITY_LABELS = {"best": N_("Best"), "high": N_("High"), "balanced": N_("Balanced"), "small": N_("Small"),
                  "smallest": N_("Smallest")}
FIT_TO_SIZE = N_("Fit to size…")
HEIGHT_LABELS = {0: N_("Original"), 1080: N_("1080p"), 720: N_("720p"), 480: N_("480p")}


def matching_preset(mode, fmt, codec, quality, max_height) -> str:
    """The preset these settings are, or "custom". An audio preset is just its format."""
    for pid, (_label, p_mode, p_fmt, p_codec, p_quality, p_height) in PRESETS.items():
        if REGISTRY[p_fmt].kind == "audio":
            if fmt == p_fmt:
                return pid
        elif (mode, fmt, codec, quality, max_height) == (p_mode, p_fmt, p_codec, p_quality,
                                                         p_height):
            return pid
    return "custom"


def get_config_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA", str(Path.home()))
    else:
        base = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    p = Path(base) / "TSConverter"
    p.mkdir(parents=True, exist_ok=True)
    return p


class Settings:
    PATH = get_config_dir() / "settings.json"

    DEFAULTS = {
        "output_dir": SAME_AS_SOURCE,
        "mode": Mode.AUTO.value,
        "out_format": "mp4",
        "video_codec": "h264",        # re-encodes: handlers.CODECS
        "quality": "balanced",        # re-encodes: handlers.LEVELS, or "size:<MB>"
        "max_height": 0,              # re-encodes: shorter-side limit, 0 = keep
        "conflict": ConflictPolicy.RENAME.value,
        "prefer_hw": True,
        "concurrency": 2,
        "theme": "system",            # "system" follows Windows; or "light" / "dark"
        "text_size": "system",        # "system" follows Windows; or a TEXT_SIZES percentage
        "language": "system",         # "system" follows Windows; or an i18n.LANGUAGES code
        "geometry": "880x600",        # in pixels at 100% screen scaling
        "delete_source_after_success": False,
        "delete_source_warned": False,
        "check_updates": True,
        "skip_update_version": "",
        "minimize_to_tray": False,
        "col_widths": {},
        "show_thumbs": False,
        "last_seen_version": "",
        "eta_rates": {},              # mode -> bytes/s of the last batch, for the first ETA
        "rating_asked": False,        # the one-time "rate it in the Store" question
        "watch_folder": "",           # Settings > Watch a folder: convert new videos there
        "watch_since": 0.0,           # only videos changed after this (time watching began)
        "watch_handled": [],          # files there the watcher looked at: never again
    }

    def __init__(self):
        self.data = dict(self.DEFAULTS)
        self.load()

    def load(self):
        try:
            with open(self.PATH, "r", encoding="utf-8") as fp:
                self.data.update(json.load(fp))
        except (OSError, json.JSONDecodeError):
            pass

    def save(self):
        try:
            storage.write_json(self.PATH, self.data)
        except OSError:
            pass

    def get(self, key):
        return self.data.get(key, self.DEFAULTS.get(key))

    def set(self, key, value):
        self.data[key] = value


def fmt_size(n: int) -> str:
    if n <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:.1f} PB"


def fmt_duration(seconds: float) -> str:
    if seconds <= 0:
        return ""
    s = int(seconds)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def size_change(before: int, after: int) -> str:
    """" · 1.2 GB (-74%)": a converted file's size and how it compares with the source."""
    if after <= 0:
        return ""
    change = f" ({(after - before) / before:+.0%})" if before > 0 else ""
    return f" · {fmt_size(after)}" + ("" if change == " (+0%)" or change == " (-0%)" else change)


_STAGES = [(re.compile(r"Re-encoding \(GPU: (.+)\)$"), N_("Re-encoding (GPU: {encoder})")),
           (re.compile(r"Encoding audio \((.+)\)$"), N_("Encoding audio ({encoder})")),
           (re.compile(r"(\d+) sources deleted$"), N_("{n} sources deleted"))]


def stage_text(stage: str) -> str:
    """A job's stage, which the engine writes in English, in the interface language."""
    for pattern, template in _STAGES:
        m = pattern.match(stage)
        if m:
            return _(template).replace("{encoder}", m.group(1)).replace("{n}", m.group(1))
    return _(stage)


def fmt_eta(seconds: float) -> str:
    if seconds <= 0 or seconds > 24 * 3600:
        return ""
    return fmt_duration(seconds)


def open_in_explorer(path: Path):
    path = Path(path)
    if not path.exists():
        return
    if os.name == "nt":
        if path.is_file():
            subprocess.Popen(["explorer", "/select,", str(path)])
        else:
            os.startfile(str(path))
    elif sys.platform == "darwin":       # -R selects a file in Finder; a folder just opens
        subprocess.Popen(["open", "-R", str(path)] if path.is_file() else ["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent if path.is_file() else path)])


def open_path(path):
    """Open a file in its default app; os.startfile exists only on Windows."""
    try:
        if os.name == "nt":
            os.startfile(str(path))
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
    except OSError:
        open_in_explorer(Path(path))


def updater_cmdline(setup_path, app_exe, wait: int = 2) -> str:
    """cmd line that waits for this app to close, runs setup silently, then relaunches.

    One string, not a list: the list form escaped the inner quotes as \\", which cmd
    doesn't understand, so setup never ran and start showed "Windows cannot find '\\\\'".
    "&", not "&&": declining the admin prompt fails setup, and the app must still come back.
    """
    return (f'cmd /c "timeout /t {wait} /nobreak >nul & "{setup_path}" /SILENT '
            f'/SUPPRESSMSGBOXES /CLOSEAPPLICATIONS & start "" "{app_exe}""')


def power_action(action):
    """Windows: "sleep" or "shutdown" the PC (Settings > When conversions finish)."""
    if action == "shutdown":
        subprocess.Popen(["shutdown", "/s", "/t", "0"], creationflags=0x08000000)
    elif action == "sleep":
        # hibernate=False: sleep. (The rundll32 way passes junk args and can hibernate.)
        ctypes.windll.powrprof.SetSuspendState(False, True, False)


def space_shortfall(outputs) -> list:
    """[(folder, bytes_needed, bytes_free)] for each drive the outputs probably won't fit
    on. outputs: (output folder, source size) pairs; an output is estimated at its
    source's size (a remux keeps it, a re-encode varies). Drives are told apart by st_dev,
    so mount points and UNC shares count separately."""
    need, free, where = {}, {}, {}
    for folder, size in outputs:
        d = Path(folder)
        while not d.exists() and d.parent != d:     # an output folder may not exist yet
            d = d.parent
        try:
            dev = os.stat(d).st_dev
            if dev not in free:
                free[dev], where[dev] = shutil.disk_usage(d).free, d
        except OSError:
            continue
        need[dev] = need.get(dev, 0) + size
    return [(where[k], need[k], free[k]) for k in need if need[k] > free[k]]


def file_rate(jobs) -> float:
    """Bytes per second one file job gets through, from this batch's finished files:
    size / (finish - start), so probing, copying, the +faststart rewrite and verifying
    all count. 0 until a file has finished."""
    done = [j for j in jobs if j.status == "Done" and j.started_at and j.completed_at]
    busy = sum(j.completed_at - j.started_at for j in done)
    return sum(j.file_size for j in done) / busy if busy > 0 else 0.0


def batch_eta(jobs, now: float, workers: int, prior_rate: float = 0.0) -> float:
    """Seconds left for this batch (jobs in list order), 0 if unknown yet.

    Each file takes size / rate (file_rate, else the last batch's, else the running files'
    progress); files run `workers` at a time; the ETA is when the last one ends. Not the
    running files' current speed: a file that just started reports almost none, which
    made the estimate jump (20 min -> 4 h -> 19 min) and missed the end-of-file rewrite.
    """
    running = [j for j in jobs if j.status == "Running" and j.started_at]
    queued = [j for j in jobs if j.status in ("Queued", "Paused")]

    def credit(j):         # share of a running file done, by its progress bar
        p = min(j.seconds_done / j.duration, 1.0) if j.duration else 0.0
        copy = j.mode != Mode.REENCODE and j.out_format in ("mp4", "mov", "m4a")
        return p / 2 if copy else p     # a copy's bar hits 100% before the rewrite pass

    rate = file_rate(jobs) or prior_rate
    if not rate:
        seen = [j.file_size * credit(j) / (now - j.started_at) for j in running
                if credit(j) and now > j.started_at]
        rate = sum(seen) / len(seen) if seen else 0.0
    if rate <= 0 or not (running or queued):
        return 0.0
    def left(j):           # a running file's time to go; once past its expected time, by its bar
        t = j.file_size / rate - (now - j.started_at)
        return t if t > 0 else j.file_size * (1 - credit(j)) / rate

    ends = [left(j) for j in running]          # when each busy worker frees up
    ends += [0.0] * max(0, workers - len(ends))
    heapq.heapify(ends)
    for j in queued:
        heapq.heappush(ends, heapq.heappop(ends) + j.file_size / rate)
    return max(ends)


def same_audio_tracks(jobs, all_tracks) -> list:
    """The jobs whose audio tracks (all_tracks: each job's, read beforehand) have the first
    job's languages in the same order. A track number picked from one file's list means the
    same track only in those: in the others it is another language, or missing, which left
    the video with no sound at all."""
    langs = [t["lang"] for t in all_tracks[0]]
    return [j for j, tracks in zip(jobs, all_tracks) if [t["lang"] for t in tracks] == langs]


def finished_recordings(folder, since, last_seen, now, quiet=20) -> tuple:
    """Videos in folder (and below) that are new since `since` and done being written:
    same size and time as at the previous scan, untouched for `quiet` seconds. Returns
    (ready paths, this scan's {path: (size, mtime)} for the next call). Our own
    in-progress outputs ("name.1a2b3c4d.part.mp4") never count."""
    seen, ready = {}, []
    for p in find_videos([folder]):
        if ".part." in os.path.basename(p):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        # Copying keeps a file's old modified time, but gives it a new creation time.
        if max(st.st_mtime, getattr(st, "st_birthtime", st.st_ctime)) < since:
            continue
        seen[p] = (st.st_size, st.st_mtime)
        if last_seen.get(p) == seen[p] and now - st.st_mtime >= quiet:
            ready.append(p)
    return ready, seen


def watch_pick(ready, seen, handled: set, known) -> list:
    """The finished files (from finished_recordings) the folder watcher converts: each
    one once, ever. handled: the files it looked at before, updated here; a file gone
    from the folder is dropped, so the set stays as small as the folder. known(): paths
    listed or converted before, read only for files new to the watcher."""
    if seen:                   # an unreachable folder lists nothing: forget nothing then
        handled &= {os.path.normcase(p) for p in seen}
    fresh = [p for p in ready if os.path.normcase(p) not in handled]
    if not fresh:
        return []
    handled |= {os.path.normcase(p) for p in fresh}
    old = known()
    return [p for p in fresh if os.path.normcase(p) not in old]


def left_alone(job, ext, retry_failed=True) -> bool:
    """Start skips these: done; converted before into this same kind of file (ext); and
    failed ones when the folder watcher starts the batch (they would only fail again)."""
    return (job.status == "Done"
            or (job.status == CONVERTED_BEFORE and job.out_path is not None
                and job.out_path.suffix.lower() == ext)
            or (job.status == "Failed" and not retry_failed))


def move_picked(items, picked, step) -> list:
    """items with each picked one moved one place up (step -1) or down (+1); picked ones
    side by side move as a block, and one already at the end stays."""
    items = list(items) if step < 0 else list(items)[::-1]
    for i in range(1, len(items)):        # a picked item swaps past an unpicked neighbour
        if picked(items[i]) and not picked(items[i - 1]):
            items[i - 1], items[i] = items[i], items[i - 1]
    return items if step < 0 else items[::-1]


SUPPORTED_EXTS = (".ts", ".m2ts", ".mts", ".mkv", ".mp4", ".mov", ".avi",
                  ".flv", ".webm", ".wmv", ".m4v", ".mpg", ".mpeg")


def find_videos(paths) -> list:
    """The supported video files among paths; folders are searched recursively."""
    found = []
    for p in paths:
        if os.path.isdir(p):
            for root, _dirs, files in os.walk(p):
                found += [os.path.join(root, f) for f in files
                          if f.lower().endswith(SUPPORTED_EXTS)]
        elif p.lower().endswith(SUPPORTED_EXTS) and os.path.isfile(p):
            found.append(p)
    return found


class WrapRow(ttk.Frame):
    """Groups of controls side by side, wrapping onto another line when the window is too
    narrow (big text sizes, small screens), so no control is cut off."""

    def __init__(self, master, **kw):
        super().__init__(master, **kw)
        self._groups, self._rows, self._layout, self._hidden = [], [], None, set()
        self.bind("<Configure>", self._reflow)

    def group(self) -> ttk.Frame:
        g = ttk.Frame(self)
        self._groups.append(g)
        self.after_idle(self._reflow)
        return g

    def show(self, group, visible: bool):
        (self._hidden.discard if visible else self._hidden.add)(group)
        self._layout = None
        self._reflow()

    def _reflow(self, _event=None):
        width, x, layout = max(self.winfo_width(), 1), 0, [[]]
        for g in (g for g in self._groups if g not in self._hidden):
            w = g.winfo_reqwidth() + 16
            if layout[-1] and x + w > width:
                layout.append([])
                x = 0
            layout[-1].append(g)
            x += w
        if layout == self._layout:           # a re-pack fires <Configure> again
            return
        self._layout = layout
        while len(self._rows) < len(layout):
            self._rows.append(ttk.Frame(self))
        for g in self._groups:
            g.pack_forget()
        for row, groups in zip(self._rows, layout + [[]] * len(self._rows)):
            row.pack_forget()
            if groups:
                row.pack(fill="x", pady=1)
                for g in groups:
                    g.pack(in_=row, side="left", padx=(0, 16))
                    g.lift(row)              # made before the rows: else drawn under them


class App:
    def __init__(self, root):
        self.root = root
        self.settings = Settings()
        i18n.set_language(self.settings.get("language"))
        self.jobs: list[Job] = []
        self.job_by_iid: dict[str, Job] = {}
        self._dirty_rows: set[str] = set()      # iids needing a redraw
        self._row_thumbs: dict[str, tk.PhotoImage] = {}   # iid -> image (keeps refs alive)
        self._dirty_lock = threading.Lock()
        self._flush_scheduled = False
        self.is_running = False
        self.converter = Converter(prefer_hw=self.settings.get("prefer_hw"))
        self.history = history.HistoryStore(get_config_dir() / "history.json")
        self.queue = QueueController(
            self.converter,
            refresh=self._refresh_row,
            record=self._record_history,
            set_overall=self._set_overall,
            finished=lambda d, f, c, t: self.root.after(0, lambda: self._finish(d, f, c, t)),
            concurrency=lambda: int(self.settings.get("concurrency") or 2),
            should_delete_source=lambda: bool(self.settings.get("delete_source_after_success")),
        )
        self.tray: Optional[tray.Tray] = None
        self._note_tray: Optional[tray.Tray] = None     # brief icon for a done notification
        self._taskbar: Optional[winui.TaskbarProgress] = None
        self._tray_quit = False
        self._hidden = False
        self._drag_iid: Optional[str] = None
        self._drag_started: bool = False
        # One pool for all thumbnail requests, so bursts of adds can't pile up ffmpeg runs.
        self._thumb_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)

        self._setup_window()
        self._build_ui()
        self._apply_theme()
        self._enable_dnd()
        self._refresh_button_state()
        self.root.after(2000, self._follow_windows_settings)
        self._watch_seen: dict = {}
        self._watch_handled = set(self.settings.get("watch_handled") or ())
        self._watch_busy = False
        self.root.after(3000, self._watch_tick)
        # Before the restore-queue prompt (200ms) so that modal lands on top, not under it.
        self.root.after(100, lambda: self.show_whats_new(auto=True))
        self.root.after(200, self._load_queue_if_exists)
        threading.Thread(target=lambda: storage.prune_old_files(
            get_logs_dir(), thumbnail._CACHE_DIR), daemon=True).start()
        if self.settings.get("check_updates"):
            self.root.after(1500, lambda: self._check_updates_async(manual=False))

    def _setup_window(self):
        self.root.title(APP_NAME)
        # Our icon on every window (the build bundles it); else Tk's feather shows instead.
        ico = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / "assets" / "icon.ico"
        if os.name == "nt" and ico.exists():
            self.root.iconbitmap(default=str(ico))
        # The theme first: sv_ttk creates its fonts when it loads, and the text size
        # scales them.
        self._theme = self._wanted_theme()
        if _HAS_SVTTK:
            try:
                sv_ttk.set_theme(self._theme)
            except Exception:
                pass
        # Sizes in this file are pixels at 100% screen scaling. The app is DPI aware (see
        # main), so _px() scales them to the screen and to Settings > Text size.
        self._dpi = self.root.winfo_fpixels("1i") / 96
        self._base_fonts = {n: tkfont.nametofont(n, root=self.root).cget("size")
                            for n in tkfont.names(self.root) if n.startswith(("Tk", "SunValley"))}
        self._scale = self._dpi
        self._apply_text_size()
        self._THUMB_W, self._THUMB_H = round(80 * self._dpi), round(45 * self._dpi)
        # Size only: a saved position on an unplugged monitor opened the window off-screen.
        size = str(self.settings.get("geometry")).split("+")[0].split("-")[0]
        default = "x".join(str(self._px(int(v))) for v in Settings.DEFAULTS["geometry"].split("x"))
        try:
            w, h = (round(int(v) * self._dpi) for v in size.split("x"))
            # Saved while maximized (or on a bigger monitor): restoring that size hid the
            # bottom bar under the taskbar. Maximize instead; Windows fits it to the screen.
            big = w > self.root.winfo_screenwidth() - 160 or h > self.root.winfo_screenheight() - 160
            self.root.geometry(default if big else f"{w}x{h}")
            if big:
                self.root.state("zoomed")
        except (ValueError, tk.TclError):   # hand-edited settings.json; X11 has no "zoomed"
            self.root.geometry(default)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Map>", self._on_map, add="+")
        self.root.bind_class("Toplevel", "<Map>", self._on_map, add="+")

    def _px(self, n) -> int:
        """n pixels at 100% screen scaling and text size, in pixels on this screen."""
        return round(n * self._scale)

    def _on_map(self, event):
        """Title bars follow the theme: the main window and every dialog, when shown."""
        if isinstance(event.widget, (tk.Tk, tk.Toplevel)):
            winui.set_dark_title_bar(event.widget, self._theme == "dark")

    def _wanted_theme(self) -> str:
        theme = self.settings.get("theme")
        if not _HAS_SVTTK:                  # Tk's own theme is light only
            return "light"
        if theme == "system":
            return winui.windows_theme() or "light"
        return "dark" if theme == "dark" else "light"

    def _apply_theme(self):
        """Switch to the wanted theme, then redo what ttk keeps per theme (row heights, the
        muted style) and the colours we set ourselves."""
        self._theme = self._wanted_theme()
        if _HAS_SVTTK:
            try:
                sv_ttk.set_theme(self._theme)
            except Exception:
                pass
        pal = PALETTE[self._theme]
        ttk.Style().configure("Muted.TLabel", foreground=pal["muted"])
        for tag in ("failed", "done", "cancelled", "running"):
            self.tree.tag_configure(tag, foreground=pal[tag])
        self._apply_thumbs_mode()           # sets the row height too
        for w in [self.root] + [c for c in self.root.winfo_children()
                                if isinstance(c, tk.Toplevel)]:
            winui.set_dark_title_bar(w, self._theme == "dark")

    def _apply_text_size(self):
        """Fonts at Settings > Text size ("Same as Windows" follows Windows' text size).
        sv_ttk's fonts are in pixels, so they also scale with the screen; Tk's are in
        points, which Tk scales itself."""
        size = self.settings.get("text_size")
        text = size / 100 if size in TEXT_SIZES else winui.windows_text_scale()
        old, self._text_scale = self._scale, text
        self._scale = self._dpi * text
        for name, base in self._base_fonts.items():
            try:
                tkfont.nametofont(name, root=self.root).configure(
                    size=round(base * (self._dpi if base < 0 else 1) * text) or base)
            except tk.TclError:
                pass
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.root.minsize(min(self._px(720), sw - 80), min(self._px(460), sh - 80))
        if hasattr(self, "tree") and self._scale != old:     # a change: resize to match
            for c in self.tree["columns"]:
                for opt in ("width", "minwidth"):
                    self.tree.column(c, **{opt: round(self.tree.column(c, opt) * self._scale / old)})
            if self.root.state() == "normal":
                self.root.geometry(f"{min(round(self.root.winfo_width() * self._scale / old), sw - 80)}x"
                                   f"{min(round(self.root.winfo_height() * self._scale / old), sh - 80)}")
            self._apply_thumbs_mode()
            for row in (self._opts, self._tools):
                row._layout = None
                self.root.after_idle(row._reflow)

    def _font(self, like: str, grow: int = 0, **opts) -> tkfont.Font:
        """A font like the named font `like`, `grow` pixels/points bigger, that keeps up
        with the text size. Keep a reference: Tk drops a font nothing refers to."""
        base = self._base_fonts.get(like, 9)
        f = tkfont.nametofont(like, root=self.root).copy()
        self._base_fonts[f.name] = base - grow if base < 0 else base + grow
        f.configure(size=round(self._base_fonts[f.name] * (self._dpi if base < 0 else 1)
                               * self._text_scale), **opts)
        return f

    def _body_font(self) -> str:
        return "SunValleyBodyFont" if "SunValleyBodyFont" in self._base_fonts else "TkDefaultFont"

    def _follow_windows_settings(self):
        """Every 2 s: pick up a change of the Windows theme or text size, if followed."""
        if self.settings.get("theme") == "system" and self._wanted_theme() != self._theme:
            self._apply_theme()
        if (self.settings.get("text_size") not in TEXT_SIZES
                and winui.windows_text_scale() != self._text_scale):
            self._apply_text_size()
        self.root.after(2000, self._follow_windows_settings)

    def _build_ui(self):
        self._build_menu()

        # Toolbar
        toolbar = ttk.Frame(self.root, padding=(10, 8, 10, 4))
        toolbar.pack(fill="x")
        self.show_thumbs_var = tk.BooleanVar(value=bool(self.settings.get("show_thumbs")))
        ttk.Checkbutton(
            toolbar, text=_("Show thumbnails"), variable=self.show_thumbs_var,
            command=self._on_thumbs_toggle,
            style="Switch.TCheckbutton" if _HAS_SVTTK else "TCheckbutton",
        ).pack(side="right", padx=2)
        # The buttons wrap onto another line when they don't fit (long translations).
        self._tools = tools = WrapRow(toolbar)
        tools.pack(side="left", fill="x", expand=True)
        g = tools.group()
        ttk.Button(g, text=_("Add files"), command=self.add_files).pack(side="left", padx=2)
        ttk.Button(g, text=_("Add folder"), command=self.add_folder).pack(side="left", padx=2)
        ttk.Button(g, text=_("Remove"), command=self.remove_selected).pack(side="left", padx=2)
        ttk.Button(g, text=_("Clear"), command=self.clear_files).pack(side="left", padx=2)
        self.retry_btn = ttk.Button(g, text=_("Retry failed"), command=self.retry_failed)
        self.retry_btn.pack(side="left", padx=2)
        g = tools.group()
        ttk.Button(g, text=_("Inspect"), command=self.inspect_selected).pack(side="left", padx=2)
        ttk.Button(g, text=_("Show in folder"), command=self.show_in_folder).pack(side="left", padx=2)

        # Options strip: wraps onto more lines when the window is too narrow.
        opts = WrapRow(self.root, padding=(10, 4))
        opts.pack(fill="x")
        self._opts = opts

        # "Convert to:" a preset; "Custom…" shows the choices it sets (the groups below).
        g = opts.group()
        ttk.Label(g, text=_("Convert to:")).pack(side="left", padx=(0, 4))
        self.preset_var = tk.StringVar()
        preset_combo = ttk.Combobox(
            g, textvariable=self.preset_var, state="readonly", width=34,
            values=[_(p[0]) for p in PRESETS.values()] + [_(CUSTOM)])
        preset_combo.pack(side="left", padx=2)
        preset_combo.bind("<<ComboboxSelected>>", self._on_preset_change)
        self._custom_groups = []

        g = opts.group()
        self._custom_groups.append(g)
        ttk.Label(g, text=_("Mode:")).pack(side="left", padx=(0, 4))
        self.mode_var = tk.StringVar(value=_(MODE_LABELS[Mode(self.settings.get("mode"))]))
        mode_combo = ttk.Combobox(
            g, textvariable=self.mode_var, state="readonly", width=30,
            values=[_(v) for v in MODE_LABELS.values()],
        )
        mode_combo.pack(side="left", padx=2)
        mode_combo.bind("<<ComboboxSelected>>", self._on_mode_change)

        g = opts.group()
        self._custom_groups.append(g)
        ttk.Label(g, text=_("Format:")).pack(side="left", padx=(0, 4))
        cur_fmt = self.settings.get("out_format")
        if cur_fmt not in REGISTRY:
            cur_fmt = "mp4"
        self._fmt_label_to_id = {_(h.label): fid for fid, h in REGISTRY.items()}
        self.format_var = tk.StringVar(value=_(REGISTRY[cur_fmt].label))
        fmt_combo = ttk.Combobox(
            g, textvariable=self.format_var, state="readonly", width=18,
            values=[_(h.label) for h in REGISTRY.values()],
        )
        fmt_combo.pack(side="left", padx=2)
        fmt_combo.bind("<<ComboboxSelected>>", self._on_format_change)

        # Re-encode choices (codec, quality, resolution): kept in settings, shown in combos.
        self._video_combos = []
        for label, var_name, values, handler, width in (
                (N_("Re-encode as:"), "codec_var", [_(v) for v in CODEC_LABELS.values()],
                 self._on_codec_change, 26),
                (N_("Quality:"), "quality_var",
                 [_(v) for v in QUALITY_LABELS.values()] + [_(FIT_TO_SIZE)],
                 self._on_quality_change, 14),
                (N_("Resolution:"), "height_var", [_(v) for v in HEIGHT_LABELS.values()],
                 self._on_height_change, 9)):
            g = opts.group()
            self._custom_groups.append(g)
            ttk.Label(g, text=_(label)).pack(side="left", padx=(0, 4))
            setattr(self, var_name, tk.StringVar())
            combo = ttk.Combobox(g, textvariable=getattr(self, var_name), state="readonly",
                                 width=width, values=values)
            combo.pack(side="left", padx=2)
            combo.bind("<<ComboboxSelected>>", handler)
            self._video_combos.append(combo)

        g = opts.group()
        ttk.Label(g, text=_("Parallel:")).pack(side="left", padx=(0, 4))
        self.concurrency_var = tk.StringVar(value=str(self.settings.get("concurrency")))
        conc_combo = ttk.Combobox(
            g, textvariable=self.concurrency_var, state="readonly", width=4,
            values=["1", "2", "3", "4", "5", "6", "8"],
        )
        conc_combo.pack(side="left", padx=2)
        conc_combo.bind("<<ComboboxSelected>>", self._on_concurrency_change)

        g = opts.group()
        ttk.Label(g, text=_("If exists:")).pack(side="left", padx=(0, 4))
        self.conflict_var = tk.StringVar(value=self.settings.get("conflict"))
        for label, val in ((N_("Rename"), ConflictPolicy.RENAME.value),
                          (N_("Overwrite"), ConflictPolicy.OVERWRITE.value),
                          (N_("Skip"), ConflictPolicy.SKIP.value)):
            ttk.Radiobutton(
                g, text=_(label), value=val, variable=self.conflict_var,
                command=self._on_conflict_change,
            ).pack(side="left", padx=2)
        self._show_video_choices()
        preset = matching_preset(self._selected_mode(), self._selected_format(),
                                 *self._selected_video())
        self.preset_var.set(_(PRESETS[preset][0]) if preset in PRESETS else _(CUSTOM))
        for g in self._custom_groups:
            opts.show(g, preset == "custom")

        # Output folder
        out_frame = ttk.Frame(self.root, padding=(10, 4))
        out_frame.pack(fill="x")
        ttk.Label(out_frame, text=_("Output:")).pack(side="left", padx=(0, 6))
        self.output_var = tk.StringVar(value=self.settings.get("output_dir"))
        shown = tk.StringVar()                 # the folder, or "(same folder as source)" translated
        self.output_var.trace_add("write", lambda *_a: shown.set(
            _(SAME_AS_SOURCE) if self.output_var.get() == SAME_AS_SOURCE else self.output_var.get()))
        self.output_var.set(self.output_var.get())
        out_label = ttk.Label(out_frame, textvariable=shown, style="Muted.TLabel")
        out_label.pack(side="left", fill="x", expand=True)
        ttk.Button(out_frame, text=_("Browse"), command=self.choose_output).pack(side="right", padx=2)
        ttk.Button(out_frame, text=_("Same as source"), command=self.reset_output).pack(side="right", padx=2)

        # File list
        list_wrap = ttk.Frame(self.root, padding=(10, 4))
        list_wrap.pack(fill="both", expand=True)

        cols = ("num", "file", "folder", "size", "duration", "status", "progress", "speed", "eta")
        # height=3: a small requested size. The default 10 rows x 53px thumbnail rows
        # outgrew the window, and pack then squeezed out the bottom bar packed after it.
        self.tree = ttk.Treeview(list_wrap, columns=cols, show="headings", selectmode="extended",
                                 height=3)
        # (key, label, default width, min width, stretch, anchor). Only File/Status
        # stretch, so window resizes and border drags don't reshuffle numeric columns.
        # Defaults add up to the default window's 860px list; min widths stay small, as
        # dragging a border can't go below them (Status stopped at 120).
        headings = [
            ("num", N_("#"), 36, 24, False, "e"),
            ("file", N_("File"), 180, 60, True, "w"),
            ("folder", N_("Folder"), 120, 40, True, "w"),
            ("size", N_("Size"), 70, 40, False, "e"),
            ("duration", N_("Length"), 66, 40, False, "e"),
            ("status", N_("Status"), 200, 40, True, "w"),     # "Done (hevc_nvenc) · 4.4 MB (-68%)"
            ("progress", N_("Progress"), 64, 40, False, "e"),
            ("speed", N_("Speed"), 56, 40, False, "e"),
            ("eta", N_("ETA"), 56, 40, False, "e"),
        ]
        saved = self.settings.get("col_widths")
        saved = saved if isinstance(saved, dict) else {}
        self._headings = {h[0]: h[1] for h in headings}      # key -> label
        self._sort = None                                     # (key, reverse) shown with ▲/▼
        for key, label, width, minw, stretch, anchor in headings:
            w = saved.get(key)
            if not isinstance(w, int) or w < minw:   # settings.json is hand-editable
                w = width
            # Every column but # sorts (# is the position, i.e. the conversion order).
            self.tree.heading(key, text=_(label),
                              command=(lambda k=key: self._sort_by(k)) if key != "num" else "")
            # Saved widths are at 100% scaling and text size, like the defaults.
            self.tree.column(key, width=self._px(w), minwidth=self._px(minw), stretch=stretch,
                             anchor=anchor)
        # Row colours: _apply_theme, as they differ per theme.
        self.tree.bind("<Double-1>", self._on_row_double_click)
        self.tree.bind("<Return>", self._on_row_double_click)
        self.tree.bind("<Delete>", lambda e: self.remove_selected())
        self.tree.bind("<Shift-Up>", lambda e: self._extend_selection(-1))
        self.tree.bind("<Shift-Down>", lambda e: self._extend_selection(1))
        self.tree.bind("<Alt-Up>", lambda e: self._move_selected(-1))
        self.tree.bind("<Alt-Down>", lambda e: self._move_selected(1))
        self.tree.bind("<Control-a>", lambda e: (self.tree.selection_set(self.tree.get_children()),
                                                 "break")[1])
        self.tree.bind("<Button-3>", self._on_right_click)
        # The right-click menu from the keyboard: Shift+F10 or the Menu key.
        self.tree.bind("<Shift-F10>", self._on_menu_key)
        if os.name == "nt":
            self.tree.bind("<App>", self._on_menu_key)
        self.tree.bind("<ButtonPress-1>", self._on_tree_press, add="+")
        self.tree.bind("<B1-Motion>", self._on_tree_drag, add="+")
        self.tree.bind("<ButtonRelease-1>", self._on_tree_release, add="+")

        sb = ttk.Scrollbar(list_wrap, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(list_wrap, orient="horizontal", command=self.tree.xview)

        def xscroll(lo, hi):     # shown only while the columns are wider than the list
            hsb.set(lo, hi)
            if float(lo) <= 0 and float(hi) >= 1:
                hsb.pack_forget()
            elif not hsb.winfo_ismapped():
                hsb.pack(side="bottom", fill="x", before=self.tree)
        self.tree.configure(yscrollcommand=sb.set, xscrollcommand=xscroll)
        # Scrollbar first: the list asks for all its columns' width and, packed first,
        # took the scrollbar's room whenever the columns were wider than the window.
        sb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self._apply_thumbs_mode()

        # Shown over the empty list (_update_empty_state). A click opens Add files.
        self._empty = ttk.Frame(list_wrap, padding=20, cursor="hand2")
        big = ttk.Label(self._empty, anchor="center", cursor="hand2",
                        text=_("Drop videos or folders here") if _HAS_DND else _("No videos yet"),
                        font="SunValleySubtitleFont" if _HAS_SVTTK else "TkHeadingFont")
        small = ttk.Label(self._empty, anchor="center", cursor="hand2", style="Muted.TLabel",
                          text=_("or click Add files (Ctrl+O) or Add folder (Ctrl+Shift+O)"))
        big.pack()
        small.pack(pady=(6, 0))
        for w in (self._empty, big, small):
            w.bind("<Button-1>", lambda e: self.add_files())

        # Bottom: overall progress + start/cancel
        bot = ttk.Frame(self.root, padding=(10, 6, 10, 10))
        bot.pack(fill="x")

        self.overall_progress = ttk.Progressbar(bot, mode="determinate", maximum=100)
        self.overall_progress.pack(fill="x", pady=(0, 6))

        bot_row = ttk.Frame(bot)
        bot_row.pack(fill="x")
        self.status_label = ttk.Label(bot_row, text=self._initial_status_text())
        self.count_label = ttk.Label(bot_row, style="Muted.TLabel")      # "12 files"
        self.watch_label = ttk.Label(bot_row, style="Muted.TLabel")      # "Watching TV"
        self._show_watching()

        self.cancel_btn = ttk.Button(bot_row, text=_("Cancel"), command=self.cancel_all, state="disabled")
        self.cancel_btn.pack(side="right", padx=2)

        self.pause_btn = ttk.Button(bot_row, text=_("Pause"), command=self.toggle_pause, state="disabled")
        self.pause_btn.pack(side="right", padx=2)

        self.start_btn = ttk.Button(bot_row, text=_("Start"), command=self.start, style="Accent.TButton")
        self.start_btn.pack(side="right", padx=2)

        if feedback.FORM_URL:     # also in the Help menu, for the keyboard
            self._link_font = self._font(self._body_font(), underline=True)   # ref: Tk drops it on GC
            link = ttk.Label(bot_row, text=_("Send feedback"), cursor="hand2", font=self._link_font)
            link.pack(side="right", padx=(0, 14))
            link.bind("<Button-1>", lambda e: self.send_feedback())
        # Packed after the buttons, so a long text gets cut, never the buttons.
        self.status_label.pack(side="left")
        self.count_label.pack(side="left", padx=(16, 0))
        self.watch_label.pack(side="left", padx=(16, 0))

        # Right-click context menu (Shift+F10 or the Menu key from the keyboard)
        self.ctx_menu = tk.Menu(self.root, tearoff=0)
        self.ctx_menu.add_command(label=_("Open output"), command=self.open_output_file,
                                  accelerator=_("Enter"), underline=0)
        self.ctx_menu.add_command(label=_("Show in folder"), command=self.show_in_folder, underline=0)
        self.ctx_menu.add_command(label=_("Open log"), command=self.open_log_file, underline=5)
        self.ctx_menu.add_command(label=_("Preview"), command=self.preview_selected, underline=0)
        self.ctx_menu.add_command(label=_("Inspect"), command=self.inspect_selected, underline=0)
        self.ctx_menu.add_command(label=_("Audio tracks…"), command=self.choose_audio_tracks,
                                  underline=0)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label=_("Convert next"), command=self.convert_next, underline=8)
        self.ctx_menu.add_command(label=_("Convert again"), command=self.convert_again, underline=9)
        self.ctx_menu.add_command(label=_("Move up"), command=lambda: self._move_selected(-1),
                                  accelerator=_("Alt+Up"), underline=5)
        self.ctx_menu.add_command(label=_("Move down"), command=lambda: self._move_selected(1),
                                  accelerator=_("Alt+Down"), underline=5)
        self.ctx_menu.add_command(label=_("Join into one file"), command=self.join_selected,
                                  accelerator=_("Ctrl+J"), underline=0)
        self.ctx_menu.add_command(label=_("Remove from list"), command=self.remove_selected,
                                  accelerator=_("Delete"), underline=0)

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)

        # Alt+the underlined letter opens a menu; the shortcuts work anywhere in the window.
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label=_("Add files..."), command=self.add_files,
                              accelerator=_("Ctrl+O"), underline=4)
        file_menu.add_command(label=_("Add folder..."), command=self.add_folder,
                              accelerator=_("Ctrl+Shift+O"), underline=5)
        file_menu.add_command(label=_("Clear list"), command=self.clear_files, underline=0)
        file_menu.add_separator()
        file_menu.add_command(label=_("Conversion history..."), command=self.show_history,
                              underline=11)
        file_menu.add_command(label=_("Conversion analytics..."), command=self.show_analytics,
                              underline=11)
        file_menu.add_command(label=_("Thumbnail gallery..."), command=self.show_gallery,
                              underline=0)
        file_menu.add_separator()
        file_menu.add_command(label=_("Exit"), command=self._quit_app, underline=1)
        menubar.add_cascade(label=_("File"), menu=file_menu, underline=0)

        run_menu = tk.Menu(menubar, tearoff=0)
        run_menu.add_command(label=_("Start"), command=self.start, accelerator=_("Ctrl+Enter"),
                             underline=0)
        run_menu.add_command(label=_("Pause / Resume"), command=self.toggle_pause,
                             accelerator=_("Ctrl+P"), underline=0)
        run_menu.add_command(label=_("Cancel"), command=self.cancel_all, underline=0)
        run_menu.add_command(label=_("Retry failed"), command=self.retry_failed,
                             accelerator=_("Ctrl+R"), underline=0)
        run_menu.add_separator()
        run_menu.add_command(label=_("Convert selected next"), command=self.convert_next,
                             underline=17)
        run_menu.add_command(label=_("Convert selected again"), command=self.convert_again,
                             underline=18)
        run_menu.add_command(label=_("Move selected up"), command=lambda: self._move_selected(-1),
                             accelerator=_("Alt+Up"), underline=14)
        run_menu.add_command(label=_("Move selected down"), command=lambda: self._move_selected(1),
                             accelerator=_("Alt+Down"), underline=14)
        run_menu.add_command(label=_("Join selected into one file"), command=self.join_selected,
                             accelerator=_("Ctrl+J"), underline=0)
        sort_menu = tk.Menu(run_menu, tearoff=0)      # = clicking a column header
        for key, label in (("file", N_("File name")), ("folder", N_("Folder")), ("size", N_("Size")),
                           ("duration", N_("Length")), ("status", N_("Status"))):
            sort_menu.add_command(label=_(label), underline=0, command=lambda k=key: self._sort_by(k))
        run_menu.add_cascade(label=_("Sort list by"), menu=sort_menu, underline=5)
        menubar.add_cascade(label=_("Convert"), menu=run_menu, underline=0)

        for keys, action in (("<Control-o>", self.add_files), ("<Control-O>", self.add_folder),
                             ("<Control-Return>", self.start), ("<Control-p>", self.toggle_pause),
                             ("<Control-r>", self.retry_failed), ("<Control-j>", self.join_selected)):
            self.root.bind_all(keys, lambda e, a=action: (a(), "break")[1])

        edit_menu = tk.Menu(menubar, tearoff=0)
        self.hw_var = tk.BooleanVar(value=self.settings.get("prefer_hw"))
        edit_menu.add_checkbutton(
            label=_("Prefer GPU encoding when available"),
            variable=self.hw_var, command=self._on_hw_change, underline=7,
        )
        self.delete_after_var = tk.BooleanVar(
            value=self.settings.get("delete_source_after_success")
        )
        edit_menu.add_checkbutton(
            label=_("Delete source file after successful conversion"),
            variable=self.delete_after_var, command=self._on_delete_after_change, underline=0,
        )
        self.tray_var = tk.BooleanVar(value=self.settings.get("minimize_to_tray"))
        edit_menu.add_checkbutton(
            label=_("Minimize to system tray on close"),
            variable=self.tray_var, command=self._on_tray_change, underline=0,
            state="normal" if tray.available() else "disabled",
        )
        # Not saved: a forgotten "Shut down" must not carry over to the next launch.
        self.when_done_var = tk.StringVar(value="nothing")
        if os.name == "nt":
            done_menu = tk.Menu(edit_menu, tearoff=0)
            for label, val, key in ((N_("Do nothing"), "nothing", 0), (N_("Sleep"), "sleep", 0),
                                    (N_("Shut down"), "shutdown", 1)):
                done_menu.add_radiobutton(label=_(label), variable=self.when_done_var, value=val,
                                          underline=key)
            edit_menu.add_cascade(label=_("When conversions finish"), menu=done_menu, underline=0)
        edit_menu.add_command(label=_("Watch a folder..."), command=self.choose_watch_folder,
                              underline=1)
        edit_menu.add_command(label=_("Stop watching"), command=self.stop_watching, underline=3)
        edit_menu.add_separator()
        theme = self.settings.get("theme")
        self.theme_var = tk.StringVar(value=theme if theme in ("light", "dark") else "system")
        theme_menu = tk.Menu(edit_menu, tearoff=0)
        for label, val in ((N_("Same as Windows"), "system"), (N_("Light"), "light"), (N_("Dark"), "dark")):
            theme_menu.add_radiobutton(label=_(label), variable=self.theme_var, value=val,
                                       command=self._on_theme_change, underline=0)
        edit_menu.add_cascade(label=_("Theme"), menu=theme_menu, underline=0,
                              state="normal" if _HAS_SVTTK else "disabled")
        size = self.settings.get("text_size")
        self.text_size_var = tk.StringVar(value=str(size) if size in TEXT_SIZES else "system")
        size_menu = tk.Menu(edit_menu, tearoff=0)
        for label, val in [(N_("Same as Windows"), "system")] + [(f"{p}%", str(p)) for p in TEXT_SIZES]:
            size_menu.add_radiobutton(label=_(label), variable=self.text_size_var, value=val,
                                      command=self._on_text_size_change,
                                      underline=0 if val == "system" else -1)
        edit_menu.add_cascade(label=_("Text size"), menu=size_menu, underline=2)
        lang = self.settings.get("language")
        self.language_var = tk.StringVar(value=lang if lang in i18n.LANGUAGES else "system")
        lang_menu = tk.Menu(edit_menu, tearoff=0)
        for code, name in [("system", _("Same as Windows"))] + list(i18n.LANGUAGES.items()):
            lang_menu.add_radiobutton(label=name, variable=self.language_var, value=code,
                                      command=self._on_language_change)
        edit_menu.add_cascade(label=_("Language"), menu=lang_menu, underline=0)
        menubar.add_cascade(label=_("Settings"), menu=edit_menu, underline=0)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label=_("Check for updates..."), underline=0,
                              command=lambda: self._check_updates_async(manual=True))
        self.check_updates_var = tk.BooleanVar(value=self.settings.get("check_updates"))
        help_menu.add_checkbutton(
            label=_("Check for updates on startup"), underline=22,
            variable=self.check_updates_var, command=self._on_check_updates_change,
        )
        help_menu.add_separator()
        help_menu.add_command(label=_("What's new"), command=self.show_whats_new, underline=0)
        if feedback.FORM_URL:
            help_menu.add_command(label=_("Send feedback..."), command=self.send_feedback,
                                  underline=0)
        help_menu.add_command(label=_("About"), command=self._show_about, underline=0)
        menubar.add_cascade(label=_("Help"), menu=help_menu, underline=0)

    def _initial_status_text(self):
        hw = working_hw_encoders()
        if hw:
            return _("Ready  •  GPU encoder available: {encoder}").format(encoder=hw[0])
        return _("Ready  •  CPU encoding only")

    def _enable_dnd(self):
        if not _HAS_DND:
            return
        self.root.drop_target_register(DND_FILES)
        self.root.dnd_bind("<<Drop>>", self._on_drop)

    def _on_drop(self, event):
        self._add_videos(self.root.tk.splitlist(event.data))

    def add_files(self):
        paths = filedialog.askopenfilenames(
            title=_("Select video files"),
            filetypes=[
                (_("Video files"), " ".join("*" + e for e in SUPPORTED_EXTS)),
                (_("MPEG-TS files"), "*.ts *.m2ts *.mts"),
                ("Matroska / WebM", "*.mkv *.webm"),
                (_("All files"), "*.*"),
            ],
        )
        if paths:
            self._add_paths(list(paths))

    def add_folder(self):
        d = filedialog.askdirectory(title=_("Select a folder to scan for video files"))
        if d:
            self._add_videos([d])

    def _add_videos(self, paths):
        """Queue the supported videos in paths (files and folders)."""
        found = find_videos(paths)
        if found:
            self._add_paths(found)
        else:
            messagebox.showinfo(_("Add videos"), _("No supported video files found.") + "\n\n"
                                + _("Supported: {types}").format(types=" ".join(SUPPORTED_EXTS)))

    def _add_paths(self, paths):
        existing = {str(p) for j in self.jobs for p in j.sources()}
        added = 0
        new_jobs = []
        done = history.done_index(self.history.all())
        for p in paths:
            p = os.path.abspath(p)
            if p in existing:
                continue
            src = Path(p)
            try:
                size, mtime = src.stat().st_size, src.stat().st_mtime
            except OSError:
                size, mtime = 0, 0.0
            job = Job(src=src, out_dir=Path("."), file_size=size)
            before = history.converted_before(done, p, mtime)
            if before:
                job.status = CONVERTED_BEFORE
                job.stage = _("Converted before ({date})").format(date=before.timestamp[:10])
                job.out_path = Path(before.out) if before.out else None
                job.out_size = before.size
            self.jobs.append(job)
            iid = str(id(job))
            self.job_by_iid[iid] = job
            self.tree.insert("", "end", iid=iid, values=self._row_values(job))
            existing.add(p)
            added += 1
            new_jobs.append(job)
        if added:
            self._refresh_button_state()
            self._apply_order()     # numbers the new rows; they go last, so no sort arrow
            self._in_background(new_jobs, self._probe_length, self._set_length)
            if self.show_thumbs_var.get():
                self._load_thumbs_async(new_jobs, self._THUMB_W, self._set_row_thumb,
                                        height=self._THUMB_H)

    def remove_selected(self):
        sel = self.tree.selection()
        if self.is_running and sel:
            # Also mid-batch (running or paused): files not started yet are skipped,
            # one that is converting is stopped and its partial file deleted.
            jobs = [self.job_by_iid[i] for i in sel if i in self.job_by_iid]
            busy = sum(j.status == "Running" for j in jobs)
            if busy and not messagebox.askyesno(
                    _("Remove from list"),
                    _("One of these files is converting right now. Stop it and remove it from "
                      "the list?") if busy == 1 else
                    _("{n} of these files are converting right now. Stop them and remove them "
                      "from the list?").format(n=busy)):
                return
            self.queue.remove(jobs)
        for iid in sel:
            job = self.job_by_iid.pop(iid, None)
            if job:
                self.jobs.remove(job)
            self._row_thumbs.pop(iid, None)   # iid = id(job); a reused id must not inherit it
            self.tree.delete(iid)
        self._refresh_button_state()
        self._apply_order(self._sort)       # renumber; still sorted, so keep the arrow

    def choose_watch_folder(self):
        d = filedialog.askdirectory(
            title=_("Convert the new videos that appear in this folder (and below)"))
        if not d:
            return
        self.settings.set("watch_folder", d)
        self.settings.set("watch_since", time.time())     # new ones only, not what's there
        self.settings.save()
        self._watch_seen = {}
        self._show_watching()

    def stop_watching(self):
        self.settings.set("watch_folder", "")
        self.settings.save()
        self._show_watching()

    def _show_watching(self):
        folder = self.settings.get("watch_folder")
        self.watch_label.config(
            text=_("Watching {folder}").format(folder=Path(folder).name or folder) if folder else "")

    _watch_waiting = False          # recordings arrived during a batch: start once it ends

    def _watch_tick(self):
        """Every 15 s: look for finished recordings in the watched folder (on a worker
        thread: a big folder takes a while), then add and convert them."""
        folder = self.settings.get("watch_folder")
        # No isdir() here: on a share that is offline it takes 20 s, freezing the window.
        if folder and not self._watch_busy:
            self._watch_busy = True
            since, seen = float(self.settings.get("watch_since") or 0), dict(self._watch_seen)

            def scan():
                try:
                    result = finished_recordings(folder, since, seen, time.time())
                except OSError:
                    result = ([], seen)
                self.root.after(0, self._watch_found, folder, *result)
            threading.Thread(target=scan, daemon=True).start()
        self.root.after(15000, self._watch_tick)

    def _watch_found(self, folder, ready, seen):
        self._watch_busy = False
        if folder != self.settings.get("watch_folder"):     # stopped or changed meanwhile
            return
        self._watch_seen = seen
        before = set(self._watch_handled)
        new = watch_pick(ready, seen, self._watch_handled, self._known_paths)
        # Saved, not taken from the history: that can be cleared, and keeps 500 entries,
        # and our outputs land in this folder too (were converted again after a restart).
        if self._watch_handled != before:
            self.settings.set("watch_handled", sorted(self._watch_handled))
            self.settings.save()
        if new:
            self._add_paths(new)
            self._watch_start()

    def _known_paths(self) -> set:
        """What's listed (with outputs), and what the history says was converted."""
        known = {os.path.normcase(str(p)) for j in self.jobs
                 for p in (*j.sources(), j.out_path) if p}
        return known | {os.path.normcase(x) for e in self.history.all()
                        for x in (e.out, e.src if e.result == "Done" else "") if x}

    def _watch_start(self):
        self._watch_waiting = self.is_running
        if not self.is_running and any(j.status == "Queued" for j in self.jobs):
            self.start(retry_failed=False)

    def join_selected(self):
        """Join the selected files, in list order, into one output: recorders split long
        recordings into parts (00001.ts, 00002.ts…)."""
        sel = set(self.tree.selection())
        picked = [j for j in self.jobs if str(id(j)) in sel]
        if self.is_running:
            messagebox.showinfo(_("Join into one file"), _("Wait until the conversions finish."))
            return
        if len(picked) < 2:
            messagebox.showinfo(_("Join into one file"),
                                _("Select the parts to join first (Ctrl+click or Shift+click)."))
            return
        parts = [p for j in picked for p in j.sources()]
        names = "\n".join(f"{n}. {p.name}" for n, p in enumerate(parts[:12], 1))
        more = "\n" + _("…and {n} more").format(n=len(parts) - 12) if len(parts) > 12 else ""
        if not messagebox.askokcancel(
                _("Join into one file"),
                _("Join these {n} files, in this order, into one?").format(n=len(parts))
                + f"\n\n{names}{more}\n\n"
                + _("To change the order, cancel and move them in the list (Alt+Up/Down).")):
            return
        at = self.jobs.index(picked[0])
        for j in picked:
            iid = str(id(j))
            self.jobs.remove(j)
            self.job_by_iid.pop(iid, None)
            self._row_thumbs.pop(iid, None)
            self.tree.delete(iid)
        self._add_joined(parts, at)

    def _add_joined(self, parts, at=None):
        """One job reading every part in turn (see Converter._join_input)."""
        job = Job(src=parts[0], out_dir=Path("."), parts=tuple(parts),
                  file_size=sum(p.stat().st_size for p in parts if p.exists()))
        self.jobs.insert(len(self.jobs) if at is None else at, job)
        iid = str(id(job))
        self.job_by_iid[iid] = job
        self.tree.insert("", "end", iid=iid, values=self._row_values(job))
        self._refresh_button_state()
        self._apply_order()
        self.tree.selection_set(iid)
        self._in_background([job], self._probe_length, self._set_length)

    @staticmethod
    def _probe_length(job):
        return sum(probe_duration(p) or 0 for p in job.sources()) or None

    def convert_again(self):
        """Queue finished files again (converted before, done or skipped)."""
        if self.is_running:     # the batch frees its output names by out_path, cleared here
            messagebox.showinfo(_("Convert again"), _("Wait until the conversions finish."))
            return
        for iid in self.tree.selection():
            j = self.job_by_iid.get(iid)
            if j and j.status in (*FINISHED, "Skipped"):
                j.status, j.stage, j.out_path, j.out_size, j.progress_pct = "Queued", "", None, 0, 0
                self._refresh_row(j)
        self._refresh_button_state()

    def convert_next(self):
        """Move the selected files to the top: the list order is the conversion order,
        also for files waiting in a running batch."""
        sel = set(self.tree.selection())
        picked = [j for j in self.jobs if str(id(j)) in sel]
        if picked:
            self.jobs = picked + [j for j in self.jobs if str(id(j)) not in sel]
            self._apply_order()

    def choose_audio_tracks(self):
        """Pick which audio tracks to keep, for all selected files (TV recordings often
        carry several languages). The first selected file's tracks are listed."""
        jobs = [self.job_by_iid[i] for i in self.tree.selection() if i in self.job_by_iid]
        if not jobs:
            return
        # Every file is read first, in the background: one by one on the window's thread
        # (when OK was pressed) froze it with many files selected.
        self.root.config(cursor="watch")
        found = {}

        def ready(job, tracks):
            found[id(job)] = tracks or []
            if len(found) == len(jobs):
                self.root.config(cursor="")
                self._audio_tracks_dialog(jobs, [found[id(j)] for j in jobs])
        self._in_background(jobs, lambda j: audio_tracks(j.src), ready)

    def _audio_tracks_dialog(self, jobs, all_tracks):
        tracks = all_tracks[0]
        if len(tracks) < 2:
            messagebox.showinfo(_("Audio tracks"), (
                _("{name} has one audio track.") if tracks
                else _("{name} has no audio tracks.")).format(name=jobs[0].src.name))
            return
        win = tk.Toplevel(self.root)
        win.title(_("Audio tracks"))
        win.transient(self.root)
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=_("Keep these audio tracks (for the selected files with these same "
                               "tracks):") if len(jobs) > 1 else _("Keep these audio tracks:")
                  ).pack(anchor="w", pady=(0, 8))
        current = jobs[0].audio_tracks
        picks, boxes = [], []
        for n, t in enumerate(tracks):
            var = tk.BooleanVar(value=current is None or n in current)
            desc = " · ".join(str(x) for x in (t["lang"] or _("unknown language"), t["codec"],
                                                f"{t['channels']} ch" if t["channels"] else "",
                                                t["title"]) if x)
            boxes.append(ttk.Checkbutton(body, text=_("Track {n}: {description}").format(
                n=n + 1, description=desc), variable=var))
            boxes[-1].pack(anchor="w")
            picks.append(var)
        ttk.Label(body, text=_("Audio-only formats (MP3, M4A, WAV, FLAC, Opus) keep only the "
                  "first ticked track."), style="Muted.TLabel").pack(anchor="w", pady=(8, 0))

        def ok():
            keep = tuple(n for n, v in enumerate(picks) if v.get())
            if not keep:
                messagebox.showinfo(_("Audio tracks"), _("Tick at least one track."), parent=win)
                return
            same = same_audio_tracks(jobs, all_tracks)
            for j in same:
                j.audio_tracks = None if len(keep) == len(tracks) else keep
            win.destroy()
            if len(same) < len(jobs):
                messagebox.showinfo(_("Audio tracks"), _(
                    "{n} of the selected files have different audio tracks, so they were left "
                    "as they were.").format(n=len(jobs) - len(same)))
        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(12, 0))
        ttk.Button(btns, text=_("OK"), command=ok,
                   style="Accent.TButton" if _HAS_SVTTK else "TButton").pack(side="right")
        ttk.Button(btns, text=_("Cancel"), command=win.destroy).pack(side="right", padx=6)
        self._keyboard_dialog(win, boxes[0], on_enter=ok)

    def clear_files(self):
        if self.is_running:
            return
        self.tree.delete(*self.tree.get_children())
        self.jobs.clear()
        self.job_by_iid.clear()
        self._row_thumbs.clear()
        self._refresh_button_state()
        self._clear_queue_file()
        self._taskbar_show(winui.TaskbarProgress.NONE)     # a red bar from the last batch

    def choose_output(self):
        d = filedialog.askdirectory(title=_("Select output folder"))
        if d:
            self.output_var.set(d)
            self.settings.set("output_dir", d)
            self.settings.save()

    def reset_output(self):
        self.output_var.set(SAME_AS_SOURCE)
        self.settings.set("output_dir", SAME_AS_SOURCE)
        self.settings.save()

    def _on_mode_change(self, _event=None):
        label = self.mode_var.get()
        for mode, lbl in MODE_LABELS.items():
            if _(lbl) == label:
                self.settings.set("mode", mode.value)
                self.settings.save()
                break

    def _selected_format(self) -> str:
        return self._fmt_label_to_id.get(self.format_var.get(), "mp4")

    def _on_format_change(self, _event=None):
        self.settings.set("out_format", self._selected_format())
        self.settings.save()
        self._show_video_choices()

    def _selected_video(self):
        """(codec, quality, max height) for re-encodes, as saved."""
        codec = self.settings.get("video_codec")
        quality = str(self.settings.get("quality"))
        height = self.settings.get("max_height")
        return (codec if codec in CODEC_LABELS else "h264",
                quality if quality in QUALITY_LABELS or quality.startswith("size:") else "balanced",
                height if height in HEIGHT_LABELS else 0)

    def _show_video_choices(self):
        """The re-encode combos show the saved choices; audio formats have no picture."""
        codec, quality, height = self._selected_video()
        self.codec_var.set(_(CODEC_LABELS[codec]))
        self.quality_var.set(_(QUALITY_LABELS[quality]) if quality in QUALITY_LABELS
                             else _("Fit to {mb} MB").format(mb=quality[5:]))
        self.height_var.set(_(HEIGHT_LABELS[height]))
        video = REGISTRY[self._selected_format()].kind == "video"
        for combo in self._video_combos:
            combo.config(state="readonly" if video else "disabled")

    def _save_video(self, **values):
        for key, value in values.items():
            self.settings.set(key, value)
        self.settings.save()
        self._show_video_choices()

    def _on_preset_change(self, _event=None):
        pid = next((k for k, p in PRESETS.items() if _(p[0]) == self.preset_var.get()), "custom")
        if pid != "custom":
            _label, mode, fmt, codec, quality, height = PRESETS[pid]
            self.mode_var.set(_(MODE_LABELS[mode]))
            self.format_var.set(_(REGISTRY[fmt].label))
            self.settings.set("mode", mode.value)
            self.settings.set("out_format", fmt)
            self._save_video(video_codec=codec, quality=quality, max_height=height)
        for g in self._custom_groups:
            self._opts.show(g, pid == "custom")

    def _on_codec_change(self, _event=None):
        label = self.codec_var.get()
        self._save_video(video_codec=next(k for k, v in CODEC_LABELS.items() if _(v) == label))

    def _on_height_change(self, _event=None):
        label = self.height_var.get()
        self._save_video(max_height=next(k for k, v in HEIGHT_LABELS.items() if _(v) == label))

    def _on_quality_change(self, _event=None):
        label = self.quality_var.get()
        if label != _(FIT_TO_SIZE):
            self._save_video(quality=next(k for k, v in QUALITY_LABELS.items() if _(v) == label))
            return
        from tkinter import simpledialog
        old = self._selected_video()[1]
        mb = simpledialog.askinteger(
            _("Fit to size"), _("Largest size for each converted file, in MB:"), parent=self.root,
            initialvalue=int(old[5:]) if old.startswith("size:") else 700,
            minvalue=10, maxvalue=10_000_000)
        self._save_video(quality=f"size:{mb}" if mb else old)    # Cancel keeps the old one

    def _on_conflict_change(self):
        self.settings.set("conflict", self.conflict_var.get())
        self.settings.save()

    def _on_concurrency_change(self, _event=None):
        try:
            n = int(self.concurrency_var.get())
        except ValueError:
            n = 2
        self.settings.set("concurrency", max(1, min(8, n)))
        self.settings.save()

    def _on_hw_change(self):
        v = self.hw_var.get()
        self.settings.set("prefer_hw", v)
        self.settings.save()
        self.converter.prefer_hw = v

    def _on_theme_change(self):
        self.settings.set("theme", self.theme_var.get())
        self.settings.save()
        self._apply_theme()

    def _on_language_change(self):
        code = self.language_var.get()
        self.settings.set("language", code)
        self.settings.save()
        new = code if code in i18n.LANGUAGES else i18n.windows_language()
        text = N_("Restart TS-Converter to see it in {language}.")
        messagebox.showinfo(i18n.LANGUAGES[new], (i18n.catalog(new).get(text) or text).format(
            language=i18n.LANGUAGES[new]))

    def _on_text_size_change(self):
        v = self.text_size_var.get()
        self.settings.set("text_size", int(v) if v.isdigit() else "system")
        self.settings.save()
        self._apply_text_size()

    def _on_delete_after_change(self):
        v = self.delete_after_var.get()
        if v and not self.settings.get("delete_source_warned"):
            ok = messagebox.askokcancel(
                _("Delete source files?"),
                _("When this is on, the original file is permanently deleted after each "
                  "successful conversion. It is NOT sent to the Recycle Bin.") + "\n\n"
                + _("Check the output folder and the 'If exists' choice before you start. "
                    "Continue?"),
                icon="warning",
            )
            if not ok:
                self.delete_after_var.set(False)
                return
            self.settings.set("delete_source_warned", True)
        self.settings.set("delete_source_after_success", v)
        self.settings.save()

    def _selected_mode(self) -> Mode:
        label = self.mode_var.get()
        for mode, lbl in MODE_LABELS.items():
            if _(lbl) == label:
                return mode
        return Mode.AUTO

    def _selected_conflict(self) -> ConflictPolicy:
        return ConflictPolicy(self.conflict_var.get())

    def start(self, retry_failed=True):
        if self.is_running or not self.jobs:
            return

        mode = self._selected_mode()
        conflict = self._selected_conflict()
        out_format = self._selected_format()
        codec, quality, max_height = self._selected_video()
        if REGISTRY[out_format].kind == "video" and (max_height or quality.startswith("size:")):
            mode = Mode.REENCODE        # as the engine does: a copy can't resize or shrink
        output_val = self.output_var.get()
        ext = REGISTRY[out_format].ext

        def out_dir(j):
            return j.src.parent if output_val == SAME_AS_SOURCE else Path(output_val)

        if REGISTRY[out_format].kind == "video":       # audio outputs are far smaller
            todo = [j for j in self.jobs if not left_alone(j, ext, retry_failed)]
            short = space_shortfall((out_dir(j), j.file_size) for j in todo)
            if short and not messagebox.askyesno(_("Not enough free space?"), "\n".join(
                    _("{folder}: about {needed} needed, {free} free").format(
                        folder=d, needed=fmt_size(need), free=fmt_size(free))
                    for d, need, free in short) + "\n\n"
                    + _("The converted files may not fit. Start anyway?"), icon="warning"):
                return
        for j in self.jobs:
            if left_alone(j, ext, retry_failed):
                continue
            j.mode = mode
            j.conflict = conflict
            j.out_format = out_format
            j.video_codec, j.quality, j.max_height = codec, quality, max_height
            j.out_dir = out_dir(j)
            j.status = "Queued"
            j.stage = ""
            j.error = None
            j.error_full = None
            j.seconds_done = 0
            j.speed = 0
            j.progress_pct = 0
            j.eta_seconds = 0
            j.out_path = None
            j.out_size = 0
            j.actually_used = None
            j.started_at = None
            j.completed_at = None
            self._refresh_row(j)

        self.is_running = True
        self.start_btn.config(state="disabled")
        self.retry_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")
        self.pause_btn.config(state="normal", text=_("Pause"))
        self.status_label.config(text=_("Converting..."))
        self._batch = []
        self._show_progress(0)

        pending = [j for j in self.jobs if not left_alone(j, ext, retry_failed)]
        self._batch = pending
        # The batch keeps this many workers; a new Parallel setting applies to the next one.
        self._workers = int(self.settings.get("concurrency") or 2)
        rates = self.settings.get("eta_rates")
        self._prior_rate = float(rates.get(mode.value, 0)) if isinstance(rates, dict) else 0.0
        self.queue.start(pending)
        self.root.after(1000, self._tick_eta)

    def _tick_eta(self):
        """Every second during a batch: "Converting... • about 12:34 left"."""
        if not self.is_running:
            return
        if not self.queue.is_paused() and not self.queue.cancel_event.is_set():
            batch = {id(j) for j in self._batch}     # list order; removed files are gone
            eta = fmt_eta(batch_eta([j for j in self.jobs if id(j) in batch], time.time(),
                                    self._workers, self._prior_rate))
            then = {"sleep": "  •  " + _("then sleep"),
                    "shutdown": "  •  " + _("then shut down")}.get(
                self.when_done_var.get(), "")
            self.status_label.config(
                text=_("Converting...") + ("  •  " + _("about {time} left").format(time=eta)
                                           if eta else "") + then)
        self.root.after(1000, self._tick_eta)

    def cancel_all(self):
        if not self.is_running:
            return
        self.queue.cancel()
        self.cancel_btn.config(state="disabled")
        self.pause_btn.config(state="disabled", text=_("Pause"))
        self.status_label.config(text=_("Cancelling..."))

    def toggle_pause(self):
        if not self.is_running:
            return
        if self.queue.toggle_pause():
            self.pause_btn.config(text=_("Resume"))
            self.status_label.config(text=_("Paused (running jobs suspended; new ones held)"))
        else:
            self.pause_btn.config(text=_("Pause"))
            self.status_label.config(text=_("Converting..."))
        self._show_progress(self.overall_progress["value"])

    def _show_progress(self, pct):
        """Batch progress in the bar, the window title (screen readers read it out, and
        Alt+Tab shows it) and on the taskbar button."""
        self.overall_progress.config(value=pct)
        if not self.is_running:            # a late update after the batch ended
            return
        paused = self.queue.is_paused()
        self.root.title((_("Paused") if paused else f"{float(pct):.0f}%") + f" · {APP_NAME}")
        failed = any(j.status == "Failed" for j in self._batch)
        tp = winui.TaskbarProgress
        self._taskbar_show(tp.PAUSED if paused else tp.ERROR if failed else tp.NORMAL, pct)

    def _taskbar_show(self, state, pct=0.0):
        if self._taskbar is None:
            self._taskbar = winui.TaskbarProgress()
        self._taskbar.show(self.root, state, float(pct))

    def _finish(self, success, failed, cancelled, total):
        self.is_running = False
        self.start_btn.config(state="normal")
        self.cancel_btn.config(state="disabled")
        self.pause_btn.config(state="disabled", text=_("Pause"))
        self.root.title(APP_NAME)
        tp = winui.TaskbarProgress
        self._taskbar_show(tp.ERROR if failed else tp.NONE, 100)    # red until the next Start
        parts = [_("{done}/{total} done").format(done=success, total=total)]
        if failed:
            parts.append(_("{n} failed").format(n=failed))
        if cancelled:
            parts.append(_("{n} cancelled").format(n=cancelled))
        done = [j for j in self._batch if j.status == "Done" and j.out_size]
        if done:
            parts.append(f"{fmt_size(sum(j.file_size for j in done))} → "
                         f"{fmt_size(sum(j.out_size for j in done))}")
        summary = "  •  ".join(parts)
        self.status_label.config(text=summary)
        self._refresh_button_state()
        self._save_queue()
        # Remember this batch's per-file speed per mode: the next batch's ETA starts from it.
        rate = file_rate(self._batch)
        if rate:
            rates = self.settings.get("eta_rates")
            rates = dict(rates) if isinstance(rates, dict) else {}
            rates[self._batch[0].mode.value] = rate
            self.settings.set("eta_rates", rates)
            self.settings.save()
        # Not after Cancel, nor for an empty batch (Start with everything already done).
        if total and not cancelled:
            self._announce_finish(summary.replace("  •  ", ", "))
        if self._watch_waiting and not cancelled:     # new recordings came in meanwhile
            self.root.after(2000, self._watch_start)
        elif success and not failed and not cancelled and not self._watch_waiting:
            self.root.after(1500, self._maybe_ask_rating)
        if self.when_done_var.get() != "nothing" and total and not cancelled:
            self._when_done_countdown(self.when_done_var.get())

    def _announce_finish(self, summary):
        """A notification when the user is in another app or the window is in the tray
        (Narrator reads it out); the done sound when they are looking at the app."""
        try:
            away = self.root.focus_get() is None         # another app is active
        except (KeyError, tk.TclError):                  # focus in a combobox's popup list
            away = False
        if self._hidden and self.tray:
            self.tray.notify(summary, _("Conversions finished"))
        elif away and tray.available():
            self._brief_notification(summary)
        else:
            winui.done_sound()

    STORE_REVIEW = "ms-windows-store://review/?ProductId=9P46DT0NLVWV"

    def _maybe_ask_rating(self):
        """Store version, once: after 10 successful conversions, ask for a rating (they
        decide the app's place in Store searches). Only while the user is looking."""
        try:
            looking = not self._hidden and self.root.focus_get() is not None
        except (KeyError, tk.TclError):
            looking = False
        if (not looking or self.is_running or self.settings.get("rating_asked")
                or not updater.store_package()
                or sum(e.result == "Done" for e in self.history.all()) < 10):
            return
        self.settings.set("rating_asked", True)        # asked once, whatever the answer
        self.settings.save()
        if messagebox.askyesno(
                _("Enjoying TS-Converter?"),
                _("A rating in the Microsoft Store helps other people find the app.") + "\n\n"
                + _("Rate it now? (You won't be asked again.)")):
            webbrowser.open(self.STORE_REVIEW)

    def _brief_notification(self, message):
        """Notifications come from a tray icon: show one for 30 s (it also leads back to
        the app)."""
        self._end_brief_notification()
        t = tray.Tray(APP_NAME, on_show=lambda: self.root.after(0, self._show_from_tray),
                      on_quit=lambda: self.root.after(0, self._quit_from_tray))
        if not t.start():
            winui.done_sound()
            return
        self._note_tray = t
        self.root.after(700, lambda: t.notify(message, _("Conversions finished")))
        self.root.after(30000, lambda: self._end_brief_notification(t))

    def _end_brief_notification(self, only=None):
        t = self._note_tray
        if t is not None and (only is None or only is t):
            t.stop()
            self._note_tray = None

    def _when_done_countdown(self, action, seconds=60):
        """Sleep or shut down after the batch, with a minute to cancel."""
        self.when_done_var.set("nothing")        # once per choice: not again after waking up
        what = (_("All conversions finished. Shutting down in {n} s…") if action == "shutdown"
                else _("All conversions finished. Going to sleep in {n} s…"))
        win = tk.Toplevel(self.root)             # not transient: shows even if hidden in tray
        win.title(_("Conversions finished"))
        win.attributes("-topmost", True)
        msg = ttk.Label(win, padding=(24, 20, 24, 8))
        msg.pack()
        cancel = ttk.Button(win, text=_("Cancel"), command=win.destroy)
        cancel.pack(pady=(0, 16))
        self._keyboard_dialog(win, cancel, on_enter=win.destroy)

        def tick(n):
            if not win.winfo_exists():
                return                           # cancelled
            if self.is_running:                  # new files came in (the folder watcher)
                win.destroy()
                self.when_done_var.set(action)   # so: after those
                return
            if n <= 0:
                win.destroy()
                power_action(action)
                return
            msg.config(text=what.format(n=n))
            win.after(1000, tick, n - 1)
        tick(seconds)

    def retry_failed(self):
        """Re-queue every Failed job and run them again."""
        if self.is_running:
            return
        retried = 0
        for j in self.jobs:
            if j.status == "Failed":
                j.status = "Queued"
                j.stage = ""
                j.out_size = 0
                j.error = None
                j.error_full = None
                j.progress_pct = 0
                j.seconds_done = 0
                j.speed = 0
                j.eta_seconds = 0
                self._refresh_row(j)
                retried += 1
        if retried:
            self.start()
        else:
            self._refresh_button_state()

    def _on_check_updates_change(self):
        self.settings.set("check_updates", bool(self.check_updates_var.get()))
        self.settings.save()

    def _check_updates_async(self, manual=False):
        if updater.store_package():      # the Microsoft Store installs the updates
            if manual:
                webbrowser.open("ms-windows-store://downloadsandupdates")
            return

        def work():
            info = updater.check_for_update(APP_VERSION)
            self.root.after(0, lambda: self._on_update_result(info, manual))
        threading.Thread(target=work, daemon=True).start()

    def _on_update_result(self, info, manual):
        if info is None:
            if manual:
                messagebox.showinfo(
                    _("Check for updates"),
                    _("You're on the latest version (v{version}).").format(version=APP_VERSION),
                )
            return
        if (not manual) and info.version == self.settings.get("skip_update_version"):
            return

        # Installed Windows builds can download + run the installer directly;
        # dev / portable / other platforms just open the download page.
        # Installed only (Inno puts unins000.exe beside the exe): from the portable zip,
        # setup installed a second copy and then relaunched the old portable exe.
        can_self_update = (getattr(sys, "frozen", False) and os.name == "nt"
                           and bool(info.setup_url)
                           and any(Path(sys.executable).parent.glob("unins*.exe")))
        if can_self_update:
            self._offer_self_update(info)
            return

        choice = messagebox.askyesnocancel(
            _("Update available"),
            _("{app} {new} is available — you have v{version}.").format(
                app=APP_NAME, new=info.tag, version=APP_VERSION) + "\n\n"
            + _("Yes — open the download page") + "\n" + _("No — remind me later") + "\n"
            + _("Cancel — skip this version"),
        )
        if choice is True:
            webbrowser.open(info.url)
        elif choice is None:            # Cancel = skip this version
            self.settings.set("skip_update_version", info.version)
            self.settings.save()

    def _offer_self_update(self, info):
        win = tk.Toplevel(self.root)
        win.title(_("Update available"))
        win.geometry(f"{self._px(470)}x{self._px(230)}")
        frame = ttk.Frame(win, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame, justify="left",
            text=_("{app} {new} is available.").format(app=APP_NAME, new=info.tag) + "\n"
            + _("You have v{version}.").format(version=APP_VERSION),
        ).pack(anchor="w")
        size_txt = f"  ({fmt_size(info.setup_size)})" if info.setup_size else ""
        status = ttk.Label(frame, style="Muted.TLabel",
                           text=_("Installer: {name}").format(name=info.setup_name) + size_txt)
        status.pack(anchor="w", pady=(6, 0))
        bar = ttk.Progressbar(frame, mode="determinate", maximum=100)

        btns = ttk.Frame(frame)
        btns.pack(side="bottom", fill="x", pady=(12, 0))

        def set_buttons(state):
            for w in btns.winfo_children():
                w.config(state=state)

        def busy():
            # The installer closes the app, so never start it mid-conversion.
            if self.is_running:
                status.config(text=_("Finish or cancel the running conversions first."))
                set_buttons("normal")
            return self.is_running

        def do_skip():
            self.settings.set("skip_update_version", info.version)
            self.settings.save()
            win.destroy()

        def finish_dl(ok, dest):
            if not win.winfo_exists():
                return
            if not ok:
                status.config(text=_("Download failed. Try the download page instead."))
                set_buttons("normal")
                return
            if info.setup_size and dest.stat().st_size != info.setup_size:
                status.config(text=_("Downloaded file looks wrong (size mismatch)."))
                set_buttons("normal")
                return
            if busy():                      # a batch was started during the download
                return
            status.config(text=_("Starting installer — the app will close and reopen…"))
            self.root.after(400, lambda: self._run_installer_and_quit(dest))

        def do_download():
            if busy():
                return
            set_buttons("disabled")
            bar.pack(fill="x", pady=(10, 0))
            status.config(text=_("Downloading…"))
            dest = Path(tempfile.gettempdir()) / (info.setup_name or "TSConverter-setup.exe")

            def on_progress(read, total):
                self.root.after(0, lambda: bar.config(value=read / total * 100))

            def work():
                ok = updater.download(info.setup_url, str(dest), on_progress=on_progress)
                self.root.after(0, lambda: finish_dl(ok, dest))
            threading.Thread(target=work, daemon=True).start()

        dl = ttk.Button(btns, text=_("Download & install"), command=do_download)
        dl.pack(side="left")
        ttk.Button(btns, text=_("Skip this version"), command=do_skip).pack(side="right")
        ttk.Button(btns, text=_("Later"), command=win.destroy).pack(side="right", padx=6)
        self._keyboard_dialog(win, dl)

    def _run_installer_and_quit(self, setup_path):
        try:
            subprocess.Popen(updater_cmdline(setup_path, sys.executable),
                             creationflags=0x08000000)  # CREATE_NO_WINDOW
        except OSError:
            webbrowser.open(setup_path if isinstance(setup_path, str) else str(setup_path))
            return
        self._tray_quit = True
        self._on_close()

    def _record_history(self, job: Job, result):
        out = str(job.out_path) if job.out_path else ""
        size = 0
        try:
            if job.out_path and job.out_path.exists():
                size = job.out_path.stat().st_size
        except OSError:
            pass
        job.out_size = size if result.status.value == "Done" else 0    # the row shows it
        self.history.add(history.HistoryEntry(
            timestamp=time.strftime("%Y-%m-%d %H:%M:%S"),
            # Not the first part's own path: that part alone was never converted.
            src=str(job.src) + (" (joined)" if job.parts else ""),
            out=out,
            result=result.status.value,
            encoder=result.used_encoder,
            duration=result.duration or job.duration,
            size=size,
            error=result.error,
        ))

    def show_history(self):
        entries = self.history.all()
        win = tk.Toplevel(self.root)
        win.title(_("Conversion history"))
        win.geometry(f"{self._px(900)}x{self._px(460)}")

        frame = ttk.Frame(win, padding=10)
        frame.pack(fill="both", expand=True)

        cols = ("when", "file", "result", "info", "length", "size")
        tree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        for key, label, width, anchor in (
            ("when", N_("When"), 140, "w"),
            ("file", N_("File"), 250, "w"),
            ("result", N_("Result"), 80, "w"),
            ("info", N_("Encoder"), 90, "w"),
            ("length", N_("Length"), 80, "e"),
            ("size", N_("Output size"), 100, "e"),
        ):
            tree.heading(key, text=_(label))
            tree.column(key, width=self._px(width), anchor=anchor)
        tree.tag_configure("Failed", foreground=PALETTE[self._theme]["failed"])
        tree.tag_configure("Done", foreground=PALETTE[self._theme]["done"])

        rows: dict[str, history.HistoryEntry] = {}
        for i, e in enumerate(entries):
            iid = str(i)
            rows[iid] = e
            tree.insert("", "end", iid=iid, tags=(e.result,), values=(
                e.timestamp,
                Path(e.src).name if e.src else "",
                e.result,
                e.encoder or "",
                fmt_duration(e.duration),
                fmt_size(e.size) if e.size else "",
            ))
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        if not entries:
            ttk.Label(frame, text=_("No conversions recorded yet."),
                      style="Muted.TLabel").place(relx=0.5, rely=0.5, anchor="center")

        def on_open(_e=None):
            sel = tree.selection()
            if not sel:
                return
            entry = rows.get(sel[0])
            if not entry:
                return
            if entry.result == "Done" and entry.out and Path(entry.out).exists():
                open_path(entry.out)
            elif entry.error:
                self._show_text_dialog(_("Error — {name}").format(name=Path(entry.src).name),
                                       entry.error)
        tree.bind("<Double-1>", on_open)
        tree.bind("<Return>", on_open)
        if entries:
            tree.focus(tree.get_children()[0])
            tree.selection_set(tree.get_children()[0])
        self._keyboard_dialog(win, tree)

        btns = ttk.Frame(win, padding=(10, 0, 10, 10))
        btns.pack(fill="x")

        def do_clear():
            if messagebox.askyesno(_("Clear history"), _("Remove all history entries?")):
                self.history.clear()
                tree.delete(*tree.get_children())
                rows.clear()
        ttk.Button(btns, text=_("Clear history"), command=do_clear).pack(side="left")
        ttk.Button(btns, text=_("Close"), command=win.destroy).pack(side="right")

    def show_analytics(self):
        entries = self.history.all()
        if not entries:
            messagebox.showinfo(_("Conversion analytics"), _("No conversions recorded yet."))
            return
        done = [e for e in entries if e.result == "Done"]
        failed = [e for e in entries if e.result == "Failed"]
        total = len(entries)
        total_out = sum(e.size for e in done)
        total_dur = sum(e.duration for e in done)
        by_fmt = Counter(
            (Path(e.out).suffix.lstrip(".").lower() or "?") for e in done if e.out)
        by_enc = Counter((e.encoder or "?") for e in done)

        lines = [
            f"Total conversions : {total}" if total < history.MAX_ENTRIES
            else f"Last {total} conversions (older ones are not kept)",
            f"  Succeeded       : {len(done)}",
            f"  Failed          : {len(failed)}",
            f"  Success rate    : {len(done) / total * 100:.0f}%",
            "",
            f"Output produced   : {fmt_size(total_out)}",
            f"Media processed   : {fmt_duration(total_dur)}",
        ]
        peak = max(by_fmt.values(), default=0)
        if by_fmt:
            lines += ["", "By output format:"]
            for fmt, n in by_fmt.most_common():
                bar = "█" * max(1, round(n / peak * 20)) if peak else ""
                lines.append(f"  {fmt:6} {n:4}  {bar}")
        if by_enc:
            lines += ["", "By encoder / method:"]
            for enc, n in by_enc.most_common():
                lines.append(f"  {enc:16} {n}")
        self._show_text_dialog("Conversion analytics", "\n".join(lines), mono=True)

    _THUMB_W, _THUMB_H = 80, 45     # list-row thumbnail box (16:9)

    def _load_thumbs_async(self, jobs, width, on_ready, height=None):
        """Thumbnails in the background; on_ready(job, png_or_None) on the UI thread."""
        self._in_background(
            jobs, lambda j: thumbnail.extract_thumbnail(j.src, width, height=height), on_ready)

    def _in_background(self, jobs, fn, on_ready):
        """fn(job) on the shared 4-worker pool; on_ready(job, result_or_None) runs on the
        UI thread."""
        futs = {self._thumb_pool.submit(fn, j): j for j in jobs}
        if not futs:
            return

        # Tk calls only from this daemon thread: a pool worker blocked in root.after()
        # after the window closed deadlocked exit, because Python joins pool workers.
        def work():
            for fut in concurrent.futures.as_completed(futs):
                if fut.cancelled():         # the app is closing
                    continue
                try:
                    res = fut.result()
                except Exception:
                    res = None
                self.root.after(0, on_ready, futs[fut], res)
        threading.Thread(target=work, daemon=True).start()

    def _set_length(self, job, seconds):
        """Length probed right after adding (it used to stay blank until converting)."""
        if seconds and not job.duration:
            job.duration = seconds
            self._refresh_row(job)
            self._update_totals()

    def _update_totals(self):
        """Bottom bar: "12 files  •  38.4 GB  •  26:14:05" (lengths as they get probed)."""
        n = len(self.jobs)
        parts = [_("1 file") if n == 1 else _("{n} files").format(n=n),
                 fmt_size(sum(j.file_size for j in self.jobs)),
                 fmt_duration(sum(j.duration for j in self.jobs))] if n else []
        self.count_label.config(text="  •  ".join(p for p in parts if p))

    def _on_thumbs_toggle(self):
        self.settings.set("show_thumbs", bool(self.show_thumbs_var.get()))
        self.settings.save()
        self._apply_thumbs_mode()

    def _apply_thumbs_mode(self):
        """Row heights for the font size (sv_ttk sets them once, for its own size), and
        the thumbnail column when thumbnails are on."""
        style = ttk.Style()
        try:
            line = tkfont.nametofont(style.lookup("Treeview", "font") or "TkDefaultFont",
                                     root=self.root).metrics("linespace")
        except tk.TclError:
            line = 15
        style.configure("Treeview", rowheight=line + 3)
        if not self.show_thumbs_var.get():
            self.tree.configure(style="Treeview", show="headings")
            return
        style.configure("Thumbs.Treeview", rowheight=max(self._THUMB_H + 8, line + 3))

        # Rows never have children: drop the expand-arrow slot, which otherwise pushes
        # the image ~20px right, past the #0 column into the File text.
        def strip(layout):
            return [(n, dict(o, children=strip(o["children"])) if "children" in o else o)
                    for n, o in layout if not n.endswith(".indicator")]
        style.layout("Thumbs.Treeview.Item", strip(style.layout("Treeview.Item")))
        self.tree.configure(style="Thumbs.Treeview", show="tree headings")
        self.tree.column("#0", width=self._THUMB_W + 12, minwidth=self._THUMB_W + 12,
                         stretch=False)
        missing = [j for j in self.jobs if str(id(j)) not in self._row_thumbs]
        self._load_thumbs_async(missing, self._THUMB_W, self._set_row_thumb,
                                height=self._THUMB_H)

    def _set_row_thumb(self, job, png):
        iid = str(id(job))
        if not png or self.job_by_iid.get(iid) is not job or not self.tree.exists(iid):
            return
        try:
            img = tk.PhotoImage(file=str(png))
        except tk.TclError:
            return
        self._row_thumbs[iid] = img
        self.tree.item(iid, image=img)

    def show_gallery(self):
        if not self.jobs:
            messagebox.showinfo(_("Thumbnail gallery"), _("Add some files to the list first."))
            return
        win = tk.Toplevel(self.root)
        win.title(_("Thumbnail gallery"))
        win.geometry(f"{self._px(740)}x{self._px(540)}")
        win._thumb_refs = []
        self._keyboard_dialog(win)

        canvas = tk.Canvas(win, borderwidth=0, highlightthickness=0)
        vsb = ttk.Scrollbar(win, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas, padding=8)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>",
                   lambda e: canvas.configure(scrollregion=canvas.bbox("all")))

        cols = 3
        jobs = list(self.jobs)
        labels = {}
        for i, job in enumerate(jobs):
            cell = ttk.Frame(inner, padding=6)
            cell.grid(row=i // cols, column=i % cols, sticky="n")
            img_lbl = ttk.Label(cell, text="…", width=26, anchor="center")
            img_lbl.pack()
            ttk.Label(cell, text=job.src.name, wraplength=self._px(200), anchor="center",
                      justify="center").pack(pady=(4, 0))
            labels[id(job)] = img_lbl

        def place(job, png):
            lbl = labels.get(id(job))
            if lbl is None or not win.winfo_exists():
                return
            if not png:
                lbl.config(text=_("(no preview)"))
                return
            try:
                img = tk.PhotoImage(file=str(png))
                win._thumb_refs.append(img)
                lbl.config(image=img, text="")
            except Exception:
                lbl.config(text=_("(no preview)"))
        self._load_thumbs_async(jobs, 200, place, height=113)   # 16:9 box: even grid rows

    def _row_values(self, job: Job):
        if job.progress_pct >= 1 or job.status in ("Done", "Running"):
            pct = f"{job.progress_pct:.0f}%"
        else:
            pct = ""
        status_text = stage_text(job.stage) if job.stage else _(job.status)
        if job.status == "Failed" and job.error:
            status_text = _("Failed: {error}").format(error=job.error)
        elif job.status == "Done":
            tail = f" ({job.actually_used})" if job.actually_used and job.actually_used != "remux" else ""
            status_text = _("Done") + tail + size_change(job.file_size, job.out_size)
        elif job.status == "Cancelled":
            status_text = _("Cancelled")
        elif job.status == "Skipped":
            status_text = _("Skipped (output already exists)")
        speed_text = f"{job.speed:.1f}x" if job.speed > 0 and job.status == "Running" else ""
        eta_text = fmt_eta(job.eta_seconds) if job.status == "Running" else ""
        iid = str(id(job))
        return (
            self.tree.set(iid, "num") if self.tree.exists(iid) else "",   # set by _renumber
            _("{name} + {n} more (joined)").format(name=job.src.name, n=len(job.parts) - 1)
            if job.parts else job.src.name,
            str(job.src.parent),
            fmt_size(job.file_size),
            fmt_duration(job.duration),
            status_text,
            pct,
            speed_text,
            eta_text,
        )

    _STATUS_TAGS = {"Done": "done", "Failed": "failed",
                    "Cancelled": "cancelled", "Running": "running"}

    _SORT_KEYS = {
        "file": lambda j: j.src.name.lower(),
        "folder": lambda j: str(j.src.parent).lower(),
        "size": lambda j: j.file_size,
        "duration": lambda j: j.duration,
        "status": lambda j: j.status,
        "progress": lambda j: j.progress_pct,
        "speed": lambda j: j.speed,
        "eta": lambda j: j.eta_seconds,
    }

    def _sort_by(self, key):
        """Header click: sort by that column, again to reverse. The list order is the
        conversion order, also for files not started yet in a running batch."""
        reverse = self._sort == (key, False)
        self.jobs.sort(key=self._SORT_KEYS[key], reverse=reverse)
        self._apply_order((key, reverse))

    def _apply_order(self, sort=None):
        """Show self.jobs' order in the list (numbered) and use it for conversion."""
        for i, job in enumerate(self.jobs):
            self.tree.move(str(id(job)), "", i)
        self._sort = sort                    # None after a manual drag: no arrow
        for k, label in self._headings.items():
            arrow = (" ▼" if sort[1] else " ▲") if sort and sort[0] == k else ""
            self.tree.heading(k, text=_(label) + arrow)
        self._renumber()
        self._save_queue()
        if self.is_running:
            self.queue.reorder(self.jobs)

    def _renumber(self):
        for i, iid in enumerate(self.tree.get_children(), 1):
            self.tree.set(iid, "num", i)

    def _extend_selection(self, step):
        """Shift+Up/Down: grow or shrink the selection from its anchor, the end of the
        selection away from the focused row."""
        rows = self.tree.get_children()
        if not rows:
            return "break"
        cur = self.tree.focus() or (self.tree.selection() or rows)[0]
        idx = rows.index(cur)
        sel = sorted(rows.index(i) for i in self.tree.selection()) or [idx]
        anchor = sel[0] if idx >= sel[-1] else sel[-1] if idx <= sel[0] else idx
        new = max(0, min(len(rows) - 1, idx + step))
        lo, hi = sorted((anchor, new))
        self.tree.selection_set(rows[lo:hi + 1])
        self.tree.focus(rows[new])
        self.tree.see(rows[new])
        return "break"                       # skip ttk's default (single-row) Up/Down

    def _refresh_row(self, job: Job):
        # Called from worker threads on every ffmpeg progress tick. Mark the row
        # dirty and coalesce redraws into one periodic flush so the UI thread
        # isn't flooded (which made window resize janky during conversion).
        iid = str(id(job))
        with self._dirty_lock:
            self._dirty_rows.add(iid)
            if self._flush_scheduled:
                return
            self._flush_scheduled = True
        self.root.after(80, self._flush_rows)

    def _flush_rows(self):
        with self._dirty_lock:
            dirty = self._dirty_rows
            self._dirty_rows = set()
            self._flush_scheduled = False
        for iid in dirty:
            job = self.job_by_iid.get(iid)
            if job is None or not self.tree.exists(iid):
                continue
            tag = self._STATUS_TAGS.get(job.status, "")
            self.tree.item(iid, values=self._row_values(job), tags=(tag,) if tag else ())

    def _set_overall(self, pct):
        self.root.after(0, lambda: self._show_progress(pct))

    def _refresh_button_state(self):
        self._update_totals()
        if self.jobs:
            self._empty.place_forget()
        else:
            self._empty.place(in_=self.tree, relx=0.5, rely=0.5, anchor="center")
        has_jobs = bool(self.jobs)
        self.start_btn.config(state="normal" if has_jobs and not self.is_running else "disabled")
        has_failed = any(j.status == "Failed" for j in self.jobs)
        self.retry_btn.config(state="normal" if has_failed and not self.is_running else "disabled")

    def _on_row_double_click(self, _event):
        sel = self.tree.selection()
        if not sel:
            return
        job = self.job_by_iid.get(sel[0])
        if not job:
            return
        if job.status in FINISHED and job.out_path and job.out_path.exists():
            open_path(job.out_path)
        elif job.status == "Failed" and (job.error_full or job.error):
            self._show_text_dialog(_("Error — {name}").format(name=job.src.name),
                                   job.error_full or job.error)

    def _on_right_click(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.tree.selection():     # keep a multi-selection for its actions
            self.tree.selection_set(row)
        self._post_menu(row, event.x_root, event.y_root)

    def _on_menu_key(self, _event):
        """Shift+F10 / the Menu key: the right-click menu at the focused row."""
        row = self.tree.focus() or next(iter(self.tree.selection()), "")
        if not row:
            return "break"
        if row not in self.tree.selection():
            self.tree.selection_set(row)
        self.tree.see(row)
        x, y, _w, h = self.tree.bbox(row, "file") or (0, 0, 0, 0)
        self._post_menu(row, self.tree.winfo_rootx() + x + self._px(24),
                        self.tree.winfo_rooty() + y + h)
        return "break"

    def _post_menu(self, row, x, y):
        job = self.job_by_iid.get(row)
        log_state = "normal" if (job and job.log_path and job.log_path.exists()) else "disabled"
        try:
            self.ctx_menu.entryconfigure("Open log", state=log_state)
        except tk.TclError:
            pass
        self.ctx_menu.tk_popup(x, y)     # tk_popup, unlike post, takes the keyboard

    def _move_selected(self, step):
        """Alt+Up/Down: move the selected files one place; the list order is the
        conversion order (as with dragging)."""
        sel = set(self.tree.selection())
        if not sel:
            return "break"
        self.jobs = move_picked(self.jobs, lambda j: str(id(j)) in sel, step)
        self._apply_order()
        self.tree.see(self.tree.focus() or next(iter(sel)))
        return "break"

    def _on_tree_press(self, event):
        # Dragging works mid-batch too: files not started yet follow the new order.
        region = self.tree.identify_region(event.x, event.y)
        if region not in ("cell", "tree"):
            self._drag_iid = None
            return
        self._drag_iid = self.tree.identify_row(event.y)
        self._drag_started = False

    def _on_tree_drag(self, event):
        if not self._drag_iid:
            return
        target = self.tree.identify_row(event.y)
        if not target or target == self._drag_iid:
            return
        if not self._drag_started:
            self._drag_started = True
            self.tree.config(cursor="hand2")
        self.tree.move(self._drag_iid, "", self.tree.index(target))

    def _on_tree_release(self, _event):
        if self._drag_started:
            self.tree.config(cursor="")
            self.jobs = [self.job_by_iid[i] for i in self.tree.get_children()
                         if i in self.job_by_iid]
            self._apply_order()
        self._drag_iid = None
        self._drag_started = False

    def open_output_file(self):
        sel = self.tree.selection()
        if not sel:
            return
        job = self.job_by_iid.get(sel[0])
        if job and job.out_path and job.out_path.exists():
            open_path(job.out_path)

    def open_log_file(self):
        sel = self.tree.selection()
        if not sel:
            return
        job = self.job_by_iid.get(sel[0])
        if not job or not job.log_path or not job.log_path.exists():
            messagebox.showinfo(
                _("Open log"),
                _("No log is available for this file yet. A log is written after each "
                  "conversion attempt."),
            )
            return
        open_path(job.log_path)

    def show_in_folder(self):
        sel = self.tree.selection()
        if not sel:
            return
        job = self.job_by_iid.get(sel[0])
        if not job:
            return
        target = job.out_path if (job.out_path and job.out_path.exists()) else job.src
        open_in_explorer(target)

    def preview_selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo(_("Preview"), _("Select a file in the list first."))
            return
        job = self.job_by_iid.get(sel[0])
        if not job:
            return
        win = tk.Toplevel(self.root)
        win.title(_("Preview — {name}").format(name=job.src.name))
        lbl = ttk.Label(win, text=_("Extracting thumbnail…"), padding=20)
        lbl.pack()
        self._keyboard_dialog(win, on_enter=win.destroy)

        def work():
            png = thumbnail.extract_thumbnail(job.src)
            self.root.after(0, lambda: self._show_preview(win, lbl, png))
        threading.Thread(target=work, daemon=True).start()

    def _show_preview(self, win, lbl, png):
        if not win.winfo_exists():
            return
        if not png:
            lbl.config(text=_("No preview available (audio-only or unreadable)."))
            return
        try:
            img = tk.PhotoImage(file=str(png))     # Tk 8.6 reads PNG natively
        except Exception:
            lbl.config(text=_("Could not load preview image."))
            return
        win._thumb_ref = img                       # keep a reference alive
        lbl.config(image=img, text="")

    def inspect_selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo(_("Inspect"), _("Select a file in the list first."))
            return
        job = self.job_by_iid.get(sel[0])
        if not job:
            return
        # In the background: a sleeping network drive takes up to 30 s to answer.
        self.root.config(cursor="watch")

        def show(job, report):
            self.root.config(cursor="")
            self._show_text_dialog(_("Inspect — {name}").format(name=job.src.name),
                                   report or "(could not read the file)", mono=True)
        self._in_background([job], lambda j: self._inspect_report(j.src), show)

    @staticmethod
    def _inspect_report(src) -> str:
        """What ffmpeg says about the file, and what its first bytes look like."""
        from converter import FFMPEG_PATH, CREATE_NO_WINDOW, ts_input_opts
        skip = ts_input_opts(src)           # junk-header .ts: read it the way conversion does
        try:
            proc = subprocess.run(
                [FFMPEG_PATH, "-hide_banner", *skip, "-i", str(src)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=CREATE_NO_WINDOW, timeout=30,
            )
            info = (proc.stderr or proc.stdout or "(no output)").strip()
        except subprocess.TimeoutExpired:   # e.g. a network drive that stopped answering
            info = "ffmpeg gave no answer within 30 seconds."

        magic = ""
        try:
            with open(src, "rb") as fp:
                head = fp.read(16)
            hex_p = " ".join(f"{b:02x}" for b in head)
            ascii_p = "".join(chr(b) if 32 <= b < 127 else "." for b in head)
            magic = f"\n\n--- First 16 bytes ---\nhex:   {hex_p}\nascii: {ascii_p}\n"
            ext = src.suffix.lower()
            if skip:
                magic += (f"MPEG-TS after {skip[1]} bytes of junk header. "
                          "Conversion skips the junk automatically.\n")
            elif head[:1] == b"\x47":
                magic += "MPEG-TS (0x47 sync byte present).\n"
            elif head[4:8] == b"ftyp":
                magic += f"MP4/QuickTime container — wrong {ext} extension?\n"
            elif head[:4] == b"\x1a\x45\xdf\xa3":
                if ext in (".mkv", ".webm"):
                    magic += "Matroska/WebM container.\n"
                else:
                    magic += f"Matroska/WebM — wrong {ext} extension?\n"
            elif head[:3] == b"FLV":
                magic += f"FLV — wrong {ext} extension?\n"
            else:
                magic += "Unknown signature.\n"
        except OSError as e:
            magic = f"\n\n(could not read file head: {e})\n"
        return info + magic

    def _show_text_dialog(self, title, text, mono=False):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry(f"{self._px(760)}x{self._px(460)}")
        frame = ttk.Frame(win, padding=10)
        frame.pack(fill="both", expand=True)
        if mono and not hasattr(self, "_mono_font"):     # Consolas 9 pt, at the text size
            self._mono_font = tkfont.Font(root=self.root, family="Consolas",
                                          size=round(9 * self._text_scale))
            self._base_fonts[self._mono_font.name] = 9
        font = self._mono_font if mono else "TkTextFont"   # tk.Text defaults to Courier
        pal = PALETTE[self._theme]         # tk.Text isn't themed: white in the dark theme
        widget = tk.Text(frame, wrap="word", font=font, borderwidth=0, padx=8, pady=6,
                         background=pal["bg"], foreground=pal["text"])
        widget.insert("1.0", text)
        widget.config(state="disabled")
        sb = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        widget.configure(yscrollcommand=sb.set)
        widget.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        ttk.Button(win, text=_("Close"), command=win.destroy).pack(pady=(0, 10))
        self._keyboard_dialog(win, widget, on_enter=win.destroy)

    def _keyboard_dialog(self, win, first=None, on_enter=None):
        """For the keyboard: focus starts in the dialog, Escape closes it, Enter confirms."""
        win.bind("<Escape>", lambda e: win.destroy())
        if on_enter is not None:
            win.bind("<Return>", lambda e: on_enter())
        win.after_idle(lambda: win.winfo_exists() and (first or win).focus_force())

    def show_whats_new(self, auto=False):
        """Help > What's new. auto=True: only on the first launch of a new version, then
        listing every version since the one this user last saw."""
        last_seen = ""
        if auto:
            last_seen = str(self.settings.get("last_seen_version") or "")
            if last_seen == APP_VERSION:
                return
            self.settings.set("last_seen_version", APP_VERSION)
            self.settings.save()
        # Frozen builds bundle CHANGELOG.md at the bundle root (see TSConverter.spec).
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        try:
            sections = updater.notes_since(last_seen, APP_VERSION,
                                           (base / "CHANGELOG.md").read_text(encoding="utf-8"))
        except OSError:
            sections = []
        sections = sections[:2]         # newest 2: keeps the window on screen after a long gap
        if not sections:
            if not auto:
                messagebox.showinfo(_("What's new"), _("Release notes aren't included in this "
                                    "build.") + "\n\n" + _("See {url}").format(
                                    url="https://github.com/tanumay-deb/TS-MP4-converter/releases"))
            return

        win = tk.Toplevel(self.root)
        win.title(_("What's new"))
        win.transient(self.root)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=(24, 20, 24, 16))
        body.pack(fill="both", expand=True)
        if not hasattr(self, "_heading_font"):      # refs: Tk drops a font nothing refers to
            self._heading_font = self._font(self._body_font(), grow=6, weight="bold")
            self._bold_font = self._font(self._body_font(), weight="bold")
        many = len(sections) > 1
        ttk.Label(body, text=_("What's new") if many
                  else _("What's new in version {version}").format(version=APP_VERSION),
                  font=self._heading_font).pack(anchor="w", pady=(0, 12))
        ok = ttk.Button(body, text=_("Got it"), command=win.destroy,
                        style="Accent.TButton" if _HAS_SVTTK else "TButton")
        ok.pack(side="bottom", anchor="e", pady=(16, 0))
        # The notes scroll when taller than the screen allows: two versions' notes pushed
        # "Got it" off a 1080p screen.
        canvas = tk.Canvas(body, highlightthickness=0, borderwidth=0,
                           background=ttk.Style().lookup("TFrame", "background"))
        notes = ttk.Frame(canvas)
        canvas.create_window(0, 0, window=notes, anchor="nw")
        row = 0
        for version, items in sections:
            if many:
                ttk.Label(notes, text=_("Version {version}").format(version=version),
                          font=self._bold_font).grid(
                    row=row, column=0, columnspan=2, sticky="w", pady=(8 if row else 0, 2))
                row += 1
            for item in items:                          # bullet column = hanging indent
                ttk.Label(notes, text="•").grid(row=row, column=0, sticky="nw", padx=(0, 8),
                                                pady=3)
                ttk.Label(notes, text=item, wraplength=self._px(440), justify="left").grid(
                    row=row, column=1, sticky="w", pady=3)
                row += 1
        notes.update_idletasks()
        w, h = notes.winfo_reqwidth(), notes.winfo_reqheight()
        fit = min(h, win.winfo_screenheight() - 300)    # title bar, heading, button, taskbar
        canvas.config(width=w, height=fit, scrollregion=(0, 0, w, h))
        if fit < h:
            sb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
            canvas.config(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y", padx=(8, 0))
            win.bind("<MouseWheel>",
                     lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        canvas.pack(side="left", fill="both", expand=True)
        win.bind("<Escape>", lambda e: win.destroy())
        win.bind("<Return>", lambda e: win.destroy())
        ok.focus_set()
        win.update_idletasks()                          # centre over the main window
        x = self.root.winfo_rootx() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{x}+{y}")       # may be negative: monitors left of/above the main one

    def send_feedback(self):
        webbrowser.open(feedback.form_url(APP_VERSION))

    def _show_about(self):
        hw = working_hw_encoders()
        hw_text = ", ".join(hw) if hw else _("none detected")
        try:
            logs_path = str(get_logs_dir())
        except Exception:
            logs_path = "(unavailable)"
        msg = (
            f"{APP_NAME}\n" + _("Version {version}").format(version=APP_VERSION) + "\n\n"
            f"Python {sys.version.split()[0]}\n"
            f"Drag-and-drop: {'enabled' if _HAS_DND else 'disabled (pip install tkinterdnd2)'}\n"
            f"Modern theme: {'enabled' if _HAS_SVTTK else 'disabled (pip install sv-ttk)'}\n"
            + _("Hardware encoders: {encoders}").format(encoders=hw_text) + "\n\n"
            f"Config: {Settings.PATH}\n"
            f"Logs:   {logs_path}"
        )
        messagebox.showinfo(_("About"), msg)

    def _queue_path(self) -> Path:
        return get_config_dir() / "queue.json"

    def _save_queue(self):
        pending = [
            {"src": str(j.src), "status": j.status,
             **({"parts": [str(p) for p in j.parts]} if j.parts else {})}
            for j in self.jobs if j.status not in (*FINISHED, "Skipped")
        ]
        path = self._queue_path()
        try:
            if pending:
                storage.write_json(path, {"version": 1, "files": pending})
            elif path.exists():
                path.unlink()
        except OSError:
            pass

    def _clear_queue_file(self):
        try:
            p = self._queue_path()
            if p.exists():
                p.unlink()
        except OSError:
            pass

    def _load_queue_if_exists(self):
        path = self._queue_path()
        if not path.exists():
            return
        try:
            with open(path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except (OSError, json.JSONDecodeError):
            self._clear_queue_file()
            return
        files = [f for f in (data.get("files", []) if isinstance(data, dict) else [])
                 if isinstance(f, dict) and f.get("src")]
        valid = [f["src"] for f in files if not f.get("parts") and os.path.isfile(f["src"])]
        joined = [f["parts"] for f in files if isinstance(f.get("parts"), list)
                  and len(f["parts"]) > 1 and all(os.path.isfile(p) for p in f["parts"])]
        if not valid and not joined:
            self._clear_queue_file()
            return
        n = len(valid) + len(joined)
        if messagebox.askyesno(
            _("Restore previous queue"),
            _("Found {n} file(s) from a previous session that didn't finish.").format(n=n)
            + "\n\n" + _("Restore them to the queue?"),
        ):
            self._add_paths(valid)
            for parts in joined:
                self._add_joined([Path(p) for p in parts])
        else:
            self._clear_queue_file()

    def _on_tray_change(self):
        self.settings.set("minimize_to_tray", bool(self.tray_var.get()))
        self.settings.save()

    def _hide_to_tray(self):
        self._end_brief_notification()        # one tray icon at a time
        if self.tray is None:
            self.tray = tray.Tray(
                APP_NAME,
                on_show=lambda: self.root.after(0, self._show_from_tray),
                on_quit=lambda: self.root.after(0, self._quit_from_tray),
            )
        if not self.tray.start():      # no working tray: hiding would leave no way back
            self.tray = None
            return False
        self._hidden = True
        self.root.withdraw()
        return True

    def _show_from_tray(self):
        self._hidden = False
        self.root.deiconify()
        self.root.lift()
        self._end_brief_notification()
        if self.tray:
            self.tray.stop()       # pystray icons don't reliably re-run; recreate next time
            self.tray = None

    def _quit_from_tray(self):
        self._tray_quit = True
        if self.tray:
            self.tray.stop()
            self.tray = None
        self._hidden = False
        self.root.deiconify()      # so any "conversion running" prompt is visible
        self._on_close()

    def _quit_app(self):
        self._tray_quit = True
        self._on_close()

    def _on_close(self):
        # X button hides to tray when enabled (keeps converting in the background).
        if (not self._tray_quit and self.settings.get("minimize_to_tray")
                and tray.available() and self._hide_to_tray()):
            return
        if self.is_running:
            if not messagebox.askokcancel(_("Quit"),
                                          _("A conversion is running. Cancel and quit?")):
                self._tray_quit = False
                return
            self.queue.cancel()
            self.queue.join(timeout=3)
        if self.tray:
            self.tray.stop()
            self.tray = None
        self._end_brief_notification()
        try:
            # Saved at 100% scaling (and text size, for the columns), like the defaults.
            w, h = (int(v) for v in self.root.geometry().split("+")[0].split("-")[0].split("x"))
            self.settings.set("geometry", f"{round(w / self._dpi)}x{round(h / self._dpi)}")
            self.settings.set("col_widths", {c: round(self.tree.column(c, "width") / self._scale)
                                             for c in self.tree["columns"]})
            self.settings.save()
            self._save_queue()
        except Exception:
            pass
        # Drop queued thumbnails; otherwise Python waits for all of them before exiting.
        self._thumb_pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def run_selftest() -> int:
    """Headless smoke test for CI and the frozen binary.

    Verifies the bundled ffmpeg runs and the junk-header detection works,
    without opening a window. Returns a process exit code.
    """
    import shutil
    import tempfile
    from converter import FFMPEG_PATH, detect_ts_offset, ts_input_opts, CREATE_NO_WINDOW

    def emit(stream, text):
        # In a --windowed PyInstaller build, sys.stdout/stderr are None.
        try:
            if stream is not None:
                stream.write(text)
                stream.flush()
        except Exception:
            pass

    failures = []

    # 1) bundled ffmpeg actually executes
    try:
        proc = subprocess.run(
            [FFMPEG_PATH, "-hide_banner", "-version"],
            capture_output=True, text=True,
            creationflags=CREATE_NO_WINDOW, timeout=30,
        )
        if proc.returncode != 0 or "ffmpeg version" not in (proc.stdout or "").lower():
            failures.append(f"ffmpeg did not report a version (exit {proc.returncode})")
    except (OSError, subprocess.SubprocessError) as e:
        failures.append(f"ffmpeg failed to run: {e}")

    # 2) junk-header detection finds the real stream offset
    d = Path(tempfile.mkdtemp(prefix="tsconv_selftest_"))
    try:
        junk = b"\x89PNG\r\n\x1a\n" + b"\x00" * 62          # 70-byte fake PNG header
        ts = b"".join(bytes([0x47]) + b"\x00" * 187 for _ in range(5))
        fake = d / "selftest.ts"
        fake.write_bytes(junk + ts)
        clean = d / "clean.ts"
        clean.write_bytes(ts)
        off_fake = detect_ts_offset(fake)
        off_clean = detect_ts_offset(clean)
        if off_fake != 70:
            failures.append(f"detect_ts_offset(fake) != 70 (got {off_fake})")
        if off_clean != 0:
            failures.append(f"detect_ts_offset(clean) != 0 (got {off_clean})")
        if ts_input_opts(fake)[:2] != ["-skip_initial_bytes", "70"]:
            failures.append(f"ts_input_opts(fake) wrong: {ts_input_opts(fake)}")
    except Exception as e:  # noqa: BLE001 - selftest must never crash, only report
        failures.append(f"detection check raised: {e}")
    finally:
        shutil.rmtree(d, ignore_errors=True)

    # 3) ffprobe — bundled in release (frozen) builds; optional in dev
    from tsconverter.media.ffmpeg import FFPROBE_PATH
    if FFPROBE_PATH:
        try:
            p = subprocess.run(
                [FFPROBE_PATH, "-hide_banner", "-version"],
                capture_output=True, text=True,
                creationflags=CREATE_NO_WINDOW, timeout=30,
            )
            if p.returncode != 0 or "ffprobe version" not in (p.stdout or "").lower():
                failures.append(f"ffprobe resolved but gave no version (exit {p.returncode})")
        except (OSError, subprocess.SubprocessError) as e:
            failures.append(f"ffprobe failed to run: {e}")
    elif getattr(sys, "frozen", False):
        failures.append("no ffprobe bundled in the frozen build")
    else:
        emit(sys.stdout, "note: no ffprobe resolved; dev uses ffmpeg fallback\n")

    # 4) optional bundled features (tray, process-suspend)
    from tsconverter import tray
    from tsconverter.media import procctl
    emit(sys.stdout, f"tray={tray.available()} suspend={procctl.available()}\n")
    if getattr(sys, "frozen", False):
        if not procctl.available():
            failures.append("psutil not bundled (process suspend unavailable)")
        if not tray.available():
            failures.append("pystray/Pillow not bundled (tray unavailable)")

    if failures:
        emit(sys.stderr, "SELFTEST FAILED:\n  " + "\n  ".join(failures) + "\n")
        return 1
    emit(sys.stdout, f"SELFTEST OK ({APP_NAME} {APP_VERSION})\n")
    return 0


# Named objects shared by the Store and installer versions; a run from source has its own.
_ONE_COPY = "Local\\TSConverter" + ("" if getattr(sys, "frozen", False) else ".dev")


def hand_over(paths) -> None:
    """Leave files ("Open with", "Send to") for the copy that is open: it adds them when
    told to come forward (take_handed_over). One file per start, so starts can't clash."""
    folder = get_config_dir() / "incoming"
    folder.mkdir(exist_ok=True)
    storage.write_json(folder / f"{time.time_ns()}-{os.getpid()}.json",    # sorts by time
                       [os.path.abspath(p) for p in paths])


def take_handed_over() -> list:
    """The files other starts left for this copy, oldest first; each is read once."""
    folder, paths = get_config_dir() / "incoming", []
    for f in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            paths += [p for p in data if isinstance(p, str)] if isinstance(data, list) else []
        except (OSError, ValueError):
            pass
        try:
            f.unlink()
        except OSError:
            pass
    return paths


def first_copy(files=()) -> bool:
    """Windows: claim the single-copy mutex. If another copy holds it, hand it the files
    this start was given, ask it to come to the front and return False. Other systems
    allow several copies."""
    if os.name != "nt":
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW(None, False, _ONE_COPY)        # never closed: held until this copy exits
    if ctypes.get_last_error() != 183:              # ERROR_ALREADY_EXISTS
        return True
    if files:
        hand_over(files)
    ctypes.windll.user32.AllowSetForegroundWindow(-1)   # let the open copy take the focus
    k32.SetEvent(k32.CreateEventW(None, False, False, _ONE_COPY + ".Show"))
    return False


def watch_for_second_copy(app):
    """Bring the window to the front (also out of the tray) when the app is started again,
    and add the files that start was given."""
    if os.name != "nt":
        return
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    event = k32.CreateEventW(None, False, False, _ONE_COPY + ".Show")

    def poll():
        if k32.WaitForSingleObject(event, 0) == 0:   # WAIT_OBJECT_0: another copy was started
            app._show_from_tray()
            app.root.focus_force()
            files = take_handed_over()
            if files:
                app._add_videos(files)
        app.root.after(500, poll)
    poll()


def main():
    args = sys.argv[1:]
    if "--selftest" in args:
        sys.exit(run_selftest())
    # Files from "Open with", "Send to" or dropped on the app's icon.
    files = [a for a in args if not a.startswith("--")]
    if not first_copy(files):
        return                       # the open copy comes to the front and adds them instead
    winui.make_dpi_aware()           # before the first window: sharp text on scaled screens
    if _HAS_DND:
        root = TkinterDnD.Tk()
    else:
        root = tk.Tk()
    app = App(root)
    watch_for_second_copy(app)
    files += take_handed_over()      # left by a start that raced this copy's start
    if files:
        root.after(400, lambda: app._add_videos(files))
    root.mainloop()


if __name__ == "__main__":
    main()