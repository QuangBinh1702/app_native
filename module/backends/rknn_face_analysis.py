"""
RKNN Face Analysis - NPU-accelerated face detection + recognition.
Drop-in replacement for insightface.app.FaceAnalysis on RK3588S.
"""

import sys
from pathlib import Path

import numpy as np
from dataclasses import dataclass
from typing import Optional

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import (
    SCRFD_RKNN_PATH, ARCFACE_RKNN_PATH, GHOSTFACENET_RKNN_PATH,
    SCRFD_NPU_CORE_MASK, ARCFACE_NPU_CORE_MASK, GHOSTFACENET_NPU_CORE_MASK,
    DETECTION_INPUT_SIZE,
    DEFAULT_EMBEDDING_MODEL_NAME,
)


@dataclass
class RKNNFace:
    """Face result compatible with InsightFace Face object."""
    bbox: np.ndarray
    det_score: float
    kps: Optional[np.ndarray]
    normed_embedding: Optional[np.ndarray]


class RKNNFaceAnalysis:
    """
    NPU-accelerated face analysis for RK3588S.
    API-compatible with insightface.app.FaceAnalysis.
    """

    def __init__(self, det_model_path=None, rec_model_path=None,
                 det_size=None, det_core_mask=None, rec_core_mask=None):
        from module.face_detection.detect_scrfd_rknn import SCRFDRKNNDetector
        from module.face_recognition.recognize_ghostfacenet_rknn import GhostFaceNetRKNNRecognizer
        from module.face_recognition.recognize_mobilefacenet_rknn import MobileFaceNetRKNNRecognizer

        use_ghostface = _uses_ghostface_recognizer(rec_model_path, DEFAULT_EMBEDDING_MODEL_NAME)
        recognizer_cls = GhostFaceNetRKNNRecognizer if use_ghostface else MobileFaceNetRKNNRecognizer
        default_rec_path = GHOSTFACENET_RKNN_PATH if use_ghostface else ARCFACE_RKNN_PATH
        default_rec_core = GHOSTFACENET_NPU_CORE_MASK if use_ghostface else ARCFACE_NPU_CORE_MASK

        self.detector = SCRFDRKNNDetector(
            model_path=det_model_path or SCRFD_RKNN_PATH,
            input_size=det_size or DETECTION_INPUT_SIZE,
            core_mask=det_core_mask or SCRFD_NPU_CORE_MASK,
        )
        self.recognizer = recognizer_cls(
            model_path=rec_model_path or default_rec_path,
            core_mask=rec_core_mask or default_rec_core,
        )

    def get(self, image: np.ndarray) -> list[RKNNFace]:
        """
        Detect faces and extract embeddings.
        Compatible with insightface FaceAnalysis.get().
        """
        detections = self.detector.detect(image)
        faces = []

        for det in detections:
            kps = det.get('keypoints')
            embedding = None

            if kps is not None and len(kps) >= 5:
                aligned = self.recognizer.align_face(image, kps)
                if aligned is not None:
                    embedding = self.recognizer.extract_embedding(aligned)
                    if embedding is not None and not np.all(np.isfinite(embedding)):
                        print("[RKNNFaceAnalysis] Invalid embedding from recognizer, dropping it")
                        embedding = None

            kps_array = np.array(kps, dtype=np.float32) if kps else None

            faces.append(RKNNFace(
                bbox=np.array(det['bbox'], dtype=np.float32),
                det_score=float(det['score']),
                kps=kps_array,
                normed_embedding=embedding,
            ))

        return faces

    def detect(self, image: np.ndarray) -> list[RKNNFace]:
        """Detect faces only (no recognition). Faster for headcount/preview."""
        detections = self.detector.detect(image)
        return [
            RKNNFace(
                bbox=np.array(det['bbox'], dtype=np.float32),
                det_score=float(det['score']),
                kps=np.array(det['keypoints'], dtype=np.float32) if det.get('keypoints') else None,
                normed_embedding=None,
            )
            for det in detections
        ]

    def release(self):
        """Release NPU resources."""
        self.detector.release()
        self.recognizer.release()


def _uses_ghostface_recognizer(rec_model_path: str | None, embedding_model_name: str | None) -> bool:
    """Return True when the configured recognition backend is GhostFaceNet."""
    model_name = (embedding_model_name or "").lower()
    path_name = Path(rec_model_path).name.lower() if rec_model_path else ""
    return "ghost" in model_name or "ghost" in path_name
