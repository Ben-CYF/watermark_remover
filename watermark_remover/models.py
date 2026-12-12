"""数据模型：水印区域、处理方式、分析结果。"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import numpy as np


class Method(str, Enum):
    DELOGO = "delogo"
    BLUR = "blur"
    MOSAIC = "mosaic"
    REMOVELOGO = "removelogo"

    @property
    def label(self) -> str:
        return {
            Method.DELOGO: "智能擦除",
            Method.BLUR: "高斯模糊",
            Method.MOSAIC: "马赛克",
            Method.REMOVELOGO: "遮罩修复",
        }[self]

    @property
    def hint(self) -> str:
        return {
            Method.DELOGO: "delogo：用周围像素插值填充，适合普通文字/图标水印，速度最快。",
            Method.BLUR: "高斯模糊：把区域模糊处理，适合需要保留背景轮廓的场景。",
            Method.MOSAIC: "马赛克：像素化遮挡，稳妥但会明显看出遮挡痕迹。",
            Method.REMOVELOGO: "removelogo：按遮罩随时间插值，适合位置固定的半透明台标；预览不显示该效果，处理后可见。",
        }[self]


MARGIN_DEFAULT = 4


@dataclass
class Region:
    x: int
    y: int
    w: int
    h: int
    method: Method = Method.DELOGO
    margin: int = MARGIN_DEFAULT
    blur_sigma: float = 12.0
    mosaic_block: int = 14
    time_start: float | None = None
    time_end: float | None = None

    def copy(self) -> "Region":
        return Region(
            x=self.x,
            y=self.y,
            w=self.w,
            h=self.h,
            method=self.method,
            margin=self.margin,
            blur_sigma=self.blur_sigma,
            mosaic_block=self.mosaic_block,
            time_start=self.time_start,
            time_end=self.time_end,
        )

    def enable_expr(self) -> str:
        s, e = self.time_start, self.time_end
        if s is None and e is None:
            return ""
        if s is not None and s <= 0 and e is None:
            return ""
        if s is not None and e is not None:
            if e <= s:
                return ""
            return f"between(t,{s:.3f},{e:.3f})"
        if s is not None:
            return f"gte(t,{s:.3f})"
        if e is not None:
            return f"lte(t,{e:.3f})"
        return ""

    def to_dict(self) -> dict:
        return {
            "x": self.x, "y": self.y, "w": self.w, "h": self.h,
            "method": self.method.value, "margin": self.margin,
            "blur_sigma": self.blur_sigma, "mosaic_block": self.mosaic_block,
            "time_start": self.time_start, "time_end": self.time_end,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Region":
        return cls(
            x=int(data.get("x", 0)),
            y=int(data.get("y", 0)),
            w=int(data.get("w", 0)),
            h=int(data.get("h", 0)),
            method=Method(data.get("method", "delogo")),
            margin=int(data.get("margin", MARGIN_DEFAULT)),
            blur_sigma=float(data.get("blur_sigma", 12.0)),
            mosaic_block=int(data.get("mosaic_block", 14)),
            time_start=data.get("time_start"),
            time_end=data.get("time_end"),
        )


def method_color(method: Method) -> str:
    return {
        Method.DELOGO: "#22c55e",
        Method.BLUR: "#3b82f6",
        Method.MOSAIC: "#a855f7",
        Method.REMOVELOGO: "#f97316",
    }[method]


@dataclass
class Candidate:
    x: int
    y: int
    w: int
    h: int
    confidence: float = 0.0
    label: str = ""
    thumb: np.ndarray | None = field(default=None, repr=False, compare=False)


@dataclass
class AnalysisResult:
    width: int
    height: int
    candidates: list[Candidate]
    preview_bgr: np.ndarray | None = None
    heatmap_bgr: np.ndarray | None = None
    frame_count: int = 0
    note: str = ""
