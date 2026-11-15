"""Event service: frame → recognition → validated, deduplicated event.

Rules (see README for the full spec):
- Empty or invalid plate reads never create an event.
- Reads below ``min_confidence`` are stored as ``needs_review`` so an
  operator can correct/confirm them; they are NOT auto-confirmed.
- The same plate on the same camera within ``cooldown_sec`` is a
  duplicate: no new row, the existing event is returned.
- Direction always comes from the camera's configuration, never from
  the plate text.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

from .config import Settings
from .db import Database, utcnow_iso
from .plates import is_valid_plate, normalize_plate
from .recognition import RecognitionAdapter


class CameraNotFoundError(LookupError):
    pass


class CameraDisabledError(ValueError):
    pass


class EventService:
    def __init__(
        self,
        db: Database,
        adapter: RecognitionAdapter,
        settings: Settings,
        now_fn=None,
    ):
        self._db = db
        self._adapter = adapter
        self._settings = settings
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    # -- recognition → event -------------------------------------------
    def process_frame(self, camera_id: str, frame: np.ndarray) -> dict:
        """Run recognition on one frame and log at most one event.

        Returns a dict distinguishing *detected* (plate found),
        *read* (valid text) and *logged* (persisted event).
        """
        camera = self._db.get_camera(camera_id)
        if camera is None:
            raise CameraNotFoundError(camera_id)
        if not camera["enabled"]:
            raise CameraDisabledError(camera_id)

        result = self._adapter.recognize(frame)
        if not result.reads:
            return {
                "detected": False,
                "read": False,
                "logged": False,
                "reason": "no_plate_detected",
                "camera_id": camera_id,
                "direction": camera["direction"],
            }

        # Highest-confidence read wins when several plates are visible.
        read = max(result.reads, key=lambda r: r.confidence)
        normalized = normalize_plate(read.text)
        if not is_valid_plate(normalized):
            return {
                "detected": True,
                "read": False,
                "logged": False,
                "reason": "invalid_plate_text",
                "plate_raw": read.text,
                "confidence": read.confidence,
                "detection_confidence": read.detection_confidence,
                "box": read.box,
                "camera_id": camera_id,
                "direction": camera["direction"],
            }

        now = self._now_fn()
        now_iso = now.isoformat().replace("+00:00", "Z")
        since_iso = (now - timedelta(seconds=self._settings.cooldown_sec)).isoformat().replace(
            "+00:00", "Z"
        )
        status = (
            "confirmed"
            if read.confidence >= self._settings.min_confidence
            else "needs_review"
        )
        image_path = None
        if self._settings.save_images:
            # Retention is explicitly opt-in; write only recognized frames.
            # If image storage fails, keep the event and report it without image.
            try:
                captures_dir = Path(self._settings.captures_dir)
                captures_dir.mkdir(parents=True, exist_ok=True)
                filename = f"{now.strftime('%Y%m%dT%H%M%S')}_{uuid4().hex[:10]}.jpg"
                target = captures_dir / filename
                if cv2.imwrite(str(target), frame):
                    image_path = str(target)
            except OSError:
                image_path = None

        event_data = {
            "plate": normalized,
            "plate_raw": read.text,
            "direction": camera["direction"],
            "camera_id": camera_id,
            "camera_name": camera["name"],
            "detected_at": now_iso,
            "confidence": read.confidence,
            "detection_confidence": read.detection_confidence,
            "status": status,
            "corrected": False,
            "image_path": image_path,
            "created_at": utcnow_iso(),
        }
        event_id, duplicate = self._db.create_event_if_not_duplicate(event_data, since_iso)
        if duplicate is not None:
            if image_path:
                Path(image_path).unlink(missing_ok=True)
            return {
                "detected": True,
                "read": True,
                "logged": False,
                "reason": "duplicate_suppressed",
                "event": duplicate,
                "plate": normalized,
                "confidence": read.confidence,
                "detection_confidence": read.detection_confidence,
                "box": read.box,
                "camera_id": camera_id,
                "direction": camera["direction"],
            }
        assert event_id is not None
        event = self._db.get_event(event_id)
        return {
            "detected": True,
            "read": True,
            "logged": True,
            "reason": "logged" if status == "confirmed" else "needs_review",
            "event": event,
            "plate": normalized,
            "confidence": read.confidence,
            "detection_confidence": read.detection_confidence,
            "box": read.box,
            "camera_id": camera_id,
            "direction": camera["direction"],
        }

    # -- manual correction ----------------------------------------------
    def correct_event(self, event_id: int, corrected_text: str) -> dict | None:
        normalized = normalize_plate(corrected_text)
        if not is_valid_plate(normalized):
            raise ValueError("corrected plate is empty or invalid")
        return self._db.update_event_plate(event_id, normalized, corrected_text)
