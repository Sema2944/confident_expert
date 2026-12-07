"""Подпись образа — нейтральное описание и мягкий совет, без упрёка."""

import unittest
from unittest.mock import patch

from services.outfit_generation_service import OutfitService
from services.outfit_text_check import caption_without_blame
from services.stylist_rules import score_outfit

_BLAME = (
    "Сочетание слабее обычного",
    "слишком разного уровня",
    "не хватает верхней",
    "спорят между собой",
    "перегружают образ",
    "сливаются",
    "не совпадает с поводом",
    "лишняя для лета",
)


def _piece(item_id: int, category: str, file_id: str, **extra) -> dict:
    item = {
        "id": item_id,
        "category": category,
        "telegram_file_id": file_id,
        "type": extra.pop("type", category),
        "primary_color": extra.pop("primary_color", "black"),
        "formality": extra.pop("formality", "casual"),
        "season": extra.pop("season", "all"),
        "pattern": "solid",
        "display_name": extra.pop("display_name", None),
    }
    item.update(extra)
    return item


class CaptionToneTests(unittest.TestCase):
    def test_issue_phrases_are_advice(self) -> None:
        items = [
            _piece(1, "top", "shirt", type="shirt", primary_color="white", formality="office"),
            _piece(2, "bottom", "skirt", type="skirt", primary_color="green", formality="casual"),
            _piece(3, "shoes", "sneakers", type="sneakers", primary_color="purple", formality="sport"),
        ]
        result = score_outfit(items, occasion="casual", season="winter")
        self.assertTrue(result.issues)
        joined = " ".join(result.issues)
        for phrase in _BLAME:
            self.assertNotIn(phrase, joined)
        self.assertTrue(any("верхн" in issue.lower() for issue in result.issues))

    def test_harsh_text_becomes_names_and_advice(self) -> None:
        items = [_piece(1, "top", "shirt", type="shirt", display_name="Белая рубашка")]
        text = caption_without_blame(
            items,
            "Сочетание слабее обычного.\nВещи слишком разного уровня формальности.",
            ["Добавь верхнюю одежду на зиму — пальто, куртку или пуховик."],
        )
        self.assertNotIn("слабее обычного", text)
        self.assertNotIn("слишком разного", text)
        self.assertIn("рубашк", text.lower())
        self.assertIn("Добавь верхнюю одежду", text)

    def test_calm_model_text_stays(self) -> None:
        kept = caption_without_blame(
            [],
            "Рубашка и брюки спокойно сидят вместе.",
            ["Сблизь вещи по случаю: замени более строгую или более свободную."],
        )
        self.assertEqual(kept, "Рубашка и брюки спокойно сидят вместе.")


class GeneratedCaptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_low_outfit_caption_has_no_blame(self) -> None:
        items = [
            _piece(1, "top", "shirt", type="shirt", primary_color="white", formality="office", display_name="Белая рубашка"),
            _piece(2, "bottom", "skirt", type="skirt", primary_color="green", formality="casual", display_name="Зелёная юбка"),
            _piece(3, "shoes", "sneakers", type="sneakers", primary_color="purple", formality="sport"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            outfits = await OutfitService().generate_outfits(items, "casual", "winter", 1)
        self.assertTrue(outfits)
        text = outfits[0].description
        for phrase in _BLAME:
            self.assertNotIn(phrase, text)
        self.assertTrue("рубашк" in text.lower() or "юбк" in text.lower() or "Добавь" in text)
