"""ONNX Runtime plate detector (YOLOv8 / YOLOv10 style exports, CPU only).

The runtime has no PyTorch or Ultralytics dependency: train anywhere, export
with ``tools/export_onnx.py`` and drop the ``.onnx`` into ``models/``.

Supported output layouts (auto-detected):
* YOLOv8/v11 raw: ``(1, 4+nc, N)`` or ``(1, N, 4+nc)``, boxes ``cx,cy,w,h``
* End-to-end (YOLOv10 / NMS baked in): ``(1, N, 6)`` -> ``x1,y1,x2,y2,conf,cls``
* End-to-end YOLOv9 (open-image-models): ``(N, 7)`` -> ``batch,x1,y1,x2,y2,cls,conf``
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Detection:
    """One plate box in original-frame pixel coordinates."""

    x1: int
    y1: int
    x2: int
    y2: int
    conf: float

    @property
    def box(self) -> tuple[int, int, int, int]:
        return (self.x1, self.y1, self.x2, self.y2)

    @property
    def area(self) -> int:
        return max(0, self.x2 - self.x1) * max(0, self.y2 - self.y1)


class PlateDetector(Protocol):
    def detect(self, frame: np.ndarray) -> list[Detection]: ...


def letterbox(img: np.ndarray, size: int) -> tuple[np.ndarray, float, int, int]:
    """Resize keeping aspect ratio and pad to ``size`` x ``size``."""
    h, w = img.shape[:2]
    scale = min(size / h, size / w)
    nh, nw = round(h * scale), round(w * scale)
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    pad_top = (size - nh) // 2
    pad_left = (size - nw) // 2
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    canvas[pad_top : pad_top + nh, pad_left : pad_left + nw] = resized
    return canvas, scale, pad_left, pad_top


class OnnxPlateDetector:
    """YOLO plate detector running on ONNX Runtime (CPU)."""

    def __init__(
        self,
        model_path: str | Path,
        conf_threshold: float = 0.4,
        iou_threshold: float = 0.45,
        input_size: int | None = None,
        threads: int = 2,
        max_detections: int = 5,
    ):
        import onnxruntime as ort  # lazy: keeps unit tests light

        path = Path(model_path)
        if not path.is_file():
            raise FileNotFoundError(f"Plate detector model not found: {path}")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, threads)
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._sess = ort.InferenceSession(
            str(path), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        inp = self._sess.get_inputs()[0]
        self._input_name = inp.name
        shape = inp.shape
        model_size = shape[2] if isinstance(shape[2], int) else None
        self.input_size = int(model_size or input_size or 416)
        self.conf_threshold = conf_threshold
        self.iou_threshold = iou_threshold
        self.max_detections = max_detections
        self.model_path = path
        log.info("Loaded detector %s (input %d)", path.name, self.input_size)

    # -- public -------------------------------------------------------
    def detect(self, frame: np.ndarray) -> list[Detection]:
        if frame is None or frame.size == 0:
            return []
        h, w = frame.shape[:2]
        canvas, scale, pad_x, pad_y = letterbox(frame, self.input_size)
        blob = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        blob = np.ascontiguousarray(blob)
        out = self._sess.run(None, {self._input_name: blob})[0]
        boxes, scores = self._decode(out)
        if len(boxes) == 0:
            return []
        # undo letterbox
        boxes[:, [0, 2]] = (boxes[:, [0, 2]] - pad_x) / scale
        boxes[:, [1, 3]] = (boxes[:, [1, 3]] - pad_y) / scale
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, w - 1)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, h - 1)
        return self._nms(boxes, scores)

    # -- internals ----------------------------------------------------
    def _decode(self, out: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        arr = np.asarray(out)
        if arr.ndim == 3:
            arr = arr[0]
        if arr.ndim != 2:
            raise ValueError(f"Unexpected detector output shape {out.shape}")
        empty = (np.zeros((0, 4), np.float32), np.zeros((0,), np.float32))
        if arr.shape[0] == 0:
            return empty
        # end-to-end export with batch index: rows of batch,x1,y1,x2,y2,cls,conf
        if arr.shape[1] == 7:
            arr = arr[arr[:, 6] >= self.conf_threshold]
            return arr[:, 1:5].astype(np.float32).copy(), arr[:, 6].astype(np.float32)
        # end-to-end export: rows of x1,y1,x2,y2,conf,cls
        if arr.shape[1] == 6 and arr.shape[0] != 6:
            keep = arr[:, 4] >= self.conf_threshold
            arr = arr[keep]
            return arr[:, :4].astype(np.float32).copy(), arr[:, 4].astype(np.float32)
        # raw YOLOv8: (4+nc, N) -> (N, 4+nc)
        if arr.shape[0] < arr.shape[1]:
            arr = arr.T
        scores = arr[:, 4:].max(axis=1)
        keep = scores >= self.conf_threshold
        arr, scores = arr[keep], scores[keep]
        if len(arr) == 0:
            return empty
        cx, cy, bw, bh = arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3]
        boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], axis=1)
        return boxes.astype(np.float32), scores.astype(np.float32)

    def _nms(self, boxes: np.ndarray, scores: np.ndarray) -> list[Detection]:
        xywh = [
            [float(b[0]), float(b[1]), float(b[2] - b[0]), float(b[3] - b[1])] for b in boxes
        ]
        idx = cv2.dnn.NMSBoxes(xywh, scores.tolist(), self.conf_threshold, self.iou_threshold)
        idx = np.array(idx).reshape(-1) if len(idx) else []
        dets = [
            Detection(int(boxes[i][0]), int(boxes[i][1]), int(boxes[i][2]), int(boxes[i][3]), float(scores[i]))
            for i in idx
            if boxes[i][2] - boxes[i][0] >= 4 and boxes[i][3] - boxes[i][1] >= 4
        ]
        dets.sort(key=lambda d: d.conf, reverse=True)
        return dets[: self.max_detections]
