"""Кнопка «👗 Образ на манекене» и подписи вещей без служебных Unknown/None."""

import unittest
from unittest.mock import AsyncMock, patch

from bot.keyboards import base_item_select_keyboard, outfit_choice_keyboard, outfit_reaction_keyboard
from bot.routers import outfits
from bot.utils.translate import format_item_with_color, item_label


def _buttons(markup) -> list:
    return [button for row in markup.inline_keyboard for button in row]


class MannequinButtonTests(unittest.TestCase):
    def test_reaction_keyboard_button_renamed_callback_kept(self) -> None:
        buttons = {b.callback_data: b.text for b in _buttons(outfit_reaction_keyboard())}
        self.assertEqual(buttons["outfit:visualize"], "👗 Образ на манекене")
        self.assertFalse(any("Визуализац" in text for text in buttons.values()))

    def test_choice_keyboard_mannequin_buttons(self) -> None:
        buttons = {b.callback_data: b.text for b in _buttons(outfit_choice_keyboard(3))}
        for i in (1, 2, 3):
            self.assertEqual(buttons[f"outfit:visualize:{i}"], f"👗 {i}")
            self.assertIn(f"outfit:pick:{i}", buttons)


class ItemLabelTests(unittest.TestCase):
    def test_unknown_type_falls_back_to_category(self) -> None:
        item = {"type": "unknown", "display_name": None, "primary_color": "unknown", "category": "top"}
        self.assertEqual(item_label(item), "Верх")

    def test_no_name_no_category_is_empty(self) -> None:
        self.assertEqual(item_label({"type": "unknown", "primary_color": "unknown"}), "")
        self.assertEqual(item_label({"type": "None", "display_name": "null"}), "")

    def test_slot_keys_map_to_russian(self) -> None:
        self.assertEqual(item_label({"type": "unknown", "category": "dress"}), "Цельный образ")
        self.assertEqual(item_label({"category": "accessories"}), "Аксессуары")

    def test_real_name_kept(self) -> None:
        item = {"type": "sweater", "display_name": "Свитер в полоску", "primary_color": "unknown"}
        self.assertEqual(item_label(item), "Свитер в полоску")

    def test_format_item_with_color_never_unknown(self) -> None:
        self.assertNotIn("Unknown", format_item_with_color("unknown", "unknown", "unknown"))

    def test_base_select_keyboard_has_no_unknown(self) -> None:
        markup = base_item_select_keyboard(
            [{"id": 1, "type": "unknown", "primary_color": "unknown", "category": "top"}], "casual"
        )
        texts = [b.text for b in _buttons(markup)]
        self.assertIn("👕 Верх", texts)
        self.assertFalse(any("Unknown" in text for text in texts))


class BuyAndHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_buy_outfit_uses_russian_labels(self) -> None:
        callback = AsyncMock()
        callback.data = "outfit:buy"
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={
            "picked_outfit_index": 0,
            "multi_outfits": [{"items_details": {
                "top": {"type": "unknown", "display_name": None, "primary_color": "unknown"},
                "bottom": {"type": "jeans", "display_name": "Синие джинсы", "primary_color": "blue"},
            }}],
        })
        await outfits.buy_outfit(callback, state)
        texts = [call.args[0] for call in callback.message.answer.await_args_list if call.args]
        self.assertIn("🔍 👕 Верх", texts)
        self.assertIn("🔍 👖 Синие джинсы", texts)
        self.assertFalse(any("Unknown" in text or " top" in text for text in texts))

    async def test_history_shows_russian_occasion(self) -> None:
        message = AsyncMock()
        history = [
            {"created_at": "2026-12-06T10:00:00", "occasion": "work_office", "outfit_items": [1, 2, 3]},
            {"created_at": None, "occasion": None, "outfit_items": [1], "liked": True},
        ]
        with patch("bot.storage.get_outfit_history", new=AsyncMock(return_value=history)):
            await outfits.cmd_outfit_history(message)
        text = message.answer.await_args.args[0]
        self.assertIn("1. 06.12.2026 — Рабочий образ, 3 вещи", text)
        self.assertIn("2. Образ, 1 вещь ❤️", text)
        self.assertNotIn("work_office", text)
        self.assertNotIn("?", text)


class ItemsWordTests(unittest.TestCase):
    def test_plural(self) -> None:
        self.assertEqual(
            [outfits._items_word(n) for n in (1, 2, 5, 11, 21, 24)],
            ["1 вещь", "2 вещи", "5 вещей", "11 вещей", "21 вещь", "24 вещи"],
        )


if __name__ == "__main__":
    unittest.main()
