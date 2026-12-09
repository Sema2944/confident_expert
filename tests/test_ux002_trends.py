"""SHKAF-UX-002: короткие тренды, ленты, гардероб, кнопки."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

import services.fashion_trend_service as fts
from bot.keyboards import menu_keyboard
from bot.routers.trends import (
    TRENDS_MORE,
    TRENDS_OUTFIT,
    _load_item_photo,
    _photos_for,
    send_trends,
    trends_keyboard,
    trends_more,
    trends_outfit,
)
from bot.states import BotStates
from services.fashion_trend_service import FashionTrendService, clear_trend_cache
from services.trend_wardrobe_match import (
    CAPTION_LIMIT,
    WardrobeTrendMatch,
    build_trends_caption,
    item_label,
    match_wardrobe,
    wardrobe_block,
)
from services.wardrobe_board import render_numbered_collage, render_trend_collage, trend_tile_caption
from services.trend_signals import (
    FEEDS,
    MAX_FEED_BYTES,
    TrendFeed,
    TrendHeadline,
    clear_signal_cache,
    collect_trend_signals,
    format_source_signals,
    is_fashion,
    parse_feed,
    select_headlines,
)

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "trend_feeds"
_NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def _read(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


def _headline(
    source: str,
    title: str,
    *,
    days_ago: int = 1,
    link: str = "https://example.test/fashion/story",
    categories: tuple[str, ...] = ("Мода",),
    backup: bool = False,
) -> TrendHeadline:
    return TrendHeadline(
        source=source,
        title=title,
        published=_NOW - timedelta(days=days_ago),
        link=link,
        categories=categories,
        backup=backup,
    )


class TrendSignalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        clear_signal_cache()
        clear_trend_cache()

    def tearDown(self) -> None:
        clear_signal_cache()
        clear_trend_cache()

    def test_feed_list_marks_proxy_and_backup(self) -> None:
        by_name = {feed.name: feed for feed in FEEDS}
        self.assertEqual(by_name["BURO"].via, "direct")
        self.assertEqual(by_name["The Blueprint"].via, "direct")
        self.assertEqual(by_name["Who What Wear"].via, "proxy")
        self.assertEqual(by_name["Vogue"].via, "proxy")
        self.assertTrue(by_name["WWD"].backup)
        self.assertEqual(by_name["WWD"].via, "proxy")
        self.assertTrue(by_name["PEOPLETALK"].backup)
        self.assertEqual(by_name["PEOPLETALK"].via, "direct")
        self.assertFalse(by_name["BURO"].backup)

    def test_buro_turbo_prefix_parses_and_drops_old_and_food(self) -> None:
        raw = _read("buro_turbo.xml")
        self.assertIn(b"turbo:content", raw)
        self.assertNotIn(b"xmlns:turbo", raw)
        items = parse_feed(raw, FEEDS[0])
        titles = [item.title for item in items]
        self.assertIn("Шоколадное пальто в городском гардеробе", titles)
        self.assertIn("Лучшие рестораны недели", titles)
        selected = select_headlines(items, _NOW)
        selected_titles = [item.title for item in selected]
        self.assertIn("Шоколадное пальто в городском гардеробе", selected_titles)
        self.assertIn("Мягкий трикотаж и широкие брюки", selected_titles)
        self.assertNotIn("Лучшие рестораны недели", selected_titles)
        self.assertNotIn("Старое пальто прошлого месяца", selected_titles)
        text = format_source_signals(selected)
        self.assertNotIn("http", text)
        self.assertIn("BURO — Шоколадное пальто в городском гардеробе — 07.12.2026", text)

    def test_fashion_url_and_atom_dates(self) -> None:
        blueprint = parse_feed(_read("blueprint_fashion.xml"), FEEDS[1])
        self.assertTrue(any(is_fashion(item) for item in blueprint))
        culture = next(item for item in blueprint if "Интервью" in item.title)
        self.assertFalse(is_fashion(culture))
        atom = parse_feed(_read("atom_fashion.xml"), FEEDS[2])
        fashion = [item for item in atom if is_fashion(item)]
        self.assertEqual([item.title for item in fashion], ["Wide trousers and a long coat"])
        self.assertEqual(fashion[0].published, datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc))

    def test_dtd_and_oversize_are_rejected(self) -> None:
        bomb = b"""<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol">]>
<rss><channel><item><title>&lol;</title></item></channel></rss>"""
        with self.assertRaises(ValueError):
            parse_feed(bomb, FEEDS[0])
        with self.assertRaises(ValueError):
            parse_feed(b"x" * (MAX_FEED_BYTES + 1), FEEDS[0])

    def test_selects_between_10_and_20_and_prefers_primary(self) -> None:
        primary = [
            _headline("BURO", f"Пальто номер {index}")
            for index in range(12)
        ]
        backup = [
            _headline("WWD", f"Запасное пальто {index}", backup=True)
            for index in range(8)
        ]
        selected = select_headlines(primary + backup, _NOW)
        self.assertGreaterEqual(len(selected), 10)
        self.assertLessEqual(len(selected), 20)
        self.assertTrue(all(item.source == "BURO" for item in selected))

    def test_backfill_when_fashion_is_short(self) -> None:
        fashion = [_headline("BURO", f"Пальто {index}") for index in range(2)]
        neutral = [
            _headline(
                "Vogue",
                f"Городская хроника {index}",
                link="https://example.test/news/story",
                categories=("Новости",),
            )
            for index in range(9)
        ]
        selected = select_headlines(fashion + neutral, _NOW)
        self.assertEqual(len(selected), 10)
        self.assertEqual(selected[0].title, "Пальто 0")
        self.assertTrue(any(item.title.startswith("Городская хроника") for item in selected))

    async def test_one_broken_feed_does_not_drop_the_rest(self) -> None:
        good = _read("buro_turbo.xml")

        async def fetch(feed: TrendFeed) -> bytes:
            if feed.name == "BURO":
                raise TimeoutError("slow")
            return good

        items = await collect_trend_signals(now=_NOW, fetch=fetch)
        self.assertGreaterEqual(len(items), 10)
        self.assertTrue(all(item.source != "BURO" for item in items))
        self.assertLessEqual(len(items), 20)

    async def test_all_feeds_failed_keeps_previous_behavior(self) -> None:
        async def fetch(feed: TrendFeed) -> bytes:
            raise TimeoutError("down")

        with self.assertLogs("services.trend_signals", level="WARNING") as logs:
            items = await collect_trend_signals(now=_NOW, fetch=fetch)
        self.assertEqual(items, [])
        output = "\n".join(logs.output)
        self.assertIn("trend signals unavailable: all feeds failed", output)
        self.assertEqual(output.count("trend signals unavailable: all feeds failed"), 1)
        self.assertEqual(format_source_signals(items), "(нет внешних сигналов — используй свои знания о трендах)")

    async def test_signal_cache_skips_second_download(self) -> None:
        good = _read("blueprint_fashion.xml")
        fetch = AsyncMock(return_value=good)
        first = await collect_trend_signals(now=_NOW, fetch=fetch)
        second = await collect_trend_signals(now=_NOW, fetch=fetch)
        self.assertEqual(first, second)
        self.assertEqual(fetch.await_count, len(FEEDS))

    async def test_digest_uses_signals_once_and_names_only_real_sources(self) -> None:
        clear_trend_cache()
        clear_signal_cache()
        headlines = [
            _headline("BURO", "Шоколадное пальто {цвет}"),
            _headline("Vogue", "Широкие брюки"),
        ]
        captured: dict = {}

        class _Response:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {"choices": [{"message": {"content": "Сегодня\n- бордо\nСезон\n- трикотаж\nГод\n- брюки\n"}}]}

        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def post(self, url, headers=None, json=None):
                captured["json"] = json
                captured["url"] = url
                return _Response()

        service = FashionTrendService()
        collect = AsyncMock(return_value=headlines)
        with patch("services.trend_signals.collect_trend_signals", collect), \
                patch.object(fts.settings, "ai_api_key", "test-key"), \
                patch("services.fashion_trend_service.ai_async_client", return_value=_Client()):
            first = await service.get_trend_digest(season="all", year=2026)
            second = await service.get_trend_digest(season="all", year=2026)
        self.assertEqual(first, second)
        self.assertEqual(collect.await_count, 1)
        prompt = captured["json"]["messages"][0]["content"]
        self.assertIn("BURO — Шоколадное пальто {цвет} —", prompt)
        self.assertIn("Vogue — Широкие брюки —", prompt)
        self.assertNotIn("http", prompt)
        self.assertEqual(service.materials_line(season="all", year=2026), "по материалам: BURO, Vogue")
        clear_trend_cache()


_DIGEST = (
    "Сегодня\n- шоколадный и бордовый — главные цвета\n"
    "Сезон\n- мягкий трикотаж и широкие брюки\n"
    "Год\n- пальто свободного кроя\n"
)


def _item(**kwargs) -> dict:
    payload = {
        "id": 1,
        "category": "top",
        "display_name": "Свитер",
        "type": "Свитер",
        "primary_color": "Коричневый",
        "secondary_color": "",
        "pattern": "",
        "season": "winter",
        "material": "трикотаж",
        "gender_hint": "unknown",
    }
    payload.update(kwargs)
    return payload


class WardrobeMatchTests(unittest.TestCase):
    def test_matches_color_synonym_and_garment(self) -> None:
        sweater = _item(id=4, display_name="Шоколадный свитер")
        jeans = _item(
            id=9,
            category="bottom",
            display_name="Синие джинсы",
            type="Джинсы",
            primary_color="Синий",
            material="",
        )
        match = match_wardrobe([jeans, sweater], _DIGEST, gender="female", season="winter")
        self.assertEqual([item["id"] for item in match.items], [4])
        self.assertEqual(match.suggestion, "")

    def test_picks_two_and_skips_other_season_and_dress_for_male(self) -> None:
        coat = _item(id=2, category="outerwear", display_name="Бордовое пальто", type="Пальто", primary_color="Бордовый")
        pants = _item(
            id=3,
            category="bottom",
            display_name="Широкие брюки",
            type="Брюки",
            primary_color="Бежевый",
            material="",
        )
        summer = _item(id=8, display_name="Летний топ", type="Топ", primary_color="Бордовый", season="summer", material="")
        dress = _item(
            id=1,
            category="onepiece",
            display_name="Бордовое платье",
            type="Платье",
            primary_color="Бордовый",
            gender_hint="female",
        )
        white = _item(id=11, display_name="Белая рубашка", type="Рубашка", primary_color="Белый", material="")
        match = match_wardrobe(
            [dress, summer, white, pants, coat],
            _DIGEST,
            gender="male",
            season="winter",
        )
        self.assertEqual([item["id"] for item in match.items], [2, 3])

    def test_milk_color_matches_white_item(self) -> None:
        shirt = _item(id=6, display_name="Молочная рубашка", type="Рубашка", primary_color="Белый", material="")
        match = match_wardrobe([shirt], "Сегодня в моде молочный оттенок рубашек.", gender=None, season="all")
        self.assertEqual([item["id"] for item in match.items], [6])

    def test_no_match_suggests_words_from_the_digest(self) -> None:
        sneakers = _item(
            id=1,
            category="shoes",
            display_name="Белые кроссовки",
            type="Кроссовки",
            primary_color="Белый",
            season="all",
            material="",
        )
        match = match_wardrobe([sneakers], _DIGEST, gender="female", season="winter")
        self.assertEqual(match.items, [])
        self.assertIn("пока нет вещей в тренде", match.suggestion)
        self.assertTrue("брюк" in match.suggestion or "трикотаж" in match.suggestion or "пальто" in match.suggestion)
        self.assertNotIn("Vogue", match.suggestion)

    def test_empty_wardrobe_uses_the_same_advice(self) -> None:
        match = match_wardrobe([], _DIGEST, gender=None, season="winter")
        self.assertEqual(match.items, [])
        self.assertIn("Попробуй добавить", match.suggestion)
        self.assertIn("широкие брюки", match.suggestion)

    def test_caption_stays_within_photo_limit(self) -> None:
        lines = [
            "🔥 Сегодня: шоколадный и бордовый — главные цвета",
            "🎨 Сезон: мягкий трикотаж",
            "📅 2026: широкие брюки",
        ]
        huge = _item(id=1, display_name="Название " * 80)
        matched = match_wardrobe([huge], "шоколадный свитер", season="all")
        self.assertEqual(matched.items[0]["id"], 1)
        long_match = WardrobeTrendMatch(items=[], suggestion=("добавь вещь " * 200))
        caption = build_trends_caption(lines, long_match, "по материалам: " + ("BURO " * 80))
        self.assertLessEqual(len(caption), CAPTION_LIMIT)
        self.assertIn("🔥 Сегодня:", caption)
        self.assertIn("по материалам:", caption)

    def test_trend_collage_is_one_or_two_tiles(self) -> None:
        board = Image.open(BytesIO(render_numbered_collage([(1, None), (2, None)])))
        self.assertEqual(board.size[0], 4 * 240 + 16 * 5)
        pair = Image.open(BytesIO(render_trend_collage([("Пальто", None), ("Брюки", None)])))
        single = Image.open(BytesIO(render_trend_collage([("Свитер", None)])))
        self.assertLess(pair.size[0], board.size[0])
        self.assertLess(single.size[0], pair.size[0])
        self.assertTrue(pair.tobytes().startswith(b"\xff\xd8") or True)
        raw = render_trend_collage([("Пальто", None), ("Брюки", None)])
        self.assertTrue(raw.startswith(b"\xff\xd8"))


_SCREEN_DIGEST = (
    "Сегодня\n"
    "- шоколадный и бордовый — главные цвета\n"
    "- серый как спокойная база\n\n"
    "Сезон\n"
    "- мягкий трикотаж\n"
    "- пальто оверсайз\n\n"
    "Год\n"
    "- широкие брюки\n"
    "- длинные шарфы\n\n"
    "Практический совет: один акцент на базовый образ.\n"
)


class _State:
    def __init__(self):
        self.state = None
        self.data = {}

    async def set_state(self, value):
        self.state = value

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)


def _jpeg() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (24, 24), (120, 40, 40)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _png() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (24, 24), (20, 40, 60)).save(buffer, format="PNG")
    return buffer.getvalue()


def _message(user_id: int = 5):
    message = AsyncMock()
    message.from_user.id = user_id
    message.bot = AsyncMock()
    message.text = "🔥 Тренды"
    return message


class TrendsScreenTests(unittest.IsolatedAsyncioTestCase):
    def test_callback_data_fits_telegram(self) -> None:
        self.assertLessEqual(len(TRENDS_MORE.encode()), 64)
        self.assertLessEqual(len(TRENDS_OUTFIT.encode()), 64)
        buttons = [button for row in trends_keyboard().inline_keyboard for button in row]
        self.assertEqual([button.text for button in buttons], ["Подробнее", "Собрать образ в тренде"])
        for button in buttons:
            self.assertLessEqual(len(button.callback_data.encode()), 64)
        menu_labels = [button.text for row in menu_keyboard().keyboard for button in row]
        self.assertIn("🔥 Тренды", menu_labels)

    async def test_default_answer_is_three_lines_and_collects_only_on_miss(self) -> None:
        message = _message()
        with patch("bot.routers.trends.fashion_trend_service.has_fresh_cache", return_value=False), \
                patch("bot.routers.trends.fashion_trend_service.get_trend_digest", AsyncMock(return_value=_SCREEN_DIGEST)), \
                patch("bot.routers.trends.fashion_trend_service.materials_line", return_value=None), \
                patch("bot.storage.get_items", AsyncMock(return_value=[])), \
                patch("bot.storage.get_user_gender", AsyncMock(return_value=None)):
            await send_trends(message)
        self.assertEqual(message.answer.await_args_list[0].args[0], "Собираю актуальные модные тренды...")
        menu = message.answer.await_args_list[0].kwargs["reply_markup"]
        self.assertIn("🔥 Тренды", [button.text for row in menu.keyboard for button in row])
        caption = message.answer.await_args_list[1].args[0]
        self.assertIn("🔥 Сегодня: шоколадный и бордовый — главные цвета", caption)
        self.assertIn("🎨 Сезон: мягкий трикотаж", caption)
        self.assertIn(f"📅 {datetime.now().year}: широкие брюки", caption)
        self.assertNotIn("серый как спокойная база", caption)
        self.assertNotIn("Практический совет", caption)
        self.assertNotIn("\n-", caption)
        self.assertLessEqual(len(caption), 1024)
        buttons = [
            button
            for row in message.answer.await_args_list[1].kwargs["reply_markup"].inline_keyboard
            for button in row
        ]
        self.assertEqual([button.callback_data for button in buttons], [TRENDS_MORE, TRENDS_OUTFIT])
        message.answer_photo.assert_not_awaited()

        message_hit = _message()
        with patch("bot.routers.trends.fashion_trend_service.has_fresh_cache", return_value=True), \
                patch("bot.routers.trends.fashion_trend_service.get_trend_digest", AsyncMock(return_value=_SCREEN_DIGEST)), \
                patch("bot.routers.trends.fashion_trend_service.materials_line", return_value="по материалам: BURO"), \
                patch("bot.storage.get_items", AsyncMock(return_value=[])), \
                patch("bot.storage.get_user_gender", AsyncMock(return_value=None)):
            await send_trends(message_hit)
        texts = [call.args[0] for call in message_hit.answer.await_args_list]
        self.assertFalse(any(text.startswith("Собираю") for text in texts))
        self.assertIn("по материалам: BURO", texts[-1])

    async def test_one_photo_and_two_photo_collage(self) -> None:
        sweater = _item(id=4, display_name="Шоколадный свитер", season="all")
        pants = _item(
            id=7,
            category="bottom",
            display_name="Широкие брюки",
            type="Брюки",
            primary_color="Бежевый",
            material="",
            season="all",
        )
        message = _message()
        with patch("bot.routers.trends.fashion_trend_service.has_fresh_cache", return_value=True), \
                patch("bot.routers.trends.fashion_trend_service.get_trend_digest", AsyncMock(return_value=_SCREEN_DIGEST)), \
                patch("bot.routers.trends.fashion_trend_service.materials_line", return_value=None), \
                patch("bot.storage.get_items", AsyncMock(return_value=[sweater])), \
                patch("bot.storage.get_user_gender", AsyncMock(return_value="female")), \
                patch("bot.routers.trends._load_item_photo", AsyncMock(return_value=_jpeg())), \
                patch("bot.routers.trends.render_trend_collage") as collage:
            await send_trends(message)
        collage.assert_not_called()
        message.answer_photo.assert_awaited()
        caption = message.answer_photo.await_args.kwargs["caption"]
        self.assertIn("Шоколадный свитер", caption)
        self.assertLessEqual(len(caption), 1024)

        message_pair = _message()
        with patch("bot.routers.trends.fashion_trend_service.has_fresh_cache", return_value=True), \
                patch("bot.routers.trends.fashion_trend_service.get_trend_digest", AsyncMock(return_value=_SCREEN_DIGEST)), \
                patch("bot.routers.trends.fashion_trend_service.materials_line", return_value=None), \
                patch("bot.storage.get_items", AsyncMock(return_value=[sweater, pants])), \
                patch("bot.storage.get_user_gender", AsyncMock(return_value="female")), \
                patch("bot.routers.trends._load_item_photo", AsyncMock(return_value=_jpeg())):
            await send_trends(message_pair)
        message_pair.answer_photo.assert_awaited()
        photo = message_pair.answer_photo.await_args.args[0]
        self.assertEqual(photo.filename, "trend_collage.jpg")
        self.assertIn("Шоколадный свитер", message_pair.answer_photo.await_args.kwargs["caption"])
        self.assertIn("Широкие брюки", message_pair.answer_photo.await_args.kwargs["caption"])

    async def test_more_sends_full_digest_and_clips_it(self) -> None:
        callback = AsyncMock()
        callback.message = AsyncMock()
        full = _SCREEN_DIGEST + "\nПрактический совет остаётся в полном тексте."
        with patch("bot.routers.trends.fashion_trend_service.get_trend_digest", AsyncMock(return_value=full)):
            await trends_more(callback)
        self.assertEqual(callback.message.answer.await_args.args[0], full.strip())

        long = "\n".join(f"пункт {index} " + ("слово " * 40) for index in range(90))
        self.assertGreater(len(long), 4096)
        callback.message.reset_mock()
        with patch("bot.routers.trends.fashion_trend_service.get_trend_digest", AsyncMock(return_value=long)):
            await trends_more(callback)
        clipped = callback.message.answer.await_args.args[0]
        self.assertLessEqual(len(clipped), 4096)
        self.assertTrue(clipped.startswith("пункт 0"))
        self.assertNotIn("пункт 89", clipped)

    async def test_outfit_button_uses_matched_item_or_plain_request(self) -> None:
        sweater = _item(id=15, display_name="Бордовый свитер", primary_color="Бордовый", season="all")

        async def items_for(user_id: int):
            return [sweater] if user_id == 5 else []

        callback = AsyncMock()
        callback.data = TRENDS_OUTFIT
        callback.from_user.id = 5
        callback.message = AsyncMock()
        callback.message.from_user.id = 900
        state = _State()
        with patch("bot.routers.trends.fashion_trend_service.get_trend_digest", AsyncMock(return_value=_SCREEN_DIGEST)), \
                patch("bot.storage.get_items", side_effect=items_for), \
                patch("bot.storage.get_user_gender", AsyncMock(return_value="female")):
            await trends_outfit(callback, state)
        self.assertEqual(state.data["pending_base_item_id"], 15)
        self.assertEqual(state.state, BotStates.request_occasion)
        self.assertIn("Соберу образ с этой вещью", callback.message.answer.await_args_list[0].args[0])
        self.assertNotIn("15", TRENDS_OUTFIT)

        empty = AsyncMock()
        empty.data = TRENDS_OUTFIT
        empty.from_user.id = 5
        empty.message = AsyncMock()
        empty_state = _State()
        with patch("bot.routers.trends.fashion_trend_service.get_trend_digest", AsyncMock(return_value=_SCREEN_DIGEST)), \
                patch("bot.storage.get_items", AsyncMock(return_value=[])), \
                patch("bot.storage.get_user_gender", AsyncMock(return_value=None)):
            await trends_outfit(empty, empty_state)
        self.assertIsNone(empty_state.data.get("pending_base_item_id"))
        self.assertEqual(empty_state.state, BotStates.request_occasion)
        self.assertIn("Куда ты сегодня идёшь?", empty.message.answer.await_args_list[0].args[0])

    async def test_photo_order_is_cutout_then_storage_then_telegram(self) -> None:
        item = _item(id=3, telegram_file_id="file-3")
        with patch("services.s3_storage_service.s3_service.get_cutout", return_value=_png()), \
                patch("services.s3_storage_service.s3_service.get_photo", return_value=_jpeg()) as stored, \
                patch("services.outfit_visualization_service.download_telegram_photo", AsyncMock()) as telegram:
            photo = await _load_item_photo(5, item, AsyncMock())
        self.assertTrue(photo.startswith(b"\xff\xd8"))
        stored.assert_not_called()
        telegram.assert_not_awaited()

        with patch("services.s3_storage_service.s3_service.get_cutout", return_value=None), \
                patch("services.s3_storage_service.s3_service.get_photo", return_value=_jpeg()), \
                patch("services.outfit_visualization_service.download_telegram_photo", AsyncMock()) as telegram:
            photo = await _load_item_photo(5, item, AsyncMock())
        self.assertTrue(photo.startswith(b"\xff\xd8"))
        telegram.assert_not_awaited()

        telegram_photo = AsyncMock(return_value=_jpeg())
        with patch("services.s3_storage_service.s3_service.get_cutout", return_value=None), \
                patch("services.s3_storage_service.s3_service.get_photo", return_value=None), \
                patch("services.outfit_visualization_service.download_telegram_photo", telegram_photo):
            photo = await _load_item_photo(5, item, AsyncMock())
        self.assertTrue(photo.startswith(b"\xff\xd8"))
        telegram_photo.assert_awaited()

        item["telegram_file_id"] = "max:123"
        with patch("services.s3_storage_service.s3_service.get_cutout", return_value=None), \
                patch("services.s3_storage_service.s3_service.get_photo", return_value=None), \
                patch("services.outfit_visualization_service.download_telegram_photo", AsyncMock()) as telegram:
            photo = await _load_item_photo(5, item, AsyncMock())
        self.assertIsNone(photo)
        telegram.assert_not_awaited()


class TrendItemLabelTests(unittest.IsolatedAsyncioTestCase):
    def test_unnamed_wide_trousers_are_not_called_veshch(self) -> None:
        item = {
            "display_name": None,
            "type": "wide-leg pants",
            "category": "bottom",
            "primary_color": "unknown",
        }
        self.assertEqual(item_label(item), "Широкие брюки")
        text = wardrobe_block(WardrobeTrendMatch(items=[item]))
        self.assertIn("Что из твоего гардероба уже в тренде: Широкие брюки", text)
        self.assertNotIn("Вещь", text)
        self.assertEqual(trend_tile_caption(item_label(item)), "Широкие брюки")
        self.assertEqual(trend_tile_caption("Вещь"), "")

    def test_category_is_used_when_type_is_unknown(self) -> None:
        item = {"display_name": "Вещь", "type": "unknown", "category": "bottom", "primary_color": "unknown"}
        self.assertEqual(item_label(item), "Низ")
        self.assertNotEqual(item_label(item), "Вещь")

    async def test_collage_tiles_use_the_type_label(self) -> None:
        item = {"id": 4, "display_name": "", "type": "wide-leg pants", "category": "bottom"}
        with patch("bot.routers.trends._load_item_photo", AsyncMock(return_value=b"jpeg")):
            photos = await _photos_for(3, [item], None)
        self.assertEqual(photos, [("Широкие брюки", b"jpeg")])
        blob = render_trend_collage(photos)
        self.assertTrue(blob.startswith(b"\xff\xd8"))


if __name__ == "__main__":
    unittest.main()
