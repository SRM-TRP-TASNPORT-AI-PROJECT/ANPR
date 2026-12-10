"""SQLite storage: schema, migrations, cameras and events.

Events are stored in UTC (ISO-8601) and converted to the operator's
display timezone at the API boundary. Captured images are stored only
when ``ANPR_SAVE_IMAGES=true``; the DB keeps just the file path.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid as _uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 2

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
            current = row["version"] if row else 0
            if current < 2:
                self._migrate_v2()
            if current < SCHEMA_VERSION:
                self._conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (SCHEMA_VERSION, utcnow_iso()),
                )
            self._conn.commit()
            self._seed_cameras()

    def _migrate_v2(self) -> None:
        """v2: engine metadata, cloud-sync state, review workflow."""
        have = {r["name"] for r in self._conn.execute("PRAGMA table_info(events)")}
        adds = [
            ("uuid", "TEXT"), ("crop_path", "TEXT"), ("frame_path", "TEXT"), ("box", "TEXT"),
            ("frames_seen", "INTEGER DEFAULT 1"), ("sync_status", "TEXT DEFAULT 'pending'"),
            ("sync_attempts", "INTEGER DEFAULT 0"), ("sync_error", "TEXT"),
            ("reviewed_at", "TEXT"), ("rejected", "INTEGER DEFAULT 0"),
            ("exported_for_training", "INTEGER DEFAULT 0"),
        ]
        for name, decl in adds:
            if name not in have:
                self._conn.execute(f"ALTER TABLE events ADD COLUMN {name} {decl}")
        for r in self._conn.execute("SELECT id FROM events WHERE uuid IS NULL").fetchall():
            self._conn.execute("UPDATE events SET uuid = ? WHERE id = ?", (str(_uuid.uuid4()), r["id"]))
        self._conn.executescript(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_events_uuid ON events(uuid);"
            "CREATE INDEX IF NOT EXISTS idx_events_sync ON events(sync_status);"
            "CREATE INDEX IF NOT EXISTS idx_events_status ON events(status);"
        )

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

    _EVENT_COLS = (
        "plate", "plate_raw", "direction", "camera_id", "camera_name", "detected_at",
        "confidence", "detection_confidence", "status", "corrected", "image_path",
        "created_at", "uuid", "crop_path", "frame_path", "box", "frames_seen",
        "sync_status", "reviewed_at", "rejected",
    )

    def _insert_event_locked(self, event: dict) -> int:
        row = {
            "plate_raw": "", "camera_name": "", "confidence": 0, "status": "confirmed",
            "corrected": 0, "created_at": utcnow_iso(), "uuid": str(_uuid.uuid4()),
            "frames_seen": 1, "sync_status": "pending", "rejected": 0,
        }
        row.update({k: v for k, v in event.items() if k in self._EVENT_COLS and v is not None})
        row["corrected"] = int(bool(row["corrected"]))
        cols = list(row)
        cur = self._conn.execute(
            f"INSERT INTO events ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            [row[c] for c in cols],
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
                " corrected = 1, reviewed_at = ?, sync_status = 'pending', sync_attempts = 0"
                " WHERE id = ?",
                (plate, plate_raw, utcnow_iso(), event_id),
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
        offset: int = 0,
        include_rejected: bool = False,
    ) -> list[dict]:
        clauses, params = [], []
        if not include_rejected:
            clauses.append("COALESCE(rejected, 0) = 0")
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
                f"SELECT * FROM events{where} ORDER BY detected_at DESC, id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows]

    # -- review workflow (v2) -----------------------------------------
    def review_queue(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE status = 'needs_review' AND COALESCE(rejected,0) = 0"
                " ORDER BY detected_at DESC, id DESC LIMIT ?", (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def confirm_event(self, event_id: int) -> dict | None:
        """Operator agrees with the machine read."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE events SET status = 'confirmed', reviewed_at = ?, sync_status = 'pending',"
                " sync_attempts = 0 WHERE id = ? AND plate != ''",
                (utcnow_iso(), event_id),
            )
            self._conn.commit()
        return self.get_event(event_id) if cur.rowcount else None

    def reject_event(self, event_id: int) -> dict | None:
        """Not a plate / unreadable: hide from logs, keep for negative training samples."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE events SET rejected = 1, reviewed_at = ?, sync_status = 'skipped' WHERE id = ?",
                (utcnow_iso(), event_id),
            )
            self._conn.commit()
        return self.get_event(event_id) if cur.rowcount else None

    # -- cloud sync state (v2) ----------------------------------------
    def pending_sync(self, limit: int = 25, max_attempts: int = 8) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE sync_status IN ('pending','failed')"
                " AND COALESCE(sync_attempts,0) < ? AND plate != ''"
                " AND status = 'confirmed' ORDER BY id LIMIT ?", (max_attempts, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def sync_counts(self) -> dict:
        with self._lock:
            rows = self._conn.execute(
                "SELECT sync_status AS s, COUNT(*) AS n FROM events"
                " WHERE status = 'confirmed' AND plate != '' GROUP BY sync_status"
            ).fetchall()
        out = {"pending": 0, "synced": 0, "failed": 0}
        for r in rows:
            out[r["s"] or "pending"] = r["n"]
        return out

    def mark_synced(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._lock:
            self._conn.executemany(
                "UPDATE events SET sync_status = 'synced', sync_error = NULL WHERE id = ?",
                [(i,) for i in ids],
            )
            self._conn.commit()

    def mark_sync_failed(self, event_id: int, error: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE events SET sync_status = 'failed', sync_error = ?,"
                " sync_attempts = COALESCE(sync_attempts,0) + 1 WHERE id = ?",
                (error[:300], event_id),
            )
            self._conn.commit()

    def retry_failed_sync(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE events SET sync_status = 'pending', sync_attempts = 0 WHERE sync_status = 'failed'"
            )
            self._conn.commit()
            return cur.rowcount

    # -- analytics / training export / retention (v2) -----------------
    def events_since(self, since_iso: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, plate, direction, detected_at, status, corrected, confidence, rejected"
                " FROM events WHERE detected_at >= ? AND COALESCE(rejected,0) = 0",
                (since_iso,),
            ).fetchall()
        return [dict(r) for r in rows]

    def training_candidates(self, only_new: bool = False) -> list[dict]:
        """Human-verified reads (corrected or confirmed in review) plus rejected frames."""
        where = "(reviewed_at IS NOT NULL)"
        if only_new:
            where += " AND COALESCE(exported_for_training,0) = 0"
        with self._lock:
            rows = self._conn.execute(f"SELECT * FROM events WHERE {where} ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def mark_exported(self, ids: list[int]) -> None:
        with self._lock:
            self._conn.executemany(
                "UPDATE events SET exported_for_training = 1 WHERE id = ?", [(i,) for i in ids]
            )
            self._conn.commit()

    def purge_older_than(self, cutoff_iso: str, require_synced: bool = False) -> list[dict]:
        """Delete old events; returns removed rows so callers can delete media.

        With ``require_synced`` (cloud sync on) unsynced confirmed events are kept.
        """
        guard = " AND (sync_status IN ('synced','skipped','hold') OR status = 'needs_review')" if require_synced else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, crop_path, frame_path, image_path FROM events WHERE detected_at < ?" + guard,
                (cutoff_iso,),
            ).fetchall()
            ids = [r["id"] for r in rows]
            self._conn.executemany("DELETE FROM events WHERE id = ?", [(i,) for i in ids])
            self._conn.commit()
        return [dict(r) for r in rows]

    def delete_camera(self, camera_id: str) -> bool:
        with self._lock:
            used = self._conn.execute("SELECT 1 FROM events WHERE camera_id = ? LIMIT 1", (camera_id,)).fetchone()
            if used:
                cur = self._conn.execute("UPDATE cameras SET enabled = 0 WHERE id = ?", (camera_id,))
            else:
                cur = self._conn.execute("DELETE FROM cameras WHERE id = ?", (camera_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._conn.close()
