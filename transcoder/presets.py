"""Built-in transcoding presets, formats, rate control, audio encode, and mux metadata."""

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

RATE_CONTROL_MODES: list[dict[str, str]] = [
    {
        "id": "crf",
        "label": "恒定画质 (CRF / 质量等级)",
        "description": "按视觉质量自动分配码率，日常转码推荐",
    },
    {
        "id": "abr_1pass",
        "label": "1-pass ABR (单次平均码率)",
        "description": "单次编码逼近目标平均码率，速度快、支持硬件加速",
    },
    {
        "id": "cbr_1pass",
        "label": "1-pass CBR (单次恒定码率)",
        "description": "严格锁定恒定码率（minrate=maxrate），适合推流与固定带宽分发",
    },
    {
        "id": "abr_2pass",
        "label": "2-pass ABR (二次平均码率)",
        "description": "Pass 1 全局分析 + Pass 2 精准编码，同等体积下画质最优（自动使用 CPU 软编）",
    },
]

LOSSLESS_AUDIO_CODECS = {"flac", "alac", "pcm_s16le", "pcm_s24le"}

AUDIO_CODECS: list[dict[str, Any]] = [
    {"id": "aac", "label": "AAC (通用有损)", "lossless": False},
    {"id": "copy", "label": "Copy (直接复制音轨)", "lossless": False},
    {"id": "opus", "label": "Opus (高压缩 · WebM 推荐)", "lossless": False},
    {"id": "mp3", "label": "MP3 (传统有损)", "lossless": False},
    {"id": "flac", "label": "FLAC (无损压缩 · MKV / MP4)", "lossless": True},
    {"id": "alac", "label": "ALAC (Apple 无损 · MP4 / MOV / MKV)", "lossless": True},
    {"id": "pcm_s16le", "label": "PCM 16-bit (无压缩无损 · MKV / MOV)", "lossless": True},
    {"id": "pcm_s24le", "label": "PCM 24-bit (母带无损 · MKV / MOV)", "lossless": True},
    {"id": "none", "label": "静音 (移除音轨)", "lossless": False},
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
            "rate_control": "crf",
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
            "rate_control": "crf",
            "audio_codec": "aac",
            "audio_bitrate": "160k",
            "resolution": "original",
            "crf": 25,
            "encoder_preset": "medium",
            "hw_accel": "auto",
        },
    },
    {
        "id": "two_pass_archive",
        "name": "2-pass 精准控码",
        "description": "H.264 二次平均码率（4000k）+ FLAC 无损音频，MKV 高质归档",
        "options": {
            "output_format": "mkv",
            "video_codec": "h264",
            "rate_control": "abr_2pass",
            "video_bitrate": "4000k",
            "audio_codec": "flac",
            "resolution": "original",
            "encoder_preset": "slow",
            "hw_accel": "cpu",
        },
    },
    {
        "id": "webm_vp9",
        "name": "网页 WebM (VP9)",
        "description": "开源 WebM 格式，适合嵌入网页与文档",
        "options": {
            "output_format": "webm",
            "video_codec": "vp9",
            "rate_control": "crf",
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
        "id": "mobile_share",
        "name": "轻量分享 (720p)",
        "description": "适合微信/聊天分享，小体积快速传输",
        "options": {
            "output_format": "mp4",
            "video_codec": "h264",
            "rate_control": "crf",
            "audio_codec": "aac",
            "audio_bitrate": "128k",
            "resolution": "720p",
            "crf": 26,
            "encoder_preset": "fast",
            "hw_accel": "auto",
        },
    },
]

# ---------------------------------------------------------------------------
# Standalone Audio Encoding Catalog
# ---------------------------------------------------------------------------
AUDIO_ENCODE_FORMATS: list[dict[str, Any]] = [
    {"id": "mp3", "label": "MP3 (通用有损)", "ext": ".mp3", "lossless": False},
    {"id": "m4a", "label": "M4A / AAC (高兼容有损)", "ext": ".m4a", "lossless": False},
    {"id": "opus", "label": "Opus (极致压缩有损)", "ext": ".opus", "lossless": False},
    {"id": "ogg", "label": "OGG Vorbis (开源有损)", "ext": ".ogg", "lossless": False},
    {"id": "flac", "label": "FLAC (无损压缩 · 推荐归档)", "ext": ".flac", "lossless": True},
    {"id": "alac", "label": "ALAC / M4A (Apple 无损压缩)", "ext": ".m4a", "lossless": True},
    {"id": "wav", "label": "WAV / PCM (无压缩无损)", "ext": ".wav", "lossless": True},
    {"id": "wv", "label": "WavPack (高压缩无损)", "ext": ".wv", "lossless": True},
]

AUDIO_SAMPLE_RATES: list[dict[str, Any]] = [
    {"id": "", "label": "保持原采样率"},
    {"id": "96000", "label": "96000 Hz (Hi-Res 母带)"},
    {"id": "48000", "label": "48000 Hz (视频/广播标准)"},
    {"id": "44100", "label": "44100 Hz (CD 标准)"},
    {"id": "32000", "label": "32000 Hz (播客/语音)"},
    {"id": "22050", "label": "22050 Hz (低码率语音)"},
]

AUDIO_CHANNELS: list[dict[str, Any]] = [
    {"id": "", "label": "保持原声道"},
    {"id": "2", "label": "立体声 (2.0)"},
    {"id": "1", "label": "单声道 (1.0)"},
    {"id": "6", "label": "5.1 环绕声 (6ch)"},
]

AUDIO_PRESETS: list[dict[str, Any]] = [
    {
        "id": "audio_mp3_320",
        "name": "高音质 MP3",
        "description": "320 kbps CBR，全设备通用音乐格式",
        "options": {"output_format": "mp3", "audio_bitrate": "320k", "mp3_vbr_quality": None},
    },
    {
        "id": "audio_aac_192",
        "name": "通用 M4A (AAC)",
        "description": "192 kbps AAC，音质与体积均衡",
        "options": {"output_format": "m4a", "audio_bitrate": "192k"},
    },
    {
        "id": "audio_opus_96",
        "name": "高压缩 Opus",
        "description": "96 kbps Opus，极小体积保持清晰人声与音乐",
        "options": {"output_format": "opus", "audio_bitrate": "96k"},
    },
    {
        "id": "audio_flac_lossless",
        "name": "无损归档 FLAC",
        "description": "FLAC 压缩等级 5，零音质损失且节省 40% 空间",
        "options": {"output_format": "flac", "flac_compression_level": 5},
    },
    {
        "id": "audio_alac_apple",
        "name": "Apple 无损 ALAC",
        "description": "M4A 容器封装 ALAC，原生适配 macOS / iOS / Apple Music",
        "options": {"output_format": "alac"},
    },
    {
        "id": "audio_wav_24",
        "name": "母带 WAV (24-bit)",
        "description": "无压缩 PCM 24-bit，适合后期混音与剪辑",
        "options": {"output_format": "wav", "wav_bit_depth": 24},
    },
]

# ---------------------------------------------------------------------------
# Video Muxing Catalog
# ---------------------------------------------------------------------------
MUX_FORMATS: list[dict[str, Any]] = [
    {
        "id": "mp4",
        "label": "MP4 (.mp4)",
        "description": "最佳设备/网页兼容性 · 文本字幕自动转为 mov_text · 启用 faststart",
    },
    {
        "id": "mkv",
        "label": "MKV (.mkv)",
        "description": "万能封装 · 原样保留 ASS 特效字幕 / PGS 图形字幕 / FLAC / PCM 等所有轨道",
    },
]

MUX_AUDIO_MODES: list[dict[str, str]] = [
    {"id": "copy", "label": "直接流复制 Copy (零重编码，推荐)"},
    {"id": "aac", "label": "重编码为 AAC (192k · MP4 最佳兼容)"},
    {"id": "flac", "label": "重编码为 FLAC (无损压缩)"},
    {"id": "alac", "label": "重编码为 ALAC (Apple 无损)"},
    {"id": "opus", "label": "重编码为 Opus (128k · MKV)"},
]

TRACK_LANGUAGES: list[dict[str, str]] = [
    {"id": "", "label": "未指定"},
    {"id": "chi", "label": "中文 (chi)"},
    {"id": "eng", "label": "英语 (eng)"},
    {"id": "jpn", "label": "日语 (jpn)"},
    {"id": "kor", "label": "韩语 (kor)"},
    {"id": "fre", "label": "法语 (fre)"},
    {"id": "ger", "label": "德语 (ger)"},
    {"id": "spa", "label": "西班牙语 (spa)"},
]


def get_presets_payload() -> dict[str, Any]:
    return {
        "formats": FORMATS,
        "video_codecs": VIDEO_CODECS,
        "rate_control_modes": RATE_CONTROL_MODES,
        "audio_codecs": AUDIO_CODECS,
        "resolutions": RESOLUTIONS,
        "presets": PRESETS,
        "audio_encode_formats": AUDIO_ENCODE_FORMATS,
        "audio_sample_rates": AUDIO_SAMPLE_RATES,
        "audio_channels": AUDIO_CHANNELS,
        "audio_presets": AUDIO_PRESETS,
        "mux_formats": MUX_FORMATS,
        "mux_audio_modes": MUX_AUDIO_MODES,
        "track_languages": TRACK_LANGUAGES,
    }
