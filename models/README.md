# models/

Drop detector weights here as `plate_detector.onnx` (git-ignored). No rebuild needed to swap models.

- Quick start: `pip install open-image-models && python tools/fetch_bootstrap_model.py`
- Your own model: `python tools/export_onnx.py best.pt --imgsz 416` (run on a dev PC/Colab)

Supported ONNX output layouts: YOLOv8/v11 raw, YOLOv10 end-to-end, YOLOv9 end-to-end `(N,7)`.
