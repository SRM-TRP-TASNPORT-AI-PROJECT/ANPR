import numpy as np

from app.engine.detector import Detection, OnnxPlateDetector, letterbox
from app.engine.ocr import OCRLine
from app.engine.pipeline import ANPRPipeline, EngineConfig
from app.engine.tracker import IoUTracker, iou


class FakeDetector:
    def __init__(self, boxes_per_frame):
        self.seq = list(boxes_per_frame)
        self.i = 0

    def detect(self, frame):
        b = self.seq[min(self.i, len(self.seq) - 1)]
        self.i += 1
        return [Detection(*x, 0.9) for x in b]


class FakeOCR:
    def __init__(self, texts):
        self.texts, self.i = list(texts), 0

    def read(self, image, detect=True):
        t = self.texts[min(self.i, len(self.texts) - 1)]
        self.i += 1
        return [OCRLine(t, 0.95, [[0, 0], [10, 0], [10, 5], [0, 5]])]


def frame():
    rng = np.random.default_rng(0)
    return rng.integers(0, 255, (240, 320, 3), dtype=np.uint8)


def cfg(**kw):
    base = dict(min_plate_sharpness=0.0, perspective=False, lock_frames=3)
    base.update(kw)
    return EngineConfig(**base)


def test_iou_and_tracker_keeps_identity():
    assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    tr = IoUTracker()
    p1, _ = tr.update([Detection(10, 10, 110, 50, 0.9)], 0)
    p2, _ = tr.update([Detection(14, 12, 114, 52, 0.9)], 1)
    assert p1[0][0].id == p2[0][0].id


def test_pipeline_locks_vehicle_once_across_frames():
    boxes = [[(100, 100, 220, 140)]] * 6
    pipe = ANPRPipeline(cfg(), FakeDetector(boxes), FakeOCR(["TN09AB1234"]))
    events = []
    for _ in range(6):
        events += pipe.process(frame()).events
    assert [e.plate for e in events] == ["TN09AB1234"]
    assert events[0].status == "confirmed"


def test_pipeline_survives_ocr_noise_and_logs_correct_plate():
    boxes = [[(100, 100, 220, 140)]] * 8
    texts = ["TN09AB1234", "TN09A81234", "TNO9AB1234", "TN 09 AB 1234", "TN09AB1234"]
    pipe = ANPRPipeline(cfg(), FakeDetector(boxes), FakeOCR(texts))
    events = []
    for _ in range(8):
        events += pipe.process(frame()).events
    assert len(events) == 1 and events[0].plate == "TN09AB1234"


def test_cooldown_blocks_second_vehicle_with_same_plate():
    gap = [[]] * 12  # long gap so the first track expires
    boxes = [[(100, 100, 220, 140)]] * 4 + gap + [[(100, 100, 220, 140)]] * 4
    pipe = ANPRPipeline(cfg(), FakeDetector(boxes), FakeOCR(["TN09AB1234"]))
    events, suppressed = [], []
    for _ in range(len(boxes)):
        r = pipe.process(frame())
        events += r.events
        suppressed += r.suppressed
    events += pipe.flush()
    assert len(events) == 1 and len(suppressed) >= 1


def test_small_plates_are_ignored_and_bad_frames_do_not_crash():
    pipe = ANPRPipeline(cfg(min_plate_width=60), FakeDetector([[(10, 10, 40, 25)]] * 5), FakeOCR(["TN09AB1234"]))
    for _ in range(5):
        assert pipe.process(frame()).events == []
    assert pipe.process(None).events == []
    assert pipe.stats["ocr_calls"] == 0


def test_detector_failure_is_contained():
    class Boom:
        def detect(self, f):
            raise RuntimeError("corrupt")

    pipe = ANPRPipeline(cfg(), Boom(), FakeOCR(["x"]))
    assert pipe.process(frame()).events == []


def test_letterbox_and_yolov8_decode():
    img = np.zeros((100, 200, 3), np.uint8)
    out, scale, px, py = letterbox(img, 416)
    assert out.shape == (416, 416, 3) and scale == 2.08 and px == 0 and py == 104
    det = object.__new__(OnnxPlateDetector)
    det.conf_threshold, det.iou_threshold = 0.4, 0.45
    raw = np.zeros((1, 5, 50), np.float32)  # (1, 4+nc, N)
    raw[0, :, 0] = [100, 100, 40, 20, 0.9]
    raw[0, :, 1] = [100, 100, 40, 20, 0.1]
    boxes, scores = det._decode(raw)
    assert boxes.shape == (1, 4) and boxes[0].tolist() == [80, 90, 120, 110] and scores[0] > 0.89
    e2e = np.array([[[1, 2, 30, 40, 0.8, 0], [0, 0, 5, 5, 0.1, 0]]], np.float32)
    b2, s2 = det._decode(e2e)
    assert len(b2) == 1 and b2[0].tolist() == [1, 2, 30, 40]


def test_decode_batched_end2end_and_empty():
    det = object.__new__(OnnxPlateDetector)
    det.conf_threshold, det.iou_threshold = 0.4, 0.45
    rows = np.array([[0, 10, 20, 110, 60, 0, 0.9], [0, 1, 1, 9, 9, 0, 0.2]], np.float32)
    b, s = det._decode(rows)
    assert b.tolist() == [[10, 20, 110, 60]] and s.tolist() == [np.float32(0.9)]
    assert det._decode(np.zeros((0, 7), np.float32))[0].shape == (0, 4)
