import logging

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards import menu_keyboard
from bot.states import BotStates
from bot.storage import add_feedback

router = Router()


@router.message(Command("feedback", ignore_mention=True), StateFilter("*"))
@router.message(F.text.in_({"📝 Обратная связь", "💬 Обратная связь"}))
async def start_feedback(message: Message, state: FSMContext) -> None:
    await state.set_state(BotStates.feedback_waiting_text)
    await message.answer(
        "Напишите, что улучшить в боте или какие функции добавить. "
        "Можно одним сообщением в свободной форме.",
    )


@router.message(BotStates.feedback_waiting_text, F.text)
async def save_feedback(message: Message, state: FSMContext) -> None:
    from bot.routers.menu import leave_navigation_text
    if await leave_navigation_text(message, state):
        return
    if not message.text or not message.text.strip():
        await message.answer("Нужен текст. Напишите отзыв одним сообщением.")
        return

    await add_feedback(
        user_id=message.from_user.id,
        text=message.text,
        contact=message.from_user.username,
    )
    await state.set_state(BotStates.menu)
    await message.answer(
        "Спасибо! Отзыв сохранён. Это помогает готовить масштабирование и улучшать качество.",
        reply_markup=menu_keyboard(),
    )


@router.callback_query()
async def unhandled_callback_query(callback: CallbackQuery) -> None:
    from bot.navigation import MENU_UPDATED_TEXT
    callback_data = callback.data or "<empty>"
    logging.warning("Unhandled callback_query: user_id=%s data=%s", callback.from_user.id, callback_data)
    try:
        await callback.answer(MENU_UPDATED_TEXT, show_alert=False)
    except Exception:
        pass
    if callback.message:
        await callback.message.answer(MENU_UPDATED_TEXT, reply_markup=menu_keyboard())
