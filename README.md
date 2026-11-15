# SRM TRP ANPR — local-first prototype

A browser dashboard and FastAPI backend for gate-camera testing. The recognition flow is adapted from [ComputerVisionEng's YOLOv8 ANPR example](https://github.com/computervisioneng/automatic-number-plate-recognition-python-yolov8): a custom YOLOv8 plate detector, crop preprocessing, then EasyOCR. This app keeps its existing browser webcam, event database, review flow and API rather than copying the upstream video/CSV script. Browser capture supports manual stills and opt-in repeated live scanning.

> **Prototype limits:** the upstream custom plate-detector weights are not in its Git repository. They must be obtained separately from the model author and the exact weight license reviewed. No accuracy, hardware compatibility, security certification or production readiness is claimed. Mock recognition is only for testing the UI/database path.

## Features

- Browser webcam preview with manual **Capture & read plate** and opt-in **Start live scan**. Live scan submits a still JPEG about every 1.5 seconds until stopped; frames are not retained by default.
- Upload a local video in the dashboard to process each frame and preview/download an annotated MP4. Limits: 200 MB and 8,000 frames per upload; video frames are processed synchronously, so long clips may take time.
- YOLOv8 plate detection, grayscale/inverse-threshold crop preprocessing, and EasyOCR text extraction.
- SQLite event history, camera-specific IN/OUT direction, review/correction, filters, CSV export, and cooldown duplicate suppression.
- Dark/light glass-inspired dashboard. Firebase/Cloud Run files are scaffolding only; deployment requires the security, persistence, privacy and AGPL source-availability work described below.

## Requirements and setup

Python 3.10+, a modern browser and a webcam for camera testing. Browser camera access requires HTTPS or localhost.

### Git Bash on Windows

```bash
cd /c/Users/kp571/ANPR
python -m venv .venv
source .venv/Scripts/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install -e '.[yolov8]'
```

### macOS / Linux

```bash
cd /path/to/ANPR
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
pip install -e '.[yolov8]'
```

Acquire the custom plate detector checkpoint from the source author as described in the [upstream README](https://github.com/computervisioneng/automatic-number-plate-recognition-python-yolov8#models). The upstream says it is available via [ComputerVisionEngineer on Patreon](https://www.patreon.com/ComputerVisionEngineer); it is **not** included in the repository, and this project has no downloader or permission to redistribute it. Review the weight and training-dataset terms before use. Store the checkpoint locally at `data/models/license_plate_detector.pt` (that path is Git-ignored), or point `ANPR_YOLOV8_PLATE_WEIGHTS` to its actual location. Then start the app:

```bash
export ANPR_RECOGNITION_BACKEND=yolov8_easyocr
export ANPR_YOLOV8_PLATE_WEIGHTS="$PWD/data/models/license_plate_detector.pt"
export ANPR_YOLO_DEVICE=cpu
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

On Windows Git Bash, `export` applies to that terminal and its child process. The `cpu` device is the most portable initial check; set `ANPR_YOLO_DEVICE=auto` or a supported Ultralytics device after confirming your hardware/runtime. Visit `http://127.0.0.1:8000/` and `/api/health`. When dependencies or weights are missing, the dashboard still runs, but health reports recognition unavailable and real recognition returns a service-unavailable response. Restart the server after changing settings.

To check the UI/API without real weights, set `ANPR_RECOGNITION_BACKEND=mock` before startup. Mock always returns a fixed sample plate and is not OCR. FastALPR remains an optional legacy backend via `pip install -e '.[fastalpr]'`.

## Testing the camera

1. Start the local app and open `http://127.0.0.1:8000/`; allow camera access.
2. Select the physical webcam and the configured gate camera. The gate camera supplies the event direction.
3. Start preview, then use **Capture & read plate** for one frame or **Start live scan** for repeated still frames. Stop scanning when finished.
4. Check the latest result and event history. Invalid reads do not create events; low-confidence valid reads require review; duplicate plate/camera reads inside the cooldown are suppressed.

For video testing, use the dashboard's **Choose video** and **Process video** controls. Select the gate camera, then preview the generated annotated MP4 or download it. The API accepts `POST /api/process-video` with multipart fields `camera_id` and `video`. Upload a clip no larger than 200 MB / 8,000 frames; unsupported or unreadable videos return an explanatory error. The app processes each frame through the configured recognition backend; it does not add vehicle tracking. With `mock`, the output is watermarked as demo-only and uses a fixed sample plate, not real recognition. A working YOLOv8 backend still requires separately acquired custom plate weights.

For a direct image API test:

```bash
curl -F 'camera_id=CAM-01' \
  -F 'image=@/path/to/authorized-test-plate.jpg' \
  http://127.0.0.1:8000/api/recognize
```

Use images you are authorized to process. Health reporting that a model loaded does not establish recognition quality. Evaluate with varied, consented Tamil Nadu plate images under the intended camera angle, distance, blur, glare and lighting. Do not rely on this prototype alone for access decisions.

## Test with an image on your phone

The dashboard can accept a saved photo without using a webcam. To open the dashboard on a phone on the same private Wi-Fi as your Windows PC:

1. Start the app so it listens on the local network:

   ```bash
   python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

2. In Windows, run `ipconfig` and note the PC's **Wi-Fi IPv4 Address** (for example `192.168.1.25`). On your phone, open `http://192.168.1.25:8000` using your actual address.
3. Choose the configured gate camera, tap **Choose plate photo**, select an image from the phone's gallery, then tap **Read photo**. The result appears in the dashboard. Use the YOLOv8 backend and a valid plate-detector checkpoint for a real read; mock mode returns its fixed sample.

The phone and PC must be on the same non-guest Wi-Fi network. If Windows Firewall asks, allow Python/Uvicorn on **Private networks** only. This HTTP LAN method supports photo selection/upload; browsers may block webcam access on a non-secure LAN origin. For a webcam test, open the dashboard on the PC at `http://127.0.0.1:8000` and hold the photo displayed on your phone in front of the PC's webcam. Do not port-forward this app or use it on an untrusted/public network; it has no authentication. Stop the server when testing is done.

## Pipeline scope

The upstream reference script detects vehicles with COCO YOLOv8, tracks vehicle IDs with SORT, detects plates, assigns plates to vehicles, and writes CSV results. This dashboard's video upload instead processes each frame independently through the existing camera-aware event service and returns an annotated MP4. It does not vendor SORT or perform persistent vehicle-ID association; event cooldown suppression is not a vehicle tracker. The uploaded video is temporary processing input/output and is removed after the response is sent.

The reference repository itself does not contain the custom plate-detector checkpoint or the SORT module (its README directs users to obtain the weights separately and download SORT separately). This app intentionally does not silently download third-party model files or copy the upstream script's seven-character plate-format assumption; it preserves the existing broader plate validation and manual review flow.

## Configuration

Settings are read from environment variables; `.env` is not loaded automatically. See `.env.example`.

| Variable | Default | Meaning |
|---|---|---|
| `ANPR_RECOGNITION_BACKEND` | `yolov8_easyocr` | `yolov8_easyocr`, `mock`, or optional `fastalpr` |
| `ANPR_YOLOV8_PLATE_WEIGHTS` | `data/models/license_plate_detector.pt` | Separately acquired custom plate detector checkpoint |
| `ANPR_YOLO_DEVICE` | `cpu` | Ultralytics/EasyOCR device setting; e.g. `cpu`, `0`, `cuda:0`, or `auto` |
| `ANPR_YOLO_CONFIDENCE` | `0.4` | Detector confidence threshold |
| `ANPR_YOLO_IOU` | `0.45` | Detector NMS IoU threshold |
| `ANPR_YOLO_INPUT_SIZE` | `640` | Detector inference size |
| `ANPR_MIN_CONFIDENCE` | `0.5` | Lower OCR confidence means manual review |
| `ANPR_COOLDOWN_SEC` | `60` | Duplicate window per plate and camera |
| `ANPR_DB_PATH` | `data/anpr.db` | SQLite database path |
| `ANPR_SAVE_IMAGES` | `false` | Keep frames for logged events if explicitly enabled |
| `ANPR_CAPTURES_DIR` | `data/captures` | Local retained-image folder |
| `ANPR_TZ` | `Asia/Kolkata` | Display timezone; database timestamps are UTC |

## Licensing and attribution

The requested upstream repository identifies its code as **AGPL-3.0**; this application remains under AGPL-3.0. See [LICENSE](LICENSE), [in-app notices](/licenses), and [the license text](LICENSE-AGPL-3.0.txt). The YOLOv8 code/library is also AGPL-3.0. EasyOCR upstream is Apache-2.0. The source project's custom model is distributed separately; its exact license/redistribution terms were not established by the public repository README, so obtain and review those terms from the author before using or sharing the weights. Review the upstream Roboflow dataset terms as well.

Attribution and sources:

- [ComputerVisionEng ANPR repository](https://github.com/computervisioneng/automatic-number-plate-recognition-python-yolov8) — selected reference; AGPL-3.0.
- [Ultralytics YOLO](https://github.com/ultralytics/ultralytics) — AGPL-3.0.
- [EasyOCR](https://github.com/JaidedAI/EasyOCR) — Apache-2.0.
- [SORT](https://github.com/abewley/sort) — referenced by the upstream project but not included in this app.

For any covered version you distribute, provide its license and Corresponding Source as required. AGPL-3.0 section 13 also addresses modified covered versions operated over a network; a license notice alone is not a substitute for offering the source of the version actually running. Get qualified legal advice for a particular deployment; this is not legal advice.

## Firebase / cloud warning

`firebase.json` and `Dockerfile` remain demo scaffolding. The Docker container intentionally runs mock recognition, has ephemeral SQLite under `/tmp`, and does not bundle custom weights. The app also lacks authentication, authorization, audit logs, rate limiting, durable shared storage and retention controls. Before a public deployment, address those issues, verify model/dataset terms, provide the applicable AGPL Corresponding Source, and review privacy, consent and cloud costs. Captured frames go to the backend for inference; do not expose this prototype publicly as-is.

## API and checks

- `GET /api/health`
- `GET/POST /api/cameras`, `PATCH /api/cameras/{camera_id}`
- `POST /api/recognize` multipart fields `camera_id` and `image`
- `POST /api/process-video` multipart fields `camera_id` and `video`; returns an annotated MP4
- `GET /api/events`, `GET /api/events/export.csv`
- `PATCH /api/events/{event_id}/correct`
- `GET /licenses`, `GET /LICENSE-AGPL-3.0.txt`

Install the test tools (including Starlette's current `httpx2` test client) and run checks with:

```bash
pip install -e '.[test]'
pytest -q
ruff check app tests
mypy app
python -m compileall -q app tests
node --check app/static/app.js
```

Tests use a fake recognizer and generated images. They do not need model weights or a physical webcam and do not measure OCR accuracy.
