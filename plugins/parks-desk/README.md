# parks-desk

Eva plugin `parks-desk` — US and Canadian public-lands planner. Tools: `parks_status`, `parks_search`, `parks_detail`, `parks_alerts`, `parks_campgrounds`; CLI `eva parks status|search|detail|alerts|campgrounds`. See `plugin.yaml` for the manifest.

## Sources and keys

- **NPS API v1** (`https://developer.nps.gov/api/v1`) — US national parks, campgrounds and alerts. Needs a free key: set `nps_api_key` in plugin settings or `NPS_API_KEY` in the environment (get one at <https://www.nps.gov/subjects/developer/get-started.htm>). Keyless probes return HTTP 403 `API_KEY_MISSING`.
- **Recreation.gov RIDB API v1** (`https://ridb.recreation.gov/api/v1`) — US federal recreation areas (`/recareas`) and facilities (`/facilities`). Needs a free key: set `ridb_api_key` or `RIDB_API_KEY` (see <https://ridb.recreation.gov/docs>). The key is sent in the `apikey` header. Keyless probes return HTTP 401 `Unauthorized Access`; `/recreationareas` is 404 on the live API.
- **Parks Canada** — link-only. No clean official park/campground dataset was verified in Open Government Canada CKAN, so Canada queries return registry entries linking <https://www.pc.gc.ca/en/pn-np> and <https://reservation.pc.gc.ca/>. Ontario Parks is covered separately by the `ontario-campsites` plugin.

Keys are never echoed in status, results or errors. Read-only HTTPS GET requests use fixed base URLs, urlencode, a descriptive User-Agent, per-request timeouts and a 4 MB body cap; there are no redirects, telemetry, subprocesses or extra dependencies.

## Tests

```sh
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/parks-desk/tests -q
```

Tests are offline: they inject a fake fetcher or monkeypatch `urllib_fetch`.
