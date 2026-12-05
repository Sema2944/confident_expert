"""Шрифт с кириллицей из репозитория, затем системные файлы."""

from __future__ import annotations

from pathlib import Path

_FONT_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"


def load_font(size: int, *, bold: bool = False):
    from PIL import ImageFont

    names = ("DejaVuSerif-Bold.ttf", "DejaVuSerif.ttf") if bold else ("DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf")
    candidates = [str(_FONT_DIR / name) for name in names]
    candidates.extend(
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        ]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except (OSError, IOError):
            continue
    return ImageFont.load_default()
