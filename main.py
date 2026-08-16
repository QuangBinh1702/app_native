"""Desktop entry: Chroma + PySide6 UI (project root = thư mục app_native)."""

import os
import sys

# Qt must select its input-method plugin before QApplication is created.
# Preserve a user's explicit Fcitx/other input-method configuration.
if sys.platform.startswith("linux"):
    os.environ.setdefault("QT_IM_MODULE", "ibus")
    os.environ.setdefault("XMODIFIERS", "@im=ibus")

from attendance_client import AttendanceHttpClient
from attendance_sync import AttendanceSyncQueue, local_now
from embedding_store import EmbeddingStore
from env import NativeAppConfig
from face_controller import FaceController

# Load ONNX Runtime through FaceController before Qt/PySide loads its native
# DLLs. On Windows, loading PySide first prevents ONNX Runtime from
# initializing its native extension.
from PySide6.QtWidgets import QApplication, QMessageBox
from ui.main_window import MainWindow


def _warn_if_timezone_looks_wrong() -> None:
    """A UTC clock makes every attendance record land hours off."""
    now = local_now()
    offset = now.utcoffset()
    print(f"Local time: {now.isoformat()}")
    if offset is not None and offset.total_seconds() == 0:
        print(
            "CẢNH BÁO: múi giờ đang là UTC+00:00. Giờ điểm danh sẽ lệch so với\n"
            "         giờ Việt Nam (17:02 sẽ được ghi thành 10:02).\n"
            "         Sửa: sudo timedatectl set-timezone Asia/Ho_Chi_Minh\n"
            "         Hoặc đặt APP_NATIVE_TZ_OFFSET_HOURS=7 trong .env",
            file=sys.stderr,
        )
    if now.year < 2024:
        print(
            f"CẢNH BÁO: đồng hồ hệ thống sai ({now.year}). RK3588S không có pin RTC;\n"
            "         chạy `sudo hwclock -w` sau khi máy đã đồng bộ NTP.",
            file=sys.stderr,
        )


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
    _warn_if_timezone_looks_wrong()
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
    # Mở ở kích thước lớn nhất của màn hình đang cắm, không phải 1200x800 cố định.
    win.show_scaled_to_screen()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
