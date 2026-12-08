"""Шапка, алиасы цвета, сезонная обувь и дождь."""

import unittest

from services.stylist_rules import hat_allowed, load_rules, normalize_color_family, rules_digest, score_outfit


def _piece(item_id: int, category: str, file_id: str, **extra) -> dict:
    item = {
        "id": item_id,
        "category": category,
        "telegram_file_id": file_id,
        "type": extra.pop("type", category),
        "primary_color": extra.pop("primary_color", "black"),
        "formality": extra.pop("formality", "casual"),
        "season": extra.pop("season", "all"),
    }
    item.update(extra)
    return item


def _base(shoes: dict) -> list[dict]:
    return [
        _piece(1, "top", "shirt", type="shirt", primary_color="white"),
        _piece(2, "bottom", "pants", type="trousers", primary_color="black"),
        shoes,
    ]


class HatRuleTests(unittest.TestCase):
    def test_hat_follows_season_weather_and_occasion(self) -> None:
        beanie = _piece(9, "headwear", "beanie", type="beanie")
        cap = _piece(8, "headwear", "cap", type="кепка")
        self.assertTrue(hat_allowed("winter", None, "casual", [beanie]))
        self.assertTrue(hat_allowed("winter", {"temp_c": 5}, "walk", [beanie]))
        self.assertFalse(hat_allowed("winter", {"temp_c": 12}, "walk", [beanie]))
        self.assertFalse(hat_allowed("winter", {"temp_c": -5}, "work_office", [beanie]))
        self.assertFalse(hat_allowed("winter", None, "party", [beanie]))
        self.assertFalse(hat_allowed("demi", None, "walk", [beanie]))
        self.assertTrue(hat_allowed("demi", {"temp_c": 3}, "walk", [beanie]))
        self.assertTrue(hat_allowed("demi", {"rain": True, "temp_c": 14}, "walk", [beanie]))
        self.assertFalse(hat_allowed("summer", None, "casual", [beanie]))
        self.assertTrue(hat_allowed("summer", {"temp_c": 28}, "sport_active", [beanie]))
        self.assertTrue(hat_allowed("summer", None, "walk", [cap]))
        self.assertTrue(hat_allowed("all", None, "casual", [beanie]))

    def test_digest_has_at_most_ten_lines(self) -> None:
        lines = rules_digest()
        self.assertLessEqual(len(lines), 10)
        self.assertGreaterEqual(len(lines), 8)
        self.assertTrue(any("Шапка" in line or "шапк" in line.lower() for line in lines))
        weights = load_rules()["scoring"]["weights"]
        self.assertEqual(sum(weights.values()), 100)


class ColorAliasTests(unittest.TestCase):
    def test_aliases_and_unknown_color(self) -> None:
        self.assertEqual(normalize_color_family("тёмно-синий"), "navy")
        self.assertEqual(normalize_color_family("оливковый"), "olive")
        self.assertEqual(normalize_color_family("графитовый"), "gray")
        self.assertEqual(normalize_color_family("молочный"), "cream")
        self.assertEqual(normalize_color_family("бордовый"), "burgundy")
        self.assertEqual(normalize_color_family("хаки"), "khaki")
        self.assertEqual(normalize_color_family("мятный"), "green")
        self.assertEqual(normalize_color_family("пудровый"), "pink")
        self.assertEqual(normalize_color_family("бирюзовый"), "light_blue")
        self.assertEqual(normalize_color_family("лавандовый"), "purple")
        self.assertEqual(normalize_color_family("ярко-оливковый"), "olive")
        self.assertEqual(normalize_color_family("ультрамарин"), "neutral")
        self.assertIsNone(normalize_color_family("unknown"))
        self.assertIsNone(normalize_color_family(""))

        gray = score_outfit(_base(_piece(3, "shoes", "gray-shoes", type="loafers", primary_color="gray")), occasion="casual", season="all")
        unknown = score_outfit(
            _base(_piece(3, "shoes", "odd-shoes", type="loafers", primary_color="ультрамарин")),
            occasion="casual",
            season="all",
        )
        self.assertFalse(unknown.rejected)
        self.assertGreaterEqual(unknown.score or 0, (gray.score or 0) - 0.01)
        self.assertEqual(unknown.components["color_palette"], gray.components["color_palette"])


class SeasonWeatherRuleTests(unittest.TestCase):
    def test_winter_sandals_score_below_closed_shoes(self) -> None:
        sandals = score_outfit(
            _base(_piece(3, "shoes", "sandals", type="сандалии", primary_color="brown")),
            occasion="casual",
            season="winter",
        )
        closed = score_outfit(
            _base(_piece(3, "shoes", "loafers", type="лоферы", primary_color="brown")),
            occasion="casual",
            season="winter",
        )
        self.assertFalse(sandals.rejected)
        self.assertLess(sandals.score, closed.score)
        self.assertTrue(any("сандал" in issue.lower() for issue in sandals.issues))

    def test_summer_winter_shoes_are_penalized(self) -> None:
        uggs = score_outfit(
            _base(_piece(3, "shoes", "uggs", type="угги", primary_color="beige")),
            occasion="casual",
            season="summer",
        )
        loafers = score_outfit(
            _base(_piece(3, "shoes", "loafers", type="лоферы", primary_color="beige")),
            occasion="casual",
            season="summer",
        )
        self.assertLess(uggs.score, loafers.score)
        self.assertTrue(any("зимн" in issue.lower() for issue in uggs.issues))

    def test_rain_penalizes_light_suede(self) -> None:
        shoes = _piece(3, "shoes", "suede", type="лоферы", primary_color="beige", material="замша", lightness="light")
        dry = score_outfit(_base(shoes), occasion="walk", season="demi")
        wet = score_outfit(_base(shoes), occasion="walk", season="demi", weather={"rain": True, "temp_c": 12})
        self.assertLess(wet.score, dry.score)
        self.assertTrue(any("замш" in issue.lower() for issue in wet.issues))
        self.assertFalse(any("замш" in issue.lower() for issue in dry.issues))
