import asyncio
import time

import httpx
import pytest
from aiogram.client.session.aiohttp import AiohttpSession
from httpx_socks import AsyncProxyTransport
from python_socks import ProxyConnectionError, ProxyTimeoutError

from bot.main import create_telegram_bot
from config.settings import Settings, settings
from services.ai_http import ConnectRetryTransport, ai_async_client


def _inner(client: httpx.AsyncClient):
    transport = client._transport
    return transport.inner if isinstance(transport, ConnectRetryTransport) else transport


def test_telegram_bot_without_proxy(monkeypatch):
    monkeypatch.setattr(settings, "tg_proxy_url", None)
    bot = create_telegram_bot("123456:FAKE")
    assert bot.session.proxy is None


def test_telegram_bot_with_proxy(monkeypatch):
    monkeypatch.setattr(settings, "tg_proxy_url", "http://u:p@127.0.0.1:3128")
    bot = create_telegram_bot("123456:FAKE")
    assert isinstance(bot.session, AiohttpSession)
    assert bot.session.proxy


def test_ai_async_client_with_and_without_proxy(monkeypatch):
    monkeypatch.setattr(settings, "ai_proxy_url", None)
    plain = ai_async_client(5.0)
    assert not isinstance(_inner(plain), AsyncProxyTransport)
    monkeypatch.setattr(settings, "ai_proxy_url", "socks5://127.0.0.1:1080")
    proxied = ai_async_client(5.0)
    assert isinstance(proxied._transport, ConnectRetryTransport)
    assert isinstance(_inner(proxied), AsyncProxyTransport)


def test_empty_ai_api_base_falls_back_to_default():
    loaded = Settings(ai_api_base="", bot_token="1:x")
    assert loaded.ai_api_base == "https://api.openai.com/v1"


def test_proxy_defaults_keep_images_on_proxy():
    loaded = Settings(bot_token="1:x", _env_file=None)
    assert loaded.image_use_proxy is True
    assert loaded.ai_proxy_connect_timeout == 15.0
    assert Settings(bot_token="1:x", ai_proxy_connect_timeout=0, _env_file=None).ai_proxy_connect_timeout == 15.0


def test_proxied_client_splits_connect_and_read_timeouts(monkeypatch):
    monkeypatch.setattr(settings, "ai_proxy_url", "http://u:p@127.0.0.1:3128")
    monkeypatch.setattr(settings, "ai_proxy_connect_timeout", 15.0)
    chat = ai_async_client(60.0)
    assert chat.timeout.connect == 15.0
    assert chat.timeout.read == 60.0
    image = ai_async_client(120.0, kind="image")
    assert image.timeout.connect == 15.0
    assert image.timeout.read == 120.0


def test_image_proxy_flag(monkeypatch):
    monkeypatch.setattr(settings, "ai_proxy_url", "http://u:p@127.0.0.1:3128")
    monkeypatch.setattr(settings, "image_use_proxy", True)
    assert isinstance(_inner(ai_async_client(5.0, kind="image")), AsyncProxyTransport)

    monkeypatch.setattr(settings, "image_use_proxy", False)
    image = ai_async_client(5.0, kind="image")
    assert not isinstance(_inner(image), AsyncProxyTransport)
    assert isinstance(_inner(image), httpx.AsyncHTTPTransport)
    assert image.trust_env is False
    chat = ai_async_client(5.0)
    assert isinstance(_inner(chat), AsyncProxyTransport)


class _FakeInner(httpx.AsyncBaseTransport):
    def __init__(self, events):
        self.events = list(events)
        self.calls = 0

    async def handle_async_request(self, request):
        self.calls += 1
        event = self.events.pop(0)
        if isinstance(event, BaseException):
            raise event
        return event


def _request() -> httpx.Request:
    return httpx.Request("POST", "https://api.openai.com/v1/chat/completions", json={"model": "m"})


@pytest.mark.parametrize(
    "error",
    [
        ProxyTimeoutError("Proxy connection timed out: 15"),
        ProxyConnectionError("Could not connect to proxy"),
        httpx.ConnectError("connect failed"),
        httpx.ConnectTimeout("connect timed out"),
    ],
)
def test_connect_error_is_retried(error):
    inner = _FakeInner([error, httpx.Response(200, json={"ok": True})])
    response = asyncio.run(ConnectRetryTransport(inner, pause=0).handle_async_request(_request()))
    assert response.status_code == 200
    assert inner.calls == 2


def test_connect_retries_are_limited():
    inner = _FakeInner([ProxyTimeoutError("t")] * 3)
    with pytest.raises(ProxyTimeoutError):
        asyncio.run(ConnectRetryTransport(inner, retries=2, pause=0).handle_async_request(_request()))
    assert inner.calls == 3


@pytest.mark.parametrize(
    "error",
    [
        httpx.ReadTimeout("read timed out"),
        httpx.RemoteProtocolError("Server disconnected without sending a response."),
        httpx.ReadError("connection reset"),
    ],
)
def test_errors_after_connect_are_not_retried(error):
    inner = _FakeInner([error, httpx.Response(200)])
    with pytest.raises(type(error)):
        asyncio.run(ConnectRetryTransport(inner, pause=0).handle_async_request(_request()))
    assert inner.calls == 1


@pytest.mark.parametrize("status", [429, 500, 502])
def test_api_error_responses_are_not_retried(status):
    inner = _FakeInner([httpx.Response(status), httpx.Response(200)])
    response = asyncio.run(ConnectRetryTransport(inner, pause=0).handle_async_request(_request()))
    assert response.status_code == status
    assert inner.calls == 1


def test_silent_proxy_hits_connect_timeout_not_read_timeout(monkeypatch):
    """Прокси принял TCP и молчит на CONNECT: ждём connect-таймаут, а не таймаут чтения."""
    accepted = 0

    async def scenario():
        nonlocal accepted
        held = []

        async def silent(reader, writer):
            nonlocal accepted
            accepted += 1
            held.append(writer)

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(settings, "ai_proxy_url", f"http://u:p@127.0.0.1:{port}")
        monkeypatch.setattr(settings, "ai_proxy_connect_timeout", 0.3)
        started = time.monotonic()
        try:
            async with ai_async_client(60.0) as client:
                with pytest.raises(ProxyTimeoutError):
                    await client.post("https://api.openai.com/v1/chat/completions", json={})
        finally:
            for writer in held:
                writer.close()
            server.close()
            await server.wait_closed()
        return time.monotonic() - started

    elapsed = asyncio.run(scenario())
    assert accepted == 3
    assert elapsed < 10


def test_connect_retry_pause_grows():
    transport = ConnectRetryTransport(_FakeInner([httpx.Response(200)]))
    assert transport._pause_for(1) == 1
    assert transport._pause_for(2) == 3


def test_photo_send_retries_one_proxy_timeout(monkeypatch):
    from bot.utils.retry import safe_answer_photo

    calls = {"n": 0}

    async def answer_photo(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProxyTimeoutError("once")
        return "sent"

    target = type("Target", (), {})()
    target.answer_photo = answer_photo

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("bot.utils.retry.asyncio.sleep", no_sleep)
    result = asyncio.run(safe_answer_photo(target, photo=b"x"))
    assert result == "sent"
    assert calls["n"] == 2


def test_send_logs_error_when_every_attempt_fails(monkeypatch, caplog):
    import logging

    from bot.utils.retry import safe_answer

    calls = {"n": 0}

    async def answer(text, **kwargs):
        calls["n"] += 1
        raise ProxyTimeoutError("full proxy failure")

    target = type("Target", (), {})()
    target.answer = answer

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("bot.utils.retry.asyncio.sleep", no_sleep)
    with caplog.at_level(logging.ERROR):
        with pytest.raises(ProxyTimeoutError):
            asyncio.run(safe_answer(target, "Сервис отвечает медленно, попробуй ещё раз через минуту"))
    assert calls["n"] == 3
    assert "full proxy failure" in caplog.text
    assert "ProxyTimeoutError" not in "Сервис отвечает медленно, попробуй ещё раз через минуту"
