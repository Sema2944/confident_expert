"""Просвет между штанинами чистится без модели. Белая вещь на белом фоне остаётся."""

import io
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from services.cutout_service import _clear_closed_background_gaps, cutout_png

_BG = (245, 243, 240)
_NAVY = (30, 40, 90)


def _pants(*, closed: bool) -> tuple[np.ndarray, np.ndarray]:
    height, width = 180, 140
    rgb = np.empty((height, width, 3), dtype=np.uint8)
    rgb[:] = _BG
    alpha = np.zeros((height, width), dtype=np.float32)
    rgb[40:170, 20:120] = _NAVY
    alpha[40:170, 20:120] = 1
    gap_bottom = 140 if closed else 170
    rgb[90:gap_bottom, 62:78] = _BG
    alpha[90:gap_bottom, 62:78] = 1
    rgb[48:52, 30:34] = _BG
    alpha[48:52, 30:34] = 1
    return rgb, alpha


class ClosedGapTests(unittest.TestCase):
    def test_closed_gap_becomes_transparent_and_fabric_stays(self) -> None:
        rgb, alpha = _pants(closed=True)
        cleaned = _clear_closed_background_gaps(rgb, alpha)
        self.assertEqual(float(cleaned[100, 70]), 0.0)
        self.assertEqual(float(cleaned[100, 40]), 1.0)
        self.assertEqual(float(cleaned[100, 100]), 1.0)
        self.assertEqual(float(cleaned[50, 32]), 1.0)
        self.assertEqual(float(cleaned[10, 10]), 0.0)
        self.assertEqual(float(cleaned[160, 70]), 1.0)

    def test_open_gap_and_white_clothes_stay(self) -> None:
        rgb, alpha = _pants(closed=False)
        cleaned = _clear_closed_background_gaps(rgb, alpha)
        self.assertEqual(float(cleaned[120, 70]), 1.0)
        self.assertEqual(float(cleaned[100, 40]), 1.0)

        white = np.full((120, 100, 3), 250, dtype=np.uint8)
        white_alpha = np.zeros((120, 100), dtype=np.float32)
        white_alpha[30:90, 25:75] = 1
        kept = _clear_closed_background_gaps(white, white_alpha)
        self.assertTrue(np.all(kept[30:90, 25:75] == 1))
        self.assertTrue(np.all(kept[:30, :] == 0))

    def test_large_enclosed_white_region_is_kept(self) -> None:
        rgb = np.full((220, 220, 3), 250, dtype=np.uint8)
        alpha = np.zeros((220, 220), dtype=np.float32)
        rgb[15:205, 15:205] = _NAVY
        alpha[15:205, 15:205] = 1
        rgb[30:190, 30:190] = (250, 250, 250)
        alpha[30:190, 30:190] = 1
        cleaned = _clear_closed_background_gaps(rgb, alpha)
        self.assertTrue(np.all(cleaned[30:190, 30:190] == 1))
        self.assertEqual(float(cleaned[20, 20]), 1.0)


class CutoutWiringTests(unittest.TestCase):
    def test_cutout_png_cleans_the_mask_before_crop(self) -> None:
        image = Image.new("RGB", (80, 100), _BG)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        seen: dict[str, tuple[int, ...]] = {}

        def fake_model(_tensor):
            mask = np.zeros((320, 320), dtype=np.float32)
            mask[40:280, 80:240] = 1
            return mask

        def fake_clean(rgb, alpha):
            seen["rgb"] = rgb.shape
            seen["alpha"] = alpha.shape
            return alpha

        with (
            patch("services.cutout_service._run_model", side_effect=fake_model),
            patch("services.cutout_service._clear_closed_background_gaps", side_effect=fake_clean),
        ):
            png, status = cutout_png(buffer.getvalue())
        self.assertEqual(status, "ok")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(seen["rgb"], (100, 80, 3))
        self.assertEqual(seen["alpha"], (100, 80))
