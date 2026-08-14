"""Đo xem lúc KHÔNG bấm Identify thì thời gian đi đâu.

Chạy trên board:

    cd ~/app_native
    python scratch/bench_preview.py

Tách riêng 3 khâu để biết chính xác khâu nào làm lag, thay vì đoán:

  1. camera.read()      — lấy hình từ driver (pixel format, băng thông USB)
  2. convert            — resize + flip + QImage + QPixmap
  3. Qt paint           — setPixmap và vẽ lại cửa sổ (nền gradient, lớp trong suốt)

Script không chạy inference, không gọi mạng — đúng trạng thái idle của app.
"""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402

import config.settings as settings  # noqa: E402
from module.camera_utils import open_camera  # noqa: E402

FRAMES = 60


def fourcc_str(cap) -> str:
    raw = int(cap.get(cv2.CAP_PROP_FOURCC))
    if raw <= 0:
        return "?"
    return "".join(chr((raw >> (8 * i)) & 0xFF) for i in range(4))


def summarise(name: str, samples: list[float], budget_ms: float | None = None) -> float:
    ms = [s * 1000 for s in samples]
    med = statistics.median(ms)
    print(
        f"  {name:<16} median {med:6.1f} ms | "
        f"min {min(ms):6.1f} | max {max(ms):6.1f} | "
        f"~{1000 / med if med else 0:5.1f} fps nếu chỉ có khâu này"
    )
    if budget_ms is not None and med > budget_ms:
        print(f"      -> vượt ngân sách {budget_ms:.0f} ms/khung: đây là nút thắt")
    return med


def main() -> int:
    print("Benchmark preview (trạng thái idle, không Identify)\n")

    cap = open_camera()
    if cap is None:
        print("Không mở được camera.")
        return 1

    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps_req = cap.get(cv2.CAP_PROP_FPS)
    fmt = fourcc_str(cap)
    print(f"  Độ phân giải : {w}x{h}")
    print(f"  Pixel format : {fmt}")
    print(f"  FPS driver báo: {fps_req}")
    if fmt == "YUYV" and w * h >= 1280 * 720:
        need = w * h * 2 * 30 / 1_000_000
        print(
            f"  [CẢNH BÁO] YUYV ở {w}x{h}@30 cần ~{need:.0f} MB/s. "
            "USB 2.0 chỉ tải nổi ~35 MB/s nên camera sẽ tự tụt FPS."
        )
        print("             Thử đặt CAMERA_PIXEL_FORMAT=MJPG trong .env.")
    print()

    # --- 1. Đọc hình thuần tuý -------------------------------------------
    for _ in range(10):  # bỏ vài khung đầu cho camera ổn định
        cap.read()

    read_times: list[float] = []
    frame = None
    for _ in range(FRAMES):
        t = time.perf_counter()
        ok, f = cap.read()
        read_times.append(time.perf_counter() - t)
        if ok and f is not None:
            frame = f
    if frame is None:
        print("Không đọc được khung hình nào.")
        cap.release()
        return 1

    print("1) Lấy hình từ camera")
    read_ms = summarise("camera.read()", read_times, budget_ms=33.0)

    # --- 2. Convert sang QPixmap ------------------------------------------
    try:
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtWidgets import QApplication, QLabel
    except ImportError:
        print("\nKhông import được PySide6, bỏ qua phần 2 và 3.")
        cap.release()
        return 0

    app = QApplication(sys.argv)

    target_w, target_h = 960, 540  # cỡ label camera thực tế trong app
    scale = min(target_w / frame.shape[1], target_h / frame.shape[0])
    out_w = max(1, int(frame.shape[1] * scale))
    out_h = max(1, int(frame.shape[0] * scale))

    convert_times: list[float] = []
    pix = None
    for _ in range(FRAMES):
        t = time.perf_counter()
        small = cv2.resize(frame, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
        mirrored = cv2.flip(small, 1)
        qimg = QImage(
            mirrored.data, out_w, out_h, 3 * out_w, QImage.Format.Format_BGR888
        )
        pix = QPixmap.fromImage(qimg)
        convert_times.append(time.perf_counter() - t)

    print("\n2) Chuyển đổi ảnh sang QPixmap")
    convert_ms = summarise("convert", convert_times, budget_ms=15.0)

    # --- 3. Qt vẽ lại ------------------------------------------------------
    from ui.robot_theme import ROBOT_STYLE
    from PySide6.QtWidgets import QFrame, QVBoxLayout, QWidget

    win = QWidget()
    win.setStyleSheet(ROBOT_STYLE)
    win.resize(1200, 800)
    layout = QVBoxLayout(win)
    bg = QFrame()
    bg.setObjectName("mainBackground")
    layout.addWidget(bg)
    inner = QVBoxLayout(bg)
    label = QLabel()
    inner.addWidget(label)
    win.show()
    app.processEvents()

    paint_times: list[float] = []
    for _ in range(FRAMES):
        t = time.perf_counter()
        label.setPixmap(pix)
        app.processEvents()
        paint_times.append(time.perf_counter() - t)

    print("\n3) Qt vẽ lại (có nền gradient + lớp trong suốt)")
    paint_ms = summarise("setPixmap+paint", paint_times, budget_ms=15.0)

    # So sánh: nền phẳng, không gradient.
    bg.setStyleSheet("#mainBackground { background-color: #020617; }")
    app.processEvents()
    flat_times: list[float] = []
    for _ in range(FRAMES):
        t = time.perf_counter()
        label.setPixmap(pix)
        app.processEvents()
        flat_times.append(time.perf_counter() - t)
    flat_ms = summarise("nền phẳng", flat_times)

    # --- Kết luận ----------------------------------------------------------
    print("\n=== Kết luận ===")
    total = read_ms + convert_ms + paint_ms
    print(f"  Tổng mỗi khung : {total:.1f} ms  ->  ~{1000 / total:.1f} fps")
    parts = [
        ("Lấy hình từ camera", read_ms),
        ("Chuyển đổi ảnh", convert_ms),
        ("Qt vẽ lại", paint_ms),
    ]
    parts.sort(key=lambda p: -p[1])
    print(f"  Nút thắt lớn nhất: {parts[0][0]} ({parts[0][1]:.1f} ms, "
          f"{parts[0][1] / total * 100:.0f}% thời gian)")

    if paint_ms > flat_ms * 1.3:
        print(
            f"  Nền gradient tốn thêm {paint_ms - flat_ms:.1f} ms/khung "
            f"({paint_ms / flat_ms:.1f}x). Bỏ gradient sẽ nhanh hơn rõ rệt."
        )
    else:
        print("  Nền gradient không phải vấn đề.")

    print(f"\n  USE_NPU={settings.USE_NPU}  (không ảnh hưởng phần này — idle không chạy inference)")

    win.close()
    cap.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
