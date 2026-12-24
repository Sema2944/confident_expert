"""MAX: повод без сезона и авто-раскладка «Положила в …»."""

import unittest
from unittest.mock import AsyncMock, patch

from services.ai_analyze_service import ItemAnalysis


class _Context:
    def __init__(self):
        self.data = {}
        self.state = None

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)

    async def set_state(self, value):
        self.state = value


class MaxNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def test_occasion_starts_outfit_without_season_step(self) -> None:
        from bot_max.handlers.outfits import cb_occasion

        event = AsyncMock()
        event.callback.payload = "occasion:walk"
        event.callback.user.user_id = 5
        event.message.recipient.chat_id = 9
        context = _Context()
        context.data["viewer_gender"] = "unspecified"
        generate = AsyncMock()
        with patch(
            "services.weather_service.detect_season_for_user",
            new=AsyncMock(return_value=("summer", "жарко")),
        ), patch(
            "bot_max.handlers.outfits._generate_outfit",
            new=generate,
        ):
            await cb_occasion(event, context)
        self.assertEqual(context.data["season"], "summer")
        self.assertEqual(context.data["occasion"], "walk")
        text = event.bot.send_message.await_args.kwargs["text"]
        self.assertIn("Подбираю образ", text)
        self.assertNotIn("Какой сезон", text)
        generate.assert_awaited_once()

    async def test_placed_message_uses_default_name(self) -> None:
        from bot_max.handlers.wardrobe import _save_max_item
        from bot_max.keyboards import menu_keyboard

        payloads = []
        keyboard = menu_keyboard()
        for row in keyboard.payload.buttons:
            for button in row:
                payloads.append(button.payload)
        self.assertEqual(
            payloads,
            ["action:outfit", "action:wardrobe", "action:upload", "action:subscribe", "action:invite"],
        )

        analysis = ItemAnalysis(type="shirt", display_name=" ", photo_quality="good")
        with patch(
            "bot_max.handlers.wardrobe.add_item",
            new=AsyncMock(return_value=15),
        ), patch(
            "bot_max.handlers.wardrobe.update_item_metadata",
            new=AsyncMock(),
        ), patch(
            "bot_max.handlers.wardrobe.update_display_name",
            new=AsyncMock(),
        ) as renamed:
            text, markup = await _save_max_item(
                user_id=5,
                category="top",
                analysis=analysis,
                file_token="max:5:photo",
                photo_bytes=b"",
                photo_url="https://example.test/photo",
            )
        self.assertEqual(text, "Положила в Верх: вещь без названия")
        self.assertEqual(renamed.await_args.kwargs["display_name"], "вещь без названия")
        button = markup.payload.buttons[0][0]
        self.assertEqual(button.text, "Не туда")
        self.assertEqual(button.payload, "wmove:15")
