from __future__ import annotations

import time
from typing import TYPE_CHECKING

import numpy as np
from PySide6.QtCore import QObject, Signal

if TYPE_CHECKING:
    from face_controller import FaceController


class RegistrationWorker(QObject):
    """
    Worker class to handle face registration in a background thread.
    Communicates with the UI via signals.
    """

    # Signals for UI communication
    progress_updated = Signal(int, int)  # current, total
    status_message = Signal(str)
    finished = Signal(bool, str)  # success, message

    def __init__(
        self,
        controller: FaceController,
        user_id: int,
        user_name: str,
        target_count: int,
    ):
        super().__init__()
        self.controller = controller
        self.user_id = user_id
        self.user_name = user_name
        self.target_count = target_count
        self._is_running = True

    def run(self) -> None:
        """
        The main loop running in the background thread.
        """
        embeddings: list[np.ndarray] = []
        fail_count = 0

        self.status_message.emit(
            f"Bắt đầu thu thập {self.target_count} ảnh cho {self.user_name}..."
        )

        last_instruction = ""
        try:
            while len(embeddings) < self.target_count and self._is_running:
                # Guided Strategy based on progress
                progress_pct = (len(embeddings) / self.target_count) * 100
                if progress_pct < 20:
                    instruction = "NHÌN THẲNG vào camera"
                elif progress_pct < 45:
                    instruction = "Xoay mặt SANG TRÁI từ từ"
                elif progress_pct < 70:
                    instruction = "Xoay mặt SANG PHẢI từ từ"
                else:
                    instruction = "Gật đầu LÊN XUỐNG nhẹ nhàng"

                # Only emit if instruction changed
                if instruction != last_instruction:
                    self.status_message.emit(f">>> HƯỚNG DẪN: {instruction} <<<")
                    last_instruction = instruction

                # Capture one sample
                res = self.controller.capture_embedding_sample()

                if not self._is_running:
                    break

                if res.get("ok"):
                    embeddings.append(res["embedding"])
                    current = len(embeddings)
                    self.progress_updated.emit(current, self.target_count)
                    # Use a combined message but don't emit it more than once per success
                    self.status_message.emit(f"Đã thu {current}/{self.target_count} ảnh. (Hãy {instruction})")
                    # Delay to force user movement diversity
                    time.sleep(0.5)
                else:
                    # A failed frame must not discard the valid samples already
                    # collected.  Camera/lighting/liveness can be temporarily bad,
                    # so keep retrying until the requested number of samples is met
                    # (or the user explicitly cancels the registration).
                    msg = res.get("message") or res.get("status") or "Đang chờ..."
                    fail_count += 1
                    if res.get("status") == "fake_face":
                        # Nghi giả mạo là lý do người dùng phải xử lý ngay, nên
                        # nói thẳng thay vì gộp vào thống kê "frame chưa đạt".
                        msg = (
                            "CẢNH BÁO GIẢ MẠO — hãy để người thật đứng "
                            "trước camera."
                        )
                    # Report periodically rather than flashing an error for every
                    # frame.  ``embeddings`` is deliberately retained here.
                    if fail_count % 10 == 0:
                        self.status_message.emit(
                            f"Đã bỏ qua {fail_count} frame chưa đạt; vẫn giữ "
                            f"{len(embeddings)}/{self.target_count} ảnh hợp lệ. "
                            f"Tiếp tục: {msg} (Hãy {instruction})"
                        )

            if not self._is_running:
                self.finished.emit(False, "Đã hủy đăng ký.")
                return

            # All samples collected, now finalize registration
            self.status_message.emit(
                "Đang tính toán embedding trung bình và lưu hồ sơ..."
            )
            reg_res = self.controller.register_user_from_embeddings(
                self.user_id, self.user_name, embeddings
            )

            self.finished.emit(
                reg_res.get("ok", False), reg_res.get("message", "Hoàn tất")
            )

        except Exception as exc:
            self.finished.emit(False, f"Lỗi hệ thống trong quá trình đăng ký: {exc}")

    def stop(self) -> None:
        """Safe way to stop the worker loop."""
        self._is_running = False
