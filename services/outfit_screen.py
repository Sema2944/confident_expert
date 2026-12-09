"""Экран образа для Mini App.

Обработчики бота остаются на aiogram и FSM: вынос их за час легко сломает
подбор в чате. Здесь те же функции сервисов и тот же порядок проверок,
что в bot/routers/outfits.py: пол, лимит, базовая вещь, генерация, счётчик.
Состояние «какие образы на экране» живёт в памяти процесса один час.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field

from services.outfit_gaps import suggest_missing_pieces
from services.outfit_generation_service import OutfitService, outfit_requirement_messages
from services.outfit_service import OutfitImageService
from services.subscription_service import (
    can_generate_mannequin,
    can_generate_outfit,
    get_or_create_user,
    increment_mannequin_free_count,
    increment_outfit_count,
    subscription_is_active,
)
from services.visual_search_service import STORES, build_affiliate_link
from services.weather_service import detect_season_for_user

logger = logging.getLogger(__name__)

GENDER_QUESTION = "Перед подбором скажи, какой силуэт тебе ближе."
SCREEN_TTL_SECONDS = 3600
_GENDERS = {"male", "female", "unspecified"}
_FILE_ORDER = ("top", "bottom", "dress", "outerwear", "shoes", "accessories", "headwear")

outfit_service = OutfitService()
outfit_image_service = OutfitImageService()


@dataclass
class ShownOutfit:
    outfit_id: str
    items_payload: dict
    items_details: dict
    description: str
    why: str
    issues: list
    score: object
    image_prompt: str
    image: bytes | None = None
    mannequin: bytes | None = None


@dataclass
class OutfitBundle:
    platform: str
    user_id: int
    occasion: str
    season: str
    base_item_id: int
    expires_at: float
    outfits: list[ShownOutfit] = field(default_factory=list)
    swaps: dict = field(default_factory=dict)


_BUNDLES: dict[tuple[str, int], OutfitBundle] = {}


def reset_screens() -> None:
    _BUNDLES.clear()


def _fit_gender(gender: str | None) -> str | None:
    return gender if gender in {"male", "female"} else None


def _gender_prompt() -> dict:
    return {
        "status": 200,
        "need_gender": True,
        "question": GENDER_QUESTION,
        "options": [
            {"code": "male", "label": "Мужской"},
            {"code": "female", "label": "Женский"},
            {"code": "unspecified", "label": "Не указывать"},
        ],
    }


def _file_ids(payload: dict | None) -> list[str]:
    found: list[str] = []
    for category in _FILE_ORDER:
        found.extend((payload or {}).get(category) or [])
    return [value for value in found if value]


def _s3_map(items: list[dict], user_id: int) -> dict[str, tuple]:
    mapped: dict[str, tuple] = {}
    for item in items:
        item_id = item.get("id")
        if not item_id:
            continue
        for key in ("processed_file_id", "telegram_file_id"):
            file_id = item.get(key)
            if isinstance(file_id, str) and file_id:
                mapped[file_id] = (
                    user_id,
                    item_id,
                    str(item.get("cutout_status") or ""),
                    str(item.get("cutout_retry_at") or ""),
                )
                break
    return mapped


def _details(items: list[dict], payload: dict) -> dict:
    from bot.routers.outfits import _extract_items_details

    return _extract_items_details(items, payload)


def _live(bundle: OutfitBundle | None) -> OutfitBundle | None:
    if bundle is None or bundle.expires_at <= time.time():
        return None
    return bundle


def find_outfit(platform: str, user_id: int, outfit_id: str):
    bundle = _live(_BUNDLES.get((platform, int(user_id))))
    if bundle is None:
        return None
    for index, shown in enumerate(bundle.outfits, start=1):
        if shown.outfit_id == outfit_id:
            return bundle, shown, index
    return None


def _public(shown: ShownOutfit, number: int, total: int) -> dict:
    text = (shown.description or shown.why or "").strip()
    return {
        "outfit_id": shown.outfit_id,
        "number": number,
        "total": total,
        "description": text,
        "title": f"Образ {number}/{total}",
    }


def _remember(platform: str, user_id: int, bundle: OutfitBundle) -> None:
    _BUNDLES[(platform, int(user_id))] = bundle


async def build_outfits(
    *,
    platform: str,
    user_id: int,
    occasion: str,
    base_item_id: int | None = None,
    capsule_id: int | None = None,
    exclude_base_id: int | None = None,
    bot=None,
) -> dict:
    from bot.storage import get_capsule_items, get_items, get_user_gender

    gender = await get_user_gender(user_id)
    if gender not in _GENDERS:
        return _gender_prompt()
    fit = _fit_gender(gender)
    await get_or_create_user(user_id)
    allowed, reason = await can_generate_outfit(user_id)
    if not allowed:
        from bot.routers.payment import club_paywall
        from bot.storage import record_paywall_hit

        await record_paywall_hit(user_id)
        text, _keyboard = await club_paywall(user_id)
        return {"status": 200, "paywall": True, "text": text or reason}

    items = await get_items(user_id)
    if capsule_id is not None:
        capsule_items = await get_capsule_items(user_id, int(capsule_id))
        if len(capsule_items) < 2:
            return {"status": 400, "error": "В капсуле слишком мало вещей для образа. Добавь ещё!"}
        allowed_ids = {item.get("id") for item in capsule_items}
        filtered = [item for item in items if item.get("id") in allowed_ids]
        if len(filtered) < 2:
            return {"status": 400, "error": "В капсуле слишком мало вещей для образа. Добавь ещё!"}
        items = filtered
    if not items:
        return {"status": 400, "error": "Гардероб пуст."}

    season, weather_msg = await detect_season_for_user(user_id)
    base_is_auto = base_item_id is None
    if base_item_id is not None:
        base_item = next((item for item in items if item.get("id") == base_item_id), None)
        if base_item is None:
            full = await get_items(user_id)
            base_item = next((item for item in full if item.get("id") == base_item_id), None)
            if base_item is not None:
                items = [*items, base_item]
        if base_item is None:
            return {"status": 404, "error": "Вещь не найдена."}
    else:
        pool = items
        if exclude_base_id is not None:
            alternative = [item for item in items if item.get("id") != exclude_base_id]
            if alternative:
                pool = alternative
        base_item = outfit_service.pick_base_item(pool, season, occasion=occasion, viewer_gender=fit)
        if base_item is None and pool is not items:
            base_item = outfit_service.pick_base_item(items, season, occasion=occasion, viewer_gender=fit)
        if base_item is None:
            return {"status": 400, "error": "Не удалось выбрать базовую вещь."}

    blockers, shoes_note = outfit_requirement_messages(items, occasion)
    if blockers:
        lines = list(blockers)
        if shoes_note:
            lines.append(shoes_note)
        return {"status": 400, "error": "\n".join(lines)}

    outfits = await outfit_service.generate_outfits_around_base(
        items=items,
        base_item_id=int(base_item["id"]),
        occasion=occasion,
        season=season,
        count=3,
        user_id=user_id,
        base_is_auto=base_is_auto,
        viewer_gender=fit,
    )
    if not outfits:
        return {"status": 400, "error": "Не получилось показать образы. Попробуй ещё раз чуть позже."}

    s3_items = _s3_map(items, user_id)
    shown: list[ShownOutfit] = []
    for outfit in outfits:
        payload = getattr(outfit, "items", None) or {}
        image = None
        try:
            image = await outfit_image_service.render_outfit_image(
                bot=bot,
                items_payload=payload,
                s3_items=s3_items or None,
                occasion=occasion,
                season=season,
            )
        except Exception:
            logger.exception("miniapp outfit image failed")
        if not image and not _file_ids(payload):
            continue
        shown.append(
            ShownOutfit(
                outfit_id=uuid.uuid4().hex,
                items_payload=payload,
                items_details=_details(items, payload),
                description=str(getattr(outfit, "description", "") or ""),
                why=str(getattr(outfit, "why", "") or ""),
                issues=list(getattr(outfit, "issues", None) or []),
                score=getattr(outfit, "score", None),
                image_prompt=str(getattr(outfit, "image_prompt", "") or ""),
                image=image,
            )
        )
    if not shown:
        return {"status": 400, "error": "Не получилось показать образы. Попробуй ещё раз чуть позже."}

    await increment_outfit_count(user_id)
    bundle = OutfitBundle(
        platform=platform,
        user_id=int(user_id),
        occasion=occasion,
        season=season,
        base_item_id=int(base_item["id"]),
        expires_at=time.time() + SCREEN_TTL_SECONDS,
        outfits=shown,
    )
    _remember(platform, user_id, bundle)
    notes: list[str] = []
    if weather_msg:
        notes.append(str(weather_msg))
    if len(shown) < 3:
        notes.append(f"Показано {len(shown)} из 3 — добавь больше вещей для разнообразия.")
    if shoes_note:
        notes.append(shoes_note)
    total = len(shown)
    return {
        "status": 200,
        "occasion": occasion,
        "season": season,
        "notes": notes,
        "outfits": [_public(item, index, total) for index, item in enumerate(shown, start=1)],
    }


async def build_other(*, platform: str, user_id: int, bot=None) -> dict:
    bundle = _live(_BUNDLES.get((platform, int(user_id))))
    if bundle is None:
        return {"status": 404, "error": "Не вижу этот образ. Подбери образы ещё раз."}
    return await build_outfits(
        platform=platform,
        user_id=user_id,
        occasion=bundle.occasion,
        exclude_base_id=bundle.base_item_id,
        bot=bot,
    )


async def save_outfit(*, platform: str, user_id: int, outfit_id: str) -> dict:
    from bot.storage import log_outfit_feedback, save_outfit_to_history

    found = find_outfit(platform, user_id, outfit_id)
    if found is None:
        return {"status": 404, "error": "Образ не найден."}
    bundle, shown, number = found
    await log_outfit_feedback(
        user_id=user_id,
        occasion=bundle.occasion,
        season=bundle.season,
        action="like",
        items=shown.items_payload,
    )
    history_ids = [fid for fids in shown.items_payload.values() for fid in (fids or []) if fid]
    try:
        await save_outfit_to_history(user_id, history_ids, bundle.occasion, bundle.season)
    except Exception:
        logger.exception("Failed to save outfit to history")
    return {"status": 200, "saved": True, "text": f"Отлично, образ {number} сохранён! Что думаешь?"}


async def outfit_gaps(*, platform: str, user_id: int, outfit_id: str) -> dict:
    from bot.routers.outfits import _items_from_payload
    from bot.storage import get_items, get_user_gender

    found = find_outfit(platform, user_id, outfit_id)
    if found is None:
        return {"status": 404, "error": "Не вижу этот образ. Подбери образы ещё раз."}
    bundle, shown, _number = found
    gender = await get_user_gender(user_id)
    fit = gender if gender in {"male", "female"} else None
    slots = set(shown.items_details or {}) or set(shown.items_payload or {})
    try:
        wardrobe = await get_items(user_id)
    except Exception:
        logger.exception("Failed to load wardrobe for gaps")
        wardrobe = []
    suggestions = suggest_missing_pieces(
        slots,
        issues=list(shown.issues or []),
        season=bundle.season,
        gender=fit,
        outfit_items=_items_from_payload(wardrobe, shown.items_payload or {}),
        wardrobe=wardrobe,
        occasion=bundle.occasion,
    )
    rows = []
    for item in suggestions:
        links = []
        query = item.get("query") or ""
        for store_key in ("lamoda", "wildberries", "ozon"):
            url = build_affiliate_link(store_key, query)
            if not url:
                continue
            info = STORES.get(store_key, {})
            links.append({"name": info.get("name") or store_key, "url": url})
        rows.append({"title": item.get("title") or "", "links": links})
    return {"status": 200, "intro": "Вот чего этому образу не хватает:", "items": rows}


def _photos_from_s3(items: list[dict], payload: dict, user_id: int) -> dict[str, bytes]:
    from services.item_preview import flat_preview_jpeg
    from services.s3_storage_service import s3_service

    by_file: dict[str, dict] = {}
    for item in items:
        for key in ("processed_file_id", "telegram_file_id"):
            file_id = item.get(key)
            if isinstance(file_id, str) and file_id:
                by_file[file_id] = item
    extra: dict[str, bytes] = {}
    for file_id in _file_ids(payload):
        item = by_file.get(file_id)
        if not item or not item.get("id"):
            continue
        item_id = int(item["id"])
        raw = None
        try:
            raw = s3_service.get_photo(user_id, item_id)
        except Exception:
            raw = None
        if not raw:
            try:
                cutout = s3_service.get_cutout(user_id, item_id)
                raw = flat_preview_jpeg(cutout) if cutout else None
            except Exception:
                raw = None
        if raw:
            extra[file_id] = raw
    return extra


async def mannequin_outfit(
    *,
    platform: str,
    user_id: int,
    outfit_id: str,
    bot=None,
    force: bool = False,
    improve: bool = False,
) -> dict:
    from bot.routers.outfits import _items_from_payload, _payload_from_items
    from bot.routers.payment import club_paywall
    from bot.storage import get_items, get_user_gender, record_paywall_hit
    from services.outfit_visualization_service import (
        describe_items_for_mannequin,
        garment_attribute_line,
        generate_mannequin_image,
        mannequin_user_caption,
    )
    from services.stylist_rules import explain_score, score_outfit, show_threshold, suggest_one_swap

    found = find_outfit(platform, user_id, outfit_id)
    if found is None:
        return {"status": 404, "error": "Не вижу этот образ. Подбери образы ещё раз."}
    bundle, shown, _number = found
    user = await get_or_create_user(user_id)
    allowed, _reason = await can_generate_mannequin(user_id)
    if not allowed:
        await record_paywall_hit(user_id)
        text, _keyboard = await club_paywall(user_id)
        return {"status": 200, "paywall": True, "text": "Образ на манекене входит в клуб.\n\n" + (text or "")}

    gender = await get_user_gender(user_id)
    if gender not in _GENDERS:
        return _gender_prompt()
    fit = _fit_gender(gender)
    wardrobe = await get_items(user_id)

    if improve:
        swap = bundle.swaps.get(shown.outfit_id) or {}
        current = _items_from_payload(wardrobe, shown.items_payload)
        add_item = next((item for item in wardrobe if item.get("id") == swap.get("add_id")), None)
        remove_id = swap.get("remove_id")
        if add_item is None or not current:
            return {"status": 200, "weak": True, "text": "Замены одной вещи, которая улучшит образ, не нашла.", "can_improve": False}
        updated = []
        replaced = False
        for item in current:
            if not replaced and item.get("id") == remove_id:
                updated.append(add_item)
                replaced = True
            else:
                updated.append(item)
        if not replaced:
            return {"status": 200, "weak": True, "text": "Замены одной вещи, которая улучшит образ, не нашла.", "can_improve": False}
        payload = _payload_from_items(updated)
        scored = score_outfit(updated, occasion=bundle.occasion, season=bundle.season)
        shown.items_payload = payload
        shown.items_details = _details(wardrobe, payload)
        shown.why = explain_score(scored)
        shown.description = shown.why
        shown.issues = list(scored.issues or [])
        shown.score = scored.score
        shown.image = await outfit_image_service.render_outfit_image(
            bot=bot,
            items_payload=payload,
            s3_items=_s3_map(wardrobe, user_id) or None,
            occasion=bundle.occasion,
            season=bundle.season,
        )
        bundle.swaps.pop(shown.outfit_id, None)
        return {
            "status": 200,
            "improved": True,
            "text": shown.why,
            "description": shown.description,
            "question": "Нарисовать манекен уже по этому составу?",
        }

    if not force:
        outfit_items = _items_from_payload(wardrobe, shown.items_payload)
        if outfit_items:
            scored = score_outfit(outfit_items, occasion=bundle.occasion, season=bundle.season)
            weak = scored.rejected or (scored.score is not None and scored.score < show_threshold())
            if weak:
                swap = suggest_one_swap(
                    outfit_items,
                    wardrobe,
                    occasion=bundle.occasion,
                    season=bundle.season,
                    base_item_id=bundle.base_item_id,
                )
                notes = (scored.issues or [explain_score(scored)])[:3]
                lines = ["Этот образ лучше не рисовать на манекене:", *[f"• {note}" for note in notes]]
                can_improve = swap is not None
                if swap is None:
                    lines.append("Замены одной вещи, которая улучшит образ, не нашла.")
                    bundle.swaps.pop(shown.outfit_id, None)
                else:
                    bundle.swaps[shown.outfit_id] = {
                        "add_id": swap.add_item.get("id"),
                        "remove_id": swap.remove_id,
                    }
                return {"status": 200, "weak": True, "text": "\n".join(lines), "can_improve": can_improve}

    outfit_items = _items_from_payload(wardrobe, shown.items_payload)
    brief = await describe_items_for_mannequin(
        bot,
        shown.items_payload,
        extra_photos=_photos_from_s3(wardrobe, shown.items_payload, user_id),
        wardrobe_items=wardrobe,
        user_id=user_id,
    )
    if not brief.description and not brief.references:
        return {"status": 200, "ready": False, "text": "Не удалось собрать образ на манекене. Попробуйте чуть позже."}
    image = await generate_mannequin_image(
        brief.description,
        is_premium=subscription_is_active(user),
        references=brief.references,
        gender=fit,
        garment_lock=garment_attribute_line(outfit_items),
    )
    if not image:
        if shown.image:
            return {
                "status": 200,
                "ready": False,
                "text": "Образ на манекене сейчас не получился. Вот коллаж из твоих вещей. Можно нажать «На манекене» ещё раз.",
            }
        return {"status": 200, "ready": False, "text": "Не удалось собрать образ на манекене. Попробуйте чуть позже."}
    shown.mannequin = image
    await increment_mannequin_free_count(user_id)
    return {"status": 200, "ready": True, "text": mannequin_user_caption(image)}
