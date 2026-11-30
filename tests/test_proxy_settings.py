from aiogram.client.session.aiohttp import AiohttpSession
from httpx_socks import AsyncProxyTransport

from bot.main import create_telegram_bot
from config.settings import Settings, settings
from services.ai_http import ai_async_client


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
    assert not isinstance(plain._transport, AsyncProxyTransport)
    monkeypatch.setattr(settings, "ai_proxy_url", "socks5://127.0.0.1:1080")
    proxied = ai_async_client(5.0)
    assert isinstance(proxied._transport, AsyncProxyTransport)


def test_empty_ai_api_base_falls_back_to_default():
    loaded = Settings(ai_api_base="", bot_token="1:x")
    assert loaded.ai_api_base == "https://api.openai.com/v1"
