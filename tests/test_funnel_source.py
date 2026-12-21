"""Метка источника: разбор payload, первое касание, платформы, миграция, отчёт админу."""

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.filters import CommandObject

from bot import storage
from bot.storage import (
    _connect,
    _ph,
    get_attribution,
    get_payment_record,
    get_stats_for_daily_report,
    init_storage,
    save_attribution,
    save_payment_intent,
)
from config.settings import settings
from services.funnel_service import parse_start_payload, record_first_touch, start_args_from_text


class _State:
    def __init__(self):
        self.data = {}
        self.state = None

    async def clear(self):
        self.data = {}

    async def set_state(self, value):
        self.state = value

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)


class TempStorageMixin:
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        self.assertFalse(storage._USE_PG)
        await init_storage()

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()


class ParsePayloadTests(unittest.TestCase):
    def test_valid_payloads(self) -> None:
        for raw in ("vk_group", "vk_post1", "ad_zhensh", "VK_Group", "tg-channel"):
            parsed = parse_start_payload(raw)
            self.assertEqual(parsed.source, raw.lower())
            self.assertEqual(parsed.payload, raw.lower())
            self.assertIsNone(parsed.referral_code)

    def test_invalid_payloads_are_unknown(self) -> None:
        for raw in ("x" * 65, "vk group", "vk;drop", "вк_группа", "ref_"):
            parsed = parse_start_payload(raw)
            self.assertEqual(parsed.source, "unknown", raw)
            self.assertIsNone(parsed.payload)

    def test_empty_is_direct(self) -> None:
        for raw in (None, "", "   "):
            parsed = parse_start_payload(raw)
            self.assertEqual(parsed.source, "direct")
            self.assertIsNone(parsed.payload)

    def test_referral_prefix(self) -> None:
        parsed = parse_start_payload("ref_ab12cd34")
        self.assertEqual(parsed.source, "referral")
        self.assertEqual(parsed.referral_code, "ab12cd34")

    def test_max_start_text(self) -> None:
        self.assertEqual(start_args_from_text("/start vk_group"), "vk_group")
        self.assertIsNone(start_args_from_text("/start"))
        self.assertIsNone(start_args_from_text("привет"))


class FirstTouchTests(TempStorageMixin, unittest.IsolatedAsyncioTestCase):
    async def test_second_start_does_not_overwrite(self) -> None:
        first = await record_first_touch(10, "telegram", "vk_group", is_new_user=True)
        self.assertTrue(first["created"])
        second = await record_first_touch(10, "telegram", "tg_channel", is_new_user=True)
        self.assertFalse(second["created"])
        row = await get_attribution(10, "telegram")
        self.assertEqual(row["source"], "vk_group")
        self.assertEqual(row["payload"], "vk_group")

    async def test_old_user_gets_no_record(self) -> None:
        result = await record_first_touch(11, "telegram", "vk_group", is_new_user=False)
        self.assertFalse(result["created"])
        self.assertIsNone(await get_attribution(11, "telegram"))

    async def test_same_number_on_two_platforms(self) -> None:
        self.assertTrue(await save_attribution(5, "telegram", "vk_group", "vk_group"))
        self.assertTrue(await save_attribution(5, "max", "max_channel", "max_channel"))
        self.assertEqual((await get_attribution(5, "telegram"))["source"], "vk_group")
        self.assertEqual((await get_attribution(5, "max"))["source"], "max_channel")

    async def _tg_start(self, user_id: int, args: str | None):
        from bot.routers.menu import cmd_start

        message = AsyncMock()
        message.from_user = SimpleNamespace(id=user_id, username="u")
        command = CommandObject(prefix="/", command="start", args=args) if args is not None else None
        await cmd_start(message, _State(), command=command)
        return message

    async def test_telegram_start_saves_source(self) -> None:
        await self._tg_start(501, "vk_group")
        row = await get_attribution(501, "telegram")
        self.assertEqual((row["user_id"], row["platform"], row["source"]), (501, "telegram", "vk_group"))
        self.assertIsNone(await get_attribution(501, "max"))

    async def test_telegram_start_without_args_is_direct(self) -> None:
        message = await self._tg_start(502, None)
        self.assertEqual((await get_attribution(502, "telegram"))["source"], "direct")
        message.answer.assert_awaited()

    async def test_admin_new_user_notice_has_source(self) -> None:
        with patch.object(settings, "admin_id", 999), \
                patch("bot.storage.is_first_start", new=AsyncMock(return_value=True)), \
                patch("services.admin_notify_service.AdminNotifyService.notify", new=AsyncMock()) as notify:
            await self._tg_start(503, "ad_zhensh")
        self.assertIn("источник: ad_zhensh", notify.await_args.args[1])

    async def test_max_bot_started_saves_source(self) -> None:
        from bot_max.handlers.menu import on_bot_started

        event = MagicMock()
        event.user.user_id = 601
        event.chat_id = 9
        event.payload = "vk_group"
        event.bot.send_message = AsyncMock()
        await on_bot_started(event, _State())
        row = await get_attribution(601, "max")
        self.assertEqual((row["platform"], row["source"]), ("max", "vk_group"))
        self.assertIsNone(await get_attribution(601, "telegram"))
        event.bot.send_message.assert_awaited()

    async def test_max_bot_started_without_payload_is_direct(self) -> None:
        from bot_max.handlers.menu import on_bot_started

        event = MagicMock()
        event.user.user_id = 602
        event.chat_id = 9
        event.payload = None
        event.bot.send_message = AsyncMock()
        await on_bot_started(event, _State())
        self.assertEqual((await get_attribution(602, "max"))["source"], "direct")

    async def test_max_start_command_reads_text(self) -> None:
        from bot_max.handlers.menu import cmd_start

        event = MagicMock()
        event.message.sender.user_id = 603
        event.message.body.text = "/start ad_zhensh"
        event.message.answer = AsyncMock()
        await cmd_start(event, _State())
        self.assertEqual((await get_attribution(603, "max"))["source"], "ad_zhensh")


class MigrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "old.sqlite3"

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    async def test_old_schema_upgrades_without_losing_rows(self) -> None:
        conn = sqlite3.connect(storage._STORAGE_PATH)
        conn.executescript(
            """
            CREATE TABLE club_members (
                user_id INTEGER PRIMARY KEY, trial_paid INTEGER NOT NULL DEFAULT 0,
                club_paid INTEGER NOT NULL DEFAULT 0, intro_slot INTEGER,
                intro_months_used INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE payment_records (
                payment_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, amount_rub INTEGER NOT NULL,
                kind TEXT NOT NULL, days INTEGER NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
            );
            INSERT INTO club_members VALUES (77, 1, 1, 1, 1);
            INSERT INTO payment_records VALUES ('old1', 77, 690, 'intro', 30, 'succeeded', '2026-12-01T10:00:00+00:00');
            INSERT INTO payment_records VALUES ('old2', 78, 1, 'trial', 3, 'pending', '2026-12-02T10:00:00+00:00');
            """
        )
        conn.commit()
        conn.close()

        await init_storage()
        await init_storage()

        old = await get_payment_record("old1")
        self.assertEqual((old["user_id"], old["amount_rub"], old["status"]), (77, 690, "succeeded"))
        self.assertIsNone(old["platform"])
        self.assertEqual((await get_payment_record("old2"))["status"], "pending")
        async with _connect() as db:
            count = await db.fetchval("SELECT COUNT(*) FROM payment_records")
            members = await db.fetchval("SELECT COUNT(*) FROM club_members")
            tables = {row["name"] for row in await db.fetch("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual((count, members), (2, 1))
        self.assertTrue({"user_attribution", "referral_codes", "club_invites"} <= tables)

    async def test_empty_database_twice(self) -> None:
        await init_storage()
        await init_storage()
        self.assertTrue(await save_attribution(1, "telegram", "direct", None))


class PaymentPlatformTests(TempStorageMixin, unittest.IsolatedAsyncioTestCase):
    async def test_intent_keeps_platform(self) -> None:
        await save_payment_intent(payment_id="p_tg", user_id=7, amount_rub=1, kind="trial", days=3)
        await save_payment_intent(
            payment_id="p_max", user_id=7, amount_rub=1, kind="trial", days=3, platform="max",
        )
        self.assertEqual((await get_payment_record("p_tg"))["platform"], "telegram")
        self.assertEqual((await get_payment_record("p_max"))["platform"], "max")

    async def test_start_checkout_passes_platform(self) -> None:
        from services.payment_service import start_checkout

        created = MagicMock(return_value={"payment_id": "p_co", "confirmation_url": "https://pay.example"})
        with patch("services.payment_service.create_payment", new=created):
            await start_checkout(8, "monthly", platform="max")
        self.assertEqual(created.call_args.kwargs["platform"], "max")
        self.assertEqual((await get_payment_record("p_co"))["platform"], "max")

    def test_create_payment_metadata_and_return_url(self) -> None:
        from services import payment_service

        fake = SimpleNamespace(id="p1", confirmation=SimpleNamespace(confirmation_url="https://pay.example"))
        with patch.object(payment_service, "_yookassa_initialized", True), \
                patch.object(settings, "yookassa_return_url_max", "https://max.example/back"), \
                patch("yookassa.Payment.create", return_value=fake) as create:
            payment_service.create_payment(5, amount_rub=990, kind="regular", days=30, platform="max")
            body_max = create.call_args.args[0]
            payment_service.create_payment(5, amount_rub=990, kind="regular", days=30)
            body_tg = create.call_args.args[0]
        self.assertEqual(body_max["metadata"]["platform"], "max")
        self.assertEqual(body_max["confirmation"]["return_url"], "https://max.example/back")
        self.assertEqual(body_tg["metadata"]["platform"], "telegram")
        self.assertEqual(body_tg["confirmation"]["return_url"], settings.yookassa_return_url)


class DailyReportTests(TempStorageMixin, unittest.IsolatedAsyncioTestCase):
    async def _attribution(self, user_id: int, platform: str, source: str, seen: str) -> None:
        async with _connect() as db:
            await db.execute(
                f"INSERT INTO user_attribution (user_id, platform, source, payload, first_seen_at) "
                f"VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)}, {_ph(5)})",
                (user_id, platform, source, source, seen),
            )
            await db.commit()

    async def _payment(self, pid: str, kind: str, status: str, created: str, platform: str | None) -> None:
        async with _connect() as db:
            await db.execute(
                f"INSERT INTO payment_records (payment_id, user_id, amount_rub, kind, days, status, created_at, platform) "
                f"VALUES ({_ph(1)}, 1, 1, {_ph(2)}, 3, {_ph(3)}, {_ph(4)}, {_ph(5)})",
                (pid, kind, status, created, platform),
            )
            await db.commit()

    async def test_empty_database_gives_zeros(self) -> None:
        stats = await get_stats_for_daily_report()
        self.assertEqual(stats["new_users_by_platform"], {"telegram": 0, "max": 0})
        self.assertEqual(stats["top_sources"], [])
        self.assertEqual(stats["trials_paid_by_platform"], {"telegram": 0, "max": 0})
        self.assertEqual(stats["club_paid_by_platform"], {"telegram": 0, "max": 0})
        self.assertEqual(stats["new_subscriptions"], 0)

    async def test_split_and_day_boundary(self) -> None:
        await self._attribution(1, "telegram", "vk_group", "2026-12-21T00:00:00+00:00")
        await self._attribution(2, "telegram", "vk_group", "2026-12-20T23:59:59.999999+00:00")
        await self._attribution(3, "max", "tg_channel", "2026-12-21T23:59:59+00:00")
        await self._attribution(4, "telegram", "ad_zhensh", "2026-12-22T00:00:00+00:00")
        await self._attribution(5, "max", "vk_group", "2026-12-21T09:00:00+00:00")
        await self._payment("t1", "trial", "succeeded", "2026-12-21T10:00:00+00:00", "telegram")
        await self._payment("r1", "regular", "succeeded", "2026-12-21T11:00:00+00:00", "max")
        await self._payment("r2", "intro", "succeeded", "2026-12-21T12:00:00+00:00", None)
        await self._payment("r3", "regular", "pending", "2026-12-21T12:00:00+00:00", "telegram")
        await self._payment("r4", "regular", "succeeded", "2026-12-20T23:59:59+00:00", "telegram")

        stats = await get_stats_for_daily_report(now=datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc))
        self.assertEqual(stats["new_users_by_platform"], {"telegram": 1, "max": 2})
        self.assertEqual(stats["top_sources"], [("vk_group", 2), ("tg_channel", 1)])
        self.assertEqual(stats["trials_paid_by_platform"], {"telegram": 1, "max": 0})
        self.assertEqual(stats["club_paid_by_platform"], {"telegram": 1, "max": 1})

    async def test_report_text_keeps_old_lines_and_adds_funnel(self) -> None:
        from bot.scheduler import _send_daily_stats_report

        bot = AsyncMock()
        with patch.object(settings, "admin_id", 999):
            await _send_daily_stats_report(bot)
        text = bot.send_message.await_args.args[1]
        self.assertIn("💎 Новых подписок: 0", text)
        self.assertIn("Новые по платформам: Telegram 0, MAX 0", text)
        self.assertIn("Топ источников: —", text)
        self.assertIn("Оплат клуба: Telegram 0, MAX 0", text)


if __name__ == "__main__":
    unittest.main()
