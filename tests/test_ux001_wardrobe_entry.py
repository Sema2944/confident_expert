"""Один вход в гардероб: inline web_app при включённом Mini App, доска — когда флаг выключен."""

import inspect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram.types import MenuButtonDefault

from bot import storage
from bot.keyboards import menu_keyboard
from bot.navigation import LEGACY_WARDROBE_TEXTS, WARDROBE_MENU_TEXT
from bot.routers.menu import run_main_menu_action
from bot.routers.wardrobe import action_wardrobe, wardrobe_list
from bot.states import BotStates
from bot.storage import add_item, init_storage
from bot.webhook_main import _reset_menu_button, main
from config.settings import settings


class _State:
    def __init__(self):
        self.state = None
        self.data = {}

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


def _app_button(message):
    markup = message.answer.await_args.kwargs["reply_markup"]
    row = markup.inline_keyboard
    button = row[0][0]
    return button


class WardrobeEntryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._enabled = settings.miniapp_enabled
        self._url = settings.miniapp_public_url

    def tearDown(self) -> None:
        settings.miniapp_enabled = self._enabled
        settings.miniapp_public_url = self._url

    def _enable(self) -> None:
        settings.miniapp_enabled = True
        settings.miniapp_public_url = "https://example.test/miniapp/"

    def test_reply_button_stays_plain_text(self) -> None:
        buttons = [button for row in menu_keyboard().keyboard for button in row]
        wardrobe = next(button for button in buttons if button.text == WARDROBE_MENU_TEXT)
        self.assertIsNone(wardrobe.web_app)

    async def test_enabled_reply_and_legacy_open_the_app(self) -> None:
        self._enable()
        for text in (WARDROBE_MENU_TEXT, LEGACY_WARDROBE_TEXTS[0]):
            message = AsyncMock()
            message.text = text
            message.from_user.id = 5
            await run_main_menu_action(message, _State())
            message.answer_photo.assert_not_awaited()
            self.assertEqual(message.answer.await_args.args[0], "Твой гардероб — в приложении.")
            button = _app_button(message)
            self.assertEqual(button.text, "🗄 Открыть гардероб")
            self.assertEqual(button.web_app.url, "https://example.test/miniapp/")
            self.assertIsNone(button.callback_data)
            self.assertEqual(len(message.answer.await_args_list), 1)

    async def test_enabled_callback_opens_the_app(self) -> None:
        self._enable()
        callback = AsyncMock()
        callback.data = "action:wardrobe"
        callback.from_user.id = 5
        callback.message = AsyncMock()
        callback.message.from_user.id = 5
        state = _State()
        await action_wardrobe(callback, state)
        callback.message.answer_photo.assert_not_awaited()
        self.assertEqual(callback.message.answer.await_args.args[0], "Твой гардероб — в приложении.")
        button = _app_button(callback.message)
        self.assertEqual(button.text, "🗄 Открыть гардероб")
        self.assertEqual(button.web_app.url, "https://example.test/miniapp/")
        self.assertEqual(state.state, BotStates.menu)

    async def test_disabled_reply_still_shows_the_board(self) -> None:
        settings.miniapp_enabled = False
        tmp = tempfile.TemporaryDirectory()
        previous = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(tmp.name) / "wardrobe.sqlite3"
        try:
            await init_storage()
            await add_item(
                user_id=8,
                category="top",
                telegram_file_id="file-1",
                display_name="Футболка",
            )
            message = AsyncMock()
            message.text = WARDROBE_MENU_TEXT
            message.from_user.id = 8
            state = _State()
            await wardrobe_list(message, state)
            message.answer_photo.assert_awaited()
            caption = message.answer_photo.await_args.kwargs["caption"]
            self.assertIn("Футболка", caption)
            buttons = [
                button
                for row in message.answer_photo.await_args.kwargs["reply_markup"].inline_keyboard
                for button in row
            ]
            self.assertFalse(any(button.web_app for button in buttons))
            self.assertNotIn("Открыть гардероб", [button.text for button in buttons])
            self.assertEqual(state.state, BotStates.wardrobe_view)
        finally:
            storage._STORAGE_PATH = previous
            tmp.cleanup()

    async def test_empty_url_falls_back_to_the_board(self) -> None:
        settings.miniapp_enabled = True
        settings.miniapp_public_url = "  "
        message = AsyncMock()
        message.from_user.id = 9
        state = _State()
        await wardrobe_list(message, state)
        self.assertIn("Гардероб пуст.", message.answer.await_args.args[0])
        self.assertEqual(state.state, BotStates.wardrobe_view)


class MenuButtonResetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._enabled = settings.miniapp_enabled

    def tearDown(self) -> None:
        settings.miniapp_enabled = self._enabled

    async def test_start_resets_menu_button_for_both_flags(self) -> None:
        source = inspect.getsource(main)
        self.assertIn("_reset_menu_button", source)
        self.assertNotIn("_maybe_set_miniapp_menu", source)
        self.assertNotIn("MenuButtonWebApp", inspect.getsource(_reset_menu_button))
        for enabled in (True, False):
            settings.miniapp_enabled = enabled
            bot = AsyncMock()
            await _reset_menu_button(bot)
            bot.set_chat_menu_button.assert_awaited_once()
            kwargs = bot.set_chat_menu_button.await_args.kwargs
            self.assertIsInstance(kwargs["menu_button"], MenuButtonDefault)
            self.assertNotIn("chat_id", kwargs)

    async def test_telegram_error_does_not_stop_startup(self) -> None:
        bot = AsyncMock()
        bot.set_chat_menu_button.side_effect = RuntimeError("telegram down")
        await _reset_menu_button(bot)
        bot.set_chat_menu_button.assert_awaited_once()
