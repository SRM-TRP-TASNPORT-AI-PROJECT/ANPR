"""Multi-frame number lock and duplicate-entry cooldown.

A vehicle is never logged from a single frame.  Each plate track collects
validated reads ("votes").  The plate is **locked** when either

* the same plate appears in ``lock_frames`` consecutive reads (default 3), or
* a majority vote over the recent window agrees (at least ``lock_frames``
  votes and more than half of the window).

High-confidence locks become ``confirmed`` events; medium confidence becomes
``needs_review``; anything below the review floor is discarded.
"""

from __future__ import annotations

import time
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from .ocr import PlateRead
from .plates_in import is_valid_indian_plate


@dataclass
class LockConfig:
    lock_frames: int = 3  # N consecutive agreeing reads
    window: int = 7  # recent reads considered for majority voting
    patience: int = 8  # reads to wait for a confident lock before settling
    auto_conf: float = 0.85  # >= -> confirmed
    review_conf: float = 0.50  # >= -> needs_review, below -> discard
    cooldown_sec: float = 90.0  # ignore re-detections of a locked plate


@dataclass
class Vote:
    plate: str
    conf: float
    raw_text: str
    crop: np.ndarray | None
    frame_idx: int


@dataclass
class LockEvent:
    """A finished decision about one vehicle's plate."""

    plate: str
    raw_text: str
    confidence: float
    status: str  # "confirmed" | "needs_review"
    reason: str  # "locked" | "track_ended"
    track_id: int
    frames: int
    frame_idx: int
    crop: np.ndarray | None = None
    box: tuple[int, int, int, int] | None = None
    suppressed: bool = False  # inside cooldown window


@dataclass
class _TrackVotes:
    votes: deque = field(default_factory=lambda: deque(maxlen=64))
    total_reads: int = 0
    best_invalid: Vote | None = None  # best unparseable read, kept for review
    closed: bool = False


class CooldownGate:
    """Suppress repeat entries of the same plate within ``cooldown_sec``."""

    def __init__(self, cooldown_sec: float, clock: Callable[[], float] = time.monotonic):
        self.cooldown_sec = cooldown_sec
        self._clock = clock
        self._last: dict[str, float] = {}

    def allow(self, plate: str, now: float | None = None) -> bool:
        now = self._clock() if now is None else now
        last = self._last.get(plate)
        if last is not None and now - last < self.cooldown_sec:
            return False
        self._last[plate] = now
        if len(self._last) > 2048:  # keep memory bounded on long runs
            cutoff = now - self.cooldown_sec
            self._last = {p: t for p, t in self._last.items() if t >= cutoff}
        return True


def consensus_plate(votes: list[Vote]) -> tuple[str, float, int]:
    """Pick the winning plate: (plate, mean confidence of its votes, vote count).

    Votes of equal length also get a confidence-weighted per-character vote,
    which repairs single-glyph flips that never repeat in the same slot.
    """
    if not votes:
        return "", 0.0, 0
    counts = Counter(v.plate for v in votes)
    top, n = max(counts.items(), key=lambda kv: (kv[1], sum(v.conf for v in votes if v.plate == kv[0])))
    same_len = [v for v in votes if len(v.plate) == len(top)]
    if len(same_len) >= 3:
        chars = []
        for i in range(len(top)):
            weight: dict[str, float] = {}
            for v in same_len:
                weight[v.plate[i]] = weight.get(v.plate[i], 0.0) + v.conf
            chars.append(max(weight.items(), key=lambda kv: kv[1])[0])
        merged = "".join(chars)
        if merged != top and is_valid_indian_plate(merged) and counts.get(merged, 0) >= 1:
            top = merged
            n = counts[merged]
    confs = [v.conf for v in votes if v.plate == top]
    return top, (sum(confs) / len(confs) if confs else 0.0), max(n, len(confs))


class PlateLocker:
    """Collects votes per track and decides when a plate is locked."""

    def __init__(self, config: LockConfig | None = None, cooldown: CooldownGate | None = None):
        self.cfg = config or LockConfig()
        self.cooldown = cooldown or CooldownGate(self.cfg.cooldown_sec)
        self._tracks: dict[int, _TrackVotes] = {}

    # -- public -------------------------------------------------------
    def is_closed(self, track_id: int) -> bool:
        st = self._tracks.get(track_id)
        return bool(st and st.closed)

    def add(
        self,
        track_id: int,
        read: PlateRead,
        crop: np.ndarray | None,
        frame_idx: int,
        box: tuple[int, int, int, int] | None = None,
        now: float | None = None,
    ) -> LockEvent | None:
        st = self._tracks.setdefault(track_id, _TrackVotes())
        if st.closed:
            return None
        st.total_reads += 1
        if not read.valid:
            if read.raw_text and (st.best_invalid is None or read.ocr_confidence > st.best_invalid.conf):
                st.best_invalid = Vote("", read.ocr_confidence, read.raw_text, crop, frame_idx)
            return None
        st.votes.append(Vote(read.plate, read.confidence, read.raw_text, crop, frame_idx))
        return self._try_lock(track_id, st, frame_idx, box, now)

    def finalize(
        self, track_id: int, box: tuple[int, int, int, int] | None = None, now: float | None = None
    ) -> LockEvent | None:
        """Called when a track disappears without having locked."""
        st = self._tracks.pop(track_id, None)
        if st is None or st.closed:
            return None
        if st.votes:
            plate, conf, n = consensus_plate(list(st.votes))
            best = max((v for v in st.votes if v.plate == plate), key=lambda v: v.conf, default=st.votes[-1])
            if conf >= self.cfg.review_conf:
                return self._emit(plate, best, conf, n, "needs_review", "track_ended", track_id, st, box, now)
            return None
        if st.best_invalid and st.best_invalid.conf >= self.cfg.review_conf:
            v = st.best_invalid
            return LockEvent("", v.raw_text, v.conf, "needs_review", "track_ended", track_id,
                             st.total_reads, v.frame_idx, v.crop, box)
        return None

    def forget(self, track_id: int) -> None:
        self._tracks.pop(track_id, None)

    # -- internals ----------------------------------------------------
    def _try_lock(self, track_id, st: _TrackVotes, frame_idx, box, now) -> LockEvent | None:
        cfg = self.cfg
        votes = list(st.votes)
        recent = votes[-cfg.window :]
        tail = [v.plate for v in votes[-cfg.lock_frames :]]
        consecutive = len(tail) == cfg.lock_frames and len(set(tail)) == 1
        top, top_n = Counter(v.plate for v in recent).most_common(1)[0]
        majority = top_n >= cfg.lock_frames and top_n > len(recent) / 2
        if not (consecutive or majority):
            return None
        plate, conf, n = consensus_plate(recent if majority and not consecutive else votes[-cfg.window :])
        if conf >= cfg.auto_conf:
            status = "confirmed"
        elif len(votes) >= cfg.patience:  # stable but never confident: stop waiting
            status = "needs_review" if conf >= cfg.review_conf else ""
        else:
            return None  # keep collecting reads; a sharper frame may arrive
        best = max((v for v in votes if v.plate == plate), key=lambda v: v.conf, default=votes[-1])
        if not status:
            st.closed = True
            return None
        return self._emit(plate, best, conf, n, status, "locked", track_id, st, box, now)

    def _emit(self, plate, best: Vote, conf, n, status, reason, track_id, st, box, now) -> LockEvent:
        st.closed = True
        suppressed = not self.cooldown.allow(plate, now)
        return LockEvent(
            plate=plate, raw_text=best.raw_text, confidence=float(conf), status=status,
            reason=reason, track_id=track_id, frames=n, frame_idx=best.frame_idx,
            crop=best.crop, box=box, suppressed=suppressed,
        )
