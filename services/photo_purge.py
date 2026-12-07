"""Стирание фото и вырезки вещи. Тот же путь, что у бота."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def purge_stored_photos(user_id: int, item_ids: list[int]) -> None:
    """Стереть фото и вырезку. Ошибка S3 не должна срывать ответ пользователю."""
    try:
        from services.s3_storage_service import s3_service
    except Exception:
        logger.exception("S3 service import failed")
        return
    for item_id in item_ids:
        try:
            s3_service.delete_photo(user_id, int(item_id))
        except Exception:
            logger.exception("S3 delete photo failed item=%s", item_id)
        try:
            s3_service.delete_cutout(user_id, int(item_id))
        except Exception:
            logger.exception("S3 delete cutout failed item=%s", item_id)
