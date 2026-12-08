import unittest
from unittest.mock import AsyncMock, patch

import services.fashion_trend_service as fts
from services.fashion_trend_service import FashionTrendService


class FashionTrendServiceTests(unittest.IsolatedAsyncioTestCase):
    def test_fallback_contains_russian_insights(self) -> None:
        digest = FashionTrendService._fallback_trends(season="winter", year=2026)

        self.assertIn("Тренды", digest)
        self.assertIn("Vogue", digest)
        self.assertIn("Who What Wear", digest)
        self.assertIn("Где следить за трендами", digest)

    def test_fallback_uses_season_label(self) -> None:
        digest = FashionTrendService._fallback_trends(season="summer", year=2026)
        self.assertIn("лето", digest)

    def test_fallback_uses_year(self) -> None:
        digest = FashionTrendService._fallback_trends(season="all", year=2025)
        self.assertIn("2025", digest)

    async def test_get_trend_digest_returns_fallback_without_api_key(self) -> None:
        service = FashionTrendService()
        digest = await service.get_trend_digest(season="winter", year=2026)
        self.assertIn("Тренды", digest)
        self.assertIsInstance(digest, str)
        self.assertTrue(len(digest) > 50)

    async def test_cache_hit_skips_ai_and_does_not_touch_database(self) -> None:
        fts._CACHE.clear()
        service = FashionTrendService()
        call_ai = AsyncMock(return_value="Тренды зима 2026: свежий дайджест")
        with patch.object(fts.settings, "ai_api_key", "test-key"), \
                patch.object(service, "_call_ai", call_ai), \
                patch("bot.storage._connect", side_effect=AssertionError("db must not be used")):
            first = await service.get_trend_digest(season="winter", year=2026)
            second = await service.get_trend_digest(season="winter", year=2026)
        self.assertEqual(first, second)
        self.assertEqual(call_ai.await_count, 1)
        fts._CACHE.clear()

    async def test_expired_cache_calls_ai_again(self) -> None:
        fts._CACHE.clear()
        service = FashionTrendService()
        call_ai = AsyncMock(return_value="Тренды зима 2026: дайджест")
        with patch.object(fts.settings, "ai_api_key", "test-key"), \
                patch.object(service, "_call_ai", call_ai):
            await service.get_trend_digest(season="winter", year=2026)
            saved_at, digest = fts._CACHE[("winter", 2026)]
            fts._CACHE[("winter", 2026)] = (saved_at - fts._CACHE_TTL_SECONDS - 1, digest)
            await service.get_trend_digest(season="winter", year=2026)
        self.assertEqual(call_ai.await_count, 2)
        fts._CACHE.clear()


if __name__ == "__main__":
    unittest.main()
