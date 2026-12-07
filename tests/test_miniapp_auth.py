"""Подпись initData Telegram и MAX и токен сессии Mini App."""

import hashlib
import hmac
import json
import time
import unittest
from urllib.parse import urlencode

from config.settings import settings
from miniapp.auth import AuthError, issue_session, read_session, verify


def _sign(token: str, fields: dict[str, str]) -> str:
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode("utf-8"), hashlib.sha256).hexdigest()
    payload = dict(fields)
    payload["hash"] = digest
    return urlencode(payload)


class InitDataTests(unittest.TestCase):
    def setUp(self) -> None:
        self._telegram = settings.bot_token
        self._max = settings.max_bot_token
        settings.bot_token = "123456:TEST_TELEGRAM_TOKEN"
        settings.max_bot_token = "test-max-token"
        self.now = int(time.time())

    def tearDown(self) -> None:
        settings.bot_token = self._telegram
        settings.max_bot_token = self._max

    def _fields(self, user_id: int, *, auth_date: int | None = None) -> dict[str, str]:
        return {
            "auth_date": str(self.now if auth_date is None else auth_date),
            "user": json.dumps({"id": user_id, "first_name": "A"}, separators=(",", ":")),
        }

    def test_telegram_valid_signature_returns_user_id(self) -> None:
        raw = _sign(settings.bot_token, self._fields(42))
        self.assertEqual(verify("telegram", raw, now=self.now), {"platform": "telegram", "user_id": 42})

    def test_telegram_bad_signature_is_rejected(self) -> None:
        raw = _sign(settings.bot_token, self._fields(42))
        broken = raw[:-1] + ("0" if raw[-1] != "0" else "1")
        with self.assertRaises(AuthError):
            verify("telegram", broken, now=self.now)

    def test_telegram_expired_auth_date_is_rejected(self) -> None:
        raw = _sign(settings.bot_token, self._fields(42, auth_date=self.now - 4000))
        with self.assertRaises(AuthError):
            verify("telegram", raw, now=self.now)

    def test_telegram_duplicate_parameter_is_rejected(self) -> None:
        raw = _sign(settings.bot_token, self._fields(42))
        with self.assertRaises(AuthError):
            verify("telegram", "auth_date=1&" + raw, now=self.now)

    def test_max_valid_signature_returns_user_id(self) -> None:
        raw = _sign(settings.max_bot_token, self._fields(77))
        self.assertEqual(verify("max", raw, now=self.now), {"platform": "max", "user_id": 77})

    def test_max_bad_signature_is_rejected(self) -> None:
        raw = _sign(settings.max_bot_token, self._fields(77))
        with self.assertRaises(AuthError):
            verify("max", raw[:-1] + "a", now=self.now)

    def test_max_expired_auth_date_is_rejected(self) -> None:
        raw = _sign(settings.max_bot_token, self._fields(77, auth_date=self.now - 7200))
        with self.assertRaises(AuthError):
            verify("max", raw, now=self.now)

    def test_max_duplicate_parameter_is_rejected(self) -> None:
        raw = _sign(settings.max_bot_token, self._fields(77))
        with self.assertRaises(AuthError):
            verify("max", raw + "&user=" + raw.split("user=")[-1], now=self.now)

    def test_telegram_token_does_not_open_max(self) -> None:
        raw = _sign(settings.bot_token, self._fields(5))
        with self.assertRaises(AuthError):
            verify("max", raw, now=self.now)


class SessionTokenTests(unittest.TestCase):
    def setUp(self) -> None:
        self._telegram = settings.bot_token
        self._max = settings.max_bot_token
        settings.bot_token = "123456:TEST_TELEGRAM_TOKEN"
        settings.max_bot_token = "test-max-token"

    def tearDown(self) -> None:
        settings.bot_token = self._telegram
        settings.max_bot_token = self._max

    def test_valid_session_roundtrip(self) -> None:
        token = issue_session("telegram", 15, now=1_700_000_000)
        loaded = read_session(token, now=1_700_000_100)
        self.assertEqual(loaded["platform"], "telegram")
        self.assertEqual(loaded["user_id"], 15)

    def test_fake_session_is_rejected(self) -> None:
        token = issue_session("max", 15, now=1_700_000_000)
        broken = token[:-1] + ("A" if token[-1] != "A" else "B")
        with self.assertRaises(AuthError):
            read_session(broken, now=1_700_000_100)

    def test_expired_session_is_rejected(self) -> None:
        issued = 1_700_000_000
        token = issue_session("telegram", 15, now=issued)
        with self.assertRaises(AuthError):
            read_session(token, now=issued + 3600)
