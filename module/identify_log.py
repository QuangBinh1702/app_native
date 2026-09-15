"""Ghi số liệu của từng lượt check-in / check-out ra CSV, mỗi ngày một file.

Mỗi lần bấm Check-in / Check-out là một lượt nhận diện, và mỗi lượt là một
dòng — kể cả những lượt thất bại (không thấy mặt, nghi giả mạo...), vì đó cũng
là số liệu cần đếm.

File được chia theo ngày, gom theo tháng::

    data/identify_logs/2026-09/identify_2026-09-15.csv

Việc ghi đĩa chạy trên một luồng riêng: trên RK3588S lưu trữ là eMMC/thẻ nhớ,
không được để một lần ghi chậm giữ luồng chạy model.

Chỉ số chỉ đúng khi đo trên chính máy chạy thật — số đo trên Windows không đại
diện cho board.
"""

from __future__ import annotations

import csv
import queue
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from config.settings import IDENTIFY_LOG_DIR

FIELDS = [
    "timestamp",
    "action",
    "status",
    "matched",
    "user_id",
    "user_name",
    "match_percent",
    "is_real",
    "real_percent",
    "detect_ms",
    "liveness_ms",
    "match_ms",
    "total_ms",
]


def _num(value: Any, digits: int) -> str:
    if value is None:
        return ""
    return f"{float(value):.{digits}f}"


def _flag(value: Any) -> str:
    if value is None:
        return ""
    return "1" if value else "0"


def build_row(
    *,
    started_at: datetime,
    action: str,
    result: dict[str, Any] | None,
    timings: dict[str, float],
) -> dict[str, str]:
    """Chuyển kết quả của ``identify_from_preview`` thành một dòng CSV.

    ``result`` là None khi lượt nhận diện ném lỗi giữa chừng.
    """
    res = result or {}
    liveness = res.get("liveness") or {}

    real_percent = res.get("liveness_score")
    if real_percent is None and "real_score" in liveness:
        real_percent = float(liveness["real_score"]) * 100.0
    is_real = res.get("is_real", liveness.get("is_real"))

    if result is None:
        status = "error"
    else:
        status = str(res.get("status") or ("ok" if res.get("ok") else "error"))

    # Tên/ID chỉ ghi khi thật sự khớp. % khớp thì vẫn ghi cho người gần nhất,
    # để biết người lạ bị từ chối ở mức giống bao nhiêu.
    matched = bool(res.get("matched"))
    return {
        "timestamp": started_at.isoformat(sep=" ", timespec="milliseconds"),
        "action": action,
        "status": status,
        "matched": "1" if matched else "0",
        "user_id": str(res["user_id"]) if matched and res.get("user_id") is not None else "",
        "user_name": str(res.get("user_name") or "") if matched else "",
        "match_percent": _num(res.get("match_percent"), 2),
        "is_real": _flag(is_real),
        "real_percent": _num(real_percent, 2),
        "detect_ms": _num(timings.get("detect_ms"), 1),
        "liveness_ms": _num(timings.get("liveness_ms"), 1),
        "match_ms": _num(timings.get("match_ms"), 1),
        "total_ms": _num(timings.get("total_ms"), 1),
    }


def log_path(root: Path, started_at: datetime) -> Path:
    return root / f"{started_at:%Y-%m}" / f"identify_{started_at:%Y-%m-%d}.csv"


class IdentifyLog:
    """Bộ ghi số liệu nhận diện."""

    def __init__(self, directory: str | Path = IDENTIFY_LOG_DIR) -> None:
        self._root = Path(directory)
        self._queue: queue.Queue[tuple[datetime, dict[str, str]] | None] = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._closed = False

    def record(
        self,
        *,
        started_at: datetime,
        action: str,
        result: dict[str, Any] | None,
        timings: dict[str, float],
    ) -> None:
        """Xếp một dòng vào hàng đợi ghi. Không bao giờ ném lỗi ra ngoài."""
        try:
            row = build_row(
                started_at=started_at,
                action=action,
                result=result,
                timings=timings,
            )
        except Exception as exc:
            print(f"[identify-log] bỏ qua một lượt: {exc}")
            return
        with self._lock:
            if self._closed:
                return
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._run, name="identify-log", daemon=True
                )
                self._thread.start()
        self._queue.put((started_at, row))

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            started_at, row = item
            try:
                self._append(started_at, row)
            except Exception as exc:
                print(f"[identify-log] không ghi được một dòng: {exc}")

    def _append(self, started_at: datetime, row: dict[str, str]) -> None:
        # Chọn file theo lúc bấm nút, không theo lúc ghi: lượt bấm lúc
        # 23:59:59 vẫn phải nằm trong file của ngày hôm đó.
        path = log_path(self._root, started_at)
        path.parent.mkdir(parents=True, exist_ok=True)
        new_file = not path.exists() or path.stat().st_size == 0
        # File mới có BOM để Excel đọc đúng tên tiếng Việt; ghi nối thì không
        # được thêm BOM nữa, nếu không nó lọt vào giữa file.
        encoding = "utf-8-sig" if new_file else "utf-8"
        with path.open("a", newline="", encoding=encoding) as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS)
            if new_file:
                writer.writeheader()
            writer.writerow(row)

    def close(self, timeout: float = 2.0) -> None:
        """Ghi nốt các dòng còn trong hàng đợi trước khi tắt app."""
        with self._lock:
            self._closed = True
            thread = self._thread
            self._thread = None
        if thread is None:
            return
        self._queue.put(None)
        thread.join(timeout)


# Dùng chung một bộ ghi cho cả tiến trình.
identify_log = IdentifyLog()

__all__ = ["FIELDS", "IdentifyLog", "build_row", "identify_log", "log_path"]
