"""Доминирующий цвет фото вещи для промпта манекена. Не для подписи в чате."""

from __future__ import annotations

import colorsys
from collections import Counter
from io import BytesIO

from PIL import Image


def extract_dominant_hex(photo_bytes: bytes) -> str | None:
    """HEX доминирующего цвета центра кадра. Белый фон и прозрачность не считаются."""
    try:
        image = Image.open(BytesIO(photo_bytes)).convert("RGBA")
    except Exception:
        return None
    image.thumbnail((200, 200))
    width, height = image.size
    if width < 1 or height < 1:
        return None
    crop_w = max(width // 2, 1)
    crop_h = max(height // 2, 1)
    left = (width - crop_w) // 2
    top = (height - crop_h) // 2
    crop = image.crop((left, top, left + crop_w, top + crop_h))

    bins: Counter[tuple[int, int, int]] = Counter()
    for red, green, blue, alpha in crop.getdata():
        if alpha < 128:
            continue
        if red > 230 and green > 230 and blue > 230:
            continue
        bins[(_bin16(red), _bin16(green), _bin16(blue))] += 1
    if not bins:
        return None
    (red, green, blue), _count = bins.most_common(1)[0]
    return f"#{red:02X}{green:02X}{blue:02X}"


def hex_to_color_description(hex_color: str) -> str:
    """Короткое английское описание оттенка: светлота, насыщенность, имя."""
    red, green, blue = _parse_hex(hex_color)
    hue, lightness, saturation = colorsys.rgb_to_hls(red / 255, green / 255, blue / 255)
    if lightness >= 0.67:
        depth = "light"
    elif lightness >= 0.38:
        depth = "medium"
    else:
        depth = "deep"
    intensity = "muted" if saturation < 0.35 else "vivid"
    return f"{depth} {intensity} {_shade_name(hue, lightness, saturation)}"


def format_color_lock(measured: list[tuple[str, str]]) -> str:
    """COLOR LOCK: каждый измеренный HEX привязан к категории вещи."""
    if not measured:
        return ""
    lines = [
        "COLOR LOCK — use these exact measured hex codes for each named garment; "
        "do not lighten, brighten, wash out, or replace them with a generic color name:",
    ]
    for category, hex_color in measured:
        lines.append(f"- {category}: {hex_color}, {hex_to_color_description(hex_color)}")
    return "\n".join(lines)


def _bin16(value: int) -> int:
    return min(255, (int(value) // 16) * 16)


def _parse_hex(hex_color: str) -> tuple[int, int, int]:
    raw = (hex_color or "").strip().lstrip("#")
    if len(raw) != 6:
        raise ValueError("expected #RRGGBB")
    return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)


def _shade_name(hue: float, lightness: float, saturation: float) -> str:
    if saturation < 0.12:
        return "gray"
    degrees = (hue % 1.0) * 360
    if degrees < 15 or degrees >= 345:
        name = "red"
    elif degrees < 40:
        name = "orange"
    elif degrees < 70:
        name = "yellow"
    elif degrees < 165:
        name = "green"
    elif degrees < 200:
        name = "teal-blue"
    elif degrees < 255:
        name = "blue"
    elif degrees < 290:
        name = "purple"
    else:
        name = "pink"
    if name == "blue" and lightness < 0.35:
        return "navy"
    return name
