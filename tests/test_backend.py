import io
import json
import sqlite3
import time
import zipfile

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import Settings
from app.config_store import ConfigError, ConfigStore
from app.db import Database
from app.engine.detector import Detection
from app.engine.ocr import OCRLine
from app.hub import Hub
from app.runtime import Runtime
from app.sync.worker import SyncError, SyncWorker


# -- fakes -----------------------------------------------------------------
class FakeCapture:
    state, error = "live", ""

    def __init__(self, source):
        self.i = 0
        self.frame = np.random.default_rng(1).integers(0, 255, (240, 320, 3), dtype=np.uint8)

    def start(self): return self
    def stop(self): pass

    def latest(self, after_id=-1):
        self.i += 1
        time.sleep(0.005)
        return self.i, self.frame


class FakeDetector:
    def detect(self, frame):
        return [Detection(100, 100, 220, 140, 0.9)]


class FakeOCR:
    def read(self, image, detect=True):
        return [OCRLine("TN09AB1234", 0.96, [[0, 0], [10, 0], [10, 5], [0, 5]])]


def make_db(tmp_path):
    return Database(tmp_path / "t.db")


def make_settings(tmp_path):
    return Settings(db_path=tmp_path / "t.db", captures_dir=tmp_path / "cap", recognition_backend="mock")


# -- db migration ------------------------------------------------------------
def test_v1_database_migrates_to_v2_and_backfills_uuid(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
    INSERT INTO schema_migrations VALUES (1, 'x');
    CREATE TABLE cameras (id TEXT PRIMARY KEY, name TEXT NOT NULL, direction TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'default', enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, plate TEXT NOT NULL, plate_raw TEXT NOT NULL DEFAULT '', direction TEXT NOT NULL, camera_id TEXT NOT NULL, camera_name TEXT NOT NULL DEFAULT '', detected_at TEXT NOT NULL, confidence REAL NOT NULL DEFAULT 0, detection_confidence REAL, status TEXT NOT NULL DEFAULT 'confirmed', corrected INTEGER NOT NULL DEFAULT 0, image_path TEXT, created_at TEXT NOT NULL);
    INSERT INTO cameras VALUES ('CAM-01','Gate','IN','default',1,'t','t');
    INSERT INTO events (plate,direction,camera_id,detected_at,created_at) VALUES ('TN09AB1234','IN','CAM-01','2026-01-01T00:00:00Z','t');
    """)
    conn.commit(); conn.close()
    db = Database(path)
    ev = db.list_events()[0]
    assert ev["uuid"] and ev["sync_status"] in (None, "pending")
    db.close()
    Database(path).close()  # idempotent second open


def test_review_workflow_and_sync_counters(tmp_path):
    db = make_db(tmp_path)
    base = dict(direction="IN", camera_id="CAM-01", detected_at="2026-12-10T05:00:00Z")
    a = db.create_event({**base, "plate": "TN09AB1234", "status": "needs_review", "confidence": 0.7})
    b = db.create_event({**base, "plate": "", "plate_raw": "T?", "status": "needs_review"})
    assert [e["id"] for e in db.review_queue()] == [b, a]
    assert db.confirm_event(b) is None          # no plate text -> cannot confirm blindly
    assert db.confirm_event(a)["status"] == "confirmed"
    assert db.reject_event(b)["rejected"] == 1
    assert db.review_queue() == []
    assert [e["id"] for e in db.list_events()] == [a]  # rejected hidden
    assert db.sync_counts()["pending"] == 1
    db.mark_synced([a])
    assert db.sync_counts()["synced"] == 1
    assert len(db.training_candidates()) == 2


# -- config store ----------------------------------------------------------------
def test_config_validation_persistence_and_secret_masking(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    with pytest.raises(ConfigError):
        store.update({"engine": {"lock_frames": 99}})
    with pytest.raises(ConfigError):
        store.update({"engine": {"nope": 1}})
    with pytest.raises(ConfigError):
        store.update({"engine": {"review_conf": 0.95, "auto_conf": 0.9}})
    with pytest.raises(ConfigError):
        store.update({"cloud": {"supabase_url": "http://insecure.example"}})
    store.update({"cloud": {"supabase_url": "https://abc.supabase.co/", "service_key": "SECRET", "enabled": True}})
    assert ConfigStore(tmp_path / "config.json").section("cloud")["supabase_url"] == "https://abc.supabase.co"
    pub = store.public()["cloud"]
    assert pub["service_key"] == "********" and pub["has_service_key"]
    store.update({"cloud": {"service_key": "********"}})   # masked value must not overwrite
    assert store.section("cloud")["service_key"] == "SECRET"


# -- sync ----------------------------------------------------------------------------
class FakeSupabase:
    def __init__(self, url, key, bucket):
        self.rows, self.crops, self.fail = [], {}, None

    def ping(self): pass

    def upload_crop(self, name, data):
        if self.fail: raise self.fail
        self.crops[name] = data

    def upsert_events(self, rows):
        if self.fail: raise self.fail
        self.rows += rows


def test_sync_pushes_confirmed_events_once_and_survives_offline(tmp_path):
    db, store = make_db(tmp_path), ConfigStore(tmp_path / "c.json")
    store.update({"cloud": {"enabled": True, "supabase_url": "https://x.supabase.co", "service_key": "k"}})
    crop = tmp_path / "c.jpg"; crop.write_bytes(b"jpg")
    base = dict(direction="IN", camera_id="CAM-01", detected_at="2026-12-10T05:00:00Z", status="confirmed")
    db.create_event({**base, "plate": "TN09AB1234", "crop_path": str(crop)})
    db.create_event({**base, "plate": "KA01MJ4567", "status": "needs_review"})  # never synced
    fake = FakeSupabase("", "", "")
    worker = SyncWorker(db, store, Hub(), client_factory=lambda *a: fake)
    fake.fail = SyncError("network: down", True)
    with pytest.raises(SyncError):
        worker.sync_once()
    assert db.sync_counts()["pending"] == 1        # nothing lost while offline
    fake.fail = None
    assert worker.sync_once() == 1
    assert worker.sync_once() == 0                 # idempotent
    assert fake.rows[0]["plate"] == "TN09AB1234" and fake.rows[0]["crop_name"].endswith(".jpg")
    assert len(fake.crops) == 1 and db.sync_counts()["synced"] == 1


def test_sync_permanent_error_marks_failed_not_retried_forever(tmp_path):
    db, store = make_db(tmp_path), ConfigStore(tmp_path / "c.json")
    store.update({"cloud": {"enabled": True, "supabase_url": "https://x.supabase.co", "service_key": "k"}})
    db.create_event(dict(direction="IN", camera_id="CAM-01", detected_at="2026-12-10T05:00:00Z", plate="TN09AB1234"))
    fake = FakeSupabase("", "", ""); fake.fail = SyncError("HTTP 401: denied", False)
    worker = SyncWorker(db, store, Hub(), client_factory=lambda *a: fake)
    assert worker.sync_once() == 0
    assert db.sync_counts()["failed"] == 1


# -- runtime (fake camera + fake models) ---------------------------------------------------
def test_runtime_end_to_end_logs_one_event_and_notifies(tmp_path):
    db, store, hub = make_db(tmp_path), ConfigStore(tmp_path / "c.json"), Hub()
    store.update({"engine": {"max_fps": 30}})
    db.update_camera("CAM-01", source="fake")
    rt = Runtime(db, store, hub, make_settings(tmp_path), capture_factory=FakeCapture,
                 detector=FakeDetector(), ocr=FakeOCR())
    woke = []
    rt.on_new_event = lambda: woke.append(1)
    rt.start()
    try:
        deadline = time.time() + 8
        while time.time() < deadline and not db.list_events():
            time.sleep(0.05)
        events = db.list_events()
        assert len(events) == 1 and events[0]["plate"] == "TN09AB1234" and events[0]["direction"] == "IN"
        assert events[0]["crop_path"] and woke
        time.sleep(0.4)
        assert len(db.list_events()) == 1                      # cooldown: no duplicates
        assert rt.status()["engine"] == "running" and rt.cams["CAM-01"].jpeg
    finally:
        rt.stop()


def test_runtime_reports_missing_model(tmp_path, monkeypatch):
    monkeypatch.setattr("app.paths.active_model_path", lambda: None)
    monkeypatch.setattr("app.engine.factory.active_model_path", lambda: None)
    db, store = make_db(tmp_path), ConfigStore(tmp_path / "c.json")
    rt = Runtime(db, store, Hub(), make_settings(tmp_path))
    rt.start()
    assert rt.status()["engine"] == "no_model" and "model" in rt.status()["message"].lower()


# -- API -------------------------------------------------------------------------------------
@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANPR_AUTOSTART", "0")
    monkeypatch.setenv("ANPR_DATA_DIR", str(tmp_path))
    settings = make_settings(tmp_path)
    db, store = Database(settings.db_path), ConfigStore(tmp_path / "config.json")
    old = (main_module.settings, main_module.db, main_module.config_store)
    main_module.wire(settings, db, store)
    with TestClient(main_module.app) as c:
        c.db, c.tmp = db, tmp_path
        yield c
    main_module.wire(*old)
    db.close()


def _add(client, plate="TN09AB1234", status="confirmed", **kw):
    (client.tmp / "cap" / "crops").mkdir(parents=True, exist_ok=True)
    crop = client.tmp / "cap" / "crops" / f"{time.time_ns()}.jpg"
    cv2.imwrite(str(crop), np.full((40, 120, 3), 200, np.uint8))
    return client.db.create_event(dict(direction="IN", camera_id="CAM-01", camera_name="Gate Entry",
        detected_at="2026-12-10T05:00:00Z", plate=plate, status=status, crop_path=str(crop), **kw))


def test_status_and_settings_roundtrip(client):
    assert client.get("/api/status").json()["engine"] in {"stopped", "running", "no_model"}
    r = client.put("/api/settings", json={"engine": {"lock_frames": 4}, "cloud": {"service_key": "abc"}})
    assert r.status_code == 200 and r.json()["config"]["engine"]["lock_frames"] == 4
    assert r.json()["config"]["cloud"]["service_key"] == "********"
    assert client.put("/api/settings", json={"engine": {"lock_frames": 0}}).status_code == 400


def test_review_confirm_fix_reject_flow_and_media(client):
    a, b = _add(client, status="needs_review"), _add(client, "T?9", status="needs_review")
    q = client.get("/api/review").json()
    assert q["pending"] == 2 and q["items"][0]["crop_url"]
    assert client.get(q["items"][0]["crop_url"]).headers["content-type"] == "image/jpeg"
    assert client.post(f"/api/events/{a}/confirm").json()["status"] == "confirmed"
    assert client.patch(f"/api/events/{b}/correct", json={"plate": "tn 09 ab 1234"}).json()["plate"] == "TN09AB1234"
    c = _add(client, status="needs_review")
    assert client.post(f"/api/events/{c}/reject").status_code == 200
    assert client.get("/api/review").json()["pending"] == 0
    assert client.post("/api/events/99999/reject").status_code == 404


def test_exports_stats_and_dataset(client):
    a = _add(client, status="needs_review")
    client.post(f"/api/events/{a}/confirm")
    _add(client, "KA01MJ4567")
    csv_text = client.get("/api/events/export.csv").text
    assert csv_text.startswith("﻿id,plate") and "KA01MJ4567" in csv_text
    x = client.get("/api/events/export.xlsx")
    assert zipfile.ZipFile(io.BytesIO(x.content)).testzip() is None
    assert b"KA01MJ4567" in zipfile.ZipFile(io.BytesIO(x.content)).read("xl/worksheets/sheet1.xml")
    st = client.get("/api/stats?days=7").json()
    assert st["quality"]["confirmed"] >= 0 and len(st["hourly"]["IN"]) == 24
    z = client.post("/api/dataset/export")
    zf = zipfile.ZipFile(io.BytesIO(z.content))
    assert "ocr/labels.csv" in zf.namelist() and "TN09AB1234" in zf.read("ocr/labels.csv").decode()
    assert client.get("/api/dataset/summary").json()["new_since_last_export"] == 0


def test_dataset_yolo_labels_from_frames(client):
    (client.tmp / "cap" / "frames").mkdir(parents=True, exist_ok=True)
    frame = client.tmp / "cap" / "frames" / "f.jpg"; cv2.imwrite(str(frame), np.zeros((100, 200, 3), np.uint8))
    eid = _add(client, status="needs_review", frame_path=str(frame), box=json.dumps([20, 40, 120, 60, 200, 100]))
    client.post(f"/api/events/{eid}/confirm")
    zf = zipfile.ZipFile(io.BytesIO(client.post("/api/dataset/export").content))
    label = [n for n in zf.namelist() if n.startswith("detector/labels/")][0]
    assert zf.read(label).decode().split() == ["0", "0.350000", "0.500000", "0.500000", "0.200000"]


def test_model_upload_rejects_garbage_and_wrong_extension(client):
    assert client.post("/api/model", files={"file": ("m.txt", b"x")}).status_code == 400
    r = client.post("/api/model", files={"file": ("m.onnx", b"not an onnx")})
    assert r.status_code == 400 and "not a usable" in r.json()["detail"]


def test_local_only_guard_blocks_foreign_host_and_cross_site_writes(client):
    assert client.get("/api/status", headers={"host": "evil.example.com"}).status_code == 403
    r = client.put("/api/settings", json={}, headers={"origin": "https://evil.example.com"})
    assert r.status_code == 403


def test_websocket_hello_and_event_push(client):
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        main_module.hub.publish({"type": "event", "event": {"plate": "X"}})
        assert ws.receive_json()["type"] in {"event", "status"}


def test_sync_test_endpoint_reports_failure_clearly(client):
    r = client.post("/api/sync/test", json={"supabase_url": "https://nonexistent.invalid", "service_key": "k"})
    assert r.status_code == 200 and r.json()["ok"] is False and r.json()["message"]
