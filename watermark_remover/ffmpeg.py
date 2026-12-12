"""FFmpeg / FFprobe 探测与基础调用封装。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class FFmpegError(RuntimeError):
    pass


@dataclass(frozen=True)
class Tools:
    ffmpeg: str
    ffprobe: str


@dataclass
class MediaInfo:
    path: str
    width: int
    height: int
    display_width: int
    display_height: int
    duration: float
    fps: float
    video_codec: str
    pix_fmt: str
    audio_codec: str | None
    has_audio: bool
    size_bytes: int
    bit_rate: int
    rotation: int
    format_name: str
    container_ext: str
    is_image: bool = False

    @property
    def duration_text(self) -> str:
        return format_duration(self.duration)

    @property
    def fps_text(self) -> str:
        if self.fps <= 0:
            return "未知"
        return f"{self.fps:.3g} fps"

    @property
    def size_text(self) -> str:
        return format_bytes(self.size_bytes)


def format_duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds or 0))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    if h:
        return f"{h:02d}:{m:02d}:{s:05.2f}"
    return f"{m:02d}:{s:05.2f}"


def format_bytes(n: int) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def _exe(name: str) -> str:
    return name + (".exe" if os.name == "nt" else "")


def _same_dir_partner(ffmpeg_path: str) -> str | None:
    d = Path(ffmpeg_path).resolve().parent
    p = d / _exe("ffprobe")
    return str(p) if p.exists() else None


def _local_ffmpeg() -> str | None:
    """查找随程序放置或环境变量指定的 FFmpeg。"""
    env = os.environ.get("WM_FFMPEG", "").strip()
    if env:
        p = Path(env)
        if p.is_dir():
            cand = p / _exe("ffmpeg")
            if cand.exists():
                return str(cand)
        elif p.is_file():
            return str(p)
    roots = [Path(__file__).resolve().parent.parent, Path.cwd()]
    # 打包后（PyInstaller）以程序所在目录和 _MEIPASS 为根再找一遍
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    seen: set[str] = set()
    for root in roots:
        key = os.path.normcase(str(root))
        if key in seen:
            continue
        seen.add(key)
        for rel in ("ffmpeg.exe", "ffmpeg/bin/ffmpeg.exe", "bin/ffmpeg.exe"):
            cand = root / rel
            if cand.exists():
                return str(cand)
    return None


def resolve_tools(custom_ffmpeg: str | None = None) -> Tools:
    """定位 ffmpeg/ffprobe。custom_ffmpeg 可以是 exe 路径或所在目录。"""
    ffmpeg: str | None = None
    ffprobe: str | None = None

    if custom_ffmpeg:
        p = Path(custom_ffmpeg)
        if p.is_dir():
            cand = p / _exe("ffmpeg")
            if cand.exists():
                ffmpeg = str(cand)
        elif p.is_file():
            ffmpeg = str(p)
        if ffmpeg:
            ffprobe = _same_dir_partner(ffmpeg)

    if not ffmpeg:
        ffmpeg = _local_ffmpeg()
        if ffmpeg:
            ffprobe = _same_dir_partner(ffmpeg)

    if not ffmpeg:
        ffmpeg = shutil.which("ffmpeg")
    if not ffprobe:
        ffprobe = shutil.which("ffprobe")

    if not ffprobe and ffmpeg:
        ffprobe = _same_dir_partner(ffmpeg)

    if not ffmpeg or not ffprobe:
        raise FFmpegError(
            "未找到 FFmpeg。请先安装 FFmpeg 并加入 PATH，\n"
            "或通过菜单“工具 → 指定 FFmpeg…”选择 ffmpeg.exe 的位置。"
        )
    return Tools(ffmpeg=ffmpeg, ffprobe=ffprobe)


def _run(cmd: list[str], timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )


def _parse_fraction(value: str | None) -> float:
    if not value or value in ("0/0", "N/A"):
        return 0.0
    try:
        if "/" in value:
            num, den = value.split("/", 1)
            den_f = float(den)
            return float(num) / den_f if den_f else 0.0
        return float(value)
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(path: str, tools: Tools) -> MediaInfo:
    cmd = [
        tools.ffprobe,
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        path,
    ]
    try:
        res = _run(cmd, timeout=40)
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError("读取视频信息超时，文件可能已损坏。") from exc
    if res.returncode != 0:
        raise FFmpegError(f"无法读取视频信息：\n{(res.stderr or '').strip()[:800]}")

    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise FFmpegError("FFprobe 返回的数据无法解析。") from exc

    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise FFmpegError("文件中没有找到视频流。")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    rotation = 0
    for sd in video.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rotation = int(round(float(sd["rotation"])))
            except (TypeError, ValueError):
                pass
    if rotation == 0:
        raw = (video.get("tags") or {}).get("rotate")
        if raw:
            try:
                rotation = int(float(raw))
            except (TypeError, ValueError):
                pass

    disp_w, disp_h = width, height
    if abs(rotation) % 180 == 90:
        disp_w, disp_h = height, width

    duration = 0.0
    for raw in (fmt.get("duration"), video.get("duration")):
        try:
            duration = float(raw)
        except (TypeError, ValueError):
            continue
        if duration > 0:
            break
    if duration <= 0:
        duration = 0.0

    fps = _parse_fraction(video.get("avg_frame_rate")) or _parse_fraction(
        video.get("r_frame_rate")
    )

    by_br = 0
    try:
        by_br = int(fmt.get("bit_rate") or 0)
    except (TypeError, ValueError):
        pass
    size_bytes = 0
    try:
        size_bytes = int(fmt.get("size") or 0)
    except (TypeError, ValueError):
        pass
    if not size_bytes:
        try:
            size_bytes = os.path.getsize(path)
        except OSError:
            size_bytes = 0

    ext = Path(path).suffix.lower().lstrip(".") or "mp4"
    return MediaInfo(
        path=path,
        width=width,
        height=height,
        display_width=disp_w,
        display_height=disp_h,
        duration=duration,
        fps=fps,
        video_codec=str(video.get("codec_name") or ""),
        pix_fmt=str(video.get("pix_fmt") or ""),
        audio_codec=(str(audio.get("codec_name")) if audio else None),
        has_audio=audio is not None,
        size_bytes=size_bytes,
        bit_rate=by_br,
        rotation=rotation,
        format_name=str(fmt.get("format_name") or ""),
        container_ext=ext,
        is_image=False,
    )


def available_encoders(tools: Tools) -> set[str]:
    try:
        res = _run([tools.ffmpeg, "-hide_banner", "-encoders"], timeout=20)
    except (subprocess.TimeoutExpired, OSError):
        return set()
    names: set[str] = set()
    for line in (res.stdout or "").splitlines():
        m = re.match(r"^\s*[VAS][\w.]*\s+(\S+)", line)
        if m:
            names.add(m.group(1))
    return names


def extract_frame(
    tools: Tools,
    video_path: str,
    time_seconds: float,
    out_path: str,
    vf: str | None = None,
    filter_complex: str | None = None,
    out_label: str | None = None,
    timeout: float = 40,
) -> None:
    args = [
        tools.ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-y",
        "-ss", f"{max(0.0, time_seconds):.3f}",
        "-i", video_path,
    ]
    if filter_complex:
        args += ["-filter_complex", filter_complex, "-map", f"[{out_label or 'preview'}]"]
    elif vf:
        args += ["-vf", vf]
    args += ["-frames:v", "1", "-an", "-sn", out_path]
    try:
        res = _run(args, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError("抓取视频帧超时。") from exc
    if res.returncode != 0 or not os.path.exists(out_path):
        tail = (res.stderr or "").strip()
        raise FFmpegError(f"抓取视频帧失败：\n{tail[-800:]}")
