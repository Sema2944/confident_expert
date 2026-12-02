"""Доступ к образу, сброс цены, кнопка пробы и срок подписки."""

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot import storage
from bot.routers.outfits import _generate_and_show_multi_outfits
from bot.routers.payment import club_pay_keyboard
from bot.routers.wardrobe import manual_price_entered
from bot.states import BotStates
from bot.storage import init_storage, save_payment_intent
from bot.utils.translate import format_item_with_color, translate_color, translate_formality, translate_season
from services.subscription_service import (
    apply_payment_once,
    describe_offer,
    extend_subscription,
    get_or_create_user,
)


class LabelTests(unittest.TestCase):
    def test_colors_style_and_season_are_russian(self) -> None:
        self.assertEqual(translate_color("light gray"), "светло-серый")
        self.assertEqual(translate_color("dark gray"), "тёмно-серый")
        self.assertEqual(translate_formality("smart"), "смарт-кэжуал")
        self.assertEqual(translate_formality("smart casual"), "смарт-кэжуал")
        self.assertEqual(translate_season("demi"), "демисезон")

    def test_base_button_does_not_repeat_color(self) -> None:
        label = format_item_with_color("Светло-серые брюки", "light gray", "pants")
        self.assertEqual(label, "Светло-серые брюки")
        self.assertNotIn("light gray", label.lower())


class MultiOutfitActorTests(unittest.IsolatedAsyncioTestCase):
    async def test_paywall_uses_explicit_user_not_bot_message_author(self) -> None:
        message = AsyncMock()
        message.from_user.id = 8275451029
        state = AsyncMock()
        with patch(
            "bot.routers.outfits.can_generate_outfit",
            new=AsyncMock(return_value=(False, "клуб")),
        ) as allowed, patch(
            "bot.routers.outfits.club_paywall",
            new=AsyncMock(return_value=("Клуб", None)),
        ) as paywall, patch(
            "bot.routers.outfits.record_paywall_hit",
            new=AsyncMock(),
        ) as hit, patch(
            "bot.routers.outfits.get_or_create_user",
            new=AsyncMock(),
        ):
            await _generate_and_show_multi_outfits(
                message,
                state,
                "work_office",
                "winter",
                1,
                [],
                {"id": 1},
                user_id=5027679117,
            )
        allowed.assert_awaited_once_with(5027679117)
        hit.assert_awaited_once_with(5027679117)
        paywall.assert_awaited_once_with(5027679117)


class StartResetTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_clears_state(self) -> None:
        from bot.routers.menu import cmd_start

        message = AsyncMock()
        message.from_user.id = 1
        message.from_user.username = None
        message.bot = AsyncMock()
        state = AsyncMock()
        with patch(
            "services.subscription_service.get_or_create_user",
            new=AsyncMock(return_value={"outfit_requests_count": 0}),
        ), patch(
            "bot.storage.is_first_start",
            new=AsyncMock(return_value=False),
        ), patch(
            "bot.routers.menu.get_user_location",
            new=AsyncMock(return_value=("Москва", None, None)),
        ), patch(
            "bot.routers.menu.get_items",
            new=AsyncMock(return_value=[]),
        ):
            await cmd_start(message, state)
        state.clear.assert_awaited()


class PricePromptTests(unittest.IsolatedAsyncioTestCase):
    async def test_menu_and_category_leave_price_prompt(self) -> None:
        for text in ("🏠 Меню", "/start", "👕 Верх"):
            message = AsyncMock()
            message.text = text
            state = AsyncMock()
            await manual_price_entered(message, state)
            state.set_state.assert_awaited_with(BotStates.menu)
            answer = message.answer.await_args.args[0]
            self.assertNotIn("Введите число", answer)
            self.assertIn("меню", answer.lower())


class SubscriptionTermTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        self.assertFalse(storage._USE_PG)
        await init_storage()

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    async def test_trial_for_plain_user_is_three_days_and_stacks_on_future_term(self) -> None:
        await get_or_create_user(610)
        await save_payment_intent(
            payment_id="trial-610",
            user_id=610,
            amount_rub=1,
            kind="trial",
            days=3,
        )
        started = datetime.now()
        await apply_payment_once("trial-610")
        user = await get_or_create_user(610)
        until = datetime.fromisoformat(str(user["subscription_until"])).replace(tzinfo=None)
        delta = until - started.replace(tzinfo=None)
        self.assertGreaterEqual(delta, timedelta(days=3) - timedelta(seconds=5))
        self.assertLess(delta, timedelta(days=3, minutes=2))

        await extend_subscription(610, 3)
        extended = datetime.fromisoformat(
            str((await get_or_create_user(610))["subscription_until"])
        ).replace(tzinfo=None)
        stacked = extended - until
        self.assertGreaterEqual(stacked, timedelta(days=3) - timedelta(seconds=5))
        self.assertLess(stacked, timedelta(days=3, minutes=2))

    async def test_paid_trial_hides_trial_button(self) -> None:
        await get_or_create_user(611)
        await save_payment_intent(
            payment_id="trial-611",
            user_id=611,
            amount_rub=1,
            kind="trial",
            days=3,
        )
        await apply_payment_once("trial-611")
        offer = await describe_offer(611)
        self.assertFalse(offer["trial_available"])

        async with storage._connect() as db:
            await db.execute(
                "UPDATE user_profiles SET subscription_status = ?, subscription_until = ? WHERE user_id = ?",
                ("inactive", "2000-01-01T00:00:00", 611),
            )
            await db.commit()

        expired = await describe_offer(611)
        self.assertFalse(expired["active"])
        self.assertFalse(expired["trial_available"])
        buttons = [
            button
            for row in club_pay_keyboard(expired).inline_keyboard
            for button in row
        ]
        self.assertFalse(any(button.callback_data == "pay:trial" for button in buttons))
        self.assertTrue(any(button.callback_data == "pay:subscribe" for button in buttons))
