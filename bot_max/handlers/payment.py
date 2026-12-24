"""MAX: подписка клуба.

create_payment в SDK ЮKassa синхронный. Здесь вызывается async start_checkout,
который внутри зовёт create_payment без await.
"""

import logging

from maxapi import Router, F
from maxapi.context import MemoryContext
from maxapi.types import CallbackButton, MessageCallback, LinkButton

from bot_max.keyboards import _inline_kb, menu_keyboard
from config.settings import settings
from services.payment_service import (
    check_latest_user_payment,
    is_yookassa_configured,
    payment_check_text,
    start_checkout,
)
from services.subscription_service import describe_offer, get_or_create_user

logger = logging.getLogger(__name__)

router = Router()

_PLATFORM = "max"


def _account_rows(*, active: bool) -> list[list]:
    rows = [[CallbackButton(text="👭 Пригласить подругу", payload="action:invite")]]
    if active and settings.club_access_enabled:
        rows.append([CallbackButton(text="🔑 Ссылка в клуб", payload="action:club_link")])
    return rows


def account_keyboard(*, active: bool):
    return _inline_kb([*_account_rows(active=active), [CallbackButton(text="🏠 Меню", payload="action:menu")]])


@router.message_callback(F.callback.payload == "action:subscribe")
async def cb_subscribe(event: MessageCallback, context: MemoryContext):
    await event.answer()
    user_id = event.callback.user.user_id
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return

    await get_or_create_user(user_id)
    offer = await describe_offer(user_id)
    if offer["active"]:
        await event.bot.send_message(
            chat_id=chat_id,
            text=offer["screen_text"],
            attachments=[account_keyboard(active=True)],
        )
        return

    if not is_yookassa_configured():
        await event.bot.send_message(
            chat_id=chat_id,
            text=f"{offer['screen_text']}\n\nОплата скоро будет доступна.",
            attachments=[account_keyboard(active=False)],
        )
        return

    links = []
    if offer["trial_available"]:
        trial = await start_checkout(user_id, "trial", platform=_PLATFORM)
        if trial:
            links.append(LinkButton(
                text=f"💳 {settings.trial_days} дня за {settings.trial_price_rub} ₽",
                url=trial["confirmation_url"],
            ))
    monthly = await start_checkout(user_id, "monthly", platform=_PLATFORM)
    if monthly:
        links.append(LinkButton(
            text=f"💳 Клуб — {offer['quote'].amount_rub} ₽",
            url=monthly["confirmation_url"],
        ))
        logger.info("MAX payment created for user %s: %s", user_id, monthly["payment_id"])

    if not links:
        await event.bot.send_message(
            chat_id=chat_id,
            text="Не удалось создать платёж. Попробуй позже.",
            attachments=[menu_keyboard()],
        )
        return

    rows = [[button] for button in links]
    rows.append([CallbackButton(text="Я оплатил", payload="action:paid")])
    rows.extend(_account_rows(active=False))
    await event.bot.send_message(
        chat_id=chat_id,
        text=f"{offer['screen_text']}\n\nПосле оплаты клуб включится автоматически.",
        attachments=[_inline_kb(rows)],
    )


@router.message_callback(F.callback.payload == "action:paid")
async def cb_paid(event: MessageCallback, context: MemoryContext):
    await event.answer()
    user_id = event.callback.user.user_id
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    result = await check_latest_user_payment(user_id, source="max_button")
    await event.bot.send_message(
        chat_id=chat_id,
        text=payment_check_text(result["outcome"], result.get("days")),
        attachments=[menu_keyboard()],
    )
    if result["outcome"] in {"activated", "already_active"}:
        from services.club_access import deliver_club_access

        await deliver_club_access(result.get("payment_id"))


@router.message_callback(F.callback.payload == "action:club_link")
async def cb_club_link(event: MessageCallback, context: MemoryContext):
    await event.answer()
    user_id = event.callback.user.user_id
    chat_id = event.message.recipient.chat_id if event.message else None
    if not chat_id:
        return
    from services.club_access import deliver_manual_club_link, manual_link_reply

    reply = manual_link_reply(await deliver_manual_club_link(user_id, _PLATFORM))
    if reply:
        await event.bot.send_message(chat_id=chat_id, text=reply, attachments=[menu_keyboard()])
