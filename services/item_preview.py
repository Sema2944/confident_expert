"""Превью вещи: вырезка на плоском поле или исходное фото."""

from __future__ import annotations

import logging
from io import BytesIO

from aiogram.types import BufferedInputFile
from PIL import Image, ImageFilter

from services.collage_service import BG

logger = logging.getLogger(__name__)

_PREVIEW = 800


def flat_preview_jpeg(png_bytes: bytes) -> bytes:
    """Квадрат 800×800, вещь по центру, мягкая тень, без рамки и текста."""
    item = Image.open(BytesIO(png_bytes)).convert("RGBA")
    canvas = Image.new("RGBA", (_PREVIEW, _PREVIEW), BG + (255,))
    scale = min((_PREVIEW * 0.72) / item.width, (_PREVIEW * 0.72) / item.height, 1.6)
    size = (max(1, int(item.width * scale)), max(1, int(item.height * scale)))
    fitted = item.resize(size, Image.Resampling.LANCZOS)
    x = (_PREVIEW - fitted.width) // 2
    y = (_PREVIEW - fitted.height) // 2
    pad = 24
    layer = Image.new("RGBA", (fitted.width + pad * 2, fitted.height + pad * 2), (0, 0, 0, 0))
    shadow = Image.new("RGBA", fitted.size, (0, 0, 0, 56))
    layer.paste(shadow, (pad, pad), fitted.getchannel("A"))
    canvas.alpha_composite(layer.filter(ImageFilter.GaussianBlur(16)), (x - pad + 8, y - pad + 16))
    canvas.alpha_composite(fitted, (x, y))
    buffer = BytesIO()
    canvas.convert("RGB").save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


async def item_preview(item: dict, user_id: int) -> str | BufferedInputFile:
    """file_id уже сохранённого превью, JPEG на плоском поле или исходное фото."""
    status = str(item.get("cutout_status") or "")
    processed = item.get("processed_file_id")
    original = item.get("telegram_file_id")
    if status == "ok" and str(item.get("cutout_preview") or "") == "1" and isinstance(processed, str) and processed:
        return processed
    if status == "ok":
        try:
            from services.s3_storage_service import s3_service

            png = s3_service.get_cutout(user_id, int(item["id"]))
            if png:
                jpeg = flat_preview_jpeg(png)
                return BufferedInputFile(jpeg, filename=f"item_{item['id']}.jpg")
        except Exception:
            logger.exception("Cutout preview failed for item %s", item.get("id"))
    fallback = processed or original
    return str(fallback) if isinstance(fallback, str) else ""


async def store_preview_file_id(user_id: int, item_id: int, file_id: str) -> None:
    from bot.storage import update_item_metadata, update_processed_file_id

    await update_processed_file_id(user_id, item_id, file_id)
    await update_item_metadata(user_id, item_id, {"cutout_preview": "1"})
