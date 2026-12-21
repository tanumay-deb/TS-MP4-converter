"""End-to-end engine tests: convert() returns a ConversionResult and never
mutates a Job. Skipped where ffmpeg can't run."""
import io
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import converter as c
from tsconverter.media import handlers as H
from tsconverter.media.ffmpeg import CREATE_NO_WINDOW, FFMPEG_PATH
from tsconverter.models import ConflictPolicy, ConversionRequest, JobStatus, Mode


def _ffmpeg_ok() -> bool:
    try:
        p = subprocess.run([FFMPEG_PATH, "-hide_banner", "-version"],
                           capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=20)
        return p.returncode == 0
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _ffmpeg_ok(), reason="ffmpeg not runnable")


def _make_clip(path):
    subprocess.run(
        [FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=duration=1:size=128x96:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)],
        creationflags=CREATE_NO_WINDOW, check=True,
    )


def test_convert_returns_done_result_and_writes_mp4(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path / "logs")
    (tmp_path / "logs").mkdir()
    src = tmp_path / "clip.mkv"
    _make_clip(src)

    events = []
    result = c.Converter(prefer_hw=False).convert(
        ConversionRequest(src=src, out_dir=tmp_path / "out", mode=Mode.AUTO),
        on_progress=events.append,
    )

    assert result.status == JobStatus.DONE
    assert result.ok
    assert result.out_path and result.out_path.exists()
    assert result.out_path.suffix == ".mp4"
    assert result.duration > 0.5
    assert result.log_path and result.log_path.exists()
    assert any(e.stage == "Remuxing" for e in events)


def test_convert_to_wav_is_audio_only(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path / "logs")
    (tmp_path / "logs").mkdir()
    src = tmp_path / "clip.mkv"
    _make_clip(src)

    result = c.Converter(prefer_hw=False).convert(
        ConversionRequest(src=src, out_dir=tmp_path / "out",
                          mode=Mode.REENCODE, out_format="wav"),
    )
    assert result.status == JobStatus.DONE
    assert result.out_path and result.out_path.suffix == ".wav"
    assert result.used_encoder == "pcm_s16le"


def _convert(src, out_dir, **kw):
    return c.Converter(prefer_hw=kw.pop("prefer_hw", False)).convert(
        ConversionRequest(src=src, out_dir=out_dir, **kw))


def test_parallel_jobs_with_the_same_name_get_separate_outputs(tmp_path, monkeypatch):
    # clip.ts in two folders -> one output folder, converted at the same time.
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    srcs = []
    for d in ("mon", "tue"):
        (tmp_path / d).mkdir()
        srcs.append(tmp_path / d / "clip.ts")
        _make_clip(srcs[-1])
    results = [None, None]
    threads = [threading.Thread(target=lambda i=i: results.__setitem__(
        i, _convert(srcs[i], tmp_path / "out", mode=Mode.AUTO))) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert [r.status for r in results] == [JobStatus.DONE, JobStatus.DONE]
    assert {r.out_path.name for r in results} == {"clip.mp4", "clip (1).mp4"}
    assert all(r.out_path.exists() for r in results)


def test_overwrite_never_replaces_an_output_made_earlier_in_the_batch(tmp_path, monkeypatch):
    # clip.ts in two folders -> one output folder, one after the other, Overwrite on.
    # With "delete source after success" the first video would be gone for good.
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    conv = c.Converter(prefer_hw=False)
    outs = []
    for d in ("mon", "tue"):
        (tmp_path / d).mkdir()
        _make_clip(tmp_path / d / "clip.ts")
        outs.append(conv.convert(ConversionRequest(
            src=tmp_path / d / "clip.ts", out_dir=tmp_path / "out",
            conflict=ConflictPolicy.OVERWRITE)).out_path)
    assert [p.name for p in outs] == ["clip.mp4", "clip (1).mp4"]
    conv.end_batch(outs)
    r = conv.convert(ConversionRequest(src=tmp_path / "mon" / "clip.ts", out_dir=tmp_path / "out",
                                       conflict=ConflictPolicy.OVERWRITE))
    assert r.out_path.name == "clip.mp4"         # a new batch overwrites again
    conv.end_batch([r.out_path])


def _make_tv_clip(path):
    """H.264 + AC-3 5.1(side) in MPEG-TS, like an HD TV recording."""
    subprocess.run(
        [FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=duration=1:size=128x96:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-filter_complex", "[1:a]aformat=channel_layouts=5.1(side)[a]",
         "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-c:a", "ac3", "-f", "mpegts",
         str(path)], creationflags=CREATE_NO_WINDOW, check=True)


def test_tv_surround_audio_converts_to_opus_and_webm(tmp_path, monkeypatch):
    # AC-3 "5.1(side)" (common in TV recordings) made libopus fail every time.
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "tv.ts"
    _make_tv_clip(src)
    for fmt in ("opus", "webm"):
        r = _convert(src, tmp_path / "out", mode=Mode.AUTO, out_format=fmt)
        assert r.status == JobStatus.DONE, (fmt, r.error)


def test_ac3_tv_audio_fast_copies_auto_makes_aac(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "tv.ts"
    _make_tv_clip(src)
    # Fast (remux only) used to fail on every AC-3/MP2 recording.
    fast = _convert(src, tmp_path / "fast", mode=Mode.REMUX)
    assert fast.status == JobStatus.DONE and fast.used_encoder == "remux", fast.error
    # Auto keeps its plays-everywhere output: AC-3 is not copied into MP4 or "M4A / AAC".
    auto = _convert(src, tmp_path / "auto", mode=Mode.AUTO)
    assert auto.status == JobStatus.DONE and auto.used_encoder != "remux"
    m4a = _convert(src, tmp_path / "auto", mode=Mode.AUTO, out_format="m4a")
    assert m4a.status == JobStatus.DONE and m4a.used_encoder == "aac"


def test_disk_full_fails_clearly_without_retries_or_leftovers(tmp_path, monkeypatch):
    # A full disk used to trigger the re-encode fallback, which could swap a lossless
    # copy for a smaller, worse file (even over an existing one), or retry for minutes.
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    runs = []

    class FullDiskFfmpeg:            # writes part of the output, then runs out of space
        returncode = -28

        def __init__(self, cmd, **kw):
            runs.append(cmd)
            Path(cmd[-1]).write_bytes(b"x" * 5000)
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO(
                "[out#0/mp4 @ 01] Error writing trailer: No space left on device\n")

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            pass

    monkeypatch.setattr(c.subprocess, "Popen", FullDiskFfmpeg)
    monkeypatch.setattr(H, "best_encoder",
                        lambda codec="h264", prefer_hw=True: "h264_fakehw" if prefer_hw else "libx264")
    src = tmp_path / "clip.ts"
    src.write_bytes(b"\0" * 1000)
    for mode in (Mode.AUTO, Mode.REENCODE):
        runs.clear()
        r = _convert(src, tmp_path / "out", mode=mode, duration=10.0, prefer_hw=True)
        assert r.status == JobStatus.FAILED and r.disk_full, mode
        assert r.error.startswith("Not enough free space"), r.error
        assert len(runs) == 1, mode                          # no re-encode or CPU retry
        assert list((tmp_path / "out").iterdir()) == []      # partial file removed


def test_names_outside_the_windows_code_page_convert(tmp_path, monkeypatch):
    # ffprobe prints the file name as UTF-8; read as cp1252 it failed on "●", so probing
    # found nothing: no length, and a good output was reported as "Verify failed".
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "clip ●● 日本.mkv"
    _make_clip(src)
    r = _convert(src, tmp_path / "out", mode=Mode.AUTO)
    assert r.status == JobStatus.DONE, r.error
    assert r.duration > 0.5


class _ScriptedFfmpeg:
    """Prints [(pause_s, line)] progress lines, then exits 0. kill() stops it."""
    def __init__(self, script):
        self.returncode = None
        self._done = threading.Event()
        self.stderr = iter(())

        def lines():
            for pause, line in script:
                if self._done.wait(pause):          # killed
                    return
                yield line + "\n"
            self.returncode = 0
            self._done.set()
        self.stdout = lines()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        return self.returncode

    def kill(self):
        self.returncode = 1
        self._done.set()


def _run_scripted(monkeypatch, script):
    """Run the engine's ffmpeg loop on a scripted ffmpeg; returns the stages it showed."""
    monkeypatch.setattr(c.subprocess, "Popen", lambda cmd, **kw: _ScriptedFfmpeg(script))
    ctx = c._Ctx(ConversionRequest(src=Path("x.ts"), out_dir=Path("."), duration=10.0))
    stages = []
    c.Converter()._run(["ffmpeg"], ctx, lambda: stages.append(ctx.stage), threading.Event(),
                       stage="Remuxing", stall_timeout=1.0)
    return stages


def test_silence_while_finishing_is_not_a_stall(monkeypatch):
    # After the last frame +faststart rewrites the whole file and prints nothing; for
    # 3 GB on a busy disk that took over 45s, and the job was killed "Stalled at 100%".
    stages = _run_scripted(monkeypatch, [(0.05, "out_time_ms=5000000"),
                                         (0.05, "out_time_ms=10000000"), (2.5, "progress=end")])
    assert "Finishing…" in stages            # shown instead of a frozen 100%


def test_reports_without_progress_are_a_stall(monkeypatch):
    script = [(0.05, "out_time_ms=5000000")] + [(0.1, "out_time_ms=5000000")] * 30
    with pytest.raises(c.ConversionError, match="Stalled"):
        _run_scripted(monkeypatch, script)


def test_overwrite_never_replaces_a_file_still_in_the_queue(tmp_path, monkeypatch):
    # clip.mkv and clip.mp4 dropped together: Overwrite on clip.mkv used to replace
    # clip.mp4 before its own turn came.
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    mkv, mp4 = tmp_path / "clip.mkv", tmp_path / "clip.mp4"
    _make_clip(mkv)
    _make_clip(mp4)
    before = mp4.read_bytes()
    r = _convert(mkv, tmp_path, conflict=ConflictPolicy.OVERWRITE,
                 queued_sources=frozenset({mkv, mp4}))
    assert r.status == JobStatus.DONE and r.out_path.name == "clip (1).mp4"
    assert mp4.read_bytes() == before


def _make_two_audio_clip(path):
    """Video + two audio tracks (jpn, eng), like a dual-language TV recording."""
    subprocess.run(
        [FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=duration=1:size=128x96:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-f", "lavfi", "-i", "sine=frequency=880:duration=1",
         "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-c:a", "aac",
         "-metadata:s:a:0", "language=jpn", "-metadata:s:a:1", "language=eng",
         "-f", "mpegts", str(path)], creationflags=CREATE_NO_WINDOW, check=True)


def test_audio_only_formats_take_one_track(tmp_path, monkeypatch):
    # MP3/WAV/FLAC hold one audio stream; mapping both failed "Could not write header".
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "dual.ts"
    _make_two_audio_clip(src)
    for fmt in ("mp3", "wav", "flac"):
        r = _convert(src, tmp_path / "out", mode=Mode.AUTO, out_format=fmt)
        assert r.status == JobStatus.DONE, (fmt, r.error)


def test_picked_audio_track_is_the_only_one_kept(tmp_path, monkeypatch):
    from tsconverter.media.probe import audio_tracks
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "dual.ts"
    _make_two_audio_clip(src)
    assert [t["lang"] for t in audio_tracks(src)] == ["jpn", "eng"]
    r = _convert(src, tmp_path / "out", mode=Mode.AUTO, audio_tracks=(1,))
    assert r.status == JobStatus.DONE, r.error
    assert [t["lang"] for t in audio_tracks(r.out_path)] == ["eng"]
    mp3 = _convert(src, tmp_path / "out", mode=Mode.AUTO, out_format="mp3", audio_tracks=(1,))
    assert mp3.status == JobStatus.DONE and len(audio_tracks(mp3.out_path)) == 1


def test_failed_overwrite_keeps_the_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "clip.ts"
    src.write_bytes(b"not a video" * 1000)
    old = tmp_path / "clip.mp4"
    old.write_bytes(b"last week's good conversion")
    r = _convert(src, tmp_path, mode=Mode.AUTO, conflict=ConflictPolicy.OVERWRITE)
    assert r.status == JobStatus.FAILED
    assert old.read_bytes() == b"last week's good conversion"


def test_skip_policy_reports_skipped_not_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "clip.mkv"
    _make_clip(src)
    (tmp_path / "clip.mp4").write_bytes(b"x")
    r = _convert(src, tmp_path, conflict=ConflictPolicy.SKIP)
    assert r.status == JobStatus.SKIPPED and r.error is None


def test_overwrite_never_replaces_the_source(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "clip.mp4"
    _make_clip(src)
    before = src.read_bytes()
    r = _convert(src, tmp_path, mode=Mode.REENCODE, conflict=ConflictPolicy.OVERWRITE)
    assert r.status == JobStatus.DONE and r.out_path.name == "clip (1).mp4"
    assert src.read_bytes() == before


def test_failed_gpu_encode_retries_on_cpu(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    monkeypatch.setattr(H, "best_encoder",
                        lambda codec="h264", prefer_hw=True: "h264_fakehw" if prefer_hw else "libx264")
    src = tmp_path / "clip.mkv"
    _make_clip(src)
    r = _convert(src, tmp_path / "out", mode=Mode.REENCODE, prefer_hw=True)
    assert r.status == JobStatus.DONE and r.used_encoder == "libx264"


def test_convert_missing_source_fails_gracefully(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path / "logs")
    (tmp_path / "logs").mkdir()

    result = c.Converter(prefer_hw=False).convert(
        ConversionRequest(src=tmp_path / "does_not_exist.ts",
                          out_dir=tmp_path / "out", mode=Mode.REMUX),
    )

    assert result.status == JobStatus.FAILED
    assert result.error
    assert result.out_path is None or not result.out_path.exists()


def test_resize_reencodes_even_in_auto_mode(tmp_path, monkeypatch):
    """A copy can't resize: Auto would have copied and ignored the 720p choice."""
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "clip.mkv"
    subprocess.run(
        [FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=duration=1:size=1280x720:rate=10",
         "-c:v", "libx264", str(src)],
        creationflags=CREATE_NO_WINDOW, check=True)
    r = _convert(src, tmp_path / "out", mode=Mode.AUTO, max_height=360)
    assert r.status == JobStatus.DONE and r.used_encoder == "libx264", r.error_full
    # The size from ffmpeg's own summary: CI has no ffprobe, and probe() needs it for sizes.
    info = subprocess.run([FFMPEG_PATH, "-hide_banner", "-i", str(r.out_path)],
                          capture_output=True, text=True, creationflags=CREATE_NO_WINDOW).stderr
    assert re.search(r"Video: .*\b640x360\b", info), info


def test_join_parts_into_one_file(tmp_path, monkeypatch):
    """Recorders split long recordings into parts; joined, the output holds them all."""
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    junk = b"\x89PNG\r\n\x1a\n" + b"\0" * 62       # a fake header some recorders write
    # TS: joined byte for byte, each part's junk header left out; others: concat demuxer
    for i, (ext, head) in enumerate(((".ts", b""), (".ts", junk), (".mkv", b""))):
        parts = []
        for n in (1, 2):
            parts.append(tmp_path / f"rec part {n}'s{ext}")   # a quote: escaped in the list
            subprocess.run(
                [FFMPEG_PATH, "-y", "-hide_banner", "-loglevel", "error",
                 "-f", "lavfi", "-i", f"testsrc=duration={n}:size=128x96:rate=10",
                 "-f", "lavfi", "-i", f"sine=frequency=440:duration={n}",
                 "-c:v", "libx264", "-c:a", "aac", "-shortest", str(parts[-1])],
                creationflags=CREATE_NO_WINDOW, check=True)
            parts[-1].write_bytes(head + parts[-1].read_bytes())
        r = _convert(parts[0], tmp_path / f"out{i}", mode=Mode.AUTO, parts=tuple(parts))
        assert r.status == JobStatus.DONE, r.error_full
        assert r.out_path.name == "rec part 1's (joined).mp4"
        assert 2.6 < c.probe_duration(r.out_path) < 3.4, ext          # 1 s + 2 s
        assert not list(Path(c.tempfile.gettempdir()).glob(f"tsconverter-join-{os.getpid()}-*"))


def test_only_the_end_of_a_long_error_output_is_kept(tmp_path):
    """A damaged recording prints a line per broken frame, 100,000s of them."""
    noisy = [sys.executable, "-c", "import sys\nfor i in range(2500): "
             "print('bad frame', i, file=sys.stderr)\nsys.exit(1)"]
    ctx = c._Ctx(ConversionRequest(src=tmp_path / "rec.ts", out_dir=tmp_path))
    with pytest.raises(c.ConversionError) as e:
        c.Converter()._run(noisy, ctx, lambda: None, threading.Event(), stage="Remuxing")
    assert "(500 earlier lines left out)" in ctx.log_lines
    assert ctx.log_lines[-1] == "bad frame 2499" == e.value.short
    assert e.value.full.splitlines() == [f"bad frame {i}" for i in range(500, 2500)]


def test_fit_to_size_counts_every_kept_audio_track(tmp_path, monkeypatch):
    """No tracks picked keeps them all: each one's bitrate comes off the size budget."""
    cmds = []
    monkeypatch.setattr(c, "source_audio_tracks", lambda src: [{}, {}])
    monkeypatch.setattr(c.Converter, "_run", lambda self, cmd, *a, **k: cmds.append(cmd))
    src = tmp_path / "rec.ts"
    src.write_bytes(b"\0" * 1000)
    ctx = c._Ctx(ConversionRequest(src=src, out_dir=tmp_path, quality="size:700",
                                   duration=3600.0))
    ctx.out_path = tmp_path / "rec.part.mp4"
    c.Converter(prefer_hw=False)._reencode(ctx, None, threading.Event(), H.get_handler("mp4"))
    two = H.VideoOptions(quality="size:700", duration=3600.0, audio_tracks=2).video_kbps()
    assert cmds[0][cmds[0].index("-b:v") + 1] == f"{two}k"


def test_the_temporary_file_never_replaces_a_file_of_its_name(tmp_path, monkeypatch):
    """"clip.part.mp4" may be the output of "clip.part.ts", or a file of the user's."""
    monkeypatch.setattr(c, "get_logs_dir", lambda: tmp_path)
    src = tmp_path / "clip.mkv"
    _make_clip(src)
    mine = tmp_path / "clip.part.mp4"
    mine.write_bytes(b"not ours")
    result = c.Converter(prefer_hw=False).convert(ConversionRequest(src=src, out_dir=tmp_path))
    assert result.status == JobStatus.DONE and result.out_path == tmp_path / "clip.mp4"
    assert mine.read_bytes() == b"not ours"
