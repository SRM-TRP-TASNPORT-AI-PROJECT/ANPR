"""Recognition adapters — detector/OCR behind a swappable interface.

Backends
--------
- ``mock`` (default): deterministic fake reads for UI/demo/testing.
  Never claims real recognition.
- ``fastalpr``: local FastALPR (YOLO plate detector + CCT OCR via ONNX
  Runtime). Models are *global*, not trained specifically on Indian
  plates — accuracy on Indian plates must be measured by the owner
  (see README "Model evaluation").
- ``roboflow``: hosted Roboflow inference (opt-in). Frames are sent to
  Roboflow's cloud; the API key is read server-side from
  ``ROBOFLOW_API_KEY`` and never reaches the browser. Requires explicit
  owner consent before enabling.

To add a backend, implement :class:`RecognitionAdapter` and register it
in :func:`build_adapter`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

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
    if backend == "fastalpr":
        return FastALPRAdapter(settings.fastalpr_detector, settings.fastalpr_ocr)
    if backend == "roboflow":
        return RoboflowAdapter(settings)
    return MockAdapter(settings.mock_plate, settings.mock_confidence)
