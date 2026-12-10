# PyInstaller spec: onedir build -> dist/SRM-ANPR/SRM-ANPR.exe
# Build from the repo root:  pyinstaller packaging/anpr.spec --noconfirm
import os
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

datas = [
    (os.path.join(ROOT, "app", "static"), os.path.join("app", "static")),
    (os.path.join(ROOT, "LICENSE-AGPL-3.0.txt"), "."),
]
model = os.path.join(ROOT, "models", "plate_detector.onnx")
if os.path.isfile(model):
    datas.append((model, "models"))                      # bundled bootstrap detector
datas += collect_data_files("rapidocr_onnxruntime")        # PP-OCR .onnx models + config.yaml
datas += collect_data_files("tzdata")                      # Asia/Kolkata on Windows
binaries = collect_dynamic_libs("onnxruntime")
hidden = (
    collect_submodules("uvicorn")
    + collect_submodules("websockets")
    + ["pystray._win32", "PIL._tkinter_finder", "multipart", "email.mime.multipart"]
)
excludes = ["torch", "torchvision", "ultralytics", "easyocr", "tensorflow", "matplotlib", "scipy", "pandas",
            "tkinter", "IPython", "notebook", "pytest", "mypy", "ruff"]

a = Analysis(
    [os.path.join(ROOT, "run_app.py")],
    pathex=[ROOT], binaries=binaries, datas=datas, hiddenimports=hidden,
    excludes=excludes, noarchive=False,
)
pyz = PYZ(a.pure)
icon = os.path.join(SPECPATH, "anpr.ico")
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="SRM-ANPR",
    console=False,                       # windowed: no black console box
    icon=icon if os.path.isfile(icon) else None,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="SRM-ANPR")
