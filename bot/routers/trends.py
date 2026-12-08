from datetime import datetime
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.keyboards import menu_keyboard, occasion_keyboard
from bot.states import BotStates
from services.fashion_trend_service import (
    FashionTrendService,
    clip_telegram_text,
    short_lines_from_digest,
)
from services.trend_wardrobe_match import (
    WardrobeTrendMatch,
    build_trends_caption,
    calendar_season,
    item_label,
    match_wardrobe,
)
from services.wardrobe_board import render_trend_collage

router = Router()
fashion_trend_service = FashionTrendService()

TRENDS_MORE = "trends:more"
TRENDS_OUTFIT = "trends:outfit"
_LOGGER = logging.getLogger(__name__)


def trends_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Подробнее", callback_data=TRENDS_MORE)],
            [InlineKeyboardButton(text="Собрать образ в тренде", callback_data=TRENDS_OUTFIT)],
        ]
    )


@router.message(Command("trends"))
async def cmd_trends(message: Message) -> None:
    await send_trends(message)


@router.message(F.text.in_({"🔥 Тренды", "🎨 Модные тренды", "🎨 Тренды", "Тренды", "Мода", "Цвета сезона"}))
async def trends_from_menu(message: Message) -> None:
    await send_trends(message)


async def send_trends(message: Message) -> None:
    if not fashion_trend_service.has_fresh_cache():
        await message.answer("Собираю актуальные модные тренды...", reply_markup=menu_keyboard())
    digest = await fashion_trend_service.get_trend_digest()
    lines = short_lines_from_digest(digest, datetime.now().year)
    match = await _match_for_user(_user_id(getattr(message, "from_user", None)), digest)
    caption = build_trends_caption(lines, match, fashion_trend_service.materials_line())
    keyboard = trends_keyboard()
    photos = await _photos_for(_user_id(getattr(message, "from_user", None)), match.items, getattr(message, "bot", None))
    if len(photos) >= 2:
        blob = render_trend_collage(photos[:2])
        await message.answer_photo(
            BufferedInputFile(blob, filename="trend_collage.jpg"),
            caption=caption,
            reply_markup=keyboard,
        )
        return
    if len(photos) == 1:
        await message.answer_photo(
            BufferedInputFile(photos[0][1], filename="trend_item.jpg"),
            caption=caption,
            reply_markup=keyboard,
        )
        return
    await message.answer(caption, reply_markup=keyboard)


@router.callback_query(F.data == TRENDS_MORE)
async def trends_more(callback: CallbackQuery) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if callback.message is None:
        return
    digest = await fashion_trend_service.get_trend_digest()
    await callback.message.answer(clip_telegram_text(digest))


@router.callback_query(F.data == TRENDS_OUTFIT)
async def trends_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    """Первая подходящая вещь становится базовой. Если её нет — обычный подбор."""
    try:
        await callback.answer()
    except Exception:
        pass
    if callback.message is None:
        return
    digest = await fashion_trend_service.get_trend_digest()
    match = await _match_for_user(_user_id(getattr(callback, "from_user", None)), digest)
    if match.items:
        await state.update_data(
            pending_base_item_id=int(match.items[0]["id"]),
            capsule_items_ids=None,
            exclude_base_item_id=None,
        )
        await state.set_state(BotStates.request_occasion)
        await callback.message.answer(
            "Соберу образ с этой вещью. Куда ты сегодня идёшь?",
            reply_markup=menu_keyboard(),
        )
        await callback.message.answer("Выбери повод:", reply_markup=occasion_keyboard())
        return
    from bot.routers.outfits import request_outfit

    await request_outfit(callback.message, state)


async def _match_for_user(user_id: int | None, digest: str) -> WardrobeTrendMatch:
    if not user_id:
        return match_wardrobe([], digest, season=calendar_season())
    try:
        from bot.storage import get_items, get_user_gender

        items = await get_items(user_id)
        gender = await get_user_gender(user_id)
    except Exception:
        _LOGGER.exception("trend wardrobe lookup failed user=%s", user_id)
        return WardrobeTrendMatch(
            items=[],
            suggestion="Не получилось открыть гардероб. Короткие тренды выше, полный текст — под кнопкой.",
        )
    return match_wardrobe(items, digest, gender=gender, season=calendar_season())


async def _photos_for(user_id: int | None, items: list[dict], bot) -> list[tuple[str, bytes]]:
    photos: list[tuple[str, bytes]] = []
    for item in items[:2]:
        blob = await _load_item_photo(user_id, item, bot)
        if blob:
            photos.append((item_label(item), blob))
    return photos


async def _load_item_photo(user_id: int | None, item: dict, bot) -> bytes | None:
    """Вырезка, затем фото из хранилища, затем Telegram. Без заглушки."""
    if not user_id or not item or item.get("id") is None:
        return None
    try:
        item_id = int(item["id"])
    except (TypeError, ValueError):
        return None
    try:
        from services.s3_storage_service import s3_service

        cutout = s3_service.get_cutout(user_id, item_id)
        if cutout:
            try:
                from services.item_preview import flat_preview_jpeg

                return flat_preview_jpeg(cutout)
            except Exception:
                _LOGGER.exception("trend cutout preview failed item=%s", item_id)
                return cutout
        photo = s3_service.get_photo(user_id, item_id)
        if photo:
            return photo
    except Exception:
        _LOGGER.exception("trend photo lookup failed item=%s", item_id)
    file_id = item.get("telegram_file_id")
    if bot is not None and isinstance(file_id, str) and file_id and not file_id.startswith("max:"):
        try:
            from services.outfit_visualization_service import download_telegram_photo

            return await download_telegram_photo(bot, file_id)
        except Exception:
            _LOGGER.exception("trend telegram photo failed item=%s", item_id)
    return None


def _user_id(user) -> int | None:
    try:
        number = int(getattr(user, "id", 0) or 0)
    except (TypeError, ValueError):
        return None
    return number or None
