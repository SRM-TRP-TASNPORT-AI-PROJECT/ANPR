# Phase 2 — ANPR engine (`app/engine/`)

| Module | Role |
|---|---|
| `plates_in.py` | Indian plate regex (standard + BH), state-code check, position-aware O/0 I/1 S/5 B/8 Z/2 repair, junk-glyph trimming |
| `detector.py` | ONNX Runtime YOLO detector (no PyTorch), 3 output layouts |
| `preprocess.py` | perspective correction, deskew, CLAHE, bilateral denoise, adaptive threshold, edge padding |
| `ocr.py` | RapidOCR (PP-OCR on ONNX), fast rec-only path, two-line plate merge, best-variant selection |
| `tracker.py` | IoU plate tracker |
| `lock.py` | N-consecutive / majority-vote number lock, per-char consensus, confidence routing, cooldown |
| `pipeline.py` | `ANPRPipeline.process(frame)` and `EngineConfig` |

Benchmark: `python -m tools.benchmark --help`
