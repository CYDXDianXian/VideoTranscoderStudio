"""Built-in transcoding presets, formats, and codec metadata."""

from __future__ import annotations

from typing import Any


FORMATS: list[dict[str, Any]] = [
    {"id": "mp4", "label": "MP4 (通用视频)", "ext": ".mp4", "type": "video", "codecs": ["h264", "h265", "av1"]},
    {"id": "mkv", "label": "MKV (高兼容封装)", "ext": ".mkv", "type": "video", "codecs": ["h264", "h265", "vp9", "av1"]},
    {"id": "mov", "label": "MOV (Apple / 剪辑)", "ext": ".mov", "type": "video", "codecs": ["h264", "h265"]},
    {"id": "webm", "label": "WebM (网页视频)", "ext": ".webm", "type": "video", "codecs": ["vp9", "av1"]},
    {"id": "gif", "label": "GIF (高清动图)", "ext": ".gif", "type": "gif", "codecs": []},
    {"id": "mp3", "label": "MP3 (仅抽取音频)", "ext": ".mp3", "type": "audio", "codecs": []},
    {"id": "m4a", "label": "M4A / AAC (仅抽取音频)", "ext": ".m4a", "type": "audio", "codecs": []},
    {"id": "wav", "label": "WAV (无损音频)", "ext": ".wav", "type": "audio", "codecs": []},
    {"id": "flac", "label": "FLAC (无损压缩音频)", "ext": ".flac", "type": "audio", "codecs": []},
]

VIDEO_CODECS: list[dict[str, str]] = [
    {"id": "h264", "label": "H.264 / AVC (兼容性最好)"},
    {"id": "h265", "label": "H.265 / HEVC (高压缩比)"},
    {"id": "vp9", "label": "VP9 (WebM 推荐)"},
    {"id": "av1", "label": "AV1 (极致压缩)"},
]

AUDIO_CODECS: list[dict[str, str]] = [
    {"id": "aac", "label": "AAC (通用)"},
    {"id": "copy", "label": "Copy (直接复制音轨)"},
    {"id": "opus", "label": "Opus (WebM 推荐)"},
    {"id": "mp3", "label": "MP3"},
    {"id": "none", "label": "静音 (移除音轨)"},
]

RESOLUTIONS: list[dict[str, Any]] = [
    {"id": "original", "label": "保持原分辨率", "height": None},
    {"id": "2160p", "label": "4K (2160p)", "height": 2160},
    {"id": "1440p", "label": "2K (1440p)", "height": 1440},
    {"id": "1080p", "label": "Full HD (1080p)", "height": 1080},
    {"id": "720p", "label": "HD (720p)", "height": 720},
    {"id": "480p", "label": "SD (480p)", "height": 480},
]

PRESETS: list[dict[str, Any]] = [
    {
        "id": "web_mp4_1080p",
        "name": "通用 MP4 (1080p)",
        "description": "H.264 + AAC，支持硬件加速，适配所有设备与网页播放",
        "options": {
            "output_format": "mp4",
            "video_codec": "h264",
            "audio_codec": "aac",
            "audio_bitrate": "192k",
            "resolution": "1080p",
            "crf": 22,
            "encoder_preset": "medium",
            "hw_accel": "auto",
        },
    },
    {
        "id": "hevc_compact",
        "name": "高压缩 H.265",
        "description": "H.265/HEVC 保持清晰度的同时大幅减小文件体积",
        "options": {
            "output_format": "mp4",
            "video_codec": "h265",
            "audio_codec": "aac",
            "audio_bitrate": "160k",
            "resolution": "original",
            "crf": 25,
            "encoder_preset": "medium",
            "hw_accel": "auto",
        },
    },
    {
        "id": "webm_vp9",
        "name": "网页 WebM (VP9)",
        "description": "开源 WebM 格式，适合嵌入网页与文档",
        "options": {
            "output_format": "webm",
            "video_codec": "vp9",
            "audio_codec": "opus",
            "audio_bitrate": "128k",
            "resolution": "1080p",
            "crf": 30,
            "encoder_preset": "medium",
            "hw_accel": "cpu",
        },
    },
    {
        "id": "hd_gif",
        "name": "高清动图 GIF",
        "description": "双调色板优化（palettegen/paletteuse），色彩细腻",
        "options": {
            "output_format": "gif",
            "resolution": "480p",
            "fps": 15,
            "hw_accel": "cpu",
        },
    },
    {
        "id": "extract_mp3",
        "name": "抽取音频 MP3",
        "description": "直接从视频提取 320kbps 高音质 MP3",
        "options": {
            "output_format": "mp3",
            "audio_bitrate": "320k",
        },
    },
    {
        "id": "mobile_share",
        "name": "轻量分享 (720p)",
        "description": "适合微信/聊天分享，小体积快速传输",
        "options": {
            "output_format": "mp4",
            "video_codec": "h264",
            "audio_codec": "aac",
            "audio_bitrate": "128k",
            "resolution": "720p",
            "crf": 26,
            "encoder_preset": "fast",
            "hw_accel": "auto",
        },
    },
]


def get_presets_payload() -> dict[str, Any]:
    return {
        "formats": FORMATS,
        "video_codecs": VIDEO_CODECS,
        "audio_codecs": AUDIO_CODECS,
        "resolutions": RESOLUTIONS,
        "presets": PRESETS,
    }
