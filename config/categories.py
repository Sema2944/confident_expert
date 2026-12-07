"""Единый реестр категорий гардероба."""

CATEGORIES = ("top", "bottom", "outerwear", "shoes", "accessory", "headwear", "onepiece")

CATEGORY_LABELS_RU: dict[str, str] = {
    "top": "👕 Верх",
    "bottom": "👖 Низ",
    "outerwear": "🧥 Верхняя одежда",
    "shoes": "👟 Обувь",
    "accessory": "🧢 Аксессуары",
    "headwear": "🎩 Головные уборы",
    "onepiece": "👔 Цельный образ",
}

CATEGORY_ALIASES: dict[str, str] = {
    # Русские
    "верх": "top",
    "👕 верх": "top",
    "низ": "bottom",
    "👖 низ": "bottom",
    "верхняя одежда": "outerwear",
    "🧥 верхняя одежда": "outerwear",
    "обувь": "shoes",
    "👟 обувь": "shoes",
    "аксессуар": "accessory",
    "аксессуары": "accessory",
    "🧢 аксессуары": "accessory",
    "платье": "onepiece",
    "цельный образ": "onepiece",
    "👔 цельный образ": "onepiece",
    "головные уборы": "headwear",
    "🎩 головные уборы": "headwear",
    # Английские (из AI-ответов)
    "top": "top",
    "tops": "top",
    "bottom": "bottom",
    "bottoms": "bottom",
    "outerwear": "outerwear",
    "shoes": "shoes",
    "shoe": "shoes",
    "accessory": "accessory",
    "accessories": "accessory",
    "dress": "onepiece",
    "dresses": "onepiece",
    "onepiece": "onepiece",
    "headwear": "headwear",
    "hat": "headwear",
    "hats": "headwear",
}


# Подкатегории — то, что пользователь выбирает кнопками
SUBCATEGORIES: dict[str, list[str]] = {
    "top": [
        "Футболка", "Рубашка", "Блузка", "Худи", "Толстовка",
        "Свитер", "Кардиган", "Майка", "Топ без рукавов", "Боди",
        "Бралетт", "Жилет", "Пиджак", "Рашгард", "Термобельё",
        "Купальник (верх)", "Другое",
    ],
    "bottom": [
        "Джинсы", "Брюки классические", "Карго", "Джоггеры",
        "Леггинсы", "Шорты", "Юбка", "Платье", "Комбинезон",
        "Кюлоты", "Пляжные шорты", "Другое",
    ],
    "outerwear": [
        "Куртка", "Пальто", "Пуховик", "Парка", "Тренч",
        "Бомбер", "Ветровка", "Шуба", "Дублёнка",
        "Жилет утеплённый", "Другое",
    ],
    "shoes": [
        "Кроссовки", "Лоферы", "Туфли на каблуке", "Балетки",
        "Ботинки", "Полусапожки", "Сандалии", "Сланцы",
        "Оксфорды", "Мокасины", "Тапочки", "Другое",
    ],
    "accessory": [
        "Сумка", "Шоппер", "Рюкзак", "Клатч", "Часы",
        "Шарф", "Палантин", "Ремень", "Очки", "Украшения",
        "Перчатки", "Зонт", "Другое",
    ],
    "headwear": [
        "Шапка", "Берет", "Кепка", "Бейсболка", "Панама",
        "Шляпа", "Козырёк", "Платок", "Бандана", "Другое",
    ],
    "onepiece": [
        "Платье", "Комбинезон", "Костюм", "Другое",
    ],
}

COLORS_RU: list[str] = [
    "Белый", "Чёрный", "Серый", "Бежевый", "Тёмно-синий",
    "Голубой", "Синий", "Красный", "Бордовый", "Розовый",
    "Зелёный", "Хаки", "Оливковый", "Коричневый", "Жёлтый",
    "Оранжевый", "Фиолетовый", "Бирюзовый", "Молочный", "Мультиколор",
]

SEASONS_RU: dict[str, str] = {
    "Все сезоны": "all",
    "Лето": "summer",
    "Зима": "winter",
    "Весна/осень": "demi",
}

FORMALITY_RU: dict[str, str] = {
    "Повседневный": "casual",
    "Офисный": "office",
    "Нарядный": "smart",
    "Спортивный": "sport",
}


def normalize_category(text: str) -> str | None:
    """Нормализует текст категории к каноническому значению."""
    return CATEGORY_ALIASES.get((text or "").strip().lower())


CATEGORY_NAME_RU: dict[str, str] = {
    "top": "Верх",
    "bottom": "Низ",
    "outerwear": "Верхняя одежда",
    "shoes": "Обувь",
    "accessory": "Аксессуары",
    "headwear": "Головные уборы",
    "onepiece": "Цельный образ",
}


def _fold_item_type(value: str) -> str:
    return " ".join(value.strip().lower().replace("_", " ").replace("-", " ").split())


def _typed(category: str, *names: str) -> dict[str, str]:
    return {_fold_item_type(name): category for name in names}


# Тип из распознавания → категория. Короткие признаки кроя («slim», «platform») сюда не входят.
ITEM_TYPE_CATEGORY: dict[str, str] = {}
ITEM_TYPE_CATEGORY.update(_typed(
    "top",
    "t-shirt", "tee", "shirt", "blouse", "polo", "tank top", "sweater", "pullover",
    "hoodie", "sweatshirt", "cardigan", "turtleneck", "crop top", "top", "vest",
    "tunic", "henley", "longsleeve", "long sleeve", "knit short sleeve",
    "tracksuit", "track jacket",
))
ITEM_TYPE_CATEGORY.update(_typed(
    "bottom",
    "jeans", "pants", "trousers", "shorts", "skirt", "leggings", "joggers", "chinos",
    "culottes", "cargo pants", "wide-leg pants", "slim pants", "straight pants",
    "flared pants", "midi skirt", "mini skirt", "maxi skirt", "sweatpants",
))
ITEM_TYPE_CATEGORY.update(_typed(
    "outerwear",
    "jacket", "coat", "blazer", "parka", "bomber", "bomber jacket", "denim jacket",
    "leather jacket", "down jacket", "puffer", "puffer jacket", "trench", "trench coat",
    "windbreaker", "raincoat", "fur coat", "overcoat", "shearling",
))
ITEM_TYPE_CATEGORY.update(_typed(
    "onepiece",
    "dress", "jumpsuit", "romper", "overall", "overalls", "sundress", "gown",
))
ITEM_TYPE_CATEGORY.update(_typed(
    "shoes",
    "sneakers", "boots", "ankle boots", "ankle_boots", "high boots", "knee boots",
    "knee-high boots", "combat boots", "sandals", "loafers", "heels", "flats",
    "mules", "slides", "slippers", "oxfords", "oxford", "derby", "pumps",
    "chelsea boots", "running shoes", "trainers", "flip flops", "espadrilles",
    "ugg boots", "uggs", "shoes", "shoe",
    "boot", "ботинок", "suede boot", "suede boots", "ankle boot",
    "кроссовки", "ботинки", "ботильоны", "сапоги", "лоферы", "туфли",
    "сандалии", "балетки", "мюли", "шлёпанцы", "тапочки", "оксфорды",
    "слипоны", "берцы", "лодочки", "челси", "угги", "вьетнамки", "эспадрильи",
))
ITEM_TYPE_CATEGORY.update(_typed(
    "accessory",
    "bag", "handbag", "backpack", "clutch", "belt", "scarf", "gloves", "sunglasses",
    "watch", "bracelet", "necklace", "earrings", "ring", "tie", "bow tie",
    "pocket square", "tote", "crossbody",
))
ITEM_TYPE_CATEGORY.update(_typed(
    "headwear",
    "hat", "cap", "beanie",
))


_SHOE_TOKENS = {
    "boot", "boots", "shoe", "shoes", "sneaker", "sneakers",
    "ботинок", "ботинки", "кроссовки", "лоферы", "туфли", "сандалии",
    "сапоги", "ботильоны", "кеды", "мокасины", "слипоны",
}
_SHOE_PREFIXES = ("ботин", "кроссов", "ботильон", "сапог")


def type_is_clearly_shoes(item_type: str | None) -> bool:
    """Тип явно про обувь, даже если в базе категория сохранилась как верх."""
    if category_from_item_type(item_type) == "shoes":
        return True
    folded = _fold_item_type(item_type or "")
    tokens = folded.split()
    if any(token in _SHOE_TOKENS for token in tokens):
        return True
    return any(token.startswith(prefix) for token in tokens for prefix in _SHOE_PREFIXES)


def category_from_item_type(item_type: str | None) -> str | None:
    """Категория, если тип вещи однозначно к ней относится."""
    if not item_type:
        return None
    folded = _fold_item_type(item_type)
    if not folded or folded == "unknown":
        return None
    return ITEM_TYPE_CATEGORY.get(folded)


def apply_recognized_category(chosen: str | None, item_type: str | None) -> tuple[str | None, str | None]:
    """Если распознанный тип относится к другой категории, сохраняем её.

    Второй элемент — фраза для ответа или None, если кнопку менять не нужно.
    """
    chosen_norm = normalize_category(chosen or "") or (chosen or None)
    detected = category_from_item_type(item_type)
    if not chosen_norm or not detected or detected == chosen_norm:
        return chosen_norm, None
    return detected, f"Положила в категорию {CATEGORY_NAME_RU.get(detected, detected)}"
