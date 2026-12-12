"""通用小工具：时间格式化、QImage 转换等。"""
from __future__ import annotations

import numpy as np
from PySide6.QtGui import QImage


def format_seconds(seconds: float) -> str:
    seconds = max(0.0, float(seconds or 0.0))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    if h:
        return f"{h:02d}:{m:02d}:{s:05.2f}"
    return f"{m:02d}:{s:05.2f}"


def bgr_to_qimage(arr: np.ndarray | None) -> QImage | None:
    if arr is None or arr.size == 0:
        return None
    if not arr.flags["C_CONTIGUOUS"]:
        arr = np.ascontiguousarray(arr)
    if arr.ndim == 2:
        h, w = arr.shape
        return QImage(arr.data, w, h, arr.strides[0], QImage.Format_Grayscale8).copy()
    h, w, ch = arr.shape
    if ch == 4:
        return QImage(arr.data, w, h, arr.strides[0], QImage.Format_ARGB32).copy()
    return QImage(arr.data, w, h, arr.strides[0], QImage.Format_BGR888).copy()
