"""images/edits по фото вещей и откат на текстовую генерацию."""

import unittest
from io import BytesIO
from unittest.mock import patch

import httpx
from PIL import Image

from services.outfit_visualization_service import (
    _MANNEQUIN_FRAME,
    _build_mannequin_prompt,
    generate_mannequin_image,
)


def _png(color: tuple[int, int, int]) -> bytes:
    image = Image.new("RGB", (12, 8), color)
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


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
        self.assertEqual(len(client.calls), 1)
        self.assertTrue(client.calls[0]["url"].endswith("/images/generations"))

    def test_text_prompt_fills_the_frame_without_color_lock(self) -> None:
        prompt = _build_mannequin_prompt("teal turtleneck")
        self.assertIn(_MANNEQUIN_FRAME, prompt)
        self.assertNotIn("COLOR LOCK", prompt)
        self.assertNotIn("hex", prompt.lower())
