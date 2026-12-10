"""FastAPI application: live engine API, WebSocket, dashboard and settings.

Run locally with::

    uvicorn app.main:app --host 127.0.0.1 --port 8000

State lives in SQLite under the user data folder; the cloud (Supabase free tier)
is an optional, offline-first mirror.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import shutil
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .config import load_settings
from .config_store import ConfigError, ConfigStore
from .db import Database
from .desktop import autostart, logging_setup
from .hub import Hub
from .learning.dataset_export import build_dataset_zip, dataset_summary
from .paths import active_model_path, data_dir, resource_dir, user_model_path
from .presenter import local_time, present_event
from .recognition import build_adapter
from .runtime import Runtime
from .service import CameraDisabledError, CameraNotFoundError, EventService
from .sync.worker import SyncWorker
from .xlsx import build_xlsx

log = logging.getLogger(__name__)
STATIC_DIR = resource_dir() / "app" / "static"

settings = load_settings()
config_store = ConfigStore()
settings.min_confidence = config_store.section("engine")["auto_conf"]
db = Database(settings.db_path)
adapter = build_adapter(settings)
service = EventService(db, adapter, settings)
hub = Hub()
runtime = Runtime(db, config_store, hub, settings)
sync = SyncWorker(db, config_store, hub)
runtime.on_new_event = sync.wake


def wire(new_settings, new_db, new_store) -> None:
    """Rebuild the long-lived services around new storage (used by tests)."""
    global settings, db, config_store, adapter, service, runtime, sync
    settings, db, config_store = new_settings, new_db, new_store
    adapter = build_adapter(settings)
    service = EventService(db, adapter, settings)
    runtime = Runtime(db, config_store, hub, settings)
    sync = SyncWorker(db, config_store, hub)
    runtime.on_new_event = sync.wake


# -- lifecycle ----------------------------------------------------------
async def _status_ticker() -> None:
    while True:
        await asyncio.sleep(2.0)
        hub.publish({"type": "status", "status": runtime.status(), "sync": sync.status()})


@asynccontextmanager
async def lifespan(_: FastAPI):
    hub.bind(asyncio.get_running_loop())
    sync.start()
    if settings.recognition_backend == "engine" and os.environ.get("ANPR_AUTOSTART", "1") != "0":
        threading.Thread(target=runtime.start, name="engine-start", daemon=True).start()
    ticker = asyncio.create_task(_status_ticker())
    try:
        yield
    finally:
        ticker.cancel()
        sync.stop()
        runtime.stop()


app = FastAPI(title="SRM TRP ANPR", version=__version__, lifespan=lifespan)

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]", "testserver"}


@app.middleware("http")
async def local_only_guard(request: Request, call_next):
    """Block DNS-rebinding and cross-site writes against the local API."""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0] if not (request.headers.get("host") or "").startswith("[") else "[::1]"
    lan = config_store.section("app")["lan_access"]
    if not lan and host not in _LOCAL_HOSTS:
        return JSONResponse({"detail": "this app only answers on localhost"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
        if urlparse(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "cross-site request blocked"}, status_code=403)
    return await call_next(request)


# -- helpers ------------------------------------------------------------
def _local_time(iso_utc: str, tz_name: str) -> str:
    return local_time(iso_utc, tz_name, "%Y-%m-%d %H:%M:%S %Z")


def _present_event(event: dict) -> dict:
    return present_event(event, settings.display_tz)


def _decode_image(data: bytes) -> np.ndarray:
    frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(status_code=400, detail="could not decode image")
    return frame


def _in_background(fn) -> None:
    threading.Thread(target=fn, daemon=True, name="bg").start()


# -- health & status ----------------------------------------------------
@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok", "version": __version__, "database": "ok",
        "recognition": adapter.health(),
        "engine": runtime.status()["engine"],
        "settings": {
            "min_confidence": settings.min_confidence, "cooldown_sec": settings.cooldown_sec,
            "save_images": settings.save_images, "display_tz": settings.display_tz,
        },
    }


@app.get("/api/status")
def status() -> dict:
    return {"version": __version__, **runtime.status(), "sync": sync.status(), "now": datetime.now(timezone.utc).isoformat()}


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
    source: str | None = Field(default=None, max_length=500)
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
    return _present_camera(db.create_camera(payload.id, payload.name, payload.direction, payload.source, payload.enabled))


@app.patch("/api/cameras/{camera_id}")
def update_camera(camera_id: str, payload: CameraUpdate) -> dict:
    updated = db.update_camera(camera_id, **payload.model_dump(exclude_none=True))
    if updated is None:
        raise HTTPException(status_code=404, detail="camera not found")
    return _present_camera(updated)


@app.delete("/api/cameras/{camera_id}")
def delete_camera(camera_id: str) -> dict:
    if not db.delete_camera(camera_id):
        raise HTTPException(status_code=404, detail="camera not found")
    return {"ok": True}


# -- live engine control --------------------------------------------------
@app.post("/api/engine/{action}")
def engine_action(action: str) -> dict:
    fn = {"restart": runtime.reload, "pause": runtime.pause, "resume": runtime.resume}.get(action)
    if fn is None:
        raise HTTPException(status_code=404, detail="unknown action")
    _in_background(fn)
    return {"ok": True}


@app.get("/api/stream/{camera_id}.mjpg")
async def stream(camera_id: str, request: Request):
    if camera_id not in runtime.cams:
        raise HTTPException(status_code=503, detail="camera is not running")

    async def gen():
        last = -1
        while not await request.is_disconnected():
            cr = runtime.cams.get(camera_id)
            if cr is None:
                break
            if cr.jpeg and cr.jpeg_id != last:
                last = cr.jpeg_id
                yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(cr.jpeg)).encode() + b"\r\n\r\n" + cr.jpeg + b"\r\n"
            await asyncio.sleep(0.06)

    return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store"})


@app.get("/api/snapshot/{camera_id}.jpg")
def snapshot(camera_id: str) -> Response:
    cr = runtime.cams.get(camera_id)
    if cr is None or not cr.jpeg:
        raise HTTPException(status_code=404, detail="no frame yet")
    return Response(cr.jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.websocket("/ws")
async def websocket(ws: WebSocket) -> None:
    origin = ws.headers.get("origin")
    if origin and urlparse(origin).netloc != ws.headers.get("host"):
        await ws.close(code=1008)
        return
    await ws.accept()
    q = hub.subscribe()
    try:
        await ws.send_json({"type": "hello", "status": runtime.status(), "sync": sync.status()})
        while True:
            await ws.send_json(await q.get())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        hub.unsubscribe(q)


# -- photo recognition (test photo upload) ------------------------------------
@app.post("/api/recognize")
async def recognize(camera_id: str = Form(...), image: UploadFile = File(...)) -> dict:  # noqa: B008
    frame = _decode_image(await image.read())
    try:
        result = await asyncio.to_thread(service.process_frame, camera_id, frame)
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
        hub.publish({"type": "event", "event": result["event"]})
    return result


# -- events ---------------------------------------------------------------------
_STATUS = "^(confirmed|needs_review)$"


@app.get("/api/events")
def list_events(
    plate: str | None = Query(default=None), camera_id: str | None = Query(default=None),
    direction: str | None = Query(default=None, pattern="^(IN|OUT)$"),
    status: str | None = Query(default=None, pattern=_STATUS),
    from_iso: str | None = Query(default=None), to_iso: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000), offset: int = Query(default=0, ge=0),
) -> list[dict]:
    rows = db.list_events(plate=plate, camera_id=camera_id, direction=direction, status=status,
                          from_iso=from_iso, to_iso=to_iso, limit=limit, offset=offset)
    return [_present_event(e) for e in rows]


def _export_rows(plate, camera_id, direction, status, from_iso, to_iso):
    events = db.list_events(plate=plate, camera_id=camera_id, direction=direction, status=status,
                            from_iso=from_iso, to_iso=to_iso, limit=20000)
    headers = ["id", "plate", "direction", "camera", "local_time", "confidence", "status", "corrected", "raw_ocr", "utc_time"]
    rows = [[e["id"], e["plate"], e["direction"], e["camera_name"] or e["camera_id"],
             _local_time(e["detected_at"], settings.display_tz), round(e["confidence"], 3),
             e["status"], bool(e["corrected"]), e["plate_raw"], e["detected_at"]] for e in events]
    return headers, rows


_FILTERS = dict(
    plate=Query(default=None), camera_id=Query(default=None),
    direction=Query(default=None, pattern="^(IN|OUT)$"), status=Query(default=None, pattern=_STATUS),
    from_iso=Query(default=None), to_iso=Query(default=None),
)


@app.get("/api/events/export.csv")
def export_events(plate: str | None = _FILTERS["plate"], camera_id: str | None = _FILTERS["camera_id"],
                  direction: str | None = _FILTERS["direction"], status: str | None = _FILTERS["status"],
                  from_iso: str | None = _FILTERS["from_iso"], to_iso: str | None = _FILTERS["to_iso"]) -> PlainTextResponse:
    headers, rows = _export_rows(plate, camera_id, direction, status, from_iso, to_iso)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    writer.writerows(rows)
    return PlainTextResponse("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=anpr-events.csv"})


@app.get("/api/events/export.xlsx")
def export_events_xlsx(plate: str | None = _FILTERS["plate"], camera_id: str | None = _FILTERS["camera_id"],
                       direction: str | None = _FILTERS["direction"], status: str | None = _FILTERS["status"],
                       from_iso: str | None = _FILTERS["from_iso"], to_iso: str | None = _FILTERS["to_iso"]) -> Response:
    headers, rows = _export_rows(plate, camera_id, direction, status, from_iso, to_iso)
    return Response(build_xlsx(headers, rows),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=anpr-events.xlsx"})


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
    out = _present_event(updated)
    hub.publish({"type": "event_updated", "event": out})
    sync.wake()
    return out


@app.post("/api/events/{event_id}/confirm")
def confirm_event(event_id: int) -> dict:
    row = db.confirm_event(event_id)
    if row is None:
        raise HTTPException(status_code=400, detail="nothing to confirm: this read has no plate text. Type the plate to fix it.")
    out = _present_event(row)
    hub.publish({"type": "event_updated", "event": out})
    sync.wake()
    return out


@app.post("/api/events/{event_id}/reject")
def reject_event(event_id: int) -> dict:
    row = db.reject_event(event_id)
    if row is None:
        raise HTTPException(status_code=404, detail="event not found")
    hub.publish({"type": "event_removed", "id": event_id})
    return {"ok": True}


@app.get("/api/review")
def review(limit: int = Query(default=100, ge=1, le=500)) -> dict:
    items = [_present_event(e) for e in db.review_queue(limit)]
    return {"items": items, "pending": len(items), "dataset": dataset_summary(db)}


def _media(event_id: int, key: str) -> FileResponse:
    row = db.get_event(event_id)
    path = Path(row[key]).resolve() if row and row.get(key) else None
    base = Path(settings.captures_dir).resolve()
    if path is None or not path.is_file() or base not in path.parents:
        raise HTTPException(status_code=404, detail="image not available")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/media/crop/{event_id}")
def media_crop(event_id: int) -> FileResponse:
    return _media(event_id, "crop_path")


@app.get("/api/media/frame/{event_id}")
def media_frame(event_id: int) -> FileResponse:
    return _media(event_id, "frame_path")


# -- analytics ---------------------------------------------------------------
@app.get("/api/stats")
def stats(days: int = Query(default=7, ge=1, le=60)) -> dict:
    tz = ZoneInfo(settings.display_tz)
    now = datetime.now(tz)
    start_local = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.events_since(start_local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"))
    conf = [r for r in rows if r["status"] == "confirmed"]
    hourly = {"IN": [0] * 24, "OUT": [0] * 24}
    daily: dict[str, dict] = {(start_local + timedelta(days=i)).strftime("%Y-%m-%d"): {"IN": 0, "OUT": 0} for i in range(days)}
    plates: dict[str, int] = {}
    today_key = now.strftime("%Y-%m-%d")
    for r in conf:
        t = datetime.fromisoformat(r["detected_at"].replace("Z", "+00:00")).astimezone(tz)
        day = t.strftime("%Y-%m-%d")
        if day in daily:
            daily[day][r["direction"]] += 1
        if day == today_key:
            hourly[r["direction"]][t.hour] += 1
        plates[r["plate"]] = plates.get(r["plate"], 0) + 1
    today_total = sum(daily.get(today_key, {"IN": 0, "OUT": 0}).values())
    totals_by_hour = [a + b for a, b in zip(hourly["IN"], hourly["OUT"])]
    peak = max(range(24), key=lambda h: totals_by_hour[h]) if today_total else None
    corrected = sum(1 for r in conf if r["corrected"])
    queue = len(db.review_queue(1000))
    reads = len(conf) + queue
    return {
        "today": {"total": today_total, "in": daily.get(today_key, {}).get("IN", 0),
                  "out": daily.get(today_key, {}).get("OUT", 0), "peak_hour": peak},
        "hourly": hourly, "daily": [{"date": d, **v} for d, v in daily.items()],
        "top_plates": [{"plate": p, "visits": n} for p, n in sorted(plates.items(), key=lambda kv: -kv[1])[:5]],
        "quality": {
            "confirmed": len(conf), "corrected": corrected, "review_pending": queue,
            "auto_rate": round((len(conf) - corrected) / reads, 4) if reads else None,
            "correction_rate": round(corrected / len(conf), 4) if conf else None,
        },
        "dataset": dataset_summary(db),
    }


# -- settings -------------------------------------------------------------------
def _model_info() -> dict:
    path = active_model_path()
    if not path:
        return {"installed": False}
    st = path.stat()
    return {"installed": True, "name": path.name, "size_mb": round(st.st_size / 1e6, 1),
            "modified": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
            "source": "installed by you" if path == user_model_path() else "bundled with the app"}


@app.get("/api/settings")
def get_settings() -> dict:
    return {"config": config_store.public(), "cameras": [_present_camera(c) for c in db.list_cameras()],
            "model": _model_info(), "autostart": {"supported": autostart.supported(), "enabled": autostart.is_enabled()},
            "data_dir": str(data_dir()), "version": __version__}


@app.put("/api/settings")
def put_settings(patch: dict) -> dict:
    try:
        config_store.update(patch)
    except ConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    settings.min_confidence = config_store.section("engine")["auto_conf"]
    if "engine" in patch or "storage" in patch:
        _in_background(runtime.reload)
    sync.wake()
    return get_settings()


class AutostartBody(BaseModel):
    enabled: bool


@app.post("/api/system/autostart")
def set_autostart(body: AutostartBody) -> dict:
    if not autostart.supported():
        raise HTTPException(status_code=501, detail="Start with Windows is only available in the Windows app")
    return {"enabled": autostart.set_enabled(body.enabled)}


@app.get("/api/logs/tail", response_class=PlainTextResponse)
def logs_tail(lines: int = Query(default=200, ge=10, le=2000)) -> str:
    return logging_setup.tail(lines)


# -- model hot-swap ------------------------------------------------------------
@app.get("/api/model")
def model_info() -> dict:
    return _model_info()


@app.post("/api/model")
async def upload_model(file: UploadFile = File(...)) -> dict:  # noqa: B008
    """Install a retrained .onnx detector without rebuilding the app."""
    if not (file.filename or "").lower().endswith(".onnx"):
        raise HTTPException(status_code=400, detail="Choose a .onnx file exported from your training run.")
    dest = user_model_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".upload")
    size = 0
    with tmp.open("wb") as fh:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > 300 * 1 << 20:
                tmp.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail="Model is larger than 300 MB.")
            fh.write(chunk)

    def validate() -> None:
        from .engine.detector import OnnxPlateDetector

        OnnxPlateDetector(tmp, 0.3).detect(np.zeros((480, 640, 3), np.uint8))

    try:
        await asyncio.to_thread(validate)
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"This file is not a usable plate detector: {exc}")
    if dest.exists():
        backup = dest.with_name(f"plate_detector.{time.strftime('%Y%m%d-%H%M%S')}.onnx.bak")
        shutil.copyfile(dest, backup)
        for old in sorted(dest.parent.glob("*.onnx.bak"))[:-3]:
            old.unlink(missing_ok=True)
    os.replace(tmp, dest)
    from .engine import factory

    factory.reset()
    _in_background(runtime.reload)
    return {"ok": True, "model": _model_info()}


# -- training export ---------------------------------------------------------------
@app.get("/api/dataset/summary")
def dataset_info() -> dict:
    return dataset_summary(db)


@app.post("/api/dataset/export")
def dataset_export(only_new: bool = Query(default=False)) -> Response:
    data, summary = build_dataset_zip(db, only_new)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    return Response(data, media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename=anpr-training-{stamp}.zip",
        "X-Dataset-Summary": f"{summary['ocr_crops']} crops, {summary['detector_images']} frames, {summary['negatives']} negatives",
    })


# -- cloud sync ----------------------------------------------------------------------
class SyncTest(BaseModel):
    supabase_url: str | None = None
    service_key: str | None = None


@app.get("/api/sync")
def sync_status() -> dict:
    return sync.status()


@app.post("/api/sync/test")
def sync_test(body: SyncTest) -> dict:
    key = body.service_key if body.service_key not in (None, "", "********") else None
    ok, message = sync.test_connection(body.supabase_url, key)
    return {"ok": ok, "message": message}


@app.post("/api/sync/now")
def sync_now() -> dict:
    db.retry_failed_sync()
    sync.wake()
    return sync.status()


# -- dashboard ----------------------------------------------------------------------------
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
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
