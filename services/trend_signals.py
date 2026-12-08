"""Свежие заголовки модных лент для промпта трендов.

Разбор RSS и Atom — стандартной библиотекой. Новых пакетов нет.
Защита от раздувания XML: лимит размера и отказ от DTD. Более строгий
разбор дал бы пакет defusedxml, его не добавляем.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import logging
import re
import time
import xml.etree.ElementTree as ET

import httpx

logger = logging.getLogger(__name__)

# Who What Wear около 3 МБ, поэтому потолок чуть выше, чтобы лента не обрезалась.
MAX_FEED_BYTES = 4 * 1024 * 1024
FEED_TIMEOUT_SECONDS = 10.0
SIGNAL_TTL_SECONDS = 24 * 60 * 60
MIN_SIGNALS = 10
MAX_SIGNALS = 20
MAX_AGE = timedelta(days=14)

_NO_EXTERNAL_SIGNALS = "(нет внешних сигналов — используй свои знания о трендах)"

_FASHION_HINTS = (
    "мода", "стиль", "fashion", "runway", "outfit", "trend", "shopping", "вещи", "одежд",
)
_OFFTOPIC = (
    "красот", "beauty", "макияж", "космет", "кино", "фильм", "сериал",
    "музык", "music", "рецепт", "гороскоп", "horoscope",
)
_OFFTOPIC_WORDS = ("еда", "food")
_CLOTHES = (
    "плать", "брюк", "пальто", "обув", "сумк", "тренч", "джинс", "юбк", "свитер",
    "трикотаж", "рубаш", "футбол", "куртк", "шарф", "лофер", "кроссов", "аксессуар",
    "outfit", "wardrobe", "одежд", "жакет", "пиджак", "кардиган",
)


@dataclass(frozen=True)
class TrendFeed:
    name: str
    url: str
    via: str  # direct — с сервера, proxy — через AI_PROXY_URL
    backup: bool = False


@dataclass(frozen=True)
class TrendHeadline:
    source: str
    title: str
    published: datetime
    link: str
    categories: tuple[str, ...]
    backup: bool = False


# Один список лент. Международные — через тот же прокси, что и AI.
FEEDS: tuple[TrendFeed, ...] = (
    TrendFeed("BURO", "https://www.buro247.ru/rss", "direct"),
    TrendFeed("The Blueprint", "https://theblueprint.ru/rss", "direct"),
    TrendFeed("Who What Wear", "https://www.whowhatwear.com/rss", "proxy"),
    TrendFeed("Vogue", "https://www.vogue.com/feed/rss", "proxy"),
    TrendFeed("WWD", "https://wwd.com/feed/", "proxy", backup=True),
    TrendFeed("PEOPLETALK", "https://peopletalk.ru/rss/", "direct", backup=True),
)

_SIGNAL_CACHE: dict[str, object] = {}


def clear_signal_cache() -> None:
    _SIGNAL_CACHE.clear()


def format_source_signals(items: list[TrendHeadline]) -> str:
    if not items:
        return _NO_EXTERNAL_SIGNALS
    lines = []
    for item in items:
        title = " ".join(item.title.split())
        date = item.published.astimezone(timezone.utc).strftime("%d.%m.%Y")
        lines.append(f"{item.source} — {title} — {date}")
    return "\n".join(lines)


async def collect_trend_signals(
    *,
    now: datetime | None = None,
    fetch=None,
) -> list[TrendHeadline]:
    """10–20 заголовков за 14 дней. Ошибка одной ленты не ломает остальные."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    cached = _read_signal_cache(moment)
    if cached is not None:
        return cached

    loader = fetch or _fetch_feed
    results = await asyncio.gather(
        *[_load_one(feed, loader) for feed in FEEDS],
        return_exceptions=True,
    )
    headlines: list[TrendHeadline] = []
    failures = 0
    for feed, result in zip(FEEDS, results):
        if isinstance(result, Exception):
            failures += 1
            logger.warning(
                "trend feed skipped name=%s reason=%s",
                feed.name,
                _short_reason(result),
            )
            continue
        headlines.extend(result)
    if failures == len(FEEDS):
        logger.warning("trend signals unavailable: all feeds failed")
        return []

    selected = select_headlines(headlines, moment)
    if not selected:
        logger.info("trend signals empty after filter")
        return []
    _SIGNAL_CACHE["saved_at"] = time.monotonic()
    _SIGNAL_CACHE["at"] = moment
    _SIGNAL_CACHE["items"] = list(selected)
    return selected


def select_headlines(items: list[TrendHeadline], now: datetime) -> list[TrendHeadline]:
    """Сначала основные ленты. Запасные и немодные — только если модных меньше 10.

    Еду, красоту, кино и гороскопы не добираем: их уже отсеял фильтр.
    """
    fresh = [item for item in items if _is_fresh(item.published, now)]
    fresh.sort(key=lambda item: -item.published.timestamp())
    primary = [item for item in fresh if not item.backup]
    backup = [item for item in fresh if item.backup]
    chosen: list[TrendHeadline] = []
    seen: set[tuple[str, str]] = set()

    def add(pool: list[TrendHeadline], limit: int) -> None:
        for item in pool:
            key = (item.source, " ".join(item.title.casefold().split()))
            if key in seen:
                continue
            if len(chosen) >= limit:
                return
            chosen.append(item)
            seen.add(key)

    add([item for item in primary if is_fashion(item)], MAX_SIGNALS)
    if len(chosen) < MIN_SIGNALS:
        add([item for item in backup if is_fashion(item)], MAX_SIGNALS)
    if len(chosen) < MIN_SIGNALS:
        add([item for item in primary if not is_offtopic(item)], MIN_SIGNALS)
    if len(chosen) < MIN_SIGNALS:
        add([item for item in backup if not is_offtopic(item)], MIN_SIGNALS)
    return chosen[:MAX_SIGNALS]


def is_fashion(item: TrendHeadline) -> bool:
    clothes = _clothes(item)
    if is_offtopic(item) and not clothes:
        return False
    link = (item.link or "").lower()
    if "/fashion/" in link:
        return True
    categories = _fold(" ".join(item.categories))
    if any(hint in categories for hint in _FASHION_HINTS):
        return True
    return clothes


def is_offtopic(item: TrendHeadline) -> bool:
    blob = _blob(item)
    if any(hint in blob for hint in _OFFTOPIC):
        return True
    return any(_word(blob, hint) for hint in _OFFTOPIC_WORDS)


def parse_feed(raw: bytes, feed: TrendFeed) -> list[TrendHeadline]:
    if not raw:
        return []
    if len(raw) > MAX_FEED_BYTES:
        raise ValueError("feed too large")
    lowered = raw.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise ValueError("dtd rejected")
    text = raw.decode("utf-8", errors="replace")
    if "turbo:" in text and "xmlns:turbo" not in text:
        text = re.sub(
            r"<rss\b",
            '<rss xmlns:turbo="http://turbo.yandex.ru"',
            text,
            count=1,
        )
    root = ET.fromstring(text)
    headlines: list[TrendHeadline] = []
    for node in root.iter():
        if _local(node.tag) not in {"item", "entry"}:
            continue
        title = " ".join(_child_text(node, "title").split())
        if not title:
            continue
        published = _published(node)
        if published is None:
            continue
        headlines.append(
            TrendHeadline(
                source=feed.name,
                title=title,
                published=published,
                link=_link(node),
                categories=tuple(_categories(node)),
                backup=feed.backup,
            )
        )
    return headlines


async def _load_one(feed: TrendFeed, fetch) -> list[TrendHeadline]:
    body = await fetch(feed)
    if not isinstance(body, (bytes, bytearray)):
        raise ValueError("feed body is not bytes")
    return parse_feed(bytes(body), feed)


async def _fetch_feed(feed: TrendFeed) -> bytes:
    from config.settings import settings

    timeout = httpx.Timeout(FEED_TIMEOUT_SECONDS)
    headers = {"User-Agent": "TrendSignals/1.0"}
    proxy = settings.ai_proxy_url if feed.via == "proxy" else None
    if proxy:
        import httpx_socks

        transport = httpx_socks.AsyncProxyTransport.from_url(proxy)
        client = httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
            trust_env=False,
            headers=headers,
            follow_redirects=True,
        )
    else:
        # 301 у BURO, Who What Wear и PEOPLETALK ведёт на тот же сайт. Без этого лента считается ошибкой.
        client = httpx.AsyncClient(
            timeout=timeout,
            trust_env=False,
            headers=headers,
            follow_redirects=True,
        )
    async with client:
        async with client.stream("GET", feed.url) as response:
            response.raise_for_status()
            buf = bytearray()
            async for chunk in response.aiter_bytes():
                buf.extend(chunk)
                if len(buf) > MAX_FEED_BYTES:
                    raise ValueError("feed too large")
            return bytes(buf)


def _read_signal_cache(now: datetime) -> list[TrendHeadline] | None:
    saved_at = _SIGNAL_CACHE.get("saved_at")
    items = _SIGNAL_CACHE.get("items")
    if not isinstance(saved_at, float) or not isinstance(items, list):
        return None
    if time.monotonic() - saved_at > SIGNAL_TTL_SECONDS:
        clear_signal_cache()
        return None
    cached_at = _SIGNAL_CACHE.get("at")
    if isinstance(cached_at, datetime) and abs((now - cached_at).total_seconds()) > MAX_AGE.total_seconds():
        clear_signal_cache()
        return None
    return list(items)


def _published(node: ET.Element) -> datetime | None:
    for name in ("pubDate", "published", "updated", "date"):
        raw = _child_text(node, name)
        if not raw:
            continue
        parsed = _parse_date(raw)
        if parsed is not None:
            return parsed
    return None


def _parse_date(value: str) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        parsed = None
    if parsed is None:
        iso = text.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(iso)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _is_fresh(published: datetime, now: datetime) -> bool:
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    delta = now - published
    return timedelta(days=-1) <= delta <= MAX_AGE


def _child_text(node: ET.Element, name: str) -> str:
    for child in list(node):
        if _local(child.tag) == name:
            return "".join(child.itertext()).strip()
    return ""


def _link(node: ET.Element) -> str:
    for child in list(node):
        if _local(child.tag) != "link":
            continue
        href = (child.attrib.get("href") or "").strip()
        if href:
            return href
        text = (child.text or "").strip()
        if text:
            return text
    return ""


def _categories(node: ET.Element) -> list[str]:
    found: list[str] = []
    for child in list(node):
        if _local(child.tag) != "category":
            continue
        term = (child.attrib.get("term") or "").strip() or "".join(child.itertext()).strip()
        if term:
            found.append(term)
    return found


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _blob(item: TrendHeadline) -> str:
    return _fold(" ".join((item.title, " ".join(item.categories), item.link)))


def _fold(value: str) -> str:
    return value.lower().replace("ё", "е")


def _clothes(item: TrendHeadline) -> bool:
    blob = _blob(item)
    return any(hint in blob for hint in _CLOTHES)


def _word(blob: str, needle: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", blob) is not None


def _short_reason(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    text = text[:120]
    return f"{type(exc).__name__}: {text}" if text != type(exc).__name__ else text
