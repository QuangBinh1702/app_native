"""Durable offline queue and background sync for native attendance events."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from config.settings import DATA_DIR


SYNC_DB_PATH = DATA_DIR / "attendance_sync_queue.sqlite3"
RETRYABLE_STATUSES = {408, 425, 429, 500, 502, 503, 504}

# Two taps this close together are one intent, not two attendance events. Wider
# than a double-tap it must not be: a queue that is still draining after a long
# outage can legitimately hold a check-in from an earlier meeting, and dropping
# the new one would silently lose a real attendance record.
DUPLICATE_WINDOW_SEC = 15.0

# One "phiên" (meeting) per application launch. The UI groups the offline
# report by this so an operator sees only the outages of the meeting they are
# running, not the lifetime total of the device.
APP_SESSION_ID = uuid.uuid4().hex[:12]

# Chỉ đếm những lần server thực sự từ chối; mất mạng không tiêu quota này.
MAX_SYNC_RETRIES = 100

# Ảnh JPEG chỉ cần cho tới khi gửi xong, còn bản ghi giữ lại để tra cứu. Không
# dọn thì mỗi lượt điểm danh để lại ~150KB trong SQLite mãi mãi, đủ lấp đầy
# eMMC của RK3588S sau vài tháng.
SYNC_RETENTION_DAYS = float(os.environ.get("APP_NATIVE_SYNC_RETENTION_DAYS", "30"))


def configured_timezone() -> timezone | None:
    """Timezone forced by ``APP_NATIVE_TZ_OFFSET_HOURS``, if any.

    RK3588S images usually ship with the system timezone left at UTC, so
    ``datetime.now().astimezone()`` stamps 10:02+00:00 for a 17:02 Vietnamese
    check-in. That instant is technically correct, but a server that keeps only
    the naive part of the timestamp then records a morning hour. Forcing the
    offset here makes the wall-clock part local too, so the record reads 17:02
    under either server behaviour.

    Setting the board's timezone properly (``timedatectl set-timezone
    Asia/Ho_Chi_Minh``) is the real fix; this is for images where that is not
    possible. It assumes the system clock is correct in absolute terms.
    """
    raw = os.environ.get("APP_NATIVE_TZ_OFFSET_HOURS", "").strip()
    if not raw:
        return None
    try:
        return timezone(timedelta(hours=float(raw)))
    except ValueError:
        print(
            f"[AttendanceSync] APP_NATIVE_TZ_OFFSET_HOURS không hợp lệ: {raw!r} "
            "— dùng múi giờ hệ điều hành."
        )
        return None


def local_now() -> datetime:
    forced = configured_timezone()
    if forced is not None:
        return datetime.now(tz=timezone.utc).astimezone(forced)
    return datetime.now().astimezone()


def to_local(value: datetime) -> datetime:
    """Express a datetime in the app's local timezone."""
    forced = configured_timezone()
    if value.tzinfo is None:
        # Naive: the app always sends local wall time, so treat it as local.
        return value
    return value.astimezone(forced) if forced else value.astimezone()


def utc_now_iso() -> str:
    return local_now().isoformat()


def day_of(iso_ts: str | None) -> str:
    """Local calendar day (YYYY-MM-DD) of an ISO timestamp."""
    if not iso_ts:
        return local_now().date().isoformat()
    try:
        return datetime.fromisoformat(str(iso_ts)).date().isoformat()
    except ValueError:
        return str(iso_ts)[:10]


def today_str() -> str:
    return local_now().date().isoformat()


def seconds_between(first: str | None, second: str | None) -> float | None:
    """Absolute gap between two ISO timestamps, or None if not comparable.

    Rows written by older builds carry ``+00:00`` while current ones carry the
    local offset, and a board whose timezone was fixed mid-run can even hold
    naive and aware stamps side by side. Subtracting across that mix raises, so
    report "unknown" instead — callers must then keep the event rather than
    treat an unmeasurable gap as a duplicate.
    """
    try:
        left = datetime.fromisoformat(str(first))
        right = datetime.fromisoformat(str(second))
    except (TypeError, ValueError):
        return None
    if (left.tzinfo is None) != (right.tzinfo is None):
        return None
    return abs((left - right).total_seconds())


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
    session_id: str | None = None
    outage_id: str | None = None
    occurred_day: str | None = None
    queued_offline: int = 0


class AttendanceSyncQueue:
    """Small SQLite outbox for check-in/check-out events awaiting web sync."""

    def __init__(
        self,
        db_path: str | Path = SYNC_DB_PATH,
        now_fn: Callable[[], str] = utc_now_iso,
        *,
        session_id: str = APP_SESSION_ID,
        session_label: str | None = None,
        duplicate_window_sec: float = DUPLICATE_WINDOW_SEC,
    ):
        self.db_path = Path(db_path)
        self.now_fn = now_fn
        self.session_id = session_id
        self.duplicate_window_sec = float(duplicate_window_sec)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._local = threading.local()
        self._open_conns: list[sqlite3.Connection] = []
        self._session_label = ""
        self._init_db()
        self._register_session(session_label)

    # ------------------------------------------------------------------
    # Connection / schema
    # ------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        """One long-lived connection per thread.

        The UI polls this queue on a timer, and reconnecting each time means
        re-running ``PRAGMA journal_mode`` — a header write — on the GUI thread
        several times a second, which stutters the camera preview on the
        RK3588S's eMMC. Threads never share a connection, so no cross-thread
        handle is created.
        """
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn

        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        # WAL needs a writable directory and a filesystem that supports the
        # -shm mapping. On SD-card / network mounts (common on RK3588S boards)
        # it fails; fall back to the portable journal instead of crashing.
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
        except sqlite3.Error:
            conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        self._local.conn = conn
        with self._lock:
            self._open_conns.append(conn)
        return conn

    @contextmanager
    def _session(self):
        conn = self._connect()
        try:
            yield conn
        except Exception:
            # Never hand a half-applied transaction to the next caller.
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise

    def close(self) -> None:
        """Release every thread's handle. Call only when shutting down."""
        with self._lock:
            for conn in self._open_conns:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._open_conns.clear()
        self._local = threading.local()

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
                CREATE TABLE IF NOT EXISTS attendance_outages (
                    outage_id TEXT PRIMARY KEY,
                    session_id TEXT,
                    started_at TEXT NOT NULL,
                    started_day TEXT NOT NULL,
                    ended_at TEXT,
                    last_error TEXT,
                    queued_events INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS attendance_sessions (
                    session_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    started_day TEXT NOT NULL,
                    label TEXT
                )
                """
            )
            self._migrate_events_table(conn)
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_attendance_sync_status_id
                ON attendance_sync_events(status, id)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_attendance_sync_day
                ON attendance_sync_events(occurred_day)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_attendance_sync_session
                ON attendance_sync_events(session_id)
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_attendance_outage_day
                ON attendance_outages(started_day)
                """
            )
            conn.commit()

    @staticmethod
    def _migrate_events_table(conn: sqlite3.Connection) -> None:
        """Add the grouping columns to databases created by older builds."""
        existing = {
            str(row["name"])
            for row in conn.execute("PRAGMA table_info(attendance_sync_events)")
        }
        additions = (
            ("session_id", "TEXT"),
            ("outage_id", "TEXT"),
            ("occurred_day", "TEXT"),
            ("queued_offline", "INTEGER NOT NULL DEFAULT 0"),
        )
        for name, ddl in additions:
            if name not in existing:
                conn.execute(
                    f"ALTER TABLE attendance_sync_events ADD COLUMN {name} {ddl}"
                )
        conn.execute(
            """
            UPDATE attendance_sync_events
            SET occurred_day = substr(occurred_at, 1, 10)
            WHERE occurred_day IS NULL OR occurred_day = ''
            """
        )
        # Cứu các bản ghi bị bản cũ tính retry cho từng tick mất mạng: chúng đã
        # vượt trần nên hàng đợi không bao giờ lấy ra nữa, dù chưa từng được
        # server trả lời. Sau khi sửa cách đếm, đưa chúng về hàng đợi.
        stranded = conn.execute(
            """
            UPDATE attendance_sync_events
            SET retry_count = 0
            WHERE status IN ('pending', 'failed') AND retry_count >= ?
            """,
            (MAX_SYNC_RETRIES,),
        ).rowcount
        if stranded:
            print(
                f"[AttendanceSync] Đưa lại {stranded} bản ghi điểm danh bị kẹt "
                "vào hàng đợi gửi web."
            )

    def _register_session(self, label: str | None) -> None:
        now = self.now_fn()
        resolved = label or f"Phiên {local_now().strftime('%H:%M %d/%m/%Y')}"
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO attendance_sessions
                    (session_id, started_at, started_day, label)
                VALUES (?, ?, ?, ?)
                """,
                (self.session_id, now, day_of(now), resolved),
            )
            conn.commit()
            row = conn.execute(
                "SELECT label FROM attendance_sessions WHERE session_id = ?",
                (self.session_id,),
            ).fetchone()
        # Cached so the polled report never re-queries a value that cannot change.
        self._session_label = str(row["label"]) if row and row["label"] else resolved

    # ------------------------------------------------------------------
    # Outage bookkeeping ("lượt mất mạng")
    # ------------------------------------------------------------------
    def current_outage_id(self) -> str | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                """
                SELECT outage_id FROM attendance_outages
                WHERE session_id = ? AND ended_at IS NULL
                ORDER BY started_at DESC, rowid DESC
                LIMIT 1
                """,
                (self.session_id,),
            ).fetchone()
        return str(row["outage_id"]) if row else None

    def begin_outage(self, error: str | None = None) -> str:
        """Open (or reuse) the outage this session is currently living in."""
        open_id = self.current_outage_id()
        now = self.now_fn()
        with self._lock, self._session() as conn:
            if open_id is not None:
                conn.execute(
                    "UPDATE attendance_outages SET last_error = ? WHERE outage_id = ?",
                    (str(error or "")[:500], open_id),
                )
                conn.commit()
                return open_id

            outage_id = uuid.uuid4().hex[:12]
            conn.execute(
                """
                INSERT INTO attendance_outages
                    (outage_id, session_id, started_at, started_day, last_error)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    outage_id,
                    self.session_id,
                    now,
                    day_of(now),
                    str(error or "")[:500],
                ),
            )
            conn.commit()
            return outage_id

    def end_outage(self) -> str | None:
        """Close the open outage after connectivity is confirmed again."""
        open_id = self.current_outage_id()
        if open_id is None:
            return None
        now = self.now_fn()
        with self._lock, self._session() as conn:
            conn.execute(
                "UPDATE attendance_outages SET ended_at = ? WHERE outage_id = ?",
                (now, open_id),
            )
            conn.commit()
        return open_id

    def _bump_outage_events(self, conn: sqlite3.Connection, outage_id: str) -> None:
        conn.execute(
            """
            UPDATE attendance_outages
            SET queued_events = queued_events + 1
            WHERE outage_id = ?
            """,
            (outage_id,),
        )

    # ------------------------------------------------------------------
    # Event queue
    # ------------------------------------------------------------------
    def enqueue(
        self,
        *,
        event_type: str,
        user_id: int,
        user_name: str,
        image_jpeg: bytes | None,
        occurred_at: str | None = None,
        event_id: str | None = None,
        outage_id: str | None = None,
    ) -> AttendanceSyncEvent:
        if event_type not in {"check_in", "check_out"}:
            raise ValueError(f"Unsupported attendance event type: {event_type}")

        now = self.now_fn()
        local_event_id = event_id or str(uuid.uuid4())
        stamp = occurred_at or now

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
                # Collapse only a genuine double-tap. Matching on "any pending
                # event" instead swallowed the second meeting's check-in when
                # one outage spanned two meetings: the queue still held the
                # first, so the new record was dropped while the UI reported it
                # saved.
                gap = seconds_between(existing["occurred_at"], stamp)
                if gap is not None and gap <= self.duplicate_window_sec:
                    return self._row_to_event(existing)

            conn.execute(
                """
                INSERT INTO attendance_sync_events (
                    event_id, event_type, user_id, user_name, occurred_at,
                    image_jpeg, status, retry_count, created_at,
                    session_id, outage_id, occurred_day, queued_offline
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?, 1)
                """,
                (
                    local_event_id,
                    event_type,
                    int(user_id),
                    str(user_name or ""),
                    stamp,
                    image_jpeg,
                    now,
                    self.session_id,
                    outage_id,
                    day_of(stamp),
                ),
            )
            if outage_id:
                self._bump_outage_events(conn, outage_id)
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

        # Sự kiện này đã gửi lên web thành công rồi, ảnh không còn dùng vào việc
        # gì nữa; giữ tham số để chữ ký hàm không đổi với các caller cũ.
        _ = image_jpeg

        now = self.now_fn()
        local_event_id = event_id or str(uuid.uuid4())
        stamp = occurred_at or now
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO attendance_sync_events (
                    event_id, event_type, user_id, user_name, occurred_at,
                    image_jpeg, status, retry_count, last_attempt_at, synced_at,
                    created_at, session_id, outage_id, occurred_day, queued_offline
                )
                VALUES (?, ?, ?, ?, ?, NULL, 'synced', 0, ?, ?, ?, ?, NULL, ?, 0)
                """,
                (
                    local_event_id,
                    event_type,
                    int(user_id),
                    str(user_name or ""),
                    stamp,
                    now,
                    now,
                    now,
                    self.session_id,
                    day_of(stamp),
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM attendance_sync_events WHERE event_id = ?",
                (local_event_id,),
            ).fetchone()
            return self._row_to_event(row)

    def list_retryable(
        self, *, limit: int = 25, max_retries: int = MAX_SYNC_RETRIES
    ) -> list[AttendanceSyncEvent]:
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
        # Order by insertion id, not by occurred_at: RK3588S boards have no RTC
        # battery, so a post-NTP clock jump would otherwise make an older row
        # sort after a newer one and wrongly reject the check-out.
        with self._lock, self._session() as conn:
            row = conn.execute(
                """
                SELECT event_type FROM attendance_sync_events
                WHERE user_id = ?
                  AND status IN ('pending', 'failed', 'synced')
                ORDER BY id DESC
                LIMIT 1
                """,
                (int(user_id),),
            ).fetchone()
        return bool(row and row["event_type"] == "check_in")

    def mark_synced(self, event_id: str) -> None:
        now = self.now_fn()
        with self._lock, self._session() as conn:
            # ``image_jpeg = NULL``: ảnh chỉ tồn tại để gửi kèm lần đầu, gửi
            # xong là rác — mà là rác nặng ~150KB mỗi lượt trên eMMC.
            conn.execute(
                """
                UPDATE attendance_sync_events
                SET status = 'synced',
                    synced_at = ?,
                    last_attempt_at = ?,
                    last_error = NULL,
                    image_jpeg = NULL
                WHERE event_id = ?
                """,
                (now, now, event_id),
            )
            conn.commit()

    def mark_failed(self, event_id: str, error: str, *, count_retry: bool = True) -> None:
        """Ghi nhận một lần gửi hỏng.

        ``count_retry=False`` dùng cho lỗi mất mạng: bản ghi vẫn ở trạng thái
        chờ nhưng không tiêu quota retry. Trước đây mỗi tick offline đều +1,
        nên mất mạng khoảng 17 phút là bản ghi cũ nhất vượt ``max_retries``,
        bị ``list_retryable`` loại ra vĩnh viễn trong khi giao diện vẫn đếm nó
        là "đang chờ" — điểm danh mất mà không ai biết.
        """
        now = self.now_fn()
        retry_sql = "retry_count = retry_count + 1," if count_retry else ""
        with self._lock, self._session() as conn:
            conn.execute(
                f"""
                UPDATE attendance_sync_events
                SET status = 'failed',
                    {retry_sql}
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
        """Lifetime totals across every day and every session."""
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

    # ------------------------------------------------------------------
    # Problem list / manual retry
    # ------------------------------------------------------------------
    def list_problem_events(self, *, limit: int = 200) -> list[AttendanceSyncEvent]:
        """Bản ghi chưa lên được web: đang chờ, lỗi, hoặc bị bỏ cuộc."""
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM attendance_sync_events
                WHERE status IN ('pending', 'failed', 'permanent_failed')
                ORDER BY occurred_at DESC, id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [self._row_to_event(row) for row in rows]

    def list_synced_events(
        self, *, day: str | None = None, limit: int = 200
    ) -> list[AttendanceSyncEvent]:
        """Bản ghi đã lên web thành công trong một ngày (mặc định: hôm nay)."""
        target = day or today_str()
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM attendance_sync_events
                WHERE status = 'synced' AND occurred_day = ?
                ORDER BY occurred_at DESC, id DESC
                LIMIT ?
                """,
                (target, int(limit)),
            ).fetchall()
            return [self._row_to_event(row) for row in rows]

    def requeue(self, event_ids: list[str] | None = None) -> int:
        """Đưa bản ghi lỗi trở lại hàng đợi.

        ``event_ids=None`` nghĩa là toàn bộ bản ghi đang hỏng. Đặt lại
        ``retry_count`` để một bản ghi từng bị server từ chối được thử lại sau
        khi người vận hành đã sửa nguyên nhân (sai giờ máy, chưa mở phiên họp).
        """
        now = self.now_fn()
        with self._lock, self._session() as conn:
            if event_ids is None:
                changed = conn.execute(
                    """
                    UPDATE attendance_sync_events
                    SET status = 'pending', retry_count = 0, last_attempt_at = ?
                    WHERE status IN ('failed', 'permanent_failed')
                    """,
                    (now,),
                ).rowcount
            else:
                ids = [str(x) for x in event_ids]
                if not ids:
                    return 0
                placeholders = ",".join("?" for _ in ids)
                changed = conn.execute(
                    f"""
                    UPDATE attendance_sync_events
                    SET status = 'pending', retry_count = 0, last_attempt_at = ?
                    WHERE event_id IN ({placeholders})
                      AND status IN ('failed', 'permanent_failed')
                    """,
                    (now, *ids),
                ).rowcount
            conn.commit()
        return int(changed or 0)

    # ------------------------------------------------------------------
    # Retention
    # ------------------------------------------------------------------
    def prune(self, *, max_age_days: float = SYNC_RETENTION_DAYS) -> dict[str, int]:
        """Thu hồi dung lượng: xoá ảnh đã gửi và bản ghi cũ đã đồng bộ.

        Chỉ đụng tới bản ghi ``synced`` và sự cố mạng đã đóng — thứ đang chờ
        gửi hoặc đang lỗi thì giữ nguyên, dù cũ đến đâu, vì đó là điểm danh
        chưa tới được web.
        """
        removed = {"images_cleared": 0, "events": 0, "outages": 0, "sessions": 0}
        with self._lock, self._session() as conn:
            removed["images_cleared"] = conn.execute(
                """
                UPDATE attendance_sync_events
                SET image_jpeg = NULL
                WHERE status = 'synced' AND image_jpeg IS NOT NULL
                """
            ).rowcount or 0

            if max_age_days > 0:
                cutoff = (
                    local_now() - timedelta(days=float(max_age_days))
                ).date().isoformat()
                removed["events"] = conn.execute(
                    """
                    DELETE FROM attendance_sync_events
                    WHERE status = 'synced'
                      AND occurred_day IS NOT NULL
                      AND occurred_day < ?
                    """,
                    (cutoff,),
                ).rowcount or 0
                removed["outages"] = conn.execute(
                    """
                    DELETE FROM attendance_outages
                    WHERE ended_at IS NOT NULL AND started_day < ?
                    """,
                    (cutoff,),
                ).rowcount or 0
                removed["sessions"] = conn.execute(
                    """
                    DELETE FROM attendance_sessions
                    WHERE started_day < ? AND session_id != ?
                    """,
                    (cutoff, self.session_id),
                ).rowcount or 0
            conn.commit()
        return removed

    # ------------------------------------------------------------------
    # Scoped reports (per day / per session)
    # ------------------------------------------------------------------
    def _scoped_report(
        self,
        *,
        scope: str,
        key: str,
        label: str,
        event_where: str,
        outage_where: str,
        params: tuple[Any, ...],
    ) -> dict[str, Any]:
        with self._lock, self._session() as conn:
            event_rows = conn.execute(
                f"""
                SELECT status, queued_offline, COUNT(*) AS count
                FROM attendance_sync_events
                WHERE {event_where}
                GROUP BY status, queued_offline
                """,
                params,
            ).fetchall()
            outage_row = conn.execute(
                f"""
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN ended_at IS NULL THEN 1 ELSE 0 END) AS open_count
                FROM attendance_outages
                WHERE {outage_where}
                """,
                params,
            ).fetchone()

        report = {
            "scope": scope,
            "key": key,
            "label": label,
            "outages": int(outage_row["total"] or 0) if outage_row else 0,
            "outages_open": int(outage_row["open_count"] or 0) if outage_row else 0,
            "offline_events": 0,
            "offline_synced": 0,
            "offline_waiting": 0,
            "offline_permanent_failed": 0,
            "online_events": 0,
            "total_events": 0,
        }
        for row in event_rows:
            count = int(row["count"])
            status = str(row["status"])
            report["total_events"] += count
            if int(row["queued_offline"] or 0):
                report["offline_events"] += count
                if status == "synced":
                    report["offline_synced"] += count
                elif status == "permanent_failed":
                    report["offline_permanent_failed"] += count
                else:
                    report["offline_waiting"] += count
            else:
                report["online_events"] += count
        return report

    def day_report(self, day: str | None = None) -> dict[str, Any]:
        """Offline/sync summary for one calendar day (default: today)."""
        target = day or today_str()
        try:
            pretty = datetime.fromisoformat(target).strftime("%d/%m/%Y")
        except ValueError:
            pretty = target
        prefix = "Hôm nay" if target == today_str() else "Ngày"
        return self._scoped_report(
            scope="day",
            key=target,
            label=f"{prefix} {pretty}",
            event_where="occurred_day = ?",
            outage_where="started_day = ?",
            params=(target,),
        )

    def session_report(self, session_id: str | None = None) -> dict[str, Any]:
        """Offline/sync summary for one app run / meeting (default: current)."""
        target = session_id or self.session_id
        if target == self.session_id:
            label = self._session_label or "Phiên hiện tại"
        else:
            with self._lock, self._session() as conn:
                row = conn.execute(
                    "SELECT label FROM attendance_sessions WHERE session_id = ?",
                    (target,),
                ).fetchone()
            label = str(row["label"]) if row and row["label"] else "Phiên hiện tại"
        return self._scoped_report(
            scope="session",
            key=target,
            label=label,
            event_where="session_id = ?",
            outage_where="session_id = ?",
            params=(target,),
        )

    def list_outages(self, *, day: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """Recent outages, newest first — used for the detail tooltip."""
        target = day or today_str()
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM attendance_outages
                WHERE started_day = ?
                ORDER BY started_at DESC, rowid DESC
                LIMIT ?
                """,
                (target, int(limit)),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> AttendanceSyncEvent:
        keys = row.keys()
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
            session_id=row["session_id"] if "session_id" in keys else None,
            outage_id=row["outage_id"] if "outage_id" in keys else None,
            occurred_day=row["occurred_day"] if "occurred_day" in keys else None,
            queued_offline=int(row["queued_offline"] or 0) if "queued_offline" in keys else 0,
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
        max_retries: int = MAX_SYNC_RETRIES,
        prune_interval_sec: float = 6 * 3600.0,
    ):
        self.client = client
        self.queue = queue
        self.interval_sec = float(interval_sec)
        self.batch_size = int(batch_size)
        self.max_retries = int(max_retries)
        self.prune_interval_sec = float(prune_interval_sec)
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
            if self._stop.is_set():
                break
            response = self.client.send_queued_event(event)
            if response.get("success"):
                self.queue.mark_synced(event.event_id)
                result["synced"] += 1
            elif is_transient_failure(response):
                # Mất mạng không phải lỗi của bản ghi, nên không tiêu quota
                # retry — nếu không, một lần rớt Wi-Fi đủ lâu sẽ khiến bản ghi
                # bị loại khỏi hàng đợi vĩnh viễn.
                self.queue.mark_failed(
                    event.event_id,
                    response.get("message", "Sync failed"),
                    count_retry=False,
                )
                result["failed"] += 1
                # Still offline — retrying the remaining events would only
                # stall the worker on the same dead link for another N seconds.
                break
            else:
                self.queue.mark_permanent_failed(
                    event.event_id,
                    response.get("message", "Permanent sync failure"),
                )
                result["permanent_failed"] += 1
        return result

    def _run(self) -> None:
        debug = os.getenv("APP_NATIVE_SYNC_DEBUG", "").lower() in {"1", "true", "yes"}
        # Dọn ngay lần đầu (thu hồi ảnh của các bản ghi đã gửi từ bản cũ), sau
        # đó mỗi 6 tiếng — đủ cho một máy chạy liên tục nhiều tuần không tắt.
        last_prune = 0.0
        while not self._stop.is_set():
            try:
                summary = self.sync_once()
                if debug and any(summary.values()):
                    print(f"[AttendanceSync] {summary}")
            except Exception as exc:
                print(f"[AttendanceSync] Worker error: {exc}")

            now = time.monotonic()
            if now - last_prune >= self.prune_interval_sec:
                last_prune = now
                try:
                    removed = self.queue.prune()
                    if debug and any(removed.values()):
                        print(f"[AttendanceSync] prune {removed}")
                except Exception as exc:
                    print(f"[AttendanceSync] Prune error: {exc}")

            self._stop.wait(self.interval_sec)
