"""Format handlers build the right output-side ffmpeg args."""
from tsconverter.media import handlers as H


def test_registry_has_expected_formats_and_default():
    assert {"mp4", "mkv", "mov", "webm", "mp3", "m4a", "wav", "flac", "opus"} <= set(H.REGISTRY)
    assert H.get_handler("nonexistent").id == "mp4"


def test_ext_matches_id():
    for fid, h in H.REGISTRY.items():
        assert h.ext == "." + fid


def test_mp4_auto_copies_only_aac_audio_from_ts_sources():
    h = H.get_handler("mp4")
    ts_args = h.remux_out_args("clip.ts")
    assert "-c" in ts_args and "copy" in ts_args
    assert "aac_adtstoasc" in ts_args and "+faststart" in ts_args
    assert "aac_adtstoasc" not in h.remux_out_args("clip.mkv")
    # Fast (remux only) copies any audio: the AAC-only filter failed it on AC-3/MP2.
    assert "aac_adtstoasc" not in h.remux_out_args("clip.ts", aac_only=False)


def test_mkv_remux_has_no_faststart():
    args = H.get_handler("mkv").remux_out_args("a.ts")
    assert "copy" in args and "+faststart" not in args


def test_video_reencode_uses_selected_h264_encoder(monkeypatch):
    monkeypatch.setattr(H, "best_encoder", lambda codec="h264", prefer_hw=True: "libx264")
    args, used = H.get_handler("mp4").reencode_out_args(prefer_hw=False)
    assert used == "libx264"
    assert "-c:v" in args and "libx264" in args and "aac" in args
    # 8-bit output: a 10-bit source must not become H.264 "High 10" (plays almost nowhere)
    assert args[args.index("-pix_fmt") + 1] == "yuv420p"


def test_webm_is_reencode_only_vp9_opus():
    h = H.get_handler("webm")
    assert h.can_remux is False
    args, used = h.reencode_out_args(prefer_hw=False)
    assert used == "libvpx-vp9"
    assert "libvpx-vp9" in args and "libopus" in args


def test_mp3_is_audio_only_libmp3lame():
    h = H.get_handler("mp3")
    assert h.kind == "audio" and h.expects_video() is False and h.can_remux is False
    args, used = h.reencode_out_args(prefer_hw=False)
    assert used == "libmp3lame"
    assert "-vn" in args and "libmp3lame" in args


def test_m4a_remux_copies_aac_and_reencodes_to_aac():
    h = H.get_handler("m4a")
    assert h.can_remux is True and h.kind == "audio"
    assert "copy" in h.remux_out_args("a.mp4")
    assert "aac_adtstoasc" in h.remux_out_args("a.mkv")    # Auto: AC-3 etc. get encoded
    assert "aac_adtstoasc" not in h.remux_out_args("a.mkv", aac_only=False)
    args, used = h.reencode_out_args(prefer_hw=False)
    assert used == "aac" and "-vn" in args


def test_wav_uses_pcm():
    args, used = H.get_handler("wav").reencode_out_args(prefer_hw=False)
    assert used == "pcm_s16le" and "-vn" in args


def test_reencode_defaults_are_unchanged(monkeypatch):
    """Balanced H.264 is what every encoder did before Quality and codecs existed."""
    for enc, tail in (("libx264", ["-preset", "veryfast", "-crf", "23"]),
                      ("h264_nvenc", ["-preset", "p4", "-cq", "23", "-rc", "vbr"]),
                      ("h264_qsv", ["-preset", "veryfast", "-global_quality", "23"]),
                      ("h264_amf", ["-quality", "balanced", "-rc", "cqp", "-qp_i", "23",
                                    "-qp_p", "23"])):
        monkeypatch.setattr(H, "best_encoder", lambda codec="h264", prefer_hw=True, e=enc: e)
        args, used = H.get_handler("mp4").reencode_out_args(prefer_hw=True)
        assert used == enc
        assert args[args.index("-c:v"):args.index("-c:v") + 4 + len(tail)] == \
            ["-c:v", enc, "-pix_fmt", "yuv420p", *tail]


def test_hevc_and_av1_reencodes(monkeypatch):
    cpu = {"h264": "libx264", "hevc": "libx265", "av1": "libsvtav1"}
    monkeypatch.setattr(H, "best_encoder", lambda codec="h264", prefer_hw=True: cpu[codec])
    hevc = H.VideoOptions(codec="hevc", quality="small")
    args, used = H.get_handler("mp4").reencode_out_args(False, hevc)
    assert used == "libx265" and args[args.index("-crf") + 1] == "29"
    assert args[args.index("-tag:v") + 1] == "hvc1"           # plays on Apple / Films & TV
    args, used = H.get_handler("mkv").reencode_out_args(False, hevc)
    assert used == "libx265" and "-tag:v" not in args
    av1 = H.VideoOptions(codec="av1")
    assert H.get_handler("mp4").reencode_out_args(False, av1)[1] == "libsvtav1"
    assert H.get_handler("mov").reencode_out_args(False, av1)[1] == "libx265"   # no AV1 in MOV
    assert H.get_handler("webm").reencode_out_args(False, av1)[1] == "libsvtav1"
    assert H.get_handler("webm").reencode_out_args(False, hevc)[1] == "libvpx-vp9"


def test_fit_to_size_and_resize(monkeypatch):
    monkeypatch.setattr(H, "best_encoder", lambda codec="h264", prefer_hw=True: "libx264")
    # 700 MB over an hour: ~1550 kbit/s in all (5% kept free), 1357 for the picture
    # after one AAC track.
    opts = H.VideoOptions(quality="size:700", duration=3600, max_height=720)
    assert opts.video_kbps() == 1357
    args, _ = H.get_handler("mp4").reencode_out_args(False, opts)
    assert args[args.index("-b:v") + 1] == "1357k" and "-crf" not in args
    assert "min(720,ih)" in args[args.index("-vf") + 1]
    # Length unknown: no bitrate to aim for, so the Balanced quality instead.
    assert H.VideoOptions(quality="size:700").video_kbps() == 0


def test_fit_to_size_gives_svt_av1_no_peak_limit(monkeypatch):
    # SVT-AV1 refuses -maxrate outside its CRF mode ("bad parameter"): every file failed.
    opts = H.VideoOptions(codec="av1", quality="size:700", duration=3600)
    for enc, peak in (("libsvtav1", False), ("libx264", True)):
        monkeypatch.setattr(H, "best_encoder", lambda codec="h264", prefer_hw=True, e=enc: e)
        args, _ = H.get_handler("mp4").reencode_out_args(False, opts)
        assert args[args.index("-b:v") + 1] == "1357k" and ("-maxrate" in args) == peak
