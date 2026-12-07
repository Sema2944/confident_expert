"""Запасной текст из названий вещей, сверка по названию, зимний офис без бретелей, двойное нажатие."""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from bot.routers import outfits as outfits_router
from services.outfit_generation_service import OutfitService
from services.outfit_text_check import (
    WINTER_OFFICE_FEW_WARM,
    neutral_outfit_text,
    text_matches_items,
)


def _piece(item_id: int, category: str, **extra) -> dict:
    item = {
        "id": item_id,
        "category": category,
        "telegram_file_id": f"f{item_id}",
        "type": extra.pop("type", "unknown"),
        "primary_color": extra.pop("primary_color", "unknown"),
        "formality": extra.pop("formality", "unknown"),
        "season": extra.pop("season", "unknown"),
        "display_name": extra.pop("display_name", None),
    }
    item.update(extra)
    return item


class NeutralTextTests(unittest.TestCase):
    def test_uses_real_names_and_skips_unnamed_slots(self) -> None:
        pieces = [
            _piece(25, "top", type="shirt", display_name="Бежевая рубашка в полоску"),
            _piece(26, "top", type="sweater", display_name="Свитер в горошек"),
            _piece(49, "shoes"),
        ]
        text = neutral_outfit_text(pieces, "Зимой не хватает верхней одежды.")
        self.assertTrue(text.startswith("Бежевая рубашка в полоску и свитер в горошек."))
        self.assertNotIn("обувь", text.lower())
        self.assertNotIn("верх,", text.lower())

    def test_only_unnamed_items_give_no_slot_names(self) -> None:
        text = neutral_outfit_text([_piece(30, "top"), _piece(36, "bottom"), _piece(49, "shoes")], "")
        self.assertEqual(text, "Образ из твоих вещей.")


class NameBasedMatchTests(unittest.TestCase):
    def test_skirt_by_category_but_sweater_by_name(self) -> None:
        pieces = [
            _piece(25, "top", type="shirt", display_name="Бежевая рубашка в полоску"),
            _piece(52, "bottom", type="skirt", display_name="Голубой свитер в горошек"),
        ]
        self.assertFalse(text_matches_items("Рубашка и синяя юбка.", pieces))
        self.assertTrue(text_matches_items("Рубашка и свитер в горошек.", pieces))

    def test_type_used_when_name_has_no_garment(self) -> None:
        pieces = [_piece(1, "bottom", type="skirt", display_name="Любимая синяя")]
        self.assertTrue(text_matches_items("Синяя юбка.", pieces))


class WinterOfficeNoStrapsTests(unittest.IsolatedAsyncioTestCase):
    async def test_strap_items_never_enter_winter_office_outfit(self) -> None:
        items = [
            _piece(1, "top", type="tank top", display_name="Серая майка на бретелях", season="all"),
            _piece(2, "onepiece", type="dress", display_name="Тёмно-зелёный сарафан на бретелях"),
            _piece(3, "bottom", type="trousers", display_name="Чёрные брюки", season="all", formality="office"),
            _piece(4, "shoes", type="loafers", display_name="Лоферы", season="all", formality="office"),
        ]
        service = OutfitService()
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            auto = await service.generate_outfits(items, "work_office", "winter", 3)
            around_tank = await service.generate_outfits_around_base(items, 1, "work_office", "winter", 3)
            around_pants = await service.generate_outfits_around_base(
                items, 3, "work_office", "winter", 3, base_is_auto=True,
            )
        self.assertEqual(auto, [])
        self.assertEqual(around_tank, [])
        self.assertEqual(around_pants, [])
        base = OutfitService.pick_base_item(items, "winter", occasion="work_office")
        self.assertNotIn(base["id"] if base else None, {1, 2})

    async def test_unrecognized_piece_skipped_when_slot_has_known_items(self) -> None:
        items = [
            _piece(30, "top"),
            _piece(24, "top", type="sweater", display_name="Красный свитер", season="demi", formality="smart"),
            _piece(28, "bottom", type="trousers", display_name="Чёрные брюки", season="all", formality="smart"),
            _piece(49, "shoes"),
            _piece(50, "shoes", type="loafers", display_name="Чёрные лоферы", season="demi", formality="smart"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            result = await OutfitService().generate_outfits(items, "work_office", "winter", 3)
        self.assertTrue(result)
        used = {fid for outfit in result for fids in outfit.items.values() for fid in fids}
        self.assertNotIn("f30", used)
        self.assertNotIn("f49", used)

    async def test_router_says_few_warm_items(self) -> None:
        message = AsyncMock()
        state = AsyncMock()
        with patch.object(outfits_router, "get_or_create_user", new=AsyncMock()), patch.object(
            outfits_router, "can_generate_outfit", new=AsyncMock(return_value=(True, ""))
        ), patch.object(
            outfits_router, "outfit_requirement_messages", return_value=([], None)
        ), patch.object(
            outfits_router.outfit_service, "generate_outfits_around_base", new=AsyncMock(return_value=[])
        ):
            await outfits_router._generate_and_show_multi_outfits(
                message, state, "work_office", "winter", 1, [], {"id": 1, "category": "top"}, user_id=7,
            )
        texts = [call.args[0] for call in message.answer.await_args_list if call.args]
        self.assertIn(WINTER_OFFICE_FEW_WARM, texts[-1])


class DoubleTapTests(unittest.IsolatedAsyncioTestCase):
    async def test_second_tap_while_busy_is_ignored(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        calls = []

        async def slow(callback, state):
            calls.append(callback.data)
            started.set()
            await release.wait()

        guarded = outfits_router._single_flight(slow)
        first, second = AsyncMock(), AsyncMock()
        first.from_user.id = second.from_user.id = 7
        first.data = second.data = "base:auto:work_office"
        task = asyncio.create_task(guarded(first, AsyncMock()))
        await started.wait()
        await guarded(second, AsyncMock())
        release.set()
        await task
        self.assertEqual(calls, ["base:auto:work_office"])
        second.answer.assert_awaited_once()
        await guarded(second, AsyncMock())
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
