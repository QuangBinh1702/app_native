import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from pathlib import Path
from unittest import mock

import requests

from attendance_client import AttendanceHttpClient, probe_host, wire_timestamp
from attendance_sync import (
    AttendanceSyncQueue,
    AttendanceSyncWorker,
    configured_timezone,
    local_now,
)


class FakeResponse:
    def __init__(self, status_code=200, body=None, text=None, reason="OK"):
        self.status_code = status_code
        self._body = body if body is not None else {"is_success": True, "message": "OK"}
        self.text = text if text is not None else "json"
        self.reason = reason
        self.ok = 200 <= status_code < 300

    def json(self):
        return self._body


class FakePost:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected HTTP call")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class QueueTestCase(unittest.TestCase):
    """Queues keep their SQLite handle open, so tests must release it.

    Cleanups run last-registered-first, so the temp directory registered in
    setUp is removed only after every queue opened inside it has closed —
    Windows refuses to unlink a database file that is still open.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def open_queue(self, path=None, **kwargs):
        queue = AttendanceSyncQueue(path or self.tmp / "sync.sqlite3", **kwargs)
        self.addCleanup(queue.close)
        return queue

    @contextmanager
    def workspace(self):
        """Scratch directory for one test, torn down after its queues close."""
        yield self.tmp


class AttendanceSyncTests(QueueTestCase):
    def make_queue(self, tmpdir, now_fn=None):
        path = Path(tmpdir) / "sync.sqlite3"
        if now_fn is None:
            return self.open_queue(path)
        return self.open_queue(path, now_fn=now_fn)

    def test_online_checkin_success_does_not_queue(self):
        with self.workspace() as tmp:
            queue = self.make_queue(tmp)
            post = FakePost(
                FakeResponse(
                    body={
                        "is_success": True,
                        "message": "checked in",
                        "data": [{"check_in_at": "2026-06-18T08:00:00"}],
                    }
                )
            )
            client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=post,
            )

            result = client.check_in(user_id=7, user_name="Binh", image_jpeg=b"img")

            self.assertTrue(result["success"])
            self.assertNotIn("offline", result)
            self.assertEqual(queue.counts()["waiting"], 0)
            self.assertEqual(len(post.calls), 1)
            self.assertIn("files", post.calls[0][1])
            field_names = [part[0] for part in post.calls[0][1]["files"]]
            self.assertIn("occurred_at", field_names)
            self.assertIn("check_in_at", field_names)
            self.assertIn("client_event_id", field_names)

    def test_offline_checkin_is_queued_and_reported_successful(self):
        with self.workspace() as tmp:
            queue = self.make_queue(tmp)
            post = FakePost(requests.ConnectionError("network down"))
            client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=post,
            )

            result = client.check_in(user_id=7, user_name="Binh", image_jpeg=b"img")

            self.assertTrue(result["success"])
            self.assertTrue(result["offline"])
            self.assertTrue(result["queued"])
            self.assertEqual(queue.counts()["waiting"], 1)
            event = queue.get_event(result["event_id"])
            self.assertEqual(event.event_type, "check_in")
            self.assertEqual(event.user_id, 7)
            self.assertEqual(event.image_jpeg, b"img")

    def test_offline_checkout_is_queued_and_later_synced(self):
        with self.workspace() as tmp:
            queue = self.make_queue(tmp)
            offline_post = FakePost(
                requests.Timeout("timeout checkin"),
                requests.Timeout("timeout checkout"),
            )
            offline_client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=offline_post,
            )
            checked_in = offline_client.check_in(user_id=9, user_name="An")
            self.assertTrue(checked_in["offline"])
            queued = offline_client.check_out(user_id=9, user_name="An")
            self.assertTrue(queued["offline"])
            self.assertEqual(queue.counts()["waiting"], 2)

            online_post = FakePost(
                FakeResponse(body={"is_success": True, "message": "in"}),
                FakeResponse(body={"is_success": True, "message": "out"}),
            )
            online_client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=online_post,
            )
            worker = AttendanceSyncWorker(client=online_client, queue=queue)
            summary = worker.sync_once()

            self.assertEqual(summary["synced"], 2)
            self.assertEqual(queue.counts()["waiting"], 0)
            event = queue.get_event(queued["event_id"])
            self.assertEqual(event.status, "synced")
            checkin_files = online_post.calls[0][1]["files"]
            checkin_fields = {name: value[1] for name, value in checkin_files if name != "image"}
            # The outbox keeps the offset; the wire carries naive local time.
            stored_stamp = queue.get_event(checked_in["event_id"]).occurred_at
            self.assertEqual(checkin_fields["occurred_at"], wire_timestamp(stored_stamp))
            self.assertEqual(checkin_fields["check_in_at"], wire_timestamp(stored_stamp))
            self.assertEqual(checkin_fields["client_event_id"], checked_in["event_id"])

            checkout_payload = online_post.calls[1][1]["json"]
            self.assertEqual(checkout_payload["user_id"], 9)
            self.assertEqual(checkout_payload["occurred_at"], wire_timestamp(event.occurred_at))
            self.assertEqual(checkout_payload["check_out_at"], wire_timestamp(event.occurred_at))
            self.assertEqual(checkout_payload["client_event_id"], queued["event_id"])

    def test_checkout_before_checkin_is_blocked(self):
        with self.workspace() as tmp:
            queue = self.make_queue(tmp)
            post = FakePost(requests.Timeout("timeout checkout"))
            client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=post,
            )

            result = client.check_out(user_id=9, user_name="An")

            self.assertFalse(result["success"])
            self.assertIn("check-in trước", result["message"])
            self.assertEqual(queue.counts()["waiting"], 0)
            self.assertEqual(len(post.calls), 0)

    def test_http_400_is_not_queued_as_offline_event(self):
        with self.workspace() as tmp:
            queue = self.make_queue(tmp)
            post = FakePost(
                FakeResponse(
                    status_code=400,
                    body={"is_success": False, "message": "invalid user"},
                    reason="Bad Request",
                )
            )
            client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=post,
            )

            result = client.check_in(user_id=7, user_name="Binh", image_jpeg=b"img")

            self.assertFalse(result["success"])
            self.assertEqual(result["message"], "invalid user")
            self.assertEqual(queue.counts()["waiting"], 0)

    def test_worker_keeps_retryable_failure_with_error(self):
        with self.workspace() as tmp:
            queue = self.make_queue(tmp)
            event = queue.enqueue(
                event_type="check_in",
                user_id=10,
                user_name="Lan",
                image_jpeg=b"img",
            )
            post = FakePost(requests.ConnectionError("still offline"))
            client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=post,
            )
            worker = AttendanceSyncWorker(client=client, queue=queue)

            summary = worker.sync_once()

            self.assertEqual(summary["failed"], 1)
            updated = queue.get_event(event.event_id)
            self.assertEqual(updated.status, "failed")
            # Mất mạng không tiêu quota retry: nếu tính, một lần rớt Wi-Fi kéo
            # dài sẽ đẩy bản ghi vượt max_retries và nó không bao giờ được gửi.
            self.assertEqual(updated.retry_count, 0)
            self.assertIn("still offline", updated.last_error)
            self.assertEqual(
                [e.event_id for e in queue.list_retryable()], [event.event_id]
            )


class RetentionAndRequeueTests(QueueTestCase):
    """Ảnh không được ở lại DB sau khi gửi, và bản ghi lỗi phải gửi lại được."""

    def enqueue(self, queue, user_id=1, name="A", image=b"jpeg-bytes"):
        return queue.enqueue(
            event_type="check_in",
            user_id=user_id,
            user_name=name,
            image_jpeg=image,
        )

    def test_mark_synced_drops_the_image_blob(self):
        queue = self.open_queue()
        event = self.enqueue(queue)
        self.assertEqual(queue.get_event(event.event_id).image_jpeg, b"jpeg-bytes")

        queue.mark_synced(event.event_id)

        self.assertIsNone(queue.get_event(event.event_id).image_jpeg)

    def test_online_checkin_history_stores_no_image(self):
        queue = self.open_queue()
        event = queue.record_synced(
            event_type="check_in", user_id=3, user_name="B", image_jpeg=b"big-photo"
        )
        self.assertIsNone(queue.get_event(event.event_id).image_jpeg)

    def test_prune_keeps_unsent_events_however_old(self):
        old_day = (local_now() - timedelta(days=400)).isoformat()
        queue = self.open_queue(now_fn=lambda: old_day)
        waiting = self.enqueue(queue, user_id=1)
        synced = self.enqueue(queue, user_id=2)
        queue.mark_synced(synced.event_id)

        removed = queue.prune(max_age_days=30)

        self.assertEqual(removed["events"], 1)
        self.assertIsNone(queue.get_event(synced.event_id))
        self.assertIsNotNone(queue.get_event(waiting.event_id))

    def test_requeue_revives_a_rejected_event(self):
        queue = self.open_queue()
        event = self.enqueue(queue)
        queue.mark_permanent_failed(event.event_id, "web từ chối")
        self.assertEqual(queue.list_retryable(), [])

        self.assertEqual(queue.requeue([event.event_id]), 1)

        revived = queue.get_event(event.event_id)
        self.assertEqual(revived.status, "pending")
        self.assertEqual(revived.retry_count, 0)
        self.assertEqual([e.event_id for e in queue.list_retryable()], [event.event_id])

    def test_problem_list_covers_every_unsent_status(self):
        queue = self.open_queue()
        pending = self.enqueue(queue, user_id=1)
        failed = self.enqueue(queue, user_id=2)
        rejected = self.enqueue(queue, user_id=3)
        done = self.enqueue(queue, user_id=4)
        queue.mark_failed(failed.event_id, "mất mạng", count_retry=False)
        queue.mark_permanent_failed(rejected.event_id, "400")
        queue.mark_synced(done.event_id)

        ids = {e.event_id for e in queue.list_problem_events()}

        self.assertEqual(ids, {pending.event_id, failed.event_id, rejected.event_id})

    def test_events_stranded_by_the_old_retry_counter_are_revived(self):
        path = self.tmp / "stranded.sqlite3"
        queue = self.open_queue(path)
        event = self.enqueue(queue)
        conn = queue._connect()
        conn.execute(
            "UPDATE attendance_sync_events SET status = 'failed', retry_count = 100"
        )
        conn.commit()
        self.assertEqual(queue.list_retryable(), [])
        queue.close()

        # Mở lại như một lần khởi động app mới.
        reopened = self.open_queue(path)
        self.assertEqual(
            [e.event_id for e in reopened.list_retryable()], [event.event_id]
        )


class ScopedReportTests(QueueTestCase):
    """The UI reports one day / one meeting, never the device lifetime total."""

    def make_client(self, tmp, post, session_id="sess-a"):
        queue = self.open_queue(Path(tmp) / "sync.sqlite3", session_id=session_id)
        client = AttendanceHttpClient(
            "http://web/checkin",
            "http://web/checkout",
            sync_queue=queue,
            post_func=post,
        )
        return queue, client

    def test_day_report_counts_outages_and_synced_offline_events(self):
        with self.workspace() as tmp:
            queue, client = self.make_client(
                tmp, FakePost(requests.ConnectionError("wifi down"))
            )

            client.check_in(user_id=1, user_name="A", image_jpeg=b"x")

            report = queue.day_report()
            self.assertEqual(report["outages"], 1)
            self.assertEqual(report["outages_open"], 1)
            self.assertEqual(report["offline_events"], 1)
            self.assertEqual(report["offline_waiting"], 1)
            self.assertEqual(report["offline_synced"], 0)
            self.assertEqual(report["online_events"], 0)

            # Wi-Fi comes back: the worker drains the queue and closes the outage.
            client._post = FakePost(FakeResponse(body={"is_success": True}))
            AttendanceSyncWorker(client=client, queue=queue).sync_once()

            report = queue.day_report()
            self.assertEqual(report["outages"], 1, "outage stays on the day's record")
            self.assertEqual(report["outages_open"], 0)
            self.assertEqual(report["offline_synced"], 1)
            self.assertEqual(report["offline_waiting"], 0)

    def test_second_outage_is_counted_separately(self):
        with self.workspace() as tmp:
            queue, client = self.make_client(
                tmp, FakePost(requests.ConnectionError("down 1"))
            )
            client.check_in(user_id=1, user_name="A")
            self.assertEqual(queue.day_report()["outages"], 1)

            client._post = FakePost(FakeResponse(body={"is_success": True}))
            AttendanceSyncWorker(client=client, queue=queue).sync_once()
            self.assertEqual(queue.day_report()["outages_open"], 0)

            client._post = FakePost(requests.ConnectionError("down 2"))
            client.check_in(user_id=2, user_name="B")

            report = queue.day_report()
            self.assertEqual(report["outages"], 2)
            self.assertEqual(report["outages_open"], 1)

    def test_session_report_isolates_the_current_meeting(self):
        with self.workspace() as tmp:
            db = Path(tmp) / "sync.sqlite3"
            old_queue = self.open_queue(db, session_id="meeting-1")
            old_client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=old_queue,
                post_func=FakePost(requests.ConnectionError("down")),
            )
            old_client.check_in(user_id=1, user_name="A")

            new_queue = self.open_queue(db, session_id="meeting-2")
            new_client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=new_queue,
                post_func=FakePost(requests.ConnectionError("down")),
            )
            new_client.check_in(user_id=2, user_name="B")

            self.assertEqual(new_queue.session_report()["outages"], 1)
            self.assertEqual(new_queue.session_report()["offline_events"], 1)
            # The same day still sees both meetings.
            self.assertEqual(new_queue.day_report()["outages"], 2)
            self.assertEqual(new_queue.day_report()["offline_events"], 2)

    def test_online_event_is_not_counted_as_offline(self):
        with self.workspace() as tmp:
            queue, client = self.make_client(
                tmp, FakePost(FakeResponse(body={"is_success": True}))
            )
            client.check_in(user_id=1, user_name="A")

            report = queue.day_report()
            self.assertEqual(report["outages"], 0)
            self.assertEqual(report["offline_events"], 0)
            self.assertEqual(report["online_events"], 1)

    def test_legacy_database_is_migrated(self):
        """A queue file written before the outage columns existed still opens."""
        with self.workspace() as tmp:
            db = Path(tmp) / "legacy.sqlite3"
            conn = sqlite3.connect(db)
            conn.execute(
                """
                CREATE TABLE attendance_sync_events (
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
                "INSERT INTO attendance_sync_events "
                "(event_id, event_type, user_id, user_name, occurred_at, created_at) "
                "VALUES ('old-1', 'check_in', 5, 'Cu', '2026-08-01T09:00:00', "
                "'2026-08-01T09:00:00')"
            )
            conn.commit()
            conn.close()

            queue = self.open_queue(db)
            event = queue.get_event("old-1")
            self.assertIsNotNone(event)
            self.assertEqual(event.occurred_day, "2026-08-01")
            self.assertEqual(queue.day_report("2026-08-01")["total_events"], 1)


class NetworkGateTests(QueueTestCase):
    """The RK3588S fix: a dead resolver must never stall the caller."""

    def test_probe_host_gives_up_on_unresolvable_name(self):
        ok, error = probe_host("khong-ton-tai.invalid", 443, 2.0)
        self.assertFalse(ok)
        self.assertTrue(error)

    def test_probe_host_respects_deadline(self):
        started = time.monotonic()
        probe_host("khong-ton-tai.invalid", 443, 1.0)
        self.assertLess(time.monotonic() - started, 5.0)

    def test_gate_skips_http_while_offline(self):
        with self.workspace() as tmp:
            queue = self.open_queue(Path(tmp) / "sync.sqlite3")
            post = FakePost(
                requests.ConnectionError("down"),
                requests.ConnectionError("down"),
            )
            client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=post,
            )
            client.check_in(user_id=1, user_name="A")
            self.assertEqual(len(post.calls), 1)
            self.assertFalse(client.is_online())

            # Second tap while the backoff is live: queued without touching HTTP.
            result = client.check_in(user_id=2, user_name="B")
            self.assertEqual(len(post.calls), 1, "no HTTP call during offline gate")
            self.assertTrue(result["offline"])

            # Both belong to the same outage, so it counts as ONE Wi-Fi loss.
            self.assertEqual(queue.day_report()["outages"], 1)
            self.assertEqual(queue.day_report()["offline_events"], 2)

    def test_worker_forces_the_probe_to_detect_recovery(self):
        with self.workspace() as tmp:
            queue = self.open_queue(Path(tmp) / "sync.sqlite3")
            client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=FakePost(requests.ConnectionError("down")),
            )
            client.check_in(user_id=1, user_name="A")
            self.assertFalse(client.is_online())

            client._post = FakePost(FakeResponse(body={"is_success": True}))
            summary = AttendanceSyncWorker(client=client, queue=queue).sync_once()

            self.assertEqual(summary["synced"], 1)
            self.assertTrue(client.is_online())

    def test_broken_outbox_returns_error_instead_of_raising(self):
        """A root-owned SQLite file must not crash the Qt slot."""
        with self.workspace() as tmp:
            queue = self.open_queue(Path(tmp) / "sync.sqlite3")
            client = AttendanceHttpClient(
                "http://web/checkin",
                "http://web/checkout",
                sync_queue=queue,
                post_func=FakePost(requests.ConnectionError("down")),
            )

            def boom(**kwargs):
                raise sqlite3.OperationalError("attempt to write a readonly database")

            queue.enqueue = boom

            result = client.check_in(user_id=1, user_name="A")

            self.assertFalse(result["success"])
            self.assertTrue(result["queue_broken"])
            self.assertIn("readonly", result["message"])


class TimezoneTests(QueueTestCase):
    """RK3588S images leave the system timezone at UTC, so 17:02 local was
    being stamped and displayed as 10:02."""

    def force_offset(self, hours):
        patcher = mock.patch.dict(
            os.environ, {"APP_NATIVE_TZ_OFFSET_HOURS": str(hours)}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_forced_offset_wins_over_a_utc_system_clock(self):
        self.force_offset(7)
        now = local_now()
        self.assertEqual(now.utcoffset(), timedelta(hours=7))

    def test_forced_offset_keeps_the_same_instant(self):
        self.force_offset(7)
        forced = local_now()
        actual = datetime.now(tz=dt_timezone.utc)
        self.assertLess(abs((forced - actual).total_seconds()), 5)

    def test_occurred_at_carries_local_wall_time_and_offset(self):
        self.force_offset(7)
        queue = self.open_queue()
        post = FakePost(requests.ConnectionError("down"))
        client = AttendanceHttpClient(
            "http://web/checkin", "http://web/checkout",
            sync_queue=queue, post_func=post,
        )

        result = client.check_in(user_id=1, user_name="A")
        stamp = queue.get_event(result["event_id"]).occurred_at
        parsed = datetime.fromisoformat(stamp)

        self.assertEqual(parsed.utcoffset(), timedelta(hours=7))
        # The naive part must read as Vietnamese wall time, so a server that
        # drops the offset still records the right hour.
        expected = datetime.now(tz=dt_timezone.utc) + timedelta(hours=7)
        self.assertEqual(parsed.hour, expected.hour)

    def test_utc_response_is_displayed_in_local_time(self):
        self.force_offset(7)
        client = AttendanceHttpClient(
            "http://web/checkin", "http://web/checkout", post_func=FakePost(),
        )
        self.assertEqual(
            client._format_timestamp("2026-08-13T10:02:00Z"),
            "13/08/2026 17:02:00",
        )
        self.assertEqual(
            client._format_timestamp("2026-08-13T10:02:00+00:00"),
            "13/08/2026 17:02:00",
        )

    def test_naive_response_is_left_alone(self):
        """We send local wall time, so a naive echo is already local."""
        self.force_offset(7)
        client = AttendanceHttpClient(
            "http://web/checkin", "http://web/checkout", post_func=FakePost(),
        )
        self.assertEqual(
            client._format_timestamp("2026-08-13T17:02:00"),
            "13/08/2026 17:02:00",
        )

    def test_response_with_local_offset_is_unchanged(self):
        self.force_offset(7)
        client = AttendanceHttpClient(
            "http://web/checkin", "http://web/checkout", post_func=FakePost(),
        )
        self.assertEqual(
            client._format_timestamp("2026-08-13T17:02:00+07:00"),
            "13/08/2026 17:02:00",
        )

    def test_invalid_offset_falls_back_to_system_timezone(self):
        self.force_offset("bay gio")
        self.assertIsNone(configured_timezone())
        self.assertIsNotNone(local_now().utcoffset())


class DuplicateWindowTests(QueueTestCase):
    """One outage may span several meetings; only a double-tap may collapse."""

    def enqueue_check_in(self, queue, occurred_at, outage_id=None):
        return queue.enqueue(
            event_type="check_in",
            user_id=23,
            user_name="Nguyen Quang Binh",
            image_jpeg=None,
            occurred_at=occurred_at,
            outage_id=outage_id,
        )

    def pending_check_ins(self, queue):
        rows = queue._connect().execute(
            "SELECT occurred_at FROM attendance_sync_events "
            "WHERE event_type = 'check_in' ORDER BY id"
        ).fetchall()
        return [str(row["occurred_at"]) for row in rows]

    def test_two_meetings_in_one_outage_both_survive(self):
        queue = self.open_queue()
        first = self.enqueue_check_in(queue, "2026-08-13T16:58:41.752821+07:00")
        second = self.enqueue_check_in(queue, "2026-08-13T17:23:36.012816+07:00")

        self.assertNotEqual(first.event_id, second.event_id)
        self.assertEqual(
            self.pending_check_ins(queue),
            [
                "2026-08-13T16:58:41.752821+07:00",
                "2026-08-13T17:23:36.012816+07:00",
            ],
        )

    def test_double_tap_is_collapsed(self):
        queue = self.open_queue()
        first = self.enqueue_check_in(queue, "2026-08-13T17:23:36.012816+07:00")
        second = self.enqueue_check_in(queue, "2026-08-13T17:23:39.400000+07:00")

        self.assertEqual(first.event_id, second.event_id)
        self.assertEqual(len(self.pending_check_ins(queue)), 1)

    def test_window_boundary_is_inclusive(self):
        queue = self.open_queue(duplicate_window_sec=10.0)
        self.enqueue_check_in(queue, "2026-08-13T17:23:30+07:00")
        self.enqueue_check_in(queue, "2026-08-13T17:23:40+07:00")
        self.assertEqual(len(self.pending_check_ins(queue)), 1)

        self.enqueue_check_in(queue, "2026-08-13T17:23:51+07:00")
        self.assertEqual(len(self.pending_check_ins(queue)), 2)

    def test_uncomparable_timestamps_keep_the_event(self):
        """A naive row next to an aware one must never cost a real record."""
        queue = self.open_queue()
        self.enqueue_check_in(queue, "2026-08-13T17:23:36")
        self.enqueue_check_in(queue, "2026-08-13T17:23:38+07:00")
        self.assertEqual(len(self.pending_check_ins(queue)), 2)

    def test_synced_event_never_blocks_a_new_one(self):
        queue = self.open_queue()
        first = self.enqueue_check_in(queue, "2026-08-13T17:23:36+07:00")
        queue.mark_synced(first.event_id)
        self.enqueue_check_in(queue, "2026-08-13T17:23:38+07:00")
        self.assertEqual(len(self.pending_check_ins(queue)), 2)

    def test_outage_counter_matches_stored_events(self):
        queue = self.open_queue()
        outage_id = queue.begin_outage("gaierror: getaddrinfo failed")
        self.enqueue_check_in(queue, "2026-08-13T16:58:41+07:00", outage_id)
        self.enqueue_check_in(queue, "2026-08-13T17:23:36+07:00", outage_id)

        # Outage được đóng dấu bằng giờ máy lúc chạy test, không phải giờ trong
        # các timestamp giả bên trên — lọc theo ngày cố định thì test chỉ đúng
        # vào đúng ngày 13/08/2026.
        outage = queue.list_outages()[0]
        self.assertEqual(outage["queued_events"], 2)
        self.assertEqual(len(self.pending_check_ins(queue)), 2)

    def test_both_meetings_reach_the_server_with_their_own_time(self):
        """End to end: the reported field scenario, replayed after recovery."""
        queue = self.open_queue()
        # Only the first tap reaches the network: the offline gate short-circuits
        # the second one, which is exactly why it must still be queued.
        post = FakePost(
            requests.ConnectionError("wifi down"),
            FakeResponse(),
            FakeResponse(),
        )
        client = AttendanceHttpClient(
            "http://web/in", "http://web/out", sync_queue=queue, post_func=post
        )
        with mock.patch(
            "attendance_client.utc_now_iso",
            side_effect=["2026-08-13T16:58:41+07:00", "2026-08-13T17:23:36+07:00"],
        ):
            client.check_in(user_id=23, user_name="Nguyen Quang Binh")
            client.check_in(user_id=23, user_name="Nguyen Quang Binh")

        worker = AttendanceSyncWorker(client=client, queue=queue, interval_sec=0.01)
        self.assertEqual(worker.sync_once()["synced"], 2)

        sent = []
        for _, kwargs in post.calls[-2:]:
            fields = dict((name, value[1]) for name, value in kwargs["files"])
            sent.append(fields["occurred_at"])
        # Each meeting keeps its own moment, sent as naive local wall time.
        self.assertEqual(sent, ["2026-08-13T16:58:41", "2026-08-13T17:23:36"])


class WireTimestampTests(QueueTestCase):
    """The API stores meeting times as naive local wall time, so attendance
    times must go on the wire the same way or the web renders them 7h early."""

    def setenv(self, **values):
        patcher = mock.patch.dict(os.environ, values)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, *responses):
        queue = self.open_queue()
        post = FakePost(*responses)
        client = AttendanceHttpClient(
            "http://web/in", "http://web/out", sync_queue=queue, post_func=post
        )
        return queue, post, client

    @staticmethod
    def multipart(kwargs):
        return dict((name, value[1]) for name, value in kwargs["files"])

    def test_check_in_sends_local_wall_time_without_offset(self):
        _, post, client = self.build(FakeResponse())
        with mock.patch(
            "attendance_client.utc_now_iso",
            return_value="2026-08-13T17:23:36.012816+07:00",
        ):
            client.check_in(user_id=23, user_name="B", image_jpeg=b"\xff\xd8")

        fields = self.multipart(post.calls[0][1])
        for name in ("occurred_at", "check_in_at", "timestamp", "client_time"):
            self.assertEqual(fields[name], "2026-08-13T17:23:36.012816")

    def test_check_out_sends_local_wall_time_without_offset(self):
        queue, post, client = self.build(FakeResponse(), FakeResponse())
        with mock.patch(
            "attendance_client.utc_now_iso",
            return_value="2026-08-13T17:23:36+07:00",
        ):
            client.check_in(user_id=23, user_name="B", image_jpeg=b"\xff\xd8")
        with mock.patch(
            "attendance_client.utc_now_iso",
            return_value="2026-08-13T17:24:14.416805+07:00",
        ):
            client.check_out(user_id=23, user_name="B")

        payload = post.calls[1][1]["json"]
        self.assertEqual(payload["occurred_at"], "2026-08-13T17:24:14.416805")
        self.assertEqual(payload["check_out_at"], "2026-08-13T17:24:14.416805")

    def test_utc_clock_still_sends_vietnamese_wall_time(self):
        """A board left on UTC must not send 10:23 just because it stamps 10:23."""
        self.setenv(APP_NATIVE_TZ_OFFSET_HOURS="7")
        _, post, client = self.build(FakeResponse())
        with mock.patch(
            "attendance_client.utc_now_iso",
            return_value="2026-08-13T10:23:36+00:00",
        ):
            client.check_in(user_id=23, user_name="B", image_jpeg=b"\xff\xd8")

        self.assertEqual(
            self.multipart(post.calls[0][1])["occurred_at"], "2026-08-13T17:23:36"
        )

    def test_queued_event_replays_its_own_moment_not_the_sync_moment(self):
        queue, post, client = self.build(
            requests.ConnectionError("wifi down"), FakeResponse()
        )
        with mock.patch(
            "attendance_client.utc_now_iso",
            return_value="2026-08-13T16:58:41.752821+07:00",
        ):
            client.check_in(user_id=23, user_name="B", image_jpeg=b"\xff\xd8")

        worker = AttendanceSyncWorker(client=client, queue=queue, interval_sec=0.01)
        self.assertEqual(worker.sync_once()["synced"], 1)
        self.assertEqual(
            self.multipart(post.calls[-1][1])["occurred_at"],
            "2026-08-13T16:58:41.752821",
        )

    def test_outbox_keeps_the_offset_so_no_information_is_lost(self):
        queue, post, client = self.build(FakeResponse())
        with mock.patch(
            "attendance_client.utc_now_iso",
            return_value="2026-08-13T17:23:36.012816+07:00",
        ):
            client.check_in(user_id=23, user_name="B", image_jpeg=b"\xff\xd8")

        stored = queue._connect().execute(
            "SELECT occurred_at FROM attendance_sync_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(str(stored["occurred_at"]), "2026-08-13T17:23:36.012816+07:00")

    def test_offset_can_be_restored_by_env_flag(self):
        self.setenv(APP_NATIVE_SEND_TZ_OFFSET="1")
        _, post, client = self.build(FakeResponse())
        with mock.patch(
            "attendance_client.utc_now_iso",
            return_value="2026-08-13T17:23:36+07:00",
        ):
            client.check_in(user_id=23, user_name="B", image_jpeg=b"\xff\xd8")

        self.assertEqual(
            self.multipart(post.calls[0][1])["occurred_at"], "2026-08-13T17:23:36+07:00"
        )

    def test_unparseable_stamp_is_sent_verbatim(self):
        self.assertEqual(wire_timestamp("khong phai ngay"), "khong phai ngay")
        self.assertIsNone(wire_timestamp(None))


if __name__ == "__main__":
    unittest.main()
