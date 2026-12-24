# Telegram Wardrobe Bot (MVP)

MVP scaffold for the wardrobe → outfits bot described in the technical specification.

## Features (MVP)
- Wardrobe upload and browsing
- Outfit requests by occasion and season
- Trial gating + subscription access
- Optional voice intent extraction
- Template-based photo processing tool (combine user photos into a fixed output format)
- Feedback collection from users (`/feedback` and `📝 Обратная связь`)
- Multi-user persistent wardrobe storage (SQLite)

## Project Structure
api/ # Optional FastAPI webhook/admin
bot/ # Aiogram handlers + FSM
config/ # Settings and logging
db/ # SQLAlchemy models and session
prompts/ # LLM prompts
services/ # Business logic
workers/ # Background tasks (optional)


## Setup
1. Create and activate a virtualenv
2. Install dependencies

pip install -r requirements.txt

3. Copy env and fill values
cp .env.example .env

4. Configure item analysis (otherwise uploaded items will have unknown attributes)
AI_API_KEY=<your_api_key>
AI_API_BASE=https://api.openai.com/v1
AI_MODEL=gpt-4.1-mini

5. Configure image generation (otherwise the bot will answer without pictures)
IMAGE_API_KEY=<your_api_key>
IMAGE_API_BASE=https://api.openai.com/v1
IMAGE_MODEL=gpt-image-1

6. (Optional) configure path for persistent local storage used by wardrobe and feedback:
WARDROBE_STORAGE_PATH=./data/wardrobe.sqlite3

## Run

На Render процесс запускается так: `python -m bot.webhook_main` (`TG_MODE=webhook`).
На своём сервере тот же модуль с `TG_MODE=polling` и Postgres. Пошаговый переезд: [docs/DEPLOY_VPS.md](docs/DEPLOY_VPS.md).

Локально без вебхука: `python -m bot.main`

## Club

Access is a paid club, not three free outfits. Defaults: 990 ₽ for 30 days,
a 3-day trial for 1 ₽, and 690 ₽ per 30 days for the first 50 paying members
for their first 3 months. Renewal is manual: the bot does not save a card and
does not charge again by itself. Prices are `CLUB_PRICE_RUB`, `CLUB_PERIOD_DAYS`,
`TRIAL_PRICE_RUB`, `TRIAL_DAYS`, `INTRO_PRICE_RUB`, `INTRO_MEMBER_LIMIT`, and
`INTRO_MONTHS`. `YOOKASSA_IP_CHECK=true` rejects a payment webhook whose client
IP is outside YooKassa's published ranges. Activation still re-fetches the
payment from the YooKassa API and ignores a repeated `payment_id`.

Each payment stores its platform (`telegram` or `max`; empty means Telegram),
and the confirmation goes to the bot the user paid from.
`YOOKASSA_RETURN_URL_MAX` is the return address for MAX payments; when it is
empty, `YOOKASSA_RETURN_URL` is used.

After a paid payment the bot sends one link to the closed club chat. This only
happens when `CLUB_ACCESS_ENABLED=true`, which is off by default:

- In Telegram it creates a personal link to `CLUB_TG_CHAT_ID`: one join, valid
  for 24 hours. The bot must be an admin of that group with the right to invite.
- In MAX it sends the shared `CLUB_MAX_INVITE_URL`.

The webhook, the «Я оплатил» button and the scheduler check all issue at most
one link per `payment_id`. If a link can't be sent, the subscription stays
active, the user is told the link will come later, and the admin gets the
`payment_id` and the reason.

A trial gets a link only with `CLUB_LINK_FOR_TRIAL=true`. Active members can
ask for a new link with «🔑 Ссылка в клуб», up to 3 times a day.

Every day at 12:00 Moscow time the bot reviews members whose subscription has
expired:

- With `CLUB_AUTOKICK_ENABLED=false` (the default) the admin gets only a list.
- With `true` the bot removes them: a ban followed by an unban in Telegram, and
  a kick from `CLUB_MAX_CHAT_ID` in MAX.

The admin is never removed.

`BOT_USERNAME` and `MAX_BOT_USERNAME` build the `?start=` links and the
«👭 Пригласить подругу» link (`/invite`). `REFERRAL_BONUS_DAYS` is reserved
and unused. The link formats, source tags and the daily report are described in
[docs/FUNNEL.md](docs/FUNNEL.md).

## Schedulers

`CHANNEL_AUTOPOST_ENABLED` (default `false`) only seeds and publishes posts to the
Telegram channel `@shkaf_rabotaet`. It does not control messages to users.
Leave it off on Render: the SQLite file does not survive restarts. Posts that were
already sent are not reset to pending. Unsent posts older than 30 minutes are
stored as expired and are not published on startup.

`USER_SCHEDULER_ENABLED` (default `true`) sends morning outfits, paywall follow-ups,
and the 21:00 admin report. Each delivery is claimed in `user_scheduler_claims`
before it is sent, so a restart does not send that same morning outfit, follow-up,
or daily report again while the database is still there. On Render the SQLite file
is wiped together with those claims and with the user rows, so a fresh process has
nobody left to message.

## Notes
- Replace the prompt files in `prompts/` with the approved production versions.
- Use a proper task queue (RQ/Celery) for image generation in production.
- For pilot testing and feedback collection, use the built-in feedback flow and periodically export SQLite data.
