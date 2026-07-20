"""HTTP check-in / check-out — multipart API (meetings check-in / check-out)."""

from typing import Any
from uuid import uuid4

import requests

from attendance_sync import (
    AttendanceSyncEvent,
    AttendanceSyncQueue,
    AttendanceSyncWorker,
    is_transient_failure,
    utc_now_iso,
)


class AttendanceHttpClient:
    """POST multipart: ``user_ids`` (string) + optional ``image`` (JPEG bytes)."""

    def __init__(
        self,
        checkin_url: str,
        checkout_url: str,
        timeout_sec: float = 30.0,
        *,
        sync_queue: AttendanceSyncQueue | None = None,
        post_func: Any = None,
    ):
        self.checkin_url = (checkin_url or "").strip()
        self.checkout_url = (checkout_url or "").strip()
        self.timeout_sec = timeout_sec
        self.sync_queue = sync_queue
        self._post = post_func or requests.post
        self._sync_worker: AttendanceSyncWorker | None = None

    def urls_configured(self) -> bool:
        return bool(self.checkin_url and self.checkout_url)

    def start_sync_worker(self, interval_sec: float = 10.0) -> None:
        if not self.sync_queue or not self.urls_configured():
            return
        if self._sync_worker is None:
            self._sync_worker = AttendanceSyncWorker(
                client=self,
                queue=self.sync_queue,
                interval_sec=interval_sec,
            )
        self._sync_worker.start()

    def stop_sync_worker(self) -> None:
        if self._sync_worker is not None:
            self._sync_worker.stop()

    def close(self) -> None:
        self.stop_sync_worker()

    def sync_status(self) -> dict[str, int]:
        if not self.sync_queue:
            return {"pending": 0, "failed": 0, "synced": 0, "permanent_failed": 0, "waiting": 0}
        return self.sync_queue.counts()

    def _format_timestamp(self, ts_str: Any) -> str:
        if not isinstance(ts_str, str) or not ts_str:
            return str(ts_str)
        try:
            from datetime import datetime
            # Handling ISO format like 2026-05-16T04:38:15.185298
            dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            return dt.strftime("%d/%m/%Y %H:%M:%S")
        except Exception:
            return ts_str

    def _post_multipart(
        self,
        url: str,
        *,
        user_id: int,
        image_jpeg: bytes | None,
        image_filename: str = "frame.jpg",
        occurred_at: str | None = None,
        client_event_id: str | None = None,
    ) -> dict[str, Any]:
        parts: list[tuple[str, Any]] = [
            ("user_ids", (None, str(int(user_id)))),
        ]
        if occurred_at:
            for field_name in (
                "occurred_at",
                "check_in_at",
                "checkin_at",
                "check_in_time",
                "checkin_time",
                "timestamp",
                "client_time",
            ):
                parts.append((field_name, (None, occurred_at)))
        if client_event_id:
            for field_name in ("client_event_id", "event_id", "idempotency_key"):
                parts.append((field_name, (None, client_event_id)))
        if image_jpeg:
            parts.append(
                ("image", (image_filename, image_jpeg, "image/jpeg")),
            )
        try:
            r = self._post(url, files=parts, timeout=self.timeout_sec)
        except requests.RequestException as e:
            return {
                "success": False,
                "message": str(e),
                "status_code": None,
                "body": None,
            }

        try:
            body: dict[str, Any] = r.json() if r.text else {}
        except Exception:
            return {
                "success": False,
                "message": (r.text[:500] if r.text else r.reason) or str(r.status_code),
                "status_code": r.status_code,
                "body": None,
            }

        api_ok = bool(body.get("is_success"))
        msg = str(body.get("message") or "")
        data = body.get("data")

        if r.ok and api_ok:
            out_msg = msg or "OK"
            if isinstance(data, list) and data:
                row = data[0]
                if isinstance(row, dict):
                    ts = row.get("check_in_at") or row.get("check_out_at")
                    if ts:
                        formatted_ts = self._format_timestamp(ts)
                        out_msg = f"{out_msg}\nThời gian: {formatted_ts}"
                    elif row.get("status"):
                        out_msg = f"{out_msg}\nTrạng thái: {row.get('status')}"
            return {
                "success": True,
                "message": out_msg,
                "status_code": r.status_code,
                "api_status_code": body.get("status_code"),
                "data": data,
                "body": body,
            }

        err_msg = msg or body.get("detail") or r.reason or f"HTTP {r.status_code}"
        return {
            "success": False,
            "message": str(err_msg),
            "status_code": r.status_code,
            "api_status_code": body.get("status_code"),
            "data": data,
            "body": body,
        }

    def _queue_after_transient_failure(
        self,
        *,
        event_type: str,
        user_id: int,
        user_name: str,
        image_jpeg: bytes | None,
        failed_result: dict[str, Any],
        occurred_at: str,
        client_event_id: str,
    ) -> dict[str, Any]:
        if not self.sync_queue or not is_transient_failure(failed_result):
            return failed_result

        event = self.sync_queue.enqueue(
            event_type=event_type,
            user_id=user_id,
            user_name=user_name,
            image_jpeg=image_jpeg,
            occurred_at=occurred_at,
            event_id=client_event_id,
        )
        action = "check-in" if event_type == "check_in" else "check-out"
        return {
            "success": True,
            "offline": True,
            "queued": True,
            "event_id": event.event_id,
            "message": (
                f"Đã ghi nhận {action} offline.\n"
                "Bản ghi đã được lưu an toàn trên máy.\n"
                "Hệ thống sẽ tự đồng bộ lên web khi có mạng trở lại."
            ),
            "original_error": failed_result.get("message"),
            "status_code": failed_result.get("status_code"),
        }

    def check_in(
        self,
        *,
        user_id: int,
        user_name: str,
        image_jpeg: bytes | None = None,
    ) -> dict[str, Any]:
        _ = user_name
        if not self.checkin_url:
            return {"success": False, "message": "APP_NATIVE_CHECKIN_URL chưa cấu hình"}
        occurred_at = utc_now_iso()
        client_event_id = str(uuid4())
        result = self._post_multipart(
            self.checkin_url,
            user_id=user_id,
            image_jpeg=image_jpeg,
            image_filename="checkin.jpg",
            occurred_at=occurred_at,
            client_event_id=client_event_id,
        )
        if not result.get("success"):
            return self._queue_after_transient_failure(
                event_type="check_in",
                user_id=user_id,
                user_name=user_name,
                image_jpeg=image_jpeg,
                failed_result=result,
                occurred_at=occurred_at,
                client_event_id=client_event_id,
            )
        if self.sync_queue:
            self.sync_queue.record_synced(
                event_type="check_in",
                user_id=user_id,
                user_name=user_name,
                image_jpeg=image_jpeg,
                occurred_at=occurred_at,
                event_id=client_event_id,
            )
        return result

    def check_out(
        self,
        *,
        user_id: int,
        user_name: str,
        image_jpeg: bytes | None = None,
    ) -> dict[str, Any]:
        if self.sync_queue and not self.sync_queue.has_open_session(user_id):
            return {
                "success": False,
                "message": "Chưa có check-in hợp lệ cho người này. Vui lòng check-in trước khi check-out.",
                "status_code": None,
                "body": None,
            }
        occurred_at = utc_now_iso()
        client_event_id = str(uuid4())
        result = self._check_out_direct(
            user_id=user_id,
            user_name=user_name,
            image_jpeg=image_jpeg,
            occurred_at=occurred_at,
            client_event_id=client_event_id,
        )
        if not result.get("success"):
            return self._queue_after_transient_failure(
                event_type="check_out",
                user_id=user_id,
                user_name=user_name,
                image_jpeg=image_jpeg,
                failed_result=result,
                occurred_at=occurred_at,
                client_event_id=client_event_id,
            )
        if self.sync_queue:
            self.sync_queue.record_synced(
                event_type="check_out",
                user_id=user_id,
                user_name=user_name,
                image_jpeg=image_jpeg,
                occurred_at=occurred_at,
                event_id=client_event_id,
            )
        return result

    def _check_out_direct(
        self,
        *,
        user_id: int,
        user_name: str,
        image_jpeg: bytes | None = None,
        occurred_at: str | None = None,
        client_event_id: str | None = None,
    ) -> dict[str, Any]:
        _ = user_name
        _ = image_jpeg
        if not self.checkout_url:
            return {
                "success": False,
                "message": "APP_NATIVE_CHECKOUT_URL chưa cấu hình",
            }

        try:
            payload = {"user_id": int(user_id)}
            if occurred_at:
                payload.update(
                    {
                        "occurred_at": occurred_at,
                        "check_out_at": occurred_at,
                        "checkout_at": occurred_at,
                        "check_out_time": occurred_at,
                        "checkout_time": occurred_at,
                        "timestamp": occurred_at,
                        "client_time": occurred_at,
                    }
                )
            if client_event_id:
                payload.update(
                    {
                        "client_event_id": client_event_id,
                        "event_id": client_event_id,
                        "idempotency_key": client_event_id,
                    }
                )
            r = self._post(
                self.checkout_url,
                json=payload,
                timeout=self.timeout_sec,
            )
        except requests.RequestException as e:
            return {
                "success": False,
                "message": str(e),
                "status_code": None,
                "body": None,
            }

        try:
            body: dict[str, Any] = r.json() if r.text else {}
        except Exception:
            return {
                "success": False,
                "message": (r.text[:500] if r.text else r.reason) or str(r.status_code),
                "status_code": r.status_code,
                "body": None,
            }

        api_ok = bool(body.get("is_success"))
        msg = str(body.get("message") or "")
        data = body.get("data")

        if r.ok and api_ok:
            out_msg = msg or "Check-out thành công"
            if isinstance(data, list) and data:
                row = data[0]
                if isinstance(row, dict):
                    ts = row.get("check_out_at") or row.get("check_in_at")
                    if ts:
                        formatted_ts = self._format_timestamp(ts)
                        out_msg = f"{out_msg}\nThời gian: {formatted_ts}"
            return {
                "success": True,
                "message": out_msg,
                "status_code": r.status_code,
                "body": body,
            }

        err_msg = msg or body.get("detail") or r.reason or f"HTTP {r.status_code}"
        return {
            "success": False,
            "message": str(err_msg),
            "status_code": r.status_code,
            "body": body,
        }

    def send_queued_event(self, event: AttendanceSyncEvent) -> dict[str, Any]:
        """Send one queued event without re-queueing on failure."""
        if event.event_type == "check_in":
            if not self.checkin_url:
                return {"success": False, "message": "APP_NATIVE_CHECKIN_URL chưa cấu hình"}
            return self._post_multipart(
                self.checkin_url,
                user_id=event.user_id,
                image_jpeg=event.image_jpeg,
                image_filename="checkin.jpg",
                occurred_at=event.occurred_at,
                client_event_id=event.event_id,
            )
        if event.event_type == "check_out":
            return self._check_out_direct(
                user_id=event.user_id,
                user_name=event.user_name,
                image_jpeg=event.image_jpeg,
                occurred_at=event.occurred_at,
                client_event_id=event.event_id,
            )
        return {
            "success": False,
            "message": f"Unsupported queued event type: {event.event_type}",
            "status_code": 400,
        }
