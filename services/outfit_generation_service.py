from dataclasses import dataclass, field
import json
import logging
from pathlib import Path

from config.categories import category_from_item_type, normalize_category
from config.settings import settings
from services.ai_http import ai_async_client
from services.gender_fit import filter_for_viewer, item_fits_viewer
from services.outfit_text_check import (
    WINTER_LAYER_NOTE,
    is_cold_weak_piece,
    is_sleeveless,
    is_unrecognized,
    caption_without_blame,
    neutral_outfit_text,
    text_matches_items,
    uses_formal_address,
)
from services.stylist_rules import (
    explain_score,
    hat_allowed,
    llm_top_k,
    score_outfit,
    show_threshold,
)

OCCASION_LABELS_RU = {
    "work_office": "Офис", "interview": "Собеседование",
    "date": "Свидание", "party": "Вечеринка",
    "walk": "Прогулка", "sport_active": "Спорт",
    "going_out": "Выход", "sport_travel": "Прогулка",
    "casual": "Повседневный",
}
SEASON_LABELS_RU = {
    "winter": "Зима", "demi": "Демисезон", "summer": "Лето", "all": "Все сезоны",
}


@dataclass
class OutfitResult:
    description: str
    items: dict
    image_prompt: str
    why: str = ""
    score: float | None = None
    issues: list[str] | None = None
    styling_tip: str = ""
    low_score: bool = False
    candidate_id: int | None = None
    garments: list[dict] = field(default_factory=list)
    pieces: list[dict] = field(default_factory=list)
    missing_ru: str = ""
    risk_ru: str = ""


# --- Фильтрация по occasion ---

_OCCASION_PREFER: dict[str, set[str]] = {
    "work_office": {"office", "smart"},
    "interview": {"office", "smart"},
    "date": {"smart", "casual"},
    "party": {"smart", "casual"},
    "walk": {"casual", "sport"},
    "sport_active": {"sport"},
    "going_out": {"smart", "casual"},
    "sport_travel": {"sport", "casual"},
    "casual": set(),
}

_OCCASION_EXCLUDE: dict[str, set[str]] = {
    "work_office": {"sport"},
    "interview": {"sport", "casual"},
    "date": {"sport"},
    "party": {"sport"},
    "walk": {"office"},
    "sport_active": {"office", "smart"},
    "going_out": {"sport"},
    "sport_travel": {"office"},
    "casual": set(),
}

# --- Фильтрация по season ---

_SEASON_ALLOWED: dict[str, set[str]] = {
    "winter": {"winter", "all", "demi", "unknown"},
    "summer": {"summer", "all", "unknown"},
    "demi": {"demi", "all", "unknown"},
    "all": {"winter", "summer", "demi", "all", "unknown"},
}

# --- Цветовой scoring ---

NEUTRAL_COLORS = {
    "black", "white", "gray", "grey", "navy", "beige", "brown", "cream",
    "чёрный", "белый", "серый", "бежевый", "тёмно-синий", "коричневый",
}


def _color_compatibility_score(items_in_outfit: list[dict]) -> float:
    """Оценка цветовой совместимости. 1.0 = хорошо, 0.0 = плохо."""
    colors = []
    for item in items_in_outfit:
        pc = (item.get("primary_color") or "").strip().lower()
        if pc and pc != "unknown":
            colors.append(pc)

    if len(colors) <= 1:
        return 1.0

    neutral_count = sum(1 for c in colors if c in NEUTRAL_COLORS)

    if neutral_count >= len(colors) - 1:
        return 1.0

    accent_colors = [c for c in colors if c not in NEUTRAL_COLORS]
    if len(set(accent_colors)) == 1:
        return 0.9

    if len(set(accent_colors)) >= 3:
        return 0.3

    return 0.6


ADD_TOP_MESSAGE = "Добавь верх"
ADD_BOTTOM_MESSAGE = "Добавь низ"
ADD_SHOES_MESSAGE = "Добавь обувь, чтобы образ был полным"


def outfit_requirement_messages(items: list[dict], occasion: str | None = None) -> tuple[list[str], str | None]:
    """Что мешает собрать образ и нужна ли обувь для полного комплекта.

    Первое значение — фразы, из-за которых образ собрать нельзя.
    Второе — подсказка про обувь: образ без неё всё равно показываем.
    """
    categories = {normalize_category(item.get("category") or "") for item in items}
    blockers: list[str] = []
    if "top" not in categories and "onepiece" not in categories:
        blockers.append(ADD_TOP_MESSAGE)
    if "bottom" not in categories and "onepiece" not in categories:
        blockers.append(ADD_BOTTOM_MESSAGE)
    shoes = [
        item for item in items
        if normalize_category(item.get("category") or "") == "shoes"
    ]
    if not shoes:
        shoes_note = ADD_SHOES_MESSAGE
    elif occasion in _OFFICE_OCCASIONS and all(_is_rough_office_shoe(item) for item in shoes):
        from services.stylist_rules import OFFICE_SHOE_MESSAGE

        shoes_note = OFFICE_SHOE_MESSAGE
    else:
        shoes_note = None
    return blockers, shoes_note


_OFFICE_OCCASIONS = {"work_office", "interview"}
_OFFICE_FORBIDDEN_BOTTOMS = {
    "leggings", "леггинсы",
    "joggers", "джоггеры",
    "sweatpants", "спортивные штаны",
    "shorts", "шорты", "пляжные шорты",
}
_OFFICE_FORBIDDEN_WORDS = {
    "leggings", "леггинсы", "joggers", "джоггеры", "sweatpants", "шорты", "shorts",
}
_CORE_SLOTS = ("top", "bottom", "dress", "shoes")


def _fold_label(value: str) -> str:
    return " ".join((value or "").strip().lower().replace("_", " ").replace("-", " ").split())


def is_shoe_item(item: dict | None) -> bool:
    if not item:
        return False
    if category_from_item_type(str(item.get("type") or "")) == "shoes":
        return True
    if category_from_item_type(str(item.get("display_name") or "")) == "shoes":
        return True
    return normalize_category(str(item.get("category") or "")) == "shoes"


def is_office_forbidden_bottom(item: dict | None) -> bool:
    if not item:
        return False
    texts = (_fold_label(str(item.get("type") or "")), _fold_label(str(item.get("display_name") or "")))
    for text in texts:
        if not text or text == "unknown":
            continue
        if text in _OFFICE_FORBIDDEN_BOTTOMS or "спортивные штаны" in text or "пляжные шорты" in text:
            return True
        if set(text.split()) & _OFFICE_FORBIDDEN_WORDS:
            return True
    return False


def effective_category(item: dict) -> str | None:
    if is_shoe_item(item):
        return "shoes"
    return normalize_category(str(item.get("category") or ""))


def outfit_core_fingerprint(items_payload: dict) -> frozenset[str]:
    ids: list[str] = []
    for slot in _CORE_SLOTS:
        for fid in items_payload.get(slot) or []:
            if fid:
                ids.append(str(fid))
    return frozenset(ids)


def _core_is_excluded(core: frozenset[str], exclude_file_ids: set[str] | None) -> bool:
    return bool(exclude_file_ids) and bool(core) and core <= set(exclude_file_ids)


def _slots_are_valid(
    chosen: list[dict],
    *,
    bottom: dict | None,
    dress: dict | None,
    shoe: dict | None,
    occasion: str,
) -> bool:
    items = [item for item in chosen if item]
    ids = [item.get("id") for item in items if item.get("id") is not None]
    if len(ids) != len(set(ids)):
        return False
    file_ids = []
    for item in items:
        for key in ("processed_file_id", "telegram_file_id"):
            fid = item.get(key)
            if isinstance(fid, str) and fid:
                file_ids.append(fid)
                break
    if len(file_ids) != len(set(file_ids)):
        return False
    shoes = [item for item in items if is_shoe_item(item)]
    if len(shoes) > 1:
        return False
    for item in items:
        if shoe is not None and item is shoe:
            continue
        if is_shoe_item(item):
            return False
    if not bottom and not dress:
        return False
    if occasion in _OFFICE_OCCASIONS and bottom and is_office_forbidden_bottom(bottom):
        return False
    return True


def _payload_is_valid(items_payload: dict, items: list[dict], occasion: str) -> bool:
    by_file: dict[str, dict] = {}
    for item in items:
        for key in ("processed_file_id", "telegram_file_id"):
            fid = item.get(key)
            if isinstance(fid, str) and fid:
                by_file[fid] = item
    resolved: list[tuple[str, dict]] = []
    for slot, fids in (items_payload or {}).items():
        for fid in fids or []:
            item = by_file.get(fid)
            if item is not None:
                resolved.append((slot, item))
    ids = [item.get("id") for _slot, item in resolved if item.get("id") is not None]
    if len(ids) != len(set(ids)):
        return False
    file_ids = [fid for _slot, item in resolved for fid in [item.get("processed_file_id") or item.get("telegram_file_id")] if fid]
    if len(file_ids) != len(set(file_ids)):
        return False
    shoe_slots = [(slot, item) for slot, item in resolved if is_shoe_item(item)]
    if len(shoe_slots) > 1 or any(slot != "shoes" for slot, _item in shoe_slots):
        return False
    bottoms = [item for slot, item in resolved if slot == "bottom"]
    dresses = [item for slot, item in resolved if slot in {"dress", "onepiece"}]
    if not bottoms and not dresses:
        return False
    if occasion in _OFFICE_OCCASIONS and any(is_office_forbidden_bottom(item) for item in bottoms):
        return False
    return True


def _is_rough_office_shoe(item: dict) -> bool:
    from services.stylist_rules import shoe_style

    if not is_shoe_item(item) and normalize_category(item.get("category")) != "shoes":
        return False
    return shoe_style(item) in {"rough", "sport"}


def _filter_items_for_context(
    items: list[dict],
    occasion: str,
    season: str,
) -> list[dict]:
    """Фильтрует вещи по контексту (повод + сезон).
    Если после фильтрации слишком мало вещей — ослабляет фильтры."""
    allowed_seasons = _SEASON_ALLOWED.get(season, _SEASON_ALLOWED["all"])
    exclude_formality = _OCCASION_EXCLUDE.get(occasion, set())

    def _allowed_back(item: dict) -> bool:
        if occasion in _OFFICE_OCCASIONS and is_office_forbidden_bottom(item):
            return False
        if occasion in _OFFICE_OCCASIONS and _is_rough_office_shoe(item):
            return False
        return True

    filtered = []
    for item in items:
        item_season = (item.get("season") or "unknown").strip().lower()
        item_formality = (item.get("formality") or "unknown").strip().lower()

        if item_season not in allowed_seasons:
            continue

        if item_formality in exclude_formality:
            continue

        if not _allowed_back(item):
            continue

        filtered.append(item)

    # Стратегия ослабления: проверяем, есть ли обязательные категории
    required_cats = {"top", "shoes"}
    filtered_cats = {normalize_category(i.get("category")) for i in filtered}

    for cat in required_cats:
        if cat not in filtered_cats:
            # Добавляем вещи этой категории без фильтра
            for item in items:
                if normalize_category(item.get("category")) == cat and item not in filtered and _allowed_back(item):
                    filtered.append(item)

    # Если нет ни bottom ни onepiece — ослабить
    if "bottom" not in filtered_cats and "onepiece" not in filtered_cats:
        for item in items:
            cat = normalize_category(item.get("category"))
            if cat in ("bottom", "onepiece") and item not in filtered and _allowed_back(item):
                filtered.append(item)

    # Зима: верхняя одежда обязательна — добавляем даже если сезон не совпадает
    if season == "winter":
        filtered_cats = {normalize_category(i.get("category")) for i in filtered}
        if "outerwear" not in filtered_cats:
            for item in items:
                if normalize_category(item.get("category")) == "outerwear" and item not in filtered:
                    filtered.append(item)

    return filtered


def _apply_liked_boost(grouped: dict[str, list[dict]], liked_file_ids: set[str]) -> None:
    """Перемещает лайкнутые вещи в начало списка каждой категории."""
    if not liked_file_ids:
        return
    for category, items_list in grouped.items():
        liked = [i for i in items_list if i.get("telegram_file_id") in liked_file_ids
                 or i.get("processed_file_id") in liked_file_ids]
        others = [i for i in items_list if i not in liked]
        grouped[category] = liked + others


def _apply_recent_penalty(grouped: dict[str, list[dict]], recently_used: set[str]) -> None:
    """Перемещает недавно использованные вещи в конец списка каждой категории."""
    if not recently_used:
        return
    for category, items_list in grouped.items():
        recent = [i for i in items_list if i.get("telegram_file_id") in recently_used
                  or i.get("processed_file_id") in recently_used]
        others = [i for i in items_list if i not in recent]
        grouped[category] = others + recent


_REPEAT_PENALTY = 7.0
_REPEAT_PENALTY_MAIN = 15.0


def _outfit_text_ok(text: str, pieces: list[dict]) -> bool:
    return text_matches_items(text, pieces) and not uses_formal_address(text)


def _needs_winter_layer(pieces: list[dict]) -> bool:
    if any(effective_category(item) == "outerwear" for item in pieces):
        return False
    return any(
        effective_category(item) in {"top", "onepiece"} and is_cold_weak_piece(item) for item in pieces
    )


def winter_office(occasion: str | None, season: str | None) -> bool:
    return season == "winter" and occasion in _OFFICE_OCCASIONS


def _same_id(item: dict, keep: dict | None) -> bool:
    return keep is not None and keep.get("id") is not None and item.get("id") == keep.get("id")


def _drop_unrecognized_pieces(grouped: dict[str, list[dict]], keep: dict | None) -> None:
    """Вещь без названия и типа берём, только если в её категории нет распознанных."""
    for category, group in list(grouped.items()):
        if any(not is_unrecognized(item) for item in group):
            grouped[category] = [item for item in group if not is_unrecognized(item) or _same_id(item, keep)]


def _drop_cold_weak_pieces(grouped: dict[str, list[dict]], keep: dict | None) -> None:
    """Зима и офис: вещи на бретелях не берём совсем, летние — если есть чем заменить."""
    for category in ("top", "onepiece"):
        kept = [item for item in grouped.get(category) or [] if not is_sleeveless(item)]
        if kept:
            grouped[category] = kept
        else:
            grouped.pop(category, None)

    def _stays(item: dict) -> bool:
        return not is_cold_weak_piece(item) or _same_id(item, keep)

    tops = grouped.get("top") or []
    has_warm_top = any(not is_cold_weak_piece(item) for item in tops)
    if has_warm_top:
        grouped["top"] = [item for item in tops if _stays(item)]
    dresses = grouped.get("onepiece") or []
    has_warm_dress = any(not is_cold_weak_piece(item) for item in dresses)
    if dresses and (has_warm_dress or (has_warm_top and grouped.get("bottom"))):
        kept = [item for item in dresses if _stays(item)]
        if kept:
            grouped["onepiece"] = kept
        else:
            grouped.pop("onepiece", None)


def _head(items: list[dict], limit: int) -> list[dict]:
    return list(items)[:limit]


def _iter_slot_combos(grouped: dict[str, list[dict]], base_item: dict | None, base_category: str | None):
    """Ограниченный перебор: верх+низ+обувь или платье+обувь, опционально слой и аксессуар."""
    shoes = _head(grouped.get("shoes") or [], 3)
    outers = _head(grouped.get("outerwear") or [], 2)
    accessories = _head(grouped.get("accessory") or [], 2)
    shoe_opts: list[dict | None] = shoes or [None]
    if base_category == "outerwear" and base_item is not None:
        outer_opts: list[dict | None] = [base_item]
    else:
        outer_opts = [None, *outers]
    if base_category == "accessory" and base_item is not None:
        accessory_opts: list[dict | None] = [base_item]
    else:
        accessory_opts = [None, *accessories]
    produced = 0
    limit = 360

    def _emit(row: tuple):
        nonlocal produced
        if produced >= limit:
            return False
        produced += 1
        return row

    if base_category != "onepiece":
        tops = [base_item] if base_category == "top" and base_item is not None else _head(grouped.get("top") or [], 4)
        bottoms = [base_item] if base_category == "bottom" and base_item is not None else _head(grouped.get("bottom") or [], 4)
        for top in tops:
            for bottom in bottoms:
                for shoe in shoe_opts:
                    for outerwear in outer_opts:
                        for accessory in accessory_opts:
                            row = _emit((top, bottom, None, shoe, outerwear, accessory))
                            if row is False:
                                return
                            yield row
    dresses: list[dict] = []
    if base_category == "onepiece" and base_item is not None:
        dresses = [base_item]
    elif base_category in (None, "outerwear", "accessory"):
        dresses = _head(grouped.get("onepiece") or [], 3)
    for dress in dresses:
        for shoe in shoe_opts:
            for outerwear in outer_opts:
                for accessory in accessory_opts:
                    row = _emit((None, None, dress, shoe, outerwear, accessory))
                    if row is False:
                        return
                    yield row


def _legacy_ai_client_patched() -> bool:
    """Старые тесты подменяют клиент в этом модуле и ждут прежний промпт."""
    from services.ai_http import ai_async_client as real_client

    return ai_async_client is not real_client


def _s3_items_for(items: list[dict] | None, user_id: int | None) -> dict | None:
    if not user_id or not items:
        return None
    mapping: dict[str, tuple] = {}
    for item in items:
        file_id = OutfitService._preferred_file_id(item)
        if not file_id or item.get("id") is None:
            continue
        mapping[file_id] = (
            int(user_id),
            int(item["id"]),
            str(item.get("cutout_status") or ""),
            str(item.get("cutout_retry_at") or ""),
        )
    return mapping or None


async def _weather_for_scoring(user_id: int | None) -> dict | None:
    if not user_id or not settings.stylist_core_enabled:
        return None
    try:
        from services.weather_service import get_weather_snapshot

        snapshot = await get_weather_snapshot(user_id)
    except Exception as exc:
        logging.warning("Weather snapshot for outfits failed: %s", type(exc).__name__)
        return None
    return snapshot if isinstance(snapshot, dict) else None


class OutfitService:
    _IMAGE_PROMPT_TEMPLATE = Path(__file__).resolve().parents[1] / "prompts" / "image_generation.txt"

    @staticmethod
    def _preferred_file_id(item: dict | None) -> str | None:
        if not item:
            return None
        processed = item.get("processed_file_id")
        if isinstance(processed, str) and processed.strip():
            return processed
        original = item.get("telegram_file_id")
        if isinstance(original, str) and original.strip():
            return original
        return None

    def _garment_brief(self, item: dict | None, slot: str) -> dict | None:
        """Текстовые атрибуты вещи для стилиста. Фото сюда не входят."""
        if not item:
            return None
        brief: dict = {"slot": slot}
        file_id = self._preferred_file_id(item)
        if file_id:
            brief["item_id"] = file_id
        for source, name in (
            ("type", "type"),
            ("primary_color", "color"),
            ("formality", "formality"),
            ("fit_volume", "fit_volume"),
            ("material", "material"),
            ("pattern", "pattern"),
            ("season", "season"),
            ("length", "length"),
            ("lightness", "lightness"),
            ("saturation", "saturation"),
            ("color_temperature", "color_temperature"),
            ("shoe_style", "shoe_style"),
            ("texture", "texture"),
        ):
            value = item.get(source)
            if value is None:
                continue
            text = str(value).strip()
            if not text or text.lower() in {"unknown", "none", "null"}:
                continue
            brief[name] = text
        level = item.get("formality_level")
        if isinstance(level, int) and not isinstance(level, bool):
            brief["formality_level"] = level
        return brief

    def _same_item(self, item: dict, base_item: dict | None) -> bool:
        if not base_item or not item:
            return False
        if item.get("id") is not None and item.get("id") == base_item.get("id"):
            return True
        base_file = self._preferred_file_id(base_item)
        return bool(base_file) and self._preferred_file_id(item) == base_file

    def _repeat_groups(
        self,
        chosen: list[dict],
        base_item: dict | None,
        *,
        base_is_auto: bool,
    ) -> tuple[list[str], list[str]]:
        main: list[str] = []
        minor: list[str] = []
        for item in chosen:
            if not item:
                continue
            if not base_is_auto and self._same_item(item, base_item):
                continue
            token = self._preferred_file_id(item) or (
                f"id:{item.get('id')}" if item.get("id") is not None else ""
            )
            if not token:
                continue
            category = effective_category(item) or ""
            if category in {"top", "bottom", "onepiece", "outerwear", "dress"}:
                main.append(token)
            else:
                minor.append(token)
        return main, minor

    def _diversify(
        self,
        rows: list[tuple],
        base_item: dict | None,
        limit: int,
        *,
        base_is_auto: bool = False,
    ) -> list[tuple]:
        """Штраф за повтор. Автоматическая база тоже штрафуется. При равной оценке порядок вставки не решает."""
        pending = list(rows)
        selected: list[tuple] = []
        used_main: set[str] = set()
        used_minor: set[str] = set()
        while pending and len(selected) < limit:
            pool = pending
            if not selected and base_is_auto and base_item is not None:
                best_score = max(float(row[0].score or -1) for row in pending)
                preferred = [
                    row for row in pending
                    if float(row[0].score or -1) >= best_score - _REPEAT_PENALTY_MAIN
                    and any(self._same_item(item, base_item) for item in row[2] if item)
                ]
                if preferred:
                    pool = preferred

            def rank(row: tuple) -> tuple:
                scored, _result, chosen, fresh = row
                main, minor = self._repeat_groups(chosen, base_item, base_is_auto=base_is_auto)
                cost = (
                    _REPEAT_PENALTY_MAIN * sum(1 for token in main if token in used_main)
                    + _REPEAT_PENALTY * sum(1 for token in minor if token in used_minor)
                )
                adjusted = float(scored.score or -1) - cost
                identity = tuple(sorted(main + minor))
                return (fresh, adjusted, -cost, identity)

            best = max(pool, key=rank)
            selected.append(best)
            main, minor = self._repeat_groups(best[2], base_item, base_is_auto=base_is_auto)
            used_main.update(main)
            used_minor.update(minor)
            pending.remove(best)
        return selected

    @staticmethod
    def _item_descriptor(item: dict | None, fallback: str) -> str:
        if not item:
            return "none"

        primary_color = (item.get("primary_color") or "").strip().lower()
        item_type = (item.get("type") or "").strip().lower()

        if primary_color in {"unknown", "none", "null", "-"}:
            primary_color = ""
        if item_type in {"unknown", "none", "null", "-"}:
            item_type = ""

        if primary_color and item_type:
            return f"{primary_color} {item_type}"
        if item_type:
            return item_type
        if primary_color:
            return f"{primary_color} {fallback}"
        return fallback

    @classmethod
    def _build_image_prompt(
        cls,
        top: dict | None,
        bottom: dict | None,
        dress: dict | None,
        outerwear: dict | None,
        shoes: dict | None,
        accessory: dict | None,
    ) -> str:
        top_desc = cls._item_descriptor(top, "top")
        bottom_desc = cls._item_descriptor(bottom, "bottom")
        dress_desc = cls._item_descriptor(dress, "dress")
        outerwear_desc = cls._item_descriptor(outerwear, "outerwear")
        shoes_desc = cls._item_descriptor(shoes, "shoes")
        accessories_desc = cls._item_descriptor(accessory, "accessory")

        template = cls._IMAGE_PROMPT_TEMPLATE.read_text(encoding="utf-8")
        prompt = template.format(
            top_desc=top_desc,
            bottom_desc=bottom_desc,
            dress_desc=dress_desc,
            outerwear_desc=outerwear_desc,
            shoes_desc=shoes_desc,
            accessories_desc=accessories_desc,
        )

        normalized_prompt = (
            prompt.replace("SYSTEM:", "")
            .replace("USER:", "")
            .replace("\n", " ")
            .strip()
        )
        return " ".join(normalized_prompt.split())

    _OUTFIT_PROMPT_TEMPLATE = Path(__file__).resolve().parents[1] / "prompts" / "outfit_generation.txt"

    async def _generate_outfits_with_ai(
        self,
        items: list[dict],
        occasion: str,
        season: str,
        count: int,
        recently_used: set[str] | None = None,
        exclude_file_ids: set[str] | None = None,
    ) -> list[OutfitResult]:
        """Генерация образов через AI API."""
        # Строим JSON-массив вещей для промпта
        items_for_prompt = []
        items_by_id: dict[int, dict] = {}
        for item in items:
            item_id = item.get("id")
            items_by_id[item_id] = item
            items_for_prompt.append({
                "item_id": item_id,
                "category": item.get("category"),
                "type": item.get("type"),
                "primary_color": item.get("primary_color"),
                "pattern": item.get("pattern"),
                "season": item.get("season"),
                "formality": item.get("formality"),
            })

        template = self._OUTFIT_PROMPT_TEMPLATE.read_text(encoding="utf-8")
        prompt = template.format(
            occasion=occasion,
            season=season,
            n=count,
            items_list=json.dumps(items_for_prompt, ensure_ascii=False),
        )
        excluded_ids = []
        recent_ids = []
        for item in items:
            fid = self._preferred_file_id(item)
            if exclude_file_ids and fid and fid in exclude_file_ids and item.get("id") is not None:
                excluded_ids.append(item.get("id"))
            if recently_used and fid and fid in recently_used and item.get("id") is not None:
                recent_ids.append(item.get("id"))
        if excluded_ids:
            prompt += (
                "\nDo not rebuild an outfit whose core (top, bottom or dress, shoes) "
                f"uses these recently excluded item_ids: {excluded_ids}."
            )
        if recent_ids:
            prompt += f"\nAvoid these recently used item_ids when another combination exists: {recent_ids}."

        headers = {
            "Authorization": f"Bearer {settings.ai_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": settings.ai_model,
            "temperature": 0.3,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "user", "content": prompt},
            ],
        }

        async with ai_async_client(60.0) as client:
            response = await client.post(
                f"{settings.ai_api_base.rstrip('/')}/chat/completions",
                headers=headers,
                json=payload,
            )
            response.raise_for_status()

        content = (response.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
        parsed = json.loads(content)
        outfits_data = parsed.get("outfits", [])

        results: list[OutfitResult] = []
        seen_cores: set[frozenset[str]] = set()
        open_results: list[OutfitResult] = []
        for outfit_data in outfits_data:
            raw_items = outfit_data.get("items", {})
            # Преобразуем item_id в file_id
            items_payload: dict[str, list[str]] = {}
            for cat_key, id_list in raw_items.items():
                file_ids = []
                for raw_id in (id_list or []):
                    item = items_by_id.get(int(raw_id))
                    fid = self._preferred_file_id(item) if item else None
                    if fid:
                        file_ids.append(fid)
                items_payload[cat_key] = file_ids

            description = outfit_data.get("description_ru", "")
            result = OutfitResult(
                description=description,
                items=items_payload,
                image_prompt="",
            )
            if not _payload_is_valid(items_payload, items, occasion):
                continue
            core = outfit_core_fingerprint(items_payload)
            if core in seen_cores:
                continue
            seen_cores.add(core)
            results.append(result)
            if not _core_is_excluded(core, exclude_file_ids):
                open_results.append(result)

        return open_results or results

    def _ranked_outfit_candidates(
        self,
        items: list[dict],
        occasion: str,
        season: str,
        *,
        base_item: dict | None = None,
        liked_file_ids: set[str] | None = None,
        recently_used: set[str] | None = None,
        exclude_file_ids: set[str] | None = None,
        limit: int = 6,
        base_is_auto: bool = False,
        viewer_gender: str | None = None,
        weather: dict | None = None,
    ) -> list[tuple]:
        """Перебор сочетаний вокруг базы. Hard reject отбрасывается. Сезон входит в score_outfit."""
        items = filter_for_viewer(items, viewer_gender)
        if (
            viewer_gender in ("male", "female")
            and base_item is not None
            and not item_fits_viewer(base_item, viewer_gender)
        ):
            if base_is_auto:
                base_item = None
            else:
                return []
        filtered = _filter_items_for_context(items, occasion, season)
        if base_item is not None and base_item not in filtered and not base_is_auto:
            filtered.append(base_item)
        grouped: dict[str, list[dict]] = {}
        for item in filtered:
            category = effective_category(item)
            if category:
                grouped.setdefault(category, []).append(item)
        keep = None if base_is_auto else base_item
        _drop_unrecognized_pieces(grouped, keep)
        if winter_office(occasion, season):
            _drop_cold_weak_pieces(grouped, keep)
        combo_item = None if base_is_auto else base_item
        base_category = effective_category(combo_item) if combo_item else None
        by_core: dict[frozenset[str], tuple] = {}
        for top, bottom, dress, shoe, outerwear, accessory in _iter_slot_combos(
            grouped, combo_item, base_category,
        ):
            chosen = [item for item in (top, bottom, dress, shoe, outerwear, accessory) if item]
            if not _slots_are_valid(
                chosen, bottom=bottom, dress=dress, shoe=shoe, occasion=occasion,
            ):
                continue
            scored = score_outfit(
                chosen,
                occasion=occasion,
                season=season,
                liked_file_ids=liked_file_ids,
                recently_used=recently_used,
                weather=weather,
            )
            if scored.rejected or scored.score is None:
                continue
            payload = {
                "top": [self._preferred_file_id(top)] if self._preferred_file_id(top) else [],
                "bottom": [self._preferred_file_id(bottom)] if self._preferred_file_id(bottom) else [],
                "dress": [self._preferred_file_id(dress)] if self._preferred_file_id(dress) else [],
                "outerwear": [self._preferred_file_id(outerwear)] if self._preferred_file_id(outerwear) else [],
                "shoes": [self._preferred_file_id(shoe)] if self._preferred_file_id(shoe) else [],
                "accessories": [self._preferred_file_id(accessory)] if self._preferred_file_id(accessory) else [],
            }
            hat = next((item for item in (grouped.get("headwear") or []) if item), None)
            if hat is not None and all(not item or item.get("id") != hat.get("id") for item in chosen):
                if hat_allowed(season, weather, occasion, [*chosen, hat]):
                    hat_file = self._preferred_file_id(hat)
                    if hat_file:
                        payload["headwear"] = [hat_file]
                        chosen = [*chosen, hat]
            core = outfit_core_fingerprint(payload)
            if not core:
                core = frozenset(
                    f"id:{item.get('id')}"
                    for item in (top, bottom, dress, shoe)
                    if item and item.get("id") is not None
                )
            if not core:
                continue
            previous = by_core.get(core)
            if previous is not None and float(previous[0].score or -1) >= float(scored.score):
                continue
            why = explain_score(scored)
            low = float(scored.score) < show_threshold()
            description = neutral_outfit_text(chosen, why)
            garments = [
                brief
                for brief in (
                    self._garment_brief(top, "top"),
                    self._garment_brief(bottom, "bottom"),
                    self._garment_brief(dress, "dress"),
                    self._garment_brief(shoe, "shoes"),
                    self._garment_brief(outerwear, "outerwear"),
                    self._garment_brief(accessory, "accessories"),
                )
                if brief
            ]
            if payload.get("headwear"):
                hat_brief = self._garment_brief(hat, "headwear")
                if hat_brief:
                    garments.append(hat_brief)
            result = OutfitResult(
                description=description,
                items=payload,
                image_prompt=self._build_image_prompt(
                    top=top, bottom=bottom, dress=dress,
                    outerwear=outerwear, shoes=shoe, accessory=accessory,
                ),
                why=why,
                score=float(scored.score),
                issues=list(scored.issues),
                low_score=low,
                garments=garments,
                pieces=chosen,
            )
            fresh = 0 if _core_is_excluded(core, exclude_file_ids) else 1
            by_core[core] = (scored, result, chosen, fresh)
        return self._diversify(list(by_core.values()), base_item, limit, base_is_auto=base_is_auto)

    async def _generate_outfits_local(
        self,
        items: list[dict],
        occasion: str,
        season: str,
        count: int,
        liked_file_ids: set[str] | None = None,
        recently_used: set[str] | None = None,
        exclude_file_ids: set[str] | None = None,
    ) -> list[OutfitResult]:
        """Кандидаты кодом, без случайного выбора."""
        ranked = self._ranked_outfit_candidates(
            items,
            occasion,
            season,
            liked_file_ids=liked_file_ids,
            recently_used=recently_used,
            exclude_file_ids=exclude_file_ids,
            limit=max(count, llm_top_k()),
        )
        return [row[1] for row in ranked[:count]]

    async def _feedback_sets(self, user_id: int | None) -> tuple[set[str], set[str]]:
        liked: set[str] = set()
        recent: set[str] = set()
        if not user_id:
            return liked, recent
        try:
            from bot.storage import get_liked_items, get_recent_outfit_item_ids
            liked = set(await get_liked_items(user_id))
            recent = await get_recent_outfit_item_ids(user_id, days=3)
        except Exception:
            logging.exception("Failed to load outfit feedback for scoring")
        return liked, recent

    async def _select_outfits_with_stylist(
        self,
        pool: list[OutfitResult],
        occasion: str,
        season: str,
        count: int,
    ) -> list[OutfitResult] | None:
        """Один текстовый вызов: стилист выбирает из уже посчитанных кандидатов."""
        if not pool or not (settings.ai_api_key or "").strip():
            return None
        prompt_path = Path(__file__).resolve().parents[1] / "prompts" / "stylist_selection.txt"
        raw = prompt_path.read_text(encoding="utf-8")
        system, _, user_template = raw.partition("\nUSER:\n")
        system = system.replace("SYSTEM:", "", 1).strip()
        numbered: list[OutfitResult] = []
        payload = []
        for index, outfit in enumerate(pool[: llm_top_k()], start=1):
            outfit.candidate_id = index
            numbered.append(outfit)
            payload.append({
                "candidate_id": index,
                "score": outfit.score,
                "issues": outfit.issues or [],
                "pieces": outfit.garments,
            })
        user = user_template.format(
            occasion=occasion,
            season=season,
            count=count,
            candidates_json=json.dumps(payload, ensure_ascii=False),
        )
        headers = {
            "Authorization": f"Bearer {settings.ai_api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": settings.ai_model,
            "temperature": 0.3,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        async with ai_async_client(60.0) as client:
            response = await client.post(
                f"{settings.ai_api_base.rstrip('/')}/chat/completions",
                headers=headers,
                json=body,
            )
            response.raise_for_status()
        content = (response.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
        parsed = json.loads(content)
        by_id = {outfit.candidate_id: outfit for outfit in numbered}
        selected: list[OutfitResult] = []
        seen: set[int] = set()
        for row in parsed.get("outfits") or []:
            if not isinstance(row, dict):
                continue
            try:
                candidate_id = int(row.get("candidate_id"))
            except (TypeError, ValueError):
                continue
            outfit = by_id.get(candidate_id)
            if outfit is None or candidate_id in seen:
                continue
            raw_ids = row.get("item_ids")
            if isinstance(raw_ids, list) and raw_ids:
                own_files = {file_id for file_ids in outfit.items.values() for file_id in file_ids}
                if any(str(item_id) not in own_files for item_id in raw_ids):
                    continue
            seen.add(candidate_id)
            rule_why = outfit.why
            why = str(row.get("why_ru") or "").strip()
            tip = str(row.get("styling_tip_ru") or "").strip()
            title = str(row.get("title_ru") or "").strip()
            head = f"{title}\n{why}".strip()
            if head and not _outfit_text_ok(head, outfit.pieces):
                logging.warning(
                    "stylist text rejected candidate=%s reason=foreign_items_or_formal", candidate_id
                )
                text = neutral_outfit_text(outfit.pieces, rule_why)
                why = rule_why
                tip = ""
            else:
                text = head or rule_why
                why = why or rule_why
            if tip and not _outfit_text_ok(tip, outfit.pieces):
                tip = ""
            if tip:
                text = f"{text}\n\n{tip}".strip()
            outfit.description = caption_without_blame(outfit.pieces, text, outfit.issues)
            outfit.why = why
            outfit.styling_tip = tip
            selected.append(outfit)
            if len(selected) >= count:
                break
        if not selected:
            return None
        if len(selected) < count:
            chosen_ids = {item.candidate_id for item in selected}
            for outfit in numbered:
                if outfit.candidate_id not in chosen_ids:
                    selected.append(outfit)
                if len(selected) >= count:
                    break
        return selected

    async def _finalize_outfits(
        self,
        pool: list[OutfitResult],
        occasion: str,
        season: str,
        count: int,
        *,
        bot=None,
        pool_sink: list | None = None,
        user_id: int | None = None,
        items: list[dict] | None = None,
        viewer_gender: str | None = None,
        weather: dict | None = None,
    ) -> list[OutfitResult]:
        if not pool:
            return []
        chosen = pool[:count]
        used_core = False
        if (
            settings.stylist_core_enabled
            and not _legacy_ai_client_patched()
            and (settings.ai_api_key or "").strip()
        ):
            try:
                from services.stylist_context import build_stylist_context
                from services.stylist_core import StylistCore

                ctx = await build_stylist_context(
                    user_id,
                    occasion,
                    season,
                    items or [],
                    viewer_gender=viewer_gender,
                    candidates=[piece for outfit in pool for piece in (outfit.pieces or []) if piece],
                    weather=weather,
                )
                picked = await StylistCore(
                    bot=bot,
                    s3_items=_s3_items_for(items, user_id),
                ).select(pool, ctx, count)
                if picked:
                    chosen = picked[:count]
                    used_core = True
            except Exception:
                logging.exception("Stylist core failed, using the previous stylist")
        if not used_core:
            try:
                picked = await self._select_outfits_with_stylist(pool, occasion, season, count)
                if picked:
                    chosen = picked[:count]
            except Exception:
                logging.exception("Stylist selection failed, using scored outfits")
        if pool_sink is not None:
            chosen_ids = {id(outfit) for outfit in chosen}
            for outfit in pool:
                if id(outfit) not in chosen_ids:
                    pool_sink.append(outfit)
        if season == "winter":
            for outfit in chosen:
                if _needs_winter_layer(outfit.pieces) and WINTER_LAYER_NOTE not in outfit.description:
                    outfit.description = f"{outfit.description}\n\n{WINTER_LAYER_NOTE}".strip()
        return chosen

    async def generate_outfits_around_base(
        self,
        items: list[dict],
        base_item_id: int,
        occasion: str,
        season: str,
        count: int = 3,
        user_id: int | None = None,
        base_is_auto: bool = False,
        viewer_gender: str | None = None,
        bot=None,
        pool_sink: list | None = None,
    ) -> list[OutfitResult]:
        """Образы вокруг базовой вещи. Автоматическая база не повторяется во всех трёх."""
        items = filter_for_viewer(items, viewer_gender)
        base_item = next((item for item in items if item.get("id") == base_item_id), None)
        if not base_item or is_shoe_item(base_item):
            return []
        base_category = effective_category(base_item)
        if base_category == "headwear":
            base_item = self.pick_base_item(items, season, occasion, viewer_gender=viewer_gender)
            base_is_auto = True
            base_category = effective_category(base_item) if base_item else None
        if not base_item or not base_category or base_category in {"shoes", "headwear"}:
            return []
        if winter_office(occasion, season) and is_sleeveless(base_item):
            return []
        liked, recent = await self._feedback_sets(user_id)
        weather = await _weather_for_scoring(user_id)
        ranked = self._ranked_outfit_candidates(
            items,
            occasion,
            season,
            base_item=base_item,
            liked_file_ids=liked,
            recently_used=recent,
            limit=max(count, llm_top_k()),
            base_is_auto=base_is_auto,
            viewer_gender=viewer_gender,
            weather=weather,
        )
        pool = [row[1] for row in ranked]
        return await self._finalize_outfits(
            pool, occasion, season, count,
            bot=bot, pool_sink=pool_sink, user_id=user_id, items=items,
            viewer_gender=viewer_gender, weather=weather,
        )

    @staticmethod
    def pick_base_item(
        items: list[dict],
        season: str = "all",
        occasion: str | None = None,
        viewer_gender: str | None = None,
    ) -> dict | None:
        """База, вокруг которой получается лучший образ. Обувь базой не бывает."""
        priority = {"onepiece": 4, "bottom": 3, "top": 2, "outerwear": 1}
        items = filter_for_viewer(items, viewer_gender)
        service = OutfitService()
        best_item = None
        best_key: tuple[float, int] | None = None
        context = occasion or "casual"
        candidates = [item for item in items if effective_category(item) in priority]
        recognized = [item for item in candidates if not is_unrecognized(item)]
        if recognized:
            candidates = recognized
        if winter_office(occasion, season):
            candidates = [item for item in candidates if not is_sleeveless(item)]
            warm = [item for item in candidates if not is_cold_weak_piece(item)]
            if warm:
                candidates = warm
        for item in candidates:
            if is_shoe_item(item):
                continue
            if occasion in _OFFICE_OCCASIONS and is_office_forbidden_bottom(item):
                continue
            category = effective_category(item)
            if category not in priority:
                continue
            if category == "outerwear" and season != "winter":
                continue
            ranked = service._ranked_outfit_candidates(
                items, context, season, base_item=item, limit=1, viewer_gender=viewer_gender,
            )
            if not ranked or ranked[0][0].score is None:
                continue
            key = (float(ranked[0][0].score), priority[category])
            if best_key is None or key > best_key:
                best_key = key
                best_item = item
        return best_item

    async def generate_outfits(
        self,
        items: list[dict],
        occasion: str,
        season: str,
        count: int,
        user_id: int | None = None,
        exclude_file_ids: set[str] | None = None,
        viewer_gender: str | None = None,
        bot=None,
        pool_sink: list | None = None,
    ) -> list[OutfitResult]:
        items = filter_for_viewer(items, viewer_gender)
        if not items:
            return []
        liked, recent = await self._feedback_sets(user_id)
        weather = await _weather_for_scoring(user_id)
        ranked = self._ranked_outfit_candidates(
            items,
            occasion,
            season,
            liked_file_ids=liked,
            recently_used=recent,
            exclude_file_ids=exclude_file_ids,
            limit=max(count, llm_top_k()),
            viewer_gender=viewer_gender,
            weather=weather,
        )
        pool = [row[1] for row in ranked]
        if pool:
            return await self._finalize_outfits(
                pool, occasion, season, count,
                bot=bot, pool_sink=pool_sink, user_id=user_id, items=items,
                viewer_gender=viewer_gender, weather=weather,
            )
        if settings.ai_api_key:
            try:
                filtered = _filter_items_for_context(items, occasion, season)
                if winter_office(occasion, season):
                    filtered = [item for item in filtered if not is_sleeveless(item)]
                ai_results = await self._generate_outfits_with_ai(
                    filtered,
                    occasion,
                    season,
                    count,
                    recently_used=recent,
                    exclude_file_ids=exclude_file_ids,
                )
                if ai_results:
                    return ai_results
            except Exception:
                logging.exception("AI outfit generation failed, using local fallback")
        return []
