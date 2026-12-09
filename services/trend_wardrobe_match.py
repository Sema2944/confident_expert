"""Подбор 1–2 вещей пользователя под уже готовый текст трендов. Без запроса к AI."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import re

from services.gender_fit import item_fits_viewer

CAPTION_LIMIT = 1024

# Слово в тексте → канонические цвета из COLORS_RU, уже без «ё».
_COLOR_WORDS: tuple[tuple[str, frozenset[str]], ...] = (
    ("темно-синий", frozenset({"темно-синий"})),
    ("темно синий", frozenset({"темно-синий"})),
    ("navy", frozenset({"темно-синий"})),
    ("шоколадный", frozenset({"коричневый"})),
    ("шоколадная", frozenset({"коричневый"})),
    ("шоколадное", frozenset({"коричневый"})),
    ("шоколад", frozenset({"коричневый"})),
    ("молочный", frozenset({"молочный", "белый"})),
    ("молочная", frozenset({"молочный", "белый"})),
    ("молочное", frozenset({"молочный", "белый"})),
    ("бордовый", frozenset({"бордовый"})),
    ("бордовая", frozenset({"бордовый"})),
    ("бордовое", frozenset({"бордовый"})),
    ("бордо", frozenset({"бордовый"})),
    ("burgundy", frozenset({"бордовый"})),
    ("бежевый", frozenset({"бежевый"})),
    ("бежевая", frozenset({"бежевый"})),
    ("оливковый", frozenset({"оливковый"})),
    ("оливковая", frozenset({"оливковый"})),
    ("коричневый", frozenset({"коричневый"})),
    ("коричневая", frozenset({"коричневый"})),
    ("фиолетовый", frozenset({"фиолетовый"})),
    ("фиолетовая", frozenset({"фиолетовый"})),
    ("бирюзовый", frozenset({"бирюзовый"})),
    ("бирюзовая", frozenset({"бирюзовый"})),
    ("оранжевый", frozenset({"оранжевый"})),
    ("оранжевая", frozenset({"оранжевый"})),
    ("мультиколор", frozenset({"мультиколор"})),
    ("голубой", frozenset({"голубой"})),
    ("голубая", frozenset({"голубой"})),
    ("розовый", frozenset({"розовый"})),
    ("розовая", frozenset({"розовый"})),
    ("зеленый", frozenset({"зеленый"})),
    ("зеленая", frozenset({"зеленый"})),
    ("желтый", frozenset({"желтый"})),
    ("желтая", frozenset({"желтый"})),
    ("красный", frozenset({"красный"})),
    ("красная", frozenset({"красный"})),
    ("черный", frozenset({"черный"})),
    ("черная", frozenset({"черный"})),
    ("белый", frozenset({"белый"})),
    ("белая", frozenset({"белый"})),
    ("белые", frozenset({"белый"})),
    ("серый", frozenset({"серый"})),
    ("серая", frozenset({"серый"})),
    ("синий", frozenset({"синий"})),
    ("синяя", frozenset({"синий"})),
    ("хаки", frozenset({"хаки"})),
)

# Фраза в дайджесте, признаки вещи, короткая подпись для совета.
_GARMENTS: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...] = (
    (("широкие брюки",), ("брюк",), "широкие брюки"),
    (("трикотаж",), ("трикотаж", "свитер", "кардиган"), "трикотаж"),
    (("свитер", "sweater"), ("свитер", "sweater", "кардиган"), "свитер"),
    (("кардиган",), ("кардиган",), "кардиган"),
    (("пальто", "coat"), ("пальто", "coat"), "пальто"),
    (("плать", "dress"), ("плать", "dress"), "платье"),
    (("юбк", "skirt"), ("юбк", "skirt"), "юбка"),
    (("джинс", "jeans"), ("джинс", "jeans"), "джинсы"),
    (("брюк", "trousers", "pants"), ("брюк", "trousers", "pants"), "брюки"),
    (("серьг",), ("серьг",), "серьги"),
    (("ремен",), ("ремен",), "ремень"),
    (("сумк", "bag"), ("сумк", "bag"), "сумка"),
    (("аксессуар",), ("аксессуар", "сумк", "серьг", "ремен"), "аксессуар"),
    (("рубаш", "shirt"), ("рубаш", "shirt"), "рубашка"),
    (("футбол",), ("футбол",), "футболка"),
    (("куртк", "jacket"), ("куртк", "jacket"), "куртка"),
    (("шарф",), ("шарф",), "шарф"),
    (("кроссов",), ("кроссов",), "кроссовки"),
    (("лофер",), ("лофер",), "лоферы"),
    (("ботин",), ("ботин",), "ботинки"),
)

_CATEGORY_HINTS = {
    "top": "свитер рубашка футболка трикотаж блузка худи",
    "bottom": "брюки джинсы юбка",
    "outerwear": "пальто куртка",
    "shoes": "обувь ботинки кроссовки лоферы",
    "accessory": "аксессуар сумка ремень серьги",
    "onepiece": "платье",
    "headwear": "шапка кепка шляпа",
}

_SEASON_CODES = {
    "лето": "summer",
    "summer": "summer",
    "зима": "winter",
    "winter": "winter",
    "демисезон": "demi",
    "деми": "demi",
    "весна/осень": "demi",
    "весна": "demi",
    "осень": "demi",
    "demi": "demi",
    "все сезоны": "all",
    "всесезонный": "all",
    "all": "all",
    "any": "all",
    "unknown": "all",
    "": "all",
}


@dataclass
class WardrobeTrendMatch:
    items: list[dict] = field(default_factory=list)
    suggestion: str = ""


def calendar_season(moment: datetime | None = None) -> str:
    """Те же месяцы, что у запаса погоды: без запроса прогноза."""
    month = (moment or datetime.now()).month
    if month in (12, 1, 2, 3):
        return "winter"
    if month in (4, 5, 9, 10, 11):
        return "demi"
    return "summer"


def match_wardrobe(
    items: list[dict] | None,
    digest: str,
    *,
    gender: str | None = None,
    season: str | None = None,
) -> WardrobeTrendMatch:
    folded = _fold(digest or "")
    trend_colors = _colors_in(folded)
    viewer = gender if gender in {"male", "female"} else None
    ranked: list[tuple[int, int, dict]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if not _season_ok(item, season):
            continue
        if not item_fits_viewer(item, viewer):
            continue
        score = 0
        if trend_colors and (_item_colors(item) & trend_colors):
            score += 4
        if _garment_hit(folded, _item_blob(item)):
            score += 4
        if score <= 0:
            continue
        ranked.append((score, _item_id(item), item))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    picked = [row[2] for row in ranked[:2]]
    if picked:
        return WardrobeTrendMatch(items=picked, suggestion="")
    return WardrobeTrendMatch(items=[], suggestion=suggest_addition(digest or ""))


def suggest_addition(digest: str) -> str:
    folded = _fold(digest)
    colors = _color_phrases(folded)
    garments: list[str] = []
    for needles, _item_needles, label in _GARMENTS:
        if not any(needle in folded for needle in needles):
            continue
        if any(label in chosen or chosen in label for chosen in garments):
            continue
        garments.append(label)
    tips: list[str] = []
    if colors and garments:
        first = garments[0]
        if " " in first:
            tips.append(first)
            if len(garments) > 1:
                second = garments[1]
                tips.append(second if " " in second else f"{colors[0]} {second}")
            else:
                tips.append(colors[0])
        else:
            tips.append(f"{colors[0]} {first}")
            if len(garments) > 1:
                tips.append(garments[1])
    elif len(garments) >= 2:
        tips.extend(garments[:2])
    elif garments:
        tips.append(garments[0])
    elif colors:
        tips.append(colors[0])
    if not tips:
        return (
            "В твоём гардеробе пока нет вещей в тренде. "
            "Добавь одну вещь спокойного цвета на этот сезон."
        )
    if len(tips) == 1:
        return f"В твоём гардеробе пока нет вещей в тренде. Попробуй добавить {tips[0]}."
    return (
        "В твоём гардеробе пока нет вещей в тренде. "
        f"Попробуй добавить {tips[0]} или {tips[1]}."
    )


_PLACEHOLDER_LABELS = {"", "unknown", "none", "null", "вещь", "n/a", "-"}


def _clean_piece(value: object) -> str:
    text = " ".join(str(value or "").split())
    return "" if text.lower() in _PLACEHOLDER_LABELS else text


def item_label(item: dict) -> str:
    """Название, иначе тип из анализа, иначе категория. «Вещь» только если больше не из чего."""
    name = _clean_piece(item.get("display_name"))
    if name:
        return name
    from bot.utils.translate import format_colored_item_name

    kind = _clean_piece(item.get("type"))
    fit = _clean_piece(item.get("fit_volume")).lower().replace("_", " ").replace("-", " ")
    folded = " ".join(kind.lower().replace("_", " ").replace("-", " ").split())
    wide = fit in {"relaxed", "oversized", "wide", "wide leg"}
    if folded in {"pants", "trousers", "брюки"} and wide:
        return "Широкие брюки"
    if kind:
        label = format_colored_item_name(item.get("primary_color"), kind)
        if label and label.lower() not in _PLACEHOLDER_LABELS:
            return label
    from config.categories import CATEGORY_NAME_RU, normalize_category

    category = normalize_category(str(item.get("category") or "")) or ""
    if category == "bottom" and wide:
        return "Широкие брюки"
    named = CATEGORY_NAME_RU.get(category, "")
    if named:
        return named
    return "Вещь"


def wardrobe_block(match: WardrobeTrendMatch) -> str:
    if match.items:
        names = []
        for item in match.items[:2]:
            label = item_label(item)
            if len(label) > 80:
                label = label[:79].rstrip() + "…"
            names.append(label)
        return "Что из твоего гардероба уже в тренде: " + " и ".join(names) + "."
    return match.suggestion


def build_trends_caption(
    lines: list[str],
    match: WardrobeTrendMatch,
    materials: str | None = None,
) -> str:
    head = "\n".join(lines).strip()
    block = wardrobe_block(match).strip()
    source = (materials or "").strip()
    parts = [part for part in (head, block, source) if part]
    text = "\n\n".join(parts)
    if len(text) <= CAPTION_LIMIT:
        return text
    reserved = head if not source else f"{head}\n\n{source}"
    if len(reserved) > CAPTION_LIMIT:
        return reserved[: CAPTION_LIMIT - 1].rstrip() + "…"
    room = CAPTION_LIMIT - len(reserved) - 2
    trimmed = block[:room].rstrip()
    if source:
        return f"{head}\n\n{trimmed}\n\n{source}"
    return f"{head}\n\n{trimmed}"


def _item_id(item: dict) -> int:
    try:
        return int(item.get("id") or 0)
    except (TypeError, ValueError):
        return 0


def _fold(value: str) -> str:
    return value.lower().replace("ё", "е")


def _colors_in(folded: str) -> set[str]:
    found: set[str] = set()
    occupied = [False] * len(folded)
    words = sorted(_COLOR_WORDS, key=lambda row: len(row[0]), reverse=True)
    for needle, canonical in words:
        start = 0
        while True:
            index = folded.find(needle, start)
            if index < 0:
                break
            end = index + len(needle)
            if not any(occupied[index:end]) and _edged(folded, index, end):
                found.update(canonical)
                for pos in range(index, end):
                    occupied[pos] = True
            start = index + 1
    return found


def _color_phrases(folded: str) -> list[str]:
    found: list[str] = []
    occupied = [False] * len(folded)
    words = sorted(_COLOR_WORDS, key=lambda row: len(row[0]), reverse=True)
    hits: list[tuple[int, str]] = []
    for needle, _canonical in words:
        start = 0
        while True:
            index = folded.find(needle, start)
            if index < 0:
                break
            end = index + len(needle)
            if not any(occupied[index:end]) and _edged(folded, index, end):
                hits.append((index, needle))
                for pos in range(index, end):
                    occupied[pos] = True
            start = index + 1
    for _index, needle in sorted(hits):
        if needle not in found:
            found.append(needle)
    return found


def _edged(text: str, start: int, end: int) -> bool:
    if start > 0 and _is_word(text[start - 1]):
        return False
    if end < len(text) and _is_word(text[end]):
        return False
    return True


def _is_word(char: str) -> bool:
    return bool(re.match(r"[0-9a-zа-я-]", char))


def _item_colors(item: dict) -> set[str]:
    found: set[str] = set()
    for key in ("primary_color", "secondary_color"):
        found.update(_colors_in(_fold(str(item.get(key) or ""))))
    return found


def _item_blob(item: dict) -> str:
    parts = [
        str(item.get(key) or "")
        for key in ("display_name", "type", "material", "pattern")
    ]
    blob = _fold(" ".join(parts))
    named = any(
        needle in blob
        for _digest_needles, item_needles, _label in _GARMENTS
        for needle in item_needles
    )
    if named:
        return blob
    category = str(item.get("category") or "").strip().lower()
    return f"{blob} {_CATEGORY_HINTS.get(category, '')}".strip()


def _garment_hit(digest_folded: str, item_blob: str) -> bool:
    for needles, item_needles, _label in _GARMENTS:
        if not any(needle in digest_folded for needle in needles):
            continue
        if any(needle in item_blob for needle in item_needles):
            return True
    return False


def _season_ok(item: dict, current: str | None) -> bool:
    if not current or current == "all":
        return True
    raw = _fold(str(item.get("season") or "").strip())
    code = _SEASON_CODES.get(raw, raw)
    if code in {"", "all", "unknown"}:
        return True
    return code == current
