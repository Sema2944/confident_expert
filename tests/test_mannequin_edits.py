"""images/edits по фото вещей и откат на текстовую генерацию."""

import unittest
from io import BytesIO
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

from services.outfit_visualization_service import (
    _DO_NOT_CHANGE_GARMENTS,
    _MANNEQUIN_FRAME,
    _build_edit_prompt,
    _build_mannequin_prompt,
    _horizontal_collage,
    _jpeg_max_side,
    _should_retry_edits_with_collage,
    cutout_on_white,
    describe_items_for_mannequin,
    garment_attribute_line,
    generate_mannequin_image,
    mannequin_user_caption,
)

_BFL_SMALL_REFERENCE = (
    '{"error": {"message": "Black Forest Labs requires input_references of at least 256x256 pixels; '
    'input_references[2] is 247x320.", "type": "invalid_request_error"}}'
)


def _png(color: tuple[int, int, int], size: tuple[int, int] = (12, 8)) -> bytes:
    image = Image.new("RGB", size, color)
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _size(blob: bytes) -> tuple[int, int]:
    return Image.open(BytesIO(blob)).size


def _ok_response() -> httpx.Response:
    request = httpx.Request("POST", "https://api.openai.com/v1/images/edits")
    response = httpx.Response(
        200,
        json={"data": [{"b64_json": "aGVsbG8="}], "usage": {"total_tokens": 3}},
        request=request,
    )
    return response


def _error(status: int, message: str, url: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", url)
    response = httpx.Response(status, text=message, request=request)
    return httpx.HTTPStatusError("error", request=request, response=response)


class _Scripted:
    def __init__(self, events):
        self.events = list(events)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None, data=None, files=None):
        self.calls.append({
            "url": url,
            "headers": headers or {},
            "json": json,
            "data": data,
            "files": files,
        })
        event = self.events.pop(0)
        if isinstance(event, Exception):
            raise event
        return event

    async def get(self, url):
        self.calls.append({"url": url, "headers": {}, "json": None, "data": None, "files": None})
        event = self.events.pop(0)
        if isinstance(event, Exception):
            raise event
        return event


class MannequinEditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._settings = patch.multiple(
            "services.outfit_visualization_service.settings",
            image_api_key="test-image-key",
            image_api_base="https://api.openai.com/v1",
            image_model="black-forest-labs/flux-3-image-klein",
            image_use_references=True,
            replicate_api_token=None,
        )
        self._settings.start()
        self.addCleanup(self._settings.stop)
        self.references = [("top", _png((20, 140, 180))), ("bottom", _png((18, 90, 110)))]

    async def test_flux_edits_send_several_files_without_pixel_size(self) -> None:
        client = _Scripted([_ok_response()])
        with patch("services.outfit_visualization_service.ai_async_client", return_value=client):
            image = await generate_mannequin_image(
                "wool turtleneck and trousers",
                is_premium=True,
                references=self.references,
            )
        self.assertEqual(image, b"hello")
        self.assertEqual(image.path, "edits")
        self.assertEqual(image.references, 2)
        self.assertEqual(len(client.calls), 1)
        call = client.calls[0]
        self.assertTrue(call["url"].endswith("/images/edits"))
        names = [item[0] for item in call["files"]]
        self.assertGreaterEqual(len(names), 2)
        self.assertTrue(all(name == "image[]" for name in names))
        self.assertEqual(call["data"]["resolution"], "1K")
        self.assertEqual(call["data"]["aspect_ratio"], "3:4")
        self.assertNotIn("size", call["data"])
        self.assertNotIn("quality", call["data"])
        self.assertNotIn("Content-Type", call["headers"])
        self.assertNotIn("content-type", call["headers"])
        self.assertIn("category: top, bottom", call["data"]["prompt"])
        self.assertIn(_MANNEQUIN_FRAME, call["data"]["prompt"])
        self.assertIn(_DO_NOT_CHANGE_GARMENTS, call["data"]["prompt"])
        self.assertTrue(call["files"][0][1][1].startswith(b"\xff\xd8"))

    async def test_second_edit_400_falls_back_to_generations(self) -> None:
        edits_url = "https://api.openai.com/v1/images/edits"
        client = _Scripted([
            _error(400, '{"error":{"message":"Unknown parameter image[]"}}', edits_url),
            _error(400, '{"error":{"message":"image collage rejected"}}', edits_url),
            _ok_response(),
        ])
        with patch("services.outfit_visualization_service.ai_async_client", return_value=client):
            image = await generate_mannequin_image(
                "wool turtleneck",
                is_premium=True,
                references=self.references,
            )
        self.assertEqual(image, b"hello")
        self.assertEqual(len(client.calls), 3)
        self.assertTrue(client.calls[0]["url"].endswith("/images/edits"))
        self.assertTrue(all(item[0] == "image[]" for item in client.calls[0]["files"]))
        self.assertTrue(client.calls[1]["url"].endswith("/images/edits"))
        self.assertEqual([item[0] for item in client.calls[1]["files"]], ["image"])
        self.assertTrue(client.calls[2]["url"].endswith("/images/generations"))
        self.assertNotIn("size", client.calls[2]["json"])
        self.assertEqual(client.calls[2]["json"]["aspect_ratio"], "3:4")

    async def test_disabled_references_go_straight_to_generations(self) -> None:
        client = _Scripted([_ok_response()])
        with patch(
            "services.outfit_visualization_service.settings.image_use_references",
            False,
        ), patch(
            "services.outfit_visualization_service.ai_async_client",
            return_value=client,
        ):
            image = await generate_mannequin_image(
                "wool turtleneck",
                is_premium=True,
                references=self.references,
            )
        self.assertEqual(image, b"hello")
        self.assertEqual(image.path, "generations")
        self.assertEqual(image.references, 0)
        self.assertEqual(len(client.calls), 1)
        self.assertTrue(client.calls[0]["url"].endswith("/images/generations"))

    async def test_empty_description_and_failed_edits_skip_generations(self) -> None:
        edits_url = "https://api.openai.com/v1/images/edits"
        client = _Scripted([_error(400, '{"error":{"message":"invalid model"}}', edits_url)])
        replicate = AsyncMock(return_value=b"replicate")
        with patch(
            "services.outfit_visualization_service.settings.replicate_api_token", "r8-test"
        ), patch(
            "services.outfit_visualization_service.ai_async_client", return_value=client
        ), patch(
            "services.outfit_visualization_service._generate_with_replicate", new=replicate
        ):
            for premium in (True, False):
                image = await generate_mannequin_image("  ", is_premium=premium, references=self.references)
                self.assertIsNone(image)
                client.events.append(_error(400, '{"error":{"message":"invalid model"}}', edits_url))
        self.assertTrue(all(call["url"].endswith("/images/edits") for call in client.calls))
        replicate.assert_not_awaited()

    async def test_empty_description_without_edits_path_skips_generations(self) -> None:
        client = _Scripted([_ok_response()])
        with patch(
            "services.outfit_visualization_service.settings.image_use_references", False
        ), patch("services.outfit_visualization_service.ai_async_client", return_value=client):
            image = await generate_mannequin_image("", is_premium=True, references=self.references)
        self.assertIsNone(image)
        self.assertEqual(client.calls, [])

    async def test_input_references_400_retries_with_collage(self) -> None:
        edits_url = "https://api.openai.com/v1/images/edits"
        client = _Scripted([_error(400, _BFL_SMALL_REFERENCE, edits_url), _ok_response()])
        with patch("services.outfit_visualization_service.ai_async_client", return_value=client):
            image = await generate_mannequin_image("", is_premium=True, references=self.references)
        self.assertEqual(image, b"hello")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual([item[0] for item in client.calls[1]["files"]], ["image"])

    def test_text_prompt_fills_the_frame_without_color_lock(self) -> None:
        """Старый запрет слов COLOR LOCK оставлен. Новый запрет — отдельной фразой про крой."""
        prompt = _build_mannequin_prompt("teal turtleneck")
        edit = _build_edit_prompt("teal turtleneck", ["top", "bottom"])
        self.assertIn(_MANNEQUIN_FRAME, prompt)
        self.assertNotIn("COLOR LOCK", prompt)
        self.assertNotIn("COLOR LOCK", edit)
        self.assertNotIn("hex", prompt.lower())
        self.assertIn(_DO_NOT_CHANGE_GARMENTS, prompt)
        self.assertIn(_DO_NOT_CHANGE_GARMENTS, edit)

    def test_attribute_line_uses_saved_fields_and_skips_unknown(self) -> None:
        line = garment_attribute_line([
            {
                "category": "top",
                "type": "shirt",
                "primary_color": "olive",
                "secondary_color": "gray",
                "pattern": "vertical stripes",
                "pattern_scale": "thin",
                "fit_volume": "relaxed",
                "length": "unknown",
                "material": "unknown",
                "lightness": "unknown",
            },
            {
                "category": "bottom",
                "type": "jeans",
                "primary_color": "blue",
                "pattern": "unknown",
                "fit_volume": "relaxed",
                "length": "high rise",
                "material": "denim",
            },
            {"category": "shoes", "type": "unknown", "primary_color": "unknown"},
        ])
        self.assertIn("top: olive-gray shirt, thin vertical stripes, relaxed fit", line)
        self.assertIn("bottom: blue jeans, relaxed fit, high rise, denim", line)
        self.assertNotIn("unknown", line.lower())
        self.assertNotIn("shoes", line)
        prompt = _build_mannequin_prompt("outfit", garment_lock=line)
        edit = _build_edit_prompt("outfit", ["top"], garment_lock=line)
        self.assertIn(line, prompt)
        self.assertIn(line, edit)

    def test_long_description_keeps_lock_and_color_ban(self) -> None:
        from services.outfit_visualization_service import (
            _MAX_PROMPT_LENGTH,
            _edit_fields,
            openai_image_payload,
        )

        line = garment_attribute_line([
            {
                "category": "top",
                "type": "shirt",
                "primary_color": "olive",
                "fit_volume": "relaxed",
            },
        ])
        description = "x" * 5000
        prompt = _build_mannequin_prompt(description, garment_lock=line)
        edit = _build_edit_prompt(description, ["top", "bottom"], garment_lock=line)
        for text in (prompt, edit):
            self.assertLessEqual(len(text), _MAX_PROMPT_LENGTH)
            self.assertIn(line, text)
            self.assertIn("Do not change the color", text)
        payload = openai_image_payload("dall-e-3", prompt)
        fields = _edit_fields("gpt-image-1", edit)
        self.assertLessEqual(len(payload["prompt"]), _MAX_PROMPT_LENGTH)
        self.assertIn(line, payload["prompt"])
        self.assertIn("Do not change the color", payload["prompt"])
        self.assertIn(line, fields["prompt"])
        self.assertIn("Do not change the color", fields["prompt"])

    def test_caption_marks_only_the_text_path(self) -> None:
        from services.outfit_visualization_service import MannequinImage

        edits = MannequinImage(b"img", "edits", 2)
        text = MannequinImage(b"img", "generations", 0)
        self.assertTrue(mannequin_user_caption(edits).startswith("Твой образ на манекене"))
        self.assertNotIn("стилизация", mannequin_user_caption(edits))
        self.assertIn("Это стилизация по описанию", mannequin_user_caption(text))
        self.assertIn("Цвет и крой могут немного отличаться", mannequin_user_caption(text))

    async def test_cutout_reference_is_placed_on_white(self) -> None:
        source = Image.new("RGBA", (8, 6), (0, 0, 0, 0))
        source.putpixel((3, 2), (20, 90, 40, 255))
        raw = BytesIO()
        source.save(raw, format="PNG")
        bot = AsyncMock()
        with patch("services.s3_storage_service.s3_service.get_cutout", return_value=raw.getvalue()), patch(
            "services.outfit_visualization_service.settings.ai_api_key",
            "",
        ):
            brief = await describe_items_for_mannequin(
                bot,
                {"top": ["file-1"]},
                wardrobe_items=[{"id": 7, "telegram_file_id": "file-1", "category": "top"}],
                user_id=4,
            )
        bot.get_file.assert_not_called()
        self.assertEqual(len(brief.references), 1)
        placed = Image.open(BytesIO(brief.references[0][1])).convert("RGB")
        self.assertEqual(placed.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(placed.getpixel((3, 2)), (20, 90, 40))
        self.assertEqual(cutout_on_white(raw.getvalue())[:8], b"\x89PNG\r\n\x1a\n")

    def test_prompt_is_one_figure_not_a_pair(self) -> None:
        from services.outfit_visualization_service import _build_edit_prompt

        texts = (
            _MANNEQUIN_FRAME,
            _build_mannequin_prompt("teal turtleneck"),
            _build_edit_prompt("teal turtleneck", ["top", "bottom"]),
        )
        for text in texts:
            lowered = text.lower()
            self.assertIn("one mannequin", lowered)
            self.assertIn("one figure", lowered)
            self.assertIn("not two", lowered)
            self.assertIn("not a pair", lowered)
            self.assertNotIn("two mannequins", lowered)
            self.assertNotIn("two identical", lowered)
        front = _build_mannequin_prompt("coat").lower()
        self.assertIn("front view", front)
        self.assertNotIn("side by side", front)


class ReferencePreparationTests(unittest.TestCase):
    def test_small_frame_is_upscaled_to_256_keeping_ratio(self) -> None:
        width, height = _size(_jpeg_max_side(_png((10, 10, 10), (247, 320))))
        self.assertGreaterEqual(min(width, height), 256)
        self.assertLessEqual(max(width, height), 1024)
        self.assertAlmostEqual(width / height, 247 / 320, delta=0.01)

    def test_medium_frame_is_not_enlarged(self) -> None:
        self.assertEqual(_size(_jpeg_max_side(_png((10, 10, 10), (800, 600)))), (800, 600))

    def test_large_frame_still_fits_1024(self) -> None:
        width, height = _size(_jpeg_max_side(_png((10, 10, 10), (3000, 2000))))
        self.assertEqual(max(width, height), 1024)
        self.assertGreaterEqual(min(width, height), 256)

    def test_collage_of_small_frames_has_min_side_256(self) -> None:
        frames = [_png((10, 10, 10), (247, 320)), _png((90, 90, 90), (120, 160))]
        width, height = _size(_horizontal_collage(frames))
        self.assertGreaterEqual(min(width, height), 256)
        self.assertLessEqual(max(width, height), 1024)

    def test_long_collage_keeps_width_1024_and_height_256(self) -> None:
        frames = [_png((10, 10, 10), (1024, 768)) for _ in range(5)]
        width, height = _size(_horizontal_collage(frames))
        self.assertLessEqual(width, 1024)
        self.assertGreaterEqual(height, 256)


class CollageRetryConditionTests(unittest.TestCase):
    def test_reference_errors_retry(self) -> None:
        self.assertNotIn("image", _BFL_SMALL_REFERENCE.lower())
        self.assertTrue(_should_retry_edits_with_collage(400, _BFL_SMALL_REFERENCE))
        self.assertTrue(_should_retry_edits_with_collage(400, '{"error":{"message":"Unknown parameter image[]"}}'))

    def test_other_errors_do_not_retry(self) -> None:
        self.assertFalse(_should_retry_edits_with_collage(400, '{"error":{"message":"invalid model"}}'))
        self.assertFalse(_should_retry_edits_with_collage(400, '{"error":{"message":"Billing hard limit has been reached"}}'))
        self.assertFalse(_should_retry_edits_with_collage(500, _BFL_SMALL_REFERENCE))
        self.assertFalse(_should_retry_edits_with_collage(429, "image rate limit"))
