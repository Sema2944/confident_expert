"""Повторы отправки в Telegram. Запросы к AI сюда не входят."""

import asyncio
import logging

from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter

logger = logging.getLogger(__name__)

try:
    from aiohttp_socks import ProxyTimeoutError as AiohttpProxyTimeoutError
except ImportError:  # pragma: no cover
    AiohttpProxyTimeoutError = ()  # type: ignore[misc, assignment]

try:
    from python_socks import ProxyTimeoutError as SocksProxyTimeoutError
except ImportError:  # pragma: no cover
    SocksProxyTimeoutError = ()  # type: ignore[misc, assignment]

# Две повторные попытки: пауза 1 с, затем 3 с.
_SEND_PAUSES = (1, 3)


def _is_send_network_error(exc: BaseException) -> bool:
    if isinstance(exc, TelegramNetworkError):
        return True
    if AiohttpProxyTimeoutError and isinstance(exc, AiohttpProxyTimeoutError):
        return True
    if SocksProxyTimeoutError and isinstance(exc, SocksProxyTimeoutError):
        return True
    return type(exc).__name__ == "ProxyTimeoutError"


async def _call_with_send_retry(func):
    """Повтор только отправки. После всех неудач полная ошибка остаётся в логе."""
    attempt = 0
    while True:
        try:
            return await func()
        except TelegramRetryAfter as exc:
            logger.warning("TelegramRetryAfter: sleeping %s seconds", exc.retry_after)
            await asyncio.sleep(exc.retry_after + 1)
            return await func()
        except Exception as exc:
            if not _is_send_network_error(exc) or attempt >= len(_SEND_PAUSES):
                if _is_send_network_error(exc):
                    logger.exception("Telegram send failed")
                raise
            delay = _SEND_PAUSES[attempt]
            attempt += 1
            logger.warning(
                "Telegram send failed (%s), retry %s/%s in %ss",
                type(exc).__name__,
                attempt,
                len(_SEND_PAUSES),
                delay,
            )
            await asyncio.sleep(delay)


async def safe_answer(target, text, **kwargs):
    """answer с повтором при таймауте сети или прокси."""
    return await _call_with_send_retry(lambda: target.answer(text, **kwargs))


async def safe_answer_photo(target, **kwargs):
    """answer_photo с повтором при TelegramRetryAfter и при таймауте прокси."""
    return await _call_with_send_retry(lambda: target.answer_photo(**kwargs))
