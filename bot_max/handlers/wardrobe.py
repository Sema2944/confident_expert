"""MAX: загрузка фото, просмотр гардероба."""

import logging

import httpx
from maxapi import Router, F
from maxapi.context import MemoryContext
from maxapi.types import MessageCreated, MessageCallback
from maxapi.types.attachments.image import Image as MaxImage

from bot.routers.wardrobe import _item_title, _purge_stored_photos, _tile_photo
from bot_max.send_image import send_image_message
from bot.storage import (
    add_item,
    clear_user_items,
    get_items,
    update_display_name,
    update_item_category,
    update_item_metadata,
)
from bot_max.keyboards import menu_keyboard, back_to_menu_keyboard, misplace_keyboard, place_section_keyboard
from bot_max.states import MaxStates
from services.ai_analyze_service import AIAnalyzeService, ItemAnalysis, analysis_to_metadata
from services.wardrobe_sections import (
    PLACE_SECTIONS,
    WARDROBE_FILTERS,
    item_display_name,
    placed_message,
    moved_message,
    recognized_category,
    section_name,
    _things_word,
)

logger = logging.getLogger(__name__)

router = Router()

_FILTER_CODES = {code for code, _label in WARDROBE_FILTERS}
_PLACE_CODES = {code for code, _label in PLACE_SECTIONS}


def _payload_int(value: object) -> int | None:
    text = str(value).strip() if value is not None else ""
    if not text.isdigit():
        return None
    return int(text)


def _id_set(values) -> set[int]:
    found: set[int] = set()
    for value in values or []:
        parsed = _payload_int(value)
        if parsed is not None:
            found.add(parsed)
    return found


def _chat_id(event) -> int | None:
    message = getattr(event, "message", None)
    recipient = getattr(message, "recipient", None) if message is not None else None
    return getattr(recipient, "chat_id", None)


async def _say(event, text: str) -> None:
    chat_id = _chat_id(event)
    if chat_id:
        await event.bot.send_message(chat_id=chat_id, text=text)


async def _not_understood(event) -> None:
    await event.answer()
    await _say(event, "Не поняла")


async def _replace_confirm(event, text: str) -> None:
    """Гасит кнопки подтверждения. Если сообщение не меняется — короткий ответ."""
    try:
        await event.answer(new_text=text, attachments=[])
    except Exception:
        logger.exception("MAX confirm edit failed")
        await event.answer()
        await _say(event, text)


def _parse_board(payload: str) -> tuple[str, int] | None:
    parts = str(payload or "").split(":")
    if len(parts) == 2 and parts[0] == "wboard" and parts[1] in _FILTER_CODES:
        return parts[1], 0
    if len(parts) == 3 and parts[0] == "wboard" and parts[1] in _FILTER_CODES:
        page = _payload_int(parts[2])
        if page is None:
            return None
        return parts[1], page
    return None


def _parse_named(payload: str, prefix: str) -> str | None:
    parts = str(payload or "").split(":")
    if len(parts) != 2 or parts[0] != prefix or not parts[1]:
        return None
    return parts[1]


def _parse_wset(payload: str) -> tuple[int, str] | None:
    parts = str(payload or "").split(":")
    if len(parts) != 3 or parts[0] != "wset":
        return None
    item_id = _payload_int(parts[1])
    if item_id is None or parts[2] not in _PLACE_CODES:
        return None
    return item_id, parts[2]


def _parse_wmove(payload: str) -> int | None:
    raw = _parse_named(payload, "wmove")
    if raw is None:
        return None
    return _payload_int(raw)


def _parse_witem(payload: str) -> int | None:
    raw = _parse_named(payload, "witem")
    if raw is None:
        return None
    return _payload_int(raw)


def _parse_wplace(payload: str) -> str | None:
    raw = _parse_named(payload, "wplace")
    if raw is None or raw not in _PLACE_CODES:
        return None
    return raw


def _parse_wdel(payload: str, action: str) -> int | None:
    parts = str(payload or "").split(":")
    if len(parts) != 3 or parts[0] != "wdel" or parts[1] != action:
        return None
    return _payload_int(parts[2])


def _parse_toggle(payload: str) -> int | None:
    parts = str(payload or "").split(":")
    if len(parts) != 3 or parts[0] != "wsel" or parts[1] != "toggle":
        return None
    return _payload_int(parts[2])


def max_item_card_keyboard(item_id: int):
    from bot_max.keyboards import _inline_kb
    from maxapi.types import CallbackButton

    return _inline_kb([
        [CallbackButton(text="Не туда", payload=f"wmove:{item_id}")],
        [CallbackButton(text="Удалить", payload=f"wdel:ask:{item_id}")],
        [CallbackButton(text="В гардероб", payload="action:wardrobe")],
    ])


def _item_card_text(item: dict) -> str:
    return f"{_item_title(item)}\n{section_name(str(item.get('category') or ''))}"


async def _item_photo_bytes(user_id: int, item: dict) -> bytes | None:
    item_id = _payload_int(item.get("id"))
    if item_id is None:
        return None
    photo = _tile_photo(user_id, item_id)
    if photo:
        return photo
    url = item.get("photo_url")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(url)
            response.raise_for_status()
            return response.content or None
    except Exception:
        logger.exception("MAX item photo download failed")
        return None


# ─── Кнопка «Добавить вещь» ────────────────────────────────

@router.message_callback(F.callback.payload == "action:upload")
async def cb_upload(event: MessageCallback, context: MemoryContext):
    await event.answer()
    await context.set_state(MaxStates.upload_photo)
    chat_id = event.message.recipient.chat_id if event.message else None
    if chat_id:
        await event.bot.send_message(
            chat_id=chat_id,
            text="📸 Отправь фото вещи — я добавлю её в гардероб.",
            attachments=[back_to_menu_keyboard()],
        )


# ─── Приём фото ────────────────────────────────────────────

@router.message_created(F.message.body.attachments)
async def on_photo(event: MessageCreated, context: MemoryContext):
    """Пользователь отправил фото (с вложением-картинкой)."""
    attachments = event.message.body.attachments or []
    image_att = None
    for att in attachments:
        if isinstance(att, MaxImage):
            image_att = att
            break

    if not image_att:
        return  # Не изображение — пропускаем

    user_id = event.message.sender.user_id
    chat_id = event.message.recipient.chat_id

    # Скачать фото по URL
    photo_url = None
    if image_att.payload and hasattr(image_att.payload, "url"):
        photo_url = image_att.payload.url

    if not photo_url:
        await event.message.answer("Не удалось получить фото. Попробуй ещё раз.")
        return

    await event.message.answer("🔄 Анализирую вещь…")

    photo_bytes = None
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(photo_url)
            resp.raise_for_status()
            photo_bytes = resp.content
    except Exception:
        logger.exception("Failed to download photo from MAX")
        await event.message.answer("Не удалось скачать фото. Попробуй ещё раз.")
        return

    analysis = ItemAnalysis()
    try:
        analysis = await AIAnalyzeService().analyze(image_bytes=photo_bytes)
    except Exception:
        logger.exception("AI analysis failed")

    category = None if analysis.photo_quality == "unclear" else recognized_category(analysis.type)
    if not category:
        await context.update_data(pending_place={
            "photo_url": photo_url,
            "file_token": f"max:{user_id}:{photo_url[:60]}",
            "type": analysis.type,
            "display_name": analysis.display_name,
            "primary_color": analysis.primary_color,
            "secondary_color": analysis.secondary_color,
            "pattern": analysis.pattern,
            "season": analysis.season,
            "formality": analysis.formality,
            "gender_hint": analysis.gender_hint,
        })
        await context.set_state(MaxStates.upload_photo)
        await event.message.answer("Куда положить?", attachments=[place_section_keyboard("wplace")])
        return

    text, keyboard = await _save_max_item(
        user_id=user_id,
        category=category,
        analysis=analysis,
        file_token=f"max:{user_id}:{photo_url[:60]}",
        photo_bytes=photo_bytes,
        photo_url=photo_url,
    )
    await event.message.answer(text, attachments=[keyboard])


async def _save_max_item(
    *,
    user_id: int,
    category: str,
    analysis: ItemAnalysis,
    file_token: str,
    photo_bytes: bytes,
    photo_url: str,
) -> tuple[str, object]:
    name = item_display_name(analysis.display_name)
    item_id = await add_item(
        user_id=user_id,
        category=category,
        telegram_file_id=file_token,
        item_type=analysis.type,
        primary_color=analysis.primary_color,
        secondary_color=analysis.secondary_color,
        pattern=analysis.pattern,
        season=analysis.season,
        formality=analysis.formality,
        gender_hint=analysis.gender_hint,
        display_name=name,
        photo_url=photo_url,
    )
    await update_item_metadata(user_id=user_id, item_id=item_id, metadata=analysis_to_metadata(analysis))
    await update_display_name(user_id=user_id, item_id=item_id, display_name=name)
    try:
        from services.s3_storage_service import s3_service
        from bot.storage import update_photo_url
        if photo_bytes and s3_service.enabled:
            real_url = s3_service.upload_photo(user_id, item_id, photo_bytes)
            if real_url:
                await update_photo_url(user_id, item_id, real_url)
    except Exception:
        logger.exception("MAX photo upload failed")
    return placed_message(category, name), misplace_keyboard(item_id)


def _analysis_from_pending(pending: dict) -> ItemAnalysis:
    return ItemAnalysis(
        type=pending.get("type"),
        display_name=pending.get("display_name"),
        primary_color=pending.get("primary_color"),
        secondary_color=pending.get("secondary_color"),
        pattern=pending.get("pattern"),
        season=pending.get("season"),
        formality=pending.get("formality"),
        gender_hint=pending.get("gender_hint"),
    )


def max_wardrobe_text(items: list[dict]) -> str:
    """Нумерованный список. Картинку коллажа MAX этим клиентом не прикладывает."""
    lines = [f"{index}. {_item_title(item)}" for index, item in enumerate(items, start=1)]
    return "\n".join(lines)


def max_wardrobe_keyboard(items: list[dict]) -> object:
    from bot_max.keyboards import _inline_kb
    from maxapi.types import CallbackButton

    rows = []
    filters = [
        CallbackButton(text=label, payload=f"wboard:{code}")
        for code, label in WARDROBE_FILTERS
    ]
    rows.append(filters[:4])
    rows.append(filters[4:])
    number_row = []
    for index, item in enumerate(items[:12], start=1):
        number_row.append(CallbackButton(text=str(index), payload=f"witem:{item['id']}"))
        if len(number_row) == 4:
            rows.append(number_row)
            number_row = []
    if number_row:
        rows.append(number_row)
    rows.append([CallbackButton(text="Выбрать несколько", payload="wsel:start")])
    rows.append([CallbackButton(text="Очистить весь гардероб", payload="wclear:ask")])
    return _inline_kb(rows)


# ─── Кнопка «Мой гардероб» ─────────────────────────────────

async def _send_max_wardrobe(bot, chat_id, items: list[dict]) -> None:
    """Список с номерами. Коллаж собирается общим сервисом; вложение в MAX нет чем отправить."""
    if not items:
        await bot.send_message(
            chat_id=chat_id,
            text="Гардероб пуст.",
            attachments=[menu_keyboard()],
        )
        return
    page = items[:12]
    try:
        from services.wardrobe_board import render_numbered_collage
        render_numbered_collage([(index, None) for index in range(1, len(page) + 1)])
    except Exception:
        logger.exception("MAX collage build failed, list is the fallback")
    await bot.send_message(
        chat_id=chat_id,
        text=max_wardrobe_text(page),
        attachments=[max_wardrobe_keyboard(page)],
    )


@router.message_callback(F.callback.payload == "action:wardrobe")
async def cb_wardrobe(event: MessageCallback, context: MemoryContext):
    await event.answer()
    user_id = event.callback.user.user_id
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    await _send_max_wardrobe(event.bot, chat_id, await get_items(user_id))


@router.message_callback(F.callback.payload.startswith("wboard:"))
async def cb_wardrobe_filter(event: MessageCallback, context: MemoryContext):
    parsed = _parse_board(event.callback.payload)
    if parsed is None:
        await _not_understood(event)
        return
    await event.answer()
    code, _page = parsed
    user_id = event.callback.user.user_id
    chat_id = _chat_id(event)
    if not chat_id:
        return
    items = await get_items(user_id)
    if code != "all":
        items = [item for item in items if item.get("category") == code]
    if not items:
        await event.bot.send_message(chat_id=chat_id, text=f"{section_name(code)}: пусто", attachments=[menu_keyboard()])
        return
    await _send_max_wardrobe(event.bot, chat_id, items)


@router.message_callback(F.callback.payload.startswith("wmove:"))
async def cb_misplace(event: MessageCallback, context: MemoryContext):
    item_id = _parse_wmove(event.callback.payload)
    if item_id is None:
        await _not_understood(event)
        return
    await event.answer()
    chat_id = _chat_id(event)
    if chat_id:
        await event.bot.send_message(
            chat_id=chat_id,
            text="Куда положить?",
            attachments=[place_section_keyboard(f"wset:{item_id}")],
        )


@router.message_callback(F.callback.payload.startswith("wset:"))
async def cb_move_section(event: MessageCallback, context: MemoryContext):
    parsed = _parse_wset(event.callback.payload)
    if parsed is None:
        await _not_understood(event)
        return
    await event.answer()
    item_id, category = parsed
    chat_id = _chat_id(event)
    if not chat_id:
        return
    updated = await update_item_category(event.callback.user.user_id, item_id, category)
    text = moved_message(category) if updated else "Не нашла эту вещь."
    await event.bot.send_message(chat_id=chat_id, text=text, attachments=[menu_keyboard()])


@router.message_callback(F.callback.payload.startswith("wplace:"))
async def cb_place_section(event: MessageCallback, context: MemoryContext):
    category = _parse_wplace(event.callback.payload)
    if category is None:
        await _not_understood(event)
        return
    await event.answer()
    data = await context.get_data()
    pending = dict(data.get("pending_place") or {})
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    if not pending.get("file_token"):
        await event.bot.send_message(chat_id=chat_id, text="Фото уже не жду. Пришли его ещё раз.", attachments=[menu_keyboard()])
        return
    analysis = _analysis_from_pending(pending)
    text, keyboard = await _save_max_item(
        user_id=event.callback.user.user_id,
        category=category,
        analysis=analysis,
        file_token=str(pending["file_token"]),
        photo_bytes=b"",
        photo_url=str(pending.get("photo_url") or ""),
    )
    await context.update_data(pending_place=None)
    await event.bot.send_message(chat_id=chat_id, text=text, attachments=[keyboard])


@router.message_callback(F.callback.payload == "wclear:ask")
async def cb_clear_ask(event: MessageCallback, context: MemoryContext):
    await event.answer()
    from bot_max.keyboards import _inline_kb
    from maxapi.types import CallbackButton

    total = len(await get_items(event.callback.user.user_id))
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    await context.update_data(pending_confirm="wclear")
    await event.bot.send_message(
        chat_id=chat_id,
        text=f"Удалить все {total} {_things_word(total)}?",
        attachments=[_inline_kb([[
            CallbackButton(text="Да", payload="wclear:yes"),
            CallbackButton(text="Нет", payload="wclear:no"),
        ]])],
    )


@router.message_callback(F.callback.payload == "wclear:no")
async def cb_clear_no(event: MessageCallback, context: MemoryContext):
    await context.update_data(pending_confirm=None)
    await _replace_confirm(event, "Хорошо, не удаляю")
    chat_id = _chat_id(event)
    if chat_id:
        await _send_max_wardrobe(event.bot, chat_id, await get_items(event.callback.user.user_id))


@router.message_callback(F.callback.payload == "wclear:yes")
async def cb_clear_yes(event: MessageCallback, context: MemoryContext):
    data = await context.get_data()
    if data.get("pending_confirm") != "wclear":
        await _replace_confirm(event, "Удалено")
        return
    user_id = event.callback.user.user_id
    await context.update_data(pending_confirm=None, pending_selection=None)
    items = await get_items(user_id)
    if not items:
        await _replace_confirm(event, "Удалено")
        return
    removed = await clear_user_items(user_id)
    _purge_stored_photos(user_id, removed)
    await _replace_confirm(event, "Удалено")
    chat_id = _chat_id(event)
    if chat_id:
        await _send_max_wardrobe(event.bot, chat_id, [])


def _select_keyboard(items: list[dict], selected: set[int]):
    from bot_max.keyboards import _inline_kb
    from maxapi.types import CallbackButton

    rows = []
    row = []
    for index, item in enumerate(items[:12], start=1):
        item_id = int(item["id"])
        mark = "✅ " if item_id in selected else ""
        row.append(CallbackButton(text=f"{mark}{index}", payload=f"wsel:toggle:{item_id}"))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([CallbackButton(text=f"Удалить выбранные ({len(selected)})", payload="wsel:ask")])
    rows.append([CallbackButton(text="Отмена", payload="wsel:cancel")])
    return _inline_kb(rows)


@router.message_callback(F.callback.payload == "wsel:start")
async def cb_select_start(event: MessageCallback, context: MemoryContext):
    await event.answer()
    await context.update_data(pending_selection=[])
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    items = await get_items(event.callback.user.user_id)
    await event.bot.send_message(
        chat_id=chat_id,
        text=max_wardrobe_text(items[:12]) or "Гардероб пуст.",
        attachments=[_select_keyboard(items, set())],
    )


@router.message_callback(F.callback.payload.startswith("wsel:toggle:"))
async def cb_select_toggle(event: MessageCallback, context: MemoryContext):
    item_id = _parse_toggle(event.callback.payload)
    if item_id is None:
        await _not_understood(event)
        return
    await event.answer()
    data = await context.get_data()
    selected = _id_set(data.get("pending_selection"))
    if item_id in selected:
        selected.remove(item_id)
    else:
        selected.add(item_id)
    await context.update_data(pending_selection=sorted(selected))
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    items = await get_items(event.callback.user.user_id)
    await event.bot.send_message(
        chat_id=chat_id,
        text=max_wardrobe_text(items[:12]),
        attachments=[_select_keyboard(items, selected)],
    )


@router.message_callback(F.callback.payload == "wsel:cancel")
async def cb_select_cancel(event: MessageCallback, context: MemoryContext):
    await event.answer()
    await context.update_data(pending_selection=None)
    chat_id = event.message.recipient.chat_id if event.message else None
    if chat_id:
        await _send_max_wardrobe(event.bot, chat_id, await get_items(event.callback.user.user_id))


@router.message_callback(F.callback.payload == "wsel:ask")
async def cb_select_ask(event: MessageCallback, context: MemoryContext):
    await event.answer()
    from bot_max.keyboards import _inline_kb
    from maxapi.types import CallbackButton

    data = await context.get_data()
    selected = list(data.get("pending_selection") or [])
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    if not selected:
        await event.bot.send_message(chat_id=chat_id, text="Сначала отметь номера.")
        return
    await context.update_data(pending_confirm="wsel")
    await event.bot.send_message(
        chat_id=chat_id,
        text=f"Удалить {len(selected)} {_things_word(len(selected))}?",
        attachments=[_inline_kb([[
            CallbackButton(text="Да", payload="wsel:yes"),
            CallbackButton(text="Нет", payload="wsel:no"),
        ]])],
    )


@router.message_callback(F.callback.payload == "wsel:no")
async def cb_select_no(event: MessageCallback, context: MemoryContext):
    data = await context.get_data()
    selected = _id_set(data.get("pending_selection"))
    await context.update_data(pending_confirm=None)
    await _replace_confirm(event, "Хорошо, не удаляю")
    chat_id = _chat_id(event)
    if not chat_id:
        return
    items = await get_items(event.callback.user.user_id)
    await event.bot.send_message(
        chat_id=chat_id,
        text=max_wardrobe_text(items[:12]),
        attachments=[_select_keyboard(items, selected)],
    )


@router.message_callback(F.callback.payload == "wsel:yes")
async def cb_select_yes(event: MessageCallback, context: MemoryContext):
    from bot.storage import delete_item_by_id

    data = await context.get_data()
    if data.get("pending_confirm") != "wsel":
        await _replace_confirm(event, "Удалено")
        return
    user_id = event.callback.user.user_id
    selected = sorted(_id_set(data.get("pending_selection")))
    await context.update_data(pending_confirm=None, pending_selection=None)
    if not selected:
        await _replace_confirm(event, "Удалено")
        return
    removed = []
    for item_id in selected:
        if await delete_item_by_id(user_id=user_id, item_id=item_id):
            removed.append(item_id)
    _purge_stored_photos(user_id, removed)
    await _replace_confirm(event, "Удалено")
    chat_id = event.message.recipient.chat_id if event.message else None
    if chat_id:
        await _send_max_wardrobe(event.bot, chat_id, await get_items(user_id))


@router.message_callback(F.callback.payload.startswith("witem:"))
async def cb_item_card(event: MessageCallback, context: MemoryContext):
    item_id = _parse_witem(event.callback.payload)
    if item_id is None:
        await _not_understood(event)
        return
    await event.answer()
    chat_id = _chat_id(event)
    if not chat_id:
        return
    user_id = event.callback.user.user_id
    items = await get_items(user_id)
    item = next((row for row in items if _payload_int(row.get("id")) == item_id), None)
    if item is None:
        await event.bot.send_message(chat_id=chat_id, text="Не нашла эту вещь.")
        return
    text = _item_card_text(item)
    keyboard = max_item_card_keyboard(item_id)
    photo = await _item_photo_bytes(user_id, item)
    if photo:
        await send_image_message(event.bot, chat_id, photo, text, keyboard)
        return
    await event.bot.send_message(chat_id=chat_id, text=text, attachments=[keyboard])


@router.message_callback(F.callback.payload.startswith("wdel:ask:"))
async def cb_item_delete_ask(event: MessageCallback, context: MemoryContext):
    item_id = _parse_wdel(event.callback.payload, "ask")
    if item_id is None:
        await _not_understood(event)
        return
    await event.answer()
    chat_id = _chat_id(event)
    if not chat_id:
        return
    user_id = event.callback.user.user_id
    items = await get_items(user_id)
    if not any(_payload_int(row.get("id")) == item_id for row in items):
        await event.bot.send_message(chat_id=chat_id, text="Не нашла эту вещь.")
        return
    from bot_max.keyboards import _inline_kb
    from maxapi.types import CallbackButton

    await event.bot.send_message(
        chat_id=chat_id,
        text="Удалить эту вещь?",
        attachments=[_inline_kb([[
            CallbackButton(text="Да", payload=f"wdel:yes:{item_id}"),
            CallbackButton(text="Нет", payload=f"wdel:no:{item_id}"),
        ]])],
    )


@router.message_callback(F.callback.payload.startswith("wdel:no:"))
async def cb_item_delete_no(event: MessageCallback, context: MemoryContext):
    if _parse_wdel(event.callback.payload, "no") is None:
        await _not_understood(event)
        return
    await _replace_confirm(event, "Хорошо, не удаляю")


@router.message_callback(F.callback.payload.startswith("wdel:yes:"))
async def cb_item_delete_yes(event: MessageCallback, context: MemoryContext):
    item_id = _parse_wdel(event.callback.payload, "yes")
    if item_id is None:
        await _not_understood(event)
        return
    from bot.storage import delete_item_by_id

    user_id = event.callback.user.user_id
    removed = await delete_item_by_id(user_id=user_id, item_id=item_id)
    if not removed:
        await _replace_confirm(event, "Не нашла эту вещь.")
        return
    _purge_stored_photos(user_id, [item_id])
    await _replace_confirm(event, "Удалила")
    chat_id = _chat_id(event)
    if chat_id:
        await _send_max_wardrobe(event.bot, chat_id, await get_items(user_id))
