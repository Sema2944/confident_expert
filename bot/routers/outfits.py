import functools
import logging
import random

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.keyboards import (
    after_like_keyboard, after_why_keyboard,
    capsule_select_keyboard,
    gender_keyboard, mannequin_review_keyboard, menu_keyboard, occasion_keyboard,
    outfit_choice_keyboard, outfit_reaction_keyboard,
)
from bot.routers.payment import club_paywall
from bot.storage import (
    get_items,
    get_user_capsules,
    get_user_gender,
    is_location_confirmed,
    log_outfit_feedback,
    record_paywall_hit,
    save_outfit_to_history,
    set_user_gender,
)
from config.settings import settings
from services.subscription_service import (
    can_generate_mannequin,
    can_generate_outfit,
    get_or_create_user,
    increment_mannequin_free_count,
    increment_outfit_count,
    subscription_is_active,
)
from config.categories import normalize_category
from bot.states import BotStates
from services.image_service import ImageService
from services.outfit_gaps import suggest_missing_pieces
from services.outfit_generation_service import (
    ADD_TOP_MESSAGE,
    OutfitResult,
    OutfitService,
    effective_category,
    outfit_requirement_messages,
    winter_office,
)
from services.outfit_service import OutfitImageService
from services.outfit_text_check import WINTER_OFFICE_FEW_WARM
from services.outfit_visualization_service import (
    TEXT_ONLY_CAPTION,
    describe_items_for_mannequin,
    garment_attribute_line,
    generate_mannequin_image,
    mannequin_user_caption,
)
from services.stylist_rules import explain_score, score_outfit, show_threshold, suggest_one_swap
from services.visual_search_service import STORES, build_affiliate_link
from bot.utils.retry import safe_answer_photo
from bot.utils.translate import is_ascii_name, translate_color, translate_item_type

router = Router()
outfit_service = OutfitService()
outfit_image_service = OutfitImageService()
image_service = ImageService()

OCCASIONS = {
    "🏢 Работа/офис": "work_office",
    "💼 Собеседование": "interview",
    "💕 Свидание": "date",
    "🎉 Вечеринка": "party",
    "🚶 Прогулка": "walk",
    "🏃 Спорт": "sport_active",
    # backward compat
    "✨ Выход в люди": "going_out",
    "🎒 Спорт/прогулки": "sport_travel",
}

OCCASION_TITLES = {
    "work_office": "Рабочий образ",
    "interview": "Образ для собеседования",
    "date": "Образ для свидания",
    "party": "Образ для вечеринки",
    "walk": "Образ для прогулки",
    "sport_active": "Спортивный образ",
    "going_out": "Образ для выхода",
    "sport_travel": "Образ для прогулки",
    "casual": "Образ",
}


def _items_word(count: int) -> str:
    tail = count % 100
    if 11 <= tail <= 14:
        word = "вещей"
    elif count % 10 == 1:
        word = "вещь"
    elif 2 <= count % 10 <= 4:
        word = "вещи"
    else:
        word = "вещей"
    return f"{count} {word}"

COMPLIMENTS = [
    "Это спокойный и аккуратный вариант.",
    "Хороший баланс цвета.",
    "Этот вариант выглядит собранно и уверенно.",
    "Сдержанно, но стильно.",
]


_MULTI_BUSY: set[int] = set()


def _single_flight(handler):
    """Повторное нажатие, пока идёт подбор трёх образов, не запускает второй подбор."""

    @functools.wraps(handler)
    async def wrapper(callback: CallbackQuery, state: FSMContext) -> None:
        user_id = callback.from_user.id
        if user_id in _MULTI_BUSY:
            try:
                await callback.answer("Уже подбираю, подожди немного")
            except Exception:
                pass
            return
        _MULTI_BUSY.add(user_id)
        try:
            await handler(callback, state)
        finally:
            _MULTI_BUSY.discard(user_id)

    return wrapper


def outfit_choice_hint(count: int) -> str:
    """Одна строка и для одного образа, и для нескольких."""
    _ = count
    return "💾 сохранить · 🧍 на манекене · 🛍 чего не хватает"


def _actor_id(message: Message, user_id: int | None = None) -> int:
    """Id человека. У callback.message from_user — это сам бот, поэтому id передают явно."""
    if user_id:
        return int(user_id)
    if message.from_user:
        return int(message.from_user.id)
    return 0


async def _log_outfit_event(event_name: str, message: Message, *, user_id: int | None = None, **kwargs) -> None:
    # Из callback передавать user_id=callback.from_user.id: автор callback.message — бот.
    payload = {"event": event_name, "user_id": _actor_id(message, user_id), **kwargs}
    logging.info("outfit_event %s", payload)


def _collect_outfit_file_ids(items_payload: dict[str, list[str]]) -> list[str]:
    category_order = ["top", "bottom", "dress", "outerwear", "shoes", "accessories", "headwear"]
    file_ids: list[str] = []
    for category in category_order:
        file_ids.extend(items_payload.get(category, []))
    return file_ids


async def _send_text_only_mannequin(message, image: bytes, items_payload: dict, user_id: int) -> None:
    """Картинка только по тексту: честная подпись и коллаж настоящих вещей."""
    await safe_answer_photo(
        message,
        photo=BufferedInputFile(image, filename="outfit_visualization.png"),
        caption=TEXT_ONLY_CAPTION,
    )
    await _attach_real_cutout_collage(message, items_payload, user_id)


async def _attach_real_cutout_collage(message, items_payload: dict, user_id: int) -> None:
    s3_items = None
    try:
        items = await get_items(user_id)
        s3_items = _s3_item_map(items, user_id) or None
    except Exception:
        logging.exception("Failed to load wardrobe for the real-items collage")
    try:
        collage = await outfit_image_service.render_outfit_image(
            bot=getattr(message, "bot", None),
            items_payload=items_payload,
            s3_items=s3_items,
        )
    except Exception:
        logging.exception("Failed to render real-items collage")
        return
    if not collage:
        return
    await safe_answer_photo(
        message,
        photo=BufferedInputFile(collage, filename="real_items.png"),
        caption="Твои настоящие вещи",
    )


def _s3_item_map(items: list[dict], user_id: int) -> dict[str, tuple]:
    mapped: dict[str, tuple] = {}
    for item in items:
        item_id = item.get("id")
        if not item_id:
            continue
        for key in ("processed_file_id", "telegram_file_id"):
            file_id = item.get(key)
            if isinstance(file_id, str) and file_id:
                mapped[file_id] = (
                    user_id,
                    item_id,
                    str(item.get("cutout_status") or ""),
                    str(item.get("cutout_retry_at") or ""),
                )
                break
    return mapped


async def _send_outfit_item_photos(message: Message, items: list[dict], items_payload: dict, user_id: int) -> None:
    from aiogram.types import BufferedInputFile

    from services.item_preview import item_preview, store_preview_file_id

    lookup: dict[str, dict] = {}
    for item in items:
        for key in ("processed_file_id", "telegram_file_id"):
            file_id = item.get(key)
            if isinstance(file_id, str) and file_id:
                lookup[file_id] = item
    for file_id in _collect_outfit_file_ids(items_payload):
        item = lookup.get(file_id)
        if item is None:
            await safe_answer_photo(message, photo=file_id)
            continue
        preview = await item_preview(item, user_id)
        if not preview:
            continue
        sent = await safe_answer_photo(message, photo=preview)
        if isinstance(preview, BufferedInputFile) and sent and getattr(sent, "photo", None):
            await store_preview_file_id(user_id, int(item["id"]), sent.photo[-1].file_id)


async def _remember_outfit(
    state: FSMContext,
    items_payload: dict[str, list[str]],
    items_details: dict[str, dict],
    occasion_code: str,
    season: str,
    image_prompt: str | None,
    why: str = "",
    issues: list[str] | None = None,
    score: float | None = None,
) -> None:
    await state.update_data(
        last_outfit_items_payload=items_payload,
        last_outfit_items_details=items_details,
        last_occasion_code=occasion_code,
        last_season=season,
        last_image_prompt=image_prompt,
        last_outfit_why=why,
        last_outfit_issues=list(issues or []),
        last_outfit_score=score,
    )


async def _send_outfit_reaction_prompt(message: Message) -> None:
    await message.answer("Что думаешь?", reply_markup=outfit_reaction_keyboard())



async def _generate_and_show_outfit(
    message: Message,
    state: FSMContext,
    occasion_code: str,
    season: str = "all",
    count: int = 1,
    user_id: int | None = None,
) -> None:
    # Trial gating. user_id обязателен, если message — это callback.message (его автор — бот).
    user_id = _actor_id(message, user_id)
    if await pause_for_gender(
        message,
        state,
        {"kind": "single", "occasion": occasion_code, "season": season, "count": count, "user_id": user_id},
    ):
        return
    username = message.from_user.username if message.from_user and message.from_user.id == user_id else None
    await get_or_create_user(user_id, username)
    allowed, reason = await can_generate_outfit(user_id)
    if not allowed:
        await record_paywall_hit(user_id)
        text, keyboard = await club_paywall(user_id)
        await message.answer(text or reason, reply_markup=keyboard)
        await state.set_state(BotStates.menu)
        return

    await message.answer("Подбираю образ…")

    all_items = await get_items(user_id)
    if not all_items:
        await message.answer(
            "Гардероб пуст. Добавь верх, низ и обувь — и я соберу первый образ.",
            reply_markup=menu_keyboard(),
        )
        await state.set_state(BotStates.menu)
        return

    # Filter by capsule if selected
    data = await state.get_data()
    capsule_ids = data.get("capsule_items_ids")
    if capsule_ids:
        capsule_id_set = set(capsule_ids)
        items = [it for it in all_items if it.get("id") in capsule_id_set]
        await state.update_data(capsule_items_ids=None)
        if not items:
            items = all_items
    else:
        items = all_items

    blockers, shoes_note = outfit_requirement_messages(items, occasion_code)
    if blockers:
        lines = blockers + ([shoes_note] if shoes_note else [])
        await message.answer("\n".join(lines), reply_markup=menu_keyboard())
        await state.set_state(BotStates.menu)
        return

    outfits = await outfit_service.generate_outfits(
        items=items,
        occasion=occasion_code,
        season=season,
        count=count,
        user_id=user_id,
        viewer_gender=_fit_gender(await _viewer_gender(state, user_id)),
    )

    if not outfits:
        lines = list(blockers)
        if winter_office(occasion_code, season):
            lines.append(WINTER_OFFICE_FEW_WARM)
        if shoes_note:
            lines.append(shoes_note)
        await message.answer("\n".join(lines) or ADD_TOP_MESSAGE, reply_markup=menu_keyboard())
        await state.set_state(BotStates.menu)
        return

    # Для зимы: проверяем наличие верхней одежды в гардеробе
    no_outerwear_warning = (
        season == "winter"
        and not any(normalize_category(item.get("category")) == "outerwear" for item in items)
    )

    # Build file_id → (user_id, item_id) mapping for S3 authorized download
    s3_items = _s3_item_map(items, user_id)

    shown_count = 0
    for outfit in outfits:
        title = OCCASION_TITLES.get(occasion_code, "Образ")
        await message.answer(title)

        outfit_image = await outfit_image_service.render_outfit_image(
            bot=message.bot,
            items_payload=outfit.items,
            s3_items=s3_items or None,
            occasion=occasion_code,
            season=season,
        )
        if outfit_image:
            await safe_answer_photo(message,
                photo=BufferedInputFile(outfit_image, filename="outfit.png"),
            )
        else:
            outfit_file_ids = _collect_outfit_file_ids(outfit.items)
            if not outfit_file_ids:
                await message.answer("Не получилось показать этот образ. Попробуйте еще раз чуть позже.")
                continue

            await message.answer("Не удалось собрать единую картинку, показываю реальные вещи по очереди:")
            await _send_outfit_item_photos(message, items, outfit.items, user_id)

        if no_outerwear_warning:
            await message.answer(
                "⚠️ В гардеробе нет тёплой верхней одежды. "
                "Добавь пальто, куртку или пуховик — и образы станут теплее!"
            )

        shown_count += 1
        # Собираем детали вещей для «Почему так»
        items_details = _extract_items_details(items, outfit.items)
        if outfit.description:
            await message.answer(outfit.description)
        await _remember_outfit(
            state=state,
            items_payload=outfit.items,
            items_details=items_details,
            occasion_code=occasion_code,
            season=season,
            image_prompt=outfit.image_prompt,
            why=outfit.why or outfit.description,
            issues=outfit.issues,
            score=outfit.score,
        )
        await _log_outfit_event("outfit_shown", message, user_id=user_id, occasion=occasion_code, season=season)
        await _send_outfit_reaction_prompt(message)

    await state.set_state(BotStates.menu)

    if shown_count > 0:
        await increment_outfit_count(user_id)
        # Сохранить образ в историю (последний из показанных)
        if outfits:
            last = outfits[-1]
            history_ids = [fid for fids in last.items.values() for fid in fids if fid]
            try:
                await save_outfit_to_history(user_id, history_ids, occasion_code, season)
            except Exception:
                logging.exception("Failed to save outfit to history")
        if shoes_note:
            await message.answer(shoes_note)
        if random.random() < 0.3:
            await message.answer(random.choice(COMPLIMENTS))

        # Тизеры для free-пользователей
        user = await get_or_create_user(user_id)
        count = user.get("outfit_requests_count", 0) + 1  # +1 т.к. increment ещё не отразился в объекте

        # Опрос после каждого 3-го образа
        if count > 0 and count % 3 == 0:
            try:
                from bot.routers.survey import show_survey_if_eligible
                await show_survey_if_eligible(message.bot, user_id)
            except Exception:
                logging.exception("Failed to show survey after outfit")


_NEUTRAL_COLORS = {
    "black", "white", "gray", "grey", "navy", "beige", "brown", "cream",
    "чёрный", "белый", "серый", "бежевый", "тёмно-синий", "коричневый",
}


def _extract_items_details(
    all_items: list[dict],
    items_payload: dict[str, list[str]],
) -> dict[str, dict]:
    """Извлекает атрибуты вещей из образа для объяснения."""
    # file_id → item dict
    fid_to_item: dict[str, dict] = {}
    for item in all_items:
        for fid_key in ("processed_file_id", "telegram_file_id"):
            fid = item.get(fid_key)
            if isinstance(fid, str) and fid.strip():
                fid_to_item[fid] = item

    details: dict[str, dict] = {}
    for category, file_ids in items_payload.items():
        for fid in file_ids:
            item = fid_to_item.get(fid)
            if item:
                details[category] = {
                    "type": item.get("type"),
                    "display_name": item.get("display_name"),
                    "primary_color": item.get("primary_color"),
                    "season": item.get("season"),
                    "formality": item.get("formality"),
                }
                break
    return details


def _items_from_payload(all_items: list[dict], items_payload: dict) -> list[dict]:
    by_file: dict[str, dict] = {}
    for item in all_items:
        for key in ("processed_file_id", "telegram_file_id"):
            file_id = item.get(key)
            if isinstance(file_id, str) and file_id:
                by_file[file_id] = item
    found: list[dict] = []
    seen: set[int] = set()
    for file_ids in (items_payload or {}).values():
        for file_id in file_ids or []:
            item = by_file.get(file_id)
            if item is None or id(item) in seen:
                continue
            seen.add(id(item))
            found.append(item)
    return found


def _payload_from_items(items: list[dict]) -> dict[str, list[str]]:
    payload = {slot: [] for slot in ("top", "bottom", "dress", "outerwear", "shoes", "accessories", "headwear")}
    for item in items:
        category = effective_category(item)
        slot = {"onepiece": "dress", "accessory": "accessories", "headwear": "headwear"}.get(category or "", category or "")
        file_id = item.get("processed_file_id") or item.get("telegram_file_id")
        if slot in payload and isinstance(file_id, str) and file_id:
            payload[slot].append(file_id)
    return payload


def _build_why_text(
    items_details: dict[str, dict],
    occasion_code: str,
    why: str = "",
    issues: list[str] | None = None,
) -> str:
    """Объяснение стилиста или замечания оценки. Цвета показываем по-русски."""
    if why or issues:
        from services.outfit_text_check import caption_without_blame

        lines = [why] if why else []
        for issue in issues or []:
            if issue and issue not in (why or ""):
                lines.append(issue)
        return caption_without_blame(list(items_details.values()), "\n\n".join(lines[:4]), issues)

    colors = []
    for details in items_details.values():
        color = (details.get("primary_color") or "").strip()
        if color and color.lower() != "unknown":
            colors.append(translate_color(color) or color)
    parts = []
    if colors:
        parts.append("Цвета: " + ", ".join(dict.fromkeys(colors)) + ".")
    for issue in issues or []:
        parts.append(issue)
    if not parts:
        label = OCCASION_TITLES.get(occasion_code, "образ")
        parts.append(f"Это {label.lower()}, собранный из твоих вещей.")
    return "\n\n".join(parts)


@router.callback_query(F.data == "outfit:like")
async def like_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    try:
        data = await state.get_data()
        if not data.get("last_outfit_items_payload"):
            if callback.message:
                await callback.message.answer("Не вижу последний образ…")
            return

        if callback.message:
            await log_outfit_feedback(
                user_id=callback.from_user.id,
                occasion=data.get("last_occasion_code", ""),
                season=data.get("last_season", ""),
                action="like",
                items=data["last_outfit_items_payload"],
            )
            await callback.message.answer(
                "Отлично! Я буду учитывать это при следующих подборках.",
                reply_markup=after_like_keyboard(),
            )
            await _log_outfit_event("outfit_like", callback.message, user_id=callback.from_user.id)
            # Опрос после первого лайка
            try:
                from bot.routers.survey import show_survey_if_eligible
                await show_survey_if_eligible(callback.message.bot, callback.from_user.id)
            except Exception:
                logging.exception("Failed to show survey after like")
    except Exception:
        logging.exception("Failed to handle outfit like callback")


@router.callback_query(F.data == "outfit:why")
async def why_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    try:
        data = await state.get_data()
        items_details = data.get("last_outfit_items_details")
        occasion_code = data.get("last_occasion_code", "casual")
        if not items_details:
            if callback.message:
                await callback.message.answer("Не вижу последний образ…")
            return

        if callback.message:
            await callback.message.answer(
                _build_why_text(
                    items_details,
                    occasion_code,
                    why=data.get("last_outfit_why") or "",
                    issues=data.get("last_outfit_issues") or [],
                ),
                reply_markup=after_why_keyboard(),
            )
            await _log_outfit_event("outfit_why", callback.message, user_id=callback.from_user.id)
    except Exception:
        logging.exception("Failed to handle outfit why callback")


@router.callback_query(F.data == "outfit:reroll")
async def reroll_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    try:
        data = await state.get_data()
        last_items = data.get("last_outfit_items_payload")
        occasion_code = data.get("last_occasion_code")
        season = data.get("last_season", "all")

        if not last_items or not occasion_code:
            if callback.message:
                await callback.message.answer("Не вижу последний образ…")
            return

        await log_outfit_feedback(
            user_id=callback.from_user.id,
            occasion=occasion_code,
            season=season,
            action="reroll",
            items=last_items,
        )

        if not callback.message:
            return

        if await pause_for_gender(
            callback.message,
            state,
            {"kind": "reroll", "user_id": callback.from_user.id},
        ):
            return

        allowed, reason = await can_generate_outfit(callback.from_user.id)
        if not allowed:
            await record_paywall_hit(callback.from_user.id)
            text, keyboard = await club_paywall(callback.from_user.id)
            await callback.message.answer(text or reason, reply_markup=keyboard)
            return

        await callback.message.answer("Собираю альтернативный вариант…")
        await _log_outfit_event(
            "outfit_reroll", callback.message, user_id=callback.from_user.id, occasion=occasion_code, season=season
        )

        items = await get_items(callback.from_user.id)
        if not items:
            await callback.message.answer(
                "Пока в гардеробе мало вещей. Добавь ещё вещи, и я соберу альтернативу.",
                reply_markup=menu_keyboard(),
            )
            return

        # Build file_id → (user_id, item_id) mapping for S3 authorized download
        reroll_s3_items = _s3_item_map(items, callback.from_user.id)

        # Collect file_ids from previous outfit to exclude
        prev_file_ids: set[str] = set()
        if last_items:
            for fids in last_items.values():
                if isinstance(fids, list):
                    prev_file_ids.update(fids)

        new_outfit: OutfitResult | None = None
        generation_error = False
        for _ in range(3):
            try:
                candidates = await outfit_service.generate_outfits(
                    items=items,
                    occasion=occasion_code,
                    season=season,
                    count=1,
                    user_id=callback.from_user.id,
                    exclude_file_ids=prev_file_ids,
                    viewer_gender=_fit_gender(await _viewer_gender(state, callback.from_user.id)),
                )
            except Exception:
                logging.exception("Reroll generation failed")
                generation_error = True
                break
            if not candidates:
                break
            if candidates[0].items != last_items:
                new_outfit = candidates[0]
                break

        if generation_error:
            await callback.message.answer(
                "Ошибка при подборе. Попробуй позже.",
                reply_markup=menu_keyboard(),
            )
            return

        if new_outfit is None:
            await callback.message.answer(
                "Сейчас это самый близкий вариант… Добавь ещё вещей, чтобы я собрала более разнообразные образы.",
                reply_markup=outfit_reaction_keyboard(),
            )
            return

        title = OCCASION_TITLES.get(occasion_code, "Образ")
        await callback.message.answer(title)

        outfit_image = await outfit_image_service.render_outfit_image(
            bot=callback.message.bot,
            items_payload=new_outfit.items,
            s3_items=reroll_s3_items or None,
            occasion=occasion_code,
            season=season,
        )

        if outfit_image:
            await safe_answer_photo(callback.message, photo=BufferedInputFile(outfit_image, filename="outfit.png"))
        else:
            outfit_file_ids = _collect_outfit_file_ids(new_outfit.items)
            if not outfit_file_ids:
                await callback.message.answer("Не получилось показать этот образ. Попробуйте еще раз чуть позже.")
                return

            await callback.message.answer("Не удалось собрать единую картинку, показываю реальные вещи по очереди:")
            await _send_outfit_item_photos(callback.message, items, new_outfit.items, callback.from_user.id)

        reroll_details = _extract_items_details(items, new_outfit.items)
        await _remember_outfit(
            state,
            new_outfit.items,
            items_details=reroll_details,
            occasion_code=occasion_code,
            season=season,
            image_prompt=new_outfit.image_prompt,
            why=new_outfit.why or new_outfit.description,
            issues=new_outfit.issues,
            score=new_outfit.score,
        )
        await increment_outfit_count(callback.from_user.id)
        await _log_outfit_event(
            "outfit_shown", callback.message, user_id=callback.from_user.id, occasion=occasion_code, season=season
        )
        await _send_outfit_reaction_prompt(callback.message)
    except Exception:
        logging.exception("Failed to handle outfit reroll callback")


def payload_for_multi_visualize(multi_outfits: list, number: int) -> tuple[dict, str] | None:
    """Образ N из выдачи, без лайка и без подмены выбранного номера."""
    if number < 1 or number > len(multi_outfits or []):
        return None
    chosen = multi_outfits[number - 1] or {}
    payload = chosen.get("items_payload") or {}
    if not payload:
        return None
    return payload, chosen.get("image_prompt") or ""


@router.callback_query(F.data.regexp(r"^outfit:visualize:\d+$"))
async def visualize_outfit_from_list(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message or not callback.data:
        return
    number = int(callback.data.rsplit(":", 1)[1])
    data = await state.get_data()
    resolved = payload_for_multi_visualize(data.get("multi_outfits") or [], number)
    if not resolved:
        await callback.message.answer("Не вижу этот образ. Подбери образы ещё раз.")
        return
    items_payload, image_prompt = resolved
    chosen = (data.get("multi_outfits") or [])[number - 1] or {}
    await state.update_data(
        last_outfit_items_payload=items_payload,
        last_image_prompt=image_prompt,
        last_outfit_why=chosen.get("why") or "",
        last_outfit_issues=chosen.get("issues") or [],
        last_outfit_score=chosen.get("score"),
    )
    await visualize_outfit(callback, state)


async def _stop_weak_mannequin(callback: CallbackQuery, state: FSMContext, data: dict, items_payload: dict) -> bool:
    """True — манекен не рисуем, пользователю показана развилка."""
    if data.get("mannequin_force"):
        await state.update_data(mannequin_force=False)
        return False
    wardrobe = await get_items(callback.from_user.id)
    outfit_items = _items_from_payload(wardrobe, items_payload)
    if not outfit_items:
        return False
    occasion = data.get("last_occasion_code") or "casual"
    season = data.get("last_season") or "all"
    scored = score_outfit(outfit_items, occasion=occasion, season=season)
    weak = scored.rejected or (scored.score is not None and scored.score < show_threshold())
    if not weak:
        return False
    swap = suggest_one_swap(
        outfit_items,
        wardrobe,
        occasion=occasion,
        season=season,
        base_item_id=data.get("last_base_item_id"),
    )
    notes = (scored.issues or [explain_score(scored)])[:3]
    lines = ["Этот образ лучше не рисовать на манекене:", *[f"• {note}" for note in notes]]
    if swap is None:
        lines.append("Замены одной вещи, которая улучшит образ, не нашла.")
        await state.update_data(pending_swap_add_id=None, pending_swap_remove_id=None)
    else:
        await state.update_data(
            pending_swap_add_id=swap.add_item.get("id"),
            pending_swap_remove_id=swap.remove_id,
        )
    await callback.message.answer(
        "\n".join(lines),
        reply_markup=mannequin_review_keyboard(can_improve=swap is not None),
    )
    return True


@router.callback_query(F.data == "outfit:visualize")
async def visualize_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    try:
        if not callback.message:
            return

        data = await state.get_data()
        items_payload = data.get("last_outfit_items_payload")
        if not items_payload:
            await callback.message.answer("Не вижу последний образ. Подбери образ ещё раз.")
            return

        user = await get_or_create_user(callback.from_user.id)
        is_premium = subscription_is_active(user)
        allowed, _reason = await can_generate_mannequin(callback.from_user.id)

        if not allowed:
            await record_paywall_hit(callback.from_user.id)
            text, keyboard = await club_paywall(callback.from_user.id)
            await callback.message.answer(
                "Образ на манекене входит в клуб.\n\n" + text,
                reply_markup=keyboard,
            )
            return

        if await pause_for_gender(
            callback.message,
            state,
            {"kind": "visualize", "user_id": callback.from_user.id},
        ):
            return
        data = await state.get_data()

        if await _stop_weak_mannequin(callback, state, data, items_payload):
            return

        await callback.message.answer("Собираю образ на манекене… Это займёт 15–30 секунд.")

        wardrobe: list[dict] = []
        try:
            wardrobe = await get_items(callback.from_user.id)
        except Exception:
            logging.exception("Failed to load wardrobe for mannequin")
        outfit_items = _items_from_payload(wardrobe, items_payload)
        garment_lock = garment_attribute_line(outfit_items)
        brief = await describe_items_for_mannequin(
            callback.message.bot,
            items_payload,
            wardrobe_items=wardrobe,
            user_id=callback.from_user.id,
        )
        description = brief.description
        if not description and not brief.references:
            # Fallback на старый метод
            image_prompt = data.get("last_image_prompt")
            if image_prompt:
                generated = await image_service.generate_image(image_prompt)
                if generated:
                    await _send_text_only_mannequin(
                        callback.message, generated, items_payload, callback.from_user.id,
                    )
                    await _log_outfit_event("outfit_visualize", callback.message, user_id=callback.from_user.id)
                    return
            await callback.message.answer("Не удалось собрать образ на манекене. Попробуйте чуть позже.")
            return

        mannequin_image = await generate_mannequin_image(
            description,
            is_premium=is_premium,
            references=brief.references,
            gender=_fit_gender(await _viewer_gender(state, callback.from_user.id)),
            garment_lock=garment_lock,
        )
        if not mannequin_image:
            # Fallback 1: коллаж из реальных фото
            s3_items: dict[str, tuple[int, int]] = {}
            try:
                items = await get_items(callback.from_user.id)
                s3_items = _s3_item_map(items, callback.from_user.id)
            except Exception:
                pass
            collage = await outfit_image_service.render_outfit_image(
                bot=callback.message.bot,
                items_payload=items_payload,
                s3_items=s3_items or None,
                occasion=data.get("last_occasion_code"),
                season=data.get("last_season"),
            )
            if collage:
                await safe_answer_photo(callback.message,
                    photo=BufferedInputFile(collage, filename="outfit_collage.png"),
                    caption=(
                        "Образ на манекене сейчас не получился. "
                        "Вот коллаж из твоих вещей. Можно нажать «🧍» ещё раз."
                    ),
                )
                await _log_outfit_event(
                    "outfit_visualize_collage_fallback", callback.message, user_id=callback.from_user.id
                )
                return
            # Fallback 2: стилизация по описанию. Без vision-описания это картинка не по фото вещей.
            image_prompt = data.get("last_image_prompt")
            if image_prompt and description:
                generated = await image_service.generate_image(image_prompt)
                if generated:
                    await _send_text_only_mannequin(
                        callback.message, generated, items_payload, callback.from_user.id,
                    )
                    await _log_outfit_event("outfit_visualize", callback.message, user_id=callback.from_user.id)
                    return
            await callback.message.answer("Не удалось собрать образ на манекене. Попробуйте чуть позже.")
            return

        mannequin_count = await increment_mannequin_free_count(callback.from_user.id)
        quality_note = ""
        if not is_premium and not settings.free_test_mode:
            quality_note = "\n\n💎 С подпиской — образ на манекене в премиум-качестве"
        remaining_note = ""
        limit = int(settings.free_mannequin_limit or 0)
        if settings.free_test_mode and not is_premium and limit > 0:
            left = max(limit - mannequin_count, 0)
            remaining_note = f"\n\nОсталось {left} бесплатных манекенов"
        await safe_answer_photo(callback.message,
            photo=BufferedInputFile(mannequin_image, filename="mannequin_outfit.png"),
            caption=mannequin_user_caption(
                mannequin_image,
                quality_note=quality_note,
                remaining_note=remaining_note,
            ),
        )
        if getattr(mannequin_image, "path", "edits") == "generations":
            await _attach_real_cutout_collage(callback.message, items_payload, callback.from_user.id)
        await _log_outfit_event(
            "outfit_visualize", callback.message, user_id=callback.from_user.id, premium=is_premium
        )
    except Exception:
        logging.exception("Failed to handle outfit visualize callback")


@router.callback_query(F.data == "outfit:draw_anyway")
async def draw_mannequin_anyway(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(mannequin_force=True)
    await visualize_outfit(callback, state)


@router.callback_query(F.data == "outfit:skip_draw")
async def skip_mannequin(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    await state.update_data(pending_swap_add_id=None, pending_swap_remove_id=None)
    if callback.message:
        await callback.message.answer("Манекен не рисую.")


@router.callback_query(F.data == "outfit:improve")
async def improve_outfit_before_mannequin(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    data = await state.get_data()
    wardrobe = await get_items(callback.from_user.id)
    current = _items_from_payload(wardrobe, data.get("last_outfit_items_payload") or {})
    add_item = next((item for item in wardrobe if item.get("id") == data.get("pending_swap_add_id")), None)
    remove_id = data.get("pending_swap_remove_id")
    if add_item is None or not current:
        await callback.message.answer(
            "Замены одной вещи, которая улучшит образ, не нашла.",
            reply_markup=mannequin_review_keyboard(can_improve=False),
        )
        return
    replaced = False
    updated: list[dict] = []
    for item in current:
        if not replaced and item.get("id") == remove_id:
            updated.append(add_item)
            replaced = True
        else:
            updated.append(item)
    if not replaced:
        await callback.message.answer(
            "Замены одной вещи, которая улучшит образ, не нашла.",
            reply_markup=mannequin_review_keyboard(can_improve=False),
        )
        return
    payload = _payload_from_items(updated)
    occasion = data.get("last_occasion_code") or "casual"
    season = data.get("last_season") or "all"
    scored = score_outfit(updated, occasion=occasion, season=season)
    why = explain_score(scored)
    details = _extract_items_details(wardrobe, payload)
    await _remember_outfit(
        state,
        payload,
        details,
        occasion,
        season,
        data.get("last_image_prompt"),
        why=why,
        issues=scored.issues,
        score=scored.score,
    )
    await state.update_data(pending_swap_add_id=None, pending_swap_remove_id=None, mannequin_force=False)
    collage = await outfit_image_service.render_outfit_image(
        bot=callback.message.bot,
        items_payload=payload,
        s3_items=_s3_item_map(wardrobe, callback.from_user.id) or None,
        occasion=occasion,
        season=season,
    )
    if collage:
        await safe_answer_photo(
            callback.message,
            photo=BufferedInputFile(collage, filename="outfit_improved.png"),
        )
    await callback.message.answer(why)
    await callback.message.answer(
        "Нарисовать манекен уже по этому составу?",
        reply_markup=outfit_reaction_keyboard(),
    )


@router.message(F.text.in_({"✨ Собрать образ", "👗 Собрать образы", "Образы"}))
async def request_outfit(message: Message, state: FSMContext) -> None:
    await state.set_state(BotStates.request_occasion)
    await state.update_data(pending_base_item_id=None, capsule_items_ids=None)
    await message.answer(
        "Куда ты сегодня идёшь?\n"
        "Я подберу вариант, который будет уместным и уверенным.",
        reply_markup=menu_keyboard(),
    )
    await message.answer("Выбери повод:", reply_markup=occasion_keyboard())


_VIEWER_GENDERS = {"male", "female", "unspecified"}
_GENDER_LABELS = {"male": "мужской", "female": "женский", "unspecified": "не указывать"}


def _actor_from(value: object) -> int:
    try:
        actor = int(value) if value else 0
    except (TypeError, ValueError):
        return 0
    return actor if actor > 0 else 0


async def _viewer_gender(state: FSMContext, user_id: int | None = None) -> str | None:
    """Сначала профиль. Если там пусто — то, что уже есть в этом диалоге."""
    actor = _actor_from(user_id)
    if actor:
        try:
            saved = await get_user_gender(actor)
        except Exception:
            logging.debug("profile gender is unavailable", exc_info=True)
            saved = None
        if saved in _VIEWER_GENDERS:
            return saved
    try:
        data = await state.get_data()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    gender = data.get("viewer_gender")
    return gender if gender in _VIEWER_GENDERS else None


def _fit_gender(gender: str | None) -> str | None:
    """Для подбора «не указывать» не значит «как для женщины»."""
    return gender if gender in {"male", "female"} else None


async def pause_for_gender(message: Message, state: FSMContext, pending: dict) -> bool:
    """True — вопрос о силуэте уже на экране, подбор и манекен ещё не начаты."""
    actor = _actor_from(pending.get("user_id")) or _actor_from(_actor_id(message))
    known = await _viewer_gender(state, actor)
    if known:
        try:
            data = await state.get_data()
        except Exception:
            data = None
        if isinstance(data, dict) and data.get("viewer_gender") not in _VIEWER_GENDERS:
            await state.update_data(viewer_gender=known)
        return False
    await state.update_data(pending_gender_action=pending)
    await message.answer(
        "Перед подбором скажи, какой силуэт тебе ближе.",
        reply_markup=gender_keyboard(),
    )
    return True


async def gender_change_text(user_id: int) -> str:
    """Текст смены силуэта. Клавиатуру клеит Telegram или MAX отдельно."""
    current = None
    actor = _actor_from(user_id)
    if actor:
        try:
            current = await get_user_gender(actor)
        except Exception:
            logging.debug("profile gender is unavailable", exc_info=True)
            current = None
    if current in _GENDER_LABELS:
        return f"Сейчас силуэт: {_GENDER_LABELS[current]}. Выбери другой, если хочешь сменить."
    return "Какой силуэт тебе ближе? Потом его можно сменить."


async def ask_to_change_gender(message: Message, user_id: int) -> None:
    """Смена силуэта. Отдельного экрана профиля нет: кнопка в гардеробе и команда /gender."""
    await message.answer(await gender_change_text(user_id), reply_markup=gender_keyboard())


async def pause_for_city(message: Message, state: FSMContext, user_id: int, pending: dict) -> bool:
    """True — вопрос о городе уже на экране, подбор ещё не начат."""
    await get_or_create_user(user_id)
    if await is_location_confirmed(user_id):
        return False
    await state.set_state(BotStates.setting_city)
    await state.update_data(pending_after_city={"user_id": user_id, **pending})
    from bot.routers.menu import ask_city
    await ask_city(message, state)
    return True


async def resume_after_city(message: Message, state: FSMContext, user_id: int | None = None) -> None:
    data = await state.get_data()
    pending = dict(data.get("pending_after_city") or {})
    await state.update_data(pending_after_city=None)
    if not pending:
        return
    uid = int(pending.get("user_id") or user_id or 0)
    kind = pending.get("kind")
    if kind == "quick":
        await _resume_quick_outfit(message, state, uid)
        return
    if kind == "occasion":
        await start_occasion(message, state, pending.get("occasion") or "casual", user_id=uid)


async def _resume_quick_outfit(message: Message, state: FSMContext, user_id: int) -> None:
    from services.weather_service import detect_season_for_user
    season, weather_msg = await detect_season_for_user(user_id)
    if weather_msg:
        await message.answer(weather_msg)
    await _generate_and_show_outfit(
        message=message,
        state=state,
        occasion_code="casual",
        season=season,
        user_id=user_id,
    )


async def _remember_weather(message: Message, state: FSMContext, user_id: int) -> str:
    from datetime import date
    from services.weather_service import detect_season_for_user
    season, weather_msg = await detect_season_for_user(user_id)
    data = await state.get_data()
    today = date.today().isoformat()
    if weather_msg and data.get("last_weather_date") != today:
        await message.answer(weather_msg)
        await state.update_data(last_weather_date=today)
    return season


async def _generate_from_occasion(message: Message, state: FSMContext, occasion: str, user_id: int) -> None:
    """Сразу подбор по всему гардеробу, как «Бот выберет сам». Капсула — отдельная кнопка."""
    data = await state.get_data()
    base_id = data.get("pending_base_item_id")
    exclude_id = data.get("exclude_base_item_id")
    capsule_ids = data.get("capsule_items_ids")
    await state.update_data(pending_base_item_id=None, exclude_base_item_id=None)

    items = await get_items(user_id)
    if capsule_ids:
        allowed = set(capsule_ids)
        filtered = [item for item in items if item.get("id") in allowed]
        await state.update_data(capsule_items_ids=None)
        if filtered:
            items = filtered
    if not items:
        await message.answer("Гардероб пуст.", reply_markup=menu_keyboard())
        await state.set_state(BotStates.menu)
        return

    season = await _remember_weather(message, state, user_id)
    base_item = None
    if base_id:
        base_item = next((item for item in items if item.get("id") == base_id), None)
        if base_item is None:
            full = await get_items(user_id)
            base_item = next((item for item in full if item.get("id") == base_id), None)
            if base_item is not None:
                items = [*items, base_item]
        if base_item is None:
            await message.answer("Вещь не найдена.", reply_markup=menu_keyboard())
            await state.set_state(BotStates.menu)
            return
    else:
        pool = items
        if exclude_id is not None:
            alternative = [item for item in items if item.get("id") != exclude_id]
            if alternative:
                pool = alternative
        fit = _fit_gender(await _viewer_gender(state, user_id))
        base_item = outfit_service.pick_base_item(pool, season, occasion=occasion, viewer_gender=fit)
        if base_item is None and pool is not items:
            base_item = outfit_service.pick_base_item(items, season, occasion=occasion, viewer_gender=fit)
        if base_item is None:
            lines = [WINTER_OFFICE_FEW_WARM] if winter_office(occasion, season) else []
            await message.answer(
                "\n".join(lines) or "Не удалось выбрать базовую вещь.",
                reply_markup=menu_keyboard(),
            )
            await state.set_state(BotStates.menu)
            return

    await _generate_and_show_multi_outfits(
        message=message,
        state=state,
        occasion=occasion,
        season=season,
        base_item_id=base_item["id"],
        items=items,
        base_item=base_item,
        user_id=user_id,
        base_is_auto=not base_id,
    )


async def start_occasion(
    message: Message,
    state: FSMContext,
    occasion: str,
    user_id: int = 0,
    *,
    locked: bool = False,
) -> None:
    user_id = _actor_id(message, user_id)
    if await pause_for_city(
        message,
        state,
        user_id,
        {"kind": "occasion", "occasion": occasion},
    ):
        return
    if await pause_for_gender(
        message,
        state,
        {"kind": "occasion", "occasion": occasion, "user_id": user_id, "locked": locked},
    ):
        return
    if locked:
        await _generate_from_occasion(message, state, occasion, user_id)
        return
    if user_id in _MULTI_BUSY:
        await message.answer("Уже подбираю, подожди немного")
        return
    _MULTI_BUSY.add(user_id)
    try:
        await _generate_from_occasion(message, state, occasion, user_id)
    finally:
        _MULTI_BUSY.discard(user_id)


@router.callback_query(F.data.regexp(r"^gender:(male|female|unspecified)$"))
async def gender_chosen(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message or not callback.data:
        return
    choice = callback.data.split(":", 1)[1]
    data = await state.get_data()
    pending = dict(data.get("pending_gender_action") or {}) if isinstance(data, dict) else {}
    await state.update_data(viewer_gender=choice, pending_gender_action=None)
    actor = _actor_from(pending.get("user_id")) or _actor_from(callback.from_user.id if callback.from_user else 0)
    if actor:
        await set_user_gender(actor, choice)
    kind = pending.get("kind")
    user_id = int(pending.get("user_id") or callback.from_user.id)
    if kind == "occasion":
        await start_occasion(
            callback.message,
            state,
            pending.get("occasion") or "casual",
            user_id=user_id,
            locked=bool(pending.get("locked")),
        )
        return
    if kind == "visualize":
        await visualize_outfit(callback, state)
        return
    if kind == "reroll":
        await reroll_outfit(callback, state)
        return
    if kind == "single":
        await _generate_and_show_outfit(
            callback.message,
            state,
            pending.get("occasion") or "casual",
            season=pending.get("season") or "all",
            count=int(pending.get("count") or 1),
            user_id=user_id,
        )
        return
    await callback.message.answer("Запомнила. Можешь собирать образ.", reply_markup=menu_keyboard())


@router.callback_query(F.data.startswith("occ:"))
@_single_flight
async def occasion_picked(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message or not callback.data:
        return
    code = callback.data.split(":", 1)[1]
    if code not in OCCASION_TITLES and code != "casual":
        await callback.message.answer("Меню обновилось", reply_markup=menu_keyboard())
        return
    await state.set_state(BotStates.menu)
    await start_occasion(callback.message, state, code, user_id=callback.from_user.id, locked=True)


@router.message(BotStates.request_occasion, F.text)
async def set_occasion(message: Message, state: FSMContext) -> None:
    from bot.routers.menu import leave_menu_button
    if await leave_menu_button(message, state):
        return

    from bot.free_text import interpret_free_text

    occasion = OCCASIONS.get(message.text or "")
    if not occasion:
        guessed = interpret_free_text(message.text or "")
        if guessed and guessed != "outfit":
            occasion = guessed
    if not occasion:
        await message.answer(
            "Не понял повод. Выбери кнопку или напиши: работа, свидание, прогулка.",
            reply_markup=occasion_keyboard(),
        )
        return
    await start_occasion(message, state, occasion)


async def handle_idle_text(message: Message, state: FSMContext) -> None:
    """Текст в меню или без состояния. Анкеты сюда не попадают."""
    from bot.free_text import interpret_free_text

    intent = interpret_free_text(message.text or "")
    if intent == "outfit":
        await request_outfit(message, state)
        return
    if intent:
        await start_occasion(message, state, intent)
        return
    await message.answer(
        "Я рядом. Нажми «✨ Собрать образ» или напиши, куда идёшь: работа, свидание, прогулка.",
        reply_markup=menu_keyboard(),
    )


async def _generate_and_show_multi_outfits(
    message: Message,
    state: FSMContext,
    occasion: str,
    season: str,
    base_item_id: int,
    items: list[dict],
    base_item: dict,
    user_id: int | None = None,
    base_is_auto: bool = False,
) -> None:
    """Generate 3 outfits around base and display them."""
    # Trial gating. Из callback передают callback.from_user.id: message.from_user там — бот.
    user_id = _actor_id(message, user_id)
    await get_or_create_user(user_id)
    allowed, reason = await can_generate_outfit(user_id)
    if not allowed:
        await record_paywall_hit(user_id)
        text, keyboard = await club_paywall(user_id)
        await message.answer(text or reason, reply_markup=keyboard)
        await state.set_state(BotStates.menu)
        return

    blockers, shoes_note = outfit_requirement_messages(items, occasion)
    if blockers:
        lines = blockers + ([shoes_note] if shoes_note else [])
        await message.answer("\n".join(lines), reply_markup=menu_keyboard())
        await state.set_state(BotStates.menu)
        return

    await message.answer("Подбираю 3 образа…")

    outfits = await outfit_service.generate_outfits_around_base(
        items=items,
        base_item_id=base_item_id,
        occasion=occasion,
        season=season,
        count=3,
        user_id=user_id,
        base_is_auto=base_is_auto,
        viewer_gender=_fit_gender(await _viewer_gender(state, user_id)),
    )

    if not outfits:
        lines = list(blockers)
        if winter_office(occasion, season):
            lines.append(WINTER_OFFICE_FEW_WARM)
        if shoes_note:
            lines.append(shoes_note)
        await message.answer("\n".join(lines) or ADD_TOP_MESSAGE, reply_markup=menu_keyboard())
        await state.set_state(BotStates.menu)
        return

    s3_items = _s3_item_map(items, user_id)

    # Show base item info
    base_cat_emoji = {"onepiece": "👔", "bottom": "👖", "top": "👕", "outerwear": "🧥"}.get(
        normalize_category(base_item.get("category")), "📦"
    )
    from bot.utils.translate import item_label
    base_label = item_label(base_item)
    if base_label:
        await message.answer(f"{base_cat_emoji} Базовая вещь: {base_label}")

    # Номер и общее число — только по образам, которые удалось показать.
    prepared = []
    for outfit in outfits:
        outfit_image = await outfit_image_service.render_outfit_image(
            bot=message.bot,
            items_payload=outfit.items,
            s3_items=s3_items or None,
            occasion=occasion,
            season=season,
        )
        file_ids = _collect_outfit_file_ids(outfit.items)
        if outfit_image or file_ids:
            prepared.append((outfit, outfit_image))

    outfits_data = []
    total = len(prepared)
    for index, (outfit, outfit_image) in enumerate(prepared, start=1):
        await message.answer(f"Образ {index}/{total}:")
        if outfit_image:
            await safe_answer_photo(message,
                photo=BufferedInputFile(outfit_image, filename=f"outfit_{index}.png"),
            )
        else:
            await _send_outfit_item_photos(message, items, outfit.items, user_id)

        if outfit.description:
            await message.answer(outfit.description)

        outfits_data.append({
            "items_payload": outfit.items,
            "items_details": _extract_items_details(items, outfit.items),
            "image_prompt": outfit.image_prompt,
            "why": outfit.why or outfit.description,
            "issues": outfit.issues or [],
            "score": outfit.score,
        })

    await state.update_data(
        multi_outfits=outfits_data,
        last_occasion_code=occasion,
        last_season=season,
        last_base_item_id=base_item_id,
    )
    await state.set_state(BotStates.menu)

    if not outfits_data:
        await message.answer(
            "Не получилось показать образы. Попробуй ещё раз чуть позже.",
            reply_markup=menu_keyboard(),
        )
        await state.set_state(BotStates.menu)
        return

    await increment_outfit_count(user_id)

    hint = outfit_choice_hint(len(outfits_data))
    await message.answer(hint, reply_markup=outfit_choice_keyboard(len(outfits_data)))

    if len(outfits_data) < 3:
        if winter_office(occasion, season):
            await message.answer(f"Показано {len(outfits_data)} из 3. {WINTER_OFFICE_FEW_WARM}")
        else:
            await message.answer(f"Показано {len(outfits_data)} из 3 — добавь больше вещей для разнообразия.")
    if shoes_note:
        await message.answer(shoes_note)


@router.callback_query(F.data.startswith("base:item:"))
@_single_flight
async def base_item_selected(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    parts = (callback.data or "").split(":")
    try:
        item_id = int(parts[2])
    except (IndexError, ValueError):
        await callback.message.answer("Меню обновилось", reply_markup=menu_keyboard())
        return
    occasion = parts[3] if len(parts) > 3 else "casual"

    user_id = callback.from_user.id
    items = await get_items(user_id)
    base_item = next((i for i in items if i.get("id") == item_id), None)
    if not base_item:
        await callback.message.answer("Вещь не найдена.", reply_markup=menu_keyboard())
        return

    from datetime import date
    from services.weather_service import detect_season_for_user
    season, weather_msg = await detect_season_for_user(user_id)
    data = await state.get_data()
    today = date.today().isoformat()
    if weather_msg and data.get("last_weather_date") != today:
        await callback.message.answer(weather_msg)
        await state.update_data(last_weather_date=today)

    # Filter by capsule if set
    capsule_ids = data.get("capsule_items_ids")
    if capsule_ids:
        capsule_id_set = set(capsule_ids)
        filtered_items = [it for it in items if it.get("id") in capsule_id_set]
        await state.update_data(capsule_items_ids=None)
        if not filtered_items:
            filtered_items = items
        # Ensure base item is included
        if base_item not in filtered_items:
            filtered_items.append(base_item)
    else:
        filtered_items = items

    await _generate_and_show_multi_outfits(
        message=callback.message,
        state=state,
        occasion=occasion,
        season=season,
        base_item_id=item_id,
        items=filtered_items,
        base_item=base_item,
        user_id=user_id,
    )


@router.callback_query(F.data.startswith("base:auto:"))
@_single_flight
async def base_auto_selected(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    parts = (callback.data or "").split(":")
    if len(parts) < 3 or not parts[2]:
        await callback.message.answer("Меню обновилось", reply_markup=menu_keyboard())
        return
    occasion = parts[2]

    user_id = callback.from_user.id
    items = await get_items(user_id)

    from datetime import date
    from services.weather_service import detect_season_for_user
    season, weather_msg = await detect_season_for_user(user_id)
    data = await state.get_data()
    today = date.today().isoformat()
    if weather_msg and data.get("last_weather_date") != today:
        await callback.message.answer(weather_msg)
        await state.update_data(last_weather_date=today)

    # Filter by capsule if set
    capsule_ids = data.get("capsule_items_ids")
    if capsule_ids:
        capsule_id_set = set(capsule_ids)
        filtered_items = [it for it in items if it.get("id") in capsule_id_set]
        await state.update_data(capsule_items_ids=None)
        if not filtered_items:
            filtered_items = items
    else:
        filtered_items = items

    base_item = outfit_service.pick_base_item(
        filtered_items,
        season,
        occasion=occasion,
        viewer_gender=_fit_gender(await _viewer_gender(state, user_id)),
    )
    if not base_item:
        await callback.message.answer("Не удалось выбрать базовую вещь.", reply_markup=menu_keyboard())
        return

    await _generate_and_show_multi_outfits(
        message=callback.message,
        state=state,
        occasion=occasion,
        season=season,
        base_item_id=base_item["id"],
        items=filtered_items,
        base_item=base_item,
        user_id=user_id,
        base_is_auto=True,
    )


@router.callback_query(F.data.startswith("outfit:pick:"))
async def outfit_pick(callback: CallbackQuery, state: FSMContext) -> None:
    """User picked one of the 3 outfits."""
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    pick_idx = int(callback.data.split(":")[2]) - 1  # 0-indexed
    data = await state.get_data()
    multi_outfits = data.get("multi_outfits", [])
    occasion_code = data.get("last_occasion_code", "casual")
    season = data.get("last_season", "all")

    if pick_idx < 0 or pick_idx >= len(multi_outfits):
        await callback.message.answer("Образ не найден.")
        return

    chosen = multi_outfits[pick_idx]
    items_payload = chosen["items_payload"]
    items_details = chosen["items_details"]
    image_prompt = chosen.get("image_prompt")

    # Log feedback
    await log_outfit_feedback(
        user_id=callback.from_user.id,
        occasion=occasion_code,
        season=season,
        action="like",
        items=items_payload,
    )

    # Remember as last outfit for why/visualize
    await _remember_outfit(
        state=state,
        items_payload=items_payload,
        items_details=items_details,
        occasion_code=occasion_code,
        season=season,
        image_prompt=image_prompt,
    )

    # Save to history
    history_ids = [fid for fids in items_payload.values() for fid in fids if fid]
    try:
        await save_outfit_to_history(callback.from_user.id, history_ids, occasion_code, season)
    except Exception:
        logging.exception("Failed to save outfit to history")

    await state.update_data(picked_outfit_index=pick_idx)

    await callback.message.answer(
        f"Отлично, образ {pick_idx + 1} сохранён! Что думаешь?",
        reply_markup=outfit_reaction_keyboard(),
    )


_ALREADY_IN_WARDROBE = (
    "Эти вещи уже в твоём гардеробе, покупать их не нужно. "
    "Нажми «🛍» — покажу 2–3 вещи, которых в образе нет."
)


def _gap_store_rows(query: str) -> list[InlineKeyboardButton]:
    buttons = []
    for store_key in ("lamoda", "wildberries", "ozon"):
        url = build_affiliate_link(store_key, query)
        if not url:
            continue
        info = STORES.get(store_key, {})
        buttons.append(InlineKeyboardButton(
            text=f"{info.get('emoji', '🛒')} {info.get('name', store_key.capitalize())}",
            url=url,
        ))
    return buttons


@router.callback_query(F.data.regexp(r"^outfit:gaps:\d+$"))
async def outfit_gaps(callback: CallbackQuery, state: FSMContext) -> None:
    """2–3 вещи, которых в показанном образе нет, со ссылками на поиск."""
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message or not callback.data:
        return
    try:
        number = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.message.answer("Меню обновилось", reply_markup=menu_keyboard())
        return
    data = await state.get_data()
    multi = data.get("multi_outfits") or []
    if number < 1 or number > len(multi):
        await callback.message.answer("Не вижу этот образ. Подбери образы ещё раз.")
        return
    chosen = multi[number - 1] or {}
    details = chosen.get("items_details") or {}
    payload = chosen.get("items_payload") or {}
    slots = set(details) or set(payload)
    gender = await _viewer_gender(state, callback.from_user.id)
    wardrobe: list[dict] = []
    actor = _actor_from(getattr(getattr(callback, "from_user", None), "id", None))
    if actor:
        try:
            wardrobe = await get_items(actor)
        except Exception:
            logging.exception("Failed to load wardrobe for gaps")
    suggestions = suggest_missing_pieces(
        slots,
        issues=list(chosen.get("issues") or []),
        season=data.get("last_season"),
        gender=gender if gender in ("male", "female") else None,
        outfit_items=_items_from_payload(wardrobe, payload),
        wardrobe=wardrobe,
        occasion=data.get("last_occasion_code"),
    )
    await callback.message.answer("Вот чего этому образу не хватает:")
    for item in suggestions:
        rows = _gap_store_rows(item["query"])
        markup = InlineKeyboardMarkup(inline_keyboard=[rows]) if rows else None
        await callback.message.answer(item["title"], reply_markup=markup)


@router.callback_query(F.data.regexp(r"^outfit:buy:\d+$"))
async def buy_outfit_number(callback: CallbackQuery, state: FSMContext) -> None:
    """Старая кнопка покупки больше не предлагает купить вещи из гардероба."""
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message or not callback.data:
        return
    try:
        number = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.message.answer("Меню обновилось", reply_markup=menu_keyboard())
        return
    data = await state.get_data()
    multi = data.get("multi_outfits") or []
    if number < 1 or number > len(multi):
        await callback.message.answer("Не вижу этот образ. Подбери образы ещё раз.")
        return
    await callback.message.answer(_ALREADY_IN_WARDROBE)


@router.callback_query(F.data == "outfit:buy")
async def buy_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    """Старая кнопка «Купить образ» ведёт к «🛍», а не в магазин."""
    try:
        await callback.answer()
    except Exception:
        pass
    if callback.message:
        await callback.message.answer(_ALREADY_IN_WARDROBE)


@router.callback_query(F.data == "outfit:change_base")
@_single_flight
async def change_base(callback: CallbackQuery, state: FSMContext) -> None:
    """Новый подбор на тот же повод."""
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    data = await state.get_data()
    occasion = data.get("last_occasion_code") or data.get("pending_occasion") or "casual"
    await state.update_data(
        exclude_base_item_id=data.get("last_base_item_id"),
        pending_base_item_id=None,
        capsule_items_ids=None,
    )
    await start_occasion(
        callback.message,
        state,
        occasion,
        user_id=callback.from_user.id,
        locked=True,
    )


# ── Task 14: история образов ─────────────────────────────────────


@router.message(Command("history"))
async def cmd_outfit_history(message: Message) -> None:
    from bot.storage import get_outfit_history
    history = await get_outfit_history(message.from_user.id, days=7)

    if not history:
        await message.answer(
            "За последнюю неделю образов не было. Нажми «✨ Собрать образ»!",
            reply_markup=menu_keyboard(),
        )
        return

    lines = ["📅 Твои образы за неделю:\n"]
    for i, entry in enumerate(history[:7], 1):
        raw_date = str(entry.get("created_at") or "")[:10]
        date = ".".join(reversed(raw_date.split("-"))) if raw_date.count("-") == 2 else raw_date
        occasion = OCCASION_TITLES.get(str(entry.get("occasion") or ""), "Образ")
        liked = " ❤️" if entry.get("liked") else ""
        items_count = len(entry.get("outfit_items", []))
        head = f"{date} — {occasion}" if date else occasion
        lines.append(f"{i}. {head}, {_items_word(items_count)}{liked}")

    await message.answer("\n".join(lines))


# ── Контекстные action-кнопки ────────────────────────────────────


@router.callback_query(F.data == "action:outfit")
async def action_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if callback.message:
        await request_outfit(callback.message, state)


@router.callback_query(F.data.startswith("outfit:baseitem:"))
async def outfit_from_item(callback: CallbackQuery, state: FSMContext) -> None:
    """Карточка вещи: повод, затем подбор с этой вещью как базовой."""
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message or not callback.data:
        return
    try:
        item_id = int(callback.data.rsplit(":", 1)[-1])
    except ValueError:
        await callback.message.answer("Меню обновилось", reply_markup=menu_keyboard())
        return
    await state.update_data(pending_base_item_id=item_id, capsule_items_ids=None, exclude_base_item_id=None)
    await state.set_state(BotStates.request_occasion)
    await callback.message.answer(
        "Соберу образ с этой вещью. Куда ты сегодня идёшь?",
        reply_markup=menu_keyboard(),
    )
    await callback.message.answer("Выбери повод:", reply_markup=occasion_keyboard())


@router.callback_query(F.data.startswith("capsule:optional:"))
async def capsule_optional(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message or not callback.data:
        return
    occasion = callback.data.split(":", 2)[2] if callback.data.count(":") >= 2 else "casual"
    capsules = await get_user_capsules(callback.from_user.id)
    if not capsules:
        await callback.message.answer("Капсул пока нет.", reply_markup=menu_keyboard())
        return
    await callback.message.answer(
        "Выбери капсулу — соберу образ только из неё.",
        reply_markup=capsule_select_keyboard(capsules, occasion),
    )


@router.callback_query(F.data == "action:menu")
async def action_menu(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    await state.set_state(BotStates.menu)
    if callback.message:
        await callback.message.answer("Меню", reply_markup=menu_keyboard())


@router.callback_query(F.data == "action:reroll_same")
async def action_reroll_same(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    data = await state.get_data()
    occasion_code = data.get("last_occasion_code", "casual")
    if await pause_for_city(
        callback.message,
        state,
        callback.from_user.id,
        {"kind": "occasion", "occasion": occasion_code},
    ):
        return
    await callback.message.answer("Собираю ещё один вариант…")
    from services.weather_service import detect_season_for_user
    season, _ = await detect_season_for_user(callback.from_user.id)
    await _generate_and_show_outfit(
        message=callback.message,
        state=state,
        occasion_code=occasion_code,
        season=season,
        count=1,
        user_id=callback.from_user.id,
    )
