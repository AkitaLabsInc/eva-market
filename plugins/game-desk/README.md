# game-desk

Eva plugin `game-desk` — keyless Steam store data and Epic free-games offers (toolset `game-desk`). See `plugin.yaml` for the full manifest.

## Tools

| Tool | What it does |
| --- | --- |
| `game_status` | Offline status: verified sources, region/currency, limits, timeout and caveats. No network call. |
| `game_search` | Steam `storesearch` by title; normalized `{appid, name, price, currency, platforms, image_url}`. `cc` = `CA` (default) or `US`. |
| `game_detail` | Steam `appdetails` for an appid; normalized `{appid, name, type, short_description, developers, publishers, release_date, coming_soon, price, currency, original_price, discount_percent, is_free, genres, categories, metacritic, platforms, url, header_image}`. |
| `game_freebies` | Current Epic free games (unofficial `freeGamesPromotions` endpoint) plus Steam `featuredcategories` specials; normalized `{source, title, deal, original_price, final_price, discount_percent, ends, url, appid?, currency}`. |
| `game_news` | Steam `ISteamNews/GetNewsForApp/v2` for an appid (`limit` 1–10, default 5); normalized `{title, date, contents_short, url}`. |
| `game_players` | Steam `GetNumberOfCurrentPlayers/v1` snapshot; returns `current_players`. |

All Steam endpoints used are keyless. Integer prices are converted from cents to regional dollars; a null price (free-to-play, region-restricted, no listing) comes with a note. `steam_api_key` / `STEAM_API_KEY` is accepted for future keyed Steam Web API calls, is never sent by current tools, never echoed, and is redacted from errors.

## CLI

```text
eva game status [--json]
eva game search QUERY [--cc CA|US] [--json]
eva game detail APPID [--json]
eva game freebies [--cc CA|US] [--json]
eva game news APPID [--limit N] [--json]
eva game players APPID [--json]
```

`eva game` does not collide with any core Eva command or other plugin CLI root (checked 2027-01-02). If a future plugin claims `game`, the same commands can be registered under `game-desk`.

## Settings

- `region` — `CA` (default, CAD) or `US` (USD); invalid values fall back to `CA`.
- `request_timeout_seconds` — 1–120 (default 15).
- `steam_api_key` (secret, env `STEAM_API_KEY`) — optional; unused by current keyless tools.

## Caveats

- **Steam prices** come from the regional store API, may lag the store page, and can change; the final checkout price is authoritative.
- **Epic free games** come from an unofficial, undocumented public storefront endpoint (`freeGamesPromotions`), not an official Epic API. It can change, rate-limit or break without notice; `game_freebies` omits Epic with a note when that happens and still returns Steam specials. Confirm offers on the Epic Games Store.
- Steam data is subject to Valve's API terms; this plugin is not affiliated with Valve or Epic Games.
- No files, cache, telemetry, subprocesses or extra dependencies; production uses only the Python standard library (`urllib`, `urlencode`, timeouts, User-Agent).

## Tests

```bash
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/game-desk/tests -q
```

Offline only: tests inject a fake fetcher and monkeypatch `urllib.request.urlopen`; no network is used.
