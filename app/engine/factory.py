"""Shared detector / OCR instances (one ONNX session per model, thread-safe to share)."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from ..paths import active_model_path
from .detector import OnnxPlateDetector
from .ocr import RapidOCRBackend
from .pipeline import EngineConfig

log = logging.getLogger(__name__)

_lock = threading.Lock()
_detector: tuple[tuple, OnnxPlateDetector] | None = None
_ocr: tuple[int, RapidOCRBackend] | None = None


class ModelMissingError(RuntimeError):
    """No plate-detector .onnx is installed."""


def get_detector(cfg: EngineConfig, model_path: Path | None = None) -> OnnxPlateDetector:
    global _detector
    path = model_path or active_model_path()
    if path is None or not Path(path).is_file():
        raise ModelMissingError(
            "No plate detector model installed. Open Settings > Model and upload a .onnx file."
        )
    key = (str(path), Path(path).stat().st_mtime_ns, cfg.det_conf, cfg.det_iou, cfg.threads)
    with _lock:
        if _detector is None or _detector[0] != key:
            log.info("Loading detector %s", path)
            _detector = (key, OnnxPlateDetector(path, cfg.det_conf, cfg.det_iou, cfg.det_input_size, cfg.threads))
        return _detector[1]


def get_ocr(cfg: EngineConfig) -> RapidOCRBackend:
    global _ocr
    with _lock:
        if _ocr is None or _ocr[0] != cfg.threads:
            _ocr = (cfg.threads, RapidOCRBackend(cfg.threads))
        return _ocr[1]


def reset() -> None:
    """Drop cached models (after a model swap)."""
    global _detector
    with _lock:
        _detector = None
