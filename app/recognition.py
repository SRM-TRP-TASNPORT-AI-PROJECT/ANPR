"""Recognition adapters — detector/OCR behind a swappable interface.

Backends
--------
- ``yolov8_easyocr`` (default): local YOLOv8 plate detector with EasyOCR,
  adapted from the selected ComputerVisionEng pipeline.
- ``mock``: deterministic fake reads for UI/demo/testing only.
- ``fastalpr``: optional local FastALPR detector/OCR backend.
- ``roboflow``: hosted Roboflow inference (opt-in). Frames are sent to
  Roboflow's cloud; the API key is read server-side from
  ``ROBOFLOW_API_KEY`` and never reaches the browser. Requires explicit
  owner consent before enabling.

To add a backend, implement :class:`RecognitionAdapter` and register it
in :func:`build_adapter`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import cv2
import numpy as np

from .config import Settings


@dataclass
class PlateRead:
    """One plate read from a frame."""

    text: str  # raw OCR text (unnormalised)
    confidence: float  # OCR confidence 0..1
    detection_confidence: float | None = None
    box: list[int] | None = None  # [x1, y1, x2, y2] in frame coords


@dataclass
class RecognitionResult:
    """All plate reads found in one frame (may be empty)."""

    reads: list[PlateRead]
    backend: str


class RecognitionAdapter(Protocol):
    """Interface every backend implements."""

    name: str

    def recognize(self, frame: np.ndarray) -> RecognitionResult: ...

    def health(self) -> dict: ...


class MockAdapter:
    """Deterministic fake backend for demos and automated tests."""

    name = "mock"

    def __init__(self, plate: str = "TN09AB1234", confidence: float = 0.95):
        self._plate = plate
        self._confidence = confidence

    def recognize(self, frame: np.ndarray) -> RecognitionResult:
        return RecognitionResult(
            reads=[
                PlateRead(
                    text=self._plate,
                    confidence=self._confidence,
                    detection_confidence=0.99,
                    box=[10, 10, 110, 60],
                )
            ],
            backend=self.name,
        )

    def health(self) -> dict:
        return {"backend": self.name, "available": True, "note": "mock — not real recognition"}


class YOLOv8EasyOCRAdapter:
    """Local YOLOv8 plate detector followed by EasyOCR on plate crops.

    The upstream ComputerVisionEng repository does not contain its custom
    plate-detector checkpoint. Supply that separately; it is never fetched
    implicitly by this adapter.
    """

    name = "yolov8_easyocr"

    def __init__(self, settings: Settings):
        self._weights = settings.yolov8_plate_weights
        self._device = settings.yolo_device
        self._confidence = settings.yolo_confidence
        self._iou = settings.yolo_iou
        self._image_size = settings.yolo_input_size
        self._model: Any = None
        self._reader: Any = None
        self._error: str | None = None

    def _ensure(self) -> bool:
        if self._error or (self._model is not None and self._reader is not None):
            return self._error is None
        try:
            if not self._weights.is_file():
                raise FileNotFoundError(
                    f"YOLOv8 plate weights not found at {self._weights}. "
                    "The upstream repo does not include the checkpoint; obtain "
                    "it from the model author and set ANPR_YOLOV8_PLATE_WEIGHTS."
                )
            import easyocr  # type: ignore[import-not-found,import-untyped]
            from ultralytics import YOLO  # type: ignore[import-not-found]

            self._model = YOLO(str(self._weights))
            self._reader = easyocr.Reader(["en"], gpu=self._device.lower() != "cpu")
        except Exception as exc:  # noqa: BLE001 - returned via health and API
            self._model = self._reader = None
            self._error = f"{type(exc).__name__}: {exc}"
        return self._error is None

    def recognize(self, frame: np.ndarray) -> RecognitionResult:
        if not self._ensure():
            raise RuntimeError(f"YOLOv8 + EasyOCR unavailable: {self._error}")
        model, reader = self._model, self._reader
        if model is None or reader is None:
            raise RuntimeError("Recognition model initialization failed")
        try:
            predictions = model.predict(
                source=frame,
                conf=self._confidence,
                iou=self._iou,
                imgsz=self._image_size,
                device=None if self._device.lower() == "auto" else self._device,
                verbose=False,
            )
            reads: list[PlateRead] = []
            for prediction in predictions or []:
                boxes = getattr(prediction, "boxes", None)
                if boxes is None:
                    continue
                for box_obj in boxes:
                    coords = box_obj.xyxy[0].tolist()
                    x1, y1, x2, y2 = [round(float(v)) for v in coords]
                    height, width = frame.shape[:2]
                    x1, x2 = max(0, x1), min(width, x2)
                    y1, y2 = max(0, y1), min(height, y2)
                    if x2 <= x1 or y2 <= y1:
                        continue

                    crop = frame[y1:y2, x1:x2]
                    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                    _, thresholded = cv2.threshold(gray, 64, 255, cv2.THRESH_BINARY_INV)
                    # Try the upstream-style thresholded crop first, then
                    # grayscale as a fallback; choose the clearest OCR line.
                    candidates: list[tuple[Any, str, float]] = []
                    for ocr_image in (thresholded, gray):
                        candidates.extend(reader.readtext(ocr_image) or [])
                    if not candidates:
                        continue
                    _, text, ocr_confidence = max(candidates, key=lambda row: float(row[2]))
                    reads.append(PlateRead(
                        text=str(text),
                        confidence=float(ocr_confidence),
                        detection_confidence=float(box_obj.conf[0].item()),
                        box=[x1, y1, x2, y2],
                    ))
            return RecognitionResult(reads=reads, backend=self.name)
        except Exception as exc:
            raise RuntimeError(f"YOLOv8 + EasyOCR inference failed: {exc}") from exc

    def health(self) -> dict:
        available = self._ensure()
        return {
            "backend": self.name,
            "available": available,
            "detector": "YOLOv8 custom plate detector",
            "ocr": "EasyOCR (English)",
            "weights": str(self._weights),
            "weights_present": self._weights.is_file(),
            "device": self._device,
            "error": self._error,
        }


class EngineAdapter:
    """Single-photo recognition through the Phase 2 engine (used by /api/recognize)."""

    name = "engine"

    def __init__(self, settings: Settings):
        self._settings = settings
        self._pipe = None
        self._error: str | None = None

    def _ensure(self):
        if self._pipe is None and self._error is None:
            try:
                from .engine import factory
                from .engine.pipeline import ANPRPipeline, EngineConfig

                cfg = EngineConfig(det_conf=self._settings.yolo_confidence)
                self._pipe = ANPRPipeline(cfg, factory.get_detector(cfg), factory.get_ocr(cfg))
            except Exception as exc:  # noqa: BLE001 - surfaced through health()
                self._error = f"{type(exc).__name__}: {exc}"
        return self._pipe

    def recognize(self, frame: np.ndarray) -> RecognitionResult:
        pipe = self._ensure()
        if pipe is None:
            raise RuntimeError(f"Engine unavailable: {self._error}")
        reads = []
        for det, r in pipe.read_once(frame):
            if not r.raw_text:
                continue
            reads.append(PlateRead(
                text=r.plate if r.valid else r.raw_text, confidence=r.confidence,
                detection_confidence=det.conf if det else None,
                box=list(det.box) if det else None,
            ))
        return RecognitionResult(reads=reads, backend=self.name)

    def health(self) -> dict:
        from .paths import active_model_path

        path = active_model_path()
        return {
            "backend": self.name, "available": path is not None and self._error is None,
            "detector": "ONNX Runtime YOLO", "ocr": "RapidOCR (PP-OCR)",
            "model": str(path) if path else None, "error": self._error or (None if path else "no model installed"),
        }


class FastALPRAdapter:
    """Local FastALPR backend (lazy import; models download on first use)."""

    name = "fastalpr"

    def __init__(self, detector: str, ocr: str):
        self._detector = detector
        self._ocr = ocr
        self._alpr = None
        self._error: str | None = None

    def _ensure(self):
        if self._alpr is None and self._error is None:
            try:
                from fast_alpr import ALPR  # type: ignore[import-not-found,import-untyped]

                self._alpr = ALPR(
                    detector_model=self._detector, ocr_model=self._ocr
                )
            except Exception as exc:  # noqa: BLE001 — surfaced via health()
                self._error = f"{type(exc).__name__}: {exc}"
        return self._alpr

    def recognize(self, frame: np.ndarray) -> RecognitionResult:
        alpr = self._ensure()
        if alpr is None:
            raise RuntimeError(f"FastALPR unavailable: {self._error}")
        results = alpr.predict(frame)
        reads = []
        for r in results or []:
            # fast-alpr returns objects with .ocr.text/.confidence and
            # .detection.confidence/.coordinates across versions; be lenient.
            ocr = getattr(r, "ocr", None)
            text = getattr(ocr, "text", "") if ocr else ""
            conf = float(getattr(ocr, "confidence", 0.0) or 0.0)
            det = getattr(r, "detection", None)
            det_conf = float(getattr(det, "confidence", 0.0) or 0.0) if det else None
            coords = getattr(det, "coordinates", None) if det else None
            box = list(coords) if coords is not None else None
            reads.append(
                PlateRead(
                    text=text or "",
                    confidence=conf,
                    detection_confidence=det_conf,
                    box=box,
                )
            )
        return RecognitionResult(reads=reads, backend=self.name)

    def health(self) -> dict:
        self._ensure()
        return {
            "backend": self.name,
            "available": self._alpr is not None,
            "detector": self._detector,
            "ocr": self._ocr,
            "error": self._error,
        }


class RoboflowAdapter:
    """Hosted Roboflow inference (opt-in, server-side key only).

    NOTE: enabling this backend sends camera frames to Roboflow's cloud.
    Only enable with the owner's explicit consent.
    """

    name = "roboflow"

    def __init__(self, settings: Settings):
        self._s = settings

    def recognize(self, frame: np.ndarray) -> RecognitionResult:  # pragma: no cover
        raise NotImplementedError(
            "Roboflow backend is configured but not implemented in this "
            "prototype. Set ANPR_RECOGNITION_BACKEND=mock or fastalpr, or "
            "contribute a Roboflow client here. The API key must stay "
            "server-side (ROBOFLOW_API_KEY)."
        )

    def health(self) -> dict:
        configured = bool(
            self._s.roboflow_api_key
            and self._s.roboflow_project
            and self._s.roboflow_model
        )
        return {
            "backend": self.name,
            "available": False,
            "configured": configured,
            "note": "hosted inference sends frames to Roboflow; opt-in only",
        }


def build_adapter(settings: Settings) -> RecognitionAdapter:
    """Create the adapter selected by ``ANPR_RECOGNITION_BACKEND``."""
    backend = (settings.recognition_backend or "mock").strip().lower()
    if backend == "engine":
        return EngineAdapter(settings)
    if backend in {"yolov8_easyocr", "yolov8", "easyocr"}:
        return YOLOv8EasyOCRAdapter(settings)
    if backend == "fastalpr":
        return FastALPRAdapter(settings.fastalpr_detector, settings.fastalpr_ocr)
    if backend == "roboflow":
        return RoboflowAdapter(settings)
    return MockAdapter(settings.mock_plate, settings.mock_confidence)
