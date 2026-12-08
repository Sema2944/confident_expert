from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import re
import time

from config.settings import settings
from services.ai_http import ai_async_client

_CACHE_TTL_SECONDS = 24 * 60 * 60
# Запасной текст живёт недолго: повтор не ждёт упавший AI по 60 секунд.
_FALLBACK_CACHE_TTL_SECONDS = 20 * 60
_CACHE: dict[tuple[str, int], tuple[float, str]] = {}
_CACHE_TTL: dict[tuple[str, int], float] = {}
_CACHE_SOURCE: dict[tuple[str, int], str] = {}
_USED_SIGNALS: dict[tuple[str, int], list] = {}

_LINE_LIMIT = 70
_MESSAGE_LIMIT = 4096
_NO_EXTERNAL_SIGNALS = "(нет внешних сигналов — используй свои знания о трендах)"


class FashionTrendService:
    """Builds a short Russian digest for current fashion trends."""

    _PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "fashion_trends.txt"

    _SEASON_LABELS = {
        "winter": "зима", "demi": "демисезон", "summer": "лето", "all": "текущий сезон",
    }

    async def get_trend_digest(self, season: str = "all", year: int | None = None) -> str:
        target_year = year or datetime.now().year
        fresh = _peek_cache(season, target_year)
        if fresh is not None:
            digest, age, source = fresh
            logging.info(
                "trend cache hit season=%s year=%s age_seconds=%d source=%s",
                season,
                target_year,
                int(age),
                source,
            )
            return digest

        logging.info("trend cache miss season=%s year=%s", season, target_year)
        if not settings.ai_api_key:
            return _remember_fallback(season, target_year)

        try:
            result = await self._call_ai(season=season, year=target_year)
            if result:
                _remember(
                    season,
                    target_year,
                    result,
                    ttl=_CACHE_TTL_SECONDS,
                    source="ai",
                    signals=list(getattr(self, "_last_signals", []) or []),
                )
                logging.info("trend digest source=ai season=%s year=%s", season, target_year)
                return result
        except Exception:
            logging.exception("Fashion trend AI request failed")

        return _remember_fallback(season, target_year)

    def has_fresh_cache(self, season: str = "all", year: int | None = None) -> bool:
        """Есть ли уже ответ в памяти. Без записи в лог: лог пишет get_trend_digest."""
        target_year = year or datetime.now().year
        return _peek_cache(season, target_year) is not None

    def materials_line(self, season: str = "all", year: int | None = None) -> str | None:
        """Издания, чьи заголовки реально ушли в промпт. Для запасного текста строки нет."""
        target_year = year or datetime.now().year
        key = (season, target_year)
        if _CACHE_SOURCE.get(key) != "ai":
            return None
        return publications_line(_USED_SIGNALS.get(key) or [])

    async def _call_ai(self, season: str, year: int) -> str | None:
        signals = await self._load_signals()
        self._last_signals = list(signals)
        source_signals = format_signals_for_prompt(signals)
        template = self._PROMPT_PATH.read_text(encoding="utf-8")
        safe_signals = source_signals.replace("{", "{{").replace("}", "}}")
        prompt = template.format(
            source_signals=safe_signals,
            season=self._SEASON_LABELS.get(season, season),
            year=year,
        )

        headers = {
            "Authorization": f"Bearer {settings.ai_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": settings.ai_model,
            "temperature": 0.5,
            "messages": [
                {"role": "user", "content": prompt},
            ],
        }

        async with ai_async_client(60.0) as client:
            response = await client.post(
                f"{settings.ai_api_base.rstrip('/')}/chat/completions",
                headers=headers,
                json=payload,
            )
            response.raise_for_status()

        choices = response.json().get("choices") or []
        if not choices:
            return None
        return choices[0].get("message", {}).get("content", "").strip() or None

    async def _load_signals(self) -> list:
        """Полный дайджест по-прежнему один. Сигналы подставляет соседний модуль."""
        from services.trend_signals import collect_trend_signals

        try:
            return await collect_trend_signals()
        except Exception:
            logging.exception("trend signals failed")
            return []

    async def _get_cached(self, season: str, year: int) -> str | None:
        fresh = _peek_cache(season, year)
        if fresh is None:
            return None
        return fresh[0]

    async def _save_cache(self, season: str, year: int, digest: str) -> None:
        _remember(season, year, digest, ttl=_CACHE_TTL_SECONDS, source="ai", signals=[])

    @classmethod
    def _fallback_trends(cls, season: str, year: int) -> str:
        season_label = cls._SEASON_LABELS.get(season, "текущий сезон")
        return (
            f"Тренды {season_label} {year}:\n"
            "- Многослойность и спокойные базовые вещи на каждый день.\n"
            "- Шоколадные и бордовые оттенки рядом с серой нейтральной базой.\n"
            "- Один заметный акцент: серьги, широкий ремень или сумка.\n\n"
            "Совет: бери один заметный акцент и сочетай его с базовыми вещами."
        )


def clear_trend_cache() -> None:
    _CACHE.clear()
    _CACHE_TTL.clear()
    _CACHE_SOURCE.clear()
    _USED_SIGNALS.clear()


def short_lines_from_digest(digest: str, year: int) -> list[str]:
    """Три строки из полного текста. Если блоки не разобрались — три пункта как есть."""
    sections = _split_sections(digest or "")
    today = _first_point(sections.get("today", []))
    season = _first_point(sections.get("season", []))
    year_point = _first_point(sections.get("year", []))
    if today and season and year_point:
        points = [today, season, year_point]
    else:
        points = _bullet_points(digest or "")[:3]
        while len(points) < 3:
            points.append("один заметный акцент на спокойной базе")
    return [
        _fit_line(f"🔥 Сегодня: {points[0]}"),
        _fit_line(f"🎨 Сезон: {points[1]}"),
        _fit_line(f"📅 {year}: {points[2]}"),
    ]


def clip_telegram_text(text: str, limit: int = _MESSAGE_LIMIT) -> str:
    """Обрезка полного дайджеста по границе строки, лимит сообщения Telegram."""
    raw = (text or "").strip()
    if len(raw) <= limit:
        return raw
    room = max(1, limit - 1)
    chunk = raw[:room]
    if "\n" in chunk:
        head, _tail = chunk.rsplit("\n", 1)
        if head.strip():
            chunk = head
    return chunk.rstrip() + "…"


def publications_line(signals: list) -> str | None:
    names: list[str] = []
    for item in signals:
        name = str(getattr(item, "source", "") or "").strip()
        if name and name not in names:
            names.append(name)
    if not names:
        return None
    return "по материалам: " + ", ".join(names)


def format_signals_for_prompt(signals: list) -> str:
    if not signals:
        return _NO_EXTERNAL_SIGNALS
    from services.trend_signals import format_source_signals

    return format_source_signals(signals)


def _peek_cache(season: str, year: int) -> tuple[str, float, str] | None:
    key = (season, year)
    entry = _CACHE.get(key)
    if entry is None:
        return None
    saved_at, digest = entry
    ttl = _CACHE_TTL.get(key, _CACHE_TTL_SECONDS)
    age = time.monotonic() - saved_at
    if age > ttl:
        _drop_cache_key(key)
        return None
    return digest, age, _CACHE_SOURCE.get(key, "ai")


def _remember(
    season: str,
    year: int,
    digest: str,
    *,
    ttl: float,
    source: str,
    signals: list,
) -> None:
    key = (season, year)
    _CACHE[key] = (time.monotonic(), digest)
    _CACHE_TTL[key] = ttl
    _CACHE_SOURCE[key] = source
    _USED_SIGNALS[key] = list(signals)


def _remember_fallback(season: str, year: int) -> str:
    text = FashionTrendService._fallback_trends(season=season, year=year)
    _remember(
        season,
        year,
        text,
        ttl=_FALLBACK_CACHE_TTL_SECONDS,
        source="fallback",
        signals=[],
    )
    logging.info(
        "trend digest source=fallback season=%s year=%s cache_ttl=%s",
        season,
        year,
        int(_FALLBACK_CACHE_TTL_SECONDS),
    )
    return text


def _drop_cache_key(key: tuple[str, int]) -> None:
    _CACHE.pop(key, None)
    _CACHE_TTL.pop(key, None)
    _CACHE_SOURCE.pop(key, None)
    _USED_SIGNALS.pop(key, None)


def _header_kind(line: str) -> str | None:
    clean = re.sub(r"[*_#>`«»\"']", "", line).strip()
    clean = clean.strip(":").strip().lower().replace("ё", "е")
    clean = re.sub(r"\s+", " ", clean)
    if re.fullmatch(r"сегодня(\s+в\s+моде)?", clean):
        return "today"
    if re.fullmatch(r"сезон(\s+\S+)?", clean) and len(clean) <= 24:
        return "season"
    if re.fullmatch(r"год(\s+\d{4})?", clean):
        return "year"
    return None


def _split_sections(digest: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for raw in digest.splitlines():
        kind = _header_kind(raw)
        if kind:
            current = kind
            sections.setdefault(current, [])
            continue
        if current:
            sections[current].append(raw)
    return sections


def _point_text(line: str) -> str:
    text = re.sub(r"^[\s>*#]*", "", line or "")
    text = re.sub(r"^(\d+[\).\]]\s*|[-•–—]\s*)", "", text)
    text = text.replace("*", "")
    text = re.sub(r"\s+", " ", text).strip(" \t-–—:;")
    return text


def _first_point(lines: list[str]) -> str:
    for line in lines:
        text = _point_text(line)
        if text and _header_kind(text) is None:
            return text
    return ""


def _bullet_points(digest: str) -> list[str]:
    points: list[str] = []
    for raw in digest.splitlines():
        if _header_kind(raw):
            continue
        text = _point_text(raw)
        if not text:
            continue
        lowered = text.lower()
        if lowered.startswith("тренды ") or lowered.startswith("совет:"):
            continue
        points.append(text)
    return points


def _fit_line(line: str, limit: int = _LINE_LIMIT) -> str:
    text = re.sub(r"\s+", " ", line).strip()
    if "\n" in text:
        text = text.replace("\n", " ")
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(".,;:—- ")
    if len(cut) < 16:
        cut = text[: limit - 1].rstrip()
    return cut + "…"
