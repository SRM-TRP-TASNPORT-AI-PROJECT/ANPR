import numpy as np
import pytest

from app.config import Settings
from app.db import Database
from app.recognition import MockAdapter, PlateRead, RecognitionResult
from app.service import CameraDisabledError, CameraNotFoundError, EventService


class StubAdapter:
    name = "stub"

    def __init__(self, reads):
        self._reads = reads

    def recognize(self, frame):
        return RecognitionResult(reads=self._reads, backend="stub")

    def health(self):
        return {"backend": "stub", "available": True}


@pytest.fixture()
def db(tmp_path):
    return Database(tmp_path / "test.db")


@pytest.fixture()
def settings():
    return Settings(min_confidence=0.5, cooldown_sec=60)


def make_service(db, settings, reads):
    return EventService(db, StubAdapter(reads), settings)


def frame():
    return np.zeros((10, 10, 3), dtype=np.uint8)


def test_confirmed_event_logged_with_camera_direction(db, settings):
    svc = make_service(db, settings, [PlateRead("TN09AB1234", 0.9)])
    result = svc.process_frame("CAM-01", frame())
    assert result["logged"] is True
    assert result["direction"] == "IN"
    assert result["event"]["plate"] == "TN09AB1234"
    assert result["event"]["status"] == "confirmed"


def test_out_camera_direction(db, settings):
    svc = make_service(db, settings, [PlateRead("TN09AB1234", 0.9)])
    result = svc.process_frame("CAM-02", frame())
    assert result["direction"] == "OUT"


def test_no_plate_no_event(db, settings):
    svc = make_service(db, settings, [])
    result = svc.process_frame("CAM-01", frame())
    assert result["logged"] is False
    assert db.list_events() == []


def test_invalid_read_no_event(db, settings):
    svc = make_service(db, settings, [PlateRead("???", 0.99)])
    result = svc.process_frame("CAM-01", frame())
    assert result["read"] is False
    assert db.list_events() == []


def test_low_confidence_needs_review(db, settings):
    svc = make_service(db, settings, [PlateRead("TN09AB1234", 0.2)])
    result = svc.process_frame("CAM-01", frame())
    assert result["event"]["status"] == "needs_review"


def test_duplicate_suppressed(db, settings):
    svc = make_service(db, settings, [PlateRead("TN09AB1234", 0.9)])
    first = svc.process_frame("CAM-01", frame())
    second = svc.process_frame("CAM-01", frame())
    assert first["logged"] is True
    assert second["reason"] == "duplicate_suppressed"
    assert len(db.list_events()) == 1


def test_unknown_and_disabled_camera(db, settings):
    svc = make_service(db, settings, [PlateRead("TN09AB1234", 0.9)])
    with pytest.raises(CameraNotFoundError):
        svc.process_frame("NOPE", frame())
    db.update_camera("CAM-01", enabled=False)
    with pytest.raises(CameraDisabledError):
        svc.process_frame("CAM-01", frame())


def test_manual_correction(db, settings):
    svc = make_service(db, settings, [PlateRead("TN09AB1234", 0.2)])
    result = svc.process_frame("CAM-01", frame())
    event_id = result["event"]["id"]
    updated = svc.correct_event(event_id, "tn09 ab 9999")
    assert updated["plate"] == "TN09AB9999"
    assert updated["status"] == "confirmed"
    assert updated["corrected"] == 1


def test_mock_adapter_shape():
    result = MockAdapter().recognize(frame())
    assert result.reads and result.reads[0].text
