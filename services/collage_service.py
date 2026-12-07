"""Коллаж без рамок. Раскладка совпадает с прототипом make_collage.py."""

from __future__ import annotations

import random

from PIL import Image, ImageDraw, ImageFilter

from services.font_loader import load_font
from services.photo_template_service import COLLAGE_SIGNATURE

CANVAS_W = 1080
CANVAS_H = 1350
BG = (245, 243, 240)  # #F5F3F0
TITLE_COLOR = (122, 31, 43)  # #7A1F2B
FOOTER_COLOR = (170, 164, 158)  # #AAA49E
FOOTER = COLLAGE_SIGNATURE
_MAX_UPSCALE = 1.6
_LAYOUT_SEED = 7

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

# центр x, центр y, макс. ширина, макс. высота, поворот°, порядок слоя
_LAYOUTS: dict[frozenset[str], dict[str, tuple[int, int, int, int, int, int]]] = {
    frozenset({"top", "bottom", "shoes"}): {
        "top": (330, 400, 520, 470, -2, 2),
        "bottom": (640, 800, 520, 720, 1, 1),
        "shoes": (320, 1090, 400, 260, -3, 3),
    },
    frozenset({"outerwear", "top", "bottom", "shoes"}): {
        "outerwear": (720, 400, 560, 560, 2, 1),
        "top": (300, 440, 470, 430, -3, 2),
        "bottom": (520, 880, 520, 780, 1, 1),
        "shoes": (840, 1100, 420, 300, -2, 3),
    },
    frozenset({"dress", "shoes"}): {
        "dress": (520, 650, 720, 960, 0, 1),
        "shoes": (800, 1130, 380, 250, -3, 3),
    },
    frozenset({"dress", "outerwear", "shoes"}): {
        "dress": (440, 760, 840, 760, 0, 1),
        "outerwear": (770, 330, 480, 470, 3, 2),
        "shoes": (800, 1120, 420, 300, -3, 3),
    },
    frozenset({"outerwear", "top", "bottom"}): {
        "outerwear": (700, 400, 560, 600, 2, 1),
        "top": (290, 420, 440, 420, -3, 2),
        "bottom": (560, 900, 520, 720, 1, 1),
    },
    frozenset({"top", "bottom"}): {
        "top": (400, 400, 600, 520, -2, 2),
        "bottom": (620, 900, 560, 740, 1, 1),
    },
}
_ACCESSORY_SPOTS = (
    (130, 1130, 200, 200, -4, 4),
    (950, 300, 200, 200, 4, 4),
    (140, 760, 180, 180, 3, 4),
)


def _canonical(role: str) -> str:
    return "accessory" if role == "accessories" else role


def _trim(image: Image.Image) -> Image.Image:
    image = image.convert("RGBA")
    bbox = image.getchannel("A").point(lambda value: 255 if value > 8 else 0).getbbox()
    return image.crop(bbox) if bbox else image


def _fit(image: Image.Image, max_w: int, max_h: int) -> Image.Image:
    scale = min(max_w / image.width, max_h / image.height, _MAX_UPSCALE)
    if scale <= 0:
        return image
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    if size == image.size:
        return image
    return image.resize(size, Image.Resampling.LANCZOS)


def _pick_layout(roles: set[str]) -> dict[str, tuple[int, int, int, int, int, int]]:
    core = frozenset(role for role in roles if role != "accessory")
    exact = _LAYOUTS.get(core)
    if exact is not None:
        return dict(exact)
    best = max(_LAYOUTS, key=lambda key: (len(key & core), -len(key ^ core)))
    layout = {role: box for role, box in _LAYOUTS[best].items() if role in core}
    missing = [role for role in core if role not in layout]
    for index, role in enumerate(missing):
        layout[role] = (300 + (index % 2) * 480, 1000 + (index // 2) * 200, 340, 300, 0, 3)
    return layout


def _soft_shadow(item: Image.Image, blur: int = 16, offset: tuple[int, int] = (8, 16), opacity: float = 0.22):
    pad = blur * 3
    alpha = Image.new("L", (item.width + pad * 2, item.height + pad * 2), 0)
    alpha.paste(item.getchannel("A"), (pad, pad))
    alpha = alpha.filter(ImageFilter.GaussianBlur(blur)).point(lambda value: int(value * opacity))
    shadow = Image.new("RGBA", alpha.size, (60, 50, 45, 0))
    shadow.putalpha(alpha)
    return shadow, pad, offset


def _alpha_at(canvas: Image.Image, image: Image.Image, x: int, y: int) -> None:
    left = max(0, -x)
    top = max(0, -y)
    right = min(image.width, canvas.width - x)
    bottom = min(image.height, canvas.height - y)
    if right <= left or bottom <= top:
        return
    canvas.alpha_composite(image.crop((left, top, right, bottom)), (x + left, y + top))


def render_collage(
    pieces: dict[str, Image.Image],
    *,
    occasion: str | None = None,
    season: str | None = None,
) -> Image.Image:
    items = {_canonical(role): image for role, image in pieces.items()}
    layout = _pick_layout(set(items))
    if "accessory" in items:
        layout["accessory"] = _ACCESSORY_SPOTS[0]
    rng = random.Random(_LAYOUT_SEED)
    canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), BG + (255,))
    ordered = sorted(layout.items(), key=lambda item: item[1][5])
    for role, (center_x, center_y, max_w, max_h, rotation, _layer) in ordered:
        source = items.get(role)
        if source is None:
            continue
        image = _fit(_trim(source), max_w, max_h)
        if rotation:
            image = _trim(image.rotate(rotation + rng.uniform(-1, 1), expand=True, resample=Image.Resampling.BICUBIC))
        shadow, pad, offset = _soft_shadow(image)
        x = int(center_x - image.width / 2)
        y = int(center_y - image.height / 2)
        _alpha_at(canvas, shadow, x - pad + offset[0], y - pad + offset[1])
        _alpha_at(canvas, image, x, y)
    draw = ImageDraw.Draw(canvas)
    parts = [label for label in (_OCCASION.get(occasion or ""), _SEASON.get(season or "")) if label]
    if parts:
        draw.text((60, 52), " · ".join(parts), fill=TITLE_COLOR, font=load_font(30, bold=True))
    footer_font = load_font(20, bold=False)
    footer_width = draw.textlength(FOOTER, font=footer_font)
    draw.text((CANVAS_W - 60 - footer_width, CANVAS_H - 56), FOOTER, fill=FOOTER_COLOR, font=footer_font)
    return canvas.convert("RGB")
