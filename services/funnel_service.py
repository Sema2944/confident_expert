"""Метка источника из /start и реферальная ссылка «пригласи подругу».

Ссылки: https://t.me/<BOT_USERNAME>?start=<payload> и https://max.ru/<MAX_BOT_USERNAME>?start=<payload>.
payload: ^[a-z0-9_-]{1,64}$ (регистр приводится к нижнему). ref_<код> — приглашение.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from bot.storage import (
    PLATFORM_MAX,
    find_referral_owner,
    get_or_create_referral_code,
    get_referral_stats,
    normalize_platform,
    save_attribution,
)
from config.settings import settings

logger = logging.getLogger(__name__)

_PAYLOAD_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
REFERRAL_PREFIX = "ref_"
SOURCE_DIRECT = "direct"
SOURCE_UNKNOWN = "unknown"
SOURCE_REFERRAL = "referral"


@dataclass(frozen=True)
class StartPayload:
    source: str
    payload: str | None
    referral_code: str | None = None


def parse_start_payload(raw: str | None) -> StartPayload:
    """Пусто — direct. Не подошло под формат — unknown. Ошибкой это не считается."""
    if raw is None or not str(raw).strip():
        return StartPayload(SOURCE_DIRECT, None)
    value = str(raw).strip().lower()
    if not _PAYLOAD_RE.fullmatch(value):
        return StartPayload(SOURCE_UNKNOWN, None)
    if value.startswith(REFERRAL_PREFIX):
        code = value[len(REFERRAL_PREFIX):]
        if not code:
            return StartPayload(SOURCE_UNKNOWN, None)
        return StartPayload(SOURCE_REFERRAL, value, code)
    return StartPayload(value, value)


def start_args_from_text(text: str | None) -> str | None:
    """MAX: «/start vk_group» → «vk_group»."""
    parts = (text or "").strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[0].lower().startswith("/start"):
        return None
    return parts[1].strip() or None


async def record_first_touch(
    user_id: int,
    platform: str,
    raw_payload: str | None,
    *,
    is_new_user: bool,
) -> dict:
    """Пишет источник только новому пользователю и только один раз на (user_id, platform)."""
    platform = normalize_platform(platform)
    parsed = parse_start_payload(raw_payload)
    if not is_new_user:
        return {"created": False, "source": parsed.source, "referrer_user_id": None}

    source, payload, referrer = parsed.source, parsed.payload, None
    if parsed.referral_code:
        owner = await find_referral_owner(parsed.referral_code)
        same_platform = owner and normalize_platform(owner.get("platform")) == platform
        if owner and same_platform and int(owner["user_id"]) != int(user_id):
            referrer = int(owner["user_id"])
        else:
            source, payload = SOURCE_UNKNOWN, None

    created = await save_attribution(user_id, platform, source, payload, referrer)
    if created:
        logger.info("Attribution user_id=%s platform=%s source=%s", user_id, platform, source)
    return {"created": created, "source": source, "referrer_user_id": referrer}


def max_bot_username() -> str | None:
    if settings.max_bot_username:
        return settings.max_bot_username
    from bot_max.notify import get_max_username

    return get_max_username()


def start_link(platform: str, payload: str) -> str | None:
    if normalize_platform(platform) == PLATFORM_MAX:
        name = max_bot_username()
        return f"https://max.ru/{name}?start={payload}" if name else None
    return f"https://t.me/{settings.bot_username}?start={payload}"


def referral_reward_days() -> int:
    """Награда за оплатившую подругу. Пока нигде не вызывается: решение владельца."""
    return max(0, int(settings.referral_bonus_days or 0))


async def invite_screen(user_id: int, platform: str) -> tuple[str, str | None]:
    """Текст «Пригласить подругу» и ссылка. Только числа, без данных приглашённых."""
    platform = normalize_platform(platform)
    code = await get_or_create_referral_code(user_id, platform)
    link = start_link(platform, f"{REFERRAL_PREFIX}{code}")
    stats = await get_referral_stats(user_id, platform)
    counts = (
        f"Пришло по твоей ссылке: {stats['invited']}\n"
        f"Из них оплатили клуб: {stats['paid']}"
    )
    if not link:
        return (
            "👭 Пригласить подругу\n\n"
            "Ссылка для MAX появится чуть позже.\n\n"
            f"{counts}",
            None,
        )
    return (
        "👭 Пригласить подругу\n\n"
        "Отправь подруге эту ссылку — бот откроется сразу у неё:\n"
        f"{link}\n\n"
        f"{counts}",
        link,
    )
