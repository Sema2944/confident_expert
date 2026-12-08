"""Фото вещи для Mini App: вырезка, исходник, Telegram, иначе плитка."""

from __future__ import annotations

import logging
from io import BytesIO

logger = logging.getLogger(__name__)

_PLACEHOLDER: bytes | None = None


def placeholder_jpeg() -> bytes:
    global _PLACEHOLDER
    if _PLACEHOLDER is None:
        from PIL import Image

        image = Image.new("RGB", (800, 800), (245, 243, 240))
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=85)
        _PLACEHOLDER = buffer.getvalue()
    return _PLACEHOLDER


def _content_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"RIFF"):
        return "image/webp"
    return "image/jpeg"


async def load_item_photo(user_id: int, item: dict, bot=None) -> tuple[bytes, str]:
    """Сначала вырезка на плоском поле, потом фото из хранилища, потом Telegram."""
    item_id = int(item["id"])
    try:
        from services.item_preview import flat_preview_jpeg
        from services.s3_storage_service import s3_service

        cutout = s3_service.get_cutout(user_id, item_id)
        if cutout:
            return flat_preview_jpeg(cutout), "image/jpeg"
        photo = s3_service.get_photo(user_id, item_id)
        if photo:
            return photo, _content_type(photo)
    except Exception:
        logger.exception("miniapp photo lookup failed item=%s", item_id)

    file_id = item.get("telegram_file_id")
    if bot is not None and isinstance(file_id, str) and file_id and not file_id.startswith("max:"):
        try:
            from services.outfit_visualization_service import download_telegram_photo

            data = await download_telegram_photo(bot, file_id)
            if data:
                return data, _content_type(data)
        except Exception:
            logger.exception("miniapp telegram photo failed item=%s", item_id)
    return placeholder_jpeg(), "image/jpeg"
