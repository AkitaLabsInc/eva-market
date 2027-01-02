# Elections Desk

U.S. election and voter information from the Google Civic Information API v2, wrapped as an
Eva plugin with model tools and the `eva elections` CLI.

- **Plugin id:** `elections-desk`
- **Toolset:** `elections-desk` — `elections_status`, `elections_list`, `elections_voter_info`, `elections_representatives`
- **CLI:** `eva elections status|list|voter-info|representatives`
- **Source:** Google Civic Information API v2, `https://www.googleapis.com/civicinfo/v2`
  ([docs](https://developers.google.com/civic-information))
- **Auth:** API key in the `key` query parameter
- **Verified live:** 2027-01-02 (keyless/invalid-key errors; keyed success shapes are docs-only —
  see [Verification](#verification-2027-01-02))

> **Availability warning:** Google turned down the Representatives API
> (`representativeInfoByAddress` / `representativeInfoByDivision`) on **2025-04-30**. The current
> v2 reference lists only `electionQuery`, `voterInfoQuery` and `divisions.search`.
> `elections_representatives` is kept as a legacy/best-effort tool, and errors are reported
> honestly with that context. Elections Canada has no verified clean keyless JSON API; Canada is
> link-only in `elections_status`.

## Install

```bash
eva plugins install elections-desk --enable
# or validate/enable a local checkout:
eva plugins doctor /path/to/elections-desk
```

Enable the **Civic Information API** in Google Cloud Console and create an API key
(<https://console.cloud.google.com/apis/credentials>). Configure it as a plugin setting or in
the profile `.env`:

```bash
eva config set --force plugins.entries.elections-desk.settings.google_civic_api_key "<key>"
# or add GOOGLE_CIVIC_API_KEY=<key> to $HERMES_HOME/.env (declared in optional_env)
```

Resolution order: non-empty `google_civic_api_key` plugin setting → `GOOGLE_CIVIC_API_KEY`
environment variable → profile secret `GOOGLE_CIVIC_API_KEY`. The key is never returned by
tools, logged, or included in results/errors; error text redacts it and `source_url` omits it.

Without a key every data tool (`elections_list`, `elections_voter_info`,
`elections_representatives`) returns a `ToolError` with `details.reason = "missing_key"`.
`elections_status` works offline.

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `elections_status` | none | Source, endpoints, key readiness, verified notes, availability/deprecation summary and Elections Canada link-only details. No network. |
| `elections_list` | `limit?` (1-50, default 20) | Available elections with normalized string ids, names, election days and OCD division ids. |
| `elections_voter_info` | `address` (required), `election_id?` (numeric string) | Polling places, early vote sites, drop-off locations, contests/candidates/referenda, election administration officials and voting links for a U.S. residential address. |
| `elections_representatives` | `address` (required) | Legacy officials/offices lookup with phones/urls. **Deprecated upstream** (turned down 2025-04-30); expect errors if Google no longer serves it. |

All calls are HTTPS GETs to `www.googleapis.com` only, with a 20 s default timeout
(`timeout_seconds`, 1-60) and an 8 MiB response cap. Tool handlers return `ToolError` rather
than raising; `details.reason` is one of `missing_key`, `missing_address`,
`invalid_address`, `invalid_election_id`, `invalid_limit`, `invalid_request`, `invalid_key`,
`permission_denied`, `unauthorized`, `not_found`, `rate_limited`, `http_error`,
`network_error`, `response_too_large`, `invalid_response`, `invalid_url`, or `internal`.

### `elections_list` response

```json
{
  "ok": true,
  "service": "elections_list",
  "limit": 20,
  "count": 2,
  "total": 2,
  "truncated": false,
  "elections": [
    {"id": "2000", "name": "VIP Test Election", "election_day": "2027-11-02", "ocd_division_id": "ocd-division/country:us"}
  ],
  "source": "Google Civic Information API v2 (elections)",
  "source_url": "https://www.googleapis.com/civicinfo/v2/elections",
  "notes": [],
  "disclaimer": "…"
}
```

Election `id` values are normalized to strings (Google returns a JSON long) so they can be
passed straight to `elections_voter_info`. `limit` is validated 1-50; `count` is the number
returned, `total` is the number Google returned before the limit, and `truncated` is true when
`total > count`.

### `elections_voter_info` response

```json
{
  "ok": true,
  "service": "voter_info",
  "address": "1600 Pennsylvania Ave NW, Washington, DC 20500",
  "election_id": "2000",
  "election": {"id": "2000", "name": "VIP Test Election", "election_day": "2027-11-02", "ocd_division_id": "ocd-division/country:us"},
  "other_elections": [],
  "normalized_address": {
    "formatted": "1600 Pennsylvania Ave NW, Washington, DC 20500",
    "location_name": null, "line1": "1600 Pennsylvania Ave NW", "line2": null, "line3": null,
    "city": "Washington", "state": "DC", "zip": "20500"
  },
  "mail_only": false,
  "polling_locations": [
    {
      "name": "Precinct 1",
      "address": {"formatted": "…", "location_name": null, "line1": "…", "line2": null, "line3": null, "city": "…", "state": "DC", "zip": "…"},
      "polling_hours": "7am-8pm",
      "notes": null,
      "voter_services": null,
      "start_date": null,
      "end_date": null,
      "latitude": 38.8977,
      "longitude": -77.0365,
      "sources": [{"name": "…", "official": true}]
    }
  ],
  "early_vote_sites": [],
  "drop_off_locations": [],
  "contests": [
    {
      "type": "General", "primary_party": null, "electorate_specifications": null,
      "special": false, "ballot_title": null, "office": "Mayor", "levels": ["locality"],
      "roles": ["headOfGovernment"], "district": {"name": "…", "scope": "cityWide", "id": "…"},
      "number_elected": 1, "number_voting_for": 1, "ballot_placement": 1,
      "candidates": [
        {"name": "…", "party": "…", "candidate_url": "…", "phone": null, "photo_url": null,
         "email": null, "order_on_ballot": 1, "channels": []}
      ],
      "referendum": null
    }
  ],
  "election_officials": [
    {
      "name": "District of Columbia",
      "administration_body": {
        "name": "D.C. Board of Elections", "election_info_url": "…",
        "election_registration_url": "…", "election_registration_confirmation_url": "…",
        "election_notice_text": null, "election_notice_url": null,
        "absentee_voting_info_url": "…", "voting_location_finder_url": "…",
        "ballot_info_url": "…", "election_rules_url": "…", "voter_services": [],
        "hours_of_operation": null,
        "correspondence_address": null, "physical_address": null,
        "election_officials": [{"name": "…", "title": "…", "office_phone_number": "…", "fax_number": null, "email_address": "…"}]
      },
      "local_jurisdiction": null,
      "sources": []
    }
  ],
  "voting_links": {
    "absentee_voting_info_urls": ["…"], "ballot_info_urls": ["…"],
    "voting_location_finder_urls": ["…"], "election_info_urls": ["…"]
  },
  "counts": {
    "other_elections": 0, "polling_locations": 1, "early_vote_sites": 0,
    "drop_off_locations": 0, "contests": 1, "election_officials": 1
  },
  "source": "Google Civic Information API v2 (voterinfo)",
  "source_url": "https://www.googleapis.com/civicinfo/v2/voterinfo?address=...&electionId=2000",
  "notes": [],
  "disclaimer": "…"
}
```

Normalization notes:

- `address` input is required (blank → `missing_address`); whitespace is collapsed and length is
  capped at 500 characters (`invalid_address`). `election_id` is optional and must be digits
  only (`invalid_election_id`); blank is treated as omitted.
- Locations (`polling_locations`, `early_vote_sites`, `drop_off_locations`) normalize to stable
  keys with `null` for absent fields; latitude/longitude become numbers when parseable.
- `contests` handles candidates and referendum fields defensively: missing arrays become empty
  lists, malformed child entries are skipped, `level[]` becomes `levels`, `special` "Yes"/"No"
  becomes a bool, and `referendum` is present only when a referendum field is populated.
- `election_officials` normalizes Google's `state[]` entries into jurisdiction objects with
  `administration_body` (including `election_officials` contact entries) and an optional
  `local_jurisdiction`; `voting_links` collects unique non-empty absentee/ballot/location
  finder/info URLs from those bodies.
- `mail_only` is a tri-state bool (`true`, `false`, or `null` when absent). An empty location or
  contest list does not prove there is none — Google may have no data for that address/election.

### `elections_representatives` response (legacy)

```json
{
  "ok": true,
  "service": "representatives",
  "address": "1600 Pennsylvania Ave NW, Washington, DC 20500",
  "normalized_address": {"formatted": "…", "location_name": null, "line1": "…", "line2": null, "line3": null, "city": "Washington", "state": "DC", "zip": "20500"},
  "count": 1,
  "officials": [
    {
      "name": "…", "party": "…", "phones": ["…"], "urls": ["…"], "emails": [],
      "photo_url": null, "addresses": [], "channels": [],
      "offices": [{"name": "President of the United States", "division_id": "ocd-division/country:us", "levels": ["country"], "roles": ["headOfState", "headOfGovernment"]}]
    }
  ],
  "offices": [
    {"name": "President of the United States", "division_id": "ocd-division/country:us",
     "levels": ["country"], "roles": ["headOfState", "headOfGovernment"],
     "official_indices": [0], "official_names": ["…"], "sources": []}
  ],
  "divisions": {
    "ocd-division/country:us": {"name": "United States", "also_known_as": [], "office_indices": [0]}
  },
  "counts": {"officials": 1, "offices": 1, "divisions": 1},
  "source": "Google Civic Information API v2 (representatives, legacy)",
  "source_url": "https://www.googleapis.com/civicinfo/v2/representatives?address=...",
  "notes": ["Legacy endpoint: Google's Civic Information API team announced … turned down on 2025-04-30 …"],
  "disclaimer": "…"
}
```

Officials carry `phones`, `urls`, `emails`, `addresses`, `channels` and linked `offices`;
`offices` link back to `official_indices` and resolved `official_names`. Google's current
reference no longer documents this method; when the upstream call fails with 403/404/400, the
error message includes the turndown note.

## CLI

```bash
eva elections status [--json]
eva elections list [--limit 20] [--json]
eva elections voter-info --address "1600 Pennsylvania Ave NW, Washington, DC 20500" [--election-id 2000] [--json]
eva elections representatives --address "1600 Pennsylvania Ave NW, Washington, DC 20500" [--json]
```

The CLI root is `eva elections` (no core or installed-plugin conflict was found on 2027-01-02;
the fallback would have been `elections-desk`). Errors return status 1 with `✗ …`.

## Settings

| Setting | Type | Default | Description |
|---|---|---|---|
| `google_civic_api_key` | secret (`GOOGLE_CIVIC_API_KEY`) | `""` | Google Civic API key sent as the `key` query parameter; required for all API calls. |
| `timeout_seconds` | int | `20` | Per-request HTTP timeout, clamped 1-60. |

## Data sources, availability and caveats

- **Google Civic Information API v2** base: `https://www.googleapis.com/civicinfo/v2`
  - `GET /elections?key=` — list of available elections.
  - `GET /voterinfo?address=&electionId=&key=` — voter information for a U.S. residential
    address; Google may return multiple `otherElections` when several elections cover the
    address and recommends a second query with `electionId` to disambiguate. If no election ID
    is sent and there is no live election for the address, Google may return limited data.
  - `GET /representatives?address=&key=` — legacy representatives lookup, **turned down
    2025-04-30**.
- **Docs currency:** Google's current v2 reference (last updated 2025-04-30) lists only
  `electionQuery`, `voterInfoQuery` and `divisions.search`; `voterInfoQuery` reference was last
  updated 2024-06-26. A valid key's live behavior is not verified here (no key configured on the
  test host).
- **Voting logistics caveats:** Google's data is not official; polling places, hours, early
  voting windows, drop boxes and mail-ballot rules can change late. An empty list can mean no
  Google data for that address/election. The official state/local election office always
  prevails — verify registration, polling place, hours and ballot status there before voting.
- **Coverage:** U.S. residential addresses; Google decides which elections are supported (often
  limited around elections). `other_elections` and the docs' warning about same-day elections
  matter: same-day multiple elections return no locations/contests until you pass an
  `electionId`.
- **Quota / terms:** Google's docs state up to 25,000 queries/day by default (check current
  Cloud console); Google's terms of service and privacy rules apply to keys and data.
- **Representatives deprecation:** Google announced the turndown in April 2024 (reminded March
  2025); a May 2025 post confirmed it and an April 2026 reply repeated it. Alternatives for
  representation data must come from other providers.
- **Elections Canada (link-only):** no clean keyless JSON API was verified. Official links:
  Voter Information Service <https://www.elections.ca/scripts/vis/FindED?L=e&PAGEID=20>,
  official 45th general election results <https://www.elections.ca/res/rep/off/ovrGE45/home.html>,
  raw CSV data index
  <https://www.elections.ca/content.aspx?section=res&dir=rep/off/45gedata&document=index&lang=e>.

### Disclosure

- **Network:** read-only HTTPS GETs only to `www.googleapis.com` (fixed host allowlist, path
  under `/civicinfo/v2/`). No other network targets.
- **Secrets:** `google_civic_api_key` / `GOOGLE_CIVIC_API_KEY` is sent only as the `key` query
  parameter to `www.googleapis.com`; it is not written to disk, logged, returned in tool output,
  or included in `source_url` (which is rebuilt without `key`), and is redacted from upstream
  error text.
- **Filesystem / processes:** no files written, no subprocesses, no telemetry.

## Verification (2027-01-02)

- **Docs — verified live:** `https://developers.google.com/civic-information` returned HTTP 200
  (68,953 bytes); the current v2 reference
  `https://developers.google.com/civic-information/docs/v2.md` (last updated 2025-04-30) lists
  only Elections (`electionQuery` GET `/elections`, `voterInfoQuery` GET `/voterinfo`) and
  Divisions (`search` GET `/divisions`). The `voterInfoQuery` reference returned HTTP 200
  (31,220 bytes, last updated 2024-06-26) with the response schema used above. The legacy
  `representativeInfoByAddress` reference URL now returns HTTP 404.
- **Keyless requests — verified live:** `GET https://www.googleapis.com/civicinfo/v2/elections`,
  `GET /voterinfo?address=1600%20Pennsylvania%20Ave%20NW%2C%20Washington%2C%20DC%2020500&electionId=2000`
  and `GET /representatives?address=...` all returned HTTP 403 JSON:
  `{"error":{"code":403,"message":"Permission denied on the service.","status":"PERMISSION_DENIED",...,
  "reason":"ACCESS_DENIED","metadata":{"service":"civicinfo.googleapis.com"}}}`.
- **Invalid key — verified live:** adding `key=INVALID_TEST_KEY` to `/elections`, `/voterinfo`
  and `/representatives` returned HTTP 400 JSON with status `INVALID_ARGUMENT`, message "API key
  not valid. Please pass a valid API key." and reason `API_KEY_INVALID`.
- **Keyed success — documented only:** no valid Civic API key was configured on the test host,
  so successful keyed responses were **not** live-verified. Normalizers follow the official
  documented v2 schemas (and the published legacy Representatives schema).
- **Representatives deprecation — documented from Google announcements:** Google's Civic
  Information API group announced the turndown of `representativeInfoByAddress` and
  `representativeInfoByDivision` for 2025-04-30 (April 2024 notice, March 2025 reminder); a
  2025-05-01 post said "The Representatives API has been turned down" and an April 2026 reply
  repeated that it was turned down in April 2025.
- **Elections Canada — verified live:** `FindED?L=e&PAGEID=20` returned HTTP 503 (retry-after:
  3600) maintenance HTML; official results home `ovrGE45/home.html` returned HTTP 200 and a raw
  results CSV (`.../ovrGE45/62/data_donnees/table_tableau11.csv`) returned HTTP 200 (48,201
  bytes). `open.canada.ca` CKAN API requests were rejected with an HTML "Request Rejected" WAF
  page. No clean keyless JSON API was found; link-only.

## Tests

From the Eva checkout (offline; no network, no real key):

```bash
cd /srv/eva-agent
timeout 300 env UV_CACHE_DIR=/srv/eva-home/cache/uv \
  uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 \
  python -m pytest /srv/eva-market/plugins/elections-desk/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`) plus `hermes_sdk`/`pydantic`; no compiled
dependencies or platform-specific code. Works on NetBSD, FreeBSD, Linux, macOS and Windows
wherever Eva runs.
