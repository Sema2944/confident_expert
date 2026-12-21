from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from contextlib import asynccontextmanager

from bot.runtime import is_postgres_url, storage_backend_label
from config.settings import settings

logger = logging.getLogger(__name__)

# ─── Backend detection ──────────────────────────────────────────
_DB_URL = (settings.db_url or "").strip()
_USE_PG = is_postgres_url(_DB_URL)

if _DB_URL and not _USE_PG:
    logger.warning(
        "DB_URL/DATABASE_URL has unsupported scheme for asyncpg, fallback to SQLite. "
        "Expected prefix: postgresql:// or postgres://"
    )

_STORAGE_PATH = Path(
    os.getenv("WARDROBE_STORAGE_PATH", Path(__file__).resolve().parents[1] / "data" / "wardrobe.sqlite3")
)
_STORAGE_PATH.parent.mkdir(parents=True, exist_ok=True)

_pg_pool = None


def _ph(index: int) -> str:
    """Placeholder: $1 for PG, ? for SQLite."""
    return f"${index}" if _USE_PG else "?"


def _now_ts() -> datetime | str:
    """Current timestamp: datetime for PG (TIMESTAMPTZ), ISO string for SQLite."""
    if _USE_PG:
        return datetime.now(timezone.utc)
    return datetime.now().isoformat()


# ─── Connection helpers ─────────────────────────────────────────


async def _init_pg_pool():
    global _pg_pool
    if _pg_pool is None:
        import asyncpg
        _pg_pool = await asyncpg.create_pool(settings.db_url, min_size=2, max_size=10)
        logger.info("PostgreSQL pool created")


class _PgConnection:
    """Thin wrapper around asyncpg connection to unify interface with aiosqlite."""

    def __init__(self, conn):
        self._conn = conn
        self._last_result = None

    async def execute(self, sql: str, params: tuple = ()) -> "_PgConnection":
        self._last_result = await self._conn.execute(sql, *params)
        return self

    async def fetch(self, sql: str, params: tuple = ()) -> list[dict]:
        rows = await self._conn.fetch(sql, *params)
        return [dict(r) for r in rows]

    async def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        row = await self._conn.fetchrow(sql, *params)
        return dict(row) if row else None

    async def fetchval(self, sql: str, params: tuple = ()):
        return await self._conn.fetchval(sql, *params)

    async def commit(self):
        pass  # asyncpg auto-commits


class _SqliteConnection:
    """Thin wrapper around aiosqlite connection to match _PgConnection interface."""

    def __init__(self, conn):
        self._conn = conn
        self._last_cursor = None

    async def execute(self, sql: str, params: tuple = ()) -> "_SqliteConnection":
        self._last_cursor = await self._conn.execute(sql, params)
        return self

    async def fetch(self, sql: str, params: tuple = ()) -> list[dict]:
        cursor = await self._conn.execute(sql, params)
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]

    async def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        cursor = await self._conn.execute(sql, params)
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def fetchval(self, sql: str, params: tuple = ()):
        cursor = await self._conn.execute(sql, params)
        row = await cursor.fetchone()
        return row[0] if row else None

    async def commit(self):
        await self._conn.commit()

    @property
    def lastrowid(self) -> int:
        return self._last_cursor.lastrowid if self._last_cursor else 0

    @property
    def rowcount(self) -> int:
        return self._last_cursor.rowcount if self._last_cursor else 0


@asynccontextmanager
async def _connect():
    if _USE_PG:
        await _init_pg_pool()
        async with _pg_pool.acquire() as conn:
            yield _PgConnection(conn)
    else:
        import aiosqlite
        async with aiosqlite.connect(_STORAGE_PATH) as conn:
            conn.row_factory = aiosqlite.Row
            yield _SqliteConnection(conn)


@asynccontextmanager
async def _transaction():
    """Одна транзакция: на PostgreSQL через asyncpg, на SQLite — commit вызывает вызывающий код."""
    if _USE_PG:
        await _init_pg_pool()
        async with _pg_pool.acquire() as conn:
            transaction = conn.transaction()
            await transaction.start()
            try:
                yield _PgConnection(conn)
                await transaction.commit()
            except Exception:
                await transaction.rollback()
                raise
    else:
        import aiosqlite
        async with aiosqlite.connect(_STORAGE_PATH) as conn:
            conn.row_factory = aiosqlite.Row
            db = _SqliteConnection(conn)
            try:
                yield db
            except Exception:
                await conn.rollback()
                raise


# ─── Table creation ──────────────────────────────────────────────

_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS wardrobe_items (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    category TEXT NOT NULL,
    telegram_file_id TEXT NOT NULL,
    processed_file_id TEXT,
    display_name TEXT,
    metadata_json TEXT NOT NULL,
    price INTEGER DEFAULT 0,
    photo_url TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS feedback_messages (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    text TEXT NOT NULL,
    contact TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS outfit_feedback (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    occasion TEXT,
    season TEXT,
    action TEXT NOT NULL,
    items_json TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_profiles (
    user_id BIGINT PRIMARY KEY,
    username TEXT,
    trial_used INTEGER DEFAULT 0,
    subscription_status TEXT DEFAULT 'inactive',
    subscription_until TIMESTAMPTZ,
    outfit_requests_count INTEGER DEFAULT 0,
    mannequin_free_count INTEGER DEFAULT 0,
    city TEXT DEFAULT 'Москва',
    lat DOUBLE PRECISION,
    lon DOUBLE PRECISION,
    paywall_hit_at TIMESTAMPTZ,
    morning_push_enabled INTEGER DEFAULT 0,
    morning_push_hour INTEGER DEFAULT 8,
    survey_shown_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS outfit_history (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    outfit_items TEXT NOT NULL,
    occasion TEXT,
    season TEXT,
    liked INTEGER DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_outfit_history_user_date ON outfit_history (user_id, created_at);

CREATE TABLE IF NOT EXISTS survey_feedback (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    rating INTEGER,
    most_valuable TEXT,
    free_text TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS daily_stats (
    date TEXT PRIMARY KEY,
    new_subscriptions INTEGER DEFAULT 0,
    errors_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS wardrobe_capsules (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    name TEXT NOT NULL,
    icon TEXT DEFAULT '👗',
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS capsule_items (
    capsule_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    PRIMARY KEY (capsule_id, item_id)
);
"""

# Пол в профиле. NULL у старых строк — ещё не спрашивали. Без DEFAULT и без UPDATE.
_ADD_GENDER_COLUMN_SQL = "ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS gender TEXT"
_PROFILE_GENDERS = frozenset({"male", "female", "unspecified"})


async def _init_pg() -> None:
    """Create all tables in PostgreSQL."""
    await _init_pg_pool()
    async with _pg_pool.acquire() as conn:
        await conn.execute(_PG_SCHEMA)
        await conn.execute(
            "ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS "
            "mannequin_free_count INTEGER DEFAULT 0"
        )
        await conn.execute(
            "ALTER TABLE user_profiles ADD COLUMN IF NOT EXISTS "
            "location_confirmed INTEGER DEFAULT 0"
        )
        await conn.execute(_ADD_GENDER_COLUMN_SQL)
    logger.info("PostgreSQL schema initialized")


async def _init_sqlite() -> None:
    """Create all tables in SQLite with PRAGMA-based migrations."""
    import aiosqlite
    async with aiosqlite.connect(_STORAGE_PATH) as connection:
        connection.row_factory = aiosqlite.Row
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS wardrobe_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                telegram_file_id TEXT NOT NULL,
                processed_file_id TEXT,
                display_name TEXT,
                metadata_json TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cursor = await connection.execute("PRAGMA table_info(wardrobe_items)")
        columns = {row["name"] for row in await cursor.fetchall()}
        if "processed_file_id" not in columns:
            await connection.execute("ALTER TABLE wardrobe_items ADD COLUMN processed_file_id TEXT")
        if "display_name" not in columns:
            await connection.execute("ALTER TABLE wardrobe_items ADD COLUMN display_name TEXT")
        if "price" not in columns:
            await connection.execute("ALTER TABLE wardrobe_items ADD COLUMN price INTEGER DEFAULT 0")
        if "photo_url" not in columns:
            await connection.execute("ALTER TABLE wardrobe_items ADD COLUMN photo_url TEXT")
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS feedback_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                text TEXT NOT NULL,
                contact TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS outfit_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                occasion TEXT,
                season TEXT,
                action TEXT NOT NULL,
                items_json TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS user_profiles (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                trial_used INTEGER DEFAULT 0,
                subscription_status TEXT DEFAULT 'inactive',
                subscription_until DATETIME,
                outfit_requests_count INTEGER DEFAULT 0,
                mannequin_free_count INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        user_cols = {row["name"] for row in await (await connection.execute("PRAGMA table_info(user_profiles)")).fetchall()}
        if "city" not in user_cols:
            await connection.execute("ALTER TABLE user_profiles ADD COLUMN city TEXT DEFAULT 'Москва'")
        if "lat" not in user_cols:
            await connection.execute("ALTER TABLE user_profiles ADD COLUMN lat REAL")
        if "lon" not in user_cols:
            await connection.execute("ALTER TABLE user_profiles ADD COLUMN lon REAL")
        if "paywall_hit_at" not in user_cols:
            await connection.execute("ALTER TABLE user_profiles ADD COLUMN paywall_hit_at DATETIME")
        if "morning_push_enabled" not in user_cols:
            await connection.execute("ALTER TABLE user_profiles ADD COLUMN morning_push_enabled INTEGER DEFAULT 0")
        if "morning_push_hour" not in user_cols:
            await connection.execute("ALTER TABLE user_profiles ADD COLUMN morning_push_hour INTEGER DEFAULT 8")
        if "mannequin_free_count" not in user_cols:
            await connection.execute(
                "ALTER TABLE user_profiles ADD COLUMN mannequin_free_count INTEGER DEFAULT 0"
            )

        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS outfit_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                outfit_items TEXT NOT NULL,
                occasion TEXT,
                season TEXT,
                liked INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_outfit_history_user_date ON outfit_history (user_id, created_at)"
        )

        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS survey_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                rating INTEGER,
                most_valuable TEXT,
                free_text TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_stats (
                date TEXT PRIMARY KEY,
                new_subscriptions INTEGER DEFAULT 0,
                errors_count INTEGER DEFAULT 0
            )
            """
        )

        if "survey_shown_at" not in user_cols:
            await connection.execute("ALTER TABLE user_profiles ADD COLUMN survey_shown_at DATETIME")
        if "location_confirmed" not in user_cols:
            await connection.execute(
                "ALTER TABLE user_profiles ADD COLUMN location_confirmed INTEGER DEFAULT 0"
            )
        # SQLite 3.45 не понимает ADD COLUMN IF NOT EXISTS. Та же проверка, что у location_confirmed.
        if "gender" not in user_cols:
            await connection.execute("ALTER TABLE user_profiles ADD COLUMN gender TEXT")

        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS wardrobe_capsules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                icon TEXT DEFAULT '👗',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS capsule_items (
                capsule_id INTEGER NOT NULL,
                item_id INTEGER NOT NULL,
                PRIMARY KEY (capsule_id, item_id)
            )
            """
        )

        await connection.commit()


async def _migrate_display_names() -> None:
    """One-time migration: translate English display_name to Russian."""
    from bot.utils.translate import is_ascii_name, translate_display_name

    async with _connect() as db:
        rows = await db.fetch(
            "SELECT id, user_id, display_name, metadata_json FROM wardrobe_items "
            "WHERE display_name IS NOT NULL"
        )

    updates: list[tuple] = []
    for row in rows:
        name = row["display_name"]
        if not name or not is_ascii_name(name):
            continue
        metadata = json.loads(row["metadata_json"])
        translated = translate_display_name(
            name,
            primary_color=metadata.get("primary_color"),
            item_type=metadata.get("type"),
        )
        if translated and translated != name:
            updates.append((translated, row["id"]))

    if updates:
        async with _connect() as db:
            for translated, item_id in updates:
                await db.execute(
                    f"UPDATE wardrobe_items SET display_name = {_ph(1)} WHERE id = {_ph(2)}",
                    (translated, item_id),
                )
            await db.commit()
        logger.info("Migrated %d display_name(s) to Russian", len(updates))


async def init_payment_schema() -> None:
    """Платежи клуба и слоты первых 50 участников. Общая для SQLite и PostgreSQL."""
    async with _connect() as db:
        if _USE_PG:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS club_members (
                    user_id BIGINT PRIMARY KEY,
                    trial_paid INTEGER NOT NULL DEFAULT 0,
                    club_paid INTEGER NOT NULL DEFAULT 0,
                    intro_slot INTEGER,
                    intro_months_used INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS payment_records (
                    payment_id TEXT PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    amount_rub INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    days INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
        else:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS club_members (
                    user_id INTEGER PRIMARY KEY,
                    trial_paid INTEGER NOT NULL DEFAULT 0,
                    club_paid INTEGER NOT NULL DEFAULT 0,
                    intro_slot INTEGER,
                    intro_months_used INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS payment_records (
                    payment_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    amount_rub INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    days INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
        await db.commit()


PLATFORM_TELEGRAM = "telegram"
PLATFORM_MAX = "max"


def normalize_platform(value: object) -> str:
    """NULL в старых строках payment_records — это Telegram."""
    return PLATFORM_MAX if str(value or "").strip().lower() == PLATFORM_MAX else PLATFORM_TELEGRAM


async def init_funnel_schema() -> None:
    """Метка источника, рефералка и журнал ссылок в клуб. Только добавление таблиц и колонки."""
    id_type = "BIGINT" if _USE_PG else "INTEGER"
    async with _connect() as db:
        await db.execute(
            f"""
            CREATE TABLE IF NOT EXISTS user_attribution (
                user_id {id_type} NOT NULL,
                platform TEXT NOT NULL,
                source TEXT NOT NULL,
                payload TEXT,
                referrer_user_id {id_type},
                first_seen_at TEXT NOT NULL,
                PRIMARY KEY (user_id, platform)
            )
            """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_attribution_source "
            "ON user_attribution (source, first_seen_at)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_attribution_referrer "
            "ON user_attribution (referrer_user_id, platform)"
        )
        await db.execute(
            f"""
            CREATE TABLE IF NOT EXISTS referral_codes (
                user_id {id_type} NOT NULL,
                platform TEXT NOT NULL,
                code TEXT UNIQUE NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, platform)
            )
            """
        )
        await db.execute(
            f"""
            CREATE TABLE IF NOT EXISTS club_invites (
                payment_id TEXT PRIMARY KEY,
                user_id {id_type} NOT NULL,
                platform TEXT NOT NULL,
                issued_at TEXT NOT NULL,
                status TEXT NOT NULL
            )
            """
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_club_invites_user ON club_invites (user_id, platform)"
        )
        if _USE_PG:
            await db.execute("ALTER TABLE payment_records ADD COLUMN IF NOT EXISTS platform TEXT")
        else:
            columns = {row["name"] for row in await db.fetch("PRAGMA table_info(payment_records)")}
            if "platform" not in columns:
                await db.execute("ALTER TABLE payment_records ADD COLUMN platform TEXT")
        await db.commit()


async def init_storage() -> None:
    logger.info("Storage backend: %s", storage_backend_label(_DB_URL if _USE_PG else "", str(_STORAGE_PATH)))
    if _USE_PG:
        await _init_pg()
    else:
        await _init_sqlite()
    await init_payment_schema()
    await init_funnel_schema()
    await _migrate_display_names()


def _empty_club_state(user_id: int) -> dict:
    return {
        "user_id": user_id,
        "trial_paid": 0,
        "club_paid": 0,
        "intro_slot": None,
        "intro_months_used": 0,
    }


async def get_club_state(user_id: int) -> dict:
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT user_id, trial_paid, club_paid, intro_slot, intro_months_used "
            f"FROM club_members WHERE user_id = {_ph(1)}",
            (user_id,),
        )
    if not row:
        return _empty_club_state(user_id)
    return row


async def count_intro_members() -> int:
    async with _connect() as db:
        value = await db.fetchval(
            "SELECT COUNT(*) FROM club_members WHERE intro_slot IS NOT NULL"
        )
    return int(value or 0)


async def save_payment_intent(
    *,
    payment_id: str,
    user_id: int,
    amount_rub: int,
    kind: str,
    days: int,
    platform: str = PLATFORM_TELEGRAM,
) -> None:
    created = datetime.now(timezone.utc).isoformat()
    async with _connect() as db:
        await db.execute(
            f"""
            INSERT INTO payment_records
                (payment_id, user_id, amount_rub, kind, days, status, created_at, platform)
            VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)}, {_ph(5)}, {_ph(6)}, {_ph(7)}, {_ph(8)})
            """,
            (payment_id, user_id, amount_rub, kind, days, "pending", created, normalize_platform(platform)),
        )
        await db.commit()


_PAYMENT_COLUMNS = (
    "payment_id, user_id, amount_rub, kind, days, status, created_at, platform"
)


async def get_payment_record(payment_id: str) -> dict | None:
    async with _connect() as db:
        return await db.fetchone(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM payment_records WHERE payment_id = {_ph(1)}
            """,
            (payment_id,),
        )


async def get_latest_payment(user_id: int) -> dict | None:
    async with _connect() as db:
        return await db.fetchone(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM payment_records
            WHERE user_id = {_ph(1)}
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (user_id,),
        )


async def get_latest_pending_payment(user_id: int) -> dict | None:
    """Последний незакрытый платёж, в том числе созданный раньше сегодня."""
    async with _connect() as db:
        return await db.fetchone(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM payment_records
            WHERE user_id = {_ph(1)} AND status = 'pending'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (user_id,),
        )


async def list_recent_pending_payments(max_age_hours: int = 24) -> list[dict]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).isoformat()
    async with _connect() as db:
        return await db.fetch(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM payment_records
            WHERE status = 'pending' AND created_at >= {_ph(1)}
            ORDER BY created_at ASC
            """,
            (cutoff,),
        )


async def mark_payment_canceled(payment_id: str) -> None:
    async with _connect() as db:
        await db.execute(
            f"""
            UPDATE payment_records SET status = 'canceled'
            WHERE payment_id = {_ph(1)} AND status = 'pending'
            """,
            (payment_id,),
        )
        await db.commit()


async def get_latest_succeeded_payment(user_id: int) -> dict | None:
    async with _connect() as db:
        return await db.fetchone(
            f"""
            SELECT {_PAYMENT_COLUMNS}
            FROM payment_records
            WHERE user_id = {_ph(1)} AND status = 'succeeded'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (user_id,),
        )


# ─── Funnel: source, referrals, club invites ────────────────────


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def user_profile_exists(user_id: int) -> bool:
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT user_id FROM user_profiles WHERE user_id = {_ph(1)}", (user_id,),
        )
    return row is not None


async def get_user_profile(user_id: int) -> dict | None:
    async with _connect() as db:
        return await db.fetchone(
            f"SELECT * FROM user_profiles WHERE user_id = {_ph(1)}", (user_id,),
        )


async def save_attribution(
    user_id: int,
    platform: str,
    source: str,
    payload: str | None,
    referrer_user_id: int | None = None,
) -> bool:
    """Первое касание. True, если запись создана; повторный вызов ничего не меняет."""
    async with _connect() as db:
        row = await db.fetchone(
            f"""
            INSERT INTO user_attribution
                (user_id, platform, source, payload, referrer_user_id, first_seen_at)
            VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)}, {_ph(5)}, {_ph(6)})
            ON CONFLICT (user_id, platform) DO NOTHING
            RETURNING user_id
            """,
            (user_id, normalize_platform(platform), source, payload, referrer_user_id, _utc_iso()),
        )
        await db.commit()
    return row is not None


async def get_attribution(user_id: int, platform: str) -> dict | None:
    async with _connect() as db:
        return await db.fetchone(
            f"""
            SELECT user_id, platform, source, payload, referrer_user_id, first_seen_at
            FROM user_attribution WHERE user_id = {_ph(1)} AND platform = {_ph(2)}
            """,
            (user_id, normalize_platform(platform)),
        )


_REFERRAL_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
_REFERRAL_CODE_LENGTH = 8


def _new_referral_code() -> str:
    import secrets

    return "".join(secrets.choice(_REFERRAL_ALPHABET) for _ in range(_REFERRAL_CODE_LENGTH))


async def get_referral_code(user_id: int, platform: str) -> str | None:
    async with _connect() as db:
        value = await db.fetchval(
            f"SELECT code FROM referral_codes WHERE user_id = {_ph(1)} AND platform = {_ph(2)}",
            (user_id, normalize_platform(platform)),
        )
    return str(value) if value else None


async def get_or_create_referral_code(user_id: int, platform: str) -> str:
    """Код создаётся один раз на (user_id, platform). Коллизия кода — новая попытка."""
    platform = normalize_platform(platform)
    existing = await get_referral_code(user_id, platform)
    if existing:
        return existing
    for _ in range(5):
        async with _connect() as db:
            await db.execute(
                f"""
                INSERT INTO referral_codes (user_id, platform, code, created_at)
                VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)})
                ON CONFLICT DO NOTHING
                """,
                (user_id, platform, _new_referral_code(), _utc_iso()),
            )
            await db.commit()
        saved = await get_referral_code(user_id, platform)
        if saved:
            return saved
    raise RuntimeError("referral code was not created")


async def find_referral_owner(code: str) -> dict | None:
    async with _connect() as db:
        return await db.fetchone(
            f"SELECT user_id, platform FROM referral_codes WHERE code = {_ph(1)}",
            (code,),
        )


async def get_referral_stats(user_id: int, platform: str) -> dict:
    """Сколько пришло по ссылке и сколько из них оплатили клуб (intro/regular, не проба)."""
    platform = normalize_platform(platform)
    async with _connect() as db:
        invited = await db.fetchval(
            f"""
            SELECT COUNT(*) FROM user_attribution
            WHERE referrer_user_id = {_ph(1)} AND platform = {_ph(2)}
            """,
            (user_id, platform),
        )
        paid = await db.fetchval(
            f"""
            SELECT COUNT(*) FROM user_attribution a
            WHERE a.referrer_user_id = {_ph(1)} AND a.platform = {_ph(2)}
              AND EXISTS (
                SELECT 1 FROM payment_records p
                WHERE p.user_id = a.user_id
                  AND p.status = 'succeeded'
                  AND p.kind IN ('intro', 'regular')
                  AND COALESCE(p.platform, 'telegram') = a.platform
              )
            """,
            (user_id, platform),
        )
    return {"invited": int(invited or 0), "paid": int(paid or 0)}


async def claim_club_invite(payment_id: str, user_id: int, platform: str) -> bool:
    """Одна строка журнала на ключ. False — выдача по этому ключу уже была или идёт."""
    async with _connect() as db:
        row = await db.fetchone(
            f"""
            INSERT INTO club_invites (payment_id, user_id, platform, issued_at, status)
            VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)}, 'issuing')
            ON CONFLICT (payment_id) DO NOTHING
            RETURNING payment_id
            """,
            (payment_id, user_id, normalize_platform(platform), _utc_iso()),
        )
        await db.commit()
    return row is not None


async def set_club_invite_status(payment_id: str, status: str) -> None:
    async with _connect() as db:
        await db.execute(
            f"UPDATE club_invites SET status = {_ph(1)} WHERE payment_id = {_ph(2)}",
            (status, payment_id),
        )
        await db.commit()


async def get_club_invite(payment_id: str) -> dict | None:
    async with _connect() as db:
        return await db.fetchone(
            f"""
            SELECT payment_id, user_id, platform, issued_at, status
            FROM club_invites WHERE payment_id = {_ph(1)}
            """,
            (payment_id,),
        )


async def count_manual_club_invites(user_id: int, platform: str, since_iso: str | None = None) -> int:
    """Выдачи по кнопке «Ссылка в клуб»: их ключ содержит '#'."""
    sql = (
        f"SELECT COUNT(*) FROM club_invites "
        f"WHERE user_id = {_ph(1)} AND platform = {_ph(2)} AND payment_id LIKE '%#%'"
    )
    params: tuple = (user_id, normalize_platform(platform))
    if since_iso:
        sql += f" AND issued_at >= {_ph(3)}"
        params = params + (since_iso,)
    async with _connect() as db:
        value = await db.fetchval(sql, params)
    return int(value or 0)


async def list_club_invite_events() -> list[dict]:
    async with _connect() as db:
        return await db.fetch(
            """
            SELECT payment_id, user_id, platform, issued_at, status
            FROM club_invites
            WHERE status IN ('issued', 'manual', 'removed')
            ORDER BY issued_at ASC
            """
        )


async def record_club_removal(user_id: int, platform: str) -> None:
    platform = normalize_platform(platform)
    stamp = _utc_iso()
    async with _connect() as db:
        await db.execute(
            f"""
            INSERT INTO club_invites (payment_id, user_id, platform, issued_at, status)
            VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)}, 'removed')
            ON CONFLICT (payment_id) DO NOTHING
            """,
            (f"removed:{platform}:{user_id}:{stamp}", user_id, platform, stamp),
        )
        await db.commit()


# ─── Outfit Feedback ─────────────────────────────────────────────


async def log_outfit_feedback(
    user_id: int, occasion: str, season: str, action: str, items: dict,
) -> None:
    async with _connect() as db:
        await db.execute(
            f"INSERT INTO outfit_feedback (user_id, occasion, season, action, items_json) "
            f"VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)}, {_ph(5)})",
            (user_id, occasion, season, action, json.dumps(items, ensure_ascii=False)),
        )
        await db.commit()


async def get_liked_items(user_id: int) -> list[str]:
    async with _connect() as db:
        rows = await db.fetch(
            f"SELECT items_json FROM outfit_feedback "
            f"WHERE user_id = {_ph(1)} AND action = 'like' "
            f"ORDER BY created_at DESC LIMIT 20",
            (user_id,),
        )

    file_ids: list[str] = []
    for row in rows:
        items = json.loads(row["items_json"])
        for fids in items.values():
            if isinstance(fids, list):
                file_ids.extend(fids)
    return file_ids


# ─── Wardrobe Items ──────────────────────────────────────────────

_ITEM_COLS = "id, category, telegram_file_id, processed_file_id, display_name, metadata_json, price, created_at, photo_url"


async def add_item(
    user_id: int,
    category: str,
    telegram_file_id: str,
    item_type: str | None = None,
    primary_color: str | None = None,
    secondary_color: str | None = None,
    pattern: str | None = None,
    season: str | None = None,
    formality: str | None = None,
    gender_hint: str | None = None,
    processed_file_id: str | None = None,
    display_name: str | None = None,
    price: int = 0,
    photo_url: str | None = None,
) -> int:
    metadata = {
        "type": item_type or "unknown",
        "primary_color": primary_color or "unknown",
        "secondary_color": secondary_color or "unknown",
        "pattern": pattern or "unknown",
        "season": season or "unknown",
        "formality": formality or "unknown",
        "gender_hint": gender_hint or "unknown",
    }

    metadata_json = json.dumps(metadata, ensure_ascii=False)

    if _USE_PG:
        async with _connect() as db:
            row_id = await db.fetchval(
                "INSERT INTO wardrobe_items (user_id, category, telegram_file_id, processed_file_id, display_name, metadata_json, price, photo_url) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id",
                (user_id, category, telegram_file_id, processed_file_id, display_name, metadata_json, price, photo_url),
            )
            return int(row_id)
    else:
        async with _connect() as db:
            await db.execute(
                "INSERT INTO wardrobe_items (user_id, category, telegram_file_id, processed_file_id, display_name, metadata_json, price, photo_url) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, category, telegram_file_id, processed_file_id, display_name, metadata_json, price, photo_url),
            )
            await db.commit()
            return int(db.lastrowid)


def _automatic_name_labels(item_type: str | None) -> set[str]:
    """Тип и подкатегории: из них бот сам собирает название."""
    from config.categories import SUBCATEGORIES
    from bot.utils.translate import translate_item_type

    labels = {name.strip().lower() for names in SUBCATEGORIES.values() for name in names if name.strip()}
    raw = (item_type or "").strip()
    if raw and raw.lower() != "unknown":
        labels.add(raw.lower())
        translated = translate_item_type(raw).strip().lower()
        if translated:
            labels.add(translated)
    return labels


def _is_automatic_item_name(display_name: str, item_type: str | None) -> bool:
    """True, если подпись — тип или подкатегория, возможно с цветом впереди."""
    from bot.utils.translate import _split_leading_color

    raw = (display_name or "").strip()
    if not raw:
        return False
    labels = _automatic_name_labels(item_type)
    if raw.lower() in labels:
        return True
    _color, rest = _split_leading_color(raw)
    return bool(rest) and rest.strip().lower() in labels


def _build_item_payload(row: dict) -> dict[str, str | int | None]:
    from bot.utils.translate import format_colored_item_name

    metadata = json.loads(row["metadata_json"])

    stored_name = (row.get("display_name") or "").strip()
    item_type = str(metadata.get("type") or "")
    if stored_name and not _is_automatic_item_name(stored_name, item_type):
        display_name = stored_name
    else:
        source_name = stored_name or ("" if item_type.lower() == "unknown" else item_type)
        display_name = format_colored_item_name(metadata.get("primary_color"), source_name) if source_name else ""
    return {
        "id": row["id"],
        "category": row["category"],
        "telegram_file_id": row["telegram_file_id"],
        "processed_file_id": row.get("processed_file_id"),
        "display_name": display_name or None,
        "price": row.get("price") or 0,
        "created_at": str(row["created_at"]) if row.get("created_at") else None,
        "photo_url": row.get("photo_url"),
        "type": metadata.get("type", "unknown"),
        "primary_color": metadata.get("primary_color", "unknown"),
        "secondary_color": metadata.get("secondary_color", "unknown"),
        "pattern": metadata.get("pattern", "unknown"),
        "season": metadata.get("season", "unknown"),
        "formality": metadata.get("formality", "unknown"),
        "gender_hint": metadata.get("gender_hint", "unknown"),
        "fit_volume": metadata.get("fit_volume", "unknown"),
        "length": metadata.get("length", "unknown"),
        "material": metadata.get("material", "unknown"),
        "lightness": metadata.get("lightness", "unknown"),
        "saturation": metadata.get("saturation", "unknown"),
        "color_temperature": metadata.get("color_temperature", "unknown"),
        "pattern_scale": metadata.get("pattern_scale", "unknown"),
        "formality_level": metadata.get("formality_level"),
        "shoe_style": metadata.get("shoe_style", "unknown"),
        "cutout_status": metadata.get("cutout_status"),
        "cutout_model": metadata.get("cutout_model"),
        "cutout_v": metadata.get("cutout_v"),
        "cutout_preview": metadata.get("cutout_preview"),
        "cutout_retry_at": metadata.get("cutout_retry_at"),
    }


async def get_items(user_id: int) -> list[dict[str, str | int | None]]:
    async with _connect() as db:
        rows = await db.fetch(
            f"SELECT {_ITEM_COLS} FROM wardrobe_items WHERE user_id = {_ph(1)} ORDER BY id ASC",
            (user_id,),
        )
    return [_build_item_payload(row) for row in rows]


async def delete_item_by_id(user_id: int, item_id: int) -> dict[str, str | int | None] | None:
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT {_ITEM_COLS} FROM wardrobe_items WHERE id = {_ph(1)} AND user_id = {_ph(2)}",
            (item_id, user_id),
        )
        if not row:
            return None
        await db.execute(
            f"DELETE FROM wardrobe_items WHERE id = {_ph(1)} AND user_id = {_ph(2)}",
            (item_id, user_id),
        )
        await db.commit()
    return _build_item_payload(row)


async def delete_item(user_id: int, item_index: int) -> dict[str, str | int | None] | None:
    if item_index < 0:
        return None
    async with _connect() as db:
        if _USE_PG:
            row = await db.fetchone(
                "SELECT id FROM wardrobe_items WHERE user_id = $1 ORDER BY id ASC LIMIT 1 OFFSET $2",
                (user_id, item_index),
            )
        else:
            row = await db.fetchone(
                "SELECT id FROM wardrobe_items WHERE user_id = ? ORDER BY id ASC LIMIT 1 OFFSET ?",
                (user_id, item_index),
            )
    if not row:
        return None
    return await delete_item_by_id(user_id=user_id, item_id=int(row["id"]))


async def update_processed_file_id(user_id: int, item_id: int, file_id: str) -> bool:
    async with _connect() as db:
        if _USE_PG:
            result = await db._conn.execute(
                "UPDATE wardrobe_items SET processed_file_id = $1 WHERE id = $2 AND user_id = $3",
                file_id, item_id, user_id,
            )
            return result.split()[-1] != "0"
        else:
            await db.execute(
                "UPDATE wardrobe_items SET processed_file_id = ? WHERE id = ? AND user_id = ?",
                (file_id, item_id, user_id),
            )
            await db.commit()
            return db.rowcount > 0


async def update_photo_url(user_id: int, item_id: int, photo_url: str) -> bool:
    async with _connect() as db:
        if _USE_PG:
            result = await db._conn.execute(
                "UPDATE wardrobe_items SET photo_url = $1 WHERE id = $2 AND user_id = $3",
                photo_url, item_id, user_id,
            )
            return result.split()[-1] != "0"
        else:
            await db.execute(
                "UPDATE wardrobe_items SET photo_url = ? WHERE id = ? AND user_id = ?",
                (photo_url, item_id, user_id),
            )
            await db.commit()
            return db.rowcount > 0


async def update_display_name(user_id: int, item_id: int, display_name: str) -> bool:
    name = display_name.strip() or None
    async with _connect() as db:
        if _USE_PG:
            result = await db._conn.execute(
                "UPDATE wardrobe_items SET display_name = $1 WHERE id = $2 AND user_id = $3",
                name, item_id, user_id,
            )
            return result.split()[-1] != "0"
        else:
            await db.execute(
                "UPDATE wardrobe_items SET display_name = ? WHERE id = ? AND user_id = ?",
                (name, item_id, user_id),
            )
            await db.commit()
            return db.rowcount > 0


async def update_item_metadata(user_id: int, item_id: int, metadata: dict[str, str]) -> bool:
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT metadata_json FROM wardrobe_items WHERE id = {_ph(1)} AND user_id = {_ph(2)}",
            (item_id, user_id),
        )
        if not row:
            return False
        existing = json.loads(row["metadata_json"])
        existing.update(metadata)
        new_json = json.dumps(existing, ensure_ascii=False)
        if _USE_PG:
            result = await db._conn.execute(
                "UPDATE wardrobe_items SET metadata_json = $1 WHERE id = $2 AND user_id = $3",
                new_json, item_id, user_id,
            )
            return result.split()[-1] != "0"
        else:
            await db.execute(
                "UPDATE wardrobe_items SET metadata_json = ? WHERE id = ? AND user_id = ?",
                (new_json, item_id, user_id),
            )
            await db.commit()
            return db.rowcount > 0


async def get_category_counts(user_id: int) -> dict[str, int]:
    async with _connect() as db:
        rows = await db.fetch(
            f"SELECT category, COUNT(*) AS cnt FROM wardrobe_items WHERE user_id = {_ph(1)} GROUP BY category",
            (user_id,),
        )
    return {row["category"]: row["cnt"] for row in rows}


async def add_feedback(user_id: int, text: str, contact: str | None = None) -> int:
    if _USE_PG:
        async with _connect() as db:
            row_id = await db.fetchval(
                "INSERT INTO feedback_messages (user_id, text, contact) VALUES ($1, $2, $3) RETURNING id",
                (user_id, text.strip(), contact),
            )
            return int(row_id)
    else:
        async with _connect() as db:
            await db.execute(
                "INSERT INTO feedback_messages (user_id, text, contact) VALUES (?, ?, ?)",
                (user_id, text.strip(), contact),
            )
            await db.commit()
            return int(db.lastrowid)


async def get_wardrobe_stats(user_id: int) -> dict:
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT COUNT(*) as total, SUM(price) as total_value FROM wardrobe_items WHERE user_id = {_ph(1)}",
            (user_id,),
        )
        total_items = row["total"] or 0
        total_value = row["total_value"] or 0

        cats = await db.fetch(
            f"SELECT category, COUNT(*) as cnt, SUM(price) as val FROM wardrobe_items WHERE user_id = {_ph(1)} GROUP BY category",
            (user_id,),
        )
        categories = {r["category"]: {"count": r["cnt"], "value": r["val"] or 0} for r in cats}

        expensive = await db.fetchone(
            f"SELECT display_name, price FROM wardrobe_items WHERE user_id = {_ph(1)} AND price > 0 ORDER BY price DESC LIMIT 1",
            (user_id,),
        )

        no_price = await db.fetchone(
            f"SELECT COUNT(*) as cnt FROM wardrobe_items WHERE user_id = {_ph(1)} AND (price IS NULL OR price = 0)",
            (user_id,),
        )

    return {
        "total_items": total_items,
        "total_value": total_value,
        "categories": categories,
        "most_expensive": dict(expensive) if expensive else None,
        "no_price_count": no_price["cnt"],
    }


async def update_item_category(user_id: int, item_id: int, category: str) -> bool:
    """Меняет только раздел вещи. Цвет, сезон и остальные поля не трогает."""
    async with _connect() as db:
        if _USE_PG:
            result = await db._conn.execute(
                "UPDATE wardrobe_items SET category = $1 WHERE id = $2 AND user_id = $3",
                category, item_id, user_id,
            )
            return result.split()[-1] != "0"
        await db.execute(
            "UPDATE wardrobe_items SET category = ? WHERE id = ? AND user_id = ?",
            (category, item_id, user_id),
        )
        await db.commit()
        return db.rowcount > 0


async def update_item_price(user_id: int, item_id: int, price: int) -> bool:
    async with _connect() as db:
        if _USE_PG:
            result = await db._conn.execute(
                "UPDATE wardrobe_items SET price = $1 WHERE id = $2 AND user_id = $3",
                price, item_id, user_id,
            )
            return result.split()[-1] != "0"
        else:
            await db.execute(
                "UPDATE wardrobe_items SET price = ? WHERE id = ? AND user_id = ?",
                (price, item_id, user_id),
            )
            await db.commit()
            return db.rowcount > 0


async def clear_user_items(user_id: int) -> list[int]:
    """Удаляет строки гардероба и возвращает id, чтобы вызывающий стёр файлы."""
    async with _connect() as db:
        rows = await db.fetch(
            f"SELECT id FROM wardrobe_items WHERE user_id = {_ph(1)}",
            (user_id,),
        )
        ids = [int(row["id"]) for row in rows]
        await db.execute(
            f"DELETE FROM wardrobe_items WHERE user_id = {_ph(1)}", (user_id,),
        )
        await db.commit()
    return ids


# ─── User Profiles / Location ───────────────────────────────────


async def list_weather_places() -> list[dict]:
    """Города пользователей для фонового обновления погоды."""
    async with _connect() as db:
        return await db.fetch(
            """
            SELECT city, lat, lon FROM user_profiles
            WHERE city IS NOT NULL OR lat IS NOT NULL
            """
        )


async def get_user_location(user_id: int) -> tuple[str, float | None, float | None]:
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT city, lat, lon FROM user_profiles WHERE user_id = {_ph(1)}", (user_id,),
        )
        if row:
            return (row["city"] or "Москва", row["lat"], row["lon"])
        return ("Москва", None, None)


async def set_user_location(user_id: int, city: str, lat: float | None = None, lon: float | None = None) -> None:
    from services.subscription_service import get_or_create_user

    await get_or_create_user(user_id)
    async with _connect() as db:
        await db.execute(
            f"UPDATE user_profiles SET city = {_ph(1)}, lat = {_ph(2)}, lon = {_ph(3)}, "
            f"location_confirmed = 1 WHERE user_id = {_ph(4)}",
            (city, lat, lon, user_id),
        )
        await db.commit()


async def is_location_confirmed(user_id: int) -> bool:
    """Город уже выбрали или пропустили. Координаты со старых сессий тоже считаются ответом."""
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT lat, lon, location_confirmed FROM user_profiles WHERE user_id = {_ph(1)}",
            (user_id,),
        )
    if not row:
        return False
    if row["lat"] is not None and row["lon"] is not None:
        return True
    return bool(row["location_confirmed"])


async def get_user_gender(user_id: int) -> str | None:
    """Пол из профиля. None значит, что ещё не спрашивали."""
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT gender FROM user_profiles WHERE user_id = {_ph(1)}",
            (user_id,),
        )
    if not row:
        return None
    value = str(row["gender"] or "").strip().lower()
    return value if value in _PROFILE_GENDERS else None


async def set_user_gender(user_id: int, gender: str) -> bool:
    """Записать male, female или unspecified. Другие значения не пишем."""
    choice = str(gender or "").strip().lower()
    if choice not in _PROFILE_GENDERS:
        return False
    from services.subscription_service import get_or_create_user

    await get_or_create_user(user_id)
    async with _connect() as db:
        await db.execute(
            f"UPDATE user_profiles SET gender = {_ph(1)} WHERE user_id = {_ph(2)}",
            (choice, user_id),
        )
        await db.commit()
    return True


async def record_paywall_hit(user_id: int) -> None:
    async with _connect() as db:
        await db.execute(
            f"UPDATE user_profiles SET paywall_hit_at = {_ph(1)} WHERE user_id = {_ph(2)}",
            (_now_ts(), user_id),
        )
        await db.commit()


async def get_paywall_followup_users(hours_min: int = 24, hours_max: int = 48) -> list[dict]:
    now = datetime.now(timezone.utc) if _USE_PG else datetime.now()
    cutoff_old = now - timedelta(hours=hours_max)
    cutoff_new = now - timedelta(hours=hours_min)
    if not _USE_PG:
        cutoff_old = cutoff_old.isoformat()
        cutoff_new = cutoff_new.isoformat()
    async with _connect() as db:
        rows = await db.fetch(
            f"""SELECT user_id, paywall_hit_at FROM user_profiles
               WHERE paywall_hit_at BETWEEN {_ph(1)} AND {_ph(2)}
               AND subscription_status != 'active'
               AND paywall_hit_at IS NOT NULL""",
            (cutoff_old, cutoff_new),
        )
        return rows


async def clear_paywall_hit(user_id: int) -> None:
    async with _connect() as db:
        await db.execute(
            f"UPDATE user_profiles SET paywall_hit_at = NULL WHERE user_id = {_ph(1)}", (user_id,),
        )
        await db.commit()


async def set_morning_push(user_id: int, enabled: bool, hour: int = 8) -> None:
    async with _connect() as db:
        await db.execute(
            f"UPDATE user_profiles SET morning_push_enabled = {_ph(1)}, morning_push_hour = {_ph(2)} WHERE user_id = {_ph(3)}",
            (1 if enabled else 0, hour, user_id),
        )
        await db.commit()


async def get_morning_push_users(hour: int) -> list[dict]:
    async with _connect() as db:
        rows = await db.fetch(
            f"""SELECT user_id, city, lat, lon FROM user_profiles
               WHERE morning_push_enabled = 1 AND morning_push_hour = {_ph(1)}
               AND subscription_status = 'active'""",
            (hour,),
        )
        return rows


# ─── Outfit History ─────────────────────────────────────────────


async def save_outfit_to_history(
    user_id: int,
    item_file_ids: list[str],
    occasion: str,
    season: str,
) -> None:
    async with _connect() as db:
        await db.execute(
            f"INSERT INTO outfit_history (user_id, outfit_items, occasion, season) "
            f"VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)})",
            (user_id, json.dumps(item_file_ids), occasion, season),
        )
        await db.commit()


async def get_outfit_history(user_id: int, days: int = 7) -> list[dict]:
    if _USE_PG:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        sql = (
            "SELECT outfit_items, occasion, season, liked, created_at "
            "FROM outfit_history WHERE user_id = $1 "
            "AND created_at >= $2 "
            "ORDER BY created_at DESC"
        )
    else:
        cutoff = f"-{days} days"
        sql = (
            "SELECT outfit_items, occasion, season, liked, created_at "
            "FROM outfit_history WHERE user_id = ? "
            "AND created_at >= datetime('now', ?) "
            "ORDER BY created_at DESC"
        )

    async with _connect() as db:
        rows = await db.fetch(sql, (user_id, cutoff))

    result = []
    for row in rows:
        d = dict(row)
        d["outfit_items"] = json.loads(d["outfit_items"])
        if d.get("created_at"):
            d["created_at"] = str(d["created_at"])
        result.append(d)
    return result


async def get_recent_outfit_item_ids(user_id: int, days: int = 3) -> set[str]:
    history = await get_outfit_history(user_id, days=days)
    used: set[str] = set()
    for entry in history:
        used.update(entry["outfit_items"])
    return used


# ─── Survey ─────────────────────────────────────────────────


async def save_survey_feedback(
    user_id: int,
    rating: int | None,
    most_valuable: str | None,
    free_text: str | None,
) -> None:
    async with _connect() as db:
        await db.execute(
            f"INSERT INTO survey_feedback (user_id, rating, most_valuable, free_text) "
            f"VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)})",
            (user_id, rating, most_valuable, free_text),
        )
        await db.commit()


async def should_show_survey(user_id: int, days: int = 7) -> bool:
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT survey_shown_at FROM user_profiles WHERE user_id = {_ph(1)}", (user_id,),
        )
    if not row or row["survey_shown_at"] is None:
        return True
    from datetime import datetime as _dt
    try:
        val = row["survey_shown_at"]
        shown = _dt.fromisoformat(str(val)) if not isinstance(val, _dt) else val
        delta = (_dt.now() - shown.replace(tzinfo=None)).total_seconds()
        return delta > days * 86400
    except Exception:
        return True


async def update_survey_shown_at(user_id: int) -> None:
    async with _connect() as db:
        await db.execute(
            f"UPDATE user_profiles SET survey_shown_at = {_ph(1)} WHERE user_id = {_ph(2)}",
            (_now_ts(), user_id),
        )
        await db.commit()


async def is_first_start(user_id: int) -> bool:
    async with _connect() as db:
        row = await db.fetchone(
            f"SELECT created_at FROM user_profiles WHERE user_id = {_ph(1)}", (user_id,),
        )
    if not row:
        return False
    from datetime import datetime as _dt
    try:
        val = row["created_at"]
        created = _dt.fromisoformat(str(val)) if not isinstance(val, _dt) else val
        now = _dt.now()
        delta = (now - created.replace(tzinfo=None)).total_seconds()
        return delta < 300
    except Exception:
        return False


# ─── Daily Stats ─────────────────────────────────────────────


_ALLOWED_STATS = {"new_subscriptions", "errors_count"}


async def increment_daily_stat(stat_name: str) -> None:
    if stat_name not in _ALLOWED_STATS:
        return
    if _USE_PG:
        sql = (
            f"INSERT INTO daily_stats (date, {stat_name}) "
            f"VALUES (CURRENT_DATE::TEXT, 1) "
            f"ON CONFLICT(date) DO UPDATE SET {stat_name} = daily_stats.{stat_name} + 1"
        )
    else:
        sql = (
            f"INSERT INTO daily_stats (date, {stat_name}) "
            f"VALUES (date('now'), 1) "
            f"ON CONFLICT(date) DO UPDATE SET {stat_name} = {stat_name} + 1"
        )
    async with _connect() as db:
        await db.execute(sql)
        await db.commit()


def _utc_day_bounds(now: datetime | None = None) -> tuple[str, str]:
    """Сутки UTC, как date('now') у SQLite-отчёта. created_at и first_seen_at — ISO UTC-строки."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    day = current.astimezone(timezone.utc).date()
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return start.isoformat(), (start + timedelta(days=1)).isoformat()


def _by_platform(rows: list[dict]) -> dict[str, int]:
    counts = {PLATFORM_TELEGRAM: 0, PLATFORM_MAX: 0}
    for row in rows:
        counts[normalize_platform(row.get("platform"))] += int(row.get("cnt") or 0)
    return counts


async def get_funnel_stats_for_day(now: datetime | None = None) -> dict:
    start, end = _utc_day_bounds(now)
    async with _connect() as db:
        users = await db.fetch(
            f"""
            SELECT platform, COUNT(*) AS cnt FROM user_attribution
            WHERE first_seen_at >= {_ph(1)} AND first_seen_at < {_ph(2)}
            GROUP BY platform
            """,
            (start, end),
        )
        sources = await db.fetch(
            f"""
            SELECT source, COUNT(*) AS cnt FROM user_attribution
            WHERE first_seen_at >= {_ph(1)} AND first_seen_at < {_ph(2)}
            GROUP BY source
            ORDER BY cnt DESC, source ASC
            LIMIT 5
            """,
            (start, end),
        )
        trials = await db.fetch(
            f"""
            SELECT platform, COUNT(*) AS cnt FROM payment_records
            WHERE status = 'succeeded' AND kind = 'trial'
              AND created_at >= {_ph(1)} AND created_at < {_ph(2)}
            GROUP BY platform
            """,
            (start, end),
        )
        club = await db.fetch(
            f"""
            SELECT platform, COUNT(*) AS cnt FROM payment_records
            WHERE status = 'succeeded' AND kind IN ('intro', 'regular')
              AND created_at >= {_ph(1)} AND created_at < {_ph(2)}
            GROUP BY platform
            """,
            (start, end),
        )
    return {
        "new_users_by_platform": _by_platform(users),
        "top_sources": [(str(row["source"]), int(row["cnt"])) for row in sources],
        "trials_paid_by_platform": _by_platform(trials),
        "club_paid_by_platform": _by_platform(club),
    }


async def get_stats_for_daily_report(now: datetime | None = None) -> dict:
    funnel = await get_funnel_stats_for_day(now)
    if _USE_PG:
        date_expr = "CURRENT_DATE::TEXT"
        date_cmp = "created_at::DATE = CURRENT_DATE"
    else:
        date_expr = "date('now')"
        date_cmp = "date(created_at) = date('now')"

    async with _connect() as db:
        new_users = (await db.fetchone(
            f"SELECT COUNT(*) as cnt FROM user_profiles WHERE {date_cmp}"
        )) or {}
        new_users = new_users.get("cnt") or 0

        total_users = (await db.fetchone(
            "SELECT COUNT(*) as cnt FROM user_profiles"
        )) or {}
        total_users = total_users.get("cnt") or 0

        items_uploaded = (await db.fetchone(
            f"SELECT COUNT(*) as cnt FROM wardrobe_items WHERE {date_cmp}"
        )) or {}
        items_uploaded = items_uploaded.get("cnt") or 0

        outfit_requests = (await db.fetchone(
            f"SELECT COUNT(*) as cnt FROM outfit_history WHERE {date_cmp}"
        )) or {}
        outfit_requests = outfit_requests.get("cnt") or 0

        today_row = await db.fetchone(
            f"SELECT new_subscriptions, errors_count FROM daily_stats WHERE date = {date_expr}"
        )

    return {
        "new_users": new_users,
        "total_users": total_users,
        "items_uploaded": items_uploaded,
        "outfit_requests": outfit_requests,
        "new_subscriptions": today_row["new_subscriptions"] if today_row else 0,
        "errors_count": today_row["errors_count"] if today_row else 0,
        **funnel,
    }


# ─── Capsule CRUD ──────────────────────────────────────────────


async def create_capsule(user_id: int, name: str, icon: str = "👗") -> int:
    """Create a capsule and return its id."""
    if _USE_PG:
        async with _connect() as db:
            row_id = await db.fetchval(
                "INSERT INTO wardrobe_capsules (user_id, name, icon) "
                "VALUES ($1, $2, $3) RETURNING id",
                (user_id, name, icon),
            )
            return int(row_id)
    else:
        async with _connect() as db:
            await db.execute(
                "INSERT INTO wardrobe_capsules (user_id, name, icon) VALUES (?, ?, ?)",
                (user_id, name, icon),
            )
            await db.commit()
            return int(db.lastrowid)


async def get_user_capsules(user_id: int) -> list[dict]:
    """Return all capsules for a user with item counts."""
    async with _connect() as db:
        rows = await db.fetch(
            "SELECT c.id, c.name, c.icon, c.created_at, "
            f"(SELECT COUNT(*) FROM capsule_items ci WHERE ci.capsule_id = c.id) as item_count "
            f"FROM wardrobe_capsules c WHERE c.user_id = {_ph(1)} ORDER BY c.created_at",
            (user_id,),
        )
        return rows


async def get_capsule_by_id(user_id: int, capsule_id: int) -> dict | None:
    """Return a single capsule if it belongs to user."""
    async with _connect() as db:
        return await db.fetchone(
            f"SELECT id, name, icon, created_at FROM wardrobe_capsules "
            f"WHERE id = {_ph(1)} AND user_id = {_ph(2)}",
            (capsule_id, user_id),
        )


async def add_item_to_capsule(capsule_id: int, item_id: int) -> bool:
    """Add an item to a capsule. Returns False if already exists."""
    async with _connect() as db:
        try:
            await db.execute(
                f"INSERT INTO capsule_items (capsule_id, item_id) VALUES ({_ph(1)}, {_ph(2)})",
                (capsule_id, item_id),
            )
            await db.commit()
            return True
        except Exception:
            return False


async def remove_item_from_capsule(capsule_id: int, item_id: int) -> bool:
    """Remove an item from a capsule."""
    async with _connect() as db:
        result = await db.execute(
            f"DELETE FROM capsule_items WHERE capsule_id = {_ph(1)} AND item_id = {_ph(2)}",
            (capsule_id, item_id),
        )
        await db.commit()
        return True


async def get_capsule_items(user_id: int, capsule_id: int) -> list[dict]:
    """Return all wardrobe items in a capsule."""
    async with _connect() as db:
        rows = await db.fetch(
            f"SELECT {_ITEM_COLS} FROM wardrobe_items w "
            f"JOIN capsule_items ci ON ci.item_id = w.id "
            f"WHERE ci.capsule_id = {_ph(1)} AND w.user_id = {_ph(2)} "
            f"ORDER BY w.created_at DESC",
            (capsule_id, user_id),
        )
        return [_build_item_payload(r) for r in rows]


async def delete_capsule(user_id: int, capsule_id: int) -> bool:
    """Delete a capsule and its item associations."""
    async with _connect() as db:
        # Verify ownership
        owner = await db.fetchone(
            f"SELECT id FROM wardrobe_capsules WHERE id = {_ph(1)} AND user_id = {_ph(2)}",
            (capsule_id, user_id),
        )
        if not owner:
            return False
        await db.execute(
            f"DELETE FROM capsule_items WHERE capsule_id = {_ph(1)}",
            (capsule_id,),
        )
        await db.execute(
            f"DELETE FROM wardrobe_capsules WHERE id = {_ph(1)}",
            (capsule_id,),
        )
        await db.commit()
        return True


async def rename_capsule(user_id: int, capsule_id: int, new_name: str) -> bool:
    """Rename a capsule."""
    async with _connect() as db:
        result = await db.execute(
            f"UPDATE wardrobe_capsules SET name = {_ph(1)} "
            f"WHERE id = {_ph(2)} AND user_id = {_ph(3)}",
            (new_name, capsule_id, user_id),
        )
        await db.commit()
        return True
