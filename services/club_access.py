"""Ссылка в закрытый клуб после оплаты. Одна точка входа для вебхука, сверки и кнопок.

Платформа берётся из payment_records.platform (NULL — Telegram). Один payment_id — одна
выдача: строка club_invites создаётся до обращения к Telegram/MAX. Сами ссылки нигде
не хранятся и не пишутся в лог: только payment_id и user_id.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from bot.storage import (
    PLATFORM_MAX,
    PLATFORM_TELEGRAM,
    claim_club_invite,
    count_manual_club_invites,
    get_latest_succeeded_payment,
    get_payment_record,
    get_user_profile,
    list_club_invite_events,
    normalize_platform,
    record_club_removal,
    set_club_invite_status,
)
from config.settings import settings
from services.admin_notify_service import AdminNotifyService

logger = logging.getLogger(__name__)

LINK_TTL = timedelta(hours=24)
MANUAL_LINKS_PER_DAY = 3
LATER_TEXT = "Доступ включён, ссылку в клуб пришлём в ближайшее время."
_TG_LINK_TEXT = (
    "🔑 Ссылка в закрытый клуб «Шкаф работает».\n"
    "Она личная и одноразовая, действует 24 часа."
)
_MAX_LINK_TEXT = (
    "🔑 Ссылка в закрытый чат клуба «Шкаф работает».\n"
    "Пожалуйста, не пересылай её: клуб только для участников."
)
JOIN_BUTTON_TEXT = "Войти в клуб"


def _tg_bot(tg_bot):
    return tg_bot or AdminNotifyService.registered_bot()


def _chat_id(raw: str | None) -> int | None:
    try:
        return int(str(raw).strip()) if raw else None
    except (TypeError, ValueError):
        return None


async def send_to_user(user_id: int, platform: str, text: str, *, tg_bot=None, tg_markup=None) -> bool:
    """Сообщение туда, где человек платил. Ошибка отправки наружу не вылетает."""
    if normalize_platform(platform) == PLATFORM_MAX:
        from bot_max.notify import send_max_message

        return await send_max_message(user_id, text)
    bot = _tg_bot(tg_bot)
    if bot is None:
        logger.warning("Telegram bot is not registered; message to user %s skipped", user_id)
        return False
    try:
        await bot.send_message(user_id, text, reply_markup=tg_markup)
        return True
    except Exception as exc:
        logger.warning("Telegram send to user %s failed: %s", user_id, type(exc).__name__)
        return False


async def _issue_telegram(tg_bot, user_id: int, key: str) -> str | None:
    """None — ссылка отправлена, иначе причина отказа."""
    chat_id = _chat_id(settings.club_tg_chat_id)
    if chat_id is None:
        return "CLUB_TG_CHAT_ID пуст"
    bot = _tg_bot(tg_bot)
    if bot is None:
        return "Telegram-бот не запущен"
    try:
        invite = await bot.create_chat_invite_link(
            chat_id=chat_id,
            name=f"pay-{key[:8]}",
            member_limit=1,
            expire_date=datetime.now(timezone.utc) + LINK_TTL,
        )
    except Exception as exc:
        return f"Telegram: {type(exc).__name__}"
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=JOIN_BUTTON_TEXT, url=invite.invite_link),
    ]])
    try:
        await bot.send_message(user_id, _TG_LINK_TEXT, reply_markup=markup)
    except Exception as exc:
        return f"Telegram send: {type(exc).__name__}"
    return None


async def _issue_max(user_id: int) -> str | None:
    url = settings.club_max_invite_url
    if not url:
        return "CLUB_MAX_INVITE_URL пуст"
    from bot_max.keyboards import _inline_kb
    from bot_max.notify import get_max_bot, send_max_message
    from maxapi.types import LinkButton

    if get_max_bot() is None:
        return "MAX-бот не запущен"
    sent = await send_max_message(
        user_id,
        _MAX_LINK_TEXT,
        attachments=[_inline_kb([[LinkButton(text=JOIN_BUTTON_TEXT, url=url)]])],
    )
    return None if sent else "MAX: сообщение не отправлено"


async def _issue(key: str, user_id: int, platform: str, *, tg_bot, ok_status: str) -> str:
    if platform == PLATFORM_MAX:
        reason = await _issue_max(user_id)
    else:
        reason = await _issue_telegram(tg_bot, user_id, key)
    if reason is None:
        await set_club_invite_status(key, ok_status)
        logger.info("Club link issued payment_id=%s user_id=%s platform=%s", key, user_id, platform)
        return "issued"
    await set_club_invite_status(key, "failed")
    logger.warning("Club link failed payment_id=%s user_id=%s platform=%s", key, user_id, platform)
    await send_to_user(user_id, platform, LATER_TEXT, tg_bot=tg_bot)
    await AdminNotifyService.notify(
        _tg_bot(tg_bot),
        f"⚠️ Не удалось выдать ссылку в клуб: user_id {user_id}, payment_id {key}, причина: {reason}",
    )
    return "failed"


async def deliver_club_access(payment_id: str | None, *, tg_bot=None) -> str:
    """Выдать ссылку по подтверждённому платежу. Никогда не бросает исключение.

    Возвращает disabled / skipped / trial / duplicate / issued / failed / error.
    """
    if not settings.club_access_enabled or not payment_id:
        return "disabled"
    try:
        record = await get_payment_record(str(payment_id))
        if not record or record.get("status") != "succeeded":
            return "skipped"
        if record.get("kind") == "trial" and not settings.club_link_for_trial:
            return "trial"
        user_id = int(record["user_id"])
        platform = normalize_platform(record.get("platform"))
        if not await claim_club_invite(str(payment_id), user_id, platform):
            return "duplicate"
        return await _issue(str(payment_id), user_id, platform, tg_bot=tg_bot, ok_status="issued")
    except Exception:
        logger.exception("Club access delivery crashed payment_id=%s", payment_id)
        return "error"


async def deliver_manual_club_link(user_id: int, platform: str, *, tg_bot=None) -> str:
    """Кнопка «🔑 Ссылка в клуб»: активный участник, не больше 3 новых ссылок в сутки.

    Возвращает disabled / inactive / trial / limit / issued / failed / error.
    """
    if not settings.club_access_enabled:
        return "disabled"
    from services.subscription_service import subscription_is_active

    platform = normalize_platform(platform)
    try:
        profile = await get_user_profile(user_id)
        if not profile or not subscription_is_active(profile):
            return "inactive"
        latest = await get_latest_succeeded_payment(user_id)
        if latest and latest.get("kind") == "trial" and not settings.club_link_for_trial:
            return "trial"
        since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        if await count_manual_club_invites(user_id, platform, since) >= MANUAL_LINKS_PER_DAY:
            return "limit"
        base = str(latest["payment_id"]) if latest else f"user-{platform}-{user_id}"
        number = await count_manual_club_invites(user_id, platform)
        for _ in range(5):
            number += 1
            key = f"{base}#{number}"
            if await claim_club_invite(key, user_id, platform):
                return await _issue(key, user_id, platform, tg_bot=tg_bot, ok_status="manual")
        return "error"
    except Exception:
        logger.exception("Manual club link crashed user_id=%s", user_id)
        return "error"


def manual_link_reply(status: str) -> str | None:
    """Ответ на кнопку, если ссылка не отправлена отдельным сообщением."""
    return {
        "disabled": "Ссылки в клуб пока не выдаются.",
        "inactive": "Ссылка в клуб доступна участникам с активным доступом.",
        "trial": "Ссылка в закрытый клуб открывается после оплаты клуба.",
        "limit": "Новые ссылки — не больше трёх в сутки. Попробуй завтра.",
        "error": "Не получилось, попробуй ещё раз через минуту",
    }.get(status)


async def send_payment_confirmation(tg_bot, result: dict, text: str, tg_markup=None) -> bool:
    """Подтверждение оплаты в ту платформу, где был платёж."""
    platform = normalize_platform(result.get("platform"))
    return await send_to_user(
        int(result["user_id"]),
        platform,
        text,
        tg_bot=tg_bot,
        tg_markup=tg_markup if platform == PLATFORM_TELEGRAM else None,
    )


def _expired_candidates(events: list[dict]) -> list[tuple[int, str]]:
    """Кому бот выдавал ссылку и кого ещё не удалял после последней выдачи."""
    last_given: dict[tuple[int, str], str] = {}
    last_removed: dict[tuple[int, str], str] = {}
    for row in events:
        key = (int(row["user_id"]), normalize_platform(row.get("platform")))
        stamp = str(row.get("issued_at") or "")
        target = last_removed if row.get("status") == "removed" else last_given
        if stamp > target.get(key, ""):
            target[key] = stamp
    return sorted(
        key for key, given in last_given.items()
        if last_removed.get(key, "") < given
    )


async def _remove_member(tg_bot, user_id: int, platform: str) -> bool:
    if platform == PLATFORM_MAX:
        from bot_max.notify import get_max_bot

        chat_id = _chat_id(settings.club_max_chat_id)
        bot = get_max_bot()
        if chat_id is None or bot is None:
            return False
        try:
            await bot.kick_chat_member(chat_id=chat_id, user_id=user_id)
            return True
        except Exception as exc:
            logger.warning("MAX kick user %s failed: %s", user_id, type(exc).__name__)
            return False
    chat_id = _chat_id(settings.club_tg_chat_id)
    bot = _tg_bot(tg_bot)
    if chat_id is None or bot is None:
        return False
    try:
        await bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
        await bot.unban_chat_member(chat_id=chat_id, user_id=user_id, only_if_banned=True)
        return True
    except Exception as exc:
        logger.warning("Telegram remove user %s failed: %s", user_id, type(exc).__name__)
        return False


async def review_expired_members(tg_bot=None, now: datetime | None = None) -> dict:
    """Раз в сутки. CLUB_AUTOKICK_ENABLED=false — только список админу, никого не удаляем."""
    from services.subscription_service import subscription_is_active

    expired: list[tuple[int, str]] = []
    for user_id, platform in _expired_candidates(await list_club_invite_events()):
        if settings.admin_id and user_id == settings.admin_id:
            continue
        profile = await get_user_profile(user_id)
        if not profile or subscription_is_active(profile, now):
            continue
        expired.append((user_id, platform))

    removed: list[tuple[int, str]] = []
    failed: list[tuple[int, str]] = []
    if expired and settings.club_autokick_enabled:
        for user_id, platform in expired:
            if await _remove_member(tg_bot, user_id, platform):
                await record_club_removal(user_id, platform)
                removed.append((user_id, platform))
            else:
                failed.append((user_id, platform))

    def _line(rows: list[tuple[int, str]]) -> str:
        return ", ".join(f"{user_id} ({platform})" for user_id, platform in rows) or "—"

    if expired:
        if settings.club_autokick_enabled:
            text = (
                "🚪 <b>Клуб: срок закончился</b>\n"
                f"Удалены: {_line(removed)}\n"
                f"Не удалось удалить: {_line(failed)}"
            )
        else:
            text = (
                "🚪 <b>Клуб: срок закончился, ссылку получали</b>\n"
                f"user_id: {_line(expired)}\n"
                "Автоудаление выключено (CLUB_AUTOKICK_ENABLED=false): решите вручную."
            )
        await AdminNotifyService.notify(_tg_bot(tg_bot), text)
    return {"expired": expired, "removed": removed, "failed": failed}
