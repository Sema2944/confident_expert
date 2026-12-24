"""«Пригласи подругу»: код, разбор ref_<код>, счётчики, ссылки в Telegram и MAX."""

import re
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from bot.storage import (
    get_attribution,
    get_or_create_referral_code,
    get_referral_stats,
    save_payment_intent,
)
from bot_max.notify import set_max_bot
from config.settings import settings
from services.funnel_service import record_first_touch
from services.subscription_service import apply_payment_once
from tests.test_funnel_source import TempStorageMixin


class ReferralCodeTests(TempStorageMixin, unittest.IsolatedAsyncioTestCase):
    async def test_code_is_created_once(self) -> None:
        first = await get_or_create_referral_code(1, "telegram")
        again = await get_or_create_referral_code(1, "telegram")
        self.assertEqual(first, again)
        self.assertRegex(first, r"^[a-z0-9]{8}$")
        self.assertNotEqual(first, "1")

    async def test_codes_are_unique(self) -> None:
        codes = {await get_or_create_referral_code(user_id, "telegram") for user_id in range(1, 31)}
        self.assertEqual(len(codes), 30)

    async def test_same_number_different_platform_has_own_code(self) -> None:
        tg = await get_or_create_referral_code(5, "telegram")
        mx = await get_or_create_referral_code(5, "max")
        self.assertNotEqual(tg, mx)


class ReferralStartTests(TempStorageMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.code = await get_or_create_referral_code(100, "telegram")

    async def test_referrer_is_recorded(self) -> None:
        result = await record_first_touch(200, "telegram", f"ref_{self.code}", is_new_user=True)
        self.assertTrue(result["created"])
        row = await get_attribution(200, "telegram")
        self.assertEqual((row["source"], row["referrer_user_id"]), ("referral", 100))

    async def test_self_referral_is_ignored(self) -> None:
        await record_first_touch(100, "telegram", f"ref_{self.code}", is_new_user=True)
        row = await get_attribution(100, "telegram")
        self.assertEqual(row["source"], "unknown")
        self.assertIsNone(row["referrer_user_id"])

    async def test_unknown_code_is_plain_start(self) -> None:
        await record_first_touch(201, "telegram", "ref_zzzzzzzz", is_new_user=True)
        row = await get_attribution(201, "telegram")
        self.assertEqual(row["source"], "unknown")
        self.assertIsNone(row["referrer_user_id"])

    async def test_first_referrer_is_kept(self) -> None:
        other = await get_or_create_referral_code(101, "telegram")
        await record_first_touch(202, "telegram", f"ref_{self.code}", is_new_user=True)
        second = await record_first_touch(202, "telegram", f"ref_{other}", is_new_user=True)
        self.assertFalse(second["created"])
        self.assertEqual((await get_attribution(202, "telegram"))["referrer_user_id"], 100)

    async def test_other_platform_is_not_counted(self) -> None:
        await record_first_touch(203, "max", f"ref_{self.code}", is_new_user=True)
        row = await get_attribution(203, "max")
        self.assertEqual(row["source"], "unknown")
        self.assertIsNone(row["referrer_user_id"])
        self.assertEqual((await get_referral_stats(100, "telegram"))["invited"], 0)

    async def test_counts_paid_club_not_trial(self) -> None:
        await record_first_touch(210, "telegram", f"ref_{self.code}", is_new_user=True)
        await record_first_touch(211, "telegram", f"ref_{self.code}", is_new_user=True)
        self.assertEqual(await get_referral_stats(100, "telegram"), {"invited": 2, "paid": 0})

        await save_payment_intent(payment_id="t210", user_id=210, amount_rub=1, kind="trial", days=3)
        await apply_payment_once("t210")
        self.assertEqual(await get_referral_stats(100, "telegram"), {"invited": 2, "paid": 0})

        await save_payment_intent(payment_id="r211", user_id=211, amount_rub=690, kind="intro", days=30)
        await apply_payment_once("r211")
        await save_payment_intent(payment_id="r211b", user_id=211, amount_rub=690, kind="intro", days=30)
        await apply_payment_once("r211b")
        self.assertEqual(await get_referral_stats(100, "telegram"), {"invited": 2, "paid": 1})


class InviteScreenTests(TempStorageMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self) -> None:
        set_max_bot(None)
        await super().asyncTearDown()

    async def test_telegram_invite_command(self) -> None:
        from bot.routers.menu import cmd_invite

        message = AsyncMock()
        message.from_user = SimpleNamespace(id=300, username="u")
        await cmd_invite(message)
        text = message.answer.await_args.args[0]
        code = await get_or_create_referral_code(300, "telegram")
        self.assertIn(f"https://t.me/{settings.bot_username}?start=ref_{code}", text)
        self.assertIn("Пришло по твоей ссылке: 0", text)
        self.assertIn("Из них оплатили клуб: 0", text)

    async def test_telegram_main_menu_button_opens_invite(self) -> None:
        from bot.navigation import INVITE_MENU_TEXT
        from bot.routers.menu import main_menu_button
        from tests.test_funnel_source import _State

        message = AsyncMock()
        message.from_user = SimpleNamespace(id=302, username="u")
        message.text = INVITE_MENU_TEXT
        await main_menu_button(message, _State())
        text = message.answer.await_args.args[0]
        self.assertIn(f"https://t.me/{settings.bot_username}?start=ref_", text)

    async def test_telegram_invite_button_on_subscription_screen(self) -> None:
        from bot.routers.payment import subscription_info

        message = AsyncMock()
        message.from_user = SimpleNamespace(id=301, username="u")
        await subscription_info(message)
        markup = message.answer.await_args.kwargs["reply_markup"]
        data = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn("invite:show", data)
        self.assertNotIn("club:link", data)

    async def test_max_invite_button(self) -> None:
        from bot_max.handlers.menu import cb_invite

        event = MagicMock()
        event.answer = AsyncMock()
        event.callback.user.user_id = 400
        event.message.recipient.chat_id = 9
        event.bot.send_message = AsyncMock()
        with patch.object(settings, "max_bot_username", "shkaf_max_bot"):
            await cb_invite(event, None)
        text = event.bot.send_message.await_args.kwargs["text"]
        code = await get_or_create_referral_code(400, "max")
        self.assertIn(f"https://max.ru/shkaf_max_bot?start=ref_{code}", text)
        self.assertTrue(re.fullmatch(r"[a-z0-9]{8}", code))

    async def test_max_invite_uses_get_me_name_when_setting_is_empty(self) -> None:
        from services.funnel_service import invite_screen

        set_max_bot(AsyncMock(), "from_get_me_bot")
        with patch.object(settings, "max_bot_username", None):
            text, link = await invite_screen(401, "max")
        self.assertTrue(link.startswith("https://max.ru/from_get_me_bot?start=ref_"))

    async def test_max_invite_without_any_name(self) -> None:
        from services.funnel_service import invite_screen

        with patch.object(settings, "max_bot_username", None):
            text, link = await invite_screen(402, "max")
        self.assertIsNone(link)
        self.assertIn("появится", text)


if __name__ == "__main__":
    unittest.main()
