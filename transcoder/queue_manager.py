"""Thread-safe parallel transcoding task queue supporting video (1/2-pass), audio, and mux tasks."""

from __future__ import annotations

import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .command_builder import (
    AudioEncodeOptions,
    MuxOptions,
    TranscodeOptions,
    build_audio_command,
    build_ffmpeg_commands,
    build_mux_command,
)
from .hardware import HardwareDetector
from .probe import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS, get_subprocess_kwargs, probe_media


@dataclass
class TranscodeTask:
    id: str
    input_path: str
    output_path: str
    file_name: str
    options: dict[str, Any]
    task_type: str = "video"  # video | audio | mux
    status: str = "queued"  # queued | running | completed | failed | cancelled
    progress: float = 0.0
    speed: str = ""
    fps: float = 0.0
    eta_seconds: float | None = None
    input_size_bytes: int = 0
    output_size_bytes: int = 0
    duration: float = 0.0
    resolved_encoder: str = ""
    resolved_backend: str = ""
    is_hardware: bool = False
    target_video_bitrate_kbps: int | None = None
    pass_index: int = 0
    total_passes: int = 1
    pass_label: str = ""
    command: list[str] = field(default_factory=list)
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "task_type": self.task_type,
            "input_path": self.input_path,
            "output_path": self.output_path,
            "file_name": self.file_name,
            "options": self.options,
            "status": self.status,
            "progress": round(self.progress, 2),
            "speed": self.speed,
            "fps": round(self.fps, 1),
            "eta_seconds": round(self.eta_seconds, 1) if self.eta_seconds is not None else None,
            "input_size_bytes": self.input_size_bytes,
            "output_size_bytes": self.output_size_bytes,
            "duration": round(self.duration, 2),
            "resolved_encoder": self.resolved_encoder,
            "resolved_backend": self.resolved_backend,
            "is_hardware": self.is_hardware,
            "target_video_bitrate_kbps": self.target_video_bitrate_kbps,
            "pass_index": self.pass_index,
            "total_passes": self.total_passes,
            "pass_label": self.pass_label,
            "command": self.command,
            "error": self.error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


def scan_media_directory(
    directory: str | Path,
    extensions: set[str],
    recursive: bool = True,
) -> list[dict[str, Any]]:
    """Scan a directory for media files matching extensions."""
    root = Path(directory).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"目录不存在: {root}")

    results: list[dict[str, Any]] = []
    iterator = root.rglob("*") if recursive else root.glob("*")
    for item in sorted(iterator):
        if item.is_file() and item.suffix.lower() in extensions:
            try:
                size = item.stat().st_size
            except OSError:
                size = 0
            results.append({
                "path": str(item),
                "relative_path": str(item.relative_to(root)),
                "name": item.name,
                "size_bytes": size,
            })
    return results


def scan_video_directory(directory: str | Path, recursive: bool = True) -> list[dict[str, Any]]:
    """Scan a directory for video files."""
    return scan_media_directory(directory, VIDEO_EXTENSIONS, recursive=recursive)


def scan_audio_directory(directory: str | Path, recursive: bool = True) -> list[dict[str, Any]]:
    """Scan a directory for audio (or video for audio extraction) files."""
    return scan_media_directory(directory, AUDIO_EXTENSIONS | VIDEO_EXTENSIONS, recursive=recursive)


class TaskQueueManager:
    """Manages parallel FFmpeg tasks (video/audio/mux, 1-pass/2-pass) and broadcasts real-time events."""

    def __init__(
        self,
        detector: HardwareDetector,
        default_output_dir: str | Path,
        max_workers: int = 2,
    ) -> None:
        self.detector = detector
        self.default_output_dir = Path(default_output_dir).expanduser().resolve()
        self.default_output_dir.mkdir(parents=True, exist_ok=True)

        self._max_workers = max(1, min(8, int(max_workers)))
        self._lock = threading.RLock()
        self._tasks: dict[str, TranscodeTask] = {}
        self._task_order: list[str] = []
        self._processes: dict[str, subprocess.Popen[str]] = {}
        self._running_count = 0
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._shutdown = False

    @property
    def max_workers(self) -> int:
        with self._lock:
            return self._max_workers

    def set_max_workers(self, value: int) -> int:
        with self._lock:
            self._max_workers = max(1, min(8, int(value)))
            self._dispatch_locked()
            return self._max_workers

    def set_default_output_dir(self, path_str: str | Path) -> str:
        path = Path(path_str).expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.default_output_dir = path
            return str(self.default_output_dir)

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        event = {"type": event_type, "data": payload}
        with self._lock:
            dead: list[queue.Queue[dict[str, Any]]] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(event)
                    except Exception:
                        dead.append(q)
            for q in dead:
                self._subscribers.discard(q)

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._tasks[tid].to_dict() for tid in reversed(self._task_order) if tid in self._tasks]

    def get_task(self, task_id: str) -> TranscodeTask | None:
        with self._lock:
            return self._tasks.get(task_id)

    def _build_output_path(
        self,
        input_path: Path,
        output_dir: Path,
        output_ext: str,
        relative_parent: Path | None = None,
        custom_stem: str | None = None,
        collision_tag: str = "transcoded",
    ) -> Path:
        target_dir = output_dir / relative_parent if relative_parent else output_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        ext = f".{output_ext.lstrip('.')}"
        stem = custom_stem or input_path.stem
        candidate = target_dir / f"{stem}{ext}"
        if candidate.resolve() == input_path.resolve() or candidate.exists():
            idx = 1
            while True:
                suffix = f"_{collision_tag}" if idx == 1 else f"_{collision_tag}_{idx}"
                alt = target_dir / f"{stem}{suffix}{ext}"
                if alt.resolve() != input_path.resolve() and not alt.exists():
                    return alt
                idx += 1
        return candidate

    def submit_tasks(
        self,
        input_paths: list[str],
        options_dict: dict[str, Any],
        output_dir: str | None = None,
        base_dir: str | None = None,
    ) -> list[dict[str, Any]]:
        """Submit one or more files for video transcoding."""
        if not input_paths:
            raise ValueError("请至少选择一个输入视频文件。")

        opts = TranscodeOptions.from_dict(options_dict)
        out_root = Path(output_dir).expanduser().resolve() if output_dir else self.default_output_dir
        out_root.mkdir(parents=True, exist_ok=True)
        base_root = Path(base_dir).expanduser().resolve() if base_dir else None

        created: list[TranscodeTask] = []
        for raw_in in input_paths:
            in_path = Path(raw_in).expanduser().resolve()
            if not in_path.exists() or not in_path.is_file():
                raise FileNotFoundError(f"输入文件不存在: {in_path}")

            rel_parent: Path | None = None
            if base_root:
                try:
                    rel_parent = in_path.parent.relative_to(base_root)
                except ValueError:
                    rel_parent = None

            out_path = self._build_output_path(in_path, out_root, opts.output_format, rel_parent)
            try:
                size_bytes = in_path.stat().st_size
            except OSError:
                size_bytes = 0

            task = TranscodeTask(
                id=uuid.uuid4().hex[:10],
                task_type="video",
                input_path=str(in_path),
                output_path=str(out_path),
                file_name=in_path.name,
                options=dict(options_dict),
                input_size_bytes=size_bytes,
                total_passes=2 if opts.rate_control == "abr_2pass" else 1,
            )
            with self._lock:
                self._tasks[task.id] = task
                self._task_order.append(task.id)
            created.append(task)
            self._emit("task_update", task.to_dict())

        with self._lock:
            self._dispatch_locked()

        return [t.to_dict() for t in created]

    def submit_audio_tasks(
        self,
        input_paths: list[str],
        options_dict: dict[str, Any],
        output_dir: str | None = None,
        base_dir: str | None = None,
    ) -> list[dict[str, Any]]:
        """Submit one or more files for standalone audio encoding."""
        if not input_paths:
            raise ValueError("请至少选择一个输入音频或视频文件。")

        opts = AudioEncodeOptions.from_dict(options_dict)
        out_root = Path(output_dir).expanduser().resolve() if output_dir else self.default_output_dir
        out_root.mkdir(parents=True, exist_ok=True)
        base_root = Path(base_dir).expanduser().resolve() if base_dir else None

        created: list[TranscodeTask] = []
        for raw_in in input_paths:
            in_path = Path(raw_in).expanduser().resolve()
            if not in_path.exists() or not in_path.is_file():
                raise FileNotFoundError(f"输入文件不存在: {in_path}")

            rel_parent: Path | None = None
            if base_root:
                try:
                    rel_parent = in_path.parent.relative_to(base_root)
                except ValueError:
                    rel_parent = None

            out_path = self._build_output_path(
                in_path,
                out_root,
                opts.file_extension,
                rel_parent,
                collision_tag="audio",
            )
            try:
                size_bytes = in_path.stat().st_size
            except OSError:
                size_bytes = 0

            task = TranscodeTask(
                id=uuid.uuid4().hex[:10],
                task_type="audio",
                input_path=str(in_path),
                output_path=str(out_path),
                file_name=in_path.name,
                options=dict(options_dict),
                input_size_bytes=size_bytes,
                total_passes=1,
            )
            with self._lock:
                self._tasks[task.id] = task
                self._task_order.append(task.id)
            created.append(task)
            self._emit("task_update", task.to_dict())

        with self._lock:
            self._dispatch_locked()

        return [t.to_dict() for t in created]

    def submit_mux_task(
        self,
        mux_options_dict: dict[str, Any],
        output_dir: str | None = None,
    ) -> dict[str, Any]:
        """Submit a video + audio + subtitle muxing task into MP4 or MKV."""
        opts = MuxOptions.from_dict(mux_options_dict)
        if not opts.video_path:
            raise ValueError("请先选择一个主视频文件。")

        in_video = Path(opts.video_path).expanduser().resolve()
        if not in_video.is_file():
            raise FileNotFoundError(f"主视频文件不存在: {in_video}")

        out_root = Path(output_dir).expanduser().resolve() if output_dir else self.default_output_dir
        out_root.mkdir(parents=True, exist_ok=True)

        custom_stem = Path(opts.output_name).stem if opts.output_name else f"{in_video.stem}_muxed"
        out_path = self._build_output_path(
            in_video,
            out_root,
            opts.output_format,
            custom_stem=custom_stem,
            collision_tag="muxed",
        )

        # Validate early before queueing so user gets immediate feedback
        build_mux_command(opts, out_path, video_media_info=None, include_progress=False, validate_files=True)

        total_in_bytes = 0
        for p_str in [opts.video_path] + [t.path for t in opts.audio_tracks] + [t.path for t in opts.subtitle_tracks]:
            try:
                total_in_bytes += Path(p_str).expanduser().resolve().stat().st_size
            except OSError:
                pass

        task = TranscodeTask(
            id=uuid.uuid4().hex[:10],
            task_type="mux",
            input_path=str(in_video),
            output_path=str(out_path),
            file_name=out_path.name,
            options=dict(mux_options_dict),
            input_size_bytes=total_in_bytes,
            total_passes=1,
        )
        with self._lock:
            self._tasks[task.id] = task
            self._task_order.append(task.id)
        self._emit("task_update", task.to_dict())

        with self._lock:
            self._dispatch_locked()

        return task.to_dict()

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                raise KeyError(f"任务不存在: {task_id}")
            if task.status == "queued":
                task.status = "cancelled"
                task.finished_at = time.time()
                task.error = "已取消"
                self._emit("task_update", task.to_dict())
                return task.to_dict()
            if task.status == "running":
                task.status = "cancelled"
                task.error = "已取消"
                proc = self._processes.get(task_id)
                if proc and proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                self._emit("task_update", task.to_dict())
                return task.to_dict()
            return task.to_dict()

    def retry_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                raise KeyError(f"任务不存在: {task_id}")
            if task.status in ("running", "queued"):
                return task.to_dict()
            task.status = "queued"
            task.progress = 0.0
            task.speed = ""
            task.fps = 0.0
            task.eta_seconds = None
            task.output_size_bytes = 0
            task.pass_index = 0
            task.pass_label = ""
            task.error = ""
            task.started_at = None
            task.finished_at = None
            self._emit("task_update", task.to_dict())
            self._dispatch_locked()
            return task.to_dict()

    def remove_task(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            if task.status == "running":
                self.cancel_task(task_id)
            self._tasks.pop(task_id, None)
            if task_id in self._task_order:
                self._task_order.remove(task_id)
        self._emit("task_removed", {"id": task_id})

    def clear_finished(self) -> int:
        removed_ids: list[str] = []
        with self._lock:
            for tid in list(self._task_order):
                t = self._tasks.get(tid)
                if t and t.status in ("completed", "failed", "cancelled"):
                    self._tasks.pop(tid, None)
                    self._task_order.remove(tid)
                    removed_ids.append(tid)
        for tid in removed_ids:
            self._emit("task_removed", {"id": tid})
        return len(removed_ids)

    def _dispatch_locked(self) -> None:
        if self._shutdown:
            return
        while self._running_count < self._max_workers:
            next_task = None
            for tid in self._task_order:
                t = self._tasks.get(tid)
                if t and t.status == "queued":
                    next_task = t
                    break
            if not next_task:
                break
            next_task.status = "running"
            next_task.started_at = time.time()
            self._running_count += 1
            self._emit("task_update", next_task.to_dict())
            worker = threading.Thread(
                target=self._run_task, args=(next_task.id,), daemon=True
            )
            worker.start()

    def _execute_ffmpeg_pass(
        self,
        task: TranscodeTask,
        cmd: list[str],
        pass_index: int,
        total_passes: int,
        stderr_lines: list[str],
    ) -> int:
        """Run a single FFmpeg process and stream progress into task state."""
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **get_subprocess_kwargs(),
        )
        with self._lock:
            self._processes[task.id] = proc
            if task.status == "cancelled":
                proc.terminate()

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            try:
                for line in proc.stderr:
                    stripped = line.strip()
                    if stripped:
                        stderr_lines.append(stripped)
                        if len(stderr_lines) > 60:
                            stderr_lines.pop(0)
            finally:
                proc.stderr.close()

        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stderr_thread.start()

        assert proc.stdout is not None
        last_emit = 0.0
        speed_num = 0.0
        pass_span = 100.0 / max(1, total_passes)
        pass_base = (pass_index - 1) * pass_span

        try:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip()

                if key == "fps":
                    try:
                        task.fps = float(val)
                    except ValueError:
                        pass
                elif key == "speed":
                    task.speed = val
                    m = re.match(r"([0-9\.]+)x", val)
                    if m:
                        try:
                            speed_num = float(m.group(1))
                        except ValueError:
                            speed_num = 0.0
                elif key == "total_size":
                    # Only track output file size on the final pass
                    if pass_index == total_passes:
                        try:
                            task.output_size_bytes = int(val)
                        except ValueError:
                            pass
                elif key in ("out_time_us", "out_time_ms"):
                    try:
                        micros = int(val)
                        elapsed_sec = micros / 1_000_000.0
                        if task.duration > 0:
                            local_frac = min(0.995, max(0.0, elapsed_sec / task.duration))
                            task.progress = min(99.5, pass_base + local_frac * pass_span)
                            if speed_num > 0:
                                remaining_this_pass = max(0.0, task.duration - elapsed_sec)
                                remaining_future_passes = (total_passes - pass_index) * task.duration
                                task.eta_seconds = (remaining_this_pass + remaining_future_passes) / speed_num
                    except ValueError:
                        pass
                elif key == "progress":
                    now = time.time()
                    if val == "end" or now - last_emit >= 0.25:
                        last_emit = now
                        self._emit("task_update", task.to_dict())
        finally:
            proc.stdout.close()

        return_code = proc.wait()
        stderr_thread.join(timeout=2)
        return return_code

    def _run_task(self, task_id: str) -> None:
        stderr_lines: list[str] = []
        temp_pass_dir: str | None = None
        try:
            task = self.get_task(task_id)
            if not task:
                return

            commands: list[list[str]] = []
            meta: dict[str, Any] = {}

            if task.task_type == "audio":
                media_info = probe_media(task.input_path)
                opts = AudioEncodeOptions.from_dict(task.options)
                cmd, meta = build_audio_command(
                    task.input_path,
                    task.output_path,
                    opts,
                    media_info=media_info,
                    include_progress=True,
                )
                commands = [cmd]
            elif task.task_type == "mux":
                media_info = probe_media(task.input_path)
                opts = MuxOptions.from_dict(task.options)
                cmd, meta = build_mux_command(
                    opts,
                    task.output_path,
                    video_media_info=media_info,
                    include_progress=True,
                    validate_files=True,
                )
                commands = [cmd]
            else:
                media_info = probe_media(task.input_path)
                opts = TranscodeOptions.from_dict(task.options)
                passlog_prefix: Path | None = None
                if opts.rate_control == "abr_2pass":
                    temp_pass_dir = tempfile.mkdtemp(prefix=f"vts_2pass_{task_id}_")
                    passlog_prefix = Path(temp_pass_dir) / "ffmpeg2pass"
                commands, meta = build_ffmpeg_commands(
                    task.input_path,
                    task.output_path,
                    opts,
                    self.detector,
                    media_info=media_info,
                    include_progress=True,
                    passlog_prefix=passlog_prefix,
                )

            total_passes = len(commands)
            with self._lock:
                task.duration = float(meta.get("effective_duration") or 0.0)
                task.resolved_encoder = str(meta.get("resolved_encoder") or "")
                task.resolved_backend = str(meta.get("resolved_backend") or "cpu")
                task.is_hardware = bool(meta.get("is_hardware"))
                task.target_video_bitrate_kbps = meta.get("target_video_bitrate_kbps")
                task.total_passes = total_passes
                task.command = commands[-1]
                self._emit("task_update", task.to_dict())

            return_code = 0
            for idx, cmd in enumerate(commands, start=1):
                with self._lock:
                    if task.status == "cancelled":
                        break
                    task.pass_index = idx
                    if total_passes == 2:
                        task.pass_label = "Pass 1/2 (分析)" if idx == 1 else "Pass 2/2 (编码)"
                    else:
                        task.pass_label = ""
                    self._emit("task_update", task.to_dict())

                return_code = self._execute_ffmpeg_pass(
                    task=task,
                    cmd=cmd,
                    pass_index=idx,
                    total_passes=total_passes,
                    stderr_lines=stderr_lines,
                )
                if return_code != 0 or task.status == "cancelled":
                    break
                if total_passes == 2 and idx == 1:
                    with self._lock:
                        task.progress = 50.0
                        self._emit("task_update", task.to_dict())

            out_file = Path(task.output_path)
            with self._lock:
                self._processes.pop(task_id, None)
                if task.status == "cancelled":
                    task.finished_at = time.time()
                    try:
                        if out_file.exists():
                            out_file.unlink()
                    except OSError:
                        pass
                elif return_code == 0 and out_file.exists():
                    task.status = "completed"
                    task.progress = 100.0
                    task.eta_seconds = 0.0
                    task.pass_label = "2-pass 完成" if total_passes == 2 else ""
                    task.output_size_bytes = out_file.stat().st_size
                    task.finished_at = time.time()
                else:
                    task.status = "failed"
                    task.finished_at = time.time()
                    err_tail = " | ".join(stderr_lines[-5:]) if stderr_lines else f"FFmpeg 退出码 {return_code}"
                    task.error = err_tail
                self._emit("task_update", task.to_dict())

        except Exception as exc:
            with self._lock:
                task = self._tasks.get(task_id)
                if task and task.status != "cancelled":
                    task.status = "failed"
                    task.error = str(exc)
                    task.finished_at = time.time()
                    self._emit("task_update", task.to_dict())
        finally:
            if temp_pass_dir:
                shutil.rmtree(temp_pass_dir, ignore_errors=True)
            with self._lock:
                self._processes.pop(task_id, None)
                self._running_count = max(0, self._running_count - 1)
                self._dispatch_locked()

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown = True
            for proc in list(self._processes.values()):
                if proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
