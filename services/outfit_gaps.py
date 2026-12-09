"""Что добавить к образу: до 3 конкретных вещей. Без нового запроса к ИИ."""

from __future__ import annotations

import re

_MAX_ITEMS = 3

_GENERIC_TITLES = {"аксессуар", "верх", "низ", "обувь"}

_COLOR_FAMILIES = {
    "olive": "olive",
    "оливковый": "olive",
    "оливковая": "olive",
    "оливковое": "olive",
    "blue": "blue",
    "синий": "blue",
    "синяя": "blue",
    "синие": "blue",
    "brown": "brown",
    "коричневый": "brown",
    "коричневая": "brown",
    "коричневые": "brown",
    "camel": "camel",
    "кэмел": "camel",
    "кемел": "camel",
    "beige": "beige",
    "бежевый": "beige",
    "бежевая": "beige",
    "navy": "navy",
    "темно-синий": "navy",
    "тёмно-синий": "navy",
    "khaki": "khaki",
    "хаки": "khaki",
    "black": "black",
    "черный": "black",
    "чёрный": "black",
    "white": "white",
    "белый": "white",
    "белая": "white",
    "gray": "gray",
    "grey": "gray",
    "серый": "gray",
    "серая": "gray",
    "cream": "cream",
    "молочный": "cream",
    "молочная": "cream",
    "green": "green",
    "зеленый": "green",
    "зелёный": "green",
    "burgundy": "burgundy",
    "бордовый": "burgundy",
    "red": "red",
    "красный": "red",
}

_GROUPS = (
    {"olive", "khaki", "green", "brown"},
    {"beige", "camel", "cream", "brown"},
    {"blue", "light_blue", "navy"},
    {"burgundy", "red", "brown"},
    {"pink", "red", "burgundy"},
)

_NEUTRAL_PRIORITY = ("camel", "beige", "navy", "khaki", "gray", "black", "cream", "white", "brown")

_RU = {
    "camel": "кэмел",
    "beige": "бежевый",
    "navy": "тёмно-синий",
    "khaki": "хаки",
    "gray": "серый",
    "black": "чёрный",
    "cream": "молочный",
    "white": "белый",
    "brown": "коричневый",
    "olive": "оливковый",
    "blue": "синий",
    "green": "зелёный",
}

# муж., жен., ср., мн. «Кэмел» и «хаки» не склоняются — их в таблице нет.
_COLOR_FORMS = {
    "бежевый": ("бежевый", "бежевая", "бежевое", "бежевые"),
    "серый": ("серый", "серая", "серое", "серые"),
    "чёрный": ("чёрный", "чёрная", "чёрное", "чёрные"),
    "белый": ("белый", "белая", "белое", "белые"),
    "коричневый": ("коричневый", "коричневая", "коричневое", "коричневые"),
    "тёмно-синий": ("тёмно-синий", "тёмно-синяя", "тёмно-синее", "тёмно-синие"),
    "молочный": ("молочный", "молочная", "молочное", "молочные"),
    "оливковый": ("оливковый", "оливковая", "оливковое", "оливковые"),
    "синий": ("синий", "синяя", "синее", "синие"),
    "зелёный": ("зелёный", "зелёная", "зелёное", "зелёные"),
}

_FEMININE_NOUNS = {"шапка", "куртка", "сумка"}
_NEUTER_NOUNS = {"пальто"}
_PLURAL_NOUNS = {"брюки", "джинсы", "ботинки", "кроссовки"}

_WARM_MARKERS = ("пальто", "пуховик", "шапк", "шарф", "утепл")
_SPORT = {"sport", "sport_active", "sport_travel"}
_OFFICE_OCCASIONS = {"work_office", "interview"}
_EVENING_OCCASIONS = {"date", "party"}
_BAG_FROM_SHOE = {"black", "brown", "camel", "beige", "navy", "gray", "white", "cream"}
_MATTE_BAG_COLORS = {"brown", "camel", "beige"}
_BAG_STEMS = (
    "сумк",
    "сумоч",
    "шоппер",
    "рюкзак",
    "клатч",
    "тоут",
    "кроссбоди",
    "кросс-боди",
    "портфел",
    "bag",
    "handbag",
    "backpack",
    "clutch",
    "tote",
    "crossbody",
    "cross-body",
)
_SHOE_NEEDLES = ("кроссов", "ботин", "туфл", "лофер", "sneaker", "boot", "shoe")


def _search_query(base: str, gender: str | None) -> str:
    """Пол добавляем только если он выбран. Запятые и слэши в поиск не кладём."""
    cleaned = " ".join(
        base.replace(",", " ").replace("/", " ").replace("\\", " ").split()
    )
    if gender == "male":
        return f"{cleaned} мужской"
    if gender == "female":
        return f"{cleaned} женский"
    return cleaned


def _norm_color_text(value: object) -> str:
    return " ".join(
        str(value or "").lower().replace("ё", "е").replace("_", " ").replace("-", " ").split()
    )


_COLOR_KEYS = tuple(
    (key, family)
    for raw, family in _COLOR_FAMILIES.items()
    for key in (_norm_color_text(raw),)
    if key
)


def _family(color: object) -> str:
    """Сначала точное имя, затем самый длинный ключ. При равной длине — тот, что левее."""
    text = _norm_color_text(color)
    if not text or text in {"unknown", "none", "null"}:
        return ""
    if text in _COLOR_FAMILIES:
        return _COLOR_FAMILIES[text]
    for key, family in _COLOR_KEYS:
        if text == key:
            return family
    best_len = -1
    best_at = 10**9
    best = ""
    for key, family in _COLOR_KEYS:
        at = text.find(key)
        if at < 0:
            continue
        if len(key) > best_len or (len(key) == best_len and at < best_at):
            best_len = len(key)
            best_at = at
            best = family
    return best


def _colors_of(items: list[dict] | None) -> list[str]:
    found: list[str] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        for key in ("primary_color", "secondary_color"):
            family = _family(item.get(key))
            if family and family not in found:
                found.append(family)
    return found


def choose_missing_color(outfit_items: list[dict] | None) -> str:
    """Нейтральный цвет из правил сочетаний, которого ещё нет в образе."""
    present = set(_colors_of(outfit_items))
    related: set[str] = set()
    for group in _GROUPS:
        if group & present:
            related |= group
    for color in _NEUTRAL_PRIORITY:
        if color in related and color not in present:
            return color
    for color in _NEUTRAL_PRIORITY:
        if color not in present:
            return color
    return "camel"


def _ru_color(family: str, noun: str) -> str:
    word = _RU.get(family, family)
    forms = _COLOR_FORMS.get(word)
    if forms is None:
        return word
    if noun in _FEMININE_NOUNS:
        return forms[1]
    if noun in _NEUTER_NOUNS:
        return forms[2]
    if noun in _PLURAL_NOUNS:
        return forms[3]
    return forms[0]


def _blob(item: dict) -> str:
    return " ".join(
        str(item.get(key) or "")
        for key in ("category", "type", "display_name")
    ).lower().replace("ё", "е")


def _has_term(text: str, needle: str) -> bool:
    """Граница слова. Русская основа может иметь окончание, английское слово — нет."""
    folded = needle.lower().replace("ё", "е")
    if not folded:
        return False
    if re.search(r"[а-я]", folded):
        pattern = rf"(?<!\w){re.escape(folded)}"
    else:
        pattern = rf"(?<!\w){re.escape(folded)}s?(?!\w)"
    return re.search(pattern, text) is not None


def _has(items: list[dict] | None, categories: set[str], needles: tuple[str, ...]) -> bool:
    for item in items or []:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "").lower()
        if category in categories:
            return True
        blob = _blob(item)
        if any(_has_term(blob, needle) for needle in needles):
            return True
    return False


def _bag_text(item: dict) -> str:
    return " ".join(
        str(item.get(key) or "")
        for key in ("type", "display_name", "subcategory", "sub_category")
    ).lower().replace("ё", "е")


def _has_bag(items: list[dict] | None) -> bool:
    """Сумка — аксессуар с целым словом из списка. «baggy» сумкой не считается."""
    for item in items or []:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "").lower()
        if category not in {"accessory", "accessories"}:
            continue
        blob = _bag_text(item)
        if any(_has_term(blob, stem) for stem in _BAG_STEMS):
            return True
    return False


def _bag_color(outfit: list[dict], fallback: str) -> str:
    """Нейтральный цвет обуви образа, иначе цвет как у остальных пунктов."""
    for item in outfit:
        if not _has([item], {"shoes"}, _SHOE_NEEDLES):
            continue
        family = _family(item.get("primary_color"))
        if family in _BAG_FROM_SHOE:
            return family
        return fallback
    return fallback


def _bag_row(
    *,
    color: str,
    season_name: str,
    occasion_name: str,
    sport: bool,
    gender: str | None,
) -> dict[str, str]:
    if occasion_name in _OFFICE_OCCASIONS:
        noun, item, fit, material, texture = "сумка", "сумка", "тоут", "кожа", ""
        label, tail = "Сумка тоут", "кожаная"
    elif occasion_name in _EVENING_OCCASIONS:
        noun, item, fit, material, texture = "клатч", "клатч", "клатч", "кожа", ""
        label, tail = "Клатч", "кожаный"
    elif sport:
        noun, item, fit, material, texture = "рюкзак", "рюкзак", "спортивный", "", ""
        label, tail = "Рюкзак", "спортивный"
    elif season_name == "summer":
        noun, item, fit, material, texture = "сумка", "сумка", "шоппер", "ткань", ""
        label, tail = "Сумка шоппер", "тканевая"
    else:
        noun, item, fit, material = "сумка", "сумка", "кросс-боди", "кожа"
        texture = "матовая" if color in _MATTE_BAG_COLORS else ""
        label, tail = "Сумка кросс-боди", "кожаная"
    word = _ru_color(color, noun)
    title = f"{label} {word} {tail}"
    if texture:
        title = f"{title} {texture}"
    return _piece(
        item=item,
        noun=noun,
        color=color,
        title=title,
        query=title.lower(),
        reason="сумки нет в гардеробе",
        fit=fit,
        material=material,
        texture=texture,
        gender=gender,
    )


def _piece(
    *,
    item: str,
    noun: str,
    color: str,
    title: str,
    query: str,
    reason: str,
    fit: str = "",
    material: str = "",
    texture: str = "",
    gender: str | None,
) -> dict[str, str]:
    search = _search_query(query, gender)
    return {
        "item": item,
        "color": _ru_color(color, noun),
        "fit": fit,
        "material": material,
        "texture": texture,
        "title": " ".join(title.split()),
        "query": search,
        "search_query": search,
        "reason": reason,
    }


def suggest_missing_pieces(
    slots: set[str] | list[str],
    issues: list[str] | None = None,
    season: str | None = None,
    gender: str | None = None,
    outfit_items: list[dict] | None = None,
    wardrobe: list[dict] | None = None,
    occasion: str | None = None,
) -> list[dict[str, str]]:
    """До 3 конкретных вещей. Общих «Аксессуар», «Верх», «Низ», «Обувь» нет."""
    del issues  # список по-прежнему принимают старые вызовы; решение больше не из этих строк
    present = {str(slot) for slot in slots if slot}
    outfit = [item for item in (outfit_items or []) if isinstance(item, dict)]
    known = [item for item in (wardrobe if wardrobe is not None else outfit) if isinstance(item, dict)]
    color = choose_missing_color(outfit)
    season_name = (season or "").strip().lower()
    occasion_name = (occasion or "").strip().lower()
    sport = occasion_name in _SPORT or occasion_name.startswith("sport")
    ideas: list[dict[str, str]] = []

    def add(row: dict[str, str]) -> None:
        if len(ideas) >= _MAX_ITEMS:
            return
        if row["title"].casefold() in _GENERIC_TITLES:
            return
        if any(item["query"] == row["query"] for item in ideas):
            return
        ideas.append(row)

    has_outer = "outerwear" in present or _has(
        known, {"outerwear"}, ("пальто", "куртк", "пуховик", "coat", "jacket", "парка", "тренч")
    )
    has_head = "headwear" in present or _has(
        known, {"headwear"}, ("шапк", "бини", "кепк", "beanie", "hat", "cap")
    )
    has_accessory = bool(present & {"accessory", "accessories"}) or _has(
        known, {"accessory", "accessories"}, ("ремень", "шарф", "сумк", "belt", "scarf", "bag")
    )
    has_bottom = bool(present & {"bottom", "dress", "onepiece"}) or _has(
        known, {"bottom", "onepiece"}, ("брюк", "джинс", "юбк", "pants", "jeans", "skirt")
    )
    has_shoes = "shoes" in present or _has(known, {"shoes"}, _SHOE_NEEDLES)

    if season_name == "winter" and not has_outer:
        # Зимой без верха — пальто из примера владельца, не жакет.
        # Спортивная куртка остаётся для демисезона, где пальто уже слишком тёплое.
        word = _ru_color(color, "пальто")
        reason = "зима, верхней одежды нет в гардеробе"
        if sport:
            reason = "зима и спорт, верхней одежды нет в гардеробе"
        add(_piece(
            item="пальто",
            noun="пальто",
            color=color,
            title=f"Пальто {word} прямое оверсайз",
            query=f"пальто {word} прямое оверсайз",
            reason=reason,
            fit="прямое оверсайз",
            material="шерсть",
            gender=gender,
        ))
    elif season_name not in {"", "summer"} and not has_outer:
        word = _ru_color(color, "куртка")
        if sport:
            title = f"Куртка спортивная {word}"
            query = f"куртка спортивная {word}"
            fit = "спортивная"
        else:
            title = f"Куртка {word} прямая"
            query = f"куртка {word} прямая"
            fit = "прямая"
        add(_piece(
            item="куртка",
            noun="куртка",
            color=color,
            title=title,
            query=query,
            reason="верхней одежды нет в гардеробе",
            fit=fit,
            gender=gender,
        ))

    if season_name == "winter" and not has_head:
        word = _ru_color(color, "шапка")
        add(_piece(
            item="шапка",
            noun="шапка",
            color=color,
            title=f"Шапка бини {word}",
            query=f"шапка бини {word}",
            reason="зима, головного убора нет в гардеробе",
            fit="бини",
            gender=gender,
        ))

    # Сумка только у женщины и только когда гардероб известен целиком.
    # Ремень и шарф её не отменяют. Пальто и зимняя шапка стоят раньше и не вытесняются.
    if (
        gender == "female"
        and wardrobe is not None
        and not _has_bag(wardrobe)
        and not _has_bag(outfit)
    ):
        add(_bag_row(
            color=_bag_color(outfit, color),
            season_name=season_name,
            occasion_name=occasion_name,
            sport=sport,
            gender=gender,
        ))

    if not has_bottom and season_name != "winter":
        word = _ru_color(color, "брюки")
        add(_piece(
            item="брюки",
            noun="брюки",
            color=color,
            title=f"Брюки {word} прямые",
            query=f"брюки {word} прямые",
            reason="низа нет в образе",
            fit="прямые",
            material="хлопок",
            gender=gender,
        ))

    if not has_shoes:
        word = _ru_color(color, "ботинки" if season_name == "winter" else "кроссовки")
        if season_name == "winter" and not sport:
            add(_piece(
                item="ботинки",
                noun="ботинки",
                color=color,
                title=f"Ботинки {word} кожаные",
                query=f"ботинки {word} кожаные",
                reason="обуви нет в образе",
                material="кожа",
                gender=gender,
            ))
        else:
            add(_piece(
                item="кроссовки",
                noun="кроссовки",
                color=color,
                title=f"Кроссовки {word}",
                query=f"кроссовки {word}",
                reason="обуви нет в образе",
                gender=gender,
            ))

    if not has_accessory:
        if season_name == "winter":
            word = _ru_color(color, "шарф")
            add(_piece(
                item="шарф",
                noun="шарф",
                color=color,
                title=f"Шарф {word} шерсть",
                query=f"шарф {word} шерсть",
                reason="зима, аксессуара нет в гардеробе",
                material="шерсть",
                gender=gender,
            ))
        else:
            word = _ru_color(color, "ремень")
            texture = "матовый" if color in {"brown", "camel", "beige"} else ""
            title = f"Ремень {word} кожаный"
            query = f"ремень {word} кожаный"
            if texture:
                title = f"{title} {texture}"
                query = f"{query} {texture}"
            add(_piece(
                item="ремень",
                noun="ремень",
                color=color,
                title=title,
                query=query,
                reason="аксессуара нет в гардеробе",
                material="кожа",
                texture=texture,
                gender=gender,
            ))

    if season_name == "summer":
        ideas = [
            row for row in ideas
            if not any(marker in row["title"].casefold() for marker in _WARM_MARKERS)
        ]
    return ideas[:_MAX_ITEMS]
