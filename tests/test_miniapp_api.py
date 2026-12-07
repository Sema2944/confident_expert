"""API Mini App: свои вещи, фото, удаление и экран образа."""

import inspect
import json
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from bot.routers.wardrobe import wardrobe_board_keyboard
from bot.storage import (
    add_item,
    clear_user_items,
    get_items,
    get_outfit_history,
    init_storage,
    set_user_gender,
)
from config.settings import settings
from miniapp.auth import issue_session
from miniapp.server import register_miniapp
from services.outfit_generation_service import OutfitResult
from services.outfit_screen import reset_screens


def _token(user_id: int, platform: str = "telegram") -> str:
    return issue_session(platform, user_id)


class MiniappApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await init_storage()
        reset_screens()
        self.user_id = 564642101
        self.other_id = 564642102
        await clear_user_items(self.user_id)
        await clear_user_items(self.other_id)
        self._telegram = settings.bot_token
        self._max = settings.max_bot_token
        self._enabled = settings.miniapp_enabled
        settings.bot_token = "123456:TEST_TELEGRAM_TOKEN"
        settings.max_bot_token = "test-max-token"
        settings.miniapp_enabled = False
        app = web.Application()
        register_miniapp(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await clear_user_items(self.user_id)
        await clear_user_items(self.other_id)
        settings.bot_token = self._telegram
        settings.max_bot_token = self._max
        settings.miniapp_enabled = self._enabled
        reset_screens()
        await self.client.close()

    def _headers(self, user_id: int | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {_token(user_id or self.user_id)}"}

    async def _add(self, user_id: int, category: str, file_id: str, **kwargs) -> int:
        return await add_item(
            user_id=user_id,
            category=category,
            telegram_file_id=file_id,
            photo_url=kwargs.get("photo_url"),
            display_name=kwargs.get("display_name"),
        )

    async def test_page_has_csp_and_health_routes_stay(self) -> None:
        response = await self.client.get("/miniapp/")
        text = await response.text()
        self.assertEqual(response.status, 200)
        policy = response.headers["Content-Security-Policy"]
        self.assertIn("https://telegram.org", policy)
        self.assertIn("https://st.max.ru", policy)
        self.assertIn("Гардероб", text)
        self.assertNotIn("initData=", str(response.url))
        source = inspect.getsource(__import__("bot.webhook_main", fromlist=["main"]).main)
        self.assertIn('add_get("/", health)', source)
        self.assertIn('add_post("/yookassa/webhook", yookassa_webhook)', source)

    async def test_wardrobe_requires_session_and_hides_storage_fields(self) -> None:
        denied = await self.client.get("/miniapp/api/wardrobe")
        self.assertEqual(denied.status, 401)
        secret_url = "https://storage.example/private/photos/secret-object.jpg"
        secret_file = "tg-file-secret-5646421"
        own = await self._add(self.user_id, "top", secret_file, photo_url=secret_url, display_name="Рубашка")
        await self._add(self.other_id, "top", "other-file", photo_url=secret_url, display_name="Чужая")
        response = await self.client.get("/miniapp/api/wardrobe?section=top", headers=self._headers())
        body = await response.json()
        raw = json.dumps(body, ensure_ascii=False)
        self.assertEqual(response.status, 200)
        self.assertEqual([item["id"] for item in body["items"]], [own])
        self.assertEqual(body["sections"][0]["label"], "Все")
        self.assertEqual(body["sections"][1]["label"], "Верх")
        self.assertNotIn("photo_url", raw)
        self.assertNotIn("telegram_file_id", raw)
        self.assertNotIn(secret_url, raw)
        self.assertNotIn(secret_file, raw)
        foreign = await self.client.get(f"/miniapp/api/items/{own}", headers=self._headers(self.other_id))
        self.assertEqual(foreign.status, 404)

    async def test_photo_is_proxied_for_owner_only(self) -> None:
        own = await self._add(self.user_id, "top", "tg-photo-owner", display_name="Топ")
        jpeg = b"\xff\xd8\xff\xd9"
        with patch("services.s3_storage_service.s3_service") as s3:
            s3.get_cutout.return_value = None
            s3.get_photo.return_value = jpeg
            own_photo = await self.client.get(
                f"/miniapp/api/photos/items/{own}",
                headers=self._headers(),
            )
            own_bytes = await own_photo.read()
            foreign = await self.client.get(
                f"/miniapp/api/photos/items/{own}?t={_token(self.other_id)}",
            )
        self.assertEqual(own_photo.status, 200)
        self.assertEqual(own_photo.content_type, "image/jpeg")
        self.assertEqual(own_bytes, jpeg)
        self.assertEqual(foreign.status, 404)
        called_users = [call.args[0] for call in s3.get_photo.call_args_list]
        self.assertNotIn(self.other_id, called_users)

    async def test_delete_and_clear_touch_only_own_items_and_s3(self) -> None:
        first = await self._add(self.user_id, "top", "del-1", display_name="Одна")
        second = await self._add(self.user_id, "bottom", "del-2", display_name="Две")
        foreign = await self._add(self.other_id, "top", "del-foreign", display_name="Чужая")
        with patch("services.s3_storage_service.s3_service") as s3:
            denied = await self.client.post(
                "/miniapp/api/items/delete",
                headers=self._headers(),
                json={"ids": [foreign]},
            )
            self.assertEqual(denied.status, 404)
            s3.delete_photo.assert_not_called()
            removed = await self.client.post(
                "/miniapp/api/items/delete",
                headers=self._headers(),
                json={"ids": [first, foreign]},
            )
            self.assertEqual(removed.status, 200)
            self.assertEqual((await removed.json())["deleted"], [first])
            s3.delete_photo.assert_called_once_with(self.user_id, first)
            s3.delete_cutout.assert_called_once_with(self.user_id, first)
        self.assertEqual([item["id"] for item in await get_items(self.user_id)], [second])
        self.assertEqual([item["id"] for item in await get_items(self.other_id)], [foreign])
        with patch("services.s3_storage_service.s3_service") as s3:
            cleared = await self.client.post("/miniapp/api/wardrobe/clear", headers=self._headers())
            self.assertEqual(cleared.status, 200)
            s3.delete_photo.assert_called_once_with(self.user_id, second)
            s3.delete_cutout.assert_called_once_with(self.user_id, second)
        self.assertEqual(await get_items(self.user_id), [])
        self.assertEqual([item["id"] for item in await get_items(self.other_id)], [foreign])

class OutfitScreenTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        await init_storage()
        reset_screens()
        self.user_id = 564642201
        await clear_user_items(self.user_id)
        self._telegram = settings.bot_token
        self._max = settings.max_bot_token
        settings.bot_token = "123456:TEST_TELEGRAM_TOKEN"
        settings.max_bot_token = "test-max-token"
        from bot.storage import _connect, _ph

        async with _connect() as db:
            await db.execute(
                f"UPDATE user_profiles SET gender = NULL WHERE user_id = {_ph(1)}",
                (self.user_id,),
            )
            await db.commit()
        self.top_id = await add_item(
            user_id=self.user_id, category="top", telegram_file_id="top-file", display_name="Рубашка",
        )
        await add_item(
            user_id=self.user_id, category="bottom", telegram_file_id="bottom-file", display_name="Брюки",
        )
        app = web.Application()
        register_miniapp(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.headers = {"Authorization": f"Bearer {_token(self.user_id)}"}

    async def asyncTearDown(self) -> None:
        await clear_user_items(self.user_id)
        settings.bot_token = self._telegram
        settings.max_bot_token = self._max
        reset_screens()
        await self.client.close()

    def _patches(self, generate, can, increment):
        from services import outfit_screen

        outfit = OutfitResult(
            description="Спокойный образ",
            items={"top": ["secret-file-id-not-for-client"]},
            image_prompt="",
            why="Спокойно",
        )
        generate.return_value = [outfit]
        return [
            patch("services.outfit_screen.detect_season_for_user", new=AsyncMock(return_value=("summer", ""))),
            patch.object(outfit_screen.outfit_service, "generate_outfits_around_base", new=generate),
            patch("services.outfit_screen.outfit_image_service.render_outfit_image", new=AsyncMock(return_value=b"\x89PNG\r\n\x1a\n")),
            patch("services.outfit_screen.can_generate_outfit", new=can),
            patch("services.outfit_screen.increment_outfit_count", new=increment),
        ]

    async def test_gender_question_blocks_generation(self) -> None:
        generate = AsyncMock()
        can = AsyncMock(return_value=(True, ""))
        increment = AsyncMock()
        with self._patches(generate, can, increment)[0], self._patches(generate, can, increment)[1]:
            response = await self.client.post(
                "/miniapp/api/outfits",
                headers=self.headers,
                json={"occasion": "walk", "base_item_id": self.top_id},
            )
        body = await response.json()
        self.assertIn("Перед подбором скажи, какой силуэт тебе ближе.", body["question"])
        generate.assert_not_awaited()
        increment.assert_not_awaited()

    async def test_generate_other_gaps_and_save(self) -> None:
        await set_user_gender(self.user_id, "unspecified")
        order: list[str] = []

        async def can(user_id: int):
            order.append("can")
            return True, ""

        generate = AsyncMock()

        async def remember_generate(*args, **kwargs):
            order.append("gen")
            return [OutfitResult(
                description="Спокойный образ",
                items={"top": ["secret-file-id-not-for-client"]},
                image_prompt="",
                why="Спокойно",
            )]

        generate.side_effect = remember_generate

        async def increment(user_id: int):
            order.append("inc")

        with self._patches(generate, can, increment)[0], \
                self._patches(generate, can, increment)[1], \
                self._patches(generate, can, increment)[2], \
                self._patches(generate, can, increment)[3], \
                self._patches(generate, can, increment)[4]:
            created = await self.client.post(
                "/miniapp/api/outfits",
                headers=self.headers,
                json={"occasion": "walk", "base_item_id": self.top_id},
            )
            created_body = await created.json()
            self.assertEqual(created.status, 200)
            self.assertNotIn("secret-file-id-not-for-client", json.dumps(created_body))
            outfit_id = created_body["outfits"][0]["outfit_id"]
            self.assertEqual(created_body["outfits"][0]["title"], "Образ 1/1")
            image = await self.client.get(
                f"/miniapp/api/outfits/{outfit_id}/image?t={_token(self.user_id)}",
            )
            self.assertEqual(image.status, 200)
            foreign = await self.client.get(
                f"/miniapp/api/outfits/{outfit_id}/image",
                headers={"Authorization": f"Bearer {_token(self.other_id if hasattr(self, 'other_id') else 564642299)}"},
            )
            self.assertEqual(foreign.status, 404)
            missing = await self.client.post(
                "/miniapp/api/outfits/does-not-exist/save",
                headers=self.headers,
            )
            self.assertEqual(missing.status, 404)
            saved = await self.client.post(f"/miniapp/api/outfits/{outfit_id}/save", headers=self.headers)
            self.assertEqual(saved.status, 200)
            history = await get_outfit_history(self.user_id)
            self.assertTrue(history)
            self.assertIn("secret-file-id-not-for-client", history[0]["outfit_items"])
            with patch(
                "services.outfit_screen.suggest_missing_pieces",
                return_value=[{"title": "Обувь", "query": "обувь"}],
            ) as gaps:
                gap_response = await self.client.post(
                    f"/miniapp/api/outfits/{outfit_id}/gaps",
                    headers=self.headers,
                )
            self.assertEqual(gap_response.status, 200)
            gaps.assert_called_once()
            self.assertEqual((await gap_response.json())["items"][0]["title"], "Обувь")
            other = await self.client.post("/miniapp/api/outfits/other", headers=self.headers)
            self.assertEqual(other.status, 200)
            self.assertTrue((await other.json())["outfits"])
        self.assertEqual(order, ["can", "gen", "inc", "can", "gen", "inc"])

    async def test_other_stops_when_limit_is_spent(self) -> None:
        await set_user_gender(self.user_id, "female")
        generate = AsyncMock(return_value=[OutfitResult(
            description="Первый",
            items={"top": ["secret-file-id-not-for-client"]},
            image_prompt="",
        )])
        calls = {"n": 0}

        async def can(user_id: int):
            calls["n"] += 1
            if calls["n"] == 1:
                return True, ""
            return False, "Лимит образов"

        increment = AsyncMock()
        with self._patches(generate, can, increment)[0], \
                self._patches(generate, can, increment)[1], \
                self._patches(generate, can, increment)[2], \
                self._patches(generate, can, increment)[3], \
                self._patches(generate, can, increment)[4], \
                patch("bot.routers.payment.club_paywall", new=AsyncMock(return_value=("Лимит образов", None))), \
                patch("bot.storage.record_paywall_hit", new=AsyncMock()):
            created = await self.client.post(
                "/miniapp/api/outfits",
                headers=self.headers,
                json={"occasion": "date", "base_item_id": self.top_id},
            )
            self.assertEqual(created.status, 200)
            other = await self.client.post("/miniapp/api/outfits/other", headers=self.headers)
            body = await other.json()
        self.assertTrue(body.get("paywall"))
        self.assertEqual(body["text"], "Лимит образов")
        self.assertEqual(generate.await_count, 1)
        increment.assert_awaited_once()

    async def test_mannequin_stops_on_the_same_limit_as_the_bot(self) -> None:
        await set_user_gender(self.user_id, "male")
        generate = AsyncMock(return_value=[OutfitResult(
            description="Первый",
            items={"top": ["secret-file-id-not-for-client"]},
            image_prompt="",
        )])
        can = AsyncMock(return_value=(True, ""))
        increment = AsyncMock()
        draw = AsyncMock()
        with self._patches(generate, can, increment)[0], \
                self._patches(generate, can, increment)[1], \
                self._patches(generate, can, increment)[2], \
                self._patches(generate, can, increment)[3], \
                self._patches(generate, can, increment)[4], \
                patch("services.outfit_screen.can_generate_mannequin", new=AsyncMock(return_value=(False, "Лимит образов"))), \
                patch("services.outfit_visualization_service.generate_mannequin_image", new=draw), \
                patch("bot.routers.payment.club_paywall", new=AsyncMock(return_value=("Лимит образов", None))), \
                patch("bot.storage.record_paywall_hit", new=AsyncMock()):
            created = await self.client.post(
                "/miniapp/api/outfits",
                headers=self.headers,
                json={"occasion": "walk", "base_item_id": self.top_id},
            )
            outfit_id = (await created.json())["outfits"][0]["outfit_id"]
            response = await self.client.post(
                f"/miniapp/api/outfits/{outfit_id}/mannequin",
                headers=self.headers,
                json={},
            )
            body = await response.json()
        self.assertTrue(body.get("paywall"))
        self.assertIn("Образ на манекене входит в клуб.", body["text"])
        self.assertIn("Лимит образов", body["text"])
        draw.assert_not_awaited()


class MiniappFlagTests(unittest.TestCase):
    def test_disabled_flag_does_not_change_board_keyboard(self) -> None:
        previous = settings.miniapp_enabled
        try:
            settings.miniapp_enabled = False
            keyboard = wardrobe_board_keyboard(
                category=None,
                page=0,
                page_count=1,
                page_items=[{"id": 5, "display_name": "Шапка"}],
                selecting=False,
                selected_ids=set(),
            )
            buttons = [button for row in keyboard.inline_keyboard for button in row]
            self.assertFalse(any(button.web_app for button in buttons))
            self.assertNotIn("Открыть гардероб", [button.text for button in buttons])
            settings.miniapp_enabled = True
            enabled = wardrobe_board_keyboard(
                category=None,
                page=0,
                page_count=1,
                page_items=[{"id": 5, "display_name": "Шапка"}],
                selecting=False,
                selected_ids=set(),
            )
            opened = [button for row in enabled.inline_keyboard for button in row if button.web_app]
            self.assertEqual(len(opened), 1)
            self.assertEqual(opened[0].text, "Открыть гардероб")
            self.assertTrue(opened[0].web_app.url.startswith("https://"))
        finally:
            settings.miniapp_enabled = previous
