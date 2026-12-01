#!/usr/bin/env python3
"""Video Transcoder Studio — Cross-platform Desktop App (pywebview + FFmpeg)."""

from __future__ import annotations

import json
import os
import platform
import queue
import shlex
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import webview

from transcoder.command_builder import TranscodeOptions, build_ffmpeg_command
from transcoder.hardware import HardwareDetector
from transcoder.paths import get_data_dir, is_frozen
from transcoder.presets import get_presets_payload
from transcoder.probe import SUBTITLE_EXTENSIONS, VIDEO_EXTENSIONS, probe_media
from transcoder.queue_manager import TaskQueueManager, scan_video_directory


VIDEO_DIALOG_FILTER = (
    "视频文件 (*.mp4;*.mkv;*.mov;*.avi;*.webm;*.flv;*.wmv;*.m4v;*.ts;*.mts;*.m2ts;*.3gp;*.mpg;*.mpeg;*.ogv)",
    "所有文件 (*.*)",
)
SUBTITLE_DIALOG_FILTER = (
    "字幕文件 (*.srt;*.ass;*.ssa;*.vtt)",
    "所有文件 (*.*)",
)


def get_resource_path(relative_path: str | Path) -> Path:
    """Resolve static resource path for both dev mode and PyInstaller (sys._MEIPASS)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base_dir = Path(sys._MEIPASS).resolve()
    else:
        base_dir = Path(__file__).resolve().parent
    return (base_dir / relative_path).resolve()


def _get_dialog_type(kind: str) -> Any:
    """Compatible with both pywebview 4.x (OPEN_DIALOG) and 5.x/6.x (FileDialog.OPEN)."""
    file_dialog_enum = getattr(webview, "FileDialog", None)
    if kind == "folder":
        if file_dialog_enum is not None and hasattr(file_dialog_enum, "FOLDER"):
            return file_dialog_enum.FOLDER
        return getattr(webview, "FOLDER_DIALOG", 20)
    if file_dialog_enum is not None and hasattr(file_dialog_enum, "OPEN"):
        return file_dialog_enum.OPEN
    return getattr(webview, "OPEN_DIALOG", 10)


def _reveal_in_file_manager(file_path: str | Path) -> None:
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"路径不存在: {path}")
    system = platform.system()
    if system == "Darwin":
        subprocess.Popen(["open", "-R", str(path)])
    elif system == "Windows":
        subprocess.Popen(["explorer", "/select,", str(path)])
    else:
        target = path if path.is_dir() else path.parent
        subprocess.Popen(["xdg-open", str(target)])


def _open_with_default_app(file_path: str | Path) -> None:
    path = Path(file_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"文件不存在: {path}")
    system = platform.system()
    if system == "Darwin":
        subprocess.Popen(["open", str(path)])
    elif system == "Windows":
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])


class Api:
    """Backend API class exposed to JS via window.pywebview.api.* (zero HTTP server)."""

    def __init__(self, max_workers: int = 2) -> None:
        self._window: webview.Window | None = None
        self._stop_event = threading.Event()
        self._pump_thread: threading.Thread | None = None

        self._data_dir = get_data_dir()
        self._output_dir = self._data_dir / "outputs"
        self._output_dir.mkdir(parents=True, exist_ok=True)

        self._detector = HardwareDetector()
        self._queue_manager = TaskQueueManager(
            detector=self._detector,
            default_output_dir=self._output_dir,
            max_workers=max_workers,
        )

    def _attach_window(self, window: webview.Window) -> None:
        """Bind the pywebview window and start pushing real-time task events to JS."""
        self._window = window
        self._stop_event.clear()
        self._pump_thread = threading.Thread(
            target=self._push_task_events_loop,
            daemon=True,
            name="task-event-pump",
        )
        self._pump_thread.start()

    def _push_task_events_loop(self) -> None:
        sub_q = self._queue_manager.subscribe()
        try:
            while not self._stop_event.is_set():
                try:
                    event = sub_q.get(timeout=0.5)
                except queue.Empty:
                    continue
                if self._stop_event.is_set() or self._window is None:
                    break
                payload = json.dumps(event, ensure_ascii=False)
                try:
                    self._window.evaluate_js(
                        f"window.__onTaskEvent && window.__onTaskEvent({payload})"
                    )
                except Exception:
                    # Window may already be closing or not yet loaded
                    pass
        finally:
            self._queue_manager.unsubscribe(sub_q)

    def _shutdown(self) -> None:
        self._stop_event.set()
        self._queue_manager.shutdown()

    # ------------------------------------------------------------------
    # System & Presets
    # ------------------------------------------------------------------
    def get_system_info(self) -> dict[str, Any]:
        hw = self._detector.detect()
        return {
            "hardware": hw,
            "default_output_dir": str(self._queue_manager.default_output_dir),
            "home_dir": str(Path.home()),
            "max_workers": self._queue_manager.max_workers,
            "is_frozen": is_frozen(),
        }

    def get_presets(self) -> dict[str, Any]:
        return get_presets_payload()

    def refresh_hardware(self) -> dict[str, Any]:
        hw = self._detector.detect(force_refresh=True)
        return {"hardware": hw}

    def update_settings(self, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        data = settings or {}
        resp: dict[str, Any] = {}
        if "max_workers" in data and data["max_workers"] is not None:
            resp["max_workers"] = self._queue_manager.set_max_workers(int(data["max_workers"]))
        if data.get("default_output_dir"):
            resp["default_output_dir"] = self._queue_manager.set_default_output_dir(
                str(data["default_output_dir"])
            )
        return resp

    # ------------------------------------------------------------------
    # Native OS File / Folder Dialogs (real absolute paths)
    # ------------------------------------------------------------------
    def pick_video_files(self) -> dict[str, Any]:
        """Open native multi-select file dialog for local videos."""
        if self._window is None:
            raise RuntimeError("窗口尚未初始化")
        result = self._window.create_file_dialog(
            _get_dialog_type("open"),
            directory=str(Path.home()),
            allow_multiple=True,
            file_types=VIDEO_DIALOG_FILTER,
        )
        if not result:
            return {"files": []}

        paths = [result] if isinstance(result, str) else list(result)
        files: list[dict[str, Any]] = []
        for raw_path in paths:
            p = Path(raw_path).expanduser().resolve()
            if p.is_file():
                try:
                    size = p.stat().st_size
                except OSError:
                    size = 0
                files.append({
                    "path": str(p),
                    "name": p.name,
                    "size_bytes": size,
                })
        return {"files": files}

    def pick_batch_directory(self, recursive: bool = True) -> dict[str, Any]:
        """Open native folder dialog and scan all matching video files."""
        if self._window is None:
            raise RuntimeError("窗口尚未初始化")
        result = self._window.create_file_dialog(
            _get_dialog_type("folder"),
            directory=str(Path.home()),
        )
        if not result:
            return {"cancelled": True, "directory": None, "files": []}

        dir_path = Path(result[0] if isinstance(result, (list, tuple)) else result).expanduser().resolve()
        files = scan_video_directory(dir_path, recursive=bool(recursive))
        return {
            "cancelled": False,
            "directory": str(dir_path),
            "files": files,
        }

    def pick_output_directory(self, current_dir: str | None = None) -> dict[str, Any]:
        """Open native folder dialog to choose output directory."""
        if self._window is None:
            raise RuntimeError("窗口尚未初始化")
        start_dir = Path(current_dir).expanduser() if current_dir else self._queue_manager.default_output_dir
        if not start_dir.is_dir():
            start_dir = Path.home()

        result = self._window.create_file_dialog(
            _get_dialog_type("folder"),
            directory=str(start_dir),
        )
        if not result:
            return {"path": None}

        chosen = Path(result[0] if isinstance(result, (list, tuple)) else result).expanduser().resolve()
        saved = self._queue_manager.set_default_output_dir(chosen)
        return {"path": saved}

    def pick_subtitle_file(self) -> dict[str, Any]:
        """Open native file dialog to choose an external subtitle file."""
        if self._window is None:
            raise RuntimeError("窗口尚未初始化")
        result = self._window.create_file_dialog(
            _get_dialog_type("open"),
            directory=str(Path.home()),
            allow_multiple=False,
            file_types=SUBTITLE_DIALOG_FILTER,
        )
        if not result:
            return {"path": None}

        chosen = Path(result[0] if isinstance(result, (list, tuple)) else result).expanduser().resolve()
        if chosen.suffix.lower() not in SUBTITLE_EXTENSIONS:
            raise ValueError(f"不支持的字幕格式: {chosen.suffix}（仅支持 .srt / .ass / .ssa / .vtt）")
        return {"path": str(chosen)}

    # ------------------------------------------------------------------
    # Media Probe & FFmpeg Command Preview
    # ------------------------------------------------------------------
    def probe_file(self, file_path: str) -> dict[str, Any]:
        if not file_path:
            raise ValueError("缺少 file_path 参数")
        return {"media": probe_media(Path(file_path))}

    def preview_command(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = payload or {}
        in_path = Path(data.get("input_path") or (Path.home() / "sample.mp4"))
        opts = TranscodeOptions.from_dict(data.get("options") or {})
        out_dir = Path(data.get("output_dir") or self._queue_manager.default_output_dir)
        out_path = out_dir / f"{in_path.stem}.{opts.output_format}"

        media_info = data.get("media_info")
        if not media_info and in_path.exists() and in_path.is_file():
            try:
                media_info = probe_media(in_path)
            except Exception:
                media_info = None

        cmd, meta = build_ffmpeg_command(
            in_path,
            out_path,
            opts,
            self._detector,
            media_info=media_info,
            include_progress=False,
        )
        return {
            "command": cmd,
            "command_str": " ".join(shlex.quote(c) for c in cmd),
            "meta": meta,
        }

    # ------------------------------------------------------------------
    # Task Queue Management
    # ------------------------------------------------------------------
    def get_tasks(self) -> dict[str, Any]:
        return {"tasks": self._queue_manager.list_tasks()}

    def submit_tasks(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = payload or {}
        tasks = self._queue_manager.submit_tasks(
            input_paths=data.get("inputs") or [],
            options_dict=data.get("options") or {},
            output_dir=data.get("output_dir"),
            base_dir=data.get("base_dir"),
        )
        return {"tasks": tasks}

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        return {"task": self._queue_manager.cancel_task(task_id)}

    def retry_task(self, task_id: str) -> dict[str, Any]:
        return {"task": self._queue_manager.retry_task(task_id)}

    def remove_task(self, task_id: str) -> dict[str, Any]:
        self._queue_manager.remove_task(task_id)
        return {"ok": True}

    def clear_finished_tasks(self) -> dict[str, Any]:
        return {"cleared": self._queue_manager.clear_finished()}

    # ------------------------------------------------------------------
    # Desktop File Manager Helpers
    # ------------------------------------------------------------------
    def reveal_in_file_manager(self, file_path: str) -> dict[str, Any]:
        _reveal_in_file_manager(file_path)
        return {"ok": True}

    def open_output_file(self, file_path: str) -> dict[str, Any]:
        _open_with_default_app(file_path)
        return {"ok": True}


def main() -> None:
    index_html = get_resource_path(Path("static") / "index.html")
    if not index_html.is_file():
        raise FileNotFoundError(f"未找到前端入口文件: {index_html}")

    api = Api(max_workers=2)
    window = webview.create_window(
        title="Video Transcoder Studio — 本地视频转码工具",
        url=index_html.as_uri(),
        js_api=api,
        width=1360,
        height=860,
        min_size=(960, 680),
        background_color="#0b0f19",
    )
    api._attach_window(window)
    window.events.closed += api._shutdown

    webview.start(debug=not is_frozen())


if __name__ == "__main__":
    main()
