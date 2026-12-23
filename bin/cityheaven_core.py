#!/usr/bin/env python3
"""CityHeaven (シティヘブンネット) read-only core.

Unofficial wrapper. Read-only; no reservation or other account actions.
Optional login (env CITYHEAVEN_EMAIL / CITYHEAVEN_PASSWORD) is used only
for members-only girl-list sorts; session cookies stay in memory and
credentials are never logged or returned.
Successful tool results are also persisted to an on-disk result cache
(env CITYHEAVEN_CACHE_DIR, default ~/.cache/cityheaven-mcp) so a UI can
browse past searches without refetching; see list_cache / get_cache.
Stdlib only. Build tag: CITYHEAVEN_MCP_BUILD=v2.9-20261223
"""
import datetime
import hashlib
import html as html_mod
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import http.cookiejar
from html.parser import HTMLParser

BUILD_TAG = "CITYHEAVEN_MCP_BUILD=v2.9-20261223"
USER_AGENT = "cityheaven-mcp/2.0 (personal read-only MCP)"
ALLOWED_HOSTS = {"www.cityheaven.net", "cityheaven.net", "yoyaku.cityheaven.net"}
# Only area mapping grounded in a user-supplied URL: 吉原 = tokyo/A1311/A131101.
KNOWN_AREAS = {"吉原": ("tokyo", "A1311", "A131101"), "yoshiwara": ("tokyo", "A1311", "A131101")}
MATURE_KEYWORDS = ("熟女", "人妻", "若妻", "マダム", "熟妻")
SHOP_SUBPAGES = {"girllist", "attend", "system", "diarylist", "shopevent", "shopmovie",
                 "tenchochokuso", "platinummail", "A6ShopReservation"}


class BlockedError(RuntimeError):
    pass


class FetchError(RuntimeError):
    pass


class AuthError(RuntimeError):
    """Login unavailable or failed. Messages never contain credentials."""


# ---------- On-disk result cache (browse past results without refetch) ----------

CACHEABLE_TOOLS = {"search_casts", "list_shop_casts", "search_shops", "get_shop",
                   "get_cast", "get_availability", "find_available_casts"}
_CACHE_ID_RE = re.compile(r"^[a-z_]+-[0-9a-f]{16}$")


def _cache_title_summary(tool, args, result):
    label = [tool]
    for key in ("area", "genre", "keyword", "date"):
        if args.get(key):
            label.append(str(args[key]))
    url = args.get("url") or args.get("shop_url") or ""
    if url:
        label.append(urllib.parse.urlparse(url).path.rstrip("/").rsplit("/", 1)[-1])
    name = result.get("name") if isinstance(result, dict) else None
    title = " ".join(label)
    if name:
        title = f"{name} ({title})"
    bits = []
    if isinstance(result, dict):
        for key in ("count", "available_count", "candidates_checked",
                    "pages_fetched"):
            if result.get(key) is not None:
                bits.append(f"{key}={result[key]}")
        for key in ("open_slots", "slots"):
            if isinstance(result.get(key), list):
                bits.append(f"{key}={len(result[key])}")
        if result.get("filters_applied"):
            bits.append("filters=" + json.dumps(
                result["filters_applied"], ensure_ascii=False)[:200])
    return title[:200], "; ".join(bits)[:300]


class ResultCache:
    """Persist successful tool results as JSON files, one per tool+args.

    Directory: env CITYHEAVEN_CACHE_DIR, else $XDG_CACHE_HOME/cityheaven-mcp
    or ~/.cache/cityheaven-mcp. Pass cache_dir="" to disable. Entries are
    keyed by sha256(tool + canonical args JSON), so re-running the same
    call overwrites its entry. Writes are best-effort: callers swallow
    failures so a broken cache never breaks the tool. Errors are not
    cached. There is no eviction; entries accumulate until removed.
    """

    def __init__(self, cache_dir=None, stale_after=None):
        if cache_dir is None:
            cache_dir = os.environ.get("CITYHEAVEN_CACHE_DIR") or os.path.join(
                os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"),
                "cityheaven-mcp")
        self.dir = cache_dir or None
        if stale_after is None:
            stale_after = float(os.environ.get(
                "CITYHEAVEN_CACHE_STALE_SECONDS", "3600"))
        self.stale_after = stale_after

    @property
    def enabled(self):
        return bool(self.dir)

    def _path(self, entry_id):
        return os.path.join(self.dir, entry_id + ".json")

    def put(self, tool, args, result):
        if not self.dir:
            return None
        canonical = json.dumps(args or {}, sort_keys=True,
                               ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(f"{tool}\0{canonical}".encode("utf-8")).hexdigest()
        entry_id = f"{tool}-{digest[:16]}"
        now = time.time()
        title, summary = _cache_title_summary(tool, args or {}, result)
        entry = {"id": entry_id, "tool": tool, "args": args or {},
                 "args_hash": digest,
                 "created_at": datetime.datetime.fromtimestamp(
                     now, datetime.timezone.utc).isoformat(),
                 "created_at_epoch": now, "title": title,
                 "summary": summary, "result": result}
        os.makedirs(self.dir, exist_ok=True)
        tmp = self._path(entry_id) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entry, f, ensure_ascii=False)
        os.replace(tmp, self._path(entry_id))
        return entry_id

    def _with_age(self, entry):
        age = max(0.0, time.time() - float(entry.get("created_at_epoch") or 0))
        return {**entry, "age_seconds": round(age, 1),
                "stale": age > self.stale_after}

    def _load(self, entry_id):
        try:
            with open(self._path(entry_id), encoding="utf-8") as f:
                entry = json.load(f)
        except (OSError, ValueError):
            return None
        return entry if isinstance(entry, dict) and "result" in entry else None

    def list(self, limit=50, tool=None):
        """Metadata only (no result payload), newest first."""
        if not self.dir:
            return [], 0
        try:
            names = os.listdir(self.dir)
        except OSError:
            return [], 0
        entries = []
        for name in names:
            if not name.endswith(".json"):
                continue
            entry = self._load(name[:-len(".json")])
            if entry is None or (tool and entry.get("tool") != tool):
                continue
            meta = {k: entry.get(k) for k in
                    ("id", "tool", "args", "args_hash", "created_at",
                     "title", "summary")}
            entries.append(self._with_age(
                {**meta, "created_at_epoch": entry.get("created_at_epoch")}))
        entries.sort(key=lambda e: e.get("created_at_epoch") or 0, reverse=True)
        return entries[:limit], len(entries)

    def get(self, entry_id):
        if not self.dir or not _CACHE_ID_RE.match(str(entry_id or "")):
            raise ValueError(f"cache entry not found: {entry_id}")
        entry = self._load(entry_id)
        if entry is None:
            raise ValueError(f"cache entry not found: {entry_id}")
        return self._with_age(entry)


def _check_url(url):
    p = urllib.parse.urlparse(url)
    if p.scheme != "https" or p.hostname not in ALLOWED_HOSTS:
        raise ValueError(f"only https CityHeaven URLs are allowed: {url}")
    return url


class HttpFetcher:
    """Rate-limited (>=2s), cached fetcher. Stops on 403/429.

    Optional login: if CITYHEAVEN_EMAIL and CITYHEAVEN_PASSWORD are set in
    the process environment, ensure_login() POSTs them to the site's own
    login endpoint (/{pref}/loginajax/, fields user/pass, JSON isLogin --
    shape verified from the public login modal/JS 2026-12-20, no CAPTCHA
    or CSRF token in the form) and keeps session cookies in memory only.
    Login happens lazily, only for members-only sorts. Credentials and
    cookies are never logged, cached to disk, or included in errors.
    """

    def __init__(self, min_interval=2.0, cache_ttl=300, opener=None,
                 email=None, password=None):
        self.min_interval = max(2.0, float(min_interval))
        self.cache_ttl = cache_ttl
        self._cache = {}
        self._last = 0.0
        self.request_count = 0
        self._email = email if email is not None else os.environ.get("CITYHEAVEN_EMAIL")
        self._password = (password if password is not None
                          else os.environ.get("CITYHEAVEN_PASSWORD"))
        self._cookie_jar = http.cookiejar.CookieJar()
        self._opener = opener or urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._cookie_jar))
        self.logged_in = False

    @property
    def has_credentials(self):
        return bool(self._email and self._password)

    def _throttle(self):
        wait = self.min_interval - (time.monotonic() - self._last)
        if self._last and wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        self.request_count += 1

    def _open(self, req, url_for_error):
        self._throttle()
        try:
            with self._opener.open(req, timeout=30) as r:
                raw = r.read()
                charset = r.headers.get_content_charset() or "utf-8"
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise BlockedError(f"HTTP {e.code} for {url_for_error}; stopping, not retrying") from e
            raise FetchError(f"HTTP {e.code} for {url_for_error}") from e
        except urllib.error.URLError as e:
            raise FetchError(f"fetch failed for {url_for_error}: {e.reason}") from e
        return raw.decode(charset, errors="replace")

    def ensure_login(self, pref="tokyo", force=False):
        """Log in with env credentials if needed. Raises AuthError (sanitized)."""
        if self.logged_in and not force:
            return True
        if not self.has_credentials:
            raise AuthError(
                "members-only sort requires login, but CITYHEAVEN_EMAIL / "
                "CITYHEAVEN_PASSWORD are not set in the server environment. "
                "On the server run set-cityheaven-credentials.sh (it prompts "
                "locally; credentials never pass through chat), then retry.")
        if force:
            self.logged_in = False
            self._cookie_jar.clear()
        url = f"https://www.cityheaven.net/{pref}/loginajax/"
        _check_url(url)
        # The login endpoint rejects POSTs that arrive without cookies
        # ("Cookieを有効にして下さい", observed live 2026-12-20): a plain
        # GET first makes the site set its session cookies in our jar,
        # which the POST then carries, like a browser opening the page
        # before submitting the modal.
        referer = f"https://www.cityheaven.net/{pref}/"
        self._get(referer)
        data = urllib.parse.urlencode(
            {"user": self._email, "pass": self._password}).encode()
        req = urllib.request.Request(
            url, data=data, method="POST",
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ja",
                     "Accept": "application/json, text/javascript, */*; q=0.01",
                     "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                     "X-Requested-With": "XMLHttpRequest",
                     "Origin": "https://www.cityheaven.net",
                     "Referer": referer})
        text = self._open(req, url)
        try:
            result = json.loads(text)
        except ValueError:
            raise AuthError("CityHeaven login returned a non-JSON response; "
                            "login flow may have changed") from None
        if not result.get("isLogin"):
            msg = re.sub(r"<[^>]+>", "", str(result.get("error_message") or "")).strip()
            raise AuthError("CityHeaven login failed"
                            + (f": {msg[:200]}" if msg else
                               " (check the credentials set on the server)"))
        self.logged_in = True
        self._cache.clear()  # pages differ when logged in
        return True

    def __call__(self, url):
        _check_url(url)
        now = time.monotonic()
        key = (url, self.logged_in)
        hit = self._cache.get(key)
        if hit and now - hit[0] < self.cache_ttl:
            return hit[1]
        text = self._get(url)
        # Session expired mid-use: a members-only sort page falls back to
        # the login modal. Re-login once and refetch.
        if (self.logged_in and "triggerLoginModal" in text
                and any(seg in url for seg in MEMBERS_SORT_SEGMENTS.values())):
            pref = urllib.parse.urlparse(url).path.strip("/").split("/")[0]
            self.ensure_login(pref, force=True)
            text = self._get(url)
        self._cache[(url, self.logged_in)] = (time.monotonic(), text)
        return text

    def _get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                    "Accept-Language": "ja"})
        return self._open(req, url)

    def post_json(self, url, payload, referer=None):
        """POST JSON with the same cookie jar / throttle; return parsed JSON."""
        _check_url(url)
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(), method="POST",
            headers={"User-Agent": USER_AGENT, "Accept-Language": "ja",
                     "Content-Type": "application/json",
                     "Accept": "application/json, text/javascript, */*; q=0.01",
                     "X-Requested-With": "XMLHttpRequest",
                     **({"Referer": referer} if referer else {})})
        text = self._open(req, url)
        try:
            return json.loads(text)
        except ValueError:
            raise FetchError(f"non-JSON response from {url}") from None


# ---------- URL parsing / building ----------

_GIRL_RE = re.compile(r"^/([^/]+)/([^/]+)/([^/]+)/([^/]+)/girlid-(\d+)/?$")
_SHOP_RE = re.compile(r"^/([^/]+)/([^/]+)/([^/]+)/([^/]+)/?(?:([^/]+)/?)?$")


def parse_girl_url(url):
    p = urllib.parse.urlparse(url)
    m = _GIRL_RE.match(p.path)
    if not m:
        raise ValueError(f"not a CityHeaven cast URL: {url}")
    pref, a1, a2, shop, gid = m.groups()
    return {"pref": pref, "area1": a1, "area2": a2, "shop": shop, "girl_id": gid,
            "girl_url": f"https://www.cityheaven.net/{pref}/{a1}/{a2}/{shop}/girlid-{gid}/",
            "shop_url": f"https://www.cityheaven.net/{pref}/{a1}/{a2}/{shop}/",
            "calendar_url": f"https://yoyaku.cityheaven.net/calendar/{pref}/{a1}/{a2}/{shop}/1/{gid}?hv=n"}


def parse_shop_url(url):
    p = urllib.parse.urlparse(url)
    m = _SHOP_RE.match(p.path)
    if not m or m.group(4) in SHOP_SUBPAGES:
        raise ValueError(f"not a CityHeaven shop URL: {url}")
    pref, a1, a2, shop, sub = m.groups()
    base = f"https://www.cityheaven.net/{pref}/{a1}/{a2}/{shop}/"
    return {"pref": pref, "area1": a1, "area2": a2, "shop": shop, "shop_url": base,
            "girllist_url": base + "girllist/", "attend_url": base + "attend/",
            "system_url": base + "system/"}


def resolve_area(args):
    """Return (pref, area1, area2). Accepts area name (known only), codes, or area_url."""
    if args.get("area_url"):
        path = [s for s in urllib.parse.urlparse(args["area_url"]).path.split("/") if s]
        if len(path) >= 3:
            return tuple(path[:3])
        raise ValueError("area_url must contain /{pref}/{area1}/{area2}/")
    if args.get("pref") and args.get("area1") and args.get("area2"):
        return args["pref"], args["area1"], args["area2"]
    name = (args.get("area") or "吉原").strip()
    if name in KNOWN_AREAS:
        return KNOWN_AREAS[name]
    raise ValueError(f"unknown area name {name!r}: pass pref/area1/area2 codes or area_url "
                     f"(only 吉原 is built in; list_areas is not implemented)")


def area_url(pref, a1, a2):
    return f"https://www.cityheaven.net/{pref}/{a1}/{a2}/"


# ---------- HTML extraction ----------

class _Segments(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.segments = []  # (href or None, text)
        self.title = ""
        self.meta_description = ""
        self._href = None
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta" and d.get("name") == "description":
            self.meta_description = d.get("content", "")
        elif tag == "a":
            self._href = d.get("href")
        elif tag == "img" and d.get("alt"):
            self.segments.append((self._href, d["alt"]))

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag == "a":
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        t = re.sub(r"\s+", " ", data).strip()
        if not t:
            return
        if self._in_title:
            self.title += t
        self.segments.append((self._href, t))


def parse_page(html_text, base_url):
    p = _Segments()
    p.feed(html_text)
    segs = [(urllib.parse.urljoin(base_url, h) if h else None, t) for h, t in p.segments]
    return {"title": p.title.strip(), "meta_description": p.meta_description.strip(),
            "segments": segs, "text": " ".join(t for _, t in segs)}


def _context_entries(page, href_pred):
    """Entries starting at matching links; context = following text until next match."""
    entries, cur = [], None
    for href, text in page["segments"]:
        if href and href_pred(href):
            if cur:
                entries.append(cur)
            cur = {"href": href, "anchor_text": text, "context_parts": [text]}
        elif cur is not None:
            if sum(len(x) for x in cur["context_parts"]) < 900:
                cur["context_parts"].append(text)
    if cur:
        entries.append(cur)
    for e in entries:
        e["context"] = " ".join(e.pop("context_parts"))[:900]
    return entries


def _first_int(pattern, text):
    m = re.search(pattern, text)
    return int(m.group(1).replace(",", "")) if m else None


def extract_profile_fields(text):
    age = _first_int(r"[（(](\d{2})[）)]", text) or _first_int(r"(\d{2})\s*歳", text)
    size = re.search(r"T\s*(\d{3})\D{0,4}B?\s*(\d{2,3})\s*[（(]([A-Z])[）)]\D{0,4}W?\s*(\d{2,3})\D{0,4}H?\s*(\d{2,3})", text)
    prices = [int(x.replace(",", "")) for x in re.findall(r"([\d,]{4,})\s*円", text)]
    sched = re.search(r"(\d{1,2}:\d{2})\s*[~〜～\-－]\s*(\d{1,2}:\d{2})", text)
    return {
        "age": age,
        "height_cm": int(size.group(1)) if size else _first_int(r"T\s*(\d{3})", text),
        "bust_cm": int(size.group(2)) if size else None,
        "cup": size.group(3) if size else None,
        "waist_cm": int(size.group(4)) if size else None,
        "hip_cm": int(size.group(5)) if size else None,
        "min_price_yen": min(prices) if prices else None,
        "review_count": _first_int(r"口コミ\D{0,6}?(\d+)\s*件", text),
        "schedule_text": f"{sched.group(1)}-{sched.group(2)}" if sched else None,
        "boosted": True if re.search(r"姫デコ|ブースト", text) else None,
    }


def _clean_name(anchor, context):
    for cand in (anchor, context):
        if not cand:
            continue
        m = re.search(r"「([^」]{1,30})」", cand)
        if m:
            return m.group(1).strip()
        name = re.split(r"[（(]\d{2}[）)]|\d{2}\s*歳|T\s*\d{3}|\d{1,2}:\d{2}|口コミ|円", cand)[0]
        name = re.sub(r"\s+", " ", name).strip(" ・|/-")
        if name and len(name) <= 40:
            return name
    return None


def extract_casts(page):
    raw = _context_entries(page, lambda h: _GIRL_RE.match(urllib.parse.urlparse(h).path))
    out, seen = [], {}
    for e in raw:
        info = parse_girl_url(e["href"])
        entry = {"name": _clean_name(e["anchor_text"], e["context"]), **info,
                 **extract_profile_fields(e["context"]), "context": e["context"]}
        # girl-list cards carry the shop name: "基本料金： --- {shop} ソープ/吉原"
        sm = re.search(r"基本料金：\s*\S+\s+(.+?)\s+\S+/\S+\s*(?:ネット予約|$)", e["context"])
        entry["shop_name"] = sm.group(1).strip() if sm else None
        prev = seen.get(info["girl_id"])
        if prev is None:
            seen[info["girl_id"]] = len(out)
            entry["site_order"] = len(out) + 1
            out.append(entry)
        elif len(e["context"]) > len(out[prev]["context"]):
            entry["site_order"] = out[prev]["site_order"]
            out[prev] = entry
    return out


def extract_shops(page):
    def is_shop(h):
        m = _SHOP_RE.match(urllib.parse.urlparse(h).path)
        return bool(m) and m.group(4) not in SHOP_SUBPAGES and not m.group(4).startswith("girlid-")
    raw = _context_entries(page, is_shop)
    out, seen = [], {}
    for e in raw:
        info = parse_shop_url(e["href"])
        entry = {"name": _clean_name(e["anchor_text"], e["context"]), **info,
                 **extract_profile_fields(e["context"]), "context": e["context"]}
        prev = seen.get(info["shop_url"])
        if prev is None:
            seen[info["shop_url"]] = len(out)
            entry["site_order"] = len(out) + 1
            out.append(entry)
        elif len(e["context"]) > len(out[prev]["context"]):
            entry["site_order"] = out[prev]["site_order"]
            out[prev] = entry
    return out


# ---------- filtering / sorting ----------

def apply_cast_filters(casts, args):
    applied = {}
    preset = args.get("preset")
    age_max = args.get("age_max")
    if preset == "young_only":
        age_max = 29 if age_max is None else age_max
        applied["preset"] = "young_only (mature keywords excluded; age_max default 29, configurable)"
    if age_max is not None:
        applied["age_max"] = age_max
        casts = [c for c in casts if c.get("age") is None or c["age"] <= age_max]
    if preset == "young_only":
        casts = [c for c in casts if not any(k in (c.get("context") or "") for k in MATURE_KEYWORDS)]
    if args.get("age_min") is not None:
        casts = [c for c in casts if c.get("age") is None or c["age"] >= args["age_min"]]
    if args.get("keyword"):
        kw = args["keyword"]
        casts = [c for c in casts if kw in (c.get("context") or "") or kw in (c.get("name") or "")]
    if args.get("cup"):
        casts = [c for c in casts if c.get("cup") == args["cup"]]
    if args.get("height_min") is not None:
        casts = [c for c in casts if c.get("height_cm") and c["height_cm"] >= args["height_min"]]
    if args.get("height_max") is not None:
        casts = [c for c in casts if c.get("height_cm") and c["height_cm"] <= args["height_max"]]
    return casts, applied


def sort_entries(entries, sort):
    if not sort or sort == "site":
        return entries
    key = {"age_asc": ("age", False), "age_desc": ("age", True),
           "price_asc": ("min_price_yen", False), "reviews_desc": ("review_count", True)}.get(sort)
    if not key:
        raise ValueError(f"unknown sort: {sort}")
    field, desc = key
    known = [e for e in entries if e.get(field) is not None]
    unknown = [e for e in entries if e.get(field) is None]
    known.sort(key=lambda e: e[field], reverse=desc)
    return known + unknown


def _limit(entries, args, default=30):
    n = int(args.get("limit") or default)
    return entries[:max(1, min(n, 100))]


# ---------- availability (calendar get_result) ----------

def extract_get_result(html_text):
    # Real calendar pages (verified 2026-12-20) use a single-quoted JSON string:
    #   var get_result = '{"commu_acp_status":[...]}'
    m = re.search(r"get_result\s*=\s*'((?:\\.|[^'\\])*)'", html_text, re.S)
    if m:
        return json.loads(m.group(1).replace("\\'", "'"))
    m = re.search(r"get_result\s*=\s*\"((?:\\.|[^\"\\])*)\"", html_text, re.S)
    if m:
        inner = json.loads('"' + m.group(1) + '"')
        return json.loads(inner) if isinstance(inner, str) else inner
    m = re.search(r"get_result\s*=\s*(\{.*?\})\s*;", html_text, re.S)
    if m:
        return json.loads(m.group(1))
    return None


_STATUS_MAP = [("ネット予約可", "net_reservable"), ("予約可", "net_reservable"),
               ("TEL", "phone_only"), ("電話", "phone_only"),
               ("待", "sold_out"), ("RESGIRL", "sold_out"),
               ("NOTGIRL", "unavailable"), ("HID", "unavailable"),
               ("完売", "sold_out"), ("満員", "sold_out"),
               ("◎", "net_reservable"), ("○", "net_reservable"), ("◯", "net_reservable"),
               ("△", "limited"), ("×", "sold_out"), ("✕", "sold_out"), ("✖", "sold_out"),
               ("-", "unavailable"), ("－", "unavailable"), ("\u2010", "unavailable")]


def _status_of(value):
    s = str(value)
    for needle, status in _STATUS_MAP:
        if needle in s:
            return status
    return "unknown"


_DATE_RE = re.compile(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})")
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def normalize_slots(data):
    """Best-effort normalization of unknown get_result shapes. Raw data is also returned."""
    slots = []

    def add(date, time_s, mark):
        slots.append({"date": date, "time": time_s, "mark": str(mark), "status": _status_of(mark)})

    def walk(node, date_ctx=None):
        if isinstance(node, dict):
            keys = {str(k).lower(): k for k in node}
            date = date_ctx
            for dk in ("date", "day", "ymd", "target_date"):
                if dk in keys and _DATE_RE.search(str(node[keys[dk]])):
                    y, mo, d = _DATE_RE.search(str(node[keys[dk]])).groups()
                    date = f"{y}-{int(mo):02d}-{int(d):02d}"
            time_v = next((node[keys[k]] for k in ("time", "start", "start_time", "hour") if k in keys), None)
            mark_v = next((node[keys[k]] for k in ("acp_status_mark", "mark", "status", "state", "available", "symbol") if k in keys), None)
            if date and time_v is not None and mark_v is not None:
                tv = str(time_v).strip()
                hm = re.match(r"^(\d{1,2})(\d{2})$", tv)  # real shape: "0800"
                if hm:
                    tv = f"{int(hm.group(1)):02d}:{hm.group(2)}"
                if _TIME_RE.match(tv):
                    add(date, tv, mark_v)
                    return
            for k, v in node.items():
                ks = str(k)
                dm = _DATE_RE.search(ks)
                if dm:
                    y, mo, d = dm.groups()
                    walk(v, f"{y}-{int(mo):02d}-{int(d):02d}")
                elif date and _TIME_RE.match(ks.strip()) and not isinstance(v, (dict, list)):
                    add(date, ks.strip(), v)
                else:
                    walk(v, date)
        elif isinstance(node, list):
            for v in node:
                walk(v, date_ctx)

    walk(data)
    slots.sort(key=lambda s: (s["date"], s["time"]))
    return slots


# ---------- area girl search (girl-list) ----------
# Verified live 2026-12-20: /{pref}/{area1}/{area2}/girl-list/ lists casts across
# all shops in the area, 100 per page, page N at girl-list/{N}/. A single typ
# segment narrows server-side (combining typ segments returns nothing):
#   typ503 ロリ系, typ501 カワイイ系, typ502 キレイ系, typ09 小柄, typ07 スレンダー,
#   typ06 巨乳, typ101 18-19歳, typ102 20-24歳, typ103 25-29歳,
#   typ201 <=149cm, typ202 150-154cm, typ203 155-159cm, typ301-309 cup A-I+.
KEYWORD_TYP = {"ロリ": "typ503", "カワイイ": "typ501", "可愛い": "typ501",
               "キレイ": "typ502", "綺麗": "typ502", "小柄": "typ09",
               "スレンダー": "typ07", "巨乳": "typ06"}

# Business-type (genre) segments, verified live 2026-12-21 from area-page
# shop-list links (biz6=デリヘル etc). In girl-list URLs the biz segment
# comes BEFORE typ: girl-list/biz6/typ503/ works, typ503/biz6/ returns 0.
GENRE_BIZ = {"デリヘル": "biz6", "ソープ": "biz4", "ホテヘル": "biz5",
             "ヘルス": "biz1", "エステ": "biz7"}


def _genre_biz(args):
    genre = args.get("genre")
    if not genre:
        return None
    if genre in GENRE_BIZ:
        return GENRE_BIZ[genre]
    if re.fullmatch(r"biz\d+", genre):
        return genre
    raise ValueError(f"unknown genre: {genre}; choose from {sorted(GENRE_BIZ)} or bizN")


def _girl_list_typ(args):
    """Pick at most one server-side typ segment; rest is post-filtered."""
    kw = args.get("keyword") or ""
    for word, typ in KEYWORD_TYP.items():
        if word in kw:
            return typ, word
    amin, amax = args.get("age_min"), args.get("age_max")
    if amax is not None and amax <= 19:
        return "typ101", None
    if amin is not None and amin >= 20 and amax is not None and amax <= 24:
        return "typ102", None
    if amin is not None and amin >= 25 and amax is not None and amax <= 29:
        return "typ103", None
    hmin, hmax = args.get("height_min"), args.get("height_max")
    if hmax is not None and hmax <= 149:
        return "typ201", None
    if hmin is not None and hmin >= 150 and hmax is not None and hmax <= 154:
        return "typ202", None
    if args.get("cup") and len(args["cup"]) == 1 and "A" <= args["cup"] <= "I":
        return f"typ30{ord(args['cup']) - 64}", None
    return None, None


# Server-side sort segments, verified live 2026-12-20 from the girl-list sort
# dropdown: 更新順 is the default (no segment); マイガール順 (mygirl01),
# アクセス数順 (access01) and おすすめ順 (service01) are members-only
# (triggerLoginModal, 会員限定) and require optional login (see HttpFetcher).
# デイリーランキング (ranking_daily01) is a public link but only covers the
# daily-ranking subset (87 casts in Yoshiwara when checked), not all casts.
SITE_SORT_SEGMENTS = {"updated": None, "ranking_daily": "ranking_daily01",
                      "entrydate": "entrydate01",
                      "bust_desc": "bust02", "bust_asc": "bust01",
                      "height_desc": "height02", "height_asc": "height01",
                      "age_desc": "age02", "age_asc": "age01"}
MEMBERS_ONLY_SITE_SORTS = {"mygirl": "マイガール順", "access": "アクセス数順",
                           "service": "おすすめ順"}
MEMBERS_SORT_SEGMENTS = {"mygirl": "mygirl01", "access": "access01",
                         "service": "service01"}


def _site_sort_segment(args):
    site_sort = args.get("site_sort")
    if not site_sort:
        return None
    if site_sort in MEMBERS_ONLY_SITE_SORTS:
        return MEMBERS_SORT_SEGMENTS[site_sort]
    if site_sort not in SITE_SORT_SEGMENTS:
        raise ValueError(f"unknown site_sort: {site_sort}; choose from "
                         f"{sorted(SITE_SORT_SEGMENTS) + sorted(MEMBERS_ONLY_SITE_SORTS)}")
    return SITE_SORT_SEGMENTS[site_sort]


def girl_list_url(pref, a1, a2, typ=None, page=1, sort_segment=None, biz=None):
    url = f"https://www.cityheaven.net/{pref}/{a1}/{a2}/girl-list/"
    if biz:
        url += biz + "/"
    if typ:
        url += typ + "/"
    if sort_segment:
        url += sort_segment + "/"
    if page and page > 1:
        url += f"{page}/"
    return url


# ---------- client / tools ----------


def _calendar_vars(html_text):
    """Vars the calendar page embeds (verified live 2026-12-21).

    net_reservation_display_days is shop-dependent (e.g. 26 for
    アイドル研究生, 14 for DOLCE): the initial get_result covers only
    week 1 (7 days); later weeks load via POST /calendar/changeWeek
    {shop_id, week_no, girl_id} (calendar.js loadWeekData).
    """
    out = {}
    for name in ("base_date", "get_start_date", "get_shop_id", "get_girl_id",
                 "net_reservation_display_days", "advance_reservation_days",
                 "get_week_no"):
        m = re.search(rf'{name}\s*=\s*"([^"]*)"', html_text)
        if m:
            out[name] = m.group(1)
    return out


class CityHeavenClient:
    def __init__(self, fetch=None, cache=None):
        self.fetch = fetch or HttpFetcher(
            min_interval=float(os.environ.get("CITYHEAVEN_MIN_INTERVAL", "2")),
            cache_ttl=float(os.environ.get("CITYHEAVEN_CACHE_TTL", "300")))
        self.cache = cache if cache is not None else ResultCache()

    def _page(self, url):
        return parse_page(self.fetch(_check_url(url)), url)

    # tools -------------------------------------------------------------
    def parse_girl_url(self, args):
        return parse_girl_url(args["url"])

    def list_cache(self, args):
        """Browse persisted results (metadata only, no live fetch)."""
        limit = max(1, min(int(args.get("limit") or 50), 200))
        entries, total = self.cache.list(limit=limit, tool=args.get("tool"))
        return {"cache_enabled": self.cache.enabled, "count": len(entries),
                "total": total, "entries": entries}

    def get_cache(self, args):
        """One persisted result by id from list_cache (no live fetch)."""
        return self.cache.get(args.get("id"))

    def get_cast(self, args):
        info = parse_girl_url(args["url"])
        page = self._page(info["girl_url"])
        fields = extract_profile_fields(page["text"])
        name = _clean_name("", page["title"]) or _clean_name("", page["meta_description"])
        schedules = sorted(set(re.findall(r"\d{1,2}/\d{1,2}\D{0,8}?\d{1,2}:\d{2}\s*[~〜～\-－]\s*\d{1,2}:\d{2}",
                                           page["text"])))[:14]
        return {**info, "name": name, "title": page["title"],
                "meta_description": page["meta_description"], **fields,
                "schedule_texts": schedules}

    def get_shop(self, args):
        info = parse_shop_url(args["url"])
        page = self._page(info["shop_url"])
        courses = [{"minutes": int(m), "price_yen": int(p.replace(",", ""))}
                   for m, p in re.findall(r"(\d{2,3})\s*分\D{0,12}?([\d,]{4,})\s*円", page["text"])]
        seen, uniq = set(), []
        for c in courses:
            if (c["minutes"], c["price_yen"]) not in seen:
                seen.add((c["minutes"], c["price_yen"])); uniq.append(c)
        return {**info, "name": _clean_name("", page["title"]), "title": page["title"],
                "meta_description": page["meta_description"],
                **extract_profile_fields(page["text"]),
                "courses_found": uniq[:20], "cast_links_on_page": len(extract_casts(page))}

    def search_shops(self, args):
        pref, a1, a2 = resolve_area(args)
        url = area_url(pref, a1, a2)
        shops = extract_shops(self._page(url))
        # keep only shops in the requested area
        shops = [s for s in shops if (s["pref"], s["area1"], s["area2"]) == (pref, a1, a2)]
        if args.get("keyword"):
            kw = args["keyword"]
            shops = [s for s in shops if kw in (s.get("context") or "") or kw in (s.get("name") or "")]
        if args.get("genre"):
            shops = [s for s in shops if args["genre"] in (s.get("context") or "")]
        if args.get("price_max") is not None:
            shops = [s for s in shops if s.get("min_price_yen") is None
                     or s["min_price_yen"] <= args["price_max"]]
        if args.get("preset") == "young_only":
            shops = [s for s in shops if not any(k in (s.get("context") or "") for k in MATURE_KEYWORDS)]
        shops = sort_entries(shops, args.get("sort"))
        return {"source_url": url, "route": "area listing page shop links (post-filtered)",
                "count": len(shops), "shops": _limit(shops, args),
                "note": "site_order is the site's order (paid placement may distort it); "
                        "boosted is only set when 姫デコ/ブースト text is detectable"}

    def list_shop_casts(self, args):
        info = parse_shop_url(args["url"])
        url = info["attend_url"] if args.get("attend_only") else info["girllist_url"]
        casts = extract_casts(self._page(url))
        casts, applied = apply_cast_filters(casts, args)
        casts = sort_entries(casts, args.get("sort"))
        return {"source_url": url, "shop": info, "filters_applied": applied,
                "count": len(casts), "casts": _limit(casts, args, default=50)}

    def search_casts(self, args):
        if args.get("shop_url"):
            result = self.list_shop_casts({**args, "url": args["shop_url"]})
            result["route"] = "shop girllist page"
            return result
        pref, a1, a2 = resolve_area(args)
        typ, consumed_kw = _girl_list_typ(args)
        biz = _genre_biz(args)
        sort_segment = _site_sort_segment(args)
        if args.get("site_sort") in MEMBERS_ONLY_SITE_SORTS:
            ensure = getattr(self.fetch, "ensure_login", None)
            if ensure is None:
                raise AuthError(
                    f"site_sort={args['site_sort']} is members-only and this "
                    "fetcher has no login support; set CITYHEAVEN_EMAIL / "
                    "CITYHEAVEN_PASSWORD in the server environment.")
            ensure(pref)  # raises AuthError with setup instructions if unset
        max_pages = max(1, min(int(args.get("max_pages") or 3), 5))
        casts, seen, pages_fetched = [], set(), 0
        for page_no in range(1, max_pages + 1):
            url = girl_list_url(pref, a1, a2, typ, page_no, sort_segment, biz)
            page_casts = extract_casts(self._page(url))
            pages_fetched += 1
            new = 0
            for c in page_casts:
                if c["girl_id"] not in seen and (c["pref"], c["area1"], c["area2"]) == (pref, a1, a2):
                    seen.add(c["girl_id"]); c["site_order"] = len(casts) + 1
                    casts.append(c); new += 1
            if new == 0 or len(page_casts) < 50:
                break
        filter_args = dict(args)
        if consumed_kw and filter_args.get("keyword") in (consumed_kw, consumed_kw + "系"):
            filter_args.pop("keyword", None)  # already applied server-side via typ
        casts, applied = apply_cast_filters(casts, filter_args)
        if typ:
            applied["girl_list_typ"] = typ
        if biz:
            applied["genre"] = args.get("genre")
            applied["girl_list_biz"] = biz
        if args.get("site_sort"):
            applied["site_sort"] = args["site_sort"]
        casts = sort_entries(casts, args.get("sort"))
        return {"source_url": girl_list_url(pref, a1, a2, typ, sort_segment=sort_segment, biz=biz),
                "route": f"area girl-list (女の子検索) across all shops, "
                         f"{pages_fetched} page(s) fetched (max_pages={max_pages})",
                "filters_applied": applied, "pages_fetched": pages_fetched,
                "count": len(casts), "casts": _limit(casts, args),
                "note": "count covers fetched pages only; raise max_pages (<=5) for more. "
                        "site order may be distorted by paid boost placement"}

    def get_availability(self, args):
        info = parse_girl_url(args["url"])
        html_text = self.fetch(info["calendar_url"])
        data = extract_get_result(html_text)
        if data is None:
            return {**info, "slots": [], "open_slots": [],
                    "error": "get_result JS variable not found; page shape may have changed"}
        slots = normalize_slots(data)
        cvars = _calendar_vars(html_text)
        weeks_fetched = [1]
        week_error = None
        daily = None
        # Initial get_result is week 1 only. If a requested date lies in a
        # later week within the shop's display window, load that week via
        # the same changeWeek POST the page's week selector uses.
        target = args.get("date")
        if target and slots and target > max(s["date"] for s in slots):
            week_slots = self._calendar_week(info, cvars, target)
            if week_slots is not None and week_slots[1] is not None:
                weeks_fetched.append(week_slots[0])
                slots = sorted(slots + week_slots[1],
                               key=lambda s: (s["date"], s["time"]))
                daily = week_slots[3]
            elif week_slots is not None:
                week_error = week_slots[2]
        if target:
            slots = [s for s in slots if s["date"] == target]
        raw = json.dumps(data, ensure_ascii=False)
        return {**info, "slots": slots,
                "open_slots": [s for s in slots if s["status"] in ("net_reservable", "limited")],
                "calendar_vars": cvars, "weeks_fetched": weeks_fetched,
                **({"week_error": week_error} if week_error else {}),
                **({"daily": daily} if daily else {}),
                "raw_top_level_keys": list(data.keys())[:30] if isinstance(data, dict) else type(data).__name__,
                "raw_get_result": raw if len(raw) <= 20000 else raw[:20000] + "...(truncated)"}

    def _calendar_week(self, info, cvars, target):
        """Fetch one later calendar week; return (week_no, slots) or None."""
        post = getattr(self.fetch, "post_json", None)
        base = cvars.get("base_date") or cvars.get("get_start_date")
        shop_id = cvars.get("get_shop_id")
        if post is None or not base or not shop_id:
            return None
        try:
            base_d = datetime.date.fromisoformat(base)
            target_d = datetime.date.fromisoformat(target)
            display_days = int(cvars.get("net_reservation_display_days") or 7)
        except ValueError:
            return None
        offset = (target_d - base_d).days
        if offset < 7 or offset >= display_days:
            return None
        week_no = offset // 7 + 1
        # changeWeek appears to need the member session (anonymous POSTs
        # returned a dummy error live 2026-12-21); log in if we can.
        ensure = getattr(self.fetch, "ensure_login", None)
        if ensure is not None and getattr(self.fetch, "has_credentials", False):
            try:
                ensure(info["pref"])
            except AuthError:
                pass  # fall through; anonymous attempt may still work
        try:
            ret = post("https://yoyaku.cityheaven.net/calendar/changeWeek",
                       {"shop_id": shop_id, "week_no": str(week_no),
                        "girl_id": info["girl_id"]},
                       referer=info["calendar_url"])
        except (BlockedError, FetchError):
            raise
        if not isinstance(ret, dict) or not ret.get("commu_acp_status"):
            # Weekly detail beyond week 1 errors server-side for some shops
            # (verified アイドル研究生 2026-12-21: changeWeek week 2 ->
            # dummy error, /2/ page -> error page), while the monthly
            # price calendar still marks the day bookable. Fall back to
            # that day-level signal.
            daily = self._monthly_daily_price(info, target)
            if daily is not None:
                return week_no, [], None, daily
            msg = ""
            if isinstance(ret, dict):
                msgs = ret.get("messages") or {}
                msg = "; ".join(str(v) for v in msgs.values()) if isinstance(msgs, dict) else ""
            return week_no, None, f"changeWeek week {week_no}: {msg or 'no commu_acp_status'}", None
        return week_no, normalize_slots(ret), None, None

    def _monthly_daily_price(self, info, target):
        """Day-level bookability from monthly price calendar API.

        POST /castmonthlypricecalendar/dailymincastprices
        {girl_id, media_type: "HEAVEN", check_availability_year/month}
        -> min_daily_cast_price {YYYYMMDD: price | CANT_RESERVE |
        OUT_OF_PERIOD}. Numeric price = bookable that day (verified
        live 2026-12-21; page const media_type is NO_LOGIN_SESSION but
        the API rejects it, HEAVEN works).
        Returns {"date", "min_price_yen", "bookable"} or None.
        """
        post = getattr(self.fetch, "post_json", None)
        if post is None:
            return None
        try:
            d = datetime.date.fromisoformat(target)
        except ValueError:
            return None
        page = (f"https://yoyaku.cityheaven.net/castmonthlypricecalendar/"
                f"{info['pref']}/{info['area1']}/{info['area2']}/"
                f"{info['shop']}/{info['girl_id']}/")
        try:
            self.fetch(page)  # establish calendar session cookies
            ret = post("https://yoyaku.cityheaven.net/castmonthlypricecalendar/dailymincastprices",
                       {"girl_id": info["girl_id"], "media_type": "HEAVEN",
                        "check_availability_year": d.year,
                        "check_availability_month": d.month},
                       referer=page)
        except (BlockedError, FetchError):
            raise
        if not isinstance(ret, dict) or ret.get("status") != "OK":
            return None
        value = (ret.get("min_daily_cast_price") or {}).get(
            d.strftime("%Y%m%d"))
        if value is None:
            return None
        if isinstance(value, (int, float)) or str(value).isdigit():
            return {"date": target, "min_price_yen": int(value),
                    "bookable": True}
        return {"date": target, "min_price_yen": None,
                "bookable": False, "monthly_status": str(value)}

    def find_available_casts(self, args):
        max_checks = max(1, min(int(args.get("max_checks") or 10), 10))
        search_args = {k: v for k, v in args.items()
                       if k not in ("date", "time_from", "time_to", "max_checks",
                                    "only_available")}
        found = self.search_casts(search_args)
        candidates = found["casts"][:max_checks]
        results = []
        for c in candidates:
            try:
                av = self.get_availability({"url": c["girl_url"], "date": args.get("date")})
            except (BlockedError, FetchError) as e:
                results.append({**c, "availability_error": str(e)})
                if isinstance(e, BlockedError):
                    break
                continue
            open_slots = av.get("open_slots") or []
            if args.get("time_from"):
                open_slots = [s for s in open_slots if s["time"] >= args["time_from"]]
            if args.get("time_to"):
                open_slots = [s for s in open_slots if s["time"] <= args["time_to"]]
            daily = av.get("daily") or {}
            results.append({**c, "open_slots": open_slots,
                            "slots_normalized": len(av.get("slots") or []),
                            **({"daily": daily} if daily else {}),
                            **({"availability_error": av["error"]} if av.get("error") else {})})
        def _bookable(r):
            return bool(r.get("open_slots")) or bool((r.get("daily") or {}).get("bookable"))
        results.sort(key=lambda r: (0 if _bookable(r) else 1, r.get("site_order", 999)))
        available = [r for r in results if _bookable(r)]
        only_available = bool(args.get("only_available"))
        return {"route": found["route"], "filters_applied": found.get("filters_applied"),
                "candidates_checked": len(results), "max_checks": max_checks,
                "available_count": len(available),
                "only_available": only_available,
                "date": args.get("date"),
                "results": available if only_available else results,
                "note": "availability checked only for top candidates after search/filter; "
                        "slots_normalized=0 means the date is not visible on the calendar yet "
                        "(unknown, not fully booked); slots_normalized>0 with no open_slots "
                        "means no net-reservable slots in the requested window"}


_AREA_PROPS = {"area": {"type": "string", "description": "Area name; only 吉原/yoshiwara built in"},
               "pref": {"type": "string"}, "area1": {"type": "string"}, "area2": {"type": "string"},
               "area_url": {"type": "string"}}
_CAST_FILTER_PROPS = {"preset": {"type": "string", "enum": ["young_only"],
                                 "description": "Exclude mature keywords; age_max defaults to 29"},
                      "age_min": {"type": "integer"}, "age_max": {"type": "integer"},
                      "keyword": {"type": "string"}, "cup": {"type": "string"},
                      "height_min": {"type": "integer"}, "height_max": {"type": "integer"},
                      "sort": {"type": "string", "enum": ["site", "age_asc", "age_desc", "price_asc", "reviews_desc"]},
                      "limit": {"type": "integer"}}


def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required),
            "additionalProperties": False}


_SITE_SORT_PROP = {"type": "string",
                   "enum": ["updated", "ranking_daily", "entrydate", "bust_desc",
                            "bust_asc", "height_desc", "height_asc", "age_desc",
                            "age_asc", "mygirl", "access", "service"],
                   "description": "server-side girl-list order; mygirl/access/service "
                                  "are members-only and need optional login via "
                                  "CITYHEAVEN_EMAIL/CITYHEAVEN_PASSWORD server env; "
                                  "ranking_daily covers only the daily-ranking subset"}

TOOLS = [
    {"name": "parse_girl_url", "description": "Parse a cast URL into ids and shop/calendar URLs (no network).",
     "inputSchema": _schema({"url": {"type": "string"}}, ["url"])},
    {"name": "search_shops", "description": "Search shops on an area listing page, post-filtered by keyword/genre/price.",
     "inputSchema": _schema({**_AREA_PROPS, "keyword": {"type": "string"}, "genre": {"type": "string"},
                             "price_max": {"type": "integer"}, "preset": {"type": "string", "enum": ["young_only"]},
                             "sort": _CAST_FILTER_PROPS["sort"], "limit": {"type": "integer"}})},
    {"name": "get_shop", "description": "Shop page summary: title, prices/courses found, cast link count.",
     "inputSchema": _schema({"url": {"type": "string"}}, ["url"])},
    {"name": "search_casts",
     "description": "Search casts across all shops in an area via girl-list (女の子検索), "
                    "or one shop via shop_url. Keyword ロリ maps to server-side typ503.",
     "inputSchema": _schema({**_AREA_PROPS, **_CAST_FILTER_PROPS, "shop_url": {"type": "string"},
                             "genre": {"type": "string",
                                       "description": "business type: デリヘル/ソープ/ホテヘル/ヘルス/エステ or bizN"},
                             "site_sort": _SITE_SORT_PROP,
                             "max_pages": {"type": "integer",
                                           "description": "girl-list pages to fetch, 1-5, default 3 (100 casts/page)"}})},
    {"name": "list_shop_casts", "description": "List casts of one shop (girllist, or attend with attend_only).",
     "inputSchema": _schema({**_CAST_FILTER_PROPS, "url": {"type": "string"},
                             "attend_only": {"type": "boolean"}}, ["url"])},
    {"name": "get_cast", "description": "Cast page summary: name/age/size/schedule texts/review count.",
     "inputSchema": _schema({"url": {"type": "string"}}, ["url"])},
    {"name": "get_availability", "description": "Reservation calendar slots from get_result JS variable; raw included.",
     "inputSchema": _schema({"url": {"type": "string"}, "date": {"type": "string", "description": "YYYY-MM-DD"}}, ["url"])},
    {"name": "find_available_casts",
     "description": "Composite: search/filter casts first, then availability-check top max_checks (<=10).",
     "inputSchema": _schema({**_AREA_PROPS, **_CAST_FILTER_PROPS, "shop_url": {"type": "string"},
                             "genre": {"type": "string",
                                       "description": "business type: デリヘル/ソープ/ホテヘル/ヘルス/エステ or bizN"},
                             "site_sort": _SITE_SORT_PROP,
                             "max_pages": {"type": "integer"}, "date": {"type": "string"},
                             "time_from": {"type": "string", "description": "HH:MM"},
                             "time_to": {"type": "string"}, "max_checks": {"type": "integer"},
                             "only_available": {"type": "boolean",
                                                "description": "return only casts with open slots on date/time window"}})},
    {"name": "list_cache",
     "description": "List persisted tool results from the on-disk result cache "
                    "(metadata only: id/tool/args/title/summary/created_at/"
                    "age_seconds/stale), newest first. No live fetch.",
     "inputSchema": _schema({"limit": {"type": "integer",
                                       "description": "max entries, 1-200, default 50"},
                             "tool": {"type": "string",
                                      "description": "only entries for this tool name"}})},
    {"name": "get_cache",
     "description": "Get one persisted tool result by id from list_cache, with "
                    "age_seconds and stale flag. No live fetch.",
     "inputSchema": _schema({"id": {"type": "string"}}, ["id"])},
]


def call_tool(client, name, args):
    args = args or {}
    fn = getattr(client, name, None)
    if name not in {t["name"] for t in TOOLS} or fn is None:
        raise ValueError(f"unknown tool: {name}")
    result = fn(args)
    # Persist successful results for list_cache/get_cache browsing.
    # Best-effort: a cache write failure must never break the tool,
    # and error results are not cached.
    if name in CACHEABLE_TOOLS and isinstance(result, dict) \
            and not result.get("error"):
        try:
            client.cache.put(name, args, result)
        except Exception:
            pass
    return result
