"""Одна вырезка в отдельном процессе. Фото читается из stdin, PNG пишется в stdout."""

from __future__ import annotations

import os
import sys


def main() -> int:
    # Settings требует токен бота. Настоящий токен в процесс не передаётся.
    if not (os.environ.get("BOT_TOKEN") or os.environ.get("MAX_BOT_TOKEN")):
        os.environ["BOT_TOKEN"] = "cutout-worker"
    image = sys.stdin.buffer.read()
    if not image:
        print("cutout worker: empty input", file=sys.stderr)
        return 1
    try:
        from services.cutout_service import cutout_png

        png, status = cutout_png(image)
    except Exception as exc:
        print(f"cutout worker failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    if status != "ok" or not png:
        print("cutout worker rejected the mask", file=sys.stderr)
        return 3
    sys.stdout.buffer.write(png)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
