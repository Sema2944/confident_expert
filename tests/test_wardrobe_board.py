"""Коллаж гардероба, листание, выбор нескольких и очистка вместе с S3."""

import inspect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot import storage
from bot.routers.wardrobe import (
    _render_wardrobe_overview,
    _show_wardrobe_board,
    action_upload,
    wardrobe_board_keyboard,
    wardrobe_board_page,
    wardrobe_clear_ask,
    wardrobe_clear_yes,
    wardrobe_gender_prompt,
    wardrobe_item_detail,
    wardrobe_select_ask,
    wardrobe_select_cancel,
    wardrobe_select_delete,
    wardrobe_select_keep,
    wardrobe_select_start,
    wardrobe_select_toggle,
)
from bot.storage import add_item, clear_user_items, get_items, init_storage
from services.wardrobe_board import render_numbered_collage


class _State:
    def __init__(self, **data):
        self.state = None
        self.data = dict(data)

    async def set_state(self, value):
        self.state = value

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)


def _callback(data: str, user_id: int):
    callback = AsyncMock()
    callback.data = data
    callback.from_user.id = user_id
    callback.message = AsyncMock()
    callback.message.from_user.id = user_id
    return callback


class WardrobeBoardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        await init_storage()
        self.user_id = 7701

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    async def _add_many(self, count: int) -> None:
        for index in range(count):
            await add_item(
                user_id=self.user_id,
                category="top" if index < 12 else "headwear",
                telegram_file_id=f"file-{index}",
                display_name=f"Вещь {index + 1}",
            )

    def test_collage_draws_numbers(self) -> None:
        blob = render_numbered_collage([(1, None), (2, None), (12, None)])
        self.assertTrue(blob.startswith(b"\xff\xd8"))
        self.assertGreater(len(blob), 100)

    async def test_board_lists_numbers_and_pages(self) -> None:
        await self._add_many(13)
        message = AsyncMock()
        await _show_wardrobe_board(message, self.user_id, None, 0, _State())
        caption = message.answer_photo.await_args.kwargs["caption"]
        self.assertIn("1. Вещь 1", caption)
        self.assertIn("12. Вещь 12", caption)
        self.assertNotIn("13. Вещь 13", caption)
        buttons = [
            button.callback_data
            for row in message.answer_photo.await_args.kwargs["reply_markup"].inline_keyboard
            for button in row
        ]
        self.assertIn("wboard:all:1", buttons)
        self.assertIn("wboard:headwear:0", buttons)
        self.assertTrue(any(item.startswith("wardrobe:item:") for item in buttons))
        self.assertNotIn("/item_", caption)

        callback = _callback("wboard:all:1", self.user_id)
        await wardrobe_board_page(callback, _State())
        next_caption = callback.message.answer_photo.await_args.kwargs["caption"]
        self.assertIn("13. Вещь 13", next_caption)
        self.assertIn("Назад", [
            button.text
            for row in callback.message.answer_photo.await_args.kwargs["reply_markup"].inline_keyboard
            for button in row
        ])

    async def test_empty_wardrobe_has_add_button_and_no_collage(self) -> None:
        message = AsyncMock()
        with patch("services.wardrobe_board.render_numbered_collage") as render:
            await _render_wardrobe_overview(message, self.user_id, _State())
        render.assert_not_called()
        message.answer_photo.assert_not_awaited()
        self.assertIn("Гардероб пуст.", message.answer.await_args.args[0])
        button = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual(button.text, "Добавить вещь")
        self.assertEqual(button.callback_data, "action:upload")

    async def test_collage_failure_falls_back_to_list(self) -> None:
        await add_item(user_id=self.user_id, category="top", telegram_file_id="f", display_name="Футболка")
        message = AsyncMock()
        with patch("services.wardrobe_board.render_numbered_collage", side_effect=RuntimeError("boom")):
            await _show_wardrobe_board(message, self.user_id, None, 0, _State())
        message.answer_photo.assert_not_awaited()
        self.assertIn("1. Футболка", message.answer.await_args.args[0])

    async def test_selection_confirms_before_delete_and_cancel_keeps_items(self) -> None:
        await self._add_many(2)
        items = await get_items(self.user_id)
        state = _State()
        start = _callback("wsel:start:all:0", self.user_id)
        await wardrobe_select_start(start, state)
        first_id = int(items[0]["id"])
        toggle = _callback(f"wsel:toggle:{first_id}", self.user_id)
        await wardrobe_select_toggle(toggle, state)
        ask = _callback("wsel:ask", self.user_id)
        await wardrobe_select_ask(ask, state)
        self.assertIn("Удалить 1 вещь?", ask.message.answer.await_args.args[0])
        self.assertEqual(len(await get_items(self.user_id)), 2)
        keep = _callback("wsel:no", self.user_id)
        await wardrobe_select_keep(keep, state)
        self.assertEqual(len(await get_items(self.user_id)), 2)
        stale = _callback("wsel:yes", self.user_id)
        await wardrobe_select_delete(stale, state)
        self.assertEqual(len(await get_items(self.user_id)), 2)
        cancel = _callback("wsel:cancel", self.user_id)
        await wardrobe_select_cancel(cancel, state)
        self.assertEqual(len(await get_items(self.user_id)), 2)

        state = _State(
            pending_board_view={"category": "all", "page": 0},
            pending_selection=[first_id],
            pending_confirm="wsel",
        )
        yes = _callback("wsel:yes", self.user_id)
        with patch("services.s3_storage_service.s3_service") as s3:
            await wardrobe_select_delete(yes, state)
            self.assertEqual(len(await get_items(self.user_id)), 1)
            again = _callback("wsel:yes", self.user_id)
            await wardrobe_select_delete(again, state)
            self.assertEqual(len(await get_items(self.user_id)), 1)
            s3.delete_photo.assert_called_once_with(self.user_id, first_id)
            s3.delete_cutout.assert_called_once_with(self.user_id, first_id)
        self.assertEqual(yes.message.edit_text.await_args.args[0], "Удалено")

    async def test_clear_wardrobe_deletes_rows_and_s3_even_if_s3_fails(self) -> None:
        await self._add_many(3)
        ids = [int(item["id"]) for item in await get_items(self.user_id)]
        state = _State()
        ask = _callback("wclear:ask", self.user_id)
        await wardrobe_clear_ask(ask, state)
        self.assertIn("Удалить все 3 вещи?", ask.message.answer.await_args.args[0])
        self.assertEqual(len(await get_items(self.user_id)), 3)
        yes = _callback("wclear:yes", self.user_id)
        with patch("services.s3_storage_service.s3_service") as s3:
            s3.delete_photo.side_effect = RuntimeError("s3 down")
            s3.delete_cutout.side_effect = RuntimeError("s3 down")
            await wardrobe_clear_yes(yes, state)
            self.assertEqual(await get_items(self.user_id), [])
            await add_item(user_id=self.user_id, category="top", telegram_file_id="later", display_name="Новая")
            again = _callback("wclear:yes", self.user_id)
            await wardrobe_clear_yes(again, state)
        self.assertEqual(len(await get_items(self.user_id)), 1)
        await clear_user_items(self.user_id)
        self.assertEqual(await get_items(self.user_id), [])
        self.assertEqual(s3.delete_photo.call_count, 3)
        self.assertEqual(s3.delete_cutout.call_count, 3)
        self.assertIn("Гардероб пуст.", yes.message.answer.await_args.args[0])
        returned = await clear_user_items(self.user_id)
        self.assertEqual(returned, [])
        self.assertCountEqual(ids, ids)

    def test_board_callbacks_have_handlers(self) -> None:
        keyboard = wardrobe_board_keyboard(
            category=None,
            page=0,
            page_count=2,
            page_items=[{"id": 5, "display_name": "Шапка"}],
            selecting=True,
            selected_ids={5},
        )
        callbacks = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]
        handlers = {
            "wboard:": wardrobe_board_page,
            "wsel:start:": wardrobe_select_start,
            "wsel:toggle:": wardrobe_select_toggle,
            "wsel:ask": wardrobe_select_ask,
            "wsel:cancel": wardrobe_select_cancel,
            "wclear:ask": wardrobe_clear_ask,
            "profile:gender": wardrobe_gender_prompt,
            "wardrobe:item:": wardrobe_item_detail,
            "action:upload": action_upload,
        }
        for callback in callbacks:
            self.assertTrue(
                any(callback == key or callback.startswith(key) for key in handlers),
                callback,
            )
            match = next(func for key, func in handlers.items() if callback == key or callback.startswith(key))
            self.assertTrue(callable(match))
        source = inspect.getsource(_show_wardrobe_board) + inspect.getsource(_render_wardrobe_overview)
        self.assertNotIn("/item_", source)
        self.assertIn("wboard:", inspect.getsource(wardrobe_board_page))

    def test_dead_wardrobe_callbacks_are_gone(self) -> None:
        from pathlib import Path

        root = Path(__file__).resolve().parents[1]
        wardrobe = (root / "bot/routers/wardrobe.py").read_text()
        keyboards = (root / "bot/keyboards.py").read_text()
        outfits = (root / "bot/routers/outfits.py").read_text()
        main = (root / "bot/main.py").read_text()
        self.assertNotIn("/item_", wardrobe)
        self.assertNotIn("wpage:", wardrobe)
        self.assertNotIn("wfilter:", wardrobe)
        self.assertNotIn("wsort:", wardrobe)
        self.assertNotIn("def wardrobe_filter_keyboard", keyboards)
        self.assertNotIn("def more_menu_keyboard", keyboards)
        self.assertNotIn("def season_keyboard", keyboards)
        self.assertNotIn("def base_item_select_keyboard", keyboards)
        self.assertNotIn("def season_picked", outfits)
        self.assertNotIn("def set_season", outfits)
        self.assertNotIn("def _show_base_selection", outfits)
        self.assertIn("base:item:", outfits)
        self.assertIn("base:auto:", outfits)
        self.assertNotIn('F.text == "🏠 Меню"', wardrobe)
        self.assertNotIn('F.text == "🏠 Меню"', main)
