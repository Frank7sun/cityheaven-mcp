# Setting up cityheaven-mcp for Muse

A runbook for giving Muse (Claude Code, Claude Desktop, or any other MCP
client) access to CityHeaven shop/cast search and reservation-calendar
availability through this server.

> Unofficial tool, not affiliated with CityHeaven. Read-only: no
> automatic booking; login is optional (members-only sorts only). Respect the site's terms of use and keep
> use personal and low-frequency (the server enforces at least 2 seconds
> between live requests).

## 1. Pick an architecture

| | A. Local stdio | B. Home-hosted HTTP + tunnel |
| --- | --- | --- |
| Where fetching runs | Same machine as Muse | A home machine that stays on |
| How Muse connects | Spawns `bin/cityheaven_mcp.py` over stdio | HTTPS POST to `/mcp` with a Bearer token |
| Auth | None (local process) | `CITYHEAVEN_MCP_TOKEN` (32+ chars) |
| Best for | Claude Code / Claude Desktop on your own computer | A hosted/remote Muse that cannot fetch `cityheaven.net` directly |

Option B exists because some hosted agent environments block the
`cityheaven.net` domain or cannot reach it at all. In that case, run the
fetching on a home machine and let the remote Muse call it over HTTPS.
Do not try to route around a domain block from inside the blocked
environment; move the fetching to a machine you control instead.

## 2. Prerequisites

- Python 3.10+ (standard library only, nothing to `pip install`)
- This repository:

  ```sh
  git clone https://github.com/Frank7sun/cityheaven-mcp.git
  cd cityheaven-mcp
  python3 -m unittest discover -s tests   # sanity check, 16 tests
  ```

## 3. Option A: local stdio

### Claude Code

```sh
claude mcp add cityheaven -- python3 /absolute/path/to/cityheaven-mcp/bin/cityheaven_mcp.py
claude mcp list   # cityheaven should show as connected
```

Add `--scope user` to make it available in every project instead of only
the current one.

### Claude Desktop

Merge this into `claude_desktop_config.json` (Settings → Developer → Edit
Config), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "cityheaven": {
      "command": "python3",
      "args": ["/absolute/path/to/cityheaven-mcp/bin/cityheaven_mcp.py"]
    }
  }
}
```

On Windows, use the full path to `python.exe` and backslash-escaped paths
in `args`. Verify by asking Muse to list its tools: you should see the 10
tools from the [tool reference](#6-tool-reference) below.

## 4. Option B: home-hosted HTTP + tunnel

### 4.1 Generate a token and start the server

Generate the token on the home machine and keep it out of chat, git, and
shell history files:

```sh
mkdir -p ~/.config/cityheaven-mcp
printf 'CITYHEAVEN_MCP_TOKEN=%s\n' "$(openssl rand -hex 32)" \
  > ~/.config/cityheaven-mcp/env
chmod 600 ~/.config/cityheaven-mcp/env
```

Run it in the foreground first to check it starts:

```sh
set -a; . ~/.config/cityheaven-mcp/env; set +a
python3 bin/cityheaven_http_mcp.py            # 127.0.0.1:8765
# --host/--port flags, or CITYHEAVEN_MCP_HOST / CITYHEAVEN_MCP_PORT
```

The server refuses to start without a token of at least 32 characters,
binds to `127.0.0.1` by default, and never logs the token or tool
arguments. Keep it on localhost and expose it through a tunnel; do not
bind a public interface.

For a resident service, use the bundled examples:

- Linux: `deploy/linux/cityheaven-mcp.service` (systemd user unit) +
  `deploy/linux/cityheaven-mcp.env.example` — install steps are in the
  unit's header comment.
- Windows: `deploy/windows/install-scheduled-task.ps1` registers a logon
  scheduled task (no admin needed) and generates a token file at
  `%USERPROFILE%\.cityheaven-mcp-token` if one does not exist.

### 4.2 Expose it with Cloudflare Tunnel

Point a hostname at the local server, e.g. with
`deploy/cloudflared.example.yml`:

```yaml
ingress:
  - hostname: cityheaven-mcp.example.com
    service: http://127.0.0.1:8765
  - service: http_status:404
```

```sh
cloudflared tunnel route dns <tunnel-name> cityheaven-mcp.example.com
```

Two zone-configuration notes:

- **Do not put Cloudflare Access (or any login wall) in front of `/mcp`.**
  The Bearer token is the authentication; an MCP client cannot pass an
  interactive login.
- If your zone challenges overseas or API-like traffic (WAF custom rules,
  bot checks), exempt exactly this hostname's `/mcp` path. A challenge
  page returned instead of JSON is the tell-tale sign (see
  [Troubleshooting](#8-troubleshooting)).

Tailscale or any other tunnel/reverse proxy works the same way, as long
as Muse can POST to `https://<host>/mcp`.

### 4.3 Register the token with the client

Give the client the **raw token value only** — no `Bearer ` prefix; the
client adds that header itself. Store it in the client's secret store /
connector settings, never in a prompt or a committed config file.

For Claude Code, a remote HTTP server with a header looks like:

```sh
claude mcp add --transport http cityheaven https://cityheaven-mcp.example.com/mcp \
  --header "Authorization: Bearer <raw-token>"
```

(If your client has a secret-store flow, prefer that over a literal
header in shell history.)

### 4.4 Verify with curl

```sh
# 1. Health check (no auth; returns only status + build)
curl -s https://cityheaven-mcp.example.com/healthz
# {"status": "ok", "build": "CITYHEAVEN_MCP_BUILD=..."}

# 2. Unauthenticated call must be rejected
curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  https://cityheaven-mcp.example.com/mcp \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"ping"}'
# 401

# 3. Authenticated initialize + tools/list
curl -s -X POST https://cityheaven-mcp.example.com/mcp \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <raw-token>' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}'

curl -s -X POST https://cityheaven-mcp.example.com/mcp \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <raw-token>' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
```

Notes on the HTTP surface: `POST /mcp` only (`GET /mcp` returns 405, there
is no server-initiated SSE stream), notifications return `202` with an
empty body, and the server is stateless — no session id is issued.

## 5. First verification calls

Run these in order, through Muse or the CLI (`bin/cityheaven_cli.py
<tool> --args '<json>'`):

1. **Offline smoke test** — `parse_girl_url` makes no network request:

   ```json
   {"url": "https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/girlid-12345678/"}
   ```

   Expect `girl_id`, `shop_url`, and a `calendar_url` on
   `yoyaku.cityheaven.net`.

2. **One live search** — `list_shop_casts` with the young-only preset:

   ```json
   {"url": "https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/",
    "preset": "young_only", "sort": "age_asc"}
   ```

   Expect a `count`, a `filters_applied` echo, and cast entries with
   `name`, `age`, `girl_id`, and `site_order`. Use a real shop URL from
   the site in place of `sample-shop`.

3. **Availability** — `get_availability` for one cast URL (optionally
   with `"date": "YYYY-MM-DD"`). Expect normalized `slots` plus
   `open_slots`, each slot `{date, time, mark, status}` with status one
   of:

   | status | meaning |
   | --- | --- |
   | `net_reservable` | bookable online |
   | `limited` | few slots left |
   | `phone_only` | phone reservations only |
   | `sold_out` | full / waiting list |
   | `unavailable` | not attending / hidden |

   The initial calendar payload is week 1 (7 days) only, but how far
   ahead a shop publishes is shop-dependent
   (`net_reservation_display_days` in the page, e.g. 14 or 26). When
   you pass a later `date` inside that window, the server loads that
   week via the site's `changeWeek` endpoint; if weekly detail errors
   (observed for some shops), it falls back to the monthly price
   calendar and reports day-level `daily.bookable` /
   `daily.min_price_yen` instead of slot times. The raw calendar JSON is
   included in the result for diagnosis.

## 6. Tool reference

| Tool | Key arguments | Notes |
| --- | --- | --- |
| `parse_girl_url` | `url` (required) | Offline. IDs + shop/calendar URLs. |
| `search_shops` | `area` / `pref`+`area1`+`area2` / `area_url`, `keyword`, `genre`, `price_max`, `preset`, `sort`, `limit` | Only `yoshiwara` is built in as an area name. |
| `get_shop` | `url` (required) | Price/course candidates, cast link count. |
| `search_casts` | area args, `shop_url`, `site_sort`, `max_pages` (1–5, default 3), cast filters | Area girl-list (女の子検索) across all shops, 100 casts/page; keyword ロリ maps to server-side typ503. `count` covers fetched pages only. `site_sort: mygirl/access/service` are members-only and need optional login (below); `ranking_daily` covers only the daily-ranking subset. |
| `list_shop_casts` | `url` (required), `attend_only`, cast filters | One shop's cast list. |
| `get_cast` | `url` (required) | Age/size/schedule texts, review count. |
| `get_availability` | `url` (required), `date` | Normalized slots + raw calendar JSON. |
| `find_available_casts` (set `only_available: true` to return only casts with open slots) | area/shop args, cast filters, `date`, `time_from`, `time_to`, `max_checks` | Filters first, then availability-checks top candidates only. |
| `list_cache` | `limit` (1–200, default 50), `tool` | Persisted results, metadata only, newest first. No live fetch. |
| `get_cache` | `id` (required) | Full persisted result + `age_seconds` / `stale`. No live fetch. |

Cast filters shared by the search tools: `preset: "young_only"` (excludes
mature-category keywords, defaults `age_max` to 29), `age_min`, `age_max`,
`keyword`, `cup`, `height_min`, `height_max`,
`sort: site|age_asc|age_desc|price_asc|reviews_desc`, `limit`.
For areas other than Yoshiwara, pass `pref` / `area1` / `area2` codes from
a CityHeaven URL or a full `area_url`.

## 7. Operating rules for the agent

- **Rate limit is built in**: at least 2 seconds between live requests
  (`CITYHEAVEN_MIN_INTERVAL`, values below 2 are clamped to 2) and a
  300-second in-memory cache (`CITYHEAVEN_CACHE_TTL`). Do not work around
  either; batch your questions into fewer, wider calls instead.
- **Stop on 403/429.** The fetcher raises `BlockedError` and does not
  retry. Report it and stop — no retries, no User-Agent rotation, no
  other evasion.
- **`find_available_casts` checks at most 10 candidates** (hard cap), and
  only after search/filtering. Over a remote link keep `max_checks` at 5
  or less: each check is a live fetch at the 2-second interval, so large
  values run into client timeouts.
- **Read-only, always.** No reservation submission or other account actions. Optional login (below) only enables members-only sorts; session cookies stay in memory.
  If the user wants to book, hand them the cast/shop URL to book
  themselves.
- **Ordering caveat**: site order can be distorted by paid boost
  placement. Results preserve `site_order`; re-sort explicitly
  (`age_asc`, etc.) before recommending, and treat `boosted: null` as
  "unknown", not "not boosted".
- **Availability is a snapshot.** Slots change; re-check before the user
  acts on a specific time, and say when the data was fetched.
- This is an unofficial personal-use tool. If the site's terms prohibit
  automated collection, that risk belongs to the operator — keep volume
  low and do not redistribute scraped data.

## 8. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `401 {"error":"unauthorized"}` | Token mismatch, or the stored value includes a `Bearer ` prefix | Register the raw token only; confirm the server env file and the client hold the same value |
| Server exits immediately | `CITYHEAVEN_MCP_TOKEN` unset or shorter than 32 chars | Generate one with `openssl rand -hex 32` (see 4.1) |
| HTML challenge page instead of JSON | Cloudflare WAF/bot rule challenging the client | Exempt `<host>/mcp` from the challenge rule; confirm no Access login wall is in front |
| `405` on `GET /mcp` | Expected — no SSE stream | Use `POST /mcp`; health is `GET /healthz` |
| Search returns `count: 0` | Area codes wrong, or page shape changed | Check `pref`/`area1`/`area2` against a real URL; inspect the extractor in `bin/cityheaven_core.py` |
| `get_result JS variable not found`, or `slots: []` with raw data present | Calendar page shape changed | Compare the raw JSON in the result with `extract_get_result` / `normalize_slots` in `bin/cityheaven_core.py` and update the parser; add a test fixture |
| Client timeouts on `find_available_casts` | Too many availability checks over a slow link | Lower `max_checks` (≤5 remote), narrow filters first |
| `BlockedError` (403/429 from the site) | Site is rate-limiting or blocking | Stop. Wait and reduce frequency; do not evade |

When reporting a bug, include the tool name, arguments (without any
token), and the `build` string from `/healthz` or the server banner.
