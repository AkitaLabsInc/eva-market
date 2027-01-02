# food-facts

Eva plugin `food-facts` — packaged-food lookup by barcode and product search on
[Open Food Facts](https://world.openfoodfacts.org), keyless, with **no API key**.

## Install

```bash
eva plugins install food-facts --enable
# or from a checkout:
eva plugins validate /srv/eva-market/plugins/food-facts --require-sdk
```

Requires Eva `>=1.1.0`. No Python dependencies beyond the standard library and
`hermes_sdk`; no API key, account or settings are required.

## Tools (toolset `food-facts`)

| Tool | Arguments | Returns |
|---|---|---|
| `food_status` | none | `{ok, plugin, version, keyless, sources, limits, settings, timeout_seconds, licence, caveats, notes}` — endpoints, limits, timeout, attribution/licence, no network |
| `food_product` | `barcode` (8–14 digits) | Normalized product dict (below). `ToolError` with `reason: "invalid_barcode"` or `"not_found"` on failure |
| `food_search` | `query`, optional `page` (1–1000), optional `limit` (1–20) | `{ok, query, page, limit, count, page_count, results, attribution}`; each result is `{barcode, name, brand, quantity, categories, nutriscore_grade, image_url}` |

`food_product` barcodes may include spaces or hyphens (`3017-6204-22003`);
they are stripped before validation. Leading zeros are preserved.
`food_search` uses the plugin setting `default_search_limit` (default 10) when
`limit` is omitted.

### Normalized product shape

```json
{
  "barcode": "3017620422003",
  "name": "Nutella",
  "brand": "Ferrero, Nutella",
  "quantity": "400 g e",
  "categories": ["Desserts", "Cocoa and hazelnuts spreads", "Confectionary based spreads"],
  "ingredients_text": "sugar, palm oil, HAZELNUTS (13%), ...",
  "allergens": ["milk", "nuts", "soybeans"],
  "traces": [],
  "nutriscore_grade": "e",
  "nutriscore_score": 31,
  "nova_group": 4,
  "nutri_score_data_quality": "complete",
  "nutriments_per_100g": {
    "energy_kj": 2252,
    "energy_kcal": 539,
    "fat_g": 30.9,
    "saturated_fat_g": 10.6,
    "carbohydrates_g": 57.5,
    "sugars_g": 56.3,
    "fiber_g": 0,
    "proteins_g": 6.3,
    "salt_g": 0.107,
    "sodium_g": 0.0428
  },
  "labels": ["Vegetarian", "No gluten", "Triman"],
  "countries": ["Belgium", "France", "Germany", "Luxembourg"],
  "serving_size": null,
  "image_url": "https://images.openfoodfacts.org/images/products/301/762/042/2003/front_en.879.400.jpg",
  "source_url": "https://world.openfoodfacts.org/product/3017620422003"
}
```

- Scalar fields missing upstream are `null`; list fields missing upstream are `[]`.
- `nutriscore_grade` is only `a`–`e` (values such as `unknown` or
  `not-applicable` become `null`). `nova_group` is only `1`–`4`.
- Numeric values are parsed defensively: numeric strings, comma decimals
  (`"12,5"`) and stray whitespace are accepted; unparseable values become `null`.
- `name` prefers `product_name`, then `product_name_en`, then any other
  `product_name_<lang>`; `ingredients_text` likewise falls back to
  `ingredients_text_en` and then `ingredients_text_<lang>`.
- `image_url` is only populated for `https://` URLs (protocol-relative `//…`
  is upgraded); other schemes become `null`.
- `nutri_score_data_quality` is **derived** by this plugin (Open Food Facts has
  no single field for it in the selected projection): an explicit
  `nutri_score_data_quality` value from upstream is used if present, otherwise
  `"complete"` when all seven core per-100g values (energy, fat, saturated fat,
  carbohydrates, sugars, proteins, salt) are present, `"partial"` when some are,
  and `"missing"` when none are.

## CLI

```text
eva food status  [--json]
eva food product BARCODE [--json]
eva food search QUERY [--page N] [--limit N] [--json]
```

CLI failures exit `1` with an `✗ …` message (invalid barcode, unknown product,
network/HTTP errors); success exits `0`. `eva food` prints usage.

## Data sources and endpoint choice

- **Product lookup**: Open Food Facts product API v2, field-filtered:
  `GET https://world.openfoodfacts.org/api/v2/product/{barcode}.json?fields=code,product_name,product_name_en,brands,quantity,categories,ingredients_text,ingredients_text_en,allergens,traces,nutriscore_grade,nutriscore_score,nova_group,nutriments,image_url,countries,labels,serving_size`
  — verified live 2027-01-02: `fields` accepts a comma-separated projection and
  returns only those keys; found records carry `status: 1` / `"product found"`,
  unknown or invalid codes return HTTP 200 with `status: 0` /
  `"no code or invalid code"`.
- **Search**: Open Food Facts **Search-a-licious**,
  `GET https://search.openfoodfacts.org/search?q=&page_size=&page=` — verified
  live 2027-01-02 (HTTP 200 JSON with `hits`, `count`, `page`, `page_size`,
  `page_count`). The legacy `https://world.openfoodfacts.org/cgi/search.pl?...`
  endpoint was **not** chosen: on the same probe it answered HTTP 503 HTML, and
  Open Food Facts documents Search-a-licious as the search service. `count`
  is capped by the service's result window (observed 10000 with
  `is_count_exact`).
- Search hits carry tags (`en:peanut-butters`) and brand lists
  (`["xx:nutella"]`); normalization strips the `xx:`/`en:` language prefixes,
  joins brand lists with commas, and replaces hyphens in category tag slugs
  with spaces.
- `page_size` max is 20 per call; `page` is clamped to 1–1000. Query text is
  limited to 256 characters. Response bodies are capped at 4 MiB; optional
  gzip responses are decoded before JSON parsing.

## Attribution, licence and caveats

- **Open Food Facts data is ODbL 1.0** (Open Database License): attribute Open
  Food Facts and its contributors (https://world.openfoodfacts.org) and
  share-alike any derived database.
- **Images are CC BY-SA**: attribution and share-alike required.
- **This plugin's code is MIT.**
- **Crowd-sourced, not authoritative.** Open Food Facts records are contributed
  by volunteers; coverage varies widely by country and product, and records can
  be incomplete, outdated or wrong. Treat missing fields as unknown, not as
  absent in the product.
- **Allergens and nutrition are informational only.** Do not use
  `allergens`/`traces`/nutrient values for medical or allergy decisions — the
  package label is authoritative. Nutri-Score and NOVA values may lag the
  current formula/edition.
- No health, medical or dietary advice is provided.

## Privacy and disclosure

- Explicit calls perform HTTPS GET requests to `world.openfoodfacts.org` and
  `search.openfoodfacts.org` only, with User-Agent
  `Eva Food Facts/0.1 (contact@example.invalid)` and a request timeout
  (`request_timeout_seconds`, 1–120 s, default 15).
- No API keys, accounts, cookies, telemetry, subprocesses or local file writes.
  Nothing is cached or logged by the plugin.

## Settings (`plugins.entries.food-facts.settings`)

| Key | Default | Meaning |
|---|---|---|
| `request_timeout_seconds` | `15` | Per-request timeout, clamped 1–120 |
| `default_search_limit` | `10` | Page size when `food_search` omits `limit`, clamped 1–20 |

Set with e.g. `eva config set --force plugins.entries.food-facts.settings.request_timeout_seconds 20`.

## Tests

Offline only — fixtures under `tests/fixtures/` plus a fake fetcher or
monkeypatched `urllib.request.urlopen`; no test touches the network.

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/food-facts/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`, `gzip`, `re`, `urllib.parse`)
on Linux, macOS, Windows, FreeBSD, NetBSD and Adamantium; no compiled
dependencies, no platform-specific code.
