from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import time

from config.settings import settings
from services.ai_http import ai_async_client

_CACHE_TTL_SECONDS = 24 * 60 * 60
_CACHE: dict[tuple[str, int], tuple[float, str]] = {}


class FashionTrendService:
    """Builds a short Russian digest for current fashion trends."""

    _PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "fashion_trends.txt"

    _SEASON_LABELS = {
        "winter": "зима", "demi": "демисезон", "summer": "лето", "all": "текущий сезон",
    }

    async def get_trend_digest(self, season: str = "all", year: int | None = None) -> str:
        target_year = year or datetime.now().year

        # Проверяем кэш
        cached = await self._get_cached(season, target_year)
        if cached:
            return cached

        if not settings.ai_api_key:
            return self._fallback_trends(season=season, year=target_year)

        try:
            result = await self._call_ai(season=season, year=target_year)
            if result:
                await self._save_cache(season, target_year, result)
                return result
        except Exception:
            logging.exception("Fashion trend AI request failed")

        return self._fallback_trends(season=season, year=target_year)

    async def _call_ai(self, season: str, year: int) -> str | None:
        template = self._PROMPT_PATH.read_text(encoding="utf-8")
        prompt = template.format(
            source_signals="(нет внешних сигналов — используй свои знания о трендах)",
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

    async def _get_cached(self, season: str, year: int) -> str | None:
        """Кэш трендов в памяти процесса: без таблицы в базе, живёт до рестарта бота."""
        entry = _CACHE.get((season, year))
        if entry is None:
            return None
        saved_at, digest = entry
        if time.monotonic() - saved_at > _CACHE_TTL_SECONDS:
            _CACHE.pop((season, year), None)
            return None
        return digest

    async def _save_cache(self, season: str, year: int, digest: str) -> None:
        _CACHE[(season, year)] = (time.monotonic(), digest)

    @classmethod
    def _fallback_trends(cls, season: str, year: int) -> str:
        season_label = cls._SEASON_LABELS.get(season, "текущий сезон")
        return (
            f"Тренды {season_label} {year}:\n"
            "- Vogue: носибельная многослойность и тихая роскошь в базе гардероба.\n"
            "- Who What Wear: шоколадные и бордовые оттенки + серый как нейтральная база.\n"
            "- Harper's Bazaar: акцентные аксессуары — крупные серьги, широкие ремни и заметные сумки.\n\n"
            "Совет: берите один заметный акцент (цвет, аксессуар или фактуру) и сочетайте с базовыми вещами.\n\n"
            "Где следить за трендами: Vogue Россия, The Blueprint, BURO."
        )
