"""Похожие вещи одного пользователя: тип, цвет или то же имя в другом роде."""

from __future__ import annotations

from config.categories import normalize_category
from bot.utils.translate import (
    _NOUN_LEMMA,
    _fold_item_type,
    _known_color_forms,
    translate_color,
    translate_item_type,
)


def _color_key(value: str | None) -> str:
    shown = translate_color(value or "")
    if not shown:
        return ""
    return _known_color_forms().get(shown.lower(), shown.lower())


def _type_key(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw or raw.lower() == "unknown":
        return ""
    translated = translate_item_type(raw)
    folded = _fold_item_type(translated or raw)
    return _NOUN_LEMMA.get(folded, folded)


def _name_key(name: str | None) -> str:
    parts = []
    for word in _fold_item_type(name or "").split():
        color = _color_key(word)
        if color and color != word:
            parts.append(color)
            continue
        known = _known_color_forms()
        if word in known:
            parts.append(known[word])
            continue
        parts.append(_NOUN_LEMMA.get(word, word))
    return " ".join(parts)


def find_similar_item(existing: list[dict], candidate: dict) -> dict | None:
    """Вторая такая же вещь: другая запись, тот же тип и цвет или то же имя."""
    candidate_id = candidate.get("id")
    candidate_name = _name_key(str(candidate.get("display_name") or ""))
    candidate_type = _type_key(str(candidate.get("type") or candidate.get("display_name") or ""))
    candidate_color = _color_key(str(candidate.get("primary_color") or ""))
    candidate_category = normalize_category(str(candidate.get("category") or ""))
    for item in existing:
        if candidate_id is not None and item.get("id") == candidate_id:
            continue
        item_name = _name_key(str(item.get("display_name") or ""))
        if candidate_name and item_name and candidate_name == item_name:
            return item
        item_category = normalize_category(str(item.get("category") or ""))
        if not candidate_category or candidate_category != item_category:
            continue
        item_type = _type_key(str(item.get("type") or item.get("display_name") or ""))
        item_color = _color_key(str(item.get("primary_color") or ""))
        if candidate_type and candidate_type == item_type and candidate_color and candidate_color == item_color:
            return item
    return None
