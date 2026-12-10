"""Offline-first cloud sync to Supabase (free tier) using only the standard library.

Events always land in SQLite first.  This worker pushes confirmed events (and
their plate crops) whenever the internet is available, with exponential
backoff.  Rows carry a stable ``uuid`` so retries can never create duplicates.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .. import __version__
from ..config_store import ConfigStore
from ..db import Database
from ..hub import Hub

log = logging.getLogger(__name__)
TIMEOUT = 15


class SyncError(Exception):
    def __init__(self, message: str, retryable: bool):
        super().__init__(message)
        self.retryable = retryable


class SupabaseClient:
    """Tiny PostgREST + Storage client."""

    def __init__(self, url: str, key: str, bucket: str):
        self.url, self.key, self.bucket = url.rstrip("/"), key, bucket

    def _request(self, method: str, path: str, body: bytes | None, headers: dict) -> bytes:
        hdr = {"apikey": self.key, "Authorization": f"Bearer {self.key}", **headers}
        req = urllib.request.Request(self.url + path, data=body, method=method, headers=hdr)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            retry = exc.code in (408, 425, 429) or exc.code >= 500
            if exc.code in (401, 403):
                detail = f"access denied ({exc.code}). Check the service key. {detail}"
            raise SyncError(f"HTTP {exc.code}: {detail}", retry) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SyncError(f"network: {getattr(exc, 'reason', exc)}", True) from exc

    def ping(self) -> None:
        self._request("GET", "/rest/v1/events?select=uuid&limit=1", None, {})

    def upsert_events(self, rows: list[dict]) -> None:
        self._request(
            "POST", "/rest/v1/events?on_conflict=uuid", json.dumps(rows).encode(),
            {"Content-Type": "application/json", "Prefer": "resolution=merge-duplicates,return=minimal"},
        )

    def upload_crop(self, name: str, data: bytes) -> None:
        self._request(
            "POST", f"/storage/v1/object/{self.bucket}/{name}", data,
            {"Content-Type": "image/jpeg", "x-upsert": "true"},
        )


class SyncWorker:
    def __init__(self, db: Database, store: ConfigStore, hub: Hub, client_factory=SupabaseClient):
        self.db, self.store, self.hub = db, store, hub
        self._factory = client_factory
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.state = "disabled"  # disabled | idle | syncing | offline | error
        self.last_ok: str | None = None
        self.last_error = ""
        self._backoff = 0.0
        self._last_contact = 0.0

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="cloud-sync", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def status(self) -> dict:
        cfg = self.store.section("cloud")
        return {
            "state": self.state, "enabled": cfg["enabled"],
            "configured": bool(cfg["supabase_url"] and cfg["service_key"]),
            "last_ok": self.last_ok, "last_error": self.last_error, **self.db.sync_counts(),
        }

    def _client(self) -> SupabaseClient | None:
        cfg = self.store.section("cloud")
        if not (cfg["enabled"] and cfg["supabase_url"] and cfg["service_key"]):
            return None
        return self._factory(cfg["supabase_url"], cfg["service_key"], cfg["bucket"])

    def test_connection(self, url: str | None = None, key: str | None = None) -> tuple[bool, str]:
        cfg = self.store.section("cloud")
        client = self._factory(url or cfg["supabase_url"], key or cfg["service_key"], cfg["bucket"])
        try:
            client.ping()
            return True, "Connected. The events table is reachable."
        except SyncError as exc:
            return False, str(exc)

    def sync_once(self) -> int:
        """Push one batch. Returns rows synced. Raises SyncError on retryable failures."""
        client = self._client()
        if client is None:
            return 0
        cfg = self.store.section("cloud")
        batch = self.db.pending_sync(25)
        if not batch:
            return 0
        rows, ok_ids = [], []
        for ev in batch:
            crop_name = None
            path = ev.get("crop_path")
            if cfg["sync_crops"] and path and Path(path).is_file():
                crop_name = f"{ev['uuid']}.jpg"
                try:
                    client.upload_crop(crop_name, Path(path).read_bytes())
                except SyncError as exc:
                    if exc.retryable:
                        raise
                    self.db.mark_sync_failed(ev["id"], str(exc))
                    continue
            rows.append({
                "uuid": ev["uuid"], "plate": ev["plate"], "plate_raw": ev["plate_raw"],
                "direction": ev["direction"], "camera_id": ev["camera_id"],
                "camera_name": ev["camera_name"], "detected_at": ev["detected_at"],
                "confidence": ev["confidence"], "status": ev["status"],
                "corrected": bool(ev["corrected"]), "crop_name": crop_name,
                "device": cfg["device_name"], "app_version": __version__,
            })
            ok_ids.append(ev["id"])
        if rows:
            try:
                client.upsert_events(rows)
            except SyncError as exc:
                if exc.retryable:
                    raise
                for i in ok_ids:
                    self.db.mark_sync_failed(i, str(exc))
                return 0
            self.db.mark_synced(ok_ids)
        return len(ok_ids)

    # -- thread -------------------------------------------------------
    def _set(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.hub.publish({"type": "sync", "sync": self.status()})

    def _run(self) -> None:
        while not self._stop.is_set():
            cfg = self.store.section("cloud")
            interval = cfg["interval_sec"]
            try:
                if self._client() is None:
                    self._set("disabled")
                else:
                    self._set("syncing")
                    total = 0
                    while True:
                        n = self.sync_once()
                        total += n
                        if n == 0 or self._stop.is_set():
                            break
                    if total == 0 and time.time() - self._last_contact > 86400:
                        self._client().ping()  # keeps a free-tier project from pausing
                    if total or time.time() - self._last_contact > 86400:
                        self._last_contact = time.time()
                    self.last_ok = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    self.last_error, self._backoff = "", 0.0
                    self._set("idle")
                    self.hub.publish({"type": "sync", "sync": self.status()})
            except SyncError as exc:
                self.last_error = str(exc)
                self._backoff = min(max(self._backoff * 2, 10.0), 300.0)
                self._set("offline" if str(exc).startswith("network") else "error")
                log.warning("sync failed: %s (retry in %.0fs)", exc, self._backoff)
            except Exception:  # noqa: BLE001
                log.exception("sync crashed")
                self._backoff = 60.0
                self._set("error")
            self._wake.wait(max(interval, self._backoff))
            self._wake.clear()
