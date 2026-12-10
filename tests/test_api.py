import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

import app.main as main_module


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ANPR_RECOGNITION_BACKEND", "mock")
    monkeypatch.setenv("ANPR_DB_PATH", str(tmp_path / "api.db"))
    # Rebuild app pieces against the temp DB.
    from app.config import load_settings
    from app.db import Database
    from app.recognition import build_adapter
    from app.service import EventService

    settings = load_settings()
    db = Database(settings.db_path)
    main_module.db = db
    main_module.adapter = build_adapter(settings)
    main_module.service = EventService(db, main_module.adapter, settings)
    main_module.settings = settings
    with TestClient(main_module.app) as c:
        yield c
    db.close()


def _jpeg_bytes():
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", frame)
    assert ok
    return buf.tobytes()


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["recognition"]["backend"] == "mock"


def test_cameras_seeded_and_toggle(client):
    cams = client.get("/api/cameras").json()
    assert {c["id"] for c in cams} == {"CAM-01", "CAM-02"}
    r = client.patch("/api/cameras/CAM-01", json={"enabled": False})
    assert r.json()["enabled"] is False


def test_recognize_logs_event_and_dedups(client):
    files = {"image": ("frame.jpg", _jpeg_bytes(), "image/jpeg")}
    r1 = client.post("/api/recognize", data={"camera_id": "CAM-01"}, files=files)
    assert r1.status_code == 200
    assert r1.json()["logged"] is True
    assert r1.json()["direction"] == "IN"

    files = {"image": ("frame.jpg", _jpeg_bytes(), "image/jpeg")}
    r2 = client.post("/api/recognize", data={"camera_id": "CAM-01"}, files=files)
    assert r2.json()["reason"] == "duplicate_suppressed"

    events = client.get("/api/events").json()
    assert len(events) == 1
    assert events[0]["plate"] == "TN09AB1234"


def test_recognize_unknown_camera_404(client):
    files = {"image": ("frame.jpg", _jpeg_bytes(), "image/jpeg")}
    r = client.post("/api/recognize", data={"camera_id": "NOPE"}, files=files)
    assert r.status_code == 404


def test_recognize_bad_image_400(client):
    files = {"image": ("frame.jpg", b"not an image", "image/jpeg")}
    r = client.post("/api/recognize", data={"camera_id": "CAM-01"}, files=files)
    assert r.status_code == 400


def test_event_search_filter_and_csv(client):
    files = {"image": ("frame.jpg", _jpeg_bytes(), "image/jpeg")}
    client.post("/api/recognize", data={"camera_id": "CAM-02"}, files=files)
    assert len(client.get("/api/events", params={"direction": "OUT"}).json()) == 1
    assert client.get("/api/events", params={"direction": "IN"}).json() == []
    assert len(client.get("/api/events", params={"plate": "tn09"}).json()) == 1
    csv_resp = client.get("/api/events/export.csv")
    assert csv_resp.status_code == 200
    assert "TN09AB1234" in csv_resp.text


def test_correction_flow(client):
    files = {"image": ("frame.jpg", _jpeg_bytes(), "image/jpeg")}
    client.post("/api/recognize", data={"camera_id": "CAM-01"}, files=files)
    event = client.get("/api/events").json()[0]
    r = client.patch(
        f"/api/events/{event['id']}/correct", json={"plate": "TN09AB9999"}
    )
    assert r.status_code == 200
    assert r.json()["plate"] == "TN09AB9999"
    assert r.json()["corrected"] == 1
    bad = client.patch(f"/api/events/{event['id']}/correct", json={"plate": "??"})
    assert bad.status_code == 400


def test_dashboard_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "SRM TRP ANPR" in r.text
    for page in ("page-live", "page-log", "page-review", "page-insights", "page-settings"):
        assert f'id="{page}"' in r.text
    assert 'id="savebar"' in r.text
    assert '/app.css' in r.text
    assert '/app.js' in r.text


def test_license_notices_are_served(client):
    notices = client.get("/licenses")
    license_text = client.get("/LICENSE-AGPL-3.0.txt")
    assert notices.status_code == 200
    assert "AGPL-3.0" in notices.text
    assert "ComputerVisionEng" in notices.text
    assert "EasyOCR" in notices.text
    assert license_text.status_code == 200
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in license_text.text


def test_dashboard_assets_available_for_firebase_and_local(client):
    css = client.get("/app.css")
    js = client.get("/app.js")
    assert css.status_code == 200
    assert ".plate" in css.text and 'data-theme="dark"' in css.text
    assert js.status_code == 200
    assert "renderReview" in js.text and "/api/review" in js.text
