"""Вырезка фона через u2netp. Ошибка не должна ронять загрузку вещи."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from io import BytesIO

from config.settings import settings

logger = logging.getLogger(__name__)

_SESSION = None
_SEM = asyncio.Semaphore(1)
_MEAN = (0.485, 0.456, 0.406)
_STD = (0.229, 0.224, 0.225)
MIN_FREE_BYTES = 350 * 1024 * 1024
_MIN_FREE_BYTES = MIN_FREE_BYTES
_CGROUP_PAIRS = (
    (
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory.current",
        "/sys/fs/cgroup/memory.stat",
    ),
    (
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
        "/sys/fs/cgroup/memory/memory.usage_in_bytes",
        "/sys/fs/cgroup/memory/memory.stat",
    ),
)


def _inactive_file(stat_path: str) -> int:
    """Страничный кэш, который docker stats вычитает из memory.current."""
    if not os.path.isfile(stat_path):
        return 0
    inactive = 0
    total_inactive = None
    try:
        for line in open(stat_path, encoding="utf-8"):
            parts = line.split()
            if len(parts) != 2:
                continue
            key, value = parts
            if key == "inactive_file":
                inactive = int(value)
            elif key == "total_inactive_file":
                total_inactive = int(value)
    except (OSError, ValueError):
        return 0
    return inactive if total_inactive is None else total_inactive


def memory_snapshot() -> tuple[int | None, int | None]:
    """Свободная память и лимит cgroup. (None, None) — файлов нет, защиту не применяем.

    Для cgroup v2 из занятого вычитается inactive_file, как в docker stats.
    """
    for limit_path, current_path, stat_path in _CGROUP_PAIRS:
        if not (os.path.isfile(limit_path) and os.path.isfile(current_path)):
            continue
        try:
            limit_text = open(limit_path, encoding="utf-8").read().strip()
            current_text = open(current_path, encoding="utf-8").read().strip()
            if limit_text == "max":
                return None, None
            limit = int(limit_text)
            current = int(current_text)
        except (OSError, ValueError):
            continue
        if limit <= 0 or limit > 1 << 60:
            return None, None
        current = max(0, current - _inactive_file(stat_path))
        return max(0, limit - current), limit
    return None, None


def memory_free_bytes() -> int | None:
    """Свободная память контейнера. None — файлов cgroup нет, защиту не применяем."""
    free, _limit = memory_snapshot()
    return free


def _log_skipped(free: int, limit: int | None) -> None:
    logger.info(
        "Cutout skipped_memory free_mb=%.1f limit_mb=%.1f",
        free / (1024 * 1024),
        (limit or 0) / (1024 * 1024),
    )


def _get_session():
    global _SESSION
    if _SESSION is not None:
        return _SESSION
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    options.intra_op_num_threads = 2
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    _SESSION = ort.InferenceSession(
        settings.cutout_model_path,
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )
    return _SESSION


def _run_model(tensor):
    session = _get_session()
    input_name = session.get_inputs()[0].name
    output = session.run(None, {input_name: tensor})[0]
    return output


def cutout_png(image_bytes: bytes) -> tuple[bytes | None, str]:
    """PNG с прозрачностью или (None, failed). Исключения наружу не выпускает вызывающий async-слой."""
    import numpy as np
    from PIL import Image

    image = Image.open(BytesIO(image_bytes)).convert("RGB")
    resized = image.resize((320, 320), Image.Resampling.LANCZOS)
    array = np.asarray(resized).astype("float32") / 255.0
    for channel, mean, std in zip(range(3), _MEAN, _STD):
        array[:, :, channel] = (array[:, :, channel] - mean) / std
    tensor = np.transpose(array, (2, 0, 1))[None, ...]
    mask = np.asarray(_run_model(tensor), dtype="float32").squeeze()
    if mask.ndim != 2:
        return None, "failed"
    mask_image = Image.fromarray((np.clip(mask, 0, 1) * 255).astype("uint8"), mode="L")
    mask_image = mask_image.resize(image.size, Image.Resampling.BILINEAR)
    alpha = np.asarray(mask_image, dtype="float32") / 255.0
    ratio = float((alpha > 0.5).mean())
    if ratio < 0.03 or ratio > 0.97:
        return None, "failed"
    rgba = image.convert("RGBA")
    rgba.putalpha(mask_image)
    ys, xs = np.where(alpha > 0.04)
    if len(xs) == 0:
        return None, "failed"
    left = max(int(xs.min()) - 4, 0)
    top = max(int(ys.min()) - 4, 0)
    right = min(int(xs.max()) + 5, rgba.width)
    bottom = min(int(ys.max()) + 5, rgba.height)
    cropped = rgba.crop((left, top, right, bottom))
    buffer = BytesIO()
    cropped.save(buffer, format="PNG")
    return buffer.getvalue(), "ok"


async def _release_when_done(task: asyncio.Task) -> None:
    try:
        await task
    except Exception:
        logger.exception("Cutout thread failed")
    finally:
        _SEM.release()


async def remove_background(image_bytes: bytes) -> tuple[bytes | None, str]:
    """Один запуск за раз. Нехватка памяти, таймаут и ошибка модели → None.

    По таймауту ответ возвращается, но семафор держится, пока поток вырезки не закончит.
    Иначе следующий запуск стартует параллельно и удваивает память.
    """
    free, limit = memory_snapshot()
    if free is not None and free < MIN_FREE_BYTES:
        _log_skipped(free, limit)
        return None, "skipped_memory"
    await _SEM.acquire()
    task = asyncio.create_task(asyncio.to_thread(cutout_png, image_bytes))
    try:
        png, status = await asyncio.wait_for(asyncio.shield(task), timeout=20)
    except TimeoutError:
        logger.info("Cutout timed out after 20s; the lock stays until the thread finishes")
        asyncio.create_task(_release_when_done(task))
        return None, "failed"
    except Exception:
        logger.exception("Cutout failed")
        if task.done():
            _SEM.release()
        else:
            asyncio.create_task(_release_when_done(task))
        return None, "failed"
    _SEM.release()
    if not png:
        logger.info("Cutout rejected, status=%s", status)
        return None, status or "failed"
    return png, "ok"


async def ensure_cutout(user_id: int, item_id: int, image_bytes: bytes) -> str | None:
    """Сохраняет вырезку в S3 и metadata. При выключенном флаге или без S3 ничего не делает."""
    if not settings.cutout_enabled or not image_bytes:
        return None
    from services.s3_storage_service import s3_service

    if not s3_service.enabled:
        return None
    png, status = await remove_background(image_bytes)
    from bot.storage import update_item_metadata

    if png and status == "ok":
        stored = s3_service.upload_cutout(user_id, item_id, png)
        if not stored:
            status = "failed"
            png = None
    metadata = {
        "cutout_status": status if status in {"ok", "failed", "skipped_memory"} else "failed",
        "cutout_model": "u2netp",
        "cutout_v": "1",
        "cutout_retry_at": str(int(time.time())),
    }
    try:
        await update_item_metadata(user_id, item_id, metadata)
    except Exception:
        logger.exception("Failed to store cutout status for item %s", item_id)
    return metadata["cutout_status"]
