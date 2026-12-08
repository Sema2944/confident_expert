"""Контекст стилиста: пол, лайки, гардероб, обрезка и сбой источника."""

import unittest
from unittest.mock import AsyncMock, patch

from bot.storage import get_liked_items, get_rejected_items, init_storage, log_outfit_feedback
from services.stylist_context import build_stylist_context, wardrobe_line
from services.stylist_core import _model_piece


def _item(item_id: int, file_id: str, **extra) -> dict:
    item = {
        "id": item_id,
        "category": extra.pop("category", "top"),
        "telegram_file_id": file_id,
        "type": extra.pop("type", "shirt"),
        "primary_color": extra.pop("primary_color", "white"),
        "pattern": extra.pop("pattern", "unknown"),
        "season": extra.pop("season", "unknown"),
        "material": extra.pop("material", "unknown"),
        "created_at": extra.pop("created_at", f"2026-01-{item_id:02d}T00:00:00"),
    }
    item.update(extra)
    return item


class WardrobeLineTests(unittest.TestCase):
    def test_line_skips_unknown_and_keeps_filled_fields(self) -> None:
        line = wardrobe_line(3, {
            "type": "рубашка",
            "primary_color": "белый",
            "pattern": "unknown",
            "season": "лето",
            "length": "unknown",
            "fit_volume": "прямой",
            "material": "хлопок",
            "texture": "",
        })
        self.assertEqual(line, "3 рубашка · белый · лето · прямой · хлопок")
        self.assertNotIn("unknown", line)


class StylistContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_gender_likes_and_one_line_per_item(self) -> None:
        items = [
            _item(1, "FILE-TOP", type="рубашка", primary_color="белый", pattern="клетка", season="все", material="хлопок"),
            _item(2, "FILE-BOTTOM", category="bottom", type="брюки", primary_color="чёрный"),
            _item(3, "FILE-SHOE", category="shoes", type="лоферы", primary_color="коричневый", created_at="2026-12-01T00:00:00"),
        ]
        with patch("bot.storage.get_user_location", new=AsyncMock(return_value=("Казань", 55.8, 49.1))), patch(
            "bot.storage.get_liked_items", new=AsyncMock(return_value=["FILE-TOP", "FILE-TOP", "FILE-SHOE"]),
        ), patch(
            "bot.storage.get_rejected_items", new=AsyncMock(return_value=["FILE-BOTTOM"]),
        ), patch(
            "bot.storage.get_recent_outfit_item_ids", new=AsyncMock(return_value={"FILE-SHOE"}),
        ):
            ctx = await build_stylist_context(
                77,
                "work_office",
                "winter",
                items,
                viewer_gender="female",
                candidates=[items[2], items[0]],
                weather={"temp_c": -2, "feels_like_c": -5, "rain": False, "wind_ms": 3, "source": "open-meteo"},
            )
        self.assertEqual(ctx.gender, "female")
        self.assertEqual(ctx.city, "Казань")
        self.assertEqual(ctx.occasion_ru, "Работа/офис")
        self.assertEqual(ctx.weather["temp_c"], -2)
        self.assertEqual(ctx.liked, ["рубашка · белый", "лоферы · коричневый"])
        self.assertEqual(ctx.rejected, ["брюки · чёрный"])
        self.assertEqual(ctx.recent, ["лоферы · коричневый"])
        self.assertEqual(ctx.mode, "normal")
        self.assertEqual(len(ctx.wardrobe_lines), 3)
        self.assertTrue(ctx.wardrobe_lines[0].startswith("1 лоферы"))
        self.assertTrue(ctx.wardrobe_lines[1].startswith("2 рубашка"))
        self.assertNotIn("FILE-", "\n".join(ctx.wardrobe_lines))
        self.assertEqual(ctx.file_to_ref["FILE-SHOE"], 1)
        self.assertEqual(ctx.ref_to_file[1], "FILE-SHOE")
        self.assertEqual(ctx.ref_to_file[ctx.file_to_ref["FILE-TOP"]], "FILE-TOP")
        brief = _model_piece({"slot": "shoes", "item_id": "FILE-SHOE", "type": "лоферы"}, ctx.file_to_ref)
        self.assertEqual(brief["ref"], 1)
        self.assertNotIn("item_id", brief)
        self.assertNotIn("FILE-SHOE", brief.values())

    async def test_wardrobe_is_cut_to_the_limit_candidates_first(self) -> None:
        items = [_item(index, f"FILE-{index}", type=f"вещь{index}") for index in range(1, 6)]
        with patch("services.stylist_context.settings.stylist_context_max_items", 2), patch(
            "bot.storage.get_user_location", new=AsyncMock(return_value=("Москва", None, None)),
        ), patch("bot.storage.get_liked_items", new=AsyncMock(return_value=[])), patch(
            "bot.storage.get_rejected_items", new=AsyncMock(return_value=[]),
        ), patch("bot.storage.get_recent_outfit_item_ids", new=AsyncMock(return_value=set())):
            ctx = await build_stylist_context(
                78,
                "walk",
                "summer",
                items,
                candidates=[items[4], items[1]],
                weather=None,
            )
        self.assertEqual(len(ctx.wardrobe_lines), 2)
        self.assertIn("вещь5", ctx.wardrobe_lines[0])
        self.assertIn("вещь2", ctx.wardrobe_lines[1])

    async def test_one_source_failure_does_not_drop_the_rest(self) -> None:
        items = [_item(1, "FILE-TOP", type="рубашка", primary_color="синий")]
        with patch("bot.storage.get_user_gender", new=AsyncMock(side_effect=RuntimeError("db"))), patch(
            "bot.storage.get_user_location", new=AsyncMock(return_value=("Сочи", 43.6, 39.7)),
        ), patch("bot.storage.get_liked_items", new=AsyncMock(side_effect=RuntimeError("likes"))), patch(
            "bot.storage.get_rejected_items", new=AsyncMock(return_value=["FILE-TOP"]),
        ), patch("bot.storage.get_recent_outfit_item_ids", new=AsyncMock(return_value=set())):
            ctx = await build_stylist_context(79, "date", "demi", items, weather=None)
        self.assertIsNone(ctx.gender)
        self.assertEqual(ctx.city, "Сочи")
        self.assertEqual(ctx.liked, [])
        self.assertEqual(ctx.rejected, ["рубашка · синий"])
        self.assertEqual(ctx.occasion_ru, "Свидание")
        self.assertTrue(ctx.wardrobe_lines)


class RejectedItemsStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await init_storage()

    async def test_rejected_items_reads_reroll_only(self) -> None:
        user_id = 880441
        await log_outfit_feedback(user_id, "walk", "summer", "like", {"top": ["liked-file"]})
        await log_outfit_feedback(user_id, "walk", "summer", "reroll", {"shoes": ["rejected-file"]})
        rejected = await get_rejected_items(user_id, limit=20)
        liked = await get_liked_items(user_id)
        self.assertIn("rejected-file", rejected)
        self.assertNotIn("liked-file", rejected)
        self.assertIn("liked-file", liked)
        self.assertNotIn("rejected-file", liked)
