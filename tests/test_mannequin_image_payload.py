import base64
import logging
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from config.settings import Settings
from services.outfit_visualization_service import _generate_with_openai


class ImageModelDefaultTests(unittest.TestCase):
    def test_default_model_is_dalle3(self) -> None:
        self.assertEqual(Settings.model_fields["image_model"].default, "dall-e-3")
        example = Path(".env.example").read_text(encoding="utf-8")
        self.assertIn("IMAGE_MODEL=dall-e-3", example)


class _FakeClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.payload = None
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        self.calls.append({"url": url, "json": json})
        self.payload = json
        if self.error:
            raise self.error
        return self.response

    async def get(self, url):
        self.calls.append({"url": url})
        return self.response


class _JsonResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = ""
        self.request = httpx.Request("POST", "https://api.openai.com/v1/images/generations")

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("error", request=self.request, response=self)

    @property
    def content(self):
        return b"from-url"


def _http_error(status_code, payload):
    request = httpx.Request("POST", "https://api.openai.com/v1/images/generations")
    response = httpx.Response(status_code, json=payload, request=request)
    return httpx.HTTPStatusError("error", request=request, response=response)


class MannequinImagePayloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._settings = patch.multiple(
            "services.outfit_visualization_service.settings",
            image_api_key="test-image-key",
            image_api_base="https://api.openai.com/v1",
            image_model="dall-e-3",
        )
        self._settings.start()
        self.addCleanup(self._settings.stop)

    async def _posted(self, model: str, prompt: str = "red coat"):
        encoded = base64.b64encode(b"png-bytes").decode()
        client = _FakeClient(response=_JsonResponse({"data": [{"b64_json": encoded}]}))
        with patch(
            "services.outfit_visualization_service.settings.image_model",
            model,
        ), patch(
            "services.outfit_visualization_service.ai_async_client",
            return_value=client,
        ):
            image = await _generate_with_openai(prompt)
        self.assertEqual(image, b"png-bytes")
        self.assertEqual(len(client.calls), 1)
        self.assertTrue(client.calls[0]["url"].endswith("/images/generations"))
        return client.payload

    async def test_dalle3_size_quality_and_b64(self) -> None:
        payload = await self._posted("dall-e-3")
        self.assertEqual(payload["model"], "dall-e-3")
        self.assertEqual(payload["size"], "1792x1024")
        self.assertEqual(payload["quality"], "standard")
        self.assertNotIn("response_format", payload)
        self.assertEqual(payload["n"], 1)

    async def test_dalle2_square_without_response_format(self) -> None:
        payload = await self._posted("dall-e-2")
        self.assertEqual(payload["size"], "1024x1024")
        self.assertNotIn("response_format", payload)
        self.assertNotIn("quality", payload)

    async def test_flux_uses_resolution_tier_not_pixels(self) -> None:
        for model in ("black-forest-labs/flux-3-image-klein", "flux-3-image-klein"):
            payload = await self._posted(model)
            self.assertEqual(payload["resolution"], "1K")
            self.assertEqual(payload["aspect_ratio"], "3:4")
            self.assertNotIn("size", payload)
            self.assertNotIn("quality", payload)
            self.assertNotIn("response_format", payload)
            self.assertEqual(payload["n"], 1)

    async def test_openai_gpt_image_2_keeps_pixel_size(self) -> None:
        payload = await self._posted("openai/gpt-image-2")
        self.assertEqual(payload["size"], "1024x1536")
        self.assertNotIn("resolution", payload)
        self.assertNotIn("aspect_ratio", payload)
        self.assertNotIn("response_format", payload)
        self.assertNotIn("quality", payload)

    async def test_gpt_image_uses_portrait_size_without_response_format(self) -> None:
        payload = await self._posted("gpt-image-1")
        self.assertEqual(payload["size"], "1024x1536")
        self.assertNotIn("response_format", payload)
        self.assertNotIn("quality", payload)

    async def test_dalle3_prompt_is_truncated_to_4000(self) -> None:
        payload = await self._posted("dall-e-3", prompt="x" * 4500)
        self.assertEqual(len(payload["prompt"]), 4000)

    async def test_url_without_b64_is_downloaded(self) -> None:
        client = _FakeClient(response=_JsonResponse({"data": [{"url": "https://example.test/img.png"}]}))
        with patch(
            "services.outfit_visualization_service.ai_async_client",
            return_value=client,
        ):
            image = await _generate_with_openai("coat")
        self.assertIsInstance(image, bytes)
        self.assertEqual(image, b"from-url")
        self.assertNotIn("b64_json", client.calls[0]["json"])
        self.assertEqual(client.calls[1]["url"], "https://example.test/img.png")

    async def test_invalid_model_logs_name_and_returns_none(self) -> None:
        error = _http_error(400, {
            "error": {
                "message": "The model 'gpt-image-1' does not exist.",
                "code": "invalid_value",
                "param": "model",
            }
        })
        client = _FakeClient(error=error)
        with patch(
            "services.outfit_visualization_service.settings.image_model",
            "gpt-image-1",
        ), patch(
            "services.outfit_visualization_service.ai_async_client",
            return_value=client,
        ), self.assertLogs("services.outfit_visualization_service", level=logging.ERROR) as logs:
            image = await _generate_with_openai("coat")
        self.assertIsNone(image)
        logged = logs.output[0]
        self.assertIn("gpt-image-1", logged)
        self.assertIn("does not exist", logged)
        self.assertIn("invalid_value", logged)
