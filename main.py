"""Desktop entry: Chroma + PySide6 UI (project root = thư mục app_native)."""

import sys
from PySide6.QtWidgets import QApplication, QMessageBox
from attendance_client import AttendanceHttpClient
from embedding_store import EmbeddingStore
from env import NativeAppConfig
from face_controller import FaceController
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
    attendance = AttendanceHttpClient(
        checkin_url=cfg.checkin_url,
        checkout_url=cfg.checkout_url,
        base_url=cfg.api_base_url,
        token=cfg.api_token
    )
    try:
        controller = FaceController(cfg, store, attendance)
    except Exception as exc:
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
