"""HTTP-клиент для запросов к AI_API_BASE и IMAGE_API_BASE. Прокси только из AI_PROXY_URL."""
import asyncio
import logging

import httpx
import httpx_socks
from python_socks import ProxyConnectionError, ProxyTimeoutError

from config.settings import settings

logger = logging.getLogger(__name__)

# Только ошибки до отправки запроса наверх: повтор не спишет деньги второй раз.
# Таймаут чтения, обрыв после отправки, 429 и 5xx сюда не входят.
CONNECT_ERRORS = (ProxyTimeoutError, ProxyConnectionError, httpx.ConnectError, httpx.ConnectTimeout)
CONNECT_RETRIES = 2
# Растущая пауза: первая повторная попытка через 1 с, вторая через 3 с.
CONNECT_RETRY_PAUSES = (1.0, 3.0)


class ConnectRetryTransport(httpx.AsyncBaseTransport):
    """Повторяет запрос, только если не удалось установить соединение."""

    def __init__(
        self,
        inner: httpx.AsyncBaseTransport,
        retries: int = CONNECT_RETRIES,
        pause: float | tuple[float, ...] = CONNECT_RETRY_PAUSES,
    ) -> None:
        self.inner = inner
        self.retries = retries
        self.pause = pause

    def _pause_for(self, attempt: int) -> float:
        pause = self.pause
        if isinstance(pause, (int, float)):
            return float(pause)
        pauses = tuple(pause)
        if not pauses:
            return 0.0
        index = min(max(attempt - 1, 0), len(pauses) - 1)
        return float(pauses[index])

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        attempt = 0
        while True:
            try:
                return await self.inner.handle_async_request(request)
            except CONNECT_ERRORS as exc:
                if attempt >= self.retries:
                    raise
                attempt += 1
                logger.warning(
                    "AI connect failed host=%s error=%s, retry %d/%d",
                    request.url.host,
                    type(exc).__name__,
                    attempt,
                    self.retries,
                )
                await asyncio.sleep(self._pause_for(attempt))

    async def aclose(self) -> None:
        await self.inner.aclose()


def ai_async_client(timeout: float, *, kind: str = "ai") -> httpx.AsyncClient:
    """kind="ai" — AI_API_BASE (chat). kind="image" — IMAGE_API_BASE, учитывает IMAGE_USE_PROXY."""
    timeouts = httpx.Timeout(timeout, connect=min(float(settings.ai_proxy_connect_timeout), float(timeout)))
    if kind == "image" and not settings.image_use_proxy:
        # Напрямую с сервера: без AI_PROXY_URL и без глобальных HTTP(S)_PROXY.
        inner = httpx.AsyncHTTPTransport(trust_env=False)
        return httpx.AsyncClient(transport=ConnectRetryTransport(inner), timeout=timeouts, trust_env=False)
    proxy = settings.ai_proxy_url or None
    if not proxy:
        # Пусто: без прокси, как раньше.
        return httpx.AsyncClient(timeout=timeout)
    # httpx-socks, а не socksio через proxies=/proxy= (тот даёт Malformed reply).
    # connect у httpx-socks покрывает TCP до прокси, CONNECT и TLS до хоста.
    inner = httpx_socks.AsyncProxyTransport.from_url(proxy, retries=1)
    return httpx.AsyncClient(transport=ConnectRetryTransport(inner), timeout=timeouts, trust_env=False)
