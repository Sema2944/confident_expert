"""Авто-раскладка, «Не туда», альбом и головные уборы."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bot import storage
from bot.routers.outfits import _collect_outfit_file_ids, _payload_from_items
from bot.routers.wardrobe import (
    _place_album,
    _process_wardrobe_photo,
    move_item_to_section,
    place_into_section,
)
from bot.storage import add_item, get_items, init_storage, update_item_metadata
from services.ai_analyze_service import ItemAnalysis
from services.outfit_generation_service import OutfitService
from services.outfit_service import OutfitImageService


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


def _message(user_id: int = 7):
    message = AsyncMock()
    message.from_user.id = user_id

    async def fake_download(_file, destination):
        destination.write(b"img")

    message.bot.get_file = AsyncMock(return_value=object())
    message.bot.download = fake_download
    return message


def _texts(message) -> str:
    return "\n".join(call.args[0] for call in message.answer.await_args_list if call.args)


class AutoPlaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._items = patch("bot.routers.wardrobe.get_items", new=AsyncMock(return_value=[]))
        self._items.start()

    def tearDown(self) -> None:
        self._items.stop()

    async def test_recognized_photo_is_saved_with_one_misplace_button(self) -> None:
        message = _message()
        state = _State()
        analysis = ItemAnalysis(
            type="shirt",
            display_name="Белая рубашка",
            primary_color="white",
            photo_quality="good",
        )
        with patch(
            "bot.routers.wardrobe.AIAnalyzeService.analyze",
            new=AsyncMock(return_value=analysis),
        ), patch(
            "bot.routers.wardrobe.add_item",
            new=AsyncMock(return_value=11),
        ) as added, patch(
            "bot.routers.wardrobe.update_item_metadata",
            new=AsyncMock(),
        ), patch(
            "bot.routers.wardrobe.update_display_name",
            new=AsyncMock(),
        ) as renamed, patch(
            "bot.routers.wardrobe._persist_item_photo",
            new=AsyncMock(),
        ):
            await _process_wardrobe_photo(message, state, "file-1")
        self.assertEqual(added.await_args.kwargs["category"], "top")
        self.assertEqual(renamed.await_args.kwargs["display_name"], "Белая рубашка")
        self.assertIn("Положила в Верх: Белая рубашка", _texts(message))
        button = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual(button.text, "Не туда")
        self.assertEqual(button.callback_data, "wmove:11")
        self.assertNotIn("Всё верно", _texts(message))
        self.assertNotIn("Указать вручную", _texts(message))
        self.assertNotIn("Укажите цену", _texts(message))
        self.assertNotIn("капсул", _texts(message).lower())

    async def test_empty_name_becomes_unnamed(self) -> None:
        message = _message()
        state = _State()
        analysis = ItemAnalysis(type="jeans", display_name="  ", photo_quality="good")
        renamed = AsyncMock()
        with patch(
            "bot.routers.wardrobe.AIAnalyzeService.analyze",
            new=AsyncMock(return_value=analysis),
        ), patch(
            "bot.routers.wardrobe.add_item",
            new=AsyncMock(return_value=4),
        ), patch(
            "bot.routers.wardrobe.update_item_metadata",
            new=AsyncMock(),
        ), patch(
            "bot.routers.wardrobe.update_display_name",
            new=renamed,
        ), patch(
            "bot.routers.wardrobe._persist_item_photo",
            new=AsyncMock(),
        ):
            await _process_wardrobe_photo(message, state, "file-2")
        self.assertEqual(renamed.await_args.kwargs["display_name"], "вещь без названия")
        self.assertIn("Положила в Низ: вещь без названия", _texts(message))

    async def test_unknown_photo_asks_section_once_then_saves(self) -> None:
        message = _message()
        state = _State()
        analysis = ItemAnalysis(type="unknown", display_name=None, photo_quality="unclear")
        added = AsyncMock(return_value=8)
        with patch(
            "bot.routers.wardrobe.AIAnalyzeService.analyze",
            new=AsyncMock(return_value=analysis),
        ), patch(
            "bot.routers.wardrobe.add_item",
            new=added,
        ):
            await _process_wardrobe_photo(message, state, "file-3")
        added.assert_not_awaited()
        self.assertIn("Куда положить?", _texts(message))
        labels = [
            button.text
            for row in message.answer.await_args.kwargs["reply_markup"].inline_keyboard
            for button in row
        ]
        self.assertIn("Головные уборы", labels)
        self.assertNotIn("Цвет", " ".join(labels))
        callback = AsyncMock()
        callback.data = "wplace:shoes"
        callback.from_user.id = 7
        callback.message = message
        with patch(
            "bot.routers.wardrobe.add_item",
            new=added,
        ), patch(
            "bot.routers.wardrobe.update_item_metadata",
            new=AsyncMock(),
        ), patch(
            "bot.routers.wardrobe.update_display_name",
            new=AsyncMock(),
        ), patch(
            "bot.routers.wardrobe._persist_item_photo",
            new=AsyncMock(),
        ):
            await place_into_section(callback, state)
        self.assertEqual(added.await_args.kwargs["category"], "shoes")
        self.assertIn("Положила в Обувь: вещь без названия", _texts(message))

    async def test_album_is_one_summary(self) -> None:
        message = _message()
        state = _State()
        analyses = [
            ItemAnalysis(type="shirt", display_name="Рубашка", photo_quality="good"),
            ItemAnalysis(type="jeans", display_name="Джинсы", photo_quality="good"),
        ]

        async def analyze(self, image_bytes):
            return analyses.pop(0)

        with patch(
            "bot.routers.wardrobe.AIAnalyzeService.analyze",
            new=analyze,
        ), patch(
            "bot.routers.wardrobe.add_item",
            new=AsyncMock(side_effect=[21, 22]),
        ), patch(
            "bot.routers.wardrobe.update_item_metadata",
            new=AsyncMock(),
        ), patch(
            "bot.routers.wardrobe.update_display_name",
            new=AsyncMock(),
        ), patch(
            "bot.routers.wardrobe._persist_item_photo",
            new=AsyncMock(),
        ):
            await _place_album(message, state, ["a", "b"])
        text = _texts(message)
        self.assertEqual(message.answer.await_count, 1)
        self.assertIn("Положила 2 вещи:", text)
        self.assertIn("1. Верх: Рубашка", text)
        self.assertIn("2. Низ: Джинсы", text)
        buttons = [
            button.callback_data
            for row in message.answer.await_args.kwargs["reply_markup"].inline_keyboard
            for button in row
        ]
        self.assertEqual(buttons, ["wmove:21", "wmove:22"])


class MoveAndHeadwearTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        await init_storage()

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    async def test_misplace_changes_only_category(self) -> None:
        user_id = 880
        item_id = await add_item(
            user_id=user_id,
            category="top",
            telegram_file_id="shirt",
            item_type="shirt",
            primary_color="white",
            season="summer",
            display_name="Рубашка",
        )
        callback = AsyncMock()
        callback.data = f"wset:{item_id}:headwear"
        callback.from_user.id = user_id
        callback.message.answer = AsyncMock()
        await move_item_to_section(callback, _State())
        item = (await get_items(user_id))[0]
        self.assertEqual(item["category"], "headwear")
        self.assertEqual(item["primary_color"], "white")
        self.assertEqual(item["season"], "summer")
        self.assertEqual(item["type"], "shirt")
        self.assertIn("Переложила в Головные уборы", callback.message.answer.await_args.args[0])

    async def test_headwear_is_saved_visible_and_not_base(self) -> None:
        user_id = 881
        hat_id = await add_item(
            user_id=user_id,
            category="headwear",
            telegram_file_id="hat-1",
            item_type="beanie",
            display_name="Шапка",
        )
        await add_item(user_id=user_id, category="top", telegram_file_id="top-1", item_type="shirt")
        await add_item(user_id=user_id, category="bottom", telegram_file_id="bottom-1", item_type="jeans")
        items = await get_items(user_id)
        self.assertEqual(items[0]["id"], hat_id)
        self.assertEqual(items[0]["category"], "headwear")
        payload = _payload_from_items(items)
        self.assertEqual(payload["headwear"], ["hat-1"])
        self.assertIn("hat-1", _collect_outfit_file_ids(payload))
        base = OutfitService.pick_base_item(items, "all", "casual")
        self.assertIsNotNone(base)
        self.assertNotEqual(base.get("category"), "headwear")
        outfits = await OutfitService().generate_outfits_around_base(
            items=items,
            base_item_id=hat_id,
            occasion="casual",
            season="all",
            count=1,
        )
        self.assertGreaterEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items.get("headwear"), ["hat-1"])
        self.assertNotEqual(base.get("id"), hat_id)

    def test_headwear_does_not_break_outfit_render(self) -> None:
        from PIL import Image

        image = Image.new("RGB", (20, 20), (10, 20, 30))
        composed = OutfitImageService._compose_outfit({"top": image, "bottom": image, "headwear": image})
        self.assertIsNotNone(composed)
        self.assertGreater(composed.size[0], 0)
