# travel-safe

Eva plugin `travel-safe` — UK FCDO government travel advice through the keyless GOV.UK Content API (toolset `travel-safe`). See `plugin.yaml` for the full manifest.

## Tools

| Tool | What it does |
| --- | --- |
| `travel_status` | Offline status: sources, coverage, other-government links, timeout, limits and caveats. No network call. |
| `travel_countries` | Searchable index of FCDO travel advice pages. Optional `query` (matched locally against name, slug, title and FCDO synonyms) and `limit` (1–200, default 50). Returns `{slug, name, url}` alphabetically. |
| `travel_advice` | Full advice page for a country slug or name/synonym: `updated`, `reviewed_at`, official `alert_status`, quoted `warnings_hint`, `summary_short` and all `sections` (plain text capped at 2000 chars each, with `text_length`, `text_truncated` and official section URL). |
| `travel_warnings` | Exact quoted `advise against` / `warning` excerpts from the Warnings/insurance (or Summary) and Safety and security sections, plus official `alert_status` flags. No risk score is invented; `ToolError` when nothing is found. |

`source_url` on advice/warnings is the official GOV.UK page that prevails over any cached or quoted text.

## CLI

```text
eva travel status [--json]
eva travel countries [--query TEXT] [--limit N] [--json]
eva travel advice COUNTRY [--json]
eva travel warnings COUNTRY [--json]
```

`eva travel` did not collide with any core command or other plugin CLI root (checked 2027-01-02). If a future plugin claims `travel`, the same commands can be registered under `travel-safe`. CLI failures print `✗ …` and exit 1.

## Source (verified live 2027-01-02)

**UK FCDO travel advice via the GOV.UK Content API** — public, read-only, no API key, HTTPS:

- Index: `GET https://www.gov.uk/api/content/foreign-travel-advice` returned HTTP 200 JSON (~302 KB) with `links.children` = 226 country pages. Each child has `base_path` (`/foreign-travel-advice/<slug>`), `title` (`"<Country> travel advice"`), `web_url`, `public_updated_at` and `details.country {name, slug, synonyms}`.
- Country: `GET https://www.gov.uk/api/content/foreign-travel-advice/<slug>` returned HTTP 200 JSON with `details.parts[] {slug, title, body}` where `body` is HTML. Live France returned five parts: `warnings-and-insurance` ("Warnings and insurance"), `entry-requirements`, `safety-and-security`, `health`, `getting-help` (some countries add `regional-risks`). The older `Summary` slug is still handled if present. `details.alert_status` is the **official structured FCDO alert flag list** — Russia returned `["avoid_all_travel_to_whole_country"]`, Ukraine returned `["avoid_all_travel_to_parts", "avoid_all_but_essential_travel_to_parts"]`, France returned `[]`. Timestamps come from `details.updated_at` / `details.reviewed_at` / `public_updated_at`.
- Unknown slugs return HTTP 404. Responses carried `cache-control: max-age=10, public` and no RateLimit headers. No published numeric rate limit was found on the API docs page; the plugin makes one or two requests per tool call with no cache, so keep usage modest.

### Other governments (link-only)

- **US State Department:** the RSS feed `https://travel.state.gov/_res/rss/TAsTWs.xml` returned HTTP 200 `text/xml` (~561 KB, 218 items, newest `pubDate` 2027-01-01); the advisories HTML page returned HTTP 403 to a non-browser client. A clean keyless RSS feed exists, but it is US-specific and not integrated here; `travel_status` reports the link/RSS.
- **Canada:** `https://travel.gc.ca/travelling/advisories` resolved in DNS but the HTTPS connection timed out from this host when verified 2027-01-02; no keyless API was verified. Link-only in `travel_status`.

## Country lookup

- A slug-like input (e.g. `france`, `usa`, `south-korea`, or a name that slugifies cleanly such as `South Korea` → `south-korea`, `Côte d'Ivoire` → `cote-d-ivoire`) is fetched directly with one request.
- Otherwise (e.g. `United States`, `UAE`, `Dubai`, `America`, `Korea, DPR (North Korea)`) the FCDO index is fetched and matched by exact slug, exact name/title, exact synonym, folded slug, then partial name/synonym match. Multiple matches (e.g. `korea`) return a `ToolError` reason `ambiguous` listing the candidates; no match returns `not_found` with a hint to use `travel_countries`.

## HTML to text

Section bodies are converted with `html.parser.HTMLParser` (`convert_charrefs=True`, so `&amp;`, `&nbsp;`, `&#163;` and similar are decoded). Block elements (`p`, `div`, `li`, `h1`–`h6`, `tr`, `br`, …) become paragraph breaks; scripts, styles, templates and SVG are dropped; inline tags (`a`, `abbr`, `strong`, …) keep their text and lose their markup and attributes. Each section's `text_short` is capped at 2000 characters (cut at a word boundary with `…`); `text_length` and `text_truncated` record the full length. `summary_short` is the first 500 characters of the first `summary` or `warnings-and-insurance` part.

## Warnings extraction

`travel_warnings` scans only the `Summary` / `Warnings and insurance` and `Safety and security` sections and returns paragraphs (or exact excerpts around the match when a paragraph is over 600 characters, marked with `…`) that contain:

- `advise against`, `advises against`, `advised against`, `advising against` → `kind: "advisory"`, `matched_terms` includes `"advise against"`.
- `warning` / `warnings` → `kind: "warning"` (if the paragraph has no advisory wording).

Up to 12 excerpts are returned, advisories first; `advisory_count`, `warning_count` and `excerpts_truncated` describe what was found. `alert_status` carries FCDO's official structured flag (`official_alert: true` when non-empty). Generic mentions such as "without warning" or "warning signs" are quoted as `kind: "warning"` context only — they are **not** advisories, and the plugin invents no risk score or classification. If there is no official flag and no matching wording, the tool returns `ToolError` reason `no_warnings`.

## Settings

- `request_timeout_seconds` — 1–60 (default 15).

No API keys. No cache, telemetry, subprocesses or extra dependencies; production uses only the standard library (`urllib`, `html.parser`).

## Caveats

- **Written for UK nationals.** FCDO advice is for British citizens travelling from the UK; other nationalities must check their own government's advice (US State Department and Global Affairs Canada links are in `travel_status`).
- **Advice changes.** Check `updated`/`reviewed_at`; the official GOV.UK page (`source_url`) prevails. The plugin fetches live each call but cannot know about changes made after the fetch.
- **Not legal, medical or insurance advice.** `warnings_hint` is quoted wording from the summary section; `alert_status` is the official FCDO flag; keyword excerpts are context only.
- **Text is abridged.** Links, formatting and attached documents are dropped from section text, and each section is capped at 2000 characters — open `section.url` for the full official text.
- **US and Canada sources are link-only.** No clean keyless API for Canada was verified, and the US RSS feed is US-specific and not normalised by this plugin.

## Tests

```sh
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/travel-safe/tests -q
```

Tests are offline: store tests inject a fake fetcher, and end-to-end/CLI tests monkeypatch `urllib.request.urlopen`.
