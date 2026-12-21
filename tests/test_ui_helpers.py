"""The UI's pure helpers: theme colours, size changes, keyboard reordering, wrapping."""
import tkinter as tk

import pytest

import app
from tsconverter import winui


def _luminance(colour: str) -> float:
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(int(colour[i:i + 2], 16)) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("theme", sorted(app.PALETTE))
def test_every_text_colour_is_readable_on_its_theme(theme):
    """WCAG AA: 4.5:1 for normal-size text. The dark theme once had 2.1:1."""
    pal = app.PALETTE[theme]
    for name, colour in pal.items():
        if name != "bg":
            assert _contrast(colour, pal["bg"]) >= 4.5, (theme, name, colour)


def test_size_change():
    gb = 1024 ** 3
    assert app.size_change(4 * gb, gb) == " · 1.0 GB (-75%)"
    assert app.size_change(gb, gb) == " · 1.0 GB"            # no "(+0%)" noise
    assert app.size_change(0, gb) == " · 1.0 GB"             # unknown source size
    assert app.size_change(gb, 0) == ""                      # not converted yet


def test_move_picked():
    up = lambda items, picked: app.move_picked(items, lambda x: x in picked, -1)  # noqa: E731
    down = lambda items, picked: app.move_picked(items, lambda x: x in picked, 1)  # noqa: E731
    assert up("abcd", "c") == list("acbd")
    assert up("abcd", "bc") == list("bcad")                 # a block moves together
    assert up("abcd", "a") == list("abcd")                  # already at the top
    assert up("abcd", "bd") == list("badc")
    assert down("abcd", "b") == list("acbd")
    assert down("abcd", "d") == list("abcd")


def test_windows_settings_have_sane_values():
    assert winui.windows_theme() in ("light", "dark", None)
    assert 1.0 <= winui.windows_text_scale() <= 2.25


def test_options_wrap_onto_another_line_when_narrow():
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    row = None
    try:
        row = app.WrapRow(root)
        row.pack(fill="x")
        for _ in range(3):
            tk.Frame(row.group(), width=200, height=10).pack()
        root.geometry("1000x100")
        root.update()
        assert len(row._layout) == 1
        root.geometry("500x100")
        root.update()
        assert [len(r) for r in row._layout] == [2, 1]
    finally:
        root.destroy()
        # Free Tk's objects here, on the main thread: garbage-collected later on a worker
        # thread (the engine tests run conversions in threads), Tcl aborted the process.
        del root, row
        import gc
        gc.collect()


def test_presets_match_their_own_settings_and_nothing_else():
    for pid, (label, mode, fmt, codec, quality, height) in app.PRESETS.items():
        assert fmt in app.REGISTRY and codec in app.CODEC_LABELS and height in app.HEIGHT_LABELS
        assert app.matching_preset(mode, fmt, codec, quality, height) == pid, label
    # The old defaults (before presets) are the first preset: nothing changes on update.
    defaults = app.Settings.DEFAULTS
    assert app.matching_preset(app.Mode(defaults["mode"]), defaults["out_format"],
                               defaults["video_codec"], defaults["quality"],
                               defaults["max_height"]) == "fast-mp4"
    assert app.matching_preset(app.Mode.REENCODE, "mkv", "h264", "balanced", 0) == "custom"
    assert app.matching_preset(app.Mode.REENCODE, "mp3", "av1", "small", 480) == "mp3"


def test_watch_takes_new_recordings_once_they_stop_growing(tmp_path):
    import os
    import time
    old = tmp_path / "old.ts"
    old.write_bytes(b"x" * 10)                       # there before watching began
    st = os.stat(old)
    since = max(st.st_mtime, getattr(st, "st_birthtime", st.st_ctime)) + 0.01
    time.sleep(0.05)
    new, part, copied = tmp_path / "news.ts", tmp_path / "news.part.mp4", tmp_path / "copied.ts"
    for f in (new, part, copied):
        f.write_bytes(b"x" * 10)
    os.utime(copied, (1000, 1000))                   # a copy keeps its old modified time
    now = os.path.getmtime(new) + 60
    ready, seen = app.finished_recordings(tmp_path, since, {}, now)
    assert ready == [] and set(seen) == {str(new), str(copied)}   # wait a scan; no old, no .part
    ready, seen = app.finished_recordings(tmp_path, since, seen, now)
    assert sorted(ready) == sorted([str(new), str(copied)])       # unchanged: done recording
    new.write_bytes(b"x" * 20)                       # still growing
    later = os.path.getmtime(new) + 60
    ready, seen = app.finished_recordings(tmp_path, since, seen, later)
    assert str(new) not in ready
    ready, _ = app.finished_recordings(tmp_path, since, seen, os.path.getmtime(new) + 5)
    assert str(new) not in ready                     # unchanged, but only for 5 s
    ready, _ = app.finished_recordings(tmp_path, since, seen, later)
    assert str(new) in ready
    # A folder that is gone or offline lists nothing (the window no longer checks first).
    assert app.finished_recordings(str(tmp_path / "offline"), since, seen, later) == ([], {})


def test_watch_converts_each_file_once_even_after_the_history_is_cleared():
    import os
    rec, out, gone = "tv/news.ts", "tv/news.mp4", "tv/deleted.ts"
    key = os.path.normcase
    seen = {rec: (10, 0), out: (20, 0)}
    handled = {key(gone)}
    # Our output (listed, or in the history) is left alone; the new recording converted.
    assert app.watch_pick([rec, out], seen, handled, lambda: {key(out)}) == [rec]
    assert handled == {key(rec), key(out)}                  # a deleted file: forgotten
    # After a restart (the set is saved) neither comes back, and the history isn't read.
    assert app.watch_pick([rec, out], seen, set(handled),
                          lambda: pytest.fail("read the history")) == []
    # A folder that can't be read lists nothing: nothing is forgotten then.
    kept = set(handled)
    assert app.watch_pick([], {}, kept, set) == [] and kept == handled


def test_start_leaves_alone_done_same_format_and_failed_when_watching(tmp_path):
    from tsconverter.models import Job
    job = lambda status, out=None: Job(src=tmp_path / "a.ts", out_dir=tmp_path,  # noqa: E731
                                       status=status, out_path=out)
    assert app.left_alone(job("Done"), ".mp4")
    before = job(app.CONVERTED_BEFORE, tmp_path / "a.mp4")
    assert app.left_alone(before, ".mp4")
    assert not app.left_alone(before, ".mp3")          # now wanted as MP3: convert it
    assert not app.left_alone(job(app.CONVERTED_BEFORE), ".mp4")   # output unknown
    assert not app.left_alone(job("Failed"), ".mp4")   # Start retries failed files...
    assert app.left_alone(job("Failed"), ".mp4", retry_failed=False)  # ...the watcher doesn't
    assert not app.left_alone(job("Queued"), ".mp4", retry_failed=False)
