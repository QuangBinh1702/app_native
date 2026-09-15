"""
HR Robot - Configuration Settings
Centralized configuration for all modules.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


def _parse_size_env(name: str, default: tuple[int, int]) -> tuple[int, int]:
    raw = os.getenv(name)
    if not raw:
        return default
    parts = raw.lower().replace("x", ",").split(",")
    if len(parts) != 2:
        raise ValueError(f"{name} must be WIDTH,HEIGHT or WIDTHxHEIGHT, got {raw!r}")
    return int(parts[0].strip()), int(parts[1].strip())


# ========== Paths ==========
BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
DATA_DIR = BASE_DIR / "data"
FACE_DB_DIR = DATA_DIR / "face_db"
CALIBRATION_DIR = DATA_DIR / "calibration"

# Ensure directories exist
for d in [MODELS_DIR, DATA_DIR, FACE_DB_DIR, CALIBRATION_DIR]:
    d.mkdir(parents=True, exist_ok=True)

# ========== Camera ==========
CAMERA_INDEX = int(os.getenv("CAMERA_INDEX", "0"))
# Output frame size used by the pipeline/UI. Changing this must not change camera FOV.
CAMERA_WIDTH = int(os.getenv("CAMERA_WIDTH", "1920"))
CAMERA_HEIGHT = int(os.getenv("CAMERA_HEIGHT", "1280"))
# Physical capture mode requested from the camera driver. Keep this stable to preserve FOV.
CAMERA_CAPTURE_WIDTH = int(os.getenv("CAMERA_CAPTURE_WIDTH", "1920"))
CAMERA_CAPTURE_HEIGHT = int(os.getenv("CAMERA_CAPTURE_HEIGHT", "1280"))
CAMERA_FPS = int(os.getenv("CAMERA_FPS", "30"))
CAMERA_DEVICE = os.getenv("CAMERA_DEVICE", "").strip()  # e.g. /dev/video2
CAMERA_BACKEND = os.getenv(
    "CAMERA_BACKEND", "auto"
).lower()  # auto|v4l2|gstreamer|windows
CAMERA_PIXEL_FORMAT = os.getenv("CAMERA_PIXEL_FORMAT", "auto").upper()  # auto|MJPG|YUYV

# ========== Face Detection (SCRFD) ==========
SCRFD_MODEL_PATH = str(MODELS_DIR / "scrfd_det.onnx")
SCRFD_RKNN_PATH = os.getenv("SCRFD_RKNN_PATH", str(MODELS_DIR / "scrfd_det.rknn"))
DETECTION_THRESHOLD = 0.3  # Tuned value
NMS_THRESHOLD = 0.4
DETECTION_INPUT_SIZE = _parse_size_env("DETECTION_INPUT_SIZE", (320, 320))

# ========== Human Detection (YOLOv8n) ==========
PERSON_DETECT_BACKEND = os.getenv("PERSON_DETECT_BACKEND", "auto").lower()
YOLOV8N_RKNN_PATH = os.getenv("YOLOV8N_RKNN_PATH", str(MODELS_DIR / "yolov8n.rknn"))
YOLOV8N_POSE_RKNN_PATH = os.getenv(
    "YOLOV8N_POSE_RKNN_PATH", str(MODELS_DIR / "yolov8n-pose.rknn")
)
YOLOV8N_POSE_ONNX_PATH = os.getenv(
    "YOLOV8N_POSE_ONNX_PATH", str(MODELS_DIR / "yolov8n-pose.onnx")
)
YOLO_PERSON_CONF_THRESHOLD = float(os.getenv("YOLO_PERSON_CONF_THRESHOLD", "0.5"))
YOLO_PERSON_NMS_THRESHOLD = float(os.getenv("YOLO_PERSON_NMS_THRESHOLD", "0.45"))
YOLO_PERSON_MIN_BBOX_HEIGHT = int(os.getenv("YOLO_PERSON_MIN_BBOX_HEIGHT", "80"))
YOLO_POSE_KEYPOINT_THRESHOLD = float(os.getenv("YOLO_POSE_KEYPOINT_THRESHOLD", "0.35"))
YOLO_INPUT_SIZE = (640, 640)
USE_PERSON_POSE = os.getenv("USE_PERSON_POSE", "false").lower() == "true"
PERSON_TRIGGER_CONSECUTIVE_FRAMES = int(
    os.getenv("PERSON_TRIGGER_CONSECUTIVE_FRAMES", "2")
)
PERSON_TRIGGER_MISS_FRAMES = int(os.getenv("PERSON_TRIGGER_MISS_FRAMES", "2"))
PERSON_DETECT_INTERVAL = int(os.getenv("PERSON_DETECT_INTERVAL", "1"))
FACE_DETECT_INTERVAL = int(os.getenv("FACE_DETECT_INTERVAL", "1"))
USE_PERSON_GATE = os.getenv("USE_PERSON_GATE", "true").lower() == "true"
PIPELINE_QUEUE_SIZE = int(os.getenv("PIPELINE_QUEUE_SIZE", "3"))

# ========== Face Recognition (ArcFace / GhostFace) ==========
RECOGNIZER_TYPE = "arcface"  # Tuned: arcface performs better
ARCFACE_MODEL_PATH = os.getenv("ARCFACE_MODEL_PATH", str(MODELS_DIR / "arcface_rec.onnx"))
ARCFACE_RKNN_PATH = os.getenv("ARCFACE_RKNN_PATH", str(MODELS_DIR / "arcface_rec.rknn"))
GHOSTFACENET_MODEL_PATH = os.getenv(
    "GHOSTFACENET_MODEL_PATH",
    str(MODELS_DIR / "ghostface_rec.onnx"),
)
GHOSTFACENET_RKNN_PATH = os.getenv(
    "GHOSTFACENET_RKNN_PATH",
    str(MODELS_DIR / "ghostface_rec.rknn"),
)
RECOGNITION_MARGIN = 0.08

EMBEDDING_SIZE = 512
RECOGNITION_THRESHOLD = 0.55  # Tuned value for Cosine Distance
REGISTRATION_DUPLICATE_THRESHOLD = 0.5
REGISTRATION_TARGET_SAMPLES = 30  # Tuned value for voting mechanism
VOTING_K = 5
VOTING_MIN_VOTES = 3

FACE_DECISION_DEBUG = False
FACE_SMOOTHING_ENABLED = True
FACE_SMOOTHING_WINDOW = 5
FACE_SMOOTHING_KNOWN_MIN_HITS = 3
FACE_SMOOTHING_KNOWN_MIN_KNOWN = 2
FACE_SMOOTHING_KNOWN_MIN_CONFIDENCE = 0.75
FACE_SMOOTHING_FAKE_WINDOW = 3
FACE_SMOOTHING_FAKE_MIN_HITS = 2
FACE_SMOOTHING_FAKE_IMMEDIATE_THRESHOLD = 0.90
FACE_TRACK_IOU_THRESHOLD = 0.30

# ========== Face Liveness ==========
LIVENESS_RKNN_PATH = os.getenv("LIVENESS_RKNN_PATH", str(MODELS_DIR / "anti_spoof.rknn"))
LIVENESS_ONNX_PATH = str(MODELS_DIR / "anti_spoof.onnx")
LIVENESS_THRESHOLD = float(os.getenv("LIVENESS_THRESHOLD", "0.5"))
LIVENESS_CROP_SCALE = float(os.getenv("LIVENESS_CROP_SCALE", "2.7"))
LIVENESS_REAL_CLASS_INDEX = int(os.getenv("LIVENESS_REAL_CLASS_INDEX", "0"))
# Set 0 for [real, fake] models, 1 for [fake, real] models.
RECOGNIZE_FAKE_FACES = os.getenv("RECOGNIZE_FAKE_FACES", "true").lower() == "true"
# Keep identity matching visible for spoof attempts, but never allow attendance actions.
LIVENESS_INPUT_SIZE = (128, 128)
USE_LIVENESS = os.getenv("USE_LIVENESS", "true").lower() == "true"

# --- Thu thập dữ liệu để chọn ngưỡng liveness ---
# Ngưỡng 0.5 hiện tại nằm đúng chỗ model phân vân nhất, và chưa ai đo được nó
# sai bao nhiêu trên mẫu giả mạo thật. Bật phần này để mỗi lượt chấm liveness
# ghi lại đúng ảnh mà model nhìn thấy kèm điểm số, rồi dùng
# scratch/analyze_liveness.py tính ngưỡng từ số liệu thay vì đoán.
# Để trống = tắt hoàn toàn, không tốn một phép tính nào.
LIVENESS_CAPTURE_DIR = os.getenv("LIVENESS_CAPTURE_DIR", "").strip()
# Nhãn gán cho mọi mẫu thu trong phiên chạy này. Chạy một phiên với
# LIVENESS_CAPTURE_LABEL=real (mặt thật), một phiên với =spoof (giơ điện thoại)
# là có bộ dữ liệu đã gán nhãn sẵn, khỏi phải ngồi phân loại tay.
LIVENESS_CAPTURE_LABEL = (
    os.getenv("LIVENESS_CAPTURE_LABEL", "unlabeled").strip() or "unlabeled"
)

# ========== Số liệu nhận diện ==========
# Mỗi lượt bấm Check-in / Check-out ghi một dòng CSV (thời gian từng bước,
# % khớp, thật/giả...), mỗi ngày một file.
IDENTIFY_LOG_DIR = DATA_DIR / "identify_logs"

# ========== Attendance ==========
CHECKIN_COOLDOWN_SECONDS = int(os.getenv("CHECKIN_COOLDOWN_SECONDS", "300"))  # 5 min
CHECKOUT_ABSENT_MINUTES = int(os.getenv("CHECKOUT_ABSENT_MINUTES", "10"))
# If not seen for N minutes, auto check-out
ATTENDANCE_CONFIDENCE_THRESHOLD = float(
    os.getenv("ATTENDANCE_CONFIDENCE_THRESHOLD", str(RECOGNITION_THRESHOLD))
)
MIN_ATTENDANCE_HITS = int(os.getenv("MIN_ATTENDANCE_HITS", "2"))
# Minimum consecutive recognition hits before check-in
HEADCOUNT_PERSIST_INTERVAL = int(os.getenv("HEADCOUNT_PERSIST_INTERVAL", "1"))
# Seconds between SpaceStatus DB writes (heartbeat)
OVERLOAD_ALERT_COOLDOWN = int(os.getenv("OVERLOAD_ALERT_COOLDOWN", "30"))
# Seconds between repeated overload alerts

# ========== UI ==========
# Cửa sổ luôn mở ở kích thước lớn nhất của màn hình đang cắm.
#   maximized  — phóng to hết vùng làm việc, vẫn còn thanh tiêu đề (mặc định)
#   fullscreen — kín màn hình, không thanh tiêu đề (chế độ kiosk trên RK3588S)
# F11 đổi qua lại lúc chạy, Esc thoát fullscreen.
UI_WINDOW_MODE = os.getenv("UI_WINDOW_MODE", "maximized").strip().lower()

# Hoạt ảnh của toast (trượt vào, quầng sáng, thanh đếm ngược). Đặt false nếu
# board quá tải: toast vẫn hiện đầy đủ, chỉ bỏ phần chuyển động.
UI_TOAST_ANIMATIONS = os.getenv("UI_TOAST_ANIMATIONS", "true").strip().lower() != "false"

# ========== People Counter ==========
MAX_ROOM_CAPACITY = int(os.getenv("MAX_ROOM_CAPACITY", "20"))

# ========== Database ==========
DATABASE_URL = os.getenv(
    "DATABASE_URL", f"sqlite:///{BASE_DIR / 'data' / 'hr_robot.db'}"
)
# Production: postgresql://user:pass@localhost:5432/hr_robot

# ========== API Server ==========
API_HOST = os.getenv("API_HOST", "0.0.0.0")
API_PORT = int(os.getenv("API_PORT", "8000"))
SECRET_KEY = os.getenv("SECRET_KEY", "hr-robot-secret-key-change-in-production")
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24  # 24 hours

# ========== RKNN ==========
USE_NPU = os.getenv("USE_NPU", "false").lower() == "true"
NPU_CORE_MASK = int(os.getenv("NPU_CORE_MASK", "1"))
# 1=core0, 2=core1, 4=core2, 3=core0+1, 7=all cores
SCRFD_NPU_CORE_MASK = int(os.getenv("SCRFD_NPU_CORE_MASK", "1"))  # core0
ARCFACE_NPU_CORE_MASK = int(os.getenv("ARCFACE_NPU_CORE_MASK", "2"))  # core1
YOLO_NPU_CORE_MASK = int(os.getenv("YOLO_NPU_CORE_MASK", "4"))  # core2
LIVENESS_NPU_CORE_MASK = int(os.getenv("LIVENESS_NPU_CORE_MASK", "2"))  # core1
GHOSTFACENET_NPU_CORE_MASK = int(os.getenv("GHOSTFACENET_NPU_CORE_MASK", "2"))  # core1
USE_RGA = os.getenv("USE_RGA", "true").lower() == "true"
RGA_LIB_PATH = os.getenv("RGA_LIB_PATH", "librga.so")
RGA_HELPER_PATH = os.getenv(
    "RGA_HELPER_PATH", str(BASE_DIR / "src" / "rga" / "librga_helper.so")
)
RGA_CORE_MASK = int(os.getenv("RGA_CORE_MASK", "0"))
MAX_FACES_PER_FRAME = int(os.getenv("MAX_FACES_PER_FRAME", "3"))
USE_PIPELINE_V2 = os.getenv("USE_PIPELINE_V2", "false").lower() == "true"
DEFAULT_EMBEDDING_MODEL_NAME = os.getenv(
    "DEFAULT_EMBEDDING_MODEL_NAME", "buffalo_sc_rknn_v1" if USE_NPU else "buffalo_l"
)

# ========== Logging ==========
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
