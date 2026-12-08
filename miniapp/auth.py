"""Проверка initData Telegram и MAX и короткоживущий токен сессии Mini App.

Ключ подписи сессии выводится из токена бота. Новой переменной окружения нет.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

AUTH_MAX_AGE_SECONDS = 3600
SESSION_MAX_AGE_SECONDS = 3600
_SESSION_LABEL = b"shkaf-miniapp-session-v1"
_PLATFORMS = {"telegram", "max"}


class AuthError(Exception):
    """Подпись, срок или форма initData не подошли. Текст наружу не отдаём."""


def _bot_token(platform: str) -> str:
    from config.settings import settings

    if platform == "telegram":
        token = (settings.bot_token or "").strip()
    elif platform == "max":
        token = (settings.max_bot_token or "").strip()
    else:
        raise AuthError("platform")
    if not token:
        raise AuthError("token")
    return token


def _extract_raw(raw: str) -> str:
    text = (raw or "").strip()
    if "://" in text:
        if "#" in text:
            return text.split("#", 1)[1]
        if "?" in text:
            return text.split("?", 1)[1]
        return ""
    if text.startswith("#"):
        return text[1:]
    if text.startswith("?"):
        return text[1:]
    return text


def parse_init_fields(raw: str) -> dict[str, str]:
    """Каждый ключ ровно один раз. Значения URL-декодируются один раз."""
    pairs = parse_qsl(_extract_raw(raw), keep_blank_values=True, strict_parsing=False)
    fields: dict[str, str] = {}
    for key, value in pairs:
        if key in fields:
            raise AuthError("duplicate")
        fields[key] = value
    if "hash" not in fields:
        raise AuthError("hash")
    return fields


def data_check_string(fields: dict[str, str]) -> str:
    lines = [f"{key}={value}" for key, value in sorted(fields.items()) if key != "hash"]
    return "\n".join(lines)


def expected_hash(bot_token: str, fields: dict[str, str]) -> str:
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    check = data_check_string(fields).encode("utf-8")
    return hmac.new(secret, check, hashlib.sha256).hexdigest()


def _user_id(fields: dict[str, str]) -> int:
    if "user" in fields:
        try:
            user = json.loads(fields["user"])
        except json.JSONDecodeError as exc:
            raise AuthError("user") from exc
        if isinstance(user, dict) and user.get("id") is not None:
            try:
                found = int(user["id"])
            except (TypeError, ValueError) as exc:
                raise AuthError("user") from exc
            if found > 0:
                return found
    if fields.get("user_id"):
        try:
            found = int(fields["user_id"])
        except (TypeError, ValueError) as exc:
            raise AuthError("user") from exc
        if found > 0:
            return found
    raise AuthError("user")


def _check_auth_date(fields: dict[str, str], now: float | None) -> None:
    try:
        stamp = int(fields.get("auth_date") or "")
    except (TypeError, ValueError) as exc:
        raise AuthError("auth_date") from exc
    current = time.time() if now is None else float(now)
    age = current - stamp
    if age > AUTH_MAX_AGE_SECONDS or age < -300:
        raise AuthError("auth_date")


def verify(platform: str, init_data: str, *, now: float | None = None) -> dict:
    """Вернуть {platform, user_id} или отказаться."""
    name = (platform or "").strip().lower()
    if name not in _PLATFORMS:
        raise AuthError("platform")
    fields = parse_init_fields(init_data)
    token = _bot_token(name)
    given = fields.get("hash") or ""
    expected = expected_hash(token, fields)
    try:
        matches = hmac.compare_digest(expected, given)
    except Exception:
        matches = False
    if not matches:
        raise AuthError("hash")
    _check_auth_date(fields, now)
    return {"platform": name, "user_id": _user_id(fields)}


def _session_key(platform: str) -> bytes:
    return hmac.new(_SESSION_LABEL, _bot_token(platform).encode("utf-8"), hashlib.sha256).digest()


def issue_session(platform: str, user_id: int, *, now: float | None = None) -> str:
    name = (platform or "").strip().lower()
    if name not in _PLATFORMS:
        raise AuthError("platform")
    current = int(time.time() if now is None else now)
    exp = current + SESSION_MAX_AGE_SECONDS
    body = f"{name}|{int(user_id)}|{exp}"
    signature = hmac.new(_session_key(name), body.encode("utf-8"), hashlib.sha256).hexdigest()
    raw = f"{body}|{signature}".encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def read_session(token: str, *, now: float | None = None) -> dict:
    text = (token or "").strip()
    if not text:
        raise AuthError("token")
    padded = text + ("=" * (-len(text) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except Exception as exc:
        raise AuthError("token") from exc
    parts = decoded.split("|")
    if len(parts) != 4:
        raise AuthError("token")
    platform, user_raw, exp_raw, signature = parts
    if platform not in _PLATFORMS:
        raise AuthError("token")
    body = f"{platform}|{user_raw}|{exp_raw}"
    try:
        expected = hmac.new(_session_key(platform), body.encode("utf-8"), hashlib.sha256).hexdigest()
        matches = hmac.compare_digest(expected, signature)
    except Exception:
        matches = False
    if not matches:
        raise AuthError("token")
    try:
        exp = int(exp_raw)
        user_id = int(user_raw)
    except ValueError as exc:
        raise AuthError("token") from exc
    current = int(time.time() if now is None else now)
    if user_id <= 0 or current >= exp:
        raise AuthError("expired")
    return {"platform": platform, "user_id": user_id, "exp": exp}
