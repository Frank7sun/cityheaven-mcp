#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
from cityheaven_core import (CityHeavenClient, call_tool, extract_casts, extract_get_result,
                             extract_shops, normalize_slots, parse_girl_url, parse_page)

FIX = os.path.join(ROOT, "tests", "fixtures")
GIRL = "https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/girlid-12345678/"


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


class FakeFetch:
    def __init__(self, mapping):
        self.mapping, self.urls = mapping, []

    def __call__(self, url):
        self.urls.append(url)
        for needle, html_text in self.mapping.items():
            if needle in url:
                return html_text
        raise AssertionError(f"unexpected fetch: {url}")


class ParserTests(unittest.TestCase):
    def test_parse_girl_url(self):
        info = parse_girl_url(GIRL)
        self.assertEqual(info["girl_id"], "12345678")
        self.assertEqual(info["shop"], "sample-shop")
        self.assertEqual(info["calendar_url"],
                         "https://yoyaku.cityheaven.net/calendar/tokyo/A1311/A131101/sample-shop/1/12345678?hv=n")

    def test_extract_casts(self):
        page = parse_page(fixture("girllist.html"),
                          "https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/girllist/")
        casts = extract_casts(page)
        self.assertEqual([c["name"] for c in casts], ["あい", "ゆき", "熟女テスト"])
        self.assertEqual(casts[0]["age"], 20)
        self.assertEqual(casts[0]["cup"], "C")
        self.assertEqual(casts[0]["review_count"], 12)
        self.assertEqual(casts[0]["min_price_yen"], 20000)
        self.assertEqual(casts[0]["site_order"], 1)

    def test_extract_shops(self):
        page = parse_page(fixture("area.html"), "https://www.cityheaven.net/tokyo/A1311/A131101/")
        shops = extract_shops(page)
        self.assertEqual([s["shop"] for s in shops], ["sample-shop", "idol-kenkyuusei"])
        self.assertEqual(shops[0]["min_price_yen"], 20000)

    def test_calendar_get_result(self):
        data = extract_get_result(fixture("calendar.html"))
        slots = normalize_slots(data)
        by = {(s["date"], s["time"]): s["status"] for s in slots}
        self.assertEqual(by[("2026-12-28", "17:00")], "net_reservable")
        self.assertEqual(by[("2026-12-28", "17:30")], "sold_out")
        self.assertEqual(by[("2026-12-28", "18:00")], "phone_only")
        self.assertEqual(by[("2026-12-29", "14:00")], "net_reservable")


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.fetch = FakeFetch({"girllist": fixture("girllist.html"),
                                "calendar": fixture("calendar.html"),
                                "A131101/": fixture("area.html")})
        self.client = CityHeavenClient(fetch=self.fetch)

    def test_young_only_preset(self):
        out = call_tool(self.client, "list_shop_casts",
                        {"url": "https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/",
                         "preset": "young_only"})
        self.assertEqual([c["name"] for c in out["casts"]], ["あい", "ゆき"])
        self.assertEqual(out["filters_applied"]["age_max"], 29)

    def test_search_shops_keyword(self):
        out = call_tool(self.client, "search_shops", {"area": "吉原", "keyword": "サンプル"})
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["shops"][0]["shop"], "sample-shop")

    def test_find_available_caps_checks(self):
        out = call_tool(self.client, "find_available_casts",
                        {"shop_url": "https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/",
                         "preset": "young_only", "date": "2026-12-28",
                         "time_from": "17:00", "max_checks": 1})
        self.assertEqual(out["candidates_checked"], 1)
        self.assertEqual(out["results"][0]["name"], "あい")
        self.assertEqual([s["time"] for s in out["results"][0]["open_slots"]], ["17:00"])


class McpSmokeTests(unittest.TestCase):
    def test_protocol(self):
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "parse_girl_url", "arguments": {"url": GIRL}}},
            {"jsonrpc": "2.0", "id": 4, "method": "ping"},
        ]
        proc = subprocess.run([sys.executable, os.path.join(ROOT, "bin", "cityheaven_mcp.py")],
                              input="\n".join(json.dumps(m) for m in msgs),
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])
        names = [t["name"] for t in replies[1]["result"]["tools"]]
        self.assertEqual(names, ["parse_girl_url", "search_shops", "get_shop", "search_casts",
                                 "list_shop_casts", "get_cast", "get_availability",
                                 "find_available_casts"])
        self.assertEqual(replies[2]["result"]["structuredContent"]["girl_id"], "12345678")
        self.assertFalse(replies[2]["result"]["isError"])


if __name__ == "__main__":
    unittest.main(verbosity=2)


class RealCalendarShapeTests(unittest.TestCase):
    """Shape verified against the live calendar page on 2026-12-20."""

    def test_single_quoted_get_result(self):
        import json as _json
        from cityheaven_core import extract_get_result, normalize_slots
        payload = {"commu_acp_status": [{"2026-12-22": [
            {"date": "2026-12-22", "girl_id": 1, "time": "1300", "have_full": True,
             "acp_status_mark": "待", "acp_status_flg": "RESGIRL"},
            {"date": "2026-12-22", "girl_id": 1, "time": "1600", "have_full": False,
             "acp_status_mark": "TEL", "acp_status_flg": "TEL"},
            {"date": "2026-12-22", "girl_id": 1, "time": "0800", "have_full": False,
             "acp_status_mark": "‐", "acp_status_flg": "NOTGIRL"}]}]}
        html = "<script>var get_result = '" + _json.dumps(payload, ensure_ascii=False) + "';</script>"
        data = extract_get_result(html)
        self.assertIsNotNone(data)
        slots = normalize_slots(data)
        self.assertEqual([(s["time"], s["status"]) for s in slots],
                         [("08:00", "unavailable"), ("13:00", "sold_out"),
                          ("16:00", "phone_only")])
class GirlListTests(unittest.TestCase):
    """Area girl-list (女の子検索) shape verified live 2026-12-20."""

    def test_extract_girl_list_card(self):
        page = parse_page(fixture("girl-list.html"),
                          "https://www.cityheaven.net/tokyo/A1311/A131101/girl-list/typ503/")
        casts = extract_casts(page)
        self.assertEqual(casts[0]["cup"], "B")
        self.assertEqual(casts[0]["height_cm"], 146)
        self.assertEqual(casts[0]["shop_name"], "サンプル店")
        self.assertEqual(casts[1]["shop"], "other-shop")

    def test_search_casts_keyword_maps_to_typ503(self):
        fetch = FakeFetch({"girl-list/typ503": fixture("girl-list.html")})
        client = CityHeavenClient(fetch=fetch)
        out = call_tool(client, "search_casts",
                        {"area": "吉原", "keyword": "ロリ", "preset": "young_only",
                         "age_max": 23, "height_max": 155, "sort": "reviews_desc"})
        self.assertIn("girl-list/typ503/", fetch.urls[0])
        self.assertEqual(out["filters_applied"]["girl_list_typ"], "typ503")
        self.assertEqual([c["name"] for c in out["casts"]], ["サンプルA", "サンプルB"])
        self.assertEqual(out["pages_fetched"], 1)


class SiteSortTests(unittest.TestCase):
    def test_ranking_daily_segment(self):
        fetch = FakeFetch({"girl-list/ranking_daily01": fixture("girl-list.html")})
        client = CityHeavenClient(fetch=fetch)
        out = call_tool(client, "search_casts",
                        {"area": "吉原", "preset": "young_only", "age_max": 23,
                         "height_max": 155, "site_sort": "ranking_daily",
                         "sort": "reviews_desc"})
        self.assertIn("girl-list/ranking_daily01/", fetch.urls[0])
        self.assertEqual(out["filters_applied"]["site_sort"], "ranking_daily")

    def test_mygirl_is_members_only(self):
        client = CityHeavenClient(fetch=FakeFetch({}))
        with self.assertRaises(ValueError) as cm:
            call_tool(client, "search_casts",
                      {"area": "吉原", "site_sort": "mygirl"})
        self.assertIn("members-only", str(cm.exception))
