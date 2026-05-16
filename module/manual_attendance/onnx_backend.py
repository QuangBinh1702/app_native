from __future__ import annotations

from pathlib import Path
import threading

import cv2
import numpy as np
import onnxruntime as ort

from config.settings import ARCFACE_MODEL_PATH, GHOSTFACENET_MODEL_PATH, RECOGNITION_THRESHOLD
from module.face_detection.detect_scrfd import SCRFDDetector
from module.face_recognition.recognize_arcface import ArcFaceRecognizer
from module.onnxruntime_cuda import get_onnxruntime_providers


class GhostFaceNetONNXRecognizer:
    INPUT_SIZE = (112, 112)
    REFERENCE_LANDMARKS = np.array([
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ], dtype=np.float32)

    def __init__(self, model_path: str = None):
        self.model_path = model_path or GHOSTFACENET_MODEL_PATH
        self.session = None
        self.input_name = None
        self._lock = threading.Lock()
        self._load_model()

    def _load_model(self) -> None:
        if not Path(self.model_path).exists():
            raise FileNotFoundError(f"GhostFaceNet ONNX model not found: {self.model_path}")

        providers, provider_label = get_onnxruntime_providers()
        self.session = ort.InferenceSession(self.model_path, providers=providers)
        model_input = self.session.get_inputs()[0]
        self.input_name = model_input.name
        self.input_shape = list(model_input.shape)
        if len(self.input_shape) != 4:
            raise ValueError(
                f"GhostFaceNet ONNX model không nhận ảnh mặt: {self.model_path}. "
                f"Input shape hiện tại là {self.input_shape}; cần model image input dạng "
                "[1, 112, 112, 3] hoặc [1, 3, 112, 112]."
            )
        print(f"[GhostFaceNet-ONNX] Model loaded: {self.model_path}")
        print(f"[GhostFaceNet-ONNX] Provider: {provider_label}")

    def align_face(self, image: np.ndarray, keypoints: list) -> np.ndarray | None:
        if keypoints is None or len(keypoints) < 5:
            return None

        src_pts = np.array(keypoints[:5], dtype=np.float32)
        dst_pts = self.REFERENCE_LANDMARKS.copy()
        transform, _ = cv2.estimateAffinePartial2D(src_pts, dst_pts)
        if transform is None:
            return None

        return cv2.warpAffine(
            image,
            transform,
            self.INPUT_SIZE,
            borderMode=cv2.BORDER_REPLICATE,
        )

    def extract_embedding(self, aligned_face: np.ndarray) -> np.ndarray | None:
        face_rgb = cv2.cvtColor(aligned_face, cv2.COLOR_BGR2RGB)
        face_float = face_rgb.astype(np.float32) / 255.0
        if self._expects_nchw():
            input_data = np.expand_dims(np.transpose(face_float, (2, 0, 1)), axis=0)
        else:
            input_data = np.expand_dims(face_float, axis=0)

        with self._lock:
            outputs = self.session.run(None, {self.input_name: input_data})

        embedding = outputs[0][0]
        if not np.all(np.isfinite(embedding)):
            return None

        norm = np.linalg.norm(embedding)
        if not np.isfinite(norm) or norm <= 0:
            return None

        return embedding / norm

    def _expects_nchw(self) -> bool:
        return len(self.input_shape) == 4 and self.input_shape[1] == 3


class ManualArcFaceONNXRecognizer(ArcFaceRecognizer):
    def __init__(self, model_path: str = None, threshold: float | None = None):
        self.model_path = model_path or ARCFACE_MODEL_PATH
        self.threshold = threshold or RECOGNITION_THRESHOLD
        self.session = None
        self.input_name = None
        self.face_db = {}
        self._load_model()

    def _load_model(self) -> None:
        if not Path(self.model_path).exists():
            raise FileNotFoundError(f"ArcFace ONNX model not found: {self.model_path}")

        providers, provider_label = get_onnxruntime_providers()
        self.session = ort.InferenceSession(self.model_path, providers=providers)
        self.input_name = self.session.get_inputs()[0].name
        print(f"[ArcFace-Manual-ONNX] Model loaded: {self.model_path}")
        print(f"[ArcFace-Manual-ONNX] Provider: {provider_label}")


class ManualONNXFaceAnalysis:
    def __init__(
        self,
        model_name: str = "ghostfacenet",
        threshold: float | None = None,
        recognizer_name: str = "ghostface",
    ):
        from src.database.repository import FaceRepository
        from src.embedding_cache import EmbeddingCache

        self.model_name = model_name
        self.threshold = threshold or RECOGNITION_THRESHOLD
        self.detector = SCRFDDetector()
        self.recognizer = self._create_recognizer(recognizer_name)
        self.repo = FaceRepository()
        self.cache = EmbeddingCache(self.repo, model_name=self.model_name)
        self.cache.rebuild()

    @staticmethod
    def _create_recognizer(recognizer_name: str):
        normalized = (recognizer_name or "ghostface").lower()
        if normalized == "arcface":
            return ManualArcFaceONNXRecognizer()
        if normalized == "ghostface":
            return GhostFaceNetONNXRecognizer(model_path=GHOSTFACENET_MODEL_PATH)
        raise ValueError("recognizer must be one of: ghostface, arcface")

    def detect_faces(self, image: np.ndarray) -> list[dict]:
        detections = self.detector.detect(image)
        faces = []
        for det in detections:
            keypoints = det.get("keypoints")
            embedding = None
            if keypoints is not None and len(keypoints) >= 5:
                aligned = self.recognizer.align_face(image, keypoints)
                if aligned is not None:
                    embedding = self.recognizer.extract_embedding(aligned)
                    if embedding is not None and not np.all(np.isfinite(embedding)):
                        embedding = None
            faces.append({
                "bbox": det.get("bbox"),
                "det_score": float(det.get("score", 0.0)),
                "keypoints": keypoints,
                "embedding": embedding,
            })
        return faces

    def _match_face(self, embedding: np.ndarray) -> tuple[str | None, float, int | None]:
        return self.cache.match(embedding, threshold=self.threshold)

    def release(self) -> None:
        release_detector = getattr(self.detector, "release", None)
        if callable(release_detector):
            release_detector()
