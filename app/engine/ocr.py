"""OCR layer: RapidOCR (PP-OCR models on ONNX Runtime) behind a small protocol.

RapidOCR runs the same PaddleOCR PP-OCR models without installing
``paddlepaddle`` — smaller, CPU friendly and PyInstaller friendly.  Another
engine can be added by implementing :class:`OCRBackend`.

``read_plate`` tries several preprocessed variants of one crop and returns the
read whose *parsed* Indian plate is cheapest/most confident.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Protocol

import cv2
import numpy as np

from .plates_in import PlateParse, normalize_text, parse_plate
from .preprocess import PlateVariants

log = logging.getLogger(__name__)


@dataclass
class OCRLine:
    text: str
    confidence: float
    box: list[list[float]] | None = None  # 4 corner points in crop coords


@dataclass
class PlateRead:
    """Best interpretation of one plate crop."""

    raw_text: str
    plate: str  # corrected plate, "" if no valid parse
    valid: bool
    confidence: float  # OCR confidence * correction penalty, 0..1
    ocr_confidence: float  # raw OCR confidence
    parse: PlateParse
    variant: str = ""
    lines: list[OCRLine] = field(default_factory=list)


class OCRBackend(Protocol):
    def read(self, image: np.ndarray, detect: bool = True) -> list[OCRLine]:
        """OCR an image. ``detect=False`` skips text detection (single tight line)."""
        ...


class RapidOCRBackend:
    """RapidOCR (ONNX) engine, created lazily on first use."""

    def __init__(self, threads: int = 2):
        self._threads = threads
        self._engine = None

    def _ensure(self):
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR  # lazy import

            self._engine = RapidOCR(
                intra_op_num_threads=self._threads, inter_op_num_threads=1, use_cls=False
            )
        return self._engine

    def read(self, image: np.ndarray, detect: bool = True) -> list[OCRLine]:
        engine = self._ensure()
        if not detect:  # recognition only: ~5-10x faster on a tight plate line
            if image.ndim == 2:
                image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
            result, _ = engine(image, use_det=False, use_cls=False, use_rec=True)
            return [OCRLine(str(r[0]), float(r[1])) for r in result or []]
        result, _ = engine(image, use_cls=False)
        lines: list[OCRLine] = []
        for item in result or []:
            box, text, score = item[0], item[1], item[2]
            lines.append(OCRLine(str(text), float(score), [list(map(float, p)) for p in box]))
        return lines


def merge_lines(lines: list[OCRLine]) -> tuple[str, float]:
    """Join OCR boxes in reading order (top row first, left to right).

    Handles two-line plates: boxes whose vertical centres are close belong to
    one row. Returns ``(text, mean_confidence_weighted_by_length)``.
    """
    items = []
    for ln in lines:
        if not normalize_text(ln.text):
            continue
        if ln.box:
            ys = [p[1] for p in ln.box]
            xs = [p[0] for p in ln.box]
            items.append((sum(ys) / 4, min(ys), max(ys), min(xs), ln))
        else:
            items.append((0.0, 0.0, 1.0, float(len(items)), ln))
    if not items:
        return "", 0.0
    items.sort(key=lambda t: t[0])
    rows: list[list[tuple]] = []
    for it in items:
        if rows:
            prev = rows[-1]
            row_h = max(r[2] - r[1] for r in prev)
            if abs(it[0] - sum(r[0] for r in prev) / len(prev)) < 0.5 * max(row_h, 1.0):
                prev.append(it)
                continue
        rows.append([it])
    ordered = [it[4] for row in rows for it in sorted(row, key=lambda t: t[3])]
    text = "".join(normalize_text(ln.text) for ln in ordered)
    weights = [max(1, len(normalize_text(ln.text))) for ln in ordered]
    conf = sum(ln.confidence * w for ln, w in zip(ordered, weights)) / sum(weights)
    return text, float(conf)


def read_plate(
    variants: PlateVariants, backend: OCRBackend, *, early_exit_conf: float = 0.93
) -> PlateRead:
    """OCR the variants of one crop and keep the best parsed plate.

    Order: fast recognition-only pass (single-line plates), then full
    detect+recognise passes on progressively different renderings.  Stops as
    soon as a clean, confident, uncorrected plate is found.
    """
    best: PlateRead | None = None
    plan: list[tuple[str, np.ndarray, bool]] = []
    if not variants.two_line:
        plan.append(("enhanced-fast", variants.enhanced, False))
    plan += [("enhanced", variants.enhanced, True), ("color", variants.color, True),
             ("threshold", variants.threshold, True)]
    for name, img, detect in plan:
        try:
            lines = backend.read(img, detect)
        except Exception as exc:  # noqa: BLE001 - never let one bad crop kill the stream
            log.warning("OCR failed on variant %s: %s", name, exc)
            continue
        text, ocr_conf = merge_lines(lines)
        parsed = parse_plate(text)
        conf = ocr_conf * parsed.confidence_factor if parsed.valid else ocr_conf * 0.5
        cand = PlateRead(text, parsed.plate, parsed.valid, float(conf), ocr_conf, parsed, name, lines)
        if best is None or _better(cand, best):
            best = cand
        if best.valid and best.confidence >= early_exit_conf and best.parse.corrections == 0:
            break
    return best or PlateRead("", "", False, 0.0, 0.0, parse_plate(""), "")


def _better(a: PlateRead, b: PlateRead) -> bool:
    if a.valid != b.valid:
        return a.valid
    return a.confidence > b.confidence
