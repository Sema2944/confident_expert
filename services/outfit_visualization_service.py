"""Визуализация образа на манекене из реальных фото пользователя.

Двухуровневая генерация:
- Trial → Flux 1.1 Pro (Replicate) — дешёвый, быстрый, приемлемое качество
- Premium → OpenAI Images, по умолчанию dall-e-3
"""

import asyncio
import base64
import logging
from io import BytesIO

import httpx
from bot.utils.dominant_color import extract_dominant_hex, format_color_lock
from config.settings import settings
from services.ai_http import ai_async_client

logger = logging.getLogger(__name__)


async def download_telegram_photo(bot, file_id: str) -> bytes:
    file = await bot.get_file(file_id)
    buf = BytesIO()
    await bot.download_file(file.file_path, buf)
    return buf.getvalue()


def prepare_photo_for_api(photo_bytes: bytes) -> str:
    return base64.b64encode(photo_bytes).decode("utf-8")


def _build_mannequin_prompt(description: str) -> str:
    return (
        "Professional fashion photography of TWO faceless white fabric-covered mannequins "
        "standing side by side on a clean white studio background.\n"
        "LEFT mannequin: FRONT view, facing camera directly.\n"
        "RIGHT mannequin: 3/4 SIDE view, turned slightly to the right.\n\n"
        "Both mannequins wear the EXACT SAME outfit:\n"
        f"{description}\n\n"
        "Requirements:\n"
        "- Smooth egg-shaped heads, no face features\n"
        "- Metal circular base plates visible under each mannequin\n"
        "- Natural fabric draping, realistic textures and colors\n"
        "- Garment colors on BOTH mannequins must match COLOR LOCK and the given hex codes\n"
        "- Do not lighten, brighten, or shift the hue because of studio lighting\n"
        "- Each hex code belongs to the named garment\n"
        "- Realistic fabric, but true-to-color: not faded and not blown out\n"
        "- Soft diffused studio lighting, gentle shadows\n"
        "- Clean white background\n"
        "- Photo-realistic quality, fashion catalog style"
    )


# ─── Шаг 1: Vision-описание ───────────────────────────────


_MANNEQUIN_CATEGORIES = ("top", "bottom", "dress", "onepiece", "outerwear", "shoes", "accessories")


def _description_with_color_lock(vision: str, measured: list[tuple[str, str]]) -> str:
    """Текст vision плюс измеренный COLOR LOCK. Без HEX и текста — пустая строка."""
    text = (vision or "").strip()
    if not measured:
        return text
    lock = format_color_lock(measured)
    if text:
        return f"{text}\n\n{lock}"
    names = ", ".join(category for category, _hex_color in measured)
    return f"Garments: {names}.\n\n{lock}"


async def describe_items_for_mannequin(bot, items_payload: dict[str, list[str]]) -> str:
    """Шаг 1: фото вещей → vision и измеренный HEX → описание для манекена."""
    slots: list[tuple[str, str]] = []
    for category in _MANNEQUIN_CATEGORIES:
        for file_id in items_payload.get(category) or []:
            slots.append((category, file_id))
    slots = slots[:5]
    if not slots:
        return ""

    content_parts: list[dict] = [{"type": "text", "text": (
        "Ты модный стилист. Опиши КАЖДУЮ вещь на фото для художника, который нарисует манекен.\n"
        "Каждое фото подписано категорией: top, bottom, dress, onepiece, outerwear, shoes, accessories.\n"
        "Для каждой вещи укажи:\n"
        "1. Тип (футболка, джинсы, кроссовки...)\n"
        "2. Точный оттенок по-английски, не одним словом blue, gray или green\n"
        "3. Светлоту: light, medium или deep\n"
        "4. Насыщенность: muted или vivid\n"
        "5. Материал / текстура (хлопок, деним, кожа, вязаное...)\n"
        "6. Крой и силуэт (oversize, приталенное, прямое, высокая посадка...)\n"
        "7. Детали (принт, пуговицы, молния, карманы, лейблы...)\n"
        "8. Как сидит: заправлено, навыпуск, длина\n"
        "9. Вид сбоку: профиль этой вещи\n\n"
        "Если называешь HEX, это только твоя оценка. "
        "В конце будет блок с измеренным HEX — не заменяй его грубым названием цвета.\n"
        "Формат: пронумерованный список, по одной вещи, с её категорией."
    )}]
    measured: list[tuple[str, str]] = []

    for category, file_id in slots:
        try:
            photo_bytes = await download_telegram_photo(bot, file_id)
        except Exception:
            logger.exception("Failed to download photo %s", file_id)
            continue
        hex_color = extract_dominant_hex(photo_bytes)
        if hex_color:
            measured.append((category, hex_color))
        if settings.ai_api_key:
            b64 = prepare_photo_for_api(photo_bytes)
            content_parts.append({"type": "text", "text": f"Category: {category}"})
            content_parts.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
            })

    vision = ""
    if settings.ai_api_key and len(content_parts) > 1:
        try:
            async with ai_async_client(60.0) as client:
                resp = await client.post(
                    f"{settings.ai_api_base.rstrip('/')}/chat/completions",
                    headers={"Authorization": f"Bearer {settings.ai_api_key}", "Content-Type": "application/json"},
                    json={
                        "model": settings.ai_model,
                        "messages": [{"role": "user", "content": content_parts}],
                        "max_tokens": 800,
                    },
                )
                resp.raise_for_status()
                vision = resp.json()["choices"][0]["message"]["content"] or ""
        except Exception:
            logger.exception("Vision description failed")
            vision = ""
    return _description_with_color_lock(vision, measured)


# ─── Шаг 2: Генерация картинки ────────────────────────────


_MAX_PROMPT_LENGTH = 4000  # лимит промпта dall-e-3


def openai_image_payload(model: str, prompt: str) -> dict:
    """Параметры images/generations. response_format не передаём: API отвечает 400."""
    name = (model or "").strip()
    kind = name.lower()
    text = prompt
    if len(text) > _MAX_PROMPT_LENGTH:
        logger.warning("Truncating image prompt from %d to %d chars", len(text), _MAX_PROMPT_LENGTH)
        text = text[:_MAX_PROMPT_LENGTH]
    if "flux" in kind:
        return {
            "model": name,
            "prompt": text,
            "n": 1,
            "resolution": "1K",
            "aspect_ratio": "1:1",
        }
    if kind.startswith("dall-e-3"):
        size = "1792x1024"
    elif kind.startswith("dall-e-2"):
        size = "1024x1024"
    elif kind.startswith("gpt-image"):
        size = "1536x1024"
    else:
        size = "1024x1024"
    payload = {"model": name, "prompt": text, "n": 1, "size": size}
    if kind.startswith("dall-e-3"):
        payload["quality"] = "standard"
    return payload


async def _generate_with_openai(prompt: str, max_retries: int = 3) -> bytes | None:
    """Генерация через OpenAI Images. По умолчанию dall-e-3."""
    if not settings.image_api_key:
        return None

    payload = openai_image_payload(settings.image_model, prompt)

    for attempt in range(max_retries):
        try:
            async with ai_async_client(120.0) as client:
                resp = await client.post(
                    f"{settings.image_api_base.rstrip('/')}/images/generations",
                    headers={"Authorization": f"Bearer {settings.image_api_key}", "Content-Type": "application/json"},
                    json=payload,
                )
                resp.raise_for_status()
                item = resp.json()["data"][0]
                b64 = item.get("b64_json")
                if b64:
                    return base64.b64decode(b64)
                image_url = item.get("url")
                if image_url:
                    img_resp = await client.get(image_url)
                    img_resp.raise_for_status()
                    return img_resp.content
                logger.error("OpenAI image response has neither b64_json nor url")
                return None
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 400:
                logger.error(
                    "OpenAI images/generations 400, модель %s: %s",
                    settings.image_model,
                    (e.response.text or "")[:500],
                )
                return None
            if e.response.status_code == 429 and attempt < max_retries - 1:
                wait = 2 ** attempt
                logger.warning("OpenAI rate limited (429), retrying in %d sec (attempt %d/%d)", wait, attempt + 1, max_retries)
                await asyncio.sleep(wait)
                continue
            logger.exception("OpenAI image generation failed")
            return None
        except Exception:
            logger.exception("OpenAI image generation failed")
            return None
    return None


async def _generate_with_replicate(prompt: str) -> bytes | None:
    """Генерация через Flux 1.1 Pro (Replicate). Бюджет: ~2₽/картинка."""
    token = settings.replicate_api_token
    if not token:
        return None

    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(
                "https://api.replicate.com/v1/models/black-forest-labs/flux-1.1-pro/predictions",
                headers=headers,
                json={"input": {"prompt": prompt, "aspect_ratio": "16:9", "output_format": "png", "safety_tolerance": 5}},
            )
            resp.raise_for_status()
            prediction = resp.json()

            get_url = prediction.get("urls", {}).get("get")
            if not get_url:
                return None

            for _ in range(60):
                await asyncio.sleep(2)
                poll_resp = await client.get(get_url, headers=headers)
                poll_resp.raise_for_status()
                poll_data = poll_resp.json()
                status = poll_data.get("status")
                if status == "succeeded":
                    output = poll_data.get("output")
                    image_url = output[0] if isinstance(output, list) else output
                    if isinstance(image_url, str) and image_url.startswith("http"):
                        img_resp = await client.get(image_url)
                        img_resp.raise_for_status()
                        return img_resp.content
                    return None
                elif status == "failed":
                    logger.error("Replicate prediction failed: %s", poll_data.get("error"))
                    return None

            logger.error("Replicate prediction timed out")
            return None
    except Exception:
        logger.exception("Replicate image generation failed")
        return None


async def generate_mannequin_image(description: str, is_premium: bool = False) -> bytes | None:
    """Шаг 2: генерация манекена.

    is_premium=True  → OpenAI Images (по умолчанию dall-e-3)
    is_premium=False → Flux 1.1 Pro (дешевле) с fallback на OpenAI
    """
    if not description:
        return None

    prompt = _build_mannequin_prompt(description)

    if is_premium:
        result = await _generate_with_openai(prompt)
        if result:
            return result
        return await _generate_with_replicate(prompt)
    else:
        if settings.replicate_api_token:
            result = await _generate_with_replicate(prompt)
            if result:
                return result
        return await _generate_with_openai(prompt)
