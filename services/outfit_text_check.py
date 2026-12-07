"""Текст образа описывает только вещи этого образа и обращается на «ты»."""

from __future__ import annotations

import re

from bot.utils.translate import item_label, translate_item_type

# Вид вещи → основы слов. Упоминание вида без такой вещи в образе — текст про другой набор.
_KIND_STEMS: dict[str, tuple[str, ...]] = {
    "pants": ("брюк", "штан", "слакс", "чинос", "джоггер", "кюлот", "палаццо"),
    "jeans": ("джинс",),
    "skirt": ("юбк", "юбоч"),
    "shorts": ("шорт",),
    "dress": ("плать", "сарафан"),
    "jumpsuit": ("комбинезон",),
    "shirt": ("рубаш", "сорочк", "блуз"),
    "tshirt": ("футболк", "лонгслив", "поло"),
    "tank": ("майк", "топ", "кроп"),
    "knit": ("свитер", "джемпер", "пуловер", "водолазк", "свитшот", "худи", "толстовк", "кардиган"),
    "jacket": ("пиджак", "жакет", "блейзер", "жилет"),
    "coat": ("пальто", "куртк", "пуховик", "тренч", "плащ", "дублёнк", "дубленк", "шуб", "бомбер", "парк"),
    "shoes": (
        "туфл", "ботин", "сапог", "ботильон", "лофер", "кроссовк", "кед", "балетк",
        "босоножк", "мокасин", "мюл", "сандал", "оксфорд", "челси", "обув",
    ),
    "bag": ("сумк", "сумоч", "клатч", "рюкзак", "шоппер"),
    "belt": ("ремен", "ремн", "поясо", "пояс"),
    "scarf": ("шарф", "платок", "палантин"),
    "hat": ("шапк", "шляп", "берет", "кепк", "панам"),
}
# Короткие основы, которые совпадают с другими словами: «парк» — «парке», «топ» — «топать».
_WHOLE_WORD = {"парк": r"парк(а|и|у|ой|е)?", "топ": r"топ(ы|а|ом|е|ик)?", "поло": r"поло", "кед": r"кед(ы|ами|ах)?"}

_SLEEVELESS_EN = ("tank", "camisole", "cami", "slip dress", "sundress", "sleeveless", "spaghetti", "strap")
_SLEEVELESS_RU = ("майк", "без рукав", "на бретел", "сарафан", "топ на бретел")

# «-ите» бывает и у существительных («в колорите»), поэтому для него — только частые повелительные формы.
_FORMAL_ADDRESS = re.compile(
    r"\b(вы|вас|вам|вами|ваш\w*|рекомендуем)\b"
    r"|\b\w{3,}(йте|ьте)\b"
    r"|\b(выберите|дополните|обратите|носите|возьмите|подчеркните|замените|уберите|смотрите)\b",
    re.IGNORECASE,
)

WINTER_LAYER_NOTE = "Зимой поверх нужен тёплый верх — свитер, жакет или пальто."
WINTER_OFFICE_GAP = (
    "Для зимнего офиса в гардеробе мало тёплых вещей — добавь свитер, брюки или жакет"
)

# Названия ячеек, а не вещей. В текст образа их не подставляем.
_SLOT_LABELS = {
    "верх", "низ", "обувь", "верхняя одежда", "аксессуары",
    "головные уборы", "цельный образ",
}
_NAME_PLACEHOLDERS = {"unknown", "none", "null", "-", "n/a", ""}


def _stem_pattern(stem: str) -> str:
    return _WHOLE_WORD.get(stem, stem + r"\w*")


_KIND_PATTERNS: dict[str, re.Pattern[str]] = {
    kind: re.compile(r"\b(" + "|".join(_stem_pattern(stem) for stem in stems) + r")\b", re.IGNORECASE)
    for kind, stems in _KIND_STEMS.items()
}


def mentioned_kinds(text: str) -> set[str]:
    return {kind for kind, pattern in _KIND_PATTERNS.items() if pattern.search(text or "")}


def _item_text(item: dict) -> str:
    parts = [str(item.get("display_name") or ""), translate_item_type(str(item.get("type") or ""))]
    return " ".join(part for part in parts if part)


def item_kinds(item: dict) -> set[str]:
    """Виды вещей по названию. display_name важнее type и категории.

    Если в названии уже есть вид («свитер»), категория или type «юбка»
    этот вид не добавляют: слово «юбка» в тексте тогда чужое.
    Пустое название не покрывает ничего. Категория ячейки сама по себе тоже.
    """
    name = str(item.get("display_name") or "").strip()
    if name.casefold() not in _NAME_PLACEHOLDERS:
        named = mentioned_kinds(name)
        if named:
            return named
    raw_type = str(item.get("type") or "").strip()
    if raw_type.casefold() in _NAME_PLACEHOLDERS:
        return set()
    translated = translate_item_type(raw_type)
    return mentioned_kinds(f"{raw_type} {translated}")


def text_matches_items(text: str, items: list[dict]) -> bool:
    """Нет упоминаний вещей, которых нет среди items по display_name (или по type, если названия нет)."""
    present: set[str] = set()
    for item in items:
        present |= item_kinds(item)
    return mentioned_kinds(text) <= present


def uses_formal_address(text: str) -> bool:
    return bool(_FORMAL_ADDRESS.search(text or ""))


def is_strap_or_tank(item: dict) -> bool:
    """Майка или вещь на бретелях: и по type, и по display_name."""
    raw_type = str(item.get("type") or "").strip().lower()
    if any(word in raw_type for word in _SLEEVELESS_EN):
        return True
    ru = _item_text(item).lower()
    return any(word in ru for word in _SLEEVELESS_RU)


def is_cold_weak_piece(item: dict) -> bool:
    """Летняя вещь или без рукавов: зимой не годится как основа образа."""
    if str(item.get("season") or "").strip().lower() == "summer":
        return True
    return is_strap_or_tank(item)


def visible_item_name(item: dict) -> str:
    """Имя вещи для текста: display_name или конкретный тип. Не «верх», «низ», «обувь»."""
    label = item_label(item).strip()
    if not label or label.casefold() in _SLOT_LABELS:
        return ""
    return label


def _without_missing_shoes(text: str, items: list[dict]) -> str:
    """Убрать фразы про обувь, если в образе нет обуви по названию."""
    if not text or any("shoes" in item_kinds(item) for item in items):
        return text
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    kept = [part for part in parts if part and "shoes" not in mentioned_kinds(part)]
    return " ".join(kept).strip()


def neutral_outfit_text(items: list[dict], why: str) -> str:
    """Короткий текст из названий вещей образа, без имён ячеек.

    Обувь попадает в текст только если у вещи в образе есть название обуви.
    Ячейка «Обувь» без такого названия не называется.
    """
    labels = [label for label in (visible_item_name(item) for item in items) if label]
    why_text = _without_missing_shoes(why, items)
    if not labels:
        return why_text
    names = [labels[0]] + [label[:1].lower() + label[1:] for label in labels[1:]]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " и " + names[-1]
    return f"{joined}.\n{why_text}".strip() if why_text else f"{joined}."
