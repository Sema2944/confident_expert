"""Визуализация образа на манекене из реальных фото пользователя.

Двухуровневая генерация:
- Trial → Flux 1.1 Pro (Replicate) — дешёвый, быстрый, приемлемое качество
- Premium → OpenAI Images, по умолчанию dall-e-3
"""

import asyncio
import base64
import logging
from io import BytesIO
from typing import NamedTuple

import httpx
from PIL import Image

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


_MANNEQUIN_FRAME = (
    "one mannequin, one figure, not two, not a pair: "
    "the single mannequin fills the frame, full body from head to base, large, "
    "about 90% of image height, minimal empty margins"
)


def _figure_line(gender: str | None) -> str:
    """Посадка фигуры. Без выбранного пола не подставляем женский силуэт."""
    if gender == "male":
        return (
            "Male figure with a masculine build and masculine fit. "
            "No dress, no skirt, no feminine silhouette."
        )
    if gender == "female":
        return "Female figure with a feminine build and feminine fit."
    return (
        "Neutral figure. Do not assume a feminine silhouette, a dress, or a skirt "
        "unless the outfit itself is a dress."
    )


def _build_mannequin_prompt(description: str, gender: str | None = None) -> str:
    figure = _figure_line(gender)
    return (
        "Professional fashion photography of ONE faceless white fabric-covered mannequin, "
        "one figure, not two, not a pair, standing alone, front view, facing the camera, "
        "on a clean white studio background.\n"
        f"{figure}\n"
        "The mannequin wears this outfit:\n"
        f"{description}\n\n"
        "Requirements:\n"
        "- One mannequin only, one figure, not two, not a pair, no second figure beside it\n"
        "- Front view only\n"
        "- Smooth egg-shaped head, no face features\n"
        "- Metal circular base plate visible under the mannequin\n"
        "- Natural fabric draping, realistic textures and colors\n"
        f"- {_MANNEQUIN_FRAME}\n"
        "- Soft diffused studio lighting, gentle shadows\n"
        "- Clean white background\n"
        "- Photo-realistic quality, fashion catalog style"
    )


def _build_edit_prompt(description: str, categories: list[str], gender: str | None = None) -> str:
    listed = ", ".join(categories) if categories else "garments"
    figure = _figure_line(gender)
    prompt = (
        f"The reference images show the exact garments (category: {listed}). "
        "Dress one white faceless mannequin, one figure, not two, not a pair, "
        "front view only, in exactly these garments. "
        f"{figure} "
        "Copy the exact color, shade, saturation, brightness, "
        "fabric texture and details from the reference photos; do not change colors. "
        "Clean white background, soft studio light, catalog photo. "
        f"{_MANNEQUIN_FRAME}."
    )
    hint = (description or "").strip()
    if hint:
        prompt = f"{prompt}\n\n{hint}"
    return prompt


# ─── Шаг 1: Vision-описание ───────────────────────────────


_MANNEQUIN_CATEGORIES = ("top", "bottom", "dress", "onepiece", "outerwear", "shoes", "accessories")


class MannequinBrief(NamedTuple):
    description: str
    references: list[tuple[str, bytes]]


async def describe_items_for_mannequin(
    bot,
    items_payload: dict[str, list[str]],
    extra_photos: dict[str, bytes] | None = None,
) -> MannequinBrief:
    """Шаг 1: фото вещей → vision-описание и те же байты для images/edits.

    extra_photos — запас, если Telegram не отдал файл. Бот его не передаёт.
    """
    slots: list[tuple[str, str]] = []
    for category in _MANNEQUIN_CATEGORIES:
        for file_id in items_payload.get(category) or []:
            slots.append((category, file_id))
    slots = slots[:5]
    if not slots:
        return MannequinBrief("", [])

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
        "Формат: пронумерованный список, по одной вещи, с её категорией."
    )}]
    references: list[tuple[str, bytes]] = []

    for category, file_id in slots:
        photo_bytes = None
        if bot is not None:
            try:
                photo_bytes = await download_telegram_photo(bot, file_id)
            except Exception:
                logger.exception("Failed to download photo %s", file_id)
                photo_bytes = None
        if not photo_bytes and extra_photos:
            photo_bytes = extra_photos.get(file_id)
        if not photo_bytes:
            continue
        references.append((category, photo_bytes))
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
    return MannequinBrief((vision or "").strip(), references)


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
            "aspect_ratio": "3:4",
        }
    if kind.startswith("dall-e-3"):
        size = "1792x1024"
    elif kind.startswith("dall-e-2"):
        size = "1024x1024"
    elif "gpt-image" in kind:
        size = "1024x1536"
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
            async with ai_async_client(120.0, kind="image") as client:
                resp = await client.post(
                    f"{settings.image_api_base.rstrip('/')}/images/generations",
                    headers={"Authorization": f"Bearer {settings.image_api_key}", "Content-Type": "application/json"},
                    json=payload,
                )
                resp.raise_for_status()
                body = resp.json()
                logger.info(
                    "mannequin image path=generations references=0 usage=%s",
                    body.get("usage") if isinstance(body, dict) else None,
                )
                item = body["data"][0]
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


def _model_uses_reference_edits(model: str) -> bool:
    kind = (model or "").lower()
    return "flux" in kind or "gpt-image" in kind


# BFL отклоняет input_references, у которых меньшая сторона меньше 256 px.
_MIN_REFERENCE_SIDE = 256


def _fit_reference(image: Image.Image, max_side: int = 1024, min_side: int = _MIN_REFERENCE_SIDE) -> Image.Image:
    image.thumbnail((max_side, max_side))
    width, height = image.size
    short, long = min(width, height), max(width, height)
    if 0 < short < min_side:
        scale = min(min_side / short, max_side / long)
        size = (
            min(max_side, max(1, round(width * scale))),
            min(max_side, max(1, round(height * scale))),
        )
        image = image.resize(size, Image.Resampling.LANCZOS)
    return image


def _jpeg_max_side(photo_bytes: bytes, max_side: int = 1024) -> bytes:
    image = _fit_reference(Image.open(BytesIO(photo_bytes)).convert("RGB"), max_side=max_side)
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _horizontal_collage(photos: list[bytes]) -> bytes:
    frames = []
    for raw in photos:
        frames.append(_fit_reference(Image.open(BytesIO(raw)).convert("RGB")))
    height = max(frame.height for frame in frames)
    width = sum(frame.width for frame in frames)
    canvas = Image.new("RGB", (max(width, 1), max(height, 1)), (255, 255, 255))
    x = 0
    for frame in frames:
        canvas.paste(frame, (x, (height - frame.height) // 2))
        x += frame.width
    canvas.thumbnail((1024, 1024))
    if canvas.height < _MIN_REFERENCE_SIDE:
        # Длинная лента после уменьшения ниже 256 px: добираем высоту белыми полями, ширина остаётся ≤ 1024.
        padded = Image.new("RGB", (canvas.width, _MIN_REFERENCE_SIDE), (255, 255, 255))
        padded.paste(canvas, (0, (_MIN_REFERENCE_SIDE - canvas.height) // 2))
        canvas = padded
    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


_COLLAGE_RETRY_MARKERS = (
    "image",
    "input_reference",
    "reference",
    "pixels",
    "too small",
    "dimension",
    "file format",
    "unsupported format",
)


def _should_retry_edits_with_collage(status: int, text: str) -> bool:
    """400 про сами референсы (число, размер, формат) — пробуем один коллаж. Прочие 400 — нет."""
    if status != 400:
        return False
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _COLLAGE_RETRY_MARKERS)


def _edit_fields(model: str, prompt: str) -> dict[str, str]:
    text = prompt if len(prompt) <= _MAX_PROMPT_LENGTH else prompt[:_MAX_PROMPT_LENGTH]
    kind = (model or "").lower()
    fields = {"model": (model or "").strip(), "prompt": text, "n": "1"}
    if "flux" in kind:
        fields["resolution"] = "1K"
        fields["aspect_ratio"] = "3:4"
    elif "gpt-image" in kind:
        fields["size"] = "1024x1536"
    return fields


def _log_image_response(path: str, references: int, body: dict) -> None:
    usage = body.get("usage") if isinstance(body, dict) else None
    logger.info("mannequin image path=%s references=%s usage=%s", path, references, usage)


async def _read_image_result(client, body: dict) -> bytes | None:
    item = (body.get("data") or [{}])[0]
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


async def _post_edit(client, fields: dict[str, str], files: list[tuple]) -> bytes | None:
    resp = await client.post(
        f"{settings.image_api_base.rstrip('/')}/images/edits",
        headers={"Authorization": f"Bearer {settings.image_api_key}"},
        data=fields,
        files=files,
    )
    resp.raise_for_status()
    body = resp.json()
    _log_image_response("edits", len(files), body)
    return await _read_image_result(client, body)


async def _edit_with_openai(prompt: str, reference_images: list[bytes]) -> bytes | None:
    """POST images/edits. Несколько image[]; при 400 про референсы — один коллаж."""
    if not settings.image_api_key or not reference_images:
        return None
    jpegs = []
    for raw in reference_images:
        try:
            jpegs.append(_jpeg_max_side(raw))
        except Exception:
            logger.exception("Failed to prepare reference photo for images/edits")
    if not jpegs:
        return None
    fields = _edit_fields(settings.image_model, prompt)
    many = [("image[]", (f"garment-{index}.jpg", blob, "image/jpeg")) for index, blob in enumerate(jpegs)]
    try:
        async with ai_async_client(120.0, kind="image") as client:
            try:
                return await _post_edit(client, fields, many)
            except httpx.HTTPStatusError as exc:
                text = (exc.response.text or "")
                if not _should_retry_edits_with_collage(exc.response.status_code, text):
                    logger.error("OpenAI images/edits failed: %s", text[:500])
                    return None
                logger.info("images/edits rejected references (%s), retrying with one collage", text[:200])
                try:
                    collage = _horizontal_collage(jpegs)
                except Exception:
                    logger.exception("Failed to build reference collage")
                    return None
                single = [("image", ("collage.jpg", collage, "image/jpeg"))]
                try:
                    return await _post_edit(client, fields, single)
                except httpx.HTTPStatusError as second:
                    logger.error("OpenAI images/edits collage failed: %s", (second.response.text or "")[:500])
                    return None
    except Exception:
        logger.exception("OpenAI images/edits failed")
        return None


async def generate_mannequin_image(
    description: str,
    is_premium: bool = False,
    references: list[tuple[str, bytes]] | None = None,
    gender: str | None = None,
) -> bytes | None:
    """Шаг 2: сначала images/edits по фото, иначе текстовая генерация по vision-описанию.

    Без описания текстовую генерацию не запускаем: модель нарисует одежду «из головы».
    """
    refs = list(references or [])
    has_description = bool((description or "").strip())
    if not has_description and not refs:
        return None

    kind = (settings.image_model or "").lower()
    if refs and settings.image_use_references and _model_uses_reference_edits(kind):
        edited = await _edit_with_openai(
            _build_edit_prompt(description, [category for category, _photo in refs], gender),
            [photo for _category, photo in refs],
        )
        if edited:
            return edited
        if not has_description:
            logger.info("mannequin edits returned nothing and vision description is empty, skipping generations")
            return None
        logger.info("mannequin edits returned nothing, falling back to generations")
    elif not has_description:
        logger.info("mannequin vision description is empty, skipping generations")
        return None

    prompt = _build_mannequin_prompt(description, gender)
    if is_premium:
        result = await _generate_with_openai(prompt)
        if result:
            return result
        return await _generate_with_replicate(prompt)
    if settings.replicate_api_token:
        result = await _generate_with_replicate(prompt)
        if result:
            return result
    return await _generate_with_openai(prompt)
