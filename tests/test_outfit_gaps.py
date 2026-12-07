"""«Чего не хватает»: 2–3 чужие вещи и ссылки магазинов, без покупки своих."""

import unittest
from unittest.mock import AsyncMock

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
        self.assertEqual(found[0]["query"], "пальто")
        self.assertNotIn("женский", found[0]["query"])
        self.assertTrue(all("женский" not in item["query"] for item in found))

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
