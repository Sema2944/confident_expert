import unittest
from unittest.mock import AsyncMock, patch

from services.ai_analyze_service import ItemAnalysis, build_russian_item_summary
from services.outfit_generation_service import (
    ADD_SHOES_MESSAGE,
    OutfitService,
    outfit_requirement_messages,
)
from config.categories import apply_recognized_category
from bot.utils.translate import translate_item_type


class RecognizedCategoryTests(unittest.TestCase):
    def test_shoes_type_overrides_bottom_button(self) -> None:
        for item_type in ("ankle_boots", "boots", "sneakers", "shoes"):
            category, notice = apply_recognized_category("bottom", item_type)
            self.assertEqual(category, "shoes", item_type)
            self.assertEqual(notice, "Положила в категорию Обувь")

    def test_dress_and_jumpsuit_override_to_onepiece(self) -> None:
        for item_type in ("dress", "jumpsuit"):
            category, notice = apply_recognized_category("низ", item_type)
            self.assertEqual(category, "onepiece", item_type)
            self.assertEqual(notice, "Положила в категорию Цельный образ")

    def test_top_type_overrides_wrong_button(self) -> None:
        category, notice = apply_recognized_category("shoes", "t_shirt")
        self.assertEqual(category, "top")
        self.assertEqual(notice, "Положила в категорию Верх")

    def test_same_category_has_no_notice(self) -> None:
        category, notice = apply_recognized_category("shoes", "sneakers")
        self.assertEqual(category, "shoes")
        self.assertIsNone(notice)


class ItemTypeTranslationTests(unittest.TestCase):
    def test_dictionary_types_are_russian_on_the_card(self) -> None:
        samples = {
            "ankle_boots": "ботильоны",
            "ankle boots": "ботильоны",
            "sneakers": "кроссовки",
            "boots": "ботинки",
            "t_shirt": "футболка",
            "jumpsuit": "комбинезон",
            "dress": "платье",
            "jeans": "джинсы",
        }
        for raw, expected in samples.items():
            self.assertEqual(translate_item_type(raw), expected)
            summary = build_russian_item_summary(
                "shoes",
                ItemAnalysis(type=raw, primary_color="black", pattern="solid", season="all", formality="casual"),
            )
            self.assertIn(f"Тип: {expected}", summary)
            self.assertNotIn(raw, summary)


class OutfitWithoutShoesTests(unittest.IsolatedAsyncioTestCase):
    async def test_base_outfit_is_built_without_shoes(self) -> None:
        service = OutfitService()
        items = [
            {"id": 1, "category": "bottom", "telegram_file_id": "bottom-1", "primary_color": "blue"},
            {"id": 2, "category": "top", "telegram_file_id": "top-1", "primary_color": "white"},
        ]
        outfits = await service.generate_outfits_around_base(
            items=items,
            base_item_id=1,
            occasion="work_office",
            season="all",
            count=3,
        )
        self.assertGreaterEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["shoes"], [])
        self.assertIn("bottom-1", outfits[0].items["bottom"])
        self.assertIn("top-1", outfits[0].items["top"])

    async def test_local_outfit_is_built_without_shoes(self) -> None:
        service = OutfitService()
        items = [
            {"category": "top", "telegram_file_id": "top-1"},
            {"category": "bottom", "telegram_file_id": "bottom-1"},
        ]
        outfits = await service._generate_outfits_local(items, "casual", "all", 1)
        self.assertEqual(len(outfits), 1)
        self.assertEqual(outfits[0].items["shoes"], [])


class OutfitGapMessageTests(unittest.TestCase):
    def test_missing_top_and_bottom_are_specific(self) -> None:
        top_blockers, shoes_note = outfit_requirement_messages([{"category": "bottom"}])
        self.assertEqual(top_blockers, ["Добавь верх"])
        self.assertEqual(shoes_note, ADD_SHOES_MESSAGE)

        bottom_blockers, _note = outfit_requirement_messages([{"category": "top"}, {"category": "shoes"}])
        self.assertEqual(bottom_blockers, ["Добавь низ"])
        self.assertIsNone(_note)

    def test_onepiece_does_not_ask_for_top_or_bottom(self) -> None:
        blockers, shoes_note = outfit_requirement_messages([{"category": "платье"}, {"category": "обувь"}])
        self.assertEqual(blockers, [])
        self.assertIsNone(shoes_note)

    def test_missing_shoes_is_only_a_completeness_note(self) -> None:
        blockers, shoes_note = outfit_requirement_messages(
            [{"category": "top"}, {"category": "bottom"}]
        )
        self.assertEqual(blockers, [])
        self.assertEqual(shoes_note, "Добавь обувь, чтобы образ был полным")


class OutfitReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_top_reply_is_specific(self) -> None:
        from bot.routers.outfits import _generate_and_show_multi_outfits

        message = AsyncMock()
        state = AsyncMock()
        bottom = {"id": 1, "category": "bottom", "telegram_file_id": "bottom-1"}
        with patch(
            "bot.routers.outfits.get_or_create_user",
            new=AsyncMock(return_value={}),
        ), patch(
            "bot.routers.outfits.can_generate_outfit",
            new=AsyncMock(return_value=(True, "")),
        ):
            await _generate_and_show_multi_outfits(
                message=message,
                state=state,
                occasion="work_office",
                season="all",
                base_item_id=1,
                items=[bottom],
                base_item=bottom,
                user_id=5027679117,
            )
        text = message.answer.await_args.args[0]
        self.assertIn("Добавь верх", text)
        self.assertIn("Добавь обувь, чтобы образ был полным", text)
        self.assertNotIn("Не удалось собрать", text)

    async def test_outfit_without_shoes_still_shown_with_note(self) -> None:
        from bot.routers.outfits import _generate_and_show_multi_outfits

        message = AsyncMock()
        state = AsyncMock()
        items = [
            {"id": 1, "category": "bottom", "telegram_file_id": "bottom-1", "primary_color": "blue"},
            {"id": 2, "category": "top", "telegram_file_id": "top-1", "primary_color": "white"},
        ]
        with patch(
            "bot.routers.outfits.get_or_create_user",
            new=AsyncMock(return_value={}),
        ), patch(
            "bot.routers.outfits.can_generate_outfit",
            new=AsyncMock(return_value=(True, "")),
        ), patch(
            "bot.routers.outfits.outfit_image_service.render_outfit_image",
            new=AsyncMock(return_value=None),
        ), patch(
            "bot.routers.outfits.safe_answer_photo",
            new=AsyncMock(),
        ), patch(
            "bot.routers.outfits.increment_outfit_count",
            new=AsyncMock(),
        ):
            await _generate_and_show_multi_outfits(
                message=message,
                state=state,
                occasion="work_office",
                season="all",
                base_item_id=1,
                items=items,
                base_item=items[0],
                user_id=5027679117,
            )
        texts = [call.args[0] for call in message.answer.await_args_list if call.args]
        joined = "\n".join(texts)
        self.assertIn("Подбираю 3 образа", joined)
        self.assertIn("Добавь обувь, чтобы образ был полным", joined)
        self.assertNotIn("Не удалось собрать", joined)


class SaveRecognizedCategoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_photo_is_saved_as_shoes_and_card_is_russian(self) -> None:
        from bot.routers.wardrobe import _process_wardrobe_photo

        message = AsyncMock()
        message.from_user.id = 7

        async def fake_download(_file, destination):
            destination.write(b"not-an-image")

        message.bot.get_file = AsyncMock(return_value=object())
        message.bot.download = fake_download
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={"category": "bottom"})
        analysis = ItemAnalysis(
            type="ankle_boots",
            primary_color="black",
            pattern="solid",
            season="demi",
            formality="casual",
            photo_quality="good",
        )
        with patch(
            "bot.routers.wardrobe.AIAnalyzeService.analyze",
            new=AsyncMock(return_value=analysis),
        ), patch(
            "bot.routers.wardrobe.add_item",
            new=AsyncMock(return_value=11),
        ) as add_item, patch(
            "bot.routers.wardrobe.update_item_metadata",
            new=AsyncMock(),
        ), patch(
            "bot.routers.wardrobe.update_display_name",
            new=AsyncMock(),
        ):
            await _process_wardrobe_photo(message, state, "file-1")

        self.assertEqual(add_item.await_args.kwargs["category"], "shoes")
        texts = [call.args[0] for call in message.answer.await_args_list if call.args]
        joined = "\n".join(texts)
        self.assertIn("Положила в Обувь:", joined)
        self.assertNotIn("ankle_boots", joined)
        self.assertNotIn("Всё верно", joined)
        self.assertNotIn("Указать вручную", joined)
