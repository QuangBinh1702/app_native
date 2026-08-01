"""Desktop entry: Chroma + PySide6 UI (project root = thư mục app_native)."""

import os
import sys

# Qt must select its input-method plugin before QApplication is created.
# Preserve a user's explicit Fcitx/other input-method configuration.
if sys.platform.startswith("linux"):
    os.environ.setdefault("QT_IM_MODULE", "ibus")
    os.environ.setdefault("XMODIFIERS", "@im=ibus")

from attendance_client import AttendanceHttpClient
from attendance_sync import AttendanceSyncQueue
from embedding_store import EmbeddingStore
from env import NativeAppConfig
from face_controller import FaceController

# Load ONNX Runtime through FaceController before Qt/PySide loads its native
# DLLs. On Windows, loading PySide first prevents ONNX Runtime from
# initializing its native extension.
from PySide6.QtWidgets import QApplication, QMessageBox
from ui.main_window import MainWindow


def main() -> int:

    print("Starting HR Robot — Native Attendance (Chroma)...")
    cfg = NativeAppConfig()

    store = EmbeddingStore(
        host=cfg.chroma_host,
        port=cfg.chroma_port,
        collection_name=cfg.chroma_collection,
    )
    print(
        f"Using Chroma at {cfg.chroma_http_base}, collection '{cfg.chroma_collection}'"
    )
    sync_queue = AttendanceSyncQueue()
    attendance = AttendanceHttpClient(
        cfg.checkin_url,
        cfg.checkout_url,
        sync_queue=sync_queue,
    )
    attendance.start_sync_worker(interval_sec=cfg.sync_interval_sec)
    try:
        controller = FaceController(cfg, store, attendance)
    except Exception as exc:
        attendance.close()
        print(exc, file=sys.stderr)
        app = QApplication(sys.argv)
        QMessageBox.critical(None, "Khởi tạo", str(exc))
        return 1

    controller.start_preview()
    print("Camera preview started.")

    app = QApplication(sys.argv)
    win = MainWindow(controller)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
