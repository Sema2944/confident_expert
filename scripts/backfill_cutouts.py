"""Дозаполняет вырезки уже загруженных вещей.

По умолчанию только считает кандидатов и ничего не пишет.
Запуск с --apply обрабатывает вещи по одной. Скрипт не трогает исходные фото.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from io import BytesIO

logger = logging.getLogger("backfill_cutouts")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Backfill wardrobe cutouts. Dry-run unless --apply.")
    parser.add_argument("--apply", action="store_true", help="Записать вырезки. Без флага ничего не меняется.")
    parser.add_argument("--sleep", type=float, default=0.5)
    parser.add_argument("--limit", type=int, default=0, help="Сколько вещей обработать. 0 — без ограничения.")
    parser.add_argument("--user-id", type=int, default=0)
    parser.add_argument("--only-failed", action="store_true")
    return parser


def select_candidates(rows: list[dict], *, user_id: int | None, only_failed: bool) -> list[dict]:
    chosen: list[dict] = []
    for row in rows:
        if user_id and int(row.get("user_id") or 0) != int(user_id):
            continue
        status = str(row.get("cutout_status") or "")
        if status == "ok":
            continue
        if only_failed and status != "failed":
            continue
        chosen.append(row)
    return chosen


async def load_candidates() -> list[dict]:
    from bot.storage import _ITEM_COLS, _build_item_payload, _connect

    async with _connect() as db:
        rows = await db.fetch(
            f"SELECT user_id, {_ITEM_COLS} FROM wardrobe_items ORDER BY id ASC",
        )
    items: list[dict] = []
    for row in rows:
        item = _build_item_payload(row)
        item["user_id"] = row["user_id"]
        items.append(item)
    return items


async def _telegram_bytes(file_id: str) -> bytes:
    from bot.main import create_telegram_bot
    from config.settings import settings

    token = (settings.bot_token or "").strip()
    if not token or not file_id or file_id.startswith("max:"):
        return b""
    bot = create_telegram_bot(token)
    try:
        telegram_file = await bot.get_file(file_id)
        buffer = BytesIO()
        await bot.download_file(telegram_file.file_path, destination=buffer)
        return buffer.getvalue()
    finally:
        await bot.session.close()


async def process_one(row: dict) -> str:
    from services.cutout_service import _log_skipped, ensure_cutout, memory_snapshot, min_free_bytes
    from services.s3_storage_service import s3_service

    free, limit = memory_snapshot()
    needed = min_free_bytes()
    if needed > 0 and free is not None and free < needed:
        _log_skipped(free, limit)
        from bot.storage import update_item_metadata

        await update_item_metadata(
            int(row["user_id"]),
            int(row["id"]),
            {"cutout_status": "skipped_memory", "cutout_model": "u2netp", "cutout_v": "1"},
        )
        return "skipped_memory"
    image = b""
    if s3_service.enabled:
        image = s3_service.get_photo(int(row["user_id"]), int(row["id"])) or b""
    if not image:
        file_id = str(row.get("telegram_file_id") or "")
        image = await _telegram_bytes(file_id)
        if image:
            try:
                image = s3_service._compress_photo(image)
            except Exception:
                logger.info("item_id=%s status=failed", row.get("id"))
                return "failed"
    if not image:
        return "no_photo"
    status = await ensure_cutout(int(row["user_id"]), int(row["id"]), image)
    return status or "failed"


async def run(
    argv: list[str] | None = None,
    *,
    loader=None,
    processor=None,
    output=None,
) -> int:
    args = build_parser().parse_args(argv)
    rows = await (loader or load_candidates)()
    user_id = args.user_id or None
    chosen = select_candidates(rows, user_id=user_id, only_failed=args.only_failed)
    print(f"total={len(chosen)}", file=output)
    if not args.apply:
        print("dry-run", file=output)
        return 0
    from config.settings import settings

    if not settings.cutout_enabled:
        print("включи CUTOUT_ENABLED=true", file=output)
        print("processed=0 failed=0 skipped_memory=0 no_photo=0", file=output)
        return 2
    limit = args.limit if args.limit and args.limit > 0 else len(chosen)
    done = failed = skipped = missing = 0
    worker = processor or process_one
    for row in chosen[:limit]:
        item_id = row.get("id")
        try:
            status = await worker(row)
        except Exception:
            status = "error"
        if status == "ok":
            done += 1
        elif status == "skipped_memory":
            skipped += 1
        elif status == "no_photo":
            missing += 1
        else:
            failed += 1
        print(f"item_id={item_id} status={status}", file=output)
        if args.sleep > 0:
            await asyncio.sleep(args.sleep)
    print(
        f"processed={done} failed={failed} skipped_memory={skipped} no_photo={missing}",
        file=output,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(argv))


if __name__ == "__main__":
    raise SystemExit(main())
