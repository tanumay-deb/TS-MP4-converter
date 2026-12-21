"""TS → MP4 conversion engine. No UI dependencies."""
from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from collections import deque
from pathlib import Path
from typing import Callable, Optional

# Binary resolution and probing live in the tsconverter package. The ffmpeg
# paths and models are re-exported here so `from converter import ...` keeps working.
from tsconverter.media.ffmpeg import (  # noqa: F401  (re-exported)
    CREATE_NO_WINDOW,
    FFMPEG_PATH,
    FFPROBE_PATH,
)
from tsconverter.media import procctl
from tsconverter.media.handlers import VideoOptions, get_handler
from tsconverter.media.hwaccel import CPU_ENCODERS
from tsconverter.media.probe import audio_tracks as source_audio_tracks
from tsconverter.media.probe import detect_ts_offset, probe as probe_media
from tsconverter.models import (  # noqa: F401  (re-exported for compatibility)
    CancelledError,
    ConflictPolicy,
    ConversionError,
    ConversionRequest,
    ConversionResult,
    Job,
    JobStatus,
    MODE_LABELS,
    Mode,
    ProgressEvent,
)

# ffmpeg 8 nests them: "[aost#0:0/libopus @ 0x..] [enc:libopus @ 0x..] Could not ..."
_CTX_PREFIX_RE = re.compile(r"^(?:\[[^\]]+@\s*[0-9a-fx]+\]\s*)+", re.IGNORECASE)
_SAFE_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def get_logs_dir() -> Path:
    """Resolve the ./logs/ folder next to the app.

    For a PyInstaller --onefile build, that's next to the .exe.
    For source runs, it's next to converter.py. Falls back to a temp dir
    if the app folder is read-only.
    """
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent
    candidate = base / "logs"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        # Confirm we can actually write here (read-only install location?)
        probe = candidate / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return candidate
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "TSConverter_logs"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def write_log(log_lines, src_stem: str) -> Optional[Path]:
    """Flush log lines to ./logs/<stem>_<timestamp>.log. Returns the path or None."""
    if not log_lines:
        return None
    try:
        logs_dir = get_logs_dir()
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        safe_stem = _SAFE_NAME_RE.sub("_", src_stem)[:80] or "job"
        log_path = logs_dir / f"{safe_stem}_{timestamp}.log"
        # If two jobs of the same file land in the same second, disambiguate.
        n = 1
        while log_path.exists():
            log_path = logs_dir / f"{safe_stem}_{timestamp}_{n}.log"
            n += 1
        with open(log_path, "w", encoding="utf-8") as fp:
            fp.write("\n".join(log_lines))
            fp.write("\n")
        return log_path
    except OSError:
        return None


def verify_output(out_path: Path, expected_duration: float,
                  expect_video: bool = True) -> tuple[bool, str]:
    """Quick post-conversion probe. Sub-second on most files.

    Checks: file exists with non-trivial size, container is parseable, the
    expected stream kind is present, duration within 2% (or 2s) of expected.
    `expect_video=False` is used by audio-only targets (M2).
    """
    if not out_path.exists():
        return False, "Output file does not exist"
    try:
        size = out_path.stat().st_size
    except OSError as e:
        return False, f"Could not stat output ({e})"
    if size < 4096:
        return False, f"Output is suspiciously small ({size} bytes)"

    info = probe_media(out_path)
    if not info.ok:
        return False, "Output is not a readable media file (no streams found)"
    if expect_video and not info.has_video:
        return False, "No video stream in output"
    if not expect_video and not info.has_audio:
        return False, "No audio stream in output"

    mb = size / 1024 / 1024
    actual = info.duration
    if actual and expected_duration > 0:
        diff = abs(actual - expected_duration)
        tolerance = max(2.0, expected_duration * 0.02)
        if diff > tolerance:
            return False, (
                f"Duration mismatch: expected {expected_duration:.1f}s, "
                f"got {actual:.1f}s"
            )
    if actual:
        return True, f"OK ({actual:.1f}s, {mb:.1f} MB)"
    return True, f"OK ({mb:.1f} MB; duration not detected)"


def extract_error(stderr: str) -> str:
    if not stderr:
        return ""
    lines = [_CTX_PREFIX_RE.sub("", ln).strip() for ln in stderr.splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines:
        return ""
    keywords = ("could not", "invalid", "error", "no such", "permission",
                "unable", "failed", "unsupported", "malformed", "denied")
    for ln in reversed(lines):
        low = ln.lower()
        if any(k in low for k in keywords) and not low.startswith(_GENERIC_ERRORS):
            return ln
    return lines[-1]


# ffmpeg 7 ends every failure with these wrap-up lines; the cause comes before them
# (shown alone, they told users only "Terminating thread with return code -22").
_GENERIC_ERRORS = ("conversion failed", "terminating thread", "task finished with error",
                   "error sending frames", "error while opening encoder",
                   "error opening output file", "error while filtering",
                   "could not open encoder before eof", "nothing was written")


def ts_input_opts(src: Path) -> list[str]:
    """ffmpeg input options to handle a junk-prefixed .ts file.

    Returns the options needed to skip the junk header and force the mpegts
    demuxer, or an empty list for clean files (and non-.ts inputs, which are
    left to ffmpeg's normal format detection).
    """
    if src.suffix.lower() != ".ts":
        return []
    offset = detect_ts_offset(src)
    if offset > 0:
        return ["-skip_initial_bytes", str(offset), "-f", "mpegts"]
    return []


def probe_duration(src: Path) -> Optional[float]:
    skip = detect_ts_offset(src) if src.suffix.lower() == ".ts" else 0
    info = probe_media(src, skip_bytes=skip)
    return info.duration or None


_claimed: set = set()            # output paths reserved by conversions still running
_claim_lock = threading.Lock()


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))    # Windows paths ignore case


def resolve_output_path(src: Path, out_dir: Path, policy: ConflictPolicy,
                        ext: str = ".mp4", queued=frozenset()) -> Optional[Path]:
    """Pick and reserve the output path; free it with release_output_path().

    Parallel jobs check before either writes, so two sources with the same name
    (clip.ts in two folders, or clip.ts + clip.mkv) both got clip.mp4. A path that
    another running job reserved, or the source itself, is taken under every policy.
    """
    candidate = out_dir / (src.stem + ext)
    # clip.mkv + clip.mp4 dropped together: Overwrite must not replace clip.mp4 before its turn.
    overwrite = (policy == ConflictPolicy.OVERWRITE
                 and _key(candidate) not in {_key(p) for p in queued})
    with _claim_lock:
        if _key(candidate) not in _claimed and _key(candidate) != _key(src):
            if not candidate.exists() or overwrite:
                _claimed.add(_key(candidate))
                return candidate
            if policy == ConflictPolicy.SKIP:
                return None
        n = 1
        while True:
            c = out_dir / f"{src.stem} ({n}){ext}"
            if _key(c) not in _claimed and not c.exists():
                _claimed.add(_key(c))
                return c
            n += 1


def release_output_path(path: Optional[Path]) -> None:
    if path is not None:
        with _claim_lock:
            _claimed.discard(_key(path))


class _OutputExists(Exception):
    """Skip policy, and the output file already exists."""


def _pick_audio(args: list, tracks) -> list:
    """Swap the handler's audio map for the tracks picked in "Audio tracks…": all of them
    for "0:a?" (video), the first for "0:a:0?" (audio-only formats hold just one)."""
    if tracks is None:
        return args
    for i, a in enumerate(args):
        if a in ("0:a?", "0:a:0?") and i and args[i - 1] == "-map":
            keep = tracks if a == "0:a?" else tracks[:1]
            return args[:i - 1] + [x for t in keep for x in ("-map", f"0:a:{t}?")] + args[i + 1:]
    return args


class _DiskFull(ConversionError):
    """ffmpeg ran out of disk space. Never retried: a re-encode that happens to fit
    silently swapped a lossless copy for a smaller, worse file (even over an old one)."""


def _discard(path: Optional[Path]) -> None:
    try:
        if path is not None:
            path.unlink(missing_ok=True)
    except OSError:
        pass


# A failed re-encode on these isn't retried: they already are the CPU fallback.
CPU_VIDEO_ENCODERS = {*CPU_ENCODERS.values(), "libvpx-vp9"}


class _Ctx:
    """Engine-internal mutable state for one conversion.

    Replaces the old practice of mutating the UI's Job directly. It never leaves
    the engine: progress is surfaced via ProgressEvent and the final state via
    ConversionResult.
    """
    def __init__(self, req: ConversionRequest):
        self.src = req.src
        self.out_dir = req.out_dir
        self.mode = req.mode
        self.conflict = req.conflict
        self.out_format = req.out_format
        self.audio_tracks = req.audio_tracks
        self.video_codec = req.video_codec
        self.quality = req.quality
        self.max_height = req.max_height
        self.parts = tuple(req.parts)
        self.duration = req.duration
        self.out_path: Optional[Path] = None
        self.stage = ""
        self.seconds_done = 0.0
        self.speed = 0.0
        self.progress_pct = 0.0
        self.eta_seconds = 0.0
        self.actually_used: Optional[str] = None
        self.log_lines: list = []
        self.pause_event = None      # threading.Event; set => suspend running ffmpeg
        self.cleanup: list = []      # temporary files to delete afterwards


class Converter:
    def __init__(self, prefer_hw: bool = True):
        self.prefer_hw = prefer_hw

    @staticmethod
    def end_batch(out_paths) -> None:
        """Free the outputs a batch made. Until then a later job with the same name gets
        "name (1)", even with Overwrite, instead of replacing a file this batch made."""
        for p in out_paths:
            release_output_path(p)

    @staticmethod
    def _emitter(ctx: "_Ctx", on_progress):
        """Return a no-arg callable that snapshots ctx into a ProgressEvent."""
        def emit():
            if on_progress is not None:
                on_progress(ProgressEvent(
                    stage=ctx.stage, seconds_done=ctx.seconds_done,
                    speed=ctx.speed, progress_pct=ctx.progress_pct,
                    eta_seconds=ctx.eta_seconds, duration=ctx.duration,
                ))
        return emit

    def convert(
        self,
        request: ConversionRequest,
        on_progress: Optional[Callable[[ProgressEvent], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
    ) -> ConversionResult:
        """Run one conversion. Returns a ConversionResult; never mutates a Job.

        If `pause_event` is provided, a running ffmpeg is suspended while it is
        set (best-effort, via psutil) and the stall timer is paused too.
        """
        if cancel_event is None:
            cancel_event = threading.Event()
        ctx = _Ctx(request)
        ctx.pause_event = pause_event
        emit = self._emitter(ctx, on_progress)
        started_at = time.time()
        ctx.log_lines = [
            f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===",
            f"Source:   {ctx.src}" + (f" + {len(ctx.parts) - 1} more parts, joined"
                                       if ctx.parts else ""),
            f"Mode:     {ctx.mode.value}",
            f"Conflict: {ctx.conflict.value}",
        ]
        status = JobStatus.DONE
        error_short = error_full = verify_message = None
        verify_ok = True
        keep_part = False       # the .part file is kept only when the message points to it
        disk_full = False
        final_path = None

        try:
            if cancel_event.is_set():
                raise CancelledError()

            if not ctx.duration:
                ctx.stage = "Probing"
                emit()
                d = sum(probe_duration(p) or 0 for p in ctx.parts or (ctx.src,))
                if d:
                    ctx.duration = d
            ctx.log_lines.append(f"Duration: {ctx.duration:.1f}s")

            handler = get_handler(ctx.out_format)
            ctx.log_lines.append(f"Format:   {handler.id} ({handler.kind})")
            if handler.expects_video() and (ctx.max_height or ctx.quality.startswith("size:")):
                # Resizing and fitting a size need a re-encode; a copy would ignore them.
                ctx.mode = Mode.REENCODE
            if handler.expects_video() and ctx.mode != Mode.REMUX:
                ctx.log_lines.append(f"Re-encode as: {ctx.video_codec}, quality {ctx.quality}"
                                     + (f", max {ctx.max_height}p" if ctx.max_height else ""))

            ctx.out_dir.mkdir(parents=True, exist_ok=True)
            # A joined file is "<first part> (joined)": converting that part alone, now or
            # later, must not take or replace its name.
            name = ctx.src.with_name(f"{ctx.src.stem} (joined){ctx.src.suffix}") if ctx.parts \
                else ctx.src
            final_path = resolve_output_path(name, ctx.out_dir, ctx.conflict, handler.ext,
                                             request.queued_sources)
            if final_path is None:
                raise _OutputExists()
            ctx.log_lines.append(f"Output:   {final_path}")
            # ffmpeg writes a .part file that replaces final_path only once verified,
            # so a failed or cancelled run never destroys an existing file (Overwrite).
            # Tagged with final_path: a plain "clip.part.mp4" could be the output of
            # "clip.part.ts", or a file of the user's, and ffmpeg -y would replace it.
            tag = f"{zlib.crc32(_key(final_path).encode('utf-8')):08x}"
            ctx.out_path = final_path.with_name(f"{final_path.stem}.{tag}.part{final_path.suffix}")

            if cancel_event.is_set():
                raise CancelledError()

            if ctx.mode == Mode.REMUX:
                # Copy-only requested; fall back to encode when copy can't work.
                if handler.can_remux:
                    self._remux(ctx, emit, cancel_event, handler)
                else:
                    self._reencode(ctx, emit, cancel_event, handler)
            elif ctx.mode == Mode.REENCODE or not handler.can_remux:
                self._reencode(ctx, emit, cancel_event, handler)
            else:
                try:
                    self._remux(ctx, emit, cancel_event, handler)
                except ConversionError as e:
                    if cancel_event.is_set():
                        raise CancelledError()
                    if isinstance(e, _DiskFull):
                        raise
                    _discard(ctx.out_path)
                    ctx.stage = "Re-encoding (remux failed, retrying)"
                    ctx.log_lines.append(f"Remux failed: {e.short} — retrying with re-encode")
                    emit()
                    try:
                        self._reencode(ctx, emit, cancel_event, handler)
                    except ConversionError as e2:
                        raise ConversionError(
                            e2.short,
                            f"Remux failed: {e.full}\n\nRe-encode failed: {e2.full}",
                        )

            if cancel_event.is_set():
                raise CancelledError()
            # Output verification (quick probe — sub-second on most files)
            ctx.stage = "Verifying output"
            emit()
            ok, msg = verify_output(ctx.out_path, ctx.duration,
                                    expect_video=handler.expects_video())
            verify_message = msg
            ctx.log_lines.append(f"Verify:   {msg}")
            if not ok:
                verify_ok = False
                keep_part = True
                raise ConversionError(
                    f"Verify failed: {msg}",
                    f"Output file failed post-conversion verification.\n{msg}\n\n"
                    f"The output file was kept at:\n{ctx.out_path}",
                )
            try:
                os.replace(ctx.out_path, final_path)
            except OSError as e:     # e.g. the old file is open in a player
                keep_part = True
                raise ConversionError(f"Could not save {final_path.name}: {e}",
                                      f"The converted file was kept at:\n{ctx.out_path}\n\n{e}")
            ctx.out_path = final_path
        except _OutputExists:
            status = JobStatus.SKIPPED
            ctx.log_lines.append("SKIPPED: output already exists")
        except CancelledError:
            status = JobStatus.CANCELLED
            ctx.log_lines.append("CANCELLED")
        except ConversionError as e:
            status = JobStatus.FAILED
            error_short, error_full = e.short, e.full
            disk_full = isinstance(e, _DiskFull)
            if verify_ok:
                ctx.log_lines.append(f"FAILED: {e.short}")
        except Exception as e:  # noqa: BLE001 - report unexpected errors as a result
            status = JobStatus.FAILED
            error_short = error_full = f"{type(e).__name__}: {e}"
            ctx.log_lines.append(f"FAILED: {error_short}")
        if status == JobStatus.FAILED and not keep_part:
            _discard(ctx.out_path)      # a partial file is useless; on a full disk it kept it full

        if status != JobStatus.DONE:     # a made output stays reserved until end_batch()
            release_output_path(final_path)
        completed_at = time.time()
        if status == JobStatus.DONE:
            ctx.log_lines.append(f"Done in {completed_at - started_at:.1f}s")
        for tmp in ctx.cleanup:
            _discard(tmp)
        log_path = write_log(ctx.log_lines, ctx.src.stem)

        return ConversionResult(
            status=status,
            out_path=ctx.out_path,
            duration=ctx.duration,
            used_encoder=ctx.actually_used,
            verify_message=verify_message,
            error=error_short,
            error_full=error_full,
            disk_full=disk_full,
            log_lines=ctx.log_lines,
            log_path=log_path,
            started_at=started_at,
            completed_at=completed_at,
        )

    def _input_cmd(self, ctx):
        """Common input side: error-tolerant flags, junk-header skip, -i src (or every
        joined part, see _join_input)."""
        in_opts = [] if ctx.parts else ts_input_opts(ctx.src)
        if in_opts:
            ctx.log_lines.append(
                f"Junk header detected — skipping {in_opts[1]} bytes, forcing mpegts demuxer"
            )
        return [
            FFMPEG_PATH, "-y",
            "-err_detect", "ignore_err",
            "-fflags", "+genpts+igndts+discardcorrupt",
            "-analyzeduration", "100M",
            "-probesize", "100M",
            *(self._join_input(ctx) if ctx.parts else [*in_opts, "-i", str(ctx.src)]),
        ]

    @staticmethod
    def _join_input(ctx) -> list:
        """Input args reading the parts one after another. MPEG-TS parts are joined byte
        for byte (the concat protocol), as recorders split one stream into them, each
        without its junk header (the subfile protocol); other containers go through the
        concat demuxer, which needs the same codecs in each."""
        if all(p.suffix.lower() in (".ts", ".m2ts", ".mts") for p in ctx.parts):
            skips = [detect_ts_offset(p) if p.suffix.lower() == ".ts" else 0 for p in ctx.parts]
            urls = [f"subfile,,start,{n},end,0,,:{p}" if n else str(p)
                    for p, n in zip(ctx.parts, skips)]
            return [*(["-f", "mpegts"] if any(skips) else []), "-i", "concat:" + "|".join(urls)]
        lines = "".join("file '{}'\n".format(str(p).replace("'", "'\\''")) for p in ctx.parts)
        listing = Path(tempfile.gettempdir()) / f"tsconverter-join-{os.getpid()}-{id(ctx)}.txt"
        listing.write_text(lines, encoding="utf-8")
        ctx.cleanup.append(listing)
        return ["-f", "concat", "-safe", "0", "-i", str(listing)]

    @staticmethod
    def _output_tail(out_path):
        return ["-progress", "pipe:1", "-nostats", "-loglevel", "error", str(out_path)]

    def _remux(self, ctx, on_update, cancel_event, handler):
        cmd = (self._input_cmd(ctx)
               + _pick_audio(handler.remux_out_args(ctx.src, aac_only=ctx.mode != Mode.REMUX),
                             ctx.audio_tracks)
               + self._output_tail(ctx.out_path))
        self._run(cmd, ctx, on_update, cancel_event, stage="Remuxing")
        ctx.actually_used = "remux"

    def _reencode(self, ctx, on_update, cancel_event, handler, prefer_hw=None):
        tracks = len(ctx.audio_tracks or ())
        if not tracks and ctx.quality.startswith("size:"):   # none picked: every one is kept
            tracks = len(source_audio_tracks(ctx.src))
        video = VideoOptions(codec=ctx.video_codec, quality=ctx.quality,
                             max_height=ctx.max_height, duration=ctx.duration,
                             audio_tracks=tracks or 1)
        out_args, used = handler.reencode_out_args(
            self.prefer_hw if prefer_hw is None else prefer_hw, video)
        cmd = (self._input_cmd(ctx) + _pick_audio(out_args, ctx.audio_tracks)
               + self._output_tail(ctx.out_path))
        is_hw = handler.kind == "video" and used not in CPU_VIDEO_ENCODERS
        if handler.kind == "video":
            stage = f"Re-encoding ({'GPU: ' + used if is_hw else 'CPU'})"
        else:
            stage = f"Encoding audio ({used})"
        try:
            self._run(cmd, ctx, on_update, cancel_event, stage=stage)
        except ConversionError as e:
            if not is_hw or isinstance(e, _DiskFull):
                raise
            # The 1-frame startup test can't catch everything (e.g. NVENC's limit on
            # parallel sessions), so retry once on the CPU.
            ctx.log_lines.append(f"GPU encoder {used} failed ({e.short}); retrying on CPU")
            self._reencode(ctx, on_update, cancel_event, handler, prefer_hw=False)
            return
        ctx.actually_used = used

    def _run(self, cmd, ctx, on_update, cancel_event: threading.Event,
             stage: str, stall_timeout: float = 45.0):
        ctx.stage = stage
        ctx.seconds_done = 0.0
        ctx.speed = 0.0
        on_update()

        ctx.log_lines.append(f"--- {stage} ---")
        ctx.log_lines.append("Command: " + " ".join(
            f'"{c}"' if " " in str(c) else str(c) for c in cmd
        ))

        # ffmpeg prints paths as UTF-8; the Windows default (cp1252) choked on names like "●".
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
        )

        stop_watcher = threading.Event()
        stalled_event = threading.Event()
        line_q: queue.Queue = queue.Queue()
        # Only the end: a damaged recording prints a line per broken frame (100,000s in
        # hours of bad reception), kept in memory, the log and the error window.
        stderr_buf: deque = deque(maxlen=2000)
        stderr_count = [0]
        last_line_at = [time.time()]      # when ffmpeg last printed a progress line

        def kill_proc():
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass

        def watchdog():
            """Kill ffmpeg on cancel/stall; suspend it while paused."""
            last_seconds = 0.0
            last_progress_at = time.time()
            suspended = False
            pause_event = ctx.pause_event
            while not stop_watcher.is_set():
                if cancel_event.is_set():
                    if suspended:
                        procctl.resume(proc)     # resume so the kill lands cleanly
                    kill_proc()
                    return
                paused = pause_event is not None and pause_event.is_set()
                if paused and not suspended:
                    suspended = procctl.suspend(proc)
                elif not paused and suspended:
                    procctl.resume(proc)
                    suspended = False
                if paused:
                    last_progress_at = now = time.time()   # don't count stall time while paused
                else:
                    current = ctx.seconds_done
                    now = time.time()
                    # ffmpeg reports every 0.5s; quiet = it stopped. At the end that means it
                    # is writing the file out: +faststart rewrites all of it, minutes for 3 GB
                    # on a busy disk (was killed as "Stalled at 99%").
                    quiet = now - last_line_at[0] >= stall_timeout / 4
                    if current > last_seconds + 0.05:
                        last_seconds = current
                        last_progress_at = now
                    elif current > 0 and (now - last_progress_at) > stall_timeout and not quiet:
                        stalled_event.set()          # still reporting, not moving: stuck
                        kill_proc()
                        return
                    if quiet and ctx.progress_pct >= 95 and ctx.stage != "Finishing…":
                        ctx.stage = "Finishing…"     # not stuck at 100%: writing the file
                        on_update()
                if stop_watcher.wait(0.2):
                    if suspended:
                        procctl.resume(proc)
                    return

        def stdout_reader():
            try:
                for line in proc.stdout:
                    last_line_at[0] = time.time()
                    line_q.put(line)
            except Exception:
                pass
            line_q.put(None)  # EOF sentinel

        def stderr_reader():
            try:
                for line in proc.stderr:
                    stderr_buf.append(line)
                    stderr_count[0] += 1
            except Exception:
                pass

        watcher_t = threading.Thread(target=watchdog, daemon=True)
        out_t = threading.Thread(target=stdout_reader, daemon=True)
        err_t = threading.Thread(target=stderr_reader, daemon=True)
        watcher_t.start()
        out_t.start()
        err_t.start()

        try:
            while True:
                if cancel_event.is_set() or stalled_event.is_set():
                    break
                try:
                    line = line_q.get(timeout=0.3)
                except queue.Empty:
                    continue
                if line is None:  # EOF
                    break
                line = line.strip()
                if not line:
                    continue
                if line.startswith("out_time_ms="):
                    try:
                        micros = int(line.split("=", 1)[1])
                        ctx.seconds_done = max(0.0, micros / 1_000_000.0)
                        if ctx.duration > 0:
                            ctx.progress_pct = min(100.0, ctx.seconds_done / ctx.duration * 100)
                            if ctx.speed > 0:
                                remaining = max(0.0, ctx.duration - ctx.seconds_done)
                                ctx.eta_seconds = remaining / ctx.speed
                        on_update()
                    except ValueError:
                        pass
                elif line.startswith("speed="):
                    val = line.split("=", 1)[1].strip().rstrip("x")
                    try:
                        ctx.speed = float(val)
                    except ValueError:
                        pass
                elif line == "progress=end":
                    break
        finally:
            stop_watcher.set()
            if cancel_event.is_set() or stalled_event.is_set():
                kill_proc()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                kill_proc()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            # Let reader threads drain so pipes close cleanly
            out_t.join(timeout=1)
            err_t.join(timeout=1)

        ctx.log_lines.append(f"Exit code: {proc.returncode}")
        err_lines = list(stderr_buf)      # a copy: a reader still running can't change it
        dropped = stderr_count[0] - len(err_lines)
        if err_lines:
            ctx.log_lines.append("--- ffmpeg stderr ---")
            if dropped > 0:
                ctx.log_lines.append(f"({dropped} earlier lines left out)")
            for raw in err_lines:
                stripped = raw.rstrip()
                if stripped:
                    ctx.log_lines.append(stripped)

        if cancel_event.is_set():
            raise CancelledError()
        if stalled_event.is_set():
            raise ConversionError(
                f"Stalled at {ctx.progress_pct:.0f}% (no progress for {int(stall_timeout)}s)",
                f"ffmpeg produced no new output for {int(stall_timeout)} seconds. "
                f"This usually means a corrupt section the remuxer can't skip. "
                f"Re-encode mode will handle it."
            )
        if proc.returncode != 0:
            err_full = "".join(err_lines).strip()
            if "no space left on device" in err_full.lower():
                raise _DiskFull(
                    f"Not enough free space in {ctx.out_dir}",
                    f"The output folder's drive ran out of space.\n\nFree up space or pick "
                    f"another output folder. Converting fewer files at once (Parallel) can "
                    f"help too. With \"If exists: Overwrite\", the old file stays until the "
                    f"new one is complete, so both must fit.\n\n{err_full}")
            short = extract_error(err_full) or f"ffmpeg exit {proc.returncode}"
            raise ConversionError(short, err_full)