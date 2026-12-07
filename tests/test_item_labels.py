"""Согласование цвета, голубой/синий и русские подписи."""

import unittest

from bot.keyboards import outfit_choice_keyboard
from bot.routers.outfits import _build_why_text, payload_for_multi_visualize
from bot.routers.wardrobe import _item_line, _item_title
from bot.utils.item_similarity import find_similar_item
from bot.utils.translate import (
    format_colored_item_name,
    format_item_with_color,
    translate_color,
    translate_display_name,
)


class ColorAgreementTests(unittest.TestCase):
    def test_blue_jeans_are_plural(self) -> None:
        self.assertEqual(format_colored_item_name("blue", "jeans"), "Синие джинсы")
        self.assertEqual(format_colored_item_name("синий", "джинсы"), "Синие джинсы")
        self.assertEqual(translate_display_name("Синий Джинсы"), "Синие джинсы")

    def test_white_tshirt_is_feminine(self) -> None:
        self.assertEqual(format_colored_item_name("белый", "футболка"), "Белая футболка")

    def test_black_coat_is_neuter(self) -> None:
        self.assertEqual(format_colored_item_name("чёрный", "пальто"), "Чёрное пальто")

    def test_compound_color_agrees_on_the_last_part(self) -> None:
        self.assertEqual(
            format_colored_item_name("светло-голубой", "рубашка"),
            "Светло-голубая рубашка",
        )

    def test_format_item_with_color_does_not_keep_raw_capitalization(self) -> None:
        label = format_item_with_color("Джинсы", "Синий", "jeans")
        self.assertEqual(label, "Синие джинсы")
        self.assertNotEqual(label, "Синий Джинсы")

    def test_agreed_name_is_not_colored_twice(self) -> None:
        label = format_item_with_color("Светло-серые брюки", "light gray", "pants")
        self.assertEqual(label, "Светло-серые брюки")


class LightBlueTests(unittest.TestCase):
    def test_light_blue_synonyms_are_goluboy(self) -> None:
        for raw in ("light blue", "light-blue", "light_blue", "sky blue", "baby blue"):
            self.assertEqual(translate_color(raw), "голубой", raw)

    def test_plain_blue_stays_siniy(self) -> None:
        self.assertEqual(translate_color("blue"), "синий")

    def test_navy_is_dark_blue(self) -> None:
        self.assertEqual(translate_color("navy"), "тёмно-синий")
        self.assertEqual(translate_color("dark blue"), "тёмно-синий")

    def test_light_blue_shirt_is_not_called_sinyaya(self) -> None:
        self.assertEqual(format_colored_item_name("light blue", "shirt"), "Голубая рубашка")
        self.assertEqual(format_colored_item_name("light blue", "рубашка"), "Голубая рубашка")
        self.assertNotEqual(format_colored_item_name("light blue", "shirt"), "Синяя рубашка")


class UserFacingColorTests(unittest.TestCase):
    def test_item_title_and_line_are_russian(self) -> None:
        item = {
            "type": "jeans",
            "primary_color": "blue",
            "formality": "casual",
            "season": "all",
        }
        title = _item_title(item)
        line = _item_line(1, item)
        self.assertEqual(title, "Синие джинсы")
        self.assertIn("Синие джинсы", line)
        blob = f"{title}\n{line}".lower()
        for english in ("blue", "white", "black"):
            self.assertNotIn(english, blob)

    def test_display_name_is_repaired_and_color_is_not_repeated_in_english(self) -> None:
        item = {
            "display_name": "Синий Джинсы",
            "type": "jeans",
            "primary_color": "blue",
            "formality": "casual",
            "season": "all",
        }
        line = _item_line(2, item)
        self.assertIn("Синие джинсы", line)
        self.assertNotIn("blue", line.lower())

    def test_why_text_translates_colors(self) -> None:
        text = _build_why_text(
            {
                "top": {"primary_color": "blue"},
                "bottom": {"primary_color": "white"},
            },
            "casual",
        )
        lowered = text.lower()
        self.assertIn("синий", lowered)
        self.assertIn("белый", lowered)
        self.assertNotIn("blue", lowered)
        self.assertNotIn("white", lowered)
        self.assertNotIn("black", lowered)


class SimilarItemTests(unittest.TestCase):
    def test_second_white_tshirt_with_different_spelling_is_similar(self) -> None:
        existing = {
            "id": 1,
            "category": "top",
            "type": "t-shirt",
            "primary_color": "white",
            "display_name": "Белая футболка",
        }
        candidate = {
            "id": 2,
            "category": "top",
            "type": "футболки",
            "primary_color": "белый",
            "display_name": "белые футболки",
        }
        found = find_similar_item([existing], candidate)
        self.assertEqual(found, existing)


class VisualizeChoiceTests(unittest.TestCase):
    def test_choice_keyboard_visualizes_each_outfit(self) -> None:
        markup = outfit_choice_keyboard(3)
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn("outfit:visualize:1", callbacks)
        self.assertIn("outfit:visualize:2", callbacks)
        self.assertIn("outfit:visualize:3", callbacks)
        self.assertIn("outfit:pick:1", callbacks)
        self.assertIn("outfit:gaps:1", callbacks)
        self.assertNotIn("outfit:buy", callbacks)
        self.assertIn("outfit:change_base", callbacks)

    def test_visualize_payload_comes_from_multi_outfits(self) -> None:
        multi = [
            {"items_payload": {"top": ["a"]}, "image_prompt": "one"},
            {"items_payload": {"top": ["b"]}, "image_prompt": "two"},
            {"items_payload": {"bottom": ["c"]}, "image_prompt": "three"},
        ]
        second = payload_for_multi_visualize(multi, 2)
        self.assertEqual(second, ({"top": ["b"]}, "two"))
        self.assertIsNone(payload_for_multi_visualize(multi, 4))
