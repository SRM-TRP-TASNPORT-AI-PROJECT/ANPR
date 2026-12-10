"""Live engine runtime: camera workers -> ANPR pipeline -> database + dashboard.

One worker thread per enabled camera.  The detector and OCR sessions are
shared between cameras so two gates cost little more RAM than one.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

import cv2
import numpy as np

from .capture.stream import CaptureWorker, describe_source
from .config import Settings
from .config_store import ConfigStore
from .db import Database, utcnow_iso
from .engine import factory
from .engine.lock import LockEvent
from .engine.pipeline import ANPRPipeline, EngineConfig, FrameResult
from .hub import Hub
from .presenter import present_event

log = logging.getLogger(__name__)

_GREEN, _BLUE, _AMBER = (61, 128, 23), (161, 77, 27), (0, 180, 244)


def engine_config(store: ConfigStore) -> EngineConfig:
    from .paths import active_model_path

    data = dict(store.section("engine"))
    path = active_model_path()
    data["model_path"] = str(path) if path else ""
    return EngineConfig.from_dict(data)


class CameraRuntime:
    """Capture + processing loop for one camera."""

    def __init__(self, owner: "Runtime", camera: dict, cfg: EngineConfig, max_fps: float):
        self.owner = owner
        self.camera = camera
        self.cfg = cfg
        self.min_interval = 1.0 / max(1.0, max_fps)
        self.jpeg: bytes | None = None
        self.jpeg_id = 0
        self.fps = 0.0
        self.last_plate = ""
        self.worker = owner.capture_factory(camera["source"])
        self.pipeline = ANPRPipeline(cfg, owner.detector, owner.ocr)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"anpr-{camera['id']}", daemon=True)

    def start(self) -> None:
        self.worker.start()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.worker.stop()
        self._thread.join(timeout=5)
        try:
            for ev in self.pipeline.flush():
                self.owner.handle_event(self, ev, None)
        except Exception:  # noqa: BLE001
            log.exception("flush failed")

    @property
    def state(self) -> str:
        return self.worker.state

    def _loop(self) -> None:
        last_id, last_t, ema = -1, time.monotonic(), 0.0
        while not self._stop.is_set():
            fid, frame = self.worker.latest(last_id)
            if frame is None:
                self._stop.wait(0.02)
                continue
            last_id = fid
            started = time.monotonic()
            try:
                result = self.pipeline.process(frame)
                for ev in result.events:
                    self.owner.handle_event(self, ev, frame)
                self._publish_jpeg(frame, result)
            except Exception:  # noqa: BLE001 - one bad frame must not stop the gate
                log.exception("frame processing failed")
            now = time.monotonic()
            dt = now - last_t
            last_t = now
            if dt > 0:
                ema = (1 / dt) if ema == 0 else 0.9 * ema + 0.1 * (1 / dt)
                self.fps = round(ema, 1)
            spare = self.min_interval - (now - started)
            if spare > 0:
                self._stop.wait(spare)

    def _publish_jpeg(self, frame: np.ndarray, result: FrameResult) -> None:
        h, w = frame.shape[:2]
        scale = min(1.0, 960 / max(w, 1))
        img = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1 else frame.copy()
        for tv in result.tracks:
            x1, y1, x2, y2 = (int(v * scale) for v in tv.box)
            color = _GREEN if tv.locked else _BLUE
            cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
            if tv.plate:
                label = tv.plate
                (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2)
                top = max(0, y1 - th - 10)
                cv2.rectangle(img, (x1, top), (x1 + tw + 10, top + th + 10), color, -1)
                cv2.putText(img, label, (x1 + 5, top + th + 3), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 72])
        if ok:
            self.jpeg, self.jpeg_id = buf.tobytes(), self.jpeg_id + 1


class Runtime:
    def __init__(
        self,
        db: Database,
        store: ConfigStore,
        hub: Hub,
        settings: Settings,
        capture_factory: Callable[[str], CaptureWorker] = lambda s: CaptureWorker(s),
        detector=None,
        ocr=None,
    ):
        self.db, self.store, self.hub, self.settings = db, store, hub, settings
        self.capture_factory = capture_factory
        self._inject_detector, self._inject_ocr = detector, ocr
        self.detector = self.ocr = None
        self.cams: dict[str, CameraRuntime] = {}
        self.state = "stopped"  # stopped | running | paused | no_model | error
        self.message = ""
        self._lock = threading.RLock()
        self.crops_dir = Path(settings.captures_dir) / "crops"
        self.frames_dir = Path(settings.captures_dir) / "frames"
        self.counters = {"locks": 0, "review": 0, "duplicates": 0}
        self._purge_stop = threading.Event()
        self.on_new_event: Callable[[], None] | None = None

    # -- lifecycle ----------------------------------------------------
    def start(self) -> None:
        with self._lock:
            self.stop(_keep_state=True)
            cfg = engine_config(self.store)
            try:
                self.detector = self._inject_detector or factory.get_detector(cfg, Path(cfg.model_path) if cfg.model_path else None)
                self.ocr = self._inject_ocr or factory.get_ocr(cfg)
            except factory.ModelMissingError as exc:
                self.state, self.message = "no_model", str(exc)
                self._announce()
                return
            except Exception as exc:  # noqa: BLE001
                log.exception("engine failed to start")
                self.state, self.message = "error", f"{type(exc).__name__}: {exc}"
                self._announce()
                return
            max_fps = self.store.section("engine")["max_fps"]
            for cam in self.db.list_cameras():
                if not cam["enabled"] or cam["source"] in ("", "default"):
                    continue
                cr = CameraRuntime(self, cam, cfg, max_fps)
                self.cams[cam["id"]] = cr
                cr.start()
            self.state = "running" if self.cams else "stopped"
            self.message = "" if self.cams else "No camera has a source yet. Add one in Settings."
            self._announce()
        threading.Thread(target=self._purge_loop, daemon=True, name="purge").start()

    def stop(self, _keep_state: bool = False) -> None:
        with self._lock:
            for cr in list(self.cams.values()):
                cr.stop()
            self.cams.clear()
            self._purge_stop.set()
            self._purge_stop = threading.Event()
            if not _keep_state:
                self.state = "stopped"
                self._announce()

    def reload(self) -> None:
        self.start()

    def pause(self) -> None:
        with self._lock:
            if self.state == "running":
                for cr in self.cams.values():
                    cr.stop()
                self.cams.clear()
                self.state = "paused"
                self._announce()

    def resume(self) -> None:
        if self.state in ("paused", "stopped", "error", "no_model"):
            self.start()

    # -- status -------------------------------------------------------
    def status(self) -> dict:
        cams = []
        for cam in self.db.list_cameras():
            cr = self.cams.get(cam["id"])
            cams.append({
                "id": cam["id"], "name": cam["name"], "direction": cam["direction"],
                "enabled": bool(cam["enabled"]), "source": cam["source"],
                "kind": describe_source(cam["source"]) if cam["source"] not in ("", "default") else "Not set",
                "state": cr.state if cr else "idle",
                "error": cr.worker.error if cr else "",
                "fps": cr.fps if cr else 0.0,
            })
        return {"engine": self.state, "message": self.message, "cameras": cams, "counters": dict(self.counters)}

    def _announce(self) -> None:
        self.hub.publish({"type": "status", "status": self.status()})

    # -- events -------------------------------------------------------
    def handle_event(self, cam: CameraRuntime, ev: LockEvent, frame: np.ndarray | None) -> None:
        """Persist one lock decision and tell the dashboard."""
        camera = cam.camera
        uid = str(uuid4())
        crop_path = frame_path = box_json = None
        now = datetime.now(timezone.utc)
        since = (now - timedelta(seconds=self.store.section("engine")["cooldown_sec"])).isoformat().replace("+00:00", "Z")
        try:
            if ev.plate:
                dup = self.db.find_recent_duplicate(ev.plate, camera["id"], since)
                if dup is not None:  # engine restart inside the cooldown window
                    self.counters["duplicates"] += 1
                    return
            if ev.crop is not None and ev.crop.size:
                self.crops_dir.mkdir(parents=True, exist_ok=True)
                target = self.crops_dir / f"{uid}.jpg"
                if cv2.imwrite(str(target), ev.crop, [cv2.IMWRITE_JPEG_QUALITY, 88]):
                    crop_path = str(target)
            mode = self.store.section("storage")["save_frames"]
            if frame is not None and ev.box and ev.reason == "locked" and (
                mode == "all" or (mode == "review" and ev.status == "needs_review")
            ):
                self.frames_dir.mkdir(parents=True, exist_ok=True)
                fh, fw = frame.shape[:2]
                small = cv2.resize(frame, (1280, int(fh * 1280 / fw))) if fw > 1280 else frame
                target = self.frames_dir / f"{uid}.jpg"
                if cv2.imwrite(str(target), small, [cv2.IMWRITE_JPEG_QUALITY, 85]):
                    frame_path = str(target)
                    box_json = json.dumps([*ev.box, fw, fh])
            event = {
                "plate": ev.plate, "plate_raw": ev.raw_text, "direction": camera["direction"],
                "camera_id": camera["id"], "camera_name": camera["name"], "detected_at": utcnow_iso(),
                "confidence": round(ev.confidence, 4), "status": ev.status, "uuid": uid,
                "crop_path": crop_path, "frame_path": frame_path, "box": box_json,
                "frames_seen": ev.frames, "sync_status": "pending" if ev.status == "confirmed" else "hold",
            }
            event_id = self.db.create_event(event)
        except Exception:  # noqa: BLE001
            log.exception("could not store event for %s", ev.plate)
            return
        row = self.db.get_event(event_id)
        if row is None:
            return
        self.counters["locks" if ev.status == "confirmed" else "review"] += 1
        cam.last_plate = ev.plate
        log.info("%s %s %s conf=%.2f frames=%d", ev.status, camera["direction"], ev.plate or ev.raw_text, ev.confidence, ev.frames)
        self.hub.publish({"type": "event", "event": present_event(row, self.settings.display_tz)})
        if self.on_new_event:
            self.on_new_event()

    # -- retention ----------------------------------------------------
    def purge_old(self) -> int:
        days = self.store.section("storage")["retention_days"]
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat().replace("+00:00", "Z")
        removed = self.db.purge_older_than(cutoff, require_synced=self.store.section("cloud")["enabled"])
        for r in removed:
            for key in ("crop_path", "frame_path", "image_path"):
                if r.get(key):
                    Path(r[key]).unlink(missing_ok=True)
        return len(removed)

    def _purge_loop(self) -> None:
        stop = self._purge_stop
        while not stop.is_set():
            try:
                self.purge_old()
            except Exception:  # noqa: BLE001
                log.exception("retention purge failed")
            stop.wait(6 * 3600)
