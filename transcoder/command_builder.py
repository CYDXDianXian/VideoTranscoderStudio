"""FFmpeg command builder supporting presets, HW accel, trim, subtitles, audio extract, and target size."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .hardware import HardwareDetector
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


@dataclass
class TranscodeOptions:
    output_format: str = "mp4"
    video_codec: str = "h264"
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    resolution: str = "original"
    fps: float | None = None
    crf: int = 23
    video_bitrate: str = ""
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
        def _opt_float(val: Any) -> float | None:
            if val is None or str(val).strip() == "":
                return None
            return float(val)

        def _opt_int(val: Any) -> int | None:
            if val is None or str(val).strip() == "":
                return None
            return int(val)

        return cls(
            output_format=str(data.get("output_format") or "mp4").lower().strip(),
            video_codec=str(data.get("video_codec") or "h264").lower().strip(),
            audio_codec=str(data.get("audio_codec") or "aac").lower().strip(),
            audio_bitrate=str(data.get("audio_bitrate") or "192k").strip(),
            resolution=str(data.get("resolution") or "original").lower().strip(),
            fps=_opt_float(data.get("fps")),
            crf=int(data.get("crf") if data.get("crf") not in (None, "") else 23),
            video_bitrate=str(data.get("video_bitrate") or "").strip(),
            encoder_preset=str(data.get("encoder_preset") or "medium").lower().strip(),
            hw_accel=str(data.get("hw_accel") or "auto").lower().strip(),
            start_time=str(data.get("start_time") or "").strip(),
            end_time=str(data.get("end_time") or "").strip(),
            subtitle_path=str(data.get("subtitle_path") or "").strip(),
            subtitle_stream_index=_opt_int(data.get("subtitle_stream_index")),
            target_size_mb=_opt_float(data.get("target_size_mb")),
        )


def _parse_audio_bitrate_kbps(bitrate: str, audio_codec: str) -> int:
    if audio_codec == "none":
        return 0
    text = bitrate.strip().lower()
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


def build_ffmpeg_command(
    input_path: str | Path,
    output_path: str | Path,
    options: TranscodeOptions,
    detector: HardwareDetector,
    media_info: dict[str, Any] | None = None,
    include_progress: bool = True,
) -> tuple[list[str], dict[str, Any]]:
    """Build an FFmpeg command line and metadata summary."""
    ffmpeg = find_binary("ffmpeg")
    in_path = str(Path(input_path).expanduser().resolve())
    out_path = str(Path(output_path).expanduser().resolve())

    fmt = options.output_format
    start_sec = parse_time_to_seconds(options.start_time)
    end_sec = parse_time_to_seconds(options.end_time)
    if start_sec is not None and end_sec is not None and end_sec <= start_sec:
        raise ValueError("结束时间必须大于开始时间。")

    source_duration = float((media_info or {}).get("duration") or 0.0)
    if start_sec is not None and end_sec is not None:
        effective_duration = max(0.1, end_sec - start_sec)
    elif start_sec is not None and source_duration > 0:
        effective_duration = max(0.1, source_duration - start_sec)
    elif end_sec is not None:
        effective_duration = max(0.1, min(end_sec, source_duration) if source_duration > 0 else end_sec)
    else:
        effective_duration = source_duration

    cmd: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "warning"]
    if include_progress:
        cmd.extend(["-progress", "pipe:1", "-nostats"])

    has_subtitle_burn = bool(options.subtitle_path) or options.subtitle_stream_index is not None
    if start_sec is not None and not has_subtitle_burn:
        cmd.extend(["-ss", f"{start_sec:.3f}"])

    cmd.extend(["-i", in_path])

    if start_sec is not None and has_subtitle_burn:
        cmd.extend(["-ss", f"{start_sec:.3f}"])

    if end_sec is not None:
        duration_trim = end_sec - (start_sec or 0.0)
        cmd.extend(["-t", f"{duration_trim:.3f}"])

    meta: dict[str, Any] = {
        "effective_duration": round(effective_duration, 3),
        "resolved_encoder": None,
        "resolved_backend": "cpu",
        "is_hardware": False,
        "target_video_bitrate_kbps": None,
    }

    if fmt in AUDIO_ONLY_FORMATS:
        cmd.append("-vn")
        if fmt == "mp3":
            cmd.extend(["-c:a", "libmp3lame", "-b:a", options.audio_bitrate or "320k"])
        elif fmt == "m4a":
            cmd.extend(["-c:a", "aac", "-b:a", options.audio_bitrate or "192k"])
        elif fmt == "wav":
            cmd.extend(["-c:a", "pcm_s16le"])
        elif fmt == "flac":
            cmd.extend(["-c:a", "flac"])
        cmd.append(out_path)
        meta["resolved_encoder"] = fmt
        return cmd, meta

    if fmt == "gif":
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
        filter_complex = f"[0:v]{chain},split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer"
        cmd.extend(["-filter_complex", filter_complex, "-loop", "0", out_path])
        meta["resolved_encoder"] = "gif"
        return cmd, meta

    codec = options.video_codec
    if fmt == "webm" and codec not in ("vp9", "av1"):
        codec = "vp9"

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

    if vf_filters:
        cmd.extend(["-vf", ",".join(vf_filters)])

    if options.fps:
        cmd.extend(["-r", str(options.fps)])

    cmd.extend(["-c:v", encoder_name])

    audio_codec = options.audio_codec
    if fmt == "webm" and audio_codec not in ("opus", "none"):
        audio_codec = "opus"

    target_v_kbps: int | None = None
    if options.target_size_mb is not None and options.target_size_mb > 0:
        a_kbps = _parse_audio_bitrate_kbps(options.audio_bitrate, audio_codec)
        target_v_kbps = compute_target_video_bitrate_kbps(
            options.target_size_mb, effective_duration, a_kbps
        )
        meta["target_video_bitrate_kbps"] = target_v_kbps

    if target_v_kbps is not None:
        cmd.extend([
            "-b:v", f"{target_v_kbps}k",
            "-maxrate", f"{int(target_v_kbps * 1.4)}k",
            "-bufsize", f"{int(target_v_kbps * 2.0)}k",
        ])
    elif options.video_bitrate:
        cmd.extend(["-b:v", options.video_bitrate])
    else:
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

    cmd.extend(["-pix_fmt", "yuv420p"])
    if codec == "h265" and fmt in ("mp4", "mov"):
        cmd.extend(["-tag:v", "hvc1"])
    if fmt in ("mp4", "mov"):
        cmd.extend(["-movflags", "+faststart"])

    if audio_codec == "none":
        cmd.append("-an")
    elif audio_codec == "copy":
        cmd.extend(["-c:a", "copy"])
    elif audio_codec == "opus":
        cmd.extend(["-c:a", "libopus", "-b:a", options.audio_bitrate or "128k"])
    elif audio_codec == "mp3":
        cmd.extend(["-c:a", "libmp3lame", "-b:a", options.audio_bitrate or "192k"])
    else:
        cmd.extend(["-c:a", "aac", "-b:a", options.audio_bitrate or "192k"])

    if options.extra_args:
        cmd.extend(options.extra_args)

    cmd.append(out_path)
    return cmd, meta
