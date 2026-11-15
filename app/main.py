"""FastAPI application: API + dashboard static files.

Run locally with::

    uvicorn app.main:app --host 0.0.0.0 --port 8000

The dashboard is served at ``/``. All state lives in local SQLite;
no cloud services are required unless the Roboflow backend is
explicitly enabled (see README).
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .config import load_settings
from .db import Database
from .recognition import build_adapter
from .service import CameraDisabledError, CameraNotFoundError, EventService

STATIC_DIR = Path(__file__).resolve().parent / "static"

settings = load_settings()
db = Database(settings.db_path)
adapter = build_adapter(settings)
service = EventService(db, adapter, settings)

app = FastAPI(title="SRM TRP ANPR", version=__version__)


# -- helpers ------------------------------------------------------------
def _local_time(iso_utc: str, tz_name: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
        return dt.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M:%S %Z")
    except Exception:  # noqa: BLE001 — fall back to raw UTC string
        return iso_utc


def _present_event(event: dict) -> dict:
    out = dict(event)
    out["detected_local"] = _local_time(event["detected_at"], settings.display_tz)
    return out


def _decode_image(data: bytes) -> np.ndarray:
    arr = np.frombuffer(data, dtype=np.uint8)
    frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(status_code=400, detail="could not decode image")
    return frame


# -- health -------------------------------------------------------------
@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "version": __version__,
        "database": "ok",
        "recognition": adapter.health(),
        "settings": {
            "min_confidence": settings.min_confidence,
            "cooldown_sec": settings.cooldown_sec,
            "save_images": settings.save_images,
            "display_tz": settings.display_tz,
        },
    }


# -- cameras ------------------------------------------------------------
class CameraCreate(BaseModel):
    id: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=120)
    direction: str = Field(pattern="^(IN|OUT)$")
    source: str = "default"
    enabled: bool = True


class CameraUpdate(BaseModel):
    name: str | None = None
    direction: str | None = Field(default=None, pattern="^(IN|OUT)$")
    source: str | None = None
    enabled: bool | None = None


def _present_camera(camera: dict) -> dict:
    out = dict(camera)
    out["enabled"] = bool(out["enabled"])
    return out


@app.get("/api/cameras")
def list_cameras() -> list[dict]:
    return [_present_camera(c) for c in db.list_cameras()]


@app.post("/api/cameras", status_code=201)
def create_camera(payload: CameraCreate) -> dict:
    if db.get_camera(payload.id):
        raise HTTPException(status_code=409, detail="camera id already exists")
    return _present_camera(
        db.create_camera(
            payload.id, payload.name, payload.direction, payload.source, payload.enabled
        )
    )


@app.patch("/api/cameras/{camera_id}")
def update_camera(camera_id: str, payload: CameraUpdate) -> dict:
    updated = db.update_camera(camera_id, **payload.model_dump(exclude_none=True))
    if updated is None:
        raise HTTPException(status_code=404, detail="camera not found")
    return _present_camera(updated)


# -- recognition --------------------------------------------------------
@app.post("/api/recognize")
async def recognize(
    camera_id: str = Form(...), image: UploadFile = File(...)  # noqa: B008
) -> dict:
    data = await image.read()
    frame = _decode_image(data)
    try:
        result = service.process_frame(camera_id, frame)
    except CameraNotFoundError:
        raise HTTPException(status_code=404, detail="camera not found")
    except CameraDisabledError:
        raise HTTPException(status_code=409, detail="camera is disabled")
    except NotImplementedError as exc:
        raise HTTPException(status_code=501, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    if result.get("event"):
        result["event"] = _present_event(result["event"])
    return result


# -- events -------------------------------------------------------------
@app.get("/api/events")
def list_events(
    plate: str | None = Query(default=None),
    camera_id: str | None = Query(default=None),
    direction: str | None = Query(default=None, pattern="^(IN|OUT)$"),
    status: str | None = Query(default=None, pattern="^(confirmed|needs_review)$"),
    from_iso: str | None = Query(default=None),
    to_iso: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
) -> list[dict]:
    events = db.list_events(
        plate=plate,
        camera_id=camera_id,
        direction=direction,
        status=status,
        from_iso=from_iso,
        to_iso=to_iso,
        limit=limit,
    )
    return [_present_event(e) for e in events]


@app.get("/api/events/export.csv")
def export_events(
    plate: str | None = Query(default=None),
    camera_id: str | None = Query(default=None),
    direction: str | None = Query(default=None, pattern="^(IN|OUT)$"),
    status: str | None = Query(default=None, pattern="^(confirmed|needs_review)$"),
) -> PlainTextResponse:
    events = db.list_events(
        plate=plate, camera_id=camera_id, direction=direction, status=status, limit=5000
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id", "plate", "plate_raw", "direction", "camera_id", "camera_name",
            "detected_at_utc", "detected_local", "confidence",
            "detection_confidence", "status", "corrected",
        ]
    )
    for e in events:
        writer.writerow(
            [
                e["id"], e["plate"], e["plate_raw"], e["direction"], e["camera_id"],
                e["camera_name"], e["detected_at"],
                _local_time(e["detected_at"], settings.display_tz),
                e["confidence"], e["detection_confidence"], e["status"],
                bool(e["corrected"]),
            ]
        )
    return PlainTextResponse(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=anpr-events.csv"},
    )


class Correction(BaseModel):
    plate: str = Field(min_length=1, max_length=20)


@app.patch("/api/events/{event_id}/correct")
def correct_event(event_id: int, payload: Correction) -> dict:
    if db.get_event(event_id) is None:
        raise HTTPException(status_code=404, detail="event not found")
    try:
        updated = service.correct_event(event_id, payload.plate)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    assert updated is not None
    return _present_event(updated)


# -- dashboard ----------------------------------------------------------
# Root-level asset aliases let Firebase Hosting use app/static as its
# public directory while the same files continue to work when served by
# FastAPI locally. The Firebase frontend calls /api/* on the same origin.
@app.get("/app.css", include_in_schema=False)
def dashboard_css() -> FileResponse:
    return FileResponse(STATIC_DIR / "app.css", media_type="text/css")


@app.get("/app.js", include_in_schema=False)
def dashboard_js() -> FileResponse:
    return FileResponse(STATIC_DIR / "app.js", media_type="application/javascript")


@app.get("/licenses", include_in_schema=False)
def licenses() -> FileResponse:
    return FileResponse(STATIC_DIR / "licenses.html", media_type="text/html")


@app.get("/LICENSE-AGPL-3.0.txt", include_in_schema=False)
def agpl_license() -> FileResponse:
    return FileResponse(STATIC_DIR / "LICENSE-AGPL-3.0.txt", media_type="text/plain")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
