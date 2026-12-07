"""Разделы шкафа для авто-раскладки и кнопки «Не туда»."""

from config.categories import CATEGORY_NAME_RU, category_from_item_type

DEFAULT_ITEM_NAME = "вещь без названия"

# Порядок кнопок «Куда положить?» / «Не туда».
PLACE_SECTIONS: tuple[tuple[str, str], ...] = (
    ("top", "Верх"),
    ("bottom", "Низ"),
    ("outerwear", "Верхняя одежда"),
    ("shoes", "Обувь"),
    ("accessory", "Аксессуары"),
    ("headwear", "Головные уборы"),
    ("onepiece", "Цельный образ"),
)

# Короткие подписи ряда разделов в гардеробе.
WARDROBE_FILTERS: tuple[tuple[str, str], ...] = (
    ("all", "Все"),
    ("top", "Верх"),
    ("bottom", "Низ"),
    ("outerwear", "Верхняя"),
    ("shoes", "Обувь"),
    ("accessory", "Аксессуары"),
    ("headwear", "Головные"),
)


def section_name(category: str | None) -> str:
    code = category or ""
    for key, label in PLACE_SECTIONS:
        if key == code:
            return label
    return CATEGORY_NAME_RU.get(code, code or "раздел")


def recognized_category(item_type: str | None) -> str | None:
    return category_from_item_type(item_type)


def item_display_name(raw: str | None) -> str:
    name = (raw or "").strip()
    return name or DEFAULT_ITEM_NAME


def placed_message(category: str, name: str) -> str:
    return f"Положила в {section_name(category)}: {item_display_name(name)}"


def moved_message(category: str) -> str:
    return f"Переложила в {section_name(category)}"


def _things_word(count: int) -> str:
    number = abs(int(count))
    if number % 10 == 1 and number % 100 != 11:
        return "вещь"
    if 2 <= number % 10 <= 4 and not 12 <= number % 100 <= 14:
        return "вещи"
    return "вещей"


def album_message(rows: list[tuple[str, str]]) -> str:
    lines = [f"Положила {len(rows)} {_things_word(len(rows))}:"]
    for index, (category, name) in enumerate(rows, start=1):
        lines.append(f"{index}. {section_name(category)}: {item_display_name(name)}")
    return "\n".join(lines)
