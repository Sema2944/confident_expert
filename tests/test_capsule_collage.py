"""Капсула: коллаж, обувь не называется верхом, без ложной ошибки и без дубля."""

import unittest
from unittest.mock import AsyncMock, patch

from bot.routers.wardrobe import _capsule_caption, _capsule_category_label, capsule_auto_create, capsule_view
from config.categories import category_from_item_type, type_is_clearly_shoes
from services.capsule_service import auto_create_capsules


class ShoeLabelTests(unittest.TestCase):
    def test_boot_synonyms_are_shoes(self) -> None:
        for name in ("boot", "ботинок", "suede boot", "suede boots", "ankle boot"):
            self.assertEqual(category_from_item_type(name), "shoes", name)
            self.assertTrue(type_is_clearly_shoes(name), name)

    def test_capsule_line_calls_a_stored_top_boot_shoes(self) -> None:
        item = {
            "id": 4,
            "category": "top",
            "type": "suede boot",
            "display_name": "Коричневый замшевый ботинок",
        }
        self.assertEqual(_capsule_category_label(item), "Обувь")
        caption = _capsule_caption(
            {"icon": "👕", "name": "Кэжуал", "id": 1},
            [item],
            0,
        )
        self.assertIn("1. Обувь — Коричневый замшевый ботинок", caption)
        self.assertNotIn("Верх —", caption)


class CapsuleAutoTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_name_type_color_is_not_added_twice(self) -> None:
        items = [
            {"id": 1, "display_name": "Коричневые кроссовки", "type": "sneakers", "primary_color": "brown", "formality": "casual", "category": "shoes"},
            {"id": 2, "display_name": "Коричневые кроссовки", "type": "sneakers", "primary_color": "brown", "formality": "casual", "category": "shoes"},
            {"id": 3, "display_name": "Синяя рубашка", "type": "shirt", "primary_color": "blue", "formality": "casual", "category": "top"},
        ]
        added = []

        async def add(capsule_id, item_id):
            added.append(item_id)
            return True

        with patch("services.capsule_service.get_items", new=AsyncMock(return_value=items)), patch(
            "services.capsule_service.get_user_capsules", new=AsyncMock(return_value=[]),
        ), patch(
            "services.capsule_service.create_capsule", new=AsyncMock(return_value=9),
        ), patch(
            "services.capsule_service.add_item_to_capsule", new=add,
        ):
            created = await auto_create_capsules(1)
        casual = next(row for row in created if row["name"] == "Кэжуал")
        self.assertEqual(casual["count"], 2)
        self.assertEqual(added.count(1) + added.count(2), 1)

    async def test_male_capsule_skips_leggings(self) -> None:
        items = [
            {"id": 1, "display_name": "Тёмно-серые леггинсы", "type": "leggings", "primary_color": "grey", "formality": "casual", "category": "bottom"},
            {"id": 2, "display_name": "Рубашка", "type": "shirt", "primary_color": "white", "formality": "casual", "category": "top"},
            {"id": 3, "display_name": "Брюки", "type": "trousers", "primary_color": "black", "formality": "casual", "category": "bottom"},
        ]
        added = []

        async def add(capsule_id, item_id):
            added.append(item_id)
            return True

        with patch("services.capsule_service.get_items", new=AsyncMock(return_value=items)), patch(
            "services.capsule_service.get_user_capsules", new=AsyncMock(return_value=[]),
        ), patch(
            "services.capsule_service.create_capsule", new=AsyncMock(return_value=9),
        ), patch(
            "services.capsule_service.add_item_to_capsule", new=add,
        ):
            await auto_create_capsules(1, viewer_gender="male")
        self.assertNotIn(1, added)
        self.assertIn(2, added)
        self.assertIn(3, added)

    async def test_existing_capsules_are_not_reported_as_failure(self) -> None:
        callback = AsyncMock()
        callback.data = "capsule:auto"
        callback.from_user.id = 4
        callback.message = AsyncMock()
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        capsules = [{"id": 1, "name": "Кэжуал", "icon": "👕", "item_count": 12}]
        with patch("services.capsule_service.auto_create_capsules", new=AsyncMock(return_value=[])), patch(
            "bot.routers.wardrobe.get_user_capsules", new=AsyncMock(return_value=capsules),
        ):
            await capsule_auto_create(callback, state)
        texts = [call.args[0] for call in callback.message.answer.await_args_list if call.args]
        self.assertTrue(any("уже собраны" in text for text in texts))
        self.assertFalse(any("Не удалось" in text for text in texts))


class CapsuleCollageTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_sends_numbered_collage_and_caption(self) -> None:
        callback = AsyncMock()
        callback.data = "capsule:view:3"
        callback.from_user.id = 4
        callback.message = AsyncMock()
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        item = {"id": 8, "category": "bottom", "type": "trousers", "display_name": "Коричневые брюки"}
        with patch("bot.routers.wardrobe.get_capsule_by_id", new=AsyncMock(return_value={"id": 3, "name": "Кэжуал", "icon": "👕"})), patch(
            "bot.routers.wardrobe.get_capsule_items", new=AsyncMock(return_value=[item]),
        ), patch(
            "services.wardrobe_board.render_numbered_collage", return_value=b"jpeg",
        ) as render, patch(
            "bot.routers.wardrobe.safe_answer_photo", new=AsyncMock(),
        ) as photo:
            await capsule_view(callback, state)
        self.assertEqual(render.call_args.args[0][0][0], 1)
        caption = photo.await_args.kwargs["caption"]
        self.assertIn("1. Низ — Коричневые брюки", caption)
        photo.assert_awaited()

    async def test_collage_failure_keeps_the_text_list(self) -> None:
        callback = AsyncMock()
        callback.data = "capsule:view:3"
        callback.from_user.id = 4
        callback.message = AsyncMock()
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        item = {"id": 8, "category": "top", "type": "boot", "display_name": "Ботинок"}
        with patch("bot.routers.wardrobe.get_capsule_by_id", new=AsyncMock(return_value={"id": 3, "name": "Кэжуал", "icon": "👕"})), patch(
            "bot.routers.wardrobe.get_capsule_items", new=AsyncMock(return_value=[item]),
        ), patch(
            "services.wardrobe_board.render_numbered_collage", side_effect=RuntimeError("boom"),
        ), patch(
            "bot.routers.wardrobe.safe_answer_photo", new=AsyncMock(),
        ) as photo:
            await capsule_view(callback, state)
        photo.assert_not_awaited()
        text = callback.message.answer.await_args.args[0]
        self.assertIn("1. Обувь — Ботинок", text)
