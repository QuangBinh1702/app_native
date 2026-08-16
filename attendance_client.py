"""HTTP check-in / check-out — multipart API (meetings check-in / check-out)."""

import os
import socket
import threading
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import requests

from attendance_sync import (
    AttendanceSyncEvent,
    AttendanceSyncQueue,
    AttendanceSyncWorker,
    is_transient_failure,
    to_local,
    utc_now_iso,
)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def wire_timestamp(iso_ts: str | None) -> str | None:
    """Put an attendance time on the same convention as the API's other datetimes.

    A meeting's ``start_time`` reaches this backend as naive local wall time —
    it is typed into the web form — and is echoed back unchanged, which is why
    the meeting header reads 17:23. An offset-aware check-in is instead
    normalised to UTC and then rendered raw, so the same 17:23 instant appeared
    as 10:23. Both fields are declared ``format: date-time``; the offset is the
    only difference, so dropping it lines attendance up with the rest of the
    system.

    The instant is preserved locally: the outbox keeps the offset-aware stamp,
    and only the value on the wire is converted. Set
    ``APP_NATIVE_SEND_TZ_OFFSET=1`` to go back to sending the offset once the
    backend normalises both fields the same way.
    """
    if not iso_ts:
        return iso_ts
    if os.environ.get("APP_NATIVE_SEND_TZ_OFFSET", "").strip().lower() in {"1", "true", "yes"}:
        return iso_ts
    try:
        parsed = datetime.fromisoformat(str(iso_ts))
    except (TypeError, ValueError):
        # Never drop an event over a stamp we cannot parse; send it verbatim.
        return iso_ts
    return to_local(parsed).replace(tzinfo=None).isoformat()


def probe_host(host: str, port: int, timeout_sec: float) -> tuple[bool, str]:
    """Resolve ``host`` with a hard wall-clock cap.

    ``requests``' ``timeout`` only starts counting once a socket exists, so it
    does not cover ``getaddrinfo``. On Windows a name lookup fails in
    milliseconds when the adapter is down, which is why the offline path feels
    instant there. On Linux (RK3588S) the glibc resolver keeps querying the
    nameservers still listed in ``/etc/resolv.conf`` — 5 s per attempt, two
    attempts, per server, for both A and AAAA — so a single check-in can block
    the caller for 20-40 s. ``getaddrinfo`` cannot be cancelled, so run it in a
    daemon thread and abandon it once the deadline passes.
    """
    outcome: dict[str, Any] = {}

    def resolve() -> None:
        try:
            socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            outcome["ok"] = True
        except Exception as exc:  # gaierror, OSError, ...
            outcome["ok"] = False
            outcome["error"] = f"{type(exc).__name__}: {exc}"

    worker = threading.Thread(target=resolve, name="attendance-dns-probe", daemon=True)
    worker.start()
    worker.join(timeout_sec)
    if worker.is_alive():
        return False, f"DNS quá hạn {timeout_sec:.1f}s khi phân giải {host}"
    if outcome.get("ok"):
        return True, ""
    return False, str(outcome.get("error") or f"Không phân giải được {host}")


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
        self.connect_timeout_sec = _env_float("APP_NATIVE_CONNECT_TIMEOUT_SEC", 5.0)
        self.dns_timeout_sec = _env_float("APP_NATIVE_DNS_TIMEOUT_SEC", 2.5)
        # While offline, skip the network entirely for this long so an
        # attendance tap stays instant instead of waiting on a dead resolver.
        self.offline_gate_sec = _env_float("APP_NATIVE_OFFLINE_GATE_SEC", 8.0)
        self.sync_queue = sync_queue
        self._post = post_func or requests.post
        # An injected post_func means there is no real socket behind the call
        # (tests, fakes), so the DNS pre-flight would only reject valid stubs.
        self._probe_enabled = post_func is None
        self._sync_worker: AttendanceSyncWorker | None = None

        self._net_lock = threading.RLock()
        self._online = True
        self._last_probe_at = 0.0
        self._last_offline_error = ""

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Sync status
    # ------------------------------------------------------------------
    def sync_status(self) -> dict[str, int]:
        if not self.sync_queue:
            return {"pending": 0, "failed": 0, "synced": 0, "permanent_failed": 0, "waiting": 0}
        return self.sync_queue.counts()

    def sync_report(self, scope: str = "day") -> dict[str, Any]:
        """Offline/sync summary scoped to today or to the current meeting."""
        empty = {
            "scope": scope,
            "key": "",
            "label": "",
            "outages": 0,
            "outages_open": 0,
            "offline_events": 0,
            "offline_synced": 0,
            "offline_waiting": 0,
            "offline_permanent_failed": 0,
            "online_events": 0,
            "total_events": 0,
            "online": self.is_online(),
        }
        if not self.sync_queue:
            return empty
        report = (
            self.sync_queue.session_report()
            if scope == "session"
            else self.sync_queue.day_report()
        )
        report["online"] = self.is_online()
        report["last_offline_error"] = self._last_offline_error
        return report

    def pending_events(self, limit: int = 200) -> list[AttendanceSyncEvent]:
        """Những lượt điểm danh chưa lên được web, mới nhất trước."""
        if not self.sync_queue:
            return []
        return self.sync_queue.list_problem_events(limit=limit)

    def synced_events(self, limit: int = 200) -> list[AttendanceSyncEvent]:
        """Những lượt điểm danh hôm nay đã lên web thành công."""
        if not self.sync_queue:
            return []
        return self.sync_queue.list_synced_events(limit=limit)

    def requeue_events(self, event_ids: list[str] | None = None) -> int:
        """Đưa bản ghi lỗi về hàng đợi; worker nền sẽ gửi ở lượt kế tiếp."""
        if not self.sync_queue:
            return 0
        return self.sync_queue.requeue(event_ids)

    def is_online(self) -> bool:
        with self._net_lock:
            return self._online

    # ------------------------------------------------------------------
    # Connectivity gate
    # ------------------------------------------------------------------
    def _note_online(self) -> None:
        with self._net_lock:
            was_offline = not self._online
            self._online = True
            self._last_probe_at = time.monotonic()
            self._last_offline_error = ""
        if was_offline and self.sync_queue:
            try:
                self.sync_queue.end_outage()
            except Exception as exc:
                print(f"[AttendanceSync] Không đóng được lượt mất mạng: {exc}")

    def _note_offline(self, error: str) -> str | None:
        with self._net_lock:
            self._online = False
            self._last_probe_at = time.monotonic()
            self._last_offline_error = str(error)[:300]
        if not self.sync_queue:
            return None
        try:
            return self.sync_queue.begin_outage(error)
        except Exception as exc:
            print(f"[AttendanceSync] Không ghi được lượt mất mạng: {exc}")
            return None

    def _gate_blocks_network(self) -> bool:
        """True when a recent probe failed and the backoff has not expired."""
        with self._net_lock:
            if self._online:
                return False
            return (time.monotonic() - self._last_probe_at) < self.offline_gate_sec

    def _preflight(self, url: str, *, force: bool) -> tuple[bool, str]:
        if not force and self._gate_blocks_network():
            with self._net_lock:
                return False, self._last_offline_error or "Đang mất kết nối mạng"
        if not self._probe_enabled:
            return True, ""
        parts = urlsplit(url)
        host = parts.hostname
        if not host:
            return True, ""  # Malformed URL: let requests produce the real error.
        port = parts.port or (443 if parts.scheme == "https" else 80)
        ok, error = probe_host(host, port, self.dns_timeout_sec)
        if not ok:
            return False, error
        return True, ""

    def _offline_result(self, message: str) -> dict[str, Any]:
        return {
            "success": False,
            "message": message,
            "status_code": None,
            "body": None,
            "network_down": True,
        }

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    def _format_timestamp(self, ts_str: Any) -> str:
        if not isinstance(ts_str, str) or not ts_str:
            return str(ts_str)
        try:
            from datetime import datetime
            # Handling ISO format like 2026-05-16T04:38:15.185298
            dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            # The server may echo the time back as UTC ("...Z" / "+00:00").
            # Printing it verbatim showed a morning hour for an evening
            # check-in, so convert into the app's timezone first.
            return to_local(dt).strftime("%d/%m/%Y %H:%M:%S")
        except Exception:
            return ts_str

    def _timeout(self) -> tuple[float, float]:
        return (self.connect_timeout_sec, self.timeout_sec)

    def _post_multipart(
        self,
        url: str,
        *,
        user_id: int,
        image_jpeg: bytes | None,
        image_filename: str = "frame.jpg",
        occurred_at: str | None = None,
        client_event_id: str | None = None,
        force_network: bool = False,
    ) -> dict[str, Any]:
        reachable, probe_error = self._preflight(url, force=force_network)
        if not reachable:
            self._note_offline(probe_error)
            return self._offline_result(probe_error)

        parts: list[tuple[str, Any]] = [
            ("user_ids", (None, str(int(user_id)))),
        ]
        if occurred_at:
            wire = wire_timestamp(occurred_at)
            for field_name in (
                "occurred_at",
                "check_in_at",
                "checkin_at",
                "check_in_time",
                "checkin_time",
                "timestamp",
                "client_time",
            ):
                parts.append((field_name, (None, wire)))
        if client_event_id:
            for field_name in ("client_event_id", "event_id", "idempotency_key"):
                parts.append((field_name, (None, client_event_id)))
        if image_jpeg:
            parts.append(
                ("image", (image_filename, image_jpeg, "image/jpeg")),
            )
        try:
            r = self._post(url, files=parts, timeout=self._timeout())
        except requests.RequestException as e:
            self._note_offline(f"{type(e).__name__}: {e}")
            return {
                "success": False,
                "message": str(e),
                "status_code": None,
                "body": None,
                "network_down": True,
            }
        except Exception as e:
            # socket.gaierror / OSError can still escape urllib3 on Linux.
            self._note_offline(f"{type(e).__name__}: {e}")
            return {
                "success": False,
                "message": f"{type(e).__name__}: {e}",
                "status_code": None,
                "body": None,
                "network_down": True,
            }

        self._note_online()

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

        outage_id = self.sync_queue.current_outage_id()
        if outage_id is None:
            outage_id = self._note_offline(failed_result.get("message") or "Mất kết nối")

        try:
            event = self.sync_queue.enqueue(
                event_type=event_type,
                user_id=user_id,
                user_name=user_name,
                image_jpeg=image_jpeg,
                occurred_at=occurred_at,
                event_id=client_event_id,
                outage_id=outage_id,
            )
        except Exception as exc:
            # A failure here means the local outbox itself is unusable (most
            # often a root-owned SQLite file after one `sudo python main.py`
            # run). Surface it instead of letting it kill the Qt slot.
            return {
                "success": False,
                "message": (
                    "Mất mạng VÀ không ghi được hàng đợi offline.\n"
                    f"{type(exc).__name__}: {exc}\n"
                    f"Kiểm tra quyền ghi: {self.sync_queue.db_path}"
                ),
                "status_code": None,
                "queue_broken": True,
            }

        action = "check-in" if event_type == "check_in" else "check-out"
        return {
            "success": True,
            "offline": True,
            "queued": True,
            "event_id": event.event_id,
            "outage_id": outage_id,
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
            try:
                self.sync_queue.record_synced(
                    event_type="check_in",
                    user_id=user_id,
                    user_name=user_name,
                    image_jpeg=image_jpeg,
                    occurred_at=occurred_at,
                    event_id=client_event_id,
                )
            except Exception as exc:
                print(f"[AttendanceSync] Không ghi được lịch sử check-in: {exc}")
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
            try:
                self.sync_queue.record_synced(
                    event_type="check_out",
                    user_id=user_id,
                    user_name=user_name,
                    image_jpeg=image_jpeg,
                    occurred_at=occurred_at,
                    event_id=client_event_id,
                )
            except Exception as exc:
                print(f"[AttendanceSync] Không ghi được lịch sử check-out: {exc}")
        return result

    def _check_out_direct(
        self,
        *,
        user_id: int,
        user_name: str,
        image_jpeg: bytes | None = None,
        occurred_at: str | None = None,
        client_event_id: str | None = None,
        force_network: bool = False,
    ) -> dict[str, Any]:
        _ = user_name
        _ = image_jpeg
        if not self.checkout_url:
            return {
                "success": False,
                "message": "APP_NATIVE_CHECKOUT_URL chưa cấu hình",
            }

        reachable, probe_error = self._preflight(self.checkout_url, force=force_network)
        if not reachable:
            self._note_offline(probe_error)
            return self._offline_result(probe_error)

        try:
            payload = {"user_id": int(user_id)}
            if occurred_at:
                wire = wire_timestamp(occurred_at)
                payload.update(
                    {
                        "occurred_at": wire,
                        "check_out_at": wire,
                        "checkout_at": wire,
                        "check_out_time": wire,
                        "checkout_time": wire,
                        "timestamp": wire,
                        "client_time": wire,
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
                timeout=self._timeout(),
            )
        except requests.RequestException as e:
            self._note_offline(f"{type(e).__name__}: {e}")
            return {
                "success": False,
                "message": str(e),
                "status_code": None,
                "body": None,
                "network_down": True,
            }
        except Exception as e:
            self._note_offline(f"{type(e).__name__}: {e}")
            return {
                "success": False,
                "message": f"{type(e).__name__}: {e}",
                "status_code": None,
                "body": None,
                "network_down": True,
            }

        self._note_online()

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
        """Send one queued event without re-queueing on failure.

        Always forces the network probe: the background worker is what detects
        that Wi-Fi is back, so it must not be short-circuited by the gate.
        """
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
                force_network=True,
            )
        if event.event_type == "check_out":
            return self._check_out_direct(
                user_id=event.user_id,
                user_name=event.user_name,
                image_jpeg=event.image_jpeg,
                occurred_at=event.occurred_at,
                client_event_id=event.event_id,
                force_network=True,
            )
        return {
            "success": False,
            "message": f"Unsupported queued event type: {event.event_type}",
            "status_code": 400,
        }
