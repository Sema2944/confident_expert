"""Сетка мини-коллажей кандидатов. Собирается локально, без запроса к ИИ."""

from __future__ import annotations

import asyncio
import logging
from io import BytesIO

logger = logging.getLogger(__name__)

_CELL_W = 360
_CELL_H = 440
_MAX_PIXELS = 1_200_000
_DOWNLOAD_TIMEOUT = 6.0


def stamp_number(image, number: int, origin: tuple[int, int] = (8, 8)) -> None:
    """Номер candidate_id в углу ячейки. Номер не пересчитывается."""
    from PIL import ImageDraw

    from services.font_loader import load_font

    x, y = origin
    draw = ImageDraw.Draw(image)
    draw.rectangle((x, y, x + 48, y + 48), fill=(255, 255, 255))
    draw.text((x + 10, y + 6), str(int(number)), fill=(20, 20, 20), font=load_font(28, bold=True))


def _pieces(outfit, images: dict) -> dict:
    pieces = {}
    for slot, file_ids in (getattr(outfit, "items", None) or {}).items():
        for file_id in file_ids or []:
            image = images.get(file_id)
            if image is None:
                continue
            role = "accessory" if slot in {"accessories", "headwear"} else slot
            pieces.setdefault(role, image)
            break
    return pieces


async def _load_file(service, file_id: str, bot, s3_items: dict | None):
    info = (s3_items or {}).get(file_id) or ()
    user_id = info[0] if len(info) > 0 else None
    item_id = info[1] if len(info) > 1 else None
    status = info[2] if len(info) > 2 else ""
    retry_at = info[3] if len(info) > 3 else ""
    cutout = await service._load_cutout(user_id, item_id, status, retry_at)
    if cutout is not None:
        return file_id, cutout
    image = await service._download_image(
        bot=bot, file_id=file_id, user_id=user_id, item_id=item_id,
    )
    return file_id, image


def _compose(cells: list[tuple[int, object]]):
    from PIL import Image

    count = len(cells)
    cols = 3 if count > 2 else max(1, count)
    rows = (count + cols - 1) // cols
    canvas = Image.new("RGB", (cols * _CELL_W, rows * _CELL_H), (245, 243, 240))
    for index, (_number, image) in enumerate(cells):
        thumb = image.convert("RGB").resize((_CELL_W, _CELL_H), Image.Resampling.LANCZOS)
        canvas.paste(thumb, ((index % cols) * _CELL_W, (index // cols) * _CELL_H))
    for index, (number, _image) in enumerate(cells):
        origin = ((index % cols) * _CELL_W + 8, (index // cols) * _CELL_H + 8)
        stamp_number(canvas, int(number), origin)
    pixels = canvas.width * canvas.height
    if pixels > _MAX_PIXELS:
        scale = (_MAX_PIXELS / pixels) ** 0.5
        canvas = canvas.resize(
            (max(1, int(canvas.width * scale)), max(1, int(canvas.height * scale))),
            Image.Resampling.LANCZOS,
        )
    return canvas


async def build_contact_sheet(candidates, bot, s3_items) -> bytes | None:
    """JPEG-сетка до 6 кандидатов. Номер в углу равен candidate_id. Скачивание — не дольше 6 с."""
    from services.collage_service import render_collage
    from services.outfit_service import OutfitImageService

    chosen = [outfit for outfit in list(candidates or [])[:6] if outfit is not None]
    if not chosen:
        return None
    file_ids: list[str] = []
    for outfit in chosen:
        for ids in (getattr(outfit, "items", None) or {}).values():
            for file_id in ids or []:
                if file_id and file_id not in file_ids:
                    file_ids.append(file_id)
    if not file_ids:
        return None
    if bot is None and not s3_items:
        return None
    service = OutfitImageService()
    loaded = await asyncio.wait_for(
        asyncio.gather(*(_load_file(service, file_id, bot, s3_items) for file_id in file_ids)),
        timeout=_DOWNLOAD_TIMEOUT,
    )
    images = {file_id: image for file_id, image in loaded if image is not None}
    if not images:
        return None
    cells = []
    for outfit in chosen:
        pieces = _pieces(outfit, images)
        if not pieces:
            continue
        number = int(outfit.candidate_id or (len(cells) + 1))
        cells.append((number, render_collage(pieces)))
    if not cells:
        return None
    buffer = BytesIO()
    _compose(cells).save(buffer, format="JPEG", quality=80)
    payload = buffer.getvalue()
    if not payload:
        return None
    return payload
