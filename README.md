# SRM TRP ANPR — local prototype

A standalone, local-first Automatic Number Plate Recognition prototype for SRM TRP gate operators. It serves a browser dashboard from a local FastAPI process, uses browser camera permissions to preview and capture frames, runs recognition on the local backend, and stores entry/exit events in SQLite. No cloud service is used by the default configuration.

> **Prototype boundary:** the default `mock` recognizer always returns a sample plate and is for UI/integration testing only. It does not detect or read a real plate. Real local recognition is available through optional FastALPR, but its results on Indian plates have not been evaluated here. No webcam hardware test, Windows packaging, accuracy claim, or production/security certification has been performed.

## Current features

- Dashboard served at `http://127.0.0.1:8000/` with health status, live browser webcam preview, manual **Capture & read plate**, latest result, camera configuration, history/search, and CSV export.
- Browser `getUserMedia` capture sends still JPEG frames to the local FastAPI backend. Operators can capture one frame or opt into live scan, which submits a still about every 1.5 seconds; no continuous video stream is uploaded.
- Saved plate photos can be selected and submitted from the device running the dashboard or a phone on the same private Wi-Fi.
- Seeded camera configurations: `CAM-01` / Gate Entry / **IN**, `CAM-02` / Gate Exit / **OUT**. Direction comes only from the selected camera configuration. It is never guessed from the plate.
- SQLite events store normalized and raw OCR text, IN/OUT, camera ID/name, UTC timestamp, OCR and detector confidence, review/correction state, and optional local image path.
- Invalid/empty reads do not create events. Low-confidence valid reads are marked `needs_review`; manual correction normalizes the plate and confirms the event.
- Duplicate suppression is atomic for the same plate + camera within the configured cooldown.
- Search supports plate substring, camera, direction, status and local date/time range; export filtered events as CSV.
- Optional image retention is disabled by default. When explicitly enabled, a locally captured JPEG for a logged frame is kept under `data/captures/` (or configured `ANPR_CAPTURES_DIR`).

## Requirements

- Python 3.10 or newer.
- A modern browser with camera access (Chrome/Edge/Firefox recommended) and a webcam for hardware testing.
- Internet is needed only to install packages or (for FastALPR) download model files on first run. The mock app itself runs offline after setup.

## Setup and run

### Windows PowerShell

```powershell
cd path\to\ANPR
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/`. For the default local test, leave `ANPR_RECOGNITION_BACKEND=mock`. On first launch, the SQLite database is created automatically at `data/anpr.db` and camera defaults are seeded.

If PowerShell blocks virtual-environment activation, use `Set-ExecutionPolicy -Scope Process RemoteSigned` in that PowerShell window, then activate again, or run `.venv\Scripts\python.exe -m pip install -r requirements.txt` and `.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000` without activation.

### macOS / Linux

```bash
cd /path/to/ANPR
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Visit `http://127.0.0.1:8000/`. `localhost`/`127.0.0.1` is intentional: browsers permit camera access from localhost. Do not expose this prototype to a public network; it has no authentication or role controls. Keep the terminal open while using it; press Ctrl+C to stop.

The app reads environment variables directly. It does not automatically load `.env`; the sample file documents settings and is safe to copy, but to override defaults export variables in the shell (or use your preferred environment loader). `.env` is ignored by Git.

## Select and test a webcam

1. Start the server and open the dashboard at the local URL. Grant camera permission when the browser prompts. If you previously denied permission, allow it in the browser's site settings and reload.
2. Choose the device in **Camera (this device)**. Device names may appear only after permission is granted. Select **Gate camera** separately: this chooses the configured event camera and its IN/OUT direction; it does not choose the physical webcam.
3. Click **Start camera** and verify the live preview. Use **Capture & read plate** for one frame, or opt into **Start live scan** to submit a still frame every 1.5 seconds; stop it any time.
4. With the default mock backend, expected output is the fixed sample `TN09AB1234`; this proves the UI/API/database path only, not webcam plate recognition. Verify an event appears once and repeated reads within the cooldown say **Duplicate suppressed**.
5. Select the other gate camera and check that the badge/event direction changes to OUT. Stop the camera when finished.

If no camera appears, check OS privacy settings, browser camera permission, USB connection, and close other applications using the camera. If the preview is black or the wrong device appears, stop the preview, select another camera, then start again. Camera hardware compatibility is not claimed until tested on your device.

## Test with a saved photo on a phone

The dashboard can read a saved photo without using a webcam. To open it on a phone sharing the same private Wi-Fi as the Windows PC:

1. Run the app so it listens on the local network:

   ```bash
   python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

2. On Windows, run `ipconfig` and note the PC's Wi-Fi IPv4 address. On the phone, open `http://<PC-address>:8000` using that address.
3. Select the gate camera, tap **Choose plate photo**, pick an image from the phone gallery, then tap **Read photo**. For real recognition, configure FastALPR and validate it with authorized Indian-plate examples. Mock mode returns a fixed sample and is not OCR.

Keep both devices on the same trusted, non-guest Wi-Fi network. If Windows Firewall asks, allow Python/Uvicorn on **Private networks** only. Do not port-forward the app or use it on an untrusted/public network; it has no authentication. Webcam access on a non-secure LAN origin may be blocked by the browser, but saved-photo selection/upload works. Stop the server when finished.

## UI themes

The dashboard supports dark and light themes; the operator preference is saved in the browser. Panels use the supplied glass-inspired material treatment with a CSS-generated texture, so the interface does not make a third-party texture or font request. On a narrow screen, panels and forms stack and history remains horizontally scrollable.

## Firebase Hosting / free-tier cloud preview

This repository now includes `firebase.json` for static Hosting from `app/static`, a same-origin `/api/**` rewrite to a Cloud Run service named `anpr-api` in `asia-south1`, and a demo `Dockerfile`. The frontend keeps calling relative `/api/...` paths; FastAPI also exposes `/app.css` and `/app.js` when run locally or in the container. Static Firebase Hosting has a no-cost quota, and Cloud Run has monthly no-cost usage quotas, but quota terms can change. Firebase Hosting's Cloud Run integration requires a linked Cloud Billing account even when usage might fall within Cloud Run's no-cost quotas. Check current [Firebase pricing](https://firebase.google.com/pricing) and [Cloud Run pricing](https://cloud.google.com/run/pricing) before deployment; this is not a promise of zero charges.

**This configuration is a demo scaffold, not a safe production deployment. Do not publicly deploy the backend as-is.** The container defaults to `mock` recognition and SQLite at `/tmp/anpr.db`, which is ephemeral on Cloud Run and is not a shared durable database. The prototype also has no sign-in, authorization, rate limiting, or access audit. Public use would expose plate/event endpoints. Before real online use, first add Firebase Authentication and server-side ID-token verification/authorization, move persistence to a durable shared database (for example Firestore or PostgreSQL, with a reviewed adapter and migrations), set data retention/access policies, and choose an evaluated recognition service. Cloud-captured frames leave the gate device for server-side inference when an operator captures, starts live scan, or uploads a photo; get the owner's privacy approval before enabling cloud frame processing.

To prepare a Firebase project after those gates are addressed:

1. Create/select the owner's Firebase project and choose a deployment region supported by Firebase Hosting rewrites. `firebase.json` currently uses `asia-south1`; change it together with the Cloud Run service's region if needed.
2. Install Firebase CLI and Google Cloud CLI, sign into the owner's accounts locally, and select the intended project. Do not share credentials in chat or commit local Firebase/Google credential files.
3. Build and deploy the container as `anpr-api`; configure its authentication, durable database, secrets, and resource limits **before** allowing public requests. The `Dockerfile` marks `/tmp` persistence as temporary/demo only.
4. Deploy Hosting with `firebase deploy --only hosting` only after the `/api/**` rewrite points to a correctly protected and durable backend. Test using a small non-sensitive test dataset, HTTPS webcam permission, and the mock recognizer first.

Free-tier capacity is for evaluation, not a guaranteed operating budget. Plate inference, frame bandwidth, durable database usage, authentication, backups, and traffic can incur charges or exceed quotas. Avoid continuous frame uploads; the UI sends a single frame only when the operator captures.

## Recognition backends

### Mock (default and offline)

```text
ANPR_RECOGNITION_BACKEND=mock
```

Returns a configurable deterministic value (`ANPR_MOCK_PLATE`, default `TN09AB1234`) and confidence (`ANPR_MOCK_CONFIDENCE`, default `0.95`). Never use mock output as a real gate record.

### FastALPR (local inference; not yet Indian-plate validated)

Install the optional ONNX CPU extra into the active virtual environment:

```bash
pip install 'fast-alpr[onnx]>=0.4.0'
```

Set `ANPR_RECOGNITION_BACKEND=fastalpr` in the process environment, then start the app. In PowerShell use `$env:ANPR_RECOGNITION_BACKEND='fastalpr'`; in macOS/Linux shells use `export ANPR_RECOGNITION_BACKEND=fastalpr`. The adapter initializes lazily; model files may download the first time. Default model names are `yolo-v9-t-384-license-plate-end2end` for detection and `cct-xs-v2-global-model` for OCR. These are global models, not Indian-registration-specific. No representative Indian-plate dataset was supplied, so no accuracy result is available. Do not rely on it for unattended access decisions until it has been evaluated under the actual camera, angle, lighting, plate styles, and operating conditions.

Check installation and startup status at `/api/health`. The adapter may report unavailable when optional dependencies, ONNX Runtime, model download, or runtime setup fail. Capture a test frame to verify actual behavior; a successful import is not an accuracy or hardware test.

### Roboflow hosted inference

Roboflow is **not implemented/enabled** in this prototype; selecting its placeholder backend will return a clear unsupported response. A future hosted adapter would send captured frames to Roboflow. It must only be implemented/enabled after the owner explicitly consents, with the key kept server-side in an environment variable—never in browser code, `.env.example`, Git, or chat. The project/model/version must be configured and its privacy/retention terms reviewed first.

## Camera and event configuration

The dashboard lets an operator add cameras and toggle enabled/disabled status. Each camera has an ID, display name, source text and explicit IN/OUT setting. `source` is presently descriptive metadata; physical webcam selection happens in the browser. Seed camera directions can be changed by editing the camera configuration in the dashboard only by adding a camera at present; updates to name/direction are available through the API:

```bash
curl -X PATCH http://127.0.0.1:8000/api/cameras/CAM-01 \
  -H 'Content-Type: application/json' -d '{"direction":"IN"}'
```

Do not change a camera's direction to represent plate movement; configure each physical gate camera according to its installation. Disabled configured cameras reject recognition and do not create entries.

### Environment options

| Variable | Default | Meaning |
|---|---|---|
| `ANPR_RECOGNITION_BACKEND` | `mock` | `mock` or `fastalpr` |
| `ANPR_DB_PATH` | `data/anpr.db` | Local SQLite file path |
| `ANPR_MIN_CONFIDENCE` | `0.5` | Below this OCR confidence, valid reads are `needs_review` |
| `ANPR_COOLDOWN_SEC` | `60` | Duplicate window per normalized plate + camera |
| `ANPR_TZ` | `Asia/Kolkata` | Display timezone; DB timestamps remain UTC |
| `ANPR_SAVE_IMAGES` | `false` | If true, keeps a JPEG only for logged frames |
| `ANPR_CAPTURES_DIR` | `data/captures` | Local image retention folder |
| `ANPR_FASTALPR_DETECTOR` | `yolo-v9-t-384-license-plate-end2end` | FastALPR detector model name |
| `ANPR_FASTALPR_OCR` | `cct-xs-v2-global-model` | FastALPR OCR model name |

## Privacy and security

- Default inference backend is local mock; FastALPR is local after dependencies/models are installed. The app makes no cloud inference requests in these modes.
- In local mode, still frames are sent from the browser only to the local backend when an operator captures, starts live scan, or uploads a photo. Images are not persisted by default. With `ANPR_SAVE_IMAGES=true`, logged frames are retained locally without automatic expiry—owners must provide a retention/deletion procedure and protect the computer/storage. In a cloud deployment, those frames instead leave the gate device and are processed by the selected cloud backend; get privacy approval before enabling that flow.
- SQLite database, image captures, and `.env` are excluded from Git. Do not commit personal data, plate images, credentials, API keys, or database files.
- This prototype does not implement authentication, encryption at rest, access auditing, automatic retention/deletion, or production deployment hardening. Use only on a trusted local machine/network. Do not bind it to a public interface.
- Third-party hosted inference (including Roboflow) is not implemented. A self-hosted Cloud Run backend would still receive capture frames over HTTPS. Any hosted frame processing requires owner consent and privacy review before activation.

## Tests and checks

From the repository root with the virtual environment active:

```bash
pytest -q
ruff check app tests
mypy app
python -m compileall -q app tests
node --check app/static/app.js
python -m pip wheel --no-deps . -w /tmp/anpr-wheel-check
```

Tests use fake recognition and generated synthetic JPEGs; they do not require a camera, real plate images, internet, or model downloads. They cover normalization, mocked recognition-to-event flow, invalid/empty rejection, direction from camera config, cooldown deduplication, review/correction, API health/search/CSV, and dashboard serving. Automated success does not establish detector accuracy or webcam compatibility.

## Troubleshooting

- **`python-multipart` missing:** activate the intended virtual environment and rerun `pip install -r requirements.txt`.
- **Port 8000 busy:** run `uvicorn app.main:app --host 127.0.0.1 --port 8001`, then open port 8001.
- **Camera permission/device error:** use localhost, allow permission in browser and OS privacy settings, reconnect webcam, and close competing camera apps.
- **FastALPR unavailable:** verify `ANPR_RECOGNITION_BACKEND=fastalpr`, install `fast-alpr[onnx]` in the same venv, inspect `/api/health` and the server terminal. First-time model downloads require internet.
- **Unexpected sample plate:** backend remains in mock mode; it intentionally returns a fixed demo plate and is not OCR.
- **Events not logged:** inspect the latest result; invalid reads are rejected, duplicates are suppressed, disabled cameras fail, and failed API/database operations are not reported as logged.

## Model/dependency licensing and evaluation

FastALPR's upstream repository and its `fast-plate-ocr` and `open-image-models` dependencies were inspected on 2026-11-15. Their source repositories declare MIT licenses, including the model repositories/weights examined for the default detector/OCR combination. The `fast-alpr[onnx]` extra supplies ONNX Runtime CPU support; the base package does not include ONNX Runtime. Requirements remain optional because ONNX/model dependencies are larger than the mock prototype. Before distributing a packaged product, re-check the precise model card/weight terms, transitive dependency licenses, and the exact versions downloaded; this note is not a legal opinion.

No representative, consented Indian vehicle plate test set was available in this work. Therefore there is no accuracy metric and no claim that the global models reliably read Indian registration formats. The next evaluation should use a small consented and securely handled set spanning state/series formats, vehicle types, distances, glare, night/low light, blur and camera angles. Keep images outside this repository; record ground truth, per-image exact match, detector misses, OCR errors, and confidence/calibration. Obtain appropriate authorization before collecting identifiable plates.

## API quick reference

- `GET /api/health`
- `GET/POST /api/cameras`, `PATCH /api/cameras/{camera_id}`
- `POST /api/recognize` multipart fields `camera_id` and `image`
- `GET /api/events` filters: `plate`, `camera_id`, `direction`, `status`, `from_iso`, `to_iso`, `limit`
- `GET /api/events/export.csv`
- `PATCH /api/events/{event_id}/correct` JSON `{"plate":"TN09AB1234"}`
- `GET /docs` interactive local API docs

## Windows packaging status

No Windows executable or installer has been assessed or built. First complete real local webcam testing and Indian-plate model evaluation on the owner's intended machine; only then assess packaging and the licenses/size/distribution terms of the exact models and runtime.
