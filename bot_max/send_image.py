"""Картинка с подписью и клавиатурой в одном сообщении MAX."""

import logging

from maxapi.types.input_media import InputMediaBuffer

logger = logging.getLogger(__name__)


async def send_image_message(
    bot,
    chat_id: int,
    image: bytes,
    caption: str,
    keyboard=None,
    *,
    filename: str = "image.jpg",
) -> bool:
    """Отправляет картинку и кнопки вместе. Если не вышло — тот же текст без картинки."""
    attachments = [InputMediaBuffer(image, filename=filename)]
    if keyboard is not None:
        attachments.append(keyboard)
    try:
        await bot.send_message(chat_id=chat_id, text=caption, attachments=attachments)
        return True
    except Exception:
        logger.exception("MAX image send failed, sending text")
        fallback = [keyboard] if keyboard is not None else None
        await bot.send_message(chat_id=chat_id, text=caption, attachments=fallback)
        return False
