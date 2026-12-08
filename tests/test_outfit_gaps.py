"""«Чего не хватает»: 2–3 чужие вещи и ссылки магазинов, без покупки своих."""

import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import quote_plus, unquote_plus

from bot.routers.outfits import outfit_gaps
from services.outfit_gaps import _family, _has, _has_bag, _ru_color, suggest_missing_pieces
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
        self.assertNotIn("сумк", joined.lower())
        self.assertNotIn("рюкзак", joined.lower())
        self.assertNotIn("клатч", joined.lower())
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


def _colored(*names: str) -> list[dict]:
    return [{"category": "top", "type": "shirt", "primary_color": name} for name in names]


class ColorAgreementTests(unittest.TestCase):
    def test_color_agrees_with_noun_gender(self) -> None:
        self.assertEqual(_ru_color("navy", "пальто"), "тёмно-синее")
        self.assertEqual(_ru_color("navy", "брюки"), "тёмно-синие")
        self.assertEqual(_ru_color("black", "ботинки"), "чёрные")
        self.assertEqual(_ru_color("white", "кроссовки"), "белые")
        self.assertEqual(_ru_color("gray", "куртка"), "серая")
        self.assertEqual(_ru_color("brown", "сумка"), "коричневая")
        self.assertEqual(_ru_color("camel", "пальто"), "кэмел")
        self.assertEqual(_ru_color("khaki", "брюки"), "хаки")
        self.assertEqual(_ru_color("brown", "клатч"), "коричневый")
        self.assertEqual(_ru_color("brown", "рюкзак"), "коричневый")

    def test_titles_use_neuter_plural_and_feminine_colors(self) -> None:
        coat = suggest_missing_pieces(
            {"top"},
            season="winter",
            outfit_items=_colored("blue"),
            wardrobe=_colored("blue"),
        )
        self.assertEqual(coat[0]["title"], "Пальто тёмно-синее прямое оверсайз")

        pants = suggest_missing_pieces(
            {"top"},
            season="demi",
            outfit_items=_colored("blue"),
            wardrobe=_colored("blue"),
        )
        self.assertIn("Брюки тёмно-синие прямые", [item["title"] for item in pants])

        gray_items = _colored("camel", "beige", "navy", "cream", "brown", "khaki")
        jacket = suggest_missing_pieces(
            {"top", "bottom", "shoes"},
            season="demi",
            outfit_items=gray_items,
            wardrobe=gray_items,
        )
        self.assertIn("Куртка серая прямая", [item["title"] for item in jacket])

        black_items = _colored("camel", "beige", "navy", "cream", "brown", "khaki", "gray")
        boots = suggest_missing_pieces(
            {"top", "bottom", "outerwear", "headwear"},
            season="winter",
            outfit_items=black_items,
            wardrobe=black_items,
        )
        self.assertIn("Ботинки чёрные кожаные", [item["title"] for item in boots])

        white_items = _colored("camel", "beige", "navy", "cream", "brown", "khaki", "gray", "black")
        sneakers = suggest_missing_pieces(
            {"top", "bottom", "outerwear"},
            season="summer",
            outfit_items=white_items,
            wardrobe=white_items,
        )
        self.assertIn("Кроссовки белые", [item["title"] for item in sneakers])


class WordBoundaryTests(unittest.TestCase):
    def test_navy_blue_stays_navy(self) -> None:
        self.assertEqual(_family("navy blue"), "navy")
        self.assertEqual(_family("blue"), "blue")
        self.assertEqual(_family("navy"), "navy")

    def test_substrings_are_not_whole_words(self) -> None:
        baggy = [{"category": "bottom", "type": "baggy jeans", "display_name": "baggy jeans"}]
        capri = [{"category": "bottom", "type": "capri pants", "display_name": "capri pants"}]
        bootcut = [{"category": "bottom", "type": "bootcut jeans", "display_name": "bootcut jeans"}]
        self.assertFalse(_has(baggy, {"accessory", "accessories"}, ("bag", "сумк")))
        self.assertFalse(_has(capri, {"headwear"}, ("шапк", "бини", "кепк", "beanie", "hat", "cap")))
        self.assertFalse(_has(bootcut, {"shoes"}, ("кроссов", "ботин", "туфл", "лофер", "sneaker", "boot", "shoe")))
        self.assertTrue(_has(
            [{"category": "headwear", "type": "beanie", "display_name": "beanie"}],
            {"headwear"},
            ("beanie", "hat", "cap"),
        ))
        self.assertTrue(_has([{"type": "sneakers", "display_name": "sneakers"}], set(), ("sneaker",)))
        self.assertTrue(_has([{"type": "belt", "display_name": "Ремень"}], set(), ("belt", "ремень")))

    def test_capri_and_bootcut_do_not_hide_real_gaps(self) -> None:
        outfit = [
            {"category": "top", "type": "shirt", "primary_color": "white"},
            {"category": "bottom", "type": "capri pants", "display_name": "capri pants"},
            {"category": "bottom", "type": "bootcut jeans", "display_name": "bootcut jeans"},
        ]
        found = suggest_missing_pieces(
            {"top", "bottom"},
            season="winter",
            outfit_items=outfit,
            wardrobe=outfit,
        )
        titles = " ".join(item["title"].lower() for item in found)
        self.assertIn("шапк", titles)
        self.assertTrue(any(word in titles for word in ("ботинк", "кроссов")))


def _ready_outfit(shoe: str = "brown") -> list[dict]:
    return [
        {"category": "top", "type": "shirt", "primary_color": "olive", "display_name": "Рубашка"},
        {"category": "bottom", "type": "jeans", "primary_color": "blue", "display_name": "Джинсы"},
        {"category": "shoes", "type": "boots", "primary_color": shoe, "display_name": "Ботинки"},
        {"category": "outerwear", "type": "jacket", "primary_color": "beige", "display_name": "Куртка"},
    ]


def _gaps(outfit: list[dict], **kwargs) -> list[dict]:
    params = {
        "season": "demi",
        "occasion": "walk",
        "gender": "female",
        "outfit_items": outfit,
        "wardrobe": outfit,
    }
    params.update(kwargs)
    return suggest_missing_pieces({"top", "bottom", "shoes", "outerwear"}, **params)


class WomensBagTests(unittest.TestCase):
    def test_walk_autumn_bag_matches_neutral_shoes(self) -> None:
        found = _gaps(_ready_outfit("brown"), season="demi", occasion="walk")
        titles = [item["title"] for item in found]
        self.assertIn("Сумка кросс-боди коричневая кожаная матовая", titles)
        bag = next(item for item in found if item["title"].startswith("Сумка кросс-боди"))
        self.assertEqual(bag["item"], "сумка")
        self.assertEqual(bag["fit"], "кросс-боди")
        self.assertEqual(bag["material"], "кожа")
        self.assertEqual(bag["texture"], "матовая")
        self.assertTrue(bag["query"].endswith("женский"))
        self.assertLessEqual(len(found), 3)
        self.assertTrue(all("," not in item["query"] and "/" not in item["query"] for item in found))
        self.assertTrue(all(item["title"].casefold() != "аксессуар" for item in found))

    def test_sport_winter_female_keeps_coat_hat_and_backpack(self) -> None:
        outfit = _sport_winter_outfit()
        found = suggest_missing_pieces(
            {"top", "bottom", "shoes"},
            season="winter",
            occasion="sport_active",
            gender="female",
            outfit_items=outfit,
            wardrobe=outfit,
        )
        self.assertEqual(
            [item["title"] for item in found],
            [
                "Пальто кэмел прямое оверсайз",
                "Шапка бини кэмел",
                "Рюкзак коричневый спортивный",
            ],
        )
        bag = found[2]
        self.assertEqual(bag["item"], "рюкзак")
        self.assertEqual(bag["fit"], "спортивный")
        self.assertEqual(bag["material"], "")
        self.assertNotIn(",", bag["query"])
        self.assertNotIn("/", bag["query"])

    def test_office_tote_and_evening_clutch(self) -> None:
        outfit = _ready_outfit("black")
        office = _gaps(outfit, occasion="work_office")
        self.assertTrue(any(item["title"] == "Сумка тоут чёрная кожаная" for item in office))
        for occasion in ("date", "party"):
            found = _gaps(outfit, occasion=occasion)
            self.assertTrue(
                any(item["title"] == "Клатч чёрный кожаный" for item in found),
                occasion,
            )

    def test_summer_walk_is_a_fabric_shopper(self) -> None:
        found = _gaps(_ready_outfit("brown"), season="summer", occasion="walk")
        self.assertTrue(any(item["title"] == "Сумка шоппер коричневая тканевая" for item in found))

    def test_bag_in_wardrobe_is_not_offered(self) -> None:
        outfit = _ready_outfit()
        for extra in (
            {"category": "accessory", "type": "bag", "display_name": "Сумка"},
            {"category": "accessory", "type": "Сумка", "display_name": "Сумка"},
            {"category": "accessory", "type": "Клатч", "display_name": "Клатч"},
            {"category": "accessory", "type": "backpack", "display_name": "Рюкзак"},
        ):
            found = _gaps(outfit, wardrobe=[*outfit, extra])
            blob = " ".join(item["title"].lower() for item in found)
            self.assertNotIn("сумк", blob)
            self.assertNotIn("клатч", blob)
            self.assertNotIn("рюкзак", blob)

    def test_baggy_jeans_do_not_count_as_a_bag(self) -> None:
        baggy = {"category": "bottom", "type": "baggy jeans", "display_name": "baggy jeans"}
        named = {"category": "accessory", "type": "baggy jeans", "display_name": "baggy jeans"}
        self.assertFalse(_has_bag([baggy, named]))
        found = _gaps(_ready_outfit(), wardrobe=[*_ready_outfit(), baggy, named])
        self.assertTrue(any(item["title"].startswith("Сумка кросс-боди") for item in found))

    def test_belt_does_not_block_the_bag(self) -> None:
        belt = {"category": "accessory", "type": "belt", "display_name": "Ремень"}
        found = _gaps(_ready_outfit(), wardrobe=[*_ready_outfit(), belt])
        self.assertTrue(any("Сумка кросс-боди" in item["title"] for item in found))

    def test_male_unspecified_and_unknown_wardrobe_skip_the_bag(self) -> None:
        outfit = _ready_outfit()
        for gender in ("male", "unspecified", None):
            found = _gaps(outfit, gender=gender)
            blob = " ".join(item["title"].lower() for item in found)
            self.assertNotIn("сумк", blob, gender)
            self.assertNotIn("клатч", blob, gender)
            self.assertNotIn("рюкзак", blob, gender)
        hidden = suggest_missing_pieces(
            {"top", "bottom", "shoes", "outerwear"},
            season="demi",
            occasion="walk",
            gender="female",
            outfit_items=outfit,
        )
        blob = " ".join(item["title"].lower() for item in hidden)
        self.assertNotIn("сумк", blob)
        self.assertNotIn("клатч", blob)

    def test_store_links_quote_the_bag_query(self) -> None:
        found = _gaps(_ready_outfit("brown"))
        bag = next(item for item in found if "кросс-боди" in item["query"])
        self.assertNotEqual(bag["title"].casefold(), "аксессуар")
        with patch("services.visual_search_service.settings.admitad_uid", None):
            for store in ("lamoda", "wildberries", "ozon"):
                url = build_affiliate_link(store, bag["query"])
                self.assertIn(quote_plus(bag["query"]), url or "")
