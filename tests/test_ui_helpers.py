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
    old, new, part = tmp_path / "old.ts", tmp_path / "news.ts", tmp_path / "news.part.mp4"
    for f in (old, new, part):
        f.write_bytes(b"x" * 10)
    os.utime(old, (1000, 1000))                       # there before watching began
    since = os.path.getmtime(new) - 1
    now = os.path.getmtime(new) + 60
    ready, seen = app.finished_recordings(tmp_path, since, {}, now)
    assert ready == [] and set(seen) == {str(new)}   # first sight: wait a scan; no old, no .part
    ready, seen = app.finished_recordings(tmp_path, since, seen, now)
    assert ready == [str(new)]                       # same size and time: done recording
    new.write_bytes(b"x" * 20)                       # still growing
    later = os.path.getmtime(new) + 60
    ready, seen = app.finished_recordings(tmp_path, since, seen, later)
    assert ready == []
    ready, _ = app.finished_recordings(tmp_path, since, seen, os.path.getmtime(new) + 5)
    assert ready == []                               # unchanged, but only for 5 s
    ready, _ = app.finished_recordings(tmp_path, since, seen, later)
    assert ready == [str(new)]
