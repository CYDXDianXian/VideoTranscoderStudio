"""Runtime path helpers supporting both development mode and PyInstaller frozen bundles."""

from __future__ import annotations

import sys
from pathlib import Path


APP_DIR_NAME = "VideoTranscoderStudio"


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def get_project_root() -> Path:
    """Return the repository root in development mode."""
    return Path(__file__).resolve().parent.parent


def get_resource_dir() -> Path:
    """Return the read-only resource directory (contains static/ and optional bundled bin/)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return get_project_root()


def get_resource_path(relative_path: str | Path) -> Path:
    """Resolve a bundled resource path (compatible with PyInstaller sys._MEIPASS)."""
    return (get_resource_dir() / relative_path).resolve()


def get_executable_dir() -> Path:
    """Return the directory containing the running executable (or repo root in dev mode)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return get_project_root()


def get_data_dir(custom_dir: str | Path | None = None) -> Path:
    """Return the writable data directory for outputs/.

    In frozen mode, defaults to ~/VideoTranscoderStudio so the app never tries
    to write into read-only .app bundles or temporary extraction directories.
    In development mode, defaults to the project root.
    """
    if custom_dir:
        return Path(custom_dir).expanduser().resolve()
    if is_frozen():
        return (Path.home() / APP_DIR_NAME).resolve()
    return get_project_root()
