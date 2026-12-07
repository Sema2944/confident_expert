"""Пол в диалоге: манекен и подбор, без колонки в профиле."""

import unittest
from unittest.mock import AsyncMock, patch

from bot.keyboards import gender_keyboard, menu_keyboard
from bot.navigation import LEGACY_WARDROBE_TEXTS, WARDROBE_MENU_TEXT, is_main_menu_text
from bot.routers.outfits import gender_chosen, start_occasion
from services.gender_fit import item_fits_viewer
from services.outfit_generation_service import OutfitService
from services.outfit_visualization_service import _build_mannequin_prompt


def _piece(item_id, category, file_id, **extra):
    item = {
        "id": item_id,
        "category": category,
        "telegram_file_id": file_id,
        "type": extra.pop("type", category),
        "display_name": extra.pop("display_name", file_id),
        "primary_color": "black",
        "formality": "casual",
        "gender_hint": extra.pop("gender_hint", "unknown"),
    }
    item.update(extra)
    return item


class GenderFitTests(unittest.TestCase):
    def test_male_skips_dresses_skirts_leggings_and_female_hint(self) -> None:
        self.assertFalse(item_fits_viewer(_piece(1, "onepiece", "dress", type="dress"), "male"))
        self.assertFalse(item_fits_viewer(_piece(2, "bottom", "skirt", type="skirt"), "male"))
        self.assertFalse(item_fits_viewer(_piece(3, "bottom", "legs", type="leggings", display_name="Леггинсы"), "male"))
        self.assertFalse(item_fits_viewer(_piece(4, "top", "blouse", type="shirt", gender_hint="female"), "male"))
        self.assertTrue(item_fits_viewer(_piece(5, "top", "shirt", type="shirt", gender_hint="male"), "male"))

    def test_male_keeps_dress_shirt_and_dress_shoes(self) -> None:
        shirt = _piece(1, "top", "ws", type="shirt", display_name="White dress shirt")
        shoes = _piece(2, "shoes", "bs", type="shoes", display_name="Black dress shoes")
        self.assertTrue(item_fits_viewer(shirt, "male"))
        self.assertTrue(item_fits_viewer(shoes, "male"))
        self.assertFalse(item_fits_viewer(_piece(3, "onepiece", "bd", type="dress", display_name="Black dress"), "male"))
        self.assertFalse(item_fits_viewer(_piece(4, "onepiece", "pl", type="onepiece", display_name="платье"), "male"))
        self.assertFalse(item_fits_viewer(_piece(5, "bottom", "sk", type="bottom", display_name="юбка"), "male"))
        named = _piece(6, "onepiece", "md", type="dress", display_name="Black dress", gender_hint="male")
        self.assertTrue(item_fits_viewer(named, "male"))

    def test_female_skips_explicit_male_pieces(self) -> None:
        self.assertFalse(item_fits_viewer(_piece(1, "accessory", "tie", type="tie", display_name="Галстук"), "female"))
        self.assertFalse(item_fits_viewer(_piece(2, "top", "shirt", type="shirt", gender_hint="male"), "female"))
        self.assertTrue(item_fits_viewer(_piece(3, "bottom", "skirt", type="skirt"), "female"))

    def test_unspecified_does_not_guess(self) -> None:
        skirt = _piece(1, "bottom", "skirt", type="skirt")
        self.assertTrue(item_fits_viewer(skirt, None))
        self.assertTrue(item_fits_viewer(skirt, "unspecified"))

    def test_male_prompt_is_one_masculine_figure(self) -> None:
        prompt = _build_mannequin_prompt("wool coat", "male").lower()
        self.assertIn("one mannequin", prompt)
        self.assertIn("masculine", prompt)
        self.assertIn("no dress", prompt)
        self.assertNotIn("two mannequins", prompt)

    def test_wardrobe_button_has_no_dress_and_old_label_still_opens(self) -> None:
        flat = [button.text for row in menu_keyboard().keyboard for button in row]
        self.assertIn(WARDROBE_MENU_TEXT, flat)
        self.assertTrue(all("👗" not in text for text in flat))
        self.assertTrue(is_main_menu_text("👗 Мой гардероб"))
        self.assertIn("👗 Мой гардероб", LEGACY_WARDROBE_TEXTS)
        labels = [button.text for row in gender_keyboard().inline_keyboard for button in row]
        self.assertEqual(labels, ["Мужской", "Женский", "Не указывать"])


class GenderFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_outfit_asks_once_before_generation(self) -> None:
        message = AsyncMock()
        message.from_user.id = 5
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        state.update_data = AsyncMock()
        with patch("bot.routers.outfits.is_location_confirmed", new=AsyncMock(return_value=True)), patch(
            "bot.routers.outfits.get_or_create_user", new=AsyncMock(return_value={"user_id": 5}),
        ), patch(
            "bot.routers.outfits._generate_from_occasion", new=AsyncMock(),
        ) as generate:
            await start_occasion(message, state, "walk", user_id=5)
        generate.assert_not_awaited()
        self.assertIn("силуэт", message.answer.await_args.args[0])

    async def test_male_outfit_does_not_include_a_skirt(self) -> None:
        items = [
            _piece(1, "top", "shirt", type="shirt"),
            _piece(2, "bottom", "skirt", type="skirt", display_name="Юбка"),
            _piece(3, "bottom", "pants", type="trousers", display_name="Брюки"),
            _piece(4, "shoes", "loafers", type="loafers"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            outfits = await OutfitService().generate_outfits(items, "walk", "all", 3, viewer_gender="male")
        self.assertTrue(outfits)
        for outfit in outfits:
            self.assertNotIn("skirt", outfit.items.get("bottom", []))
            self.assertNotIn("dress", [fid for fids in outfit.items.values() for fid in fids])

    async def test_chosen_gender_is_kept_in_dialog_state(self) -> None:
        callback = AsyncMock()
        callback.data = "gender:male"
        callback.from_user.id = 5
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={"pending_gender_action": {}})
        state.update_data = AsyncMock()
        with patch("bot.routers.outfits.set_user_gender", new=AsyncMock(return_value=True)):
            await gender_chosen(callback, state)
        state.update_data.assert_awaited()
        self.assertEqual(state.update_data.await_args.kwargs["viewer_gender"], "male")
