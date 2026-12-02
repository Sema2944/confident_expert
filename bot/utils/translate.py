"""English → Russian translation for clothing item names and colors."""

from __future__ import annotations

EN_TO_RU: dict[str, str] = {
    # tops
    "t-shirt": "футболка", "tee": "футболка", "shirt": "рубашка",
    "blouse": "блузка", "polo": "поло", "tank top": "майка",
    "sweater": "свитер", "pullover": "пуловер", "hoodie": "худи",
    "sweatshirt": "свитшот", "cardigan": "кардиган",
    "turtleneck": "водолазка", "crop top": "кроп-топ", "top": "топ",
    "vest": "жилет", "tunic": "туника", "henley": "хенли",
    "longsleeve": "лонгслив", "long sleeve": "лонгслив",
    "knit short sleeve": "вязаная футболка", "knit": "вязаный",
    "short sleeve": "футболка",
    "tracksuit": "спортивный костюм", "track jacket": "олимпийка",
    # bottoms
    "jeans": "джинсы", "pants": "брюки", "trousers": "брюки",
    "shorts": "шорты", "skirt": "юбка", "leggings": "леггинсы",
    "joggers": "джоггеры", "chinos": "чиносы", "culottes": "кюлоты",
    "cargo pants": "карго-брюки", "cargo": "карго",
    "wide-leg pants": "широкие брюки", "wide-leg": "широкие",
    "slim pants": "зауженные брюки", "slim": "зауженные",
    "straight pants": "прямые брюки", "straight": "прямые",
    "flared pants": "расклешённые брюки", "flared": "расклешённые",
    "midi skirt": "юбка миди", "mini skirt": "мини-юбка",
    "maxi skirt": "юбка макси", "maxi": "макси",
    "sweatpants": "спортивные штаны",
    # outerwear
    "jacket": "куртка", "coat": "пальто", "blazer": "блейзер",
    "parka": "парка", "bomber": "бомбер", "bomber jacket": "бомбер",
    "denim jacket": "джинсовка", "leather jacket": "кожаная куртка",
    "down jacket": "пуховик", "puffer": "пуховик", "puffer jacket": "пуховик",
    "trench": "тренч", "trench coat": "тренч", "windbreaker": "ветровка",
    "raincoat": "дождевик", "fur coat": "шуба", "overcoat": "пальто",
    "shearling": "дублёнка",
    # onepiece / dresses
    "dress": "платье", "jumpsuit": "комбинезон", "romper": "ромпер",
    "overall": "комбинезон", "overalls": "комбинезон",
    "sundress": "сарафан", "gown": "платье",
    # shoes
    "sneakers": "кроссовки", "boots": "ботинки", "ankle boots": "ботильоны",
    "high boots": "высокие сапоги", "knee boots": "сапоги",
    "knee-high boots": "сапоги до колена", "knee-high": "до колена",
    "combat boots": "берцы", "platform": "на платформе",
    "lace-up": "на шнуровке", "slip-on": "слипоны", "slip-ons": "слипоны",
    "sandals": "сандалии", "loafers": "лоферы", "heels": "туфли на каблуке",
    "flats": "балетки", "mules": "мюли", "slides": "шлёпанцы",
    "slippers": "тапочки", "oxfords": "оксфорды", "oxford": "оксфорды", "derby": "дерби",
    "pumps": "лодочки", "chelsea boots": "челси",
    "running shoes": "беговые кроссовки", "trainers": "кроссовки",
    "flip flops": "вьетнамки", "espadrilles": "эспадрильи",
    "ugg boots": "угги", "uggs": "угги",
    # accessories
    "bag": "сумка", "handbag": "сумка", "backpack": "рюкзак",
    "clutch": "клатч", "belt": "ремень", "scarf": "шарф",
    "hat": "шапка", "cap": "кепка", "beanie": "шапка",
    "gloves": "перчатки", "sunglasses": "солнцезащитные очки",
    "watch": "часы", "bracelet": "браслет", "necklace": "колье",
    "earrings": "серьги", "ring": "кольцо", "tie": "галстук",
    "bow tie": "бабочка", "pocket square": "платок",
    "tote": "тоут", "crossbody": "кроссбоди",
}


def _fold_item_type(value: str) -> str:
    return " ".join(value.strip().lower().replace("_", " ").replace("-", " ").split())


_FOLDED_EN_TO_RU = {_fold_item_type(key): label for key, label in EN_TO_RU.items()}


def translate_item_type(value: str | None) -> str:
    """Тип вещи из словаря → русский. ankle_boots и ankle boots дают «ботильоны»."""
    if not value:
        return ""
    cleaned = value.strip()
    if not cleaned or cleaned.lower() == "unknown":
        return "" if cleaned.lower() == "unknown" else cleaned
    folded = _fold_item_type(cleaned)
    mapped = _FOLDED_EN_TO_RU.get(folded)
    if mapped:
        return mapped
    return cleaned

COLOR_EN_TO_RU: dict[str, str] = {
    "white": "белый", "black": "чёрный", "red": "красный",
    "blue": "синий", "navy": "тёмно-синий", "green": "зелёный",
    "yellow": "жёлтый", "orange": "оранжевый", "pink": "розовый",
    "purple": "фиолетовый", "gray": "серый", "grey": "серый",
    "brown": "коричневый", "beige": "бежевый", "cream": "кремовый",
    "burgundy": "бордовый", "olive": "оливковый", "khaki": "хаки",
    "coral": "коралловый", "turquoise": "бирюзовый",
    "teal": "бирюзово-зелёный",
    "lavender": "лавандовый", "maroon": "тёмно-бордовый",
    "tan": "песочный",
    "ivory": "слоновая кость", "gold": "золотой", "silver": "серебряный",
    "light blue": "голубой", "dark blue": "тёмно-синий",
    "dark green": "тёмно-зелёный", "light green": "светло-зелёный",
    "light gray": "светло-серый", "light grey": "светло-серый",
    "dark gray": "тёмно-серый", "dark grey": "тёмно-серый",
    "medium gray": "серый", "medium grey": "серый",
    "heather gray": "меланж", "heather grey": "меланж",
    "light brown": "светло-коричневый", "dark brown": "тёмно-коричневый",
    "light pink": "светло-розовый", "dark pink": "тёмно-розовый",
    "off white": "молочный", "off-white": "молочный",
    "magenta": "пурпурный", "mustard": "горчичный", "mint": "мятный",
    "salmon": "лососевый", "plum": "сливовый", "charcoal": "графитовый",
    "peach": "персиковый", "lilac": "сиреневый",
}


SEASON_RU: dict[str, str] = {
    "winter": "зима",
    "demi": "демисезон",
    "summer": "лето",
    "all": "все сезоны",
}

FORMALITY_RU_LABELS: dict[str, str] = {
    "sport": "спортивный",
    "casual": "повседневный",
    "smart": "смарт-кэжуал",
    "office": "офисный",
}


def translate_color(value: str | None) -> str:
    """Английское название цвета → русское. Уже русский текст не трогает."""
    if not value:
        return ""
    cleaned = value.strip()
    return COLOR_EN_TO_RU.get(cleaned.lower(), cleaned)


def translate_season(value: str | None) -> str:
    if not value:
        return ""
    cleaned = value.strip()
    return SEASON_RU.get(cleaned.lower(), cleaned)


def translate_formality(value: str | None) -> str:
    if not value:
        return ""
    cleaned = value.strip()
    mapped = FORMALITY_RU_LABELS.get(cleaned.lower())
    if mapped:
        return mapped
    if cleaned.lower() == "smart casual":
        return "смарт-кэжуал"
    return cleaned


def color_already_in_name(color: str, name: str) -> bool:
    """Цвет уже есть в названии, даже если прилагательное другого рода: серый / серые."""
    shown = translate_color(color).lower().strip()
    name_l = (name or "").lower()
    if not shown or not name_l:
        return False
    if shown in name_l:
        return True
    stem = shown
    for ending in ("ый", "ий", "ой", "ая", "яя", "ое", "ее", "ые", "ие"):
        if stem.endswith(ending) and len(stem) - len(ending) >= 4:
            stem = stem[: -len(ending)]
            break
    return len(stem) >= 4 and stem in name_l


def format_item_with_color(name: str | None, color: str | None, item_type: str | None = None) -> str:
    """Название вещи без повторного цвета: «light gray» + «Светло-серые брюки» → «Светло-серые брюки»."""
    raw_name = (name or item_type or "вещь").strip()
    shown_name = raw_name
    if raw_name and is_ascii_name(raw_name):
        shown_name = translate_display_name(raw_name, primary_color=color, item_type=item_type or raw_name) or raw_name
    shown_color = translate_color(color)
    if shown_color and color_already_in_name(shown_color, shown_name):
        shown_color = ""
    return f"{shown_color} {shown_name}".strip()


def is_ascii_name(text: str) -> bool:
    """Check if text is purely ASCII (English name)."""
    return all(ord(c) < 128 for c in text.replace(" ", "").replace("-", ""))


def is_cyrillic(text: str) -> bool:
    """Check if the text contains at least one Cyrillic character."""
    return any("\u0400" <= ch <= "\u04ff" for ch in text)


def translate_display_name(
    raw_name: str | None,
    primary_color: str | None = None,
    item_type: str | None = None,
) -> str | None:
    """Translate display_name to Russian if it came back in English."""
    if raw_name and is_cyrillic(raw_name):
        return raw_name

    # Build Russian name from color + type
    type_str = (item_type or "").strip()
    color_str = (primary_color or "").strip().lower()

    ru_type = translate_item_type(type_str) if type_str else ""
    if ru_type == type_str.strip():
        ru_type = ""
    ru_color = COLOR_EN_TO_RU.get(color_str)

    if not ru_type and raw_name:
        translated_name = translate_item_type(raw_name.strip())
        if translated_name and translated_name != raw_name.strip():
            ru_type = translated_name

    if ru_type and ru_color:
        return f"{ru_color.capitalize()} {ru_type}"
    if ru_type:
        return ru_type.capitalize()

    if raw_name:
        prefixed = _translate_english_phrase(raw_name.strip())
        if prefixed:
            return prefixed
        if raw_name.strip():
            return raw_name.strip()
    return None


def _translate_english_phrase(text: str) -> str | None:
    """«light gray pants» → «Светло-серый брюки», если цвет и тип известны по частям."""
    lower = text.lower()
    for color_en in sorted(COLOR_EN_TO_RU, key=len, reverse=True):
        if lower == color_en:
            return COLOR_EN_TO_RU[color_en].capitalize()
        prefix = f"{color_en} "
        if lower.startswith(prefix):
            rest = text[len(color_en):].strip()
            ru_type = translate_item_type(rest)
            if not ru_type or ru_type == rest:
                return None
            return f"{COLOR_EN_TO_RU[color_en].capitalize()} {ru_type}"
    return None
