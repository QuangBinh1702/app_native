"""Desktop entry: Chroma + PySide6 UI (project root = thư mục app_native)."""

import os
import sys


def _prep_qt_plugins() -> None:
    """OpenCV may set QT_PLUGIN_PATH to its bundled Qt; force PySide6 xcb/minimal plugins."""
    os.environ.pop("QT_PLUGIN_PATH", None)
    try:
        import PySide6

        plat = os.path.join(
            os.path.dirname(PySide6.__file__), "Qt", "plugins", "platforms"
        )
        if os.path.isdir(plat):
            os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = plat
    except Exception:
        pass


_prep_qt_plugins()

from PySide6.QtWidgets import QApplication, QMessageBox
from attendance_client import AttendanceHttpClient
from embedding_store import EmbeddingStore
from env import NativeAppConfig
from face_controller import FaceController
from ui.main_window import MainWindow

_prep_qt_plugins()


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
    attendance = AttendanceHttpClient(cfg.checkin_url, cfg.checkout_url)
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
