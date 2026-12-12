"""后台任务：自动分析、FFmpeg 处理、单帧抓取。"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
import time

from PySide6.QtCore import QObject, QThread, QTimer, Signal
from PySide6.QtGui import QImage

from .analyzer import analyze_video
from .ffmpeg import CREATE_NO_WINDOW, FFmpegError, Tools, extract_frame
from .image_ops import analyze_image, process_image


class AnalysisWorker(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, video_path: str, tools: Tools | None, sample_count: int,
                 sensitivity: float, scope: str, is_image: bool = False,
                 parent=None):
        super().__init__(parent)
        self.video_path = video_path
        self.tools = tools
        self.sample_count = sample_count
        self.sensitivity = sensitivity
        self.scope = scope
        self.is_image = is_image

    def run(self) -> None:
        try:
            if self.is_image:
                result = analyze_image(
                    self.video_path,
                    sample_count=self.sample_count,
                    sensitivity=self.sensitivity,
                    scope=self.scope,
                )
            else:
                assert self.tools is not None
                result = analyze_video(
                    self.video_path, self.tools,
                    sample_count=self.sample_count,
                    sensitivity=self.sensitivity,
                    scope=self.scope,
                )
            self.done.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class ProcessWorker(QThread):
    progress = Signal(float, str)   # 百分比（<0 表示未知） + 状态文本
    log = Signal(str)
    finished_ok = Signal(str)
    failed = Signal(str, str)       # 概要, 详细输出

    def __init__(self, cmd: list[str], workdir: str, duration: float,
                 output_path: str, parent=None):
        super().__init__(parent)
        self.cmd = cmd
        self.workdir = workdir
        self.duration = duration
        self.output_path = output_path
        self._cancel = threading.Event()
        self._proc: subprocess.Popen | None = None

    def cancel(self) -> None:
        self._cancel.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def run(self) -> None:
        tail: list[str] = []
        started = time.time()
        last_emit = 0.0
        last_log = 0.0
        prev_sig = self._signature(self.output_path)
        try:
            self._proc = subprocess.Popen(
                self.cmd,
                cwd=self.workdir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            self.failed.emit("无法启动 FFmpeg", str(exc))
            return

        proc = self._proc
        assert proc is not None and proc.stdout is not None
        percent = -1.0
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if not line:
                continue
            if self._cancel.is_set():
                break
            if line.startswith("out_time_us="):
                raw_val = line.split("=", 1)[1]
                if raw_val.isdigit() and self.duration > 0:
                    seconds = int(raw_val) / 1_000_000.0
                    percent = max(0.0, min(99.5, seconds / self.duration * 100.0))
            elif line.startswith("speed="):
                speed = line.split("=", 1)[1]
                now = time.time()
                if now - last_emit > 0.15:
                    last_emit = now
                    elapsed = now - started
                    extra = f"已用 {int(elapsed // 60):02d}:{int(elapsed % 60):02d}"
                    if speed and speed != "N/A":
                        extra = f"{speed} · {extra}"
                    self.progress.emit(percent, extra)
            elif line.startswith(("frame=", "fps=", "bitrate=", "total_size=",
                                  "out_time=", "out_time_ms=", "dup_frames=",
                                  "drop_frames=", "progress=", "stream_")):
                continue
            else:
                tail.append(line)
                if len(tail) > 300:
                    del tail[:100]
                now = time.time()
                if now - last_log > 0.2:
                    last_log = now
                    self.log.emit(line)

        code = proc.wait()
        details = "\n".join(tail[-120:])

        if self._cancel.is_set():
            self._remove_partial(prev_sig)
            self.failed.emit("已取消处理", details)
            return
        if code != 0:
            self._remove_partial(prev_sig)
            self.failed.emit(f"FFmpeg 处理失败（退出码 {code}）", details)
            return
        if not os.path.exists(self.output_path) or os.path.getsize(self.output_path) == 0:
            self._remove_partial(prev_sig)
            self.failed.emit("处理结束但没有生成有效的输出文件", details)
            return
        self.progress.emit(100.0, "完成")
        self.finished_ok.emit(self.output_path)

    @staticmethod
    def _signature(path: str) -> tuple[int, int] | None:
        try:
            st = os.stat(path)
        except OSError:
            return None
        return st.st_size, st.st_mtime_ns

    def _remove_partial(self, prev_sig: tuple[int, int] | None) -> None:
        """取消或失败时删除本次写了一半的输出文件，避免留下损坏的视频。"""
        current = self._signature(self.output_path)
        if current is None or current == prev_sig:
            return
        try:
            os.remove(self.output_path)
        except OSError:
            pass


class ImageProcessWorker(QThread):
    finished_ok = Signal(str)
    failed = Signal(str, str)

    def __init__(self, src_path: str, dst_path: str, regions: list,
                 quality: int = 95, parent=None):
        super().__init__(parent)
        self.src_path = src_path
        self.dst_path = dst_path
        self.regions = regions
        self.quality = quality

    def run(self) -> None:
        try:
            process_image(self.src_path, self.dst_path, self.regions, self.quality)
            self.finished_ok.emit(self.dst_path)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit("图片处理失败", str(exc))


class _FrameThread(QThread):
    done = Signal(QImage, int, bool)
    failed = Signal(str, int)

    def __init__(self, tools: Tools, video_path: str, time_seconds: float,
                 out_path: str, token: int, processed: bool,
                 vf: str | None, filter_complex: str | None,
                 out_label: str | None, parent=None):
        super().__init__(parent)
        self.tools = tools
        self.video_path = video_path
        self.time_seconds = time_seconds
        self.out_path = out_path
        self.token = token
        self.processed = processed
        self.vf = vf
        self.filter_complex = filter_complex
        self.out_label = out_label

    def run(self) -> None:
        try:
            extract_frame(
                self.tools, self.video_path, self.time_seconds, self.out_path,
                vf=self.vf, filter_complex=self.filter_complex,
                out_label=self.out_label,
            )
            image = QImage(self.out_path)
            if image.isNull():
                raise FFmpegError("生成的预览帧无法读取。")
            self.done.emit(image, self.token, self.processed)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc), self.token)


class FrameGrabber(QObject):
    """同一时间只抓取一帧，连续请求会合并为最新的一帧。"""

    imageReady = Signal(QImage, int, bool)
    failed = Signal(str, int)

    def __init__(self, tools: Tools, parent=None):
        super().__init__(parent)
        self.tools = tools
        self._workdir = tempfile.mkdtemp(prefix="wm_frames_")
        self._thread: _FrameThread | None = None
        self._pending: dict | None = None
        self._counter = 0

    def request(self, video_path: str, time_seconds: float, token: int,
                processed: bool, vf: str | None = None,
                filter_complex: str | None = None,
                out_label: str | None = None) -> None:
        self._pending = {
            "video": video_path,
            "time": time_seconds,
            "token": token,
            "processed": processed,
            "vf": vf,
            "fc": filter_complex,
            "label": out_label,
        }
        if self._thread is None or not self._thread.isRunning():
            self._start_next()

    def _start_next(self) -> None:
        req = self._pending
        self._pending = None
        if req is None:
            return
        self._counter += 1
        out_path = os.path.join(self._workdir, f"frame_{self._counter}.png")
        try:
            if os.path.exists(out_path):
                os.remove(out_path)
        except OSError:
            pass
        thread = _FrameThread(
            self.tools, req["video"], req["time"], out_path,
            req["token"], req["processed"], req["vf"], req["fc"], req["label"],
            self,
        )
        thread.done.connect(self._on_done)
        thread.failed.connect(self._on_failed)
        thread.finished.connect(thread.deleteLater)
        self._thread = thread
        thread.start()

    def _on_done(self, image: QImage, token: int, processed: bool) -> None:
        self._thread = None
        self.imageReady.emit(image, token, processed)
        if self._pending is not None:
            QTimer.singleShot(0, self._start_next)

    def _on_failed(self, message: str, token: int) -> None:
        self._thread = None
        self.failed.emit(message, token)
        if self._pending is not None:
            QTimer.singleShot(0, self._start_next)

    def shutdown(self) -> None:
        self._pending = None
        thread = self._thread
        if thread is not None and thread.isRunning():
            thread.wait(3000)
        import shutil
        shutil.rmtree(self._workdir, ignore_errors=True)
