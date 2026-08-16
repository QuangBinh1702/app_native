from __future__ import annotations

from typing import Any

from module.face_liveness import LivenessResult

DECISION_KNOWN = "KNOWN"
DECISION_UNKNOWN = "UNKNOWN"
DECISION_AMBIGUOUS = "AMBIGUOUS"
DECISION_FAKE = "FAKE"

_UNKNOWN_NAMES = {"Người lạ", "Unknown", None}


def _pct(value: float) -> int:
    return int(round(float(value) * 100))


def _base_result(
    detection: dict[str, Any], liveness_result: LivenessResult
) -> dict[str, Any]:
    return {
        "bbox": [int(v) for v in detection["bbox"]],
        "score": float(detection.get("score", 0.0)),
        "keypoints": detection.get("keypoints"),
        "status": "REAL" if liveness_result.is_real else "FAKE",
        "liveness_score": float(liveness_result.real_score),
        "fake_score": float(liveness_result.fake_score),
        "name": "Unknown",
        "confidence": 0.0,
        "member_id": None,
        "decision": DECISION_UNKNOWN,
        "display_label": "Người lạ",
    }


def build_face_decision(
    detection: dict[str, Any],
    liveness_result: LivenessResult,
    recognition: dict[str, Any] | None = None,
    debug_enabled: bool = False,
) -> dict[str, Any]:
    recognition = recognition or {}
    result = _base_result(detection, liveness_result)

    debug_best_name = recognition.get("debug_best_name", recognition.get("name"))
    debug_best_score = float(
        recognition.get("debug_best_score", recognition.get("confidence", 0.0)) or 0.0
    )
    result["debug_best_name"] = debug_best_name
    result["debug_best_score"] = debug_best_score
    if "debug_second_name" in recognition:
        result["debug_second_name"] = recognition["debug_second_name"]
    if "debug_second_score" in recognition:
        result["debug_second_score"] = recognition["debug_second_score"]
    if "debug_margin" in recognition:
        result["debug_margin"] = recognition["debug_margin"]

    if not liveness_result.is_real:
        result["decision"] = DECISION_FAKE
        result["status"] = "FAKE"
        result["display_label"] = (
            f"GIẢ MẠO {_pct(liveness_result.fake_score)}%"
        )
        if debug_enabled:
            log_face_decision(result)
        return result

    confidence = float(recognition.get("confidence", 0.0) or 0.0)
    result["confidence"] = confidence

    if recognition.get("ambiguous"):
        result["decision"] = DECISION_AMBIGUOUS
        result["display_label"] = f"Cần xác minh {_pct(confidence)}%"
    elif (
        recognition.get("member_id") is not None
        and recognition.get("name") not in _UNKNOWN_NAMES
    ):
        result["decision"] = DECISION_KNOWN
        result["name"] = recognition["name"]
        result["member_id"] = recognition["member_id"]
        result["display_label"] = f"{recognition['name']} {_pct(confidence)}%"
    else:
        result["decision"] = DECISION_UNKNOWN
        result["display_label"] = "Người lạ"

    if debug_enabled:
        log_face_decision(result)
    return result


def log_face_decision(result: dict[str, Any]) -> None:
    margin = result.get("debug_margin")
    margin_part = f" margin={float(margin):.2f}" if margin is not None else ""
    second_name = result.get("debug_second_name")
    second_score = result.get("debug_second_score")
    second_part = ""
    if second_name is not None and second_score is not None:
        second_part = f" second={second_name} second_score={float(second_score):.2f}"
    print(
        "[Decision] "
        f"live={float(result.get('liveness_score', 0.0)):.2f} "
        f"fake={float(result.get('fake_score', 0.0)):.2f} "
        f"decision={result.get('decision')} "
        f"best={result.get('debug_best_name')} "
        f"score={float(result.get('debug_best_score', 0.0)):.2f}"
        f"{second_part}"
        f"{margin_part} "
        f"final={result.get('display_label')}"
    )
