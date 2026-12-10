"""Threaded video source with automatic reconnect.

Sources: webcam index ("0"), RTSP/HTTP URL (phone IP-camera apps), or a video
file (test mode).  The reader always keeps only the *latest* frame so a slow
laptop never builds a backlog of stale frames.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time

import cv2
import numpy as np

# TCP is far more reliable than UDP over Wi-Fi for RTSP.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")

log = logging.getLogger(__name__)


def parse_source(source: str) -> int | str:
    src = (source or "").strip()
    return int(src) if src.isdigit() else src


def describe_source(source: str) -> str:
    src = parse_source(source)
    if isinstance(src, int):
        return f"Webcam {src}"
    if src.lower().startswith(("rtsp://", "http://", "https://")):
        return "Network camera"
    return "Video file"


class CaptureWorker:
    """Reads frames on a background thread. States: connecting, live, offline, ended."""

    def __init__(self, source: str, loop_file: bool = True):
        self.source = (source or "").strip()
        self.loop_file = loop_file
        self.state = "connecting"
        self.error = ""
        self._frame: np.ndarray | None = None
        self._frame_id = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"capture-{source[:20]}", daemon=True)

    def start(self) -> "CaptureWorker":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3)

    def latest(self, after_id: int = -1) -> tuple[int, np.ndarray | None]:
        with self._lock:
            if self._frame is None or self._frame_id == after_id:
                return self._frame_id, None
            return self._frame_id, self._frame

    # -- internals ----------------------------------------------------
    def _open(self) -> cv2.VideoCapture:
        src = parse_source(self.source)
        if isinstance(src, int) and sys.platform.startswith("win"):
            cap = cv2.VideoCapture(src, cv2.CAP_DSHOW)  # faster/safer than MSMF for webcams
        else:
            cap = cv2.VideoCapture(src)
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:  # noqa: BLE001
            pass
        return cap

    def _run(self) -> None:
        backoff = 1.0
        is_file = not (isinstance(parse_source(self.source), int)
                       or self.source.lower().startswith(("rtsp://", "http://", "https://")))
        while not self._stop.is_set():
            if not self.source or self.source == "default":
                self.state, self.error = "offline", "No camera source set"
                self._stop.wait(1.0)
                continue
            cap = None
            try:
                cap = self._open()
                if not cap.isOpened():
                    raise RuntimeError("could not open source")
                fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
                delay = (1.0 / fps) if is_file and 1 <= fps <= 120 else 0.0
                self.state, self.error, backoff = "live", "", 1.0
                misses = 0
                next_t = time.monotonic()
                while not self._stop.is_set():
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        if is_file:
                            if self.loop_file:
                                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                                continue
                            self.state = "ended"
                            return
                        misses += 1
                        if misses > 25:
                            raise RuntimeError("stream stopped delivering frames")
                        time.sleep(0.04)
                        continue
                    misses = 0
                    with self._lock:
                        self._frame, self._frame_id = frame, self._frame_id + 1
                    if delay:
                        next_t += delay
                        time.sleep(max(0.0, next_t - time.monotonic()))
            except Exception as exc:  # noqa: BLE001 - camera problems must never crash the app
                self.state, self.error = "offline", f"{exc}"
                log.warning("camera %s offline: %s (retry in %.0fs)", describe_source(self.source), exc, backoff)
            finally:
                if cap is not None:
                    cap.release()
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 15.0)
