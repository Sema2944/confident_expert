"""MAX: подбор образов."""

import logging
import random

from maxapi import Router, F
from maxapi.context import MemoryContext
from maxapi.types import LinkButton, MessageCreated, MessageCallback

from bot.routers.outfits import _s3_item_map
from bot.storage import get_items, log_outfit_feedback, save_outfit_to_history
from bot_max.send_image import send_image_message
from bot_max.keyboards import (
    menu_keyboard, occasion_keyboard,
    outfit_reaction_keyboard, back_to_menu_keyboard, gender_keyboard,
)
from bot_max.states import MaxStates
from config.settings import settings
from services.outfit_gaps import suggest_missing_pieces
from services.outfit_generation_service import OutfitService
from services.visual_search_service import STORES, build_affiliate_link
from services.subscription_service import can_generate_outfit, increment_outfit_count

logger = logging.getLogger(__name__)

router = Router()
outfit_service = OutfitService()

OCCASIONS = {
    "work_office": "Рабочий образ",
    "interview": "Образ для собеседования",
    "date": "Образ для свидания",
    "party": "Образ для вечеринки",
    "walk": "Образ для прогулки",
    "sport_active": "Спортивный образ",
}

COMPLIMENTS = [
    "Это спокойный и аккуратный вариант.",
    "Хороший баланс цвета.",
    "Этот вариант выглядит собранно и уверенно.",
    "Сдержанно, но стильно.",
]


# ─── Кнопка «Собрать образ» ────────────────────────────────

@router.message_callback(F.callback.payload == "action:outfit")
async def cb_start_outfit(event: MessageCallback, context: MemoryContext):
    await event.answer()
    user_id = event.callback.user.user_id
    chat_id = event.message.recipient.chat_id if event.message else None

    items = await get_items(user_id)
    if len(items) < 3:
        if chat_id:
            await event.bot.send_message(
                chat_id=chat_id,
                text="Добавь хотя бы 3 вещи (верх, низ, обувь) для первого образа.",
                attachments=[menu_keyboard()],
            )
        return

    allowed, reason = await can_generate_outfit(user_id)
    if not allowed:
        if chat_id:
            await event.bot.send_message(chat_id=chat_id, text=reason, attachments=[menu_keyboard()])
        return

    await context.set_state(MaxStates.request_occasion)
    if chat_id:
        await event.bot.send_message(
            chat_id=chat_id,
            text="Выбери повод:",
            attachments=[occasion_keyboard()],
        )


# ─── Выбор повода ──────────────────────────────────────────

@router.message_callback(F.callback.payload.startswith("occasion:"))
async def cb_occasion(event: MessageCallback, context: MemoryContext):
    await event.answer()
    occasion = event.callback.payload.split(":", 1)[1]
    await context.update_data(occasion=occasion)
    chat_id = event.message.recipient.chat_id if event.message else None
    user_id = event.callback.user.user_id
    if await _ask_gender(event.bot, chat_id, context, "generate", user_id):
        return
    from services.weather_service import detect_season_for_user
    season, weather_msg = await detect_season_for_user(user_id)
    await context.update_data(season=season or "all")
    await context.set_state(MaxStates.generating)
    if chat_id:
        prefix = f"🌤 {weather_msg}\n\n" if weather_msg else ""
        await event.bot.send_message(chat_id=chat_id, text=f"{prefix}🔄 Подбираю образ…")
    await _generate_outfit(event.bot, chat_id, user_id, context)


# ─── Выбор сезона ──────────────────────────────────────────

@router.message_callback(F.callback.payload.startswith("season:"))
async def cb_season(event: MessageCallback, context: MemoryContext):
    await event.answer()
    season = event.callback.payload.split(":", 1)[1]
    await context.update_data(season=season)
    await context.set_state(MaxStates.generating)

    user_id = event.callback.user.user_id
    chat_id = event.message.recipient.chat_id if event.message else None
    if await _ask_gender(event.bot, chat_id, context, "generate", user_id):
        return

    if chat_id:
        await event.bot.send_message(chat_id=chat_id, text="🔄 Подбираю образ…")

    await _generate_outfit(event.bot, chat_id, user_id, context)


# ─── Генерация образа ──────────────────────────────────────

def _fit_gender(gender: str | None) -> str | None:
    return gender if gender in {"male", "female"} else None


async def _profile_gender(user_id: int) -> str | None:
    try:
        from bot.storage import get_user_gender

        saved = await get_user_gender(user_id)
    except Exception:
        logger.debug("profile gender is unavailable", exc_info=True)
        return None
    if saved in {"male", "female", "unspecified"}:
        return saved
    return None


async def _ask_gender(bot, chat_id, context: MemoryContext, kind: str, user_id: int) -> bool:
    saved = await _profile_gender(user_id)
    data = await context.get_data()
    if saved in {"male", "female", "unspecified"}:
        if data.get("viewer_gender") != saved:
            await context.update_data(viewer_gender=saved)
        return False
    if data.get("viewer_gender") in {"male", "female", "unspecified"}:
        return False
    await context.update_data(pending_gender_kind=kind)
    if chat_id:
        await bot.send_message(
            chat_id=chat_id,
            text="Перед подбором скажи, какой силуэт тебе ближе.",
            attachments=[gender_keyboard()],
        )
    return True


async def _generate_outfit(bot, chat_id, user_id, context: MemoryContext):
    data = await context.get_data()
    occasion = data.get("occasion", "casual")
    season = data.get("season", "all")
    gender = data.get("viewer_gender")
    if gender not in {"male", "female", "unspecified"}:
        gender = await _profile_gender(user_id)
        if gender:
            await context.update_data(viewer_gender=gender)
    fit = _fit_gender(gender)

    items = await get_items(user_id)
    if not items:
        if chat_id:
            await bot.send_message(chat_id=chat_id, text="Гардероб пуст.", attachments=[menu_keyboard()])
        return

    try:
        outfits = await outfit_service.generate_outfits(
            items=items, occasion=occasion, season=season, count=1, user_id=user_id,
            viewer_gender=fit,
        )
    except Exception:
        logger.exception("Outfit generation failed")
        outfits = []

    if not outfits:
        if chat_id:
            await bot.send_message(
                chat_id=chat_id,
                text="Не удалось подобрать образ. Попробуй добавить больше вещей.",
                attachments=[menu_keyboard()],
            )
        return

    outfit = outfits[0]
    title = OCCASIONS.get(occasion, "Образ")
    compliment = random.choice(COMPLIMENTS)
    text = f"✨ {title}\n\n{outfit.description}\n\n{compliment}"

    collage_bytes = None
    try:
        from services.outfit_service import OutfitImageService

        img_svc = OutfitImageService()
        s3_items = _s3_item_map(items, user_id)
        collage_bytes = await img_svc.render_outfit_image(
            bot=bot,
            items_payload=outfit.items,
            s3_items=s3_items or None,
            occasion=occasion,
            season=season,
        )
    except Exception:
        logger.exception("Collage generation failed for MAX")
        collage_bytes = None

    if chat_id and collage_bytes:
        await send_image_message(
            bot, chat_id, collage_bytes, text, outfit_reaction_keyboard(), filename="outfit.png",
        )
    elif chat_id:
        await bot.send_message(
            chat_id=chat_id,
            text=text,
            attachments=[outfit_reaction_keyboard()],
        )

    # Сохранить в state и историю
    file_ids = []
    for fids in outfit.items.values():
        if isinstance(fids, list):
            file_ids.extend(fids)
    await context.update_data(
        last_outfit_items=outfit.items,
        last_outfit_issues=list(getattr(outfit, "issues", None) or []),
        last_occasion=occasion,
        last_season=season,
    )
    await save_outfit_to_history(user_id, file_ids, occasion, season)
    await increment_outfit_count(user_id)
    await context.set_state(MaxStates.menu)


# ─── Реакции на образ ──────────────────────────────────────

@router.message_callback(F.callback.payload == "outfit:like")
async def cb_like(event: MessageCallback, context: MemoryContext):
    await event.answer(notification="👍 Спасибо!")
    user_id = event.callback.user.user_id
    data = await context.get_data()
    await log_outfit_feedback(
        user_id, data.get("last_occasion", ""), data.get("last_season", ""),
        "like", data.get("last_outfit_items", {}),
    )
    chat_id = event.message.recipient.chat_id if event.message else None
    if chat_id:
        await event.bot.send_message(
            chat_id=chat_id,
            text="👍 Отлично! Рада, что понравилось.",
            attachments=[menu_keyboard()],
        )


@router.message_callback(F.callback.payload == "outfit:reroll")
async def cb_reroll(event: MessageCallback, context: MemoryContext):
    await event.answer()
    user_id = event.callback.user.user_id
    data = await context.get_data()
    chat_id = event.message.recipient.chat_id if event.message else None
    if await _ask_gender(event.bot, chat_id, context, "reroll", user_id):
        return
    allowed, reason = await can_generate_outfit(user_id)
    if not allowed:
        if chat_id:
            await event.bot.send_message(chat_id=chat_id, text=reason, attachments=[menu_keyboard()])
        return
    await log_outfit_feedback(
        user_id, data.get("last_occasion", ""), data.get("last_season", ""),
        "reroll", data.get("last_outfit_items", {}),
    )
    if chat_id:
        await event.bot.send_message(chat_id=chat_id, text="🔄 Подбираю другой вариант…")
    await _generate_outfit(event.bot, chat_id, user_id, context)


@router.message_callback(F.callback.payload.startswith("gender:"))
async def cb_gender(event: MessageCallback, context: MemoryContext):
    await event.answer()
    choice = event.callback.payload.split(":", 1)[1]
    if choice not in {"male", "female", "unspecified"}:
        return
    data = await context.get_data()
    kind = data.get("pending_gender_kind")
    await context.update_data(viewer_gender=choice, pending_gender_kind=None)
    chat_id = event.message.recipient.chat_id if event.message else None
    user_id = event.callback.user.user_id
    from bot.storage import set_user_gender

    await set_user_gender(user_id, choice)
    if kind in {"generate", "reroll"} and data.get("occasion"):
        if kind == "reroll":
            allowed, reason = await can_generate_outfit(user_id)
            if not allowed:
                if chat_id:
                    await event.bot.send_message(chat_id=chat_id, text=reason, attachments=[menu_keyboard()])
                return
        await _generate_outfit(event.bot, chat_id, user_id, context)
        return
    if chat_id:
        await event.bot.send_message(chat_id=chat_id, text="Запомнила. Можешь собирать образ.", attachments=[menu_keyboard()])


@router.message_callback(F.callback.payload == "outfit:gaps")
async def cb_gaps(event: MessageCallback, context: MemoryContext):
    """Те же недостающие вещи и те же магазины, что в Telegram."""
    await event.answer()
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    data = await context.get_data()
    payload = data.get("last_outfit_items") or {}
    if not payload:
        await event.bot.send_message(chat_id=chat_id, text="Не вижу последний образ. Подбери образ ещё раз.")
        return
    gender = data.get("viewer_gender")
    if gender not in {"male", "female", "unspecified"}:
        gender = await _profile_gender(event.callback.user.user_id)
    suggestions = suggest_missing_pieces(
        set(payload),
        issues=list(data.get("last_outfit_issues") or []),
        season=data.get("last_season"),
        gender=gender if gender in ("male", "female") else None,
    )
    await event.bot.send_message(chat_id=chat_id, text="Вот чего этому образу не хватает:")
    for item in suggestions:
        buttons = []
        for store_key in ("lamoda", "wildberries", "ozon"):
            url = build_affiliate_link(store_key, item["query"])
            if not url:
                continue
            info = STORES.get(store_key, {})
            buttons.append(LinkButton(
                text=f"{info.get('emoji', '🛒')} {info.get('name', store_key)}",
                url=url,
            ))
        attachments = [_inline_gap_keyboard(buttons)] if buttons else None
        await event.bot.send_message(
            chat_id=chat_id,
            text=item["title"],
            attachments=attachments,
        )


def _inline_gap_keyboard(buttons: list) -> object:
    from bot_max.keyboards import _inline_kb

    return _inline_kb([buttons])
