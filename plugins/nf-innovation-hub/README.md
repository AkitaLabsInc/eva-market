# NF Innovation Hub

Eva plugin `nf-innovation-hub` — a concept front-desk reader for the Niagara Falls
Rankin Innovation Hub (https://nfinnovationhub.ca), built to pitch to the Hub
as their AI-agent front desk. See `plugin.yaml` for the manifest.

## Sources (live-verified 2027-01-02)

| Data | Source |
|---|---|
| Events | `GET /events/` — MEC article cards (`mec-event-article`) parsed with stdlib `html.parser`. The site's `mec/v1` API returns `[]`, so it is deliberately **not** used. |
| Programs | `GET /wp-json/wp/v2/pages?per_page=100` — children of the `/programs/` page (Ignite, Elevate, Bloom by MWM) plus top-level E=STEAM / Blue Ocean Angels pages when present; `apply_url` is the program's apply child page, or `null`. |
| News | `GET /wp-json/wp/v2/media-article` (newest first). |
| Contact | `GET /contact/` parsed live: hours, phone, address, department contacts (`mailto:` links), contact-form categories, socials. |
| Tour | `GET /book-a-tour/` parsed live: spaces, preferred-time options, visible form fields. |
| Search | `GET /wp-json/wp/v2/search`. |

Endpoints, fields and options above were verified against the live site on
2027-01-02 (`/events/`, `/contact/`, `/book-a-tour/`, `/programs/`,
`wp-json/wp/v2/types`, `.../pages`, `.../media-article`, `.../search` all
returned HTTP 200 with the shapes described).

## Tools (toolset `nf-innovation-hub`)

- `hub_status` — site reachability + counts (upcoming events, programs,
  latest news date, `fetched_at`). A failing section reports a null count
  instead of raising.
- `hub_events` — `upcoming_only` (default `true`), `limit` (1–50, default
  10). Fields: `title, url, date_label, starts_at` (ISO America/Toronto or
  `null`), `time_label, venue, excerpt, organizer, image_url`, sorted by
  start date when parseable.
- `hub_programs` — `name, tagline/excerpt, url, apply_url` (or `null`),
  `slug`.
- `hub_contact` — `hours, phone, address, departments[{name, role, email}],
  form_categories, socials[{network, url}]`, all parsed live from `/contact/`.
- `hub_tour` — `booking_url, spaces[], preferred_time_options[],
  form_fields[{name, label, type, required, options?}]`. **Read-only:**
  booking happens on the Hub site; the plugin never submits the form.
- `hub_news` — latest `media-article` posts: `title, date, link, excerpt`.
- `hub_updates` — combined digest for morning briefs: next 3 events +
  latest 3 news + `fetched_at` (partial results reported, never invented).
- `hub_search` — wp-json site search: `query`, `limit`.

CLI: `eva nf-innovation-hub status|events|programs|contact|tour|news|updates|search`
with `--json` on **every** subcommand. `events` takes `--limit` and
`--upcoming-only`/`--no-upcoming-only`; `news` and `search` take `--limit`;
`search` takes a positional query.

## Settings, caching and errors

- `cache_ttl_seconds` (int, default 300; 0 disables): parsed pages are cached
  in profile plugin state. A failed refresh with an expired cache serves the
  last reading labelled `stale=true` with `cache_error`.
- `request_timeout_seconds` (int, default 20, range 1–120).
- Failures return clean `ToolError` reasons (`network`, `http`, `not_found`,
  `rate_limited`, `refused`, `too_large`, `bad_upstream_response`,
  `invalid_query`, `invalid_limit`, …). Missing data is reported as an empty
  list / `null` with a note — events, programs and contacts are never invented.

## Privacy and disclosure

- **No staff names or emails are hardcoded anywhere** (code, tests or docs):
  department contacts are parsed live from `/contact/` at fetch time, and the
  offline tests use invented `example.org` people.
- Read-only HTTPS GETs to the single allowed host `nfinnovationhub.ca` only
  (`allowed_hosts={nfinnovationhub.ca}`, enforced before every request),
  through Eva's HttpService with a guarded stdlib fallback. Tool arguments
  never carry URLs. No API keys, accounts, telemetry, subprocesses or
  background polling.
- The plugin **never submits forms**: tour booking and contact messages
  happen on the Hub site.

## Tests

Offline fixture tests (synthetic MEC-card HTML + wp-json payloads, no network):

```
cd /srv/eva-market/plugins/nf-innovation-hub && HERMES_HOME=/srv/eva-home/cache/scratch/skillcheck/home PYTHONPATH=/srv/eva-agent uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 pytest -q tests
```
