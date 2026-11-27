"""Генерация иконки и баннеров мастера установки (Pillow).

Запуск: python scripts/make_assets.py
Результат: installer/assets/{icon.ico,wizard.bmp,wizard_small.bmp}
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "installer" / "assets"
BG1, BG2 = (14, 17, 24), (30, 22, 48)
ACCENT = (255, 138, 0)
WHITE = (240, 242, 247)


def _font(size: int) -> ImageFont.ImageFont:
    for name in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _gradient(w: int, h: int) -> Image.Image:
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(h - 1, 1)
        c = tuple(int(BG1[i] + (BG2[i] - BG1[i]) * t) for i in range(3))
        for x in range(w):
            px[x, y] = c
    return img


def _crosshair(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, w: int) -> None:
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=ACCENT, width=w)
    gap, ln = r * 0.35, r * 0.55
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        d.line([cx + dx * gap, cy + dy * gap, cx + dx * (r + ln * 0.6), cy + dy * (r + ln * 0.6)], fill=ACCENT, width=w)
    d.ellipse([cx - w, cy - w, cx + w, cy + w], fill=WHITE)


def make_icon() -> None:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([8, 8, size - 8, size - 8], radius=56, fill=BG1 + (255,), outline=BG2 + (255,), width=4)
    _crosshair(d, size / 2, size / 2, 70, 12)
    img.save(OUT / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def make_wizard() -> None:
    w, h = 328, 628  # 164x314 @2x, масштабируется Inno Setup
    img = _gradient(w, h)
    d = ImageDraw.Draw(img)
    _crosshair(d, w / 2, 190, 80, 10)
    f1, f2 = _font(52), _font(22)
    d.text((w / 2, 400), "CS2 Coach", font=f1, fill=WHITE, anchor="mm")
    d.text((w / 2, 450), "Анализ демок CS2", font=f2, fill=ACCENT, anchor="mm")
    d.rectangle([0, h - 8, w, h], fill=ACCENT)
    img.save(OUT / "wizard.bmp")


def make_small() -> None:
    s = 110  # 55x55 @2x
    img = _gradient(s, s)
    d = ImageDraw.Draw(img)
    _crosshair(d, s / 2, s / 2, 30, 5)
    img.save(OUT / "wizard_small.bmp")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    make_icon()
    make_wizard()
    make_small()
    print("assets ->", OUT)


if __name__ == "__main__":
    main()
