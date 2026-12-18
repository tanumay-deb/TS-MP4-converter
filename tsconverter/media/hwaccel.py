"""Honest hardware-encoder detection (H.264, H.265, AV1).

The old approach grepped `ffmpeg -encoders` for a name and assumed it worked.
But the bundled (imageio-ffmpeg / PyPI) ffmpeg is frequently built WITHOUT the
proprietary GPU encoders, so a name match gave a false sense of acceleration and
the code silently fell back to libx264. Here we instead run a tiny real
test-encode and only report an encoder as available if it actually succeeds.
"""
from __future__ import annotations

import platform
import subprocess
import threading
from typing import Dict, List

from .ffmpeg import CREATE_NO_WINDOW, FFMPEG_PATH

# Platform-appropriate candidates per codec, best-first. macOS videotoolbox was
# previously missing entirely.
_CANDIDATES = {
    # No av1_amf: its quality scale (0-255) differs from the others'; AMD gets SVT-AV1.
    "Windows": {"h264": ["h264_nvenc", "h264_qsv", "h264_amf"],
                "hevc": ["hevc_nvenc", "hevc_qsv", "hevc_amf"],
                "av1": ["av1_nvenc", "av1_qsv"]},
    "Darwin": {"h264": ["h264_videotoolbox"], "hevc": ["hevc_videotoolbox"]},
    # No *_vaapi: they need -vaapi_device + hwupload, so this plain test never passes.
    "Linux": {"h264": ["h264_nvenc", "h264_qsv"], "hevc": ["hevc_nvenc", "hevc_qsv"],
              "av1": ["av1_nvenc", "av1_qsv"]},
}
# The CPU encoder for each codec, used when no GPU one works.
CPU_ENCODERS = {"h264": "libx264", "hevc": "libx265", "av1": "libsvtav1"}

_WORKING_CACHE: Dict[str, List[str]] = {}       # codec -> working GPU encoders
_DETECT_LOCK = threading.Lock()                 # parallel jobs: test each encoder once


def _encoder_runs(encoder: str) -> bool:
    """True only if ffmpeg can actually encode a frame with this encoder."""
    # 640x360, not tiny: NVENC rejects frames below its minimum size ("Frame Dimension
    # less than the minimum supported value") and AMF fails on 128x72 too, so a tiny
    # test frame reported working GPUs as missing.
    cmd = [
        FFMPEG_PATH, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=duration=0.1:size=640x360:rate=5",
        "-frames:v", "1", "-c:v", encoder, "-f", "null", "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              creationflags=CREATE_NO_WINDOW, timeout=30)
    except (subprocess.SubprocessError, OSError):
        return False
    return proc.returncode == 0


def working_hw_encoders(force: bool = False, codec: str = "h264") -> List[str]:
    """Hardware encoders for codec ("h264", "hevc", "av1") that genuinely work with the
    resolved ffmpeg. Tested once per codec, when first needed."""
    with _DETECT_LOCK:
        if codec not in _WORKING_CACHE or force:
            candidates = _CANDIDATES.get(platform.system(), {}).get(codec, [])
            _WORKING_CACHE[codec] = [c for c in candidates if _encoder_runs(c)]
        return _WORKING_CACHE[codec]


def best_encoder(codec: str = "h264", prefer_hw: bool = True) -> str:
    """The fastest working encoder for codec, or its CPU encoder when no GPU one works."""
    if prefer_hw:
        hw = working_hw_encoders(codec=codec)
        if hw:
            return hw[0]
    return CPU_ENCODERS.get(codec, "libx264")


def best_h264_encoder(prefer_hw: bool = True) -> str:
    return best_encoder("h264", prefer_hw)
