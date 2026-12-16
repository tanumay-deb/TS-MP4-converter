"""TS to MP4 Converter — desktop app."""
from __future__ import annotations

import concurrent.futures
import ctypes
import heapq
import json
import os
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

from tsconverter import feedback, history, storage, tray, updater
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
APP_VERSION = "1.7.9"
SAME_AS_SOURCE = "(same folder as source)"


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
        "conflict": ConflictPolicy.RENAME.value,
        "prefer_hw": True,
        "concurrency": 2,
        "theme": "light",
        "geometry": "880x600",
        "delete_source_after_success": False,
        "delete_source_warned": False,
        "check_updates": True,
        "skip_update_version": "",
        "minimize_to_tray": False,
        "col_widths": {},
        "show_thumbs": False,
        "last_seen_version": "",
        "eta_rates": {},              # mode -> bytes/s of the last batch, for the first ETA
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


def same_audio_tracks(jobs, langs) -> list:
    """The jobs whose audio tracks have these languages, in this order. A track number
    picked from one file's list means the same track only in those: in the others it is
    another language, or missing, which left the video with no sound at all."""
    return [j for j in jobs if [t["lang"] for t in audio_tracks(j.src)] == langs]


SUPPORTED_EXTS = (".ts", ".m2ts", ".mts", ".mkv", ".mp4", ".mov", ".avi",
                  ".flv", ".webm", ".wmv", ".m4v", ".mpg", ".mpeg")


def find_videos(paths) -> list:
    """The supported video files among paths; folders are searched recursively."""
    found = []
    for p in paths:
        if os.path.isdir(p):
            for root, _, files in os.walk(p):
                found += [os.path.join(root, f) for f in files
                          if f.lower().endswith(SUPPORTED_EXTS)]
        elif p.lower().endswith(SUPPORTED_EXTS) and os.path.isfile(p):
            found.append(p)
    return found


class App:
    def __init__(self, root):
        self.root = root
        self.settings = Settings()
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
        self._tray_quit = False
        self._hidden = False
        self._drag_iid: Optional[str] = None
        self._drag_started: bool = False
        # One pool for all thumbnail requests, so bursts of adds can't pile up ffmpeg runs.
        self._thumb_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)

        self._setup_window()
        self._build_ui()
        self._enable_dnd()
        self._refresh_button_state()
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
        # Size only: a saved position on an unplugged monitor opened the window off-screen.
        size = str(self.settings.get("geometry")).split("+")[0].split("-")[0]
        try:
            w, h = (int(v) for v in size.split("x"))
            # Saved while maximized (or on a bigger monitor): restoring that size hid the
            # bottom bar under the taskbar. Maximize instead; Windows fits it to the screen.
            big = w > self.root.winfo_screenwidth() - 160 or h > self.root.winfo_screenheight() - 160
            self.root.geometry(Settings.DEFAULTS["geometry"] if big else size)
            if big:
                self.root.state("zoomed")
        except (ValueError, tk.TclError):   # hand-edited settings.json; X11 has no "zoomed"
            self.root.geometry(Settings.DEFAULTS["geometry"])
        self.root.minsize(720, 460)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        if _HAS_SVTTK:
            try:
                theme = self.settings.get("theme")
                sv_ttk.set_theme("dark" if theme == "dark" else "light")
            except Exception:
                pass

    def _build_ui(self):
        self._build_menu()

        # Toolbar
        toolbar = ttk.Frame(self.root, padding=(10, 8, 10, 4))
        toolbar.pack(fill="x")

        ttk.Button(toolbar, text="Add files", command=self.add_files).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Add folder", command=self.add_folder).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Remove", command=self.remove_selected).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Clear", command=self.clear_files).pack(side="left", padx=2)
        self.retry_btn = ttk.Button(toolbar, text="Retry failed", command=self.retry_failed)
        self.retry_btn.pack(side="left", padx=2)
        ttk.Separator(toolbar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(toolbar, text="Inspect", command=self.inspect_selected).pack(side="left", padx=2)
        ttk.Button(toolbar, text="Show in folder", command=self.show_in_folder).pack(side="left", padx=2)
        self.show_thumbs_var = tk.BooleanVar(value=bool(self.settings.get("show_thumbs")))
        ttk.Checkbutton(
            toolbar, text="Show thumbnails", variable=self.show_thumbs_var,
            command=self._on_thumbs_toggle,
            style="Switch.TCheckbutton" if _HAS_SVTTK else "TCheckbutton",
        ).pack(side="right", padx=2)

        # Options strip
        opts = ttk.Frame(self.root, padding=(10, 4))
        opts.pack(fill="x")

        ttk.Label(opts, text="Mode:").pack(side="left", padx=(0, 4))
        self.mode_var = tk.StringVar(value=MODE_LABELS[Mode(self.settings.get("mode"))])
        mode_combo = ttk.Combobox(
            opts, textvariable=self.mode_var, state="readonly", width=30,
            values=list(MODE_LABELS.values()),
        )
        mode_combo.pack(side="left", padx=2)
        mode_combo.bind("<<ComboboxSelected>>", self._on_mode_change)

        ttk.Separator(opts, orient="vertical").pack(side="left", fill="y", padx=8)

        ttk.Label(opts, text="Format:").pack(side="left", padx=(0, 4))
        cur_fmt = self.settings.get("out_format")
        if cur_fmt not in REGISTRY:
            cur_fmt = "mp4"
        self._fmt_label_to_id = {h.label: fid for fid, h in REGISTRY.items()}
        self.format_var = tk.StringVar(value=REGISTRY[cur_fmt].label)
        fmt_combo = ttk.Combobox(
            opts, textvariable=self.format_var, state="readonly", width=18,
            values=[h.label for h in REGISTRY.values()],
        )
        fmt_combo.pack(side="left", padx=2)
        fmt_combo.bind("<<ComboboxSelected>>", self._on_format_change)

        ttk.Separator(opts, orient="vertical").pack(side="left", fill="y", padx=8)

        ttk.Label(opts, text="Parallel:").pack(side="left", padx=(0, 4))
        self.concurrency_var = tk.StringVar(value=str(self.settings.get("concurrency")))
        conc_combo = ttk.Combobox(
            opts, textvariable=self.concurrency_var, state="readonly", width=4,
            values=["1", "2", "3", "4", "5", "6", "8"],
        )
        conc_combo.pack(side="left", padx=2)
        conc_combo.bind("<<ComboboxSelected>>", self._on_concurrency_change)

        ttk.Separator(opts, orient="vertical").pack(side="left", fill="y", padx=8)

        ttk.Label(opts, text="If exists:").pack(side="left", padx=(0, 4))
        self.conflict_var = tk.StringVar(value=self.settings.get("conflict"))
        for label, val in (("Rename", ConflictPolicy.RENAME.value),
                          ("Overwrite", ConflictPolicy.OVERWRITE.value),
                          ("Skip", ConflictPolicy.SKIP.value)):
            ttk.Radiobutton(
                opts, text=label, value=val, variable=self.conflict_var,
                command=self._on_conflict_change,
            ).pack(side="left", padx=2)

        # Output folder
        out_frame = ttk.Frame(self.root, padding=(10, 4))
        out_frame.pack(fill="x")
        ttk.Label(out_frame, text="Output:").pack(side="left", padx=(0, 6))
        self.output_var = tk.StringVar(value=self.settings.get("output_dir"))
        out_label = ttk.Label(out_frame, textvariable=self.output_var, foreground="#555")
        out_label.pack(side="left", fill="x", expand=True)
        ttk.Button(out_frame, text="Browse", command=self.choose_output).pack(side="right", padx=2)
        ttk.Button(out_frame, text="Same as source", command=self.reset_output).pack(side="right", padx=2)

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
            ("num", "#", 36, 24, False, "e"),
            ("file", "File", 210, 60, True, "w"),
            ("folder", "Folder", 140, 40, True, "w"),
            ("size", "Size", 70, 40, False, "e"),
            ("duration", "Length", 66, 40, False, "e"),
            ("status", "Status", 150, 40, True, "w"),
            ("progress", "Progress", 64, 40, False, "e"),
            ("speed", "Speed", 56, 40, False, "e"),
            ("eta", "ETA", 56, 40, False, "e"),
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
            self.tree.heading(key, text=label,
                              command=(lambda k=key: self._sort_by(k)) if key != "num" else "")
            self.tree.column(key, width=w, minwidth=minw, stretch=stretch, anchor=anchor)
        self.tree.tag_configure("failed", foreground="#b00020")
        self.tree.tag_configure("done", foreground="#0a7d29")
        self.tree.tag_configure("cancelled", foreground="#996600")
        self.tree.tag_configure("running", foreground="#0a4d9e")
        self.tree.bind("<Double-1>", self._on_row_double_click)
        self.tree.bind("<Delete>", lambda e: self.remove_selected())
        self.tree.bind("<Shift-Up>", lambda e: self._extend_selection(-1))
        self.tree.bind("<Shift-Down>", lambda e: self._extend_selection(1))
        self.tree.bind("<Button-3>", self._on_right_click)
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

        # Drop hint overlay
        if _HAS_DND:
            hint = ttk.Label(self.root, text="Tip: drag .ts / .mkv / .mp4 / .mov … video files into the window",
                             foreground="#888", padding=(10, 0))
            hint.pack(fill="x")

        # Bottom: overall progress + start/cancel
        bot = ttk.Frame(self.root, padding=(10, 6, 10, 10))
        bot.pack(fill="x")

        self.overall_progress = ttk.Progressbar(bot, mode="determinate", maximum=100)
        self.overall_progress.pack(fill="x", pady=(0, 6))

        bot_row = ttk.Frame(bot)
        bot_row.pack(fill="x")
        self.status_label = ttk.Label(bot_row, text=self._initial_status_text())
        self.status_label.pack(side="left")
        self.count_label = ttk.Label(bot_row, foreground="#888")      # "12 files"
        self.count_label.pack(side="left", padx=(16, 0))

        self.cancel_btn = ttk.Button(bot_row, text="Cancel", command=self.cancel_all, state="disabled")
        self.cancel_btn.pack(side="right", padx=2)

        self.pause_btn = ttk.Button(bot_row, text="Pause", command=self.toggle_pause, state="disabled")
        self.pause_btn.pack(side="right", padx=2)

        self.start_btn = ttk.Button(bot_row, text="Start", command=self.start, style="Accent.TButton")
        self.start_btn.pack(side="right", padx=2)

        if feedback.FORM_URL:
            self._link_font = tkfont.nametofont("TkDefaultFont").copy()   # ref: Tk drops it on GC
            self._link_font.configure(underline=True)
            link = ttk.Label(bot_row, text="Send feedback", cursor="hand2", font=self._link_font)
            link.pack(side="right", padx=(0, 14))
            link.bind("<Button-1>", lambda e: self.send_feedback())

        # Right-click context menu
        self.ctx_menu = tk.Menu(self.root, tearoff=0)
        self.ctx_menu.add_command(label="Open output", command=self.open_output_file)
        self.ctx_menu.add_command(label="Show in folder", command=self.show_in_folder)
        self.ctx_menu.add_command(label="Open log", command=self.open_log_file)
        self.ctx_menu.add_command(label="Preview", command=self.preview_selected)
        self.ctx_menu.add_command(label="Inspect", command=self.inspect_selected)
        self.ctx_menu.add_command(label="Audio tracks…", command=self.choose_audio_tracks)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="Convert next", command=self.convert_next)
        self.ctx_menu.add_command(label="Remove from list", command=self.remove_selected)

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Add files...", command=self.add_files, accelerator="Ctrl+O")
        file_menu.add_command(label="Clear list", command=self.clear_files)
        file_menu.add_separator()
        file_menu.add_command(label="Conversion history...", command=self.show_history)
        file_menu.add_command(label="Conversion analytics...", command=self.show_analytics)
        file_menu.add_command(label="Thumbnail gallery...", command=self.show_gallery)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self._quit_app)
        menubar.add_cascade(label="File", menu=file_menu)
        self.root.bind_all("<Control-o>", lambda e: self.add_files())

        edit_menu = tk.Menu(menubar, tearoff=0)
        self.hw_var = tk.BooleanVar(value=self.settings.get("prefer_hw"))
        edit_menu.add_checkbutton(
            label="Prefer GPU encoding when available",
            variable=self.hw_var, command=self._on_hw_change,
        )
        self.delete_after_var = tk.BooleanVar(
            value=self.settings.get("delete_source_after_success")
        )
        edit_menu.add_checkbutton(
            label="Delete source file after successful conversion",
            variable=self.delete_after_var, command=self._on_delete_after_change,
        )
        self.tray_var = tk.BooleanVar(value=self.settings.get("minimize_to_tray"))
        edit_menu.add_checkbutton(
            label="Minimize to system tray on close",
            variable=self.tray_var, command=self._on_tray_change,
            state="normal" if tray.available() else "disabled",
        )
        # Not saved: a forgotten "Shut down" must not carry over to the next launch.
        self.when_done_var = tk.StringVar(value="nothing")
        if os.name == "nt":
            done_menu = tk.Menu(edit_menu, tearoff=0)
            for label, val in (("Do nothing", "nothing"), ("Sleep", "sleep"),
                               ("Shut down", "shutdown")):
                done_menu.add_radiobutton(label=label, variable=self.when_done_var, value=val)
            edit_menu.add_cascade(label="When conversions finish", menu=done_menu)
        edit_menu.add_separator()
        saved_theme = self.settings.get("theme")
        if saved_theme not in ("light", "dark"):
            saved_theme = "light"
        self.theme_var = tk.StringVar(value=saved_theme)
        theme_state = "normal" if _HAS_SVTTK else "disabled"
        edit_menu.add_radiobutton(
            label="Light theme", variable=self.theme_var, value="light",
            command=self._on_theme_change, state=theme_state,
        )
        edit_menu.add_radiobutton(
            label="Dark theme", variable=self.theme_var, value="dark",
            command=self._on_theme_change, state=theme_state,
        )
        menubar.add_cascade(label="Settings", menu=edit_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="Check for updates...",
                              command=lambda: self._check_updates_async(manual=True))
        self.check_updates_var = tk.BooleanVar(value=self.settings.get("check_updates"))
        help_menu.add_checkbutton(
            label="Check for updates on startup",
            variable=self.check_updates_var, command=self._on_check_updates_change,
        )
        help_menu.add_separator()
        help_menu.add_command(label="What's new", command=self.show_whats_new)
        if feedback.FORM_URL:
            help_menu.add_command(label="Send feedback...", command=self.send_feedback)
        help_menu.add_command(label="About", command=self._show_about)
        menubar.add_cascade(label="Help", menu=help_menu)

    def _initial_status_text(self):
        hw = working_hw_encoders()
        if hw:
            return f"Ready  •  GPU encoder available: {hw[0]}"
        return "Ready  •  CPU encoding only"

    def _enable_dnd(self):
        if not _HAS_DND:
            return
        self.root.drop_target_register(DND_FILES)
        self.root.dnd_bind("<<Drop>>", self._on_drop)

    def _on_drop(self, event):
        self._add_videos(self.root.tk.splitlist(event.data))

    def add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select video files",
            filetypes=[
                ("Video files", " ".join("*" + e for e in SUPPORTED_EXTS)),
                ("MPEG-TS files", "*.ts *.m2ts *.mts"),
                ("Matroska / WebM", "*.mkv *.webm"),
                ("All files", "*.*"),
            ],
        )
        if paths:
            self._add_paths(list(paths))

    def add_folder(self):
        d = filedialog.askdirectory(title="Select a folder to scan for video files")
        if d:
            self._add_videos([d])

    def _add_videos(self, paths):
        """Queue the supported videos in paths (files and folders)."""
        found = find_videos(paths)
        if found:
            self._add_paths(found)
        else:
            messagebox.showinfo("Add videos", "No supported video files found.\n\n"
                                "Supported: " + " ".join(SUPPORTED_EXTS))

    def _add_paths(self, paths):
        existing = {str(j.src) for j in self.jobs}
        added = 0
        new_jobs = []
        for p in paths:
            p = os.path.abspath(p)
            if p in existing:
                continue
            src = Path(p)
            try:
                size = src.stat().st_size
            except OSError:
                size = 0
            job = Job(src=src, out_dir=Path("."), file_size=size)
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
            self._in_background(new_jobs, lambda j: probe_duration(j.src), self._set_length)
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
                    "Remove from list",
                    f"{busy} of these file(s) {'is' if busy == 1 else 'are'} converting right "
                    f"now. Stop {'it' if busy == 1 else 'them'} and remove from the list?"):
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
        tracks = audio_tracks(jobs[0].src)
        if len(tracks) < 2:
            messagebox.showinfo("Audio tracks", f"{jobs[0].src.name} has "
                                f"{'one audio track' if tracks else 'no audio tracks'}.")
            return
        win = tk.Toplevel(self.root)
        win.title("Audio tracks")
        win.transient(self.root)
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        many = " (applies to the selected files with these same tracks)" if len(jobs) > 1 else ""
        ttk.Label(body, text=f"Keep these audio tracks{many}:").pack(anchor="w", pady=(0, 8))
        current = jobs[0].audio_tracks
        picks = []
        for n, t in enumerate(tracks):
            var = tk.BooleanVar(value=current is None or n in current)
            desc = " · ".join(str(x) for x in (t["lang"] or "unknown language", t["codec"],
                                                f"{t['channels']} ch" if t["channels"] else "",
                                                t["title"]) if x)
            ttk.Checkbutton(body, text=f"Track {n + 1}: {desc}", variable=var).pack(anchor="w")
            picks.append(var)
        ttk.Label(body, text="Audio-only formats (MP3, M4A, WAV, FLAC, Opus) keep only the "
                  "first ticked track.", foreground="#888").pack(anchor="w", pady=(8, 0))

        def ok():
            keep = tuple(n for n, v in enumerate(picks) if v.get())
            if not keep:
                messagebox.showinfo("Audio tracks", "Tick at least one track.", parent=win)
                return
            same = [jobs[0]] + same_audio_tracks(jobs[1:], [t["lang"] for t in tracks])
            for j in same:
                j.audio_tracks = None if len(keep) == len(tracks) else keep
            win.destroy()
            if len(same) < len(jobs):
                messagebox.showinfo("Audio tracks", f"{len(jobs) - len(same)} of the selected "
                                    "files have different audio tracks, so they were left "
                                    "as they were.")
        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(12, 0))
        ttk.Button(btns, text="OK", command=ok,
                   style="Accent.TButton" if _HAS_SVTTK else "TButton").pack(side="right")
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right", padx=6)

    def clear_files(self):
        if self.is_running:
            return
        self.tree.delete(*self.tree.get_children())
        self.jobs.clear()
        self.job_by_iid.clear()
        self._row_thumbs.clear()
        self._refresh_button_state()
        self._clear_queue_file()

    def choose_output(self):
        d = filedialog.askdirectory(title="Select output folder")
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
            if lbl == label:
                self.settings.set("mode", mode.value)
                self.settings.save()
                break

    def _selected_format(self) -> str:
        return self._fmt_label_to_id.get(self.format_var.get(), "mp4")

    def _on_format_change(self, _event=None):
        self.settings.set("out_format", self._selected_format())
        self.settings.save()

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
        theme = self.theme_var.get()
        self.settings.set("theme", theme)
        self.settings.save()
        if _HAS_SVTTK:
            try:
                sv_ttk.set_theme(theme)
            except Exception:
                pass
        self._apply_thumbs_mode()   # ttk style config is per-theme; re-apply row height

    def _on_delete_after_change(self):
        v = self.delete_after_var.get()
        if v and not self.settings.get("delete_source_warned"):
            ok = messagebox.askokcancel(
                "Delete source files?",
                "When this is enabled, the original file is permanently deleted "
                "after each successful conversion. It is NOT sent to the Recycle Bin.\n\n"
                "Make sure your output folder and 'If exists' policy are set correctly "
                "before running. Continue?",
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
            if lbl == label:
                return mode
        return Mode.AUTO

    def _selected_conflict(self) -> ConflictPolicy:
        return ConflictPolicy(self.conflict_var.get())

    def start(self):
        if self.is_running or not self.jobs:
            return

        mode = self._selected_mode()
        conflict = self._selected_conflict()
        out_format = self._selected_format()
        output_val = self.output_var.get()

        def out_dir(j):
            return j.src.parent if output_val == SAME_AS_SOURCE else Path(output_val)

        if REGISTRY[out_format].kind == "video":       # audio outputs are far smaller
            todo = [j for j in self.jobs if j.status != "Done"]
            short = space_shortfall((out_dir(j), j.file_size) for j in todo)
            if short and not messagebox.askyesno("Not enough free space?", "\n".join(
                    f"{d}: about {fmt_size(need)} needed, {fmt_size(free)} free"
                    for d, need, free in short) + "\n\nThe converted files may not fit. "
                    "Start anyway?", icon="warning"):
                return
        for j in self.jobs:
            if j.status in ("Done",):
                continue
            j.mode = mode
            j.conflict = conflict
            j.out_format = out_format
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
            j.actually_used = None
            j.started_at = None
            j.completed_at = None
            self._refresh_row(j)

        self.is_running = True
        self.start_btn.config(state="disabled")
        self.retry_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")
        self.pause_btn.config(state="normal", text="Pause")
        self.status_label.config(text="Converting...")
        self.overall_progress.config(value=0)

        pending = [j for j in self.jobs if j.status != "Done"]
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
            then = {"sleep": "  •  then sleep", "shutdown": "  •  then shut down"}.get(
                self.when_done_var.get(), "")
            self.status_label.config(
                text="Converting..." + (f"  •  about {eta} left" if eta else "") + then)
        self.root.after(1000, self._tick_eta)

    def cancel_all(self):
        if not self.is_running:
            return
        self.queue.cancel()
        self.cancel_btn.config(state="disabled")
        self.pause_btn.config(state="disabled", text="Pause")
        self.status_label.config(text="Cancelling...")

    def toggle_pause(self):
        if not self.is_running:
            return
        if self.queue.toggle_pause():
            self.pause_btn.config(text="Resume")
            self.status_label.config(text="Paused (running jobs suspended; new ones held)")
        else:
            self.pause_btn.config(text="Pause")
            self.status_label.config(text="Converting...")

    def _finish(self, success, failed, cancelled, total):
        self.is_running = False
        self.start_btn.config(state="normal")
        self.cancel_btn.config(state="disabled")
        self.pause_btn.config(state="disabled", text="Pause")
        parts = [f"{success}/{total} done"]
        if failed:
            parts.append(f"{failed} failed")
        if cancelled:
            parts.append(f"{cancelled} cancelled")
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
        if self._hidden and self.tray:
            self.tray.notify(summary, "Conversions finished")
        # Not after Cancel, nor for an empty batch (Start with everything already done).
        if self.when_done_var.get() != "nothing" and total and not cancelled:
            self._when_done_countdown(self.when_done_var.get())

    def _when_done_countdown(self, action, seconds=60):
        """Sleep or shut down after the batch, with a minute to cancel."""
        self.when_done_var.set("nothing")        # once per choice: not again after waking up
        what = "Shutting down" if action == "shutdown" else "Going to sleep"
        win = tk.Toplevel(self.root)             # not transient: shows even if hidden in tray
        win.title("Conversions finished")
        win.attributes("-topmost", True)
        msg = ttk.Label(win, padding=(24, 20, 24, 8))
        msg.pack()
        ttk.Button(win, text="Cancel", command=win.destroy).pack(pady=(0, 16))

        def tick(n):
            if not win.winfo_exists():
                return                           # cancelled
            if n <= 0:
                win.destroy()
                power_action(action)
                return
            msg.config(text=f"All conversions finished. {what} in {n} s…")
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
                    "Check for updates",
                    f"You're on the latest version (v{APP_VERSION}).",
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
            "Update available",
            f"{APP_NAME} {info.tag} is available — you have v{APP_VERSION}.\n\n"
            f"Yes — open the download page\n"
            f"No — remind me later\n"
            f"Cancel — skip this version",
        )
        if choice is True:
            webbrowser.open(info.url)
        elif choice is None:            # Cancel = skip this version
            self.settings.set("skip_update_version", info.version)
            self.settings.save()

    def _offer_self_update(self, info):
        win = tk.Toplevel(self.root)
        win.title("Update available")
        win.geometry("470x230")
        frame = ttk.Frame(win, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame, justify="left",
            text=f"{APP_NAME} {info.tag} is available.\nYou have v{APP_VERSION}.",
        ).pack(anchor="w")
        size_txt = f"  ({fmt_size(info.setup_size)})" if info.setup_size else ""
        status = ttk.Label(frame, foreground="#666",
                           text=f"Installer: {info.setup_name}{size_txt}")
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
                status.config(text="Finish or cancel the running conversions first.")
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
                status.config(text="Download failed. Try the download page instead.")
                set_buttons("normal")
                return
            if info.setup_size and dest.stat().st_size != info.setup_size:
                status.config(text="Downloaded file looks wrong (size mismatch).")
                set_buttons("normal")
                return
            if busy():                      # a batch was started during the download
                return
            status.config(text="Starting installer — the app will close and reopen…")
            self.root.after(400, lambda: self._run_installer_and_quit(dest))

        def do_download():
            if busy():
                return
            set_buttons("disabled")
            bar.pack(fill="x", pady=(10, 0))
            status.config(text="Downloading…")
            dest = Path(tempfile.gettempdir()) / (info.setup_name or "TSConverter-setup.exe")

            def on_progress(read, total):
                self.root.after(0, lambda: bar.config(value=read / total * 100))

            def work():
                ok = updater.download(info.setup_url, str(dest), on_progress=on_progress)
                self.root.after(0, lambda: finish_dl(ok, dest))
            threading.Thread(target=work, daemon=True).start()

        ttk.Button(btns, text="Download & install", command=do_download).pack(side="left")
        ttk.Button(btns, text="Skip this version", command=do_skip).pack(side="right")
        ttk.Button(btns, text="Later", command=win.destroy).pack(side="right", padx=6)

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
        self.history.add(history.HistoryEntry(
            timestamp=time.strftime("%Y-%m-%d %H:%M:%S"),
            src=str(job.src),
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
        win.title("Conversion history")
        win.geometry("900x460")

        frame = ttk.Frame(win, padding=10)
        frame.pack(fill="both", expand=True)

        cols = ("when", "file", "result", "info", "length", "size")
        tree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        for key, label, width, anchor in (
            ("when", "When", 140, "w"),
            ("file", "File", 250, "w"),
            ("result", "Result", 80, "w"),
            ("info", "Encoder", 90, "w"),
            ("length", "Length", 80, "e"),
            ("size", "Output size", 100, "e"),
        ):
            tree.heading(key, text=label)
            tree.column(key, width=width, anchor=anchor)
        tree.tag_configure("Failed", foreground="#b00020")
        tree.tag_configure("Done", foreground="#0a7d29")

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
            ttk.Label(frame, text="No conversions recorded yet.",
                      foreground="#888").place(relx=0.5, rely=0.5, anchor="center")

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
                self._show_text_dialog(f"Error — {Path(entry.src).name}", entry.error)
        tree.bind("<Double-1>", on_open)

        btns = ttk.Frame(win, padding=(10, 0, 10, 10))
        btns.pack(fill="x")

        def do_clear():
            if messagebox.askyesno("Clear history", "Remove all history entries?"):
                self.history.clear()
                tree.delete(*tree.get_children())
                rows.clear()
        ttk.Button(btns, text="Clear history", command=do_clear).pack(side="left")
        ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")

    def show_analytics(self):
        entries = self.history.all()
        if not entries:
            messagebox.showinfo("Conversion analytics", "No conversions recorded yet.")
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
        parts = [f"{n} file{'' if n == 1 else 's'}", fmt_size(sum(j.file_size for j in self.jobs)),
                 fmt_duration(sum(j.duration for j in self.jobs))] if n else []
        self.count_label.config(text="  •  ".join(p for p in parts if p))

    def _on_thumbs_toggle(self):
        self.settings.set("show_thumbs", bool(self.show_thumbs_var.get()))
        self.settings.save()
        self._apply_thumbs_mode()

    def _apply_thumbs_mode(self):
        if not self.show_thumbs_var.get():
            self.tree.configure(style="Treeview", show="headings")
            return
        style = ttk.Style()
        style.configure("Thumbs.Treeview", rowheight=self._THUMB_H + 8)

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
            messagebox.showinfo("Thumbnail gallery", "Add some files to the list first.")
            return
        win = tk.Toplevel(self.root)
        win.title("Thumbnail gallery")
        win.geometry("740x540")
        win._thumb_refs = []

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
            ttk.Label(cell, text=job.src.name, wraplength=200, anchor="center",
                      justify="center").pack(pady=(4, 0))
            labels[id(job)] = img_lbl

        def place(job, png):
            lbl = labels.get(id(job))
            if lbl is None or not win.winfo_exists():
                return
            if not png:
                lbl.config(text="(no preview)")
                return
            try:
                img = tk.PhotoImage(file=str(png))
                win._thumb_refs.append(img)
                lbl.config(image=img, text="")
            except Exception:
                lbl.config(text="(no preview)")
        self._load_thumbs_async(jobs, 200, place, height=113)   # 16:9 box: even grid rows

    def _row_values(self, job: Job):
        if job.progress_pct >= 1 or job.status in ("Done", "Running"):
            pct = f"{job.progress_pct:.0f}%"
        else:
            pct = ""
        status_text = job.stage or job.status
        if job.status == "Failed" and job.error:
            status_text = f"Failed: {job.error}"
        elif job.status == "Done":
            tail = f" ({job.actually_used})" if job.actually_used and job.actually_used != "remux" else ""
            status_text = "Done" + tail
        elif job.status == "Cancelled":
            status_text = "Cancelled"
        elif job.status == "Skipped":
            status_text = "Skipped (output already exists)"
        speed_text = f"{job.speed:.1f}x" if job.speed > 0 and job.status == "Running" else ""
        eta_text = fmt_eta(job.eta_seconds) if job.status == "Running" else ""
        iid = str(id(job))
        return (
            self.tree.set(iid, "num") if self.tree.exists(iid) else "",   # set by _renumber
            job.src.name,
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
            self.tree.heading(k, text=label + arrow)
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
        self.root.after(0, lambda: self.overall_progress.config(value=pct))

    def _refresh_button_state(self):
        self._update_totals()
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
        if job.status == "Done" and job.out_path:
            open_path(job.out_path)
        elif job.status == "Failed" and (job.error_full or job.error):
            self._show_text_dialog(f"Error — {job.src.name}", job.error_full or job.error)

    def _on_right_click(self, event):
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.tree.selection():     # keep a multi-selection for its actions
            self.tree.selection_set(row)
        job = self.job_by_iid.get(row)
        log_state = "normal" if (job and job.log_path and job.log_path.exists()) else "disabled"
        try:
            self.ctx_menu.entryconfigure("Open log", state=log_state)
        except tk.TclError:
            pass
        self.ctx_menu.post(event.x_root, event.y_root)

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
                "Open log",
                "No log is available for this file yet. "
                "A log is written after each conversion attempt.",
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
            messagebox.showinfo("Preview", "Select a file in the list first.")
            return
        job = self.job_by_iid.get(sel[0])
        if not job:
            return
        win = tk.Toplevel(self.root)
        win.title(f"Preview — {job.src.name}")
        lbl = ttk.Label(win, text="Extracting thumbnail…", padding=20)
        lbl.pack()

        def work():
            png = thumbnail.extract_thumbnail(job.src)
            self.root.after(0, lambda: self._show_preview(win, lbl, png))
        threading.Thread(target=work, daemon=True).start()

    def _show_preview(self, win, lbl, png):
        if not win.winfo_exists():
            return
        if not png:
            lbl.config(text="No preview available (audio-only or unreadable).")
            return
        try:
            img = tk.PhotoImage(file=str(png))     # Tk 8.6 reads PNG natively
        except Exception:
            lbl.config(text="Could not load preview image.")
            return
        win._thumb_ref = img                       # keep a reference alive
        lbl.config(image=img, text="")

    def inspect_selected(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("Inspect", "Select a file in the list first.")
            return
        job = self.job_by_iid.get(sel[0])
        if not job:
            return
        from converter import FFMPEG_PATH, CREATE_NO_WINDOW, ts_input_opts
        skip = ts_input_opts(job.src)       # junk-header .ts: read it the way conversion does
        try:
            proc = subprocess.run(
                [FFMPEG_PATH, "-hide_banner", *skip, "-i", str(job.src)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=CREATE_NO_WINDOW, timeout=30,
            )
            info = (proc.stderr or proc.stdout or "(no output)").strip()
        except subprocess.TimeoutExpired:   # e.g. a network drive that stopped answering
            info = "ffmpeg gave no answer within 30 seconds."

        magic = ""
        try:
            with open(job.src, "rb") as fp:
                head = fp.read(16)
            hex_p = " ".join(f"{b:02x}" for b in head)
            ascii_p = "".join(chr(b) if 32 <= b < 127 else "." for b in head)
            magic = f"\n\n--- First 16 bytes ---\nhex:   {hex_p}\nascii: {ascii_p}\n"
            ext = job.src.suffix.lower()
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

        self._show_text_dialog(f"Inspect — {job.src.name}", info + magic, mono=True)

    def _show_text_dialog(self, title, text, mono=False):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("760x460")
        frame = ttk.Frame(win, padding=10)
        frame.pack(fill="both", expand=True)
        font = ("Consolas", 9) if mono else "TkTextFont"   # tk.Text defaults to Courier
        widget = tk.Text(frame, wrap="word", font=font)
        widget.insert("1.0", text)
        widget.config(state="disabled")
        sb = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        widget.configure(yscrollcommand=sb.set)
        widget.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        ttk.Button(win, text="Close", command=win.destroy).pack(pady=(0, 10))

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
                messagebox.showinfo("What's new", "Release notes aren't included in this build.\n\n"
                                    "See https://github.com/tanumay-deb/TS-MP4-converter/releases")
            return

        win = tk.Toplevel(self.root)
        win.title("What's new")
        win.transient(self.root)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=(24, 20, 24, 16))
        body.pack(fill="both", expand=True)
        base_font = tkfont.nametofont("TkDefaultFont").actual()
        self._heading_font = tkfont.Font(family=base_font["family"],     # ref: Tk drops it on GC
                                         size=base_font["size"] + 4, weight="bold")
        self._bold_font = tkfont.Font(family=base_font["family"], size=base_font["size"],
                                      weight="bold")
        many = len(sections) > 1
        ttk.Label(body, text="What's new" if many else f"What's new in version {APP_VERSION}",
                  font=self._heading_font).pack(anchor="w", pady=(0, 12))
        ok = ttk.Button(body, text="Got it", command=win.destroy,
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
                ttk.Label(notes, text=f"Version {version}", font=self._bold_font).grid(
                    row=row, column=0, columnspan=2, sticky="w", pady=(8 if row else 0, 2))
                row += 1
            for item in items:                          # bullet column = hanging indent
                ttk.Label(notes, text="•").grid(row=row, column=0, sticky="nw", padx=(0, 8),
                                                pady=3)
                ttk.Label(notes, text=item, wraplength=440, justify="left").grid(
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
        hw_text = ", ".join(hw) if hw else "none detected"
        try:
            logs_path = str(get_logs_dir())
        except Exception:
            logs_path = "(unavailable)"
        msg = (
            f"{APP_NAME}\nVersion {APP_VERSION}\n\n"
            f"Python {sys.version.split()[0]}\n"
            f"Drag-and-drop: {'enabled' if _HAS_DND else 'disabled (pip install tkinterdnd2)'}\n"
            f"Modern theme: {'enabled' if _HAS_SVTTK else 'disabled (pip install sv-ttk)'}\n"
            f"Hardware encoders: {hw_text}\n\n"
            f"Config: {Settings.PATH}\n"
            f"Logs:   {logs_path}"
        )
        messagebox.showinfo("About", msg)

    def _queue_path(self) -> Path:
        return get_config_dir() / "queue.json"

    def _save_queue(self):
        pending = [
            {"src": str(j.src), "status": j.status}
            for j in self.jobs if j.status not in ("Done", "Skipped")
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
        files = data.get("files", []) if isinstance(data, dict) else []
        valid = [f["src"] for f in files
                 if isinstance(f, dict) and f.get("src") and os.path.isfile(f["src"])]
        if not valid:
            self._clear_queue_file()
            return
        n = len(valid)
        if messagebox.askyesno(
            "Restore previous queue",
            f"Found {n} file(s) from a previous session that didn't finish.\n\n"
            f"Restore them to the queue?",
        ):
            self._add_paths(valid)
        else:
            self._clear_queue_file()

    def _on_tray_change(self):
        self.settings.set("minimize_to_tray", bool(self.tray_var.get()))
        self.settings.save()

    def _hide_to_tray(self):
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
            if not messagebox.askokcancel("Quit",
                                          "A conversion is running. Cancel and quit?"):
                self._tray_quit = False
                return
            self.queue.cancel()
            self.queue.join(timeout=3)
        if self.tray:
            self.tray.stop()
            self.tray = None
        try:
            self.settings.set("geometry", self.root.geometry().split("+")[0].split("-")[0])
            self.settings.set("col_widths", {c: self.tree.column(c, "width")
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


def first_copy() -> bool:
    """Windows: claim the single-copy mutex. If another copy holds it, ask that copy to come
    to the front and return False. Other systems allow several copies."""
    if os.name != "nt":
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW(None, False, _ONE_COPY)        # never closed: held until this copy exits
    if ctypes.get_last_error() != 183:              # ERROR_ALREADY_EXISTS
        return True
    ctypes.windll.user32.AllowSetForegroundWindow(-1)   # let the open copy take the focus
    k32.SetEvent(k32.CreateEventW(None, False, False, _ONE_COPY + ".Show"))
    return False


def watch_for_second_copy(app):
    """Bring the window to the front (also out of the tray) when the app is started again."""
    if os.name != "nt":
        return
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    event = k32.CreateEventW(None, False, False, _ONE_COPY + ".Show")

    def poll():
        if k32.WaitForSingleObject(event, 0) == 0:   # WAIT_OBJECT_0: another copy was started
            app._show_from_tray()
            app.root.focus_force()
        app.root.after(500, poll)
    poll()


def main():
    if "--selftest" in sys.argv[1:]:
        sys.exit(run_selftest())
    if not first_copy():
        return                       # the open copy comes to the front instead
    if _HAS_DND:
        root = TkinterDnD.Tk()
    else:
        root = tk.Tk()
    watch_for_second_copy(App(root))
    root.mainloop()


if __name__ == "__main__":
    main()