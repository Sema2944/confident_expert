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
        "босоножк", "мокасин", "мюл", "сандал", "оксфорд", "челси",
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
WINTER_OFFICE_FEW_WARM = "Для зимнего офиса в гардеробе мало тёплых вещей — добавь свитер, брюки или жакет."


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
    """Вид вещи по названию, а если в нём вид не назван — по типу. Категория не в счёт."""
    by_name = mentioned_kinds(str(item.get("display_name") or ""))
    return by_name or mentioned_kinds(translate_item_type(str(item.get("type") or "")))


def is_unrecognized(item: dict) -> bool:
    """Ни названия, ни типа: по категории не понять, что на фото."""
    raw_type = str(item.get("type") or "").strip().lower()
    return not str(item.get("display_name") or "").strip() and raw_type in {"", "unknown", "none", "null"}


def text_matches_items(text: str, items: list[dict]) -> bool:
    """Нет упоминаний вещей, которых нет среди items. Вещь без понятного типа ничего не покрывает."""
    present: set[str] = set()
    for item in items:
        present |= item_kinds(item)
    return mentioned_kinds(text) <= present


def uses_formal_address(text: str) -> bool:
    return bool(_FORMAL_ADDRESS.search(text or ""))


def is_sleeveless(item: dict) -> bool:
    """Майка, топ или платье на бретелях, сарафан."""
    raw_type = str(item.get("type") or "").strip().lower()
    if any(word in raw_type for word in _SLEEVELESS_EN):
        return True
    ru = _item_text(item).lower()
    return any(word in ru for word in _SLEEVELESS_RU)


def is_cold_weak_piece(item: dict) -> bool:
    """Летняя вещь или без рукавов: зимой не годится как основа образа."""
    if str(item.get("season") or "").strip().lower() == "summer":
        return True
    return is_sleeveless(item)


def neutral_outfit_text(items: list[dict], why: str) -> str:
    """Короткий текст из названий реальных вещей. Вещь без названия не подменяется категорией."""
    labels = [label for label in (item_label({**item, "category": None}) for item in items) if label]
    if not labels:
        return why or "Образ из твоих вещей."
    names = [labels[0]] + [label[:1].lower() + label[1:] for label in labels[1:]]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " и " + names[-1]
    return f"{joined}.\n{why}".strip() if why else f"{joined}."


# Старые формулировки звучат как упрёк к уже показанному образу.
_BLAME_MARKERS = (
    "слишком разного",
    "не хватает",
    "слабее обычного",
    "лишняя для",
    "перегружают",
    "спорят между",
    "сливаются",
    "не совпадает с поводом",
)


def caption_without_blame(items: list[dict], text: str, issues: list[str] | None = None) -> str:
    """Нейтральное описание и мягкий совет. Упрёк заменяется советом, что добавить или заменить."""
    raw = (text or "").strip()
    advice = " ".join(part.strip() for part in (issues or []) if part and part.strip())
    if not raw or any(marker in raw.lower() for marker in _BLAME_MARKERS):
        return neutral_outfit_text(items, advice)
    return raw
