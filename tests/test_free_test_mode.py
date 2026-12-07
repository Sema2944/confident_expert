"""Тестовый режим: образы без лимита и предохранитель манекена."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot import storage
from bot.routers.outfits import visualize_outfit
from bot.storage import init_storage
from config.settings import settings
from services.outfit_visualization_service import MannequinBrief
from services.subscription_service import (
    can_generate_mannequin,
    can_generate_outfit,
    extend_subscription,
    get_or_create_user,
    increment_mannequin_free_count,
    increment_outfit_count,
)


class _StorageCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        self.assertFalse(storage._USE_PG)
        await init_storage()

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()


class FreeOutfitTests(_StorageCase):
    async def test_free_test_mode_allows_unlimited_outfits(self) -> None:
        with patch.object(settings, "free_test_mode", True):
            for _ in range(10):
                allowed, text = await can_generate_outfit(501)
                self.assertTrue(allowed)
                self.assertEqual(text, "")
                await increment_outfit_count(501)
            allowed, text = await can_generate_outfit(501)
            self.assertTrue(allowed)
            self.assertEqual(text, "")


class FreeMannequinTests(_StorageCase):
    async def test_zero_limit_always_allows_and_counter_grows(self) -> None:
        with patch.object(settings, "free_test_mode", True), patch.object(
            settings, "free_mannequin_limit", 0
        ):
            for _ in range(3):
                allowed, text = await can_generate_mannequin(70)
                self.assertTrue(allowed)
                self.assertEqual(text, "")
                count = await increment_mannequin_free_count(70)
            self.assertEqual(count, 3)
            user = await get_or_create_user(70)
            self.assertEqual(int(user["mannequin_free_count"]), 3)
            allowed, text = await can_generate_mannequin(70)
            self.assertTrue(allowed)
            self.assertEqual(text, "")

    async def test_limit_ten_blocks_eleventh_except_subscriber(self) -> None:
        with patch.object(settings, "free_test_mode", True), patch.object(
            settings, "free_mannequin_limit", 10
        ):
            for expected in range(1, 11):
                allowed, text = await can_generate_mannequin(80)
                self.assertTrue(allowed, expected)
                self.assertEqual(text, "")
                count = await increment_mannequin_free_count(80)
                self.assertEqual(count, expected)
            allowed, paywall = await can_generate_mannequin(80)
            self.assertFalse(allowed)
            self.assertIn("690", paywall)

            await extend_subscription(81, 30)
            for _ in range(11):
                await increment_mannequin_free_count(81)
            allowed, text = await can_generate_mannequin(81)
            self.assertTrue(allowed)
            self.assertEqual(text, "")

    async def test_disabled_mode_keeps_one_outfit_and_blocks_mannequin(self) -> None:
        with patch.object(settings, "free_test_mode", False):
            allowed, text = await can_generate_outfit(90)
            self.assertTrue(allowed)
            self.assertEqual(text, "")
            await increment_outfit_count(90)
            allowed, paywall = await can_generate_outfit(90)
            self.assertFalse(allowed)
            self.assertIn("690", paywall)

            allowed, paywall = await can_generate_mannequin(90)
            self.assertFalse(allowed)
            self.assertIn("690", paywall)
            user = await get_or_create_user(90)
            self.assertEqual(int(user["mannequin_free_count"]), 0)


class MannequinGenerationCountTests(_StorageCase):
    def _callback(self, user_id: int) -> AsyncMock:
        callback = AsyncMock()
        callback.from_user.id = user_id
        callback.data = "outfit:visualize"
        callback.message.bot = AsyncMock()
        return callback

    def _state(self, **extra) -> AsyncMock:
        state = AsyncMock()
        payload = {"last_outfit_items_payload": {"top": ["file-1"]}, "viewer_gender": "unspecified"}
        payload.update(extra)
        state.get_data = AsyncMock(return_value=payload)
        return state

    async def test_failed_generation_does_not_increment(self) -> None:
        callback = self._callback(100)
        with patch.object(settings, "free_test_mode", True), patch.object(
            settings, "free_mannequin_limit", 0
        ), patch(
            "bot.routers.outfits.describe_items_for_mannequin",
            new=AsyncMock(return_value=MannequinBrief("coat", [])),
        ), patch(
            "bot.routers.outfits.generate_mannequin_image",
            new=AsyncMock(return_value=None),
        ) as generated, patch(
            "bot.routers.outfits.outfit_image_service.render_outfit_image",
            new=AsyncMock(return_value=None),
        ):
            await visualize_outfit(callback, self._state())
        generated.assert_awaited()
        self.assertFalse(generated.await_args.kwargs["is_premium"])
        user = await get_or_create_user(100)
        self.assertEqual(int(user["mannequin_free_count"]), 0)

    async def test_successful_generation_increments_without_upsell(self) -> None:
        callback = self._callback(101)
        with patch.object(settings, "free_test_mode", True), patch.object(
            settings, "free_mannequin_limit", 10
        ), patch(
            "bot.routers.outfits.describe_items_for_mannequin",
            new=AsyncMock(return_value=MannequinBrief("coat", [("top", b"jpg")])),
        ), patch(
            "bot.routers.outfits.generate_mannequin_image",
            new=AsyncMock(return_value=b"png-bytes"),
        ) as generated:
            await visualize_outfit(callback, self._state())
        generated.assert_awaited()
        self.assertFalse(generated.await_args.kwargs["is_premium"])
        user = await get_or_create_user(101)
        self.assertEqual(int(user["mannequin_free_count"]), 1)
        caption = callback.message.answer_photo.await_args.kwargs["caption"]
        self.assertIn("Осталось 9 бесплатных манекенов", caption)
        self.assertNotIn("премиум", caption)


class MannequinColumnMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        self._path = Path(self._tmpdir.name) / "old.sqlite3"
        storage._STORAGE_PATH = self._path
        self.assertFalse(storage._USE_PG)
        connection = sqlite3.connect(self._path)
        connection.execute(
            """
            CREATE TABLE user_profiles (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                outfit_requests_count INTEGER DEFAULT 0
            )
            """
        )
        connection.execute(
            "INSERT INTO user_profiles (user_id, username) VALUES (7, 'old')"
        )
        connection.commit()
        connection.close()

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    async def test_init_storage_adds_zero_default_column(self) -> None:
        await init_storage()
        connection = sqlite3.connect(self._path)
        names = [row[1] for row in connection.execute("PRAGMA table_info(user_profiles)")]
        stored = connection.execute(
            "SELECT mannequin_free_count FROM user_profiles WHERE user_id = 7"
        ).fetchone()[0]
        connection.close()
        self.assertIn("mannequin_free_count", names)
        self.assertEqual(stored, 0)
        created = await get_or_create_user(8, "new")
        self.assertEqual(int(created["mannequin_free_count"]), 0)
