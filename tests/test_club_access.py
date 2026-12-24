"""Ссылка в закрытый клуб: Telegram и MAX, идемпотентность, выключатели, ошибки, автоудаление."""

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from bot.storage import (
    _connect,
    _ph,
    claim_club_invite,
    get_club_invite,
    save_payment_intent,
    set_club_invite_status,
)
from bot_max.notify import set_max_bot
from config.settings import settings
from services.club_access import (
    LATER_TEXT,
    deliver_club_access,
    deliver_manual_club_link,
    review_expired_members,
)
from services.subscription_service import apply_payment_once, get_or_create_user, subscription_is_active
from tests.test_funnel_source import TempStorageMixin

TG_LINK = "https://t.me/+fake-test-invite"
MAX_LINK = "https://max.example/fake-test-invite"
CHAT_ID = "-1001234567890"


def _tg_bot():
    bot = AsyncMock()
    bot.create_chat_invite_link = AsyncMock(return_value=SimpleNamespace(invite_link=TG_LINK))
    return bot


def _remote(payment_id: str, amount: str = "990.00", user_id: int = 77) -> dict:
    return {"id": payment_id, "status": "succeeded", "amount": amount, "currency": "RUB", "user_id": str(user_id)}


class ClubAccessBase(TempStorageMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self._patches = [
            patch.object(settings, "club_access_enabled", True),
            patch.object(settings, "club_tg_chat_id", CHAT_ID),
            patch.object(settings, "club_max_invite_url", MAX_LINK),
            patch.object(settings, "club_link_for_trial", False),
            patch.object(settings, "club_autokick_enabled", False),
            patch.object(settings, "admin_id", 0),
        ]
        for item in self._patches:
            item.start()

    async def asyncTearDown(self) -> None:
        for item in reversed(self._patches):
            item.stop()
        set_max_bot(None)
        await super().asyncTearDown()

    async def _paid(self, payment_id: str, *, user_id: int = 77, kind: str = "regular",
                    platform: str = "telegram", amount: int = 990, days: int = 30) -> None:
        await save_payment_intent(
            payment_id=payment_id, user_id=user_id, amount_rub=amount, kind=kind, days=days, platform=platform,
        )
        self.assertTrue(await apply_payment_once(payment_id))

    def _sent_to(self, bot, user_id: int) -> list:
        return [call for call in bot.send_message.await_args_list if call.args and call.args[0] == user_id]


class TelegramLinkTests(ClubAccessBase):
    async def test_personal_one_time_link_and_no_link_in_logs(self) -> None:
        await self._paid("pay-tg-0001")
        bot = _tg_bot()
        with self.assertLogs(level="DEBUG") as logs:
            status = await deliver_club_access("pay-tg-0001", tg_bot=bot)
        self.assertEqual(status, "issued")
        kwargs = bot.create_chat_invite_link.await_args.kwargs
        self.assertEqual(kwargs["chat_id"], int(CHAT_ID))
        self.assertEqual(kwargs["member_limit"], 1)
        self.assertEqual(kwargs["name"], "pay-pay-tg-0")
        ttl = kwargs["expire_date"] - datetime.now(timezone.utc)
        self.assertTrue(timedelta(hours=23) < ttl <= timedelta(hours=24))
        call = self._sent_to(bot, 77)[-1]
        button = call.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual((button.text, button.url), ("Войти в клуб", TG_LINK))
        self.assertNotIn(TG_LINK, "\n".join(logs.output))
        self.assertEqual((await get_club_invite("pay-tg-0001"))["status"], "issued")

    async def test_payment_without_platform_goes_to_telegram(self) -> None:
        async with _connect() as db:
            await db.execute(
                f"INSERT INTO payment_records (payment_id, user_id, amount_rub, kind, days, status, created_at) "
                f"VALUES ({_ph(1)}, 77, 990, 'regular', 30, 'pending', {_ph(2)})",
                ("pay-null", datetime.now(timezone.utc).isoformat()),
            )
            await db.commit()
        await get_or_create_user(77)
        await apply_payment_once("pay-null")
        bot = _tg_bot()
        max_bot = AsyncMock()
        set_max_bot(max_bot)
        self.assertEqual(await deliver_club_access("pay-null", tg_bot=bot), "issued")
        bot.create_chat_invite_link.assert_awaited_once()
        max_bot.send_message.assert_not_awaited()

    async def test_disabled_issues_nothing(self) -> None:
        await self._paid("pay-off")
        bot = _tg_bot()
        with patch.object(settings, "club_access_enabled", False):
            self.assertEqual(await deliver_club_access("pay-off", tg_bot=bot), "disabled")
        bot.create_chat_invite_link.assert_not_awaited()
        bot.send_message.assert_not_awaited()
        self.assertIsNone(await get_club_invite("pay-off"))

    async def test_empty_chat_id_tells_user_and_admin(self) -> None:
        await self._paid("pay-nochat")
        bot = _tg_bot()
        with patch.object(settings, "club_tg_chat_id", None), patch.object(settings, "admin_id", 999):
            status = await deliver_club_access("pay-nochat", tg_bot=bot)
        self.assertEqual(status, "failed")
        bot.create_chat_invite_link.assert_not_awaited()
        self.assertEqual(self._sent_to(bot, 77)[-1].args[1], LATER_TEXT)
        admin_text = self._sent_to(bot, 999)[-1].args[1]
        self.assertIn("Не удалось выдать ссылку в клуб", admin_text)
        self.assertIn("pay-nochat", admin_text)
        self.assertTrue(subscription_is_active(await get_or_create_user(77)))
        self.assertEqual((await get_club_invite("pay-nochat"))["status"], "failed")

    async def test_telegram_error_does_not_raise(self) -> None:
        await self._paid("pay-err")
        bot = _tg_bot()
        bot.create_chat_invite_link.side_effect = RuntimeError("Bad Request: chat not found secret-detail")
        with patch.object(settings, "admin_id", 999):
            status = await deliver_club_access("pay-err", tg_bot=bot)
        self.assertEqual(status, "failed")
        admin_text = self._sent_to(bot, 999)[-1].args[1]
        self.assertIn("RuntimeError", admin_text)
        self.assertNotIn("secret-detail", admin_text)
        self.assertEqual(self._sent_to(bot, 77)[-1].args[1], LATER_TEXT)
        self.assertTrue(subscription_is_active(await get_or_create_user(77)))

    async def test_trial_needs_flag(self) -> None:
        await self._paid("pay-trial", kind="trial", amount=1, days=3)
        bot = _tg_bot()
        self.assertEqual(await deliver_club_access("pay-trial", tg_bot=bot), "trial")
        bot.create_chat_invite_link.assert_not_awaited()
        with patch.object(settings, "club_link_for_trial", True):
            self.assertEqual(await deliver_club_access("pay-trial", tg_bot=bot), "issued")
        bot.create_chat_invite_link.assert_awaited_once()

    async def test_pending_payment_gets_nothing(self) -> None:
        await save_payment_intent(payment_id="pay-pend", user_id=77, amount_rub=990, kind="regular", days=30)
        self.assertEqual(await deliver_club_access("pay-pend", tg_bot=_tg_bot()), "skipped")


class MaxLinkTests(ClubAccessBase):
    async def test_max_payment_goes_to_max(self) -> None:
        await self._paid("pay-max-1", platform="max")
        bot = _tg_bot()
        max_bot = AsyncMock()
        set_max_bot(max_bot)
        self.assertEqual(await deliver_club_access("pay-max-1", tg_bot=bot), "issued")
        kwargs = max_bot.send_message.await_args.kwargs
        self.assertEqual(kwargs["user_id"], 77)
        button = kwargs["attachments"][0].payload.buttons[0][0]
        self.assertEqual((button.text, button.url), ("Войти в клуб", MAX_LINK))
        bot.send_message.assert_not_awaited()
        bot.create_chat_invite_link.assert_not_awaited()

    async def test_max_bot_not_running(self) -> None:
        await self._paid("pay-max-2", platform="max")
        bot = _tg_bot()
        with patch.object(settings, "admin_id", 999):
            self.assertEqual(await deliver_club_access("pay-max-2", tg_bot=bot), "failed")
        self.assertIn("MAX-бот не запущен", self._sent_to(bot, 999)[-1].args[1])
        self.assertEqual(self._sent_to(bot, 77), [])

    async def test_empty_max_url(self) -> None:
        await self._paid("pay-max-3", platform="max")
        max_bot = AsyncMock()
        set_max_bot(max_bot)
        with patch.object(settings, "club_max_invite_url", None), patch.object(settings, "admin_id", 999):
            bot = _tg_bot()
            self.assertEqual(await deliver_club_access("pay-max-3", tg_bot=bot), "failed")
        self.assertEqual(max_bot.send_message.await_args.kwargs["text"], LATER_TEXT)
        self.assertIn("CLUB_MAX_INVITE_URL", self._sent_to(bot, 999)[-1].args[1])


class OnePaymentOneLinkTests(ClubAccessBase):
    async def test_webhook_button_and_scheduler_issue_once(self) -> None:
        from bot.routers.payment import pay_check
        from bot.scheduler import _reconcile_pending_payments
        from bot.webhook_main import yookassa_webhook_response

        await get_or_create_user(77)
        await save_payment_intent(payment_id="pay-idem", user_id=77, amount_rub=990, kind="regular", days=30)
        bot = _tg_bot()

        body = {"event": "payment.succeeded", "object": {"id": "pay-idem"}}
        status, text = await yookassa_webhook_response(
            bot, body, "185.71.76.5", fetch_payment=lambda pid: _remote(pid),
        )
        self.assertEqual((status, text), (200, "OK"))

        callback = MagicMock()
        callback.answer = AsyncMock()
        callback.from_user.id = 77
        callback.message = AsyncMock()
        callback.bot = bot
        with patch(
            "bot.routers.payment.check_latest_user_payment",
            new=AsyncMock(return_value={"outcome": "already_active", "payment_id": "pay-idem",
                                        "user_id": 77, "days": 30, "platform": "telegram"}),
        ):
            await pay_check(callback)

        with patch(
            "services.payment_service.reconcile_recent_pending_payments",
            new=AsyncMock(return_value=[{"outcome": "activated", "payment_id": "pay-idem",
                                         "user_id": 77, "days": 30, "platform": "telegram"}]),
        ):
            await _reconcile_pending_payments(bot)

        self.assertEqual(bot.create_chat_invite_link.await_count, 1)

    async def test_webhook_answers_200_when_link_delivery_crashes(self) -> None:
        from bot.webhook_main import yookassa_webhook_response

        await get_or_create_user(77)
        await save_payment_intent(payment_id="pay-crash", user_id=77, amount_rub=990, kind="regular", days=30)
        bot = _tg_bot()
        bot.send_message.side_effect = RuntimeError("telegram down")
        with patch("services.club_access.deliver_club_access", new=AsyncMock(side_effect=RuntimeError("boom"))):
            status, _text = await yookassa_webhook_response(
                bot,
                {"event": "payment.succeeded", "object": {"id": "pay-crash"}},
                "185.71.76.5",
                fetch_payment=lambda pid: _remote(pid),
            )
        self.assertEqual(status, 200)
        self.assertTrue(subscription_is_active(await get_or_create_user(77)))

    async def test_webhook_confirms_max_payment_in_max(self) -> None:
        from bot.webhook_main import yookassa_webhook_response

        await get_or_create_user(77)
        await save_payment_intent(
            payment_id="pay-mx", user_id=77, amount_rub=990, kind="regular", days=30, platform="max",
        )
        bot = _tg_bot()
        max_bot = AsyncMock()
        set_max_bot(max_bot)
        with patch.object(settings, "club_access_enabled", False):
            status, _ = await yookassa_webhook_response(
                bot,
                {"event": "payment.succeeded", "object": {"id": "pay-mx"}},
                "185.71.76.5",
                fetch_payment=lambda pid: _remote(pid),
            )
        self.assertEqual(status, 200)
        texts = [call.kwargs["text"] for call in max_bot.send_message.await_args_list]
        self.assertTrue(any("Клуб включён" in text for text in texts))
        self.assertEqual(self._sent_to(bot, 77), [])

    async def test_webhook_confirms_telegram_payment_in_telegram(self) -> None:
        from bot.webhook_main import yookassa_webhook_response

        await get_or_create_user(77)
        await save_payment_intent(payment_id="pay-tgc", user_id=77, amount_rub=990, kind="regular", days=30)
        bot = _tg_bot()
        max_bot = AsyncMock()
        set_max_bot(max_bot)
        with patch.object(settings, "club_access_enabled", False):
            await yookassa_webhook_response(
                bot,
                {"event": "payment.succeeded", "object": {"id": "pay-tgc"}},
                "185.71.76.5",
                fetch_payment=lambda pid: _remote(pid),
            )
        self.assertIn("Клуб включён", self._sent_to(bot, 77)[0].args[1])
        max_bot.send_message.assert_not_awaited()
        bot.create_chat_invite_link.assert_not_awaited()

    async def test_scheduler_confirms_max_payment_in_max(self) -> None:
        from bot.scheduler import _reconcile_pending_payments

        bot = _tg_bot()
        max_bot = AsyncMock()
        set_max_bot(max_bot)
        with patch.object(settings, "club_access_enabled", False), patch(
            "services.payment_service.reconcile_recent_pending_payments",
            new=AsyncMock(return_value=[{"outcome": "activated", "payment_id": "p", "user_id": 77,
                                         "days": 30, "platform": "max"}]),
        ):
            await _reconcile_pending_payments(bot)
        self.assertEqual(max_bot.send_message.await_args.kwargs["user_id"], 77)
        bot.send_message.assert_not_awaited()


class ManualLinkTests(ClubAccessBase):
    async def test_active_member_gets_up_to_three_links_a_day(self) -> None:
        await self._paid("pay-man")
        bot = _tg_bot()
        for _ in range(3):
            self.assertEqual(await deliver_manual_club_link(77, "telegram", tg_bot=bot), "issued")
        self.assertEqual(await deliver_manual_club_link(77, "telegram", tg_bot=bot), "limit")
        self.assertEqual(bot.create_chat_invite_link.await_count, 3)
        self.assertEqual((await get_club_invite("pay-man#1"))["status"], "manual")

    async def test_inactive_member_gets_nothing(self) -> None:
        await get_or_create_user(78)
        bot = _tg_bot()
        self.assertEqual(await deliver_manual_club_link(78, "telegram", tg_bot=bot), "inactive")
        bot.create_chat_invite_link.assert_not_awaited()

    async def test_button_shown_only_when_enabled_and_active(self) -> None:
        from bot.routers.payment import subscription_info

        await self._paid("pay-btn")
        message = AsyncMock()
        message.from_user = SimpleNamespace(id=77, username="u")
        await subscription_info(message)
        data = [b.callback_data for row in message.answer.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertIn("club:link", data)
        with patch.object(settings, "club_access_enabled", False):
            await subscription_info(message)
        data = [b.callback_data for row in message.answer.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
        self.assertNotIn("club:link", data)


class ExpiredMembersTests(ClubAccessBase):
    async def _member(self, user_id: int, platform: str, *, expired: bool) -> None:
        await get_or_create_user(user_id)
        until = datetime.now() + (timedelta(days=-1) if expired else timedelta(days=10))
        async with _connect() as db:
            await db.execute(
                f"UPDATE user_profiles SET subscription_status = 'active', subscription_until = {_ph(1)} "
                f"WHERE user_id = {_ph(2)}",
                (until.isoformat(), user_id),
            )
            await db.commit()
        key = f"pay-{platform}-{user_id}"
        await claim_club_invite(key, user_id, platform)
        await set_club_invite_status(key, "issued")

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self._member(77, "telegram", expired=True)
        await self._member(78, "max", expired=True)
        await self._member(79, "telegram", expired=False)
        await self._member(999, "telegram", expired=True)
        await get_or_create_user(80)

    async def test_flag_off_only_lists_for_admin(self) -> None:
        bot = _tg_bot()
        max_bot = AsyncMock()
        set_max_bot(max_bot)
        with patch.object(settings, "admin_id", 999):
            result = await review_expired_members(bot)
        self.assertEqual(result["expired"], [(77, "telegram"), (78, "max")])
        self.assertEqual(result["removed"], [])
        bot.ban_chat_member.assert_not_awaited()
        max_bot.kick_chat_member.assert_not_awaited()
        text = self._sent_to(bot, 999)[-1].args[1]
        self.assertIn("77 (telegram)", text)
        self.assertIn("CLUB_AUTOKICK_ENABLED=false", text)

    async def test_flag_on_removes_expired_but_never_admin(self) -> None:
        bot = _tg_bot()
        max_bot = AsyncMock()
        set_max_bot(max_bot)
        with patch.object(settings, "admin_id", 999), \
                patch.object(settings, "club_autokick_enabled", True), \
                patch.object(settings, "club_max_chat_id", "555"):
            result = await review_expired_members(bot)
            again = await review_expired_members(bot)
        self.assertEqual(result["removed"], [(77, "telegram"), (78, "max")])
        bot.ban_chat_member.assert_awaited_once_with(chat_id=int(CHAT_ID), user_id=77)
        bot.unban_chat_member.assert_awaited_once_with(chat_id=int(CHAT_ID), user_id=77, only_if_banned=True)
        max_bot.kick_chat_member.assert_awaited_once_with(chat_id=555, user_id=78)
        banned = [call.kwargs["user_id"] for call in bot.ban_chat_member.await_args_list]
        self.assertNotIn(999, banned)
        self.assertNotIn(79, banned)
        self.assertEqual(again["expired"], [])


if __name__ == "__main__":
    unittest.main()
