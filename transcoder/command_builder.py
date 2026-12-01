"""FFmpeg command builders for video transcoding (CRF/1-pass/2-pass), standalone audio encoding, and MP4/MKV muxing."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .hardware import HardwareDetector
from .presets import LOSSLESS_AUDIO_CODECS
from .probe import find_binary, parse_time_to_seconds


RESOLUTION_HEIGHTS: dict[str, int] = {
    "2160p": 2160,
    "1440p": 1440,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
    "360p": 360,
}

AUDIO_ONLY_FORMATS = {"mp3", "m4a", "wav", "flac"}
VALID_RATE_CONTROLS = {"crf", "abr_1pass", "cbr_1pass", "abr_2pass"}

# Extension map for standalone audio encoding formats
AUDIO_FORMAT_EXTENSIONS: dict[str, str] = {
    "mp3": "mp3",
    "m4a": "m4a",
    "opus": "opus",
    "ogg": "ogg",
    "flac": "flac",
    "alac": "m4a",
    "wav": "wav",
    "wv": "wv",
}


def _opt_float(val: Any) -> float | None:
    if val is None or str(val).strip() == "":
        return None
    return float(val)


def _opt_int(val: Any) -> int | None:
    if val is None or str(val).strip() == "":
        return None
    return int(val)


def _parse_bitrate_kbps(value: str | int | float | None) -> int | None:
    """Parse bitrate string like '4000k', '6M', '4.5m', or '4000' into integer kbps."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text.endswith("kbps"):
        text = text[:-3]
    elif text.endswith("mbps"):
        text = text[:-3]
    try:
        if text.endswith("m"):
            kbps = int(round(float(text[:-1]) * 1000))
        elif text.endswith("k"):
            kbps = int(round(float(text[:-1])))
        else:
            val = float(text)
            kbps = int(round(val / 1000.0)) if val > 100000 else int(round(val))
    except ValueError as exc:
        raise ValueError(f"无效的码率格式: {value}（示例：4000k 或 6M）") from exc
    if kbps < 50:
        raise ValueError(f"目标码率过低 ({kbps} kbps)，请至少设置为 50k。")
    return kbps


def _parse_audio_bitrate_kbps(bitrate: str, audio_codec: str) -> int:
    if audio_codec == "none":
        return 0
    if audio_codec in ("flac", "alac"):
        return 900
    if audio_codec == "pcm_s16le":
        return 1411
    if audio_codec == "pcm_s24le":
        return 2116
    text = (bitrate or "").strip().lower()
    if text.endswith("k"):
        try:
            return max(32, int(float(text[:-1])))
        except ValueError:
            return 128
    if text.endswith("m"):
        try:
            return max(32, int(float(text[:-1]) * 1000))
        except ValueError:
            return 128
    try:
        val = int(float(text))
        return val // 1000 if val > 10000 else max(32, val)
    except ValueError:
        return 128


def compute_target_video_bitrate_kbps(
    target_size_mb: float,
    duration_seconds: float,
    audio_bitrate_kbps: int,
) -> int:
    """Calculate target video bitrate (kbps) to fit within target_size_mb."""
    if duration_seconds <= 0:
        raise ValueError("无法计算目标体积码率：视频时长未知。")
    if target_size_mb <= 0:
        raise ValueError("目标文件大小必须大于 0 MB。")

    total_kbits = target_size_mb * 1024 * 8 * 0.97
    total_kbps = total_kbits / duration_seconds
    video_kbps = int(total_kbps - audio_bitrate_kbps)
    return max(100, video_kbps)


def _escape_ffmpeg_filter_path(path_str: str) -> str:
    """Escape a file path for FFmpeg's subtitles filter (macOS & Windows safe)."""
    normalized = str(Path(path_str).resolve()).replace("\\", "/")
    normalized = normalized.replace(":", r"\:")
    normalized = normalized.replace("'", r"\'")
    normalized = normalized.replace("[", r"\[")
    normalized = normalized.replace("]", r"\]")
    normalized = normalized.replace(",", r"\,")
    return normalized


def _map_crf_to_videotoolbox_q(crf: int) -> int:
    clamped = max(0, min(51, crf))
    return max(25, min(95, int(round(100 - clamped * 1.55))))


def _map_preset_to_nvenc(preset: str) -> str:
    mapping = {
        "ultrafast": "p1",
        "superfast": "p2",
        "veryfast": "p2",
        "faster": "p3",
        "fast": "p3",
        "medium": "p4",
        "slow": "p5",
        "slower": "p6",
        "veryslow": "p7",
    }
    return mapping.get(preset, "p4")


def _compute_effective_duration(
    start_sec: float | None,
    end_sec: float | None,
    source_duration: float,
) -> float:
    if start_sec is not None and end_sec is not None:
        return max(0.1, end_sec - start_sec)
    if start_sec is not None and source_duration > 0:
        return max(0.1, source_duration - start_sec)
    if end_sec is not None:
        return max(0.1, min(end_sec, source_duration) if source_duration > 0 else end_sec)
    return source_duration


def _append_video_audio_codec_args(
    cmd: list[str],
    audio_codec: str,
    audio_bitrate: str,
    output_format: str,
) -> None:
    """Append FFmpeg audio codec flags for video transcoding, validating container compatibility."""
    if output_format == "mp4" and audio_codec in ("pcm_s16le", "pcm_s24le"):
        raise ValueError(
            "MP4 容器不支持未压缩 PCM 音频，请改用 ALAC / FLAC 无损音频，或将输出格式切换为 MKV / MOV。"
        )

    if audio_codec == "none":
        cmd.append("-an")
    elif audio_codec == "copy":
        cmd.extend(["-c:a", "copy"])
    elif audio_codec == "opus":
        cmd.extend(["-c:a", "libopus", "-b:a", audio_bitrate or "128k"])
    elif audio_codec == "mp3":
        cmd.extend(["-c:a", "libmp3lame", "-b:a", audio_bitrate or "192k"])
    elif audio_codec == "flac":
        cmd.extend(["-c:a", "flac"])
    elif audio_codec == "alac":
        cmd.extend(["-c:a", "alac"])
    elif audio_codec == "pcm_s16le":
        cmd.extend(["-c:a", "pcm_s16le"])
    elif audio_codec == "pcm_s24le":
        cmd.extend(["-c:a", "pcm_s24le"])
    else:
        cmd.extend(["-c:a", "aac", "-b:a", audio_bitrate or "192k"])


@dataclass
class TranscodeOptions:
    output_format: str = "mp4"
    video_codec: str = "h264"
    rate_control: str = "crf"  # crf | abr_1pass | cbr_1pass | abr_2pass
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    resolution: str = "original"
    fps: float | None = None
    crf: int = 23
    video_bitrate: str = ""
    video_maxrate: str = ""
    video_bufsize: str = ""
    encoder_preset: str = "medium"
    hw_accel: str = "auto"

    start_time: str = ""
    end_time: str = ""
    subtitle_path: str = ""
    subtitle_stream_index: int | None = None
    target_size_mb: float | None = None
    extra_args: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TranscodeOptions":
        rc = str(data.get("rate_control") or "crf").lower().strip()
        if rc not in VALID_RATE_CONTROLS:
            rc = "crf"
        return cls(
            output_format=str(data.get("output_format") or "mp4").lower().strip(),
            video_codec=str(data.get("video_codec") or "h264").lower().strip(),
            rate_control=rc,
            audio_codec=str(data.get("audio_codec") or "aac").lower().strip(),
            audio_bitrate=str(data.get("audio_bitrate") or "192k").strip(),
            resolution=str(data.get("resolution") or "original").lower().strip(),
            fps=_opt_float(data.get("fps")),
            crf=int(data.get("crf") if data.get("crf") not in (None, "") else 23),
            video_bitrate=str(data.get("video_bitrate") or "").strip(),
            video_maxrate=str(data.get("video_maxrate") or "").strip(),
            video_bufsize=str(data.get("video_bufsize") or "").strip(),
            encoder_preset=str(data.get("encoder_preset") or "medium").lower().strip(),
            hw_accel=str(data.get("hw_accel") or "auto").lower().strip(),
            start_time=str(data.get("start_time") or "").strip(),
            end_time=str(data.get("end_time") or "").strip(),
            subtitle_path=str(data.get("subtitle_path") or "").strip(),
            subtitle_stream_index=_opt_int(data.get("subtitle_stream_index")),
            target_size_mb=_opt_float(data.get("target_size_mb")),
        )


def _append_rate_control_args(
    cmd: list[str],
    rate_control: str,
    encoder_name: str,
    resolved_backend: str,
    options: TranscodeOptions,
    target_v_kbps: int | None,
    pass_num: int | None = None,
    passlog_prefix: str | None = None,
) -> None:
    """Append rate control & pass flags for CPU and hardware encoders."""
    if rate_control == "crf":
        if resolved_backend == "videotoolbox":
            q_val = _map_crf_to_videotoolbox_q(options.crf)
            cmd.extend(["-q:v", str(q_val)])
        elif resolved_backend == "nvenc":
            cmd.extend([
                "-rc", "vbr",
                "-cq", str(options.crf),
                "-b:v", "0",
                "-preset", _map_preset_to_nvenc(options.encoder_preset),
            ])
        elif resolved_backend == "qsv":
            cmd.extend(["-global_quality", str(options.crf)])
        elif resolved_backend == "amf":
            cmd.extend(["-rc", "cqp", "-qp_i", str(options.crf), "-qp_p", str(options.crf)])
        else:
            if encoder_name in ("libx264", "libx265"):
                cmd.extend(["-crf", str(options.crf), "-preset", options.encoder_preset])
            elif encoder_name == "libvpx-vp9":
                cmd.extend(["-crf", str(options.crf), "-b:v", "0", "-row-mt", "1"])
            elif encoder_name == "libsvtav1":
                cmd.extend(["-crf", str(options.crf), "-preset", "6"])
            else:
                cmd.extend(["-crf", str(options.crf)])
        return

    assert target_v_kbps is not None
    bitrate_str = f"{target_v_kbps}k"
    custom_maxrate = _parse_bitrate_kbps(options.video_maxrate)
    custom_bufsize = _parse_bitrate_kbps(options.video_bufsize)

    if rate_control == "cbr_1pass":
        buf_kbps = custom_bufsize or (target_v_kbps * 2)
        cmd.extend([
            "-b:v", bitrate_str,
            "-minrate", bitrate_str,
            "-maxrate", bitrate_str,
            "-bufsize", f"{buf_kbps}k",
        ])
        if resolved_backend == "videotoolbox":
            cmd.extend(["-constant_bit_rate", "1"])
        elif resolved_backend == "nvenc":
            cmd.extend(["-rc", "cbr", "-cbr", "true", "-preset", _map_preset_to_nvenc(options.encoder_preset)])
        elif resolved_backend == "amf":
            cmd.extend(["-rc", "cbr"])
        elif resolved_backend == "qsv":
            pass
        else:
            if encoder_name == "libx264":
                cmd.extend(["-preset", options.encoder_preset, "-x264-params", "nal-hrd=cbr:force-cfr=1"])
            elif encoder_name == "libx265":
                cmd.extend([
                    "-preset", options.encoder_preset,
                    "-x265-params", f"vbv-maxrate={target_v_kbps}:vbv-bufsize={buf_kbps}:strict-cbr=1",
                ])
            elif encoder_name == "libvpx-vp9":
                cmd.extend(["-row-mt", "1"])
            elif encoder_name == "libsvtav1":
                cmd.extend(["-preset", "6", "-svtav1-params", "rc=2"])
        return

    # 1-pass ABR or 2-pass ABR
    cmd.extend(["-b:v", bitrate_str])
    if custom_maxrate:
        cmd.extend(["-maxrate", f"{custom_maxrate}k"])
    elif options.target_size_mb and rate_control == "abr_1pass":
        cmd.extend(["-maxrate", f"{int(target_v_kbps * 1.4)}k"])

    if custom_bufsize:
        cmd.extend(["-bufsize", f"{custom_bufsize}k"])
    elif custom_maxrate or (options.target_size_mb and rate_control == "abr_1pass"):
        cmd.extend(["-bufsize", f"{int(target_v_kbps * 2.0)}k"])

    if resolved_backend == "nvenc":
        cmd.extend(["-rc", "vbr", "-preset", _map_preset_to_nvenc(options.encoder_preset)])
    elif resolved_backend == "amf":
        cmd.extend(["-rc", "vbr_peak"])
    elif resolved_backend == "cpu":
        if encoder_name == "libx264":
            cmd.extend(["-preset", options.encoder_preset])
        elif encoder_name == "libx265":
            cmd.extend(["-preset", options.encoder_preset])
        elif encoder_name == "libvpx-vp9":
            cmd.extend(["-row-mt", "1"])
        elif encoder_name == "libsvtav1":
            cmd.extend(["-preset", "6"])

    # Two-pass statistics arguments
    if rate_control == "abr_2pass" and pass_num in (1, 2):
        log_prefix = passlog_prefix or "ffmpeg2pass"
        if encoder_name == "libx265":
            stats_file = f"{log_prefix}.log"
            cmd.extend(["-x265-stats", stats_file, "-x265-params", f"pass={pass_num}"])
        else:
            cmd.extend(["-pass", str(pass_num), "-passlogfile", log_prefix])


def build_ffmpeg_commands(
    input_path: str | Path,
    output_path: str | Path,
    options: TranscodeOptions,
    detector: HardwareDetector,
    media_info: dict[str, Any] | None = None,
    include_progress: bool = True,
    passlog_prefix: str | Path | None = None,
) -> tuple[list[list[str]], dict[str, Any]]:
    """Build 1 or 2 FFmpeg commands (2 commands for 2-pass ABR) and metadata summary."""
    ffmpeg = find_binary("ffmpeg")
    in_path = str(Path(input_path).expanduser().resolve())
    out_path = str(Path(output_path).expanduser().resolve())

    fmt = options.output_format
    start_sec = parse_time_to_seconds(options.start_time)
    end_sec = parse_time_to_seconds(options.end_time)
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        raise ValueError("结束时间必须大于开始时间。")

    source_duration = float((media_info or {}).get("duration") or 0.0)
    effective_duration = _compute_effective_duration(start_sec, end_sec, source_duration)

    def _base_input_cmd() -> list[str]:
        base: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "warning"]
        if include_progress:
            base.extend(["-progress", "pipe:1", "-nostats"])
        has_sub = bool(options.subtitle_path) or options.subtitle_stream_index is not None
        if start_sec is not None and not has_sub:
            base.extend(["-ss", f"{start_sec:.3f}"])
        base.extend(["-i", in_path])
        if start_sec is not None and has_sub:
            base.extend(["-ss", f"{start_sec:.3f}"])
        if end_sec is not None:
            duration_trim = end_sec - (start_sec or 0.0)
            base.extend(["-t", f"{duration_trim:.3f}"])
        return base

    meta: dict[str, Any] = {
        "effective_duration": round(effective_duration, 3),
        "resolved_encoder": None,
        "resolved_backend": "cpu",
        "is_hardware": False,
        "rate_control": options.rate_control,
        "two_pass": False,
        "total_passes": 1,
        "two_pass_cpu_fallback": False,
        "target_video_bitrate_kbps": None,
        "audio_lossless": False,
    }

    if fmt in AUDIO_ONLY_FORMATS:
        cmd = _base_input_cmd()
        cmd.append("-vn")
        if fmt == "mp3":
            cmd.extend(["-c:a", "libmp3lame", "-b:a", options.audio_bitrate or "320k"])
        elif fmt == "m4a":
            cmd.extend(["-c:a", "aac", "-b:a", options.audio_bitrate or "192k"])
        elif fmt == "wav":
            cmd.extend(["-c:a", "pcm_s16le"])
            meta["audio_lossless"] = True
        elif fmt == "flac":
            cmd.extend(["-c:a", "flac"])
            meta["audio_lossless"] = True
        cmd.append(out_path)
        meta["resolved_encoder"] = fmt
        return [cmd], meta

    if fmt == "gif":
        cmd = _base_input_cmd()
        fps = options.fps or 15
        height = RESOLUTION_HEIGHTS.get(options.resolution)
        scale_part = f"scale=-2:{height}:flags=lanczos" if height else "scale=iw:ih:flags=lanczos"
        vf_parts = [f"fps={fps}", scale_part]
        if options.subtitle_path:
            vf_parts.append(f"subtitles='{_escape_ffmpeg_filter_path(options.subtitle_path)}'")
        elif options.subtitle_stream_index is not None:
            vf_parts.append(
                f"subtitles='{_escape_ffmpeg_filter_path(in_path)}':si={options.subtitle_stream_index}"
            )
        chain = ",".join(vf_parts)
        filter_complex = (
            f"[0:v]{chain},split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer"
        )
        cmd.extend(["-filter_complex", filter_complex, "-loop", "0", out_path])
        meta["resolved_encoder"] = "gif"
        return [cmd], meta

    codec = options.video_codec
    if fmt == "webm" and codec not in ("vp9", "av1"):
        codec = "vp9"

    audio_codec = options.audio_codec
    if fmt == "webm" and audio_codec not in ("opus", "none"):
        audio_codec = "opus"
    meta["audio_lossless"] = audio_codec in LOSSLESS_AUDIO_CODECS

    # Determine effective rate control mode (preserve backward compatibility when target_size_mb/video_bitrate set in crf)
    effective_rc = options.rate_control
    if effective_rc == "crf" and (
        (options.target_size_mb is not None and options.target_size_mb > 0) or options.video_bitrate
    ):
        effective_rc = "abr_1pass"

    target_v_kbps: int | None = None
    if options.target_size_mb is not None and options.target_size_mb > 0:
        a_kbps = _parse_audio_bitrate_kbps(options.audio_bitrate, audio_codec)
        target_v_kbps = compute_target_video_bitrate_kbps(
            options.target_size_mb, effective_duration, a_kbps
        )
    elif options.video_bitrate:
        target_v_kbps = _parse_bitrate_kbps(options.video_bitrate)

    if effective_rc in ("abr_1pass", "cbr_1pass", "abr_2pass") and target_v_kbps is None:
        raise ValueError("ABR / CBR 码率模式请填写目标视频码率（如 4000k 或 6M），或设置目标文件大小（MB）。")

    meta["rate_control"] = effective_rc
    meta["target_video_bitrate_kbps"] = target_v_kbps

    is_two_pass = effective_rc == "abr_2pass"
    if is_two_pass:
        encoder_name, resolved_backend, is_hw = detector.resolve_encoder(codec, "cpu")
        meta["two_pass"] = True
        meta["total_passes"] = 2
        meta["two_pass_cpu_fallback"] = options.hw_accel != "cpu"
    else:
        encoder_name, resolved_backend, is_hw = detector.resolve_encoder(codec, options.hw_accel)

    meta["resolved_encoder"] = encoder_name
    meta["resolved_backend"] = resolved_backend
    meta["is_hardware"] = is_hw

    vf_filters: list[str] = []
    target_height = RESOLUTION_HEIGHTS.get(options.resolution)
    if target_height:
        vf_filters.append(f"scale=-2:'min({target_height},ih)'")
    else:
        vf_filters.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")

    if options.subtitle_path:
        sub_file = Path(options.subtitle_path).expanduser().resolve()
        if not sub_file.exists():
            raise FileNotFoundError(f"字幕文件不存在: {sub_file}")
        vf_filters.append(f"subtitles='{_escape_ffmpeg_filter_path(str(sub_file))}'")
    elif options.subtitle_stream_index is not None:
        vf_filters.append(
            f"subtitles='{_escape_ffmpeg_filter_path(in_path)}':si={options.subtitle_stream_index}"
        )

    def _build_video_pass(pass_num: int | None) -> list[str]:
        cmd = _base_input_cmd()
        if vf_filters:
            cmd.extend(["-vf", ",".join(vf_filters)])
        if options.fps:
            cmd.extend(["-r", str(options.fps)])
        cmd.extend(["-c:v", encoder_name])

        _append_rate_control_args(
            cmd=cmd,
            rate_control=effective_rc,
            encoder_name=encoder_name,
            resolved_backend=resolved_backend,
            options=options,
            target_v_kbps=target_v_kbps,
            pass_num=pass_num,
            passlog_prefix=str(passlog_prefix) if passlog_prefix else None,
        )

        cmd.extend(["-pix_fmt", "yuv420p"])

        if pass_num == 1:
            cmd.extend(["-an", "-f", "null", os.devnull])
            return cmd

        if codec == "h265" and fmt in ("mp4", "mov"):
            cmd.extend(["-tag:v", "hvc1"])
        if fmt in ("mp4", "mov"):
            cmd.extend(["-movflags", "+faststart"])

        _append_video_audio_codec_args(cmd, audio_codec, options.audio_bitrate, fmt)

        if options.extra_args:
            cmd.extend(options.extra_args)

        cmd.append(out_path)
        return cmd

    if is_two_pass:
        # Validate audio compatibility upfront before running pass 1
        _validate_tmp: list[str] = []
        _append_video_audio_codec_args(_validate_tmp, audio_codec, options.audio_bitrate, fmt)
        return [_build_video_pass(1), _build_video_pass(2)], meta

    return [_build_video_pass(None)], meta


def build_ffmpeg_command(
    input_path: str | Path,
    output_path: str | Path,
    options: TranscodeOptions,
    detector: HardwareDetector,
    media_info: dict[str, Any] | None = None,
    include_progress: bool = True,
) -> tuple[list[str], dict[str, Any]]:
    """Backward-compatible wrapper returning the final (or only) FFmpeg command."""
    cmds, meta = build_ffmpeg_commands(
        input_path,
        output_path,
        options,
        detector,
        media_info=media_info,
        include_progress=include_progress,
    )
    return cmds[-1], meta


# ---------------------------------------------------------------------------
# Standalone Audio Transcoding Builder
# ---------------------------------------------------------------------------
@dataclass
class AudioEncodeOptions:
    output_format: str = "flac"  # mp3 | m4a | opus | ogg | flac | alac | wav | wv
    audio_bitrate: str = "320k"
    mp3_vbr_quality: int | None = None  # 0 (best) .. 9 (smallest)
    flac_compression_level: int = 5  # 0..8
    wav_bit_depth: int = 16  # 16 | 24
    sample_rate: int | None = None
    channels: int | None = None
    audio_stream_index: int | None = None
    normalize: str = "none"  # none | loudnorm | gain
    gain_db: float = 0.0
    start_time: str = ""
    end_time: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AudioEncodeOptions":
        fmt = str(data.get("output_format") or "flac").lower().strip()
        if fmt not in AUDIO_FORMAT_EXTENSIONS:
            fmt = "flac"
        flac_lvl = _opt_int(data.get("flac_compression_level"))
        wav_bits = _opt_int(data.get("wav_bit_depth"))
        norm = str(data.get("normalize") or "none").lower().strip()
        if norm not in ("none", "loudnorm", "gain"):
            norm = "none"
        return cls(
            output_format=fmt,
            audio_bitrate=str(data.get("audio_bitrate") or "320k").strip(),
            mp3_vbr_quality=_opt_int(data.get("mp3_vbr_quality")),
            flac_compression_level=max(0, min(8, flac_lvl if flac_lvl is not None else 5)),
            wav_bit_depth=24 if wav_bits == 24 else 16,
            sample_rate=_opt_int(data.get("sample_rate")),
            channels=_opt_int(data.get("channels")),
            audio_stream_index=_opt_int(data.get("audio_stream_index")),
            normalize=norm,
            gain_db=float(data.get("gain_db") or 0.0),
            start_time=str(data.get("start_time") or "").strip(),
            end_time=str(data.get("end_time") or "").strip(),
        )

    @property
    def file_extension(self) -> str:
        return AUDIO_FORMAT_EXTENSIONS.get(self.output_format, self.output_format)


def build_audio_command(
    input_path: str | Path,
    output_path: str | Path,
    options: AudioEncodeOptions,
    media_info: dict[str, Any] | None = None,
    include_progress: bool = True,
) -> tuple[list[str], dict[str, Any]]:
    """Build an FFmpeg command for standalone audio transcoding/extraction."""
    ffmpeg = find_binary("ffmpeg")
    in_path = str(Path(input_path).expanduser().resolve())
    out_path = str(Path(output_path).expanduser().resolve())

    start_sec = parse_time_to_seconds(options.start_time)
    end_sec = parse_time_to_seconds(options.end_time)
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        raise ValueError("结束时间必须大于开始时间。")

    source_duration = float((media_info or {}).get("duration") or 0.0)
    effective_duration = _compute_effective_duration(start_sec, end_sec, source_duration)

    cmd: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "warning"]
    if include_progress:
        cmd.extend(["-progress", "pipe:1", "-nostats"])

    if start_sec is not None:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    cmd.extend(["-i", in_path])
    if end_sec is not None:
        cmd.extend(["-t", f"{end_sec - (start_sec or 0.0):.3f}"])

    cmd.append("-vn")
    if options.audio_stream_index is not None:
        cmd.extend(["-map", f"0:a:{options.audio_stream_index}"])
    else:
        cmd.extend(["-map", "0:a:0"])
    cmd.extend(["-map_metadata", "0"])

    af_filters: list[str] = []
    if options.normalize == "loudnorm":
        af_filters.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    elif options.normalize == "gain" and abs(options.gain_db) > 0.001:
        af_filters.append(f"volume={options.gain_db:.1f}dB")
    if af_filters:
        cmd.extend(["-af", ",".join(af_filters)])

    if options.sample_rate:
        cmd.extend(["-ar", str(options.sample_rate)])
    if options.channels:
        cmd.extend(["-ac", str(options.channels)])

    fmt = options.output_format
    lossless = fmt in ("flac", "alac", "wav", "wv")
    resolved_encoder = fmt

    if fmt == "mp3":
        resolved_encoder = "libmp3lame"
        cmd.extend(["-c:a", "libmp3lame"])
        if options.mp3_vbr_quality is not None:
            vbr_q = max(0, min(9, options.mp3_vbr_quality))
            cmd.extend(["-q:a", str(vbr_q)])
        else:
            cmd.extend(["-b:a", options.audio_bitrate or "320k"])
    elif fmt == "m4a":
        resolved_encoder = "aac"
        cmd.extend(["-c:a", "aac", "-b:a", options.audio_bitrate or "192k", "-movflags", "+faststart"])
    elif fmt == "opus":
        resolved_encoder = "libopus"
        cmd.extend(["-c:a", "libopus", "-b:a", options.audio_bitrate or "128k"])
    elif fmt == "ogg":
        resolved_encoder = "libvorbis"
        cmd.extend(["-c:a", "libvorbis", "-b:a", options.audio_bitrate or "192k"])
    elif fmt == "flac":
        resolved_encoder = "flac"
        cmd.extend(["-c:a", "flac", "-compression_level", str(options.flac_compression_level)])
    elif fmt == "alac":
        resolved_encoder = "alac"
        cmd.extend(["-c:a", "alac", "-movflags", "+faststart"])
    elif fmt == "wav":
        resolved_encoder = "pcm_s24le" if options.wav_bit_depth == 24 else "pcm_s16le"
        cmd.extend(["-c:a", resolved_encoder])
    elif fmt == "wv":
        resolved_encoder = "wavpack"
        cmd.extend(["-c:a", "wavpack"])

    cmd.append(out_path)
    meta: dict[str, Any] = {
        "effective_duration": round(effective_duration, 3),
        "resolved_encoder": resolved_encoder,
        "resolved_backend": "cpu",
        "is_hardware": False,
        "audio_lossless": lossless,
        "total_passes": 1,
    }
    return cmd, meta


# ---------------------------------------------------------------------------
# Video Muxing (MP4 / MKV) Builder
# ---------------------------------------------------------------------------
@dataclass
class MuxTrack:
    path: str
    language: str = ""
    title: str = ""
    default: bool = False
    delay_ms: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MuxTrack":
        return cls(
            path=str(data.get("path") or "").strip(),
            language=str(data.get("language") or "").strip(),
            title=str(data.get("title") or "").strip(),
            default=bool(data.get("default", False)),
            delay_ms=int(data.get("delay_ms") or 0),
        )


@dataclass
class MuxOptions:
    video_path: str = ""
    output_format: str = "mkv"  # mp4 | mkv
    output_name: str = ""
    keep_video_audio: bool = False
    keep_video_subtitles: bool = False
    audio_mode: str = "copy"  # copy | aac | flac | alac | opus
    audio_bitrate: str = "192k"
    shortest: bool = False
    audio_tracks: list[MuxTrack] = field(default_factory=list)
    subtitle_tracks: list[MuxTrack] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MuxOptions":
        fmt = str(data.get("output_format") or "mkv").lower().strip()
        if fmt not in ("mp4", "mkv"):
            fmt = "mkv"
        audio_mode = str(data.get("audio_mode") or "copy").lower().strip()
        if audio_mode not in ("copy", "aac", "flac", "alac", "opus"):
            audio_mode = "copy"
        return cls(
            video_path=str(data.get("video_path") or "").strip(),
            output_format=fmt,
            output_name=str(data.get("output_name") or "").strip(),
            keep_video_audio=bool(data.get("keep_video_audio", False)),
            keep_video_subtitles=bool(data.get("keep_video_subtitles", False)),
            audio_mode=audio_mode,
            audio_bitrate=str(data.get("audio_bitrate") or "192k").strip(),
            shortest=bool(data.get("shortest", False)),
            audio_tracks=[MuxTrack.from_dict(t) for t in (data.get("audio_tracks") or []) if t.get("path")],
            subtitle_tracks=[MuxTrack.from_dict(t) for t in (data.get("subtitle_tracks") or []) if t.get("path")],
        )


def build_mux_command(
    options: MuxOptions,
    output_path: str | Path,
    video_media_info: dict[str, Any] | None = None,
    include_progress: bool = True,
    validate_files: bool = True,
) -> tuple[list[str], dict[str, Any]]:
    """Build an FFmpeg command to mux video + external audio + external subtitles into MP4 or MKV."""
    if not options.video_path:
        raise ValueError("请先选择一个主视频文件。")

    video_file = Path(options.video_path).expanduser().resolve()
    if validate_files and not video_file.is_file():
        raise FileNotFoundError(f"主视频文件不存在: {video_file}")

    fmt = options.output_format
    if fmt not in ("mp4", "mkv"):
        raise ValueError("封装输出格式仅支持 MP4 或 MKV。")

    # Container-specific validations
    if fmt == "mp4":
        for sub in options.subtitle_tracks:
            if Path(sub.path).suffix.lower() == ".sup":
                raise ValueError("MP4 容器不支持 PGS 图形字幕 (.sup)，请将封装格式切换为 MKV。")
        if options.audio_mode == "copy":
            for aud in options.audio_tracks:
                if Path(aud.path).suffix.lower() in (".wav", ".aiff", ".aif"):
                    raise ValueError(
                        f"MP4 容器不支持直接流复制 WAV/PCM 音频 ({Path(aud.path).name})，"
                        "请将封装格式切换为 MKV，或在音频模式中选择重编码为 ALAC / FLAC / AAC。"
                    )
        if options.audio_mode == "opus":
            raise ValueError("MP4 封装建议音频模式使用 Copy / AAC / ALAC / FLAC；Opus 推荐使用 MKV。")

    ffmpeg = find_binary("ffmpeg")
    out_path = str(Path(output_path).expanduser().resolve())

    cmd: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "warning"]
    if include_progress:
        cmd.extend(["-progress", "pipe:1", "-nostats"])

    # Input 0: main video
    cmd.extend(["-i", str(video_file)])

    audio_input_indices: list[tuple[int, MuxTrack]] = []
    next_idx = 1
    for tr in options.audio_tracks:
        p = Path(tr.path).expanduser().resolve()
        if validate_files and not p.is_file():
            raise FileNotFoundError(f"外挂音频文件不存在: {p}")
        if tr.delay_ms:
            cmd.extend(["-itsoffset", f"{tr.delay_ms / 1000.0:.3f}"])
        cmd.extend(["-i", str(p)])
        audio_input_indices.append((next_idx, tr))
        next_idx += 1

    sub_input_indices: list[tuple[int, MuxTrack]] = []
    for tr in options.subtitle_tracks:
        p = Path(tr.path).expanduser().resolve()
        if validate_files and not p.is_file():
            raise FileNotFoundError(f"外挂字幕文件不存在: {p}")
        cmd.extend(["-i", str(p)])
        sub_input_indices.append((next_idx, tr))
        next_idx += 1

    # Stream mapping
    cmd.extend(["-map", "0:v:0"])

    internal_audio_count = len((video_media_info or {}).get("audio") or []) if options.keep_video_audio else 0
    if options.keep_video_audio:
        cmd.extend(["-map", "0:a?"])
    for in_idx, _ in audio_input_indices:
        cmd.extend(["-map", f"{in_idx}:a:0"])

    internal_sub_count = len((video_media_info or {}).get("subtitles") or []) if options.keep_video_subtitles else 0
    if options.keep_video_subtitles:
        cmd.extend(["-map", "0:s?"])
    for in_idx, _ in sub_input_indices:
        cmd.extend(["-map", f"{in_idx}:0"])

    # Codecs
    cmd.extend(["-c:v", "copy"])

    has_any_audio = options.keep_video_audio or len(audio_input_indices) > 0
    if has_any_audio:
        if options.audio_mode == "copy":
            cmd.extend(["-c:a", "copy"])
        elif options.audio_mode == "aac":
            cmd.extend(["-c:a", "aac", "-b:a", options.audio_bitrate or "192k"])
        elif options.audio_mode == "flac":
            cmd.extend(["-c:a", "flac"])
        elif options.audio_mode == "alac":
            cmd.extend(["-c:a", "alac"])
        elif options.audio_mode == "opus":
            cmd.extend(["-c:a", "libopus", "-b:a", options.audio_bitrate or "128k"])

    has_any_sub = options.keep_video_subtitles or len(sub_input_indices) > 0
    if has_any_sub:
        if fmt == "mp4":
            cmd.extend(["-c:s", "mov_text"])
        else:
            cmd.extend(["-c:s", "copy"])

    # Audio track metadata & default disposition
    has_explicit_default_audio = any(tr.default for _, tr in audio_input_indices)
    if has_explicit_default_audio and internal_audio_count > 0:
        for i in range(internal_audio_count):
            cmd.extend([f"-disposition:a:{i}", "0"])

    for offset, (_, tr) in enumerate(audio_input_indices):
        out_a_idx = internal_audio_count + offset
        if tr.language:
            cmd.extend([f"-metadata:s:a:{out_a_idx}", f"language={tr.language}"])
        if tr.title:
            cmd.extend([f"-metadata:s:a:{out_a_idx}", f"title={tr.title}"])
        if has_explicit_default_audio:
            cmd.extend([f"-disposition:a:{out_a_idx}", "default" if tr.default else "0"])

    # Subtitle track metadata & default disposition
    has_explicit_default_sub = any(tr.default for _, tr in sub_input_indices)
    if has_explicit_default_sub and internal_sub_count > 0:
        for i in range(internal_sub_count):
            cmd.extend([f"-disposition:s:{i}", "0"])

    for offset, (_, tr) in enumerate(sub_input_indices):
        out_s_idx = internal_sub_count + offset
        if tr.language:
            cmd.extend([f"-metadata:s:s:{out_s_idx}", f"language={tr.language}"])
        if tr.title:
            cmd.extend([f"-metadata:s:s:{out_s_idx}", f"title={tr.title}"])
        if has_explicit_default_sub:
            cmd.extend([f"-disposition:s:{out_s_idx}", "default" if tr.default else "0"])

    # Container optimizations
    video_codec_name = str(((video_media_info or {}).get("video") or {}).get("codec") or "").lower()
    if fmt == "mp4":
        if video_codec_name in ("hevc", "h265"):
            cmd.extend(["-tag:v", "hvc1"])
        cmd.extend(["-movflags", "+faststart"])

    if options.shortest:
        cmd.append("-shortest")

    cmd.append(out_path)

    source_duration = float((video_media_info or {}).get("duration") or 0.0)
    meta: dict[str, Any] = {
        "effective_duration": round(source_duration, 3),
        "resolved_encoder": f"remux ({fmt.upper()})",
        "resolved_backend": "copy",
        "is_hardware": False,
        "total_passes": 1,
        "subtitle_codec": "mov_text" if (has_any_sub and fmt == "mp4") else ("copy" if has_any_sub else None),
    }
    return cmd, meta
