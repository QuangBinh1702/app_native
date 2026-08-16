"""
HR Robot - Complete Face Recognition Pipeline
Unified pipeline: Detection → Alignment → Recognition → Registration

Supports two backends:
  - CPU: InsightFace FaceAnalysis (ONNX Runtime)
  - NPU: RKNN on RK3588S (lightweight SCRFD-2.5G + MobileFaceNet)

Set USE_NPU=true in .env to enable NPU backend.

Usage:
    python src/pipeline.py                    # Live recognition
    python src/pipeline.py --register         # Register new face
    python src/pipeline.py --register --name "Nguyen Van A"
    python src/pipeline.py --list             # List registered faces
    python src/pipeline.py --benchmark        # FPS benchmark
"""

import sys
import os
import time
import json
import argparse
from pathlib import Path
from datetime import datetime

import cv2
import numpy as np
from PIL import ImageFont, ImageDraw, Image

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import (
    CAMERA_INDEX,
    CAMERA_WIDTH,
    CAMERA_HEIGHT,
    RECOGNITION_THRESHOLD,
    RECOGNITION_MARGIN,
    REGISTRATION_DUPLICATE_THRESHOLD,
    REGISTRATION_TARGET_SAMPLES,
    USE_NPU,
    DEFAULT_EMBEDDING_MODEL_NAME,
    SCRFD_RKNN_PATH,
    ARCFACE_RKNN_PATH,
    GHOSTFACENET_RKNN_PATH,
    DETECTION_INPUT_SIZE,
    USE_PERSON_GATE,
    FACE_DETECT_INTERVAL,
    USE_PIPELINE_V2,
)
from module.database.models import session_scope
from module.database.repository import FaceRepository
from module.embedding_cache import EmbeddingCache
from module.attendance import AttendanceManager
from module.app_runtime import AppRuntime
from module.api_server import start_api_server, broadcast_status
from module.camera_utils import open_camera, resize_preserve_fov
from module.pipeline_async import AsyncPersonGatedPipeline, draw_person_boxes


def _warn_if_not_project_venv() -> None:
    """Warn when the script is not running inside the project's virtualenv."""
    exe_path = Path(sys.executable).resolve()
    expected_venv = PROJECT_ROOT / "venv"
    if expected_venv.exists() and expected_venv not in exe_path.parents:
        if os.name == "nt":
            expected_python = expected_venv / "Scripts" / "python.exe"
            recommended_command = r"venv\Scripts\python src\pipeline.py"
        else:
            expected_python = expected_venv / "bin" / "python"
            recommended_command = "venv/bin/python src/pipeline.py"
        print("[Warning] Dang chay bang Python ngoai venv cua project.")
        print(f"[Warning] Python hien tai : {exe_path}")
        print(f"[Warning] Nen dung       : {expected_python}")
        print(f"[Warning] Lenh khuyen dung: {recommended_command}")


class FaceRecognitionPipeline:
    """
    Complete face recognition pipeline.
    Supports CPU (InsightFace) and NPU (RKNN on RK3588S) backends.
    Handles: detection, alignment, embedding, matching, registration.
    """

    def __init__(self, model_name: str = None, threshold: float = None):
        self.threshold = threshold or RECOGNITION_THRESHOLD
        self.recognition_margin = RECOGNITION_MARGIN
        self.registration_duplicate_threshold = REGISTRATION_DUPLICATE_THRESHOLD
        self.model_name = model_name or DEFAULT_EMBEDDING_MODEL_NAME

        # Database-backed face matching
        self.repo = FaceRepository()
        self.cache = EmbeddingCache(self.repo, model_name=self.model_name)

        self._init_backend()

        # Load embeddings from SQLite into memory
        count = self.cache.rebuild()
        print(f"[Pipeline] Loaded {count} embeddings from database")

    def _init_backend(self):
        """Initialize face analysis backend (NPU or CPU)."""
        if USE_NPU:
            self._init_rknn()
        else:
            self._init_insightface(self.model_name)

    def _init_rknn(self):
        """Initialize RKNN NPU backend for RK3588S."""
        try:
            from module.backends.rknn_face_analysis import RKNNFaceAnalysis
        except ImportError as e:
            print(f"[!] RKNN backend not available: {e}")
            print("  Falling back to CPU (InsightFace)...")
            self._init_insightface(self.model_name)
            return

        try:
            rec_model_path = (
                GHOSTFACENET_RKNN_PATH
                if "ghost" in self.model_name.lower()
                else ARCFACE_RKNN_PATH
            )
            self.app = RKNNFaceAnalysis(
                det_model_path=SCRFD_RKNN_PATH,
                rec_model_path=rec_model_path,
                det_size=DETECTION_INPUT_SIZE,
            )
            self.backend = "RK3588S NPU (RKNN)"
            print(f"[Pipeline] NPU backend loaded [{self.backend}]")
        except Exception as e:
            print(f"[!] RKNN init failed: {e}")
            print("  Falling back to CPU (InsightFace)...")
            self._init_insightface(self.model_name)

    def _init_insightface(self, model_name: str):
        """Initialize InsightFace FaceAnalysis (CPU fallback)."""
        try:
            from insightface.app import FaceAnalysis
        except ImportError:
            print("ERROR: insightface not installed!")
            print("Run: pip install insightface onnxruntime")
            sys.exit(1)

        backend = "CPU (ONNX Runtime)"
        print(f"[Pipeline] Loading InsightFace model: {model_name} ({backend})")
        self.app = FaceAnalysis(
            name=model_name,
            allowed_modules=["detection", "recognition"],
            providers=["CPUExecutionProvider"],
        )
        self.app.prepare(ctx_id=0, det_size=(320, 320))
        self.backend = backend
        print(f"[Pipeline] Model loaded successfully [{backend}]")

    def detect_faces(self, image: np.ndarray) -> list:
        """
        Detect and analyze all faces in an image.

        Returns list of dicts with:
            bbox, score, embedding, keypoints, name, confidence, member_id
        """
        try:
            faces = self.app.get(image)
        except Exception:
            raise
        results = []

        for face in faces:
            result = {
                "bbox": [int(x) for x in face.bbox],
                "score": float(face.det_score),
                "embedding": face.normed_embedding,
                "keypoints": face.kps.tolist() if face.kps is not None else None,
            }

            # Match against database
            name, confidence, member_id = self._match_face(face.normed_embedding)
            result["name"] = name
            result["confidence"] = confidence
            result["member_id"] = member_id

            results.append(result)

        return results

    def _match_face(self, embedding: np.ndarray) -> tuple:
        """Match an embedding against the database cache."""
        name, score, member_id = self.cache.match(
            embedding,
            self.threshold,
            margin=self.recognition_margin,
        )
        return (name, score, member_id)

    def _match_face_details(self, embedding: np.ndarray) -> dict:
        return self.cache.match_with_details(
            embedding,
            self.threshold,
            margin=self.recognition_margin,
        )

    def detect_faces_preview(self, image: np.ndarray) -> list:
        """Detect faces for registration preview without extracting embeddings."""
        if hasattr(self.app, "detect"):
            faces = self.app.detect(image)
        else:
            faces = self.app.get(image)
        return [
            {
                "bbox": [int(x) for x in face.bbox],
                "score": float(face.det_score),
            }
            for face in faces
        ]

    def _select_registration_face(self, name: str, image: np.ndarray) -> dict:
        """Extract one valid registration embedding from a captured image."""
        faces = self.app.get(image)

        if not faces:
            return {"success": False, "message": "KhÃ´ng phÃ¡t hiá»‡n khuÃ´n máº·t"}
        if len(faces) > 1:
            return {
                "success": False,
                "message": "Nhiá»u khuÃ´n máº·t, chá»‰ Ä‘á»ƒ 1 ngÆ°á»i trÆ°á»›c camera",
            }

        face = faces[0]
        embedding = face.normed_embedding
        if embedding is None or not np.all(np.isfinite(embedding)):
            return {
                "success": False,
                "message": (
                    "Model nháº­n diá»‡n tráº£ embedding lá»—i NaN/inf. "
                    "Vui lÃ²ng kiá»ƒm tra RKNN recognition model, input shape/layout, "
                    "hoáº·c thá»­ Ä‘Äƒng kÃ½ láº¡i khi máº·t rÃµ hÆ¡n."
                ),
            }

        matched_name, score, _ = self.cache.match(
            embedding,
            self.registration_duplicate_threshold,
        )
        print(
            f"[Register] target={name}, best_match={matched_name}, "
            f"score={score:.3f}, duplicate_threshold={self.registration_duplicate_threshold:.3f}"
        )
        if matched_name != "NgÆ°á»i láº¡" and matched_name != name:
            return {
                "success": False,
                "message": (
                    f"KhuÃ´n máº·t giá»‘ng '{matched_name}' ({score:.2f}), "
                    f"khÃ´ng Ä‘Äƒng kÃ½ thÃ nh '{name}'"
                ),
            }

        return {"success": True, "embedding": embedding}

    def register_face_batch(self, name: str, images: list[np.ndarray]) -> dict:
        """
        Register multiple captured photos after capture is complete.

        This keeps live registration preview fast because embeddings are only
        extracted from still frames in this batch step.
        """
        embeddings = []
        failures = []
        for index, image in enumerate(images, start=1):
            result = self._select_registration_face(name, image)
            if result["success"]:
                embeddings.append(result["embedding"])
            else:
                failures.append(f"mau #{index}: {result['message']}")

        if not embeddings:
            message = failures[0] if failures else "KhÃ´ng cÃ³ máº«u há»£p lá»‡"
            return {
                "success": False,
                "saved": 0,
                "message": message,
                "failures": failures,
            }

        try:
            with session_scope() as session:
                member = self.repo.get_or_create_member(session, name)
                for embedding in embeddings:
                    self.repo.add_embedding(
                        session, member.id, embedding, model_name=self.model_name
                    )
                total = self.repo.count_embeddings(
                    session, member.id, model_name=self.model_name
                )
        except ValueError as exc:
            return {
                "success": False,
                "saved": 0,
                "message": f"KhÃ´ng lÆ°u Ä‘Æ°á»£c embedding: {exc}",
                "failures": failures,
            }

        self.cache.rebuild()

        return {
            "success": True,
            "saved": len(embeddings),
            "total": total,
            "message": f"ÄÃ£ Ä‘Äƒng kÃ½ '{name}' ({len(embeddings)} máº«u, tá»•ng #{total})",
            "failures": failures,
        }

    def register_face(self, name: str, image: np.ndarray) -> dict:
        """
        Register a face for the given name.
        Allows adding more samples for the same person.
        Rejects if the face matches a DIFFERENT known person.

        Returns:
            {'success': bool, 'message': str}
        """
        faces = self.app.get(image)

        if not faces:
            return {"success": False, "message": "Không phát hiện khuôn mặt"}

        # Filter: keep faces that are unknown OR match the target name
        eligible_faces = []
        blocked_matches = []
        invalid_embedding_count = 0
        for f in faces:
            emb = f.normed_embedding
            if emb is None or not np.all(np.isfinite(emb)):
                invalid_embedding_count += 1
                continue
            matched_name, score, _ = self.cache.match(
                emb,
                self.registration_duplicate_threshold,
            )
            print(
                f"[Register] target={name}, best_match={matched_name}, "
                f"score={score:.3f}, duplicate_threshold={self.registration_duplicate_threshold:.3f}"
            )
            if matched_name == "Người lạ" or matched_name == name:
                eligible_faces.append(f)
            else:
                blocked_matches.append((matched_name, score))
            # If matched to another person above duplicate threshold, skip this face

        if not eligible_faces:
            if invalid_embedding_count > 0:
                return {
                    "success": False,
                    "message": (
                        "Model nhận diện trả embedding lỗi NaN/inf. "
                        "Vui lòng kiểm tra RKNN recognition model, input shape/layout, "
                        "hoặc thử đăng ký lại khi mặt rõ hơn."
                    ),
                }
            if blocked_matches:
                matched_name, score = max(blocked_matches, key=lambda item: item[1])
                return {
                    "success": False,
                    "message": (
                        f"Khuôn mặt giống '{matched_name}' ({score:.2f}), "
                        f"không đăng ký thành '{name}'"
                    ),
                }
            return {
                "success": False,
                "message": "Khuôn mặt đã được đăng ký cho người khác",
            }

        # Pick the largest eligible face
        face = max(
            eligible_faces,
            key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]),
        )
        embedding = face.normed_embedding

        # Save to SQLite
        try:
            with session_scope() as session:
                member = self.repo.get_or_create_member(session, name)
                self.repo.add_embedding(
                    session, member.id, embedding, model_name=self.model_name
                )
                total = self.repo.count_embeddings(
                    session, member.id, model_name=self.model_name
                )
        except ValueError as exc:
            return {
                "success": False,
                "message": f"Không lưu được embedding: {exc}",
            }

        self.cache.rebuild()

        return {"success": True, "message": f"Đã đăng ký '{name}' (mẫu #{total})"}

    def delete_face(self, name: str) -> bool:
        """Delete all embeddings for a person (keeps member row for attendance history)."""
        with session_scope() as session:
            deleted = self.repo.delete_embeddings_by_name(
                session, name, model_name=self.model_name
            )
        if deleted > 0:
            self.cache.rebuild()
            return True
        return False

    def list_faces(self) -> dict:
        """List all registered faces with embedding counts."""
        with session_scope() as session:
            return self.repo.list_registered_faces(session, model_name=self.model_name)

    def get_headcount(self, image: np.ndarray) -> int:
        """Count number of faces in image (detect-only, no recognition)."""
        if hasattr(self.app, "detect"):
            faces = self.app.detect(image)
        else:
            faces = self.app.get(image)
        return len(faces)


# ================================================================
# CLI Modes
# ================================================================


def _load_font(size: int):
    """Load a font that supports Vietnamese characters."""
    font_paths = [
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/tahoma.ttf",
    ]
    for fp in font_paths:
        if Path(fp).exists():
            return ImageFont.truetype(fp, size)
    return ImageFont.load_default()


# Pre-load fonts
_FONT_TITLE = _load_font(24)
_FONT_LARGE = _load_font(20)
_FONT_MEDIUM = _load_font(16)
_FONT_SMALL = _load_font(14)
_FONT_TINY = _load_font(12)
_FONT_CACHE = {}
_SCREEN_SIZE_CACHE = None


def draw_texts_vn(img, text_items):
    """Draw multiple Vietnamese texts with a single OpenCV<->PIL conversion."""
    if not text_items:
        return img

    pil_img = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil_img)

    for text, pos, item_font, color in text_items:
        active_font = item_font or _FONT_MEDIUM
        draw.text(pos, text, font=active_font, fill=(color[2], color[1], color[0]))

    img[:] = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
    return img


def get_text_size_vn(text, font=None):
    """Get (width, height) of Vietnamese text rendered with PIL font."""
    if font is None:
        font = _FONT_MEDIUM
    bbox = font.getbbox(text)
    return (bbox[2] - bbox[0], bbox[3] - bbox[1])


def _get_screen_size() -> tuple[int, int] | None:
    """Return desktop size for centering OpenCV windows, or None if unavailable."""
    global _SCREEN_SIZE_CACHE
    if _SCREEN_SIZE_CACHE is not None:
        return _SCREEN_SIZE_CACHE
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        _SCREEN_SIZE_CACHE = (root.winfo_screenwidth(), root.winfo_screenheight())
        root.destroy()
        return _SCREEN_SIZE_CACHE
    except Exception:
        return None


def center_opencv_window(window_name: str, frame_shape) -> None:
    """Move an OpenCV window to the center of the current desktop."""
    screen_size = _get_screen_size()
    if screen_size is None or frame_shape is None:
        return
    screen_w, screen_h = screen_size
    frame_h, frame_w = frame_shape[:2]
    x = max(0, (screen_w - frame_w) // 2)
    y = max(0, (screen_h - frame_h) // 2)
    try:
        cv2.moveWindow(window_name, x, y)
    except Exception:
        pass


def get_ui_scale(width: int, height: int) -> float:
    """Scale OpenCV UI down on small camera frames so the face area stays dominant."""
    return max(0.62, min(1.0, min(width / 900, height / 650)))


def get_scaled_font(size: int, scale: float):
    """Return a cached PIL font sized for the current frame."""
    scaled_size = max(10, int(round(size * scale)))
    if scaled_size not in _FONT_CACHE:
        _FONT_CACHE[scaled_size] = _load_font(scaled_size)
    return _FONT_CACHE[scaled_size]


def fit_text_vn(text: str, max_width: int, font=None) -> str:
    """Trim text to fit a fixed-width OpenCV UI region."""
    if font is None:
        font = _FONT_MEDIUM
    if get_text_size_vn(text, font)[0] <= max_width:
        return text
    suffix = "..."
    trimmed = text
    while trimmed and get_text_size_vn(trimmed + suffix, font)[0] > max_width:
        trimmed = trimmed[:-1]
    return (trimmed + suffix) if trimmed else suffix


def fill_rect_alpha(
    img: np.ndarray,
    rect: tuple[int, int, int, int],
    color: tuple[int, int, int],
    alpha: float,
):
    """Blend a filled rectangle over the frame."""
    x1, y1, x2, y2 = rect
    h, w = img.shape[:2]
    x1 = max(0, min(w, x1))
    x2 = max(0, min(w, x2))
    y1 = max(0, min(h, y1))
    y2 = max(0, min(h, y2))
    if x2 <= x1 or y2 <= y1:
        return
    overlay = img[y1:y2, x1:x2].copy()
    overlay[:] = color
    cv2.addWeighted(
        overlay, alpha, img[y1:y2, x1:x2], 1.0 - alpha, 0, img[y1:y2, x1:x2]
    )


def draw_corner_box(
    img: np.ndarray,
    rect: tuple[int, int, int, int],
    color: tuple[int, int, int],
    thickness: int = 2,
):
    """Draw a quieter face box with emphasized corners."""
    x1, y1, x2, y2 = rect
    cv2.rectangle(img, (x1, y1), (x2, y2), (36, 42, 50), 1)
    corner = max(12, min(x2 - x1, y2 - y1) // 5)
    for sx, sy in [(x1, y1), (x2, y1), (x1, y2), (x2, y2)]:
        x_dir = 1 if sx == x1 else -1
        y_dir = 1 if sy == y1 else -1
        cv2.line(img, (sx, sy), (sx + x_dir * corner, sy), color, thickness)
        cv2.line(img, (sx, sy), (sx, sy + y_dir * corner), color, thickness)


def draw_chip(
    vis: np.ndarray,
    text_items: list,
    label: str,
    pos: tuple[int, int],
    color: tuple[int, int, int],
    font=None,
    text_color: tuple[int, int, int] = (245, 248, 252),
    max_width: int | None = None,
    scale: float = 1.0,
):
    """Draw a compact status chip and queue its text for Vietnamese rendering."""
    font = font or _FONT_SMALL
    if max_width is not None:
        label = fit_text_vn(label, max_width, font)
    tw, th = get_text_size_vn(label, font)
    x, y = pos
    pad_x = max(5, int(round(9 * scale)))
    pad_y = max(4, int(round(7 * scale)))
    cv2.rectangle(vis, (x, y), (x + tw + pad_x * 2, y + th + pad_y * 2), color, -1)
    cv2.rectangle(
        vis, (x, y), (x + tw + pad_x * 2, y + th + pad_y * 2), (235, 241, 248), 1
    )
    text_items.append((label, (x + pad_x, y + pad_y - 1), font, text_color))
    return tw + pad_x * 2


def draw_results(
    frame: np.ndarray, results: list, fps: int, headcount_limit: int
) -> np.ndarray:
    """Draw only camera-space recognition marks, keeping controls outside the image."""
    vis = frame.copy()
    h, w = vis.shape[:2]
    scale = get_ui_scale(w, h)
    small_font = get_scaled_font(14, scale)
    tiny_font = get_scaled_font(12, scale)
    headcount = len(results)
    known = sum(1 for r in results if r.get("decision") == "KNOWN")
    fake = sum(1 for r in results if r.get("decision") == "FAKE")
    ambiguous = sum(1 for r in results if r.get("decision") == "AMBIGUOUS")
    unknown = headcount - known - fake - ambiguous
    is_overloaded = headcount > headcount_limit
    text_items = []

    bar_h = max(28, int(round(34 * scale)))
    fill_rect_alpha(vis, (0, 0, w, bar_h), (12, 18, 24), 0.72)
    accent = (70, 190, 120) if not is_overloaded else (76, 92, 224)
    cv2.rectangle(vis, (0, 0), (w, max(2, int(round(3 * scale)))), accent, -1)
    summary = (
        f"FPS {fps} | {headcount}/{headcount_limit} nguoi | TV {known} | La {unknown}"
    )
    if ambiguous:
        summary += f" | Xac minh {ambiguous}"
    if fake:
        summary += f" | CANH BAO GIA MAO: {fake}"
    text_items.append(
        (
            fit_text_vn(summary, w - 20, small_font),
            (10, max(7, int(round(10 * scale)))),
            small_font,
            (238, 244, 250),
        )
    )

    for r in results:
        x1, y1, x2, y2 = r["bbox"]
        name = r["name"]
        conf = float(r.get("confidence", 0.0))
        status = r.get("status")

        decision = r.get("decision")
        label = r.get("display_label")

        if decision == "FAKE":
            # Đỏ đậm, dành riêng cho giả mạo — "người lạ" dùng màu khác để hai
            # trạng thái không bị nhìn nhầm thành một.
            color = (48, 48, 235)
            label = label or f"GIẢ MẠO {float(r.get('fake_score', 0.0)) * 100:.0f}%"
        elif decision == "KNOWN":
            color = (70, 190, 120)
            label = label or f"{name} {conf * 100:.0f}%"
        elif decision == "AMBIGUOUS":
            color = (48, 194, 231)
            label = label or f"Cần xác minh {conf * 100:.0f}%"
        else:
            color = (176, 152, 120)
            label = label or "Người lạ"

        draw_corner_box(vis, (x1, y1, x2, y2), color, max(2, int(round(3 * scale))))
        label_font = small_font if scale >= 0.78 else tiny_font
        label = fit_text_vn(label, max(90, int(round(180 * scale))), label_font)
        tw, th = get_text_size_vn(label, label_font)
        label_x = max(4, min(w - tw - 12, x1))
        label_y = y1 - th - max(10, int(round(12 * scale)))
        if label_y < bar_h + 4:
            label_y = min(h - th - 8, y2 + max(6, int(round(8 * scale))))
        fill_rect_alpha(
            vis, (label_x, label_y, label_x + tw + 10, label_y + th + 8), color, 0.86
        )
        text_items.append((label, (label_x + 5, label_y + 3), label_font, (8, 16, 20)))

    draw_texts_vn(vis, text_items)
    return vis


def get_single_checkin_candidate(face_results: list) -> dict | None:
    known_faces = [
        r
        for r in face_results
        if r.get("decision") == "KNOWN" and r.get("member_id") is not None
    ]
    if len(known_faces) != 1:
        return None
    return known_faces[0]


def _build_manual_status_summary(
    attendance: AttendanceManager, results: list, snapshot
) -> dict:
    """Build status payload without automatic attendance transitions."""
    headcount = len(results)
    known_count = sum(1 for r in results if r.get("decision") == "KNOWN")
    fake_count = sum(1 for r in results if r.get("decision") == "FAKE")
    ambiguous_count = sum(1 for r in results if r.get("decision") == "AMBIGUOUS")
    unknown_count = headcount - known_count - fake_count - ambiguous_count
    summary = attendance.get_status_summary()
    summary.update(
        {
            "headcount": headcount,
            "known_count": known_count,
            "unknown_count": unknown_count,
            "ambiguous_count": ambiguous_count,
            "fake_count": fake_count,
            "is_overloaded": headcount > MAX_ROOM_CAPACITY,
            "new_checkins": [],
            "new_checkouts": [],
            "overload_alert_triggered": False,
            "person_trigger": getattr(snapshot, "trigger", False),
            "person_count": len(getattr(snapshot, "person_boxes", []) or []),
            "person_boxes": getattr(snapshot, "person_boxes", []) or [],
        }
    )
    return summary


def _draw_manual_touch_panel(
    vis: np.ndarray,
    selected_face: dict | None,
    attendance: AttendanceManager,
    ui_state: dict,
):
    """Draw compact in-camera touch controls while keeping most of the camera visible."""
    h, w = vis.shape[:2]
    scale = get_ui_scale(w, h)
    medium_font = get_scaled_font(16, scale)
    large_font = get_scaled_font(20, scale)
    small_font = get_scaled_font(14, scale)

    margin = max(10, int(round(18 * scale)))
    gap = max(8, int(round(12 * scale)))
    panel_h = max(72, int(round(90 * scale)))
    panel_y = h - panel_h
    button_h = max(42, int(round(50 * scale)))
    button_w = max(112, int(round(138 * scale)))
    button_y = panel_y + (panel_h - button_h) // 2
    checkout_x2 = w - margin
    checkin_x1 = checkout_x2 - button_w * 2 - gap

    checkin_rect = (checkin_x1, button_y, checkin_x1 + button_w, button_y + button_h)
    checkout_rect = (
        checkin_x1 + button_w + gap,
        button_y,
        checkout_x2,
        button_y + button_h,
    )
    ui_state["checkin_rect"] = checkin_rect
    ui_state["checkout_rect"] = checkout_rect
    ui_state["confirm_rect"] = None
    ui_state["cancel_rect"] = None

    helper_text = ui_state.get("message") or (
        f"San sang thao tac cho: {selected_face['name']}"
        if selected_face
        else "Canh dung 1 thanh vien trong khung hinh de bat nut thao tac"
    )
    present_count = attendance.get_status_summary().get("present_count", 0)

    text_items = []
    fill_rect_alpha(vis, (0, panel_y, w, h), (12, 18, 24), 0.78)
    cv2.rectangle(vis, (0, panel_y), (w, panel_y + 1), (82, 108, 132), -1)
    msg_w = max(120, checkin_x1 - margin * 2)
    helper_color = (
        (148, 236, 180) if helper_text.startswith(("Đã", "Da ")) else (212, 222, 234)
    )
    text_items.append(
        (
            fit_text_vn(helper_text, msg_w, small_font),
            (margin, panel_y + max(12, int(round(18 * scale)))),
            small_font,
            helper_color,
        )
    )
    text_items.append(
        (
            f"Dang co mat: {present_count}",
            (margin, panel_y + max(38, int(round(48 * scale)))),
            small_font,
            (148, 236, 180),
        )
    )

    def _centered_text(
        label: str, rect: tuple[int, int, int, int], font, color: tuple[int, int, int]
    ):
        x1, y1, x2, y2 = rect
        tw, th = get_text_size_vn(label, font)
        text_items.append(
            (
                label,
                (x1 + (x2 - x1 - tw) // 2, y1 + (y2 - y1 - th) // 2 - 1),
                font,
                color,
            )
        )

    enabled = selected_face is not None
    buttons = [
        (
            "CHECK IN",
            checkin_rect,
            (28, 112, 74),
            (72, 196, 124),
            enabled,
            "Cham de xac nhan",
        ),
        (
            "CHECK OUT",
            checkout_rect,
            (122, 54, 62),
            (220, 94, 102),
            enabled,
            "Can xac nhan 2 buoc",
        ),
    ]

    pending_checkout = ui_state.get("pending_checkout")
    if pending_checkout:
        confirm_h = max(38, int(round(44 * scale)))
        confirm_y = panel_y - confirm_h - gap
        confirm_w = max(112, int(round(132 * scale)))
        confirm_rect = (
            w - margin - confirm_w,
            confirm_y,
            w - margin,
            confirm_y + confirm_h,
        )
        cancel_rect = (
            confirm_rect[0] - gap - confirm_w,
            confirm_y,
            confirm_rect[0] - gap,
            confirm_y + confirm_h,
        )
        ui_state["cancel_rect"] = cancel_rect
        ui_state["confirm_rect"] = confirm_rect
        fill_rect_alpha(vis, (0, confirm_y - gap, w, panel_y), (36, 26, 30), 0.88)
        cv2.rectangle(
            vis,
            (cancel_rect[0], cancel_rect[1]),
            (cancel_rect[2], cancel_rect[3]),
            (58, 68, 82),
            -1,
        )
        cv2.rectangle(
            vis,
            (cancel_rect[0], cancel_rect[1]),
            (cancel_rect[2], cancel_rect[3]),
            (188, 198, 212),
            2,
        )
        cv2.rectangle(
            vis,
            (confirm_rect[0], confirm_rect[1]),
            (confirm_rect[2], confirm_rect[3]),
            (206, 80, 88),
            -1,
        )
        cv2.rectangle(
            vis,
            (confirm_rect[0], confirm_rect[1]),
            (confirm_rect[2], confirm_rect[3]),
            (255, 232, 232),
            2,
        )
        text_items.extend(
            [
                (
                    fit_text_vn(
                        f"Xac nhan check-out cho {pending_checkout['name']}?",
                        max(120, cancel_rect[0] - margin * 2),
                        small_font,
                    ),
                    (margin, confirm_y + max(10, int(round(13 * scale)))),
                    small_font,
                    (255, 228, 228),
                ),
            ]
        )
        _centered_text("HUY", cancel_rect, medium_font, (255, 255, 255))
        _centered_text("XAC NHAN", confirm_rect, medium_font, (255, 255, 255))

    for label, rect, deep_color, fill_color, button_enabled, note in buttons:
        x1, y1, x2, y2 = rect
        active_fill = fill_color if button_enabled else (50, 58, 68)
        active_deep = deep_color if button_enabled else (42, 48, 56)
        border = (232, 240, 246) if button_enabled else (92, 104, 116)
        cv2.rectangle(vis, (x1, y1), (x2, y2), active_fill, -1)
        cv2.rectangle(
            vis, (x1, y1), (x2, y2), active_deep, max(2, int(round(3 * scale)))
        )
        cv2.line(vis, (x1 + 8, y1 + 1), (x2 - 8, y1 + 1), border, 1)
        _centered_text(
            label,
            (x1, y1 + 3, x2, y1 + int(round(31 * scale))),
            large_font,
            (255, 255, 255),
        )
        if not button_enabled:
            note = "Can dung 1 thanh vien"
        note = fit_text_vn(note, (x2 - x1) - margin, small_font)
        nw, _ = get_text_size_vn(note, small_font)
        text_items.append(
            (
                note,
                (x1 + (x2 - x1 - nw) // 2, y2 - max(17, int(round(20 * scale)))),
                small_font,
                (230, 238, 246),
            )
        )

    draw_texts_vn(vis, text_items)
    return vis


def mode_recognition(
    pipeline: FaceRecognitionPipeline, attendance_manager=None, on_status_update=None
):
    """Live recognition mode with manual touch-based check-in/check-out."""
    print(f"\n{'='*50}")
    print("HR Robot - Nhan dien khuon mat")
    print(f"{'='*50}")
    print(f"Camera: {CAMERA_INDEX} ({CAMERA_WIDTH}x{CAMERA_HEIGHT})")
    print(f"Da dang ky: {len(pipeline.list_faces())} nguoi")
    print(f"Gioi han phong: {MAX_ROOM_CAPACITY} nguoi")
    print(f"Nguong nhan dien: {pipeline.threshold}")
    print(f"Tan suat detect mat: 1/{max(1, FACE_DETECT_INTERVAL)} frame")
    print("Diem danh: thu cong bang 2 nut tren man hinh")
    print(f"\nPhim tat:")
    print(f"  R = Dang ky khuon mat moi")
    print(f"  D = Xoa khuon mat da dang ky")
    print(f"  L = Xem danh sach da dang ky")
    print(f"  Q = Thoat")
    print(f"{'='*50}\n")

    fps_counter = 0
    fps_time = time.time()
    fps_display = 0

    # Attendance manager (use shared instance if provided)
    attendance = attendance_manager or AttendanceManager(pipeline.repo)

    runner_cls = AsyncPipelineV2 if USE_PIPELINE_V2 else AsyncPersonGatedPipeline
    try:
        runner = runner_cls(
            face_pipeline=pipeline,
            attendance_manager=None,
            on_status_update=None,
        )
        runner.start()
    except Exception as e:
        if runner_cls is AsyncPipelineV2:
            print(f"[Pipeline] Pipeline V2 unavailable: {e}")
            print("[Pipeline] Falling back to legacy async pipeline")
            runner = AsyncPersonGatedPipeline(
                face_pipeline=pipeline,
                attendance_manager=None,
                on_status_update=None,
            )
            runner.start()
        else:
            raise

    last_frame = None
    last_snapshot_id = -1
    window_name = "HR Robot - Face Recognition"
    cv2.namedWindow(window_name, cv2.WINDOW_AUTOSIZE)
    window_centered = False
    ui_state = {
        "message": "Canh dung 1 thanh vien da nhan dien vao khung hinh de thao tac",
        "message_ttl_until": 0.0,
        "selected_face": None,
        "results": [],
        "snapshot": None,
        "pending_checkout": None,
    }

    def _set_message(text: str, ttl: float = 2.5):
        ui_state["message"] = text
        ui_state["message_ttl_until"] = time.time() + ttl

    def _inside(rect, x, y) -> bool:
        if rect is None:
            return False
        x1, y1, x2, y2 = rect
        return x1 <= x <= x2 and y1 <= y <= y2

    def _mouse_callback(event, x, y, flags, param):
        if event != cv2.EVENT_LBUTTONUP:
            return

        selected_face = ui_state.get("selected_face")
        if _inside(ui_state.get("cancel_rect", (0, 0, -1, -1)), x, y):
            ui_state["pending_checkout"] = None
            _set_message("Da huy thao tac check-out")
            return

        if _inside(ui_state.get("confirm_rect", (0, 0, -1, -1)), x, y):
            pending = ui_state.get("pending_checkout")
            if pending is None:
                return
            if (
                selected_face is None
                or selected_face.get("member_id") != pending["member_id"]
            ):
                ui_state["pending_checkout"] = None
                _set_message(
                    "Nguoi trong khung da thay doi, vui long thao tac lai", ttl=3.0
                )
                return
            result = attendance.manual_checkout(pending["member_id"])
            ui_state["pending_checkout"] = None
            _set_message(result["message"], ttl=3.0)
            if result.get("success") and on_status_update:
                on_status_update(
                    _build_manual_status_summary(
                        attendance, ui_state["results"], ui_state["snapshot"]
                    )
                )
            return

        if _inside(ui_state.get("checkin_rect", (0, 0, -1, -1)), x, y):
            ui_state["pending_checkout"] = None
            if selected_face is None:
                _set_message("Check-in yeu cau dung 1 thanh vien hop le trong khung")
                return
            result = attendance.manual_checkin(selected_face["member_id"])
            _set_message(result["message"], ttl=3.0)
            if result.get("success") and on_status_update:
                on_status_update(
                    _build_manual_status_summary(
                        attendance, ui_state["results"], ui_state["snapshot"]
                    )
                )
            return

        if _inside(ui_state.get("checkout_rect", (0, 0, -1, -1)), x, y):
            if selected_face is None:
                _set_message("Check-out yeu cau dung 1 thanh vien hop le trong khung")
                return
            pending = ui_state.get("pending_checkout")
            if pending and pending["member_id"] == selected_face["member_id"]:
                _set_message(f"Dang cho xac nhan check-out cho {selected_face['name']}")
                return
            ui_state["pending_checkout"] = {
                "member_id": selected_face["member_id"],
                "name": selected_face["name"],
            }
            _set_message(f"Cho xac nhan check-out cho {selected_face['name']}", ttl=5.0)

    cv2.setMouseCallback(window_name, _mouse_callback)
    last_status_push = 0.0

    while True:
        snapshot = runner.get_latest_snapshot()
        if snapshot.frame is None:
            time.sleep(0.005)
            continue
        if snapshot.frame_id == last_snapshot_id:
            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            time.sleep(0.005)
            continue
        last_snapshot_id = snapshot.frame_id

        frame = snapshot.frame
        results = snapshot.face_results or []
        last_frame = frame
        selected_face = get_single_checkin_candidate(results)
        ui_state["selected_face"] = selected_face
        ui_state["results"] = results
        ui_state["snapshot"] = snapshot
        ui_state["fps"] = fps_display
        ui_state["person_trigger"] = snapshot.trigger
        ui_state["gate_hits"] = snapshot.gate_hits
        ui_state["gate_misses"] = snapshot.gate_misses
        pending = ui_state.get("pending_checkout")
        if pending and (
            selected_face is None
            or selected_face.get("member_id") != pending["member_id"]
        ):
            ui_state["pending_checkout"] = None
            _set_message("Da huy xac nhan check-out vi khung hinh da thay doi", ttl=3.0)
        elif (
            ui_state.get("message_ttl_until", 0.0)
            and time.time() > ui_state["message_ttl_until"]
        ):
            ui_state["message"] = ""
            ui_state["message_ttl_until"] = 0.0

        # FPS
        fps_counter += 1
        if time.time() - fps_time >= 1.0:
            fps_display = fps_counter
            fps_counter = 0
            fps_time = time.time()

        # Draw
        vis = draw_results(frame, results, fps_display, MAX_ROOM_CAPACITY)
        vis = draw_person_boxes(vis, snapshot.person_boxes or [], snapshot.trigger)
        vis = _draw_manual_touch_panel(vis, selected_face, attendance, ui_state)
        if not window_centered:
            center_opencv_window(window_name, vis.shape)
            window_centered = True

        if on_status_update and (time.time() - last_status_push) >= 0.5:
            on_status_update(
                _build_manual_status_summary(attendance, results, snapshot)
            )
            last_status_push = time.time()

        cv2.imshow(window_name, vis)

        key = cv2.waitKey(1) & 0xFF
        if key == ord("q"):
            break
        elif key == ord("r"):
            # Quick register from current frame
            name = input("\nNhap ten nguoi can dang ky: ").strip()
            if name and last_frame is not None:
                result = pipeline.register_face(name, last_frame)
                print(f"  → {result['message']}")
        elif key == ord("d"):
            faces = pipeline.list_faces()
            if not faces:
                print("\n  Chua co ai de xoa!")
            else:
                print(f"\nDanh sach ({len(faces)} nguoi):")
                names = list(faces.keys())
                for i, n in enumerate(names, 1):
                    print(f"  {i}. {n} ({faces[n]['num_embeddings']} mau)")
                choice = input("Nhap so thu tu can xoa (0 = huy): ").strip()
                if choice.isdigit() and 1 <= int(choice) <= len(names):
                    del_name = names[int(choice) - 1]
                    confirm = (
                        input(f"Xac nhan xoa '{del_name}'? (y/n): ").strip().lower()
                    )
                    if confirm == "y":
                        if pipeline.delete_face(del_name):
                            print(f"  ✓ Da xoa '{del_name}'")
                        else:
                            print(f"  ✗ Khong tim thay '{del_name}'")
                    else:
                        print("  → Huy xoa")
                else:
                    print("  → Huy")
        elif key == ord("l"):
            faces = pipeline.list_faces()
            print(f"\nDanh sach ({len(faces)} nguoi):")
            for n, info in faces.items():
                print(
                    f"  - {n}: {info['num_embeddings']} mau, "
                    f"dang ky: {info['registered_at']}"
                )

    runner.stop()
    cv2.destroyAllWindows()


def mode_register(pipeline: FaceRecognitionPipeline, name: str = None):
    """Interactive face registration mode."""
    cap = open_camera()
    if cap is None:
        print("ERROR: Cannot open camera")
        return

    if not name:
        name = input("Nhap ten nguoi can dang ky: ").strip()

    if not name:
        print("Ten khong duoc de trong!")
        return

    print(f"\n{'='*50}")
    print(f"Dang ky khuon mat: {name}")
    print(f"{'='*50}")
    print(
        f"  SPACE = Chup anh ({REGISTRATION_TARGET_SAMPLES} mau, sau do tu embedding/luu)"
    )
    print(f"  Q     = Huy/ket thuc")
    print(f"{'='*50}\n")

    captured_frames: list[np.ndarray] = []
    result = {"saved": 0}
    processing = False
    window_name = "HR Robot - Dang ky khuon mat"
    cv2.namedWindow(window_name, cv2.WINDOW_AUTOSIZE)
    window_centered = False

    while True:
        ret, frame = cap.read()
        if not ret:
            break
        frame = resize_preserve_fov(frame)

        # Show detection-only preview; embeddings run only after all photos are captured.
        faces = pipeline.detect_faces_preview(frame)
        vis = frame.copy()

        for face in faces:
            x1, y1, x2, y2 = face["bbox"]
            cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 255, 255), 2)

        # Info bar
        cv2.rectangle(vis, (0, 0), (vis.shape[1], 45), (50, 50, 50), -1)
        capture_count = len(captured_frames)
        info = f"Dang ky: {name} | Da chup: {capture_count}/{REGISTRATION_TARGET_SAMPLES} | Faces: {len(faces)}"
        draw_texts_vn(
            vis,
            [
                (info, (10, 10), _FONT_LARGE, (0, 255, 255)),
                (
                    "SPACE=Chup anh | Q=Huy",
                    (10, vis.shape[0] - 25),
                    _FONT_SMALL,
                    (200, 200, 200),
                ),
            ],
        )

        if not window_centered:
            center_opencv_window(window_name, vis.shape)
            window_centered = True
        cv2.imshow(window_name, vis)

        key = cv2.waitKey(1) & 0xFF
        if key == ord("q"):
            break
        elif key == ord(" "):
            if len(faces) == 0:
                print("  ✗ Khong thay khuon mat, thu lai")
            elif len(faces) > 1:
                print("  ✗ Nhieu khuon mat, chi de 1 nguoi truoc camera")
            else:
                captured_frames.append(frame.copy())
                print(
                    f"  ✓ Da chup anh {len(captured_frames)}/{REGISTRATION_TARGET_SAMPLES}"
                )
                if len(captured_frames) >= REGISTRATION_TARGET_SAMPLES:
                    processing = True
                    break

    cap.release()
    cv2.destroyAllWindows()

    if processing:
        print(f"\nDang tao embedding va luu {len(captured_frames)} anh cho '{name}'...")
        result = pipeline.register_face_batch(name, captured_frames)
        if result["success"]:
            print(f"  ✓ {result['message']}")
            for failure in result.get("failures", []):
                print(f"  ⚠ Bo qua {failure}")
        else:
            print(f"  ✗ {result['message']}")
            for failure in result.get("failures", [])[1:]:
                print(f"  ✗ {failure}")

    saved_count = result.get("saved", 0)
    print(f"\nHoan tat dang ky '{name}': {saved_count} mau da luu")
    if saved_count >= 3:
        print("✓ Du mau de nhan dien chinh xac!")
    elif saved_count > 0:
        print("⚠ Nen chup them mau (it nhat 3 goc) de tang do chinh xac")
    else:
        print("✗ Chua chup mau nao")


def mode_list(pipeline: FaceRecognitionPipeline):
    """List all registered faces."""
    faces = pipeline.list_faces()

    print(f"\n{'='*50}")
    print(f"Danh sach thanh vien da dang ky: {len(faces)} nguoi")
    print(f"{'='*50}")

    if not faces:
        print("  (Chua co ai)")
    else:
        for name, info in faces.items():
            print(f"  [{info['num_embeddings']} mau] {name}")
            print(f"         Dang ky: {info['registered_at']}")
            if "last_updated" in info:
                print(f"         Cap nhat: {info['last_updated']}")

    print()


def mode_benchmark(pipeline: FaceRecognitionPipeline):
    """Benchmark FPS on camera feed."""
    cap = open_camera()
    if cap is None:
        print("ERROR: Cannot open camera")
        return

    print(f"\n{'='*50}")
    print("Benchmark - Do toc do xu ly")
    print(f"{'='*50}")
    print("Dang do... (30 frames)\n")

    times = []
    face_counts = []

    # Warm up
    for _ in range(5):
        ret, frame = cap.read()
        if ret:
            frame = resize_preserve_fov(frame)
            pipeline.detect_faces(frame)

    # Benchmark
    for i in range(30):
        ret, frame = cap.read()
        if not ret:
            break
        frame = resize_preserve_fov(frame)

        t0 = time.time()
        results = pipeline.detect_faces(frame)
        dt = time.time() - t0

        times.append(dt)
        face_counts.append(len(results))
        print(f"  Frame {i+1:2d}: {dt*1000:6.1f}ms | {len(results)} faces")

    cap.release()

    if times:
        avg_ms = np.mean(times) * 1000
        min_ms = np.min(times) * 1000
        max_ms = np.max(times) * 1000
        avg_fps = 1.0 / np.mean(times)
        avg_faces = np.mean(face_counts)

        print(f"\n{'='*50}")
        print(f"Ket qua Benchmark ({pipeline.backend})")
        print(f"{'='*50}")
        print(f"  Inference trung binh : {avg_ms:.1f}ms")
        print(f"  Inference min/max    : {min_ms:.1f}ms / {max_ms:.1f}ms")
        print(f"  FPS trung binh       : {avg_fps:.1f}")
        print(f"  So khuon mat TB      : {avg_faces:.1f}")
        print(f"  Resolution           : {CAMERA_WIDTH}x{CAMERA_HEIGHT}")
        print(f"  Backend              : {pipeline.backend}")
        print(f"  Model                : {pipeline.model_name}")
        print(f"{'='*50}")

        # Save benchmark result
        benchmark = {
            "timestamp": datetime.now().isoformat(),
            "backend": pipeline.backend,
            "resolution": f"{CAMERA_WIDTH}x{CAMERA_HEIGHT}",
            "avg_inference_ms": round(avg_ms, 1),
            "avg_fps": round(avg_fps, 1),
            "min_ms": round(min_ms, 1),
            "max_ms": round(max_ms, 1),
            "frames_tested": len(times),
        }

        benchmark_path = PROJECT_ROOT / "docs" / "benchmark.json"
        benchmarks = []
        if benchmark_path.exists():
            with open(benchmark_path, "r") as f:
                benchmarks = json.load(f)
        benchmarks.append(benchmark)
        with open(benchmark_path, "w") as f:
            json.dump(benchmarks, f, indent=2)

        print(f"\nKet qua da luu: docs/benchmark.json")


def main():
    _warn_if_not_project_venv()

    parser = argparse.ArgumentParser(description="HR Robot - Face Recognition Pipeline")
    parser.add_argument(
        "--register", action="store_true", help="Che do dang ky khuon mat"
    )
    parser.add_argument(
        "--name", type=str, help="Ten nguoi dang ky (dung voi --register)"
    )
    parser.add_argument(
        "--delete", type=str, metavar="NAME", help="Xoa khuon mat theo ten"
    )
    parser.add_argument("--list", action="store_true", help="Xem danh sach da dang ky")
    parser.add_argument("--benchmark", action="store_true", help="Do toc do xu ly")
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Model/embedding version (auto-selected by backend)",
    )
    parser.add_argument(
        "--threshold", type=float, default=None, help="Nguong nhan dien (0.0-1.0)"
    )
    args = parser.parse_args()

    print("=" * 50)
    print("  HR Robot - He thong nhan dien khuon mat")
    print("=" * 50)

    pipeline = FaceRecognitionPipeline(
        model_name=args.model,
        threshold=args.threshold,
    )

    if args.delete:
        if pipeline.delete_face(args.delete):
            print(f"  ✓ Đã xóa '{args.delete}'")
        else:
            print(f"  ✗ Không tìm thấy '{args.delete}'")
        return
    elif args.list:
        mode_list(pipeline)
    elif args.register:
        mode_register(pipeline, name=args.name)
    elif args.benchmark:
        mode_benchmark(pipeline)
    else:
        # Create shared runtime for pipeline + API
        attendance = AttendanceManager(pipeline.repo)
        runtime = AppRuntime(repo=pipeline.repo, attendance=attendance)
        start_api_server(runtime)
        mode_recognition(
            pipeline, attendance_manager=attendance, on_status_update=broadcast_status
        )


if __name__ == "__main__":
    main()
