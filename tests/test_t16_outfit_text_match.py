"""Текст образа совпадает с вещами коллажа, обращение на «ты», зимой в офис — не майка."""

import json
import unittest
from unittest.mock import AsyncMock, patch

from bot.routers import outfits as outfits_router
from services.outfit_generation_service import OutfitResult, OutfitService
from services.outfit_text_check import (
    WINTER_LAYER_NOTE,
    is_cold_weak_piece,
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
        ), patch.object(outfits_router, "safe_answer_photo", new=AsyncMock()), patch.object(
            outfits_router, "increment_outfit_count", new=AsyncMock()
        ), patch.object(outfits_router, "get_user_capsules", new=AsyncMock(return_value=[])):
            await outfits_router._generate_and_show_multi_outfits(
                message, state, "work_office", "winter", 1, [], {"id": 1, "category": "top"}, user_id=7,
            )
        for index, outfit in enumerate(shown, start=1):
            title = order.index(("text", f"Образ {index}/2:"))
            self.assertLess(order.index(("collage", outfit.items)), title)
            self.assertEqual(order[title + 1], ("text", outfit.description))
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

    async def test_small_wardrobe_no_tank_top_for_winter_office(self) -> None:
        items = [item for item in self._wardrobe() if item["id"] != 2]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            office = await OutfitService().generate_outfits(items, "work_office", "winter", 3)
            walk = await OutfitService().generate_outfits(items, "walk", "winter", 3)
        self.assertEqual(office, [])
        self.assertTrue(walk)
        self.assertEqual(walk[0].items.get("top"), ["tank"])
        self.assertIn(WINTER_LAYER_NOTE, walk[0].description)


if __name__ == "__main__":
    unittest.main()
