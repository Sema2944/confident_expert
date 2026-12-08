import asyncio
import logging

import httpx
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import ErrorEvent

from bot.navigation import USER_ERROR_TEXT, USER_ERROR_TEXT_GENERIC
from bot.utils.retry import safe_answer

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.state import default_state
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot.routers import feedback, menu, outfits, payment, search, subscription, survey, trends, voice, wardrobe
from bot.middlewares.rate_limit import RateLimitMiddleware
from bot.middlewares.update_log import IncomingUpdateLogMiddleware
from bot.runtime import build_fsm_storage
from bot.states import BotStates
from bot.storage import init_storage
from config.logging import setup_logging
from config.settings import settings


def create_telegram_bot(token: str) -> Bot:
    """aiogram Bot. Если задан TG_PROXY_URL, все запросы к Telegram идут через прокси."""
    proxy = settings.tg_proxy_url
    if proxy:
        return Bot(token=token, session=AiohttpSession(proxy=proxy))
    return Bot(token=token)


async def log_telegram_identity(bot: Bot) -> None:
    """Пишет username из getMe. Токен и имя пользователя в лог не попадают."""
    try:
        me = await bot.get_me()
    except Exception:
        logging.exception("Telegram getMe failed")
        return
    username = f"@{me.username}" if me.username else None
    logging.info("Telegram getMe: id=%s username=%s", me.id, username)


def build_dispatcher(storage=None) -> Dispatcher:
    if storage is None:
        storage = build_fsm_storage(settings.redis_url)
    dispatcher = Dispatcher(storage=storage)
    dispatcher.update.outer_middleware(IncomingUpdateLogMiddleware())
    dispatcher.message.middleware(RateLimitMiddleware())
    dispatcher.include_router(menu.router)
    # Сначала глобальные кнопки меню / образов / оплаты — иначе wardrobe_view перехватывает любой текст
    dispatcher.include_router(outfits.router)
    dispatcher.include_router(trends.router)
    dispatcher.include_router(payment.router)
    dispatcher.include_router(subscription.router)
    dispatcher.include_router(wardrobe.router)
    dispatcher.include_router(search.router)
    dispatcher.include_router(voice.router)
    # survey must be before feedback (feedback has catch-all callback handler)
    dispatcher.include_router(survey.router)
    dispatcher.include_router(feedback.router)

    fallback_router = Router(name="fallback_menu")

    @fallback_router.message(F.text, StateFilter(default_state, BotStates.menu))
    async def idle_free_text(message: Message, state: FSMContext) -> None:
        from bot.routers.outfits import handle_idle_text
        await handle_idle_text(message, state)

    dispatcher.include_router(fallback_router)

    dispatcher.errors.register(global_error_handler)

    return dispatcher


def _is_slow_service_error(exc: BaseException) -> bool:
    """Сетевые и прокси-таймауты. Остальные ошибки — обычный сбой кода."""
    if isinstance(exc, (TimeoutError, TelegramNetworkError, httpx.TimeoutException, httpx.ConnectError)):
        return True
    return any(cls.__name__ == "ProxyTimeoutError" for cls in type(exc).mro())


def notice_for_exception(exc: BaseException) -> tuple[str, str]:
    """Текст человеку и админу. Имя исключения в эти строки не входит."""
    if _is_slow_service_error(exc):
        return USER_ERROR_TEXT, "⚠️ Сбой: сервис отвечал медленно (подробности в логе)"
    return USER_ERROR_TEXT_GENERIC, "⚠️ Сбой в боте (подробности в логе)"


async def global_error_handler(event: ErrorEvent, bot: Bot) -> None:
    """Пользователю и админу — короткая фраза. Имя исключения и traceback только в лог."""
    name = type(event.exception).__name__
    logging.exception("Unhandled error: %s", name)
    user_text, admin_text = notice_for_exception(event.exception)
    try:
        from services.admin_notify_service import AdminNotifyService
        from bot.storage import increment_daily_stat
        await increment_daily_stat("errors_count")
        await AdminNotifyService.notify(bot, admin_text)
    except Exception:
        logging.exception("Failed to notify admin about %s", name)
    await _reply_user_error(event, user_text)


async def _reply_user_error(event: ErrorEvent, user_text: str) -> None:
    update = event.update
    try:
        message = getattr(update, "message", None)
        if message is not None:
            await safe_answer(message, user_text)
            return
        callback = getattr(update, "callback_query", None)
        if callback is not None:
            if callback.message is not None:
                await safe_answer(callback.message, user_text)
            try:
                await callback.answer()
            except Exception:
                pass
            return
        edited = getattr(update, "edited_message", None)
        if edited is not None:
            await safe_answer(edited, user_text)
    except Exception:
        logging.exception("Failed to send error notice to user")


def _log_router_overview(dispatcher: Dispatcher) -> None:
    routers = list(getattr(dispatcher, "sub_routers", []))
    logging.info("Connected routers (%s): %s", len(routers), ", ".join(router.name for router in routers))

    for router in routers:
        callback_handlers = len(router.observers["callback_query"].handlers)
        logging.info("Router '%s' callback_query handlers: %s", router.name, callback_handlers)


async def main() -> None:
    setup_logging(settings.log_level)
    tg_token = (settings.bot_token or "").strip()
    if not tg_token:
        raise RuntimeError(
            "BOT_TOKEN не задан — для Telegram-бота нужен токен (python -m bot.main). "
            "Для только MAX используйте python -m bot_max.max_main."
        )
    await init_storage()
    bot = create_telegram_bot(tg_token)
    await log_telegram_identity(bot)
    dispatcher = build_dispatcher()
    _log_router_overview(dispatcher)

    await bot.delete_webhook(drop_pending_updates=True)

    logging.info("Bot started")
    await dispatcher.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
