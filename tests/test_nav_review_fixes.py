"""Правки ревью: кнопка меню, подтверждение города, миграция колонки."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot import storage
from bot.routers.menu import run_main_menu_action
from bot.states import BotStates
from bot.storage import init_storage, is_location_confirmed, set_user_location


class _State:
    def __init__(self, **data):
        self.state = None
        self.data = dict(data)

    async def clear(self):
        self.data = {}
        self.state = None

    async def set_state(self, value):
        self.state = value

    async def set_data(self, data):
        self.data = dict(data)

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)


class MenuStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_menu_button_drops_scenario_keys_only(self) -> None:
        message = AsyncMock()
        message.text = "💎 Подписка"
        message.from_user.id = 1
        state = _State(
            last_weather_date="2026-12-07",
            multi_outfits=[{"n": 1}],
            last_outfit_items_payload={"top": ["file-1"]},
            last_outfit_why="потому что",
            pending_photo_file_id="photo",
            pending_after_city={"kind": "quick"},
            capsule_items_ids=[3, 4],
            upload_batch="x",
            editing_price_item_id=9,
        )
        with patch("bot.routers.payment.subscription_info", new=AsyncMock()):
            await run_main_menu_action(message, state)
        self.assertEqual(state.data["last_weather_date"], "2026-12-07")
        self.assertEqual(state.data["multi_outfits"], [{"n": 1}])
        self.assertEqual(state.data["last_outfit_items_payload"], {"top": ["file-1"]})
        self.assertEqual(state.data["last_outfit_why"], "потому что")
        self.assertNotIn("pending_photo_file_id", state.data)
        self.assertNotIn("pending_after_city", state.data)
        self.assertNotIn("capsule_items_ids", state.data)
        self.assertNotIn("upload_batch", state.data)
        self.assertNotIn("editing_price_item_id", state.data)
        self.assertEqual(state.state, BotStates.menu)


class LocationConfirmedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "empty.sqlite3"
        self.assertFalse(storage._USE_PG)
        await init_storage()

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    async def _set_flag(self, user_id: int, *, lat, lon, flag: int) -> None:
        async with storage._connect() as db:
            await db.execute(
                "UPDATE user_profiles SET lat = ?, lon = ?, location_confirmed = ? WHERE user_id = ?",
                (lat, lon, flag, user_id),
            )
            await db.commit()

    async def test_is_location_confirmed_cases(self) -> None:
        self.assertFalse(await is_location_confirmed(41))

        await set_user_location(42, "Тула", None, None)
        await self._set_flag(42, lat=None, lon=None, flag=0)
        self.assertFalse(await is_location_confirmed(42))

        await self._set_flag(42, lat=54.2, lon=37.6, flag=0)
        self.assertTrue(await is_location_confirmed(42))

        await set_user_location(43, "Омск", None, None)
        await self._set_flag(43, lat=None, lon=None, flag=1)
        self.assertTrue(await is_location_confirmed(43))

    async def test_set_user_location_creates_missing_profile(self) -> None:
        self.assertFalse(await is_location_confirmed(77))
        await set_user_location(77, "Казань", 55.7, 49.1)
        self.assertTrue(await is_location_confirmed(77))

    async def test_location_confirmed_migration_on_empty_sqlite(self) -> None:
        await init_storage()
        connection = sqlite3.connect(storage._STORAGE_PATH)
        names = [row[1] for row in connection.execute("PRAGMA table_info(user_profiles)")]
        connection.close()
        self.assertIn("location_confirmed", names)
        await init_storage()
        connection = sqlite3.connect(storage._STORAGE_PATH)
        names_again = [row[1] for row in connection.execute("PRAGMA table_info(user_profiles)")]
        connection.close()
        self.assertIn("location_confirmed", names_again)
