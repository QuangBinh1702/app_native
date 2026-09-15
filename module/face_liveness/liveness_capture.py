"""Ghi lại đầu vào và điểm số của bộ chống giả mạo, phục vụ việc chọn ngưỡng.

Vì sao cần: ``LIVENESS_THRESHOLD`` đang là 0.5 — đúng chỗ model phân vân nhất —
và chưa có phép đo nào trên mẫu giả mạo thật để biết nên đặt bao nhiêu. Module
này thu đúng thứ cần: **ảnh mà model thực sự nhìn thấy** (vùng crop sau khi đã
nhân ``LIVENESS_CROP_SCALE`` và đệm mép) kèm điểm số nó trả về.

Mặc định TẮT. Chỉ chạy khi ``LIVENESS_CAPTURE_DIR`` được đặt, nên máy chạy thật
không mất gì: cả hàm thoát ngay ở dòng kiểm tra đầu tiên.

Cách dùng::

    # phiên 1 — ngồi trước máy bằng mặt thật
    LIVENESS_CAPTURE_DIR=data/liveness_ds LIVENESS_CAPTURE_LABEL=real python main.py

    # phiên 2 — giơ ảnh trong điện thoại, nhớ thử cả kiểu nghiêng
    LIVENESS_CAPTURE_DIR=data/liveness_ds LIVENESS_CAPTURE_LABEL=spoof python main.py

    # rồi tính ngưỡng từ số liệu
    python scratch/analyze_liveness.py data/liveness_ds
"""

from __future__ import annotations

import csv
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from config.settings import (
    LIVENESS_CAPTURE_DIR,
    LIVENESS_CAPTURE_LABEL,
    LIVENESS_CROP_SCALE,
    LIVENESS_THRESHOLD,
)

CSV_NAME = "liveness_log.csv"

FIELDS = [
    "timestamp",
    "label",
    "source",
    "image",
    "real_score",
    "fake_score",
    "is_real",
    "threshold",
    "pad_percent",
    "face_px",
    "crop_px",
    "frame_w",
    "frame_h",
]


def crop_pad_percent(
    frame_shape: tuple[int, ...],
    bbox: Any,
    scale: float = LIVENESS_CROP_SCALE,
) -> float:
    """Bao nhiêu phần trăm vùng crop nằm ngoài khung hình.

    ``crop_liveness_face`` lấp phần tràn ra bằng ``BORDER_REFLECT_101``, tức là
    bịa pixel bằng cách soi gương chính khuôn mặt. Người đứng càng gần thì phần
    bịa càng lớn, và model chống giả mạo càng phải phán đoán trên dữ liệu không
    có thật — nên đây là cột đáng theo dõi khi đọc lại số liệu.
    """
    try:
        x1, y1, x2, y2 = (float(v) for v in list(bbox)[:4])
    except (TypeError, ValueError):
        return float("nan")

    frame_h, frame_w = int(frame_shape[0]), int(frame_shape[1])
    max_dim = max(max(1.0, x2 - x1), max(1.0, y2 - y1))
    size = max(1, int(round(max_dim * max(scale, 1.0))))
    center_x = x1 + (x2 - x1) / 2.0
    center_y = y1 + (y2 - y1) / 2.0
    crop_x1 = int(round(center_x - size / 2.0))
    crop_y1 = int(round(center_y - size / 2.0))

    inside_w = max(0, min(frame_w, crop_x1 + size) - max(0, crop_x1))
    inside_h = max(0, min(frame_h, crop_y1 + size) - max(0, crop_y1))
    return 100.0 * (1.0 - (inside_w * inside_h) / float(size * size))


class LivenessCapture:
    """Bộ ghi mẫu liveness. Không làm gì nếu chưa bật."""

    def __init__(
        self,
        directory: str = LIVENESS_CAPTURE_DIR,
        label: str = LIVENESS_CAPTURE_LABEL,
    ) -> None:
        self.label = label or "unlabeled"
        self._root = Path(directory).expanduser() if directory else None
        self._lock = threading.Lock()
        self._ready = False
        self._count = 0
        self._announced = False

    @property
    def enabled(self) -> bool:
        return self._root is not None

    def _ensure_ready(self) -> None:
        """Tạo thư mục và dòng tiêu đề CSV — chỉ làm một lần, ở lượt ghi đầu."""
        if self._ready or self._root is None:
            return
        (self._root / self.label).mkdir(parents=True, exist_ok=True)
        csv_path = self._root / CSV_NAME
        if not csv_path.exists():
            with csv_path.open("w", newline="", encoding="utf-8") as fh:
                csv.DictWriter(fh, fieldnames=FIELDS).writeheader()
        self._ready = True
        if not self._announced:
            print(
                f"[liveness-capture] BẬT — nhãn={self.label!r}, ghi vào {self._root}"
            )
            self._announced = True

    def record(
        self,
        *,
        frame: np.ndarray,
        bbox: Any,
        crop: np.ndarray,
        result: Any,
        source: str = "identify",
    ) -> None:
        """Lưu một mẫu. Nuốt mọi lỗi: công cụ chẩn đoán không được làm sập app."""
        if self._root is None:
            return
        try:
            with self._lock:
                self._ensure_ready()
                self._count += 1
                seq = self._count

            stamp = time.strftime("%Y%m%d-%H%M%S")
            real = float(getattr(result, "real_score", 0.0))
            # Điểm nằm ngay trong tên file: lúc lật nhanh qua thư mục để mắt
            # người soi lại, cần thấy ngay mẫu nào model chấm sai.
            name = f"{stamp}_{seq:05d}_{source}_r{real * 100:05.1f}.jpg"
            path = self._root / self.label / name
            # Ảnh crop mới là thứ model nhìn, không phải khung hình gốc — lưu
            # đúng nó thì sau này chạy lại model trên bộ dữ liệu là tái hiện
            # được y hệt, không phụ thuộc vào việc detect có ra cùng bbox không.
            cv2.imwrite(str(path), crop, [int(cv2.IMWRITE_JPEG_QUALITY), 92])

            try:
                x1, y1, x2, y2 = (float(v) for v in list(bbox)[:4])
                face_px = int(round(max(x2 - x1, y2 - y1)))
            except (TypeError, ValueError):
                face_px = -1

            row = {
                "timestamp": stamp,
                "label": self.label,
                "source": source,
                "image": f"{self.label}/{name}",
                "real_score": f"{real:.6f}",
                "fake_score": f"{float(getattr(result, 'fake_score', 0.0)):.6f}",
                "is_real": int(bool(getattr(result, "is_real", False))),
                "threshold": f"{float(LIVENESS_THRESHOLD):.4f}",
                "pad_percent": f"{crop_pad_percent(frame.shape, bbox):.2f}",
                "face_px": face_px,
                "crop_px": int(crop.shape[0]),
                "frame_w": int(frame.shape[1]),
                "frame_h": int(frame.shape[0]),
            }
            with self._lock:
                with (self._root / CSV_NAME).open(
                    "a", newline="", encoding="utf-8"
                ) as fh:
                    csv.DictWriter(fh, fieldnames=FIELDS).writerow(row)
        except Exception as exc:  # pragma: no cover - chỉ là công cụ chẩn đoán
            print(f"[liveness-capture] bỏ qua một mẫu: {exc}")


# Dùng chung một bộ ghi cho cả tiến trình.
capture = LivenessCapture()

__all__ = ["LivenessCapture", "capture", "crop_pad_percent", "CSV_NAME", "FIELDS"]
