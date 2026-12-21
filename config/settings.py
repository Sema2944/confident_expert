import os

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from bot.runtime import normalize_tg_mode, resolve_database_url

# Воркер вырезки не читает .env: туда складываются токены, которые ему не нужны.
_ENV_FILE = None if os.environ.get("CUTOUT_WORKER") == "1" else ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, case_sensitive=False, extra="ignore")

    bot_token: str | None = None
    ai_api_key: str | None = None
    ai_api_base: str = "https://api.openai.com/v1"
    ai_model: str = "gpt-4.1-mini"
    image_api_key: str | None = None
    image_api_base: str = "https://api.openai.com/v1"
    image_model: str = "dall-e-3"
    image_size: str = "1024x1536"
    # Фото вещей как образцы манекена (images/edits). false — только текстовая генерация.
    image_use_references: bool = True
    # Тестовый режим: образы, манекен, советы и поиск похожих без подписки.
    # false — как раньше: один бесплатный образ, остальное только в клубе.
    free_test_mode: bool = True
    # Предохранитель манекена в тестовом режиме. 0 — без лимита.
    # N > 0 — после N успешных манекенов без подписки показываем клуб.
    free_mannequin_limit: int = 0
    # Вырезка фона при загрузке. false — бот работает как раньше, с исходным фото.
    cutout_enabled: bool = False
    cutout_model_path: str = "/opt/models/u2netp.onnx"
    # Свободные МБ cgroup, ниже которых вырезка не стартует. 0 — не проверять.
    cutout_min_free_mb: int = 350
    # Сколько секунд ждать процесс вырезки. Допустимо 1..60.
    cutout_timeout_seconds: int = 20
    stt_api_key: str | None = None
    fashion_trend_feeds: str | None = None
    max_items_per_user: int = 60
    rate_limit_upload_per_min: int = 10
    log_level: str = "INFO"
    yookassa_shop_id: str | None = None
    yookassa_secret_key: str | None = None
    yookassa_return_url: str = "https://t.me/wardrobe_24_bot"
    # Куда вернуть покупателя из MAX. Пусто: YOOKASSA_RETURN_URL.
    yookassa_return_url_max: str | None = None
    # Клуб. SUBSCRIPTION_PRICE больше не задаёт цену для пользователя.
    club_price_rub: int = 990
    club_period_days: int = 30
    trial_price_rub: int = 1
    trial_days: int = 3
    intro_price_rub: int = 690
    intro_member_limit: int = 50
    intro_months: int = 3
    # Отклонять вебхук, если IP отправителя не из списка ЮKassa.
    yookassa_ip_check: bool = True
    subscription_price: int = 990
    subscription_days: int = 30
    admitad_uid: str = ""
    admitad_api_token: str | None = None
    replicate_api_token: str | None = None
    db_url: str | None = None
    # Запасной адрес Postgres (как на Render/Heroku). Используется, если DB_URL пуст.
    database_url: str | None = None
    # Пусто — FSM в памяти процесса. Иначе redis://…
    redis_url: str | None = None
    # webhook — как на Render. polling — long polling на VPS, HTTP-сервер всё равно слушает порт.
    tg_mode: str = "webhook"
    # Посты в канал. false: не сеять scheduled_posts и не запускать канал.
    channel_autopost_enabled: bool = False
    # Утренние образы, paywall follow-up и отчёт админу в 21:00. От канала не зависит.
    user_scheduler_enabled: bool = True
    admin_id: int = 0
    s3_access_key: str | None = None
    s3_secret_key: str | None = None
    s3_bucket: str = "shkaf-rabotaet"
    s3_endpoint: str = "https://storage.yandexcloud.net"
    max_bot_token: str | None = None
    # Прокси только для Telegram (aiogram). Пусто: без прокси. Пример: socks5://user:pass@host:port
    tg_proxy_url: str | None = None
    # Прокси только для запросов к AI_API_BASE и IMAGE_API_BASE (OpenAI). Пусто: без прокси.
    ai_proxy_url: str | None = None
    # Секунды на соединение через AI_PROXY_URL: TCP, CONNECT и TLS. Чтение ответа ограничено отдельно.
    ai_proxy_connect_timeout: float = 15.0
    # false — запросы к IMAGE_API_BASE идут напрямую, без AI_PROXY_URL. Chat по-прежнему через прокси.
    image_use_proxy: bool = True
    # Адрес API MAX. platform-api2.max.ru (дефолт maxapi 1.2.x) имеет сертификат Russian Trusted CA.
    max_api_url: str = "https://platform-api.max.ru"
    # Mini App выключена, пока явно не включат. Бот при этом работает как раньше.
    miniapp_enabled: bool = False
    miniapp_public_url: str = "https://bot.shkaf-rabotaet.ru/miniapp/"
    # Имена ботов для ссылок с меткой источника и «пригласи подругу».
    bot_username: str = "wardrobe_24_bot"
    # Пусто: имя из get_me() MAX-бота, если он запущен в этом процессе.
    max_bot_username: str | None = None
    # Ссылка в закрытый клуб после оплаты. false: оплата работает как раньше, ссылок нет.
    club_access_enabled: bool = False
    # Id закрытой группы или канала Telegram (-100…). Бот — админ с правом приглашать.
    club_tg_chat_id: str | None = None
    # Общая ссылка на закрытый чат клуба в MAX.
    club_max_invite_url: str | None = None
    # Id чата клуба в MAX. Нужен только для автоудаления.
    club_max_chat_id: str | None = None
    # Выдавать ли ссылку в клуб за пробу.
    club_link_for_trial: bool = False
    # false: по истечении срока только список админу, никто не удаляется.
    club_autokick_enabled: bool = False
    # Награда за приглашённую подругу. Пока не используется: решение владельца.
    referral_bonus_days: int = 0

    @model_validator(mode="after")
    def normalize_runtime(self) -> "Settings":
        resolved = resolve_database_url(self.db_url, self.database_url)
        self.db_url = resolved or None
        self.tg_mode = normalize_tg_mode(self.tg_mode)
        # Пустая переменная в .env (AI_API_BASE=) даёт "", а не дефолт. Возвращаем дефолт.
        if not (self.ai_api_base or "").strip():
            self.ai_api_base = "https://api.openai.com/v1"
        if not (self.image_api_base or "").strip():
            self.image_api_base = "https://api.openai.com/v1"
        if not (self.max_api_url or "").strip():
            self.max_api_url = "https://platform-api.max.ru"
        self.tg_proxy_url = (self.tg_proxy_url or "").strip() or None
        self.ai_proxy_url = (self.ai_proxy_url or "").strip() or None
        self.bot_username = (self.bot_username or "").strip().lstrip("@") or "wardrobe_24_bot"
        self.max_bot_username = (self.max_bot_username or "").strip().lstrip("@") or None
        self.yookassa_return_url_max = (self.yookassa_return_url_max or "").strip() or None
        self.club_tg_chat_id = (self.club_tg_chat_id or "").strip() or None
        self.club_max_invite_url = (self.club_max_invite_url or "").strip() or None
        self.club_max_chat_id = (self.club_max_chat_id or "").strip() or None
        if not self.ai_proxy_connect_timeout or self.ai_proxy_connect_timeout <= 0:
            self.ai_proxy_connect_timeout = 15.0
        return self

    @model_validator(mode="after")
    def require_at_least_one_bot_credential(self) -> "Settings":
        has_tg = bool((self.bot_token or "").strip())
        has_max = bool((self.max_bot_token or "").strip())
        if not has_tg and not has_max:
            raise ValueError(
                "Укажите BOT_TOKEN (Telegram) и/или MAX_BOT_TOKEN (мессенджер MAX) в окружении."
            )
        return self


settings = Settings()
