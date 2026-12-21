"""Output-format handlers — the internal "plugin" registry.

The engine builds the common input side (junk-header skip, ``-i src``) and the
shared run machinery; each handler supplies the OUTPUT-side ffmpeg args for its
container/codecs. No third-party plugin API — formats are registered here.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import List, Tuple

from .hwaccel import best_encoder

_TS_FAMILY = (".ts", ".m2ts", ".mts")
# Copies AAC audio only: this filter rejects every other codec (AC-3, MP2 in TV
# recordings), so Auto falls back to a re-encode that plays everywhere. Fast (remux
# only) skips it and copies whatever is there; ffmpeg converts ADTS AAC by itself.
_AAC_ONLY = ["-bsf:a", "aac_adtstoasc"]
# libopus takes only the standard (Vorbis) layouts and rejects e.g. AC-3 "5.1(side)",
# the usual audio of TV recordings. This lets ffmpeg convert to one it takes.
_OPUS_LAYOUTS = ["-af", "aformat=channel_layouts=7.1|5.1|stereo|mono"]


LEVELS = ("best", "high", "balanced", "small", "smallest")     # the Quality choice
CODECS = ("h264", "hevc", "av1")                                # the "Re-encode as" choice
AUDIO_KBPS = 192                     # AAC per audio track in a re-encode


@dataclass(frozen=True)
class VideoOptions:
    """How a re-encode encodes the picture. The defaults are what the app always did."""
    codec: str = "h264"             # a CODECS name
    quality: str = "balanced"       # a LEVELS name, or "size:<MB>": fit each file in that size
    max_height: int = 0             # 0 keeps the size; else a limit on the shorter side
    duration: float = 0.0           # seconds, for "size:"
    audio_tracks: int = 1           # kept audio tracks: their bitrate comes off a "size:" budget

    def size_mb(self) -> int:
        q = self.quality
        return int(q[5:]) if q.startswith("size:") and q[5:].isdigit() else 0

    def video_kbps(self) -> int:
        """The video bitrate that fits "size:" (0: not that, or the length is unknown).
        5% stays free for the container; the result lands near, rarely over, the size."""
        mb = self.size_mb()
        if not mb or self.duration <= 0:
            return 0
        total = mb * 8 * 1024 * 1024 / self.duration / 1000 * 0.95
        return max(150, int(total - AUDIO_KBPS * max(1, self.audio_tracks)))


# Each encoder's quality value per level, best to smallest. "balanced" is what every
# encoder used before Quality existed; H.265/AV1 values give about the same picture.
_QUALITY = {
    "libx264": (18, 20, 23, 26, 29), "h264_nvenc": (19, 21, 23, 26, 29),
    "h264_qsv": (19, 21, 23, 26, 29), "h264_amf": (19, 21, 23, 26, 29),
    "libx265": (20, 23, 26, 29, 32), "hevc_nvenc": (21, 24, 27, 30, 33),
    "hevc_qsv": (21, 24, 27, 30, 33), "hevc_amf": (21, 24, 27, 30, 33),
    "libsvtav1": (24, 28, 32, 37, 42), "av1_nvenc": (24, 28, 32, 36, 40),
    "av1_qsv": (24, 28, 32, 36, 40), "libvpx-vp9": (24, 28, 32, 36, 40),
}
_SPEED = {"libx264": ["-preset", "veryfast"], "libx265": ["-preset", "fast"],
          "libsvtav1": ["-preset", "8"], "nvenc": ["-preset", "p4"],
          "qsv": ["-preset", "veryfast"], "amf": ["-quality", "balanced"]}


def video_args(opts: VideoOptions, prefer_hw: bool, hvc1: bool = False,
               encoder: str = "") -> Tuple[List[str], str]:
    """``-c:v <encoder>`` plus speed, quality and size params; returns (args, encoder).
    hvc1: tag H.265 the way Apple devices and Windows' Films & TV need (MP4/MOV)."""
    enc = encoder or best_encoder(opts.codec, prefer_hw)
    family = enc.rsplit("_", 1)[1] if "_" in enc else enc      # nvenc, qsv, amf, libx264...
    # 8-bit 4:2:0: a 10-bit source otherwise gives H.264 "High 10", which browsers,
    # phones and TVs can't play (and NVENC refuses to encode).
    args = ["-c:v", enc, "-pix_fmt", "yuv420p", *_SPEED.get(enc, _SPEED.get(family, []))]
    kbps = opts.video_kbps()
    q = _QUALITY.get(enc, (None,) * 5)[LEVELS.index(opts.quality) if opts.quality in LEVELS else 2]
    if kbps:
        args += {"nvenc": ["-rc", "vbr"], "amf": ["-rc", "vbr_peak"]}.get(family, [])
        args += ["-b:v", f"{kbps}k"]
        if enc != "libsvtav1":      # SVT-AV1 refuses a peak limit outside its CRF mode
            args += ["-maxrate", f"{kbps * 3 // 2}k", "-bufsize", f"{kbps * 2}k"]
    elif q is not None:
        args += {"nvenc": ["-cq", str(q), "-rc", "vbr"], "qsv": ["-global_quality", str(q)],
                 "amf": ["-rc", "cqp", "-qp_i", str(q), "-qp_p", str(q)],
                 "libvpx-vp9": ["-crf", str(q), "-b:v", "0"]}.get(family, ["-crf", str(q)])
    if opts.max_height:     # the shorter side, so a portrait phone video isn't made tiny
        h = opts.max_height
        args += ["-vf", f"scale='if(gte(iw,ih),-2,min({h},iw))':'if(gte(iw,ih),min({h},ih),-2)'"]
    if hvc1 and enc.startswith(("hevc", "libx265")):
        args += ["-tag:v", "hvc1"]
    return args, enc


class FormatHandler:
    id: str = ""
    ext: str = ""
    kind: str = "video"          # "video" | "audio"
    label: str = ""
    can_remux: bool = True       # whether a stream-copy remux is worth attempting

    def expects_video(self) -> bool:
        return self.kind == "video"

    def remux_out_args(self, src, aac_only: bool = True) -> List[str]:
        """Output-side args for a stream-copy. `src` allows source-aware filters;
        aac_only (Auto mode) refuses to copy audio that isn't AAC, see _AAC_ONLY."""
        raise NotImplementedError

    def reencode_out_args(self, prefer_hw: bool,
                          video: VideoOptions = VideoOptions()) -> Tuple[List[str], str]:
        """Output-side args for a re-encode; returns (args, used_label). Audio formats
        ignore `video`."""
        raise NotImplementedError


# --- video containers ---------------------------------------------------------

class _Mp4LikeHandler(FormatHandler):
    """mp4 / mov: H.264, H.265 or AV1 + AAC, faststart, aac_adtstoasc for MPEG-TS sources."""
    kind = "video"
    _faststart = True

    def remux_out_args(self, src, aac_only: bool = True) -> List[str]:
        args = ["-map", "0:v?", "-map", "0:a?", "-c", "copy"]
        if aac_only and str(src).lower().endswith(_TS_FAMILY):
            args += _AAC_ONLY      # TS only: other sources have always copied their audio
        args += ["-avoid_negative_ts", "make_zero"]
        if self._faststart:
            args += ["-movflags", "+faststart"]
        return args

    def reencode_out_args(self, prefer_hw: bool,
                          video: VideoOptions = VideoOptions()) -> Tuple[List[str], str]:
        if self.id == "mov" and video.codec == "av1":       # MOV can't hold AV1
            video = replace(video, codec="hevc")
        vargs, enc = video_args(video, prefer_hw, hvc1=True)
        args = ["-map", "0:v?", "-map", "0:a?", *vargs, "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k"]
        if self._faststart:
            args += ["-movflags", "+faststart"]
        return args, enc


class Mp4Handler(_Mp4LikeHandler):
    id, ext, label = "mp4", ".mp4", "MP4"


class MovHandler(_Mp4LikeHandler):
    id, ext, label = "mov", ".mov", "MOV"


class MkvHandler(FormatHandler):
    id, ext, label, kind = "mkv", ".mkv", "MKV", "video"

    def remux_out_args(self, src, aac_only: bool = True) -> List[str]:
        return ["-map", "0:v?", "-map", "0:a?", "-c", "copy"]

    def reencode_out_args(self, prefer_hw: bool,
                          video: VideoOptions = VideoOptions()) -> Tuple[List[str], str]:
        vargs, enc = video_args(video, prefer_hw)
        return (["-map", "0:v?", "-map", "0:a?", *vargs, "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k"],
                enc)


class WebmHandler(FormatHandler):
    # WebM holds VP9 or AV1 with Opus, never H.264/AAC: a copy is never valid.
    id, ext, label, kind, can_remux = "webm", ".webm", "WebM", "video", False

    def reencode_out_args(self, prefer_hw: bool,
                          video: VideoOptions = VideoOptions()) -> Tuple[List[str], str]:
        vargs, enc = video_args(video, prefer_hw,
                                encoder="" if video.codec == "av1" else "libvpx-vp9")
        return (["-map", "0:v?", "-map", "0:a?", *vargs,
                 *_OPUS_LAYOUTS, "-c:a", "libopus", "-b:a", "128k"], enc)


# --- audio targets (drop the video stream) ------------------------------------

class _AudioHandler(FormatHandler):
    kind = "audio"
    _acodec = ""
    _aargs: List[str] = []
    _faststart = False

    # One audio track ("0:a:0"): MP3, WAV and FLAC hold just one, and mapping every track
    # failed ("Could not write header") on any recording with two.
    def remux_out_args(self, src, aac_only: bool = True) -> List[str]:
        args = ["-vn", "-map", "0:a:0?", "-c:a", "copy"]
        if aac_only:               # only M4A remuxes, and "M4A / AAC" must hold AAC
            args += _AAC_ONLY
        if self._faststart:
            args += ["-movflags", "+faststart"]
        return args

    def reencode_out_args(self, prefer_hw: bool,
                          video: VideoOptions = VideoOptions()) -> Tuple[List[str], str]:
        args = ["-vn", "-map", "0:a:0?", "-c:a", self._acodec, *self._aargs]
        if self._faststart:
            args += ["-movflags", "+faststart"]
        return args, self._acodec


class Mp3Handler(_AudioHandler):
    id, ext, label, can_remux = "mp3", ".mp3", "MP3 (audio)", False
    _acodec, _aargs = "libmp3lame", ["-q:a", "2"]


class M4aHandler(_AudioHandler):
    # AAC copies straight into m4a, so remux is worth a try.
    id, ext, label, can_remux = "m4a", ".m4a", "M4A / AAC (audio)", True
    _acodec, _aargs, _faststart = "aac", ["-b:a", "192k"], True


class WavHandler(_AudioHandler):
    id, ext, label, can_remux = "wav", ".wav", "WAV (audio)", False
    _acodec, _aargs = "pcm_s16le", []


class FlacHandler(_AudioHandler):
    id, ext, label, can_remux = "flac", ".flac", "FLAC (audio)", False
    _acodec, _aargs = "flac", []


class OpusHandler(_AudioHandler):
    id, ext, label, can_remux = "opus", ".opus", "Opus (audio)", False
    _acodec, _aargs = "libopus", ["-b:a", "160k", *_OPUS_LAYOUTS]


# Ordered: video containers first, then audio targets.
_HANDLERS = [
    Mp4Handler(), MkvHandler(), MovHandler(), WebmHandler(),
    Mp3Handler(), M4aHandler(), WavHandler(), FlacHandler(), OpusHandler(),
]
REGISTRY = {h.id: h for h in _HANDLERS}
DEFAULT_FORMAT = "mp4"


def get_handler(fmt: str) -> FormatHandler:
    return REGISTRY.get(fmt) or REGISTRY[DEFAULT_FORMAT]
