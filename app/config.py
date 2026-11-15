"""Runtime configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)


def _get_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "on"}


def _get_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _get_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass
class Settings:
    """Runtime settings. Construct via :func:`load_settings`."""

    db_path: Path = field(default_factory=lambda: DATA_DIR / "anpr.db")
    captures_dir: Path = field(default_factory=lambda: DATA_DIR / "captures")
    recognition_backend: str = "yolov8_easyocr"
    yolov8_plate_weights: Path = field(default_factory=lambda: DATA_DIR / "models" / "license_plate_detector.pt")
    yolo_device: str = "cpu"
    yolo_confidence: float = 0.4
    yolo_iou: float = 0.45
    yolo_input_size: int = 640
    fastalpr_detector: str = "yolo-v9-t-384-license-plate-end2end"
    fastalpr_ocr: str = "cct-xs-v2-global-model"
    roboflow_api_key: str = ""
    roboflow_project: str = ""
    roboflow_model: str = ""
    roboflow_version: str = ""
    min_confidence: float = 0.5
    cooldown_sec: int = 60
    save_images: bool = False
    display_tz: str = "Asia/Kolkata"
    mock_plate: str = "TN09AB1234"
    mock_confidence: float = 0.95


def load_settings() -> Settings:
    """Build settings from environment (re-read on each call)."""
    return Settings(
        db_path=Path(os.environ.get("ANPR_DB_PATH", str(DATA_DIR / "anpr.db"))),
        captures_dir=Path(os.environ.get("ANPR_CAPTURES_DIR", str(DATA_DIR / "captures"))),
        recognition_backend=os.environ.get("ANPR_RECOGNITION_BACKEND", "yolov8_easyocr").strip().lower(),
        yolov8_plate_weights=Path(os.environ.get("ANPR_YOLOV8_PLATE_WEIGHTS", str(DATA_DIR / "models" / "license_plate_detector.pt"))),
        yolo_device=os.environ.get("ANPR_YOLO_DEVICE", "cpu").strip(),
        yolo_confidence=_get_float("ANPR_YOLO_CONFIDENCE", 0.4),
        yolo_iou=_get_float("ANPR_YOLO_IOU", 0.45),
        yolo_input_size=_get_int("ANPR_YOLO_INPUT_SIZE", 640),
        fastalpr_detector=os.environ.get("ANPR_FASTALPR_DETECTOR", "yolo-v9-t-384-license-plate-end2end"),
        fastalpr_ocr=os.environ.get("ANPR_FASTALPR_OCR", "cct-xs-v2-global-model"),
        roboflow_api_key=os.environ.get("ROBOFLOW_API_KEY", ""),
        roboflow_project=os.environ.get("ROBOFLOW_PROJECT", ""),
        roboflow_model=os.environ.get("ROBOFLOW_MODEL", ""),
        roboflow_version=os.environ.get("ROBOFLOW_VERSION", ""),
        min_confidence=_get_float("ANPR_MIN_CONFIDENCE", 0.5),
        cooldown_sec=_get_int("ANPR_COOLDOWN_SEC", 60),
        save_images=_get_bool("ANPR_SAVE_IMAGES", False),
        display_tz=os.environ.get("ANPR_TZ", "Asia/Kolkata"),
        mock_plate=os.environ.get("ANPR_MOCK_PLATE", "TN09AB1234"),
        mock_confidence=_get_float("ANPR_MOCK_CONFIDENCE", 0.95),
    )
