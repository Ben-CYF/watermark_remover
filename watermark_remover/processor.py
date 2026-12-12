"""FFmpeg 滤镜链与输出命令构建。"""
from __future__ import annotations

import os
from dataclasses import dataclass

import cv2
import numpy as np

from .ffmpeg import MediaInfo, Tools
from .models import Method, Region

MASK_FILENAME = "mask.png"


@dataclass
class EncodeSettings:
    encoder: str = "libx264"
    crf: int = 20
    preset: str = "medium"
    audio: str = "auto"       # auto | copy | aac | none
    container: str = "mp4"    # mp4 | mkv | mov


def clamp_rect(x: float, y: float, w: float, h: float, W: int, H: int) -> tuple[int, int, int, int]:
    """把矩形限制在画面内，并给 delogo 留出 1px 边缘。"""
    x = int(round(x))
    y = int(round(y))
    w = int(round(w))
    h = int(round(h))
    x = max(1, min(x, max(1, W - 3)))
    y = max(1, min(y, max(1, H - 3)))
    w = max(2, min(w, W - 1 - x))
    h = max(2, min(h, H - 1 - y))
    return x, y, w, h


def region_rect(region: Region, W: int, H: int) -> tuple[int, int, int, int]:
    m = max(0, int(region.margin))
    return clamp_rect(region.x - m, region.y - m, region.w + 2 * m, region.h + 2 * m, W, H)


def _enable_arg(region: Region) -> str:
    expr = region.enable_expr()
    return f":enable='{expr}'" if expr else ""


def build_filter_chain(
    regions: list[Region],
    W: int,
    H: int,
    mask_path: str | None = None,
) -> tuple[str | None, str | None]:
    """返回 (filter_complex, 输出标签)；没有需要处理的区域时返回 (None, None)。"""
    parts: list[str] = []
    cur = "0:v"
    idx = 0
    removelogo_regions = [r for r in regions if r.method == Method.REMOVELOGO]

    for region in regions:
        if region.method == Method.REMOVELOGO:
            continue
        x, y, w, h = region_rect(region, W, H)
        en = _enable_arg(region)

        if region.method == Method.DELOGO:
            parts.append(
                f"[{cur}]delogo=x={x}:y={y}:w={w}:h={h}{en}[v{idx}]"
            )
        else:
            parts.append(f"[{cur}]split=2[b{idx}][t{idx}]")
            if region.method == Method.BLUR:
                sigma = float(region.blur_sigma)
                sigma = max(1.0, min(sigma, max(1.0, min(w, h) / 2.0)))
                parts.append(
                    f"[t{idx}]crop={w}:{h}:{x}:{y},gblur=sigma={sigma:.2f}:steps=2[u{idx}]"
                )
            else:
                block = max(2, int(region.mosaic_block))
                bw = max(2, int(round(w / block)))
                bh = max(2, int(round(h / block)))
                parts.append(
                    f"[t{idx}]crop={w}:{h}:{x}:{y},"
                    f"scale={bw}:{bh}:flags=neighbor,"
                    f"scale={w}:{h}:flags=neighbor[u{idx}]"
                )
            parts.append(f"[b{idx}][u{idx}]overlay={x}:{y}{en}[v{idx}]")

        cur = f"v{idx}"
        idx += 1

    if removelogo_regions:
        if not mask_path:
            raise ValueError("遮罩修复模式需要先生成遮罩图片。")
        parts.append(f"[{cur}]removelogo=f={MASK_FILENAME}[v{idx}]")
        cur = f"v{idx}"

    if not parts:
        return None, None
    return ";".join(parts), cur


def write_removelogo_mask(regions: list[Region], W: int, H: int, path: str) -> bool:
    """根据区域生成 removelogo 所需黑白遮罩。"""
    targets = [r for r in regions if r.method == Method.REMOVELOGO]
    if not targets:
        return False
    mask = np.zeros((H, W), dtype=np.uint8)
    for r in targets:
        x, y, w, h = region_rect(r, W, H)
        cv2.rectangle(mask, (x, y), (x + w - 1, y + h - 1), 255, -1)
    ok, buf = cv2.imencode(".png", mask)
    if ok:
        buf.tofile(path)
    return ok


def build_preview_filter(
    regions: list[Region],
    W: int,
    H: int,
    max_width: int = 1600,
) -> tuple[str | None, str | None]:
    """为单帧效果预览构建滤镜链（不含 removelogo）。"""
    usable = [r for r in regions if r.method != Method.REMOVELOGO]
    fc, label = build_filter_chain(usable, W, H)
    if not fc or not label:
        return None, None
    sw = max(16, min(int(max_width), W))
    return f"{fc};[{label}]scale={sw}:-2:flags=lanczos[preview]", "preview"


def _audio_args(info: MediaInfo, settings: EncodeSettings) -> list[str]:
    if settings.audio == "none" or not info.has_audio:
        return ["-an"]
    if settings.audio == "copy":
        return ["-c:a", "copy"]
    if settings.audio == "aac":
        return ["-c:a", "aac", "-b:a", "192k"]
    # auto
    if settings.container == "mkv":
        return ["-c:a", "copy"]
    if (info.audio_codec or "").lower() in {"aac", "mp3", "ac3", "eac3", "alac"}:
        return ["-c:a", "copy"]
    return ["-c:a", "aac", "-b:a", "192k"]


_NVENC_PRESETS = {
    "ultrafast": "p1", "superfast": "p2", "veryfast": "p3", "faster": "p4",
    "fast": "p5", "medium": "p5", "slow": "p6", "slower": "p6", "veryslow": "p7",
}


def _video_args(settings: EncodeSettings) -> list[str]:
    enc = settings.encoder
    crf = max(0, min(51, int(settings.crf)))
    if enc in ("libx264", "libx265"):
        args = ["-c:v", enc, "-crf", str(crf), "-preset", settings.preset]
        if enc == "libx265":
            args += ["-x265-params", "log-level=error"]
        return args
    if enc.endswith("_nvenc"):
        return [
            "-c:v", enc, "-rc", "vbr", "-cq", str(crf), "-b:v", "0",
            "-preset", _NVENC_PRESETS.get(settings.preset, "p5"),
        ]
    return ["-c:v", enc]


def build_output_command(
    tools: Tools,
    input_path: str,
    output_path: str,
    info: MediaInfo,
    regions: list[Region],
    settings: EncodeSettings,
    mask_path: str | None = None,
) -> list[str]:
    W, H = info.display_width, info.display_height
    fc, label = build_filter_chain(regions, W, H, mask_path=mask_path)

    args = [tools.ffmpeg, "-hide_banner", "-y", "-nostdin", "-i", input_path]
    if fc and label:
        args += ["-filter_complex", fc, "-map", f"[{label}]"]
    else:
        args += ["-map", "0:v:0"]

    if info.has_audio and settings.audio != "none":
        args += ["-map", "0:a:0?"]
    args += _audio_args(info, settings)
    args += ["-map_metadata", "0", "-map_chapters", "0", "-sn", "-dn"]
    args += _video_args(settings)
    if settings.container in ("mp4", "mov"):
        args += ["-pix_fmt", "yuv420p", "-movflags", "+faststart"]
        if settings.encoder in ("libx265", "hevc_nvenc"):
            args += ["-tag:v", "hvc1"]
    elif settings.container == "mkv" and settings.encoder in ("libx264", "libx265"):
        pass

    args += [
        "-progress", "pipe:1", "-stats_period", "0.5", "-nostats",
        "-loglevel", "warning",
        output_path,
    ]
    return args


def default_output_path(input_path: str, container: str) -> str:
    base, _ = os.path.splitext(input_path)
    return f"{base}_无水印.{container}"
