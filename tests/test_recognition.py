from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import numpy as np

from app.config import Settings
from app.recognition import YOLOv11RapidOCRAdapter, build_adapter


def test_selected_yolo_rapidocr_backend_is_configurable(tmp_path):
    settings = Settings(yolo_weights=tmp_path / "not-downloaded.pt")
    adapter = build_adapter(settings)
    assert isinstance(adapter, YOLOv11RapidOCRAdapter)
    health = adapter.health()
    assert health["backend"] == "yolov11_rapidocr"
    assert health["available"] is False
    assert health["weights_present"] is False
    assert "download_plate_model.py" in health["error"]


def test_yolo_rapidocr_adapter_returns_plate_crops(tmp_path, monkeypatch):
    weights = tmp_path / "model.pt"
    weights.write_bytes(b"test model placeholder")

    class TensorList(list):
        def tolist(self):
            return list(self)

    class Box:
        def __init__(self):
            self.xyxy = [TensorList([2.2, 3.1, 20.7, 13.9])]
            self.conf = [SimpleNamespace(item=lambda: 0.91)]

    class FakeYOLO:
        def __init__(self, path):
            assert path == str(weights)

        def predict(self, **kwargs):
            assert kwargs["conf"] == 0.4
            return [SimpleNamespace(boxes=[Box()])]

    class FakeRapidOCR:
        def __call__(self, crop):
            assert crop.shape == (11, 19, 3)
            return ([([0, 0, 1, 1], "TN09AB1234", 0.87)], 0.01)

    ultralytics = ModuleType("ultralytics")
    ultralytics.YOLO = FakeYOLO
    rapidocr = ModuleType("rapidocr_onnxruntime")
    rapidocr.RapidOCR = FakeRapidOCR
    monkeypatch.setitem(sys.modules, "ultralytics", ultralytics)
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", rapidocr)

    adapter = YOLOv11RapidOCRAdapter(Settings(yolo_weights=weights))
    result = adapter.recognize(np.zeros((32, 32, 3), dtype=np.uint8))
    assert result.backend == "yolov11_rapidocr"
    assert len(result.reads) == 1
    assert result.reads[0].text == "TN09AB1234"
    assert result.reads[0].confidence == 0.87
    assert result.reads[0].detection_confidence == 0.91
    assert result.reads[0].box == [2, 3, 21, 14]
