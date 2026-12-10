"""Shape DB rows for the browser (local time, media URLs, no filesystem paths)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

_HIDDEN = {"image_path", "crop_path", "frame_path", "sync_error"}


def local_time(iso_utc: str, tz_name: str, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
        return dt.astimezone(ZoneInfo(tz_name)).strftime(fmt)
    except Exception:  # noqa: BLE001 - fall back to the stored UTC text
        return iso_utc


def present_event(event: dict, tz_name: str) -> dict:
    out = {k: v for k, v in event.items() if k not in _HIDDEN}
    out["detected_local"] = local_time(event["detected_at"], tz_name)
    out["time_short"] = local_time(event["detected_at"], tz_name, "%H:%M:%S")
    out["date_short"] = local_time(event["detected_at"], tz_name, "%d %b")
    out["crop_url"] = f"/api/media/crop/{event['id']}" if event.get("crop_path") else None
    out["frame_url"] = f"/api/media/frame/{event['id']}" if event.get("frame_path") else None
    out["corrected"] = bool(event.get("corrected"))
    return out
