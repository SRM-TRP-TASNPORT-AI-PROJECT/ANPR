"""Minimal IoU tracker for plate boxes (one track per plate in view)."""

from __future__ import annotations

from dataclasses import dataclass, field

from .detector import Detection


def iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return inter / float(area_a + area_b - inter)


@dataclass
class Track:
    id: int
    box: tuple[int, int, int, int]
    conf: float
    first_frame: int
    last_frame: int
    hits: int = 1
    locked_plate: str | None = None
    state: dict = field(default_factory=dict)  # scratch space for the locker


class IoUTracker:
    """Greedy IoU association with a short memory for missed frames."""

    def __init__(self, iou_threshold: float = 0.2, max_age: int = 8):
        self.iou_threshold = iou_threshold
        self.max_age = max_age
        self._next_id = 1
        self.tracks: dict[int, Track] = {}

    def update(self, detections: list[Detection], frame_idx: int) -> tuple[list[tuple[Track, Detection]], list[Track]]:
        """Associate detections; return ``(matched pairs, expired tracks)``."""
        pairs: list[tuple[Track, Detection]] = []
        unmatched = list(detections)
        candidates = sorted(
            (
                (iou(t.box, d.box), t.id, di)
                for t in self.tracks.values()
                for di, d in enumerate(unmatched)
            ),
            reverse=True,
        )
        used_tracks: set[int] = set()
        used_dets: set[int] = set()
        for score, tid, di in candidates:
            if score < self.iou_threshold:
                break
            if tid in used_tracks or di in used_dets:
                continue
            used_tracks.add(tid)
            used_dets.add(di)
            det = unmatched[di]
            tr = self.tracks[tid]
            tr.box, tr.conf, tr.last_frame = det.box, det.conf, frame_idx
            tr.hits += 1
            pairs.append((tr, det))
        for di, det in enumerate(unmatched):
            if di in used_dets:
                continue
            tr = Track(self._next_id, det.box, det.conf, frame_idx, frame_idx)
            self._next_id += 1
            self.tracks[tr.id] = tr
            pairs.append((tr, det))
        expired = [t for t in self.tracks.values() if frame_idx - t.last_frame > self.max_age]
        for t in expired:
            del self.tracks[t.id]
        return pairs, expired

    def flush(self) -> list[Track]:
        """Drop and return every live track (end of stream)."""
        out = list(self.tracks.values())
        self.tracks.clear()
        return out
