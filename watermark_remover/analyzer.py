"""自动分析：通过多帧统计寻找静态水印候选区域。"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile

import cv2
import numpy as np

from .ffmpeg import MediaInfo, Tools, probe
from .models import AnalysisResult, Candidate

SCOPE_LABELS = {
    "full": "全画面",
    "corners": "四角",
    "top": "顶部",
    "bottom": "底部",
    "left": "左侧",
    "right": "右侧",
}


def _imread_unicode(path: str, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    try:
        data = np.fromfile(path, dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, flags)
    except (OSError, ValueError):
        return None


def _extract_frames(
    tools: Tools,
    video_path: str,
    duration: float,
    sample_count: int,
    max_width: int,
    workdir: str,
) -> list[np.ndarray]:
    fps = 25.0
    try:
        info = probe(video_path, tools)
        fps = info.fps or 25.0
    except Exception:
        pass

    if duration <= 0:
        rate = 1.0
    else:
        rate = min(float(sample_count) / duration, max(fps, 1.0))
    rate = max(rate, 0.02)

    vf = f"fps={rate:.6f},scale={max_width}:-2:flags=lanczos"
    cmd = [
        tools.ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-y",
        "-i", video_path, "-vf", vf,
        "-frames:v", str(max(2, sample_count)),
        os.path.join(workdir, "f_%03d.png"),
    ]
    subprocess.run(
        cmd, capture_output=True, timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    frames: list[np.ndarray] = []
    for name in sorted(os.listdir(workdir)):
        if not name.startswith("f_"):
            continue
        img = _imread_unicode(os.path.join(workdir, name), cv2.IMREAD_COLOR)
        if img is not None and img.size:
            frames.append(img)
    return frames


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


def _in_scope(x: int, y: int, w: int, h: int, W: int, H: int, scope: str) -> bool:
    if scope == "full":
        return True
    cx, cy = (x + w / 2) / max(1, W), (y + h / 2) / max(1, H)
    if scope == "top":
        return cy < 0.42
    if scope == "bottom":
        return cy > 0.58
    if scope == "left":
        return cx < 0.42
    if scope == "right":
        return cx > 0.58
    if scope == "corners":
        # 中心落在四角 45% x 40% 的小区域，或框大部分在角落
        return (cx < 0.42 or cx > 0.58) and (cy < 0.4 or cy > 0.6)
    return True


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def _overlap_ratio(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1, y1 = max(ax, bx), max(ay, by)
    x2, y2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    inter = (x2 - x1) * (y2 - y1)
    small = min(aw * ah, bw * bh)
    return inter / small if small > 0 else 0.0


def merge_nearby_boxes(
    boxes: list[tuple[float, int, int, int, int]], aw: int, ah: int
) -> list[tuple[float, int, int, int, int]]:
    """以最高分框为种子，合并被拆开的同一水印（例如空格分开的文字）。

    boxes 元素为 (得分, x, y, w, h)。只吸收与种子方向对齐、间距很小且
    粗细接近的框，避免把旁边的普通画面内容一起吞并。
    """
    if not boxes:
        return boxes
    ordered = sorted(boxes, key=lambda item: item[0], reverse=True)
    val0, x, y, w, h = ordered[0]
    base_w, base_h = max(1, w), max(1, h)
    base_area = float(base_w * base_h)
    used = {0}
    gap_limit = max(6, int(round(0.02 * max(aw, ah))))

    changed = True
    while changed:
        changed = False
        for i, (v2, x2, y2, w2, h2) in enumerate(ordered):
            if i in used or v2 < val0 * 0.5:
                continue
            gap_x = max(0, max(x, x2) - min(x + w, x2 + w2))
            gap_y = max(0, max(y, y2) - min(y + h, y2 + h2))
            overlap_x = min(x + w, x2 + w2) - max(x, x2)
            overlap_y = min(y + h, y2 + h2) - max(y, y2)
            aligned_x = overlap_x >= 0.55 * min(w, w2)
            aligned_y = overlap_y >= 0.55 * min(h, h2)
            similar_w = max(w2, base_w) <= 1.8 * min(w2, base_w)
            similar_h = max(h2, base_h) <= 1.8 * min(h2, base_h)
            limit_x = min(gap_limit, max(4, int(round(0.6 * base_h))))
            limit_y = min(gap_limit, max(4, int(round(0.6 * base_w))))
            if gap_x == 0 and gap_y == 0:
                # 同一目标在不同阈值下的重叠框：长宽都要接近，避免吞并旁边的大块画面
                merge = similar_w and similar_h
            else:
                merge_h = aligned_y and similar_h and gap_x <= limit_x
                merge_v = aligned_x and similar_w and gap_y <= limit_y
                merge = merge_h or merge_v
            if not merge:
                continue
            nx = min(x, x2)
            ny = min(y, y2)
            nw = max(x + w, x2 + w2) - nx
            nh = max(y + h, y2 + h2) - ny
            if nw * nh > base_area * 6.0:
                continue
            x, y, w, h = nx, ny, nw, nh
            val0 = max(val0, v2)
            used.add(i)
            changed = True
        # 保持种子在列表最前面
        ordered[0] = (val0, x, y, w, h)

    merged = [ordered[0]] + [item for i, item in enumerate(ordered) if i not in used]
    merged.sort(key=lambda item: item[0], reverse=True)
    return merged


def _fallback_boxes(W: int, H: int, scope: str) -> list[Candidate]:
    bw = int(W * 0.20)
    bh = int(H * 0.08)
    mx = int(W * 0.025)
    my = int(H * 0.025)
    corners = [
        (mx, my, "左上"),
        (W - mx - bw, my, "右上"),
        (mx, H - my - bh, "左下"),
        (W - mx - bw, H - my - bh, "右下"),
    ]
    boxes: list[Candidate] = []
    if scope in ("full", "corners"):
        for x, y, name in corners:
            boxes.append(Candidate(x, y, bw, bh, 0.0, f"{name}参考框"))
    elif scope == "top":
        boxes.append(Candidate((W - int(W * 0.4)) // 2, my, int(W * 0.4), int(H * 0.09), 0.0, "顶部参考框"))
    elif scope == "bottom":
        boxes.append(Candidate((W - int(W * 0.4)) // 2, H - my - int(H * 0.09), int(W * 0.4), int(H * 0.09), 0.0, "底部参考框"))
    elif scope == "left":
        boxes.append(Candidate(mx, (H - bh) // 2, int(W * 0.25), int(H * 0.12), 0.0, "左侧参考框"))
    elif scope == "right":
        boxes.append(Candidate(W - mx - int(W * 0.25), (H - bh) // 2, int(W * 0.25), int(H * 0.12), 0.0, "右侧参考框"))
    return boxes


def analyze_video(
    video_path: str,
    tools: Tools,
    sample_count: int = 16,
    sensitivity: float = 0.5,
    scope: str = "full",
) -> AnalysisResult:
    info: MediaInfo = probe(video_path, tools)
    display_w, display_h = info.display_width, info.display_height

    workdir = tempfile.mkdtemp(prefix="wm_analyze_")
    try:
        max_width = min(720, max(320, display_w))
        frames = _extract_frames(
            tools, video_path, info.duration, max(2, int(sample_count)), max_width, workdir
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    if not frames:
        raise RuntimeError("未能从视频中抽取到画面，请确认视频可以正常播放。")

    ah, aw = frames[0].shape[:2]
    for f in frames[1:]:
        if f.shape[:2] != (ah, aw):
            f = cv2.resize(f, (aw, ah))

    color = np.stack(frames).astype(np.float32) / 255.0
    gray = np.stack([cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]).astype(np.float32) / 255.0

    mean_gray = gray.mean(axis=0)
    mean_color = color.mean(axis=0)
    std = gray.std(axis=0)
    if len(gray) >= 2:
        diffs = np.abs(np.diff(gray, axis=0)).mean(axis=0)
    else:
        diffs = np.zeros_like(std)

    # 边缘强度（水印通常有清晰、密集的边缘）
    gx = cv2.Sobel(mean_gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(mean_gray, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(gx, gy)
    edge = cv2.GaussianBlur(edge, (0, 0), max(0.8, aw / 600))
    e_ref = float(np.percentile(edge, 99.2)) + 1e-6
    edge_n = np.clip(edge / e_ref, 0.0, 1.0)

    # 时间稳定性：水印在每一帧都相同，因此时域方差小、帧差小
    stability = np.exp(-std / 0.035)
    motion_free = np.exp(-diffs / 0.02)

    # 边缘密度：文字/图标比普通物体轮廓更密集
    k = max(3, int(round(aw / 14)) | 1)
    density = cv2.blur(edge_n, (k, k))
    d_ref = float(np.percentile(density, 99.0)) + 1e-6
    density_n = np.clip(density / d_ref, 0.0, 1.0)

    score = edge_n * stability * motion_free * (0.25 + 0.75 * density_n)

    # 轻微的位置先验：水印多位于画面边缘
    ys = np.linspace(0.0, 1.0, ah, dtype=np.float32)[:, None]
    xs = np.linspace(0.0, 1.0, aw, dtype=np.float32)[None, :]
    border_dist = np.minimum(np.minimum(xs, 1 - xs), np.minimum(ys, 1 - ys))
    prior = 1.0 - np.clip(border_dist / 0.45, 0.0, 1.0) * 0.55
    score *= prior

    score = cv2.GaussianBlur(score, (0, 0), max(1.0, aw / 320))
    peak = float(np.percentile(score, 99.9))
    if peak <= 1e-6:
        peak = float(score.max()) or 1.0
    norm = np.clip(score / peak, 0.0, 1.0)

    sens = max(0.0, min(1.0, float(sensitivity)))
    thr_scale = 1.20 - 0.55 * sens
    kernel_size = max(3, int(round(aw / 100)) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel_size, kernel_size))

    raw: list[tuple[float, int, int, int, int]] = []
    frame_area = float(aw * ah)
    for base in (0.55, 0.40, 0.28, 0.18):
        thr = base * thr_scale
        mask = (norm >= thr).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        mask = cv2.dilate(mask, np.ones((3, 3), np.uint8), iterations=1)
        n, _labels, stats, _cents = cv2.connectedComponentsWithStats(mask, 8)
        for i in range(1, n):
            x, y, w, h, area = (int(v) for v in stats[i][:5])
            if area < frame_area * 0.00025 or area > frame_area * 0.30:
                continue
            if w < aw * 0.012 or h < ah * 0.008:
                continue
            if w > aw * 0.90 or h > ah * 0.65:
                continue
            aspect = w / max(1, h)
            if aspect < 0.12 or aspect > 12:
                continue
            sub = norm[y:y + h, x:x + w]
            mean_score = float(sub.mean()) if sub.size else 0.0
            if mean_score < 0.10:
                continue
            cx = (x + w / 2) / aw
            cy = (y + h / 2) / ah
            border = max(0.0, 1.0 - min(cx, 1 - cx, cy, 1 - cy) / 0.25)
            border_touch = int(x <= 2) + int(y <= 2) + int(x + w >= aw - 2) + int(y + h >= ah - 2)
            touch_boost = 0.7 if border_touch >= 2 else (1.03 if border_touch == 1 else 1.0)
            aspect = w / max(1, h)
            aspect_boost = 1.1 if 1.2 <= aspect <= 9 else (0.9 if aspect < 0.7 else 1.0)
            val = (
                mean_score
                * (0.75 + 0.35 * border)
                * (0.6 + 0.4 * min(1.0, area / (frame_area * 0.01)))
                * touch_boost
                * aspect_boost
            )
            raw.append((val, x, y, w, h))

    raw = merge_nearby_boxes(raw, aw, ah)
    merged: list[tuple[float, int, int, int, int]] = []
    for val, x, y, w, h in raw:
        area = w * h
        if area < frame_area * 0.00025 or area > frame_area * 0.30:
            continue
        if w > aw * 0.90 or h > ah * 0.65:
            continue
        merged.append((val, x, y, w, h))
    raw = merged
    raw.sort(key=lambda item: item[0], reverse=True)
    picked: list[tuple[float, int, int, int, int]] = []
    for item in raw:
        _, x, y, w, h = item
        box = (x, y, w, h)
        if any(_iou(box, (p[1], p[2], p[3], p[4])) > 0.30 for p in picked):
            continue
        if any(_overlap_ratio(box, (p[1], p[2], p[3], p[4])) > 0.65 for p in picked):
            continue
        if not _in_scope(x, y, w, h, aw, ah, scope):
            continue
        picked.append(item)
        if len(picked) >= 6:
            break

    sx = display_w / float(aw)
    sy = display_h / float(ah)
    max_val = picked[0][0] if picked else 1.0
    candidates: list[Candidate] = []
    mean_color_u8 = np.clip(mean_color * 255.0, 0, 255).astype(np.uint8)

    for val, x, y, w, h in picked:
        pad = 2
        bx = max(0, x - pad)
        by = max(0, y - pad)
        bw = min(aw - bx, w + pad * 2)
        bh = min(ah - by, h + pad * 2)
        ox = int(round(bx * sx))
        oy = int(round(by * sy))
        ow = max(2, int(round(bw * sx)))
        oh = max(2, int(round(bh * sy)))
        conf = float(np.clip(val / max_val, 0.0, 1.0)) if max_val > 0 else 0.0
        label = _position_label(ox, oy, ow, oh, display_w, display_h)

        crop = mean_color_u8[by:by + bh, bx:bx + bw]
        thumb = None
        if crop.size:
            tw = 96
            th = max(24, int(round(tw * bh / max(1, bw))))
            th = min(th, 72)
            thumb = cv2.resize(crop, (tw, th), interpolation=cv2.INTER_AREA)

        candidates.append(Candidate(ox, oy, ow, oh, conf, label, thumb))

    if not candidates:
        candidates = _fallback_boxes(display_w, display_h, scope)
        note = "未检测到明显水印，已给出参考框，请手动调整。"
    else:
        note = f"分析完成，共采样 {len(frames)} 帧，检测到 {len(candidates)} 个候选区域。"

    heat = cv2.applyColorMap((norm * 255).astype(np.uint8), cv2.COLORMAP_JET)
    heatmap = cv2.addWeighted(mean_color_u8, 0.55, heat, 0.45, 0.0)

    return AnalysisResult(
        width=display_w,
        height=display_h,
        candidates=candidates,
        preview_bgr=mean_color_u8,
        heatmap_bgr=heatmap,
        frame_count=len(frames),
        note=note,
    )
