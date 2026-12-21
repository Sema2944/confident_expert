from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from aiogram import Bot

from bot.storage import _connect, _USE_PG, _ph
from config.settings import settings

MOSCOW_TZ = timezone(timedelta(hours=3))
CHANNEL_ID = "@shkaf_rabotaet"
# Просроченный pending не публикуем пачкой на старте: только если время ещё в этом окне.
STALE_GRACE = timedelta(minutes=30)
_STALE_REASON = "skipped: scheduled time is outside the 30 minute grace window"


def _parse_scheduled_at(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _is_stale(scheduled_at: str, now: datetime) -> bool:
    return _parse_scheduled_at(scheduled_at) < now - STALE_GRACE


# ─── Database ──────────────────────────────────────────────


async def init_scheduled_posts_table() -> None:
    async with _connect() as db:
        if _USE_PG:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS scheduled_posts (
                    id SERIAL PRIMARY KEY,
                    scheduled_at TEXT NOT NULL,
                    post_type TEXT NOT NULL DEFAULT 'text',
                    text_content TEXT,
                    poll_question TEXT,
                    poll_options_json TEXT,
                    channel_id TEXT NOT NULL DEFAULT '@shkaf_rabotaet',
                    status TEXT NOT NULL DEFAULT 'pending',
                    sent_at TEXT,
                    error_message TEXT,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                )
                """
            )
        else:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS scheduled_posts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scheduled_at TEXT NOT NULL,
                    post_type TEXT NOT NULL DEFAULT 'text',
                    text_content TEXT,
                    poll_question TEXT,
                    poll_options_json TEXT,
                    channel_id TEXT NOT NULL DEFAULT '@shkaf_rabotaet',
                    status TEXT NOT NULL DEFAULT 'pending',
                    sent_at TEXT,
                    error_message TEXT,
                    created_at TEXT DEFAULT (datetime('now'))
                )
                """
            )
        await db.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_scheduled_posts_status_time
            ON scheduled_posts (status, scheduled_at)
            """
        )
        await db.commit()


async def get_due_posts() -> list[dict]:
    now_utc = datetime.now(timezone.utc).isoformat()
    async with _connect() as db:
        rows = await db.fetch(
            f"""
            SELECT id, scheduled_at, post_type, text_content,
                   poll_question, poll_options_json, channel_id
            FROM scheduled_posts
            WHERE status = 'pending' AND scheduled_at <= {_ph(1)}
            ORDER BY scheduled_at ASC
            """,
            (now_utc,),
        )
    return rows


async def mark_post_sent(post_id: int) -> None:
    now_utc = datetime.now(timezone.utc).isoformat()
    async with _connect() as db:
        await db.execute(
            f"UPDATE scheduled_posts SET status = 'sent', sent_at = {_ph(1)} WHERE id = {_ph(2)}",
            (now_utc, post_id),
        )
        await db.commit()


async def mark_post_failed(post_id: int, error: str) -> None:
    async with _connect() as db:
        await db.execute(
            f"UPDATE scheduled_posts SET status = 'failed', error_message = {_ph(1)} WHERE id = {_ph(2)}",
            (error, post_id),
        )
        await db.commit()


async def mark_post_expired(post_id: int) -> None:
    """Закрывает только pending. Уже отправленные строки не трогаем."""
    async with _connect() as db:
        await db.execute(
            f"""
            UPDATE scheduled_posts
            SET status = 'expired', error_message = {_ph(1)}
            WHERE id = {_ph(2)} AND status = 'pending'
            """,
            (_STALE_REASON, post_id),
        )
        await db.commit()


# ─── Sending ───────────────────────────────────────────────


async def send_scheduled_post(bot: Bot, post: dict) -> None:
    channel = post["channel_id"]

    if post["post_type"] == "poll":
        options = json.loads(post["poll_options_json"])
        await bot.send_poll(
            chat_id=channel,
            question=post["poll_question"],
            options=options,
            is_anonymous=True,
        )
    else:
        await bot.send_message(chat_id=channel, text=post["text_content"])


# ─── Background Loop ──────────────────────────────────────


def _is_unique_violation(exc: BaseException) -> bool:
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    return type(exc).__name__ == "UniqueViolationError"


def _claim_token(value: object) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).isoformat()
        return value.isoformat()
    return str(value)


def _moscow_day() -> str:
    return datetime.now(MOSCOW_TZ).date().isoformat()


async def init_user_scheduler_claims() -> None:
    async with _connect() as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_scheduler_claims (
                claim_key TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            )
            """
        )
        await db.commit()


async def try_claim(key: str) -> bool:
    """True, если эта рассылка ещё не отмечалась. Повторный ключ не перезаписывается."""
    await init_user_scheduler_claims()
    now_utc = datetime.now(timezone.utc).isoformat()
    try:
        async with _connect() as db:
            await db.execute(
                f"""
                INSERT INTO user_scheduler_claims (claim_key, created_at)
                VALUES ({_ph(1)}, {_ph(2)})
                """,
                (key, now_utc),
            )
            await db.commit()
        return True
    except Exception as exc:
        if _is_unique_violation(exc):
            return False
        raise


async def release_claim(key: str) -> None:
    async with _connect() as db:
        await db.execute(
            f"DELETE FROM user_scheduler_claims WHERE claim_key = {_ph(1)}",
            (key,),
        )
        await db.commit()


async def _send_paywall_followups(bot: Bot) -> None:
    """Follow-up тем, кто упёрся в paywall 24–48ч назад и не оплатил."""
    from bot.routers.payment import club_pay_keyboard
    from bot.storage import clear_paywall_hit, get_paywall_followup_users
    from services.subscription_service import describe_offer

    users = await get_paywall_followup_users(hours_min=24, hours_max=48)
    for row in users:
        user_id = row["user_id"]
        hit = row.get("paywall_hit_at")
        if hit is None:
            continue
        claim_key = f"paywall:{user_id}:{_claim_token(hit)}"
        if not await try_claim(claim_key):
            logging.info("Skipped paywall follow-up for user %s; already claimed", user_id)
            continue
        sent_ok = False
        try:
            offer = await describe_offer(user_id)
            await bot.send_message(
                user_id,
                "👋 Привет! Вчера ты упёрся в клуб.\n\n"
                "Гардероб уже в боте — образы, манекен и поиск откроются после оплаты.\n\n"
                f"{offer['paywall_text']}",
                reply_markup=club_pay_keyboard(offer),
            )
            sent_ok = True
            await clear_paywall_hit(user_id)
        except Exception:
            if not sent_ok:
                await release_claim(claim_key)
            logging.exception("Paywall follow-up failed for user %s", user_id)


async def _send_morning_outfits(bot: Bot, current_hour: int | None = None) -> None:
    """Утренние образы подписчикам. Один раз на пользователя в календарный день МСК."""
    from aiogram.types import BufferedInputFile
    from bot.storage import get_items, get_morning_push_users
    from services.outfit_generation_service import OutfitService
    from services.outfit_service import OutfitImageService
    from services.weather_service import detect_season_for_user

    if current_hour is None:
        current_hour = datetime.now(MOSCOW_TZ).hour
    users = await get_morning_push_users(current_hour)
    day = _moscow_day()

    outfit_svc = OutfitService()
    image_svc = OutfitImageService()

    for user_data in users:
        user_id = user_data["user_id"]
        claim_key = f"morning:{user_id}:{day}"
        claimed = False
        try:
            items = await get_items(user_id)
            if len(items) < 3:
                continue

            season, weather_msg = await detect_season_for_user(user_id)
            outfits = await outfit_svc.generate_outfits(
                items=items, occasion="casual", season=season, count=1, user_id=user_id,
            )
            if not outfits:
                continue

            if not await try_claim(claim_key):
                logging.info(
                    "Skipped morning outfit for user %s; already claimed for %s",
                    user_id,
                    day,
                )
                continue
            claimed = True

            caption = f"☀️ Доброе утро! {weather_msg}\n\nВот твой образ на сегодня:"
            from bot.routers.outfits import _s3_item_map

            s3_items = _s3_item_map(items, user_id)
            collage = await image_svc.render_outfit_image(
                bot=bot, items_payload=outfits[0].items,
                s3_items=s3_items or None,
                occasion="casual",
                season=season,
            )

            if collage:
                await bot.send_photo(
                    user_id,
                    photo=BufferedInputFile(collage, "morning.png"),
                    caption=caption,
                )
            else:
                await bot.send_message(user_id, caption)
        except Exception:
            if claimed:
                await release_claim(claim_key)
            logging.exception("Morning push failed for user %s", user_id)


def _platform_split(counts: dict | None) -> str:
    counts = counts or {}
    return f"Telegram {int(counts.get('telegram') or 0)}, MAX {int(counts.get('max') or 0)}"


def _funnel_report_lines(stats: dict) -> str:
    sources = stats.get("top_sources") or []
    top = ", ".join(f"{source} — {count}" for source, count in sources) or "—"
    return (
        "\n\n<b>Воронка</b>\n"
        f"👤 Новые по платформам: {_platform_split(stats.get('new_users_by_platform'))}\n"
        f"🏷 Топ источников: {top}\n"
        f"🧪 Проб оплачено: {_platform_split(stats.get('trials_paid_by_platform'))}\n"
        f"💳 Оплат клуба: {_platform_split(stats.get('club_paid_by_platform'))}"
    )


async def _send_daily_stats_report(bot: Bot) -> None:
    """Ежедневный отчёт статистики для администратора. Один раз на календарный день МСК."""
    if not settings.admin_id:
        return
    day = _moscow_day()
    claim_key = f"daily_stats:{day}"
    if not await try_claim(claim_key):
        logging.info("Skipped daily stats report; already claimed for %s", day)
        return
    try:
        from bot.storage import get_stats_for_daily_report
        stats = await get_stats_for_daily_report()
        text = (
            "📈 <b>Статистика за сегодня</b>\n\n"
            f"👤 Новых пользователей: {stats['new_users']}\n"
            f"👥 Всего пользователей: {stats['total_users']}\n"
            f"👗 Вещей добавлено: {stats['items_uploaded']}\n"
            f"✨ Образов создано: {stats['outfit_requests']}\n"
            f"💎 Новых подписок: {stats['new_subscriptions']}\n"
            f"🔴 Ошибок: {stats['errors_count']}"
        ) + _funnel_report_lines(stats)
        await bot.send_message(settings.admin_id, text, parse_mode="HTML")
    except Exception:
        await release_claim(claim_key)
        logging.exception("Failed to send daily stats report")


_last_hourly_check: int = -1


async def _reconcile_pending_payments(bot: Bot) -> None:
    """Подхватывает pending за последние сутки, если вебхук ЮKassa не дошёл."""
    from services.payment_service import payment_check_text, reconcile_recent_pending_payments

    try:
        results = await reconcile_recent_pending_payments()
    except Exception:
        logging.exception("Pending payment reconcile failed")
        return
    from bot.storage import PLATFORM_MAX, normalize_platform
    from services.club_access import deliver_club_access, send_payment_confirmation

    for item in results:
        if item.get("outcome") != "activated":
            continue
        text = payment_check_text("activated", item.get("days"))
        try:
            if normalize_platform(item.get("platform")) == PLATFORM_MAX:
                await send_payment_confirmation(bot, item, text)
            else:
                await bot.send_message(item["user_id"], text)
        except Exception:
            logging.exception(
                "Failed to notify user %s about confirmed payment %s",
                item.get("user_id"),
                item.get("payment_id"),
            )
        await deliver_club_access(item.get("payment_id"), tg_bot=bot)


async def _review_club_members(bot: Bot) -> None:
    """Раз в сутки МСК: кому закончился срок после выданной ссылки. Удаление — только по флагу."""
    if not settings.club_access_enabled:
        return
    claim_key = f"club_expired:{_moscow_day()}"
    if not await try_claim(claim_key):
        return
    try:
        from services.club_access import review_expired_members
        await review_expired_members(bot)
    except Exception:
        await release_claim(claim_key)
        logging.exception("Club expired members review failed")


async def run_user_scheduler_hour(bot: Bot, current_hour: int | None = None) -> None:
    """Один проход пользовательских рассылок. Повтор в тот же день гасится claim-таблицей."""
    if not settings.user_scheduler_enabled:
        return
    if current_hour is None:
        current_hour = datetime.now(MOSCOW_TZ).hour
    await _reconcile_pending_payments(bot)
    await _send_morning_outfits(bot, current_hour)
    await _send_paywall_followups(bot)
    if current_hour == 21:
        await _send_daily_stats_report(bot)
    if current_hour == 12:
        await _review_club_members(bot)


async def process_due_posts(bot: Bot) -> int:
    """Публикует pending внутри grace window. Более старые неотправленные помечает expired."""
    now = datetime.now(timezone.utc)
    due_posts = await get_due_posts()
    sent = 0
    for post in due_posts:
        if _is_stale(post["scheduled_at"], now):
            await mark_post_expired(post["id"])
            logging.info(
                "Skipped stale scheduled post %s (scheduled_at=%s, channel=%s); "
                "outside %s-minute grace, marked expired",
                post["id"],
                post["scheduled_at"],
                post["channel_id"],
                int(STALE_GRACE.total_seconds() // 60),
            )
            continue
        try:
            await send_scheduled_post(bot, post)
            await mark_post_sent(post["id"])
            logging.info("Scheduled post %s sent to %s", post["id"], post["channel_id"])
            sent += 1
        except Exception as exc:
            await mark_post_failed(post["id"], f"{type(exc).__name__}: {exc}")
            logging.exception("Failed to send scheduled post %s", post["id"])
    return sent


async def channel_post_loop(bot: Bot) -> None:
    logging.info("Channel post loop started")
    try:
        while True:
            try:
                await process_due_posts(bot)
            except Exception:
                logging.exception("Channel post loop iteration failed")
            await asyncio.sleep(60)
    except asyncio.CancelledError:
        logging.info("Channel post loop stopped")
        raise


async def user_scheduler_loop(bot: Bot) -> None:
    logging.info("User scheduler loop started")
    global _last_hourly_check
    try:
        while True:
            try:
                from services.weather_service import maybe_refresh_active_cities
                await maybe_refresh_active_cities()
                current_hour = datetime.now(MOSCOW_TZ).hour
                if current_hour != _last_hourly_check:
                    _last_hourly_check = current_hour
                    await run_user_scheduler_hour(bot, current_hour)
            except Exception:
                logging.exception("User scheduler iteration failed")
            await asyncio.sleep(60)
    except asyncio.CancelledError:
        logging.info("User scheduler loop stopped")
        raise


async def start_schedulers(bot: Bot) -> list[asyncio.Task]:
    """Канал и пользовательские рассылки запускаются отдельными флагами."""
    tasks: list[asyncio.Task] = []
    if settings.channel_autopost_enabled:
        await init_scheduled_posts_table()
        await seed_week1_posts()
        await seed_week2_posts()
        tasks.append(asyncio.create_task(channel_post_loop(bot)))
        logging.info("CHANNEL_AUTOPOST_ENABLED is true; channel scheduler started")
    else:
        logging.info("CHANNEL_AUTOPOST_ENABLED is false; not seeding channel posts")

    if settings.user_scheduler_enabled:
        await init_user_scheduler_claims()
        tasks.append(asyncio.create_task(user_scheduler_loop(bot)))
        logging.info("USER_SCHEDULER_ENABLED is true; user scheduler started")
    else:
        logging.info(
            "USER_SCHEDULER_ENABLED is false; morning outfits, paywall follow-up and admin report are off"
        )
    return tasks


# ─── Seed Data ─────────────────────────────────────────────


def _msk(year: int, month: int, day: int, hour: int, minute: int = 0) -> str:
    moscow_dt = datetime(year, month, day, hour, minute, tzinfo=MOSCOW_TZ)
    return moscow_dt.astimezone(timezone.utc).isoformat()


WEEK1_POSTS = [
    {
        "scheduled_at": _msk(2026, 2, 24, 9, 0),
        "post_type": "text",
        "text_content": (
            "Правило «3 цветов»\n"
            "\n"
            "Если в образе больше 3 цветов — он начинает «шуметь».\n"
            "\n"
            "Формула для утра:\n"
            "1 нейтральный (чёрный, серый, белый, беж)\n"
            "+ 1 базовый (джинсовый, хаки, бордовый)\n"
            "+ 1 акцент (если хочется)\n"
            "\n"
            "Всё. Больше не надо.\n"
            "\n"
            "Это не правило моды. Это правило спокойствия:\n"
            "ты выходишь — и не сомневаешься.\n"
            "\n"
            "Сохрани и попробуй завтра утром."
        ),
    },
    {
        "scheduled_at": _msk(2026, 2, 25, 12, 0),
        "post_type": "text",
        "text_content": (
            "3 вещи → 1 образ\n"
            "\n"
            "Белая футболка + прямые джинсы + белые кроссовки.\n"
            "\n"
            "Скучно? Нет. Это база, которая работает в 80% ситуаций.\n"
            "\n"
            "Добавь одну деталь — и характер меняется:\n"
            "• Пиджак → офис\n"
            "• Кожаная куртка → вечер\n"
            "• Шарф с принтом → выходной\n"
            "\n"
            "Не нужен новый гардероб. Нужна одна правильная деталь.\n"
            "\n"
            "Какую деталь ты добавляешь чаще всего? Напиши в комментариях 👇"
        ),
    },
    {
        "scheduled_at": _msk(2026, 2, 26, 18, 0),
        "post_type": "text",
        "text_content": (
            "Мы строим AI-стилиста в Telegram.\n"
            "\n"
            "Идея простая: ты фоткаешь свои вещи,\n"
            "а бот собирает из них образы.\n"
            "\n"
            "Не из Pinterest. Не из каталога.\n"
            "Из твоего реального шкафа.\n"
            "\n"
            "Сейчас допиливаем подбор по поводу и сезону.\n"
            "Скоро покажу, как это выглядит внутри.\n"
            "\n"
            "Подробнее: sema2944.github.io/shkaf-rabotaet\n"
            "\n"
            "Кто хочет попробовать первым — ставьте 🔥"
        ),
    },
    {
        "scheduled_at": _msk(2026, 2, 27, 11, 0),
        "post_type": "poll",
        "poll_question": "Сколько времени ты тратишь на выбор одежды утром?",
        "poll_options_json": json.dumps(
            [
                "До 5 минут — я знаю, что надеть",
                "5–15 минут — перебираю варианты",
                "15–30 минут — это реально стресс",
                "Выбираю вечером заранее",
            ],
            ensure_ascii=False,
        ),
    },
    {
        "scheduled_at": _msk(2026, 2, 28, 9, 0),
        "post_type": "text",
        "text_content": (
            "Почему одни образы «дорого выглядят», а другие нет?\n"
            "\n"
            "Не ткань. Не бренд.\n"
            "\n"
            "Три вещи:\n"
            "\n"
            "1. Посадка — вещь сидит по фигуре, не висит\n"
            "2. Аккуратность — нет катышек, потёртостей, мятых складок\n"
            "3. Цветовая тишина — нет конфликта цветов\n"
            "\n"
            "Масс-маркет в этих трёх правилах выглядит дороже,\n"
            "чем люкс без них.\n"
            "\n"
            "Проверь свой сегодняшний образ по этим 3 пунктам.\n"
            "Что бы ты изменила?"
        ),
    },
    {
        "scheduled_at": _msk(2026, 3, 1, 12, 0),
        "post_type": "text",
        "text_content": (
            "Пятница. Офис → бар.\n"
            "\n"
            "Утро: тёмные брюки + водолазка + лоферы\n"
            "Вечер: +яркая сумка, закатать рукава, другие серьги\n"
            "\n"
            "Тот же образ. Другая энергия.\n"
            "\n"
            "Стиль — это не «что», а «как».\n"
            "\n"
            "Какой переход офис → вечер используешь ты?"
        ),
    },
    {
        "scheduled_at": _msk(2026, 3, 2, 18, 0),
        "post_type": "text",
        "text_content": (
            "Через 2 недели открываем ранний доступ к AI-стилисту.\n"
            "\n"
            "Что он умеет:\n"
            "→ Загружаешь фото своих вещей\n"
            "→ Бот распознаёт цвет, тип, сезон\n"
            "→ Собирает образы под повод: офис, прогулка, выход\n"
            "→ Показывает комбинации из твоих реальных фото\n"
            "\n"
            "Не из каталога. Из твоего шкафа.\n"
            "\n"
            "Первые 50 участников клуба — 690 ₽ в месяц первые 3 месяца, затем 990 ₽.\n"
            "Пробные 3 дня — 1 ₽. Продление вручную, автосписания нет.\n"
            "\n"
            "Всё о боте: sema2944.github.io/shkaf-rabotaet\n"
            "\n"
            "Хочешь в список? Напиши «+» в комментариях."
        ),
    },
]


WEEK2_POSTS = [
    {
        "scheduled_at": _msk(2026, 3, 8, 10, 0),
        "post_type": "text",
        "text_content": (
            "🎨 Как сочетать цвета?\n\n"
            "Правило 60-30-10:\n"
            "60% — базовый цвет (серый, чёрный, белый, бежевый)\n"
            "30% — дополнительный (тёмно-синий, бордовый, хаки)\n"
            "10% — акцент (яркий шарф, сумка, обувь)\n\n"
            "Наш бот автоматически учитывает это правило при подборе образов. "
            "Попробуй: @wardrobe_24_bot"
        ),
    },
    {
        "scheduled_at": _msk(2026, 3, 10, 10, 0),
        "post_type": "text",
        "text_content": (
            "👔 Капсульный гардероб: 15 вещей → 30 образов\n\n"
            "Базовый набор:\n"
            "— 3 верха (белая рубашка, серый свитер, футболка)\n"
            "— 2 низа (джинсы, брюки)\n"
            "— 2 обуви (кроссовки, ботинки)\n"
            "— 1 верхняя (куртка/пальто)\n\n"
            "Загрузи свои вещи в бот — он покажет, "
            "сколько образов можно собрать: @wardrobe_24_bot"
        ),
    },
    {
        "scheduled_at": _msk(2026, 3, 12, 10, 0),
        "post_type": "text",
        "text_content": (
            "❄️ Как одеваться по погоде и выглядеть стильно?\n\n"
            "Наш бот определяет погоду в твоём городе "
            "и подбирает образ из ТВОИХ вещей.\n\n"
            "Не нужно думать — просто нажми «✨ Собрать образ» "
            "и получи готовый вариант за 5 секунд.\n\n"
            "Попробуй: @wardrobe_24_bot"
        ),
    },
]


async def _seed_posts(posts: list[dict], label: str) -> int:
    """Вставляет недостающие посты. status sent/failed/expired не перезаписывает.

    Время старше grace window сохраняется как expired, чтобы рестарт не публиковал хвост.
    """
    now = datetime.now(timezone.utc)
    inserted = 0
    updated = 0
    expired = 0
    unchanged = 0
    async with _connect() as db:
        for post in posts:
            existing = await db.fetchone(
                f"SELECT id, status FROM scheduled_posts WHERE scheduled_at = {_ph(1)}",
                (post["scheduled_at"],),
            )
            if existing and existing["status"] != "pending":
                unchanged += 1
                continue

            if existing and _is_stale(post["scheduled_at"], now):
                await db.execute(
                    f"""
                    UPDATE scheduled_posts
                    SET status = 'expired', error_message = {_ph(1)}
                    WHERE id = {_ph(2)} AND status = 'pending'
                    """,
                    (_STALE_REASON, existing["id"]),
                )
                expired += 1
                logging.info(
                    "Skipped stale scheduled post %s (scheduled_at=%s, channel=%s, %s); marked expired",
                    existing["id"],
                    post["scheduled_at"],
                    CHANNEL_ID,
                    label,
                )
                continue

            if existing:
                await db.execute(
                    f"""
                    UPDATE scheduled_posts
                    SET text_content = {_ph(1)},
                        poll_question = {_ph(2)},
                        poll_options_json = {_ph(3)}
                    WHERE id = {_ph(4)} AND status = 'pending'
                    """,
                    (
                        post.get("text_content"),
                        post.get("poll_question"),
                        post.get("poll_options_json"),
                        existing["id"],
                    ),
                )
                updated += 1
                continue

            stale = _is_stale(post["scheduled_at"], now)
            await db.execute(
                f"""
                INSERT INTO scheduled_posts
                    (scheduled_at, post_type, text_content,
                     poll_question, poll_options_json, channel_id,
                     status, error_message)
                VALUES ({_ph(1)}, {_ph(2)}, {_ph(3)}, {_ph(4)}, {_ph(5)}, {_ph(6)}, {_ph(7)}, {_ph(8)})
                """,
                (
                    post["scheduled_at"],
                    post["post_type"],
                    post.get("text_content"),
                    post.get("poll_question"),
                    post.get("poll_options_json"),
                    CHANNEL_ID,
                    "expired" if stale else "pending",
                    _STALE_REASON if stale else None,
                ),
            )
            if stale:
                expired += 1
                logging.info(
                    "Skipped stale scheduled post scheduled_at=%s channel=%s (%s); "
                    "stored as expired, not sent",
                    post["scheduled_at"],
                    CHANNEL_ID,
                    label,
                )
            else:
                inserted += 1
        await db.commit()
    logging.info(
        "Seed %s: inserted %d, updated %d pending, expired %d stale, left %d unchanged",
        label,
        inserted,
        updated,
        expired,
        unchanged,
    )
    return inserted + updated


async def seed_week2_posts() -> int:
    return await _seed_posts(WEEK2_POSTS, "Week 2")


async def seed_week1_posts() -> int:
    return await _seed_posts(WEEK1_POSTS, "Week 1")
