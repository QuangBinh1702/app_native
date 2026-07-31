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

    def __init__(self) -> None:
        # Read .env at application start; class-level values silently ignored it.
        self.chroma_host = os.environ.get("CHROMA_HOST", "127.0.0.1").strip()
        self.chroma_port = int(os.environ.get("CHROMA_PORT", "8000"))

        self.ai_backend = (os.environ.get("APP_NATIVE_AI_BACKEND") or "auto").strip().lower()
        if self.ai_backend not in {"auto", "onnx", "rknn"}:
            raise ValueError("APP_NATIVE_AI_BACKEND must be auto, onnx, or rknn")

        self.recognizer = (
            os.environ.get("APP_NATIVE_RECOGNIZER") or RECOGNIZER_TYPE
        ).strip().lower()
        if self.recognizer not in {"arcface", "ghostface"}:
            raise ValueError("APP_NATIVE_RECOGNIZER must be arcface or ghostface")

        # ArcFace and GhostFace embeddings are incompatible vector spaces.
        # The former generic collection is deliberately not the default.
        default_collection = f"face_embeddings_{self.recognizer}_cosine"
        self.chroma_collection = (
            os.environ.get("CHROMA_COLLECTION") or default_collection
        ).strip()
        if not self.chroma_collection:
            raise ValueError("CHROMA_COLLECTION must not be empty")

        self.checkin_url = (os.environ.get("APP_NATIVE_CHECKIN_URL") or "").strip()
        self.checkout_url = (os.environ.get("APP_NATIVE_CHECKOUT_URL") or "").strip()
        self.sync_interval_sec = float(os.environ.get("APP_NATIVE_SYNC_INTERVAL_SEC", "10.0"))

        self.match_max_distance = float(RECOGNITION_THRESHOLD)
        self.duplicate_max_distance = float(REGISTRATION_DUPLICATE_THRESHOLD)

    @property
    def chroma_http_base(self) -> str:
        return f"http://{self.chroma_host}:{self.chroma_port}"

    def attendance_urls_ok(self) -> bool:
        return bool(self.checkin_url and self.checkout_url)
