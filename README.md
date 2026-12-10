# SRM TRP ANPR — Indian number-plate recognition for the college gate

A standalone Windows app. A phone (or any IP/USB camera) watches the gate, the app reads Indian number plates on an ordinary laptop (CPU only, 4 GB RAM is enough), logs IN/OUT vehicles locally in SQLite, and optionally copies the log to a free Supabase project that staff can view on a website.

| | |
|---|---|
| Detection | YOLO exported to **ONNX**, CPU-only (no PyTorch in the app) |
| Reading | PP-OCR through **RapidOCR** (ONNX) + Indian plate grammar (state codes, BH series, O/0 I/1 repair) |
| Accuracy guard | Multi-frame **number lock**, confidence routing (auto / needs review / dropped), duplicate cooldown |
| Storage | Local SQLite (works offline) → optional free **Supabase** sync with retry |
| UI | Local dashboard: Live, Log, Review (keyboard-first), Insights, Settings. Remote read-only web dashboard in `web/` |
| Improvement loop | Review → export dataset → Colab retrain → install `.onnx` in Settings |

> **Honest status.** Synthetic tests and the automated suite pass, and the packaged build starts and self-checks. **Real-world accuracy at your gate has not been measured**: do that with `tools/benchmark.py` on your own footage before relying on it for access decisions. Treat reads as logs, not proof.

## Install (users)

Download `Setup_ANPR.exe` from the latest GitHub Actions run or release, run it (no admin needed), open **SRM TRP ANPR** from the Start menu. The dashboard's Live page walks you through: detector model → phone camera address → (optional) cloud.

Phone camera: install an IP camera app such as *IP Webcam*, tap *Start server*, and type the address it shows (for example `192.168.1.25:8080`) on the Live page. The PC and phone must be on the same Wi-Fi.

## Run from source (developers)

```bash
python -m venv .venv && . .venv/Scripts/activate      # Python 3.10 or 3.11
pip install -r requirements.txt
python tools/fetch_bootstrap_model.py                  # downloads a starter plate detector
python run_app.py                                      # opens the dashboard, tray icon on Windows
python -m pytest tests -q
```

Benchmark on your own footage: `python tools/benchmark.py --video gate.mp4 --labels labels.csv` (see `docs_phase2.md`).

## Build the Windows installer

The `Build Windows installer` GitHub Actions workflow does everything on a Windows runner: tests, bootstrap model, PyInstaller (`packaging/anpr.spec`), a smoke test of the built exe, and Inno Setup (`packaging/installer.iss`) → artifact `Setup_ANPR`. Push a `v*` tag to attach it to a release. Locally on Windows: `pip install -r requirements-build.txt`, `python packaging/make_icon.py`, `pyinstaller packaging/anpr.spec`, then `iscc packaging\installer.iss`.

## Guides

- `docs/SUPABASE_SETUP.md` — free cloud database, logins, keys
- `docs/WEB_DEPLOY.md` — publish `web/` on Cloudflare Pages / Vercel / Netlify
- `docs/MODEL_IMPROVEMENT.md` and `notebooks/retrain_colab.ipynb` — retrain
- `docs_phase2.md` — engine internals and benchmarking

## Security

The local API only answers on `127.0.0.1` and rejects cross-site writes. It has no login: do not expose it to the network. The Supabase **service key** stays on the gate PC; the website only holds the public anon key and requires a signed-in user (row-level security, read-only). Turn off public sign-ups in Supabase.

## Licence and third parties

AGPL-3.0 (see `LICENSE-AGPL-3.0.txt`). If you distribute the installer or let others use a modified version over a network, you must offer them the corresponding source: link this repository from where you share it. Third-party notices are in the app at `/licenses`. The bootstrap detector comes from `open-image-models` (MIT code); review its training-data terms and prefer your own trained model for production. Use footage and plate images only where you are authorised, and follow your institution's privacy rules: plates are personal data.
