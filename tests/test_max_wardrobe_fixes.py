"""Карточка вещи MAX, обработчики payload и защита от кривого callback."""

import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PIL import Image

from bot import storage
from bot.routers.wardrobe import (
    misplace_item,
    move_item_to_section,
    place_into_section,
    wardrobe_board_page,
    wardrobe_item_detail,
    wardrobe_select_start,
    wardrobe_select_toggle,
)
from bot.storage import add_item, get_items, init_storage
from bot_max.handlers.wardrobe import (
    _select_keyboard,
    cb_item_card,
    cb_item_delete_ask,
    cb_item_delete_no,
    cb_item_delete_yes,
    cb_misplace,
    cb_move_section,
    cb_place_section,
    cb_select_ask,
    cb_select_cancel,
    cb_select_no,
    cb_select_start,
    cb_select_yes,
    cb_select_toggle,
    cb_clear_ask,
    cb_clear_no,
    cb_profile_gender,
    cb_clear_yes,
    cb_upload,
    cb_wardrobe,
    cb_wardrobe_filter,
    max_item_card_keyboard,
    max_wardrobe_keyboard,
)
from bot_max.keyboards import misplace_keyboard, place_section_keyboard
from bot_max.send_image import send_image_message
from maxapi.types.input_media import InputMediaBuffer


class _Context:
    def __init__(self, **data):
        self.data = dict(data)
        self.state = None

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)

    async def set_state(self, value):
        self.state = value


class _State(_Context):
    pass


def _jpeg() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), (20, 40, 60)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _max_event(payload: str, user_id: int = 5, chat_id: int = 9):
    event = AsyncMock()
    event.callback.payload = payload
    event.callback.user.user_id = user_id
    event.message.recipient.chat_id = chat_id
    event.bot = AsyncMock()
    event.answer = AsyncMock()
    return event


def _tg_callback(data: str, user_id: int):
    callback = AsyncMock()
    callback.data = data
    callback.from_user.id = user_id
    callback.message = AsyncMock()
    callback.message.from_user.id = user_id
    return callback


def _payloads(keyboard) -> list[str]:
    found = []
    for row in keyboard.payload.buttons:
        for button in row:
            found.append(button.payload)
    return found


class MaxItemCardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        await init_storage()
        self.user_id = 5101

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    async def _add(self, user_id: int | None = None, name: str = "Синяя рубашка", category: str = "top") -> int:
        return await add_item(
            user_id=self.user_id if user_id is None else user_id,
            category=category,
            telegram_file_id=f"file-{name}",
            display_name=name,
        )

    def test_wardrobe_keyboards_have_handlers(self) -> None:
        keyboards = [
            max_wardrobe_keyboard([{"id": 5, "display_name": "Шапка"}]),
            _select_keyboard([{"id": 5, "display_name": "Шапка"}], {5}),
            max_item_card_keyboard(5),
            misplace_keyboard(5),
            place_section_keyboard("wplace"),
            place_section_keyboard("wset:5"),
        ]
        handlers = {
            "wboard:": cb_wardrobe_filter,
            "witem:": cb_item_card,
            "wsel:start": cb_select_start,
            "wsel:toggle:": cb_select_toggle,
            "wsel:ask": cb_select_ask,
            "wsel:cancel": cb_select_cancel,
            "wsel:yes": cb_select_yes,
            "wsel:no": cb_select_no,
            "wclear:ask": cb_clear_ask,
            "profile:gender": cb_profile_gender,
            "wclear:yes": cb_clear_yes,
            "wclear:no": cb_clear_no,
            "wmove:": cb_misplace,
            "wset:": cb_move_section,
            "wplace:": cb_place_section,
            "wdel:ask:": cb_item_delete_ask,
            "wdel:yes:": cb_item_delete_yes,
            "wdel:no:": cb_item_delete_no,
            "action:wardrobe": cb_wardrobe,
            "action:upload": cb_upload,
        }
        seen = []
        for keyboard in keyboards:
            seen.extend(_payloads(keyboard))
        self.assertTrue(seen)
        for payload in seen:
            matches = [key for key in handlers if payload == key or payload.startswith(key)]
            self.assertTrue(matches, payload)
            handler = handlers[max(matches, key=len)]
            self.assertTrue(callable(handler))

    async def test_number_opens_own_card_with_photo(self) -> None:
        item_id = await self._add()
        event = _max_event(f"witem:{item_id}", self.user_id)
        photo = _jpeg()
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=photo):
            await cb_item_card(event, _Context())
        sent = event.bot.send_message.await_args.kwargs
        self.assertIn("Синяя рубашка", sent["text"])
        self.assertIn("Верх", sent["text"])
        self.assertIsInstance(sent["attachments"][0], InputMediaBuffer)
        self.assertEqual(sent["attachments"][0].buffer, photo)
        buttons = _payloads(sent["attachments"][1])
        self.assertIn(f"wmove:{item_id}", buttons)
        self.assertIn(f"wdel:ask:{item_id}", buttons)
        self.assertIn("action:wardrobe", buttons)

    async def test_card_without_photo_is_text(self) -> None:
        item_id = await self._add()
        event = _max_event(f"witem:{item_id}", self.user_id)
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_item_card(event, _Context())
        sent = event.bot.send_message.await_args.kwargs
        self.assertIn("Синяя рубашка", sent["text"])
        self.assertNotIsInstance(sent["attachments"][0], InputMediaBuffer)
        event.bot.send_message.assert_awaited()

    async def test_foreign_and_bad_item_do_not_change_rows(self) -> None:
        own_id = await self._add(name="Своя")
        foreign_id = await self._add(user_id=9090, name="Чужая")
        event = _max_event(f"witem:{foreign_id}", self.user_id)
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_item_card(event, _Context())
        self.assertIn("Не нашла", event.bot.send_message.await_args.kwargs["text"])
        self.assertEqual(len(await get_items(9090)), 1)
        self.assertEqual(len(await get_items(self.user_id)), 1)

        move = _max_event(f"wset:{foreign_id}:shoes", self.user_id)
        await cb_move_section(move, _Context())
        foreign = (await get_items(9090))[0]
        self.assertEqual(foreign["category"], "top")
        self.assertEqual((await get_items(self.user_id))[0]["id"], own_id)

    async def test_bad_max_payload_does_not_touch_storage(self) -> None:
        item_id = await self._add()
        before = await get_items(self.user_id)
        cases = [
            (cb_item_card, "witem:"),
            (cb_item_card, "witem:abc"),
            (cb_item_card, f"witem:{item_id}:extra"),
            (cb_wardrobe_filter, "wboard:"),
            (cb_wardrobe_filter, "wboard:all:x"),
            (cb_wardrobe_filter, "wboard:all:1:2"),
            (cb_wardrobe_filter, "wboard:nope"),
            (cb_select_toggle, "wsel:toggle:"),
            (cb_select_toggle, "wsel:toggle:abc"),
            (cb_select_toggle, f"wsel:toggle:{item_id}:2"),
            (cb_misplace, "wmove:"),
            (cb_misplace, "wmove:abc"),
            (cb_misplace, f"wmove:{item_id}:1"),
            (cb_move_section, "wset:abc:top"),
            (cb_move_section, f"wset:{item_id}:top:extra"),
            (cb_move_section, f"wset:{item_id}:nope"),
            (cb_place_section, "wplace:"),
            (cb_place_section, "wplace:top:extra"),
            (cb_place_section, "wplace:nope"),
            (cb_item_delete_yes, "wdel:yes:abc"),
            (cb_item_delete_yes, "wdel:yes:1:2"),
            (cb_item_delete_ask, "wdel:ask:"),
        ]
        context = _Context(pending_place={"file_token": "max:1:photo", "photo_url": "https://example.test/a"})
        for handler, payload in cases:
            event = _max_event(payload, self.user_id)
            await handler(event, context)
            self.assertIn("Не поняла", event.bot.send_message.await_args.kwargs["text"])
        self.assertEqual(await get_items(self.user_id), before)
        self.assertEqual(len(await get_items(self.user_id)), 1)

    async def test_old_section_button_still_opens_filter(self) -> None:
        await self._add(name="Кеды", category="shoes")
        await self._add(name="Рубашка", category="top")
        event = _max_event("wboard:shoes", self.user_id)
        await cb_wardrobe_filter(event, _Context())
        text = event.bot.send_message.await_args.kwargs["text"]
        self.assertIn("Кеды", text)
        self.assertNotIn("Рубашка", text)

    async def test_delete_yes_once_and_repeat_does_not_purge_again(self) -> None:
        item_id = await self._add()
        ask = _max_event(f"wdel:ask:{item_id}", self.user_id)
        await cb_item_delete_ask(ask, _Context())
        self.assertIn("Удалить эту вещь?", ask.bot.send_message.await_args.kwargs["text"])
        self.assertEqual(len(await get_items(self.user_id)), 1)
        yes = _max_event(f"wdel:yes:{item_id}", self.user_id)
        with patch("services.s3_storage_service.s3_service") as s3:
            await cb_item_delete_yes(yes, _Context())
            self.assertEqual(await get_items(self.user_id), [])
            s3.delete_photo.assert_called_once_with(self.user_id, item_id)
            s3.delete_photo.reset_mock()
            again = _max_event(f"wdel:yes:{item_id}", self.user_id)
            await cb_item_delete_yes(again, _Context())
            s3.delete_photo.assert_not_called()
        self.assertEqual(await get_items(self.user_id), [])
        self.assertEqual(again.answer.await_args.kwargs["new_text"], "Не нашла эту вещь.")
        no = _max_event(f"wdel:no:{item_id}", self.user_id)
        await cb_item_delete_no(no, _Context())
        self.assertEqual(no.answer.await_args.kwargs["new_text"], "Хорошо, не удаляю")

    async def test_image_helper_sends_buffer_and_falls_back_to_text(self) -> None:
        photo = _jpeg()
        keyboard = max_item_card_keyboard(3)
        bot = AsyncMock()
        sent = await send_image_message(bot, 9, photo, "подпись", keyboard)
        self.assertTrue(sent)
        attachments = bot.send_message.await_args.kwargs["attachments"]
        self.assertIsInstance(attachments[0], InputMediaBuffer)
        self.assertEqual(attachments[0].buffer, photo)
        self.assertEqual(bot.send_message.await_args.kwargs["text"], "подпись")
        self.assertIs(attachments[1], keyboard)

        bot.send_message.side_effect = [RuntimeError("attachment.not.ready"), None]
        sent = await send_image_message(bot, 9, photo, "подпись", keyboard)
        self.assertFalse(sent)
        fallback = bot.send_message.await_args.kwargs
        self.assertEqual(fallback["text"], "подпись")
        self.assertEqual(fallback["attachments"], [keyboard])


    async def test_save_runs_cutout_and_keeps_reply_if_it_fails(self) -> None:
        from services.ai_analyze_service import ItemAnalysis
        from bot_max.handlers.wardrobe import _save_max_item

        analysis = ItemAnalysis(type="shirt", display_name="Рубашка", photo_quality="good")
        cutout = AsyncMock(side_effect=RuntimeError("cutout down"))
        with patch("bot_max.handlers.wardrobe.add_item", new=AsyncMock(return_value=15)), patch(
            "bot_max.handlers.wardrobe.update_item_metadata", new=AsyncMock(),
        ), patch(
            "bot_max.handlers.wardrobe.update_display_name", new=AsyncMock(),
        ), patch(
            "services.s3_storage_service.s3_service",
        ) as s3, patch(
            "services.cutout_service.ensure_cutout", new=cutout,
        ):
            s3.enabled = False
            text, _keyboard = await _save_max_item(
                user_id=self.user_id,
                category="top",
                analysis=analysis,
                file_token="max:photo",
                photo_bytes=b"raw-photo",
                photo_url="https://example.test/photo",
            )
        self.assertIn("Положила в Верх: Рубашка", text)
        cutout.assert_awaited_once_with(self.user_id, 15, b"raw-photo")


class MaxBoardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        await init_storage()
        self.user_id = 5104

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    def _labels(self, keyboard) -> list[str]:
        labels = []
        for row in keyboard.payload.buttons:
            for button in row:
                labels.append(button.text)
        return labels

    async def test_empty_wardrobe_is_text_with_add_button(self) -> None:
        event = _max_event("action:wardrobe", self.user_id)
        with patch("services.wardrobe_board.render_numbered_collage") as render:
            await cb_wardrobe(event, _Context())
        render.assert_not_called()
        sent = event.bot.send_message.await_args.kwargs
        self.assertEqual(sent["text"], "Гардероб пуст.")
        self.assertEqual(_payloads(sent["attachments"][0]), ["action:upload"])
        self.assertEqual(self._labels(sent["attachments"][0]), ["Добавить вещь"])

    async def test_collage_uses_tile_bytes_and_image_helper(self) -> None:
        await add_item(
            user_id=self.user_id, category="top", telegram_file_id="shirt", display_name="Синяя рубашка",
        )
        photo = _jpeg()
        seen: dict = {}

        from services.wardrobe_board import render_numbered_collage as real_render

        def spy(tiles):
            seen["tiles"] = list(tiles)
            return real_render(tiles)

        event = _max_event("action:wardrobe", self.user_id)
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=photo), patch(
            "services.wardrobe_board.render_numbered_collage", side_effect=spy,
        ):
            await cb_wardrobe(event, _Context())
        self.assertEqual(seen["tiles"], [(1, photo)])
        sent = event.bot.send_message.await_args.kwargs
        self.assertIsInstance(sent["attachments"][0], InputMediaBuffer)
        self.assertTrue(sent["attachments"][0].buffer.startswith(b"\xff\xd8"))
        self.assertIn("1. Синяя рубашка", sent["text"])

    async def test_image_send_failure_falls_back_to_text(self) -> None:
        await add_item(
            user_id=self.user_id, category="top", telegram_file_id="shirt", display_name="Синяя рубашка",
        )
        event = _max_event("action:wardrobe", self.user_id)
        event.bot.send_message.side_effect = [RuntimeError("attachment.not.ready"), None]
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=_jpeg()):
            await cb_wardrobe(event, _Context())
        fallback = event.bot.send_message.await_args.kwargs
        self.assertIn("Синяя рубашка", fallback["text"])
        self.assertNotIsInstance(fallback["attachments"][0], InputMediaBuffer)

    async def test_pages_keep_running_numbers(self) -> None:
        for index in range(13):
            await add_item(
                user_id=self.user_id,
                category="top",
                telegram_file_id=f"f-{index}",
                display_name=f"Вещь {index + 1}",
            )
        context = _Context()
        first = _max_event("wboard:all:0", self.user_id)
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_wardrobe_filter(first, context)
        sent = first.bot.send_message.await_args.kwargs
        self.assertIn("1. Вещь 1", sent["text"])
        self.assertIn("12. Вещь 12", sent["text"])
        self.assertNotIn("13. Вещь 13", sent["text"])
        self.assertIn("wboard:all:1", _payloads(sent["attachments"][1]))
        self.assertIn("Дальше", self._labels(sent["attachments"][1]))

        second = _max_event("wboard:all:1", self.user_id)
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_wardrobe_filter(second, context)
        sent = second.bot.send_message.await_args.kwargs
        self.assertIn("13. Вещь 13", sent["text"])
        self.assertNotIn("1. Вещь 1", sent["text"])
        self.assertIn("wboard:all:0", _payloads(sent["attachments"][1]))
        self.assertIn("Назад", self._labels(sent["attachments"][1]))
        self.assertEqual(context.data["pending_board_view"], {"category": "all", "page": 1})

    async def test_select_keeps_section_page_and_numbers(self) -> None:
        shoes = []
        for index in range(13):
            shoes.append(await add_item(
                user_id=self.user_id,
                category="shoes",
                telegram_file_id=f"shoe-{index}",
                display_name=f"Обувь {index + 1}",
            ))
        await add_item(
            user_id=self.user_id, category="top", telegram_file_id="top", display_name="Рубашка",
        )
        context = _Context()
        board = _max_event("wboard:shoes:1", self.user_id)
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_wardrobe_filter(board, context)
        self.assertIn("13. Обувь 13", board.bot.send_message.await_args.kwargs["text"])
        self.assertNotIn("Рубашка", board.bot.send_message.await_args.kwargs["text"])

        start = _max_event("wsel:start:shoes:1", self.user_id)
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_select_start(start, context)
        sent = start.bot.send_message.await_args.kwargs
        self.assertIn("13. Обувь 13", sent["text"])
        self.assertNotIn("Рубашка", sent["text"])
        self.assertIn("13", self._labels(sent["attachments"][1]))
        self.assertIn(f"wsel:toggle:{shoes[12]}", _payloads(sent["attachments"][1]))
        self.assertEqual(context.data["pending_board_view"], {"category": "shoes", "page": 1})

        cancel = _max_event("wsel:cancel", self.user_id)
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_select_cancel(cancel, context)
        sent = cancel.bot.send_message.await_args.kwargs
        self.assertIn("13. Обувь 13", sent["text"])
        self.assertIn("wsel:start:shoes:1", _payloads(sent["attachments"][1]))
        self.assertNotIn("wsel:ask", _payloads(sent["attachments"][1]))
        self.assertEqual(len(await get_items(self.user_id)), 14)

        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_select_start(_max_event("wsel:start:shoes:1", self.user_id), context)
            await cb_select_toggle(_max_event(f"wsel:toggle:{shoes[12]}", self.user_id), context)
        ask = _max_event("wsel:ask", self.user_id)
        await cb_select_ask(ask, context)
        self.assertIn("Удалить 1 вещь?", ask.bot.send_message.await_args.kwargs["text"])
        self.assertEqual(len(await get_items(self.user_id)), 14)
        no = _max_event("wsel:no", self.user_id)
        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_select_no(no, context)
        self.assertEqual(no.answer.await_args.kwargs["new_text"], "Хорошо, не удаляю")
        self.assertEqual(len(await get_items(self.user_id)), 14)
        stale = _max_event("wsel:yes", self.user_id)
        await cb_select_yes(stale, context)
        self.assertEqual(len(await get_items(self.user_id)), 14)

        with patch("bot_max.handlers.wardrobe._tile_photo", return_value=None):
            await cb_select_start(_max_event("wsel:start:shoes:1", self.user_id), context)
            await cb_select_toggle(_max_event(f"wsel:toggle:{shoes[12]}", self.user_id), context)
        await cb_select_ask(_max_event("wsel:ask", self.user_id), context)
        with patch("services.s3_storage_service.s3_service"):
            await cb_select_yes(_max_event("wsel:yes", self.user_id), context)
        left = await get_items(self.user_id)
        self.assertEqual(len(left), 13)
        self.assertTrue(all(item["id"] != shoes[12] for item in left))
        self.assertTrue(any(item["display_name"] == "Рубашка" for item in left))


class MaxOutfitImageTests(unittest.IsolatedAsyncioTestCase):
    async def test_outfit_collage_gets_s3_items_and_is_sent(self) -> None:
        from types import SimpleNamespace

        from bot_max.handlers import outfits as outfits_mod

        outfit = SimpleNamespace(items={"top": ["file-1"]}, description="Синяя рубашка")
        items = [{
            "id": 3,
            "telegram_file_id": "file-1",
            "cutout_status": "ok",
            "cutout_retry_at": "",
        }]
        render = AsyncMock(return_value=b"\x89PNG collage")
        send = AsyncMock(return_value=True)
        increment = AsyncMock()
        context = _Context(occasion="walk", season="summer")
        bot = AsyncMock()
        with patch("bot_max.handlers.outfits.get_items", new=AsyncMock(return_value=items)), patch.object(
            outfits_mod.outfit_service, "generate_outfits", new=AsyncMock(return_value=[outfit]),
        ), patch(
            "services.outfit_service.OutfitImageService.render_outfit_image", new=render,
        ), patch(
            "bot_max.handlers.outfits.send_image_message", new=send,
        ), patch(
            "bot_max.handlers.outfits.increment_outfit_count", new=increment,
        ), patch(
            "bot_max.handlers.outfits.save_outfit_to_history", new=AsyncMock(),
        ):
            await outfits_mod._generate_outfit(bot, 9, 5, context)
        self.assertIs(render.await_args.kwargs["bot"], bot)
        self.assertEqual(render.await_args.kwargs["s3_items"]["file-1"][0], 5)
        self.assertEqual(render.await_args.kwargs["s3_items"]["file-1"][1], 3)
        self.assertEqual(send.await_args.args[2], b"\x89PNG collage")
        self.assertIn("Синяя рубашка", send.await_args.args[3])
        increment.assert_awaited_once_with(5)

    async def test_outfit_without_image_stays_text(self) -> None:
        from types import SimpleNamespace

        from bot_max.handlers import outfits as outfits_mod

        outfit = SimpleNamespace(items={"top": ["file-1"]}, description="Только текст")
        bot = AsyncMock()
        send = AsyncMock()
        increment = AsyncMock()
        with patch(
            "bot_max.handlers.outfits.get_items",
            new=AsyncMock(return_value=[{"id": 3, "telegram_file_id": "file-1"}]),
        ), patch.object(
            outfits_mod.outfit_service, "generate_outfits", new=AsyncMock(return_value=[outfit]),
        ), patch(
            "services.outfit_service.OutfitImageService.render_outfit_image",
            new=AsyncMock(return_value=None),
        ), patch(
            "bot_max.handlers.outfits.send_image_message", new=send,
        ), patch(
            "bot_max.handlers.outfits.increment_outfit_count", new=increment,
        ), patch(
            "bot_max.handlers.outfits.save_outfit_to_history", new=AsyncMock(),
        ):
            await outfits_mod._generate_outfit(bot, 9, 5, _Context())
        send.assert_not_awaited()
        self.assertIn("Только текст", bot.send_message.await_args.kwargs["text"])
        increment.assert_awaited_once_with(5)
        source = Path(__file__).resolve().parents[1].joinpath("bot_max/handlers/outfits.py").read_text()
        self.assertNotIn("InputMediaBuffer", source)


class ConfirmOnceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        await init_storage()
        self.user_id = 5103

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    def test_things_word(self) -> None:
        from services.wardrobe_sections import _things_word

        self.assertEqual(
            [_things_word(count) for count in (1, 2, 5, 11, 21)],
            ["вещь", "вещи", "вещей", "вещей", "вещь"],
        )

    async def test_max_repeat_yes_does_not_delete_again(self) -> None:
        first = await add_item(user_id=self.user_id, category="top", telegram_file_id="a", display_name="Одна")
        await add_item(user_id=self.user_id, category="shoes", telegram_file_id="b", display_name="Две")
        context = _Context(pending_selection=[first], pending_confirm="wsel")
        yes = _max_event("wsel:yes", self.user_id)
        with patch("services.s3_storage_service.s3_service") as s3:
            await cb_select_yes(yes, context)
            self.assertEqual(len(await get_items(self.user_id)), 1)
            again = _max_event("wsel:yes", self.user_id)
            await cb_select_yes(again, context)
            self.assertEqual(len(await get_items(self.user_id)), 1)
            s3.delete_photo.assert_called_once_with(self.user_id, first)
        self.assertEqual(yes.answer.await_args.kwargs["new_text"], "Удалено")
        self.assertEqual(yes.answer.await_args.kwargs["attachments"], [])

        await add_item(user_id=self.user_id, category="top", telegram_file_id="c", display_name="Третья")
        fresh = _Context(pending_selection=[first], pending_confirm="wsel")
        no = _max_event("wsel:no", self.user_id)
        await cb_select_no(no, fresh)
        self.assertEqual(no.answer.await_args.kwargs["new_text"], "Хорошо, не удаляю")
        self.assertEqual(len(await get_items(self.user_id)), 2)
        stale = _max_event("wsel:yes", self.user_id)
        await cb_select_yes(stale, fresh)
        self.assertEqual(len(await get_items(self.user_id)), 2)

    async def test_max_clear_yes_is_single_use(self) -> None:
        await add_item(user_id=self.user_id, category="top", telegram_file_id="a", display_name="Одна")
        await add_item(user_id=self.user_id, category="top", telegram_file_id="b", display_name="Две")
        context = _Context()
        ask = _max_event("wclear:ask", self.user_id)
        await cb_clear_ask(ask, context)
        self.assertIn("Удалить все 2 вещи?", ask.bot.send_message.await_args.kwargs["text"])
        yes = _max_event("wclear:yes", self.user_id)
        with patch("services.s3_storage_service.s3_service") as s3:
            await cb_clear_yes(yes, context)
            self.assertEqual(await get_items(self.user_id), [])
            await add_item(user_id=self.user_id, category="shoes", telegram_file_id="c", display_name="Новая")
            again = _max_event("wclear:yes", self.user_id)
            await cb_clear_yes(again, context)
            s3.delete_photo.assert_called()
        self.assertEqual(len(await get_items(self.user_id)), 1)
        self.assertEqual(again.answer.await_args.kwargs["new_text"], "Удалено")
        no = _max_event("wclear:no", self.user_id)
        await cb_clear_no(no, _Context(pending_confirm="wclear"))
        self.assertEqual(no.answer.await_args.kwargs["new_text"], "Хорошо, не удаляю")
        self.assertEqual(len(await get_items(self.user_id)), 1)


class TelegramPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        await init_storage()
        self.user_id = 5102

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    async def test_bad_payload_answers_and_keeps_rows(self) -> None:
        item_id = await add_item(
            user_id=self.user_id,
            category="top",
            telegram_file_id="shirt",
            display_name="Рубашка",
        )
        before = await get_items(self.user_id)
        state = _State(pending_place={"file_id": "file-1", "analysis": {}}, pending_selection=["oops"])
        cases = [
            (wardrobe_board_page, "wboard:all:x", True),
            (wardrobe_board_page, "wboard:all:1:2", True),
            (wardrobe_board_page, "wboard:", True),
            (wardrobe_board_page, "wboard:nope:0", True),
            (wardrobe_select_start, "wsel:start:all", True),
            (wardrobe_select_start, "wsel:start:all:x", True),
            (wardrobe_select_start, "wsel:start:all:0:1", True),
            (wardrobe_select_toggle, "wsel:toggle:abc", True),
            (wardrobe_select_toggle, f"wsel:toggle:{item_id}:2", True),
            (move_item_to_section, "wset:abc:top", True),
            (move_item_to_section, f"wset:{item_id}:top:extra", True),
            (move_item_to_section, f"wset:{item_id}:nope", True),
            (misplace_item, "wmove:", True),
            (misplace_item, "wmove:abc", True),
            (misplace_item, f"wmove:{item_id}:1", True),
            (place_into_section, "wplace:top:extra", True),
            (place_into_section, "wplace:", True),
            (place_into_section, "wplace:nope", True),
            (wardrobe_item_detail, "wardrobe:item:abc", False),
            (wardrobe_item_detail, "wardrobe:item:1:2", False),
        ]
        for handler, data, needs_state in cases:
            callback = _tg_callback(data, self.user_id)
            if needs_state:
                await handler(callback, state)
            else:
                await handler(callback)
            self.assertEqual(callback.message.answer.await_args.args[0], "Не поняла")
        self.assertEqual(await get_items(self.user_id), before)
        self.assertEqual((await get_items(self.user_id))[0]["category"], "top")
