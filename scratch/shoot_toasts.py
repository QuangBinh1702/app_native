"""Chụp ảnh minh chứng cho bộ toast mới (ui/toast.py).

Dựng **đúng cửa sổ MainWindow thật** của app, chỉ thay FaceController bằng một
bản giả: camera là ảnh có sẵn trong ``data/``, còn nhận diện và HTTP thì trả về
kết quả dựng sẵn. Nhờ vậy ảnh chụp ở đây đi qua đúng những hàm mà máy thật chạy
(``_identify_then_submit`` → ``_submit_attendance`` → ``_finish_attendance``),
không phải một bản mô phỏng vẽ lại cho giống.

    uv run python scratch/shoot_toasts.py             # chụp vào docs/ui_preview
    uv run python scratch/shoot_toasts.py --show      # để cửa sổ mở, xem hoạt ảnh
    uv run python scratch/shoot_toasts.py --offscreen # máy không có màn hình

Lưu ý: nền "offscreen" của Qt trên Windows không nạp được font hệ thống nên chữ
sẽ ra ô vuông; chỉ dùng nó trên máy Linux có fontconfig.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

SHOW = "--show" in sys.argv
if "--offscreen" in sys.argv:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# onnxruntime chỉ cần cho model thật; ở đây không chạy model nào cả. Trên máy
# phát triển thiếu DLL của nó thì import ui.main_window sẽ chết ngay từ đầu.
sys.modules.setdefault("onnxruntime", MagicMock())

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtCore import QRect, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import ui.toast as toast_module  # noqa: E402
from ui.robot_theme import THEME_ORDER, current_theme, set_theme  # noqa: E402

OUT_DIR = BASE_DIR / "docs" / "ui_preview"

_CASCADE = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
)


# ------------------------------------------------------------------ ảnh mẫu
def _detect_face(frame: np.ndarray) -> tuple[int, int, int, int] | None:
    grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    for scale, neighbours, minimum in ((1.1, 5, 90), (1.05, 4, 60), (1.3, 3, 40)):
        faces = _CASCADE.detectMultiScale(
            grey, scale, neighbours, minSize=(minimum, minimum)
        )
        if len(faces):
            x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
            return int(x), int(y), int(x + w), int(y + h)
    return None


def _photo_with_face(folder: str, *, max_face_ratio: float = 1.0):
    """Ảnh có khuôn mặt to nhất trong thư mục, kèm khung mặt.

    Không lấy ảnh *đầu tiên* dò được: Haar hay bắt nhầm những mảng hoa văn nhỏ
    (rèm cửa, vân tường) và thế là ảnh minh chứng thành một mẩu rèm. Khuôn mặt
    thật gần như luôn là khung lớn nhất, nên chọn theo diện tích an toàn hơn.
    """
    directory = BASE_DIR / "data" / folder
    if not directory.is_dir():
        return None, None
    best = (0.0, None, None)
    for path in sorted(directory.glob("*.jpg"))[:12]:
        frame = cv2.imread(str(path))
        if frame is None:
            continue
        bbox = _detect_face(frame)
        if bbox is None:
            continue
        ratio = (bbox[2] - bbox[0]) / frame.shape[1]
        if ratio > max_face_ratio:
            continue
        if ratio > best[0]:
            best = (ratio, frame, bbox)
    return best[1], best[2]


def _camera_frame(folder: str, width: int = 1280, height: int = 960) -> np.ndarray:
    """Khung hình BGR giả lập camera, có sẵn khung ngắm quanh mặt."""
    frame, _ = _photo_with_face(folder, max_face_ratio=0.45)
    if frame is None:
        frame, _ = _photo_with_face(folder)
    if frame is None:
        return np.full((height, width, 3), 18, dtype=np.uint8)

    src_h, src_w = frame.shape[:2]
    scale = max(width / src_w, height / src_h)
    frame = cv2.resize(frame, (int(src_w * scale), int(src_h * scale)))
    y0 = max(0, (frame.shape[0] - height) // 2)
    x0 = max(0, (frame.shape[1] - width) // 2)
    frame = np.ascontiguousarray(frame[y0 : y0 + height, x0 : x0 + width])

    box = _detect_face(frame)
    if box is not None:
        x1, y1, x2, y2 = box
        pad = int((x2 - x1) * 0.12)
        x1, y1, x2, y2 = x1 - pad, y1 - pad, x2 + pad, y2 + pad
        colour = (238, 211, 34)  # BGR của #22d3ee
        corner = int((x2 - x1) * 0.22)
        for cx, cy, dx, dy in (
            (x1, y1, 1, 1), (x2, y1, -1, 1), (x1, y2, 1, -1), (x2, y2, -1, -1),
        ):
            cv2.line(frame, (cx, cy), (cx + dx * corner, cy), colour, 3)
            cv2.line(frame, (cx, cy), (cx, cy + dy * corner), colour, 3)
    # MainWindow tự lật gương khi vẽ preview, nên trả về ảnh chưa lật.
    return cv2.flip(frame, 1)


def _face_thumb_jpeg(folder: str, size: int = 192) -> bytes | None:
    """Ảnh minh chứng, cắt y hệt FaceController._encode_face_thumb."""
    frame, bbox = _photo_with_face(folder)
    if frame is None or bbox is None:
        return None
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = bbox
    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    half = max(x2 - x1, y2 - y1) * 0.72
    sx1, sy1 = max(0, int(cx - half)), max(0, int(cy - half * 1.06))
    sx2, sy2 = min(w, int(cx + half)), min(h, int(cy + half * 1.06))
    crop = cv2.resize(frame[sy1:sy2, sx1:sx2], (size, size), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", cv2.flip(crop, 1), [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    return buf.tobytes() if ok else None


# --------------------------------------------------- FaceController giả lập
class StubAttendance:
    def __init__(self) -> None:
        self.online = True

    def urls_configured(self) -> bool:
        return True

    def sync_report(self, scope: str) -> dict:
        return {
            "label": "Hôm nay 20/08",
            "online": self.online,
            "outages": 0 if self.online else 1,
            "outages_open": 0 if self.online else 1,
            "offline_events": 4,
            "offline_synced": 4,
            "offline_waiting": 0,
            "offline_permanent_failed": 0,
            "online_events": 18,
            "total_events": 22,
        }

    def pending_events(self):
        return []

    def synced_events(self):
        return []


class StubController:
    """Đủ bề mặt để MainWindow chạy, không cần camera lẫn model."""

    def __init__(self) -> None:
        self.attendance = StubAttendance()
        self.frames = {
            "hiep": _camera_frame("hiep"),
            "loc": _camera_frame("loc"),
            "nguoi_la": _camera_frame("nguoi_la"),
        }
        self.thumbs = {
            "hiep": _face_thumb_jpeg("hiep"),
            "loc": _face_thumb_jpeg("loc"),
            "nguoi_la": _face_thumb_jpeg("nguoi_la"),
        }
        self.who = "hiep"
        self.seq = 0
        self.identify_delay = 0.0
        self.submit_delay = 0.0
        self.identify_result: dict = {}
        self.submit_result: dict = {}
        self.last_identified_result: dict | None = None

    # --- những gì MainWindow gọi ------------------------------------
    def get_preview_with_seq(self):
        self.seq += 1
        return self.frames.get(self.who), self.seq

    def clear_identification(self) -> None:
        self.last_identified_result = None

    def get_evidence_jpeg(self):
        return self.thumbs.get(self.who)

    def identify_from_preview(self, action: str = "") -> dict:
        time.sleep(self.identify_delay)
        self.last_identified_result = (
            self.identify_result if self.identify_result.get("matched") else None
        )
        return self.identify_result

    def clock_in(self) -> dict:
        time.sleep(self.submit_delay)
        return self.submit_result

    clock_out = clock_in

    def get_all_members(self):
        return [
            {"user_id": 3, "user_name": "Nguyễn Văn Hiệp", "sample_count": 30},
            {"user_id": 7, "user_name": "Trần Văn Lộc", "sample_count": 28},
            {"user_id": 23, "user_name": "Nguyễn Quang Bình", "sample_count": 20},
        ]

    def delete_member(self, user_id):
        return True

    def close(self) -> None:
        pass


IDENTIFY_OK = {
    "ok": True,
    "matched": True,
    "user_id": 3,
    "user_name": "Nguyễn Văn Hiệp",
    "match_percent": 87.4,
    "liveness_score": 96.2,
    "is_real": True,
    "message": "Đã nhận diện Nguyễn Văn Hiệp",
}
IDENTIFY_OK_LOC = {
    **{k: v for k, v in IDENTIFY_OK.items()},
    "user_id": 7,
    "user_name": "Trần Văn Lộc",
    "match_percent": 91.8,
    "message": "Đã nhận diện Trần Văn Lộc",
}
IDENTIFY_STRANGER = {
    "ok": True,
    "matched": False,
    "user_id": None,
    "user_name": "Người lạ",
    "match_percent": 41.2,
    "liveness_score": 93.0,
    "is_real": True,
    "message": "Người lạ",
}
IDENTIFY_SPOOF = {
    "ok": False,
    "status": "fake_face",
    "message": "CẢNH BÁO GIẢ MẠO",
    "is_real": False,
    "fake_percent": 94.0,
    "liveness_score": 6.0,
}


# ---------------------------------------------------------------- tiện ích
def pump(app: QApplication, seconds: float) -> None:
    """Quay vòng lặp sự kiện đúng khoảng thời gian cho trước."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def freeze(window, hover: bool = False) -> None:
    """Ghim mọi toast đang hiện ở một khoảnh khắc cố định để ảnh ổn định.

    ``hover`` ép trạng thái rê chuột: nếu không, con trỏ chuột đang nằm đâu đó
    trên màn hình sẽ quyết định thẻ nào có dấu × và ảnh chụp mỗi lần một khác.
    """
    for toast in window.toasts.visible_toasts():
        toast.capture_pose(progress=0.62, phase=0.18)
        toast._hovered = hover
        toast.update()
    QApplication.processEvents()


PREFIX = ""  # tiền tố tên file — mang tên bộ giao diện đang chụp


def shoot(window, name: str, hover: bool = False, closeup: bool = True) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    freeze(window, hover)
    window.grab().save(str(OUT_DIR / f"{PREFIX}{name}.png"))
    alive = window.toasts.visible_toasts()
    if closeup and alive:
        first = alive[0]
        region = QRect(
            first.x() - 6, first.y() - 6, first.width() + 12, first.height() + 12
        )
        window.grab(region).save(str(OUT_DIR / f"{PREFIX}{name}_can_canh.png"))
    print(f"[shot] {PREFIX}{name}")


def run_attendance(app, window, controller, *, button, identify, submit, who) -> None:
    """Bấm CLOCK IN/OUT như người thật rồi đợi luồng chạy xong."""
    controller.who = who
    controller.identify_result = identify
    controller.submit_result = submit
    window.toasts.dismiss_all()
    app.processEvents()
    button.click()
    # Nhận diện chạy ở luồng khác rồi mới tới HTTP; 1.2 s là quá đủ cho stub.
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        app.processEvents()
        if window._identify_future is None and window._attendance_future is None:
            break
        time.sleep(0.01)
    pump(app, 0.25)


def capture_all(app, window, controller) -> None:
    """Chụp trọn bộ trạng thái cho bộ giao diện đang bật."""
    window.stack.setCurrentIndex(window._ATTENDANCE_VIEW_INDEX)
    window.toasts.dismiss_all()
    pump(app, 0.3)

    # 1–2. Check-in trót lọt: toast "đang gửi" rồi "thành công", kèm ảnh.
    controller.identify_delay = 0.0
    controller.submit_delay = 1.2
    controller.who = "hiep"
    controller.identify_result = IDENTIFY_OK
    controller.submit_result = {"success": True, "message": "Check-in thành công lúc 08:12"}
    window.toasts.dismiss_all()
    window.btn_in.click()
    pump(app, 0.6)  # bắt đúng lúc đang gửi lên web
    shoot(window, "02_dang_gui")
    pump(app, 1.2)
    shoot(window, "01_thanh_cong")

    # 3. Khoảnh khắc đang nhận diện (trước khi có kết quả).
    controller.identify_delay = 1.5
    window.toasts.dismiss_all()
    window.btn_in.click()
    pump(app, 0.5)
    shoot(window, "03_dang_nhan_dien")
    pump(app, 2.0)
    controller.identify_delay = 0.0

    # 4. Mất mạng: bản ghi được lưu lại trên máy.
    controller.attendance.online = False
    run_attendance(
        app, window, controller,
        button=window.btn_out,
        identify=IDENTIFY_OK_LOC,
        submit={"success": True, "offline": True, "message": "Đã lưu offline"},
        who="loc",
    )
    shoot(window, "04_luu_offline")
    controller.attendance.online = True

    # 5. Nghi giả mạo — ảnh minh chứng là chính khung hình bị từ chối.
    run_attendance(
        app, window, controller,
        button=window.btn_in,
        identify=IDENTIFY_SPOOF,
        submit={},
        who="nguoi_la",
    )
    shoot(window, "05_gia_mao")

    # 6. Người chưa đăng ký.
    run_attendance(
        app, window, controller,
        button=window.btn_in,
        identify=IDENTIFY_STRANGER,
        submit={},
        who="nguoi_la",
    )
    shoot(window, "06_chua_dang_ky")

    # 7. Web trả lỗi.
    run_attendance(
        app, window, controller,
        button=window.btn_out,
        identify=IDENTIFY_OK_LOC,
        submit={"success": False, "message": "Web trả về lỗi 500 khi ghi nhận check-out"},
        who="loc",
    )
    shoot(window, "07_loi_web")

    # 8. Thông báo thường (đi qua _notify, thứ trước đây là hộp thoại chặn).
    window.toasts.dismiss_all()
    app.processEvents()
    window._notify(
        "info", "Đồng bộ", "12 bản ghi sẽ được gửi lên web ở lượt đồng bộ kế tiếp."
    )
    pump(app, 0.2)
    shoot(window, "08_thong_tin")

    # 9. Đăng ký xong, kèm ảnh mẫu vừa thu.
    controller.who = "loc"
    window.toasts.dismiss_all()
    window.stack.setCurrentIndex(window._REGISTER_VIEW_INDEX)
    pump(app, 0.3)
    window._handle_worker_finished(True, "Đã đăng ký Trần Văn Lộc (id=7) với 30 ảnh mẫu")
    pump(app, 0.3)
    shoot(window, "09_dang_ky_thanh_cong")

    # 10. Nhiều toast xếp chồng.
    window.stack.setCurrentIndex(window._ATTENDANCE_VIEW_INDEX)
    window.toasts.dismiss_all()
    pump(app, 0.2)
    controller.who = "hiep"
    window._toast(
        "ok", "<b>Nguyễn Văn Hiệp</b> · Check-in thành công lúc 08:12",
        caption="Ảnh minh chứng đã gửi kèm lên web",
        image_jpeg=controller.thumbs["hiep"], key="a",
    )
    window._toast(
        "offline", "<b>Trần Văn Lộc</b> · Check-out đã ghi nhận, lưu trên máy.",
        image_jpeg=controller.thumbs["loc"], key="b",
    )
    window._toast(
        "spoof", "Check-in bị từ chối · nghi ngờ giả mạo khuôn mặt.",
        image_jpeg=controller.thumbs["nguoi_la"], key="c",
    )
    pump(app, 0.3)
    shoot(window, "10_xep_chong")

    # 11. Khi rê chuột / chạm vào: hiện dấu ×, đồng hồ dừng lại.
    window.toasts.dismiss_all()
    pump(app, 0.2)
    window._toast(
        "ok", "<b>Nguyễn Văn Hiệp</b> · Check-in thành công lúc 08:12",
        caption="Chạm để đóng — đồng hồ dừng khi đang đọc",
        image_jpeg=controller.thumbs["hiep"],
    )
    pump(app, 0.2)
    shoot(window, "11_khi_cham_vao", hover=True)

    # 12. Màn hình Home — nơi có nút đổi giao diện, và cũng là chỗ nhìn rõ
    # nhất tổng thể bảng màu.
    window.toasts.dismiss_all()
    window.stack.setCurrentIndex(window._HOME_VIEW_INDEX)
    pump(app, 0.35)
    shoot(window, "12_home", closeup=False)
    button = window._theme_buttons[0]
    pos = button.mapTo(window, button.rect().topLeft())
    window.grab(
        QRect(pos.x() - 14, pos.y() - 12, button.width() + 28, button.height() + 24)
    ).save(str(OUT_DIR / f"{PREFIX}12_nut_doi_giao_dien.png"))

    # 13. Màn hình đăng ký, để thấy ô nhập / thanh tiến trình / nút chính.
    window.stack.setCurrentIndex(window._REGISTER_VIEW_INDEX)
    window.user_id_edit.setText("7")
    window.user_name_edit.setText("Trần Văn Lộc")
    window.register_progress.setRange(0, 30)
    window.register_progress.setValue(18)
    window._handle_worker_status("HƯỚNG DẪN: nhìn thẳng vào camera")
    pump(app, 0.35)
    shoot(window, "13_dang_ky", closeup=False)
    window._reset_register_form()

    # 14. Danh sách thành viên — kiểm chứng nút Refresh List vẫn nằm sát mép
    # phải như bản gốc.
    window._go_manage_members()
    pump(app, 0.35)
    shoot(window, "14_quan_ly", closeup=False)


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv)
    # Ảnh tĩnh: tắt hoạt ảnh để toast nằm ngay ở vị trí cuối cùng.
    toast_module.ANIMATIONS_ENABLED = SHOW

    from ui.main_window import MainWindow  # sau khi đã vá onnxruntime

    controller = StubController()
    window = MainWindow(controller)
    window.resize(1280, 800)
    window.show()
    pump(app, 0.4)

    global PREFIX
    # Lựa chọn giao diện được ghi vào data/ui_prefs.json; script chỉ đi chụp
    # ảnh nên phải trả lại đúng bộ người dùng đang dùng khi xong.
    original = current_theme().key
    for key in THEME_ORDER:
        set_theme(key)
        window._apply_theme()
        PREFIX = f"{key}_"
        pump(app, 0.3)
        capture_all(app, window, controller)
    set_theme(original)
    window._apply_theme()

    print(f"\nĐã lưu ảnh vào {OUT_DIR}")
    if SHOW:
        return app.exec()
    QTimer.singleShot(0, app.quit)
    window.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
