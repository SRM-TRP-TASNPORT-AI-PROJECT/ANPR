"""End-to-end ANPR pipeline: detect -> track -> preprocess -> OCR -> lock.

Designed for weak CPUs: OCR (the expensive stage) runs only on every
``ocr_every`` th sighting of a track, never on tracks that already locked, and
the detector can be skipped on alternate frames with ``detect_every``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, fields
from pathlib import Path

import numpy as np

from .detector import Detection, OnnxPlateDetector, PlateDetector
from .lock import CooldownGate, LockConfig, LockEvent, PlateLocker
from .ocr import OCRBackend, PlateRead, RapidOCRBackend, read_plate
from .preprocess import crop_with_margin, prepare_variants, sharpness
from .tracker import IoUTracker

log = logging.getLogger(__name__)


@dataclass
class EngineConfig:
    """All engine tunables. Phase 3 maps these to ``config.json`` + dashboard."""

    model_path: str = "models/plate_detector.onnx"
    det_conf: float = 0.40
    det_iou: float = 0.45
    det_input_size: int = 416
    threads: int = 2
    detect_every: int = 1  # run detector every Nth frame (2 = half the frames)
    ocr_every: int = 1  # OCR every Nth sighting of a track
    min_plate_width: int = 60  # ignore plates smaller than this (px): unreadable
    min_plate_sharpness: float = 15.0  # skip very blurry crops
    lock_frames: int = 3
    vote_window: int = 7
    patience: int = 8
    auto_conf: float = 0.85
    review_conf: float = 0.50
    cooldown_sec: float = 90.0
    track_max_age: int = 8
    perspective: bool = True

    @classmethod
    def from_dict(cls, data: dict) -> "EngineConfig":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in names})


@dataclass
class TrackView:
    """What the dashboard overlay needs for one tracked plate."""

    track_id: int
    box: tuple[int, int, int, int]
    det_conf: float
    plate: str = ""  # best current guess or locked plate
    locked: bool = False
    read_conf: float = 0.0


@dataclass
class FrameResult:
    frame_idx: int
    detections: list[Detection]
    tracks: list[TrackView]
    events: list[LockEvent]
    suppressed: list[LockEvent] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)


class ANPRPipeline:
    def __init__(
        self,
        config: EngineConfig | None = None,
        detector: PlateDetector | None = None,
        ocr: OCRBackend | None = None,
        clock=time.monotonic,
    ):
        self.cfg = config or EngineConfig()
        self.detector = detector or self._build_detector()
        self.ocr = ocr or RapidOCRBackend(threads=self.cfg.threads)
        self.tracker = IoUTracker(max_age=self.cfg.track_max_age)
        lock_cfg = LockConfig(
            lock_frames=self.cfg.lock_frames, window=self.cfg.vote_window, patience=self.cfg.patience,
            auto_conf=self.cfg.auto_conf, review_conf=self.cfg.review_conf, cooldown_sec=self.cfg.cooldown_sec,
        )
        self.locker = PlateLocker(lock_cfg, CooldownGate(self.cfg.cooldown_sec, clock))
        self._clock = clock
        self._frame_idx = 0
        self._last_dets: list[Detection] = []
        self._sightings: dict[int, int] = {}
        self._guess: dict[int, tuple[str, float]] = {}
        self._locked: dict[int, str] = {}
        self.stats = {"frames": 0, "detect_frames": 0, "ocr_calls": 0, "locks": 0, "suppressed": 0}

    def _build_detector(self) -> PlateDetector:
        return OnnxPlateDetector(
            Path(self.cfg.model_path), self.cfg.det_conf, self.cfg.det_iou,
            self.cfg.det_input_size, self.cfg.threads,
        )

    # -- main entry ---------------------------------------------------
    def process(self, frame: np.ndarray) -> FrameResult:
        """Process one BGR frame. Never raises on a bad frame."""
        idx = self._frame_idx
        self._frame_idx += 1
        timings: dict[str, float] = {}
        events: list[LockEvent] = []
        suppressed: list[LockEvent] = []
        self.stats["frames"] += 1
        if frame is None or getattr(frame, "size", 0) == 0:
            return FrameResult(idx, [], [], [], timings_ms=timings)

        t0 = time.perf_counter()
        try:
            if idx % max(1, self.cfg.detect_every) == 0:
                self._last_dets = self.detector.detect(frame)
                self.stats["detect_frames"] += 1
                run_tracker = True
            else:
                run_tracker = False
        except Exception as exc:  # noqa: BLE001 - corrupt frame / model hiccup
            log.warning("detector failed on frame %d: %s", idx, exc)
            self._last_dets, run_tracker = [], True
        timings["detect"] = (time.perf_counter() - t0) * 1000
        dets = self._last_dets

        views: list[TrackView] = []
        if run_tracker:
            pairs, expired = self.tracker.update(dets, idx)
            t1 = time.perf_counter()
            for track, det in pairs:
                self._handle_track(track.id, det, frame, idx, events, suppressed)
                views.append(self._view(track.id, det))
            for tr in expired:
                self._close_track(tr.id, tr.box, events, suppressed)
            timings["ocr"] = (time.perf_counter() - t1) * 1000
        else:
            for tr in self.tracker.tracks.values():
                views.append(self._view(tr.id, Detection(*tr.box, tr.conf)))
        return FrameResult(idx, dets, views, events, suppressed, timings)

    def read_once(self, frame: np.ndarray, *, is_crop: bool = False) -> list[tuple[Detection | None, PlateRead]]:
        """Stateless single-image read (no tracking/lock) — used for accuracy benchmarks.

        ``is_crop=True`` treats the image as an already-cropped plate and skips detection.
        """
        if frame is None or getattr(frame, "size", 0) == 0:
            return []
        targets: list[tuple[Detection | None, np.ndarray]]
        if is_crop:
            targets = [(None, frame)]
        else:
            targets = [(d, crop_with_margin(frame, d.box)) for d in self.detector.detect(frame)]
        out = []
        for det, crop in targets:
            if crop.size == 0:
                continue
            variants = prepare_variants(crop, perspective=self.cfg.perspective)
            out.append((det, read_plate(variants, self.ocr)))
        return out

    def flush(self) -> list[LockEvent]:
        """End of stream: resolve every open track."""
        events: list[LockEvent] = []
        suppressed: list[LockEvent] = []
        for tr in self.tracker.flush():
            self._close_track(tr.id, tr.box, events, suppressed)
        return events

    # -- internals ----------------------------------------------------
    def _view(self, track_id: int, det: Detection) -> TrackView:
        plate, conf = self._guess.get(track_id, ("", 0.0))
        locked = track_id in self._locked
        return TrackView(track_id, det.box, det.conf, self._locked.get(track_id, plate), locked, conf)

    def _handle_track(self, tid: int, det: Detection, frame, idx, events, suppressed) -> None:
        if self.locker.is_closed(tid):
            return
        n = self._sightings.get(tid, 0) + 1
        self._sightings[tid] = n
        if (det.x2 - det.x1) < self.cfg.min_plate_width:
            return
        if (n - 1) % max(1, self.cfg.ocr_every) != 0:
            return
        crop = crop_with_margin(frame, det.box)
        if crop.size == 0:
            return
        if sharpness(crop) < self.cfg.min_plate_sharpness:
            return
        try:
            variants = prepare_variants(crop, perspective=self.cfg.perspective)
            read: PlateRead = read_plate(variants, self.ocr)
        except Exception as exc:  # noqa: BLE001
            log.warning("plate read failed (track %d): %s", tid, exc)
            return
        self.stats["ocr_calls"] += 1
        if read.valid:
            self._guess[tid] = (read.plate, read.confidence)
        ev = self.locker.add(tid, read, crop, idx, det.box, now=self._clock())
        self._collect(ev, tid, events, suppressed)

    def _close_track(self, tid: int, box, events, suppressed) -> None:
        ev = self.locker.finalize(tid, box, now=self._clock())
        self._collect(ev, tid, events, suppressed)
        self._sightings.pop(tid, None)
        self._guess.pop(tid, None)
        self._locked.pop(tid, None)

    def _collect(self, ev: LockEvent | None, tid: int, events, suppressed) -> None:
        if ev is None:
            return
        if ev.plate:
            self._locked[tid] = ev.plate
        if ev.suppressed:
            self.stats["suppressed"] += 1
            suppressed.append(ev)
        else:
            self.stats["locks"] += 1
            events.append(ev)
