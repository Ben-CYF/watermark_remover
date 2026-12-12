"""图片水印分析、预览与去除（基于 OpenCV）。"""
from __future__ import annotations

import os

import cv2
import numpy as np

from .models import AnalysisResult, Candidate, Method, Region
from .processor import clamp_rect, region_rect
from .analyzer import _in_scope, merge_nearby_boxes

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}


def is_image_path(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in IMAGE_EXTS


def _imread(path: str, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    try:
        data = np.fromfile(path, dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, flags)
    except (OSError, ValueError):
        return None


def load_image_bgr(path: str) -> np.ndarray:
    image = _imread(path, cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError("图片无法读取，请确认文件格式是否受支持。")
    return image


def image_size(path: str) -> tuple[int, int]:
    image = load_image_bgr(path)
    h, w = image.shape[:2]
    return w, h


def fit_max_width(image: np.ndarray, max_width: int) -> tuple[np.ndarray, float]:
    h, w = image.shape[:2]
    if w <= max_width:
        return image, 1.0
    scale = max_width / float(w)
    resized = cv2.resize(
        image, (max_width, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA
    )
    return resized, scale


def _draw_regions(
    image: np.ndarray,
    regions: list[Region],
    scale: float,
    src_w: int,
    src_h: int,
) -> np.ndarray:
    out = image.copy()
    H, W = out.shape[:2]
    inpaint_mask = np.zeros((H, W), dtype=np.uint8)

    for region in regions:
        if region.method in (Method.DELOGO, Method.REMOVELOGO):
            x, y, w, h = region_rect(region, src_w, src_h)
            x = int(round(x * scale))
            y = int(round(y * scale))
            w = max(2, int(round(w * scale)))
            h = max(2, int(round(h * scale)))
            x, y, w, h = clamp_rect(x, y, w, h, W, H)
            cv2.rectangle(
                inpaint_mask, (x, y), (x + w - 1, y + h - 1), 255, -1
            )

    if inpaint_mask.any():
        radius = max(2, int(round(max(W, H) / 500)))
        out = cv2.inpaint(out, inpaint_mask, radius, cv2.INPAINT_TELEA)

    for region in regions:
        if region.method not in (Method.BLUR, Method.MOSAIC):
            continue
        x, y, w, h = region_rect(region, src_w, src_h)
        x = int(round(x * scale))
        y = int(round(y * scale))
        w = max(2, int(round(w * scale)))
        h = max(2, int(round(h * scale)))
        x, y, w, h = clamp_rect(x, y, w, h, W, H)
        roi = out[y:y + h, x:x + w]
        if roi.size == 0:
            continue
        if region.method == Method.BLUR:
            sigma = max(1.0, float(region.blur_sigma) * scale)
            out[y:y + h, x:x + w] = cv2.GaussianBlur(roi, (0, 0), sigma)
        else:
            block = max(2, int(region.mosaic_block * scale))
            small = cv2.resize(
                roi,
                (max(1, w // block), max(1, h // block)),
                interpolation=cv2.INTER_LINEAR,
            )
            out[y:y + h, x:x + w] = cv2.resize(
                small, (w, h), interpolation=cv2.INTER_NEAREST
            )
    return out


def render_image_preview(
    image_bgr: np.ndarray,
    regions: list[Region],
    processed: bool,
    max_width: int = 1600,
) -> np.ndarray:
    image, scale = fit_max_width(image_bgr, max_width)
    if processed and regions:
        h, w = image_bgr.shape[:2]
        return _draw_regions(image, regions, scale, w, h)
    return image


def process_image(
    src_path: str,
    dst_path: str,
    regions: list[Region],
    quality: int = 95,
) -> None:
    image = load_image_bgr(src_path)
    h, w = image.shape[:2]
    result = _draw_regions(image, regions, 1.0, w, h)
    ext = os.path.splitext(dst_path)[1].lower()
    params: list[int] = []
    if ext in (".jpg", ".jpeg"):
        params = [cv2.IMWRITE_JPEG_QUALITY, int(quality)]
    elif ext == ".webp":
        params = [cv2.IMWRITE_WEBP_QUALITY, int(quality)]
    elif ext == ".png":
        params = [cv2.IMWRITE_PNG_COMPRESSION, 3]
    else:
        if not ext:
            dst_path += ".png"
            params = [cv2.IMWRITE_PNG_COMPRESSION, 3]
    ok, buf = cv2.imencode(
        os.path.splitext(dst_path)[1] or ".png", result, params
    )
    if not ok:
        raise RuntimeError("图片编码失败，请更换输出格式。")
    buf.tofile(dst_path)


def _position_label(x: int, y: int, w: int, h: int, W: int, H: int) -> str:
    cx = (x + w / 2) / max(1, W)
    cy = (y + h / 2) / max(1, H)
    vert = "上" if cy < 0.34 else ("下" if cy > 0.66 else "中")
    if cx < 0.34:
        horiz = "左"
    elif cx > 0.66:
        horiz = "右"
    else:
        horiz = "中"
    if horiz == "中" and vert == "中":
        return "画面中央"
    return f"{vert}{horiz}"


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    return inter / max(1.0, aw * ah + bw * bh - inter)


def analyze_image(
    path: str,
    sample_count: int = 16,
    sensitivity: float = 0.55,
    scope: str = "full",
) -> AnalysisResult:
    del sample_count  # 图片模式不使用
    image = load_image_bgr(path)
    h, w = image.shape[:2]
    max_width = min(1100, max(320, w))
    work, scale_back = fit_max_width(image, max_width)
    wh, ww = work.shape[:2]
    gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255.0

    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(gx, gy)
    edge = cv2.GaussianBlur(edge, (0, 0), max(0.8, ww / 700))
    e_ref = float(np.percentile(edge, 99.0)) + 1e-6
    edge_n = np.clip(edge / e_ref, 0.0, 1.0)

    k = max(5, int(round(ww / 40)) | 1)
    density = cv2.blur(edge_n, (k, k))
    d_ref = float(np.percentile(density, 99.0)) + 1e-6
    density_n = np.clip(density / d_ref, 0.0, 1.0)

    score = 0.6 * density_n + 0.4 * edge_n
    score = cv2.GaussianBlur(score, (0, 0), max(1.0, ww / 320))
    peak = float(np.percentile(score, 99.9)) or float(score.max()) or 1.0
    norm = np.clip(score / peak, 0.0, 1.0)

    sens = max(0.0, min(1.0, float(sensitivity)))
    thr_scale = 1.20 - 0.55 * sens
    kernel_size = max(3, int(round(ww / 90)) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel_size, kernel_size))

    frame_area = float(ww * wh)
    gray_u8 = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
    raw: list[tuple[float, int, int, int, int]] = []
    for base in (0.55, 0.42, 0.30, 0.20):
        mask = (norm >= base * thr_scale).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        mask = cv2.dilate(mask, np.ones((3, 3), np.uint8), iterations=1)
        n, _labels, stats, _cents = cv2.connectedComponentsWithStats(mask, 8)
        for i in range(1, n):
            x, y, bw, bh, area = (int(v) for v in stats[i][:5])
            if area < frame_area * 0.0002 or area > frame_area * 0.45:
                continue
            if bw < ww * 0.01 or bh < wh * 0.006:
                continue
            if bw > ww * 0.98 or bh > wh * 0.9:
                continue
            sub = norm[y:y + bh, x:x + bw]
            mean_score = float(sub.mean()) if sub.size else 0.0
            if mean_score < 0.12:
                continue
            aspect = bw / max(1, bh)
            if 1.2 <= aspect <= 9.0:
                aspect_boost = 1.12
            elif aspect < 0.7:
                aspect_boost = 0.88
            else:
                aspect_boost = 1.0
            cx = (x + bw / 2) / ww
            cy = (y + bh / 2) / wh
            border = max(0.0, 1.0 - min(cx, 1 - cx, cy, 1 - cy) / 0.30)
            patch = gray_u8[y:y + bh, x:x + bw]
            white_frac = float((patch > 225).mean()) if patch.size else 0.0
            border_touch = int(x <= 2) + int(y <= 2) + int(x + bw >= ww - 2) + int(y + bh >= wh - 2)
            if border_touch >= 2:
                touch_boost = 0.7
            elif border_touch == 1:
                touch_boost = 1.03
            else:
                touch_boost = 1.0
            val = (
                mean_score
                * (0.65 + 0.35 * min(1.0, area / (frame_area * 0.01)))
                * (0.85 + 0.25 * border)
                * aspect_boost
                * (1.0 + 0.4 * white_frac)
                * touch_boost
            )
            raw.append((val, x, y, bw, bh))

    raw = merge_nearby_boxes(raw, ww, wh)
    raw = [
        item for item in raw
        if item[3] * item[4] <= frame_area * 0.30
        and item[3] <= ww * 0.98 and item[4] <= wh * 0.90
    ]
    raw.sort(key=lambda item: item[0], reverse=True)
    picked: list[tuple[float, int, int, int, int]] = []
    for item in raw:
        _, x, y, bw, bh = item
        if not _in_scope(x, y, bw, bh, ww, wh, scope):
            continue
        if any(_iou((x, y, bw, bh), (p[1], p[2], p[3], p[4])) > 0.30 for p in picked):
            continue
        picked.append(item)
        if len(picked) >= 6:
            break

    sx = w / float(ww)
    sy = h / float(wh)
    max_val = picked[0][0] if picked else 1.0
    work_u8 = np.clip(work, 0, 255).astype(np.uint8)

    candidates: list[Candidate] = []
    for val, x, y, bw, bh in picked:
        pad = 3
        bx = max(0, x - pad)
        by = max(0, y - pad)
        bw = min(ww - bx, bw + pad * 2)
        bh = min(wh - by, bh + pad * 2)
        ox = int(round(bx * sx))
        oy = int(round(by * sy))
        ow = max(2, int(round(bw * sx)))
        oh = max(2, int(round(bh * sy)))
        conf = float(np.clip(val / max_val, 0.0, 1.0)) if max_val > 0 else 0.0
        label = _position_label(ox, oy, ow, oh, w, h)
        crop = work_u8[by:by + bh, bx:bx + bw]
        thumb = None
        if crop.size:
            tw = 96
            th = min(72, max(24, int(round(tw * bh / max(1, bw)))))
            thumb = cv2.resize(crop, (tw, th), interpolation=cv2.INTER_AREA)
        candidates.append(Candidate(ox, oy, ow, oh, conf, label, thumb))

    note = ""
    if not candidates:
        bw = int(w * 0.2)
        bh = int(h * 0.08)
        mx = int(w * 0.025)
        my = int(h * 0.025)
        for x, y, name in (
            (mx, my, "左上"), (w - mx - bw, my, "右上"),
            (mx, h - my - bh, "左下"), (w - mx - bw, h - my - bh, "右下"),
        ):
            candidates.append(Candidate(x, y, bw, bh, 0.0, f"{name}参考框"))
        note = "未检测到明显水印，已给出参考框，请手动调整。"
    else:
        note = f"分析完成，检测到 {len(candidates)} 个候选区域。"

    heat = cv2.applyColorMap((norm * 255).astype(np.uint8), cv2.COLORMAP_JET)
    heatmap = cv2.addWeighted(work_u8, 0.55, heat, 0.45, 0.0)

    return AnalysisResult(
        width=w,
        height=h,
        candidates=candidates,
        preview_bgr=work_u8,
        heatmap_bgr=heatmap,
        frame_count=1,
        note=note,
    )
