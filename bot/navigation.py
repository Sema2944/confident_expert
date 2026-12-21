"""Тексты главного меню и старых нижних кнопок."""

WARDROBE_MENU_TEXT = "🗄 Мой гардероб"
INVITE_MENU_TEXT = "👭 Пригласить подругу"

# Старая нижняя кнопка. Её по-прежнему открываем, пока человек не обновил клавиатуру.
LEGACY_WARDROBE_TEXTS: tuple[str, ...] = (
    "👗 Мой гардероб",
    "🧺 Мой гардероб",
    "🧺 Гардероб",
)

MAIN_MENU_TEXTS: tuple[str, ...] = (
    "✨ Собрать образ",
    "📸 Добавить вещь",
    WARDROBE_MENU_TEXT,
    *LEGACY_WARDROBE_TEXTS,
    "💊 Капсулы",
    "🔥 Тренды",
    "💎 Подписка",
    INVITE_MENU_TEXT,
)

# Эти подписи больше не ведут в подменю и не должны попадать в город, цену или имя.
ALWAYS_LEGACY_TEXTS: tuple[str, ...] = (
    "⚙️ Ещё",
    "Ещё",
    "🏠 Меню",
    "Меню",
    "Дополнительные функции",
)

# Старые reply-кнопки. В активном шаге категории или повода их по-прежнему понимает этот шаг.
STALE_REPLY_TEXTS: tuple[str, ...] = (
    "👕 Верх",
    "👖 Низ",
    "🧥 Верхняя одежда",
    "👟 Обувь",
    "🧢 Аксессуары",
    "👔 Цельный образ",
    "❄️ Зима",
    "🍂 Весна/осень",
    "☀️ Лето",
    "🏢 Работа/офис",
    "💼 Собеседование",
    "💕 Свидание",
    "🎉 Вечеринка",
    "🚶 Прогулка",
    "🏃 Спорт",
)

USER_ERROR_TEXT = "Сервис отвечает медленно, попробуй ещё раз через минуту"
USER_ERROR_TEXT_GENERIC = "Не получилось, попробуй ещё раз через минуту"
MENU_UPDATED_TEXT = "Меню обновилось"


def is_main_menu_text(text: str | None) -> bool:
    return (text or "").strip() in MAIN_MENU_TEXTS


def is_always_legacy_text(text: str | None) -> bool:
    return (text or "").strip() in ALWAYS_LEGACY_TEXTS


def is_stale_reply_text(text: str | None) -> bool:
    return (text or "").strip() in STALE_REPLY_TEXTS


def is_navigation_text(text: str | None) -> bool:
    raw = (text or "").strip()
    return raw in MAIN_MENU_TEXTS or raw in ALWAYS_LEGACY_TEXTS or raw in STALE_REPLY_TEXTS
