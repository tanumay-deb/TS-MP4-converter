"""Windows desktop integration: sharp text on scaled screens, the Windows light/dark and
text-size settings, dark title bars, progress on the taskbar button and the done sound.

Every function is a no-op on other systems, and when a Windows API is missing.
"""
from __future__ import annotations

import ctypes
import os

WINDOWS = os.name == "nt"


def make_dpi_aware() -> None:
    """Draw at the screen's real resolution. Without this, Windows stretches the window on
    screens scaled above 100%, which blurs all text. Call before the first window opens."""
    if not WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)     # system DPI aware, as IDLE does
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()      # before Windows 8.1
        except (AttributeError, OSError):
            pass


def _hkcu_dword(key: str, name: str):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except (ImportError, OSError):
        return None


def windows_theme() -> str | None:
    """"light" or "dark": the Windows setting for apps. None when unknown."""
    if not WINDOWS:
        return None
    v = _hkcu_dword(r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                    "AppsUseLightTheme")
    return None if v is None else ("light" if v else "dark")


def windows_text_scale() -> float:
    """Settings > Accessibility > Text size, as a factor (1.0 to 2.25)."""
    v = _hkcu_dword(r"Software\Microsoft\Accessibility", "TextScaleFactor") if WINDOWS else None
    return v / 100 if isinstance(v, int) and 100 <= v <= 225 else 1.0


def _hwnd(window) -> int:
    return int(window.wm_frame(), 16)      # the outer frame, which owns the title bar


def set_dark_title_bar(window, dark: bool) -> None:
    """A dark or light title bar for a Tk window (Windows 10 20H1 and later)."""
    if not WINDOWS:
        return
    try:
        hwnd = _hwnd(window)
        value = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):          # DWMWA_USE_IMMERSIVE_DARK_MODE; 19 before 20H1
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
        # Repaint the frame now, not at the next activation: NOSIZE|NOMOVE|NOZORDER|
        # NOACTIVATE|FRAMECHANGED.
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x37)
    except Exception:  # noqa: BLE001 - cosmetic; never break the window over it
        pass


def done_sound() -> None:
    """The Windows "information" sound."""
    if WINDOWS:
        try:
            ctypes.windll.user32.MessageBeep(0x40)      # MB_ICONINFORMATION
        except (AttributeError, OSError):
            pass


class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort),
                ("d4", ctypes.c_ubyte * 8)]


def _guid(text: str) -> _GUID:
    g = _GUID()
    ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
    return g


class TaskbarProgress:
    """Progress on the window's taskbar button (ITaskbarList3): green while converting,
    yellow when paused, red after a failure. Call from the Tk thread only."""

    NONE, NORMAL, ERROR, PAUSED = 0, 2, 4, 8

    def __init__(self):
        self._tb = None
        if not WINDOWS:
            return
        try:
            ole32 = ctypes.windll.ole32
            ole32.CoInitialize(None)        # already done by drag and drop: harmless again
            ptr = ctypes.c_void_p()
            if ole32.CoCreateInstance(
                    ctypes.byref(_guid("{56FDF344-FD6D-11d0-958A-006097C9A090}")), None,
                    1, ctypes.byref(_guid("{EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF}")),
                    ctypes.byref(ptr)) != 0 or not ptr.value:
                return
            vtable = ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0],
                                 ctypes.POINTER(ctypes.c_void_p))
            call = ctypes.WINFUNCTYPE
            # vtable slots: 3 HrInit, 9 SetProgressValue, 10 SetProgressState
            if call(ctypes.c_long, ctypes.c_void_p)(vtable[3])(ptr) != 0:
                return
            self._set_value = call(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_ulonglong, ctypes.c_ulonglong)(vtable[9])
            self._set_state = call(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_int)(vtable[10])
            self._tb = ptr
        except Exception:  # noqa: BLE001 - no taskbar (e.g. Windows Server Core)
            self._tb = None

    def show(self, window, state: int, pct: float = 0.0) -> None:
        if self._tb is None:
            return
        try:
            hwnd = ctypes.c_void_p(_hwnd(window))
            if state != self.NONE:      # the value first: setting it switches to green
                self._set_value(self._tb, hwnd, int(max(0.0, min(pct, 100.0)) * 10), 1000)
            self._set_state(self._tb, hwnd, state)
        except Exception:  # noqa: BLE001
            pass
