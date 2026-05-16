"""RGA crop/resize wrapper with OpenCV fallback."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

import cv2
import numpy as np

from config.settings import RGA_CORE_MASK, RGA_HELPER_PATH, RGA_LIB_PATH, USE_RGA


def expand_and_clip_bbox(
    bbox: list[float] | tuple[float, float, float, float],
    frame_shape: tuple[int, ...],
    scale: float = 1.0,
) -> tuple[int, int, int, int]:
    """Expand a bbox from its center and clip it to frame bounds."""
    frame_h, frame_w = frame_shape[:2]
    x1, y1, x2, y2 = [float(v) for v in bbox]

    width = max(1.0, x2 - x1)
    height = max(1.0, y2 - y1)
    center_x = x1 + (width / 2.0)
    center_y = y1 + (height / 2.0)

    scaled_w = width * max(scale, 1.0)
    scaled_h = height * max(scale, 1.0)

    clipped_x1 = max(0, int(round(center_x - (scaled_w / 2.0))))
    clipped_y1 = max(0, int(round(center_y - (scaled_h / 2.0))))
    clipped_x2 = min(frame_w, int(round(center_x + (scaled_w / 2.0))))
    clipped_y2 = min(frame_h, int(round(center_y + (scaled_h / 2.0))))

    if clipped_x2 <= clipped_x1:
        clipped_x2 = min(frame_w, clipped_x1 + 1)
    if clipped_y2 <= clipped_y1:
        clipped_y2 = min(frame_h, clipped_y1 + 1)

    return clipped_x1, clipped_y1, clipped_x2, clipped_y2


class RGACropResize:
    """Best-effort RGA wrapper that transparently falls back to OpenCV."""

    def __init__(self, lib_path: str | None = None, enabled: bool = True):
        self.lib_path = lib_path or RGA_LIB_PATH
        self.enabled = enabled and USE_RGA
        self.helper_path = os.getenv("RGA_HELPER_PATH", RGA_HELPER_PATH)
        self.core_mask = RGA_CORE_MASK
        self._helper = self._try_load_helper() if self.enabled else None
        self._lib = self._try_load_library() if self.enabled else None
        self._rga_ready = self._helper is not None

    @property
    def is_rga_ready(self) -> bool:
        return self._rga_ready

    @property
    def backend(self) -> str:
        return "rga-helper" if self._rga_ready else "opencv"

    def crop_resize(
        self,
        frame: np.ndarray,
        bbox: list[float] | tuple[float, float, float, float],
        out_size: tuple[int, int],
        scale: float = 1.0,
    ) -> np.ndarray:
        if self._rga_ready:
            try:
                return self._rga_crop_resize(frame, bbox, out_size, scale=scale)
            except Exception:
                # Keep the CPU fallback first-class even when the shared library exists.
                pass
        return self._opencv_crop_resize(frame, bbox, out_size, scale=scale)

    def _try_load_library(self):
        candidates = [self.lib_path]
        if self.lib_path == RGA_LIB_PATH:
            candidates.extend(
                [
                    "/usr/lib/librga.so",
                    "/usr/lib64/librga.so",
                    "/usr/local/lib/librga.so",
                ]
            )

        for candidate in candidates:
            try:
                if Path(candidate).exists() or candidate == self.lib_path:
                    return ctypes.CDLL(candidate)
            except OSError:
                continue
        return None

    def _try_load_helper(self):
        candidates = [
            self.helper_path,
            str(Path(__file__).with_name("librga_helper.so")),
            str(Path(__file__).with_name("rga_helper.so")),
        ]

        for candidate in candidates:
            try:
                path = Path(candidate)
                if not path.exists():
                    continue
                helper = ctypes.CDLL(str(path))
                fn = helper.hr_rga_crop_resize_bgr888
                fn.argtypes = [
                    ctypes.c_void_p,  # src
                    ctypes.c_int,     # src_w
                    ctypes.c_int,     # src_h
                    ctypes.c_int,     # src_wstride
                    ctypes.c_int,     # crop_x
                    ctypes.c_int,     # crop_y
                    ctypes.c_int,     # crop_w
                    ctypes.c_int,     # crop_h
                    ctypes.c_void_p,  # dst
                    ctypes.c_int,     # dst_w
                    ctypes.c_int,     # dst_h
                    ctypes.c_int,     # dst_wstride
                    ctypes.c_int,     # core_mask
                ]
                fn.restype = ctypes.c_int
                return helper
            except (AttributeError, OSError):
                continue
        return None

    @staticmethod
    def _has_required_symbols(lib) -> bool:
        required = [
            "imcrop",
            "imresize",
            "importbuffer_virtualaddr",
            "releasebuffer_handle",
            "wrapbuffer_handle",
        ]
        return all(hasattr(lib, symbol) for symbol in required)

    def _rga_crop_resize(
        self,
        frame: np.ndarray,
        bbox: list[float] | tuple[float, float, float, float],
        out_size: tuple[int, int],
        scale: float = 1.0,
    ) -> np.ndarray:
        if self._helper is None:
            raise RuntimeError("RGA helper is not loaded")

        src = np.ascontiguousarray(frame)
        if src.ndim != 3 or src.shape[2] != 3 or src.dtype != np.uint8:
            raise ValueError("RGA crop_resize expects uint8 BGR frame with 3 channels")

        x1, y1, x2, y2 = expand_and_clip_bbox(bbox, src.shape, scale=scale)
        crop_w = x2 - x1
        crop_h = y2 - y1
        if crop_w <= 0 or crop_h <= 0:
            return np.zeros((out_size[1], out_size[0], 3), dtype=np.uint8)

        dst_w, dst_h = out_size
        dst = np.empty((dst_h, dst_w, 3), dtype=np.uint8)
        ret = self._helper.hr_rga_crop_resize_bgr888(
            src.ctypes.data_as(ctypes.c_void_p),
            int(src.shape[1]),
            int(src.shape[0]),
            int(src.shape[1]),
            int(x1),
            int(y1),
            int(crop_w),
            int(crop_h),
            dst.ctypes.data_as(ctypes.c_void_p),
            int(dst_w),
            int(dst_h),
            int(dst_w),
            int(self.core_mask),
        )
        if ret != 1:
            raise RuntimeError(f"RGA crop_resize failed: status={ret}")
        return dst

    @staticmethod
    def _opencv_crop_resize(
        frame: np.ndarray,
        bbox: list[float] | tuple[float, float, float, float],
        out_size: tuple[int, int],
        scale: float = 1.0,
    ) -> np.ndarray:
        x1, y1, x2, y2 = expand_and_clip_bbox(bbox, frame.shape, scale=scale)
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return np.zeros((out_size[1], out_size[0], 3), dtype=np.uint8)
        return cv2.resize(crop, out_size, interpolation=cv2.INTER_LINEAR)
