"""Chẩn đoán trên board RK3588S: vì sao liveness báo giả mạo và match chỉ ~5x%.

Chạy TRỰC TIẾP TRÊN BOARD (không có ý nghĩa gì trên Windows)::

    USE_NPU=true python scratch/diag_rk3588s.py                 # lấy 1 frame từ camera
    USE_NPU=true python scratch/diag_rk3588s.py --image mat.jpg # hoặc từ 1 ảnh có sẵn

Script chỉ ĐO, không sửa gì. Mỗi mục in ra một con số để loại trừ đúng một giả
thuyết; mục nào lỗi thì bỏ qua mục đó, các mục còn lại vẫn chạy.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import config.settings as settings  # noqa: E402
from module.face_liveness.liveness_contract import (  # noqa: E402
    crop_liveness_face,
    decode_binary_liveness_scores,
)


def rule(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def cosine(a, b) -> float:
    a = np.asarray(a, dtype=np.float32).ravel()
    b = np.asarray(b, dtype=np.float32).ravel()
    if a.size != b.size or a.size == 0:
        return float("nan")
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na <= 0 or nb <= 0:
        return float("nan")
    return float(np.dot(a, b) / (na * nb))


# ---------------------------------------------------------------- A. cấu hình


def dump_config() -> None:
    rule("A. Cấu hình đang có hiệu lực")
    for key in (
        "USE_NPU",
        "RECOGNIZER_TYPE",
        "DEFAULT_EMBEDDING_MODEL_NAME",
        "DETECTION_INPUT_SIZE",
        "DETECTION_THRESHOLD",
        "LIVENESS_INPUT_SIZE",
        "LIVENESS_THRESHOLD",
        "LIVENESS_CROP_SCALE",
        "LIVENESS_REAL_CLASS_INDEX",
        "RECOGNITION_THRESHOLD",
    ):
        print(f"  {key:32s} = {getattr(settings, key)}")

    for key in (
        "SCRFD_RKNN_PATH",
        "SCRFD_MODEL_PATH",
        "GHOSTFACENET_RKNN_PATH",
        "GHOSTFACENET_MODEL_PATH",
        "ARCFACE_RKNN_PATH",
        "ARCFACE_MODEL_PATH",
        "LIVENESS_RKNN_PATH",
        "LIVENESS_ONNX_PATH",
    ):
        path = Path(getattr(settings, key))
        mark = "có" if path.exists() else "THIẾU"
        size = f"{path.stat().st_size / 1e6:.1f} MB" if path.exists() else "-"
        print(f"  {key:32s} = {path}  [{mark}, {size}]")

    try:
        from env import NativeAppConfig

        cfg = NativeAppConfig()
        print(f"  {'ai_backend':32s} = {cfg.ai_backend}")
        print(f"  {'recognizer':32s} = {cfg.recognizer}")
        print(f"  {'chroma':32s} = {cfg.chroma_http_base} / {cfg.chroma_collection}")
        print(f"  {'match_max_distance':32s} = {cfg.match_max_distance}")
    except Exception as exc:
        print(f"  [!] Không đọc được NativeAppConfig: {exc}")


# ------------------------------------------------------------------ B. detect


def frame_stats(frame: np.ndarray) -> str:
    """Sáng/nét cỡ nào — để biết ngay frame có bị tối thui hay mờ tịt không."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return (
        f"{frame.shape[1]}x{frame.shape[0]}, độ sáng TB={gray.mean():.1f}/255, "
        f"độ nét (var Laplacian)={cv2.Laplacian(gray, cv2.CV_64F).var():.0f}"
    )


def acquire(args) -> tuple[np.ndarray, list]:
    """Lấy một frame CÓ MẶT trong đó, kèm kết quả detect của SCRFD RKNN.

    Chụp ngay lập tức là vô dụng khi chạy qua SSH: người vận hành không kịp ra
    trước camera, frame rỗng, và cả ba mục đo sau đều bỏ trống. Nên ở đây detect
    ngay trong lúc quay, chỉ dừng khi thật sự thấy mặt.
    """
    det = None
    try:
        from module.face_detection.detect_scrfd_rknn import SCRFDRKNNDetector

        det = SCRFDRKNNDetector()
    except Exception as exc:
        print(f"[!] Không nạp được SCRFD RKNN: {exc}")

    if args.image:
        frame = cv2.imread(args.image)
        if frame is None:
            raise SystemExit(f"Không đọc được ảnh: {args.image}")
        print(f"[frame] từ file {args.image}: {frame_stats(frame)}")
        faces = det.detect(frame) if det else []
        if det:
            det.release()
        return frame, faces

    from module.camera_utils import open_camera

    cap = open_camera()
    if cap is None:
        raise SystemExit("Không mở được camera")

    print(f"\n>>> HÃY ĐỨNG TRƯỚC CAMERA NGAY BÂY GIỜ — chờ tối đa {args.wait:.0f} giây <<<\n")
    deadline = time.time() + args.wait
    frame = None
    faces: list = []
    tick = 0
    try:
        while time.time() < deadline:
            ok, buf = cap.read()
            if not ok or buf is None:
                continue
            frame = buf
            if det is None:
                break  # không detect được thì cứ lấy frame cuối, đo mục khác
            faces = det.detect(frame)
            if faces:
                print(f"[frame] thấy {len(faces)} mặt sau {args.wait - (deadline - time.time()):.1f}s")
                break
            tick += 1
            if tick % 10 == 0:
                print(f"  ... chưa thấy mặt, còn {deadline - time.time():.0f}s")
    finally:
        cap.release()

    if frame is None:
        raise SystemExit("Camera không trả về frame nào")
    print(f"[frame] {frame_stats(frame)}")
    if not faces and det is not None:
        print("[!] Hết giờ mà SCRFD RKNN vẫn không thấy mặt nào.")
    if det is not None:
        det.release()
    return frame, faces


def biggest(faces: list) -> dict | None:
    if not faces:
        return None
    return max(faces, key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]))


def report_detection(frame: np.ndarray, rknn_faces: list) -> tuple[dict | None, dict | None]:
    rule("B. Detect: SCRFD RKNN so với SCRFD ONNX trên cùng một frame")
    onnx_face = None
    rknn_face = biggest(rknn_faces)
    print(f"  RKNN : {len(rknn_faces)} mặt")
    if rknn_face:
        print(f"         bbox={[round(v, 1) for v in rknn_face['bbox']]} score={rknn_face['score']:.3f}")
        print(f"         kps ={[(round(x, 1), round(y, 1)) for x, y in rknn_face['keypoints']]}")

    try:
        from module.face_detection.detect_scrfd import SCRFDDetector

        det = SCRFDDetector()
        faces = det.detect(frame)
        onnx_face = biggest(faces)
        print(f"  ONNX : {len(faces)} mặt")
        if onnx_face:
            print(f"         bbox={[round(v, 1) for v in onnx_face['bbox']]} score={onnx_face['score']:.3f}")
            print(f"         kps ={[(round(x, 1), round(y, 1)) for x, y in onnx_face['keypoints']]}")
    except Exception as exc:
        print(f"  [!] SCRFD ONNX lỗi (bỏ qua nếu board không có onnxruntime): {exc}")

    if rknn_face and onnx_face and rknn_face.get("keypoints") and onnx_face.get("keypoints"):
        a = np.array(rknn_face["keypoints"], dtype=np.float32)
        b = np.array(onnx_face["keypoints"], dtype=np.float32)
        d = np.linalg.norm(a - b, axis=1)
        face_px = max(
            rknn_face["bbox"][2] - rknn_face["bbox"][0],
            rknn_face["bbox"][3] - rknn_face["bbox"][1],
        )
        print(f"  --> lệch landmark RKNN vs ONNX: trung bình {d.mean():.1f}px, lớn nhất {d.max():.1f}px")
        print(f"      (khuôn mặt rộng {face_px:.0f}px — lệch quá ~3% cạnh mặt là đủ tụt embedding)")
    elif onnx_face and not rknn_face:
        print("  --> ONNX thấy mặt mà RKNN không thấy: bản convert scrfd_det.rknn có vấn đề")
        print("      (nhiều khả năng mean/std không được nướng vào model khi convert)")
    elif not onnx_face and not rknn_face:
        print("  --> Cả hai đều không thấy mặt: frame này không có mặt hoặc quá tối/mờ.")
        print("      Mở diag_frame.jpg ra xem, rồi chạy lại; mục C và D không đo được nếu thiếu mặt.")

    return rknn_face, onnx_face


# --------------------------------------------------------------- C. embedding


def active_recognizer() -> str:
    """Recognizer mà app thật đang dùng.

    Phải đọc từ ``APP_NATIVE_RECOGNIZER`` như ``env.NativeAppConfig``, không đọc
    ``settings.RECOGNIZER_TYPE`` — biến đó bị hardcode ``arcface`` và không phản
    ánh cái đang chạy.
    """
    try:
        from env import NativeAppConfig

        return NativeAppConfig().recognizer
    except Exception:
        return (os.environ.get("APP_NATIVE_RECOGNIZER") or settings.RECOGNIZER_TYPE).strip().lower()


def compare_embeddings(
    frame: np.ndarray, face: dict | None, recognizer: str
) -> np.ndarray | None:
    rule(f"C. Embedding ({recognizer}): cùng một ảnh mặt căn chỉnh, chạy qua RKNN và qua ONNX")
    if face is None or not face.get("keypoints"):
        print("  [!] Không có landmark, bỏ qua")
        return None

    use_ghost = recognizer == "ghostface"

    aligned = None
    rknn_emb = None
    try:
        if use_ghost:
            from module.face_recognition.recognize_ghostfacenet_rknn import (
                GhostFaceNetRKNNRecognizer as RknnRec,
            )
        else:
            from module.face_recognition.recognize_mobilefacenet_rknn import (
                MobileFaceNetRKNNRecognizer as RknnRec,
            )
        rec = RknnRec()
        aligned = rec.align_face(frame, face["keypoints"])
        rknn_emb = rec.extract_embedding(aligned)
        print(f"  RKNN : dim={None if rknn_emb is None else rknn_emb.size}")
        rec.release()
    except Exception as exc:
        print(f"  [!] Recognizer RKNN lỗi: {exc}")

    if aligned is None:
        return None
    cv2.imwrite("diag_aligned.jpg", aligned)
    print("  (đã lưu ảnh mặt căn chỉnh vào diag_aligned.jpg — mở ra xem mặt có bị lệch/cắt cụt không)")
    if rknn_emb is not None:
        np.save("diag_emb_rknn.npy", np.asarray(rknn_emb, dtype=np.float32))
        print("  (đã lưu vector RKNN vào diag_emb_rknn.npy để đối chiếu với model ONNX bên máy Windows)")

    onnx_emb = None
    try:
        if use_ghost:
            from module.manual_attendance.onnx_backend import GhostFaceNetONNXRecognizer

            rec = GhostFaceNetONNXRecognizer(model_path=settings.GHOSTFACENET_MODEL_PATH)
        else:
            from module.manual_attendance.onnx_backend import ManualArcFaceONNXRecognizer

            rec = ManualArcFaceONNXRecognizer(model_path=settings.ARCFACE_MODEL_PATH)
        onnx_emb = rec.extract_embedding(aligned)
        print(f"  ONNX : dim={None if onnx_emb is None else onnx_emb.size}")
    except Exception as exc:
        print(f"  [!] Recognizer ONNX lỗi (bỏ qua nếu board không có onnxruntime): {exc}")

    if rknn_emb is not None and onnx_emb is not None:
        c = cosine(rknn_emb, onnx_emb)
        print(f"  --> cosine(RKNN, ONNX) trên CÙNG một ảnh mặt = {c:.4f}")
        print("      >0.95 : hai model coi như một, không phải nguyên nhân")
        print("      0.7-0.9: lượng tử hoá làm mất chất, ngưỡng 0.55 sẽ chông chênh")
        print("      <0.6  : bản RKNN đang sai đầu vào (mean/std, RGB/BGR, layout) —")
        print("              embedding đăng ký trên Windows không dùng lại được")

    return rknn_emb


# ---------------------------------------------------------------- D. liveness


def probe_liveness(frame: np.ndarray, face: dict | None) -> None:
    rule("D. Liveness: thử từng cách đưa dữ liệu vào anti_spoof.rknn")
    if face is None:
        print("  [!] Không có bbox, bỏ qua")
        return

    crop = crop_liveness_face(frame, face["bbox"], settings.LIVENESS_CROP_SCALE)
    cv2.imwrite("diag_liveness_crop.jpg", crop)
    print(f"  crop {crop.shape[1]}x{crop.shape[0]} -> đã lưu diag_liveness_crop.jpg")

    size = settings.LIVENESS_INPUT_SIZE
    rgb = cv2.cvtColor(cv2.resize(crop, size, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
    bgr = cv2.resize(crop, size, interpolation=cv2.INTER_AREA)

    variants = {
        "float NCHW /255 (code hiện tại)": np.expand_dims(
            np.transpose(rgb.astype(np.float32) / 255.0, (2, 0, 1)), 0
        ),
        "uint8 NHWC (mean/std nằm trong model)": np.expand_dims(rgb.astype(np.uint8), 0),
        "float NHWC /255": np.expand_dims(rgb.astype(np.float32) / 255.0, 0),
        "uint8 NHWC nhưng BGR": np.expand_dims(bgr.astype(np.uint8), 0),
    }

    try:
        from rknnlite.api import RKNNLite

        rk = RKNNLite()
        if rk.load_rknn(settings.LIVENESS_RKNN_PATH) != 0:
            raise RuntimeError("load_rknn thất bại")
        if rk.init_runtime(core_mask=settings.LIVENESS_NPU_CORE_MASK) != 0:
            raise RuntimeError("init_runtime thất bại")

        for label, data in variants.items():
            try:
                out = rk.inference(inputs=[data])
                raw = np.asarray(out[0]).ravel()
                fake, real, is_real = decode_binary_liveness_scores(
                    out[0],
                    threshold=settings.LIVENESS_THRESHOLD,
                    real_class_index=settings.LIVENESS_REAL_CLASS_INDEX,
                )
                print(
                    f"  {label:42s} raw={np.round(raw, 4).tolist()} "
                    f"real={real:.3f} fake={fake:.3f} -> {'THẬT' if is_real else 'GIẢ'}"
                )
            except Exception as exc:
                print(f"  {label:42s} lỗi: {exc}")
        rk.release()
    except Exception as exc:
        print(f"  [!] Không chạy được RKNNLite: {exc}")

    try:
        from module.face_liveness.liveness_minifasnet_onnx import MiniFASNetONNXLiveness

        res = MiniFASNetONNXLiveness().predict(crop)
        print(
            f"  {'ONNX (mốc so sánh)':42s} real={res.real_score:.3f} "
            f"fake={res.fake_score:.3f} -> {'THẬT' if res.is_real else 'GIẢ'}"
        )
        print("      Nếu ONNX nói THẬT mà mọi biến thể RKNN đều nói GIẢ, lỗi nằm ở bản convert.")
    except Exception as exc:
        print(f"  [!] Liveness ONNX lỗi (bỏ qua nếu board không có onnxruntime): {exc}")


# ------------------------------------------------------------------ E. Chroma


def query_store(emb: np.ndarray | None) -> None:
    """Hỏi Chroma đúng như app thật hỏi, bằng chính vector RKNN vừa trích.

    Đây là phép đo trực tiếp cho con số 5x% mà người dùng nhìn thấy: nếu người
    đứng trước camera đã đăng ký mà khoảng cách gần nhất vẫn quanh 0.5, nghĩa là
    vector trong kho không cùng không gian với vector RKNN.
    """
    rule("F. Truy vấn Chroma bằng chính embedding RKNN vừa trích")
    if emb is None:
        print("  [!] Chưa có embedding, bỏ qua")
        return
    try:
        import requests

        from env import NativeAppConfig

        cfg = NativeAppConfig()
        cols = requests.get(f"{cfg.chroma_http_base}/api/v1/collections", timeout=10).json()
        target = next((c for c in cols if c.get("name") == cfg.chroma_collection), None)
        if target is None:
            print(f"  [!] Không thấy collection {cfg.chroma_collection!r}")
            return

        vec = np.asarray(emb, dtype=np.float32).ravel()
        vec = vec / max(float(np.linalg.norm(vec)), 1e-12)
        res = requests.post(
            f"{cfg.chroma_http_base}/api/v1/collections/{target['id']}/query",
            json={
                "query_embeddings": [vec.tolist()],
                "n_results": 5,
                "include": ["distances", "metadatas"],
            },
            timeout=30,
        ).json()
        dists = (res.get("distances") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        if not dists:
            print("  Kho rỗng hoặc query lỗi")
            return
        print(f"  Top 5 gần nhất (ngưỡng nhận là distance <= {cfg.match_max_distance}):")
        for dist, meta in zip(dists, metas):
            meta = meta or {}
            match_pct = max(0.0, min(100.0, (1.0 - float(dist)) * 100.0))
            print(
                f"    {str(meta.get('user_name')):24s} id={meta.get('user_id'):>5} "
                f"distance={float(dist):.4f}  match={match_pct:5.1f}%"
            )
        best = min(float(d) for d in dists)
        print()
        if best <= 0.25:
            print("  --> Khớp tốt. Kho embedding cùng không gian với model RKNN.")
        elif best <= 0.45:
            print("  --> Khớp yếu. Nhiều khả năng do lượng tử hoá, hoặc ảnh đăng ký khác điều kiện.")
        else:
            print("  --> Khoảng cách quanh 0.5: NẾU người vừa đứng trước camera CÓ trong kho thì")
            print("      đây là bằng chứng kho được đăng ký bằng model khác (ONNX bên Windows).")
            print("      Nếu người đó KHÔNG có trong kho thì con số này là bình thường — hãy")
            print("      đăng ký người đó ngay trên board rồi chạy lại script.")
    except Exception as exc:
        print(f"  [!] Không truy vấn được Chroma: {exc}")


def inspect_store() -> None:
    rule("E. Chroma: embedding đang lưu được sinh ra bằng model nào")
    try:
        import requests

        from env import NativeAppConfig

        cfg = NativeAppConfig()
        base = cfg.chroma_http_base
        cols = requests.get(f"{base}/api/v1/collections", timeout=10).json()
        target = None
        for col in cols:
            print(f"  collection {col.get('name')!r}  metadata={col.get('metadata')}")
            if col.get("name") == cfg.chroma_collection:
                target = col
        if target is None:
            print(f"  [!] Không thấy collection {cfg.chroma_collection!r} trên board này.")
            print("      -> board đang trỏ vào một Chroma khác với máy đã đăng ký khuôn mặt.")
            return

        res = requests.post(
            f"{base}/api/v1/collections/{target['id']}/get",
            json={
                "ids": None,
                "where": None,
                "sort": None,
                "limit": None,
                "offset": None,
                "include": ["metadatas"],
            },
            timeout=30,
        ).json()
        metas = res.get("metadatas") or []
        tally: dict[str, int] = {}
        for meta in metas:
            tally[str((meta or {}).get("model_name"))] = tally.get(str((meta or {}).get("model_name")), 0) + 1
        print(f"  tổng {len(metas)} mẫu, theo model_name: {tally}")
        print("      model_name chỉ là cái NHÃN. Nhãn giống nhau không có nghĩa vector")
        print("      cùng một không gian: đăng ký bằng ONNX rồi nhận diện bằng RKNN vẫn")
        print("      lọt qua bộ lọc này, và cosine rơi về khoảng 0.5.")
    except Exception as exc:
        print(f"  [!] Không đọc được Chroma: {exc}")


def run_app_path(wait: float) -> None:
    """Chạy đúng đường mà nút Identify trên giao diện chạy.

    Mục B–F đo từng mảnh rời và mảnh nào cũng khoẻ, nên nếu app vẫn ra số khác
    thì khác biệt nằm ở chỗ ghép — chỉ có cách dựng nguyên ``FaceController``
    như ``main.py`` rồi đọc thẳng dict mà giao diện nhận được.
    """
    rule("G. Chạy đúng đường của app: FaceController.identify_from_preview()")
    controller = None
    try:
        from attendance_client import AttendanceHttpClient
        from embedding_store import EmbeddingStore
        from env import NativeAppConfig
        from face_controller import FaceController

        cfg = NativeAppConfig()
        store = EmbeddingStore(
            host=cfg.chroma_host,
            port=cfg.chroma_port,
            collection_name=cfg.chroma_collection,
        )
        attendance = AttendanceHttpClient(cfg.checkin_url, cfg.checkout_url)
        controller = FaceController(cfg, store, attendance)
        print(f"  backend={controller.backend_name}  model_name={controller.model_name!r}")
        print(f"  engine={type(controller.face_engine).__name__}")
        rec = getattr(controller.face_engine, "recognizer", None)
        app_obj = getattr(controller.face_engine, "app", None)
        if app_obj is not None:
            rec = getattr(app_obj, "recognizer", rec)
        if rec is not None:
            print(f"  recognizer={type(rec).__name__}  model={getattr(rec, 'model_path', '?')}")
        print(f"  liveness={type(controller.liveness).__name__}")

        print(f"\n>>> ĐỨNG TRƯỚC CAMERA — chờ tối đa {wait:.0f} giây <<<\n")
        deadline = time.time() + wait
        res = None
        while time.time() < deadline:
            controller.refresh_preview_frame()
            res = controller.identify_from_preview()
            if res.get("ok"):
                break
            time.sleep(0.2)  # đừng nện Chroma 30 giây liền khi chưa ai đứng vào
        print("  Dict giao diện nhận được:")
        for key in sorted((res or {}).keys()):
            if key == "embedding":
                continue
            print(f"    {key:16s} = {(res or {})[key]}")
        if res and res.get("ok"):
            print(
                f"\n  --> Giao diện sẽ hiện: Match {float(res.get('match_percent') or 0):.1f}% | "
                f"Real {float(res.get('liveness_score') or 0):.1f}%"
            )
    except Exception as exc:
        print(f"  [!] Không dựng được FaceController: {exc}")
    finally:
        if controller is not None:
            try:
                controller.close()
            except Exception:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", help="Dùng ảnh có sẵn thay vì mở camera")
    parser.add_argument(
        "--recognizer",
        choices=["ghostface", "arcface"],
        help="Ép recognizer; mặc định lấy đúng cái app đang chạy (APP_NATIVE_RECOGNIZER)",
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=20.0,
        help="Số giây chờ có người ra trước camera (mặc định 20)",
    )
    parser.add_argument(
        "--app",
        action="store_true",
        help="Chạy thêm mục G: dựng FaceController như main.py và gọi identify thật",
    )
    args = parser.parse_args()

    recognizer = args.recognizer or active_recognizer()

    dump_config()
    frame, rknn_faces = acquire(args)
    cv2.imwrite("diag_frame.jpg", frame)
    print("  (đã lưu diag_frame.jpg)")

    rknn_face, onnx_face = report_detection(frame, rknn_faces)
    face = rknn_face or onnx_face
    emb = compare_embeddings(frame, face, recognizer)
    probe_liveness(frame, face)
    inspect_store()
    query_store(emb)
    if args.app:
        run_app_path(args.wait)

    rule("Xong. Gửi lại toàn bộ output ở trên cùng 3 file diag_*.jpg")


if __name__ == "__main__":
    main()
