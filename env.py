"""Ứng dụng desktop: biến môi trường (tách khỏi config.settings của vision stack)."""

import os

from dotenv import load_dotenv

from config.settings import (
    RECOGNITION_THRESHOLD,
    REGISTRATION_DUPLICATE_THRESHOLD,
    RECOGNIZER_TYPE
)

load_dotenv(".env", override=False)


class NativeAppConfig:
    """Cấu hình runtime cho client native (Chroma + HTTP)."""

    chroma_host: str = os.environ.get("CHROMA_HOST", "127.0.0.1")
    chroma_port: int = int(os.environ.get("CHROMA_PORT", "8000"))
    chroma_collection: str = os.environ.get(
        "CHROMA_COLLECTION", "face_embeddings_native"
    )

    checkin_url: str = (os.environ.get("APP_NATIVE_CHECKIN_URL") or "").strip()
    checkout_url: str = (os.environ.get("APP_NATIVE_CHECKOUT_URL") or "").strip()

    capacity_max: int = int(os.environ.get("CAPACITY_MAX", "20"))
    capacity_poll_interval: int = int(os.environ.get("CAPACITY_POLL_INTERVAL", "300"))

    ai_backend: str = "auto"
    recognizer: str = RECOGNIZER_TYPE

    match_max_distance: float = RECOGNITION_THRESHOLD
    duplicate_max_distance: float = REGISTRATION_DUPLICATE_THRESHOLD

    @property
    def chroma_http_base(self) -> str:
        return f"http://{self.chroma_host}:{self.chroma_port}"

    @property
    def api_base_url(self) -> str:
        if self.checkin_url and "/meetings/check-in" in self.checkin_url:
            return self.checkin_url.split("/meetings/check-in")[0]
        return "http://localhost:8000/api/v1"

    @property
    def api_token(self) -> str:
        return ""

    def attendance_urls_ok(self) -> bool:
        return bool(self.checkin_url and self.checkout_url)
