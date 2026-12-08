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


def _alias_table() -> dict[str, str]:
    """Точные слова из кода и color_aliases из JSON. Ключи уже нормализованы."""
    table: dict[str, str] = {}
    for key, family in _COLOR_FAMILIES.items():
        table[_fold(key)] = family
    aliases = load_rules().get("color_aliases") or {}
    if isinstance(aliases, dict):
        for key, family in aliases.items():
            folded = _fold(key)
            if folded and isinstance(family, str) and family.strip():
                table[folded] = family.strip()
    return table


def normalize_color_family(primary_color: object) -> str | None:
    """Семейство цвета. Нет в таблице и алиасах — neutral, а не «плохо». Пусто — None."""
    folded = _fold(primary_color)
    if not folded or folded == "unknown":
        return None
    table = _alias_table()
    found = table.get(folded) or table.get(folded.replace(" ", "_"))
    if found:
        return found
    for key in sorted((item for item in table if len(item) >= 4), key=len, reverse=True):
        if key in folded:
            return table[key]
    return "neutral"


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
    if not family or family == "neutral":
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
    weather: dict | None = None,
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
        "season_weather": _season_component(present, season, issues, weather),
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
    neutrals = set(rules["color"]["neutrals"]) | set(rules["color"]["near_neutrals_soft"]) | {"neutral"}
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


_OPEN_SHOES = ("сандал", "босонож", "шлёпан", "шлепан", "сланц", "вьетнам", "sandal", "flip flop")
_WINTER_SHOES = ("угг", "ugg", "вален", "дутик", "унты", "пимы", "меховуш", "winter boot", "snow boot", "зимн")
_WARM_WORDS = (
    "свитер", "джемпер", "пуловер", "водолаз", "кардиган", "пальто", "пуховик",
    "шерст", "wool", "knit", "sweater", "coat", "parka", "парка", "худи",
)
_LIGHT_FAMILIES = {"white", "cream", "beige", "camel"}


def _item_text(item: dict) -> str:
    return " ".join(_fold(item.get(key)) for key in ("type", "display_name", "material", "shoe_style", "primary_color"))


def _open_summer_shoes(items: list[dict]) -> bool:
    for item in items:
        if _slot(item) != "shoes":
            continue
        text = _item_text(item)
        if any(token in text for token in _OPEN_SHOES):
            return True
    return False


def _winter_closed_shoes(items: list[dict]) -> bool:
    for item in items:
        if _slot(item) != "shoes":
            continue
        text = _item_text(item)
        if any(token in text for token in _WINTER_SHOES):
            return True
    return False


def _has_warm_layer(items: list[dict]) -> bool:
    for item in items:
        if _slot(item) == "outerwear":
            return True
        text = _item_text(item)
        if any(token in text for token in _WARM_WORDS):
            return True
    return False


def _light_suede(items: list[dict]) -> bool:
    for item in items:
        text = _item_text(item)
        material = _fold(item.get("material")).replace(" ", "")
        if "замш" not in text and "suede" not in text and material not in {"suede", "замша"}:
            continue
        lightness = _fold(item.get("lightness")).replace(" ", "")
        family = normalize_color_family(item.get("primary_color"))
        if lightness == "light" or family in _LIGHT_FAMILIES or "светл" in text or "молоч" in text:
            return True
    return False


def _cold_context(season: str, weather: dict | None) -> bool:
    if season == "winter":
        return True
    if not isinstance(weather, dict):
        return False
    temp = weather.get("temp_c")
    if isinstance(temp, bool) or not isinstance(temp, (int, float)):
        return False
    limit = float((load_rules().get("hat") or {}).get("winter_max_temp_c", 5))
    return float(temp) <= limit


def _season_penalties() -> dict:
    raw = (load_rules().get("season") or {}).get("penalties") or {}
    return raw if isinstance(raw, dict) else {}


def _season_component(items: list[dict], season: str, issues: list[str], weather: dict | None = None) -> float:
    value = 1.0
    penalties = _season_penalties()
    if season == "winter":
        if any(_slot(item) == "outerwear" for item in items):
            value = 1.0
        else:
            issues.append("Добавь верхнюю одежду на зиму — пальто, куртку или пуховик.")
            value = 0.45
    if season == "summer" and any(_heavy_outerwear(item) for item in items):
        issues.append("Для лета замени тяжёлую верхнюю одежду на что-то легче.")
        value = min(value, 0.2)
    if _cold_context(season, weather) and _open_summer_shoes(items):
        issues.append("В холод замени сандалии и босоножки на закрытую обувь.")
        value -= float(penalties.get("winter_open_shoes", 0.15))
    if _cold_context(season, weather) and not _has_warm_layer(items):
        issues.append("Добавь тёплый слой: свитер, кардиган или куртку.")
        value -= float(penalties.get("winter_no_warm_layer", 0.1))
    if season == "summer" and _winter_closed_shoes(items):
        issues.append("Летом замени зимнюю закрытую обувь на более лёгкую.")
        value -= float(penalties.get("summer_winter_shoes", 0.15))
    if isinstance(weather, dict) and weather.get("rain") is True:
        if _light_suede(items):
            issues.append("В дождь светлая замша промокнет: лучше другая пара.")
            value -= float(penalties.get("rain_light_suede", 0.2))
        if _open_summer_shoes(items):
            issues.append("В дождь открытая обувь промокнет.")
            value -= float(penalties.get("rain_open_shoes", 0.12))
    return max(0.05, min(1.0, value))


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


def _temperature(weather: dict | None) -> float | None:
    if not isinstance(weather, dict):
        return None
    temp = weather.get("temp_c")
    if isinstance(temp, bool) or not isinstance(temp, (int, float)):
        return None
    return float(temp)


def _headwear_text(item: dict) -> str:
    return " ".join(_fold(item.get(key)) for key in ("type", "display_name", "category"))


def _is_sun_hat(items: list[dict], markers: list) -> bool:
    folded = [_fold(token) for token in markers if _fold(token)]
    for item in items or []:
        text = _headwear_text(item)
        category = _fold(item.get("category")).replace(" ", "")
        looks_like_hat = category == "headwear" or any(
            token in text for token in ("шапк", "кепк", "панам", "шляп", "beanie", "cap", "hat")
        )
        if looks_like_hat and any(marker in text for marker in folded):
            return True
    return False


def hat_allowed(season, weather, occasion, outfit_items) -> bool:
    """Можно ли добавить шапку. Пороги и поводы лежат в разделе hat JSON."""
    rules = load_rules().get("hat") or {}
    code = str(occasion or "").strip()
    if code in set(rules.get("business_occasions") or []):
        return False
    if code in set(rules.get("evening_occasions") or []):
        return False
    name = _fold(season).replace(" ", "")
    temp = _temperature(weather if isinstance(weather, dict) else None)
    rain = isinstance(weather, dict) and weather.get("rain") is True
    if name == "winter":
        if temp is None:
            return True
        return temp <= float(rules.get("winter_max_temp_c", 5))
    if name == "demi":
        if rain:
            return True
        if temp is None:
            return False
        return temp <= float(rules.get("demi_max_temp_c", 8))
    if name == "summer":
        if code in set(rules.get("sport_occasions") or []):
            return True
        return _is_sun_hat(outfit_items, list(rules.get("sun_hat_markers") or []))
    return True


def rules_digest() -> list[str]:
    """До 10 коротких строк: одна и та же логика у кода и у промпта."""
    rules = load_rules()
    color = rules.get("color") or {}
    hat = rules.get("hat") or {}
    thresholds = (rules.get("scoring") or {}).get("thresholds") or {}
    vivid = color.get("max_non_neutral_colors", 2)
    winter_max = hat.get("winter_max_temp_c", 5)
    demi_max = hat.get("demi_max_temp_c", 8)
    lines = [
        f"Цвета: нейтральная база, ярких не больше {vivid}. Неизвестный цвет нейтрален.",
        "Один заметный принт. Чёрный с коричневым и тёмно-синим можно.",
        "Формальность близка к поводу, сильный разброс снижает балл.",
        "Офис и собеседование: без шорт, леггинсов, джоггеров и грубой обуви.",
        "Зима и холод: тёплый слой, без сандалий, шлёпанцев и босоножек.",
        "Лето: без тяжёлого верха и закрытой зимней обуви.",
        "Дождь: светлая замша и открытая обувь получают штраф.",
        f"Шапка зимой, если не теплее {winter_max}°C или градусы неизвестны.",
        f"Деми — шапка только до {demi_max}°C или в дождь. Лето — спорт или панама/кепка.",
        f"В деловой и вечерний повод шапку не бери. Порог показа {thresholds.get('show_if_score_gte', 60)}.",
    ]
    return lines[:10]
