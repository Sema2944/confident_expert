"""Манекен не получился: честный коллаж вместо картинки «из головы», id человека в outfit_event."""

import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot import storage
from bot.routers.outfits import _log_outfit_event, visualize_outfit
from bot.storage import init_storage
from config.settings import settings
from services.outfit_visualization_service import MannequinBrief, MannequinImage

BOT_ID = 8275451029
HUMAN_ID = 4242


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


class _VisualizeCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._prev = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(self._tmpdir.name) / "wardrobe.sqlite3"
        self.assertFalse(storage._USE_PG)
        await init_storage()

    async def asyncTearDown(self) -> None:
        storage._STORAGE_PATH = self._prev
        self._tmpdir.cleanup()

    def _callback(self) -> AsyncMock:
        callback = AsyncMock()
        callback.from_user.id = HUMAN_ID
        callback.data = "outfit:visualize"
        callback.message.from_user.id = BOT_ID
        callback.message.bot = AsyncMock()
        return callback

    def _state(self) -> AsyncMock:
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={
            "last_outfit_items_payload": {"top": ["file-1"], "bottom": ["file-2"]},
            "last_image_prompt": "striped sweater, grey trousers",
            "viewer_gender": "unspecified",
        })
        return state

    async def _visualize(self, *, description: str, collage: bytes | None, mannequin: bytes | None = None):
        callback = self._callback()
        stylize = AsyncMock(return_value=b"stylized")
        with patch.object(settings, "free_test_mode", True), patch.object(
            settings, "free_mannequin_limit", 0
        ), patch(
            "bot.routers.outfits.describe_items_for_mannequin",
            new=AsyncMock(return_value=MannequinBrief(description, [("top", b"jpg")])),
        ), patch(
            "bot.routers.outfits.generate_mannequin_image", new=AsyncMock(return_value=mannequin)
        ), patch(
            "bot.routers.outfits.outfit_image_service.render_outfit_image",
            new=AsyncMock(return_value=collage),
        ), patch(
            "bot.routers.outfits.image_service.generate_image", new=stylize
        ):
            handler = _ListHandler()
            root = logging.getLogger()
            previous = root.level
            root.addHandler(handler)
            root.setLevel(logging.INFO)
            try:
                await visualize_outfit(callback, self._state())
            finally:
                root.removeHandler(handler)
                root.setLevel(previous)
        return callback, stylize, handler.lines


class MannequinFallbackTests(_VisualizeCase):
    async def test_failed_mannequin_shows_honest_collage(self) -> None:
        callback, stylize, logs = await self._visualize(description="", collage=b"collage")
        caption = callback.message.answer_photo.await_args.kwargs["caption"]
        self.assertIn("не получился", caption)
        self.assertIn("Можно нажать «🧍» ещё раз.", caption)
        self.assertNotIn("👗", caption)
        self.assertNotIn("Визуализац", caption)
        self.assertNotIn("временно недоступна", caption)
        stylize.assert_not_awaited()
        events = [line for line in logs if "outfit_event" in line]
        self.assertTrue(any(f"'user_id': {HUMAN_ID}" in line for line in events))
        self.assertFalse(any(str(BOT_ID) in line for line in events))

    async def test_empty_description_never_stylizes_by_text(self) -> None:
        callback, stylize, _logs = await self._visualize(description="", collage=None)
        stylize.assert_not_awaited()
        callback.message.answer_photo.assert_not_awaited()
        texts = [call.args[0] for call in callback.message.answer.await_args_list if call.args]
        self.assertIn("Не удалось собрать образ на манекене. Попробуйте чуть позже.", texts)
        self.assertIn("Собираю образ на манекене… Это займёт 15–30 секунд.", texts)

    async def test_described_outfit_may_still_stylize(self) -> None:
        _callback, stylize, _logs = await self._visualize(description="striped sweater", collage=None)
        stylize.assert_awaited_once()

    async def test_mannequin_caption(self) -> None:
        callback, _stylize, _logs = await self._visualize(
            description="striped sweater", collage=None, mannequin=b"png"
        )
        caption = callback.message.answer_photo.await_args.kwargs["caption"]
        self.assertTrue(caption.startswith("Твой образ на манекене"))
        self.assertNotIn("👗", caption)
        self.assertNotIn("фронт и профиль", caption)

    async def test_text_path_caption_admits_stylization_and_attaches_collage(self) -> None:
        callback, _stylize, _logs = await self._visualize(
            description="striped sweater",
            collage=b"real-cutouts",
            mannequin=MannequinImage(b"png", "generations", 0),
        )
        captions = [call.kwargs.get("caption") or "" for call in callback.message.answer_photo.await_args_list]
        self.assertTrue(any("Это стилизация по описанию" in caption for caption in captions))
        self.assertTrue(any("Цвет и крой могут немного отличаться" in caption for caption in captions))
        self.assertIn("Твои настоящие вещи", captions)

    async def test_edits_path_caption_has_no_stylization_note(self) -> None:
        callback, _stylize, _logs = await self._visualize(
            description="striped sweater",
            collage=b"real-cutouts",
            mannequin=MannequinImage(b"png", "edits", 2),
        )
        captions = [call.kwargs.get("caption") or "" for call in callback.message.answer_photo.await_args_list]
        self.assertEqual(captions, ["Твой образ на манекене"])
        self.assertFalse(any("стилизация" in caption for caption in captions))


class OutfitEventUserIdTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_user_id_wins_over_bot_author(self) -> None:
        message = SimpleNamespace(from_user=SimpleNamespace(id=BOT_ID))
        with self.assertLogs(level="INFO") as logs:
            await _log_outfit_event("outfit_like", message, user_id=HUMAN_ID)
        self.assertIn(f"'user_id': {HUMAN_ID}", logs.output[0])

    async def test_plain_message_uses_author(self) -> None:
        message = SimpleNamespace(from_user=SimpleNamespace(id=HUMAN_ID))
        with self.assertLogs(level="INFO") as logs:
            await _log_outfit_event("outfit_shown", message, occasion="date")
        self.assertIn(f"'user_id': {HUMAN_ID}", logs.output[0])
        self.assertIn("'occasion': 'date'", logs.output[0])
