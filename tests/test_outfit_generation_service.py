import json
import unittest
from unittest.mock import AsyncMock, patch

from services.outfit_generation_service import (
    OutfitService,
    _color_compatibility_score,
    _filter_items_for_context,
    _payload_is_valid,
    outfit_core_fingerprint,
)


class OutfitGenerationServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_generates_outfit_with_legacy_category_names(self) -> None:
        service = OutfitService()
        items = [
            {"category": "tops", "telegram_file_id": "top-1"},
            {"category": "bottoms", "telegram_file_id": "bottom-1"},
            {"category": "shoe", "telegram_file_id": "shoe-1"},
            {"category": "accessories", "telegram_file_id": "acc-1"},
        ]

        outfits = await service.generate_outfits(items=items, occasion="work_office", season="all", count=1)

        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["top"], ["top-1"])
        self.assertEqual(outfits[0].items["bottom"], ["bottom-1"])
        self.assertEqual(outfits[0].items["shoes"], ["shoe-1"])
        self.assertEqual(outfits[0].items["accessories"], ["acc-1"])

    async def test_generates_outfit_with_russian_category_names(self) -> None:
        service = OutfitService()
        items = [
            {"category": "платье", "telegram_file_id": "dress-1"},
            {"category": "обувь", "telegram_file_id": "shoe-1"},
        ]

        outfits = await service.generate_outfits(items=items, occasion="going_out", season="all", count=1)

        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["dress"], ["dress-1"])
        self.assertEqual(outfits[0].items["shoes"], ["shoe-1"])

    async def test_prefers_processed_file_id_for_payload(self) -> None:
        service = OutfitService()
        items = [
            {"category": "top", "telegram_file_id": "top-raw", "processed_file_id": "top-processed"},
            {"category": "bottom", "telegram_file_id": "bottom-raw"},
            {"category": "shoes", "telegram_file_id": "shoes-raw", "processed_file_id": "shoes-processed"},
        ]

        outfits = await service.generate_outfits(items=items, occasion="casual", season="all", count=1)

        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["top"], ["top-processed"])
        self.assertEqual(outfits[0].items["bottom"], ["bottom-raw"])
        self.assertEqual(outfits[0].items["shoes"], ["shoes-processed"])


class FilterItemsTests(unittest.TestCase):
    def _make_item(self, category: str, season: str = "all", formality: str = "casual") -> dict:
        return {"category": category, "season": season, "formality": formality, "telegram_file_id": f"{category}-1"}

    def test_winter_excludes_summer_items(self) -> None:
        items = [
            self._make_item("top", season="summer"),
            self._make_item("top", season="winter"),
            self._make_item("bottom", season="all"),
            self._make_item("shoes", season="all"),
        ]
        filtered = _filter_items_for_context(items, occasion="casual", season="winter")
        seasons = {i["season"] for i in filtered if i["category"] == "top"}
        self.assertNotIn("summer", seasons)
        self.assertIn("winter", seasons)

    def test_summer_excludes_winter_items(self) -> None:
        items = [
            self._make_item("top", season="winter"),
            self._make_item("top", season="summer"),
            self._make_item("bottom", season="summer"),
            self._make_item("shoes", season="all"),
        ]
        filtered = _filter_items_for_context(items, occasion="casual", season="summer")
        seasons = {i["season"] for i in filtered if i["category"] == "top"}
        self.assertNotIn("winter", seasons)
        self.assertIn("summer", seasons)

    def test_work_office_excludes_sport(self) -> None:
        items = [
            self._make_item("top", formality="sport"),
            self._make_item("top", formality="office"),
            self._make_item("bottom", formality="office"),
            self._make_item("shoes", formality="casual"),
        ]
        filtered = _filter_items_for_context(items, occasion="work_office", season="all")
        formalities = {i["formality"] for i in filtered if i["category"] == "top"}
        self.assertNotIn("sport", formalities)
        self.assertIn("office", formalities)

    def test_fallback_adds_required_categories_if_missing(self) -> None:
        items = [
            self._make_item("top", season="summer"),
            self._make_item("bottom", season="summer"),
            self._make_item("shoes", season="summer"),
        ]
        # Winter filter would exclude all summer items, but fallback adds required categories back
        filtered = _filter_items_for_context(items, occasion="casual", season="winter")
        categories = {i["category"] for i in filtered}
        self.assertIn("top", categories)
        self.assertIn("shoes", categories)

    def test_all_season_passes_everything(self) -> None:
        items = [
            self._make_item("top", season="winter"),
            self._make_item("top", season="summer"),
            self._make_item("bottom", season="demi"),
            self._make_item("shoes", season="all"),
        ]
        filtered = _filter_items_for_context(items, occasion="casual", season="all")
        self.assertEqual(len(filtered), len(items))


class ColorScoringTests(unittest.TestCase):
    def test_all_neutral_scores_perfect(self) -> None:
        items = [
            {"primary_color": "black"},
            {"primary_color": "white"},
            {"primary_color": "gray"},
        ]
        self.assertEqual(_color_compatibility_score(items), 1.0)

    def test_neutral_plus_one_accent_scores_well(self) -> None:
        items = [
            {"primary_color": "black"},
            {"primary_color": "white"},
            {"primary_color": "red"},
        ]
        self.assertEqual(_color_compatibility_score(items), 1.0)

    def test_monochrome_accent_scores_high(self) -> None:
        items = [
            {"primary_color": "red"},
            {"primary_color": "red"},
        ]
        self.assertGreaterEqual(_color_compatibility_score(items), 0.9)

    def test_many_different_accents_scores_low(self) -> None:
        items = [
            {"primary_color": "red"},
            {"primary_color": "green"},
            {"primary_color": "purple"},
        ]
        self.assertLessEqual(_color_compatibility_score(items), 0.4)

    def test_single_item_scores_perfect(self) -> None:
        self.assertEqual(_color_compatibility_score([{"primary_color": "red"}]), 1.0)

    def test_unknown_colors_ignored(self) -> None:
        items = [
            {"primary_color": "unknown"},
            {"primary_color": "black"},
        ]
        self.assertEqual(_color_compatibility_score(items), 1.0)


class WinterOuterwearTests(unittest.IsolatedAsyncioTestCase):
    """Tests for winter outerwear priority logic."""

    async def test_winter_outfit_includes_outerwear_when_present(self) -> None:
        """Outerwear must be included in winter outfits when available in wardrobe."""
        service = OutfitService()
        items = [
            {"category": "top", "telegram_file_id": "top-1", "season": "all", "formality": "casual"},
            {"category": "bottom", "telegram_file_id": "bottom-1", "season": "all", "formality": "casual"},
            {"category": "shoes", "telegram_file_id": "shoe-1", "season": "all", "formality": "casual"},
            {"category": "outerwear", "telegram_file_id": "coat-1", "season": "winter", "formality": "casual"},
        ]
        outfits = await service.generate_outfits(items=items, occasion="walk", season="winter", count=1)

        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["outerwear"], ["coat-1"])

    async def test_winter_outfit_includes_outerwear_with_mismatched_season(self) -> None:
        """Outerwear with non-winter season tag is still force-included for winter outfits."""
        service = OutfitService()
        items = [
            {"category": "top", "telegram_file_id": "top-1", "season": "all", "formality": "casual"},
            {"category": "bottom", "telegram_file_id": "bottom-1", "season": "all", "formality": "casual"},
            {"category": "shoes", "telegram_file_id": "shoe-1", "season": "all", "formality": "casual"},
            # outerwear has wrong season tag — should still appear in winter outfit
            {"category": "outerwear", "telegram_file_id": "coat-1", "season": "summer", "formality": "casual"},
        ]
        outfits = await service.generate_outfits(items=items, occasion="walk", season="winter", count=1)

        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["outerwear"], ["coat-1"])


class WinterOuterwearFilterTests(unittest.TestCase):
    """Tests for _filter_items_for_context winter outerwear fallback."""

    def _make_item(self, category: str, season: str = "all", formality: str = "casual") -> dict:
        return {"category": category, "season": season, "formality": formality, "telegram_file_id": f"{category}-1"}

    def test_winter_includes_outerwear_with_summer_season_tag(self) -> None:
        """Outerwear filtered by season is added back for winter."""
        items = [
            self._make_item("top", season="all"),
            self._make_item("bottom", season="all"),
            self._make_item("shoes", season="all"),
            self._make_item("outerwear", season="summer"),  # would normally be excluded
        ]
        filtered = _filter_items_for_context(items, occasion="casual", season="winter")
        categories = {i["category"] for i in filtered}
        self.assertIn("outerwear", categories)

    def test_winter_includes_outerwear_already_matching(self) -> None:
        """Outerwear with winter season tag stays in filtered for winter."""
        items = [
            self._make_item("top", season="all"),
            self._make_item("bottom", season="all"),
            self._make_item("shoes", season="all"),
            self._make_item("outerwear", season="winter"),
        ]
        filtered = _filter_items_for_context(items, occasion="casual", season="winter")
        categories = {i["category"] for i in filtered}
        self.assertIn("outerwear", categories)

    def test_non_winter_does_not_force_summer_outerwear(self) -> None:
        """Summer season does not apply winter outerwear fallback."""
        items = [
            self._make_item("top", season="summer"),
            self._make_item("bottom", season="summer"),
            self._make_item("shoes", season="all"),
            self._make_item("outerwear", season="winter"),  # excluded in summer
        ]
        filtered = _filter_items_for_context(items, occasion="casual", season="summer")
        categories = {i["category"] for i in filtered}
        self.assertNotIn("outerwear", categories)


class BaseOutfitTests(unittest.IsolatedAsyncioTestCase):
    """Tests for generate_outfits_around_base and pick_base_item."""

    async def test_generate_outfits_around_base_includes_base(self) -> None:
        service = OutfitService()
        items = [
            {"id": 1, "category": "bottom", "telegram_file_id": "bottom-1", "primary_color": "blue"},
            {"id": 2, "category": "top", "telegram_file_id": "top-1", "primary_color": "white"},
            {"id": 3, "category": "top", "telegram_file_id": "top-2", "primary_color": "black"},
            {"id": 4, "category": "shoes", "telegram_file_id": "shoe-1", "primary_color": "black"},
            {"id": 5, "category": "shoes", "telegram_file_id": "shoe-2", "primary_color": "white"},
        ]
        outfits = await service.generate_outfits_around_base(
            items=items, base_item_id=1, occasion="casual", season="all", count=3,
        )
        self.assertGreaterEqual(len(outfits), 1)
        # Base item (bottom-1) should be in every outfit
        for outfit in outfits:
            self.assertIn("bottom-1", outfit.items.get("bottom", []))

    async def test_generate_outfits_around_base_returns_empty_for_missing_item(self) -> None:
        service = OutfitService()
        items = [
            {"id": 1, "category": "top", "telegram_file_id": "top-1"},
            {"id": 2, "category": "shoes", "telegram_file_id": "shoe-1"},
        ]
        outfits = await service.generate_outfits_around_base(
            items=items, base_item_id=999, occasion="casual", season="all",
        )
        self.assertEqual(len(outfits), 0)

    def test_pick_base_item_prefers_onepiece(self) -> None:
        items = [
            {"category": "top", "id": 1},
            {"category": "bottom", "id": 2},
            {"category": "onepiece", "id": 3},
            {"category": "shoes", "id": 4},
        ]
        base = OutfitService.pick_base_item(items)
        self.assertIsNotNone(base)
        self.assertEqual(base["category"], "onepiece")

    def test_pick_base_item_prefers_bottom_over_top(self) -> None:
        items = [
            {"category": "top", "id": 1},
            {"category": "bottom", "id": 2},
            {"category": "shoes", "id": 3},
        ]
        base = OutfitService.pick_base_item(items)
        self.assertIsNotNone(base)
        self.assertEqual(base["category"], "bottom")

    def test_pick_base_item_returns_none_for_accessories_only(self) -> None:
        items = [
            {"category": "accessory", "id": 1},
            {"category": "shoes", "id": 2},
        ]
        base = OutfitService.pick_base_item(items)
        self.assertIsNone(base)


def _piece(item_id: int, category: str, file_id: str, **extra) -> dict:
    item = {
        "id": item_id,
        "category": category,
        "telegram_file_id": file_id,
        "primary_color": extra.pop("primary_color", "black"),
        "season": "all",
        "formality": extra.pop("formality", "casual"),
    }
    item.update(extra)
    return item


class _AiClient:
    def __init__(self, content: str):
        self.content = content

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        return self

    def raise_for_status(self):
        return None

    def json(self):
        return {"choices": [{"message": {"content": self.content}}]}


class OutfitQualityTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_outfits_around_one_base_have_different_cores(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "bottom", "bottom-1", type="pants"),
            _piece(2, "top", "top-1", primary_color="white", type="shirt"),
            _piece(3, "top", "top-2", primary_color="black", type="shirt"),
            _piece(4, "top", "top-3", primary_color="gray", type="shirt"),
            _piece(5, "shoes", "shoe-1", primary_color="black", type="loafers"),
            _piece(6, "shoes", "shoe-2", primary_color="white", type="loafers"),
            _piece(7, "shoes", "shoe-3", primary_color="brown", type="loafers"),
        ]
        outfits = await service.generate_outfits_around_base(
            items=items, base_item_id=1, occasion="casual", season="all", count=3,
        )
        self.assertEqual(len(outfits), 3)
        cores = [outfit_core_fingerprint(outfit.items) for outfit in outfits]
        self.assertEqual(len(set(cores)), 3)
        for outfit in outfits:
            self.assertIn("bottom-1", outfit.items["bottom"])
            self.assertLessEqual(len(outfit.items["shoes"]), 1)

    async def test_exclude_file_ids_skips_the_same_core_when_another_exists(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "top", "top-1", type="shirt"),
            _piece(2, "top", "top-2", type="shirt"),
            _piece(3, "bottom", "bottom-1", type="pants"),
            _piece(4, "bottom", "bottom-2", type="pants"),
            _piece(5, "shoes", "shoe-1", type="loafers"),
            _piece(6, "shoes", "shoe-2", type="loafers"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            first = await service.generate_outfits(items, "casual", "all", 1)
        self.assertEqual(len(first), 1)
        excluded = outfit_core_fingerprint(first[0].items)
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            second = await service.generate_outfits(
                items, "casual", "all", 1, exclude_file_ids=set(excluded),
            )
        self.assertEqual(len(second), 1)
        self.assertNotEqual(outfit_core_fingerprint(second[0].items), excluded)

    def test_accessory_only_difference_is_the_same_core(self) -> None:
        first = {"top": ["top-1"], "bottom": ["bottom-1"], "shoes": ["shoe-1"], "accessories": ["bag-1"]}
        second = {"top": ["top-1"], "bottom": ["bottom-1"], "shoes": ["shoe-1"], "accessories": ["bag-2"]}
        self.assertEqual(outfit_core_fingerprint(first), outfit_core_fingerprint(second))

    async def test_local_batch_does_not_repeat_a_core_via_another_accessory(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "top", "top-1", type="shirt"),
            _piece(2, "bottom", "bottom-1", type="pants"),
            _piece(3, "shoes", "shoe-1", type="loafers"),
            _piece(4, "accessory", "bag-1", type="bag"),
            _piece(5, "accessory", "bag-2", type="bag"),
        ]
        outfits = await service._generate_outfits_local(items, "casual", "all", 3)
        self.assertEqual(len(outfits), 1)
        self.assertEqual(len({outfit_core_fingerprint(outfit.items) for outfit in outfits}), 1)

    async def test_office_uses_trousers_not_leggings(self) -> None:
        service = OutfitService()
        leggings = _piece(1, "bottom", "legs-1", type="leggings", primary_color="black")
        trousers = _piece(2, "bottom", "pants-1", type="pants", primary_color="black")
        top = _piece(3, "top", "top-1", type="shirt")
        shoes = _piece(4, "shoes", "shoe-1", type="loafers")
        items = [leggings, trousers, top, shoes]
        base = OutfitService.pick_base_item(items, occasion="work_office")
        self.assertEqual(base["telegram_file_id"], "pants-1")
        outfits = await service.generate_outfits_around_base(
            items, base_item_id=2, occasion="work_office", season="all", count=1,
        )
        self.assertEqual(outfits[0].items["bottom"], ["pants-1"])
        self.assertNotIn("legs-1", outfits[0].items["bottom"])

    async def test_office_with_only_leggings_uses_the_dress(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "bottom", "legs-1", type="leggings"),
            _piece(2, "onepiece", "dress-1", type="dress"),
            _piece(3, "shoes", "shoe-1", type="loafers"),
        ]
        base = OutfitService.pick_base_item(items, occasion="work_office")
        self.assertEqual(base["telegram_file_id"], "dress-1")
        outfits = await service.generate_outfits_around_base(
            items, base_item_id=2, occasion="work_office", season="all", count=1,
        )
        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["dress"], ["dress-1"])
        self.assertEqual(outfits[0].items["bottom"], [])

    async def test_shoes_are_never_the_base(self) -> None:
        service = OutfitService()
        boots = _piece(4, "shoes", "boots-1", type="ankle_boots", display_name="ботильоны")
        items = [
            _piece(1, "bottom", "pants-1", type="pants"),
            _piece(2, "top", "top-1", type="shirt"),
            boots,
        ]
        outfits = await service.generate_outfits_around_base(
            items, base_item_id=4, occasion="casual", season="all", count=3,
        )
        self.assertEqual(outfits, [])
        base = OutfitService.pick_base_item(items)
        self.assertNotEqual(base["id"], 4)

    async def test_ankle_boots_stored_as_bottom_are_shoes(self) -> None:
        service = OutfitService()
        boots = _piece(3, "bottom", "boots-1", type="ankle_boots", display_name="ботильоны")
        items = [
            _piece(1, "top", "top-1", type="shirt"),
            _piece(2, "bottom", "pants-1", type="pants"),
            boots,
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            outfits = await service.generate_outfits(items, "casual", "all", 1)
        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["bottom"], ["pants-1"])
        self.assertEqual(outfits[0].items["shoes"], ["boots-1"])
        self.assertIsNone(OutfitService.pick_base_item([boots]))
        around = await service.generate_outfits_around_base(
            items, base_item_id=3, occasion="casual", season="all",
        )
        self.assertEqual(around, [])

    def test_same_id_in_two_slots_is_invalid(self) -> None:
        items = [
            _piece(1, "top", "same-file", type="shirt"),
            _piece(1, "shoes", "same-file", type="loafers"),
            _piece(2, "bottom", "pants-1", type="pants"),
        ]
        payload = {"top": ["same-file"], "shoes": ["same-file"], "bottom": ["pants-1"]}
        self.assertFalse(_payload_is_valid(payload, items, "casual"))

    async def test_ai_drops_invalid_and_duplicate_cores(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "top", "top-1", type="shirt"),
            _piece(2, "bottom", "bottom-1", type="pants"),
            _piece(3, "shoes", "shoe-1", type="loafers"),
            _piece(4, "top", "top-2", type="shirt"),
            _piece(5, "accessory", "bag-1", type="bag"),
            _piece(6, "accessory", "bag-2", type="bag"),
        ]
        body = {
            "outfits": [
                {"description_ru": "a", "items": {"top": [1], "bottom": [2], "shoes": [1]}},
                {"description_ru": "b", "items": {"top": [1], "bottom": [2], "shoes": [3], "accessories": [5]}},
                {"description_ru": "c", "items": {"top": [1], "bottom": [2], "shoes": [3], "accessories": [6]}},
                {"description_ru": "d", "items": {"top": [4], "bottom": [2], "shoes": [3]}},
            ]
        }
        client = _AiClient(json.dumps(body))
        with patch("services.outfit_generation_service.ai_async_client", return_value=client), patch(
            "services.outfit_generation_service.settings.ai_api_key", "test-key",
        ):
            outfits = await service._generate_outfits_with_ai(
                items, "casual", "all", 3, exclude_file_ids={"top-1", "bottom-1", "shoe-1"},
            )
        cores = [outfit_core_fingerprint(outfit.items) for outfit in outfits]
        self.assertEqual(cores, [frozenset({"top-2", "bottom-1", "shoe-1"})])

    async def test_generate_outfits_sends_exclusions_to_ai_and_falls_back(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "top", "top-1", type="shirt"),
            _piece(2, "bottom", "bottom-1", type="pants"),
        ]
        with patch(
            "services.outfit_generation_service.settings.ai_api_key", "test-key",
        ), patch.object(
            service, "_generate_outfits_with_ai", return_value=[],
        ) as ai_call:
            outfits = await service.generate_outfits(
                items, "casual", "all", 1, exclude_file_ids={"top-1"},
            )
        ai_call.assert_awaited()
        self.assertEqual(ai_call.await_args.kwargs["exclude_file_ids"], {"top-1"})
        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["shoes"], [])


class OfficeAutoBaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_bot_picks_trousers_not_leggings_for_office(self) -> None:
        from bot.routers.outfits import base_auto_selected

        callback = AsyncMock()
        callback.data = "base:auto:work_office"
        callback.from_user.id = 42
        callback.message = AsyncMock()
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        items = [
            _piece(1, "bottom", "legs-1", type="leggings"),
            _piece(2, "bottom", "pants-1", type="pants"),
            _piece(3, "top", "top-1", type="shirt"),
        ]
        with patch(
            "bot.routers.outfits.get_items",
            new=AsyncMock(return_value=items),
        ), patch(
            "services.weather_service.detect_season_for_user",
            new=AsyncMock(return_value=("all", "")),
        ), patch(
            "bot.routers.outfits._generate_and_show_multi_outfits",
            new=AsyncMock(),
        ) as show:
            await base_auto_selected(callback, state)

        show.assert_awaited()
        base = show.await_args.kwargs["base_item"]
        self.assertEqual(base["telegram_file_id"], "pants-1")
        self.assertNotEqual(base.get("type"), "leggings")


if __name__ == "__main__":
    unittest.main()
