# cityheaven-mcp

An unofficial, read-only MCP server for the public pages of CityHeaven
(cityheaven.net). Python 3 standard library only, no pip dependencies.
No login, no cookies, no automatic booking.

> This is an unofficial tool, not affiliated with CityHeaven. Respect the
> site's terms of use and keep it personal and low-frequency (at least
> 2 seconds between requests). If the terms prohibit scraping, that risk
> is yours.

Setting this up for Muse (Claude Code / Claude Desktop / a remote MCP
client)? See the [Muse setup guide](docs/claude-setup.md).

## Tools

- `parse_girl_url` — cast URL to IDs, shop URL, and reservation-calendar URL (no network)
- `search_shops` — search shops on an area listing page, post-filtered by keyword / genre / price
- `get_shop` — shop page summary (price/course candidates, cast link count, etc.)
- `search_casts` — search casts across all shops in an area via girl-list, or one shop via `shop_url`
- `list_shop_casts` — cast list for one shop (`attend_only` uses the attendance page)
- `get_cast` — cast page summary (age / measurements / schedule text / review count)
- `get_availability` — open slots from the reservation calendar's `get_result` (raw JSON included)
- `find_available_casts` — search/filter first, then check availability for at most the top 10 candidates

Only the Yoshiwara area (tokyo/A1311/A131101) is built in. For other areas,
pass `pref` / `area1` / `area2` codes or an `area_url`.
`list_areas` / `list_genres` are not implemented.

`preset: "young_only"` excludes mature-category keywords and defaults
`age_max` to 29 (configurable; what was applied is reported in
`filters_applied`).

`search_casts` also accepts `site_sort` for server-side girl-list ordering
(`updated`, `ranking_daily`, `entrydate`, bust/height/age ascending or
descending). The my-girl, access-count, and recommended orderings are
members-only on CityHeaven, so this no-login wrapper refuses them;
`ranking_daily` is public but covers only the daily-ranking subset.

Site ordering can be distorted by paid boost placement, so results keep
`site_order` and can be re-sorted with
`sort: age_asc|age_desc|price_asc|reviews_desc`.
`boosted` is true only when boost text is detectable, otherwise null.

## Use as a stdio MCP server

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

## Run as a resident HTTP MCP server

You can also fetch from a home machine and call it over HTTPS from an MCP
client elsewhere.

```sh
export CITYHEAVEN_MCP_TOKEN="$(openssl rand -hex 32)"
python3 bin/cityheaven_http_mcp.py   # 127.0.0.1:8765
```

- `POST /mcp` — Bearer authentication required, stateless
- `GET /healthz` — unauthenticated, returns only `{"status":"ok","build":...}`
- Refuses to start without `CITYHEAVEN_MCP_TOKEN` (32+ characters).
  Credentials and tool arguments are never logged.
- Binds to 127.0.0.1 by default; expose it through a tunnel such as
  Cloudflare Tunnel (see `deploy/cloudflared.example.yml`).
  Replace the hostname with your own.
- Resident-service examples: `deploy/linux/` (systemd user unit + env
  example), `deploy/windows/` (logon scheduled task, no admin needed).

Over a remote link, keep `find_available_casts` `max_checks` small
(5 or less recommended): the 2-second minimum fetch interval plus search
pages add up.

## CLI examples

```sh
python3 bin/cityheaven_cli.py list-tools
python3 bin/cityheaven_cli.py parse_girl_url --args '{"url":"https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/girlid-12345678/"}'
python3 bin/cityheaven_cli.py search_shops --args '{"area":"yoshiwara"}'
python3 bin/cityheaven_cli.py list_shop_casts --args '{"url":"https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/","preset":"young_only","sort":"age_asc"}'
python3 bin/cityheaven_cli.py get_availability --args '{"url":"https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/girlid-12345678/"}'
python3 bin/cityheaven_cli.py find_available_casts --args '{"area":"yoshiwara","preset":"young_only","max_checks":5}'
```

## Limits and etiquette

- Minimum 2 seconds between live requests (`CITYHEAVEN_MIN_INTERVAL`;
  values below 2 are clamped to 2), in-memory cache 300 seconds by
  default (`CITYHEAVEN_CACHE_TTL`).
- Sends an identifiable User-Agent.
- Stops immediately on 403/429; no retries, no evasion.
- No automatic booking or login automation.

## Tests

```sh
python3 -m py_compile bin/*.py tests/*.py
python3 -m unittest discover -s tests -v
```

Fixtures are synthetic HTML matching the site's URL/link shapes, not
captures of real pages.
