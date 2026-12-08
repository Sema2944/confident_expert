"""Один JSON-вызов chat/completions и строка журнала токенов.

Ключ, заголовки и тело запроса в журнал не попадают.
"""

from __future__ import annotations

import json
import logging
import time

from config.settings import settings
from services.ai_http import ai_async_client

logger = logging.getLogger(__name__)


def _model_for(task: str, model: str | None) -> str:
    chosen = (model or "").strip()
    if chosen:
        return chosen
    if task == "stylist":
        named = (settings.stylist_model or "").strip()
        if named:
            return named
    return settings.ai_model


def _has_image(messages: list[dict]) -> bool:
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and (part.get("type") == "image_url" or "image_url" in part):
                    return True
    return False


async def chat_json(
    task: str,
    messages: list[dict],
    *,
    model: str | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    timeout: float = 60.0,
) -> dict:
    """Один chat/completions. Прокси и повтор соединения остаются в ai_async_client."""
    chosen = _model_for(task, model)
    body: dict = {
        "model": chosen,
        "response_format": {"type": "json_object"},
        "messages": messages,
    }
    if temperature is not None:
        body["temperature"] = temperature
    if max_tokens is not None:
        if settings.ai_use_completion_tokens:
            body["max_completion_tokens"] = max_tokens
        else:
            body["max_tokens"] = max_tokens
    effort = (settings.stylist_reasoning_effort or "").strip()
    if effort:
        body["reasoning_effort"] = effort

    started = time.perf_counter()
    vision = "1" if _has_image(messages) else "0"
    prompt_tokens = "?"
    completion_tokens = "?"
    try:
        headers = {
            "Authorization": f"Bearer {settings.ai_api_key}",
            "Content-Type": "application/json",
        }
        async with ai_async_client(timeout) as client:
            response = await client.post(
                f"{settings.ai_api_base.rstrip('/')}/chat/completions",
                headers=headers,
                json=body,
            )
            response.raise_for_status()
        payload = response.json()
        usage = payload.get("usage") if isinstance(payload, dict) else None
        if isinstance(usage, dict):
            if usage.get("prompt_tokens") is not None:
                prompt_tokens = str(usage.get("prompt_tokens"))
            if usage.get("completion_tokens") is not None:
                completion_tokens = str(usage.get("completion_tokens"))
        content = ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            raise ValueError("json is not an object")
        return parsed
    finally:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "stylist_call task=%s model=%s in=%s out=%s vision=%s ms=%s",
            task,
            chosen,
            prompt_tokens,
            completion_tokens,
            vision,
            elapsed_ms,
        )
