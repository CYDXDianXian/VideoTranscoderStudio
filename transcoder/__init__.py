"""Video transcoding engine powered by FFmpeg."""

from .probe import probe_media, parse_time_to_seconds
from .hardware import HardwareDetector
from .presets import PRESETS, FORMATS, VIDEO_CODECS, AUDIO_CODECS, get_presets_payload
from .command_builder import TranscodeOptions, build_ffmpeg_command, compute_target_video_bitrate_kbps

__all__ = [
    "probe_media",
    "parse_time_to_seconds",
    "HardwareDetector",
    "PRESETS",
    "FORMATS",
    "VIDEO_CODECS",
    "AUDIO_CODECS",
    "get_presets_payload",
    "TranscodeOptions",
    "build_ffmpeg_command",
    "compute_target_video_bitrate_kbps",
]
