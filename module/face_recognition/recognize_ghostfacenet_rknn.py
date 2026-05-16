"""GhostFaceNet RKNN recognizer."""

from __future__ import annotations

import cv2
import numpy as np

from config.settings import GHOSTFACENET_NPU_CORE_MASK, GHOSTFACENET_RKNN_PATH
from module.face_recognition.recognize_mobilefacenet_rknn import (
    MobileFaceNetRKNNRecognizer,
)


class GhostFaceNetRKNNRecognizer(MobileFaceNetRKNNRecognizer):
    """GhostFaceNet shares the same alignment and embedding flow as MobileFaceNet."""

    def __init__(
        self, model_path: str = None, threshold: float = None, core_mask: int = None
    ):
        super().__init__(
            model_path=model_path or GHOSTFACENET_RKNN_PATH,
            threshold=threshold,
            core_mask=core_mask or GHOSTFACENET_NPU_CORE_MASK,
        )

    def extract_embedding(self, aligned_face: np.ndarray) -> np.ndarray:
        """
        Extract a GhostFaceNet embedding.

        The project GhostFace RKNN conversion keeps NHWC inputs without RKNN
        mean/std config, so runtime must feed normalized RGB float input.
        """
        face_rgb = cv2.cvtColor(aligned_face, cv2.COLOR_BGR2RGB)
        input_data = np.expand_dims(face_rgb.astype(np.float32) / 255.0, axis=0)

        with self._lock:
            outputs = self.rknn.inference(inputs=[input_data])
        if outputs is None:
            print(f"[{self.model_label}] Inference returned None")
            return None

        embedding = outputs[0][0]
        if not np.all(np.isfinite(embedding)):
            print(
                f"[{self.model_label}] Invalid embedding: contains NaN or infinite values"
            )
            return None

        norm = np.linalg.norm(embedding)
        if not np.isfinite(norm) or norm <= 0:
            print(f"[{self.model_label}] Invalid embedding norm: {norm}")
            return None

        return embedding / norm
