"""HTTP-клиент для запросов к AI_API_BASE и IMAGE_API_BASE. Прокси только из AI_PROXY_URL."""
import httpx
import httpx_socks

from config.settings import settings


def ai_async_client(timeout: float) -> httpx.AsyncClient:
    # Пусто: без прокси, как раньше.
    # С прокси: httpx-socks, а не socksio через proxies=/proxy= (тот даёт Malformed reply).
    proxy = settings.ai_proxy_url or None
    if not proxy:
        return httpx.AsyncClient(timeout=timeout)
    transport = httpx_socks.AsyncProxyTransport.from_url(proxy, retries=1)
    return httpx.AsyncClient(transport=transport, timeout=timeout, trust_env=False)
