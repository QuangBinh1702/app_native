import threading
import requests
import sseclient
import time

class CapacityClient:
    """Quản lý việc lấy trạng thái capacity từ Backend."""

    def __init__(self, base_url: str, token: str, poll_interval: int = 300):
        self.base_url = base_url.rstrip('/')
        self.headers = {}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        self._status = "SAFE"
        self._callbacks = []
        self.poll_interval = poll_interval

    def get_current_status(self) -> dict:
        """Fetch trực tiếp capacity hiện tại."""
        try:
            resp = requests.get(
                f"{self.base_url}/meetings/capacity/status",
                headers=self.headers,
                timeout=5,
            )
            resp.raise_for_status()
            # Assuming backend returns { "data": { "status": "SAFE", ... } }
            body = resp.json()
            data = body.get("data", {})
            self._status = data.get("status", "SAFE")
            return data
        except Exception as e:
            print(f"[CapacityClient] Error fetching status: {e}")
            return {"status": "SAFE", "current_count": 0, "future_count": 0, "max_capacity": 20}

    def subscribe_sse(self):
        """
        Subscribe SSE stream check-in/out events.
        Mỗi khi có event → re-fetch capacity → notify callbacks.
        Chạy trong background thread.
        """
        def _listen():
            while True:
                try:
                    print("[CapacityClient] Connecting to SSE stream...")
                    resp = requests.get(
                        f"{self.base_url}/meetings/events/stream",
                        headers=self.headers,
                        stream=True,
                        timeout=300, # prevent hanging indefinitely
                    )
                    resp.raise_for_status()
                    client = sseclient.SSEClient(resp)
                    for event in client.events():
                        # Có check-in/out mới → cập nhật capacity
                        print(f"[CapacityClient] Received event: {event.event}")
                        data = self.get_current_status()
                        for cb in self._callbacks:
                            try:
                                cb(data)
                            except Exception as e:
                                print(f"[CapacityClient] Callback error: {e}")
                except Exception as e:
                    print(f"[CapacityClient] SSE Error: {e}. Reconnecting in 5s...")
                    time.sleep(5)

        thread = threading.Thread(target=_listen, daemon=True)
        thread.start()

    def on_capacity_change(self, callback):
        """Đăng ký callback nhận trạng thái mới."""
        if callback not in self._callbacks:
            self._callbacks.append(callback)

    def trigger_initial_fetch(self):
        """Fetch initial capacity state."""
        data = self.get_current_status()
        for cb in self._callbacks:
            try:
                cb(data)
            except Exception as e:
                print(f"[CapacityClient] Initial callback error: {e}")
