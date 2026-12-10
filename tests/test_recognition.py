from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import numpy as np

from app.config import Settings
from app.recognition import YOLOv8EasyOCRAdapter, build_adapter


def test_selected_yolov8_easyocr_backend_requires_external_weights(tmp_path):
    settings = Settings(recognition_backend="yolov8_easyocr", yolov8_plate_weights=tmp_path / "not-provided.pt")
    adapter = build_adapter(settings)
    assert isinstance(adapter, YOLOv8EasyOCRAdapter)
    health = adapter.health()
    assert health["backend"] == "yolov8_easyocr"
    assert health["available"] is False
    assert health["weights_present"] is False
    assert "obtain it from the model author" in health["error"]


def test_yolov8_easyocr_adapter_reads_plate_crop(tmp_path, monkeypatch):
    weights = tmp_path / "plate-model.pt"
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

    class FakeReader:
        def readtext(self, image):
            assert image.shape == (11, 19)
            return [(None, "TN09AB1234", 0.87)]

    ultralytics = ModuleType("ultralytics")
    ultralytics.YOLO = FakeYOLO
    easyocr = ModuleType("easyocr")

    def fake_reader(languages, gpu):
        assert languages == ["en"]
        assert gpu is False
        return FakeReader()

    easyocr.Reader = fake_reader
    monkeypatch.setitem(sys.modules, "ultralytics", ultralytics)
    monkeypatch.setitem(sys.modules, "easyocr", easyocr)

    adapter = YOLOv8EasyOCRAdapter(Settings(yolov8_plate_weights=weights))
    result = adapter.recognize(np.zeros((32, 32, 3), dtype=np.uint8))
    assert result.backend == "yolov8_easyocr"
    assert len(result.reads) == 1
    assert result.reads[0].text == "TN09AB1234"
    assert result.reads[0].confidence == 0.87
    assert result.reads[0].detection_confidence == 0.91
    assert result.reads[0].box == [2, 3, 21, 14]
