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

# Жёсткий запрет для обоих промптов: и edits, и текстовая генерация.
_DO_NOT_CHANGE_GARMENTS = (
    "Do not change the color, shade, pattern, cut or fit of any garment. "
    "Wide-leg stays wide-leg, straight stays straight. "
    "Do not replace a garment with a similar one."
)

TEXT_ONLY_CAPTION = (
    "Это стилизация по описанию. Цвет и крой могут немного отличаться. "
    "Рядом — твои настоящие вещи."
)

_SKIP_ATTR = {"", "unknown", "none", "null", "n/a", "-"}


class MannequinImage(bytes):
    """Картинка и путь, которым она получена: edits или generations."""

    path: str
    references: int

    def __new__(cls, data: bytes, path: str, references: int):
        image = bytes.__new__(cls, data)
        image.path = path
        image.references = int(references)
        return image


def _known_attr(value: object) -> str:
    text = " ".join(str(value or "").replace("_", " ").split())
    return "" if text.lower() in _SKIP_ATTR else text


def garment_attribute_line(items: list[dict] | None) -> str:
    """Цвет, узор и крой из базы, по одной короткой фразе на вещь. unknown пропускаем."""
    parts: list[str] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        bits: list[str] = []
        color = _known_attr(item.get("primary_color"))
        secondary = _known_attr(item.get("secondary_color"))
        kind = _known_attr(item.get("type"))
        color_name = f"{color}-{secondary}" if color and secondary else color
        lead = " ".join(part for part in (color_name, kind) if part)
        if lead:
            bits.append(lead)
        pattern = _known_attr(item.get("pattern"))
        scale = _known_attr(item.get("pattern_scale"))
        if pattern and pattern.lower() not in {"none", "solid", "plain"}:
            if scale and scale.lower() != "none":
                bits.append(f"{scale} {pattern}")
            else:
                bits.append(pattern)
        fit = _known_attr(item.get("fit_volume"))
        if fit:
            lowered = fit.lower()
            bits.append(fit if lowered == "oversized" or "fit" in lowered else f"{fit} fit")
        length = _known_attr(item.get("length"))
        if length and length.lower() != "none":
            bits.append(length)
        material = _known_attr(item.get("material"))
        if material:
            bits.append(material)
        lightness = _known_attr(item.get("lightness"))
        if lightness:
            bits.append(f"{lightness} lightness")
        if not bits:
            continue
        slot = _known_attr(item.get("category")) or "garment"
        parts.append(f"{slot}: {', '.join(bits)}")
    return "; ".join(parts)


def _with_garment_lock(prompt: str, garment_lock: str = "") -> str:
    parts = [prompt.strip()]
    lock = " ".join((garment_lock or "").split())
    if lock:
        parts.append(lock)
    parts.append(_DO_NOT_CHANGE_GARMENTS)
    return "\n".join(parts)


def mannequin_user_caption(
    image: bytes | None,
    *,
    quality_note: str = "",
    remaining_note: str = "",
) -> str:
    """Без метки пути подпись прежняя: так старые ответы не получают пометку стилизации."""
    if getattr(image, "path", "edits") == "generations":
        return f"{TEXT_ONLY_CAPTION}{quality_note}{remaining_note}"
    return f"Твой образ на манекене{quality_note}{remaining_note}"


def _mark_mannequin(data: bytes, path: str, references: int) -> MannequinImage:
    logger.info("mannequin image path=%s references=%s", path, references)
    return MannequinImage(data, path, references)


def cutout_on_white(png_bytes: bytes) -> bytes | None:
    """Вырезка на белом фоне. Исходные пиксели не пересчитываем, только подложка."""
    try:
        image = Image.open(BytesIO(png_bytes)).convert("RGBA")
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image, mask=image.getchannel("A"))
        buf = BytesIO()
        background.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        logger.exception("Failed to place cutout on white")
        return None


def _items_by_file_id(items: list[dict] | None) -> dict[str, dict]:
    mapped: dict[str, dict] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        for key in ("processed_file_id", "telegram_file_id"):
            file_id = item.get(key)
            if isinstance(file_id, str) and file_id:
                mapped[file_id] = item
    return mapped


def _cutout_reference(item: dict | None, user_id: int | None) -> bytes | None:
    if not item or item.get("id") is None or not user_id:
        return None
    try:
        from services.s3_storage_service import s3_service

        raw = s3_service.get_cutout(int(user_id), int(item["id"]))
    except Exception:
        logger.exception("Failed to read cutout for mannequin reference")
        return None
    if not raw:
        return None
    return cutout_on_white(raw) or raw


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


_PROMPT_BUDGET = 3900  # запас до лимита 4000, чтобы запрет не упирался в обрезку


def _fit_with_tail(head: str, description: str, tail: str, budget: int = _PROMPT_BUDGET) -> str:
    """Хвост (garment lock и запрет) остаётся целиком. Режется только описание."""
    description = description or ""
    if len(head) + len(description) + len(tail) <= budget:
        return head + description + tail
    room = budget - len(head) - len(tail)
    if room >= 0:
        return head + description[:room].rstrip() + tail
    if len(tail) >= budget:
        return tail[-budget:]
    return head[: budget - len(tail)].rstrip() + tail


def _lock_tail(garment_lock: str = "") -> str:
    lock = " ".join((garment_lock or "").split())
    parts = [lock] if lock else []
    parts.append(_DO_NOT_CHANGE_GARMENTS)
    return "\n" + "\n".join(parts)


def _build_mannequin_prompt(
    description: str,
    gender: str | None = None,
    garment_lock: str = "",
) -> str:
    figure = _figure_line(gender)
    head = (
        "Professional fashion photography of ONE faceless white fabric-covered mannequin, "
        "one figure, not two, not a pair, standing alone, front view, facing the camera, "
        "on a clean white studio background.\n"
        f"{figure}\n"
        "The mannequin wears this outfit:\n"
    )
    requirements = (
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
    tail = "\n\n" + _with_garment_lock(requirements, garment_lock)
    return _fit_with_tail(head, (description or "").strip(), tail)


def _build_edit_prompt(
    description: str,
    categories: list[str],
    gender: str | None = None,
    garment_lock: str = "",
) -> str:
    listed = ", ".join(categories) if categories else "garments"
    figure = _figure_line(gender)
    head = (
        f"The reference images show the exact garments (category: {listed}). "
        "Dress one white faceless mannequin, one figure, not two, not a pair, "
        "front view only, in exactly these garments. "
        f"{figure} "
        "Copy the exact color, shade, saturation, brightness, "
        "fabric texture and details from the reference photos; do not change colors. "
        "Clean white background, soft studio light, catalog photo. "
        f"{_MANNEQUIN_FRAME}."
    )
    tail = _lock_tail(garment_lock)
    hint = (description or "").strip()
    if not hint:
        return _fit_with_tail(head, "", tail)
    return _fit_with_tail(head + "\n\n", hint, tail)


# ─── Шаг 1: Vision-описание ───────────────────────────────


_MANNEQUIN_CATEGORIES = ("top", "bottom", "dress", "onepiece", "outerwear", "shoes", "accessories")


class MannequinBrief(NamedTuple):
    description: str
    references: list[tuple[str, bytes]]


async def describe_items_for_mannequin(
    bot,
    items_payload: dict[str, list[str]],
    extra_photos: dict[str, bytes] | None = None,
    wardrobe_items: list[dict] | None = None,
    user_id: int | None = None,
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
    by_file = _items_by_file_id(wardrobe_items)

    for category, file_id in slots:
        photo_bytes = _cutout_reference(by_file.get(file_id), user_id)
        if not photo_bytes and bot is not None:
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


def _limit_prompt(prompt: str) -> str:
    """Если промпт длиннее лимита, запрет и строка garment lock остаются."""
    text = prompt or ""
    if len(text) <= _MAX_PROMPT_LENGTH:
        return text
    logger.warning("Truncating image prompt from %d to %d chars", len(text), _MAX_PROMPT_LENGTH)
    marker = _DO_NOT_CHANGE_GARMENTS
    idx = text.rfind(marker)
    if idx == -1:
        return text[:_MAX_PROMPT_LENGTH]
    before = text[:idx].rstrip("\n")
    newline = before.rfind("\n")
    lock_line = before[newline + 1:].strip() if before else ""
    tail = f"{lock_line}\n{text[idx:]}" if lock_line and lock_line not in marker else text[idx:]
    if len(tail) >= _MAX_PROMPT_LENGTH:
        return tail[-_MAX_PROMPT_LENGTH:]
    room = _MAX_PROMPT_LENGTH - len(tail) - 1
    if room <= 0:
        return tail[:_MAX_PROMPT_LENGTH]
    return f"{text[:room].rstrip()}\n{tail}"


def openai_image_payload(model: str, prompt: str) -> dict:
    """Параметры images/generations. response_format не передаём: API отвечает 400."""
    name = (model or "").strip()
    kind = name.lower()
    text = _limit_prompt(prompt)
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
    text = _limit_prompt(prompt)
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
    garment_lock: str = "",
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
            _build_edit_prompt(
                description,
                [category for category, _photo in refs],
                gender,
                garment_lock,
            ),
            [photo for _category, photo in refs],
        )
        if edited:
            return _mark_mannequin(edited, "edits", len(refs))
        if not has_description:
            logger.info("mannequin edits returned nothing and vision description is empty, skipping generations")
            return None
        logger.info("mannequin edits returned nothing, falling back to generations")
    elif not has_description:
        logger.info("mannequin vision description is empty, skipping generations")
        return None

    prompt = _build_mannequin_prompt(description, gender, garment_lock)
    if is_premium:
        result = await _generate_with_openai(prompt)
        if result:
            return _mark_mannequin(result, "generations", 0)
        replicate = await _generate_with_replicate(prompt)
        return _mark_mannequin(replicate, "generations", 0) if replicate else None
    if settings.replicate_api_token:
        result = await _generate_with_replicate(prompt)
        if result:
            return _mark_mannequin(result, "generations", 0)
    result = await _generate_with_openai(prompt)
    return _mark_mannequin(result, "generations", 0) if result else None
