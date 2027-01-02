# drug-desk

Eva plugin `drug-desk` — medication information desk: Canadian drug product registry, Canadian shortage reports, U.S. FDA label sections and drug-interaction label text. See `plugin.yaml`.

Tools (`drug-desk` toolset): `drug_status`, `drug_search`, `drug_shortages`, `drug_label`, `drug_interactions`.
CLI: `eva drug status|search|shortages|label|interactions`.

## Sources (verified live 2027-01-02)

| Source | Endpoint | Auth | Notes |
| --- | --- | --- | --- |
| Health Canada DPD | `https://health-products.canada.ca/api/drug/` | none | `drugproduct/?brandname=<name>` or `?din=<8 digits>` (filtered; never the full ~47k dump). `drugproduct/` rows have brand, DIN, company, class, drug_code, last_update_date — no status/ingredients. |
| NLM DailyMed | `https://dailymed.nlm.nih.gov/dailymed/services/v2/spls.json?drug_name=&pagesize=&page=` and `spls/{setid}.xml` | none | Label detail is XML only; `spls/{setid}.json` answered HTTP 415. DailyMed also answers HTTP 406 to `Accept: application/xml` — the plugin sends `Accept: */*` for XML. |
| NLM RxNorm (RxNav) | `https://rxnav.nlm.nih.gov/REST/rxcui.json?name=` and `/rxcui/{cui}/properties.json` | none | Name → RxCUI resolution works. |
| NLM RxNav interactions | `https://rxnav.nlm.nih.gov/REST/interaction/list.json?rxcuis=` | — | **Retired**: returned HTTP 404 `Not found` when probed on 2027-01-02; NLM discontinued drug-drug interaction features on 2024-01-02. Not used. |
| openFDA labels | `https://api.fda.gov/drug/label.json?search=openfda.generic_name:"x" OR openfda.brand_name:"x"&limit=5` | none (key optional, unused) | Used for the `drug_interactions` tool's label text. 240 req/min, 1,000/day per IP without a key. |
| Health Product Shortages Canada | `https://healthproductshortages.ca/api/v1/login` (POST) and `/search` (GET) | free account → `auth-token` header | Replaced drugshortagescanada.ca in January 2026. The old `drugshortagescanada.ca/api/v1/drugshortages` path redirects and answers HTTP 404. Docs: https://healthproductshortages.ca/blog/52. Rate limit 1000 req/hour. |

Live probe caveats (2027-01-02):

- Direct TCP from the Eva host to `health-products.canada.ca` (205.193.192.22) timed out on 443 and 80; DPD paths and payload shapes were confirmed against the live service via a remote fetch instead. `drug_search(source="all")` therefore treats a DPD failure as a per-source error and still returns DailyMed hits.
- The RxNav interaction API's 404 is a plain-text body, not JSON. `drug_interactions` does not call it.

## Configuration

| Setting | Default | Purpose |
| --- | --- | --- |
| `request_timeout_seconds` | 15 | Per-request timeout (1-120 s). |
| `default_search_limit` | 10 | Results per source for `drug_search` when `limit` is omitted (1-25). |
| `shortages_api_email` | `""` | Free healthproductshortages.ca account email. |
| `shortages_api_password` | `""` | Fallback password (plain setting, never displayed). Prefer the `DRUG_DESK_SHORTAGES_PASSWORD` profile secret (`optional_env`), which takes precedence when the setting is empty. |

`drug_shortages` needs both an email and a password. Without them it returns a `ToolError` with `reason: "auth_required"` explaining how to configure the account; a rejected login/token returns `auth_failed`. Credential values are never echoed, logged or returned by `drug_status` (it reports only booleans and the source: `settings` or `environment`).

## Behaviour notes

- `drug_search`: `source` is `all` (default), `canada` (DPD) or `us` (DailyMed). Results are interleaved per source and capped at `limit`. An 8-digit query is treated as a Canadian DIN; with `source="all"` DailyMed is skipped and noted. Zero matches → `ToolError` `not_found`; empty query → `invalid_query`; bad source → `invalid_source`. With `source="canada"|"us"` an upstream failure is raised as the upstream reason (`network`, `http`, …).
- `drug_label`: `query` searches DailyMed and opens the top match (with `matches` listed); `setid` opens a specific label. Sections are plain text from SPL `<text>` nodes (section `<title>` excluded; nested sub-sections included), capped at 1,500 chars per section and 6,000 chars total (`truncated` flags cuts). Returned keys: `boxed_warning`, `indications_and_usage`, `contraindications`, `warnings_and_cautions`, `adverse_reactions`, `drug_interactions`, `dosage_forms_and_strengths`, `description`, `clinical_studies`, `how_supplied`. `dosage_and_administration` is intentionally excluded — no dosing advice is provided. Malformed setid → `invalid_setid`; unknown drug/setid → `not_found`.
- `drug_shortages`: `term` search (or `din=` for an 8-digit query), `limit` 1-50 (default 20), sorted `orderby=id&order=asc` as the API docs require for multi-report pulls. Normalized fields: `id, drug, company, strength, dosage_form, status, type, din, start_date, estimated_end, tier, updated_date`. Search and detail objects expose different key subsets; missing values stay null. HTTP 403 on search → `auth_failed`, 429 → `rate_limited`, `{"error": {"en":…}}` payloads → `bad_upstream_response`.
- `drug_interactions`: accepts `names` **or** `rxcuis` (2-8, not both). Names resolve via RxNorm `rxcui.json?name=` (first ID; extra IDs listed in `rxcui_candidates`); RxCUIs resolve to names via `properties.json`. For each drug, openFDA labels are requested with `limit=5` and the first label that actually has `drug_interactions` (or `drug_interactions_table`) is used; text is stripped of HTML/entities and capped at 1,200 chars. Output entries are `{severity: null, description, drugs: [name], drug, rxcui, source, label_set_id, label_url, kind}` — `severity` is always null because label sections carry no severity grade, and `pairwise_available` is false with an explanatory `note`. Drugs with no label/section are listed in `missing`; if none yield text → `not_found` (or the upstream reason if every request failed).

## Safety and limits

- **Informational only — not medical advice. No dosing advice is provided.** Verify every medication detail with a pharmacist or physician and the official product label or monograph; the label/monograph is authoritative.
- DailyMed is U.S. FDA labeling and may differ from Canadian product monographs.
- Shortage/discontinuation reports are manufacturer-submitted and can lag actual supply — confirm with a pharmacy.
- `drug_interactions` is not a complete interaction checker; it returns label text per drug, not pairwise severity analysis.

## Transport and privacy

- Stdlib `urllib` only: HTTPS, descriptive User-Agent `Eva Drug Desk/0.1 (contact@example.invalid)`, per-request timeout, JSON cap 4 MiB, XML cap 6 MiB. gzip bodies are accepted.
- No telemetry, subprocesses, extra dependencies or local files; no caching (filtered DPD queries keep responses small). Requests go only to the hosts listed above.
- The shortages password is sent only to `healthproductshortages.ca/api/v1/login` as a form field; the resulting token is kept in memory for that call only.

## Tests

Offline tests use an injected fake fetcher or a monkeypatched `urllib.request.urlopen`; no test touches the network. From the Eva checkout:

```
cd /srv/eva-agent
timeout 300 uv run --with pytest --no-project python -m pytest \
  /srv/eva-market/plugins/drug-desk/tests -q
```
