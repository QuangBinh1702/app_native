"""Camera + ONNX/RKNN vision + Chroma + HTTP attendance orchestration."""

import threading
import time
from datetime import datetime
from typing import Any

import cv2
import numpy as np

import config.settings as settings
from attendance_client import AttendanceHttpClient
from config.settings import LIVENESS_CROP_SCALE
from embedding_store import EmbeddingStore
from env import NativeAppConfig
from module.camera_utils import open_camera
from module.face_liveness.liveness_capture import capture as liveness_capture
from module.face_liveness.liveness_contract import crop_liveness_face
from module.identify_log import identify_log
from module.pipeline import FaceRecognitionPipeline
from vision_backend import create_liveness_detector, resolve_backend
from vision_onnx import NativeOnnxFaceEngine


class FaceController:
    def __init__(
        self,
        cfg: NativeAppConfig,
        store: EmbeddingStore,
        attendance: AttendanceHttpClient,
    ):
        self.cfg = cfg
        self.store = store
        self.attendance = attendance

        self.camera = open_camera()
        if self.camera is None:
            raise RuntimeError("Không mở được camera")

        backend = resolve_backend(cfg.ai_backend)
        self.backend_name = backend
        if backend == "onnx":
            self.face_engine: Any = NativeOnnxFaceEngine(cfg.recognizer)
            self.model_name = self.face_engine.model_name
        else:
            pipeline_model = "ghostfacenet" if cfg.recognizer == "ghostface" else "arcface"
            self.face_engine = FaceRecognitionPipeline(model_name=pipeline_model)
            self.model_name = getattr(self.face_engine, "model_name", "ghostfacenet")

        self.liveness = create_liveness_detector()
        self.last_identified_result: dict[str, Any] | None = None

        self._lock = threading.RLock()
        self._latest_frame: np.ndarray | None = None
        self._preview_seq = 0
        self._last_jpeg: bytes | None = None
        # Ảnh minh chứng cho giao diện: đúng khung hình vừa gửi kèm lên web,
        # nhưng cắt quanh khuôn mặt và lật gương cho khớp với những gì người
        # đứng trước máy nhìn thấy trong ô camera.
        self._last_face_jpeg: bytes | None = None
        self._preview_running = False
        self._preview_thread: threading.Thread | None = None

        self._last_identified: dict[str, Any] | None = None

    def clear_identification(self) -> None:
        """Quên người vừa nhận diện.

        Rời màn hình check-in/check-out là kết thúc lượt của người đó. Nếu
        không xoá, người kế tiếp mở lại màn hình sẽ thấy sẵn tên người trước
        và có thể check-in nhầm cho họ.
        """
        with self._lock:
            self.last_identified_result = None
            self._last_identified = None
            self._last_jpeg = None
            self._last_face_jpeg = None

    def start_preview(self) -> None:
        with self._lock:
            if self._preview_running:
                return
            self._preview_running = True
            self._preview_thread = threading.Thread(
                target=self._preview_loop, daemon=True
            )
            self._preview_thread.start()

    def _preview_loop(self) -> None:
        while self._preview_running:
            # camera.read() already blocks until the driver has the next frame,
            # so an unconditional sleep only capped the rate at 1/(read+30ms).
            # Back off solely when the camera hiccups, to avoid a busy spin.
            if not self.refresh_preview_frame():
                time.sleep(0.03)

    def refresh_preview_frame(self) -> bool:
        ok, frame = self.camera.read()
        if not ok or frame is None:
            return False
        # cv2 hands back a freshly allocated array on every read, and the frame
        # is only ever rebound here — never written in place — so consumers can
        # share it. Copying a 1920x1080 BGR frame costs ~6 MB of memcpy per
        # read, which the RK3588S cannot afford 30 times a second.
        with self._lock:
            self._latest_frame = frame
            self._preview_seq += 1
        return True

    def get_preview_bgr(self) -> np.ndarray | None:
        with self._lock:
            return self._latest_frame

    def get_preview_with_seq(self) -> tuple[np.ndarray | None, int]:
        """Frame plus its sequence number, so the UI can skip redraws."""
        with self._lock:
            return self._latest_frame, self._preview_seq

    def close(self) -> None:
        self._preview_running = False
        if self._preview_thread and self._preview_thread.is_alive():
            self._preview_thread.join(timeout=1.0)
        release = getattr(self.camera, "release", None)
        if callable(release):
            release()
        release_eng = getattr(self.face_engine, "release", None)
        if callable(release_eng):
            release_eng()
        liveness_release = getattr(self.liveness, "release", None)
        if callable(liveness_release):
            liveness_release()
        close_attendance = getattr(self.attendance, "close", None)
        if callable(close_attendance):
            close_attendance()
        identify_log.close()

    @staticmethod
    def _valid_embedding(emb: np.ndarray | None) -> bool:
        if emb is None:
            return False
        e = np.asarray(emb, dtype=np.float32).flatten()
        return (
            e.size > 0 and bool(np.all(np.isfinite(e))) and float(np.linalg.norm(e)) > 0
        )

    @staticmethod
    def _normalize(emb: np.ndarray) -> np.ndarray:
        e = np.asarray(emb, dtype=np.float32).flatten()
        n = float(np.linalg.norm(e))
        return e / n

    @staticmethod
    def _distance_to_percent(distance: float | None) -> float | None:
        if distance is None:
            return None
        d = float(distance)
        # Raw Cosine Similarity: 1.0 - Cosine Distance
        sim = 1.0 - d
        return max(0.0, min(100.0, sim * 100.0))

    def _log_identify_result(
        self,
        *,
        label: str,
        distance: float | None,
        liveness: dict[str, Any] | None,
        candidate: str | None = None,
    ) -> None:
        percent = self._distance_to_percent(distance)
        distance_text = "none" if distance is None else f"{distance:.4f}"
        percent_text = "none" if percent is None else f"{percent:.2f}%"
        liv = liveness or {}
        real = float(liv.get("real_score", 0.0)) * 100.0
        fake = float(liv.get("fake_score", 0.0)) * 100.0
        candidate_text = candidate or "none"
        print(
            "[Identify] "
            f"{label} | candidate={candidate_text} | distance={distance_text} | "
            f"match={percent_text} | threshold={self.cfg.match_max_distance:.4f} | "
            f"real={real:.2f}% | fake={fake:.2f}%"
        )

    def _encode_last_jpeg(
        self, frame: np.ndarray, bbox: Any | None = None
    ) -> None:
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        if ok:
            self._last_jpeg = buf.tobytes()
        else:
            self._last_jpeg = None
        self._last_face_jpeg = self._encode_face_thumb(frame, bbox)

    @staticmethod
    def _encode_face_thumb(
        frame: np.ndarray, bbox: Any | None, size: int = 192
    ) -> bytes | None:
        """Ảnh vuông quanh khuôn mặt, cỡ tem, để hiện trong thông báo.

        Cố ý nhỏ và mã hoá riêng: bản gửi lên web là nguyên khung Full HD, đưa
        thẳng vào giao diện thì mỗi lần vẽ lại toast là một lần Qt phải thu nhỏ
        ảnh 1920x1080 — quá đắt trên RK3588S.
        """
        if bbox is None:
            return None
        try:
            x1, y1, x2, y2 = (int(round(float(v))) for v in list(bbox)[:4])
        except (TypeError, ValueError):
            return None

        h, w = frame.shape[:2]
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        # Ô vuông rộng hơn khung mặt một chút: cắt sát quá thì mất cằm và tóc,
        # ảnh trông như bị xén nhầm.
        half = max(x2 - x1, y2 - y1) * 0.72
        sx1 = max(0, int(cx - half))
        sy1 = max(0, int(cy - half * 1.06))
        sx2 = min(w, int(cx + half))
        sy2 = min(h, int(cy + half * 1.06))
        if sx2 - sx1 < 16 or sy2 - sy1 < 16:
            return None

        crop = cv2.resize(
            frame[sy1:sy2, sx1:sx2], (size, size), interpolation=cv2.INTER_AREA
        )
        # Ô camera trên giao diện được lật gương, nên ảnh minh chứng cũng phải
        # lật — không thì người dùng thấy một khuôn mặt "ngược" với cái họ vừa
        # nhìn và tưởng là ảnh của người khác.
        crop = cv2.flip(crop, 1)
        ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        return buf.tobytes() if ok else None

    def get_evidence_jpeg(self) -> bytes | None:
        """Ảnh khuôn mặt của lượt nhận diện gần nhất (None nếu chưa có)."""
        with self._lock:
            return self._last_face_jpeg

    def process_face_frame(
        self,
        frame: np.ndarray,
        source: str = "identify",
        timings: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Detect + liveness + embedding; no Chroma / HTTP.

        ``source`` chỉ dùng để gắn nhãn mẫu khi bật thu thập dữ liệu liveness;
        nó không ảnh hưởng gì tới quyết định nhận diện. ``timings``, nếu có,
        nhận thời gian từng bước tính bằng ms để ghi số liệu.
        """
        t0 = time.perf_counter()
        faces = self.face_engine.detect_faces(frame)
        if timings is not None:
            # detect_faces tính luôn embedding cho khuôn mặt tìm được, nên số
            # này là thời gian gộp của cả hai bước — không tách riêng được.
            timings["detect_ms"] = (time.perf_counter() - t0) * 1000.0
        if len(faces) == 0:
            return {
                "ok": False,
                "status": "no_face",
                "message": "Không tìm thấy khuôn mặt",
            }
        if len(faces) > 1:
            return {
                "ok": False,
                "status": "multiple_faces",
                "message": "Phát hiện nhiều khuôn mặt",
            }
        face = faces[0]
        t0 = time.perf_counter()
        crop = crop_liveness_face(frame, face.get("bbox"), LIVENESS_CROP_SCALE)
        liv = self.liveness.predict(crop)
        if timings is not None:
            timings["liveness_ms"] = (time.perf_counter() - t0) * 1000.0
        # Ghi lại mẫu để về sau chọn ngưỡng bằng số liệu. Mặc định tắt, và khi
        # tắt thì hàm này thoát ngay ở dòng đầu — không tốn gì trên máy chạy
        # thật. Đặt ngay sau predict() để lưu đúng ảnh model vừa nhìn thấy, kể
        # cả những lượt bị từ chối.
        if liveness_capture.enabled:
            liveness_capture.record(
                frame=frame,
                bbox=face.get("bbox"),
                crop=crop,
                result=liv,
                source=source,
            )
        liveness = {
            "is_real": bool(liv.is_real),
            "real_score": float(liv.real_score),
            "fake_score": float(liv.fake_score),
        }
        if not liv.is_real:
            # Vẫn giữ lại ảnh khuôn mặt: một lượt bị từ chối vì nghi giả mạo là
            # đúng lúc người vận hành cần nhìn thấy máy đã chụp được cái gì.
            self._last_face_jpeg = self._encode_face_thumb(frame, face.get("bbox"))
            # "Không đạt liveness" là ngôn ngữ kỹ thuật, người dùng đứng trước
            # máy không hiểu phải làm gì. Nói thẳng là nghi ngờ giả mạo và chỉ
            # ra cách xử lý.
            return {
                "ok": False,
                "status": "fake_face",
                "message": (
                    "CẢNH BÁO GIẢ MẠO: nghi ảnh chụp hoặc màn hình điện thoại. "
                    "Hãy để người thật đứng trước camera."
                ),
                "is_real": False,
                "liveness": liveness,
                "liveness_score": float(liv.real_score) * 100.0,
                "fake_percent": float(liv.fake_score) * 100.0,
            }
        emb = face.get("embedding")
        if not self._valid_embedding(emb):
            return {
                "ok": False,
                "status": "no_embedding",
                "message": "Không trích xuất được embedding",
                "liveness": liveness,
            }
        emb_n = self._normalize(np.asarray(emb))
        self._encode_last_jpeg(frame, face.get("bbox"))
        return {
            "ok": True,
            "status": "ok",
            "message": "OK",
            "embedding": emb_n,
            "liveness": liveness,
        }

    def identify_from_preview(self, action: str = "") -> dict[str, Any]:
        """Nhận diện trên khung hình mới nhất và ghi một dòng số liệu.

        ``action`` (check_in / check_out) chỉ để ghi vào số liệu. Mọi lượt đều
        được ghi, kể cả lượt thất bại hay ném lỗi — đó cũng là số liệu cần đếm.
        """
        started_at = datetime.now()
        t0 = time.perf_counter()
        timings: dict[str, float] = {}
        result: dict[str, Any] | None = None
        try:
            result = self._identify(timings)
            return result
        finally:
            timings["total_ms"] = (time.perf_counter() - t0) * 1000.0
            identify_log.record(
                started_at=started_at,
                action=action,
                result=result,
                timings=timings,
            )

    def _identify(self, timings: dict[str, float]) -> dict[str, Any]:
        with self._lock:
            frame = self._latest_frame
            if frame is None:
                if not self.refresh_preview_frame():
                    return {
                        "ok": False,
                        "status": "no_frame",
                        "message": "Không đọc được ảnh từ camera",
                    }
                frame = self._latest_frame
            if frame is None:
                return {"ok": False, "status": "no_frame", "message": "Không có khung hình"}
            frame = frame.copy()

        proc = self.process_face_frame(frame, timings=timings)
        if not proc["ok"]:
            self._last_identified = None
            return {**proc, "ok": False}

        emb = proc["embedding"]
        # Use voting mechanism from settings
        t0 = time.perf_counter()
        best = self.store.find_best_match(
            embedding=emb,
            n_results=settings.VOTING_K,
            min_votes=settings.VOTING_MIN_VOTES,
            model_name=self.model_name,
        )
        timings["match_ms"] = (time.perf_counter() - t0) * 1000.0

        distance = best.distance if best else None
        candidate = f"{best.user_name}#{best.user_id}" if best else None

        # Check if matched based on threshold
        is_matched = best is not None and best.distance <= self.cfg.match_max_distance

        # Create the result object
        res_obj = {
            "user_id": best.user_id if is_matched else None,
            "user_name": best.user_name if is_matched else "Người lạ",
            "distance": distance,
            "match_percent": self._distance_to_percent(distance),
            "liveness_score": float(proc.get("liveness", {}).get("real_score", 0.0)) * 100.0,
            "is_real": proc.get("liveness", {}).get("is_real", False),
            "timestamp": time.time(),
            "matched": is_matched
        }
        
        if not is_matched:
            self._last_identified = None
            self.last_identified_result = res_obj
            self._log_identify_result(
                label="unknown",
                candidate=candidate,
                distance=distance,
                liveness=proc.get("liveness"),
            )
            return {
                "ok": True,
                "matched": False,
                **res_obj,
                "message": "Người lạ",
            }

        self.last_identified_result = res_obj
        self._last_identified = self.last_identified_result
        
        self._log_identify_result(
            label="matched",
            candidate=candidate,
            distance=distance,
            liveness=proc.get("liveness"),
        )
        return {
            "ok": True,
            "matched": True,
            **self.last_identified_result,
            "liveness": proc.get("liveness"),
            "message": f"Đã nhận diện {best.user_name}",
        }

    def register_user(self, user_id: int, user_name: str) -> dict[str, Any]:
        name = (user_name or "").strip()
        if not name:
            return {"ok": False, "message": "Vui lòng nhập tên"}
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return {"ok": False, "message": "user_id không hợp lệ"}

        with self._lock:
            frame = self._latest_frame
            if frame is None:
                if not self.refresh_preview_frame():
                    return {"ok": False, "message": "Không đọc được ảnh từ camera"}
                frame = self._latest_frame
            if frame is None:
                return {"ok": False, "message": "Không có khung hình"}
            frame = frame.copy()

        proc = self.process_face_frame(frame)
        if not proc["ok"]:
            return {**proc, "ok": False}

        emb = proc["embedding"]
        dup = self.store.find_best_match(emb, model_name=self.model_name)
        if (
            dup is not None
            and dup.distance <= self.cfg.duplicate_max_distance
            and dup.user_id != uid
        ):
            print(
                "[Register] duplicate allowed | "
                f"target={uid} | nearest={dup.user_id} | distance={dup.distance:.4f}"
            )

        self.store.upsert_user(uid, name, emb, model_name=self.model_name)
        return {
            "ok": True,
            "message": f"Đã đăng ký / cập nhật {name} (id={uid})",
            "user_id": uid,
            "user_name": name,
        }

    def capture_embedding_sample(self) -> dict[str, Any]:
        """Lấy 1 frame từ preview, chạy detect+liveness+embed; không ghi DB."""
        with self._lock:
            frame = self._latest_frame
            if frame is None:
                if not self.refresh_preview_frame():
                    return {
                        "ok": False,
                        "status": "no_frame",
                        "message": "Không đọc được ảnh",
                    }
                frame = self._latest_frame
            if frame is None:
                return {
                    "ok": False,
                    "status": "no_frame",
                    "message": "Không có khung hình",
                }
            frame = frame.copy()
        return self.process_face_frame(frame, source="register")

    def capture_embedding_batch(self, batch_size: int) -> dict[str, Any]:
        """Capture and process a small registration batch."""
        embeddings: list[np.ndarray] = []
        failures: list[str] = []
        for _ in range(max(1, int(batch_size))):
            sample = self.capture_embedding_sample()
            if sample.get("ok"):
                embeddings.append(sample["embedding"])
            else:
                failures.append(
                    str(sample.get("message") or sample.get("status") or "Bỏ qua frame")
                )
            time.sleep(0.01)

        return {
            "ok": bool(embeddings),
            "embeddings": embeddings,
            "accepted": len(embeddings),
            "failed": len(failures),
            "message": failures[-1] if failures else "OK",
        }

    def register_user_from_embeddings(
        self,
        user_id: int,
        user_name: str,
        embeddings: list[np.ndarray],
    ) -> dict[str, Any]:
        """Save each embedding as a separate sample (Multi-embedding strategy)."""
        name = (user_name or "").strip()
        if not name:
            return {"ok": False, "message": "Vui lòng nhập tên"}
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return {"ok": False, "message": "user_id không hợp lệ"}
        if not embeddings:
            return {"ok": False, "message": "Chưa thu được embedding nào"}

        # Store each sample individually
        for emb in embeddings:
            emb_n = self._normalize(emb)
            self.store.add_embedding(uid, name, emb_n, model_name=self.model_name)

        return {
            "ok": True,
            "message": f"Đã đăng ký {name} (id={uid}) với {len(embeddings)} ảnh mẫu",
            "user_id": uid,
            "user_name": name,
            "samples": len(embeddings),
        }

    def clock_in(self) -> dict[str, Any]:
        if not self.attendance.urls_configured():
            return {"success": False, "message": "Thiếu URL check-in/check-out trong .env"}
            
        res = self.last_identified_result
        if not res or time.time() - res.get("timestamp", 0) > 30.0:
            return {"success": False, "message": "Hãy nhận diện trước (Identify)"}
            
        if not self._last_identified:
            return {"success": False, "message": "Không thể thực hiện cho người lạ (Stranger)"}
            
        if not res.get("is_real", False):
            return {"success": False, "message": "Cảnh báo: Phát hiện giả mạo, không thể check-in!"}

        return self.attendance.check_in(
            user_id=res["user_id"],
            user_name=res["user_name"],
            image_jpeg=self._last_jpeg,
        )

    def clock_out(self) -> dict[str, Any]:
        if not self.attendance.urls_configured():
            return {"success": False, "message": "Thiếu URL check-in/check-out trong .env"}
            
        res = self.last_identified_result
        if not res or time.time() - res.get("timestamp", 0) > 30.0:
            return {"success": False, "message": "Hãy nhận diện trước (Identify)"}
            
        if not self._last_identified:
            return {"success": False, "message": "Không thể thực hiện cho người lạ (Stranger)"}
            
        if not res.get("is_real", False):
            return {"success": False, "message": "Cảnh báo: Phát hiện giả mạo, không thể check-out!"}

        return self.attendance.check_out(
            user_id=res["user_id"],
            user_name=res["user_name"],
            image_jpeg=self._last_jpeg,
        )

    def get_all_members(self) -> list[dict[str, Any]]:
        """Lấy danh sách thành viên và gộp nhóm theo user_id."""
        try:
            raw_members = self.store.get_all_users()
            grouped = {}
            for m in raw_members:
                uid = m.get("user_id")
                if uid not in grouped:
                    grouped[uid] = {
                        "user_id": uid,
                        "user_name": m.get("user_name"),
                        "sample_count": 0
                    }
                grouped[uid]["sample_count"] += 1
            # Sort by ID
            return sorted(list(grouped.values()), key=lambda x: x["user_id"])
        except Exception as e:
            print(f"[FaceController] Lỗi lấy danh sách thành viên: {e}")
            return []

    def delete_member(self, user_id: int) -> bool:
        """Xóa thành viên khỏi store."""
        try:
            self.store.delete_user(user_id)
            return True
        except Exception as e:
            print(f"[FaceController] Lỗi xóa thành viên {user_id}: {e}")
            return False
