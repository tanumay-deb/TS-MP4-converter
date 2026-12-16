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
