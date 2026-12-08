import unittest
from unittest.mock import AsyncMock, patch

import services.fashion_trend_service as fts
from services.fashion_trend_service import (
    FashionTrendService,
    clear_trend_cache,
    clip_telegram_text,
    short_lines_from_digest,
)


class FashionTrendServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        clear_trend_cache()

    def tearDown(self) -> None:
        clear_trend_cache()

    def test_fallback_contains_russian_insights(self) -> None:
        digest = FashionTrendService._fallback_trends(season="winter", year=2026)

        self.assertIn("Тренды", digest)
        self.assertIn("Шоколадные", digest)
        self.assertIn("Совет:", digest)
        # Издания не названы: запасной текст не подтверждён лентами.
        self.assertNotIn("Vogue", digest)
        self.assertNotIn("Who What Wear", digest)
        self.assertNotIn("Harper", digest)
        self.assertNotIn("по материалам", digest)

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

    def test_short_lines_take_first_point_of_each_block(self) -> None:
        digest = (
            "Сегодня\n"
            "- шоколадный и бордовый — главные цвета\n"
            "- серый как спокойная база\n\n"
            "Сезон\n"
            "- многослойность и мягкий трикотаж\n"
            "- пальто свободного кроя\n\n"
            "Год\n"
            "- широкие брюки и заметные аксессуары\n"
            "- длинные шарфы\n\n"
            "Практический совет: один акцент на базовый образ.\n"
        )
        lines = short_lines_from_digest(digest, 2026)
        self.assertEqual(
            lines,
            [
                "🔥 Сегодня: шоколадный и бордовый — главные цвета",
                "🎨 Сезон: многослойность и мягкий трикотаж",
                "📅 2026: широкие брюки и заметные аксессуары",
            ],
        )
        for line in lines:
            self.assertNotIn("\n", line)
            self.assertLessEqual(len(line), 70)

    def test_short_lines_cut_a_long_point_to_one_line(self) -> None:
        long_point = "шоколадный " * 20
        digest = f"Сегодня\n- {long_point}\nСезон\n- трикотаж\nГод\n- брюки\n"
        lines = short_lines_from_digest(digest, 2026)
        self.assertEqual(len(lines), 3)
        self.assertLessEqual(len(lines[0]), 70)
        self.assertTrue(lines[0].endswith("…"))
        self.assertNotIn("\n", lines[0])

    def test_short_lines_from_fallback_when_blocks_are_missing(self) -> None:
        digest = FashionTrendService._fallback_trends(season="winter", year=2026)
        lines = short_lines_from_digest(digest, 2026)
        self.assertEqual(len(lines), 3)
        joined = "\n".join(lines)
        self.assertIn("🔥 Сегодня:", joined)
        self.assertIn("🎨 Сезон:", joined)
        self.assertIn("📅 2026:", joined)
        self.assertIn("Многослойность", joined)
        for line in lines:
            self.assertNotIn("\n", line)
            self.assertLessEqual(len(line), 70)

    def test_clip_telegram_text_breaks_on_a_line(self) -> None:
        text = "\n".join(f"строка {index} " + ("слово " * 30) for index in range(200))
        clipped = clip_telegram_text(text, limit=4096)
        self.assertLessEqual(len(clipped), 4096)
        self.assertTrue(clipped.endswith("…"))
        self.assertNotIn("\n…", clipped[-2:])
        self.assertTrue(clipped.splitlines()[-1].startswith("строка ") or clipped.endswith("…"))

    async def test_second_call_hits_cache_and_logs_it(self) -> None:
        clear_trend_cache()
        service = FashionTrendService()
        call_ai = AsyncMock(return_value="Тренды зима 2026: свежий дайджест")
        with patch.object(fts.settings, "ai_api_key", "test-key"), \
                patch.object(service, "_call_ai", call_ai), \
                self.assertLogs(level="INFO") as logs:
            first = await service.get_trend_digest(season="winter", year=2026)
            second = await service.get_trend_digest(season="winter", year=2026)
        self.assertEqual(first, second)
        self.assertEqual(call_ai.await_count, 1)
        output = "\n".join(logs.output)
        self.assertIn("trend cache miss", output)
        self.assertIn("trend cache hit", output)
        self.assertIn("trend digest source=ai", output)
        clear_trend_cache()

    async def test_ai_failure_caches_fallback_briefly(self) -> None:
        clear_trend_cache()
        service = FashionTrendService()
        call_ai = AsyncMock(side_effect=RuntimeError("ai down"))
        with patch.object(fts.settings, "ai_api_key", "test-key"), \
                patch.object(service, "_call_ai", call_ai), \
                self.assertLogs(level="INFO") as logs:
            first = await service.get_trend_digest(season="summer", year=2026)
            second = await service.get_trend_digest(season="summer", year=2026)
            saved_at, digest = fts._CACHE[("summer", 2026)]
            self.assertEqual(digest, first)
            fts._CACHE[("summer", 2026)] = (saved_at - fts._FALLBACK_CACHE_TTL_SECONDS - 1, digest)
            third = await service.get_trend_digest(season="summer", year=2026)
        self.assertEqual(call_ai.await_count, 2)
        self.assertEqual(first, second)
        self.assertIn("Тренды", first)
        self.assertEqual(third, first)
        output = "\n".join(logs.output)
        self.assertIn("trend digest source=fallback", output)
        self.assertIn("trend cache hit", output)
        self.assertIsNone(service.materials_line(season="summer", year=2026))
        clear_trend_cache()


if __name__ == "__main__":
    unittest.main()
