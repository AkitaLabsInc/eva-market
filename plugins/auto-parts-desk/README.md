# auto-parts-desk

Eva plugin `auto-parts-desk` — parts lookup and retailer search links (toolset `parts`, CLI `eva parts`). See `plugin.yaml` for the manifest.

## Tools

| Tool | What it does |
|---|---|
| `parts_status` | Markets, retailer link builders, verification notes and caveats (no network). |
| `parts_search` | Searches Amazon.ca / Amazon.com and returns normalized listings. |
| `parts_links` | Builds verified retailer search links for a part number and/or keywords. |

CLI: `eva parts status|search|links`.

## parts_search

- `query` (required), `market` (`ca`, `com`, `both` default), `limit` 1–10 per market (default 10), optional `min_price` / `max_price` (client-side, displayed price, no FX conversion).
- Each result: `{market, asin, title, price, currency, rating, review_count, url}` — nullable fields are `null`; `url` is always `https://www.amazon.ca/dp/{ASIN}` or `https://www.amazon.com/dp/{ASIN}`. Sponsored results are kept; duplicate ASINs are dropped.
- One market failing returns the other market's results with `partial: true`, `errors: [{market, reason, message, search_url}]` and `search_urls`.
- Every requested market failing returns a **ToolError** (`reason: amazon_unavailable`) whose details carry `search_urls` and `errors` — open the URL in a browser.
- Amazon may serve HTTP 403/429/503, a `bm-verify` interstitial/captcha, or different markup. Failures are reported honestly, never fabricated.
- Short in-process cache (`cache_ttl_seconds`, default 120) keeps repeat searches polite; one request per market per search.

## parts_links

Builds `{retailer, url}` links for Amazon.ca, Amazon.com, eBay.ca, eBay.com, RockAuto, AutoZone, NAPA Canada, O'Reilly Auto Parts, Canadian Tire and PartSource. Optional `year`, `make`, `model` are appended to the keywords; RockAuto uses part-number search when `part_number` is given, otherwise `catalog/{make},{year},{model}` (or the catalog root). Links only — no pages are fetched for these retailers.

### Verification notes (2027-01-02)

| Retailer | Pattern | Verification |
|---|---|---|
| Amazon.ca / Amazon.com | `/s?k=` | Live 200 HTML with browser-like UA (~2.0 MB / ~1.1 MB); may block/captcha later. |
| AutoZone | `/searchresult?searchText=` | Live results. |
| Canadian Tire | `/en/search-results.html?q=` | Live results (79 for `brake pads`). |
| PartSource | `/search?q=` | Live results (3,454 for `brake pads`). |
| RockAuto | `/en/partsearch/?partnum=` and `/en/catalog/{make},{year},{model}` | Live 200. |
| eBay.ca / eBay.com | `/sch/i.html?_nkw=` | Canonical pattern confirmed from indexed links; verification host got an eBay error page (bot block). Link-only. |
| NAPA Canada | `/en/search?text=` | Pattern confirmed from napacanada.com's own search links; Cloudflare blocked automated result checks. Link-only. |
| O'Reilly Auto Parts | `/search?q=` | Pattern confirmed from indexed links; Access Denied to automated probes. Link-only. |
| PartsAvatar.ca | — | Site search resolves to category slugs; no stable keyword URL verified, so omitted. |

## Caveats

- No free, keyless OEM part-catalog API was verified. OEM catalogs are make-specific and usually gated or licensed; verify fitment against the OEM part number, VIN or a dealer.
- Prices, currency, availability and sellers change constantly; search results include sponsored placements. Amazon may localize currency by IP (Amazon.com returned CAD prices from the verification host).
- Amazon search pages are read only for user-requested parts research. This plugin is not affiliated with Amazon, uses no affiliate links, never buys, never logs in, never stores credentials, and applies no telemetry or subprocesses.
- Amazon's Conditions of Use apply. Keep requests occasional; the plugin caches briefly and fetches at most one page per market per search.

## Tests

Offline only (synthetic + trimmed real Amazon markup fixtures; monkeypatched `urlopen` / fake fetcher):

```
cd /srv/eva-agent && uv run --no-project --with pytest --with pydantic --python /usr/pkg/bin/python3.14 python -m pytest /srv/eva-market/plugins/auto-parts-desk/tests -q
```
