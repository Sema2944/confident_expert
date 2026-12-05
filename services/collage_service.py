"""Коллаж без рамок: вещи на тёплом поле, слегка внахлёст, с мягкой тенью."""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFilter

from services.font_loader import load_font

CANVAS_W = 1080
CANVAS_H = 1350
BG = (245, 243, 240)  # #F5F3F0
TITLE_COLOR = (122, 31, 43)  # #7A1F2B
FOOTER_COLOR = (170, 164, 158)  # #AAA49E
FOOTER = "@wardrobe_24_bot"
_SAFE = (28, 78, CANVAS_W - 28, CANVAS_H - 56)
_MAX_UPSCALE = 1.6

_OCCASION = {
    "work_office": "ОФИС",
    "interview": "СОБЕСЕДОВАНИЕ",
    "date": "СВИДАНИЕ",
    "party": "ВЕЧЕРИНКА",
    "walk": "ПРОГУЛКА",
    "sport_active": "СПОРТ",
    "going_out": "ВЫХОД",
    "sport_travel": "ПРОГУЛКА",
    "casual": "ПОВСЕДНЕВНЫЙ",
}
_SEASON = {
    "winter": "ЗИМА",
    "demi": "ДЕМИСЕЗОН",
    "summer": "ЛЕТО",
    "all": "ВСЕ СЕЗОНЫ",
}

# center x, center y, max width, max height
_LAYOUTS: dict[frozenset[str], dict[str, tuple[int, int, int, int]]] = {
    frozenset({"top", "bottom", "shoes"}): {
        "top": (430, 400, 540, 500),
        "bottom": (660, 860, 440, 640),
        "shoes": (300, 1100, 400, 300),
    },
    frozenset({"outerwear", "top", "bottom", "shoes"}): {
        "outerwear": (380, 460, 500, 680),
        "top": (720, 360, 400, 400),
        "bottom": (640, 920, 400, 540),
        "shoes": (280, 1120, 360, 270),
    },
    frozenset({"dress", "shoes"}): {
        "dress": (560, 640, 640, 920),
        "shoes": (280, 1140, 380, 280),
    },
    frozenset({"dress", "outerwear", "shoes"}): {
        "outerwear": (380, 500, 500, 720),
        "dress": (680, 680, 520, 820),
        "shoes": (860, 1120, 320, 250),
    },
    frozenset({"top", "bottom"}): {
        "top": (440, 440, 560, 540),
        "bottom": (660, 900, 460, 660),
    },
    frozenset({"outerwear", "top", "bottom"}): {
        "outerwear": (390, 520, 520, 740),
        "top": (730, 400, 420, 420),
        "bottom": (600, 980, 440, 560),
    },
}


def _angle(slot: str) -> float:
    total = sum(ord(char) for char in slot)
    return float((total % 7) - 3)


def _fallback_boxes(slots: list[str]) -> dict[str, tuple[int, int, int, int]]:
    boxes: dict[str, tuple[int, int, int, int]] = {}
    count = max(len(slots), 1)
    for index, slot in enumerate(slots):
        column = index % 2
        row = index // 2
        rows = (count + 1) // 2
        cx = 400 + column * 280
        cy = 320 + int(row * (760 / max(rows, 1)))
        boxes[slot] = (cx, cy, 480, 520)
    return boxes


def _boxes_for(slots: list[str]) -> dict[str, tuple[int, int, int, int]]:
    roles = set(slots)
    key = frozenset(role for role in roles if role != "accessories")
    boxes = dict(_LAYOUTS.get(key) or _fallback_boxes([role for role in slots if role != "accessories"]))
    for role in key:
        boxes.setdefault(role, (540, 640, 480, 640))
    if "accessories" in roles:
        boxes["accessories"] = (880, 280, 220, 220)
    return boxes


def _fit(image: Image.Image, max_w: int, max_h: int) -> Image.Image:
    scale = min(max_w / image.width, max_h / image.height, _MAX_UPSCALE)
    if scale <= 0:
        return image
    size = (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
    if size == image.size:
        return image
    return image.resize(size, Image.Resampling.LANCZOS)


def _place(image: Image.Image, box: tuple[int, int, int, int], slot: str) -> tuple[Image.Image, int, int]:
    fitted = _fit(image, box[2], box[3])
    turned = fitted.rotate(_angle(slot), resample=Image.Resampling.BICUBIC, expand=True)
    left, top, right, bottom = _SAFE
    max_w = right - left
    max_h = bottom - top
    if turned.width > max_w or turned.height > max_h:
        shrink = min(max_w / turned.width, max_h / turned.height)
        turned = turned.resize(
            (max(1, int(turned.width * shrink)), max(1, int(turned.height * shrink))),
            Image.Resampling.LANCZOS,
        )
    x = int(box[0] - turned.width / 2)
    y = int(box[1] - turned.height / 2)
    x = min(max(x, left), right - turned.width)
    y = min(max(y, top), bottom - turned.height)
    return turned, x, y


def _alpha_at(canvas: Image.Image, image: Image.Image, x: int, y: int) -> None:
    left = max(0, -x)
    top = max(0, -y)
    right = min(image.width, canvas.width - x)
    bottom = min(image.height, canvas.height - y)
    if right <= left or bottom <= top:
        return
    canvas.alpha_composite(image.crop((left, top, right, bottom)), (x + left, y + top))


def _paste_with_shadow(canvas: Image.Image, image: Image.Image, x: int, y: int) -> None:
    pad = 28
    layer = Image.new("RGBA", (image.width + pad * 2, image.height + pad * 2), (0, 0, 0, 0))
    alpha = image.getchannel("A")
    shadow = Image.new("RGBA", image.size, (0, 0, 0, int(255 * 0.22)))
    layer.paste(shadow, (pad, pad), alpha)
    blurred = layer.filter(ImageFilter.GaussianBlur(16))
    _alpha_at(canvas, blurred, x - pad + 8, y - pad + 16)
    _alpha_at(canvas, image, x, y)


def render_collage(
    pieces: dict[str, Image.Image],
    *,
    occasion: str | None = None,
    season: str | None = None,
) -> Image.Image:
    canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), BG + (255,))
    slots = [slot for slot in ("outerwear", "top", "dress", "bottom", "shoes", "accessories") if slot in pieces]
    boxes = _boxes_for(slots)
    # Сначала крупные вещи, обувь и аксессуар поверх.
    order = [slot for slot in ("outerwear", "dress", "bottom", "top", "shoes", "accessories") if slot in pieces]
    for slot in order:
        placed, x, y = _place(pieces[slot].convert("RGBA"), boxes[slot], slot)
        _paste_with_shadow(canvas, placed, x, y)
    draw = ImageDraw.Draw(canvas)
    parts = [label for label in (_OCCASION.get(occasion or ""), _SEASON.get(season or "")) if label]
    if parts:
        draw.text((36, 28), " · ".join(parts), fill=TITLE_COLOR + (255,), font=load_font(32, bold=True))
    footer_font = load_font(20, bold=False)
    footer = FOOTER
    bbox = draw.textbbox((0, 0), footer, font=footer_font)
    width = bbox[2] - bbox[0]
    draw.text((CANVAS_W - width - 36, CANVAS_H - 48), footer, fill=FOOTER_COLOR + (255,), font=footer_font)
    return canvas.convert("RGB")
