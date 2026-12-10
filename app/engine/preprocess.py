"""Plate-crop preprocessing: perspective/skew fix, contrast, denoise, threshold.

``prepare_variants`` returns several renderings of the same crop.  OCR runs on
each and the best parsed read wins, which is far more robust than betting on a
single threshold across glare, shadow and dirty plates.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

TARGET_HEIGHT = 80  # px; OCR models like ~32-96px tall text lines
MAX_WIDTH = 640


def crop_with_margin(frame: np.ndarray, box: tuple[int, int, int, int], margin: float = 0.06) -> np.ndarray:
    """Crop ``box`` from ``frame`` with a small proportional margin."""
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = box
    mx, my = int((x2 - x1) * margin), int((y2 - y1) * margin)
    x1, y1 = max(0, x1 - mx), max(0, y1 - my)
    x2, y2 = min(w, x2 + mx), min(h, y2 + my)
    return frame[y1:y2, x1:x2]


def _order_points(pts: np.ndarray) -> np.ndarray:
    rect = np.zeros((4, 2), dtype=np.float32)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    rect[0], rect[2] = pts[np.argmin(s)], pts[np.argmax(s)]
    rect[1], rect[3] = pts[np.argmin(d)], pts[np.argmax(d)]
    return rect


def _perspective_correct(crop: np.ndarray) -> np.ndarray | None:
    """Warp the plate rectangle to a fronto-parallel view if one is found."""
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    gray = cv2.bilateralFilter(gray, 7, 50, 50)
    edges = cv2.Canny(gray, 60, 160)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    crop_area = crop.shape[0] * crop.shape[1]
    best = max(contours, key=cv2.contourArea)
    if cv2.contourArea(best) < 0.35 * crop_area:
        return None
    peri = cv2.arcLength(best, True)
    approx = cv2.approxPolyDP(best, 0.03 * peri, True)
    if len(approx) != 4 or not cv2.isContourConvex(approx):
        return None
    quad = _order_points(approx.reshape(4, 2).astype(np.float32))
    width = int(max(np.linalg.norm(quad[0] - quad[1]), np.linalg.norm(quad[3] - quad[2])))
    height = int(max(np.linalg.norm(quad[0] - quad[3]), np.linalg.norm(quad[1] - quad[2])))
    if width < 20 or height < 8 or not (1.2 <= width / max(height, 1) <= 7.0):
        return None
    dst = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(quad, dst)
    return cv2.warpPerspective(crop, matrix, (width, height), flags=cv2.INTER_CUBIC)


def _deskew(gray: np.ndarray) -> np.ndarray:
    """Rotate by the dominant text angle when the tilt is small but real."""
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = cv2.findNonZero(bw)
    if coords is None or len(coords) < 50:
        return gray
    angle = cv2.minAreaRect(coords)[-1]
    if angle > 45:
        angle -= 90
    elif angle < -45:
        angle += 90
    if abs(angle) < 1.0 or abs(angle) > 15:
        return gray
    h, w = gray.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(gray, matrix, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def _pad(img: np.ndarray, frac: float = 0.12) -> np.ndarray:
    """Add a border so OCR does not clip the first/last glyph at the crop edge."""
    h, w = img.shape[:2]
    py, px = max(4, int(h * frac)), max(6, int(h * frac * 1.5))
    border = np.median(np.concatenate([img[0], img[-1]]), axis=0).tolist()
    border = [int(v) for v in np.atleast_1d(border)]
    value = border if img.ndim == 3 else border[0]
    return cv2.copyMakeBorder(img, py, py, px, px, cv2.BORDER_CONSTANT, value=value)


def _resize_for_ocr(img: np.ndarray, two_line: bool) -> np.ndarray:
    h, w = img.shape[:2]
    target_h = TARGET_HEIGHT * (2 if two_line else 1)
    scale = target_h / max(h, 1)
    if w * scale > MAX_WIDTH:
        scale = MAX_WIDTH / max(w, 1)
    interp = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
    return cv2.resize(
        img, (max(8, int(w * scale)), max(8, int(h * scale))), interpolation=interp
    )


@dataclass
class PlateVariants:
    """Several OCR-ready renderings of one plate crop."""

    color: np.ndarray  # perspective-corrected, resized, BGR
    enhanced: np.ndarray  # grayscale + CLAHE + bilateral
    threshold: np.ndarray  # adaptive threshold of the enhanced image
    two_line: bool


def prepare_variants(crop: np.ndarray, *, perspective: bool = True) -> PlateVariants:
    """Build the OCR variants for one plate crop."""
    if crop is None or crop.size == 0:
        raise ValueError("empty plate crop")
    if crop.ndim == 2:
        crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
    work = crop
    if perspective:
        warped = _perspective_correct(crop)
        if warped is not None:
            work = warped
    h, w = work.shape[:2]
    two_line = (w / max(h, 1)) < 2.6  # two-wheelers / square plates
    color = _pad(_resize_for_ocr(work, two_line))
    gray = cv2.cvtColor(color, cv2.COLOR_BGR2GRAY)
    gray = _deskew(gray)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(4, 4))
    enhanced = cv2.bilateralFilter(clahe.apply(gray), 5, 40, 40)
    block = max(11, (min(enhanced.shape[:2]) // 4) | 1)
    threshold = cv2.adaptiveThreshold(
        enhanced, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 8
    )
    return PlateVariants(color=color, enhanced=enhanced, threshold=threshold, two_line=two_line)


def sharpness(img: np.ndarray) -> float:
    """Variance of Laplacian — higher means sharper (used to pick best frames)."""
    gray = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())
