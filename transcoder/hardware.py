"""Cross-platform hardware encoder detection (macOS VideoToolbox & Windows NVENC/QSV/AMF)."""

from __future__ import annotations

import platform
import re
import subprocess
import threading
from typing import Any

from .probe import find_binary, get_subprocess_kwargs


HW_ENCODER_MAP: dict[str, dict[str, str]] = {
    "videotoolbox": {
        "h264": "h264_videotoolbox",
        "h265": "hevc_videotoolbox",
    },
    "nvenc": {
        "h264": "h264_nvenc",
        "h265": "hevc_nvenc",
        "av1": "av1_nvenc",
    },
    "qsv": {
        "h264": "h264_qsv",
        "h265": "hevc_qsv",
        "av1": "av1_qsv",
        "vp9": "vp9_qsv",
    },
    "amf": {
        "h264": "h264_amf",
        "h265": "hevc_amf",
        "av1": "av1_amf",
    },
}

CPU_ENCODER_MAP: dict[str, str] = {
    "h264": "libx264",
    "h265": "libx265",
    "vp9": "libvpx-vp9",
    "av1": "libsvtav1",
}

ACCEL_META: dict[str, dict[str, str]] = {
    "auto": {
        "name": "自动选择 (推荐)",
        "platform": "All",
        "description": "优先使用当前系统可用的硬件编码器，不可用时自动回退至 CPU 软编",
    },
    "videotoolbox": {
        "name": "Apple VideoToolbox (macOS)",
        "platform": "Darwin",
        "description": "macOS Apple Silicon / Intel 硬件加速（H.264 / H.265）",
    },
    "nvenc": {
        "name": "NVIDIA NVENC (Windows / Linux)",
        "platform": "Windows/Linux",
        "description": "NVIDIA GPU 硬件加速（H.264 / H.265 / AV1）",
    },
    "qsv": {
        "name": "Intel Quick Sync / QSV (Windows / Linux)",
        "platform": "Windows/Linux",
        "description": "Intel 核显 / Arc 独显硬件加速（H.264 / H.265 / AV1 / VP9）",
    },
    "amf": {
        "name": "AMD AMF (Windows)",
        "platform": "Windows",
        "description": "AMD Radeon GPU 硬件加速（H.264 / H.265 / AV1）",
    },
    "cpu": {
        "name": "CPU 软件编码",
        "platform": "All",
        "description": "通用软件编码（x264 / x265 / VP9 / SVT-AV1），压缩率与画质控制最精细",
    },
}


class HardwareDetector:
    """Detects and verifies available FFmpeg hardware & software encoders."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached: dict[str, Any] | None = None

    def detect(self, force_refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._cached is not None and not force_refresh:
                return self._cached

            ffmpeg = find_binary("ffmpeg")
            system_os = platform.system()
            arch = platform.machine()
            compiled = self._list_compiled_encoders(ffmpeg)

            backends: dict[str, dict[str, Any]] = {}
            for backend, codec_map in HW_ENCODER_MAP.items():
                meta = ACCEL_META[backend]
                available_codecs: dict[str, str] = {}
                for codec, enc_name in codec_map.items():
                    if enc_name in compiled and self._test_encoder(ffmpeg, enc_name):
                        available_codecs[codec] = enc_name
                backends[backend] = {
                    "id": backend,
                    "name": meta["name"],
                    "platform": meta["platform"],
                    "description": meta["description"],
                    "available": len(available_codecs) > 0,
                    "encoders": available_codecs,
                }

            cpu_codecs = {
                codec: enc for codec, enc in CPU_ENCODER_MAP.items() if enc in compiled
            }
            if "av1" not in cpu_codecs and "libaom-av1" in compiled:
                cpu_codecs["av1"] = "libaom-av1"

            preferred = self._pick_preferred_backend(system_os, backends)

            self._cached = {
                "os": system_os,
                "arch": arch,
                "ffmpeg_path": ffmpeg,
                "ffmpeg_version": self._get_ffmpeg_version(ffmpeg),
                "preferred_backend": preferred,
                "backends": backends,
                "cpu_encoders": cpu_codecs,
            }
            return self._cached

    def resolve_encoder(self, codec: str, hw_accel: str = "auto") -> tuple[str, str, bool]:
        """Resolve (ffmpeg_encoder_name, resolved_backend, is_hardware)."""
        info = self.detect()
        backends = info["backends"]
        cpu_encoders = info["cpu_encoders"]

        if hw_accel == "cpu":
            enc = cpu_encoders.get(codec, CPU_ENCODER_MAP.get(codec, "libx264"))
            return enc, "cpu", False

        if hw_accel == "auto":
            order = self._backend_priority(info["os"])
            for backend in order:
                b = backends.get(backend)
                if b and b["available"] and codec in b["encoders"]:
                    return b["encoders"][codec], backend, True
            enc = cpu_encoders.get(codec, CPU_ENCODER_MAP.get(codec, "libx264"))
            return enc, "cpu", False

        b = backends.get(hw_accel)
        if b and b["available"] and codec in b["encoders"]:
            return b["encoders"][codec], hw_accel, True

        enc = cpu_encoders.get(codec, CPU_ENCODER_MAP.get(codec, "libx264"))
        return enc, "cpu", False

    @staticmethod
    def _backend_priority(system_os: str) -> list[str]:
        if system_os == "Darwin":
            return ["videotoolbox"]
        if system_os == "Windows":
            return ["nvenc", "qsv", "amf"]
        return ["nvenc", "qsv", "amf", "videotoolbox"]

    def _pick_preferred_backend(
        self, system_os: str, backends: dict[str, dict[str, Any]]
    ) -> str:
        for b in self._backend_priority(system_os):
            if backends.get(b, {}).get("available"):
                return b
        return "cpu"

    @staticmethod
    def _get_ffmpeg_version(ffmpeg: str) -> str:
        try:
            proc = subprocess.run(
                [ffmpeg, "-version"],
                capture_output=True,
                text=True,
                timeout=5,
                **get_subprocess_kwargs(),
            )
            first_line = (proc.stdout or "").splitlines()[0] if proc.stdout else ""
            return first_line.strip()
        except Exception:
            return ""

    @staticmethod
    def _list_compiled_encoders(ffmpeg: str) -> set[str]:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=10,
            **get_subprocess_kwargs(),
        )
        encoders: set[str] = set()
        pattern = re.compile(r"^\s*[VAS\.][F\.][S\.][X\.][B\.][D\.]\s+([a-zA-Z0-9_\-]+)")
        for line in (proc.stdout or "").splitlines():
            m = pattern.match(line)
            if m:
                encoders.add(m.group(1))
        return encoders

    @staticmethod
    def _test_encoder(ffmpeg: str, encoder: str) -> bool:
        """Quick 1-frame encode test to confirm hardware encoder works at runtime."""
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel", "error",
            "-f", "lavfi",
            "-i", "color=c=black:s=256x256:d=0.1",
            "-frames:v", "1",
            "-c:v", encoder,
            "-f", "null",
            "-",
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=5,
                **get_subprocess_kwargs(),
            )
            return proc.returncode == 0
        except Exception:
            return False
