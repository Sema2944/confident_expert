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
    "light blue": "голубой", "sky blue": "голубой", "baby blue": "голубой",
    "pale blue": "голубой", "powder blue": "голубой", "ice blue": "голубой",
    "dark blue": "тёмно-синий", "navy blue": "тёмно-синий",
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


def _fold_color(value: str) -> str:
    return " ".join(value.strip().lower().replace("_", " ").replace("-", " ").split())


_FOLDED_COLOR_EN_TO_RU = {_fold_color(key): label for key, label in COLOR_EN_TO_RU.items()}


# Род/число последнего значимого слова. Словарь, не окончание «на глаз».
_NOUN_GENDER: dict[str, str] = {
    "джинсы": "p", "брюки": "p", "шорты": "p", "леггинсы": "p", "кроссовки": "p",
    "ботинки": "p", "ботильоны": "p", "туфли": "p", "сапоги": "p", "лоферы": "p",
    "джоггеры": "p", "чиносы": "p", "кюлоты": "p", "очки": "p", "сандалии": "p",
    "балетки": "p", "мюли": "p", "шлёпанцы": "p", "тапочки": "p", "оксфорды": "p",
    "слипоны": "p", "берцы": "p", "лодочки": "p", "угги": "p", "вьетнамки": "p",
    "эспадрильи": "p", "перчатки": "p", "серьги": "p", "часы": "p", "штаны": "p",
    "футболка": "f", "рубашка": "f", "блузка": "f", "майка": "f", "юбка": "f",
    "куртка": "f", "толстовка": "f", "водолазка": "f", "сумка": "f", "парка": "f",
    "ветровка": "f", "туника": "f", "джинсовка": "f", "шуба": "f", "дублёнка": "f",
    "кепка": "f", "шапка": "f", "олимпийка": "f", "панама": "f", "шляпа": "f",
    "бейсболка": "f",
    "пальто": "n", "платье": "n", "боди": "n", "термобельё": "n",
    "свитер": "m", "пиджак": "m", "топ": "m", "кардиган": "m", "пуховик": "m",
    "тренч": "m", "ремень": "m", "шарф": "m", "худи": "m", "поло": "m",
    "свитшот": "m", "пуловер": "m", "жилет": "m", "бомбер": "m", "дождевик": "m",
    "рюкзак": "m", "клатч": "m", "галстук": "m", "рашгард": "m", "бралетт": "m",
    "комбинезон": "m", "сарафан": "m", "ромпер": "m", "костюм": "m", "шоппер": "m",
    "палантин": "m", "зонт": "m", "берет": "m", "козырёк": "m", "платок": "m",
}
_NOUN_LEMMA: dict[str, str] = {
    "футболки": "футболка", "рубашки": "рубашка", "блузки": "блузка", "майки": "майка",
    "юбки": "юбка", "куртки": "куртка", "толстовки": "толстовка", "водолазки": "водолазка",
    "сумки": "сумка", "парки": "парка", "ветровки": "ветровка", "туники": "туника",
    "свитера": "свитер", "пиджаки": "пиджак", "топы": "топ", "кардиганы": "кардиган",
    "пуховики": "пуховик",
}


def _noun_gender(noun: str) -> str:
    words = [part for part in _fold_item_type(noun).replace("-", " ").split() if part]
    skip = {"в", "на", "без", "с", "со", "из", "для", "и", "или", "под", "над", "от", "до", "по"}
    for word in reversed(words):
        if word in skip:
            continue
        gender = _NOUN_GENDER.get(word) or _NOUN_GENDER.get(_NOUN_LEMMA.get(word, ""))
        if gender:
            return gender
    return "m"


def _agree_word(word: str, gender: str) -> str:
    if gender == "m" or not word:
        return word
    forms = {
        "ый": {"f": "ая", "n": "ое", "p": "ые"},
        "ий": {"f": "яя", "n": "ее", "p": "ие"},
        "ой": {"f": "ая", "n": "ое", "p": "ые"},
    }
    for ending, mapped in forms.items():
        if word.endswith(ending) and len(word) > len(ending):
            return word[: -len(ending)] + mapped[gender]
    return word


def agree_color_adjective(color_ru: str, noun: str) -> str:
    """Согласовать русское прилагательное цвета с существительным."""
    color = (color_ru or "").strip().lower()
    if not color:
        return ""
    gender = _noun_gender(noun)
    if "-" in color:
        prefix, last = color.rsplit("-", 1)
        return f"{prefix}-{_agree_word(last, gender)}"
    return _agree_word(color, gender)


def _color_forms(color_ru: str) -> set[str]:
    base = (color_ru or "").strip().lower()
    if not base:
        return set()
    return {
        agree_color_adjective(base, "свитер"),
        agree_color_adjective(base, "футболка"),
        agree_color_adjective(base, "пальто"),
        agree_color_adjective(base, "джинсы"),
        base,
    }


def _sentence_case(text: str) -> str:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return ""
    lower = cleaned.lower()
    return lower[0].upper() + lower[1:]


def translate_color(value: str | None) -> str:
    """Английское название цвета → русское. Дефис и подчёркивание не мешают."""
    if not value:
        return ""
    cleaned = value.strip()
    if not cleaned or cleaned.lower() == "unknown":
        return "" if cleaned.lower() == "unknown" else cleaned
    folded = _fold_color(cleaned)
    mapped = _FOLDED_COLOR_EN_TO_RU.get(folded)
    if mapped:
        return mapped
    for form, base in _known_color_forms().items():
        if folded == _fold_color(form):
            return base
    return cleaned


_KNOWN_COLOR_FORMS: dict[str, str] | None = None


def _known_color_forms() -> dict[str, str]:
    global _KNOWN_COLOR_FORMS
    if _KNOWN_COLOR_FORMS is None:
        forms: dict[str, str] = {}
        for base in set(COLOR_EN_TO_RU.values()):
            for form in _color_forms(base):
                forms[form] = base
        _KNOWN_COLOR_FORMS = forms
    return _KNOWN_COLOR_FORMS


def _split_leading_color(name: str) -> tuple[str, str]:
    """«Синий Джинсы» → («синий», «Джинсы»)."""
    raw = (name or "").strip()
    if not raw:
        return "", ""
    token = raw.split()[0]
    base = translate_color(token)
    folded_token = _fold_color(token)
    known = _known_color_forms()
    if folded_token in {_fold_color(form) for form in known} or base.lower() in known.values():
        if folded_token in {_fold_color(form) for form in known} or _fold_color(base) in {_fold_color(item) for item in known.values()}:
            rest = raw[len(token):].strip()
            if rest:
                return base.lower(), rest
    return "", ""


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
    for form in _color_forms(shown):
        if form and form in name_l:
            return True
    stem = shown
    for ending in ("ый", "ий", "ой", "ая", "яя", "ое", "ее", "ые", "ие"):
        if stem.endswith(ending) and len(stem) - len(ending) >= 4:
            stem = stem[: -len(ending)]
            break
    return len(stem) >= 4 and stem in name_l


# Служебные значения после неудачного распознавания. Пользователь их видеть не должен.
_PLACEHOLDER_VALUES = {"unknown", "none", "null", "-", "n/a"}


def _clean_label(value: str | None) -> str:
    cleaned = (value or "").strip()
    return "" if cleaned.lower() in _PLACEHOLDER_VALUES else cleaned


def format_colored_item_name(color: str | None, item_type_or_name: str | None) -> str:
    """Цвет и тип по-русски, согласованные, с заглавной только у первого слова."""
    raw = _clean_label(item_type_or_name)
    explicit = _clean_label(translate_color(_clean_label(color)).strip().lower())

    if raw and is_ascii_name(raw):
        phrase = _translate_english_phrase(raw)
        if phrase and (not explicit or color_already_in_name(explicit, phrase)):
            return phrase
        translated = translate_item_type(raw) if raw else ""
        if translated and not is_ascii_name(translated):
            raw = translated
        else:
            if not raw:
                return ""
            if not explicit:
                return _sentence_case(raw)
            return _sentence_case(f"{agree_color_adjective(explicit, raw)} {raw}")

    embedded, rest = _split_leading_color(raw)
    noun = rest or raw
    use_color = explicit or embedded
    if not noun:
        return _sentence_case(use_color)
    if not use_color:
        return _sentence_case(noun)
    agreed = agree_color_adjective(use_color, noun)
    if agreed and raw.lower().startswith(agreed.lower()):
        return _sentence_case(raw)
    if explicit and color_already_in_name(explicit, raw) and agreed.lower() in raw.lower():
        return _sentence_case(raw)
    return _sentence_case(f"{agreed} {noun}")


def format_item_with_color(name: str | None, color: str | None, item_type: str | None = None) -> str:
    """Название вещи без повторного цвета: «light gray» + «Светло-серые брюки» → «Светло-серые брюки»."""
    raw_name = _clean_label(name) or _clean_label(item_type) or "вещь"
    return format_colored_item_name(color, raw_name) or raw_name


def item_label(item: dict) -> str:
    """Русская подпись вещи для выдачи: название, иначе категория. Пусто — подписи нет."""
    from config.categories import CATEGORY_NAME_RU, normalize_category

    name = _clean_label(item.get("display_name")) or _clean_label(item.get("type"))
    if name:
        label = format_colored_item_name(item.get("primary_color"), name)
        if label:
            return label
    return CATEGORY_NAME_RU.get(normalize_category(str(item.get("category") or "")) or "", "")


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
    """Русская подпись: согласование цвета и заглавная только у первого слова."""
    if raw_name and is_ascii_name(raw_name):
        phrase = _translate_english_phrase(raw_name)
        if phrase:
            return phrase
    if raw_name and is_cyrillic(raw_name):
        return format_colored_item_name(primary_color, raw_name) or raw_name

    type_str = (item_type or "").strip()
    source = type_str or (raw_name or "").strip()
    if source or primary_color:
        built = format_colored_item_name(primary_color, source)
        if built:
            return built
    if raw_name and raw_name.strip():
        return raw_name.strip()
    return None


def _translate_english_phrase(text: str) -> str | None:
    """«light gray pants» → «Светло-серые брюки», если цвет и тип известны по частям."""
    lower = _fold_color(text)
    for color_en in sorted(_FOLDED_COLOR_EN_TO_RU, key=len, reverse=True):
        if lower == color_en:
            return _sentence_case(_FOLDED_COLOR_EN_TO_RU[color_en])
        prefix = f"{color_en} "
        if lower.startswith(prefix):
            rest = lower[len(prefix):].strip()
            ru_type = translate_item_type(rest)
            if not ru_type or ru_type.lower() == rest:
                return None
            return format_colored_item_name(color_en, ru_type)
    return None
