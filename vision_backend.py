"""Liveness + backend resolution (tránh import cả manual_attendance.service / DB)."""

from __future__ import annotations

from config.settings import USE_NPU
from module.face_liveness.liveness_minifasnet_onnx import MiniFASNetONNXLiveness
from module.face_liveness.liveness_minifasnet_rknn import MiniFASNetRKNNLiveness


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
