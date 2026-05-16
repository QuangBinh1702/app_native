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
        # Allow up to 3x failures relative to target count
        max_fails = self.target_count * 3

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
                    # Optional: only emit error if it's not just "no face" to avoid spam
                    msg = res.get("message") or res.get("status") or "Đang chờ..."
                    # We don't re-emit the instruction here to avoid flashing
                    fail_count += 1
                    if fail_count % 10 == 0: # Only emit every 10 fails to keep UI stable
                        self.status_message.emit(f"Đang chờ: {msg} (Hãy {instruction})")

                    if fail_count >= max_fails:
                        self.finished.emit(
                            False,
                            "Quá nhiều lỗi. Hãy đảm bảo đủ ánh sáng và thực hiện đúng hướng dẫn.",
                        )
                        return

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
