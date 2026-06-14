"""HTTP check-in / check-out — multipart API (meetings check-in / check-out)."""

from typing import Any

import requests


class AttendanceHttpClient:
    """POST multipart: ``user_ids`` (string) + optional ``image`` (JPEG bytes)."""

    def __init__(self, checkin_url: str, checkout_url: str, timeout_sec: float = 30.0, base_url: str = "", token: str = ""):
        self.checkin_url = (checkin_url or "").strip()
        self.checkout_url = (checkout_url or "").strip()
        self.base_url = (base_url or "").strip().rstrip('/')
        self.token = (token or "").strip()
        self.timeout_sec = timeout_sec

    def urls_configured(self) -> bool:
        return bool(self.checkin_url and self.checkout_url)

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
    ) -> dict[str, Any]:
        parts: list[tuple[str, Any]] = [
            ("user_ids", (None, str(int(user_id)))),
        ]
        if image_jpeg:
            parts.append(
                ("image", (image_filename, image_jpeg, "image/jpeg")),
            )
        try:
            r = requests.post(url, files=parts, timeout=self.timeout_sec)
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
        return self._post_multipart(
            self.checkin_url,
            user_id=user_id,
            image_jpeg=image_jpeg,
            image_filename="checkin.jpg",
        )

    def check_out(
        self,
        *,
        user_id: int,
        user_name: str,
        image_jpeg: bytes | None = None,
    ) -> dict[str, Any]:
        _ = user_name
        _ = image_jpeg  # JSON API only wants user_id
        if not self.checkout_url:
            return {
                "success": False,
                "message": "APP_NATIVE_CHECKOUT_URL chưa cấu hình",
            }

        try:
            r = requests.post(
                self.checkout_url,
                json={"user_id": int(user_id)},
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

    def create_violation(self, user_id: int, reason: str, violation_type: str) -> dict[str, Any]:
        if not self.base_url:
            return {"success": False, "message": "APP_NATIVE_BASE_URL chưa cấu hình"}
            
        url = f"{self.base_url}/violations"
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
            
        payload = {
            "user_id": int(user_id),
            "reason": reason,
            "violation_type": violation_type,
        }
        
        try:
            r = requests.post(
                url,
                json=payload,
                headers=headers,
                timeout=self.timeout_sec,
            )
            body = r.json() if r.text else {}
            if r.ok:
                return {"success": True, "message": "Tạo vi phạm thành công", "data": body.get("data")}
            return {"success": False, "message": body.get("message") or f"HTTP {r.status_code}"}
        except Exception as e:
            return {"success": False, "message": str(e)}
