"""Ядро стилиста: тело запроса, запасной путь, фото и один вызов ИИ."""

import json
import unittest
from unittest.mock import AsyncMock, patch

from services.ai_client import chat_json
from services.outfit_generation_service import OutfitResult, OutfitService


def _piece(item_id: int, category: str, file_id: str, **extra) -> dict:
    item = {
        "id": item_id,
        "category": category,
        "telegram_file_id": file_id,
        "type": extra.pop("type", category),
        "primary_color": extra.pop("primary_color", "black"),
        "formality": extra.pop("formality", "smart"),
        "season": extra.pop("season", "all"),
        "pattern": extra.pop("pattern", "solid"),
    }
    item.update(extra)
    return item


def _wardrobe() -> list[dict]:
    return [
        _piece(1, "top", "FILETOKEN_TOP", type="рубашка", primary_color="белый", material="хлопок", fit_volume="fitted"),
        _piece(2, "bottom", "FILETOKEN_BOTTOM", type="брюки", primary_color="чёрный"),
        _piece(3, "shoes", "FILETOKEN_SHOES", type="лоферы", primary_color="чёрный"),
        _piece(4, "top", "FILETOKEN_TOP_B", type="свитер", primary_color="серый", season="winter"),
    ]


class _Client:
    def __init__(self, payload: dict, usage: dict | None = None) -> None:
        self.payload = payload
        self.usage = usage
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, json=None):
        self.calls.append({"url": url, "json": json, "headers": headers or {}})
        return self

    def raise_for_status(self):
        return None

    def json(self):
        body = {"choices": [{"message": {"content": json_mod(self.payload)}}]}
        if self.usage is not None:
            body["usage"] = self.usage
        return body


def json_mod(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _answer(candidate_id: int = 1, why: str = "Спокойные цвета и прямой силуэт подходят холоду.", **extra) -> dict:
    row = {
        "candidate_id": candidate_id,
        "title_ru": "Офис",
        "why_ru": why,
        "styling_tip_ru": extra.pop("styling_tip_ru", "Подверни рукав."),
        "missing_ru": extra.pop("missing_ru", ""),
        "risk_ru": extra.pop("risk_ru", ""),
    }
    row.update(extra)
    return {"outfits": [row]}


class ChatJsonTests(unittest.IsolatedAsyncioTestCase):
    async def test_log_line_has_tokens_and_no_secret(self) -> None:
        client = _Client({"ok": True}, usage={"prompt_tokens": 12, "completion_tokens": 4})
        with patch("services.ai_client.settings.ai_api_key", "sk-secret-should-not-log"), patch(
            "services.ai_client.settings.stylist_reasoning_effort", "",
        ), patch("services.ai_client.settings.ai_use_completion_tokens", False), patch(
            "services.ai_client.ai_async_client", return_value=client,
        ), self.assertLogs("services.ai_client", level="INFO") as logs:
            parsed = await chat_json("stylist", [{"role": "user", "content": "привет"}], max_tokens=80, temperature=0.3)
        self.assertEqual(parsed, {"ok": True})
        text = "\n".join(logs.output)
        self.assertIn("stylist_call task=stylist", text)
        self.assertIn("in=12", text)
        self.assertIn("out=4", text)
        self.assertIn("vision=0", text)
        self.assertNotIn("sk-secret-should-not-log", text)
        self.assertNotIn("Bearer", text)
        self.assertNotIn("привет", text)
        self.assertIn("max_tokens", client.calls[0]["json"])
        self.assertNotIn("max_completion_tokens", client.calls[0]["json"])
        self.assertNotIn("reasoning_effort", client.calls[0]["json"])

    async def test_reasoning_and_completion_tokens_are_opt_in(self) -> None:
        client = _Client({"ok": True})
        with patch("services.ai_client.settings.stylist_model", "stylist-model"), patch(
            "services.ai_client.settings.stylist_reasoning_effort", "low",
        ), patch("services.ai_client.settings.ai_use_completion_tokens", True), patch(
            "services.ai_client.ai_async_client", return_value=client,
        ):
            await chat_json("stylist", [{"role": "user", "content": "x"}], model=None, max_tokens=50)
        body = client.calls[0]["json"]
        self.assertEqual(body["model"], "stylist-model")
        self.assertEqual(body["reasoning_effort"], "low")
        self.assertEqual(body["max_completion_tokens"], 50)
        self.assertNotIn("max_tokens", body)

    async def test_missing_usage_is_question_marks(self) -> None:
        client = _Client({"ok": True}, usage=None)
        with patch("services.ai_client.ai_async_client", return_value=client), self.assertLogs(
            "services.ai_client", level="INFO",
        ) as logs:
            await chat_json("other", [{"role": "user", "content": "x"}], model="plain-model")
        self.assertIn("in=?", "\n".join(logs.output))
        self.assertIn("out=?", "\n".join(logs.output))
        self.assertEqual(client.calls[0]["json"]["model"], "plain-model")


class CoreSelectionTests(unittest.IsolatedAsyncioTestCase):
    def _patches(self, client: _Client):
        return [
            patch("services.outfit_generation_service.settings.ai_api_key", "test-key"),
            patch("services.outfit_generation_service.settings.stylist_core_enabled", True),
            patch("services.outfit_generation_service.settings.stylist_vision", False),
            patch("services.ai_client.ai_async_client", return_value=client),
            patch("bot.storage.get_user_location", new=AsyncMock(return_value=("Казань", 55.8, 49.1))),
            patch("bot.storage.get_user_gender", new=AsyncMock(return_value="female")),
            patch("bot.storage.get_liked_items", new=AsyncMock(return_value=["FILETOKEN_TOP"])),
            patch("bot.storage.get_rejected_items", new=AsyncMock(return_value=["FILETOKEN_TOP_B"])),
            patch("bot.storage.get_recent_outfit_item_ids", new=AsyncMock(return_value=set())),
            patch(
                "services.weather_service.get_weather_snapshot",
                new=AsyncMock(return_value={"temp_c": -3, "feels_like_c": -6, "rain": True, "wind_ms": 4, "source": "open-meteo"}),
            ),
        ]

    async def _generate(self, client: _Client, **kwargs):
        managers = self._patches(client)
        for manager in managers:
            manager.start()
        try:
            return await OutfitService().generate_outfits(_wardrobe(), "work_office", "winter", 1, user_id=81, **kwargs)
        finally:
            for manager in managers:
                manager.stop()

    def _user_text(self, client: _Client) -> str:
        content = client.calls[0]["json"]["messages"][1]["content"]
        if isinstance(content, list):
            return content[0]["text"]
        return content

    async def test_request_has_context_and_no_file_id(self) -> None:
        client = _Client(_answer(), usage={"prompt_tokens": 20, "completion_tokens": 8})
        outfits = await self._generate(client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(outfits), 1)
        blob = json.dumps(client.calls[0]["json"], ensure_ascii=False)
        self.assertNotIn("FILETOKEN", blob)
        user = self._user_text(client)
        self.assertIn("-3", user)
        self.assertIn("женский", user)
        self.assertIn("рубашка", user)
        self.assertIn("Шапка", user)
        self.assertIn("лайк", user.lower())
        self.assertIn("candidate_id", user)
        self.assertIn('"ref"', user)
        self.assertEqual(outfits[0].why, "Спокойные цвета и прямой силуэт подходят холоду.")
        self.assertIn("Подверни рукав.", outfits[0].description)

    async def test_one_ai_call_on_success(self) -> None:
        client = _Client(_answer())
        old = AsyncMock(side_effect=AssertionError("второй запрос"))
        with patch.object(OutfitService, "_select_outfits_with_stylist", old):
            outfits = await self._generate(client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(outfits), 1)
        old.assert_not_awaited()

    async def test_foreign_id_duplicate_and_foreign_garment(self) -> None:
        foreign = _Client({"outfits": [{"candidate_id": 99, "why_ru": "Чужой номер."}]})
        old = AsyncMock(return_value=[OutfitResult(description="прежний", items={"top": ["FILETOKEN_TOP"]}, image_prompt="")])
        with patch.object(OutfitService, "_select_outfits_with_stylist", old):
            outfits = await self._generate(foreign)
        self.assertEqual(outfits[0].description, "прежний")
        old.assert_awaited()

        duplicate = _Client({"outfits": [
            {"candidate_id": 1, "why_ru": "Спокойные цвета держат силуэт.", "title_ru": "Офис", "styling_tip_ru": ""},
            {"candidate_id": 1, "why_ru": "Повтор.", "title_ru": "", "styling_tip_ru": ""},
        ]})
        old_dup = AsyncMock(side_effect=AssertionError("не нужен"))
        with patch.object(OutfitService, "_select_outfits_with_stylist", old_dup):
            picked = await self._generate(duplicate)
        self.assertEqual(len(picked), 1)
        old_dup.assert_not_awaited()

        blamed = _Client(_answer(why="Надень шёлковое платье поверх комплекта."))
        shown = await self._generate(blamed)
        self.assertNotIn("платье", shown[0].description.lower())
        self.assertNotIn("платье", (shown[0].why or "").lower())

    async def test_invalid_json_and_exception_use_previous_path(self) -> None:
        class Broken(_Client):
            def json(self):
                return {"choices": [{"message": {"content": "это не json"}}]}

        old = AsyncMock(return_value=[OutfitResult(description="локальный", items={"top": ["x"]}, image_prompt="")])
        with patch.object(OutfitService, "_select_outfits_with_stylist", old):
            outfits = await self._generate(Broken({"ignored": True}))
        self.assertEqual(outfits[0].description, "локальный")

        class Exploding:
            async def __aenter__(self):
                raise RuntimeError("timeout")

            async def __aexit__(self, exc_type, exc, tb):
                return False

        old2 = AsyncMock(return_value=[OutfitResult(description="после ошибки", items={"top": ["x"]}, image_prompt="")])
        with patch("services.outfit_generation_service.settings.ai_api_key", "test-key"), patch(
            "services.outfit_generation_service.settings.stylist_core_enabled", True,
        ), patch("services.outfit_generation_service.settings.stylist_vision", False), patch(
            "services.ai_client.ai_async_client", return_value=Exploding(),
        ), patch("bot.storage.get_user_location", new=AsyncMock(return_value=("Казань", None, None))), patch(
            "bot.storage.get_user_gender", new=AsyncMock(return_value=None),
        ), patch("bot.storage.get_liked_items", new=AsyncMock(return_value=[])), patch(
            "bot.storage.get_rejected_items", new=AsyncMock(return_value=[]),
        ), patch("bot.storage.get_recent_outfit_item_ids", new=AsyncMock(return_value=set())), patch(
            "services.weather_service.get_weather_snapshot", new=AsyncMock(return_value=None),
        ), patch.object(OutfitService, "_select_outfits_with_stylist", old2):
            outfits = await OutfitService().generate_outfits(_wardrobe(), "casual", "all", 1, user_id=81)
        self.assertEqual(outfits[0].description, "после ошибки")

    async def test_calls_without_new_arguments_match_disabled_core(self) -> None:
        items = _wardrobe()[:3]
        service = OutfitService()
        with patch("services.outfit_generation_service.settings.ai_api_key", ""):
            with patch("services.outfit_generation_service.settings.stylist_core_enabled", False):
                disabled = await service.generate_outfits(items, "work_office", "all", 1)
            enabled = await service.generate_outfits(items, "work_office", "all", 1)
            around = await service.generate_outfits_around_base(items, 2, "work_office", "all", 1)
        self.assertEqual(disabled[0].items, enabled[0].items)
        self.assertTrue(around)
        self.assertEqual(around[0].items["bottom"], ["FILETOKEN_BOTTOM"])


class VisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_vision_off_does_not_build_an_image(self) -> None:
        client = _Client(_answer())
        sheet = AsyncMock(return_value=b"jpeg")
        with patch("services.outfit_generation_service.settings.ai_api_key", "test-key"), patch(
            "services.outfit_generation_service.settings.stylist_vision", False,
        ), patch("services.ai_client.ai_async_client", return_value=client), patch(
            "services.stylist_vision.build_contact_sheet", sheet,
        ), patch("bot.storage.get_user_location", new=AsyncMock(return_value=("Москва", None, None))), patch(
            "bot.storage.get_user_gender", new=AsyncMock(return_value=None),
        ), patch("bot.storage.get_liked_items", new=AsyncMock(return_value=[])), patch(
            "bot.storage.get_rejected_items", new=AsyncMock(return_value=[]),
        ), patch("bot.storage.get_recent_outfit_item_ids", new=AsyncMock(return_value=set())), patch(
            "services.weather_service.get_weather_snapshot", new=AsyncMock(return_value=None),
        ):
            await OutfitService().generate_outfits(_wardrobe(), "casual", "all", 1, user_id=5, bot=object())
        sheet.assert_not_awaited()
        self.assertIsInstance(client.calls[0]["json"]["messages"][1]["content"], str)

    async def test_vision_on_sends_one_image_and_timeout_falls_back_to_text(self) -> None:
        client = _Client(_answer())
        sheet = AsyncMock(return_value=b"\xff\xd8\xff\xd9")
        common = [
            patch("services.outfit_generation_service.settings.ai_api_key", "test-key"),
            patch("services.outfit_generation_service.settings.stylist_core_enabled", True),
            patch("services.outfit_generation_service.settings.stylist_vision", True),
            patch("services.ai_client.ai_async_client", return_value=client),
            patch("bot.storage.get_user_location", new=AsyncMock(return_value=("Москва", None, None))),
            patch("bot.storage.get_user_gender", new=AsyncMock(return_value=None)),
            patch("bot.storage.get_liked_items", new=AsyncMock(return_value=[])),
            patch("bot.storage.get_rejected_items", new=AsyncMock(return_value=[])),
            patch("bot.storage.get_recent_outfit_item_ids", new=AsyncMock(return_value=set())),
            patch("services.weather_service.get_weather_snapshot", new=AsyncMock(return_value=None)),
            patch("services.stylist_vision.build_contact_sheet", sheet),
        ]
        for manager in common:
            manager.start()
        try:
            await OutfitService().generate_outfits(_wardrobe(), "casual", "all", 1, user_id=5, bot=object())
        finally:
            for manager in common:
                manager.stop()
        content = client.calls[0]["json"]["messages"][1]["content"]
        images = [part for part in content if isinstance(part, dict) and part.get("type") == "image_url"]
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertNotIn("FILETOKEN", json.dumps(content, ensure_ascii=False))

        client2 = _Client(_answer())
        with patch("services.outfit_generation_service.settings.ai_api_key", "test-key"), patch(
            "services.outfit_generation_service.settings.stylist_vision", True,
        ), patch("services.ai_client.ai_async_client", return_value=client2), patch(
            "services.stylist_vision.build_contact_sheet", new=AsyncMock(side_effect=TimeoutError()),
        ), patch("bot.storage.get_user_location", new=AsyncMock(return_value=("Москва", None, None))), patch(
            "bot.storage.get_user_gender", new=AsyncMock(return_value=None),
        ), patch("bot.storage.get_liked_items", new=AsyncMock(return_value=[])), patch(
            "bot.storage.get_rejected_items", new=AsyncMock(return_value=[]),
        ), patch("bot.storage.get_recent_outfit_item_ids", new=AsyncMock(return_value=set())), patch(
            "services.weather_service.get_weather_snapshot", new=AsyncMock(return_value=None),
        ), self.assertLogs("services.stylist_core", level="INFO") as logs:
            await OutfitService().generate_outfits(_wardrobe(), "casual", "all", 1, user_id=5, bot=object())
        self.assertIsInstance(client2.calls[0]["json"]["messages"][1]["content"], str)
        self.assertIn("stylist_vision used=0 reason=timeout", "\n".join(logs.output))

    async def test_contact_sheet_numbers_match_candidate_ids(self) -> None:
        from PIL import Image

        stamped: list[int] = []

        def remember(image, number, origin=(8, 8)):
            stamped.append(int(number))

        async def download(**kwargs):
            return Image.new("RGB", (12, 12), (20, 30, 40))

        outfits = [
            OutfitResult(description="", items={"top": ["a"], "bottom": ["b"]}, image_prompt="", candidate_id=2),
            OutfitResult(description="", items={"top": ["a"], "shoes": ["c"]}, image_prompt="", candidate_id=5),
        ]
        with patch("services.stylist_vision.stamp_number", side_effect=remember), patch(
            "services.collage_service.render_collage", return_value=Image.new("RGB", (20, 20), (1, 2, 3)),
        ), patch("services.outfit_service.OutfitImageService._load_cutout", new=AsyncMock(return_value=None)), patch(
            "services.outfit_service.OutfitImageService._download_image", new=AsyncMock(side_effect=download),
        ):
            from services.stylist_vision import build_contact_sheet

            payload = await build_contact_sheet(outfits, bot=object(), s3_items=None)
        self.assertTrue(payload.startswith(b"\xff\xd8"))
        self.assertEqual(stamped, [2, 5])
