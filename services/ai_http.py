"""HTTP-клиент для запросов к AI_API_BASE и IMAGE_API_BASE. Прокси только из AI_PROXY_URL."""
import inspect

import httpx

from config.settings import settings


def ai_async_client(timeout: float) -> httpx.AsyncClient:
    # Пусто: без прокси, как раньше.
    # httpx 0.26 принимает proxies=, с 0.28 — proxy=.
    proxy = settings.ai_proxy_url or None
    if not proxy:
        return httpx.AsyncClient(timeout=timeout)
    params = inspect.signature(httpx.AsyncClient.__init__).parameters
    if "proxy" in params:
        return httpx.AsyncClient(timeout=timeout, proxy=proxy)
    return httpx.AsyncClient(timeout=timeout, proxies=proxy)
