"""生成应用图标 assets/app.ico（开发时使用，不参与运行）。"""
from __future__ import annotations

import os

from PIL import Image, ImageDraw


def _gradient(size: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGB", (1, size))
    px = img.load()
    for y in range(size):
        t = y / max(1, size - 1)
        px[0, y] = tuple(round(a + (b - a) * t) for a, b in zip(top, bottom))
    return img.resize((size, size), Image.Resampling.BILINEAR)


def build_icon(path: str) -> None:
    size = 1024
    bg = _gradient(size, (37, 99, 235), (34, 211, 238)).convert("RGBA")

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((24, 24, size - 24, size - 24), radius=210, fill=255)

    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    # 水滴（水印）主体
    drop = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    dd = ImageDraw.Draw(drop)
    dd.ellipse((300, 390, 724, 820), fill=(255, 255, 255, 255))
    dd.polygon([(512, 150), (318, 560), (706, 560)], fill=(255, 255, 255, 255))
    dd.ellipse((404, 548, 470, 614), fill=(37, 99, 235, 90))

    # 禁止斜杠
    slash = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(slash)
    sd.line([(300, 812), (724, 212)], fill=(239, 68, 68, 255), width=92)
    sd.line([(300, 812), (724, 212)], fill=(255, 255, 255, 255), width=24)

    layer.alpha_composite(drop)
    layer.alpha_composite(slash)
    bg.alpha_composite(layer)
    bg.putalpha(mask)

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    bg.save(
        path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


if __name__ == "__main__":
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    build_icon(os.path.join(root, "assets", "app.ico"))
    print("icon written")
