"""User settings persisted to ``config.json`` (edited from the dashboard)."""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

from .paths import data_dir

log = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    "engine": {
        "det_conf": 0.40,
        "det_input_size": 416,
        "threads": 2,
        "detect_every": 1,
        "ocr_every": 1,
        "min_plate_width": 60,
        "lock_frames": 3,
        "vote_window": 7,
        "auto_conf": 0.85,
        "review_conf": 0.50,
        "cooldown_sec": 90,
        "max_fps": 10,
    },
    "storage": {
        "save_frames": "review",  # "none" | "review" | "all"
        "retention_days": 90,
    },
    "cloud": {
        "enabled": False,
        "supabase_url": "",
        "service_key": "",
        "bucket": "plate-crops",
        "sync_crops": True,
        "device_name": "Gate PC",
        "interval_sec": 20,
    },
    "app": {"port": 8000, "lan_access": False},
}

SECRET_KEYS = {("cloud", "service_key")}
_LIMITS = {
    ("engine", "det_conf"): (0.05, 0.95),
    ("engine", "det_input_size"): (256, 1280),
    ("engine", "threads"): (1, 8),
    ("engine", "detect_every"): (1, 10),
    ("engine", "ocr_every"): (1, 10),
    ("engine", "min_plate_width"): (20, 600),
    ("engine", "lock_frames"): (1, 10),
    ("engine", "vote_window"): (3, 30),
    ("engine", "auto_conf"): (0.3, 0.99),
    ("engine", "review_conf"): (0.1, 0.95),
    ("engine", "cooldown_sec"): (0, 3600),
    ("engine", "max_fps"): (1, 30),
    ("storage", "retention_days"): (1, 3650),
    ("cloud", "interval_sec"): (5, 3600),
    ("app", "port"): (1024, 65535),
}


class ConfigError(ValueError):
    pass


def _merge(base: dict, patch: dict, path: tuple = ()) -> dict:
    out = copy.deepcopy(base)
    for key, value in patch.items():
        if key not in base:
            raise ConfigError(f"unknown setting: {'.'.join(path + (key,))}")
        if isinstance(base[key], dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{key} must be an object")
            out[key] = _merge(base[key], value, path + (key,))
            continue
        want = type(base[key])
        if want is float and isinstance(value, int) and not isinstance(value, bool):
            value = float(value)
        if want is int and isinstance(value, float) and value.is_integer():
            value = int(value)
        if not isinstance(value, want) or (want is int and isinstance(value, bool)):
            raise ConfigError(f"{'.'.join(path + (key,))} must be {want.__name__}")
        lim = _LIMITS.get((path[-1] if path else "", key))
        if lim and not (lim[0] <= value <= lim[1]):
            raise ConfigError(f"{'.'.join(path + (key,))} must be between {lim[0]} and {lim[1]}")
        out[key] = value
    return out


class ConfigStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else data_dir() / "config.json"
        self._lock = threading.RLock()
        self._data = copy.deepcopy(DEFAULTS)
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._data = _merge(DEFAULTS, _strip_unknown(DEFAULTS, raw))
        except FileNotFoundError:
            pass
        except (ValueError, OSError) as exc:
            log.warning("config.json unreadable (%s); using defaults", exc)

    def get(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def section(self, name: str) -> dict:
        return self.get()[name]

    def update(self, patch: dict) -> dict:
        """Validate + merge + atomically persist. Raises ConfigError."""
        with self._lock:
            patch = {k: v for k, v in patch.items()}
            cloud = patch.get("cloud")
            if isinstance(cloud, dict) and cloud.get("service_key") in ("", None, "********"):
                cloud = {k: v for k, v in cloud.items() if k != "service_key"}
                patch["cloud"] = cloud
            cand = _merge(self._data, patch)
            if cand["engine"]["review_conf"] > cand["engine"]["auto_conf"]:
                raise ConfigError("review_conf must not exceed auto_conf")
            url = cand["cloud"]["supabase_url"].strip().rstrip("/")
            if url and not url.startswith("https://"):
                raise ConfigError("supabase_url must start with https://")
            cand["cloud"]["supabase_url"] = url
            tmp = self.path.with_suffix(".tmp")
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(cand, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            self._data = cand
            return copy.deepcopy(cand)

    def public(self) -> dict:
        """Settings safe to send to the browser (secrets masked)."""
        data = self.get()
        for sec, key in SECRET_KEYS:
            data[sec]["has_" + key] = bool(data[sec].get(key))
            data[sec][key] = "********" if data[sec].get(key) else ""
        return data


def _strip_unknown(defaults: dict, raw: Any) -> dict:
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for k, v in raw.items():
        if k in defaults:
            out[k] = _strip_unknown(defaults[k], v) if isinstance(defaults[k], dict) else v
    return out
