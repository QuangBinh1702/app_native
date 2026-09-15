import csv
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import face_controller
from embedding_store import MatchResult
from module.identify_log import FIELDS, IdentifyLog, build_row, log_path


def _read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


class BuildRowTests(unittest.TestCase):
    started = datetime(2026, 9, 15, 14, 32, 5, 123000)

    def test_matched_result(self):
        row = build_row(
            started_at=self.started,
            action="check_in",
            result={
                "ok": True,
                "matched": True,
                "user_id": 12,
                "user_name": "Điền",
                "match_percent": 68.8,
                "liveness_score": 98.0,
                "is_real": True,
            },
            timings={"detect_ms": 85.21, "liveness_ms": 12.4, "match_ms": 30.1, "total_ms": 131.0},
        )
        self.assertEqual(list(row), FIELDS)
        self.assertEqual(row["timestamp"], "2026-09-15 14:32:05.123")
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["matched"], "1")
        self.assertEqual(row["user_id"], "12")
        self.assertEqual(row["user_name"], "Điền")
        self.assertEqual(row["match_percent"], "68.80")
        self.assertEqual(row["is_real"], "1")
        self.assertEqual(row["real_percent"], "98.00")
        self.assertEqual(row["detect_ms"], "85.2")

    def test_stranger_keeps_percent_but_not_name(self):
        row = build_row(
            started_at=self.started,
            action="check_out",
            result={
                "ok": True,
                "matched": False,
                "user_id": None,
                "user_name": "Người lạ",
                "match_percent": 41.5,
                "liveness_score": 97.0,
                "is_real": True,
            },
            timings={},
        )
        self.assertEqual(row["matched"], "0")
        self.assertEqual(row["user_id"], "")
        self.assertEqual(row["user_name"], "")
        self.assertEqual(row["match_percent"], "41.50")
        self.assertEqual(row["match_ms"], "")

    def test_fake_face_has_no_match_columns(self):
        row = build_row(
            started_at=self.started,
            action="check_in",
            result={
                "ok": False,
                "status": "fake_face",
                "is_real": False,
                "liveness": {"is_real": False, "real_score": 0.1, "fake_score": 0.9},
                "liveness_score": 10.0,
            },
            timings={"detect_ms": 80.0, "liveness_ms": 12.0, "total_ms": 95.0},
        )
        self.assertEqual(row["status"], "fake_face")
        self.assertEqual(row["is_real"], "0")
        self.assertEqual(row["real_percent"], "10.00")
        self.assertEqual(row["match_percent"], "")

    def test_no_face_leaves_liveness_empty(self):
        row = build_row(
            started_at=self.started,
            action="check_in",
            result={"ok": False, "status": "no_face", "message": "x"},
            timings={"detect_ms": 70.0, "total_ms": 71.0},
        )
        self.assertEqual(row["status"], "no_face")
        self.assertEqual(row["is_real"], "")
        self.assertEqual(row["real_percent"], "")

    def test_exception_is_logged_as_error(self):
        row = build_row(
            started_at=self.started, action="check_in", result=None, timings={}
        )
        self.assertEqual(row["status"], "error")


class IdentifyLogWriterTests(unittest.TestCase):
    def test_rows_go_to_one_file_per_day_with_a_single_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = IdentifyLog(directory=tmp)
            day1 = datetime(2026, 9, 15, 23, 59, 59)
            day2 = datetime(2026, 9, 16, 0, 0, 1)
            for started in (day1, day1, day2):
                log.record(
                    started_at=started,
                    action="check_in",
                    result={"ok": False, "status": "no_face"},
                    timings={"total_ms": 1.0},
                )
            log.close()

            path1 = log_path(Path(tmp), day1)
            path2 = log_path(Path(tmp), day2)
            self.assertEqual(path1, Path(tmp) / "2026-09" / "identify_2026-09-15.csv")
            self.assertEqual(len(_read_rows(path1)), 2)
            self.assertEqual(len(_read_rows(path2)), 1)
            self.assertEqual(_read_rows(path1)[0]["action"], "check_in")

            raw = path1.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(raw.count(b"\xef\xbb\xbf"), 1)
            self.assertEqual(raw.count(b"timestamp"), 1)

    def test_appending_to_an_existing_file_does_not_repeat_header_or_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            started = datetime(2026, 9, 15, 8, 0, 0)
            for _ in range(2):  # hai lần mở app trong cùng một ngày
                log = IdentifyLog(directory=tmp)
                log.record(started_at=started, action="check_in", result=None, timings={})
                log.close()
            raw = log_path(Path(tmp), started).read_bytes()
            self.assertEqual(raw.count(b"\xef\xbb\xbf"), 1)
            self.assertEqual(raw.count(b"timestamp"), 1)
            self.assertEqual(len(_read_rows(log_path(Path(tmp), started))), 2)


class VietnameseTextTests(unittest.TestCase):
    NAMES = [
        "Nguyễn Văn Điền",
        "Trần Thị Hiệp",
        "Đặng Quốc Việt",
        "Huỳnh Thị Ỷ Ưng",
        "Phạm, Ngọc Ánh",  # dấu phẩy trong tên không được tách thành hai cột
        "àáảãạ ằắẳẵặ ầấẩẫậ èéẻẽẹ ềếểễệ ìíỉĩị òóỏõọ ồốổỗộ ờớởỡợ ùúủũụ ừứửữự ỳýỷỹỵ đĐ",
    ]

    def test_vietnamese_names_round_trip_across_two_app_runs(self):
        started = datetime(2026, 9, 15, 9, 0, 0)
        with tempfile.TemporaryDirectory() as tmp:
            # Hai lần mở app trong cùng một ngày: lần hai ghi nối vào file cũ.
            for chunk in (self.NAMES[:3], self.NAMES[3:]):
                log = IdentifyLog(directory=tmp)
                for i, name in enumerate(chunk):
                    log.record(
                        started_at=started,
                        action="check_in",
                        result={"ok": True, "matched": True, "user_id": i, "user_name": name},
                        timings={},
                    )
                log.close()

            path = log_path(Path(tmp), started)
            raw = path.read_bytes()
            # BOM đúng một lần ở đầu file — Excel dựa vào nó để nhận ra UTF-8.
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(raw.count(b"\xef\xbb\xbf"), 1)
            raw.decode("utf-8-sig")  # ném lỗi nếu có byte không phải UTF-8

            rows = _read_rows(path)
            self.assertEqual([r["user_name"] for r in rows], self.NAMES)
            self.assertTrue(all(len(r) == len(FIELDS) for r in rows))


class ControllerLoggingTests(unittest.TestCase):
    def _controller(self, *, real_score: float, faces: int = 1):
        ctrl = face_controller.FaceController.__new__(face_controller.FaceController)
        ctrl._lock = threading.RLock()
        ctrl._latest_frame = np.zeros((480, 640, 3), dtype=np.uint8)
        ctrl._last_identified = None
        ctrl.last_identified_result = None
        ctrl._last_jpeg = None
        ctrl._last_face_jpeg = None
        ctrl.model_name = "ghostfacenet"
        ctrl.cfg = SimpleNamespace(match_max_distance=0.45)
        face = {"bbox": [200, 120, 360, 320], "embedding": np.ones(512, dtype=np.float32)}
        ctrl.face_engine = SimpleNamespace(detect_faces=lambda _f: [face] * faces)
        ctrl.liveness = SimpleNamespace(
            predict=lambda _c: SimpleNamespace(
                is_real=real_score >= 0.5, real_score=real_score, fake_score=1 - real_score
            )
        )
        ctrl.store = SimpleNamespace(
            find_best_match=lambda **_kw: MatchResult(user_id=7, user_name="Lộc", distance=0.3)
        )
        return ctrl

    def _run(self, ctrl, action="check_in"):
        with tempfile.TemporaryDirectory() as tmp:
            log = IdentifyLog(directory=tmp)
            with patch.object(face_controller, "identify_log", log):
                result = ctrl.identify_from_preview(action)
            log.close()
            files = list(Path(tmp).rglob("*.csv"))
            self.assertEqual(len(files), 1)
            return result, _read_rows(files[0])

    def test_matched_identify_writes_all_timings(self):
        result, rows = self._run(self._controller(real_score=0.98))
        self.assertTrue(result["matched"])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["action"], "check_in")
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["user_name"], "Lộc")
        self.assertEqual(row["match_percent"], "70.00")
        self.assertEqual(row["real_percent"], "98.00")
        for col in ("detect_ms", "liveness_ms", "match_ms", "total_ms"):
            self.assertNotEqual(row[col], "", col)

    def test_fake_face_is_logged_without_match_time(self):
        _result, rows = self._run(self._controller(real_score=0.1), action="check_out")
        row = rows[0]
        self.assertEqual(row["status"], "fake_face")
        self.assertEqual(row["is_real"], "0")
        self.assertEqual(row["match_ms"], "")
        self.assertNotEqual(row["liveness_ms"], "")

    def test_exception_still_writes_an_error_row(self):
        ctrl = self._controller(real_score=0.98)

        def boom(**_kw):
            raise RuntimeError("Chroma down")

        ctrl.store = SimpleNamespace(find_best_match=boom)
        with tempfile.TemporaryDirectory() as tmp:
            log = IdentifyLog(directory=tmp)
            with patch.object(face_controller, "identify_log", log):
                with self.assertRaises(RuntimeError):
                    ctrl.identify_from_preview("check_in")
            log.close()
            row = _read_rows(next(Path(tmp).rglob("*.csv")))[0]
        self.assertEqual(row["status"], "error")
        self.assertNotEqual(row["total_ms"], "")


if __name__ == "__main__":
    unittest.main()
