"""Текст образа совпадает с вещами коллажа, обращение на «ты», зимой в офис — не майка."""

import json
import unittest
from unittest.mock import AsyncMock, patch

from bot.routers import outfits as outfits_router
from bot.routers.outfits import begin_outfit_delivery, end_outfit_delivery
from services.outfit_generation_service import OutfitResult, OutfitService, winter_office_needs_gap
from services.outfit_text_check import (
    WINTER_OFFICE_GAP,
    is_cold_weak_piece,
    is_strap_or_tank,
    neutral_outfit_text,
    text_matches_items,
    uses_formal_address,
)


def _piece(item_id: int, category: str, file_id: str, **extra) -> dict:
    item = {
        "id": item_id,
        "category": category,
        "telegram_file_id": file_id,
        "type": extra.pop("type", category),
        "primary_color": extra.pop("primary_color", "black"),
        "formality": extra.pop("formality", "office"),
        "season": extra.pop("season", "all"),
        "pattern": "solid",
    }
    item.update(extra)
    return item


class _StylistClient:
    """Отвечает как модель, которая перепутала кандидатов: брюки в тексте образа с юбкой."""

    def __init__(self) -> None:
        self.body: dict | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        self.body = json
        return self

    def raise_for_status(self):
        return None

    def json(self):
        user = self.body["messages"][1]["content"]
        candidates = json.loads(user.split("Candidates:\n", 1)[1])
        rows = []
        for candidate in candidates:
            types = {piece.get("type") for piece in candidate["pieces"]}
            if "skirt" in types:
                rows.append({
                    "candidate_id": candidate["candidate_id"],
                    "title_ru": "Классический офисный комплект с черными брюками",
                    "why_ru": "Сдержанная гамма и прямой крой.",
                    "styling_tip_ru": "Добавьте тёплое пальто.",
                })
            else:
                rows.append({
                    "candidate_id": candidate["candidate_id"],
                    "title_ru": "Офис",
                    "why_ru": "Рубашка и брюки спокойно сидят вместе.",
                    "styling_tip_ru": "Заправь рубашку.",
                })
        content = json_dumps({"outfits": rows})
        return {"choices": [{"message": {"content": content}}]}


def json_dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _file_ids(outfit: OutfitResult) -> set[str]:
    return {fid for fids in outfit.items.values() for fid in fids}


class TextCheckTests(unittest.TestCase):
    def test_trousers_mentioned_without_trousers(self) -> None:
        items = [_piece(1, "top", "a", type="shirt"), _piece(2, "bottom", "b", type="skirt")]
        self.assertFalse(text_matches_items("Комплект с черными брюками.", items))
        self.assertTrue(text_matches_items("Рубашка и юбка — спокойная база.", items))

    def test_item_without_type_does_not_cover_specific_garment(self) -> None:
        items = [_piece(1, "top", "a", type="shirt"), _piece(2, "bottom", "b", type="unknown")]
        self.assertFalse(text_matches_items("С черными брюками.", items))

    def test_formal_address(self) -> None:
        self.assertTrue(uses_formal_address("Добавьте тёплое пальто."))
        self.assertTrue(uses_formal_address("Ваш образ готов."))
        self.assertFalse(uses_formal_address("Добавь тёплое пальто, твой образ готов."))

    def test_cold_weak_pieces(self) -> None:
        self.assertTrue(is_cold_weak_piece({"type": "tank top"}))
        self.assertTrue(is_cold_weak_piece({"display_name": "Платье на бретелях", "type": "dress"}))
        self.assertTrue(is_cold_weak_piece({"type": "blouse", "season": "summer"}))
        self.assertFalse(is_cold_weak_piece({"type": "sweater", "season": "winter"}))
        self.assertTrue(is_strap_or_tank({"display_name": "тёмно-зелёный сарафан на бретелях", "type": "dress"}))
        self.assertFalse(is_strap_or_tank({"type": "blouse", "season": "summer"}))

    def test_skirt_word_needs_skirt_in_the_name(self) -> None:
        sweater = _piece(
            1, "bottom", "dots", type="skirt", display_name="свитер в горошек", primary_color="blue",
        )
        self.assertFalse(text_matches_items("Синяя юбка и обувь.", [sweater]))
        self.assertTrue(text_matches_items("Свитер в горошек хорошо сидит.", [sweater]))

    def test_fallback_uses_display_names_and_skips_missing_shoes(self) -> None:
        items = [
            _piece(1, "top", "stripe", type="shirt", display_name="Полосатая рубашка", primary_color="beige"),
            _piece(2, "bottom", "dots", type="skirt", display_name="свитер в горошек", primary_color="blue"),
            _piece(3, "top", "beige", type="shirt", display_name="бежевая рубашка", primary_color="beige"),
        ]
        text = neutral_outfit_text(items, "Зимой не хватает верхней одежды.")
        lowered = text.lower()
        self.assertIn("полосатая рубашка", lowered)
        self.assertIn("свитер в горошек", lowered)
        self.assertIn("бежевая рубашка", lowered)
        self.assertNotIn("юбк", lowered)
        self.assertNotIn("обув", lowered)
        self.assertNotRegex(lowered, r"(^|[,\s])верх([,\s.]|$)")
        self.assertNotRegex(lowered, r"(^|[,\s])низ([,\s.]|$)")

    def test_slot_names_are_not_the_fallback(self) -> None:
        items = [
            {"category": "top", "type": "unknown", "display_name": None},
            {"category": "bottom", "type": "unknown", "display_name": None},
            {"category": "shoes", "type": "unknown", "display_name": None},
        ]
        text = neutral_outfit_text(items, "Зимой не хватает верхней одежды.")
        self.assertEqual(text, "Зимой не хватает верхней одежды.")


class _SkirtNameClient:
    """Модель называет свитер юбкой и добавляет обувь, которой в образе нет."""

    def __init__(self) -> None:
        self.body: dict | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        self.body = json
        return self

    def raise_for_status(self):
        return None

    def json(self):
        user = self.body["messages"][1]["content"]
        candidates = json.loads(user.split("Candidates:\n", 1)[1])
        rows = [
            {
                "candidate_id": candidate["candidate_id"],
                "title_ru": "Образ",
                "why_ru": "Синяя юбка и обувь.",
                "styling_tip_ru": "Добавь обувь.",
            }
            for candidate in candidates
        ]
        return {"choices": [{"message": {"content": json.dumps({"outfits": rows}, ensure_ascii=False)}}]}


class StylistTextMatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_foreign_garment_text_never_reaches_user(self) -> None:
        items = [
            _piece(1, "top", "shirt", type="shirt", primary_color="white"),
            _piece(2, "bottom", "trousers", type="trousers"),
            _piece(3, "bottom", "skirt", type="skirt", primary_color="grey"),
            _piece(4, "shoes", "loafers", type="loafers"),
        ]
        client = _StylistClient()
        with patch("services.outfit_generation_service.settings.ai_api_key", "test-key"), patch(
            "services.outfit_generation_service.ai_async_client", return_value=client,
        ):
            result = await OutfitService().generate_outfits(items, "work_office", "all", 2)
        self.assertEqual(len(result), 2)
        skirt = next(outfit for outfit in result if outfit.items.get("bottom") == ["skirt"])
        pants = next(outfit for outfit in result if outfit.items.get("bottom") == ["trousers"])
        self.assertNotIn("брюк", skirt.description.lower())
        self.assertNotIn("Добавьте", skirt.description)
        self.assertIn("юбка", skirt.description.lower())
        self.assertIn("Рубашка и брюки", pants.description)
        self.assertIn("Заправь рубашку.", pants.description)
        prompt = client.body["messages"][0]["content"]
        self.assertIn("на «ты»", prompt)
        self.assertIn("never mention garments that are not in its pieces", prompt)

    async def test_skirt_description_is_not_shown_for_a_named_sweater(self) -> None:
        items = [
            _piece(1, "top", "stripe", type="shirt", display_name="Полосатая рубашка", primary_color="beige"),
            _piece(2, "bottom", "dots", type="skirt", display_name="свитер в горошек", primary_color="blue"),
            _piece(3, "top", "beige", type="shirt", display_name="бежевая рубашка", primary_color="beige"),
        ]
        client = _SkirtNameClient()
        with patch("services.outfit_generation_service.settings.ai_api_key", "test-key"), patch(
            "services.outfit_generation_service.ai_async_client", return_value=client,
        ):
            result = await OutfitService().generate_outfits(items, "casual", "all", 2)
        self.assertTrue(result)
        for outfit in result:
            lowered = outfit.description.lower()
            self.assertNotIn("юбк", lowered)
            self.assertNotIn("обув", lowered)
            self.assertIn("свитер в горошек", lowered)

    async def test_text_source_items_equal_collage_items(self) -> None:
        items = [
            _piece(1, "top", "shirt", type="shirt", primary_color="white"),
            _piece(2, "bottom", "trousers", type="trousers"),
            _piece(3, "bottom", "skirt", type="skirt", primary_color="grey"),
            _piece(4, "shoes", "loafers", type="loafers"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            result = await OutfitService().generate_outfits_around_base(
                items, base_item_id=1, occasion="work_office", season="all", count=2,
            )
        self.assertEqual(len(result), 2)
        for outfit in result:
            self.assertEqual({piece["telegram_file_id"] for piece in outfit.pieces}, _file_ids(outfit))


class MultiOutfitDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_outfit_n_text_and_collage_share_items(self) -> None:
        shown = [
            OutfitResult(description="Текст один", items={"top": ["t1"], "bottom": ["b1"]}, image_prompt=""),
            OutfitResult(description="Текст два", items={"top": ["t2"], "bottom": ["b2"]}, image_prompt=""),
        ]
        order: list[tuple[str, object]] = []

        async def render(**kwargs):
            order.append(("collage", kwargs["items_payload"]))
            return b"png"

        message = AsyncMock()

        async def answer(text, **_kwargs):
            order.append(("text", text))

        message.answer = AsyncMock(side_effect=answer)
        state = AsyncMock()
        with patch.object(outfits_router, "get_or_create_user", new=AsyncMock()), patch.object(
            outfits_router, "can_generate_outfit", new=AsyncMock(return_value=(True, ""))
        ), patch.object(
            outfits_router, "outfit_requirement_messages", return_value=([], None)
        ), patch.object(
            outfits_router.outfit_service, "generate_outfits_around_base", new=AsyncMock(return_value=shown)
        ), patch.object(
            outfits_router.outfit_image_service, "render_outfit_image", new=AsyncMock(side_effect=render)
        ), patch.object(outfits_router, "safe_answer_photo", new=AsyncMock()):
            await outfits_router._generate_and_show_multi_outfits(
                message, state, "work_office", "winter", 1, [], {"id": 1, "category": "top"}, user_id=7,
            )
        for index, outfit in enumerate(shown, start=1):
            title = order.index(("text", f"Образ {index}/2:"))
            self.assertEqual(order[title + 1], ("collage", outfit.items))
            self.assertEqual(order[title + 2], ("text", outfit.description))
        saved = state.update_data.await_args_list[0].kwargs["multi_outfits"]
        self.assertEqual([row["items_payload"] for row in saved], [outfit.items for outfit in shown])


class WinterOfficeSeasonTests(unittest.IsolatedAsyncioTestCase):
    def _wardrobe(self) -> list[dict]:
        return [
            _piece(1, "top", "tank", type="tank top", primary_color="grey"),
            _piece(2, "top", "sweater", type="sweater", primary_color="beige", season="winter"),
            _piece(3, "bottom", "trousers", type="trousers"),
            _piece(4, "shoes", "loafers", type="loafers"),
        ]

    async def test_tank_top_is_not_the_base_when_sweater_exists(self) -> None:
        items = self._wardrobe()
        base = OutfitService.pick_base_item(items, "winter", occasion="work_office")
        self.assertNotEqual(base["id"], 1)
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            result = await OutfitService().generate_outfits(items, "work_office", "winter", 3)
        self.assertTrue(result)
        self.assertTrue(all(outfit.items.get("top") != ["tank"] for outfit in result))

    async def test_winter_office_omits_tank_even_without_replacement(self) -> None:
        items = [item for item in self._wardrobe() if item["id"] != 2]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            result = await OutfitService().generate_outfits(items, "work_office", "winter", 3)
        self.assertEqual(result, [])
        self.assertTrue(winter_office_needs_gap(items, "work_office", "winter"))
        self.assertIn("свитер, брюки или жакет", WINTER_OFFICE_GAP)

    async def test_winter_office_omits_strap_dress_without_replacement(self) -> None:
        items = [
            _piece(1, "onepiece", "sarafan", type="dress", display_name="тёмно-зелёный сарафан на бретелях"),
            _piece(2, "shoes", "loafers", type="loafers"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            result = await OutfitService().generate_outfits(items, "work_office", "winter", 3)
        self.assertEqual(result, [])
        self.assertFalse(any(
            "sarafan" in file_ids
            for outfit in result
            for file_ids in outfit.items.values()
        ))

    async def test_other_occasion_still_uses_tank_in_small_wardrobe(self) -> None:
        items = [item for item in self._wardrobe() if item["id"] != 2]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            result = await OutfitService().generate_outfits(items, "casual", "all", 3)
        self.assertTrue(result)
        self.assertTrue(any(outfit.items.get("top") == ["tank"] for outfit in result))
        self.assertFalse(winter_office_needs_gap(items, "casual", "all"))


class RepeatedClickTests(unittest.IsolatedAsyncioTestCase):
    async def test_second_click_waits_out_the_first(self) -> None:
        self.assertTrue(await begin_outfit_delivery(5295688341))
        self.assertFalse(await begin_outfit_delivery(5295688341))
        await end_outfit_delivery(5295688341)
        self.assertTrue(await begin_outfit_delivery(5295688341))
        await end_outfit_delivery(5295688341)


if __name__ == "__main__":
    unittest.main()
