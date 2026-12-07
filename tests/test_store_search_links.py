"""Ссылки на поиск в магазинах: без партнёрки и через Admitad — один и тот же адрес из STORES."""

import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, quote_plus, urlparse

from services.visual_search_service import STORES, build_affiliate_link, build_search_results

QUERY = "белая футболка oversize"

EXPECTED = {
    "lamoda": "https://www.lamoda.ru/catalogsearch/result/?q=",
    "wildberries": "https://www.wildberries.ru/catalog/0/search.aspx?search=",
    "ozon": "https://www.ozon.ru/search/?text=",
}


class StoreSearchLinkTests(unittest.TestCase):
    def test_stores_use_working_search_paths(self) -> None:
        self.assertEqual({key: store["search_url"] for key, store in STORES.items()}, EXPECTED)

    def test_direct_links_match_stores(self) -> None:
        with patch("services.visual_search_service.settings.admitad_uid", ""):
            for key, prefix in EXPECTED.items():
                self.assertEqual(build_affiliate_link(key, QUERY), prefix + quote_plus(QUERY), key)
            self.assertNotIn("/search?q=", build_affiliate_link("lamoda", QUERY))

    def test_admitad_wraps_the_same_direct_link(self) -> None:
        with patch("services.visual_search_service.settings.admitad_uid", "uid123"):
            for key, prefix in EXPECTED.items():
                link = build_affiliate_link(key, QUERY)
                self.assertTrue(link.startswith("https://ad.admitad.com/g/uid123/?ulp="), key)
                self.assertEqual(parse_qs(urlparse(link).query)["ulp"], [prefix + quote_plus(QUERY)], key)

    def test_query_survives_round_trip(self) -> None:
        with patch("services.visual_search_service.settings.admitad_uid", ""):
            link = build_affiliate_link("lamoda", QUERY)
        self.assertEqual(parse_qs(urlparse(link).query)["q"], [QUERY])

    def test_unknown_store_has_no_link(self) -> None:
        self.assertIsNone(build_affiliate_link("asos", QUERY))

    def test_search_results_list_all_three_stores(self) -> None:
        with patch("services.visual_search_service.settings.admitad_uid", ""):
            results = build_search_results({"search_query_ru": QUERY})
        self.assertEqual([item["store"] for item in results], ["Lamoda", "Wildberries", "OZON"])
        self.assertTrue(results[0]["url"].startswith(EXPECTED["lamoda"]))
