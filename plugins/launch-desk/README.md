# launch-desk

Eva plugin `launch-desk` — rocket launch schedules from The Space Devs Launch Library 2 (toolset `launch-desk`). See `plugin.yaml` for the full manifest.

## Tools

| Tool | What it does |
| --- | --- |
| `launch_status` | Offline status: base URL/source, production vs development rate limits, timeout, endpoints, attribution and caveats. No network call. |
| `launch_upcoming` | LL2 `/launches/upcoming/` (limit 1–15, default 10). Optional local `provider` and `country` filters. Normalized launches with `net_utc`, `net_timestamp`, status, provider, rocket, pad, location, mission type/short description, livestream URL and API URL. |
| `launch_detail` | LL2 `/launches/{id}/` for one launch id (UUID). Adds full mission description, rocket family/manufacturer, pad country and coordinates, program, livestream/info URL lists, infographic, fail reason, probability and weather concerns. |
| `launch_previous` | LL2 `/launches/previous/` (limit 1–10, default 10), most recent first, normalized like `launch_upcoming`. |

All times are returned as UTC ISO-8601 (`*_utc`) plus Unix timestamps (`net_timestamp`) for countdowns. Launch NET times slip frequently; `net_precision`, `status` and `last_updated` show how firm a time is. HTTP 429 from LL2 is returned as `ToolError` reason `rate_limited`.

## CLI

```text
eva launch status [--json]
eva launch upcoming [--limit N] [--provider TEXT] [--country TEXT] [--json]
eva launch detail ID [--json]
eva launch previous [--limit N] [--json]
```

`eva launch` does not collide with any core Eva command or other plugin CLI root (checked 2027-01-02). If a future plugin claims `launch`, the same commands can be registered under `launch-desk`. CLI failures print `✗ …` and exit 1.

## Settings

- `ll2_base_url` — optional base override. Empty (default) uses production `https://ll.thespacedevs.com/2.3.0`; set `https://lldev.thespacedevs.com/2.3.0` to use the development API (no strict rate limit, data may lag). Only HTTPS URLs on `ll.thespacedevs.com` or `lldev.thespacedevs.com` with a numeric version path are accepted; invalid values fall back to production with a note in `launch_status`.
- `request_timeout_seconds` — 1–120 (default 15).

No API key is needed.

## Rate limits and attribution

- Production LL2 anonymous access is limited to about **15 requests per hour** (verified live 2027-01-02: `/api-throttle/` returned `your_request_limit: 15`, `limit_frequency_secs: 3600`; launch responses carried no `X-RateLimit-*` headers). `launch_upcoming` with a filter fetches up to 50 results in one request to make local filtering useful, so prefer `launch_upcoming` / `launch_detail` over repeated polling.
- Development API (`lldev`) has no strict rate limit but data can lag production (on 2027-01-02 `lldev` upcoming count was 85 vs 495 on production).
- Every response includes attribution: "Launch data provided by The Space Devs Launch Library 2 (https://thespacedevs.com/llapi)." Show it when presenting launch data. Official operator schedules/webcasts prevail.

## Caveats

- `mode=list` on LL2 omits provider/rocket/pad/mission fields, so the plugin uses the default response mode for `/launches/upcoming/` and `/launches/previous/` (verified live: default mode includes them).
- `provider` and `country` filters on `launch_upcoming` are applied locally, not by LL2. When a filter is set, the plugin requests `limit=50` and slices the matches to `limit`; `matched` and `filtered_out` report what happened.
- LL2 is community-maintained by The Space Devs; mission descriptions, statuses, times and stream links can change or be incomplete. Treat NET times as provisional and re-query before a countdown.
- No files, cache, telemetry, subprocesses or extra dependencies; production uses only the Python standard library (`urllib`, `urlencode`, timeouts, User-Agent).

## Tests

```bash
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/launch-desk/tests -q
```

Offline only: tests inject a fake fetcher and monkeypatch `urllib.request.urlopen`; no network is used.
