"""Подпись на всех коллажах — одна: «@shkaf_rabotaet · AI-стилист»."""

import unittest
from pathlib import Path

from services import collage_service, photo_template_service
from services.font_loader import load_font

ROOT = Path(__file__).resolve().parents[1]
COLLAGE_SOURCES = ("services/collage_service.py", "services/photo_template_service.py")


class CollageSignatureTests(unittest.TestCase):
    def test_both_collages_share_signature(self) -> None:
        self.assertEqual(photo_template_service.COLLAGE_SIGNATURE, "@shkaf_rabotaet · AI-стилист")
        self.assertEqual(collage_service.FOOTER, photo_template_service.COLLAGE_SIGNATURE)

    def test_no_bot_handle_in_collage_code(self) -> None:
        for rel in COLLAGE_SOURCES:
            self.assertNotIn("@wardrobe_24_bot", (ROOT / rel).read_text(encoding="utf-8"), rel)

    def test_signature_fits_and_has_glyphs(self) -> None:
        font = load_font(20, bold=False)
        self.assertLessEqual(font.getlength(collage_service.FOOTER), collage_service.CANVAS_W - 120)
        notdef = bytes(font.getmask("\uffff"))
        missing = [ch for ch in set(collage_service.FOOTER) if ch != " " and bytes(font.getmask(ch)) == notdef]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
