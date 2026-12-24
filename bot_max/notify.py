"""Объект MAX-бота для отправки из вебхука ЮKassa и планировщика.

MAX-бот создаётся внутри bot_max.max_main.main() в том же процессе, что и Telegram.
Если он не запущен, отправка тихо пропускается.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_bot = None
_username: str | None = None


def set_max_bot(bot, username: str | None = None) -> None:
    global _bot, _username
    _bot = bot
    _username = (username or "").strip().lstrip("@") or None


def get_max_bot():
    return _bot


def get_max_username() -> str | None:
    return _username


async def send_max_message(user_id: int, text: str, attachments: list | None = None) -> bool:
    """Личное сообщение в MAX. False, если бот не запущен или MAX вернул ошибку."""
    if _bot is None:
        logger.warning("MAX bot is not running in this process; message to user %s skipped", user_id)
        return False
    try:
        await _bot.send_message(user_id=int(user_id), text=text, attachments=attachments or None)
        return True
    except Exception as exc:
        logger.warning("MAX send to user %s failed: %s", user_id, type(exc).__name__)
        return False
