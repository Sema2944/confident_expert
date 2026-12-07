"""Правила стилиста: оценка, выбор из топ-кандидатов и порог манекена."""

import json
import random
import unittest
from unittest.mock import AsyncMock, patch

from services.outfit_generation_service import OutfitService, _color_compatibility_score
from services.outfit_visualization_service import MannequinBrief
from services.stylist_rules import score_outfit, show_threshold


def _piece(item_id: int, category: str, file_id: str, **extra) -> dict:
    item = {
        "id": item_id,
        "category": category,
        "telegram_file_id": file_id,
        "type": extra.pop("type", category),
        "primary_color": extra.pop("primary_color", "black"),
        "formality": extra.pop("formality", "smart"),
        "season": extra.pop("season", "all"),
        "pattern": "solid",
    }
    item.update(extra)
    return item


class ScoreOutfitTests(unittest.TestCase):
    def test_three_vivid_colors_are_rejected(self) -> None:
        items = [
            _piece(1, "top", "top", primary_color="red", type="blouse"),
            _piece(2, "bottom", "bottom", primary_color="green", type="skirt"),
            _piece(3, "shoes", "shoes", primary_color="purple", type="loafers"),
        ]
        result = score_outfit(items, occasion="casual", season="all")
        self.assertTrue(result.rejected)
        self.assertIsNone(result.score)
        self.assertEqual(result.reject_reason, "three_or_more_vivid_non_neutral_colors")

    def test_neutral_base_plus_one_accent_scores_high(self) -> None:
        items = [
            _piece(1, "top", "top", primary_color="white", type="shirt"),
            _piece(2, "bottom", "bottom", primary_color="black", type="trousers"),
            _piece(3, "shoes", "shoes", primary_color="red", type="loafers"),
        ]
        result = score_outfit(items, occasion="casual", season="all")
        self.assertFalse(result.rejected)
        self.assertGreaterEqual(result.components["color_palette"], 25)
        self.assertGreaterEqual(result.score or 0, 60)

    def test_office_forbidden_bottoms_are_rejected(self) -> None:
        for garment in ("leggings", "joggers", "shorts"):
            items = [
                _piece(1, "top", "top", type="shirt"),
                _piece(2, "bottom", "bottom", type=garment, primary_color="black"),
                _piece(3, "shoes", "shoes", type="loafers"),
            ]
            result = score_outfit(items, occasion="work_office", season="all")
            self.assertTrue(result.rejected, garment)
            self.assertEqual(result.reject_reason, "office_forbidden_bottom")

    def test_oversized_top_and_bottom_score_below_balanced_pair(self) -> None:
        loud = [
            _piece(1, "top", "top", fit_volume="oversized", primary_color="white"),
            _piece(2, "bottom", "bottom", fit_volume="oversized", primary_color="black"),
        ]
        balanced = [
            _piece(1, "top", "top", fit_volume="oversized", primary_color="white"),
            _piece(2, "bottom", "bottom", fit_volume="fitted", primary_color="black"),
        ]
        loud_score = score_outfit(loud, occasion="casual", season="all")
        balanced_score = score_outfit(balanced, occasion="casual", season="all")
        self.assertFalse(loud_score.rejected)
        self.assertFalse(balanced_score.rejected)
        self.assertLess(loud_score.score, balanced_score.score)

    def test_old_fields_do_not_zero_the_silhouette(self) -> None:
        items = [
            {"id": 1, "category": "top", "telegram_file_id": "top", "primary_color": "white", "formality": "smart"},
            {"id": 2, "category": "bottom", "telegram_file_id": "bottom", "primary_color": "black", "formality": "smart"},
        ]
        result = score_outfit(items, occasion="work_office", season="all")
        self.assertFalse(result.rejected)
        self.assertEqual(result.components["silhouette_balance"], 20)
        self.assertGreater(result.score or 0, 0)
        self.assertEqual(_color_compatibility_score(items), 1.0)

    def test_loafers_score_above_sneakers_with_office_trousers(self) -> None:
        shirt = _piece(1, "top", "shirt", type="shirt", primary_color="white", formality="office")
        trousers = _piece(2, "bottom", "pants", type="trousers", primary_color="black", formality="office")
        loafers = score_outfit(
            [shirt, trousers, _piece(3, "shoes", "loafers", type="loafers", primary_color="black", formality="office")],
            occasion="work_office",
            season="all",
        )
        sneakers = score_outfit(
            [shirt, trousers, _piece(4, "shoes", "sneakers", type="sneakers", primary_color="purple", formality="sport")],
            occasion="work_office",
            season="all",
        )
        self.assertFalse(loafers.rejected)
        self.assertTrue(sneakers.rejected)
        self.assertIsNone(sneakers.score)
        self.assertEqual(sneakers.reject_reason, "office_rough_shoes")
        walk_loafers = score_outfit(
            [shirt, trousers, _piece(3, "shoes", "loafers", type="loafers", primary_color="black", formality="office")],
            occasion="walk",
            season="all",
        )
        walk_sneakers = score_outfit(
            [shirt, trousers, _piece(4, "shoes", "sneakers", type="sneakers", primary_color="purple", formality="sport")],
            occasion="walk",
            season="all",
        )
        self.assertFalse(walk_loafers.rejected)
        self.assertFalse(walk_sneakers.rejected)
        self.assertGreater(walk_loafers.score, walk_sneakers.score)

    def test_unrelated_accents_stay_under_the_show_threshold(self) -> None:
        items = [
            _piece(1, "top", "white-shirt", type="shirt", primary_color="white", formality="office"),
            _piece(2, "bottom", "green-skirt", type="skirt", primary_color="green", formality="casual"),
            _piece(3, "shoes", "purple-sneakers", type="sneakers", primary_color="purple", formality="sport"),
        ]
        result = score_outfit(items, occasion="casual", season="all")
        self.assertFalse(result.rejected)
        self.assertLess(result.score, show_threshold())
        self.assertTrue(any("акцент" in issue for issue in result.issues))

    def test_winter_without_outerwear_is_explained(self) -> None:
        items = [
            _piece(1, "top", "shirt", type="shirt", primary_color="white"),
            _piece(2, "bottom", "pants", type="trousers", primary_color="black"),
        ]
        result = score_outfit(items, occasion="casual", season="winter")
        self.assertFalse(result.rejected)
        self.assertTrue(any("верхн" in issue.lower() for issue in result.issues))


class OutfitChoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_scorer_prefers_a_coherent_outfit(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "bottom", "black-pants", type="trousers", primary_color="black", formality="office"),
            _piece(2, "bottom", "green-skirt", type="skirt", primary_color="green", formality="casual"),
            _piece(3, "top", "white-shirt", type="shirt", primary_color="white", formality="office"),
            _piece(4, "top", "red-top", type="blouse", primary_color="red", formality="casual"),
            _piece(5, "shoes", "black-shoes", type="loafers", primary_color="black", formality="office"),
            _piece(6, "shoes", "purple-shoes", type="sneakers", primary_color="purple", formality="sport"),
        ]
        outfits = await service.generate_outfits_around_base(
            items, base_item_id=1, occasion="work_office", season="all", count=1,
        )
        self.assertEqual(outfits[0].items["bottom"], ["black-pants"])
        self.assertEqual(outfits[0].items["top"], ["white-shirt"])
        self.assertEqual(outfits[0].items["shoes"], ["black-shoes"])
        self.assertGreaterEqual(outfits[0].score or 0, 60)

    async def test_stylist_keeps_only_candidate_ids_and_why(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "top", "top-1", type="shirt", primary_color="white", fit_volume="fitted", material="cotton"),
            _piece(2, "top", "top-2", type="shirt", primary_color="black"),
            _piece(3, "bottom", "bottom-1", type="trousers", primary_color="black"),
            _piece(4, "shoes", "shoe-1", type="loafers", primary_color="black"),
        ]
        captured = {}

        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def post(self, url, headers=None, json=None):
                captured["body"] = json
                self._json = json
                return self

            def raise_for_status(self):
                return None

            def json(self):
                candidate_id = captured["body"]["messages"][1]["content"]
                self.assert_marker = candidate_id
                answer = {"outfits": [{"candidate_id": 1, "why_ru": "Белое и чёрное спокойно сидят вместе.", "styling_tip_ru": "Заправь рубашку.", "title_ru": "Офис"}]}
                return {"choices": [{"message": {"content": json_dumps(answer)}}]}

        with patch("services.outfit_generation_service.settings.ai_api_key", "test-key"), patch(
            "services.outfit_generation_service.ai_async_client", return_value=_Client(),
        ):
            outfits = await service.generate_outfits(items, "work_office", "all", 1)
        self.assertEqual(len(outfits), 1)
        self.assertIn(outfits[0].items["top"][0], {"top-1", "top-2"})
        self.assertIn("Белое и чёрное", outfits[0].why)
        messages = captured["body"]["messages"]
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["role"], "user")
        self.assertEqual(captured["body"]["temperature"], 0.3)
        user_text = messages[1]["content"]
        self.assertIn("shirt", user_text)
        self.assertIn("white", user_text)
        self.assertIn("cotton", user_text)
        self.assertIn("fitted", user_text)
        self.assertNotIn("http", user_text)

    async def test_accessory_can_be_absent_and_a_helpful_one_is_kept(self) -> None:
        service = OutfitService()
        plain = [
            _piece(1, "bottom", "pants", type="trousers", primary_color="black", formality="office"),
            _piece(2, "top", "shirt", type="shirt", primary_color="white", formality="office"),
            _piece(3, "shoes", "loafers", type="loafers", primary_color="black", formality="office"),
            _piece(4, "accessory", "purple-bag", type="bag", primary_color="purple", formality="sport"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            skipped = await service.generate_outfits_around_base(
                plain, base_item_id=1, occasion="work_office", season="all", count=1,
            )
        self.assertEqual(skipped[0].items["accessories"], [])

        helpful = [
            _piece(1, "bottom", "pants", type="trousers", primary_color="black", formality="office"),
            _piece(2, "top", "shirt", type="shirt", primary_color="white", formality="office"),
            _piece(3, "shoes", "red-loafers", type="loafers", primary_color="red", formality="office"),
            _piece(4, "accessory", "red-bag", type="bag", primary_color="red", formality="office"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            kept = await service.generate_outfits_around_base(
                helpful, base_item_id=1, occasion="work_office", season="all", count=1,
            )
        self.assertEqual(kept[0].items["accessories"], ["red-bag"])

    async def test_three_outfits_do_not_repeat_items_except_the_base(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "bottom", "pants", type="trousers", primary_color="black", formality="casual"),
            _piece(2, "top", "top-white", type="shirt", primary_color="white", formality="casual"),
            _piece(3, "top", "top-black", type="shirt", primary_color="black", formality="casual"),
            _piece(4, "top", "top-gray", type="shirt", primary_color="gray", formality="casual"),
            _piece(5, "shoes", "shoe-black", type="loafers", primary_color="black", formality="casual"),
            _piece(6, "shoes", "shoe-white", type="loafers", primary_color="white", formality="casual"),
            _piece(7, "shoes", "shoe-brown", type="loafers", primary_color="brown", formality="casual"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            outfits = await service.generate_outfits_around_base(
                items, base_item_id=1, occasion="casual", season="all", count=3,
            )
        self.assertEqual(len(outfits), 3)
        seen: list[str] = []
        for outfit in outfits:
            self.assertEqual(outfit.items["bottom"], ["pants"])
            for slot, values in outfit.items.items():
                if slot == "bottom":
                    continue
                for file_id in values:
                    self.assertNotIn(file_id, seen)
                    seen.append(file_id)

    async def test_foreign_candidate_falls_back_without_raising(self) -> None:
        service = OutfitService()
        items = [
            _piece(1, "top", "top-1", type="shirt"),
            _piece(2, "bottom", "bottom-1", type="trousers"),
            _piece(3, "shoes", "shoe-1", type="loafers"),
        ]

        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def post(self, url, headers=None, json=None):
                return self

            def raise_for_status(self):
                return None

            def json(self):
                return {"choices": [{"message": {"content": json_dumps({"outfits": [{"candidate_id": 99}]})}}]}

        with patch("services.outfit_generation_service.settings.ai_api_key", "test-key"), patch(
            "services.outfit_generation_service.ai_async_client", return_value=_Client(),
        ):
            outfits = await service.generate_outfits(items, "casual", "all", 1)
        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["top"], ["top-1"])


def json_dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


class MannequinGateTests(unittest.IsolatedAsyncioTestCase):
    def _state(self, payload: dict, **extra) -> AsyncMock:
        holder = {
            "last_outfit_items_payload": payload,
            "last_occasion_code": "casual",
            "last_season": "all",
            "viewer_gender": "unspecified",
        }
        holder.update(extra)
        state = AsyncMock()

        async def get_data():
            return dict(holder)

        async def update_data(**kwargs):
            holder.update(kwargs)

        state.get_data = get_data
        state.update_data = update_data
        state.holder = holder
        return state

    def _callback(self) -> AsyncMock:
        callback = AsyncMock()
        callback.from_user.id = 7
        callback.data = "outfit:visualize"
        callback.message.bot = AsyncMock()
        return callback

    def _patches(self, wardrobe: list[dict], generated: AsyncMock):
        return [
            patch("bot.routers.outfits.get_or_create_user", new=AsyncMock(return_value={"subscription_status": "inactive"})),
            patch("bot.routers.outfits.can_generate_mannequin", new=AsyncMock(return_value=(True, ""))),
            patch("bot.routers.outfits.get_items", new=AsyncMock(return_value=wardrobe)),
            patch("bot.routers.outfits.describe_items_for_mannequin", new=AsyncMock(return_value=MannequinBrief("coat", []))),
            patch("bot.routers.outfits.generate_mannequin_image", new=generated),
            patch("bot.routers.outfits.increment_mannequin_free_count", new=AsyncMock(return_value=1)),
        ]

    async def test_low_score_does_not_draw(self) -> None:
        from bot.routers.outfits import visualize_outfit

        wardrobe = [
            _piece(1, "top", "red-top", primary_color="red", type="blouse"),
            _piece(2, "bottom", "green-bottom", primary_color="green", type="skirt"),
            _piece(3, "shoes", "purple-shoes", primary_color="purple", type="loafers"),
        ]
        generated = AsyncMock(return_value=b"png")
        managers = self._patches(wardrobe, generated)
        for manager in managers:
            manager.start()
        try:
            await visualize_outfit(
                self._callback(),
                self._state({"top": ["red-top"], "bottom": ["green-bottom"], "shoes": ["purple-shoes"]}),
            )
        finally:
            for manager in managers:
                manager.stop()
        generated.assert_not_awaited()

    async def test_high_score_draws(self) -> None:
        from bot.routers.outfits import visualize_outfit

        wardrobe = [
            _piece(1, "top", "white-shirt", primary_color="white", type="shirt", formality="office"),
            _piece(2, "bottom", "black-pants", primary_color="black", type="trousers", formality="office"),
            _piece(3, "shoes", "black-shoes", primary_color="black", type="loafers", formality="office"),
        ]
        generated = AsyncMock(return_value=b"png")
        managers = self._patches(wardrobe, generated)
        for manager in managers:
            manager.start()
        try:
            await visualize_outfit(
                self._callback(),
                self._state({"top": ["white-shirt"], "bottom": ["black-pants"], "shoes": ["black-shoes"]}),
            )
        finally:
            for manager in managers:
                manager.stop()
        generated.assert_awaited()

    async def test_draw_anyway_generates(self) -> None:
        from bot.routers.outfits import visualize_outfit

        wardrobe = [
            _piece(1, "top", "red-top", primary_color="red", type="blouse"),
            _piece(2, "bottom", "green-bottom", primary_color="green", type="skirt"),
            _piece(3, "shoes", "purple-shoes", primary_color="purple", type="loafers"),
        ]
        generated = AsyncMock(return_value=b"png")
        managers = self._patches(wardrobe, generated)
        for manager in managers:
            manager.start()
        try:
            await visualize_outfit(
                self._callback(),
                self._state(
                    {"top": ["red-top"], "bottom": ["green-bottom"], "shoes": ["purple-shoes"]},
                    mannequin_force=True,
                ),
            )
        finally:
            for manager in managers:
                manager.stop()
        generated.assert_awaited()


def legacy_three(items: list[dict], seed: int = 1) -> list[list[str]]:
    """Старый выбор: цвет плюс random, фиксированный seed. Только для сравнения в отчёте."""
    rng = random.Random(seed)
    grouped: dict[str, list[dict]] = {}
    for item in items:
        grouped.setdefault(item["category"], []).append(item)
    bottoms = [item for item in grouped.get("bottom", []) if item.get("type") != "leggings"]
    chosen = []
    used: set[int] = set()
    for _ in range(3):
        base = rng.choice(bottoms)
        outfit = [base]
        for category in ("top", "shoes"):
            options = [item for item in grouped.get(category, []) if item["id"] not in used and item["id"] != base["id"]]
            if not options:
                options = list(grouped.get(category, []))
            scored = []
            for item in options:
                score = _color_compatibility_score(outfit + [item]) + rng.random() * 0.1
                scored.append((score, item))
            scored.sort(key=lambda row: row[0], reverse=True)
            outfit.append(scored[0][1])
        for item in outfit:
            if item["id"] != base["id"]:
                used.add(item["id"])
        chosen.append(outfit)
    return chosen


REPORT_WARDROBE = [
    _piece(1, "bottom", "black-pants", type="trousers", primary_color="black", formality="office"),
    _piece(2, "bottom", "green-skirt", type="skirt", primary_color="green", formality="casual"),
    _piece(3, "bottom", "blue-jeans", type="jeans", primary_color="blue", formality="casual"),
    _piece(4, "top", "white-shirt", type="shirt", primary_color="white", formality="office"),
    _piece(5, "top", "red-blouse", type="blouse", primary_color="red", formality="casual"),
    _piece(6, "top", "pink-top", type="top", primary_color="pink", formality="casual"),
    _piece(7, "shoes", "black-loafers", type="loafers", primary_color="black", formality="office"),
    _piece(8, "shoes", "purple-sneakers", type="sneakers", primary_color="purple", formality="sport"),
    _piece(9, "outerwear", "beige-coat", type="coat", primary_color="beige", formality="smart", season="winter"),
    _piece(10, "accessory", "black-bag", type="bag", primary_color="black", formality="smart"),
]
