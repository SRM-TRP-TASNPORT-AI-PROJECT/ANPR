"""SQLite storage: schema, migrations, cameras and events.

Events are stored in UTC (ISO-8601) and converted to the operator's
display timezone at the API boundary. Captured images are stored only
when ``ANPR_SAVE_IMAGES=true``; the DB keeps just the file path.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cameras (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('IN', 'OUT')),
    source TEXT NOT NULL DEFAULT 'default',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plate TEXT NOT NULL,
    plate_raw TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL CHECK (direction IN ('IN', 'OUT')),
    camera_id TEXT NOT NULL REFERENCES cameras(id),
    camera_name TEXT NOT NULL DEFAULT '',
    detected_at TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0,
    detection_confidence REAL,
    status TEXT NOT NULL DEFAULT 'confirmed'
        CHECK (status IN ('confirmed', 'needs_review')),
    corrected INTEGER NOT NULL DEFAULT 0,
    image_path TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_plate ON events(plate);
CREATE INDEX IF NOT EXISTS idx_events_detected_at ON events(detected_at);
CREATE INDEX IF NOT EXISTS idx_events_camera ON events(camera_id);
CREATE INDEX IF NOT EXISTS idx_events_direction ON events(direction);
"""

_SEED_CAMERAS = [
    ("CAM-01", "Gate Entry", "IN", "default", 1),
    ("CAM-02", "Gate Exit", "OUT", "default", 1),
]


def utcnow_iso() -> str:
    """Current UTC time as an ISO-8601 string (``...Z``)."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Database:
    """Thread-safe SQLite wrapper (one connection, serialised writes)."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    # -- migrations -----------------------------------------------------
    def _migrate(self) -> None:
        with self._lock:
            self._conn.executescript(_SCHEMA)
            row = self._conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (SCHEMA_VERSION, utcnow_iso()),
                )
            self._conn.commit()
            self._seed_cameras()

    def _seed_cameras(self) -> None:
        now = utcnow_iso()
        for cam_id, name, direction, source, enabled in _SEED_CAMERAS:
            self._conn.execute(
                "INSERT OR IGNORE INTO cameras"
                " (id, name, direction, source, enabled, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cam_id, name, direction, source, enabled, now, now),
            )
        self._conn.commit()

    # -- cameras --------------------------------------------------------
    def list_cameras(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM cameras ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_camera(self, camera_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM cameras WHERE id = ?", (camera_id,)
            ).fetchone()
        return dict(row) if row else None

    def create_camera(
        self, camera_id: str, name: str, direction: str, source: str, enabled: bool
    ) -> dict:
        now = utcnow_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO cameras"
                " (id, name, direction, source, enabled, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (camera_id, name, direction, source, int(enabled), now, now),
            )
            self._conn.commit()
        return self.get_camera(camera_id)  # type: ignore[return-value]

    def update_camera(self, camera_id: str, **fields) -> dict | None:
        allowed = {"name", "direction", "source", "enabled"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if "enabled" in updates:
            updates["enabled"] = int(bool(updates["enabled"]))
        if not updates:
            return self.get_camera(camera_id)
        updates["updated_at"] = utcnow_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE cameras SET {set_clause} WHERE id = ?",
                (*updates.values(), camera_id),
            )
            self._conn.commit()
        if cur.rowcount == 0:
            return None
        return self.get_camera(camera_id)

    # -- events ---------------------------------------------------------
    def create_event(self, event: dict) -> int:
        with self._lock:
            return self._insert_event_locked(event)

    def create_event_if_not_duplicate(
        self, event: dict, since_iso: str
    ) -> tuple[int | None, dict | None]:
        """Atomically suppress plate+camera duplicates within the cooldown.

        Returns ``(new_event_id, None)`` on insert or ``(None, existing)``
        when an event already exists in the window.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE plate = ? AND camera_id = ?"
                " AND detected_at >= ? ORDER BY detected_at DESC LIMIT 1",
                (event["plate"], event["camera_id"], since_iso),
            ).fetchone()
            if row:
                return None, dict(row)
            return self._insert_event_locked(event), None

    def _insert_event_locked(self, event: dict) -> int:
        cols = (
            "plate, plate_raw, direction, camera_id, camera_name, detected_at,"
            " confidence, detection_confidence, status, corrected, image_path,"
            " created_at"
        )
        cur = self._conn.execute(
            f"INSERT INTO events ({cols}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                event["plate"], event.get("plate_raw", ""), event["direction"],
                event["camera_id"], event.get("camera_name", ""),
                event["detected_at"], event.get("confidence", 0),
                event.get("detection_confidence"), event.get("status", "confirmed"),
                int(event.get("corrected", False)), event.get("image_path"),
                event.get("created_at", utcnow_iso()),
            ),
        )
        self._conn.commit()
        if cur.lastrowid is None:  # SQLite INSERT should always provide one.
            raise RuntimeError("SQLite insert did not return an event id")
        return int(cur.lastrowid)

    def get_event(self, event_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE id = ?", (event_id,)
            ).fetchone()
        return dict(row) if row else None

    def update_event_plate(self, event_id: int, plate: str, plate_raw: str) -> dict | None:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE events SET plate = ?, plate_raw = ?, status = 'confirmed',"
                " corrected = 1 WHERE id = ?",
                (plate, plate_raw, event_id),
            )
            self._conn.commit()
        if cur.rowcount == 0:
            return None
        return self.get_event(event_id)

    def find_recent_duplicate(
        self, plate: str, camera_id: str, since_iso: str
    ) -> dict | None:
        """Most recent event for this plate+camera at/after ``since_iso``."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE plate = ? AND camera_id = ?"
                " AND detected_at >= ? ORDER BY detected_at DESC LIMIT 1",
                (plate, camera_id, since_iso),
            ).fetchone()
        return dict(row) if row else None

    def list_events(
        self,
        plate: str | None = None,
        camera_id: str | None = None,
        direction: str | None = None,
        status: str | None = None,
        from_iso: str | None = None,
        to_iso: str | None = None,
        limit: int = 200,
    ) -> list[dict]:
        clauses, params = [], []
        if plate:
            clauses.append("plate LIKE ?")
            params.append(f"%{plate.upper()}%")
        if camera_id:
            clauses.append("camera_id = ?")
            params.append(camera_id)
        if direction:
            clauses.append("direction = ?")
            params.append(direction)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if from_iso:
            clauses.append("detected_at >= ?")
            params.append(from_iso)
        if to_iso:
            clauses.append("detected_at <= ?")
            params.append(to_iso)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM events{where} ORDER BY detected_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
