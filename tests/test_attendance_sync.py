import tempfile
import unittest
from pathlib import Path

import requests

from attendance_client import AttendanceHttpClient
from attendance_sync import AttendanceSyncQueue, AttendanceSyncWorker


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


class AttendanceSyncTests(unittest.TestCase):
    def make_queue(self, tmpdir, now_fn=None):
        if now_fn is None:
            return AttendanceSyncQueue(Path(tmpdir) / "sync.sqlite3")
        return AttendanceSyncQueue(Path(tmpdir) / "sync.sqlite3", now_fn=now_fn)

    def test_online_checkin_success_does_not_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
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
        with tempfile.TemporaryDirectory() as tmp:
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
        with tempfile.TemporaryDirectory() as tmp:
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
            self.assertEqual(checkin_fields["occurred_at"], queue.get_event(checked_in["event_id"]).occurred_at)
            self.assertEqual(checkin_fields["check_in_at"], queue.get_event(checked_in["event_id"]).occurred_at)
            self.assertEqual(checkin_fields["client_event_id"], checked_in["event_id"])

            checkout_payload = online_post.calls[1][1]["json"]
            self.assertEqual(checkout_payload["user_id"], 9)
            self.assertEqual(checkout_payload["occurred_at"], event.occurred_at)
            self.assertEqual(checkout_payload["check_out_at"], event.occurred_at)
            self.assertEqual(checkout_payload["client_event_id"], queued["event_id"])

    def test_checkout_before_checkin_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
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
        with tempfile.TemporaryDirectory() as tmp:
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
        with tempfile.TemporaryDirectory() as tmp:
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
            self.assertEqual(updated.retry_count, 1)
            self.assertIn("still offline", updated.last_error)


if __name__ == "__main__":
    unittest.main()
