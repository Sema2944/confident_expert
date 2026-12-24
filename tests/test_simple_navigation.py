"""Простое меню, выход из шагов, подбор без лишних вопросов."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot import storage
from bot.keyboards import (
    capsule_delete_confirm_keyboard,
    city_skip_keyboard,
    location_request_keyboard,
    menu_keyboard,
    occasion_keyboard,
    outfit_choice_keyboard,
)
from bot.main import global_error_handler
from bot.navigation import MENU_UPDATED_TEXT, USER_ERROR_TEXT, USER_ERROR_TEXT_GENERIC
from bot.routers.feedback import save_feedback, unhandled_callback_query
from bot.routers.menu import cmd_start, handle_city_text, legacy_menu_button
from bot.routers.outfits import (
    _generate_and_show_multi_outfits,
    _generate_from_occasion,
    buy_outfit,
    buy_outfit_number,
    capsule_optional,
    change_base,
    outfit_from_item,
    start_occasion,
)
from bot.routers.survey import survey_free_text
from bot.routers.wardrobe import (
    _item_detail_keyboard,
    capsule_create_name_handler,
    capsule_delete_handler,
    capsule_delete_no,
    capsule_delete_yes,
    handle_price_input,
    rename_wardrobe_item,
    upload_photo_prompt,
)
from bot.states import BotStates
from bot.storage import init_storage
from services.outfit_generation_service import OutfitResult
from services.outfit_text_check import WINTER_OFFICE_FEW_WARM


class _State:
    def __init__(self, **data):
        self.state = None
        self.data = dict(data)

    async def clear(self):
        self.data = {}
        self.state = None

    async def set_state(self, value):
        self.state = value

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)


def _texts(message) -> list[str]:
    found = []
    for call in message.answer.await_args_list:
        if call.args:
            found.append(str(call.args[0]))
    return found


class MenuKeyboardTests(unittest.TestCase):
    def test_main_menu_is_six_buttons_in_two_columns_plus_invite(self) -> None:
        rows = [[button.text for button in row] for row in menu_keyboard().keyboard]
        self.assertEqual(
            rows,
            [
                ["✨ Собрать образ", "📸 Добавить вещь"],
                ["🗄 Мой гардероб", "💊 Капсулы"],
                ["🔥 Тренды", "💎 Подписка"],
                ["👭 Пригласить подругу"],
            ],
        )
        flat = [text for row in rows for text in row]
        self.assertNotIn("⚙️ Ещё", flat)
        self.assertNotIn("🏠 Меню", flat)

    def test_occasion_and_city_skip_are_inline(self) -> None:
        occasion = occasion_keyboard()
        self.assertTrue(occasion.inline_keyboard)
        labels = [button.text for row in occasion.inline_keyboard for button in row]
        self.assertIn("🏢 Работа/офис", labels)
        self.assertNotIn("🏠 Меню", labels)
        self.assertFalse(hasattr(occasion, "keyboard") and not occasion.inline_keyboard)

        skip = city_skip_keyboard()
        button = skip.inline_keyboard[0][0]
        self.assertEqual(button.text, "Пропустить (Москва)")
        self.assertEqual(button.callback_data, "city:skip")

    def test_location_keyboard_is_temporary_and_keeps_menu(self) -> None:
        rows = location_request_keyboard().keyboard
        self.assertTrue(rows[0][0].request_location)
        menu_rows = [[button.text for button in row] for row in menu_keyboard().keyboard]
        location_rows = [[button.text for button in row] for row in rows[1:]]
        self.assertEqual(location_rows, menu_rows)

    def test_buy_buttons_are_explicit_and_reroll_keeps_callback(self) -> None:
        buttons = [button for row in outfit_choice_keyboard(3).inline_keyboard for button in row]
        by_data = {button.callback_data: button.text for button in buttons}
        self.assertEqual(by_data["outfit:pick:1"], "💾 1")
        self.assertEqual(by_data["outfit:visualize:1"], "🧍 1")
        self.assertEqual(by_data["outfit:gaps:1"], "🛍 1")
        self.assertEqual(by_data["outfit:gaps:3"], "🛍 3")
        self.assertNotIn("outfit:buy", by_data)
        self.assertNotIn("outfit:buy:1", by_data)
        self.assertEqual(by_data["outfit:change_base"], "🔄 Подобрать другие")
        self.assertNotIn("🏠 Меню", [button.text for button in buttons])
        self.assertTrue(all("👗" not in button.text for button in buttons))
        single = {button.callback_data: button.text for row in outfit_choice_keyboard(1).inline_keyboard for button in row}
        self.assertEqual(single["outfit:pick:1"], "💾")
        self.assertEqual(single["outfit:visualize:1"], "🧍")
        self.assertEqual(single["outfit:gaps:1"], "🛍")

    def test_item_card_can_build_outfit_from_this_item(self) -> None:
        buttons = [button for row in _item_detail_keyboard(4).inline_keyboard for button in row]
        match = next(button for button in buttons if button.callback_data == "outfit:baseitem:4")
        self.assertEqual(match.text, "✨ Собрать образ с этой вещью")


class ErrorHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_user_sees_fixed_text_and_admin_sees_no_exception_name(self) -> None:
        """Раньше админ видел имя RuntimeError. Теперь имя исключения только в логе."""
        message = AsyncMock()
        event = SimpleNamespace(
            update=SimpleNamespace(message=message, callback_query=None, edited_message=None),
            exception=RuntimeError("SECRET_LEAK_TEXT"),
        )
        bot = AsyncMock()
        notify = AsyncMock()
        with patch("bot.storage.increment_daily_stat", new=AsyncMock()), patch(
            "services.admin_notify_service.AdminNotifyService.notify",
            new=notify,
        ):
            await global_error_handler(event, bot)
        user_text = message.answer.await_args.args[0]
        self.assertEqual(user_text, USER_ERROR_TEXT_GENERIC)
        self.assertNotIn("медленно", user_text)
        self.assertNotIn("SECRET_LEAK_TEXT", user_text)
        self.assertNotIn("RuntimeError", user_text)
        admin_text = notify.await_args.args[1]
        self.assertNotIn("RuntimeError", admin_text)
        self.assertNotIn("SECRET_LEAK_TEXT", admin_text)
        self.assertNotIn("медленно", admin_text)
        self.assertIn("Сбой в боте", admin_text)
        self.assertIn("подробности в логе", admin_text)

    async def test_proxy_timeout_name_stays_out_of_chat(self) -> None:
        from python_socks import ProxyTimeoutError

        message = AsyncMock()
        event = SimpleNamespace(
            update=SimpleNamespace(message=message, callback_query=None, edited_message=None),
            exception=ProxyTimeoutError("proxy timed out"),
        )
        bot = AsyncMock()
        notify = AsyncMock()
        with patch("bot.storage.increment_daily_stat", new=AsyncMock()), patch(
            "services.admin_notify_service.AdminNotifyService.notify",
            new=notify,
        ):
            await global_error_handler(event, bot)
        user_text = message.answer.await_args.args[0]
        admin_text = notify.await_args.args[1]
        self.assertEqual(user_text, USER_ERROR_TEXT)
        self.assertNotIn("ProxyTimeoutError", user_text)
        self.assertNotIn("ProxyTimeoutError", admin_text)
        self.assertNotIn("proxy timed out", user_text)
        self.assertNotIn("proxy timed out", admin_text)
        self.assertIn("медленно", user_text)
        self.assertIn("медленно", admin_text)
        self.assertIn("подробности в логе", admin_text)


class StartAndCityTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_shows_greeting_and_menu_without_asking_city(self) -> None:
        message = AsyncMock()
        message.from_user.id = 3
        message.from_user.username = None
        message.bot = AsyncMock()
        state = _State()
        with patch(
            "services.subscription_service.get_or_create_user",
            new=AsyncMock(return_value={"outfit_requests_count": 0}),
        ), patch(
            "bot.storage.is_first_start",
            new=AsyncMock(return_value=False),
        ), patch(
            "bot.routers.menu.get_items",
            new=AsyncMock(return_value=[]),
        ):
            await cmd_start(message, state)
        joined = "\n".join(_texts(message))
        self.assertIn("Шкаф Работает", joined)
        self.assertNotIn("Где ты", joined)
        self.assertNotIn("геолокац", joined.lower())
        self.assertEqual(
            message.answer.await_args.kwargs["reply_markup"].keyboard,
            menu_keyboard().keyboard,
        )

    async def test_outfit_asks_city_before_weather(self) -> None:
        message = AsyncMock()
        message.from_user.id = 5
        state = _State(pending_base_item_id=None)
        detect = AsyncMock(return_value=("summer", "жарко"))
        with patch("bot.routers.outfits.is_location_confirmed", new=AsyncMock(return_value=False)), patch(
            "bot.routers.outfits.get_or_create_user",
            new=AsyncMock(return_value={"user_id": 5}),
        ), patch(
            "services.weather_service.detect_season_for_user",
            new=detect,
        ):
            await start_occasion(message, state, "walk", user_id=5)
        detect.assert_not_awaited()
        joined = "\n".join(_texts(message))
        self.assertIn("погоды", joined)
        self.assertIn("Пропустить (Москва)", joined)
        self.assertEqual(state.state, BotStates.setting_city)

    async def test_menu_button_is_not_saved_as_city(self) -> None:
        message = AsyncMock()
        message.from_user.id = 5
        message.text = "🔥 Тренды"
        state = _State()
        saved = AsyncMock()
        trends = AsyncMock()
        with patch("bot.routers.menu.set_user_location", new=saved), patch(
            "bot.routers.trends.send_trends",
            new=trends,
        ):
            await handle_city_text(message, state)
        saved.assert_not_awaited()
        trends.assert_awaited_once()


class OutfitFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_occasion_skips_base_picker_and_capsule_question(self) -> None:
        message = AsyncMock()
        state = _State()
        with patch("bot.routers.outfits.is_location_confirmed", new=AsyncMock(return_value=True)), patch(
            "bot.routers.outfits.get_items",
            new=AsyncMock(return_value=[{"id": 2, "category": "top"}]),
        ), patch(
            "bot.routers.outfits._remember_weather",
            new=AsyncMock(return_value="summer"),
        ), patch(
            "bot.routers.outfits.outfit_service.pick_base_item",
            return_value={"id": 2, "category": "top"},
        ), patch(
            "bot.routers.outfits._generate_and_show_multi_outfits",
            new=AsyncMock(),
        ) as shown, patch(
            "bot.routers.outfits.get_user_capsules",
            new=AsyncMock(return_value=[{"id": 1, "name": "Офис"}]),
        ):
            await _generate_from_occasion(message, state, "date", 5)
        shown.assert_awaited()
        self.assertTrue(shown.await_args.kwargs["base_is_auto"])
        joined = "\n".join(_texts(message))
        self.assertNotIn("Выбери базовую вещь", joined)
        self.assertNotIn("всего гардероба", joined)
        self.assertNotIn("Капсула необязательна", joined)
        self.assertNotIn("Собрать из капсулы", joined)

    async def test_old_capsule_optional_callback_still_lists_capsules(self) -> None:
        callback = AsyncMock()
        callback.data = "capsule:optional:date"
        callback.from_user.id = 5
        state = _State()
        with patch(
            "bot.routers.outfits.get_user_capsules",
            new=AsyncMock(return_value=[{"id": 4, "name": "Офис", "icon": "💊"}]),
        ):
            await capsule_optional(callback, state)
        self.assertIn("Выбери капсулу", callback.message.answer.await_args.args[0])
        buttons = [
            button.text
            for row in callback.message.answer.await_args.kwargs["reply_markup"].inline_keyboard
            for button in row
        ]
        self.assertIn("💊 Офис", buttons)

    async def test_other_outfits_use_same_occasion_not_base_picker(self) -> None:
        callback = AsyncMock()
        callback.data = "outfit:change_base"
        callback.from_user.id = 9
        state = _State(last_occasion_code="party", last_base_item_id=3)
        started = AsyncMock()
        with patch("bot.routers.outfits.start_occasion", new=started):
            await change_base(callback, state)
        started.assert_awaited()
        self.assertEqual(started.await_args.args[2], "party")

    async def test_item_card_keeps_that_item_as_base(self) -> None:
        callback = AsyncMock()
        callback.data = "outfit:baseitem:15"
        callback.from_user.id = 8
        state = _State()
        await outfit_from_item(callback, state)
        self.assertEqual(state.data["pending_base_item_id"], 15)
        shown = AsyncMock()
        with patch("bot.routers.outfits.is_location_confirmed", new=AsyncMock(return_value=True)), patch(
            "bot.routers.outfits.get_items",
            new=AsyncMock(return_value=[{"id": 15, "category": "bottom"}]),
        ), patch(
            "bot.routers.outfits._remember_weather",
            new=AsyncMock(return_value="winter"),
        ), patch(
            "bot.routers.outfits._generate_and_show_multi_outfits",
            new=shown,
        ), patch(
            "bot.routers.outfits.get_user_capsules",
            new=AsyncMock(return_value=[]),
        ):
            await _generate_from_occasion(callback.message, state, "work_office", 8)
        self.assertEqual(shown.await_args.kwargs["base_item_id"], 15)
        self.assertFalse(shown.await_args.kwargs["base_is_auto"])

    async def test_buy_number_does_not_require_a_digit_first(self) -> None:
        callback = AsyncMock()
        callback.data = "outfit:buy:2"
        state = _State(multi_outfits=[
            {"items_details": {}},
            {"items_details": {"top": {"type": "shirt", "display_name": "Рубашка", "primary_color": "white"}}},
        ])
        await buy_outfit_number(callback, state)
        joined = "\n".join(_texts(callback.message))
        self.assertIn("🛍", joined)
        self.assertNotIn("Белая рубашка", joined)
        self.assertNotIn("Купить", joined)
        self.assertNotIn("женский", joined.lower())

    async def test_buy_without_choice_asks_for_a_number(self) -> None:
        callback = AsyncMock()
        callback.data = "outfit:buy"
        state = _State(multi_outfits=[{}, {}, {}], picked_outfit_index=None)
        await buy_outfit(callback, state)
        text = _texts(callback.message)[0]
        self.assertIn("🛍", text)
        self.assertNotIn("Купить", text)

    async def test_generation_increments_before_another_free_outfit(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        previous = storage._STORAGE_PATH
        storage._STORAGE_PATH = Path(tmp.name) / "wardrobe.sqlite3"
        try:
            await init_storage()
            message = AsyncMock()
            state = _State()
            items = [
                {"id": 1, "category": "top", "telegram_file_id": "t"},
                {"id": 2, "category": "bottom", "telegram_file_id": "b"},
            ]
            outfit = OutfitResult(description="Образ", items={"top": ["t"]}, image_prompt="")
            from services.subscription_service import get_or_create_user
            from config.settings import settings
            with patch.object(settings, "free_test_mode", False), patch(
                "bot.routers.outfits.outfit_service.generate_outfits_around_base",
                new=AsyncMock(return_value=[outfit]),
            ), patch(
                "bot.routers.outfits.outfit_image_service.render_outfit_image",
                new=AsyncMock(return_value=b"png"),
            ), patch(
                "bot.routers.outfits.safe_answer_photo",
                new=AsyncMock(),
            ):
                await _generate_and_show_multi_outfits(
                    message, state, "walk", "summer", 1, items, items[0], user_id=900,
                )
                user = await get_or_create_user(900)
                self.assertEqual(int(user["outfit_requests_count"]), 1)
                await _generate_and_show_multi_outfits(
                    message, state, "walk", "summer", 1, items, items[0], user_id=900,
                )
            user = await get_or_create_user(900)
            self.assertEqual(int(user["outfit_requests_count"]), 1)
            self.assertTrue(any("690" in text or "клуб" in text.lower() for text in _texts(message)))
        finally:
            storage._STORAGE_PATH = previous
            tmp.cleanup()

    async def test_winter_office_message_still_used_when_nothing_matches(self) -> None:
        message = AsyncMock()
        state = _State()
        with patch("bot.routers.outfits.is_location_confirmed", new=AsyncMock(return_value=True)), patch(
            "bot.routers.outfits.get_items",
            new=AsyncMock(return_value=[{"id": 1, "category": "top", "type": "tank top"}]),
        ), patch(
            "bot.routers.outfits._remember_weather",
            new=AsyncMock(return_value="winter"),
        ), patch(
            "bot.routers.outfits.outfit_service.pick_base_item",
            return_value=None,
        ), patch(
            "bot.routers.outfits.get_user_capsules",
            new=AsyncMock(return_value=[]),
        ):
            await _generate_from_occasion(message, state, "work_office", 5)
        self.assertIn(WINTER_OFFICE_FEW_WARM, _texts(message)[-1])


class StepEscapeTests(unittest.IsolatedAsyncioTestCase):
    async def test_upload_photo_menu_button_does_not_ask_for_a_photo(self) -> None:
        message = AsyncMock()
        message.text = "✨ Собрать образ"
        message.from_user.id = 1
        state = _State()
        state.state = BotStates.upload_photos
        await upload_photo_prompt(message, state)
        joined = "\n".join(_texts(message))
        self.assertNotIn("Нужно отправить фото", joined)
        self.assertIn("повод", joined.lower())

    async def test_legacy_more_shows_new_menu(self) -> None:
        message = AsyncMock()
        message.text = "⚙️ Ещё"
        state = _State()
        await legacy_menu_button(message, state)
        self.assertIn("Главное меню", _texts(message)[0])
        self.assertNotIn("Дополнительные функции", _texts(message)[0])

    async def test_stale_callback_says_menu_updated(self) -> None:
        callback = AsyncMock()
        callback.data = "season:obsolete"
        callback.from_user.id = 1
        await unhandled_callback_query(callback)
        self.assertIn(MENU_UPDATED_TEXT, _texts(callback.message))
        callback.answer.assert_awaited()

    async def test_capsule_name_menu_button_is_not_saved(self) -> None:
        message = AsyncMock()
        message.text = "👗 Мой гардероб"
        message.from_user.id = 4
        state = _State()
        created = AsyncMock()
        with patch("bot.storage.create_capsule", new=created), patch(
            "bot.routers.wardrobe.get_items",
            new=AsyncMock(return_value=[]),
        ):
            await capsule_create_name_handler(message, state)
        created.assert_not_awaited()
        self.assertNotEqual(state.state, BotStates.capsule_create_name)

    async def test_rename_and_feedback_do_not_store_menu_text(self) -> None:
        rename_message = AsyncMock()
        rename_message.text = "💎 Подписка"
        rename_message.from_user.id = 4
        rename_state = _State(rename_item_id=3)
        renamed = AsyncMock()
        subscription = AsyncMock()
        with patch("bot.routers.wardrobe.update_display_name", new=renamed), patch(
            "bot.routers.payment.subscription_info",
            new=subscription,
        ):
            await rename_wardrobe_item(rename_message, rename_state)
        renamed.assert_not_awaited()
        subscription.assert_awaited()

        feedback = AsyncMock()
        feedback.text = "📸 Добавить вещь"
        feedback.from_user.id = 4
        stored = AsyncMock()
        with patch("bot.routers.feedback.add_feedback", new=stored), patch(
            "bot.routers.wardrobe.get_items",
            new=AsyncMock(return_value=[]),
        ):
            await save_feedback(feedback, _State())
        stored.assert_not_awaited()

    async def test_price_and_survey_do_not_store_menu_text(self) -> None:
        price = AsyncMock()
        price.text = "💊 Капсулы"
        price.from_user.id = 4
        updated = AsyncMock()
        capsules = AsyncMock(return_value=[])
        with patch("bot.routers.wardrobe.update_item_price", new=updated), patch(
            "bot.routers.wardrobe.get_user_capsules",
            new=capsules,
        ):
            await handle_price_input(price, _State(editing_price_item_id=2))
        updated.assert_not_awaited()

        survey = AsyncMock()
        survey.text = "🏠 Меню"
        survey.from_user.id = 4
        survey.bot = AsyncMock()
        saved = AsyncMock()
        with patch("bot.routers.survey.save_survey_feedback", new=saved):
            await survey_free_text(survey, _State(survey_rating=5))
        saved.assert_not_awaited()
        self.assertIn("Главное меню", _texts(survey)[0])


class CapsuleDeleteTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_asks_yes_or_no_before_removing(self) -> None:
        callback = AsyncMock()
        callback.data = "capsule:delete:6"
        callback.from_user.id = 1
        removed = AsyncMock(return_value=True)
        with patch("bot.routers.wardrobe.delete_capsule", new=removed):
            await capsule_delete_handler(callback)
        removed.assert_not_awaited()
        self.assertEqual(_texts(callback.message), ["Удалить капсулу?"])
        markup = callback.message.answer.await_args.kwargs["reply_markup"]
        labels = [button.text for row in markup.inline_keyboard for button in row]
        self.assertEqual(labels, ["Да", "Нет"])
        self.assertEqual(
            capsule_delete_confirm_keyboard(6).inline_keyboard[0][0].callback_data,
            "capsule:delete_yes:6",
        )

        yes = AsyncMock()
        yes.data = "capsule:delete_yes:6"
        yes.from_user.id = 1
        with patch("bot.routers.wardrobe.delete_capsule", new=removed), patch(
            "bot.routers.wardrobe.get_user_capsules",
            new=AsyncMock(return_value=[]),
        ):
            await capsule_delete_yes(yes)
        removed.assert_awaited()

        no = AsyncMock()
        no.data = "capsule:delete_no:6"
        await capsule_delete_no(no)
        self.assertIn("не удаляю", _texts(no.message)[0])


if __name__ == "__main__":
    unittest.main()
