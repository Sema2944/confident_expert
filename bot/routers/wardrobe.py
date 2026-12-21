import asyncio
import logging
from io import BytesIO

from aiogram import F, Router
from aiogram.filters import Command, Filter, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from PIL import Image

from bot.keyboards import (
    after_upload_keyboard, category_keyboard, menu_keyboard, photo_upload_keyboard,
    wardrobe_view_keyboard, confirm_ai_keyboard, manual_category_keyboard,
    subcategory_keyboard, color_keyboard, season_inline_keyboard, formality_keyboard,
    capsule_list_keyboard, capsule_detail_keyboard,
    capsule_add_item_keyboard, capsule_item_keyboard, after_upload_capsule_keyboard,
)
from config.settings import settings
from bot.storage import (
    add_item,
    add_item_to_capsule,
    delete_capsule,
    clear_user_items,
    delete_item_by_id,
    get_capsule_by_id,
    get_capsule_items,
    get_category_counts,
    get_items,
    get_user_capsules,
    get_user_gender,
    _is_automatic_item_name,
    get_wardrobe_stats,
    remove_item_from_capsule,
    update_display_name,
    update_item_category,
    update_item_metadata,
    update_item_price,
    update_photo_url,
    update_processed_file_id,
)
from bot.states import BotStates
from config.categories import CATEGORY_LABELS_RU, apply_recognized_category, normalize_category
from services.ai_analyze_service import AIAnalyzeService, analysis_to_metadata, build_russian_item_summary
from services.wardrobe_sections import (
    DEFAULT_ITEM_NAME,
    PLACE_SECTIONS,
    WARDROBE_FILTERS,
    album_message,
    item_display_name,
    placed_message,
    moved_message,
    _things_word,
    recognized_category,
    section_name,
)
from services.wardrobe_analysis_service import analyze_wardrobe_gaps, analyze_wardrobe_gaps_with_actions
from services.visual_search_service import build_affiliate_link
from bot.utils.retry import safe_answer_photo

router = Router()

# Кнопки, которые на шаге цены не являются числом и должны выйти из ввода.
_PRICE_ESCAPE_TEXTS = {
    "🏠 Меню",
    "✨ Собрать образ",
    "📸 Добавить вещь",
    "📥 Загрузить",
    "Загрузить",
    "📥 Добавить вещь",
    "📸 Добавить вещь",
    "⚙️ Ещё",
    "🗄 Мой гардероб",
    "👗 Мой гардероб",
    "🧺 Мой гардероб",
    "🧺 Гардероб",
    "💊 Капсулы",
    "🔥 Тренды",
    "💎 Подписка",
    "💳 Подписка",
    "Подписка",
    "👭 Пригласить подругу",
    "👕 Верх",
    "👖 Низ",
    "🧥 Верхняя одежда",
    "👟 Обувь",
    "🧢 Аксессуары",
    "👔 Цельный образ",
    "🏢 Работа/офис",
    "💼 Собеседование",
    "💕 Свидание",
    "🎉 Вечеринка",
    "🚶 Прогулка",
    "🏃 Спорт",
}


def _is_price_escape(text: str | None) -> bool:
    raw = (text or "").strip()
    if raw in _PRICE_ESCAPE_TEXTS:
        return True
    lowered = raw.lower()
    return lowered.startswith("/start") or lowered == "/menu" or lowered.startswith("/menu@")


async def _leave_price_prompt(message: Message, state: FSMContext) -> None:
    """Меню, /start и кнопки навигации сбрасывают вопрос «Укажите цену»."""
    await state.set_state(BotStates.menu)
    await state.update_data(editing_price_item_id=None)
    await message.answer("Главное меню:", reply_markup=menu_keyboard())


# Альбом Telegram приходит пачкой отдельных сообщений с одним media_group_id.
_ALBUM_WAIT_SEC = 0.8
_album_batches: dict[str, dict] = {}


def _album_group_id(message: Message) -> str | None:
    group_id = getattr(message, "media_group_id", None)
    if isinstance(group_id, str) and group_id:
        return group_id
    return None


async def _enqueue_album_photo(message: Message, state: FSMContext, file_id: str) -> None:
    """Собрать фото альбома и обработать каждое как отдельную вещь одной категории."""
    group_id = _album_group_id(message)
    if not group_id:
        await _process_wardrobe_photo(message, state, file_id)
        return
    key = f"{message.from_user.id}:{group_id}"
    bucket = _album_batches.get(key)
    if bucket is None:
        bucket = {"ids": [], "message": message, "state": state}
        _album_batches[key] = bucket
        bucket["task"] = asyncio.create_task(_flush_album(key))
    if file_id not in bucket["ids"]:
        bucket["ids"].append(file_id)


async def _flush_album(key: str) -> None:
    await asyncio.sleep(_ALBUM_WAIT_SEC)
    bucket = _album_batches.pop(key, None)
    if not bucket:
        return
    await _place_album(bucket["message"], bucket["state"], list(bucket["ids"]))


class WardrobeRenamePending(Filter):
    """Срабатывает только после callback «✏️ Переименовать», когда ждём текст нового названия."""

    async def __call__(self, message: Message, state: FSMContext) -> bool:
        data = await state.get_data()
        return bool(data.get("rename_item_id"))


async def _download_telegram_photo(bot, file_id: str) -> bytes:
    if not bot or not file_id:
        return b""
    try:
        telegram_file = await bot.get_file(file_id)
        image_stream = BytesIO()
        await bot.download(telegram_file, destination=image_stream)
        return image_stream.getvalue()
    except Exception:
        logging.exception("Failed to download photo for cutout")
        return b""


async def _persist_item_photo(user_id: int, item_id: int, image_bytes: bytes) -> str | None:
    """Сжатое фото в S3 и одна попытка вырезки. Ошибка не роняет загрузку."""
    if not image_bytes:
        return None
    try:
        from services.s3_storage_service import s3_service

        compressed = image_bytes
        already_compressed = False
        try:
            compressed = s3_service._compress_photo(image_bytes)
            already_compressed = compressed is not image_bytes
        except Exception:
            compressed = image_bytes
        if s3_service.enabled:
            photo_url = s3_service.upload_photo(
                user_id, item_id, compressed, compress=not already_compressed,
            )
            if photo_url:
                await update_photo_url(user_id, item_id, photo_url)
        from services.cutout_service import ensure_cutout

        return await ensure_cutout(user_id, item_id, compressed)
    except Exception:
        logging.exception("S3 upload failed, continuing without S3")
        return None


async def _save_photo_for_cutout(
    user_id: int,
    item_id: int,
    image_bytes: bytes = b"",
    *,
    bot=None,
    file_id: str = "",
) -> str | None:
    """Фото в S3 и вырезка только при включённом флаге. Иначе эти пути ничего не качают."""
    from config.settings import settings

    if not settings.cutout_enabled:
        return None
    if not image_bytes and bot and file_id:
        image_bytes = await _download_telegram_photo(bot, file_id)
    return await _persist_item_photo(user_id, item_id, image_bytes)


async def _send_item_preview(target, *, user_id: int, item: dict, **kwargs):
    from aiogram.types import BufferedInputFile

    from services.item_preview import item_preview, store_preview_file_id

    preview = await item_preview(item, user_id)
    if not preview:
        return None
    sent = await safe_answer_photo(target, photo=preview, **kwargs)
    if isinstance(preview, BufferedInputFile) and sent and getattr(sent, "photo", None):
        await store_preview_file_id(user_id, int(item["id"]), sent.photo[-1].file_id)
    return sent


async def _safe_answer(callback: CallbackQuery, text: str = "", show_alert: bool = False) -> None:
    """Wrapper around callback.answer() that ignores errors from expired callbacks."""
    try:
        if text:
            await callback.answer(text, show_alert=show_alert)
        else:
            await callback.answer()
    except Exception:
        pass


def _item_actions_keyboard(item_id: int, *, cutout_ok: bool = False) -> InlineKeyboardMarkup:
    tools = [InlineKeyboardButton(text="💰 Указать цену", callback_data=f"set_price:{item_id}")]
    if not cutout_ok:
        tools.insert(0, InlineKeyboardButton(text="✨ Улучшить фото", callback_data=f"item:enhance:{item_id}"))
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text="✨ Собрать образ с этой вещью",
                callback_data=f"outfit:baseitem:{item_id}",
            )],
            [
                InlineKeyboardButton(text="🗑 Удалить", callback_data=f"item:delete:{item_id}"),
                InlineKeyboardButton(text="✏️ Переименовать", callback_data=f"item:rename:{item_id}"),
            ],
            tools,
            [
                InlineKeyboardButton(text="🔍 Найти похожее", callback_data=f"find_similar:{item_id}"),
            ],
        ]
    )


def _confirm_delete_keyboard(item_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Удалить", callback_data=f"item:delete_confirm:{item_id}"),
                InlineKeyboardButton(text="↩️ Отмена", callback_data=f"item:delete_cancel:{item_id}"),
            ]
        ]
    )


def _item_title(item: dict[str, str | int | None]) -> str:
    from bot.utils.translate import format_colored_item_name, translate_color

    display_name = item.get("display_name")
    item_type = str(item.get("type") or "").strip()
    primary_color = str(item.get("primary_color") or "").strip()
    color = "" if primary_color.lower() == "unknown" else primary_color
    if isinstance(display_name, str) and display_name.strip():
        name = display_name.strip()
        if not _is_automatic_item_name(name, item_type):
            return name
        return format_colored_item_name(color, name) or name
    if item_type and item_type.lower() != "unknown":
        titled = format_colored_item_name(color, item_type)
        if titled:
            return titled
    if color:
        return translate_color(color) or color
    return DEFAULT_ITEM_NAME


_SEASON_SHORT_RU = {
    "winter": "зима", "demi": "демисезон", "summer": "лето", "all": "все сезоны",
}
_FORMALITY_SHORT_RU = {
    "sport": "спортивный", "casual": "повседневный", "smart": "смарт-кэжуал", "office": "офисный",
}


def _build_item_caption(item: dict[str, str | int | None]) -> str:
    category_name = CATEGORY_LABELS_RU.get(str(item.get("category") or ""), str(item.get("category") or ""))
    first_line = f"{category_name} — {_item_title(item)}"

    season = _SEASON_SHORT_RU.get(str(item.get("season") or ""))
    formality = _FORMALITY_SHORT_RU.get(str(item.get("formality") or ""))

    if season and formality:
        return f"{first_line}\nСезон: {season} • Стиль: {formality}"
    if season:
        return f"{first_line}\nСезон: {season}"
    if formality:
        return f"{first_line}\nСтиль: {formality}"
    return first_line


def _build_enhanced_image(image_bytes: bytes) -> bytes | None:
    if not image_bytes:
        return None

    source = Image.open(BytesIO(image_bytes)).convert("RGBA")
    width, height = source.size
    px = source.load()

    corners = [px[0, 0], px[width - 1, 0], px[0, height - 1], px[width - 1, height - 1]]
    avg_r = sum(pixel[0] for pixel in corners) // 4
    avg_g = sum(pixel[1] for pixel in corners) // 4
    avg_b = sum(pixel[2] for pixel in corners) // 4

    for y in range(height):
        for x in range(width):
            r, g, b, a = px[x, y]
            distance = abs(r - avg_r) + abs(g - avg_g) + abs(b - avg_b)
            if distance < 42:
                px[x, y] = (r, g, b, 0)
            else:
                px[x, y] = (r, g, b, a)

    bbox = source.getbbox()
    if not bbox:
        return None

    cropped = source.crop(bbox)
    target_size = int(max(cropped.width, cropped.height) * 1.25)
    canvas = Image.new("RGB", (target_size, target_size), (245, 245, 245))
    offset_x = (target_size - cropped.width) // 2
    offset_y = (target_size - cropped.height) // 2
    canvas.paste(cropped, (offset_x, offset_y), cropped)

    output = BytesIO()
    canvas.save(output, format="JPEG", quality=95)
    return output.getvalue()


def _format_price(value: int) -> str:
    return f"{value:,} ₽".replace(",", " ")


async def _check_first_outfit_trigger(message: Message, user_id: int) -> None:
    """После загрузки вещи — проверить, можно ли собрать первый образ (Task 12)."""
    items = await get_items(user_id)
    categories = {item.get("category") for item in items}

    if len(items) == 1:
        cat_label = CATEGORY_LABELS_RU.get(str(items[0].get("category") or ""), "вещь")
        await message.answer(
            f"👍 Первая вещь добавлена! Добавь ещё хотя бы одну — и я покажу, что можно собрать."
        )
    elif len(items) == 2 and ("top" in categories or "onepiece" in categories) and "bottom" in categories:
        await message.answer(
            "🎉 Отлично! У тебя уже есть верх и низ — могу собрать первый образ!\n\n"
            "👟 Добавь обувь для полного образа, или нажми «✨ Собрать образ» прямо сейчас.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✨ Собрать первый образ!", callback_data="outfit:quick_first")],
                [InlineKeyboardButton(text="📥 Сначала добавлю обувь", callback_data="continue_upload")],
            ]),
        )


async def _suggest_capsules_for_item(message: Message, user_id: int, item_id: int) -> None:
    """After uploading an item, suggest adding it to matching capsules."""
    capsules = await get_user_capsules(user_id)
    if not capsules:
        await message.answer("Что дальше?", reply_markup=after_upload_keyboard())
        return
    # Get item details
    items = await get_items(user_id)
    item = next((it for it in items if it.get("id") == item_id), None)
    if not item:
        await message.answer("Что дальше?", reply_markup=after_upload_keyboard())
        return
    from services.capsule_service import suggest_capsules_for_item
    suggestions = suggest_capsules_for_item(item)
    matching = [c["name"] for c in capsules if c["name"] in suggestions]
    if matching:
        await message.answer(
            "💊 Добавить в капсулу?",
            reply_markup=after_upload_capsule_keyboard(matching, item_id),
        )
    else:
        await message.answer("Что дальше?", reply_markup=after_upload_keyboard())


_CAT_EMOJI = {
    "top": "👕", "bottom": "👖", "outerwear": "🧥",
    "shoes": "👟", "accessories": "🧢", "onepiece": "👔",
}
_CAT_SHORT = {
    "top": "Верх", "bottom": "Низ", "outerwear": "Верхняя",
    "shoes": "Обувь", "accessories": "Аксессуары", "onepiece": "Цельный",
}
_WARDROBE_PAGE_SIZE = 12


def _wardrobe_categories_keyboard(cat_counts: dict[str, int]) -> InlineKeyboardMarkup:
    """Inline-клавиатура с категориями гардероба."""
    rows: list[list[InlineKeyboardButton]] = []
    cats = list(cat_counts.items())
    for i in range(0, len(cats), 2):
        row = []
        for cat, cnt in cats[i:i + 2]:
            emoji = _CAT_EMOJI.get(cat, "📦")
            short = _CAT_SHORT.get(cat, cat)
            row.append(InlineKeyboardButton(
                text=f"{emoji} {short} ({cnt})",
                callback_data=f"wardrobe:cat:{cat}",
            ))
        rows.append(row)
    rows.append([
        InlineKeyboardButton(text="📊 Все вещи", callback_data="wardrobe:all"),
        InlineKeyboardButton(text="🏠 Меню", callback_data="action:menu"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _wardrobe_page_keyboard(category: str | None, page: int, total: int) -> InlineKeyboardMarkup:
    """Пагинация для списка вещей в гардеробе."""
    total_pages = (total + _WARDROBE_PAGE_SIZE - 1) // _WARDROBE_PAGE_SIZE
    nav_row: list[InlineKeyboardButton] = []
    cat_part = category or "all"
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ Назад", callback_data=f"wardrobe:page:{cat_part}:{page - 1}"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="▶️ Дальше", callback_data=f"wardrobe:page:{cat_part}:{page + 1}"))
    rows = []
    if nav_row:
        rows.append(nav_row)
    rows.append([
        InlineKeyboardButton(text="🗂 К категориям", callback_data="wardrobe:back"),
        InlineKeyboardButton(text="🏠 Меню", callback_data="action:menu"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _item_line(idx: int, item: dict) -> str:
    """Одна строка вещи в текстовом списке."""
    from bot.utils.translate import color_already_in_name, translate_color

    title = _item_title(item)
    raw_color = str(item.get("primary_color") or "")
    color = translate_color(raw_color) if raw_color and raw_color.lower() != "unknown" else ""
    if color and color_already_in_name(raw_color or color, title):
        color = ""
    formality = _FORMALITY_SHORT_RU.get(str(item.get("formality") or ""), "")
    season = _SEASON_SHORT_RU.get(str(item.get("season") or ""), "")
    parts = [p for p in [color, formality, season] if p and str(p).lower() != "unknown"]
    detail = " · ".join(parts)
    suffix = f" — {detail}" if detail else ""
    return f"{idx}. {title}{suffix}"


def _item_detail_keyboard(item_id: int) -> InlineKeyboardMarkup:
    """Клавиатура для карточки конкретной вещи."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="✨ Собрать образ с этой вещью",
            callback_data=f"outfit:baseitem:{item_id}",
        )],
        [
            InlineKeyboardButton(text="🗑 Удалить", callback_data=f"item:delete:{item_id}"),
            InlineKeyboardButton(text="✏️ Переименовать", callback_data=f"item:rename:{item_id}"),
        ],
        [
            InlineKeyboardButton(text="🔍 Найти похожее", callback_data=f"find_similar:{item_id}"),
        ],
        [
            InlineKeyboardButton(text="🗂 К категориям", callback_data="wardrobe:back"),
            InlineKeyboardButton(text="🏠 Меню", callback_data="action:menu"),
        ],
    ])


def _board_code(category: str | None) -> str:
    return category or "all"


def _payload_int(value: object) -> int | None:
    text = str(value).strip() if value is not None else ""
    if not text.isdigit():
        return None
    return int(text)


_BOARD_CODES = {code for code, _label in WARDROBE_FILTERS}
_PLACE_CODES = {code for code, _label in PLACE_SECTIONS}


async def _unparsed(callback: CallbackQuery) -> None:
    if callback.message:
        await callback.message.answer("Не поняла")


async def _close_confirm(callback: CallbackQuery, text: str) -> None:
    """Убирает кнопки «Да/Нет», чтобы старое подтверждение не сработало ещё раз."""
    if not callback.message:
        return
    try:
        await callback.message.edit_text(text, reply_markup=None)
    except Exception:
        logging.exception("Confirm edit failed")


def _purge_stored_photos(user_id: int, item_ids: list[int]) -> None:
    """Стереть фото и вырезку. Ошибка S3 не должна срывать ответ пользователю."""
    from services.photo_purge import purge_stored_photos

    purge_stored_photos(user_id, item_ids)


_WARDROBE_APP_TEXT = "Твой гардероб — в приложении."


def _wardrobe_app_keyboard() -> InlineKeyboardMarkup | None:
    """Один вход в Mini App. Пусто, если флаг выключен или адрес не задан — тогда доска в чате."""
    from aiogram.types import WebAppInfo

    if not settings.miniapp_enabled:
        return None
    url = (settings.miniapp_public_url or "").strip()
    if not url:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🗄 Открыть гардероб", web_app=WebAppInfo(url=url)),
    ]])


async def _answer_wardrobe_app(message: Message) -> bool:
    keyboard = _wardrobe_app_keyboard()
    if keyboard is None:
        return False
    await message.answer(_WARDROBE_APP_TEXT, reply_markup=keyboard)
    return True


def _tile_photo(user_id: int, item_id: int) -> bytes | None:
    try:
        from services.s3_storage_service import s3_service
        if not s3_service.enabled:
            return None
        return s3_service.get_photo(user_id, item_id)
    except Exception:
        logging.exception("Wardrobe tile photo failed item=%s", item_id)
        return None


def wardrobe_board_keyboard(
    *,
    category: str | None,
    page: int,
    page_count: int,
    page_items: list[dict],
    selecting: bool,
    selected_ids: set[int],
) -> InlineKeyboardMarkup:
    """Разделы, номера, листание, выбор и очистка. Все callback имеют обработчик."""
    code = _board_code(category)
    filters = [
        InlineKeyboardButton(
            text=label if code != key else f"• {label}",
            callback_data=f"wboard:{key}:0",
        )
        for key, label in WARDROBE_FILTERS
    ]
    rows: list[list[InlineKeyboardButton]] = [filters[:4], filters[4:]]
    number_row: list[InlineKeyboardButton] = []
    for offset, item in enumerate(page_items, start=1):
        number = page * _WARDROBE_PAGE_SIZE + offset
        item_id = int(item["id"])
        if selecting:
            mark = "✅ " if item_id in selected_ids else ""
            button = InlineKeyboardButton(
                text=f"{mark}{number}",
                callback_data=f"wsel:toggle:{item_id}",
            )
        else:
            button = InlineKeyboardButton(
                text=str(number),
                callback_data=f"wardrobe:item:{item_id}",
            )
        number_row.append(button)
        if len(number_row) == 4:
            rows.append(number_row)
            number_row = []
    if number_row:
        rows.append(number_row)
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="Назад", callback_data=f"wboard:{code}:{page - 1}"))
    if page < page_count - 1:
        nav.append(InlineKeyboardButton(text="Дальше", callback_data=f"wboard:{code}:{page + 1}"))
    if nav:
        rows.append(nav)
    if selecting:
        rows.append([
            InlineKeyboardButton(
                text=f"Удалить выбранные ({len(selected_ids)})",
                callback_data="wsel:ask",
            )
        ])
        rows.append([InlineKeyboardButton(text="Отмена", callback_data="wsel:cancel")])
    else:
        rows.append([
            InlineKeyboardButton(text="Выбрать несколько", callback_data=f"wsel:start:{code}:{page}")
        ])
    rows.append([InlineKeyboardButton(text="Очистить весь гардероб", callback_data="wclear:ask")])
    rows.append([InlineKeyboardButton(text="Силуэт", callback_data="profile:gender")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _board_caption(page_items: list[dict], page: int) -> str:
    lines = []
    for offset, item in enumerate(page_items, start=1):
        number = page * _WARDROBE_PAGE_SIZE + offset
        lines.append(f"{number}. {_item_title(item)}")
    return "\n".join(lines)


async def _selected_ids(state: FSMContext | None) -> set[int]:
    if state is None:
        return set()
    data = await state.get_data()
    found: set[int] = set()
    for item_id in (data.get("pending_selection") or []):
        parsed = _payload_int(item_id)
        if parsed is not None:
            found.add(parsed)
    return found


async def _show_wardrobe_board(
    message: Message,
    user_id: int,
    category: str | None,
    page: int,
    state: FSMContext | None = None,
    *,
    selecting: bool = False,
) -> None:
    items = await get_items(user_id)
    if category:
        items = [item for item in items if item.get("category") == category]
    if not items and not category:
        await message.answer(
            "Гардероб пуст.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Добавить вещь", callback_data="action:upload")],
            ]),
        )
        return
    if not items:
        await message.answer(
            f"{section_name(category)}: пусто",
            reply_markup=wardrobe_board_keyboard(
                category=category,
                page=0,
                page_count=1,
                page_items=[],
                selecting=False,
                selected_ids=set(),
            ),
        )
        return

    page_count = max(1, (len(items) + _WARDROBE_PAGE_SIZE - 1) // _WARDROBE_PAGE_SIZE)
    page = min(max(page, 0), page_count - 1)
    start = page * _WARDROBE_PAGE_SIZE
    page_items = items[start:start + _WARDROBE_PAGE_SIZE]
    selected = await _selected_ids(state) if selecting else set()
    if state is not None:
        await state.update_data(pending_board_view={"category": _board_code(category), "page": page})
        if not selecting:
            await state.update_data(pending_selection=None)
    caption = _board_caption(page_items, page)
    keyboard = wardrobe_board_keyboard(
        category=category,
        page=page,
        page_count=page_count,
        page_items=page_items,
        selecting=selecting,
        selected_ids=selected,
    )
    tiles = [
        (page * _WARDROBE_PAGE_SIZE + offset, _tile_photo(user_id, int(item["id"])))
        for offset, item in enumerate(page_items, start=1)
    ]
    try:
        from services.wardrobe_board import render_numbered_collage

        photo = render_numbered_collage(tiles)
        await safe_answer_photo(
            message,
            photo=BufferedInputFile(photo, filename="wardrobe.jpg"),
            caption=caption,
            reply_markup=keyboard,
        )
    except Exception:
        logging.exception("Wardrobe collage failed, sending the list")
        await message.answer(caption, reply_markup=keyboard)


async def _render_wardrobe_overview(message: Message, user_id: int, state: FSMContext | None = None) -> None:
    """Коллаж всего гардероба. Пустой шкаф — текст и кнопка, без картинки."""
    await _show_wardrobe_board(message, user_id, None, 0, state, selecting=False)


async def _render_wardrobe_page(
    message: Message,
    user_id: int,
    category: str | None,
    page: int,
    state: FSMContext | None = None,
) -> None:
    await _show_wardrobe_board(message, user_id, category, page, state, selecting=False)


async def _current_board(state: FSMContext) -> tuple[str | None, int]:
    data = await state.get_data()
    view = data.get("pending_board_view") or {}
    code = str(view.get("category") or "all")
    if code not in _BOARD_CODES:
        code = "all"
    page = _payload_int(view.get("page"))
    if page is None:
        page = 0
    category = None if code == "all" else code
    return category, page


@router.message(F.photo, StateFilter(None, BotStates.menu, BotStates.setting_city))
async def photo_without_category(message: Message, state: FSMContext) -> None:
    """Фото из меню сразу раскладывается, без вопроса про категорию."""
    file_id = message.photo[-1].file_id
    if _album_group_id(message):
        await _enqueue_album_photo(message, state, file_id)
        return
    await _process_wardrobe_photo(message, state, file_id)


@router.message(BotStates.upload_category, F.photo)
async def photo_while_choosing_category(message: Message, state: FSMContext) -> None:
    file_id = message.photo[-1].file_id
    if _album_group_id(message):
        await _enqueue_album_photo(message, state, file_id)
        return
    await _process_wardrobe_photo(message, state, file_id)


@router.message(F.text == "📸 Загрузить гардероб")
async def upload_start(message: Message, state: FSMContext) -> None:
    await state.set_state(BotStates.upload_photos)
    await state.update_data(category=None, pending_photo_file_id=None, pending_album_file_ids=None)
    await message.answer(
        "Пришли фото вещи — я сам положу её в шкаф.",
        reply_markup=menu_keyboard(),
    )


@router.message(F.text.in_({"📥 Загрузить", "Загрузить", "📥 Добавить вещь", "📸 Добавить вещь"}))
async def upload_start_short(message: Message, state: FSMContext) -> None:
    await upload_start(message, state)

@router.message(BotStates.upload_category, F.text)
async def set_category(message: Message, state: FSMContext) -> None:
    from bot.routers.menu import leave_menu_button
    if await leave_menu_button(message, state):
        return

    category = normalize_category(message.text)
    if not category:
        await message.answer(
            "Не понял категорию. Нажмите кнопку категории ниже.",
            reply_markup=category_keyboard(),
        )
        return
    data = await state.get_data()
    pending_ids = list(data.get("pending_album_file_ids") or [])
    pending_photo = data.get("pending_photo_file_id")
    if pending_photo and pending_photo not in pending_ids:
        pending_ids.insert(0, pending_photo)
    await state.update_data(category=category, pending_photo_file_id=None, pending_album_file_ids=None)
    await state.set_state(BotStates.upload_photos)
    if pending_ids:
        album = len(pending_ids) > 1
        for file_id in pending_ids:
            await _process_wardrobe_photo(message, state, file_id, album=album)
        if album:
            await state.set_state(BotStates.upload_photos)
            await message.answer(
                f"Добавила {len(pending_ids)} фото в выбранную категорию. Можно прислать ещё.",
                reply_markup=photo_upload_keyboard(),
            )
        return

    items = await get_items(message.from_user.id)
    if not items:
        await message.answer(
            "📸 Совет: как фоткать вещи\n\n"
            "Лучший способ — разложи вещь ровно на полу или кровати и сфоткай сверху. "
            "Так бот точнее определит цвет и стиль.\n\n"
            "✅ Хорошо:\n"
            "- Ровно разложена на светлом фоне\n"
            "- Одна вещь — одно фото\n"
            "- Хорошее освещение\n\n"
            "❌ Плохо:\n"
            "- Скомканная / в шкафу\n"
            "- Тёмное фото\n"
            "- Несколько вещей сразу\n\n"
            "Отправляй фото 👇",
            reply_markup=photo_upload_keyboard(),
        )
    else:
        await message.answer("Пришлите фото вещи.", reply_markup=photo_upload_keyboard())


@router.message(BotStates.upload_photos, F.photo)
async def upload_photo(message: Message, state: FSMContext) -> None:
    file_id = message.photo[-1].file_id
    if _album_group_id(message):
        await _enqueue_album_photo(message, state, file_id)
        return
    await _process_wardrobe_photo(message, state, file_id)


_ANALYSIS_FIELDS = (
    "type", "display_name", "primary_color", "secondary_color", "pattern",
    "season", "formality", "gender_hint", "photo_quality",
    "fit_volume", "length", "material", "lightness", "saturation",
    "color_temperature", "pattern_scale", "formality_level", "shoe_style",
)


def _section_keyboard(callback_prefix: str) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=label, callback_data=f"{callback_prefix}:{code}")
        for code, label in PLACE_SECTIONS
    ]
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _misplace_keyboard(item_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Не туда", callback_data=f"wmove:{item_id}")]
    ])


def _album_misplace_keyboard(placed: list[dict]) -> InlineKeyboardMarkup:
    row: list[InlineKeyboardButton] = []
    rows: list[list[InlineKeyboardButton]] = []
    for index, item in enumerate(placed, start=1):
        row.append(InlineKeyboardButton(
            text=f"Не туда {index}",
            callback_data=f"wmove:{item['id']}",
        ))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _analysis_payload(analysis) -> dict:
    return {field: getattr(analysis, field, None) for field in _ANALYSIS_FIELDS}


def _analysis_from_payload(payload: dict):
    from services.ai_analyze_service import ItemAnalysis

    analysis = ItemAnalysis()
    for field in _ANALYSIS_FIELDS:
        setattr(analysis, field, payload.get(field))
    return analysis


def _category_for_analysis(chosen: str | None, analysis) -> str | None:
    if getattr(analysis, "photo_quality", None) == "unclear":
        return None
    detected = recognized_category(getattr(analysis, "type", None))
    if chosen and detected:
        category, _notice = apply_recognized_category(chosen, getattr(analysis, "type", None))
        return category or detected
    return detected


async def _maybe_first_outfit_hint(message: Message, state: FSMContext, user_id: int) -> None:
    """Одна короткая строка, один раз, когда уже есть верх и низ."""
    data = await state.get_data()
    if data.get("first_outfit_hint_shown"):
        return
    items = await get_items(user_id)
    categories = {item.get("category") for item in items}
    if len(items) >= 2 and "top" in categories and "bottom" in categories:
        await state.update_data(first_outfit_hint_shown=True)
        await message.answer("Можно собрать первый образ: кнопка «✨ Собрать образ».")


async def _store_new_item(user_id: int, file_id: str, category: str, analysis, image_bytes: bytes) -> tuple[int, str]:
    name = item_display_name(getattr(analysis, "display_name", None))
    item_id = await add_item(
        user_id=user_id,
        category=category,
        telegram_file_id=file_id,
        item_type=getattr(analysis, "type", None),
        primary_color=getattr(analysis, "primary_color", None),
        secondary_color=getattr(analysis, "secondary_color", None),
        pattern=getattr(analysis, "pattern", None),
        season=getattr(analysis, "season", None),
        formality=getattr(analysis, "formality", None),
        gender_hint=getattr(analysis, "gender_hint", None),
        display_name=name,
    )
    await update_item_metadata(
        user_id=user_id,
        item_id=item_id,
        metadata=analysis_to_metadata(analysis),
    )
    await update_display_name(user_id=user_id, item_id=item_id, display_name=name)
    if image_bytes:
        await _persist_item_photo(user_id, item_id, image_bytes)
    return item_id, name


async def _announce_saved(message: Message, state: FSMContext, placed: list[dict], user_id: int) -> None:
    if not placed:
        await state.set_state(BotStates.menu)
        return
    if len(placed) == 1:
        one = placed[0]
        text = placed_message(str(one["category"]), str(one["name"]))
        markup = _misplace_keyboard(int(one["id"]))
    else:
        text = album_message([(str(item["category"]), str(item["name"])) for item in placed])
        markup = _album_misplace_keyboard(placed)
    await message.answer(text, reply_markup=markup)
    await _maybe_first_outfit_hint(message, state, user_id)
    await state.set_state(BotStates.menu)


async def _ask_section(
    message: Message,
    state: FSMContext,
    pending: dict,
    placed: list[dict] | None = None,
) -> None:
    await state.update_data(pending_place=pending, pending_album_placed=placed or None)
    await message.answer("Куда положить?", reply_markup=_section_keyboard("wplace"))
    await state.set_state(BotStates.upload_photos)


async def _download_photo_bytes(message: Message, file_id: str) -> bytes:
    try:
        telegram_file = await message.bot.get_file(file_id)
        image_stream = BytesIO()
        await message.bot.download(telegram_file, destination=image_stream)
        return image_stream.getvalue()
    except Exception:
        logging.exception("Failed to download photo from Telegram")
        return b""


async def _autoplace_photo(
    message: Message,
    state: FSMContext,
    file_id: str,
    *,
    silent: bool,
) -> dict:
    data = await state.get_data()
    image_bytes = await _download_photo_bytes(message, file_id)
    if not image_bytes:
        if not silent:
            await message.answer(
                "❌ Не удалось загрузить фото. Попробуй ещё раз.",
                reply_markup=menu_keyboard(),
            )
        return {"status": "error"}

    analysis = await AIAnalyzeService().analyze(image_bytes=image_bytes)
    category = _category_for_analysis(data.get("category"), analysis)
    payload = _analysis_payload(analysis)

    if category:
        from bot.utils.item_similarity import find_similar_item
        from bot.utils.translate import format_colored_item_name

        if not data.get("duplicate_confirmed"):
            existing = await get_items(message.from_user.id)
            match = find_similar_item(existing, {
                "category": category,
                "type": analysis.type,
                "primary_color": analysis.primary_color,
                "display_name": analysis.display_name,
            })
            if match:
                title = format_colored_item_name(
                    str(match.get("primary_color") or ""),
                    str(match.get("display_name") or match.get("type") or "вещь"),
                ) or "вещь"
                await state.update_data(pending_duplicate={
                    "kind": "ai",
                    "file_id": file_id,
                    "category": category,
                    **payload,
                })
                await message.answer(
                    f"Похоже, такая вещь уже есть: «{title}». Добавить ещё одну?",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="Добавить всё равно", callback_data="dup:add"),
                        InlineKeyboardButton(text="Не добавлять", callback_data="dup:skip"),
                    ]]),
                )
                return {"status": "duplicate"}
        await state.update_data(duplicate_confirmed=False, pending_duplicate=None)
        item_id, name = await _store_new_item(
            message.from_user.id, file_id, category, analysis, image_bytes,
        )
        placed = {"id": item_id, "category": category, "name": name}
        if not silent:
            await _announce_saved(message, state, [placed], message.from_user.id)
        return {"status": "saved", "placed": placed}

    pending = {"file_id": file_id, "analysis": payload}
    if not silent:
        await _ask_section(message, state, pending)
    return {"status": "ask", "pending": pending}


async def _process_wardrobe_photo(
    message: Message,
    state: FSMContext,
    file_id: str,
    album: bool = False,
) -> dict:
    """Сохранить вещь сразу. album=True не шлёт отдельное сообщение на каждое фото."""
    return await _autoplace_photo(message, state, file_id, silent=album)


async def _place_album(message: Message, state: FSMContext, file_ids: list[str]) -> None:
    placed: list[dict] = []
    asks: list[dict] = []
    for index, file_id in enumerate(file_ids):
        outcome = await _autoplace_photo(message, state, file_id, silent=True)
        status = outcome.get("status")
        if status == "saved":
            placed.append(outcome["placed"])
        elif status == "ask":
            asks.append(outcome["pending"])
        elif status == "duplicate":
            await state.update_data(
                pending_album_rest=file_ids[index + 1:],
                pending_album_placed=placed,
                pending_place_queue=asks,
            )
            return
    if asks:
        await state.update_data(pending_place_queue=asks[1:], pending_album_placed=placed)
        await _ask_section(message, state, asks[0], placed)
        return
    await state.update_data(pending_album_placed=None, pending_place_queue=None, pending_album_rest=None)
    await _announce_saved(message, state, placed, message.from_user.id)


async def _resume_album_queue(message: Message, state: FSMContext, user_id: int) -> None:
    data = await state.get_data()
    queue = list(data.get("pending_place_queue") or [])
    placed = list(data.get("pending_album_placed") or [])
    rest = list(data.get("pending_album_rest") or [])
    if queue:
        await state.update_data(pending_place_queue=queue[1:])
        await _ask_section(message, state, queue[0], placed)
        return
    if rest:
        await state.update_data(pending_album_rest=None)
        extra_placed: list[dict] = []
        extra_asks: list[dict] = []
        for index, file_id in enumerate(rest):
            outcome = await _autoplace_photo(message, state, file_id, silent=True)
            if outcome.get("status") == "saved":
                extra_placed.append(outcome["placed"])
            elif outcome.get("status") == "ask":
                extra_asks.append(outcome["pending"])
            elif outcome.get("status") == "duplicate":
                await state.update_data(
                    pending_album_rest=rest[index + 1:],
                    pending_album_placed=placed + extra_placed,
                    pending_place_queue=extra_asks,
                )
                return
        placed = placed + extra_placed
        if extra_asks:
            await state.update_data(pending_place_queue=extra_asks[1:], pending_album_placed=placed)
            await _ask_section(message, state, extra_asks[0], placed)
            return
    await state.update_data(pending_album_placed=None, pending_place_queue=None, pending_album_rest=None)
    if placed:
        await _announce_saved(message, state, placed, user_id)
        return
    await _maybe_first_outfit_hint(message, state, user_id)
    await state.set_state(BotStates.menu)


@router.callback_query(F.data.startswith("wmove:"))
async def misplace_item(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message or not callback.data:
        return
    parts = callback.data.split(":")
    item_id = _payload_int(parts[1]) if len(parts) == 2 else None
    if item_id is None:
        await _unparsed(callback)
        return
    await callback.message.answer("Куда положить?", reply_markup=_section_keyboard(f"wset:{item_id}"))


@router.callback_query(F.data.startswith("wset:"))
async def move_item_to_section(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message or not callback.data:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        await _unparsed(callback)
        return
    item_id = _payload_int(parts[1])
    category = parts[2]
    if item_id is None or category not in _PLACE_CODES:
        await _unparsed(callback)
        return
    updated = await update_item_category(callback.from_user.id, item_id, category)
    if not updated:
        await callback.message.answer("Не нашла эту вещь.")
        return
    await callback.message.answer(moved_message(category), reply_markup=menu_keyboard())


@router.callback_query(F.data.startswith("wplace:"))
async def place_into_section(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message or not callback.data:
        return
    parts = callback.data.split(":")
    if len(parts) != 2 or parts[1] not in _PLACE_CODES:
        await _unparsed(callback)
        return
    category = parts[1]
    data = await state.get_data()
    pending = dict(data.get("pending_place") or {})
    analysis_payload = dict(pending.get("analysis") or {})
    file_id = str(pending.get("file_id") or "")
    if not file_id:
        await callback.message.answer("Фото уже не жду. Пришли его ещё раз.", reply_markup=menu_keyboard())
        await state.set_state(BotStates.menu)
        return
    analysis = _analysis_from_payload(analysis_payload)
    image_bytes = await _download_photo_bytes(callback.message, file_id)
    item_id, name = await _store_new_item(
        callback.from_user.id, file_id, category, analysis, image_bytes,
    )
    placed = list(data.get("pending_album_placed") or [])
    placed.append({"id": item_id, "category": category, "name": name})
    await state.update_data(pending_place=None, pending_album_placed=placed)
    await _resume_album_queue(callback.message, state, callback.from_user.id)

@router.callback_query(F.data == "dup:skip")
async def duplicate_skip(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    await state.update_data(pending_duplicate=None, duplicate_confirmed=False)
    await callback.message.answer("Хорошо, вторую такую не добавляю.", reply_markup=menu_keyboard())
    await _resume_album_queue(callback.message, state, callback.from_user.id)


@router.callback_query(F.data == "dup:add")
async def duplicate_add_anyway(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    data = await state.get_data()
    pending = data.get("pending_duplicate") or {}
    await state.update_data(duplicate_confirmed=True, pending_duplicate=None)
    if pending.get("kind") == "manual":
        await state.set_state(BotStates.manual_enter_price)

        class _PriceReply:
            def __init__(self) -> None:
                self.from_user = callback.from_user
                self.text = str(pending.get("price") or 0)
                self.bot = callback.message.bot

            async def answer(self, *args, **kwargs):
                return await callback.message.answer(*args, **kwargs)

        await manual_price_entered(_PriceReply(), state)
        return
    if pending.get("kind") != "ai":
        await callback.message.answer("Не нашла, что добавлять.", reply_markup=menu_keyboard())
        return
    analysis = _analysis_from_payload(pending)
    file_id = str(pending.get("file_id") or "")
    category = str(pending.get("category") or "")
    if not file_id or not category:
        await callback.message.answer("Не нашла, что добавлять.", reply_markup=menu_keyboard())
        return
    image_bytes = await _download_photo_bytes(callback.message, file_id)
    item_id, name = await _store_new_item(
        callback.from_user.id, file_id, category, analysis, image_bytes,
    )
    placed = list(data.get("pending_album_placed") or [])
    placed.append({"id": item_id, "category": category, "name": name})
    await state.update_data(
        ai_saved_item_id=None,
        duplicate_confirmed=False,
        pending_album_placed=placed,
    )
    await _resume_album_queue(callback.message, state, callback.from_user.id)


@router.callback_query(F.data == "ai_confirm")
async def ai_confirm_handler(callback: CallbackQuery, state: FSMContext) -> None:
    """Пользователь подтвердил AI-результат."""
    await _safe_answer(callback)
    if not callback.message:
        return

    data = await state.get_data()
    item_id = data.get("ai_saved_item_id")
    await state.update_data(ai_saved_item_id=None)

    await _check_first_outfit_trigger(callback.message, callback.from_user.id)

    # Suggest capsules for the new item
    if item_id:
        await _suggest_capsules_for_item(callback.message, callback.from_user.id, item_id)
    else:
        await callback.message.answer("Что дальше?", reply_markup=after_upload_keyboard())


@router.callback_query(F.data == "ai_manual")
async def ai_manual_handler(callback: CallbackQuery, state: FSMContext) -> None:
    """Пользователь хочет указать вручную — удаляем AI-запись и запускаем каскад."""
    await _safe_answer(callback)
    if not callback.message:
        return

    data = await state.get_data()
    ai_item_id = data.get("ai_saved_item_id")
    if ai_item_id:
        await delete_item_by_id(user_id=callback.from_user.id, item_id=int(ai_item_id))
        await state.update_data(ai_saved_item_id=None)

    await callback.message.answer(
        "Выберите категорию вещи:",
        reply_markup=manual_category_keyboard(),
    )
    await state.set_state(BotStates.manual_select_category)


# ── Каскад ручной классификации ──────────────────────────────────


@router.callback_query(F.data.startswith("mcat:"))
async def manual_category_selected(callback: CallbackQuery, state: FSMContext) -> None:
    """Шаг 1: выбрана категория → показать подкатегории."""
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    category = callback.data.split(":", 1)[1]
    await state.update_data(manual_category=category)
    await state.set_state(BotStates.manual_select_subcategory)
    await callback.message.answer(
        "Выберите тип вещи:",
        reply_markup=subcategory_keyboard(category),
    )


@router.callback_query(F.data.startswith("msub:"))
async def manual_subcategory_selected(callback: CallbackQuery, state: FSMContext) -> None:
    """Шаг 2: выбрана подкатегория → показать цвета."""
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    subcategory = callback.data.split(":", 1)[1]
    await state.update_data(manual_subcategory=subcategory)
    await state.set_state(BotStates.manual_select_color)
    await callback.message.answer(
        "Выберите основной цвет:",
        reply_markup=color_keyboard(),
    )


@router.callback_query(F.data.startswith("mcol:"))
async def manual_color_selected(callback: CallbackQuery, state: FSMContext) -> None:
    """Шаг 3: выбран цвет → показать сезоны."""
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    color = callback.data.split(":", 1)[1]
    await state.update_data(manual_color=color)
    await state.set_state(BotStates.manual_select_season)
    await callback.message.answer(
        "Выберите сезон:",
        reply_markup=season_inline_keyboard(),
    )


@router.callback_query(F.data.startswith("msea:"))
async def manual_season_selected(callback: CallbackQuery, state: FSMContext) -> None:
    """Шаг 4: выбран сезон → показать стили."""
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    season = callback.data.split(":", 1)[1]
    await state.update_data(manual_season=season)
    await state.set_state(BotStates.manual_select_formality)
    await callback.message.answer(
        "Выберите стиль:",
        reply_markup=formality_keyboard(),
    )


@router.callback_query(F.data.startswith("mfor:"))
async def manual_formality_selected(callback: CallbackQuery, state: FSMContext) -> None:
    """Шаг 5: выбран стиль → спросить цену."""
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    formality = callback.data.split(":", 1)[1]
    if formality == "skip":
        formality = None
    await state.update_data(manual_formality=formality)
    await state.set_state(BotStates.manual_enter_price)
    await callback.message.answer(
        "Укажите цену вещи в рублях (только число) или отправьте 0, если не хотите указывать:"
    )


@router.message(BotStates.manual_enter_price, F.text)
async def manual_price_entered(message: Message, state: FSMContext) -> None:
    """Шаг 6: введена цена → сохранить вещь."""
    from bot.navigation import is_main_menu_text
    from bot.routers.menu import leave_navigation_text
    if is_main_menu_text(message.text):
        from bot.routers.menu import run_main_menu_action
        await run_main_menu_action(message, state)
        return
    if await leave_navigation_text(message, state):
        return
    if _is_price_escape(message.text):
        await _leave_price_prompt(message, state)
        return
    price_text = (message.text or "").strip().replace(" ", "").replace("₽", "").replace("р", "")
    try:
        price = max(0, int(price_text))
    except ValueError:
        await message.answer("Введите число. Например: 2500")
        return

    data = await state.get_data()
    file_id = data.get("manual_file_id")
    category = data.get("manual_category") or data.get("manual_ai_category") or "top"
    subcategory = data.get("manual_subcategory")
    color = data.get("manual_color")
    season = data.get("manual_season")
    formality = data.get("manual_formality")

    if not file_id:
        await message.answer("Ошибка: фото не найдено. Попробуйте загрузить заново.", reply_markup=menu_keyboard())
        await state.set_state(BotStates.menu)
        return

    from bot.utils.item_similarity import find_similar_item
    from bot.utils.translate import format_colored_item_name

    display_name = format_colored_item_name(color, subcategory) if subcategory else None
    if not data.get("duplicate_confirmed"):
        existing = await get_items(message.from_user.id)
        match = find_similar_item(existing, {
            "category": category,
            "type": subcategory,
            "primary_color": color,
            "display_name": display_name,
        })
        if match:
            title = format_colored_item_name(
                str(match.get("primary_color") or color or ""),
                str(match.get("display_name") or subcategory or "вещь"),
            )
            await state.update_data(pending_duplicate={
                "kind": "manual",
                "price": price,
            })
            await message.answer(
                f"Похоже, такая вещь уже есть: «{title}». Добавить ещё одну?",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="Добавить всё равно", callback_data="dup:add"),
                    InlineKeyboardButton(text="Не добавлять", callback_data="dup:skip"),
                ]]),
            )
            return
    await state.update_data(duplicate_confirmed=False, pending_duplicate=None)

    item_id = await add_item(
        user_id=message.from_user.id,
        category=category,
        telegram_file_id=file_id,
        item_type=subcategory,
        primary_color=color,
        season=season,
        formality=formality,
        display_name=display_name,
        price=price,
    )
    await _save_photo_for_cutout(message.from_user.id, item_id, bot=message.bot, file_id=file_id)

    cat_label = CATEGORY_LABELS_RU.get(category, category)
    lines = [
        "✅ Вещь сохранена!",
        f"Категория: {cat_label}",
    ]
    if subcategory:
        lines.append(f"Тип: {subcategory}")
    if color:
        lines.append(f"Цвет: {color}")
    if season:
        lines.append(f"Сезон: {season}")
    if formality:
        lines.append(f"Стиль: {formality}")
    if price > 0:
        lines.append(f"Цена: {price:,} ₽".replace(",", " "))

    await message.answer("\n".join(lines))

    # Очищаем manual state
    await state.update_data(
        manual_file_id=None, manual_category=None, manual_subcategory=None,
        manual_color=None, manual_season=None, manual_formality=None,
        manual_ai_category=None, ai_saved_item_id=None,
    )

    await _check_first_outfit_trigger(message, message.from_user.id)

    await state.set_state(BotStates.upload_photos)
    await message.answer("Что дальше?", reply_markup=after_upload_keyboard())


# ── Кнопки «Меню» в каскаде ─────────────────────────────────────


@router.callback_query(F.data == "mback:category")
async def manual_back_to_category(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    await state.set_state(BotStates.manual_select_category)
    await callback.message.answer("Выберите категорию:", reply_markup=manual_category_keyboard())


@router.callback_query(F.data == "mback:subcategory")
async def manual_back_to_subcategory(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    data = await state.get_data()
    category = data.get("manual_category", "top")
    await state.set_state(BotStates.manual_select_subcategory)
    await callback.message.answer("Выберите тип вещи:", reply_markup=subcategory_keyboard(category))


@router.callback_query(F.data == "mback:color")
async def manual_back_to_color(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    await state.set_state(BotStates.manual_select_color)
    await callback.message.answer("Выберите основной цвет:", reply_markup=color_keyboard())


@router.callback_query(F.data == "mback:season")
async def manual_back_to_season(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    await state.set_state(BotStates.manual_select_season)
    await callback.message.answer("Выберите сезон:", reply_markup=season_inline_keyboard())


@router.message(BotStates.upload_photos)
async def upload_photo_prompt(message: Message, state: FSMContext) -> None:
    from bot.routers.menu import leave_navigation_text
    if await leave_navigation_text(message, state):
        return
    await message.answer("Нужно отправить фото.")


@router.message(F.text.in_({"🗄 Мой гардероб", "👗 Мой гардероб", "🧺 Мой гардероб", "🧺 Гардероб"}))
async def wardrobe_list(message: Message, state: FSMContext) -> None:
    if await _answer_wardrobe_app(message):
        await state.set_state(BotStates.menu)
        return
    await state.set_state(BotStates.wardrobe_view)
    await _render_wardrobe_overview(message=message, user_id=message.from_user.id)


@router.callback_query(F.data == "profile:gender")
async def wardrobe_gender_prompt(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    from bot.routers.outfits import ask_to_change_gender

    await ask_to_change_gender(callback.message, callback.from_user.id)


@router.callback_query(F.data.startswith("item:delete:"))
async def ask_delete_wardrobe_item(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    item_id = int(callback.data.rsplit(":", maxsplit=1)[-1])
    await callback.message.answer(
        "Удалить эту вещь из гардероба?",
        reply_markup=_confirm_delete_keyboard(item_id),
    )


@router.callback_query(F.data.startswith("item:delete_confirm:"))
async def delete_wardrobe_item(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    item_id = int(callback.data.rsplit(":", maxsplit=1)[-1])
    removed = await delete_item_by_id(user_id=callback.from_user.id, item_id=item_id)
    if not removed:
        await callback.message.answer("Не нашла эту вещь. Обновите гардероб и попробуйте снова.")
        return
    await callback.message.answer("Удалила вещь из гардероба.")
    _purge_stored_photos(callback.from_user.id, [item_id])
    items_left = await get_items(callback.from_user.id)
    if not items_left:
        await state.set_state(BotStates.menu)
        await callback.message.answer("Гардероб теперь пуст.", reply_markup=menu_keyboard())
        return

    await _render_wardrobe_overview(callback.message, callback.from_user.id)


@router.callback_query(F.data.startswith("item:delete_cancel:"))
async def cancel_delete_wardrobe_item(callback: CallbackQuery) -> None:
    await _safe_answer(callback, "Ок")


@router.callback_query(F.data.startswith("item:rename:"))
async def request_rename_wardrobe_item(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    item_id = int(callback.data.rsplit(":", maxsplit=1)[-1])
    await state.set_state(BotStates.wardrobe_view)
    await state.update_data(rename_item_id=item_id)
    await callback.message.answer(
        "Введите новое название вещи:",
        reply_markup=ForceReply(selective=True),
    )


@router.callback_query(F.data.startswith("item:enhance:"))
async def enhance_wardrobe_item(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    item_id = int(callback.data.rsplit(":", maxsplit=1)[-1])
    items = await get_items(callback.from_user.id)
    item = next((entry for entry in items if entry["id"] == item_id), None)
    if not item:
        await callback.message.answer("Не нашла эту вещь. Обновите гардероб и попробуйте снова.")
        return
    if str(item.get("cutout_status") or "") == "ok":
        await callback.message.answer("Для этой вещи фото уже улучшено вырезкой")
        return

    try:
        source_file_id = str(item.get("telegram_file_id") or "")
        telegram_file = await callback.message.bot.get_file(source_file_id)
        image_stream = BytesIO()
        await callback.message.bot.download(telegram_file, destination=image_stream)
        processed_image = _build_enhanced_image(image_stream.getvalue())
    except Exception:
        processed_image = None

    if not processed_image:
        await callback.message.answer("Не удалось улучшить фото. Попробуйте с другим изображением.")
        return

    sent = await safe_answer_photo(callback.message,
        photo=BufferedInputFile(processed_image, filename=f"item_{item_id}_enhanced.jpg"),
        caption="Готово! Сохранила улучшенную версию фото.",
    )
    if sent.photo:
        await update_processed_file_id(
            user_id=callback.from_user.id,
            item_id=item_id,
            file_id=sent.photo[-1].file_id,
        )


@router.callback_query(F.data.startswith("set_price:"))
async def request_set_price(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.data or not callback.message:
        return

    item_id = int(callback.data.split(":", 1)[1])
    await state.set_state(BotStates.editing_price)
    await state.update_data(editing_price_item_id=item_id)
    await callback.message.answer(
        "Введите цену вещи в рублях (только число):",
        reply_markup=ForceReply(selective=True),
    )


@router.message(BotStates.editing_price, F.text)
async def handle_price_input(message: Message, state: FSMContext) -> None:
    from bot.navigation import is_main_menu_text
    from bot.routers.menu import leave_navigation_text, run_main_menu_action
    if is_main_menu_text(message.text):
        await run_main_menu_action(message, state)
        return
    if await leave_navigation_text(message, state):
        return
    if _is_price_escape(message.text):
        await _leave_price_prompt(message, state)
        return
    price_text = (message.text or "").strip().replace(" ", "").replace("₽", "").replace("р", "")
    try:
        price = max(0, int(price_text))
    except ValueError:
        await message.answer("Введите число. Например: 2500")
        return

    data = await state.get_data()
    item_id = data.get("editing_price_item_id")
    if not item_id:
        await message.answer("Ошибка. Попробуйте ещё раз через карточку вещи.")
        await state.set_state(BotStates.wardrobe_view)
        return

    updated = await update_item_price(
        user_id=message.from_user.id,
        item_id=int(item_id),
        price=price,
    )
    await state.update_data(editing_price_item_id=None)
    await state.set_state(BotStates.wardrobe_view)

    if updated:
        await message.answer(f"Цена обновлена: {price:,} ₽".replace(",", " "))
    else:
        await message.answer("Не удалось обновить цену. Попробуйте снова.")


@router.message(BotStates.wardrobe_view, WardrobeRenamePending(), F.text)
async def rename_wardrobe_item(message: Message, state: FSMContext) -> None:
    from bot.routers.menu import leave_navigation_text
    if await leave_navigation_text(message, state):
        return
    data = await state.get_data()
    item_id = data.get("rename_item_id")
    if not item_id:
        logging.warning("WardrobeRenamePending matched but rename_item_id missing")
        return

    if not message.text:
        await message.answer("Введите текстовое название вещи.")
        return

    updated = await update_display_name(
        user_id=message.from_user.id,
        item_id=int(item_id),
        display_name=message.text,
    )
    await state.update_data(rename_item_id=None)
    if not updated:
        await message.answer("Не удалось переименвать вещь. Попробуйте снова.")
        return

    await message.answer("Название обновлено.")
    await _render_wardrobe_overview(message, message.from_user.id)


# ── Контекстные action-кнопки ────────────────────────────────────


@router.callback_query(F.data == "action:upload")
async def action_upload(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    await upload_start(callback.message, state)


@router.callback_query(F.data == "action:wardrobe")
async def action_wardrobe(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    if await _answer_wardrobe_app(callback.message):
        await state.set_state(BotStates.menu)
        return
    await state.set_state(BotStates.wardrobe_view)
    await _render_wardrobe_overview(message=callback.message, user_id=callback.from_user.id)


# ── Task 12: быстрый первый образ ───────────────────────────────


@router.callback_query(F.data == "outfit:quick_first")
async def quick_first_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    """Собрать образ из того, что есть (даже 2 вещи без обуви)."""
    await _safe_answer(callback)
    if not callback.message:
        return
    items = await get_items(callback.from_user.id)
    if len(items) < 2:
        await callback.message.answer("Добавь хотя бы 2 вещи для первого образа.")
        return

    from bot.routers.outfits import pause_for_city
    if await pause_for_city(
        callback.message,
        state,
        callback.from_user.id,
        {"kind": "quick"},
    ):
        return

    from services.weather_service import detect_season_for_user
    season, weather_msg = await detect_season_for_user(callback.from_user.id)
    await callback.message.answer(weather_msg)

    # Импортируем _generate_and_show_outfit из outfits router
    from bot.routers.outfits import _generate_and_show_outfit
    await _generate_and_show_outfit(
        message=callback.message,
        state=state,
        occasion_code="casual",
        season=season,
        user_id=callback.from_user.id,
    )


@router.callback_query(F.data == "continue_upload")
async def continue_upload_handler(callback: CallbackQuery, state: FSMContext) -> None:
    """Пользователь хочет добавить ещё вещи перед первым образом."""
    await _safe_answer(callback)
    if not callback.message:
        return
    await state.set_state(BotStates.upload_photos)
    await callback.message.answer(
        "Хорошо! Добавь следующую вещь.",
        reply_markup=photo_upload_keyboard(),
    )


# ── Гардероб: коллаж, листание, выбор, очистка ────────────────


@router.callback_query(F.data.startswith("wboard:"))
async def wardrobe_board_page(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message or not callback.data:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        await _unparsed(callback)
        return
    code = parts[1]
    page = _payload_int(parts[2])
    if page is None or code not in _BOARD_CODES:
        await _unparsed(callback)
        return
    category = None if code == "all" else code
    await _show_wardrobe_board(
        callback.message, callback.from_user.id, category, page, state,
    )


@router.callback_query(F.data.startswith("wsel:start:"))
async def wardrobe_select_start(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message or not callback.data:
        return
    parts = callback.data.split(":")
    if len(parts) != 4 or parts[1] != "start":
        await _unparsed(callback)
        return
    code = parts[2]
    page = _payload_int(parts[3])
    if page is None or code not in _BOARD_CODES:
        await _unparsed(callback)
        return
    await state.update_data(pending_selection=[])
    category = None if code == "all" else code
    await _show_wardrobe_board(
        callback.message, callback.from_user.id, category, page, state, selecting=True,
    )


@router.callback_query(F.data.startswith("wsel:toggle:"))
async def wardrobe_select_toggle(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message or not callback.data:
        return
    parts = callback.data.split(":")
    if len(parts) != 3 or parts[1] != "toggle":
        await _unparsed(callback)
        return
    item_id = _payload_int(parts[2])
    if item_id is None:
        await _unparsed(callback)
        return
    selected = await _selected_ids(state)
    if item_id in selected:
        selected.remove(item_id)
    else:
        selected.add(item_id)
    await state.update_data(pending_selection=sorted(selected))
    category, page = await _current_board(state)
    await _show_wardrobe_board(
        callback.message, callback.from_user.id, category, page, state, selecting=True,
    )


@router.callback_query(F.data == "wsel:cancel")
async def wardrobe_select_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    await state.update_data(pending_selection=None)
    category, page = await _current_board(state)
    await _show_wardrobe_board(callback.message, callback.from_user.id, category, page, state)


@router.callback_query(F.data == "wsel:ask")
async def wardrobe_select_ask(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    selected = await _selected_ids(state)
    if not selected:
        await callback.message.answer("Сначала отметь номера.")
        return
    await state.update_data(pending_confirm="wsel")
    await callback.message.answer(
        f"Удалить {len(selected)} {_things_word(len(selected))}?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Да", callback_data="wsel:yes"),
            InlineKeyboardButton(text="Нет", callback_data="wsel:no"),
        ]]),
    )


@router.callback_query(F.data == "wsel:no")
async def wardrobe_select_keep(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    await state.update_data(pending_confirm=None)
    await _close_confirm(callback, "Хорошо, не удаляю")
    category, page = await _current_board(state)
    await _show_wardrobe_board(
        callback.message, callback.from_user.id, category, page, state, selecting=True,
    )


@router.callback_query(F.data == "wsel:yes")
async def wardrobe_select_delete(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    data = await state.get_data()
    if data.get("pending_confirm") != "wsel":
        await _close_confirm(callback, "Удалено")
        return
    selected = sorted(await _selected_ids(state))
    await state.update_data(pending_confirm=None, pending_selection=None)
    if not selected:
        await _close_confirm(callback, "Удалено")
        return
    removed: list[int] = []
    for item_id in selected:
        if await delete_item_by_id(user_id=callback.from_user.id, item_id=item_id):
            removed.append(item_id)
    _purge_stored_photos(callback.from_user.id, removed)
    await _close_confirm(callback, "Удалено")
    await callback.message.answer(f"Удалила {len(removed)} {_things_word(len(removed))}.")
    category, page = await _current_board(state)
    await _show_wardrobe_board(callback.message, callback.from_user.id, category, page, state)


@router.callback_query(F.data == "wclear:ask")
async def wardrobe_clear_ask(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    total = len(await get_items(callback.from_user.id))
    await state.update_data(pending_confirm="wclear")
    await callback.message.answer(
        f"Удалить все {total} {_things_word(total)}?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Да", callback_data="wclear:yes"),
            InlineKeyboardButton(text="Нет", callback_data="wclear:no"),
        ]]),
    )


@router.callback_query(F.data == "wclear:no")
async def wardrobe_clear_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    await state.update_data(pending_confirm=None)
    await _close_confirm(callback, "Хорошо, не удаляю")
    category, page = await _current_board(state)
    await _show_wardrobe_board(callback.message, callback.from_user.id, category, page, state)


@router.callback_query(F.data == "wclear:yes")
async def wardrobe_clear_yes(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    data = await state.get_data()
    if data.get("pending_confirm") != "wclear":
        await _close_confirm(callback, "Удалено")
        return
    await state.update_data(pending_confirm=None, pending_selection=None)
    items = await get_items(callback.from_user.id)
    if not items:
        await _close_confirm(callback, "Удалено")
        await _render_wardrobe_overview(callback.message, callback.from_user.id, state)
        return
    removed = await clear_user_items(callback.from_user.id)
    _purge_stored_photos(callback.from_user.id, removed)
    await _close_confirm(callback, "Удалено")
    await _render_wardrobe_overview(callback.message, callback.from_user.id, state)


# ── Гардероб: навигация по категориям и пагинация ────────────────


@router.callback_query(F.data.startswith("wardrobe:cat:"))
async def wardrobe_category(callback: CallbackQuery) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    category = callback.data.split(":", 2)[2]
    await _render_wardrobe_page(callback.message, callback.from_user.id, category, page=0)


@router.callback_query(F.data == "wardrobe:all")
async def wardrobe_all(callback: CallbackQuery) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    await _render_wardrobe_page(callback.message, callback.from_user.id, category=None, page=0)


@router.callback_query(F.data.startswith("wardrobe:page:"))
async def wardrobe_page(callback: CallbackQuery) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    parts = callback.data.split(":")
    # wardrobe:page:<cat_or_all>:<page>
    cat_part = parts[2]
    page = int(parts[3])
    category = None if cat_part == "all" else cat_part
    await _render_wardrobe_page(callback.message, callback.from_user.id, category, page)


@router.callback_query(F.data == "wardrobe:back")
async def wardrobe_back(callback: CallbackQuery) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message:
        return
    await _render_wardrobe_overview(callback.message, callback.from_user.id)


@router.callback_query(F.data.startswith("wardrobe:item:"))
async def wardrobe_item_detail(callback: CallbackQuery) -> None:
    try:
        await callback.answer()
    except Exception:
        pass
    if not callback.message or not callback.data:
        return
    parts = callback.data.split(":")
    if len(parts) != 3:
        await _unparsed(callback)
        return
    item_id = _payload_int(parts[2])
    if item_id is None:
        await _unparsed(callback)
        return
    user_id = callback.from_user.id
    items = await get_items(user_id)
    item = next((i for i in items if int(i["id"]) == item_id), None)
    if not item:
        await callback.message.answer("Вещь не найдена.")
        return

    caption = _build_item_caption(item)
    sent = await _send_item_preview(
        callback.message,
        user_id=user_id,
        item=item,
        caption=caption,
        reply_markup=_item_detail_keyboard(item_id),
    )
    if sent is None:
        await callback.message.answer(
            f"📸 Фото недоступно\n{caption}",
            reply_markup=_item_detail_keyboard(item_id),
        )


# ── /check — проверка совместимости двух вещей ──────────────────


@router.message(Command("check", ignore_mention=True))
async def cmd_check(message: Message, state: FSMContext) -> None:
    await state.set_state(BotStates.check_compatibility)
    await state.update_data(check_photo_1=None)
    await message.answer(
        "Пришли фото первой вещи, и я скажу, сочетается ли она со второй.",
        reply_markup=photo_upload_keyboard(),
    )


@router.message(BotStates.check_compatibility, F.photo)
async def handle_check_photo(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    file_id = message.photo[-1].file_id

    if not data.get("check_photo_1"):
        await state.update_data(check_photo_1=file_id)
        await message.answer("Отлично! Теперь пришли фото второй вещи.")
        return

    photo1_id = data["check_photo_1"]
    await state.update_data(check_photo_1=None)
    await state.set_state(BotStates.menu)

    await message.answer("Анализирую совместимость… ⏳")

    try:
        from io import BytesIO
        import base64
        from services.ai_http import ai_async_client
        from config.settings import settings

        async def _download_b64(fid: str) -> str:
            tg_file = await message.bot.get_file(fid)
            buf = BytesIO()
            await message.bot.download(tg_file, destination=buf)
            return base64.b64encode(buf.getvalue()).decode()

        b64_1, b64_2 = await _download_b64(photo1_id), await _download_b64(file_id)

        content = [
            {"type": "text", "text": (
                "Ты — стилист. Посмотри на две вещи и скажи, сочетаются ли они между собой.\n"
                "Ответь коротко: 1) Да/Нет/Частично, 2) Почему, 3) Совет по образу.\n"
                "Пиши на русском, без markdown."
            )},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_1}"}},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_2}"}},
        ]

        async with ai_async_client(40.0) as client:
            resp = await client.post(
                f"{settings.ai_api_base.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {settings.ai_api_key}", "Content-Type": "application/json"},
                json={"model": settings.ai_model, "messages": [{"role": "user", "content": content}], "max_tokens": 300},
            )
            resp.raise_for_status()
            answer = resp.json()["choices"][0]["message"]["content"].strip()

        await message.answer(f"🎨 Результат:\n\n{answer}", reply_markup=menu_keyboard())
    except Exception:
        logging.exception("Check compatibility failed")
        await message.answer(
            "Не удалось проверить совместимость. Попробуйте позже.",
            reply_markup=menu_keyboard(),
        )


@router.message(BotStates.check_compatibility, F.text)
async def check_text(message: Message, state: FSMContext) -> None:
    from bot.routers.menu import leave_navigation_text
    if await leave_navigation_text(message, state):
        return
    await message.answer("Пришли фото вещи или выбери кнопку меню.", reply_markup=menu_keyboard())


# ── Task 15: советы стилиста ─────────────────────────────────────


@router.message(Command("advice"))
async def cmd_style_advice(message: Message) -> None:
    from services.subscription_service import club_feature_allowed

    if not await club_feature_allowed(message.from_user.id):
        from bot.routers.payment import club_paywall
        text, keyboard = await club_paywall(message.from_user.id)
        await message.answer(
            "💡 Персональные советы стилиста входят в клуб.\n\n"
            "Я проанализирую гардероб и дам советы по цветам, стилю и сезону.\n\n"
            + text,
            reply_markup=keyboard,
        )
        return

    items = await get_items(message.from_user.id)
    if len(items) < 5:
        await message.answer("Добавь хотя бы 5 вещей, чтобы я мог дать точные советы.")
        return

    await message.answer("💡 Анализирую твой гардероб…")

    from services.style_advisor_service import generate_personal_advice
    advice = await generate_personal_advice(items)
    if advice:
        await message.answer(f"💡 Советы стилиста:\n\n{advice}")
    else:
        await message.answer("Не удалось подготовить советы. Попробуй позже.")


def _capsule_category_label(item: dict) -> str:
    """В подписи капсулы обувь не называется верхом, если тип явно про обувь."""
    from config.categories import type_is_clearly_shoes

    if type_is_clearly_shoes(str(item.get("type") or "")):
        return "Обувь"
    cat = str(item.get("category") or "")
    if cat == "accessory":
        cat = "accessories"
    return _CAT_SHORT.get(cat, cat)


def _capsule_caption(capsule: dict, items: list[dict], page: int) -> str:
    icon = capsule.get("icon") or "👗"
    name = capsule.get("name") or "Капсула"
    start = page * _WARDROBE_PAGE_SIZE
    page_items = items[start:start + _WARDROBE_PAGE_SIZE]
    lines = [f"{icon} {name} ({len(items)} вещей)\n"]
    for offset, item in enumerate(page_items, start=1):
        lines.append(f"{start + offset}. {_capsule_category_label(item)} — {_item_title(item)}")
    return "\n".join(lines)


def _capsule_page_keyboard(capsule_id: int, items: list[dict], page: int) -> InlineKeyboardMarkup:
    page_count = max(1, (len(items) + _WARDROBE_PAGE_SIZE - 1) // _WARDROBE_PAGE_SIZE)
    page = min(max(page, 0), page_count - 1)
    start = page * _WARDROBE_PAGE_SIZE
    page_items = items[start:start + _WARDROBE_PAGE_SIZE]
    rows: list[list[InlineKeyboardButton]] = []
    number_row: list[InlineKeyboardButton] = []
    for offset, item in enumerate(page_items, start=1):
        number_row.append(InlineKeyboardButton(
            text=str(start + offset),
            callback_data=f"wardrobe:item:{int(item['id'])}",
        ))
        if len(number_row) == 4:
            rows.append(number_row)
            number_row = []
    if number_row:
        rows.append(number_row)
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="Назад", callback_data=f"capsule:view:{capsule_id}:{page - 1}"))
    if page < page_count - 1:
        nav.append(InlineKeyboardButton(text="Дальше", callback_data=f"capsule:view:{capsule_id}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.extend(capsule_detail_keyboard(capsule_id).inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _profile_gender(user_id: int, state: FSMContext | None = None) -> str | None:
    """Сохранённый пол. Пока в профиле пусто, берём ответ из текущего диалога."""
    try:
        saved = await get_user_gender(user_id)
    except Exception:
        logging.debug("profile gender is unavailable", exc_info=True)
        saved = None
    if saved in {"male", "female", "unspecified"}:
        return saved
    if state is None:
        return None
    data = await state.get_data()
    if isinstance(data, dict) and data.get("viewer_gender") in {"male", "female", "unspecified"}:
        return data.get("viewer_gender")
    return None


def _visible_capsule_items(items: list[dict], gender: str | None) -> list[dict]:
    from services.gender_fit import item_fits_viewer

    if gender != "male":
        return list(items)
    return [item for item in items if item_fits_viewer(item, "male")]


async def _show_capsule(
    message: Message,
    user_id: int,
    capsule: dict,
    items: list[dict],
    page: int = 0,
    gender: str | None = None,
) -> None:
    """Коллаж с номерами и тот же список подписью. Без коллажа остаётся текст."""
    capsule_id = int(capsule["id"])
    icon = capsule.get("icon") or "👗"
    name = capsule.get("name") or "Капсула"
    visible = _visible_capsule_items(items, gender)
    if not items:
        await message.answer(
            f"{icon} {name}\n\nКапсула пока пуста. Добавь вещи!",
            reply_markup=capsule_detail_keyboard(capsule_id),
        )
        return
    if not visible:
        await message.answer(
            "Для мужского силуэта в этой капсуле нет подходящих вещей.",
            reply_markup=capsule_detail_keyboard(capsule_id),
        )
        return
    page_count = max(1, (len(visible) + _WARDROBE_PAGE_SIZE - 1) // _WARDROBE_PAGE_SIZE)
    page = min(max(page, 0), page_count - 1)
    start = page * _WARDROBE_PAGE_SIZE
    page_items = visible[start:start + _WARDROBE_PAGE_SIZE]
    caption = _capsule_caption(capsule, visible, page)
    keyboard = _capsule_page_keyboard(capsule_id, visible, page)
    tiles = [
        (start + offset, _tile_photo(user_id, int(item["id"])))
        for offset, item in enumerate(page_items, start=1)
    ]
    try:
        from services.wardrobe_board import render_numbered_collage

        photo = render_numbered_collage(tiles)
        await safe_answer_photo(
            message,
            photo=BufferedInputFile(photo, filename="capsule.jpg"),
            caption=caption,
            reply_markup=keyboard,
        )
    except Exception:
        logging.exception("Capsule collage failed, sending the list")
        await message.answer(caption, reply_markup=keyboard)


# ── Капсулы гардероба ──────────────────────────────────────────


@router.message(F.text == "💊 Капсулы")
async def capsules_menu(message: Message, state: FSMContext) -> None:
    await state.set_state(BotStates.menu)
    capsules = await get_user_capsules(message.from_user.id)
    if not capsules:
        await message.answer(
            "💊 У тебя пока нет капсул.\n\n"
            "Капсула — это набор вещей, объединённых стилем или поводом "
            "(например, «Офис» или «Кэжуал»).\n\n"
            "Нажми «🪄 Авто-создание», чтобы я проанализировал гардероб "
            "и создал капсулы автоматически.",
            reply_markup=capsule_list_keyboard([]),
        )
        return
    await message.answer("💊 Твои капсулы:", reply_markup=capsule_list_keyboard(capsules))


@router.callback_query(F.data == "capsule:list")
async def capsule_list_handler(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    capsules = await get_user_capsules(callback.from_user.id)
    await callback.message.answer("💊 Твои капсулы:", reply_markup=capsule_list_keyboard(capsules))


@router.callback_query(F.data == "capsule:auto")
async def capsule_auto_create(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    from services.capsule_service import auto_create_capsules
    gender = await _profile_gender(callback.from_user.id, state)
    fit = gender if gender in {"male", "female"} else None
    created = await auto_create_capsules(callback.from_user.id, viewer_gender=fit)
    if not created:
        capsules = await get_user_capsules(callback.from_user.id)
        if capsules:
            await callback.message.answer("Капсулы уже собраны.")
            await callback.message.answer("💊 Твои капсулы:", reply_markup=capsule_list_keyboard(capsules))
            return
        await callback.message.answer(
            "Не удалось создать капсулы автоматически.\n"
            "Добавь больше вещей с разным стилем (офисный, повседневный, спортивный)."
        )
        return
    lines = ["🪄 Созданы капсулы:\n"]
    for c in created:
        lines.append(f"{c['icon']} {c['name']} — {c['count']} вещей")
    await callback.message.answer("\n".join(lines))
    capsules = await get_user_capsules(callback.from_user.id)
    await callback.message.answer("💊 Твои капсулы:", reply_markup=capsule_list_keyboard(capsules))


@router.callback_query(F.data == "capsule:create")
async def capsule_create_start(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    await state.set_state(BotStates.capsule_create_name)
    await callback.message.answer("Введи название новой капсулы (например, «Отпуск» или «Работа»):")


@router.message(BotStates.capsule_create_name, F.text)
async def capsule_create_name_handler(message: Message, state: FSMContext) -> None:
    from bot.routers.menu import leave_navigation_text
    if await leave_navigation_text(message, state):
        return
    name = message.text.strip()[:50]
    if not name:
        await message.answer("Название не может быть пустым. Попробуй ещё:")
        return
    from bot.storage import create_capsule
    capsule_id = await create_capsule(message.from_user.id, name)
    await state.set_state(BotStates.menu)
    await message.answer(f"Капсула «{name}» создана!")
    capsules = await get_user_capsules(message.from_user.id)
    await message.answer("💊 Твои капсулы:", reply_markup=capsule_list_keyboard(capsules))


@router.callback_query(F.data.startswith("capsule:view:"))
async def capsule_view(callback: CallbackQuery, state: FSMContext) -> None:
    await _safe_answer(callback)
    if not callback.message or not callback.data:
        return
    parts = callback.data.split(":")
    capsule_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    user_id = callback.from_user.id
    capsule = await get_capsule_by_id(user_id, capsule_id)
    if not capsule:
        await callback.message.answer("Капсула не найдена.")
        return
    items = await get_capsule_items(user_id, capsule_id)
    gender = await _profile_gender(user_id, state)
    await _show_capsule(callback.message, user_id, capsule, items, page, gender)


@router.callback_query(F.data.regexp(r"^capsule:delete_yes:\d+$"))
async def capsule_delete_yes(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if not callback.message or not callback.data:
        return
    capsule_id = int(callback.data.rsplit(":", 1)[-1])
    deleted = await delete_capsule(callback.from_user.id, capsule_id)
    if deleted:
        await callback.message.answer("Капсула удалена.")
    else:
        await callback.message.answer("Не удалось удалить капсулу.")
    capsules = await get_user_capsules(callback.from_user.id)
    await callback.message.answer("💊 Твои капсулы:", reply_markup=capsule_list_keyboard(capsules))


@router.callback_query(F.data.regexp(r"^capsule:delete_no:\d+$"))
async def capsule_delete_no(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if callback.message:
        await callback.message.answer("Хорошо, капсулу не удаляю.")


@router.callback_query(F.data.regexp(r"^capsule:delete:\d+$"))
async def capsule_delete_handler(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if not callback.message or not callback.data:
        return
    capsule_id = int(callback.data.rsplit(":", 1)[-1])
    from bot.keyboards import capsule_delete_confirm_keyboard
    await callback.message.answer(
        "Удалить капсулу?",
        reply_markup=capsule_delete_confirm_keyboard(capsule_id),
    )


@router.callback_query(F.data.startswith("capsule:add:"))
async def capsule_add_item_start(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    capsule_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id

    # Get items NOT already in this capsule
    all_items = await get_items(user_id)
    capsule_items = await get_capsule_items(user_id, capsule_id)
    capsule_item_ids = {it["id"] for it in capsule_items}
    available = [it for it in all_items if it["id"] not in capsule_item_ids]

    if not available:
        await callback.message.answer("Все вещи уже в этой капсуле!")
        return

    await callback.message.answer(
        "Выбери вещь для добавления:",
        reply_markup=capsule_add_item_keyboard(capsule_id, available),
    )


@router.callback_query(F.data.startswith("capsule:additem:"))
async def capsule_add_item_handler(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    parts = callback.data.split(":")
    capsule_id = int(parts[2])
    item_id = int(parts[3])
    added = await add_item_to_capsule(capsule_id, item_id)
    if added:
        await callback.message.answer("Вещь добавлена в капсулу!")
    else:
        await callback.message.answer("Вещь уже в этой капсуле.")
    capsule = await get_capsule_by_id(callback.from_user.id, capsule_id)
    if capsule:
        items = await get_capsule_items(callback.from_user.id, capsule_id)
        gender = await _profile_gender(callback.from_user.id)
        await _show_capsule(callback.message, callback.from_user.id, capsule, items, gender=gender)


@router.callback_query(F.data.startswith("capsule:rmitem:"))
async def capsule_remove_item_handler(callback: CallbackQuery) -> None:
    await _safe_answer(callback)
    if not callback.message:
        return
    parts = callback.data.split(":")
    capsule_id = int(parts[2])
    item_id = int(parts[3])
    await remove_item_from_capsule(capsule_id, item_id)
    await callback.message.answer("Вещь убрана из капсулы.")
    # Redirect back to capsule view
    capsule = await get_capsule_by_id(callback.from_user.id, capsule_id)
    if capsule:
        items = await get_capsule_items(callback.from_user.id, capsule_id)
        gender = await _profile_gender(callback.from_user.id)
        await _show_capsule(callback.message, callback.from_user.id, capsule, items, gender=gender)


@router.callback_query(F.data.startswith("capsule:outfit:"))
async def capsule_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    """Generate outfit from a specific capsule."""
    await _safe_answer(callback)
    if not callback.message:
        return
    capsule_id = int(callback.data.split(":")[2])
    user_id = callback.from_user.id
    items = await get_capsule_items(user_id, capsule_id)
    if len(items) < 2:
        await callback.message.answer("В капсуле слишком мало вещей для образа. Добавь ещё!")
        return
    # Store capsule items in state so outfit generation uses them
    await state.update_data(capsule_items_ids=[it["id"] for it in items])
    from bot.keyboards import occasion_keyboard
    await state.set_state(BotStates.request_occasion)
    await callback.message.answer(
        "Куда ты сегодня идёшь?\nСоберу образ из этой капсулы.",
        reply_markup=occasion_keyboard(),
    )


@router.callback_query(F.data.startswith("capsule:gen:"))
async def capsule_gen_outfit(callback: CallbackQuery, state: FSMContext) -> None:
    """Generate outfit from capsule after occasion was already chosen."""
    await _safe_answer(callback)
    if not callback.message:
        return
    parts = callback.data.split(":")
    capsule_part = parts[2]  # capsule_id or "all"
    occasion = parts[3] if len(parts) > 3 else "casual"

    if capsule_part != "all":
        capsule_id = int(capsule_part)
        user_id = callback.from_user.id
        items = await get_capsule_items(user_id, capsule_id)
        if len(items) < 2:
            await callback.message.answer("В капсуле слишком мало вещей для образа.")
            return
        await state.update_data(capsule_items_ids=[it["id"] for it in items])
    else:
        await state.update_data(capsule_items_ids=None)

    from bot.routers.outfits import start_occasion
    await start_occasion(callback.message, state, occasion, user_id=callback.from_user.id)


@router.callback_query(F.data.startswith("capsule:suggest:"))
async def capsule_suggest_handler(callback: CallbackQuery) -> None:
    """Handle post-upload capsule suggestion."""
    await _safe_answer(callback)
    if not callback.message:
        return
    parts = callback.data.split(":")
    if parts[2] == "skip":
        await callback.message.answer("Что дальше?", reply_markup=after_upload_keyboard())
        return
    item_id = int(parts[2])
    capsule_name = parts[3] if len(parts) > 3 else ""

    # Find capsule by name
    capsules = await get_user_capsules(callback.from_user.id)
    capsule = next((c for c in capsules if c["name"] == capsule_name), None)
    if capsule:
        added = await add_item_to_capsule(capsule["id"], item_id)
        if added:
            await callback.message.answer(f"Добавлено в капсулу «{capsule_name}»!")
        else:
            await callback.message.answer("Вещь уже в этой капсуле.")
    await callback.message.answer("Что дальше?", reply_markup=after_upload_keyboard())

