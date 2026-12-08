"""Вырезка фона через u2netp. Ошибка не должна ронять загрузку вещи."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from io import BytesIO
from pathlib import Path

from config.settings import settings

logger = logging.getLogger(__name__)

_SESSION = None
_SEM: asyncio.Semaphore | None = None
_SEM_LOOP: asyncio.AbstractEventLoop | None = None


def _semaphore() -> asyncio.Semaphore:
    """Один запуск за раз. Семафор привязан к текущему циклу событий."""
    global _SEM, _SEM_LOOP
    loop = asyncio.get_running_loop()
    if _SEM is None or _SEM_LOOP is not loop:
        _SEM = asyncio.Semaphore(1)
        _SEM_LOOP = loop
    return _SEM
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


def min_free_bytes() -> int:
    """Порог из CUTOUT_MIN_FREE_MB на момент вызова. 0 — проверку не делать."""
    raw = os.environ.get("CUTOUT_MIN_FREE_MB")
    if raw is None:
        value: object = settings.cutout_min_free_mb
    else:
        value = str(raw).strip()
    try:
        mb = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        logger.warning("CUTOUT_MIN_FREE_MB is not a number, using 350")
        return MIN_FREE_BYTES
    if mb < 0:
        logger.warning("CUTOUT_MIN_FREE_MB is negative, using 350")
        return MIN_FREE_BYTES
    return mb * 1024 * 1024


def cutout_timeout_seconds() -> float:
    """Таймаут процесса вырезки. Вне диапазона 1..60 остаётся 20 секунд."""
    raw = os.environ.get("CUTOUT_TIMEOUT_SECONDS")
    if raw is None:
        value: object = settings.cutout_timeout_seconds
    else:
        value = str(raw).strip()
    try:
        seconds = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        logger.warning("CUTOUT_TIMEOUT_SECONDS is not a number, using 20")
        return 20
    if seconds < 1 or seconds > 60:
        logger.warning("CUTOUT_TIMEOUT_SECONDS=%s is outside 1..60, using 20", seconds)
        return 20
    return float(seconds)


_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_ENV_KEEP = {
    "PATH",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "LANG",
}


def worker_argv() -> list[str]:
    return [sys.executable, "-m", "services.cutout_worker"]


def worker_cwd() -> str:
    return str(_PROJECT_ROOT)


def _worker_env() -> dict[str, str]:
    """В дочерний процесс не попадают токены и ключи родительского бота."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key in _ENV_KEEP or key.startswith("LC_")
    }
    env["MALLOC_ARENA_MAX"] = "2"
    env["OMP_NUM_THREADS"] = "2"
    env["CUTOUT_WORKER"] = "1"
    env["CUTOUT_MODEL_PATH"] = os.environ.get("CUTOUT_MODEL_PATH") or settings.cutout_model_path
    return env


def _is_png(data: bytes) -> bool:
    return data.startswith(b"\x89PNG\r\n\x1a\n")


def _log_result(status: str, code: object, started: float) -> None:
    logger.info(
        "Cutout status=%s code=%s elapsed=%.2f",
        status,
        code,
        time.perf_counter() - started,
    )


def _get_session():
    global _SESSION
    if _SESSION is not None:
        return _SESSION
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.log_severity_level = 3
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


# Замкнутый просвет цвета фона (щель между штанинами). Пороги консервативные.
_BG_BORDER_PX = 2
_BG_COLOR_DISTANCE = 26.0
_GAP_MIN_PIXELS = 64
_GAP_MAX_FRACTION = 0.08


def _border_median(rgb, border: int):
    import numpy as np

    height, width = rgb.shape[:2]
    edge = max(1, min(border, height // 2, width // 2))
    strips = [
        rgb[:edge, :, :],
        rgb[height - edge:, :, :],
        rgb[edge:height - edge, :edge, :],
        rgb[edge:height - edge, width - edge:, :],
    ]
    pixels = np.concatenate([part.reshape(-1, 3) for part in strips if part.size], axis=0)
    median = np.median(pixels.astype("float32"), axis=0)
    return median


def _outside_transparent(transparent):
    """Прозрачные пиксели, до которых можно дойти от края картинки."""
    import numpy as np

    height, width = transparent.shape
    outside = np.zeros((height, width), dtype=bool)
    outside[0, :] = transparent[0, :]
    outside[-1, :] = transparent[-1, :]
    outside[:, 0] |= transparent[:, 0]
    outside[:, -1] |= transparent[:, -1]
    for _ in range(max(height, width)):
        nxt = outside.copy()
        nxt[1:, :] |= outside[:-1, :]
        nxt[:-1, :] |= outside[1:, :]
        nxt[:, 1:] |= outside[:, :-1]
        nxt[:, :-1] |= outside[:, 1:]
        nxt &= transparent
        if np.array_equal(nxt, outside):
            return outside
        outside = nxt
    return outside


def _label_components(mask):
    """4-связные области. 0 — фон, дальше номера областей."""
    import numpy as np

    height, width = mask.shape
    labels = np.zeros((height, width), dtype=np.int32)
    current = 0
    ys, xs = np.where(mask)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if labels[y0, x0]:
            continue
        current += 1
        stack = [(y0, x0)]
        labels[y0, x0] = current
        while stack:
            y, x = stack.pop()
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < height and 0 <= nx < width and mask[ny, nx] and not labels[ny, nx]:
                    labels[ny, nx] = current
                    stack.append((ny, nx))
    return labels, current


def _clear_closed_background_gaps(rgb, alpha):
    """Делает прозрачными только внутренние замкнутые просветы цвета фона.

    Край картинки и области, которые соприкасаются с уже прозрачным фоном, не трогает.
    Маленький шум и слишком большую площадь (светлая вещь) оставляет как есть.
    """
    import numpy as np

    if alpha.ndim != 2 or rgb.ndim != 3 or rgb.shape[:2] != alpha.shape:
        return alpha
    opaque = alpha > 0.5
    opaque_count = int(opaque.sum())
    if opaque_count == 0:
        return alpha
    background = _border_median(rgb, _BG_BORDER_PX)
    distance = np.sqrt(((rgb.astype("float32") - background) ** 2).sum(axis=2))
    close = distance <= _BG_COLOR_DISTANCE
    outside = _outside_transparent(~opaque)
    labels, count = _label_components(opaque & close)
    if count == 0:
        return alpha
    height, width = alpha.shape
    border = np.zeros((height, width), dtype=bool)
    border[0, :] = True
    border[-1, :] = True
    border[:, 0] = True
    border[:, -1] = True
    cleaned = alpha.copy()
    removed = 0
    max_pixels = int(opaque_count * _GAP_MAX_FRACTION)
    for label_id in range(1, count + 1):
        component = labels == label_id
        area = int(component.sum())
        if area < _GAP_MIN_PIXELS or area > max_pixels or removed + area > max_pixels:
            continue
        if np.any(component & border):
            continue
        ring = np.zeros_like(component)
        ring[1:, :] |= component[:-1, :]
        ring[:-1, :] |= component[1:, :]
        ring[:, 1:] |= component[:, :-1]
        ring[:, :-1] |= component[:, 1:]
        ring &= ~component
        if np.any(ring & outside) or np.any(ring & border):
            continue
        cleaned[component] = 0.0
        removed += area
    return cleaned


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
    alpha = _clear_closed_background_gaps(np.asarray(image), alpha)
    mask_image = Image.fromarray((np.clip(alpha, 0, 1) * 255).astype("uint8"), mode="L")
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


async def _reap_worker(
    proc: asyncio.subprocess.Process | None,
    talk: asyncio.Task | None,
    clock: asyncio.Task | None,
) -> None:
    """Убивает процесс и дожидается задач. Семафор снаружи отпускается только после этого."""
    try:
        if clock is not None and not clock.done():
            clock.cancel()
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        if talk is not None and not talk.done():
            try:
                await asyncio.wait_for(asyncio.shield(talk), timeout=2)
            except Exception:
                if not talk.done():
                    talk.cancel()
                await asyncio.gather(talk, return_exceptions=True)
        pending = [item for item in (talk, clock) if item is not None]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if proc is not None and proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except Exception:
                pass
    except Exception:
        return


async def remove_background(image_bytes: bytes) -> tuple[bytes | None, str]:
    """Одна вырезка за раз, в отдельном процессе. Память проверяется уже под семафором.

    По таймауту и при отмене запроса процесс убивается до освобождения семафора.
    Нехватка памяти, таймаут и ошибка модели возвращают None и не роняют загрузку.
    """
    sem = _semaphore()
    await sem.acquire()
    started = time.perf_counter()
    proc: asyncio.subprocess.Process | None = None
    talk: asyncio.Task | None = None
    clock: asyncio.Task | None = None
    try:
        free, limit = memory_snapshot()
        needed = min_free_bytes()
        if needed > 0 and free is not None and free < needed:
            _log_skipped(free, limit)
            return None, "skipped_memory"
        try:
            proc = await asyncio.create_subprocess_exec(
                *worker_argv(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_worker_env(),
                cwd=worker_cwd(),
            )
        except Exception:
            _log_result("failed", "spawn", started)
            return None, "failed"
        talk = asyncio.create_task(proc.communicate(image_bytes))
        clock = asyncio.create_task(asyncio.sleep(cutout_timeout_seconds()))
        done, _pending = await asyncio.wait(
            {talk, clock},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if talk not in done:
            _log_result("failed", "timeout", started)
            return None, "failed"
        stdout, _stderr = talk.result()
        code = proc.returncode
        if code == 0 and stdout and _is_png(stdout):
            _log_result("ok", 0, started)
            return stdout, "ok"
        _log_result("failed", code, started)
        return None, "failed"
    except asyncio.CancelledError:
        raise
    except Exception:
        _log_result("failed", "error", started)
        return None, "failed"
    finally:
        try:
            await asyncio.shield(_reap_worker(proc, talk, clock))
        finally:
            sem.release()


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
