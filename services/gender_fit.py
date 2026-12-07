"""Подбор по полу зрителя."""

from __future__ import annotations

import re

_FEMALE_STEMS = (
    "dress", "skirt", "sundress", "gown", "legging", "blouse", "crop top",
    "bralette", "юбк", "плать", "сарафан", "леггинс", "блузк", "бралетт",
)
_MALE_STEMS = ("necktie", "bow tie", "галстук")
# «dress» как слово внутри мужской вещи, а не само платье.
_MALE_DRESS_PHRASE = re.compile(r"(?<!\w)dress\s+shirts?(?!\w)|(?<!\w)dress\s+shoes?(?!\w)")


def _stem_at_word_start(blob: str, stem: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(stem)}", blob) is not None


def item_fits_viewer(item: dict, gender: str | None) -> bool:
    """Мужской выбор без платьев, юбок и женских вещей. Женский — без явно мужских."""
    if gender not in ("male", "female"):
        return True
    hint = str(item.get("gender_hint") or "unknown").strip().lower()
    blob = " ".join(
        str(item.get(key) or "")
        for key in ("type", "display_name", "category")
    ).lower().replace("_", " ").replace("-", " ")
    if gender == "male":
        if hint == "male":
            return True
        if hint == "female":
            return False
        masked = _MALE_DRESS_PHRASE.sub(" ", blob)
        return not any(_stem_at_word_start(masked, stem) for stem in _FEMALE_STEMS)
    if hint == "male":
        return False
    return not any(stem in blob for stem in _MALE_STEMS)


def filter_for_viewer(items: list[dict], gender: str | None) -> list[dict]:
    if gender not in ("male", "female"):
        return list(items)
    return [item for item in items if item_fits_viewer(item, gender)]
