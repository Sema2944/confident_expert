"""HTTP Mini App на том же aiohttp, что health и вебхук оплаты.

initData и токен сессии в адрес страницы не попадают. Картинки принимают
токен только в заголовке Authorization. Если query всё же останется,
access-лог вырезает его из итоговой строки.
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path

from aiohttp import web

from config.settings import settings
from miniapp.auth import AuthError, issue_session, read_session, verify
from services.photo_purge import purge_stored_photos
from services.wardrobe_sections import WARDROBE_FILTERS, _things_word

logger = logging.getLogger(__name__)

_BOT_KEY: web.AppKey = web.AppKey("miniapp_bot")
_ROOT = Path(__file__).resolve().parent
_STATIC = _ROOT / "static"
_INDEX = _STATIC / "index.html"
_SECTIONS = {code: label for code, label in WARDROBE_FILTERS}
_OCCASIONS = (
    ("work_office", "Рабочий образ"),
    ("interview", "Образ для собеседования"),
    ("date", "Образ для свидания"),
    ("party", "Образ для вечеринки"),
    ("walk", "Образ для прогулки"),
    ("sport_active", "Спортивный образ"),
)
_PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self' https://telegram.org https://st.max.ru; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' blob: data:; "
        "connect-src 'self'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org https://max.ru https://*.max.ru"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}
_QUERY_RE = re.compile(r"\?[^\s\"]*")


class _RedactQuery(logging.Filter):
    """Вырезает query из итоговой строки access-лога.

    aiohttp кладёт уже собранную строку в record.msg и пустой args.
    Поэтому чистить только args недостаточно: токен из query остаётся в msg.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            try:
                rendered = record.getMessage()
            except Exception:
                rendered = str(record.msg)
            record.msg = _QUERY_RE.sub("", rendered)
            record.args = ()
        elif isinstance(record.msg, str) and "?" in record.msg:
            record.msg = _QUERY_RE.sub("", record.msg)
        return True


def _install_log_filter() -> None:
    access = logging.getLogger("aiohttp.access")
    if not any(isinstance(item, _RedactQuery) for item in access.filters):
        access.addFilter(_RedactQuery())


def _json(payload: dict, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status)


def _unauthorized() -> web.Response:
    return _json({"error": "unauthorized"}, 401)


def _session(request: web.Request) -> dict:
    header = request.headers.get("Authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not token:
        raise AuthError("token")
    return read_session(token)


def _content_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"RIFF"):
        return "image/webp"
    return "application/octet-stream"


def _image_response(data: bytes) -> web.Response:
    return web.Response(
        body=data,
        content_type=_content_type(data),
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


async def _own_item(user_id: int, item_id: int) -> dict | None:
    from bot.storage import get_items

    for item in await get_items(user_id):
        if int(item.get("id") or 0) == item_id:
            return item
    return None


def _public_item(item: dict) -> dict:
    from bot.routers.wardrobe import _build_item_caption, _item_title

    category = str(item.get("category") or "")
    color = str(item.get("primary_color") or "")
    if color.lower() == "unknown":
        color = ""
    return {
        "id": int(item["id"]),
        "title": _item_title(item),
        "caption": _build_item_caption(item),
        "section": category,
        "section_label": _SECTIONS.get(category, category),
        "season": item.get("season") or "",
        "style": item.get("formality") or "",
        "color": color,
    }


def _ids(payload: dict) -> list[int] | None:
    raw = payload.get("ids") if isinstance(payload, dict) else None
    if not isinstance(raw, list) or not raw:
        return None
    found: list[int] = []
    for value in raw:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            found.append(value)
        elif isinstance(value, str) and value.isdigit():
            found.append(int(value))
        else:
            return None
        if found[-1] <= 0:
            return None
    return found


async def index_page(_request: web.Request) -> web.Response:
    if not _INDEX.is_file():
        return web.Response(text="Mini App page is missing", status=500)
    return web.Response(
        body=_INDEX.read_bytes(),
        content_type="text/html",
        charset="utf-8",
        headers=_PAGE_HEADERS,
    )


async def session_open(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        return _unauthorized()
    if not isinstance(body, dict):
        return _unauthorized()
    platform = str(body.get("platform") or "")
    init_data = body.get("initData", body.get("init_data", ""))
    if not isinstance(init_data, str):
        return _unauthorized()
    try:
        checked = verify(platform, init_data)
        token = issue_session(checked["platform"], checked["user_id"])
    except AuthError as exc:
        logger.info("miniapp session rejected platform=%s reason=%s", platform, exc)
        return _unauthorized()
    logger.info("miniapp session platform=%s user_id=%s", checked["platform"], checked["user_id"])
    return _json({"token": token, "platform": checked["platform"], "user_id": checked["user_id"]})


async def wardrobe_list(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    section = (request.query.get("section") or "all").strip()
    if section not in _SECTIONS:
        return _json({"error": "unknown section"}, 400)
    from bot.storage import get_items

    items = await get_items(session["user_id"])
    if section != "all":
        items = [item for item in items if item.get("category") == section]
    return _json({
        "section": section,
        "sections": [{"code": code, "label": label} for code, label in WARDROBE_FILTERS],
        "count": len(items),
        "confirm_clear": f"Удалить все {len(items)} {_things_word(len(items))}?",
        "items": [_public_item(item) for item in items],
    })


async def item_card(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    try:
        item_id = int(request.match_info["item_id"])
    except (TypeError, ValueError):
        return _json({"error": "not found"}, 404)
    item = await _own_item(session["user_id"], item_id)
    if item is None:
        return _json({"error": "not found"}, 404)
    return _json({"item": _public_item(item)})


async def item_photo(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    try:
        item_id = int(request.match_info["item_id"])
    except (TypeError, ValueError):
        return _json({"error": "not found"}, 404)
    item = await _own_item(session["user_id"], item_id)
    if item is None:
        return _json({"error": "not found"}, 404)
    from miniapp.photos import load_item_photo

    data, content_type = await load_item_photo(session["user_id"], item, request.app.get(_BOT_KEY))
    return web.Response(
        body=data,
        content_type=content_type,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


async def delete_items(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    ids = _ids(body)
    if ids is None:
        return _json({"error": "bad request"}, 400)
    from bot.storage import delete_item_by_id

    user_id = session["user_id"]
    removed: list[int] = []
    for item_id in ids:
        if await delete_item_by_id(user_id=user_id, item_id=item_id):
            removed.append(item_id)
    if not removed:
        return _json({"error": "not found"}, 404)
    purge_stored_photos(user_id, removed)
    return _json({"deleted": removed, "text": f"Удалила {len(removed)} {_things_word(len(removed))}."})


async def clear_wardrobe(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    from bot.storage import clear_user_items

    user_id = session["user_id"]
    removed = await clear_user_items(user_id)
    purge_stored_photos(user_id, removed)
    return _json({"deleted": removed, "count": len(removed)})


async def profile_get(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    from bot.storage import get_user_gender

    return _json({"gender": await get_user_gender(session["user_id"])})


async def profile_gender(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    try:
        body = await request.json()
    except Exception:
        return _json({"error": "bad request"}, 400)
    gender = str((body or {}).get("gender") or "")
    from bot.storage import set_user_gender

    if not await set_user_gender(session["user_id"], gender):
        return _json({"error": "bad request"}, 400)
    return _json({"gender": gender})


async def occasions(request: web.Request) -> web.Response:
    try:
        _session(request)
    except AuthError:
        return _unauthorized()
    return _json({"occasions": [{"code": code, "title": title} for code, title in _OCCASIONS]})


def _bot(request: web.Request):
    return request.app.get(_BOT_KEY)


_GENERATION_LOCKS: dict[tuple[str, int], asyncio.Lock] = {}
_GENERATION_GUARD = asyncio.Lock()


def _busy() -> web.Response:
    return _json({"error": "Уже подбираю, подожди немного"}, 409)


async def _acquire_generation(platform: str, user_id: int) -> tuple[str, int] | None:
    """Один платный подбор на пользователя. Если слот занят — сразу None."""
    key = (str(platform), int(user_id))
    async with _GENERATION_GUARD:
        lock = _GENERATION_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _GENERATION_LOCKS[key] = lock
        if lock.locked():
            return None
        await lock.acquire()
        return key


async def _release_generation(key: tuple[str, int]) -> None:
    async with _GENERATION_GUARD:
        lock = _GENERATION_LOCKS.get(key)
        if lock is not None and lock.locked():
            lock.release()
        if lock is not None and not lock.locked():
            _GENERATION_LOCKS.pop(key, None)


def reset_generation_locks() -> None:
    _GENERATION_LOCKS.clear()


async def outfits_create(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    occasion = str(body.get("occasion") or "")
    allowed = {code for code, _title in _OCCASIONS}
    if occasion not in allowed:
        return _json({"error": "Не понял повод. Выбери кнопку."}, 400)
    base_raw = body.get("base_item_id")
    capsule_raw = body.get("capsule_id")
    try:
        base_item_id = int(base_raw) if base_raw not in (None, "") else None
        capsule_id = int(capsule_raw) if capsule_raw not in (None, "") else None
    except (TypeError, ValueError):
        return _json({"error": "bad request"}, 400)
    from services.outfit_screen import build_outfits

    slot = await _acquire_generation(session["platform"], session["user_id"])
    if slot is None:
        return _busy()
    try:
        result = await build_outfits(
            platform=session["platform"],
            user_id=session["user_id"],
            occasion=occasion,
            base_item_id=base_item_id,
            capsule_id=capsule_id,
            bot=_bot(request),
        )
    finally:
        await _release_generation(slot)
    return _json(result, int(result.get("status") or 200))


async def outfits_other(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    from services.outfit_screen import build_other

    slot = await _acquire_generation(session["platform"], session["user_id"])
    if slot is None:
        return _busy()
    try:
        result = await build_other(
            platform=session["platform"], user_id=session["user_id"], bot=_bot(request),
        )
    finally:
        await _release_generation(slot)
    return _json(result, int(result.get("status") or 200))


async def outfit_action(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    outfit_id = request.match_info["outfit_id"]
    action = request.path.rstrip("/").rsplit("/", 1)[-1]
    from services import outfit_screen

    if action == "save":
        result = await outfit_screen.save_outfit(
            platform=session["platform"], user_id=session["user_id"], outfit_id=outfit_id,
        )
    elif action == "gaps":
        result = await outfit_screen.outfit_gaps(
            platform=session["platform"], user_id=session["user_id"], outfit_id=outfit_id,
        )
    elif action == "mannequin":
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        slot = await _acquire_generation(session["platform"], session["user_id"])
        if slot is None:
            return _busy()
        try:
            result = await outfit_screen.mannequin_outfit(
                platform=session["platform"],
                user_id=session["user_id"],
                outfit_id=outfit_id,
                bot=_bot(request),
                force=bool(body.get("force")),
                improve=bool(body.get("improve")),
            )
        finally:
            await _release_generation(slot)
    else:
        return _json({"error": "not found"}, 404)
    return _json(result, int(result.get("status") or 200))


async def outfit_image(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    from services.outfit_screen import find_outfit

    found = find_outfit(session["platform"], session["user_id"], request.match_info["outfit_id"])
    if found is None or not found[1].image:
        return _json({"error": "not found"}, 404)
    return _image_response(found[1].image)


async def outfit_mannequin_image(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    from services.outfit_screen import find_outfit

    found = find_outfit(session["platform"], session["user_id"], request.match_info["outfit_id"])
    if found is None or not found[1].mannequin:
        return _json({"error": "not found"}, 404)
    return _image_response(found[1].mannequin)


async def capsules_list(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    from bot.storage import get_user_capsules

    rows = await get_user_capsules(session["user_id"])
    return _json({
        "capsules": [
            {"id": int(row["id"]), "name": row.get("name") or "Капсула", "count": int(row.get("item_count") or 0)}
            for row in rows
        ],
    })


async def capsule_collage(request: web.Request) -> web.Response:
    try:
        session = _session(request)
    except AuthError:
        return _unauthorized()
    try:
        capsule_id = int(request.match_info["capsule_id"])
    except (TypeError, ValueError):
        return _json({"error": "not found"}, 404)
    from bot.routers.wardrobe import _profile_gender, _tile_photo, _visible_capsule_items
    from bot.storage import get_capsule_by_id, get_capsule_items
    from services.wardrobe_board import render_numbered_collage

    user_id = session["user_id"]
    capsule = await get_capsule_by_id(user_id, capsule_id)
    if capsule is None:
        return _json({"error": "not found"}, 404)
    items = await get_capsule_items(user_id, capsule_id)
    visible = _visible_capsule_items(items, await _profile_gender(user_id))
    page = visible[:12]
    if not page:
        return _json({"error": "Для мужского силуэта в этой капсуле нет подходящих вещей." if items else "Капсула пока пуста."}, 404)
    tiles = [(offset, _tile_photo(user_id, int(item["id"]))) for offset, item in enumerate(page, start=1)]
    try:
        photo = render_numbered_collage(tiles)
    except Exception:
        logger.exception("miniapp capsule collage failed")
        return _json({"error": "not found"}, 404)
    return _image_response(photo)


def register_miniapp(app: web.Application, *, bot=None) -> None:
    """Добавить страницу и API только при MINIAPP_ENABLED.

    При выключенном флаге в роутере не появляется ни одного пути /miniapp.
    Фильтр access-лога ставится в любом случае: чужой query не должен
    оставить токен в итоговой строке, даже если маршрутов нет.
    """
    _install_log_filter()
    if not settings.miniapp_enabled:
        return
    app[_BOT_KEY] = bot
    app.router.add_get("/miniapp/", index_page)
    app.router.add_get("/miniapp", index_page)
    app.router.add_post("/miniapp/api/session", session_open)
    app.router.add_get("/miniapp/api/wardrobe", wardrobe_list)
    app.router.add_get("/miniapp/api/items/{item_id}", item_card)
    app.router.add_get("/miniapp/api/photos/items/{item_id}", item_photo)
    app.router.add_post("/miniapp/api/items/delete", delete_items)
    app.router.add_post("/miniapp/api/wardrobe/clear", clear_wardrobe)
    app.router.add_get("/miniapp/api/profile", profile_get)
    app.router.add_post("/miniapp/api/profile/gender", profile_gender)
    app.router.add_get("/miniapp/api/occasions", occasions)
    app.router.add_post("/miniapp/api/outfits/other", outfits_other)
    app.router.add_post("/miniapp/api/outfits", outfits_create)
    app.router.add_post("/miniapp/api/outfits/{outfit_id}/save", outfit_action)
    app.router.add_post("/miniapp/api/outfits/{outfit_id}/gaps", outfit_action)
    app.router.add_post("/miniapp/api/outfits/{outfit_id}/mannequin", outfit_action)
    app.router.add_get("/miniapp/api/outfits/{outfit_id}/image", outfit_image)
    app.router.add_get("/miniapp/api/outfits/{outfit_id}/mannequin", outfit_mannequin_image)
    app.router.add_get("/miniapp/api/capsules", capsules_list)
    app.router.add_get("/miniapp/api/capsules/{capsule_id}/collage", capsule_collage)
    app.router.add_static("/miniapp/static", _STATIC, show_index=False, name="miniapp_static")
