"""MAX: /start, меню, навигация."""

import logging

from maxapi import Router, F
from maxapi.context import MemoryContext
from maxapi.types import BotStarted, MessageCreated, MessageCallback, Command

from bot.storage import get_items, get_user_location
from bot.utils.messages import START_MESSAGE, HELP_MESSAGE
from bot_max.keyboards import menu_keyboard, back_to_menu_keyboard
from bot_max.states import MaxStates
from services.wardrobe_analysis_service import analyze_wardrobe_gaps

logger = logging.getLogger(__name__)

router = Router()


async def _start_user(user_id: int, raw_payload: str | None) -> None:
    """Профиль и первое касание. Ошибка атрибуции не ломает /start."""
    from bot.storage import PLATFORM_MAX, user_profile_exists
    from services.funnel_service import record_first_touch
    from services.subscription_service import get_or_create_user

    is_new_user = not await user_profile_exists(user_id)
    await get_or_create_user(user_id)
    try:
        await record_first_touch(user_id, PLATFORM_MAX, raw_payload, is_new_user=is_new_user)
    except Exception:
        logger.exception("MAX attribution failed for user %s", user_id)


@router.bot_started()
async def on_bot_started(event: BotStarted, context: MemoryContext):
    """Пользователь нажал «Начать» (аналог /start). payload — метка из ссылки ?start=."""
    logger.info("MAX bot_started from user %s, chat %s", event.user.user_id, event.chat_id)
    user_id = event.user.user_id
    await _start_user(user_id, getattr(event, "payload", None))

    items = await get_items(user_id)
    if not items:
        text = f"{START_MESSAGE}\n\nОтправь фото первой вещи — я добавлю её в гардероб."
    else:
        gaps = analyze_wardrobe_gaps(items)
        text = f"{START_MESSAGE}\n\n{gaps}" if gaps else START_MESSAGE

    await context.set_state(MaxStates.menu)
    await event.bot.send_message(
        chat_id=event.chat_id,
        text=text,
        attachments=[menu_keyboard()],
    )


@router.message_created(Command("start"))
async def cmd_start(event: MessageCreated, context: MemoryContext):
    if not event.message.sender:
        logger.warning("MAX /start: message without sender")
        return
    logger.info("MAX /start from user %s", event.message.sender.user_id)
    user_id = event.message.sender.user_id
    from services.funnel_service import start_args_from_text
    body = event.message.body
    await _start_user(user_id, start_args_from_text(body.text if body else None))

    items = await get_items(user_id)
    if not items:
        text = f"{START_MESSAGE}\n\nОтправь фото первой вещи — я добавлю её в гардероб."
    else:
        gaps = analyze_wardrobe_gaps(items)
        text = f"{START_MESSAGE}\n\n{gaps}" if gaps else START_MESSAGE

    await context.set_state(MaxStates.menu)
    await event.message.answer(text, attachments=[menu_keyboard()])


@router.message_created(Command("help"))
async def cmd_help(event: MessageCreated):
    await event.message.answer(HELP_MESSAGE)


@router.message_created(Command("gender"))
async def cmd_gender(event: MessageCreated):
    from bot.routers.outfits import gender_change_text
    from bot_max.keyboards import gender_keyboard

    sender = event.message.sender if event.message else None
    user_id = sender.user_id if sender else 0
    if event.message:
        await event.message.answer(
            await gender_change_text(user_id),
            attachments=[gender_keyboard()],
        )


@router.message_created(Command("menu"))
async def cmd_menu(event: MessageCreated, context: MemoryContext):
    await context.set_state(MaxStates.menu)
    await event.message.answer("Меню:", attachments=[menu_keyboard()])


@router.message_callback(F.callback.payload == "action:menu")
async def cb_menu(event: MessageCallback, context: MemoryContext):
    await event.answer()
    await context.set_state(MaxStates.menu)
    chat_id = event.message.recipient.chat_id if event.message else None
    if chat_id:
        await event.bot.send_message(
            chat_id=chat_id,
            text="Меню:",
            attachments=[menu_keyboard()],
        )


async def _send_invite(bot, chat_id: int, user_id: int) -> None:
    from bot.storage import PLATFORM_MAX
    from services.funnel_service import invite_screen

    text, _link = await invite_screen(user_id, PLATFORM_MAX)
    await bot.send_message(chat_id=chat_id, text=text, attachments=[back_to_menu_keyboard()])


@router.message_created(Command("invite"))
async def cmd_invite(event: MessageCreated, context: MemoryContext):
    if not event.message.sender:
        return
    from bot.storage import PLATFORM_MAX
    from services.funnel_service import invite_screen

    text, _link = await invite_screen(event.message.sender.user_id, PLATFORM_MAX)
    await event.message.answer(text, attachments=[back_to_menu_keyboard()])


@router.message_callback(F.callback.payload == "action:invite")
async def cb_invite(event: MessageCallback, context: MemoryContext):
    await event.answer()
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    await _send_invite(event.bot, chat_id, event.callback.user.user_id)


@router.message_created()
async def on_any_message(event: MessageCreated, context: MemoryContext):
    """Catch-all: любое текстовое сообщение без команды → показать меню."""
    if not event.message.sender:
        logger.warning("MAX message_created: no sender, skip")
        return
    body = event.message.body
    text = body.text if body else None
    user_id = event.message.sender.user_id
    logger.info("MAX got message: %r from user %s", text, user_id)
    await context.set_state(MaxStates.menu)
    await event.message.answer(
        "Выбери действие в меню 👇",
        attachments=[menu_keyboard()],
    )
