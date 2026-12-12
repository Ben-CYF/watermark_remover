"""视频去水印工具入口。"""
from __future__ import annotations

import os
import sys
import tempfile

from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication

from watermark_remover.styles import APP_STYLE
from watermark_remover.ui.main_window import MainWindow


def _selftest_pipeline(lines: list[str], tools, creationflags: int) -> bool:
    """用临时图片/视频跑一遍“分析 → 去水印”，验证打包后的完整链路。"""
    import shutil
    import subprocess

    import cv2
    import numpy as np

    from watermark_remover.analyzer import analyze_video
    from watermark_remover.ffmpeg import probe
    from watermark_remover.image_ops import analyze_image, process_image
    from watermark_remover.models import Method, Region
    from watermark_remover.processor import EncodeSettings, build_output_command

    ok = True
    work = tempfile.mkdtemp(prefix="wm_selftest_")
    try:
        img = np.full((180, 320, 3), 48, np.uint8)
        cv2.putText(
            img, "SAMPLE", (150, 150), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
            (245, 245, 245), 2, cv2.LINE_AA,
        )
        src = os.path.join(work, "src.png")
        cv2.imencode(".png", img)[1].tofile(src)

        img_res = analyze_image(src, sensitivity=0.55, scope="full")
        lines.append(f"image_candidates={len(img_res.candidates)}")
        if not img_res.candidates:
            ok = False
        else:
            best = img_res.candidates[0]
            img_out = os.path.join(work, "out.png")
            process_image(
                src, img_out,
                [Region(best.x, best.y, best.w, best.h, Method.DELOGO)],
            )
            exists = os.path.isfile(img_out) and os.path.getsize(img_out) > 100
            lines.append(f"image_output={exists}")
            ok = ok and exists

        video = os.path.join(work, "src.mp4")
        made = subprocess.run(
            [
                tools.ffmpeg, "-hide_banner", "-v", "error", "-y",
                "-loop", "1", "-i", src, "-t", "2", "-r", "12",
                "-pix_fmt", "yuv420p", video,
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, creationflags=creationflags,
        )
        lines.append(f"video_make_rc={made.returncode}")
        if made.returncode != 0:
            return False

        info = probe(video, tools)
        vid_res = analyze_video(video, tools, 8, 0.55, "full")
        lines.append(f"video_candidates={len(vid_res.candidates)}")
        if not vid_res.candidates:
            return False

        cand = vid_res.candidates[0]
        vid_out = os.path.join(work, "out.mp4")
        settings = EncodeSettings(
            encoder="libx264", crf=28, preset="ultrafast",
            audio="auto", container="mp4",
        )
        command = build_output_command(
            tools, video, vid_out, info,
            [Region(cand.x, cand.y, cand.w, cand.h, Method.DELOGO)],
            settings,
        )
        done = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=180, creationflags=creationflags,
        )
        exists = os.path.isfile(vid_out) and os.path.getsize(vid_out) > 1000
        lines.append(f"video_processing_rc={done.returncode}")
        lines.append(f"video_output={exists}")
        ok = ok and done.returncode == 0 and exists
        return ok
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _selftest(report_path: str) -> int:
    """打包后自检：确认内置 FFmpeg / FFprobe 可被定位并运行。"""
    lines: list[str] = []
    ok = True
    try:
        import cv2
        import numpy
        from PySide6 import __version__ as pyside_version

        from watermark_remover.ffmpeg import resolve_tools

        lines.append(f"python={sys.version.split()[0]}")
        lines.append(f"pyside6={pyside_version}")
        lines.append(f"opencv={cv2.__version__}")
        lines.append(f"numpy={numpy.__version__}")
        lines.append(f"frozen={getattr(sys, 'frozen', False)}")

        tools = resolve_tools()
        lines.append(f"ffmpeg={tools.ffmpeg}")
        lines.append(f"ffprobe={tools.ffprobe}")
        for label, path in (("ffmpeg", tools.ffmpeg), ("ffprobe", tools.ffprobe)):
            exists = os.path.isfile(path)
            lines.append(f"{label}_exists={exists}")
            if not exists:
                ok = False
        import subprocess

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for label, path in (("ffmpeg", tools.ffmpeg), ("ffprobe", tools.ffprobe)):
            try:
                res = subprocess.run(
                    [path, "-version"], capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=30,
                    creationflags=flags,
                )
                first = (res.stdout or "").splitlines()[0] if res.stdout else ""
                lines.append(f"{label}_version={first}")
                if res.returncode != 0:
                    ok = False
            except Exception as exc:  # noqa: BLE001
                lines.append(f"{label}_error={exc}")
                ok = False

        ok = _selftest_pipeline(lines, tools, flags) and ok
    except Exception as exc:  # noqa: BLE001
        lines.append(f"error={exc}")
        ok = False
    lines.append(f"result={'OK' if ok else 'FAIL'}")
    try:
        with open(report_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError:
        pass
    return 0 if ok else 1


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--selftest":
        report = (
            sys.argv[2]
            if len(sys.argv) >= 3
            else os.path.join(tempfile.gettempdir(), "watermark_remover_selftest.txt")
        )
        return _selftest(report)

    app = QApplication(sys.argv)
    app.setApplicationName("视频图片去水印工具")
    app.setOrganizationName("OpenCodeTools")
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLE)
    app.setFont(QFont("Microsoft YaHei UI", 9))

    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    icon_path = os.path.join(base, "assets", "app.ico")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
