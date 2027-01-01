# Package Tracker

Parcel tracking for Eva across **Canada Post**, **USPS**, **UPS**, **FedEx**, **DHL** and
**Dragonfly Shipping Canada (Intelcom)** — plus an optional **Shipment Tracking API**
aggregator for USPS/UPS/FedEx/DHL. A first-party plugin in the `AkitaLabsInc/eva-market`
monorepo.

- **Tools** (toolset `parcels`): `track_parcel`, `track_list`, `carrier_list`
- **CLI**: `eva package-tracker track | list | carriers`
- **Requires**: Eva `>=1.1.0`; Python standard library only (no third-party packages)
- **Network**: read-only HTTPS requests to the selected carrier or aggregator only

## Install

From the catalog (once published) or a local checkout:

```bash
eva plugins install package-tracker --enable
```

For local development:

```bash
cp -R /srv/eva-market/plugins/package-tracker "$HERMES_HOME/plugins/package-tracker"
eva plugins enable package-tracker
```

## Supported carriers and credentials

Every carrier credential is an `optional_env` entry in `plugin.yaml`, read through Eva
secrets from the active profile `.env` (`$HERMES_HOME/.env`). Values are never echoed in
tool output, CLI output, errors or logs. A carrier with missing credentials returns an
honest `not_configured` error naming the exact variables to set; credentials are never
guessed. There are no required env vars at install time.

| Carrier | Direct API | Auth | Env (`optional_env`) |
|---|---|---|---|
| Canada Post | OAuth 2.0 client credentials → `.../tracking/v1/pins/{pin}/details` | Token in `Authorization: Bearer` + form fields | `CANADAPOST_CLIENT_ID`, `CANADAPOST_CLIENT_SECRET` |
| USPS | OAuth 2.0 client credentials → Tracking v3 JSON (`?expand=DETAIL`) | Token in `Authorization: Bearer` + JSON form fields | `USPS_CLIENT_ID`, `USPS_CLIENT_SECRET` |
| UPS | OAuth 2.0 client credentials → Track v1 `/api/track/v1/details/{number}` | Basic auth on token call, Bearer on tracking call; `transId` + `transactionSrc` headers | `UPS_CLIENT_ID`, `UPS_CLIENT_SECRET` |
| FedEx | OAuth 2.0 client credentials → `POST /track/v1/trackingnumbers` | Token in `Authorization: Bearer` + form fields | `FEDEX_CLIENT_ID`, `FEDEX_CLIENT_SECRET` |
| DHL | Shipment Tracking - Unified `GET /track/shipments` | `DHL-API-Key` header | `DHL_API_KEY` |
| Dragonfly / Intelcom | Public JSON endpoint behind `dragonflyshipping.ca` (keyless) | None | — |
| Aggregator (optional) | Shipment Tracking API `POST /v1/track` | Bearer token; body `carrier` + `trackingNumbers` | `TRACKING_API_KEY` |

### Exact API targets

| Carrier | Requests the plugin makes |
|---|---|
| Canada Post | Token: `POST https://api.canadapost-postescanada.ca/prod/devportal-portaildesdeveloppeurs/cpc-api-native-oauth-provider/oauth2/token` with `scope=merchant`, `grant_type=client_credentials`, client id/secret. Tracking: `GET https://api.canadapost-postescanada.ca/prod/devportal-portaildesdeveloppeurs/tracking/v1/pins/{pin}/details` with `Accept: application/json` and `Accept-Language: en-CA`. |
| USPS | Token: `POST https://apis.usps.com/oauth2/v3/token` with JSON `{client_id, client_secret, grant_type}`. Tracking: `GET https://apis.usps.com/tracking/v3/tracking/{number}?expand=DETAIL`. The retired Web Tools XML API is not used. |
| UPS | Token: `POST https://onlinetools.ups.com/security/v1/oauth/token` with HTTP Basic (`client_id:client_secret`) and form `grant_type=client_credentials`. Tracking: `GET https://onlinetools.ups.com/api/track/v1/details/{inquiryNumber}?locale=en_US&returnSignature=false` with `Authorization: Bearer`, `transId` (fresh UUID per request) and `transactionSrc: EvaPackageTracker`. |
| FedEx | Token: `POST https://apis.fedex.com/oauth/token` with form `grant_type=client_credentials&client_id=...&client_secret=...`. Tracking: `POST https://apis.fedex.com/track/v1/trackingnumbers` with JSON `{"includeDetailedScans": true, "trackingInfo": [{"trackingNumberInfo": {"trackingNumber": "..."}}]}` plus `x-locale` and `x-customer-transaction-id` headers. |
| DHL | `GET https://api-eu.dhl.com/track/shipments?trackingNumber={number}&language=en` with `DHL-API-Key`. One number per call. |
| Dragonfly / Intelcom | `GET https://dragonflyshipping.ca/cfworker/v3/tracking/{number}/`; if that host is unreachable or returns 404/5xx, `GET https://intelcom.ca/cfworker/v3/tracking/{number}/` is tried once. This is the same public JSON endpoint used by the carrier's tracking page — **undocumented and subject to change**. |
| Aggregator | `POST https://api.shipmenttrackingapi.com/v1/track` with `Authorization: Bearer $TRACKING_API_KEY` and JSON `{"carrier": "usps|ups|fedex|dhl", "trackingNumbers": ["..."]}`. Free tier: 1,000 lookups/month, 30 requests/min, 60 s client timeout recommended. Not available for Canada Post or Dragonfly. |

### Aggregator precedence and fallback

When `TRACKING_API_KEY` is set, it is tried **first** for USPS, UPS, FedEx and DHL. If the
aggregator call fails (auth, quota, rate limit, carrier error, upstream error), the plugin
falls back to the carrier's direct API when that carrier's credentials are also configured,
and records a note on the result. A `TRACKING_NOT_FOUND` answer is a normal result and does
not trigger a fallback. `invalid_number` answers do not trigger a fallback. Canada Post and
Dragonfly always use their direct endpoints.

## Auto-detection by format

`carrier` is optional. When omitted (or `auto`), the table below selects the carrier. Rules
are checked in order; generic ambiguous numbers are declined rather than guessed. Pass an
explicit carrier for those.

| Carrier | Pattern |
|---|---|
| Dragonfly / Intelcom | `INTLCM…`, `DELCF…`, `DLV…`, `DRNFLY` + 7 digits |
| UPS | `1Z` + 16 alphanumerics (18 chars total) |
| USPS | 20–22 digits starting with a USPS service prefix (`91`–`95` or `70`), or 13 chars ending `US` (e.g. `EC123456789US`) |
| Canada Post | 16 digits, or 13 chars ending `CA` (e.g. `AB123456789CA`) |
| DHL | 10 digits (Express), or 20 digits starting `0034`/`0037` (DHL Parcel DE) |
| FedEx | 12 or 15 digits |

Numbers are normalized before use: spaces and hyphens are removed and letters uppercased.
Values must be 6–42 ASCII letters/digits after normalization. Anything else is an
`invalid_number` error. If no format rule matches, the tool returns `carrier_unknown` with
the full carrier list; an explicit unknown carrier returns `invalid_carrier`. Explicit
`carrier` accepts ids and aliases: `canada-post`, `postescanada`, `us-postal`, `dhl-express`,
`intelcom`, `dragonfly-ca`, `dragonfly shipping`, etc.

## Tools

All three tools use `ToolParams` (`strict=True, extra="forbid"`); invalid or extra arguments
are rejected before the handler runs.

### `track_parcel`

Track one number.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `number` | string, 1–64 chars | required | Tracking number; spaces/hyphens ignored. |
| `carrier` | string \| null | `null` | Optional carrier id or alias. Omit / `auto` for format detection. |
| `refresh` | bool | `false` | Bypass the short-lived result cache. |

Returns one normalized parcel record:

```json
{
  "ok": true,
  "tracking_number": "1Z999AA10123456784",
  "carrier": "ups",
  "carrier_label": "UPS",
  "found": true,
  "status": "delivered",
  "status_label": "Delivered",
  "status_code": "D",
  "service": "UPS Ground",
  "origin": {"city": "ATLANTA", "state": "GA", "postal_code": "30301", "country": "US"},
  "destination": {"city": "PARAMUS", "state": "NJ", "postal_code": "07652", "country": "US"},
  "estimated_delivery": null,
  "estimated_delivery_window": null,
  "delivered_at": "2022-01-26T21:30:00-05:00",
  "signed_by": null,
  "last_update": "2022-01-26T21:30:00-05:00",
  "events": [
    {
      "timestamp": "2022-01-26T21:30:00-05:00",
      "status": "delivered",
      "description": "DELIVERED",
      "location": "PARAMUS, NJ, 07652, US",
      "code": "F4"
    },
    {
      "timestamp": "2022-01-26T20:16:41-05:00",
      "status": "pending",
      "description": "Shipper created a label, UPS has not received the package yet.",
      "location": "US",
      "code": "MP"
    }
  ],
  "event_count": 2,
  "provider": "ups",
  "source": "direct",
  "tracking_url": "https://www.ups.com/track?loc=en_US&tracknum=1Z999AA10123456784",
  "fetched_at": "2027-01-01T22:30:00Z",
  "cached": false,
  "cache_age_seconds": 0,
  "notes": [],
  "detected_by": "format:UPS 1Z..."
}
```

Field notes:

- `status` is normalized to one of `pending`, `in_transit`, `out_for_delivery`,
  `delivered`, `available_for_pickup`, `exception`, `failed`, `returned`, `cancelled`,
  `lost`, `not_found`, `unknown`. `status_label` keeps the carrier's own wording and
  `status_code` its raw code.
- `events` is always ordered **newest first**, each
  `{timestamp, status, description, location, code}` (with `time_unknown: true` added for
  aggregator events where the carrier gave a date without a time).
- `origin` / `destination` are `{city, state, postal_code, country}` with `null` for parts
  the carrier does not publish.
- Timestamps are ISO 8601 as published. UTC is normalized only where the source supplies a
  zone or epoch: Canada Post event times use its zone abbreviation when known; UPS uses
  `gmtDate`/`gmtTime`/`gmtOffset` when present; Dragonfly converts epoch milliseconds to
  UTC. A zone-less carrier-local timestamp otherwise stays zone-less.
- `provider` identifies the API that answered (`canadapost`, `usps`, `ups`, `fedex`, `dhl`,
  `dragonfly`, `shipmenttrackingapi`); `source` is `direct` or `aggregator`.
- `found: false` / `status: "not_found"` is a normal result meaning the carrier has no
  record of the number (common before the first scan), not an error.
- `detected_by` is `explicit` or `format:<rule>`.

### `track_list`

Track 1–10 numbers in one call. One failure does not hide the others.

| Argument | Type | Default | Meaning |
|---|---|---|---|
| `numbers` | array of strings, 1–10 items | required | Tracking numbers, looked up in order. |
| `carrier` | string \| null | `null` | Optional carrier applied to every number; omit / `auto` for per-number detection. |
| `refresh` | bool | `false` | Bypass the cache for every lookup. |

Returns `{ok, count, succeeded, failed, results, fetched_at}`. `ok` is true only when every
number succeeded. Each `results[]` item is either a full parcel record (with `ok: true`) or
an error entry:

```json
{
  "ok": false,
  "tracking_number": "ABC123",
  "carrier": null,
  "found": false,
  "status": "error",
  "error": {"reason": "carrier_unknown", "message": "Could not determine the carrier ..."}
}
```

Carrier `not_found` is still a successful item (a normal parcel record with
`status: "not_found"`).

### `carrier_list`

List supported carriers and credential readiness without making any network request.

Returns `{count, carriers, aggregator, disclosure}`. Each carrier row has:

| Field | Meaning |
|---|---|
| `id`, `label`, `aliases` | Canonical id, display name and accepted aliases. |
| `auth_type` | `oauth2_client_credentials`, `api_key` or `none`. |
| `env` | Profile `.env` names the carrier's credentials use. |
| `credentials_required` | False only for keyless Dragonfly. |
| `direct_configured` | All required direct credentials are present. |
| `missing_env` | Names of unset credential variables (never values). |
| `via_aggregator` | Carrier is covered by a configured `TRACKING_API_KEY`. |
| `available` | Directly configured, aggregator-covered, or keyless. |
| `aggregator_carrier` | Aggregator carrier id (`usps`/`ups`/`fedex`/`dhl`) or null. |
| `auto_detect`, `tracking_url_template`, `notes` | Detection rule, public tracking page template and caveats. |

The top-level `aggregator` block reports `{name, provider, env, configured, covers,
free_tier, note}` for `shipmenttrackingapi.com`. Carrier credentials are never included.

## Error reasons (`ToolError.details.reason`)

| Reason | Meaning |
|---|---|
| `not_configured` | Required carrier or aggregator credential(s) are unset; the message names them. |
| `auth_failed` | OAuth token request or tracking request was rejected (HTTP 401/403). |
| `carrier_unknown` | Format detection could not pick a carrier; pass `carrier` explicitly. |
| `invalid_carrier` | Unknown explicit carrier id/alias. |
| `invalid_number` | Number fails normalization/length/charset checks, or the API rejected its format. |
| `rate_limited` | Upstream returned HTTP 429 (aggregator per-minute limit or carrier throttle). |
| `quota_exceeded` | Shipment Tracking API monthly/IP quota reached (HTTP 429 with a quota code). |
| `upstream_unavailable` | Carrier/aggregator 5xx, per-number `CARRIER_ERROR`, or both aggregator and direct failures. |
| `upstream_error` | Carrier or aggregator declared a tracking-level error that is not a not-found. |
| `invalid_response` | 2xx response was not JSON or lacked the documented shape. |
| `network_error` | Request could not be completed (timeout, connection failure, HTTP service unavailable). |
| `refused` | Eva's network policy refused the URL/host. |
| `http_error` | Other non-2xx response, including an unfollowed 3xx redirect. |

Messages never include request URLs, bearer tokens, API keys or client secrets.

## Settings

Set with `eva config set --force plugins.entries.package-tracker.settings.<key> <value>`.

| Key | Default | Range | Meaning |
|---|---|---|---|
| `cache_ttl_seconds` | `300` | 0–86400 | Seconds a successful tracking record stays in profile plugin state (`0` disables caching). `not_found` and failures are never cached. |
| `request_timeout_seconds` | `20` | 5–120 | Per-request timeout for direct carrier token and tracking requests. |
| `aggregator_timeout_seconds` | `65` | 10–120 | Timeout for Shipment Tracking API lookups; its docs recommend a 60 s client timeout because lookups can take 24–28 s. |

Successful results are cached under plugin state key `parcel:v1:<carrier>:<number>` with a
`stored_at` epoch and the record; cache hits set `cached: true` and
`cache_age_seconds` and keep the original `fetched_at`. `refresh=true` bypasses and rewrites
the entry. OAuth tokens are cached separately in process memory (keyed by a one-way
fingerprint of provider, token URL and credentials) and are never persisted.

## Disclosure and limits

- **Network**: read-only HTTPS requests only to the selected carrier API or
  `api.shipmenttrackingapi.com`, through Eva's `services.http` (which applies the profile's
  fetch policy). No urllib fallback, no telemetry, no subprocesses, no background jobs, no
  self-updating, no files written.
- **Credentials**: read from the profile `.env` via Eva secrets; sent only to that service's
  own token/tracking host. No credential is embedded in a URL or logged.
- **Data quality**: carriers publish tracking data that can lag, be incomplete, be archived
  or omit scans. USPS API terms, FedEx tracking windows (about 90 days), UPS retention
  (about 120 days) and DHL division coverage all vary by carrier; "not found" may simply
  mean the record aged out or is no longer returned.
- **Dragonfly**: the keyless `cfworker/v3/tracking` endpoint is the JSON endpoint used by
  `dragonflyshipping.ca`'s public tracking page. It is **not a documented developer API**;
  the site can change or block automated traffic. The parser fails visibly
  (`invalid_response` / `upstream_error` / `http_error`) rather than guessing if the shape
  changes; it never tries to bypass a CAPTCHA, bot wall or login.
- **No guarantees**: tracking output is informational and is not for safety, legal or
  time-critical decisions.

## Tests

Offline tests use `FakeHttp` (`services.http`) and fixtures derived from each API's
documented response shapes. No network or credentials are needed.

From `/srv/eva-agent`, using the populated runtime venv (see the plugin-authoring guide):

```bash
cd /srv/eva-agent
VPY=$(for v in /srv/eva-home/installs/*/environments/*/venv; do
  "$v/bin/python3.14" -c 'import pydantic' 2>/dev/null && { echo "$v/bin/python3.14"; break; }
done)
UV_CACHE_DIR=/srv/eva-home/cache/uv uv run --no-project --with pytest --python "$VPY" \
  python -m pytest /srv/eva-market/plugins/package-tracker/tests -q
```

Validation:

```bash
eva plugins manifest /srv/eva-market/plugins/package-tracker
eva plugins validate /srv/eva-market/plugins/package-tracker --require-sdk
eva plugins doctor /srv/eva-market/plugins/package-tracker
```

## Platform notes

Pure Python (standard library + the Eva SDK/Pydantic already present in the runtime), so it
runs on NetBSD, FreeBSD/Adamantium, Linux, macOS and Windows with no compiled dependencies.
All HTTP goes through Eva's own service, so no OS-specific socket, path or subprocess code
is involved.

## Files

| File | Purpose |
|---|---|
| `__init__.py` | Tool and CLI declarations plus model-facing docstrings. |
| `carriers.py` | Carrier registry, aliases, number normalization/auto-detection, tracking URLs. |
| `credentials.py` | Reads `optional_env` secrets and builds honest not-configured messages. |
| `transport.py` | `services.http` wrapper, OAuth token memory cache, status/error mapping. |
| `providers.py` | Direct carrier clients and the aggregator client. |
| `parsers.py` | Pure response parsers and the single normalized result shape. |
| `service.py` | Aggregator-first orchestration, fallback, result cache, `track_list`, `carrier_list`. |
| `tools.py` / `cli.py` | Tool parameter models/handlers and CLI rendering. |
| `tests/` | Offline `FakeHttp` + `TestHost` suite with documented-shape fixtures. |
