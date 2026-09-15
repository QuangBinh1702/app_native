"""GhostFaceNet RKNN recognizer."""

from __future__ import annotations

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

        The RKNN conversion embeds RGB / 255 normalization, so the shared
        recognizer supplies an RGB uint8 NHWC tensor.
        """
        return super().extract_embedding(aligned_face)
