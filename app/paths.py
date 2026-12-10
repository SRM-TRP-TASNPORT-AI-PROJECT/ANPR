"""Filesystem locations that work in dev, tests and the frozen Windows app."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_dir() -> Path:
    """Folder holding bundled read-only resources (static UI, bundled model)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """Writable per-user data folder (DB, crops, config, logs, user models)."""
    override = os.environ.get("ANPR_DATA_DIR")
    if override:
        path = Path(override)
    elif is_frozen() and os.name == "nt":
        path = Path(os.environ.get("APPDATA", str(Path.home()))) / "SRM-ANPR"
    elif is_frozen():
        path = Path.home() / ".srm-anpr"
    else:
        path = resource_dir() / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def user_model_path() -> Path:
    return data_dir() / "models" / "plate_detector.onnx"


def bundled_model_path() -> Path:
    return resource_dir() / "models" / "plate_detector.onnx"


def active_model_path() -> Path | None:
    """User-installed model wins over the one bundled with the installer."""
    for p in (user_model_path(), bundled_model_path()):
        if p.is_file():
            return p
    return None
