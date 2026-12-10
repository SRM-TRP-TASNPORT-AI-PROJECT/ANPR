"""Desktop entry point: local server + system-tray icon + app window.

Frozen by PyInstaller into ``SRM-ANPR.exe``. Also runs from source:
    python run_app.py [--minimized] [--no-tray] [--no-window] [--port 8000] [--smoke-test]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

log = logging.getLogger("anpr.launcher")
HOST = "127.0.0.1"


def _silence_std_streams() -> None:
    """A windowed exe has no console: sys.stdout/stderr are None and break logging/uvicorn."""
    devnull = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - lives for the whole process
    if sys.stdout is None:
        sys.stdout = devnull
    if sys.stderr is None:
        sys.stderr = devnull


def _health(port: int, timeout: float = 1.5) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/health", timeout=timeout) as r:  # noqa: S310 - fixed localhost URL
            data = json.loads(r.read().decode("utf-8"))
            return data if isinstance(data, dict) and "database" in data else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _edge_path() -> str | None:
    found = shutil.which("msedge")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.is_file():
                return str(p)
    return None


def open_window(url: str) -> None:
    """Open the dashboard as a chrome-less app window (Edge ships with Windows 10/11)."""
    edge = _edge_path() if sys.platform.startswith("win") else None
    if edge:
        profile = Path(os.environ.get("APPDATA", str(Path.home()))) / "SRM-ANPR" / "edge-profile"
        try:
            subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run"],  # noqa: S603
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return
        except OSError:
            log.warning("Could not start Edge app window; using default browser", exc_info=True)
    webbrowser.open(url)


class ServerThread:
    def __init__(self, port: int):
        import uvicorn

        from .. import main as app_main

        self.app_main = app_main
        cfg = uvicorn.Config(app_main.app, host=HOST, port=port, log_config=None, access_log=False, lifespan="on")
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, name="uvicorn", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def wait_ready(self, port: int, timeout: float = 40.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if _health(port):
                return True
            if not self.thread.is_alive():
                return False
            time.sleep(0.25)
        return False

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=15)


def smoke_test(port: int) -> int:
    """Headless self-check used by CI against the frozen exe: server + model + one dummy inference."""
    import numpy as np

    srv = ServerThread(port)
    srv.start()
    if not srv.wait_ready(port):
        print("SMOKE FAIL: server did not become healthy")
        return 2
    health = _health(port) or {}
    print("health:", json.dumps({k: health.get(k) for k in ("status", "version", "database")}))
    try:
        from ..engine.factory import ModelMissingError, get_detector, get_ocr

        from ..runtime import engine_config

        cfg = engine_config(srv.app_main.config_store)
        try:
            det = get_detector(cfg)
            det.detect(np.zeros((480, 640, 3), np.uint8))
            print("detector: ok")
        except ModelMissingError:
            print("detector: no bundled model (ok for a model-less build)")
        get_ocr(cfg)
        print("ocr: ok")
        import cv2

        for route in ("/", "/app.js", "/app.css"):
            with urllib.request.urlopen(f"http://{HOST}:{port}{route}", timeout=5) as r:  # noqa: S310
                assert r.status == 200, route
        assert cv2.__version__
    except Exception as exc:  # noqa: BLE001 - report everything to CI
        print("SMOKE FAIL:", repr(exc))
        srv.stop()
        return 3
    srv.stop()
    print("SMOKE OK")
    return 0


def _icon_image():
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 14, 62, 50), radius=7, fill=(247, 247, 242, 255), outline=(18, 22, 26, 255), width=3)
    d.rounded_rectangle((4, 16, 17, 48), radius=4, fill=(27, 77, 161, 255))
    for x in (24, 34, 44):
        d.rectangle((x, 26, x + 6, 38), fill=(18, 22, 26, 255))
    return img


def run_tray(url: str, srv: ServerThread, port: int) -> None:
    import pystray

    from . import autostart
    from .logging_setup import log_dir
    from ..paths import data_dir

    rt = srv.app_main.runtime

    def paused() -> bool:
        return rt.state == "paused"

    def toggle(icon, item):  # noqa: ARG001
        (rt.resume if paused() else rt.pause)()

    def open_folder(path: Path):
        def _do(icon, item):  # noqa: ARG001
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
        return _do

    def toggle_autostart(icon, item):  # noqa: ARG001
        try:
            autostart.set_enabled(not autostart.is_enabled())
        except OSError:
            log.warning("autostart toggle failed", exc_info=True)

    def quit_(icon, item):  # noqa: ARG001
        icon.visible = False
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Open dashboard", lambda i, it: open_window(url), default=True),
        pystray.MenuItem(lambda item: "Resume detection" if paused() else "Pause detection", toggle),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Open data folder", open_folder(data_dir())),
        pystray.MenuItem("Open log folder", open_folder(log_dir())),
        pystray.MenuItem("Start with Windows", toggle_autostart, checked=lambda item: autostart.is_enabled(), visible=autostart.supported()),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit SRM ANPR", quit_),
    )
    icon = pystray.Icon("SRM-ANPR", _icon_image(), "SRM TRP ANPR", menu)
    icon.run()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="SRM-ANPR")
    ap.add_argument("--port", type=int, default=int(os.environ.get("ANPR_PORT", "8000")))
    ap.add_argument("--minimized", action="store_true", help="start in the tray without opening a window")
    ap.add_argument("--no-tray", action="store_true")
    ap.add_argument("--no-window", action="store_true")
    ap.add_argument("--smoke-test", action="store_true", help="start, self-check and exit (CI)")
    args = ap.parse_args(argv)

    _silence_std_streams()
    from .logging_setup import setup_logging

    logpath = setup_logging()
    url = f"http://{HOST}:{args.port}/"
    log.info("SRM ANPR starting; log=%s", logpath)

    if args.smoke_test:
        return smoke_test(args.port)

    if _health(args.port):  # already running: just show the window
        log.info("Already running on port %s; opening window", args.port)
        if not args.minimized and not args.no_window:
            open_window(url)
        return 0

    srv = ServerThread(args.port)
    srv.start()
    if not srv.wait_ready(args.port):
        log.error("Server failed to start (is port %s used by another program?)", args.port)
        if sys.platform.startswith("win"):
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, f"SRM ANPR could not start. Port {args.port} may be in use.\nSee the log in %APPDATA%\\SRM-ANPR\\logs.", "SRM ANPR", 0x10)  # type: ignore[attr-defined]
        return 1
    if not (args.minimized or args.no_window):
        open_window(url)

    try:
        if args.no_tray:
            while srv.thread.is_alive():
                time.sleep(0.5)
        else:
            try:
                run_tray(url, srv, args.port)
            except Exception:  # noqa: BLE001 - tray is optional (headless / missing pystray)
                log.warning("Tray unavailable; running without it", exc_info=True)
                while srv.thread.is_alive():
                    time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        log.info("Shutting down")
        srv.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
