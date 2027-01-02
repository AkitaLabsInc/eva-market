# ontario-campsites

Eva plugin `ontario-campsites` — read-only Ontario Parks campsite lookup: find parks/campground maps and check live campsite availability. It never books or holds a site; every reservation is completed by the human on the official Ontario Parks site.

See `plugin.yaml` for tools (`campsites_status`, `campsites_parks`, `campsites_availability`, `campsites_rules`), the `eva campsites status|parks|availability|rules` CLI and settings (`cache_ttl_hours`, `request_timeout_seconds`, `max_nights`).

## Data source and honesty about verification

- Official booking site: <https://reservations.ontarioparks.ca/> (same service as `reservations.ontarioparks.com`; `.ca` is the host linked from the official Reserve Online page). Phone: 1-888-668-PARK (7275).
- Rules source: <https://www.ontarioparks.ca/reservations/rules>.
- The reservation site's JSON API is **unofficial**. Endpoint paths and response shapes follow public references from 2026: the ontariocamps.app Camis5 client (`GET /api/maps/root`, `GET /api/availability/map`), apiclay route notes (top-level map tree ≈104 KB; park maps list sections in `mapLinkAvailabilities`; section maps list sites in `resourceAvailabilities` as daily `{availability, remainingQuota}` rows), camply's GoingToCamp provider and Parks Canada Camis findings.
- Checked live on 2027-01-02: the official rules page returned HTTP 200 and is parsed live (`campsites_rules` confirmed all 11 rule checks against the page). The reservation site (both `.ca` and `.com`: homepage, `/api/maps/root`, `/api/availability/map`, `/api/maps/mapdatabyid`) returned HTTP 403 Azure WAF captcha HTML from this host, so no JSON payload could be verified live on that date. HTTP 403 is reported as reason `blocked`, and a 200 response that is HTML rather than JSON is reported as `bad_upstream_response`; availability is never invented.

## Tools

- `campsites_status` — host, verification state, cache age, rules notes and read-only safety.
- `campsites_parks` — list park/campground maps from the cached map tree (`region`, `query`, `limit` ≤ 100).
- `campsites_availability` — availability for `park` or `map_id`, `start_date` (YYYY-MM-DD), `nights` (1–14 default, up to 23 configured), `party_size` (1–6), optional `include_sites` (cap 200). Returns counts, code counts, child-map summary, source URL and official booking link. Ambiguous names return a `matches` list.
- `campsites_rules` — live-parsed rules from the official page with `verified` flags, falling back to a stored concise summary.

## Tests

```
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/ontario-campsites/tests -q
```

The suite is fully offline (fake fetcher / monkeypatched `urlopen`). `tests/conftest.py` is copied verbatim from `sentinel-bridge`; `tests/ontario_campsites_test_support.py` maps `ontario-campsites` to `eva_ontario_campsites_plugin` and is what the tests import.

## Safety

Read-only: no cart, hold, booking, account, credential or payment endpoints are called. No telemetry, subprocesses or third-party services. Stdlib `urllib` HTTPS only.
