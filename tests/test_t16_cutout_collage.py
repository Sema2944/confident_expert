"""Вырезка, коллаж, превью, дозаполнение и правки стилиста. Сеть и модель не нужны."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

try:
    import boto3  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault("boto3", MagicMock())
    sys.modules.setdefault("botocore", MagicMock())
    sys.modules.setdefault("botocore.config", MagicMock())

from PIL import Image

from services.collage_service import BG, CANVAS_H, CANVAS_W, render_collage
from services.cutout_service import cutout_png, ensure_cutout, memory_free_bytes, remove_background
from services.item_preview import item_preview
from services.outfit_generation_service import OutfitService, outfit_requirement_messages
from services.outfit_service import OutfitImageService
from services.stylist_rules import OFFICE_SHOE_MESSAGE, score_outfit, shoe_style


def _jpeg() -> bytes:
    image = Image.new("RGB", (80, 60), (180, 40, 40))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def _session(mask_value: float):
    class _Input:
        name = "input"

    class _Session:
        def get_inputs(self):
            return [_Input()]

        def run(self, _names, _feeds):
            import numpy as np

            mask = np.full((1, 1, 320, 320), mask_value, dtype="float32")
            if mask_value == 1:
                mask[:, :, 40:280, 40:280] = 1
                mask[:, :, :40, :] = 0
                mask[:, :, 280:, :] = 0
                mask[:, :, :, :40] = 0
                mask[:, :, :, 280:] = 0
            return [mask]

    return _Session()


def _rgba(color: tuple[int, int, int], size: tuple[int, int] = (200, 280)) -> Image.Image:
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    inner = Image.new("RGBA", (size[0] - 40, size[1] - 40), color + (255,))
    image.paste(inner, (20, 20))
    return image


def _piece(item_id: int, category: str, file_id: str, **extra) -> dict:
    item = {
        "id": item_id,
        "category": category,
        "telegram_file_id": file_id,
        "type": extra.pop("type", category),
        "primary_color": extra.pop("primary_color", "black"),
        "formality": extra.pop("formality", "smart"),
        "season": extra.pop("season", "all"),
        "pattern": "solid",
    }
    item.update(extra)
    return item


def _office_wardrobe() -> list[dict]:
    return [
        _piece(1, "top", "top-blue", type="turtleneck", display_name="синяя водолазка", primary_color="blue"),
        _piece(2, "top", "top-white", type="shirt", display_name="белая рубашка", primary_color="white"),
        _piece(3, "top", "top-gray", type="blouse", display_name="серая блузка", primary_color="gray"),
        _piece(4, "bottom", "pants-grey", type="trousers", display_name="серые брюки", primary_color="gray"),
        _piece(5, "bottom", "pants-black", type="trousers", display_name="чёрные брюки", primary_color="black"),
        _piece(
            6, "shoes", "boots-lace",
            type="ботинки на шнуровке",
            display_name="ботинки на шнуровке",
            primary_color="beige",
            formality="casual",
        ),
        _piece(
            7, "shoes", "boots-heel",
            type="ботильоны на каблуке",
            display_name="ботильоны на каблуке",
            primary_color="black",
        ),
        _piece(8, "shoes", "loafers", type="loafers", display_name="лоферы", primary_color="black"),
        _piece(9, "outerwear", "coat", type="coat", display_name="пальто", primary_color="navy", season="winter"),
    ]


class CutoutServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_error_bad_ratio_timeout_and_low_memory_return_none(self) -> None:
        with patch("services.cutout_service._run_model", side_effect=RuntimeError("model")):
            png, status = await remove_background(_jpeg())
        self.assertIsNone(png)
        self.assertEqual(status, "failed")

        with patch("services.cutout_service._get_session", return_value=_session(0.0)):
            png, status = await remove_background(_jpeg())
        self.assertIsNone(png)
        self.assertEqual(status, "failed")

        async def _finished(*_args, **_kwargs):
            return None, "failed"

        async def _timeout(_awaitable, _timeout):
            raise TimeoutError()

        with (
            patch("services.cutout_service.asyncio.to_thread", _finished),
            patch("services.cutout_service.asyncio.wait_for", side_effect=_timeout),
        ):
            png, status = await remove_background(_jpeg())
        await asyncio.sleep(0)
        self.assertIsNone(png)
        self.assertEqual(status, "failed")

        with patch("services.cutout_service.memory_snapshot", return_value=(1024, 512 * 1024 * 1024)):
            png, status = await remove_background(_jpeg())
        self.assertIsNone(png)
        self.assertEqual(status, "skipped_memory")

    async def test_upload_continues_when_cutout_fails(self) -> None:
        saved: dict = {}

        async def _save(_user_id, _item_id, metadata):
            saved.update(metadata)

        with (
            patch("services.cutout_service.settings.cutout_enabled", True),
            patch("services.s3_storage_service.settings.s3_access_key", "test-key"),
            patch("services.s3_storage_service.settings.s3_secret_key", "test-secret"),
            patch("services.cutout_service.remove_background", new=AsyncMock(return_value=(None, "failed"))),
            patch("bot.storage.update_item_metadata", new=_save),
        ):
            status = await ensure_cutout(1, 2, _jpeg())
        self.assertEqual(status, "failed")
        self.assertEqual(saved["cutout_status"], "failed")

    async def test_low_memory_is_skipped_and_missing_cgroup_does_not_block(self) -> None:
        with patch("services.cutout_service.os.path.isfile", return_value=False):
            self.assertIsNone(memory_free_bytes())

        def _isfile(path: str) -> bool:
            return path.endswith("memory.max") or path.endswith("memory.current")

        def _open(path: str, *args, **kwargs):
            if path.endswith("memory.max"):
                return io.StringIO(str(400 * 1024 * 1024))
            return io.StringIO(str(100 * 1024 * 1024))

        with (
            patch("services.cutout_service.os.path.isfile", side_effect=_isfile),
            patch("builtins.open", side_effect=_open),
        ):
            free = memory_free_bytes()
        self.assertIsNotNone(free)
        self.assertLess(free, 350 * 1024 * 1024)

    async def test_disabled_flag_does_not_call_cutout(self) -> None:
        runner = AsyncMock()
        with (
            patch("services.cutout_service.settings.cutout_enabled", False),
            patch("services.cutout_service.remove_background", new=runner),
        ):
            status = await ensure_cutout(1, 2, _jpeg())
        self.assertIsNone(status)
        runner.assert_not_called()

    async def test_success_saves_transparent_png(self) -> None:
        stored: dict = {}

        def _upload(user_id, item_id, png):
            stored["png"] = png
            stored["key"] = (user_id, item_id)
            return "s3://cutout"

        with patch("services.cutout_service._get_session", return_value=_session(1.0)):
            png, status = cutout_png(_jpeg())
        self.assertEqual(status, "ok")
        image = Image.open(io.BytesIO(png)).convert("RGBA")
        self.assertEqual(image.mode, "RGBA")
        self.assertLess(image.getchannel("A").getextrema()[0], 10)

        with (
            patch("services.cutout_service.settings.cutout_enabled", True),
            patch("services.s3_storage_service.settings.s3_access_key", "test-key"),
            patch("services.s3_storage_service.settings.s3_secret_key", "test-secret"),
            patch("services.s3_storage_service.s3_service.upload_cutout", side_effect=_upload),
            patch("services.cutout_service._get_session", return_value=_session(1.0)),
            patch("bot.storage.update_item_metadata", new=AsyncMock()),
        ):
            saved_status = await ensure_cutout(7, 9, _jpeg())
        self.assertEqual(saved_status, "ok")
        self.assertEqual(stored["key"], (7, 9))
        self.assertTrue(stored["png"].startswith(b"\x89PNG"))

    def test_delete_removes_cutout_object(self) -> None:
        from services.s3_storage_service import S3StorageService

        service = S3StorageService()
        client = MagicMock()
        with (
            patch.object(S3StorageService, "enabled", new=True),
            patch.object(S3StorageService, "client", new=client),
            patch("services.s3_storage_service.settings.s3_bucket", "bucket"),
        ):
            self.assertTrue(service.delete_cutout(4, 8))
        client.delete_object.assert_called_once_with(Bucket="bucket", Key="cutouts/4/8.png")

    @unittest.skipUnless(
        os.path.isfile(os.environ.get("CUTOUT_MODEL_PATH", "/opt/models/u2netp.onnx")),
        "u2netp is not installed",
    )
    def test_real_model_file_is_present(self) -> None:
        self.assertTrue(os.path.isfile(os.environ.get("CUTOUT_MODEL_PATH", "/opt/models/u2netp.onnx")))


class PreviewAndCollageTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_uses_flat_field_and_caches_file_id(self) -> None:
        item = {"id": 3, "cutout_status": "ok", "telegram_file_id": "raw-id"}
        png = io.BytesIO()
        _rgba((20, 40, 180), (120, 160)).save(png, format="PNG")
        with patch("services.s3_storage_service.s3_service.get_cutout", return_value=png.getvalue()):
            preview = await item_preview(item, 1)
        self.assertEqual(preview.filename, "item_3.jpg")
        photo = Image.open(io.BytesIO(preview.data))
        self.assertEqual(photo.size, (800, 800))
        corner = photo.getpixel((0, 0))
        self.assertTrue(all(abs(channel - expected) <= 3 for channel, expected in zip(corner, BG)))
        self.assertEqual(photo.mode, "RGB")

        cached = {"id": 3, "cutout_status": "ok", "cutout_preview": "1", "processed_file_id": "cached-id"}
        with patch("services.s3_storage_service.s3_service.get_cutout") as getter:
            again = await item_preview(cached, 1)
        getter.assert_not_called()
        self.assertEqual(again, "cached-id")

        plain = {"id": 4, "telegram_file_id": "tg-id", "processed_file_id": "old-enhanced"}
        self.assertEqual(await item_preview(plain, 1), "old-enhanced")

    def test_collage_canvas_sets_and_shadow(self) -> None:
        sets = [
            {"top": _rgba((20, 30, 40)), "bottom": _rgba((30, 30, 30), (180, 320))},
            {"top": _rgba((20, 30, 40)), "bottom": _rgba((30, 30, 30), (180, 320)), "shoes": _rgba((10, 10, 10), (140, 80))},
            {
                "outerwear": _rgba((40, 40, 50), (240, 360)),
                "top": _rgba((200, 30, 30)),
                "bottom": _rgba((30, 30, 30), (180, 320)),
                "shoes": _rgba((10, 10, 10), (140, 80)),
            },
            {
                "outerwear": _rgba((40, 40, 50), (240, 360)),
                "top": _rgba((200, 30, 30)),
                "bottom": _rgba((30, 30, 30), (180, 320)),
                "shoes": _rgba((10, 10, 10), (140, 80)),
                "accessories": _rgba((180, 150, 40), (80, 80)),
            },
        ]
        for pieces in sets:
            source = next(iter(pieces.values()))
            first = render_collage(pieces, occasion="work_office", season="winter")
            second = render_collage(pieces, occasion="work_office", season="winter")
            self.assertEqual(first.size, (CANVAS_W, CANVAS_H))
            self.assertEqual(first.getpixel((0, 0)), BG)
            self.assertEqual(first.getpixel((CANVAS_W - 1, 0)), BG)
            self.assertEqual(first.tobytes(), second.tobytes())
            self.assertEqual(source.mode, "RGBA")
            self.assertEqual(source.getchannel("A").getpixel((0, 0)), 0)
            self._assert_items_inside_margin(first)
            self._assert_shadow_is_soft(first)

    def _assert_items_inside_margin(self, image: Image.Image) -> None:
        pixels = image.load()
        for x in list(range(20)) + list(range(CANVAS_W - 20, CANVAS_W)):
            for y in range(CANVAS_H):
                red, green, blue = pixels[x, y]
                self.assertFalse(red > 180 and green < 80 and blue < 80)

    def _assert_shadow_is_soft(self, image: Image.Image) -> None:
        pixels = image.load()
        darker = []
        for y in range(80, CANVAS_H - 80, 4):
            for x in range(40, CANVAS_W - 40, 4):
                red, green, blue = pixels[x, y]
                if red < BG[0] - 8 and abs(red - green) < 12 and abs(green - blue) < 12:
                    darker.append((x, y, red))
        self.assertGreater(len(darker), 10)
        spread = max(item[2] for item in darker) - min(item[2] for item in darker)
        self.assertGreater(spread, 4)

    async def test_missing_cutout_falls_back_to_template(self) -> None:
        service = OutfitImageService()

        class _Image:
            def convert(self, _mode):
                return self

            def save(self, buffer, format="PNG"):
                buffer.write(b"template-png")

        async def _download(bot, file_id, **kwargs):
            return _Image()

        with (
            patch.object(service, "_download_image", side_effect=_download),
            patch.object(service, "_compose_outfit", return_value=_Image()) as compose,
        ):
            result = await service.render_outfit_image(
                bot=object(),
                items_payload={"top": ["top-1"], "bottom": ["bottom-1"]},
                s3_items={"top-1": (1, 10)},
            )
        self.assertEqual(result, b"template-png")
        compose.assert_called_once()

    async def test_max_render_without_s3_does_not_raise(self) -> None:
        service = OutfitImageService()
        for enabled in (False, True):
            with patch("services.outfit_service.settings_cutout_enabled", return_value=enabled):
                result = await service.render_outfit_image(
                    bot=None,
                    items_payload={"top": ["top-1"]},
                    s3_items=None,
                )
            self.assertTrue(result is None or isinstance(result, bytes))


class BackfillTests(unittest.IsolatedAsyncioTestCase):
    async def test_dry_run_apply_skip_and_one_failure(self) -> None:
        from scripts.backfill_cutouts import run

        secret = "123456:SECRET_TOKEN_VALUE"
        rows = [
            {"id": 1, "user_id": 5, "cutout_status": None, "telegram_file_id": secret},
            {"id": 2, "user_id": 5, "cutout_status": "failed", "telegram_file_id": secret},
            {"id": 3, "user_id": 5, "cutout_status": None, "telegram_file_id": secret},
        ]
        calls: list[int] = []

        async def _ok(row):
            calls.append(int(row["id"]))
            row["cutout_status"] = "ok"
            return "ok"

        dry = io.StringIO()
        await run([], loader=AsyncMock(return_value=[dict(row) for row in rows]), processor=_ok, output=dry)
        self.assertIn("total=3", dry.getvalue())
        self.assertIn("dry-run", dry.getvalue())
        self.assertEqual(calls, [])
        self.assertNotIn(secret, dry.getvalue())

        pending = [dict(row) for row in rows]
        applied = io.StringIO()
        with patch("config.settings.settings.cutout_enabled", True):
            await run(
                ["--apply", "--limit", "2", "--sleep", "0"],
                loader=AsyncMock(return_value=pending),
                processor=_ok,
                output=applied,
            )
        text = applied.getvalue()
        self.assertIn("item_id=1 status=ok", text)
        self.assertIn("item_id=2 status=ok", text)
        self.assertNotIn("item_id=3", text)
        self.assertNotIn(secret, text)
        self.assertEqual(calls, [1, 2])

        again = io.StringIO()
        with patch("config.settings.settings.cutout_enabled", True):
            await run(
                ["--apply", "--sleep", "0"],
                loader=AsyncMock(return_value=pending),
                processor=_ok,
                output=again,
            )
        self.assertIn("total=1", again.getvalue())
        self.assertIn("item_id=3 status=ok", again.getvalue())
        self.assertNotIn("item_id=1", again.getvalue())
        self.assertEqual(calls, [1, 2, 3])

        failing = [
            {"id": 10, "user_id": 5, "cutout_status": "failed", "telegram_file_id": secret},
            {"id": 11, "user_id": 5, "cutout_status": None, "telegram_file_id": secret},
        ]

        async def _boom(row):
            if row["id"] == 10:
                raise RuntimeError("boom")
            return "ok"

        broken = io.StringIO()
        with patch("config.settings.settings.cutout_enabled", True):
            await run(
                ["--apply", "--sleep", "0"],
                loader=AsyncMock(return_value=failing),
                processor=_boom,
                output=broken,
            )
        broken_text = broken.getvalue()
        self.assertIn("item_id=10 status=error", broken_text)
        self.assertIn("item_id=11 status=ok", broken_text)
        self.assertNotIn(secret, broken_text)

        stopped = io.StringIO()
        with patch("config.settings.settings.cutout_enabled", False):
            code = await run(
                ["--apply", "--sleep", "0"],
                loader=AsyncMock(return_value=[dict(row) for row in rows]),
                processor=_ok,
                output=stopped,
            )
        self.assertEqual(code, 2)
        self.assertIn("включи CUTOUT_ENABLED=true", stopped.getvalue())
        self.assertNotIn("status=failed", stopped.getvalue())
        self.assertEqual(calls, [1, 2, 3])


class StylistShoeAndDiversityTests(unittest.IsolatedAsyncioTestCase):
    def test_office_rejects_rough_shoes_and_keeps_heeled_boots(self) -> None:
        shirt = _piece(1, "top", "shirt", type="shirt", primary_color="white")
        trousers = _piece(2, "bottom", "pants", type="trousers", primary_color="black")
        lace = _piece(
            3, "shoes", "lace",
            type="ботинки на шнуровке",
            display_name="бежевые ботинки на шнуровке",
            formality="casual",
        )
        heel = _piece(
            4, "shoes", "heel",
            type="ботильоны на каблуке на шнуровке",
            display_name="чёрные ботильоны",
        )
        sneakers = _piece(5, "shoes", "sn", type="кроссовки", display_name="кроссовки")
        trek = _piece(6, "shoes", "trek", type="треккинговые ботинки", display_name="треккинг")
        self.assertEqual(shoe_style(heel), "smart")
        self.assertEqual(shoe_style({**lace, "shoe_style": "formal"}), "smart")
        for occasion in ("work_office", "interview"):
            for shoes in (lace, sneakers, trek):
                result = score_outfit([shirt, trousers, shoes], occasion=occasion, season="all")
                self.assertTrue(result.rejected, shoes["type"])
                self.assertIn("грубая обувь", result.issues[0])
            allowed = score_outfit([shirt, trousers, heel], occasion=occasion, season="winter")
            self.assertFalse(allowed.rejected)
        walk = score_outfit([shirt, trousers, lace], occasion="walk", season="all")
        self.assertFalse(walk.rejected)

    async def test_office_outfits_drop_rough_shoes_or_say_so(self) -> None:
        wardrobe = _office_wardrobe()
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            outfits = await OutfitService().generate_outfits(
                wardrobe, occasion="work_office", season="all", count=3,
            )
        self.assertGreaterEqual(len(outfits), 1)
        for outfit in outfits:
            self.assertNotIn("boots-lace", outfit.items.get("shoes", []))
        rough_only = [item for item in wardrobe if item["id"] != 7 and item["id"] != 8]
        message_items = rough_only
        _blockers, note = outfit_requirement_messages(message_items, "work_office")
        self.assertEqual(note, OFFICE_SHOE_MESSAGE)
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            rough_outfits = await OutfitService().generate_outfits(
                rough_only, occasion="work_office", season="all", count=3,
            )
        for outfit in rough_outfits:
            self.assertNotIn("boots-lace", outfit.items.get("shoes", []))

    async def test_auto_base_varies_tops_and_user_base_stays(self) -> None:
        wardrobe = _office_wardrobe()
        service = OutfitService()
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            auto = await service.generate_outfits_around_base(
                wardrobe, base_item_id=1, occasion="work_office", season="all", count=3, base_is_auto=True,
            )
            locked = await service.generate_outfits_around_base(
                wardrobe, base_item_id=1, occasion="work_office", season="all", count=3, base_is_auto=False,
            )
            plain = await service.generate_outfits(wardrobe, occasion="work_office", season="all", count=3)
            short = await service.generate_outfits_around_base(
                [item for item in wardrobe if item["id"] != 3],
                base_item_id=1,
                occasion="casual",
                season="all",
                count=3,
                base_is_auto=True,
            )
        auto_tops = {outfit.items.get("top", [None])[0] for outfit in auto}
        self.assertEqual(len(auto), 3)
        self.assertEqual(len(auto_tops), 3)
        self.assertEqual(len(locked), 3)
        self.assertTrue(all(outfit.items.get("top") == ["top-blue"] for outfit in locked))
        bottoms = {tuple(outfit.items.get("bottom") or []) for outfit in locked}
        shoes = {tuple(outfit.items.get("shoes") or []) for outfit in locked}
        self.assertGreater(len(bottoms | shoes), 1)
        plain_tops = [outfit.items.get("top", [None])[0] for outfit in plain]
        self.assertEqual(len(plain), 3)
        self.assertLess(plain_tops.count(plain_tops[0]), 3)
        self.assertGreaterEqual(len(short), 1)

    def test_enhance_button_hidden_when_cutout_is_ok(self) -> None:
        from bot.routers.wardrobe import _item_actions_keyboard

        shown = _item_actions_keyboard(1, cutout_ok=False)
        hidden = _item_actions_keyboard(1, cutout_ok=True)
        shown_text = [button.text for row in shown.inline_keyboard for button in row]
        hidden_text = [button.text for row in hidden.inline_keyboard for button in row]
        self.assertIn("✨ Улучшить фото", shown_text)
        self.assertNotIn("✨ Улучшить фото", hidden_text)

    def test_plain_boots_and_lace_up_are_rough_for_office(self) -> None:
        shirt = _piece(1, "top", "shirt", type="shirt", primary_color="white")
        trousers = _piece(2, "bottom", "pants", type="trousers", primary_color="black")
        rejected = [
            _piece(3, "shoes", "a", type="boots", display_name="бежевые ботинки"),
            _piece(4, "shoes", "b", type="ankle boots", display_name="ботинки"),
            _piece(5, "shoes", "c", type="lace-up boots", display_name="boots"),
        ]
        allowed = [
            _piece(6, "shoes", "d", type="Chelsea boots", display_name="ботинки"),
            _piece(7, "shoes", "e", type="boots", display_name="чёрные ботинки на высоком каблуке"),
            _piece(8, "shoes", "f", type="ботильоны", display_name="ботильоны на шнуровке"),
        ]
        self.assertEqual(shoe_style(rejected[2]), "rough")
        for occasion in ("work_office", "interview"):
            for shoes in rejected:
                result = score_outfit([shirt, trousers, shoes], occasion=occasion, season="all")
                self.assertTrue(result.rejected, shoes["type"])
                self.assertEqual(result.reject_reason, "office_rough_shoes")
            for shoes in allowed:
                result = score_outfit([shirt, trousers, shoes], occasion=occasion, season="all")
                self.assertFalse(result.rejected, shoes["display_name"])
        walk = score_outfit([shirt, trousers, rejected[0]], occasion="walk", season="all")
        self.assertFalse(walk.rejected)

    async def test_old_beige_boots_are_not_in_office_outfits(self) -> None:
        wardrobe = [
            _piece(1, "top", "top-blue", type="turtleneck", display_name="синяя водолазка", primary_color="blue"),
            _piece(2, "top", "top-white", type="shirt", display_name="белая рубашка", primary_color="white"),
            _piece(3, "top", "top-gray", type="blouse", display_name="серая блузка", primary_color="gray"),
            _piece(4, "bottom", "pants-grey", type="trousers", display_name="серые брюки", primary_color="gray"),
            _piece(5, "bottom", "pants-black", type="trousers", display_name="чёрные брюки", primary_color="black"),
            _piece(6, "shoes", "boots-plain", type="boots", display_name="бежевые ботинки", primary_color="beige", formality="casual"),
            _piece(7, "shoes", "boots-heel", type="ботильоны на каблуке", display_name="ботильоны на каблуке", primary_color="black"),
            _piece(8, "shoes", "loafers", type="loafers", display_name="лоферы", primary_color="black"),
            _piece(9, "outerwear", "coat", type="coat", display_name="пальто", primary_color="navy", season="winter"),
        ]
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            outfits = await OutfitService().generate_outfits(
                wardrobe, occasion="work_office", season="winter", count=3,
            )
        self.assertEqual(len(outfits), 3)
        for outfit in outfits:
            self.assertNotIn("boots-plain", outfit.items.get("shoes", []))


class ReviewFixTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_flag_does_not_read_or_retry_cutout(self) -> None:
        service = OutfitImageService()
        getter = MagicMock()
        ensure = AsyncMock()
        with (
            patch("services.outfit_service.settings_cutout_enabled", return_value=False),
            patch("services.s3_storage_service.s3_service.get_cutout", getter),
            patch("services.cutout_service.ensure_cutout", ensure),
            patch.object(service, "_download_image", new=AsyncMock(return_value=None)),
        ):
            await service.render_outfit_image(
                bot=object(),
                items_payload={"top": ["top-1"]},
                s3_items={"top-1": (1, 2, "")},
            )
            await service.render_outfit_image(
                bot=object(),
                items_payload={"top": ["top-1"]},
                s3_items={"top-1": (1, 2, "failed")},
            )
        getter.assert_not_called()
        ensure.assert_not_called()

    async def test_failed_cutout_is_not_retried_when_enabled(self) -> None:
        service = OutfitImageService()
        getter = MagicMock()
        ensure = AsyncMock()
        with (
            patch("services.outfit_service.settings_cutout_enabled", return_value=True),
            patch("services.s3_storage_service.s3_service.get_cutout", getter),
            patch("services.cutout_service.ensure_cutout", ensure),
            patch.object(service, "_download_image", new=AsyncMock(return_value=None)),
        ):
            await service.render_outfit_image(
                bot=object(),
                items_payload={"top": ["top-1"]},
                s3_items={"top-1": (1, 2, "failed", "1")},
            )
        getter.assert_not_called()
        ensure.assert_not_called()

    def test_missing_cutout_key_is_not_an_error(self) -> None:
        from services.s3_storage_service import S3StorageService

        class _Missing(Exception):
            def __init__(self) -> None:
                super().__init__("missing")
                self.response = {
                    "Error": {"Code": "NoSuchKey"},
                    "ResponseMetadata": {"HTTPStatusCode": 404},
                }

        service = S3StorageService()
        client = MagicMock()
        client.get_object.side_effect = _Missing()
        with (
            patch.object(S3StorageService, "enabled", new=True),
            patch.object(S3StorageService, "client", new=client),
            patch("services.s3_storage_service.settings.s3_bucket", "bucket"),
            self.assertLogs("services.s3_storage_service", level="DEBUG") as captured,
        ):
            self.assertIsNone(service.get_cutout(1, 2))
        self.assertFalse(any(record.levelno >= logging.ERROR for record in captured.records))

    async def test_side_paths_do_not_download_or_upload_when_disabled(self) -> None:
        from bot.routers.wardrobe import _persist_item_photo, _save_photo_for_cutout
        from services.s3_storage_service import S3StorageService, s3_service

        bot = AsyncMock()
        with (
            patch("config.settings.settings.cutout_enabled", False),
            patch.object(s3_service, "upload_photo") as upload,
        ):
            await _save_photo_for_cutout(1, 2, b"album-bytes")
            await _save_photo_for_cutout(1, 2, bot=bot, file_id="file-1")
        bot.get_file.assert_not_called()
        upload.assert_not_called()

        seen: dict = {}

        def _upload(_user_id, _item_id, data, compress=True):
            seen["compress"] = compress
            seen["data"] = data
            return "http://s3/photo"

        with (
            patch.object(S3StorageService, "enabled", new=True),
            patch.object(s3_service, "_compress_photo", return_value=b"jpeg-once"),
            patch.object(s3_service, "upload_photo", side_effect=_upload),
            patch("bot.routers.wardrobe.update_photo_url", new=AsyncMock()),
            patch("services.cutout_service.ensure_cutout", new=AsyncMock(return_value="ok")),
        ):
            await _persist_item_photo(1, 2, b"raw")
        self.assertEqual(seen["data"], b"jpeg-once")
        self.assertFalse(seen["compress"])

    async def test_enhance_refuses_when_cutout_exists(self) -> None:
        from bot.routers.wardrobe import enhance_wardrobe_item

        callback = AsyncMock()
        callback.data = "item:enhance:3"
        callback.from_user.id = 9
        callback.message.bot.get_file = AsyncMock()
        with (
            patch(
                "bot.routers.wardrobe.get_items",
                new=AsyncMock(return_value=[{"id": 3, "cutout_status": "ok", "telegram_file_id": "tg"}]),
            ),
            patch("bot.routers.wardrobe.update_processed_file_id", new=AsyncMock()) as update,
        ):
            await enhance_wardrobe_item(callback)
        update.assert_not_called()
        callback.message.bot.get_file.assert_not_called()
        self.assertIn("уже улучшено вырезкой", callback.message.answer.await_args.args[0])
