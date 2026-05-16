"""ONNX face detect + embed (SCRFD + GhostFace/ArcFace)."""

from __future__ import annotations

import numpy as np

from config.settings import (
    ARCFACE_MODEL_PATH,
    GHOSTFACENET_MODEL_PATH,
    RECOGNITION_THRESHOLD,
)
from module.face_detection.detect_scrfd import SCRFDDetector
from module.manual_attendance.onnx_backend import (
    GhostFaceNetONNXRecognizer,
    ManualArcFaceONNXRecognizer,
)


class NativeOnnxFaceEngine:
    """SCRFD + ArcFace or GhostFace; no DB."""

    def __init__(self, recognizer: str = "ghostface"):
        self.recognizer_name = (recognizer or "ghostface").lower()
        self.threshold = float(RECOGNITION_THRESHOLD)
        self.detector = SCRFDDetector()
        self.recognizer = self._create_recognizer(self.recognizer_name)
        self.model_name = (
            "arcface" if self.recognizer_name == "arcface" else "ghostfacenet"
        )

    def _create_recognizer(self, name: str):
        if name == "arcface":
            return ManualArcFaceONNXRecognizer(
                model_path=ARCFACE_MODEL_PATH,
                threshold=self.threshold,
            )
        if name == "ghostface":
            return GhostFaceNetONNXRecognizer(model_path=GHOSTFACENET_MODEL_PATH)
        raise ValueError("recognizer must be arcface or ghostface")

    def detect_faces(self, image: np.ndarray) -> list[dict]:
        detections = self.detector.detect(image)
        faces: list[dict] = []
        for det in detections:
            keypoints = det.get("keypoints")
            embedding = None
            if keypoints is not None and len(keypoints) >= 5:
                aligned = self.recognizer.align_face(image, keypoints)
                if aligned is not None:
                    embedding = self.recognizer.extract_embedding(aligned)
                    if embedding is not None and not np.all(np.isfinite(embedding)):
                        embedding = None
            faces.append(
                {
                    "bbox": det.get("bbox"),
                    "det_score": float(det.get("score", 0.0)),
                    "keypoints": keypoints,
                    "embedding": embedding,
                }
            )
        return faces

    def release(self) -> None:
        release_detector = getattr(self.detector, "release", None)
        if callable(release_detector):
            release_detector()
