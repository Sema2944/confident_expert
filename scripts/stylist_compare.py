"""Слепая таблица двух ответов стилиста. Запускает владелец, не агент.

Файл JSON:
{
  "cases": [
    {
      "id": "1",
      "prompt": "офис, +2°C",
      "left": {"model": "модель-а", "text": "..."},
      "right": {"model": "модель-б", "text": "..."}
    }
  ]
}

Печатает перемешанные варианты без имён моделей и в конце ключ.
"""

from __future__ import annotations

import argparse
import json
import random
import sys


def _rows(payload: dict, seed: int) -> tuple[list[dict], list[str]]:
    rng = random.Random(seed)
    table = []
    key = []
    for case in payload.get("cases") or []:
        sides = [case.get("left") or {}, case.get("right") or {}]
        rng.shuffle(sides)
        case_id = str(case.get("id") or "")
        prompt = str(case.get("prompt") or "")
        mapped = []
        for index, side in enumerate(sides, start=1):
            table.append({
                "case": case_id,
                "prompt": prompt,
                "variant": str(index),
                "text": str(side.get("text") or "").replace("\n", " "),
            })
            mapped.append(f"{index}={side.get('model') or '?'}")
        key.append(f"кейс {case_id}: " + "; ".join(mapped))
    return table, key


def render(payload: dict, seed: int) -> str:
    table, key = _rows(payload, seed)
    lines = [
        "| кейс | повод | вариант | текст |",
        "| --- | --- | --- | --- |",
    ]
    for row in table:
        text = row["text"].replace("|", "/")
        prompt = row["prompt"].replace("|", "/")
        lines.append(f"| {row['case']} | {prompt} | {row['variant']} | {text} |")
    lines.append("")
    lines.append("Ключ (после оценки):")
    for row in key:
        lines.append(f"- {row}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Слепое сравнение двух ответов стилиста")
    parser.add_argument("path", help="JSON с примерами и двумя ответами")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    payload = json.loads(open(args.path, encoding="utf-8").read())
    sys.stdout.write(render(payload, args.seed))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
