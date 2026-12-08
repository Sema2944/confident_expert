"""Контекст стилиста: пол, погода, гардероб, лайки и отказы.

Сбой одного источника оставляет поле пустым и не ломает подбор.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from config.settings import settings

logger = logging.getLogger(__name__)

# Подписи с кнопок occasion_keyboard (без эмодзи) и словарь поводов бота.
OCCASION_RU = {
    "work_office": "Работа/офис",
    "interview": "Собеседование",
    "date": "Свидание",
    "party": "Вечеринка",
    "walk": "Прогулка",
    "sport_active": "Спорт",
    "going_out": "Выход",
    "sport_travel": "Прогулка",
    "casual": "Повседневный",
}

_EMPTY = object()


@dataclass
class StylistContext:
    gender: str | None = None
    city: str | None = None
    occasion_code: str = ""
    occasion_ru: str = ""
    season: str = ""
    weather: dict | None = None
    wardrobe_lines: list[str] = field(default_factory=list)
    liked: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    recent: list[str] = field(default_factory=list)
    mode: str = "normal"
    # Внутреннее соответствие короткого номера и file_id. В промпт не кладётся.
    ref_to_file: dict[int, str] = field(default_factory=dict)
    file_to_ref: dict[str, int] = field(default_factory=dict)


def _clean(value: object) -> str:
    text = str(value or "").strip()
    if not text or text.lower() in {"unknown", "none", "null", "-"}:
        return ""
    return text


def _file_id(item: dict) -> str:
    for key in ("processed_file_id", "telegram_file_id"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def wardrobe_line(number: int, item: dict) -> str:
    """№ тип · цвет · узор · сезон · крой · фактура. Пустые и unknown пропускаем."""
    parts = [
        _clean(item.get("type")) or _clean(item.get("display_name")),
        _clean(item.get("primary_color")),
        _clean(item.get("pattern")),
        _clean(item.get("season")),
    ]
    cut = _clean(item.get("length")) or _clean(item.get("fit_volume"))
    if cut:
        parts.append(cut)
    texture = _clean(item.get("texture")) or _clean(item.get("material"))
    if texture:
        parts.append(texture)
    body = " · ".join(part for part in parts if part)
    return f"{number} {body}".strip()


def _describe_item(item: dict) -> str:
    parts = [_clean(item.get("type")) or _clean(item.get("display_name")), _clean(item.get("primary_color"))]
    return " · ".join(part for part in parts if part)


def _by_file(items: list[dict]) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for item in items:
        for key in ("telegram_file_id", "processed_file_id"):
            value = item.get(key)
            if isinstance(value, str) and value and value not in found:
                found[value] = item
    return found


def _descriptions(file_ids: list[str], items: list[dict], limit: int) -> list[str]:
    catalog = _by_file(items)
    lines: list[str] = []
    seen: set[str] = set()
    for file_id in file_ids:
        if not file_id or file_id in seen:
            continue
        seen.add(file_id)
        item = catalog.get(file_id)
        if not item:
            continue
        text = _describe_item(item)
        if not text or text in lines:
            continue
        lines.append(text)
        if len(lines) >= limit:
            break
    return lines


def _ordered_items(items: list[dict], candidates: list[dict] | None, limit: int) -> list[dict]:
    ordered: list[dict] = []
    seen: set[str] = set()

    def _take(item: dict) -> None:
        if len(ordered) >= limit:
            return
        token = _file_id(item) or (f"id:{item.get('id')}" if item.get("id") is not None else "")
        if token and token in seen:
            return
        if token:
            seen.add(token)
        ordered.append(item)

    for item in candidates or []:
        _take(item)
    rest = [item for item in items if (_file_id(item) or f"id:{item.get('id')}") not in seen]
    rest.sort(key=lambda item: (str(item.get("created_at") or ""), int(item.get("id") or 0)), reverse=True)
    for item in rest:
        _take(item)
    return ordered


async def _safe(label: str, awaitable):
    try:
        return await awaitable
    except Exception as exc:
        logger.warning("Stylist context %s failed: %s", label, type(exc).__name__)
        return None


async def build_stylist_context(
    user_id,
    occasion,
    season,
    items,
    viewer_gender=None,
    candidates=None,
    weather=_EMPTY,
    mode: str = "normal",
) -> StylistContext:
    """Собирает контекст. weather=_EMPTY значит «запросить снимок», None — погоды нет."""
    gender = viewer_gender if viewer_gender in ("male", "female") else None
    city = None
    liked: list[str] = []
    rejected: list[str] = []
    recent: list[str] = []
    snapshot = None if weather is _EMPTY else weather
    wardrobe = list(items or [])

    if user_id:
        if gender is None:
            from bot.storage import get_user_gender

            raw = await _safe("gender", get_user_gender(user_id))
            if raw in ("male", "female"):
                gender = raw
        from bot.storage import get_liked_items, get_recent_outfit_item_ids, get_rejected_items, get_user_location

        location = await _safe("location", get_user_location(user_id))
        if isinstance(location, tuple) and location:
            city = str(location[0] or "").strip() or None
        like_ids = await _safe("likes", get_liked_items(user_id))
        if isinstance(like_ids, list):
            liked = _descriptions(like_ids, wardrobe, 10)
        reject_ids = await _safe("rejects", get_rejected_items(user_id, limit=20))
        if isinstance(reject_ids, list):
            rejected = _descriptions(reject_ids, wardrobe, 10)
        recent_ids = await _safe("recent", get_recent_outfit_item_ids(user_id, days=3))
        if isinstance(recent_ids, set):
            recent = _descriptions(sorted(recent_ids), wardrobe, 12)
        if weather is _EMPTY:
            from services.weather_service import get_weather_snapshot

            loaded = await _safe("weather", get_weather_snapshot(user_id))
            snapshot = loaded if isinstance(loaded, dict) else None

    limit = max(1, int(settings.stylist_context_max_items or 60))
    chosen = _ordered_items(wardrobe, list(candidates or []), limit)
    lines: list[str] = []
    ref_to_file: dict[int, str] = {}
    file_to_ref: dict[str, int] = {}
    for index, item in enumerate(chosen, start=1):
        lines.append(wardrobe_line(index, item))
        file_id = _file_id(item)
        if file_id:
            ref_to_file[index] = file_id
            file_to_ref[file_id] = index

    code = str(occasion or "").strip()
    known_mode = mode if mode in {"normal", "safe", "bold", "warm", "formal"} else "normal"
    return StylistContext(
        gender=gender,
        city=city,
        occasion_code=code,
        occasion_ru=OCCASION_RU.get(code, code),
        season=str(season or ""),
        weather=snapshot if isinstance(snapshot, dict) else None,
        wardrobe_lines=lines,
        liked=liked,
        rejected=rejected,
        recent=recent,
        mode=known_mode,
        ref_to_file=ref_to_file,
        file_to_ref=file_to_ref,
    )
