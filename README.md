# SRM TRP ANPR — local-first prototype

A browser dashboard and FastAPI backend for gate-camera testing. The selected recognition flow is the Rogit-28/ANPR approach: a locally run YOLOv11 license-plate detector, followed by RapidOCR on each plate crop. The app also retains a manual still capture and adds opt-in live scanning from the browser webcam. Events remain in local SQLite by default.

> **Prototype limits:** detector weights are not included or downloaded automatically; install the optional inference stack and fetch the model separately. No plate-recognition accuracy, hardware compatibility, security certification, or production readiness is claimed. Use the mock backend only to test the UI/database path. Do not rely on this system alone to make access decisions.

## What it does

- Browser webcam preview with manual **Capture & read plate** and opt-in **Start live scan**. Live scan posts one still frame every 1.5 seconds while enabled; it is not a video stream and can be stopped at any time.
- YOLOv11 fine-tuned plate detection followed by RapidOCR over each detected crop. Multiple candidate plates may be identified; service logic chooses the highest OCR-confidence read for event handling.
- Camera configuration determines IN/OUT direction. Invalid text is rejected, low-confidence valid reads need review, and repeated plate/camera events are suppressed for the configured cooldown.
- SQLite event history, review/correction, filters, CSV export. Captured images are not retained unless `ANPR_SAVE_IMAGES=true`.
- Dark/light glass-inspired dashboard. Firebase Hosting configuration remains a demo scaffold; review cloud, privacy, persistence, authentication, and licensing obligations before any deployment.

## Requirements and setup

Python 3.10+, a modern browser and (for camera testing) a webcam. Browser camera access requires HTTPS or localhost.

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install -e ".[yolov11]"
python scripts/download_plate_model.py --variant s
$env:ANPR_RECOGNITION_BACKEND = "yolov11_rapidocr"
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### macOS / Linux

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install -e '.[yolov11]'
python scripts/download_plate_model.py --variant s
export ANPR_RECOGNITION_BACKEND=yolov11_rapidocr
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/`. The detector checkpoint is downloaded to `data/models/` and ignored by Git. The selected small (`s`) checkpoint is about 19 MB per the upstream downloader. YOLO uses the configured `ANPR_YOLO_DEVICE` (`auto` by default); RapidOCR uses its installed ONNX Runtime provider. CPU operation may be slower. Model load/inference requires the optional dependencies and weights to be present. `/api/health` reports their status; if missing, the app stays usable but real recognition returns a clear service-unavailable response. **The weight download needs internet access to Hugging Face from the machine running the script.** No weight download or installation is performed implicitly by app startup.

To run the UI without installing the large model stack, use `ANPR_RECOGNITION_BACKEND=mock` (PowerShell: `$env:ANPR_RECOGNITION_BACKEND="mock"`). Mock reads always return a sample plate and are not real recognition. `fastalpr` remains an optional alternative through `pip install -e '.[fastalpr]'`; it is not the selected detector/OCR pipeline.

## Live camera workflow

1. Open the dashboard and allow browser camera permission. Select the physical webcam, then select the configured gate camera (which supplies the event direction).
2. Start preview. For one-off recognition press **Capture & read plate**. For repeated recognition press **Start live scan**; a still JPEG is submitted at approximately 1.5-second intervals until stopped or an error occurs.
3. Inspect the latest read and event history. A recognized read is not necessarily a confirmed event: invalid text is rejected, low-confidence reads need manual review, and duplicate events inside the cooldown are suppressed.
4. Stop live scanning and stop the camera when finished.

Frames are transmitted to the FastAPI server while live scanning is enabled. In a local setup, the server is your local machine; a hosted backend receives the frames over HTTPS. No captured image is stored by default. Enabling image retention writes frames only when an event is logged and requires a local retention/deletion policy.

## Configuration

All settings are environment variables (the app does not automatically load `.env`; `.env.example` is a reference).

| Variable | Default | Meaning |
|---|---|---|
| `ANPR_RECOGNITION_BACKEND` | `yolov11_rapidocr` | `yolov11_rapidocr`, `mock`, or `fastalpr` |
| `ANPR_YOLO_WEIGHTS` | `data/models/license-plate-finetune-v1s.pt` | Locally downloaded checkpoint path |
| `ANPR_YOLO_DEVICE` | `auto` | Ultralytics device selector, e.g. `cpu`, `0`, `cuda:0` |
| `ANPR_YOLO_CONFIDENCE` | `0.4` | YOLO detection threshold |
| `ANPR_YOLO_IOU` | `0.45` | YOLO NMS IoU threshold |
| `ANPR_YOLO_INPUT_SIZE` | `640` | YOLO inference image size |
| `ANPR_MIN_CONFIDENCE` | `0.5` | OCR confidence below this requires review |
| `ANPR_COOLDOWN_SEC` | `60` | Duplicate window per normalized plate + camera |
| `ANPR_DB_PATH` | `data/anpr.db` | SQLite path |
| `ANPR_SAVE_IMAGES` | `false` | Keep frames for logged events if explicitly enabled |
| `ANPR_CAPTURES_DIR` | `data/captures` | Local retained image directory |
| `ANPR_TZ` | `Asia/Kolkata` | Display timezone (database timestamps are UTC) |
| `ANPR_MOCK_PLATE` | `TN09AB1234` | Mock-only sample plate |
| `ANPR_MOCK_CONFIDENCE` | `0.95` | Mock-only confidence |

Camera direction is attached to the selected configured gate camera, never inferred from plate text. Seed cameras are `CAM-01` (IN) and `CAM-02` (OUT).

## Model download and licensing

Use `python scripts/download_plate_model.py --variant s` to obtain the selected checkpoint from `morsetechlab/yolov11-license-plate-detection`. Variants are n/s/m/l/x. The helper writes atomically into `data/models/`; it does not check in the binary. Verify downloaded artifacts against the upstream model card and inspect each exact package/model version before redistribution.

**AGPL-3.0 is an intentional licensing choice for this integration.** Upstream identifies Ultralytics YOLO11 and the MorseTechLab fine-tuned checkpoint as AGPL-3.0; the MorseTechLab model card requests attribution to Roboflow, Ultralytics, and MorseTechLab. RapidOCR upstream code is Apache-2.0; review the OCR model and package notices as well. See [LICENSE](LICENSE), [the in-app notices](/licenses), and [license text](LICENSE-AGPL-3.0.txt). This project is offered under AGPL-3.0. For distributed copies, provide the license and Corresponding Source as required. AGPL-3.0 section 13 also requires operators who modify a covered version and let users interact with it remotely over a network to offer those users the Corresponding Source of that version. A license page alone does not satisfy that source offer; publish the complete running source and build/run scripts where users can access them. Obtain legal advice for a particular deployment; this is not legal advice.

Attributions and upstream references:

- [Rogit-28/ANPR](https://github.com/Rogit-28/ANPR) — selected architecture reference; YOLOv11 + RapidOCR approach.
- [Ultralytics YOLO11](https://github.com/ultralytics/ultralytics) — AGPL-3.0.
- [MorseTechLab plate checkpoint and model card](https://huggingface.co/morsetechlab/yolov11-license-plate-detection) — model card identifies AGPL-3.0 and requests Roboflow, Ultralytics, and MorseTechLab attribution.
- [RapidOCR](https://github.com/RapidAI/RapidOCR) — Apache-2.0 source; review bundled/upstream OCR model notices separately.

No detector or OCR accuracy claim is made. Validate using authorized/consented plates under the actual Tamil Nadu camera, angle, lighting, plate size, glare, blur, and vehicle conditions. Keep the evaluation dataset out of Git and retain appropriate privacy controls.

## Firebase / cloud hosting warning

`firebase.json` and `Dockerfile` are scaffolding, not a production-ready or fully compliant deployment. The current container intentionally runs the `mock` backend and ephemeral SQLite in `/tmp`; model weights are not included. Public deployments also lack authentication, authorization, audit logging, rate limits, durable shared storage, and retention controls. The Firebase Hosting rewrite requires a Cloud Run service and linked billing account; free quotas are not a guarantee of zero cost. Before deployment, implement authentication and access control, durable database and backups, privacy/retention controls, secure model artifact delivery, appropriate source-code availability for the AGPL-covered version, and a reviewed cloud budget. A cloud backend receives every submitted camera frame; obtain consent and approvals first. Do not expose the demo backend publicly as-is.

## API

- `GET /api/health`
- `GET/POST /api/cameras`, `PATCH /api/cameras/{camera_id}`
- `POST /api/recognize` multipart `camera_id` and `image`
- `GET /api/events` (plate, camera, direction, status and time filters)
- `GET /api/events/export.csv`
- `PATCH /api/events/{event_id}/correct`
- `GET /licenses` and `GET /LICENSE-AGPL-3.0.txt`

## Tests and checks

```bash
pip install -e '.[test]'
pytest -q
ruff check app tests
mypy app
python -m compileall -q app tests scripts
node --check app/static/app.js
```

Tests use fake recognition and generated images and do not download weights or require a webcam. They establish application-path behavior only, not recognition quality.
