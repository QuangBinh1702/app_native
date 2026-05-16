from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import cv2
import numpy as np

from config.settings import LIVENESS_CROP_SCALE, USE_NPU
from src.attendance import AttendanceManager
from src.camera_utils import open_camera
from src.database.models import session_scope
from src.database.repository import FaceRepository
from src.face_liveness.liveness_minifasnet_onnx import MiniFASNetONNXLiveness
from src.face_liveness.liveness_contract import crop_liveness_face
from src.face_liveness.liveness_minifasnet_rknn import MiniFASNetRKNNLiveness
from src.manual_attendance.onnx_backend import ManualONNXFaceAnalysis
from src.pipeline import FaceRecognitionPipeline

REGISTRATION_POSES = ["front", "left", "right"]
POSE_FEEDBACK = {
    "front": "Nhìn thẳng vào camera",
    "left": "Quay mặt sang trái",
    "right": "Quay mặt sang phải",
}
POSE_COOLDOWN_SEC = 0.05
FRAMES_PER_POSE = 4


@dataclass
class RegistrationSession:
    full_name: str
    current_pose_index: int = 0
    frames_in_current_pose: int = 0
    captured_embeddings: list[Any] = field(default_factory=list)
    captured_poses: list[str] = field(default_factory=list)
    status: str = "scanning"
    message: str = ""
    last_capture_time: float = 0.0

    @property
    def current_pose(self) -> str | None:
        if self.current_pose_index >= len(REGISTRATION_POSES):
            return None
        return REGISTRATION_POSES[self.current_pose_index]

    @property
    def is_complete(self) -> bool:
        return self.current_pose_index >= len(REGISTRATION_POSES)

    @property
    def progress(self) -> float:
        total = len(REGISTRATION_POSES) * FRAMES_PER_POSE
        current = self.current_pose_index * FRAMES_PER_POSE + self.frames_in_current_pose
        return current / total


def detect_head_pose(keypoints: list) -> str:
    """Detect head pose from 5 face keypoints using geometric ratios."""
    if keypoints is None or len(keypoints) < 5:
        return "unknown"
    pts = np.array(keypoints[:5], dtype=np.float32)
    eye_img_left = pts[0] if pts[0][0] < pts[1][0] else pts[1]
    eye_img_right = pts[1] if pts[0][0] < pts[1][0] else pts[0]
    nose = pts[2]

    eye_dist = eye_img_right[0] - eye_img_left[0]
    if eye_dist < 3:
        return "unknown"

    h_ratio = (nose[0] - eye_img_left[0]) / eye_dist
    avg_eye_y = (eye_img_left[1] + eye_img_right[1]) / 2
    avg_mouth_y = (pts[3][1] + pts[4][1]) / 2
    face_height = avg_mouth_y - avg_eye_y
    if face_height < 3:
        return "unknown"
    v_ratio = (nose[1] - avg_eye_y) / face_height

    if h_ratio > 0.54:
        return "left"
    if h_ratio < 0.46:
        return "right"
    if v_ratio < 0.45:
        return "up"
    if v_ratio > 0.70:
        return "down"
    return "front"


@dataclass
class ManualAttendanceState:
    status: str = "idle"
    message: str = "Sẵn sàng chụp ảnh"
    can_attend: bool = False
    matched_member: dict[str, Any] | None = None
    liveness: dict[str, Any] | None = None
    match: dict[str, Any] | None = None
    attendance_result: dict[str, Any] | None = None


class ManualAttendanceService:
    def __init__(self, camera, face_pipeline, liveness_detector, attendance, repo=None, model_name=None):
        self.camera = camera
        self.face_pipeline = face_pipeline
        self.liveness_detector = liveness_detector
        self.attendance = attendance
        self.repo = repo or getattr(face_pipeline, "repo", None)
        self.cache = getattr(face_pipeline, "cache", None)
        self.model_name = model_name or getattr(face_pipeline, "model_name", None)
        self._lock = threading.RLock()
        self._state = ManualAttendanceState()
        self._latest_frame = None
        self._captured_frame = None
        self._registration_embedding = None
        self._reg_session: RegistrationSession | None = None
        self._preview_running = False
        self._preview_thread = None

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return asdict(self._state)

    def reset(self) -> dict[str, Any]:
        with self._lock:
            self._state = ManualAttendanceState()
            self._captured_frame = None
            self._registration_embedding = None
            return asdict(self._state)

    def capture(self) -> dict[str, Any]:
        with self._lock:
            frame = self._latest_frame
            if frame is None:
                ok, frame = self.camera.read()
                if not ok or frame is None:
                    self._state = ManualAttendanceState(
                        status="error",
                        message="Không đọc được ảnh từ camera",
                    )
                    return asdict(self._state)
                self._latest_frame = frame.copy()

            self._captured_frame = frame.copy()
            self._registration_embedding = None
            faces = self.face_pipeline.detect_faces(frame)

            if len(faces) == 0:
                self._state = ManualAttendanceState(
                    status="no_face",
                    message="Không tìm thấy khuôn mặt",
                )
                return asdict(self._state)

            if len(faces) > 1:
                self._state = ManualAttendanceState(
                    status="multiple_faces",
                    message="Phát hiện nhiều khuôn mặt, vui lòng chỉ để một người trong khung hình",
                )
                return asdict(self._state)

            face = faces[0]
            crop = crop_liveness_face(frame, face.get("bbox"), LIVENESS_CROP_SCALE)
            liveness_result = self.liveness_detector.predict(crop)
            liveness = {
                "is_real": bool(liveness_result.is_real),
                "real_score": float(liveness_result.real_score),
                "fake_score": float(liveness_result.fake_score),
            }
            if not liveness_result.is_real:
                self._state = ManualAttendanceState(
                    status="fake_face",
                    message=(
                        "Khuôn mặt không đạt kiểm tra liveness "
                        f"(real={liveness['real_score']:.2f}, fake={liveness['fake_score']:.2f})"
                    ),
                    liveness=liveness,
                )
                return asdict(self._state)

            embedding = face.get("embedding")
            if not self._is_valid_embedding(embedding):
                self._state = ManualAttendanceState(
                    status="unknown",
                    message="Không nhận diện được thành viên",
                    liveness=liveness,
                )
                return asdict(self._state)

            embedding = self._normalize_embedding(embedding)
            self._registration_embedding = embedding.copy()
            name, confidence, member_id = self.face_pipeline._match_face(embedding)
            if member_id is None or name is None:
                self._state = ManualAttendanceState(
                    status="unknown",
                    message="Không nhận diện được thành viên",
                    liveness=liveness,
                    match={"confidence": float(confidence or 0.0)},
                )
                return asdict(self._state)

            self._state = ManualAttendanceState(
                status="matched",
                message=f"Đã nhận diện {name}",
                can_attend=True,
                matched_member={"member_id": int(member_id), "name": name},
                liveness=liveness,
                match={"confidence": float(confidence)},
            )
            return asdict(self._state)

    def register(self, full_name: str) -> dict[str, Any]:
        with self._lock:
            normalized_name = full_name.strip()
            if not normalized_name:
                return {"success": False, "message": "Vui lòng nhập họ tên"}
            if self.model_name != "arcface":
                return {
                    "success": False,
                    "message": "Đăng ký ArcFace chỉ hỗ trợ khi chạy với --backend onnx --recognizer arcface",
                }
            if self._registration_embedding is None:
                return {
                    "success": False,
                    "message": "Đăng ký yêu cầu ảnh đã chụp có đúng 1 mặt, liveness real và embedding ArcFace hợp lệ",
                }
            if self.repo is None:
                return {"success": False, "message": "Không có repository để lưu đăng ký"}

            embedding = self._registration_embedding.copy()
            matched_name, confidence, matched_member_id = self.face_pipeline._match_face(embedding)
            with session_scope() as session:
                existing_member = self.repo.get_member_by_name(session, normalized_name)
                if existing_member is None:
                    if matched_member_id is not None and matched_name is not None:
                        return {
                            "success": False,
                            "message": f"Khuôn mặt này đã thuộc về {matched_name}, không thể đăng ký với tên khác.",
                            "matched_member": {"member_id": int(matched_member_id), "name": matched_name},
                            "match": {"confidence": float(confidence or 0.0)},
                        }
                    member = self.repo.get_or_create_member(session, normalized_name)
                    self.repo.add_embedding(session, member.id, embedding, model_name="arcface")
                    self._rebuild_cache()
                    return {
                        "success": True,
                        "message": f"Đăng ký thành công {normalized_name}",
                        "member": {"member_id": int(member.id), "name": normalized_name},
                    }

                if matched_member_id is not None and int(matched_member_id) != int(existing_member.id):
                    return {
                        "success": False,
                        "message": "Khuôn mặt này đã thuộc về người khác.",
                        "matched_member": {"member_id": int(matched_member_id), "name": matched_name},
                        "match": {"confidence": float(confidence or 0.0)},
                    }
                if matched_member_id is None:
                    return {
                        "success": False,
                        "message": "Tên đã tồn tại nhưng khuôn mặt không khớp với người này.",
                        "match": {"confidence": float(confidence or 0.0)},
                    }

                self.repo.add_embedding(session, existing_member.id, embedding, model_name="arcface")
                self._rebuild_cache()
                return {
                    "success": True,
                    "message": f"Đã thêm ảnh/embedding mới cho {normalized_name}",
                    "member": {"member_id": int(existing_member.id), "name": normalized_name},
                }

    def check_in(self) -> dict[str, Any]:
        with self._lock:
            member_id = self._current_member_id()
            if member_id is None:
                return {
                    "success": False,
                    "message": "Check-in yêu cầu một thành viên hợp lệ sau khi chụp ảnh",
                }
            result = self.attendance.manual_checkin(member_id)
            self._state.attendance_result = result
            self._state.message = result.get("message", self._state.message)
            return result

    def check_out(self) -> dict[str, Any]:
        with self._lock:
            member_id = self._current_member_id()
            if member_id is None:
                return {
                    "success": False,
                    "message": "Check-out yêu cầu một thành viên hợp lệ sau khi chụp ảnh",
                }
            result = self.attendance.manual_checkout(member_id)
            self._state.attendance_result = result
            self._state.message = result.get("message", self._state.message)
            return result

    def preview_jpeg(self) -> bytes | None:
        with self._lock:
            if self._latest_frame is None and not self.refresh_preview_frame():
                return None
            ok, encoded = cv2.imencode(".jpg", self._latest_frame)
            if not ok:
                return None
            return encoded.tobytes()

    def start_preview(self) -> None:
        with self._lock:
            if self._preview_running:
                return
            self._preview_running = True
            self._preview_thread = threading.Thread(target=self._preview_loop, daemon=True)
            self._preview_thread.start()

    def refresh_preview_frame(self) -> bool:
        ok, frame = self.camera.read()
        if not ok or frame is None:
            return False
        with self._lock:
            self._latest_frame = frame.copy()
        return True

    def _preview_loop(self) -> None:
        while self._preview_running:
            self.refresh_preview_frame()
            time.sleep(0.005)

    def close(self) -> None:
        self._preview_running = False
        if self._preview_thread and self._preview_thread.is_alive():
            self._preview_thread.join(timeout=0.5)
        release = getattr(self.camera, "release", None)
        if callable(release):
            release()
        app = getattr(self.face_pipeline, "app", None)
        release_app = getattr(app, "release", None)
        if callable(release_app):
            release_app()
        liveness_release = getattr(self.liveness_detector, "release", None)
        if callable(liveness_release):
            liveness_release()

    def _current_member_id(self) -> int | None:
        if not self._state.can_attend or not self._state.matched_member:
            return None
        member_id = self._state.matched_member.get("member_id")
        return int(member_id) if member_id is not None else None

    def _rebuild_cache(self) -> None:
        cache = self.cache or getattr(self.face_pipeline, "cache", None)
        rebuild = getattr(cache, "rebuild", None)
        if callable(rebuild):
            rebuild()

    @staticmethod
    def _is_valid_embedding(embedding) -> bool:
        if embedding is None:
            return False
        embedding = np.asarray(embedding, dtype=np.float32)
        return embedding.size > 0 and bool(np.all(np.isfinite(embedding))) and float(np.linalg.norm(embedding)) > 0

    @staticmethod
    def _normalize_embedding(embedding) -> np.ndarray:
        embedding = np.asarray(embedding, dtype=np.float32).flatten()
        return embedding / np.linalg.norm(embedding)

    # ---- Multi-angle registration ----

    def start_registration(self, full_name: str) -> dict[str, Any]:
        with self._lock:
            name = full_name.strip()
            if not name:
                return {"success": False, "message": "Vui lòng nhập họ tên"}
            if self.model_name != "arcface":
                return {"success": False, "message": "Cần chạy với --backend onnx --recognizer arcface"}
            self._reg_session = RegistrationSession(full_name=name)
            return {
                "success": True,
                "message": f"Bắt đầu đăng ký cho {name}",
                **self._registration_state(),
            }

    def registration_scan(self) -> dict[str, Any]:
        with self._lock:
            if self._reg_session is None:
                return {"error": True, "message": "Chưa bắt đầu phiên đăng ký"}
            sess = self._reg_session
            if sess.is_complete:
                return self._registration_state()

            now = time.monotonic()
            if now - sess.last_capture_time < POSE_COOLDOWN_SEC:
                return {**self._registration_state(), "feedback": "cooldown"}

            frame = self._latest_frame
            if frame is None:
                return {**self._registration_state(), "feedback": "no_frame"}

        # Perform ML inference WITHOUT holding the lock
        faces = self.face_pipeline.detect_faces(frame)
        
        with self._lock:
            if self._reg_session is None:
                return {"error": True, "message": "Phiên đăng ký đã bị hủy"}
            sess = self._reg_session
            
            if len(faces) == 0:
                return {**self._registration_state(), "detected_pose": None, "feedback": "no_face"}
            if len(faces) > 1:
                return {**self._registration_state(), "detected_pose": None, "feedback": "multiple_faces"}

            face = faces[0]
            bbox = face.get("bbox")
            if bbox is not None:
                x1, y1, x2, y2 = bbox
                face_width = x2 - x1
                frame_width = frame.shape[1]
                if face_width < frame_width * 0.25:
                    return {**self._registration_state(), "detected_pose": None, "feedback": "too_far"}
                if face_width > frame_width * 0.70:
                    return {**self._registration_state(), "detected_pose": None, "feedback": "too_close"}

            keypoints = face.get("keypoints")
            detected = detect_head_pose(keypoints)
            expected = sess.current_pose
            state = {**self._registration_state(), "detected_pose": detected}

            if detected != expected:
                return state

        # Check liveness WITHOUT holding the lock
        crop = crop_liveness_face(frame, face.get("bbox"), LIVENESS_CROP_SCALE)
        liveness = self.liveness_detector.predict(crop)
        
        with self._lock:
            if self._reg_session is None:
                return {"error": True, "message": "Phiên đăng ký đã bị hủy"}
            sess = self._reg_session

            if not liveness.is_real:
                return {**state, "feedback": "fake_face"}

            embedding = face.get("embedding")
            if not self._is_valid_embedding(embedding):
                return {**state, "feedback": "no_embedding"}

            emb = self._normalize_embedding(embedding)
            sess.captured_embeddings.append(emb.copy())
            sess.captured_poses.append(expected)
            sess.last_capture_time = time.monotonic()
            
            sess.frames_in_current_pose += 1
            if sess.frames_in_current_pose >= FRAMES_PER_POSE:
                sess.frames_in_current_pose = 0
                sess.current_pose_index += 1

            return {**self._registration_state(), "detected_pose": detected, "just_captured": True}

    def complete_registration(self) -> dict[str, Any]:
        with self._lock:
            if self._reg_session is None:
                return {"success": False, "message": "Không có phiên đăng ký"}
            sess = self._reg_session
            if not sess.is_complete:
                return {"success": False, "message": "Chưa quét đủ các hướng khuôn mặt"}
            if self.repo is None:
                return {"success": False, "message": "Không có repository"}

            name = sess.full_name
            embeddings = sess.captured_embeddings
            with session_scope() as session:
                member = self.repo.get_or_create_member(session, name)
                for emb in embeddings:
                    self.repo.add_embedding(session, member.id, emb, model_name="arcface")

            self._rebuild_cache()
            self._reg_session = None
            return {
                "success": True,
                "message": f"Đăng ký thành công {name} ({len(embeddings)} ảnh)",
                "member": {"member_id": int(member.id), "name": name},
            }

    def cancel_registration(self) -> dict[str, Any]:
        with self._lock:
            self._reg_session = None
            return {"success": True, "message": "Đã hủy phiên đăng ký"}

    def _registration_state(self) -> dict[str, Any]:
        sess = self._reg_session
        if sess is None:
            return {"reg_active": False}
        return {
            "reg_active": True,
            "full_name": sess.full_name,
            "current_pose": sess.current_pose,
            "current_pose_label": POSE_FEEDBACK.get(sess.current_pose or "", ""),
            "current_pose_index": sess.current_pose_index,
            "total_poses": len(REGISTRATION_POSES),
            "captured_poses": sess.captured_poses[:],
            "progress": sess.progress,
            "is_complete": sess.is_complete,
            "status": sess.status,
        }

    @staticmethod
    def _crop_face(frame: np.ndarray, bbox) -> np.ndarray:
        if bbox is None:
            return frame
        x1, y1, x2, y2 = [int(round(v)) for v in bbox]
        height, width = frame.shape[:2]
        x1 = max(0, min(width - 1, x1))
        y1 = max(0, min(height - 1, y1))
        x2 = max(x1 + 1, min(width, x2))
        y2 = max(y1 + 1, min(height, y2))
        return frame[y1:y2, x1:x2]


def create_liveness_detector():
    if USE_NPU:
        return MiniFASNetRKNNLiveness()
    return MiniFASNetONNXLiveness()


def resolve_backend(backend: str = "auto") -> str:
    normalized = (backend or "auto").lower()
    if normalized == "auto":
        return "rknn" if USE_NPU else "onnx"
    if normalized not in {"onnx", "rknn"}:
        raise ValueError("backend must be one of: auto, onnx, rknn")
    return normalized


def create_manual_attendance_service(backend: str = "auto", recognizer: str = "ghostface") -> ManualAttendanceService:
    camera = open_camera()
    if camera is None:
        raise RuntimeError("Cannot open camera")

    selected_backend = resolve_backend(backend)
    if selected_backend == "onnx":
        model_name = "arcface" if recognizer == "arcface" else "ghostfacenet"
        face_pipeline = ManualONNXFaceAnalysis(model_name=model_name, recognizer_name=recognizer)
    else:
        face_pipeline = FaceRecognitionPipeline(model_name="ghostfacenet")

    liveness_detector = create_liveness_detector()
    repo = FaceRepository()
    attendance = AttendanceManager(repo)
    return ManualAttendanceService(
        camera=camera,
        face_pipeline=face_pipeline,
        liveness_detector=liveness_detector,
        attendance=attendance,
    )
