"""«Другой вариант» тратит бесплатный образ так же, как новый подбор."""

import unittest
from unittest.mock import AsyncMock, patch

from bot.routers.outfits import reroll_outfit
from bot_max.handlers import outfits as max_outfits
from services.outfit_generation_service import OutfitResult


def _callback():
    callback = AsyncMock()
    callback.data = "outfit:reroll"
    callback.from_user.id = 7
    callback.message = AsyncMock()
    return callback


def _state():
    state = AsyncMock()
    state.get_data = AsyncMock(return_value={
        "last_outfit_items_payload": {"top": ["old"]},
        "last_occasion_code": "walk",
        "last_season": "summer",
        "viewer_gender": "unspecified",
    })
    return state


class TelegramRerollLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_reroll_checks_limit_and_increments_after_show(self) -> None:
        callback = _callback()
        outfit = OutfitResult(description="Новый", items={"top": ["new"]}, image_prompt="", why="Спокойно")
        increment = AsyncMock()
        with patch("bot.routers.outfits.can_generate_outfit", new=AsyncMock(return_value=(True, ""))), patch(
            "bot.routers.outfits.log_outfit_feedback", new=AsyncMock(),
        ), patch(
            "bot.routers.outfits._log_outfit_event", new=AsyncMock(),
        ), patch(
            "bot.routers.outfits.get_items", new=AsyncMock(return_value=[{"id": 1, "telegram_file_id": "new", "category": "top"}]),
        ), patch(
            "bot.routers.outfits.outfit_service.generate_outfits", new=AsyncMock(return_value=[outfit]),
        ), patch(
            "bot.routers.outfits.outfit_image_service.render_outfit_image", new=AsyncMock(return_value=b"png"),
        ), patch(
            "bot.routers.outfits.safe_answer_photo", new=AsyncMock(),
        ), patch(
            "bot.routers.outfits.increment_outfit_count", new=increment,
        ):
            await reroll_outfit(callback, _state())
        increment.assert_awaited_once_with(7)
        texts = [call.args[0] for call in callback.message.answer.await_args_list if call.args]
        self.assertTrue(any("альтернатив" in text.lower() for text in texts))


class TelegramRerollDeniedTextTests(unittest.IsolatedAsyncioTestCase):
    async def test_denied_reroll_uses_the_same_paywall_text(self) -> None:
        callback = _callback()
        with patch("bot.routers.outfits.can_generate_outfit", new=AsyncMock(return_value=(False, "Лимит образов"))), patch(
            "bot.routers.outfits.record_paywall_hit", new=AsyncMock(),
        ), patch(
            "bot.routers.outfits.club_paywall", new=AsyncMock(return_value=("Лимит образов", None)),
        ), patch(
            "bot.routers.outfits.log_outfit_feedback", new=AsyncMock(),
        ), patch(
            "bot.routers.outfits.outfit_service.generate_outfits", new=AsyncMock(),
        ) as generate:
            await reroll_outfit(callback, _state())
        generate.assert_not_awaited()
        texts = [call.args[0] for call in callback.message.answer.await_args_list if call.args]
        self.assertIn("Лимит образов", texts)


class MaxRerollLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_max_reroll_does_not_generate_when_limit_is_spent(self) -> None:
        event = AsyncMock()
        event.callback.user.user_id = 5
        event.message.recipient.chat_id = 9
        event.answer = AsyncMock()
        context = AsyncMock()
        context.get_data = AsyncMock(return_value={
            "last_occasion": "walk",
            "last_season": "summer",
            "last_outfit_items": {},
            "viewer_gender": "unspecified",
        })
        generate = AsyncMock()
        with patch("bot_max.handlers.outfits.can_generate_outfit", new=AsyncMock(return_value=(False, "Лимит образов"))), patch(
            "bot_max.handlers.outfits._generate_outfit", new=generate,
        ):
            await max_outfits.cb_reroll(event, context)
        generate.assert_not_awaited()
        self.assertEqual(event.bot.send_message.await_args.kwargs["text"], "Лимит образов")

    async def test_max_reroll_generates_when_allowed(self) -> None:
        event = AsyncMock()
        event.callback.user.user_id = 5
        event.message.recipient.chat_id = 9
        event.answer = AsyncMock()
        context = AsyncMock()
        context.get_data = AsyncMock(return_value={
            "last_occasion": "walk",
            "last_season": "summer",
            "last_outfit_items": {"top": ["a"]},
            "viewer_gender": "unspecified",
        })
        generate = AsyncMock()
        with patch("bot_max.handlers.outfits.can_generate_outfit", new=AsyncMock(return_value=(True, ""))), patch(
            "bot_max.handlers.outfits.log_outfit_feedback", new=AsyncMock(),
        ), patch(
            "bot_max.handlers.outfits._generate_outfit", new=generate,
        ):
            await max_outfits.cb_reroll(event, context)
        generate.assert_awaited_once()
