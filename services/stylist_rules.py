"""Оценка образа по правилам стилиста. Картинки не запрашивает."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

_RULES_PATH = Path(__file__).resolve().parents[1] / "config" / "stylist_rules.json"

_COLOR_FAMILIES = {
    "black": "black",
    "чёрный": "black",
    "черный": "black",
    "white": "white",
    "белый": "white",
    "gray": "gray",
    "grey": "gray",
    "серый": "gray",
    "светло-серый": "gray",
    "светло серый": "gray",
    "тёмно-серый": "gray",
    "темно-серый": "gray",
    "cream": "cream",
    "кремовый": "cream",
    "молочный": "cream",
    "beige": "beige",
    "бежевый": "beige",
    "camel": "camel",
    "верблюжий": "camel",
    "navy": "navy",
    "тёмно-синий": "navy",
    "темно-синий": "navy",
    "blue": "blue",
    "синий": "blue",
    "light blue": "light_blue",
    "light_blue": "light_blue",
    "голубой": "light_blue",
    "brown": "brown",
    "коричневый": "brown",
    "khaki": "khaki",
    "хаки": "khaki",
    "taupe": "taupe",
    "olive": "olive",
    "оливковый": "olive",
    "green": "green",
    "зелёный": "green",
    "зеленый": "green",
    "red": "red",
    "красный": "red",
    "burgundy": "burgundy",
    "бордовый": "burgundy",
    "винный": "burgundy",
    "pink": "pink",
    "розовый": "pink",
    "yellow": "yellow",
    "жёлтый": "yellow",
    "желтый": "yellow",
    "orange": "orange",
    "оранжевый": "orange",
    "purple": "purple",
    "фиолетовый": "purple",
    "сиреневый": "purple",
    "multicolor": "multicolor",
    "разноцветный": "multicolor",
}

_SHOE_DOWN = ("sneaker", "sneakers", "trainer", "кроссовк")
_SHOE_UP = ("loafer", "лофер", "heel", "туфл", "oxford", "pump", "chelsea", "челси")
_SPORT_KEYWORDS = ("sneaker", "trainer", "кроссовк", "кеды")
_HEAVY_OUTER = ("пуховик", "down", "puffer", "парка", "parka", "wool", "шерст")
_BIG_VOLUME = {"oversized", "relaxed"}
_SMALL_VOLUME = {"fitted"}
_SHINY = {"silk", "satin"}
_ROUGH_KNIT = {"knit", "wool"}

_REJECT_TEXT = {
    "missing_bottom_and_dress": "В образе нет низа и нет платья.",
    "duplicate_slot": "В одном слоте две вещи.",
    "office_forbidden_bottom": "Для офиса не подходят леггинсы, джоггеры или шорты.",
    "office_rough_shoes": "Для офиса не подходит грубая обувь или кроссовки.",
    "three_or_more_vivid_non_neutral_colors": "Слишком много разных ярких цветов.",
}

OFFICE_SHOE_MESSAGE = (
    "Для офиса в гардеробе нет подходящей обуви (туфли, лоферы, ботильоны). "
    "Добавь такую пару или выбери другой повод."
)


@dataclass
class ScoreResult:
    score: float | None
    rejected: bool
    reject_reason: str | None = None
    issues: list[str] = field(default_factory=list)
    components: dict[str, float] = field(default_factory=dict)


@dataclass
class SwapSuggestion:
    remove_id: int | None
    add_item: dict
    items: list[dict]
    score: ScoreResult


@lru_cache(maxsize=1)
def load_rules() -> dict:
    return json.loads(_RULES_PATH.read_text(encoding="utf-8"))


def show_threshold() -> int:
    return int(load_rules()["scoring"]["thresholds"]["show_if_score_gte"])


def llm_top_k() -> int:
    return int(load_rules()["scoring"]["thresholds"]["rerank_with_llm_top_k"])


def _fold(value: object) -> str:
    text = str(value or "").strip().lower().replace("_", " ").replace("-", " ")
    return " ".join(text.split())


def normalize_color_family(primary_color: object) -> str | None:
    folded = _fold(primary_color).replace(" ", " ")
    if not folded or folded == "unknown":
        return None
    if folded in _COLOR_FAMILIES:
        return _COLOR_FAMILIES[folded]
    underscored = folded.replace(" ", "_")
    return _COLOR_FAMILIES.get(underscored)


def _slot(item: dict) -> str | None:
    from services.outfit_generation_service import effective_category

    category = effective_category(item)
    if category == "onepiece":
        return "dress"
    if category == "accessory":
        return "accessories"
    return category


_PLAIN_BOOTS = ("ботинки", "ботинок", "boots", "boot")


def _keyword_in(text: str, keywords) -> bool:
    return any(token in text for token in (_fold(token) for token in keywords) if token)


def shoe_style(item: dict) -> str | None:
    """rough, sport, casual, smart или None, если это не обувь и стиль не задан."""
    explicit = _fold(item.get("shoe_style")).replace(" ", "")
    known = explicit in {"rough", "sport", "casual", "smart", "formal"}
    if explicit in {"rough", "sport", "casual", "smart"}:
        return explicit
    if explicit == "formal":
        return "smart"
    if _slot(item) != "shoes":
        return None
    rules = load_rules().get("shoes") or {}
    text = " ".join(
        _fold(item.get(key))
        for key in ("type", "display_name", "material")
    )
    if _keyword_in(text, rules.get("office_ok_markers") or []):
        return "smart"
    if any(token in text for token in _SPORT_KEYWORDS):
        return "sport"
    if _keyword_in(text, rules.get("rough_keywords") or []):
        return "rough"
    # Старые карточки без shoe_style от модели: просто «ботинки» — грубые для офиса.
    if not known and any(token in text for token in _PLAIN_BOOTS):
        return "rough"
    return None


def office_shoe_message(items: list[dict], occasion: str) -> str | None:
    from services.outfit_generation_service import _OFFICE_OCCASIONS

    if occasion not in _OFFICE_OCCASIONS:
        return None
    shoes = [item for item in items if _slot(item) == "shoes"]
    if not shoes:
        return None
    if any(shoe_style(item) not in {"rough", "sport"} for item in shoes):
        return None
    return OFFICE_SHOE_MESSAGE


def formality_level_of(item: dict) -> int | None:
    rules = load_rules()
    raw = item.get("formality_level")
    level: int | None = None
    if isinstance(raw, bool):
        level = None
    elif isinstance(raw, int) and 1 <= raw <= 5:
        level = raw
    elif isinstance(raw, str) and raw.strip().isdigit():
        number = int(raw.strip())
        level = number if 1 <= number <= 5 else None
    if level is None:
        legacy = rules["formality"]["legacy_map"]
        name = _fold(item.get("formality"))
        if name in legacy:
            level = int(legacy[name])
    style = shoe_style(item)
    if style == "sport":
        return 1
    if style == "rough":
        return min(2, level or 2)
    if style == "smart":
        if level is None:
            return 4
        return max(1, min(5, level + 1))
    if style == "casual":
        return level or 2
    delta = _shoe_delta(item)
    if level is None:
        if delta < 0:
            return 1
        if delta > 0:
            return 4
        return None
    return max(1, min(5, level + delta))


def _shoe_delta(item: dict) -> int:
    if _slot(item) != "shoes":
        return 0
    text = f"{_fold(item.get('type'))} {_fold(item.get('display_name'))}"
    if any(token in text for token in _SHOE_DOWN):
        return -1
    if any(token in text for token in _SHOE_UP):
        return 1
    return 0


def _family_of(item: dict) -> str | None:
    return normalize_color_family(item.get("primary_color"))


def _is_vivid(family: str | None, rules: dict) -> bool:
    if not family:
        return False
    neutrals = set(rules["color"]["neutrals"])
    soft = set(rules["color"]["near_neutrals_soft"])
    return family not in neutrals and family not in soft


def _analogous(families: set[str], rules: dict) -> bool:
    if len(families) <= 1:
        return True
    for group in rules["color"]["analogous_groups"]:
        if families <= set(group):
            return True
    return False


def _noticeable_print(item: dict) -> bool:
    pattern = _fold(item.get("pattern")).replace(" ", "")
    if pattern in {"", "unknown", "solid", "none"}:
        return False
    scale = _fold(item.get("pattern_scale")).replace(" ", "")
    if scale in {"none", "small"}:
        return False
    if scale in {"medium", "large"}:
        return True
    return pattern in {"print", "check", "stripe"}


def _heavy_outerwear(item: dict) -> bool:
    if _slot(item) != "outerwear":
        return False
    text = " ".join(
        _fold(item.get(key))
        for key in ("type", "display_name", "material", "season")
    )
    return any(token in text for token in _HEAVY_OUTER)


def _reject(reason: str) -> ScoreResult:
    return ScoreResult(
        score=None,
        rejected=True,
        reject_reason=reason,
        issues=[_REJECT_TEXT.get(reason, reason)],
    )


def score_outfit(
    items: list[dict],
    *,
    occasion: str,
    season: str,
    liked_file_ids: set[str] | None = None,
    recently_used: set[str] | None = None,
) -> ScoreResult:
    rules = load_rules()
    weights = rules["scoring"]["weights"]
    present = [item for item in items if item]
    slots: dict[str, list[dict]] = {}
    for item in present:
        slot = _slot(item)
        if not slot:
            continue
        slots.setdefault(slot, []).append(item)
    for slot, grouped in slots.items():
        if len(grouped) > 1:
            return _reject("duplicate_slot")
    if not slots.get("bottom") and not slots.get("dress"):
        return _reject("missing_bottom_and_dress")

    from services.outfit_generation_service import _OFFICE_OCCASIONS, is_office_forbidden_bottom

    if occasion in _OFFICE_OCCASIONS and any(is_office_forbidden_bottom(item) for item in present):
        return _reject("office_forbidden_bottom")
    if occasion in _OFFICE_OCCASIONS and any(
        _slot(item) == "shoes" and shoe_style(item) in {"rough", "sport"} for item in present
    ):
        return _reject("office_rough_shoes")

    families = [family for family in (_family_of(item) for item in present) if family]
    vivid = {family for family in families if _is_vivid(family, rules)}
    if len(vivid) >= 3:
        return _reject("three_or_more_vivid_non_neutral_colors")

    issues: list[str] = []
    components = {
        "color_palette": _color_component(present, families, vivid, rules, issues),
        "formality_match": _formality_component(present, occasion, rules, issues),
        "silhouette_balance": _silhouette_component(slots, issues),
        "season_weather": _season_component(present, season, issues),
        "texture_variety": _texture_component(present, issues),
        "novelty_and_likes": _novelty_component(present, liked_file_ids, recently_used),
    }
    total = 0.0
    weighted: dict[str, float] = {}
    for name, weight in weights.items():
        part = round(float(components.get(name, 0.0)) * float(weight), 2)
        weighted[name] = part
        total += part
    return ScoreResult(
        score=round(total, 2),
        rejected=False,
        issues=issues,
        components=weighted,
    )


def _color_component(
    items: list[dict],
    families: list[str],
    vivid: set[str],
    rules: dict,
    issues: list[str],
) -> float:
    """Монохром выше одного акцента, один акцент выше двух несвязанных ярких цветов."""
    neutrals = set(rules["color"]["neutrals"]) | set(rules["color"]["near_neutrals_soft"])
    unique = set(families)
    if not unique or unique <= neutrals:
        value = 1.0
    elif len(vivid) <= 1:
        value = 0.86
    elif len(vivid) == 2 and _analogous(vivid, rules):
        value = 0.72
    else:
        value = 0.22
        issues.append("Оставь один яркий акцент, второй замени на спокойный цвет.")
    if len(vivid) == 1:
        accent = next(iter(vivid))
        slots = [_slot(item) for item in items if _family_of(item) == accent]
        if len(slots) >= 2 and any(slot in {"shoes", "accessories"} for slot in slots):
            value = min(1.0, value + 0.08)
    prints = [item for item in items if _noticeable_print(item)]
    if len(prints) >= 2:
        value *= 0.65
        issues.append("Оставь один крупный принт, второй замени на однотонную вещь.")
    return value


def _formality_component(items: list[dict], occasion: str, rules: dict, issues: list[str]) -> float:
    """Плавный штраф: расстояние до уровня повода и лишний разброс между вещами."""
    levels = [level for level in (formality_level_of(item) for item in items) if level is not None]
    if not levels:
        return 1.0
    spread = max(levels) - min(levels)
    targets = rules["formality"]["occasion_targets"].get(occasion)
    squared: list[int] = []
    if targets:
        low, high = int(targets[0]), int(targets[1])
        for level in levels:
            if level < low:
                distance = low - level
            elif level > high:
                distance = level - high
            else:
                distance = 0
            squared.append(distance * distance)
    # Худшая вещь, а не среднее: лишние спокойные вещи не прячут кроссовки.
    worst_distance = max(squared) if squared else 0.0
    extra_spread = max(0, spread - int(rules["formality"]["max_spread"]))
    penalty = 0.18 * worst_distance + 0.28 * extra_spread
    if extra_spread:
        issues.append("Сблизь вещи по случаю: замени более строгую или более свободную.")
    elif worst_distance >= 1:
        issues.append("Для этого повода лучше чуть ближе по настроению: замени одну вещь.")
    return max(0.05, 1.0 - penalty)


def _silhouette_component(slots: dict[str, list[dict]], issues: list[str]) -> float:
    top = (slots.get("top") or [None])[0]
    bottom = (slots.get("bottom") or [None])[0]
    if not top or not bottom:
        return 1.0
    top_volume = _fold(top.get("fit_volume")).replace(" ", "")
    bottom_volume = _fold(bottom.get("fit_volume")).replace(" ", "")
    if top_volume not in _BIG_VOLUME | _SMALL_VOLUME | {"regular"} or bottom_volume not in _BIG_VOLUME | _SMALL_VOLUME | {"regular"}:
        return 1.0
    if not top_volume or top_volume == "unknown" or not bottom_volume or bottom_volume == "unknown":
        return 1.0
    if top_volume in _BIG_VOLUME and bottom_volume in _BIG_VOLUME:
        issues.append("Объёмный верх лучше сочетать с более прямым низом.")
        return 0.15
    if (top_volume in _BIG_VOLUME and bottom_volume in _SMALL_VOLUME) or (
        top_volume in _SMALL_VOLUME and bottom_volume in _BIG_VOLUME | {"regular"}
    ):
        return 1.0
    return 0.8


def _season_component(items: list[dict], season: str, issues: list[str]) -> float:
    has_outer = any(_slot(item) == "outerwear" for item in items)
    if season == "winter":
        if has_outer:
            return 1.0
        issues.append("Добавь верхнюю одежду на зиму — пальто, куртку или пуховик.")
        return 0.45
    if season == "summer" and any(_heavy_outerwear(item) for item in items):
        issues.append("Для лета замени тяжёлую верхнюю одежду на что-то легче.")
        return 0.2
    return 1.0


def _texture_component(items: list[dict], issues: list[str]) -> float:
    materials = []
    for item in items:
        material = _fold(item.get("material")).replace(" ", "")
        if material and material != "unknown":
            materials.append(material)
    if len(materials) < 2:
        return 0.8
    shiny = sum(1 for material in materials if material in _SHINY)
    rough = sum(1 for material in materials if material in _ROUGH_KNIT)
    if shiny >= 2 or rough >= 2:
        issues.append("Добавь другую фактуру, чтобы вещи не сливались.")
        return 0.25
    if len(set(materials)) >= 2:
        return 1.0
    return 0.7


def _file_ids(item: dict) -> set[str]:
    found = set()
    for key in ("processed_file_id", "telegram_file_id"):
        value = item.get(key)
        if isinstance(value, str) and value:
            found.add(value)
    return found


def _novelty_component(
    items: list[dict],
    liked_file_ids: set[str] | None,
    recently_used: set[str] | None,
) -> float:
    liked = liked_file_ids or set()
    recent = recently_used or set()
    value = 0.7
    ids = set().union(*(_file_ids(item) for item in items)) if items else set()
    if liked and ids & liked:
        value += 0.3
    if recent and ids & recent:
        value -= 0.35
    return max(0.0, min(1.0, value))


def explain_score(result: ScoreResult) -> str:
    if result.rejected:
        return " ".join(result.issues) or "Образ не проходит проверку стилиста."
    if result.issues:
        return " ".join(result.issues[:2])
    notes = []
    if result.components.get("color_palette", 0) >= 24:
        notes.append("Цвета держатся на спокойной базе.")
    if result.components.get("formality_match", 0) >= 18:
        notes.append("Формальность подходит поводу.")
    if result.components.get("silhouette_balance", 0) >= 14:
        notes.append("Силуэт уравновешен.")
    return " ".join(notes) or "Образ собран из твоих вещей."


def suggest_one_swap(
    outfit_items: list[dict],
    wardrobe: list[dict],
    *,
    occasion: str,
    season: str,
    base_item_id: int | None = None,
    liked_file_ids: set[str] | None = None,
    recently_used: set[str] | None = None,
) -> SwapSuggestion | None:
    current = [item for item in outfit_items if item]
    if not current:
        return None
    baseline = score_outfit(
        current,
        occasion=occasion,
        season=season,
        liked_file_ids=liked_file_ids,
        recently_used=recently_used,
    )
    baseline_score = -1.0 if baseline.score is None else float(baseline.score)
    best: SwapSuggestion | None = None
    best_gain = 0.0
    used_ids = {item.get("id") for item in current if item.get("id") is not None}
    for index, item in enumerate(current):
        if base_item_id is not None and item.get("id") == base_item_id:
            continue
        slot = _slot(item)
        if not slot:
            continue
        for candidate in wardrobe:
            if candidate.get("id") in used_ids or _slot(candidate) != slot:
                continue
            trial = list(current)
            trial[index] = candidate
            scored = score_outfit(
                trial,
                occasion=occasion,
                season=season,
                liked_file_ids=liked_file_ids,
                recently_used=recently_used,
            )
            trial_score = -1.0 if scored.score is None else float(scored.score)
            gain = trial_score - baseline_score
            if gain > best_gain:
                best_gain = gain
                best = SwapSuggestion(
                    remove_id=item.get("id"),
                    add_item=candidate,
                    items=trial,
                    score=scored,
                )
    return best
