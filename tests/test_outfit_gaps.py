"""«Чего не хватает»: 2–3 чужие вещи и ссылки магазинов, без покупки своих."""

import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import quote_plus, unquote_plus

from bot.routers.outfits import outfit_gaps
from services.outfit_gaps import suggest_missing_pieces
from services.visual_search_service import build_affiliate_link


class MissingPieceTests(unittest.TestCase):
    def test_winter_gap_is_a_coat_without_gendered_query(self) -> None:
        found = suggest_missing_pieces(
            {"top", "bottom", "shoes"},
            issues=["Добавь верхнюю одежду на зиму — пальто, куртку или пуховик."],
            season="winter",
            gender=None,
        )
        self.assertGreaterEqual(len(found), 2)
        self.assertLessEqual(len(found), 3)
        self.assertIn("пальто", found[0]["query"])
        self.assertNotIn(",", found[0]["query"])
        self.assertNotIn("/", found[0]["query"])
        self.assertNotIn("женский", found[0]["query"])
        self.assertTrue(all("женский" not in item["query"] for item in found))
        self.assertTrue(all(item["title"].casefold() not in {"аксессуар", "верх", "низ", "обувь"} for item in found))

    def test_known_gender_can_shape_the_query(self) -> None:
        found = suggest_missing_pieces({"top"}, season="summer", gender="male")
        self.assertTrue(any(item["query"].endswith("мужской") for item in found))
        self.assertTrue(all("женский" not in item["query"] for item in found))

    def test_store_links_use_existing_shops(self) -> None:
        for store, host in (
            ("lamoda", "lamoda.ru"),
            ("wildberries", "wildberries.ru"),
            ("ozon", "ozon.ru"),
        ):
            url = build_affiliate_link(store, "пальто")
            self.assertIn(host, url or "")
            self.assertNotIn("женский", url or "")


class GapButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_gaps_button_sends_store_links_not_owned_items(self) -> None:
        callback = AsyncMock()
        callback.data = "outfit:gaps:1"
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={
            "last_season": "winter",
            "viewer_gender": None,
            "multi_outfits": [{
                "items_payload": {"top": ["t"], "bottom": ["b"]},
                "items_details": {"top": {"display_name": "Свитер"}, "bottom": {"display_name": "Брюки"}},
                "issues": ["Добавь верхнюю одежду на зиму — пальто, куртку или пуховик."],
            }],
        })
        await outfit_gaps(callback, state)
        texts = [call.args[0] for call in callback.message.answer.await_args_list if call.args]
        self.assertIn("Вот чего этому образу не хватает:", texts)
        self.assertTrue(any("пальто" in text.lower() or "Пальто" in text for text in texts))
        self.assertNotIn("Свитер", texts)
        urls = []
        for call in callback.message.answer.await_args_list:
            markup = call.kwargs.get("reply_markup")
            if not markup:
                continue
            for row in markup.inline_keyboard:
                for button in row:
                    urls.append(button.url)
        joined = " ".join(urls)
        self.assertIn("lamoda.ru", joined)
        self.assertIn("wildberries.ru", joined)
        self.assertIn("ozon.ru", joined)
        self.assertNotIn("женский", joined)


def _sport_winter_outfit() -> list[dict]:
    return [
        {
            "id": 1,
            "category": "top",
            "type": "shirt",
            "display_name": "Оливковая полосатая рубашка",
            "primary_color": "olive",
            "pattern": "stripes",
        },
        {
            "id": 2,
            "category": "bottom",
            "type": "jeans",
            "display_name": "Синие широкие джинсы",
            "primary_color": "blue",
            "fit_volume": "relaxed",
        },
        {
            "id": 3,
            "category": "shoes",
            "type": "sneakers",
            "display_name": "Коричневые кроссовки",
            "primary_color": "brown",
        },
    ]


class StylistGapTests(unittest.TestCase):
    def test_sport_winter_without_coat_or_hat_names_both(self) -> None:
        outfit = _sport_winter_outfit()
        found = suggest_missing_pieces(
            {"top", "bottom", "shoes"},
            season="winter",
            occasion="sport_active",
            outfit_items=outfit,
            wardrobe=outfit,
        )
        titles = [item["title"] for item in found]
        joined = " ".join(titles)
        self.assertLessEqual(len(found), 3)
        self.assertIn("Пальто кэмел прямое оверсайз", joined)
        self.assertIn("Шапка бини кэмел", joined)
        self.assertNotIn("Аксессуар", joined)
        self.assertNotIn("Жакет", joined)
        self.assertNotIn("Верх", joined)
        self.assertNotIn("Низ", joined)
        self.assertNotIn("Обувь", joined)

    def test_hat_already_in_wardrobe_is_not_offered(self) -> None:
        outfit = _sport_winter_outfit()
        wardrobe = [*outfit, {"id": 9, "category": "headwear", "type": "beanie", "display_name": "Шапка серая"}]
        found = suggest_missing_pieces(
            {"top", "bottom", "shoes"},
            season="winter",
            occasion="sport_active",
            outfit_items=outfit,
            wardrobe=wardrobe,
        )
        self.assertFalse(any("шапк" in item["title"].lower() for item in found))

    def test_summer_has_no_warm_pieces(self) -> None:
        found = suggest_missing_pieces(
            {"top", "bottom", "shoes"},
            season="summer",
            occasion="walk",
            outfit_items=[{"category": "top", "primary_color": "white", "type": "shirt"}],
            wardrobe=[{"category": "top", "primary_color": "white", "type": "shirt"}],
        )
        self.assertLessEqual(len(found), 3)
        blob = " ".join(item["title"].lower() for item in found)
        self.assertNotIn("пальто", blob)
        self.assertNotIn("шапк", blob)
        self.assertNotIn("шарф", blob)
        self.assertNotIn("аксессуар", blob)

    def test_store_query_matches_title_words_and_roundtrips(self) -> None:
        found = suggest_missing_pieces(
            {"top", "bottom", "shoes"},
            season="winter",
            gender="male",
            outfit_items=_sport_winter_outfit(),
            wardrobe=_sport_winter_outfit(),
        )
        self.assertTrue(found)
        for item in found:
            self.assertNotIn(",", item["query"])
            self.assertNotIn("/", item["query"])
            self.assertLessEqual(len(found), 3)
            for word in item["title"].lower().split():
                self.assertIn(word, item["query"])
            with patch("services.visual_search_service.settings.admitad_uid", None):
                for store in ("lamoda", "wildberries", "ozon"):
                    url = build_affiliate_link(store, item["query"])
                    self.assertIn(quote_plus(item["query"]), url or "")
                    encoded = (url or "").split("q=")[-1].split("search=")[-1].split("text=")[-1]
                    self.assertEqual(unquote_plus(encoded), item["query"])

    def test_empty_suggestions_do_not_break_the_answer(self) -> None:
        found = suggest_missing_pieces(
            {"top", "bottom", "shoes", "outerwear", "headwear", "accessory"},
            season="summer",
            outfit_items=[
                {"category": "top"},
                {"category": "bottom"},
                {"category": "shoes"},
                {"category": "outerwear"},
                {"category": "headwear"},
                {"category": "accessory"},
            ],
            wardrobe=[
                {"category": "top"},
                {"category": "bottom"},
                {"category": "shoes"},
                {"category": "outerwear"},
                {"category": "headwear"},
                {"category": "accessory"},
            ],
        )
        self.assertEqual(found, [])
