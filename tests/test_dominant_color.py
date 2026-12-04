"""Измеренный цвет вещи и COLOR LOCK в промпте манекена."""

import unittest
from io import BytesIO

from PIL import Image

from bot.utils.dominant_color import (
    extract_dominant_hex,
    format_color_lock,
    hex_to_color_description,
)
from services.outfit_visualization_service import _build_mannequin_prompt


def _png(color: tuple[int, int, int], *, background: tuple[int, int, int] = (255, 255, 255)) -> bytes:
    image = Image.new("RGB", (120, 120), background)
    swatch = Image.new("RGB", (80, 80), color)
    image.paste(swatch, (20, 20))
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _channels(hex_color: str) -> tuple[int, int, int]:
    raw = hex_color.lstrip("#")
    return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)


class DominantColorTests(unittest.TestCase):
    def test_teal_on_white_stays_near_the_swatch(self) -> None:
        found = extract_dominant_hex(_png((0x1A, 0x5F, 0x6B)))
        self.assertIsNotNone(found)
        got = _channels(found)
        expected = (0x1A, 0x5F, 0x6B)
        for actual, target in zip(got, expected):
            self.assertLessEqual(abs(actual - target), 16)

    def test_light_gray_on_white_is_not_dropped(self) -> None:
        found = extract_dominant_hex(_png((0xB0, 0xB0, 0xB0)))
        self.assertIsNotNone(found)
        self.assertNotEqual(found.upper(), "#FFFFFF")
        got = _channels(found)
        for actual in got:
            self.assertLessEqual(abs(actual - 0xB0), 16)
            self.assertLessEqual(actual, 230)

    def test_solid_white_has_no_garment_color(self) -> None:
        image = Image.new("RGB", (80, 80), (255, 255, 255))
        buf = BytesIO()
        image.save(buf, format="PNG")
        self.assertIsNone(extract_dominant_hex(buf.getvalue()))

    def test_teal_description_is_deep_and_blue_family(self) -> None:
        text = hex_to_color_description("#1A5F6B").lower()
        self.assertTrue("deep" in text or "dark" in text)
        self.assertTrue("teal" in text or "blue" in text)

    def test_color_lock_names_both_garments_and_forbids_lightening(self) -> None:
        text = format_color_lock([("top", "#1A5F6B"), ("bottom", "#165A68")])
        self.assertIn("#1A5F6B", text)
        self.assertIn("#165A68", text)
        self.assertIn("top:", text)
        self.assertIn("bottom:", text)
        self.assertIn("do not lighten", text.lower())

    def test_mannequin_prompt_keeps_hex_and_forbids_lightening(self) -> None:
        description = format_color_lock([("top", "#1A5F6B"), ("bottom", "#165A68")])
        prompt = _build_mannequin_prompt(description)
        self.assertIn("#1A5F6B", prompt)
        self.assertIn("#165A68", prompt)
        self.assertIn("do not lighten", prompt.lower())
        self.assertIn("FRONT view", prompt)
        self.assertIn("3/4 SIDE view", prompt)
