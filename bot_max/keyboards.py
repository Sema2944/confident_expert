"""Клавиатуры MAX-бота (inline-кнопки через AttachmentButton)."""

from maxapi.types import CallbackButton, LinkButton

from bot.navigation import INVITE_MENU_TEXT, WARDROBE_MENU_TEXT
from maxapi.types.attachments.attachment import ButtonsPayload
from maxapi.types.attachments.buttons.attachment_button import AttachmentButton


def _inline_kb(rows: list[list]) -> AttachmentButton:
    """Helper: построить inline-клавиатуру из рядов кнопок."""
    return AttachmentButton(
        type="inline_keyboard",
        payload=ButtonsPayload(buttons=rows),
    )


def menu_keyboard() -> AttachmentButton:
    return _inline_kb([
        [CallbackButton(text="✨ Собрать образ", payload="action:outfit")],
        [
            CallbackButton(text=WARDROBE_MENU_TEXT, payload="action:wardrobe"),
            CallbackButton(text="📸 Добавить вещь", payload="action:upload"),
        ],
        [
            CallbackButton(text="💎 Подписка", payload="action:subscribe"),
        ],
        [CallbackButton(text=INVITE_MENU_TEXT, payload="action:invite")],
    ])


def occasion_keyboard() -> AttachmentButton:
    return _inline_kb([
        [
            CallbackButton(text="🏢 Работа/офис", payload="occasion:work_office"),
            CallbackButton(text="💼 Собеседование", payload="occasion:interview"),
        ],
        [
            CallbackButton(text="💕 Свидание", payload="occasion:date"),
            CallbackButton(text="🎉 Вечеринка", payload="occasion:party"),
        ],
        [
            CallbackButton(text="🚶 Прогулка", payload="occasion:walk"),
            CallbackButton(text="🏃 Спорт", payload="occasion:sport_active"),
        ],
        [CallbackButton(text="🏠 Меню", payload="action:menu")],
    ])


def place_section_keyboard(prefix: str) -> AttachmentButton:
    """Разделы для «Куда положить?» и «Не туда». Только inline-кнопки."""
    from services.wardrobe_sections import PLACE_SECTIONS

    row: list = []
    rows: list = []
    for code, label in PLACE_SECTIONS:
        row.append(CallbackButton(text=label, payload=f"{prefix}:{code}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return _inline_kb(rows)


def misplace_keyboard(item_id: int) -> AttachmentButton:
    return _inline_kb([
        [CallbackButton(text="Не туда", payload=f"wmove:{item_id}")],
    ])


def season_keyboard() -> AttachmentButton:
    return _inline_kb([
        [CallbackButton(text="❄️ Зима", payload="season:winter")],
        [CallbackButton(text="🍂 Весна/осень", payload="season:demi")],
        [CallbackButton(text="☀️ Лето", payload="season:summer")],
        [CallbackButton(text="🏠 Меню", payload="action:menu")],
    ])


def outfit_reaction_keyboard() -> AttachmentButton:
    return _inline_kb([
        [
            CallbackButton(text="👍 Нравится", payload="outfit:like"),
            CallbackButton(text="🔄 Другой вариант", payload="outfit:reroll"),
        ],
        [
            CallbackButton(text="Чего не хватает", payload="outfit:gaps"),
        ],
        [
            CallbackButton(text="🏠 Меню", payload="action:menu"),
        ],
    ])


def gender_keyboard() -> AttachmentButton:
    return _inline_kb([
        [
            CallbackButton(text="Мужской", payload="gender:male"),
            CallbackButton(text="Женский", payload="gender:female"),
        ],
        [CallbackButton(text="Не указывать", payload="gender:unspecified")],
    ])


def back_to_menu_keyboard() -> AttachmentButton:
    return _inline_kb([
        [CallbackButton(text="🏠 Меню", payload="action:menu")],
    ])
