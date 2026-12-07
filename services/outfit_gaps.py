"""Что добавить к образу: 2–3 вещи, которых в нём нет."""

from __future__ import annotations


def _search_query(base: str, gender: str | None) -> str:
    """Без жёсткого «женский», пока пол не выбран."""
    if gender == "male":
        return f"{base} мужской"
    if gender == "female":
        return f"{base} женский"
    return base


def suggest_missing_pieces(
    slots: set[str] | list[str],
    issues: list[str] | None = None,
    season: str | None = None,
    gender: str | None = None,
) -> list[dict[str, str]]:
    """2–3 недостающие вещи. Слоты образа сюда не попадают."""
    present = {str(slot) for slot in slots if slot}
    notes = " ".join(issues or []).lower()
    ideas: list[tuple[str, str]] = []

    def add(title: str, query: str, *, skip_if: set[str] | None = None) -> None:
        if skip_if and skip_if & present:
            return
        if any(item[1] == query for item in ideas):
            return
        ideas.append((title, query))

    if "outerwear" not in present and (season == "winter" or "верхн" in notes or "пальто" in notes):
        add("Тёплое пальто", "пальто")
    if not ({"shoes"} & present):
        add("Обувь", "ботинки" if season == "winter" else "обувь")
    if not ({"top", "dress", "onepiece"} & present):
        add("Верх", "рубашка")
    if not ({"bottom", "dress", "onepiece"} & present):
        add("Низ", "брюки")
    if "акцент" in notes:
        add("Спокойная вещь", "однотонная рубашка", skip_if={"top", "dress", "onepiece"})
    if "принт" in notes:
        add("Однотонная вещь", "однотонный свитер", skip_if={"top"})
    if "фактур" in notes:
        add("Другая фактура", "хлопковая рубашка", skip_if={"top"})
    if "лета" in notes:
        add("Лёгкий слой", "лёгкая куртка")
    if not ({"accessory", "accessories"} & present):
        add("Аксессуар", "ремень")
    if "outerwear" not in present and season != "summer":
        add("Жакет", "жакет")
    if season == "winter":
        add("Шарф", "шарф", skip_if={"accessory", "accessories"})

    picked = ideas[:3]
    fillers = [("Шарф", "шарф"), ("Ремень", "ремень"), ("Сумка", "сумка")]
    for title, query in fillers:
        if len(picked) >= 2:
            break
        if any(item[1] == query for item in picked):
            continue
        picked.append((title, query))
    return [
        {"title": title, "query": _search_query(query, gender)}
        for title, query in picked[:3]
    ]
