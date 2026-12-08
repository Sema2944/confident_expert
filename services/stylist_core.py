"""Выбор образа общим стилистом. Наружу исключения не выпускает."""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

from services.ai_client import chat_json
from services.stylist_rules import llm_top_k, rules_digest

logger = logging.getLogger(__name__)
_PROMPT = Path(__file__).resolve().parents[1] / "prompts" / "stylist_core.txt"


def _gender_text(gender: str | None) -> str:
    if gender == "male":
        return "мужской"
    if gender == "female":
        return "женский"
    return "не указан"


def _weather_text(weather: dict | None) -> str:
    if not weather:
        return "неизвестна"
    parts = []
    if weather.get("temp_c") is not None:
        parts.append(f"{weather.get('temp_c')}°C")
    if weather.get("feels_like_c") is not None:
        parts.append(f"ощущается как {weather.get('feels_like_c')}°C")
    rain = weather.get("rain")
    if rain is True:
        parts.append("дождь")
    elif rain is False:
        parts.append("без дождя")
    if weather.get("wind_ms") is not None:
        parts.append(f"ветер {weather.get('wind_ms')} м/с")
    return ", ".join(parts) if parts else "неизвестна"


def _model_piece(brief: dict, file_to_ref: dict[str, int]) -> dict:
    """Короткий ref вместо file_id. Длинные идентификаторы в текст модели не кладём."""
    file_id = brief.get("item_id") if isinstance(brief.get("item_id"), str) else ""
    hidden = set(file_to_ref)
    piece: dict = {"slot": brief.get("slot")}
    for key, value in brief.items():
        if key in {"item_id", "slot", "ref"}:
            continue
        if isinstance(value, str) and value in hidden:
            continue
        piece[key] = value
    if file_id and file_id in file_to_ref:
        piece["ref"] = file_to_ref[file_id]
    return piece


def _candidate_payload(outfit, file_to_ref: dict[str, int]) -> dict:
    pieces = []
    for brief in outfit.garments or []:
        if isinstance(brief, dict):
            pieces.append(_model_piece(brief, file_to_ref))
    return {
        "candidate_id": outfit.candidate_id,
        "score": outfit.score,
        "issues": outfit.issues or [],
        "pieces": pieces,
    }


class StylistCore:
    def __init__(self, bot=None, s3_items: dict | None = None) -> None:
        self.bot = bot
        self.s3_items = s3_items

    async def select(self, pool, ctx, count) -> list | None:
        try:
            return await self._select(pool, ctx, count)
        except Exception as exc:
            logger.warning("Stylist core failed: %s", type(exc).__name__)
            return None

    async def _select(self, pool, ctx, count) -> list | None:
        if not pool:
            return None
        numbered = []
        for index, outfit in enumerate(list(pool)[: llm_top_k()], start=1):
            outfit.candidate_id = index
            numbered.append(outfit)
        if not numbered:
            return None
        file_to_ref = dict(getattr(ctx, "file_to_ref", None) or {})
        image = await self._maybe_image(numbered)
        messages = self._messages(ctx, numbered, count, file_to_ref, image)
        parsed = await chat_json(
            "stylist",
            messages,
            temperature=0.3,
            timeout=60.0,
        )
        return self._parse(parsed, numbered, count)

    async def _maybe_image(self, numbered) -> bytes | None:
        from config.settings import settings

        if not settings.stylist_vision:
            return None
        if self.bot is None and not self.s3_items:
            logger.info("stylist_vision used=0 reason=no_source")
            return None
        try:
            from services.stylist_vision import build_contact_sheet

            image = await build_contact_sheet(numbered, self.bot, self.s3_items)
        except TimeoutError:
            logger.info("stylist_vision used=0 reason=timeout")
            return None
        except Exception as exc:
            logger.info("stylist_vision used=0 reason=%s", type(exc).__name__)
            return None
        if not image:
            logger.info("stylist_vision used=0 reason=empty")
            return None
        logger.info("stylist_vision used=1")
        return image

    def _messages(self, ctx, numbered, count: int, file_to_ref: dict[str, int], image: bytes | None) -> list[dict]:
        raw = _PROMPT.read_text(encoding="utf-8")
        system, _, user_template = raw.partition("\nUSER:\n")
        system = system.replace("SYSTEM:", "", 1).strip()
        liked = ", ".join(ctx.liked) if ctx.liked else "нет"
        rejected = ", ".join(ctx.rejected) if ctx.rejected else "нет"
        recent = ", ".join(ctx.recent) if ctx.recent else "нет"
        wardrobe = "\n".join(ctx.wardrobe_lines) if ctx.wardrobe_lines else "пусто"
        rules = "\n".join(f"- {line}" for line in rules_digest())
        payload = [_candidate_payload(outfit, file_to_ref) for outfit in numbered]
        user = user_template.format(
            occasion_ru=ctx.occasion_ru or ctx.occasion_code or "",
            occasion=ctx.occasion_code or "",
            season=ctx.season or "",
            mode=ctx.mode or "normal",
            gender=_gender_text(ctx.gender),
            city=ctx.city or "не указан",
            weather=_weather_text(ctx.weather),
            liked=liked,
            rejected=rejected,
            recent=recent,
            wardrobe=wardrobe,
            rules=rules,
            count=count,
            candidates_json=json.dumps(payload, ensure_ascii=False),
        )
        if image:
            encoded = base64.b64encode(image).decode("ascii")
            content = [
                {"type": "text", "text": user},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}},
            ]
        else:
            content = user
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ]

    def _parse(self, parsed: dict, numbered, count: int) -> list | None:
        from services.outfit_generation_service import (
            _outfit_text_ok,
            caption_without_blame,
            neutral_outfit_text,
        )

        if not isinstance(parsed, dict):
            return None
        by_id = {outfit.candidate_id: outfit for outfit in numbered}
        selected = []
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
            seen.add(candidate_id)
            self._apply_text(outfit, row, _outfit_text_ok, caption_without_blame, neutral_outfit_text)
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

    @staticmethod
    def _apply_text(outfit, row: dict, text_ok, caption_without_blame, neutral_outfit_text) -> None:
        rule_why = outfit.why
        why = str(row.get("why_ru") or "").strip()
        tip = str(row.get("styling_tip_ru") or "").strip()
        title = str(row.get("title_ru") or "").strip()
        missing = str(row.get("missing_ru") or "").strip()
        risk = str(row.get("risk_ru") or "").strip()
        head = f"{title}\n{why}".strip()
        if head and not text_ok(head, outfit.pieces):
            logger.warning("stylist text rejected candidate=%s reason=foreign_items_or_formal", outfit.candidate_id)
            text = neutral_outfit_text(outfit.pieces, rule_why)
            why = rule_why
            tip = ""
            missing = ""
            risk = ""
        else:
            text = head or rule_why
            why = why or rule_why
            if tip and not text_ok(tip, outfit.pieces):
                tip = ""
            if missing and not text_ok(missing, outfit.pieces):
                missing = ""
            if risk and not text_ok(risk, outfit.pieces):
                risk = ""
        if tip:
            text = f"{text}\n\n{tip}".strip()
        outfit.description = caption_without_blame(outfit.pieces, text, outfit.issues)
        outfit.why = why
        outfit.styling_tip = tip
        outfit.missing_ru = missing
        outfit.risk_ru = risk
