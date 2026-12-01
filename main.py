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
import urllib.parse
from pathlib import Path
from typing import Any

import webview
from webview.dom import DOMEventHandler, _dnd_state

from transcoder.command_builder import (
    AudioEncodeOptions,
    MuxOptions,
    TranscodeOptions,
    build_audio_command,
    build_ffmpeg_commands,
    build_mux_command,
)
from transcoder.hardware import HardwareDetector
from transcoder.paths import get_data_dir, is_frozen
from transcoder.presets import get_presets_payload
from transcoder.probe import (
    AUDIO_EXTENSIONS,
    SUBTITLE_EXTENSIONS,
    TEXT_SUBTITLE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    classify_media_file,
    probe_media,
)
from transcoder.queue_manager import (
    TaskQueueManager,
    scan_audio_directory,
    scan_video_directory,
)


VIDEO_DIALOG_FILTER = (
    "视频文件 (*.mp4;*.mkv;*.mov;*.avi;*.webm;*.flv;*.wmv;*.m4v;*.ts;*.mts;*.m2ts;*.3gp;*.mpg;*.mpeg;*.ogv)",
    "所有文件 (*.*)",
)
AUDIO_DIALOG_FILTER = (
    "音频与视频文件 (*.mp3;*.wav;*.flac;*.m4a;*.aac;*.ogg;*.opus;*.wma;*.aiff;*.alac;*.ape;*.wv;*.ac3;*.dts;*.mka;*.mp4;*.mkv;*.mov;*.avi;*.webm)",
    "纯音频文件 (*.mp3;*.wav;*.flac;*.m4a;*.aac;*.ogg;*.opus;*.wma;*.aiff;*.alac;*.ape;*.wv;*.ac3;*.dts;*.mka)",
    "所有文件 (*.*)",
)
SUBTITLE_DIALOG_FILTER = (
    "字幕文件 (*.srt;*.ass;*.ssa;*.vtt)",
    "所有文件 (*.*)",
)
MUX_SUBTITLE_DIALOG_FILTER = (
    "字幕文件 (*.srt;*.ass;*.ssa;*.vtt;*.sup)",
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


def _stat_file_entry(p: Path, base_dir: str | None = None) -> dict[str, Any]:
    try:
        size = p.stat().st_size
    except OSError:
        size = 0
    return {
        "path": str(p),
        "name": p.name,
        "size_bytes": size,
        "kind": classify_media_file(p),
        "base_dir": base_dir,
    }


def _format_commands_preview(commands: list[list[str]]) -> str:
    if len(commands) == 2:
        p1 = " ".join(shlex.quote(c) for c in commands[0])
        p2 = " ".join(shlex.quote(c) for c in commands[1])
        return f"# Pass 1/2 (统计分析)\n{p1}\n\n# Pass 2/2 (正式编码)\n{p2}"
    return " ".join(shlex.quote(c) for c in commands[0])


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

    def _setup_dom_drag_drop(self) -> None:
        """Register native pywebview DOM drag-and-drop handlers after the page finishes loading."""
        if self._window is None:
            return
        self._window.events.loaded.wait()
        try:
            doc = self._window.dom.document
            doc.events.dragenter += DOMEventHandler(lambda _e: None, prevent_default=True)
            doc.events.dragover += DOMEventHandler(lambda _e: None, prevent_default=True)
            doc.events.drop += DOMEventHandler(
                self._on_dom_drop,
                prevent_default=True,
                stop_propagation=False,
            )
        except Exception:
            # Graceful fallback if platform DOM bridge is unavailable
            pass

    def _on_dom_drop(self, event: dict[str, Any]) -> None:
        """Receive native file/folder drop events with real absolute paths from pywebview."""
        if self._window is None:
            return
        paths: list[str] = []
        seen: set[str] = set()

        dt_files = (event or {}).get("dataTransfer", {}).get("files", []) or []
        for f in dt_files:
            full_path = f.get("pywebviewFullPath")
            if full_path:
                norm = str(Path(full_path).expanduser().resolve())
                if norm not in seen:
                    seen.add(norm)
                    paths.append(norm)

        # Drain any remaining unmatched paths from _dnd_state (e.g., dropped folders or NFD filenames)
        leftover = list(_dnd_state.get("paths", []))
        if leftover:
            _dnd_state["paths"].clear()
            for item in leftover:
                raw_p = urllib.parse.unquote(item[1]) if isinstance(item, (list, tuple)) and len(item) > 1 else ""
                if raw_p:
                    try:
                        norm = str(Path(raw_p).expanduser().resolve())
                        if norm not in seen and Path(norm).exists():
                            seen.add(norm)
                            paths.append(norm)
                    except OSError:
                        pass

        if not paths:
            return

        payload = json.dumps(paths, ensure_ascii=False)
        try:
            self._window.evaluate_js(f"window.__onNativeDrop && window.__onNativeDrop({payload})")
        except Exception:
            pass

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
    def _pick_files_helper(
        self,
        file_types: tuple[str, ...],
        allow_multiple: bool = True,
    ) -> list[dict[str, Any]]:
        if self._window is None:
            raise RuntimeError("窗口尚未初始化")
        result = self._window.create_file_dialog(
            _get_dialog_type("open"),
            directory=str(Path.home()),
            allow_multiple=allow_multiple,
            file_types=file_types,
        )
        if not result:
            return []
        paths = [result] if isinstance(result, str) else list(result)
        files: list[dict[str, Any]] = []
        for raw_path in paths:
            p = Path(raw_path).expanduser().resolve()
            if p.is_file():
                files.append(_stat_file_entry(p))
        return files

    def pick_video_files(self) -> dict[str, Any]:
        return {"files": self._pick_files_helper(VIDEO_DIALOG_FILTER, allow_multiple=True)}

    def pick_batch_directory(self, recursive: bool = True) -> dict[str, Any]:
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
        return {"cancelled": False, "directory": str(dir_path), "files": files}

    def pick_audio_files(self) -> dict[str, Any]:
        return {"files": self._pick_files_helper(AUDIO_DIALOG_FILTER, allow_multiple=True)}

    def pick_audio_batch_directory(self, recursive: bool = True) -> dict[str, Any]:
        if self._window is None:
            raise RuntimeError("窗口尚未初始化")
        result = self._window.create_file_dialog(
            _get_dialog_type("folder"),
            directory=str(Path.home()),
        )
        if not result:
            return {"cancelled": True, "directory": None, "files": []}

        dir_path = Path(result[0] if isinstance(result, (list, tuple)) else result).expanduser().resolve()
        files = scan_audio_directory(dir_path, recursive=bool(recursive))
        return {"cancelled": False, "directory": str(dir_path), "files": files}

    def pick_mux_video_file(self) -> dict[str, Any]:
        files = self._pick_files_helper(VIDEO_DIALOG_FILTER, allow_multiple=False)
        return {"file": files[0] if files else None}

    def pick_mux_audio_files(self) -> dict[str, Any]:
        return {"files": self._pick_files_helper(AUDIO_DIALOG_FILTER, allow_multiple=True)}

    def pick_mux_subtitle_files(self) -> dict[str, Any]:
        return {"files": self._pick_files_helper(MUX_SUBTITLE_DIALOG_FILTER, allow_multiple=True)}

    def pick_output_directory(self, current_dir: str | None = None) -> dict[str, Any]:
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
        if chosen.suffix.lower() not in TEXT_SUBTITLE_EXTENSIONS:
            raise ValueError(f"不支持的压制字幕格式: {chosen.suffix}（仅支持 .srt / .ass / .ssa / .vtt）")
        return {"path": str(chosen)}

    # ------------------------------------------------------------------
    # Drag-and-Drop Path Resolution
    # ------------------------------------------------------------------
    def resolve_dropped_paths(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Expand dropped files/directories and classify them for the target mode & drop zone."""
        data = payload or {}
        raw_paths: list[str] = data.get("paths") or []
        mode = str(data.get("mode") or "video").lower()
        recursive = bool(data.get("recursive", True))

        videos: list[dict[str, Any]] = []
        audios: list[dict[str, Any]] = []
        subtitles: list[dict[str, Any]] = []
        rejected = 0

        for raw in raw_paths:
            p = Path(raw).expanduser().resolve()
            if p.is_dir():
                if mode == "audio":
                    scanned = scan_audio_directory(p, recursive=recursive)
                    for item in scanned:
                        entry = _stat_file_entry(Path(item["path"]), base_dir=str(p))
                        audios.append(entry)
                else:
                    scanned = scan_video_directory(p, recursive=recursive)
                    for item in scanned:
                        entry = _stat_file_entry(Path(item["path"]), base_dir=str(p))
                        videos.append(entry)
            elif p.is_file():
                kind = classify_media_file(p)
                entry = _stat_file_entry(p)
                if kind == "video":
                    videos.append(entry)
                elif kind == "audio":
                    audios.append(entry)
                elif kind == "subtitle":
                    subtitles.append(entry)
                else:
                    rejected += 1

        return {
            "videos": videos,
            "audios": audios,
            "subtitles": subtitles,
            "rejected_count": rejected,
        }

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

        commands, meta = build_ffmpeg_commands(
            in_path,
            out_path,
            opts,
            self._detector,
            media_info=media_info,
            include_progress=False,
            passlog_prefix="ffmpeg2pass" if opts.rate_control == "abr_2pass" else None,
        )
        return {
            "command": commands[-1],
            "commands": commands,
            "command_str": _format_commands_preview(commands),
            "meta": meta,
        }

    def preview_audio_command(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = payload or {}
        in_path = Path(data.get("input_path") or (Path.home() / "sample.wav"))
        opts = AudioEncodeOptions.from_dict(data.get("options") or {})
        out_dir = Path(data.get("output_dir") or self._queue_manager.default_output_dir)
        out_path = out_dir / f"{in_path.stem}.{opts.file_extension}"

        media_info = data.get("media_info")
        if not media_info and in_path.exists() and in_path.is_file():
            try:
                media_info = probe_media(in_path)
            except Exception:
                media_info = None

        cmd, meta = build_audio_command(
            in_path,
            out_path,
            opts,
            media_info=media_info,
            include_progress=False,
        )
        return {
            "command": cmd,
            "command_str": " ".join(shlex.quote(c) for c in cmd),
            "meta": meta,
        }

    def preview_mux_command(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = payload or {}
        opts = MuxOptions.from_dict(data.get("options") or {})
        out_dir = Path(data.get("output_dir") or self._queue_manager.default_output_dir)

        if not opts.video_path:
            opts.video_path = str(Path.home() / "sample.mp4")
            validate_files = False
        else:
            validate_files = Path(opts.video_path).exists()

        stem = Path(opts.output_name).stem if opts.output_name else f"{Path(opts.video_path).stem}_muxed"
        out_path = out_dir / f"{stem}.{opts.output_format}"

        media_info = data.get("video_media_info")
        if not media_info and validate_files:
            try:
                media_info = probe_media(opts.video_path)
            except Exception:
                media_info = None

        cmd, meta = build_mux_command(
            opts,
            out_path,
            video_media_info=media_info,
            include_progress=False,
            validate_files=False,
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

    def submit_audio_tasks(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = payload or {}
        tasks = self._queue_manager.submit_audio_tasks(
            input_paths=data.get("inputs") or [],
            options_dict=data.get("options") or {},
            output_dir=data.get("output_dir"),
            base_dir=data.get("base_dir"),
        )
        return {"tasks": tasks}

    def submit_mux_task(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        data = payload or {}
        task = self._queue_manager.submit_mux_task(
            mux_options_dict=data.get("options") or {},
            output_dir=data.get("output_dir"),
        )
        return {"task": task}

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
        title="Video Transcoder Studio — 本地视频/音频转码与封装工具",
        url=index_html.as_uri(),
        js_api=api,
        width=1380,
        height=880,
        min_size=(980, 700),
        background_color="#0b0f19",
    )
    api._attach_window(window)
    window.events.closed += api._shutdown

    app_icon: str | None = None
    if platform.system() == "Windows":
        ico_path = get_resource_path(Path("assets") / "app_icon.ico")
        if ico_path.is_file():
            app_icon = str(ico_path)

    webview.start(func=api._setup_dom_drag_drop, debug=not is_frozen(), icon=app_icon)


if __name__ == "__main__":
    main()
