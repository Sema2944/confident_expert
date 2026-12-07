import asyncio
import logging
import os
import time
from io import BytesIO

from services.photo_template_service import PhotoTemplateService

logger = logging.getLogger(__name__)


def settings_cutout_enabled() -> bool:
    from config.settings import settings

    return bool(settings.cutout_enabled)


_RETRY_AFTER_SECONDS = 30 * 60
_QUEUE_MAX_DEFAULT = 8
_BACKGROUND_CUTOUTS: set[asyncio.Task] = set()
_QUEUED_ITEMS: set[tuple[int, int]] = set()


def _queue_limit() -> int:
    raw = os.environ.get("CUTOUT_QUEUE_MAX", str(_QUEUE_MAX_DEFAULT))
    try:
        limit = int(str(raw).strip())
    except (TypeError, ValueError):
        return _QUEUE_MAX_DEFAULT
    return limit if limit > 0 else _QUEUE_MAX_DEFAULT


def _schedule_cutout(user_id: int, item_id: int, photo: bytes) -> bool:
    """Ставит вырезку в очередь и не ждёт её. Повтор той же вещи и переполненная очередь пропускаются."""
    from services.cutout_service import ensure_cutout

    key = (int(user_id), int(item_id))
    if key in _QUEUED_ITEMS or len(_QUEUED_ITEMS) >= _queue_limit():
        return False
    _QUEUED_ITEMS.add(key)

    async def _run() -> str | None:
        return await ensure_cutout(user_id, item_id, photo)

    try:
        task = asyncio.create_task(_run())
    except Exception:
        _QUEUED_ITEMS.discard(key)
        raise
    _BACKGROUND_CUTOUTS.add(task)

    def _done(done: asyncio.Task) -> None:
        _QUEUED_ITEMS.discard(key)
        _BACKGROUND_CUTOUTS.discard(done)
        if done.cancelled():
            return
        error = done.exception()
        if error is not None:
            logger.warning(
                "Background cutout failed item=%s error=%s",
                key[1],
                type(error).__name__,
            )

    task.add_done_callback(_done)
    return True


def _retry_due(retry_at: str) -> bool:
    try:
        stamp = float(retry_at)
    except (TypeError, ValueError):
        return True
    return (time.time() - stamp) >= _RETRY_AFTER_SECONDS


class OutfitImageService:
    _CATEGORY_ORDER = ["top", "bottom", "dress", "outerwear", "shoes", "accessories", "headwear"]

    async def render_outfit_image(
        self,
        bot,
        items_payload: dict[str, list[str]],
        template_name: str = "outfit_story",
        s3_items: dict[str, tuple[int, int]] | None = None,
        occasion: str | None = None,
        season: str | None = None,
    ) -> bytes | None:
        """Байты PNG или None. Подпись вызова прежняя: без вырезок остаётся старый шаблон."""
        wanted = [category for category in self._CATEGORY_ORDER if items_payload.get(category)]
        cutouts: dict[str, object] = {}
        originals: dict[str, object] = {}
        labels: dict[str, str] = {}
        for category in wanted:
            file_id = next((value for value in items_payload.get(category, []) if value), None)
            if not file_id:
                labels[category] = "none"
                continue
            s3_info = (s3_items or {}).get(file_id)
            user_id = s3_info[0] if s3_info else None
            item_id = s3_info[1] if s3_info else None
            cutout_status = str(s3_info[2] or "") if s3_info and len(s3_info) > 2 else ""
            retry_at = str(s3_info[3] or "") if s3_info and len(s3_info) > 3 else ""
            labels[category] = cutout_status or "none"
            cutout = await self._load_cutout(user_id, item_id, cutout_status, retry_at)
            if cutout is not None:
                cutouts[category] = cutout
                continue
            if cutout_status == "ok":
                labels[category] = "opaque"
            image = await self._download_image(
                bot=bot, file_id=file_id,
                user_id=user_id, item_id=item_id,
            )
            if image is not None:
                originals[category] = image
        if not cutouts and not originals:
            return None
        if wanted and all(category in cutouts for category in wanted):
            from services.collage_service import render_collage

            composed = render_collage(cutouts, occasion=occasion, season=season)
        else:
            missing = [
                f"{category}:{labels.get(category, 'none')}"
                for category in wanted
                if category not in cutouts
            ]
            present = [category for category in wanted if category in cutouts]
            logger.info(
                "collage_fallback missing=[%s] with_cutout=[%s]",
                ",".join(missing),
                ",".join(present),
            )
            merged = {}
            for category in wanted:
                image = originals.get(category) or cutouts.get(category)
                if image is None:
                    continue
                merged[category] = image.convert("RGB") if hasattr(image, "convert") else image
            if not merged:
                return None
            composed = self._compose_outfit(merged, template_name=template_name)
        buffer = BytesIO()
        composed.save(buffer, format="PNG")
        return buffer.getvalue()

    async def _load_cutout(
        self,
        user_id: int | None,
        item_id: int | None,
        cutout_status: str = "",
        retry_at: str = "",
    ):
        if user_id is None or item_id is None:
            return None
        status = str(cutout_status or "")
        enabled = settings_cutout_enabled()
        if status != "ok" and not enabled:
            return None
        if status == "failed":
            return None
        if status == "skipped_memory" and not _retry_due(retry_at):
            return None
        from PIL import Image

        try:
            from services.s3_storage_service import s3_service

            png = s3_service.get_cutout(user_id, item_id) if s3_service.enabled else None
            key = (int(user_id), int(item_id))
            queued = key in _QUEUED_ITEMS or len(_QUEUED_ITEMS) >= _queue_limit()
            if png is None and enabled and status != "ok" and not queued:
                photo = s3_service.get_photo(user_id, item_id) if s3_service.enabled else None
                if photo:
                    _schedule_cutout(user_id, item_id, photo)
            if not png:
                return None
            image = Image.open(BytesIO(png))
            image.load()
            rgba = image.convert("RGBA")
            if rgba.getchannel("A").getextrema()[0] == 255:
                return None
            return rgba
        except Exception:
            logger.debug("Cutout is unavailable for user=%s item=%s", user_id, item_id)
            return None

    async def _download_image(
        self, bot, file_id: str,
        user_id: int | None = None, item_id: int | None = None,
    ):
        from PIL import Image

        # Try S3 via authorized boto3 first
        if user_id is not None and item_id is not None:
            try:
                from services.s3_storage_service import s3_service
                photo_bytes = s3_service.get_photo(user_id, item_id)
                if photo_bytes:
                    image = Image.open(BytesIO(photo_bytes))
                    image.load()
                    return image.convert("RGB")
            except Exception:
                logger.debug("S3 download failed for user=%s item=%s, falling back to Telegram", user_id, item_id)

        # Fallback to Telegram file_id
        try:
            telegram_file = await bot.get_file(file_id)
            content = BytesIO()
            await bot.download_file(telegram_file.file_path, destination=content)
            content.seek(0)
            image = Image.open(content)
            image.load()
            return image.convert("RGB")
        except Exception:
            return None

    @staticmethod
    def _compose_outfit(category_images, template_name: str = "outfit_story"):
        # Auto-select layout based on outfit composition
        if "outerwear" in category_images:
            template_name = "outfit_story_outerwear"
        else:
            template_name = "outfit_story"

        template_images = {}
        if category_images.get("dress") is not None:
            template_images["dress"] = category_images["dress"]
        else:
            if category_images.get("outerwear") is not None:
                template_images["outerwear"] = category_images["outerwear"]
            if category_images.get("top") is not None:
                template_images["top"] = category_images["top"]
            if category_images.get("bottom") is not None:
                template_images["bottom"] = category_images["bottom"]

        if category_images.get("shoes") is not None:
            template_images["shoes"] = category_images["shoes"]

        if category_images.get("accessories") is not None:
            template_images["accessories"] = category_images["accessories"]
        elif category_images.get("headwear") is not None:
            template_images["accessories"] = category_images["headwear"]

        return PhotoTemplateService.compose(template_images, template_name=template_name)
