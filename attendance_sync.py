"""Durable offline queue and background sync for native attendance events."""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from config.settings import DATA_DIR


SYNC_DB_PATH = DATA_DIR / "attendance_sync_queue.sqlite3"
RETRYABLE_STATUSES = {408, 425, 429, 500, 502, 503, 504}


def utc_now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def is_transient_failure(result: dict[str, Any]) -> bool:
    status_code = result.get("status_code")
    if status_code is None:
        return True
    try:
        status = int(status_code)
    except (TypeError, ValueError):
        return False
    return status in RETRYABLE_STATUSES or status >= 500


@dataclass(frozen=True)
class AttendanceSyncEvent:
    id: int
    event_id: str
    event_type: str
    user_id: int
    user_name: str
    occurred_at: str
    image_jpeg: bytes | None
    status: str
    retry_count: int
    last_error: str | None
    last_attempt_at: str | None
    synced_at: str | None
    created_at: str


class AttendanceSyncQueue:
    """Small SQLite outbox for check-in/check-out events awaiting web sync."""

    def __init__(
        self,
        db_path: str | Path = SYNC_DB_PATH,
        now_fn: Callable[[], str] = utc_now_iso,
    ):
        self.db_path = Path(db_path)
        self.now_fn = now_fn
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    @contextmanager
    def _session(self):
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS attendance_sync_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    image_jpeg BLOB,
                    status TEXT NOT NULL DEFAULT 'pending',
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    last_attempt_at TEXT,
                    synced_at TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_attendance_sync_status_id
                ON attendance_sync_events(status, id)
                """
            )
            conn.commit()

    def enqueue(
        self,
        *,
        event_type: str,
        user_id: int,
        user_name: str,
        image_jpeg: bytes | None,
        occurred_at: str | None = None,
        event_id: str | None = None,
    ) -> AttendanceSyncEvent:
        if event_type not in {"check_in", "check_out"}:
            raise ValueError(f"Unsupported attendance event type: {event_type}")

        with self._lock, self._session() as conn:
            existing = conn.execute(
                """
                SELECT * FROM attendance_sync_events
                WHERE user_id = ?
                  AND event_type = ?
                  AND status IN ('pending', 'failed')
                ORDER BY id DESC
                LIMIT 1
                """,
                (int(user_id), event_type),
            ).fetchone()
            if existing is not None:
                return self._row_to_event(existing)

            now = self.now_fn()
            local_event_id = event_id or str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO attendance_sync_events (
                    event_id, event_type, user_id, user_name, occurred_at,
                    image_jpeg, status, retry_count, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?)
                """,
                (
                    local_event_id,
                    event_type,
                    int(user_id),
                    str(user_name or ""),
                    occurred_at or now,
                    image_jpeg,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM attendance_sync_events WHERE event_id = ?",
                (local_event_id,),
            ).fetchone()
            return self._row_to_event(row)

    def record_synced(
        self,
        *,
        event_type: str,
        user_id: int,
        user_name: str,
        image_jpeg: bytes | None = None,
        occurred_at: str | None = None,
        event_id: str | None = None,
    ) -> AttendanceSyncEvent:
        if event_type not in {"check_in", "check_out"}:
            raise ValueError(f"Unsupported attendance event type: {event_type}")

        now = self.now_fn()
        local_event_id = event_id or str(uuid.uuid4())
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO attendance_sync_events (
                    event_id, event_type, user_id, user_name, occurred_at,
                    image_jpeg, status, retry_count, last_attempt_at, synced_at, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'synced', 0, ?, ?, ?)
                """,
                (
                    local_event_id,
                    event_type,
                    int(user_id),
                    str(user_name or ""),
                    occurred_at or now,
                    image_jpeg,
                    now,
                    now,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM attendance_sync_events WHERE event_id = ?",
                (local_event_id,),
            ).fetchone()
            return self._row_to_event(row)

    def list_retryable(self, *, limit: int = 25, max_retries: int = 100) -> list[AttendanceSyncEvent]:
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM attendance_sync_events
                WHERE status IN ('pending', 'failed')
                  AND retry_count < ?
                ORDER BY occurred_at ASC, id ASC
                LIMIT ?
                """,
                (int(max_retries), int(limit)),
            ).fetchall()
            return [self._row_to_event(row) for row in rows]

    def has_open_session(self, user_id: int) -> bool:
        with self._lock, self._session() as conn:
            row = conn.execute(
                """
                SELECT event_type FROM attendance_sync_events
                WHERE user_id = ?
                  AND status IN ('pending', 'failed', 'synced')
                ORDER BY occurred_at DESC, id DESC
                LIMIT 1
                """,
                (int(user_id),),
            ).fetchone()
        return bool(row and row["event_type"] == "check_in")

    def mark_synced(self, event_id: str) -> None:
        now = self.now_fn()
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE attendance_sync_events
                SET status = 'synced',
                    synced_at = ?,
                    last_attempt_at = ?,
                    last_error = NULL
                WHERE event_id = ?
                """,
                (now, now, event_id),
            )
            conn.commit()

    def mark_failed(self, event_id: str, error: str) -> None:
        now = self.now_fn()
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE attendance_sync_events
                SET status = 'failed',
                    retry_count = retry_count + 1,
                    last_attempt_at = ?,
                    last_error = ?
                WHERE event_id = ?
                """,
                (now, str(error)[:1000], event_id),
            )
            conn.commit()

    def mark_permanent_failed(self, event_id: str, error: str) -> None:
        now = self.now_fn()
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE attendance_sync_events
                SET status = 'permanent_failed',
                    retry_count = retry_count + 1,
                    last_attempt_at = ?,
                    last_error = ?
                WHERE event_id = ?
                """,
                (now, str(error)[:1000], event_id),
            )
            conn.commit()

    def get_event(self, event_id: str) -> AttendanceSyncEvent | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT * FROM attendance_sync_events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            return self._row_to_event(row) if row else None

    def counts(self) -> dict[str, int]:
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT status, COUNT(*) AS count
                FROM attendance_sync_events
                GROUP BY status
                """
            ).fetchall()
        out = {"pending": 0, "failed": 0, "synced": 0, "permanent_failed": 0}
        for row in rows:
            out[str(row["status"])] = int(row["count"])
        out["waiting"] = out["pending"] + out["failed"]
        return out

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> AttendanceSyncEvent:
        return AttendanceSyncEvent(
            id=int(row["id"]),
            event_id=str(row["event_id"]),
            event_type=str(row["event_type"]),
            user_id=int(row["user_id"]),
            user_name=str(row["user_name"]),
            occurred_at=str(row["occurred_at"]),
            image_jpeg=row["image_jpeg"],
            status=str(row["status"]),
            retry_count=int(row["retry_count"]),
            last_error=row["last_error"],
            last_attempt_at=row["last_attempt_at"],
            synced_at=row["synced_at"],
            created_at=str(row["created_at"]),
        )


class AttendanceSyncWorker:
    """Periodically sends queued attendance events to the configured web API."""

    def __init__(
        self,
        *,
        client: Any,
        queue: AttendanceSyncQueue,
        interval_sec: float = 10.0,
        batch_size: int = 25,
        max_retries: int = 100,
    ):
        self.client = client
        self.queue = queue
        self.interval_sec = float(interval_sec)
        self.batch_size = int(batch_size)
        self.max_retries = int(max_retries)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="attendance-sync-worker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def sync_once(self) -> dict[str, int]:
        result = {"synced": 0, "failed": 0, "permanent_failed": 0}
        for event in self.queue.list_retryable(
            limit=self.batch_size,
            max_retries=self.max_retries,
        ):
            response = self.client.send_queued_event(event)
            if response.get("success"):
                self.queue.mark_synced(event.event_id)
                result["synced"] += 1
            elif is_transient_failure(response):
                self.queue.mark_failed(event.event_id, response.get("message", "Sync failed"))
                result["failed"] += 1
            else:
                self.queue.mark_permanent_failed(
                    event.event_id,
                    response.get("message", "Permanent sync failure"),
                )
                result["permanent_failed"] += 1
        return result

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.sync_once()
            except Exception as exc:
                print(f"[AttendanceSync] Worker error: {exc}")
            self._stop.wait(self.interval_sec)
