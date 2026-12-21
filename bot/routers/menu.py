import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards import city_skip_keyboard, location_request_keyboard, menu_keyboard
from bot.navigation import (
    ALWAYS_LEGACY_TEXTS,
    INVITE_MENU_TEXT,
    LEGACY_WARDROBE_TEXTS,
    MAIN_MENU_TEXTS,
    STALE_REPLY_TEXTS,
    WARDROBE_MENU_TEXT,
    is_always_legacy_text,
    is_main_menu_text,
    is_stale_reply_text,
)
from bot.states import BotStates
from bot.storage import get_items, set_user_location
from bot.utils.messages import HELP_MESSAGE, START_MESSAGE
from services.wardrobe_analysis_service import analyze_wardrobe_gaps
from services.weather_service import CITY_COORDS

router = Router()
logger = logging.getLogger(__name__)

# Ключи текущего сценария. Погоду и последний образ кнопка меню не трогает.
_SCENARIO_EXACT = {"capsule_items_ids"}
_SCENARIO_PREFIXES = ("pending_", "upload_", "editing_")


async def clear_scenario_state(state: FSMContext) -> None:
    """Убрать данные шага. last_weather_date, multi_outfits и last_outfit_* остаются."""
    data = await state.get_data()
    kept = {
        key: value
        for key, value in data.items()
        if key not in _SCENARIO_EXACT and not key.startswith(_SCENARIO_PREFIXES)
    }
    setter = getattr(state, "set_data", None)
    if setter is not None:
        await setter(kept)
        return
    drop = {key: None for key in data if key not in kept}
    if drop:
        await state.update_data(**drop)


async def show_fresh_menu(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    gender = data.get("viewer_gender") if isinstance(data, dict) else None
    await state.clear()
    if gender in {"male", "female", "unspecified"}:
        await state.update_data(viewer_gender=gender)
    await state.set_state(BotStates.menu)
    await message.answer("Главное меню:", reply_markup=menu_keyboard())


async def run_main_menu_action(message: Message, state: FSMContext) -> None:
    """Кнопка главного меню выходит из текущего шага и сразу делает своё действие."""
    text = (message.text or "").strip()
    await clear_scenario_state(state)
    await state.set_state(BotStates.menu)
    if text == "✨ Собрать образ":
        from bot.routers.outfits import request_outfit
        await request_outfit(message, state)
        return
    if text == "📸 Добавить вещь":
        from bot.routers.wardrobe import upload_start
        await upload_start(message, state)
        return
    if text == WARDROBE_MENU_TEXT or text in LEGACY_WARDROBE_TEXTS:
        from bot.routers.wardrobe import wardrobe_list
        await wardrobe_list(message, state)
        return
    if text == "💊 Капсулы":
        from bot.routers.wardrobe import capsules_menu
        await capsules_menu(message, state)
        return
    if text == "🔥 Тренды":
        from bot.routers.trends import send_trends
        await send_trends(message)
        return
    if text == "💎 Подписка":
        from bot.routers.payment import subscription_info
        await subscription_info(message)
        return
    if text == INVITE_MENU_TEXT:
        await cmd_invite(message)
        return
    await show_fresh_menu(message, state)


async def leave_menu_button(message: Message, state: FSMContext) -> bool:
    """Главное меню и «Ещё»/«Меню». Тексты категорий и поводов сюда не входят."""
    if is_main_menu_text(message.text):
        await run_main_menu_action(message, state)
        return True
    if is_always_legacy_text(message.text):
        await show_fresh_menu(message, state)
        return True
    return False


async def leave_navigation_text(message: Message, state: FSMContext) -> bool:
    """True, если текст был кнопкой и уже обработан. Такой текст не сохраняем."""
    if await leave_menu_button(message, state):
        return True
    if is_stale_reply_text(message.text):
        await show_fresh_menu(message, state)
        return True
    return False


@router.message(F.text.in_(MAIN_MENU_TEXTS), StateFilter("*"))
async def main_menu_button(message: Message, state: FSMContext) -> None:
    await run_main_menu_action(message, state)


@router.message(F.text.in_(ALWAYS_LEGACY_TEXTS), StateFilter("*"))
async def legacy_menu_button(message: Message, state: FSMContext) -> None:
    await show_fresh_menu(message, state)


@router.message(
    F.text.in_(STALE_REPLY_TEXTS),
    ~StateFilter(BotStates.upload_category, BotStates.request_occasion),
)
async def stale_reply_button(message: Message, state: FSMContext) -> None:
    await show_fresh_menu(message, state)


@router.message(Command("start", ignore_mention=True), StateFilter("*"))
async def cmd_start(message: Message, state: FSMContext, command: CommandObject | None = None) -> None:
    await state.clear()
    from bot.storage import PLATFORM_TELEGRAM, user_profile_exists
    from services.funnel_service import record_first_touch
    from services.subscription_service import get_or_create_user, activate_subscription

    is_new_user = not await user_profile_exists(message.from_user.id)
    await get_or_create_user(message.from_user.id, message.from_user.username)
    touch = {"source": None}
    try:
        touch = await record_first_touch(
            message.from_user.id,
            PLATFORM_TELEGRAM,
            command.args if command else None,
            is_new_user=is_new_user,
        )
    except Exception:
        logger.exception("Attribution failed for user %s", message.from_user.id)

    from config.settings import settings
    if settings.admin_id and message.from_user.id == settings.admin_id:
        await activate_subscription(message.from_user.id, 365)

    from bot.storage import is_first_start
    if await is_first_start(message.from_user.id):
        try:
            from services.admin_notify_service import AdminNotifyService
            username = f"@{message.from_user.username}" if message.from_user.username else str(message.from_user.id)
            source_line = f"\nисточник: {touch['source']}" if touch.get("source") else ""
            await AdminNotifyService.notify(
                message.bot,
                f"👤 <b>Новый пользователь</b>\n{username} (id: {message.from_user.id}){source_line}",
            )
        except Exception:
            pass

    items = await get_items(message.from_user.id)
    if not items:
        await message.answer(
            f"{START_MESSAGE}\n\nКогда загрузишь вещи, нажми '✨ Собрать образ' для первого образа.",
            reply_markup=menu_keyboard(),
        )
        return

    gaps = analyze_wardrobe_gaps(items)
    if gaps:
        await message.answer(f"{START_MESSAGE}\n\n{gaps}", reply_markup=menu_keyboard())
    else:
        await message.answer(START_MESSAGE, reply_markup=menu_keyboard())


async def ask_city(message: Message, state: FSMContext) -> None:
    await state.set_state(BotStates.setting_city)
    await message.answer(
        "Перед учётом погоды — где ты?\n"
        "Отправь геолокацию или напиши город.",
        reply_markup=location_request_keyboard(),
    )
    await message.answer(
        "Если не хочешь указывать город, нажми «Пропустить (Москва)».",
        reply_markup=city_skip_keyboard(),
    )


@router.message(Command("city", ignore_mention=True), StateFilter("*"))
async def cmd_set_city(message: Message, state: FSMContext) -> None:
    await ask_city(message, state)


@router.message(Command("gender", ignore_mention=True), StateFilter("*"))
async def cmd_set_gender(message: Message, state: FSMContext) -> None:
    from bot.routers.outfits import ask_to_change_gender

    await ask_to_change_gender(message, message.from_user.id)


async def _finish_city(message: Message, state: FSMContext, city: str, lat: float | None, lon: float | None) -> None:
    await set_user_location(message.from_user.id, city, lat, lon)
    await state.set_state(BotStates.menu)
    await message.answer(
        f"📍 Город: {city}\nТеперь подбираю образы по реальной погоде!",
        reply_markup=menu_keyboard(),
    )
    from bot.routers.outfits import resume_after_city
    await resume_after_city(message, state, user_id=message.from_user.id)


@router.message(BotStates.setting_city, F.location)
async def handle_location(message: Message, state: FSMContext) -> None:
    lat = message.location.latitude
    lon = message.location.longitude

    from services.weather_service import get_current_temperature, reverse_geocode
    city_name = await reverse_geocode(lat, lon)
    await set_user_location(message.from_user.id, city_name, lat, lon)
    await state.set_state(BotStates.menu)

    temp = await get_current_temperature(lat, lon)
    temp_text = f" ({round(temp)}°C)" if temp is not None else ""
    await message.answer(
        f"📍 Локация: {city_name}{temp_text}\n"
        "Теперь подбираю образы по реальной погоде!",
        reply_markup=menu_keyboard(),
    )
    from bot.routers.outfits import resume_after_city
    await resume_after_city(message, state, user_id=message.from_user.id)


@router.message(BotStates.setting_city, F.text)
async def handle_city_text(message: Message, state: FSMContext) -> None:
    if await leave_navigation_text(message, state):
        return
    raw = (message.text or "").strip()
    if raw in {"Пропустить (Москва)", "⬅️ Пропустить (Москва)"}:
        city = "Москва"
        coords = CITY_COORDS.get("москва")
    else:
        city = raw
        coords = CITY_COORDS.get(city.lower().replace("ё", "е"))
    if not city:
        await message.answer("Напиши название города или нажми «Пропустить (Москва)».")
        return
    lat, lon = coords if coords else (None, None)
    await _finish_city(message, state, city, lat, lon)


@router.callback_query(F.data == "city:skip")
async def skip_city(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message or not callback.from_user:
        return
    lat, lon = CITY_COORDS["москва"]
    await set_user_location(callback.from_user.id, "Москва", lat, lon)
    await state.set_state(BotStates.menu)
    await callback.message.answer(
        "📍 Город: Москва\nТеперь подбираю образы по погоде Москвы.",
        reply_markup=menu_keyboard(),
    )
    from bot.routers.outfits import resume_after_city
    await resume_after_city(callback.message, state, user_id=callback.from_user.id)


@router.message(Command("menu", ignore_mention=True), StateFilter("*"))
async def cmd_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(BotStates.menu)
    await message.answer("Меню", reply_markup=menu_keyboard())


@router.message(Command("help", ignore_mention=True), StateFilter("*"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_MESSAGE)


@router.message(Command("invite", ignore_mention=True), StateFilter("*"))
async def cmd_invite(message: Message) -> None:
    from bot.storage import PLATFORM_TELEGRAM
    from services.funnel_service import invite_screen

    text, _link = await invite_screen(message.from_user.id, PLATFORM_TELEGRAM)
    await message.answer(text)


@router.message(Command("admin_premium"))
async def admin_premium(message: Message) -> None:
    from config.settings import settings
    if not settings.admin_id or message.from_user.id != settings.admin_id:
        return
    from services.subscription_service import activate_subscription
    await activate_subscription(message.from_user.id, 365)
    await message.answer("✅ Премиум на 365 дней активирован.")
