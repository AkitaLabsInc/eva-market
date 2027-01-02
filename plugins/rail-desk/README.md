# rail-desk

Eva plugin `rail-desk` — rail and transit alerts, arrivals and train boards. Tools: `rail_status`, `rail_alerts`, `rail_arrivals`, `rail_trains`; CLI `eva rail status|alerts|arrivals|trains`. See `plugin.yaml` for the manifest.

## Sources

- **TfL Unified API** (`https://api.tfl.gov.uk`) — keyless line status/disruptions (London Underground, DLR, Overground, Elizabeth line) and NaPTAN stop arrivals. A free optional `app_key` (`tfl_app_key` / `TFL_APP_KEY`) raises rate limits; it is appended as `app_key` and never echoed. Keyless calls work with modest per-IP rate limits.
- **MTA service alerts** (`https://api-endpoint.mta.info/Dataservice/mtagtfsfeeds/camsys%2Fall-alerts.json`) — keyless JSON flavor of the GTFS-RT alerts feed covering subway, bus, LIRR and Metro-North. Parsed with the standard library; protobuf feeds are not used.
- **Amtraker v3** (`https://api.amtraker.com/v3`) — keyless third-party community tracker for active North American trains (Amtrak, Brightline and VIA Rail per its docs). Attribution/link back to <https://amtraker.com> is required; data is not official operator data.
- **VIA Rail** — link-only. The developer resources page publishes only a GTFS schedule ZIP; no public JSON or real-time API is verified, so no VIA data tool is implemented.
- **511 SF Bay** — not implemented. Keyless calls return HTTP 401 and the authenticated response shape was not verified.

Read-only HTTPS GET requests use fixed URLs, a descriptive User-Agent, per-request timeouts and a 4 MB body cap; there are no redirects, telemetry, subprocesses or extra dependencies.

## Tests

```sh
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/rail-desk/tests -q
```

Tests are offline: they inject a fake fetcher or monkeypatch `urllib_fetch`.
