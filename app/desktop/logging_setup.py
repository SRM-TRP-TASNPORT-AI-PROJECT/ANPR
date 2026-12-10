"""Rotating file log (``app.log``) so field problems are easy to diagnose."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ..paths import data_dir


def log_dir() -> Path:
    d = data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def setup_logging(level: int = logging.INFO) -> Path:
    path = log_dir() / "app.log"
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        if getattr(h, "_anpr", False):
            root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    fh = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    fh._anpr = True  # type: ignore[attr-defined]
    root.addHandler(fh)
    if sys.stderr is not None:  # windowed exe has no console
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        sh._anpr = True  # type: ignore[attr-defined]
        root.addHandler(sh)
    return path


def tail(lines: int = 200) -> str:
    path = log_dir() / "app.log"
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 200_000))
            data = fh.read().decode("utf-8", "replace").splitlines()
        return "\n".join(data[-lines:])
    except OSError:
        return ""
