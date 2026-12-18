"""Only one copy of the app: a second start asks the open copy to come forward and quits."""
import ctypes
import os

import pytest

import app


@pytest.mark.skipif(os.name != "nt", reason="Windows named mutex and event")
def test_second_start_defers_to_the_open_copy(monkeypatch):
    monkeypatch.setattr(app, "_ONE_COPY", f"Local\\TSConverterTest{os.getpid()}")
    assert app.first_copy() is True           # nobody had it yet
    assert app.first_copy() is False          # now someone does: a second start steps back
    k32 = ctypes.WinDLL("kernel32")
    show = k32.CreateEventW(None, False, False, app._ONE_COPY + ".Show")
    assert k32.WaitForSingleObject(show, 0) == 0     # ...and asked the open copy to show itself


@pytest.mark.skipif(os.name != "nt", reason="Windows named mutex and event")
def test_files_given_to_a_second_start_reach_the_open_copy(monkeypatch, tmp_path):
    """"Open with" / "Send to" while the app is open: the open copy adds the files."""
    monkeypatch.setattr(app, "_ONE_COPY", f"Local\\TSConverterTest{os.getpid()}b")
    monkeypatch.setattr(app, "get_config_dir", lambda: tmp_path)
    assert app.first_copy(["a.ts"]) is True              # the first start keeps its own files
    assert app.take_handed_over() == []
    assert app.first_copy(["b.ts", "c.ts"]) is False
    assert app.first_copy(["d.ts"]) is False
    assert app.take_handed_over() == [os.path.abspath(p) for p in ("b.ts", "c.ts", "d.ts")]
    assert app.take_handed_over() == []                   # each handed over once
