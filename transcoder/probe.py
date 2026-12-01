"""Media metadata probing using ffprobe."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .paths import get_executable_dir, get_resource_dir


VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".wmv",
    ".m4v", ".ts", ".mts", ".m2ts", ".3gp", ".mpg", ".mpeg", ".ogv",
}

AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus",
    ".wma", ".aiff", ".aif", ".alac", ".ape", ".wv", ".ac3",
    ".dts", ".mka", ".amr",
}

TEXT_SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt"}
SUBTITLE_EXTENSIONS = TEXT_SUBTITLE_EXTENSIONS | {".sup"}


def classify_media_file(path: str | Path) -> str:
    """Classify a file path by extension into video, audio, subtitle, or other."""
    ext = Path(path).suffix.lower()
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if ext in SUBTITLE_EXTENSIONS:
        return "subtitle"
    return "other"


def get_subprocess_kwargs() -> dict[str, Any]:
    """Hide child console windows on Windows when running as a windowed desktop app."""
    if platform.system() == "Windows":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _is_usable_binary(path: Path) -> bool:
    if not path.is_file():
        return False
    if platform.system() == "Windows":
        return True
    return os.access(path, os.X_OK)


def find_binary(name: str) -> str:
    """Locate ffmpeg/ffprobe binary with priority:

    1. Bundled bin/ inside resource dir (PyInstaller _MEIPASS/bin or repo/bin)
    2. Adjacent bin/ next to the executable (e.g. next to .exe or .app binary)
    3. System PATH (shutil.which)
    4. macOS common Homebrew locations (/opt/homebrew/bin, /usr/local/bin)
    """
    exe_name = f"{name}.exe" if platform.system() == "Windows" and not name.endswith(".exe") else name

    candidates: list[Path] = [
        get_resource_dir() / "bin" / exe_name,
        get_executable_dir() / "bin" / exe_name,
    ]
    if platform.system() == "Darwin":
        exe_dir = get_executable_dir()
        if exe_dir.name == "MacOS" and exe_dir.parent.name == "Contents":
            candidates.append(exe_dir.parent.parent.parent / "bin" / exe_name)

    for candidate in candidates:
        if _is_usable_binary(candidate):
            return str(candidate.resolve())

    found = shutil.which(name)
    if found:
        return str(Path(found).resolve())

    if platform.system() == "Darwin":
        for brew_dir in (Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
            brew_bin = brew_dir / name
            if _is_usable_binary(brew_bin):
                return str(brew_bin)

    raise RuntimeError(f"未找到 {name}，请先安装 FFmpeg 并确保其在系统 PATH 或应用 bin/ 目录中。")


def parse_time_to_seconds(value: str | float | int | None) -> float | None:
    """Parse HH:MM:SS(.ms), MM:SS(.ms), or seconds into float seconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    text = str(value).strip()
    if not text:
        return None
    parts = text.split(":")
    try:
        if len(parts) == 1:
            return max(0.0, float(parts[0]))
        if len(parts) == 2:
            return max(0.0, int(parts[0]) * 60 + float(parts[1]))
        if len(parts) == 3:
            return max(0.0, int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]))
    except ValueError as exc:
        raise ValueError(f"无效的时间格式: {value}（支持秒数或 HH:MM:SS）") from exc
    raise ValueError(f"无效的时间格式: {value}（支持秒数或 HH:MM:SS）")


def _parse_fps(rate_str: str | None) -> float:
    if not rate_str or rate_str == "0/0":
        return 0.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        try:
            d = float(den)
            return round(float(num) / d, 3) if d else 0.0
        except ValueError:
            return 0.0
    try:
        return round(float(rate_str), 3)
    except ValueError:
        return 0.0


def probe_media(file_path: str | Path) -> dict[str, Any]:
    """Run ffprobe on a media file and return normalized metadata."""
    path = Path(file_path).expanduser().resolve()
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"文件不存在: {path}")

    ffprobe = find_binary("ffprobe")
    cmd = [
        ffprobe,
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=20,
        **get_subprocess_kwargs(),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe 分析失败: {proc.stderr.strip() or '未知错误'}")

    data = json.loads(proc.stdout or "{}")
    fmt = data.get("format", {})
    streams = data.get("streams", [])

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    subtitle_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

    duration = float(fmt.get("duration") or 0.0)
    if duration <= 0 and video_stream and video_stream.get("duration"):
        try:
            duration = float(video_stream["duration"])
        except ValueError:
            duration = 0.0
    if duration <= 0 and audio_streams and audio_streams[0].get("duration"):
        try:
            duration = float(audio_streams[0]["duration"])
        except ValueError:
            duration = 0.0

    size_bytes = int(fmt.get("size") or path.stat().st_size)
    bit_rate = int(fmt.get("bit_rate") or 0)

    info: dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "size_bytes": size_bytes,
        "duration": round(duration, 3),
        "bit_rate": bit_rate,
        "format_name": fmt.get("format_name", ""),
        "has_video": video_stream is not None,
        "has_audio": len(audio_streams) > 0,
        "video": None,
        "audio": [],
        "subtitles": [],
    }

    if video_stream:
        fps = _parse_fps(video_stream.get("avg_frame_rate")) or _parse_fps(video_stream.get("r_frame_rate"))
        info["video"] = {
            "codec": video_stream.get("codec_name", ""),
            "profile": video_stream.get("profile", ""),
            "width": int(video_stream.get("width") or 0),
            "height": int(video_stream.get("height") or 0),
            "fps": fps,
            "pix_fmt": video_stream.get("pix_fmt", ""),
            "bit_rate": int(video_stream.get("bit_rate") or 0),
        }

    for idx, a in enumerate(audio_streams):
        tags = a.get("tags") or {}
        bits_raw = a.get("bits_per_raw_sample") or a.get("bits_per_sample") or 0
        try:
            bit_depth = int(bits_raw)
        except (TypeError, ValueError):
            bit_depth = 0
        info["audio"].append({
            "index": idx,
            "stream_index": a.get("index"),
            "codec": a.get("codec_name", ""),
            "channels": int(a.get("channels") or 0),
            "channel_layout": a.get("channel_layout", ""),
            "sample_rate": int(a.get("sample_rate") or 0),
            "sample_fmt": a.get("sample_fmt", ""),
            "bit_depth": bit_depth,
            "bit_rate": int(a.get("bit_rate") or 0),
            "language": tags.get("language", ""),
            "title": tags.get("title", ""),
        })

    for idx, sub in enumerate(subtitle_streams):
        tags = sub.get("tags") or {}
        info["subtitles"].append({
            "index": idx,
            "stream_index": sub.get("index"),
            "codec": sub.get("codec_name", ""),
            "language": tags.get("language", ""),
            "title": tags.get("title", ""),
        })

    return info
