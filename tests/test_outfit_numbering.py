"""Заголовки и кнопки нумеруются по реально показанным образам."""

import unittest
from unittest.mock import AsyncMock, patch

from bot.routers import outfits as outfits_router
from bot.routers.outfits import outfit_choice_hint
from services.outfit_generation_service import OutfitResult


class OutfitHintTests(unittest.TestCase):
    def test_several_outfits_hint_names_the_buttons(self) -> None:
        text = outfit_choice_hint(3)
        self.assertEqual(text, "💾 сохранить · 🧍 на манекене · 🛍 чего не хватает")
        self.assertEqual(outfit_choice_hint(1), text)
        self.assertNotIn("Цифра", text)
        self.assertNotIn("Сохранить", text)


class ShownOutfitNumberTests(unittest.IsolatedAsyncioTestCase):
    async def test_skipped_outfit_does_not_shift_the_numbers(self) -> None:
        shown = [
            OutfitResult(description="Первый", items={"top": ["t1"]}, image_prompt=""),
            OutfitResult(description="Пустой", items={}, image_prompt=""),
            OutfitResult(description="Третий", items={"top": ["t3"]}, image_prompt=""),
        ]

        async def render(**kwargs):
            payload = kwargs["items_payload"]
            if not any(payload.values()):
                return None
            return b"png"

        message = AsyncMock()
        state = AsyncMock()
        with patch.object(outfits_router, "get_or_create_user", new=AsyncMock()), patch.object(
            outfits_router, "can_generate_outfit", new=AsyncMock(return_value=(True, "")),
        ), patch.object(
            outfits_router, "outfit_requirement_messages", return_value=([], None),
        ), patch.object(
            outfits_router.outfit_service, "generate_outfits_around_base", new=AsyncMock(return_value=shown),
        ), patch.object(
            outfits_router.outfit_image_service, "render_outfit_image", new=AsyncMock(side_effect=render),
        ), patch.object(outfits_router, "safe_answer_photo", new=AsyncMock()), patch.object(
            outfits_router, "increment_outfit_count", new=AsyncMock(),
        ), patch.object(outfits_router, "get_user_capsules", new=AsyncMock(return_value=[])):
            await outfits_router._generate_and_show_multi_outfits(
                message, state, "walk", "summer", 1, [], {"id": 1, "category": "top"}, user_id=7,
            )

        texts = [call.args[0] for call in message.answer.await_args_list if call.args]
        self.assertIn("Образ 1/2:", texts)
        self.assertIn("Образ 2/2:", texts)
        self.assertNotIn("Образ 1/3:", texts)
        self.assertNotIn("Образ 3/3:", texts)
        self.assertLess(texts.index("Образ 1/2:"), texts.index("Первый"))
        self.assertLess(texts.index("Образ 2/2:"), texts.index("Третий"))
        self.assertNotIn("Пустой", texts)
        self.assertIn(outfit_choice_hint(2), texts)
        self.assertNotIn("Цифра", texts)

        markup = None
        labels: list[str] = []
        callbacks: list[str] = []
        for call in message.answer.await_args_list:
            candidate = call.kwargs.get("reply_markup")
            if candidate is None:
                continue
            found = [button for row in candidate.inline_keyboard for button in row]
            if any((button.callback_data or "").startswith("outfit:pick:") for button in found):
                markup = candidate
                labels = [button.text for button in found]
                callbacks = [button.callback_data for button in found]
        self.assertIsNotNone(markup)
        self.assertIn("💾 1", labels)
        self.assertIn("💾 2", labels)
        self.assertIn("🧍 1", labels)
        self.assertIn("🛍 2", labels)
        self.assertNotIn("💾 3", labels)
        self.assertIn("outfit:pick:1", callbacks)
        self.assertIn("outfit:pick:2", callbacks)
        self.assertIn("outfit:visualize:1", callbacks)
        self.assertIn("outfit:gaps:2", callbacks)
        self.assertIn("outfit:change_base", callbacks)
        saved = state.update_data.await_args_list[0].kwargs["multi_outfits"]
        self.assertEqual(
            [row["items_payload"] for row in saved],
            [{"top": ["t1"]}, {"top": ["t3"]}],
        )


if __name__ == "__main__":
    unittest.main()
