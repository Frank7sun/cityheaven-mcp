#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import tempfile
import unittest

# Keep the on-disk result cache hermetic in tests.
os.environ.setdefault("CITYHEAVEN_CACHE_DIR",
                      tempfile.mkdtemp(prefix="cityheaven-test-cache-"))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
from cityheaven_core import (CityHeavenClient, ResultCache, call_tool, extract_casts,
                             extract_get_result, extract_shops, normalize_slots,
                             parse_girl_url, parse_page)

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

    def test_find_available_only_available(self):
        out = call_tool(self.client, "find_available_casts",
                        {"shop_url": "https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/",
                         "preset": "young_only", "date": "2026-12-28",
                         "time_from": "17:00", "time_to": "17:00",
                         "only_available": True, "max_checks": 5})
        self.assertTrue(out["only_available"])
        self.assertEqual(out["available_count"], len(out["results"]))
        self.assertTrue(all(r["open_slots"] for r in out["results"]))

    def test_availability_error_has_open_slots(self):
        client = CityHeavenClient(fetch=FakeFetch({"calendar": "<html>no data</html>"}))
        out = call_tool(client, "get_availability", {"url": GIRL, "date": "2026-12-28"})
        self.assertEqual(out["slots"], [])
        self.assertEqual(out["open_slots"], [])
        self.assertIn("error", out)

    def test_availability_fetches_later_week(self):
        # Week 1 get_result ends 2026-12-27; Dec 28 lives in week 2,
        # loaded via POST /calendar/changeWeek (shop display_days=26).
        week1 = {"commu_acp_status": [{"2026-12-27": [
            {"date": "2026-12-27", "time": "0800", "acp_status_mark": "TEL"}]}]}
        html = ("<script>var base_date = \"2026-12-21\";"
                "var get_shop_id = \"1234567890\";"
                "var net_reservation_display_days = \"26\";"
                "var get_result = '" + json.dumps(week1) + "';</script>")

        class WeekFetch(FakeFetch):
            def post_json(self, url, payload, referer=None):
                self.posted = (url, payload)
                return {"commu_acp_status": [{"2026-12-28": [
                    {"date": "2026-12-28", "time": "1400",
                     "acp_status_mark": "\u25ce"},
                    {"date": "2026-12-28", "time": "1500",
                     "acp_status_mark": "\u5f85"}]}]}

        fetch = WeekFetch({"calendar": html})
        client = CityHeavenClient(fetch=fetch)
        out = call_tool(client, "get_availability",
                        {"url": GIRL, "date": "2026-12-28"})
        self.assertEqual(out["weeks_fetched"], [1, 2])
        self.assertEqual([s["time"] for s in out["open_slots"]], ["14:00"])
        self.assertEqual(fetch.posted[1]["week_no"], "2")

    def test_availability_monthly_fallback(self):
        week1 = {"commu_acp_status": [{"2026-12-27": [
            {"date": "2026-12-27", "time": "0800", "acp_status_mark": "TEL"}]}]}
        html = ("<script>var base_date = \"2026-12-21\";"
                "var get_shop_id = \"1234567890\";"
                "var net_reservation_display_days = \"26\";"
                "var get_result = '" + json.dumps(week1) + "';</script>")

        class MonthlyFetch(FakeFetch):
            def post_json(self, url, payload, referer=None):
                if "changeWeek" in url:
                    return {"messages": {"dummy": "error"}, "status": 1}
                return {"status": "OK",
                        "min_daily_cast_price": {"20261228": 27000}}

        fetch = MonthlyFetch({"calendar": html,
                              "castmonthlypricecalendar": "<html></html>"})
        client = CityHeavenClient(fetch=fetch)
        out = call_tool(client, "get_availability",
                        {"url": GIRL, "date": "2026-12-28"})
        self.assertEqual(out["daily"], {"date": "2026-12-28",
                                        "min_price_yen": 27000,
                                        "bookable": True})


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
                                 "find_available_casts", "list_cache", "get_cache"])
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

    def test_mygirl_without_login_support_errors(self):
        from cityheaven_core import AuthError
        client = CityHeavenClient(fetch=FakeFetch({}))
        with self.assertRaises(AuthError) as cm:
            call_tool(client, "search_casts",
                      {"area": "吉原", "site_sort": "mygirl"})
        self.assertIn("members-only", str(cm.exception))


class LoginTests(unittest.TestCase):
    """Optional login (v2.4): mocked opener, no network, no real credentials."""

    def _fetcher(self, responses, **kw):
        from cityheaven_core import HttpFetcher
        calls = []

        class Resp:
            def __init__(self, body):
                self._b = body.encode()
                self.headers = type("H", (), {"get_content_charset": lambda s: "utf-8"})()
            def read(self):
                return self._b
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        class Opener:
            def open(self, req, timeout=None):
                calls.append(req)
                return Resp(responses.pop(0))

        f = HttpFetcher(min_interval=2.0, opener=Opener(), **kw)
        f.min_interval = 0  # test only; production floor is enforced in __init__
        return f, calls

    def test_login_posts_user_pass_and_sets_state(self):
        f, calls = self._fetcher(['<html>pref top</html>',
                                  '{"isLogin": true, "nickname": "x"}'],
                                 email="user@example.com", password="secret-pw")
        self.assertTrue(f.ensure_login("tokyo"))
        self.assertTrue(f.logged_in)
        # Pre-GET first so the site sets session cookies (login POST
        # without cookies is rejected: "Cookieを有効にして下さい").
        self.assertEqual(calls[0].full_url, "https://www.cityheaven.net/tokyo/")
        self.assertEqual(calls[0].get_method(), "GET")
        req = calls[1]
        self.assertEqual(req.full_url, "https://www.cityheaven.net/tokyo/loginajax/")
        self.assertIn(b"user=user%40example.com", req.data)
        self.assertIn(b"pass=secret-pw", req.data)
        f.ensure_login("tokyo")  # cached state, no second POST
        self.assertEqual(len(calls), 2)

    def test_login_failure_is_sanitized(self):
        from cityheaven_core import AuthError
        f, _ = self._fetcher(['<html>pref top</html>',
                              '{"isLogin": false, "error_message": "bad login"}'],
                             email="user@example.com", password="secret-pw")
        with self.assertRaises(AuthError) as cm:
            f.ensure_login("tokyo")
        self.assertIn("bad login", str(cm.exception))
        self.assertNotIn("secret-pw", str(cm.exception))
        self.assertNotIn("user@example.com", str(cm.exception))

    def test_no_credentials_error_has_setup_instructions(self):
        from cityheaven_core import AuthError, HttpFetcher
        f = HttpFetcher(email="", password="")
        with self.assertRaises(AuthError) as cm:
            f.ensure_login("tokyo")
        self.assertIn("CITYHEAVEN_EMAIL", str(cm.exception))
        self.assertIn("set-cityheaven-credentials.sh", str(cm.exception))

    def test_mygirl_search_logs_in_first(self):
        class AuthFetch(FakeFetch):
            def __init__(self, mapping):
                super().__init__(mapping)
                self.login_prefs = []
            def ensure_login(self, pref="tokyo", force=False):
                self.login_prefs.append(pref)
                return True
        fetch = AuthFetch({"girl-list/mygirl01": fixture("girl-list.html")})
        client = CityHeavenClient(fetch=fetch)
        out = call_tool(client, "search_casts",
                        {"area": "吉原", "preset": "young_only", "age_max": 23,
                         "height_max": 155, "site_sort": "mygirl"})
        self.assertEqual(fetch.login_prefs, ["tokyo"])
        self.assertIn("girl-list/mygirl01/", fetch.urls[0])
        self.assertEqual(out["filters_applied"]["site_sort"], "mygirl")


class GenreTests(unittest.TestCase):
    def test_genre_biz_segment_before_typ(self):
        fetch = FakeFetch({"girl-list/biz6/typ503": fixture("girl-list.html")})
        client = CityHeavenClient(fetch=fetch)
        out = call_tool(client, "search_casts",
                        {"pref": "tokyo", "area1": "A1312", "area2": "A131201",
                         "genre": "デリヘル", "keyword": "ロリ",
                         "preset": "young_only", "age_max": 23,
                         "height_max": 155, "sort": "reviews_desc"})
        self.assertIn("girl-list/biz6/typ503/", fetch.urls[0])
        self.assertEqual(out["filters_applied"]["girl_list_biz"], "biz6")


class ResultCacheTests(unittest.TestCase):
    """On-disk result cache: persist, list metadata, get, no error caching."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cityheaven-cache-test-")
        fetch = FakeFetch({"girllist": fixture("girllist.html"),
                           "calendar": "<html>no data</html>"})
        self.client = CityHeavenClient(fetch=fetch,
                                       cache=ResultCache(cache_dir=self.dir))
        self.args = {"url": "https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/",
                     "preset": "young_only"}

    def test_persist_list_get(self):
        out = call_tool(self.client, "list_shop_casts", dict(self.args))
        listed = call_tool(self.client, "list_cache", {})
        self.assertTrue(listed["cache_enabled"])
        self.assertEqual(listed["total"], 1)
        meta = listed["entries"][0]
        self.assertEqual(meta["tool"], "list_shop_casts")
        self.assertEqual(meta["args"], self.args)
        self.assertIn("count=", meta["summary"])
        self.assertNotIn("result", meta)  # metadata only
        self.assertFalse(meta["stale"])
        self.assertGreaterEqual(meta["age_seconds"], 0)
        entry = call_tool(self.client, "get_cache", {"id": meta["id"]})
        self.assertEqual(entry["result"]["count"], out["count"])
        self.assertEqual([c["name"] for c in entry["result"]["casts"]],
                         [c["name"] for c in out["casts"]])
        self.assertFalse(entry["stale"])

    def test_same_args_overwrite_and_tool_filter(self):
        call_tool(self.client, "list_shop_casts", dict(self.args))
        call_tool(self.client, "list_shop_casts", dict(self.args))
        self.assertEqual(call_tool(self.client, "list_cache", {})["total"], 1)
        self.assertEqual(call_tool(self.client, "list_cache",
                                   {"tool": "search_casts"})["total"], 0)
        self.assertEqual(call_tool(self.client, "list_cache",
                                   {"tool": "list_shop_casts",
                                    "limit": 1})["count"], 1)

    def test_error_result_not_cached(self):
        out = call_tool(self.client, "get_availability",
                        {"url": GIRL, "date": "2026-12-28"})
        self.assertIn("error", out)
        self.assertEqual(call_tool(self.client, "list_cache", {})["total"], 0)

    def test_cache_write_failure_does_not_break_tool(self):
        blocker = os.path.join(self.dir, "not-a-dir")
        with open(blocker, "w") as f:
            f.write("x")
        client = CityHeavenClient(
            fetch=FakeFetch({"girllist": fixture("girllist.html")}),
            cache=ResultCache(cache_dir=os.path.join(blocker, "sub")))
        out = call_tool(client, "list_shop_casts", dict(self.args))
        self.assertGreater(out["count"], 0)
        self.assertEqual(call_tool(client, "list_cache", {})["total"], 0)

    def test_get_cache_unknown_and_traversal_ids(self):
        for bad in ("list_shop_casts-0000000000000000", "../etc/passwd", ""):
            with self.assertRaises(ValueError):
                call_tool(self.client, "get_cache", {"id": bad})

    def test_stale_flag(self):
        call_tool(self.client, "list_shop_casts", dict(self.args))
        meta = call_tool(self.client, "list_cache", {})["entries"][0]
        path = os.path.join(self.dir, meta["id"] + ".json")
        with open(path, encoding="utf-8") as f:
            entry = json.load(f)
        entry["created_at_epoch"] -= 7200  # 2h old, stale_after=3600
        with open(path, "w", encoding="utf-8") as f:
            json.dump(entry, f)
        aged = call_tool(self.client, "get_cache", {"id": meta["id"]})
        self.assertTrue(aged["stale"])
        self.assertGreater(aged["age_seconds"], 7000)
