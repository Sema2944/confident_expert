import logging

from aiogram import Bot

from config.settings import settings


class AdminNotifyService:
    # Telegram-бот процесса: MAX-обработчики уведомляют админа через него.
    _bot: Bot | None = None

    @classmethod
    def register_bot(cls, bot: Bot | None) -> None:
        cls._bot = bot

    @classmethod
    def registered_bot(cls) -> Bot | None:
        return cls._bot

    @staticmethod
    async def notify(bot: Bot | None, text: str) -> None:
        if not settings.admin_id:
            return
        target = bot or AdminNotifyService._bot
        if target is None:
            logging.warning("AdminNotifyService: no Telegram bot registered, notification skipped")
            return
        try:
            await target.send_message(settings.admin_id, text, parse_mode="HTML")
        except Exception:
            logging.exception("AdminNotifyService: failed to send notification")
