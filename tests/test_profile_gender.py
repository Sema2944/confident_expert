"""Пол один раз спрашивается и хранится в профиле."""

import inspect
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot import storage
from bot.keyboards import gender_keyboard
from bot.routers.menu import cmd_set_gender
from bot.routers.outfits import ask_to_change_gender, gender_chosen, start_occasion
from bot.routers.wardrobe import wardrobe_board_keyboard, wardrobe_gender_prompt
from bot.storage import (
    _ADD_GENDER_COLUMN_SQL,
    _init_pg,
    _init_sqlite,
    get_user_gender,
    init_storage,
    set_user_gender,
)
from bot_max.handlers.outfits import _ask_gender
from bot_max.handlers.wardrobe import cb_profile_gender, max_wardrobe_keyboard


class _Context:
    def __init__(self):
        self.data = {}

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)


class GenderColumnTests(unittest.IsolatedAsyncioTestCase):
    def test_sql_is_one_nullable_column_without_default(self) -> None:
        self.assertEqual(
            _ADD_GENDER_COLUMN_SQL,
            "ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS gender TEXT",
        )
        self.assertNotIn("DEFAULT", _ADD_GENDER_COLUMN_SQL)
        self.assertNotIn("UPDATE", _ADD_GENDER_COLUMN_SQL)
        self.assertIn("_ADD_GENDER_COLUMN_SQL", inspect.getsource(_init_pg))
        sqlite_source = inspect.getsource(_init_sqlite)
        self.assertIn('ADD COLUMN gender TEXT', sqlite_source)
        self.assertNotIn("gender TEXT DEFAULT", sqlite_source)

    def test_existing_row_stays_null(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            connection = sqlite3.connect(Path(folder) / "profile.db")
            connection.execute(
                "CREATE TABLE user_profiles (user_id INTEGER PRIMARY KEY, username TEXT)"
            )
            connection.execute("INSERT INTO user_profiles (user_id, username) VALUES (1, 'old')")
            connection.execute("ALTER TABLE user_profiles ADD COLUMN gender TEXT")
            row = connection.execute("SELECT gender FROM user_profiles WHERE user_id = 1").fetchone()
            info = connection.execute("PRAGMA table_info(user_profiles)").fetchall()
            connection.close()
        self.assertIsNone(row[0])
        column = next(item for item in info if item[1] == "gender")
        self.assertEqual(column[2].upper(), "TEXT")
        self.assertEqual(column[3], 0)
        self.assertIsNone(column[4])

    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "profile.db"
        self.assertFalse(storage._USE_PG)
        await init_storage()

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    async def test_init_adds_column_and_roundtrip(self) -> None:
        connection = sqlite3.connect(storage._STORAGE_PATH)
        names = [row[1] for row in connection.execute("PRAGMA table_info(user_profiles)")]
        connection.close()
        self.assertIn("gender", names)
        await init_storage()
        self.assertIsNone(await get_user_gender(7))
        self.assertTrue(await set_user_gender(7, "unspecified"))
        self.assertEqual(await get_user_gender(7), "unspecified")
        self.assertTrue(await set_user_gender(7, "female"))
        self.assertEqual(await get_user_gender(7), "female")
        self.assertFalse(await set_user_gender(7, "other"))
        self.assertEqual(await get_user_gender(7), "female")

    async def test_saved_gender_skips_the_question_and_null_asks_once(self) -> None:
        message = AsyncMock()
        message.from_user.id = 5
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        with patch("bot.routers.outfits.is_location_confirmed", new=AsyncMock(return_value=True)), patch(
            "bot.routers.outfits.get_or_create_user", new=AsyncMock(return_value={"user_id": 5}),
        ), patch(
            "bot.routers.outfits.get_user_gender", new=AsyncMock(return_value="male"),
        ), patch(
            "bot.routers.outfits._generate_from_occasion", new=AsyncMock(),
        ) as generate:
            await start_occasion(message, state, "walk", user_id=5)
        generate.assert_awaited()
        asked = [call.args[0] for call in message.answer.await_args_list if call.args]
        self.assertFalse(any("силуэт" in text for text in asked))

        message.answer.reset_mock()
        with patch("bot.routers.outfits.is_location_confirmed", new=AsyncMock(return_value=True)), patch(
            "bot.routers.outfits.get_or_create_user", new=AsyncMock(return_value={"user_id": 5}),
        ), patch(
            "bot.routers.outfits.get_user_gender", new=AsyncMock(return_value=None),
        ), patch(
            "bot.routers.outfits._generate_from_occasion", new=AsyncMock(),
        ) as generate:
            await start_occasion(message, state, "walk", user_id=5)
        generate.assert_not_awaited()
        self.assertIn("силуэт", message.answer.await_args.args[0])
        labels = [button.text for row in message.answer.await_args.kwargs["reply_markup"].inline_keyboard for button in row]
        self.assertEqual(labels, [button.text for row in gender_keyboard().inline_keyboard for button in row])

    async def test_answer_is_stored_in_the_profile(self) -> None:
        callback = AsyncMock()
        callback.data = "gender:unspecified"
        callback.from_user.id = 11
        callback.message = AsyncMock()
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={"pending_gender_action": {}})
        state.update_data = AsyncMock()
        with patch("bot.routers.outfits.set_user_gender", new=AsyncMock(return_value=True)) as saved:
            await gender_chosen(callback, state)
        saved.assert_awaited()
        self.assertEqual(saved.await_args.args, (11, "unspecified"))
        self.assertEqual(state.update_data.await_args.kwargs["viewer_gender"], "unspecified")

    async def test_change_control_is_on_the_wardrobe_board_and_command(self) -> None:
        keyboard = wardrobe_board_keyboard(
            category=None,
            page=0,
            page_count=1,
            page_items=[],
            selecting=False,
            selected_ids=set(),
        )
        buttons = [button for row in keyboard.inline_keyboard for button in row]
        silhouette = next(button for button in buttons if button.callback_data == "profile:gender")
        self.assertEqual(silhouette.text, "Силуэт")

        callback = AsyncMock()
        callback.from_user.id = 3
        callback.message = AsyncMock()
        with patch("bot.routers.outfits.gender_change_text", new=AsyncMock(return_value="Сейчас силуэт: мужской.")):
            await wardrobe_gender_prompt(callback)
        self.assertIn("силуэт", callback.message.answer.await_args.args[0])

        message = AsyncMock()
        message.from_user.id = 3
        with patch("bot.routers.outfits.ask_to_change_gender", new=AsyncMock()) as change:
            await cmd_set_gender(message, AsyncMock())
        change.assert_awaited()

    async def test_max_uses_saved_gender_and_can_change_it(self) -> None:
        context = _Context()
        bot = AsyncMock()
        with patch("bot_max.handlers.outfits._profile_gender", new=AsyncMock(return_value="female")):
            asked = await _ask_gender(bot, 9, context, "generate", 5)
        self.assertFalse(asked)
        self.assertEqual(context.data["viewer_gender"], "female")
        bot.send_message.assert_not_awaited()

        event = AsyncMock()
        event.callback.user.user_id = 5
        event.message.recipient.chat_id = 9
        with patch(
            "bot.routers.outfits.gender_change_text",
            new=AsyncMock(return_value="Какой силуэт тебе ближе? Потом его можно сменить."),
        ):
            await cb_profile_gender(event, context)
        text = event.bot.send_message.await_args.kwargs["text"]
        self.assertIn("тебе", text)
        payloads = [
            button.payload
            for row in event.bot.send_message.await_args.kwargs["attachments"][0].payload.buttons
            for button in row
        ]
        self.assertEqual(payloads, ["gender:male", "gender:female", "gender:unspecified"])

        max_buttons = [
            button.payload
            for row in max_wardrobe_keyboard([{"id": 1}]).payload.buttons
            for button in row
        ]
        self.assertIn("profile:gender", max_buttons)


if __name__ == "__main__":
    unittest.main()
