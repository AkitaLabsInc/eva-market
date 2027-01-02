# recipe-scout

Eva plugin `recipe-scout` — read-only recipe and cocktail lookup on the public
[TheMealDB](https://www.themealdb.com/) and
[TheCocktailDB](https://www.thecocktaildb.com/) v1 JSON APIs, using their shared
public test key `"1"` in the API path.

## Install

```bash
eva plugins install recipe-scout --enable
# or validate from a checkout:
eva plugins validate /srv/eva-market/plugins/recipe-scout --require-sdk
```

Requires Eva `>=1.1.0`. No Python dependencies beyond the standard library and
`hermes_sdk`; no API-key header, account or settings are required.

## Tools (toolset `recipe-scout`)

| Tool | Arguments | Returns |
|---|---|---|
| `recipe_status` | none | `{ok, plugin, version, test_key, key_note, sources, limits, settings, timeout_seconds, rate_limits, attribution, licence, caveats, notes, config_errors}` — endpoints, public test key and rate-limit notes, timeout, no network |
| `recipe_search` | `query?`, `ingredient?` (at least one), optional `kind` = `meal` \| `cocktail` \| `all` (default `all`) | `{ok, kind, query?, ingredient?, count, total, truncated, results, note?, attribution}`; each result is a summary (below) |
| `recipe_detail` | `id` (1–12 digits), `kind` = `meal` \| `cocktail` (required) | Normalized detail dict (below). `ToolError` `not_found` for unknown ids |
| `recipe_random` | optional `kind` = `meal` \| `cocktail` (default `meal`) | Normalized detail dict from `random.php` |

`recipe_search` requires `query` (name text) or `ingredient`, or both:

- `query` calls `search.php?s=QUERY`; `ingredient` calls `filter.php?i=INGREDIENT`.
- With `kind=all`, both services are queried and the two result lists are
  concatenated (meals first, then cocktails).
- Spaces in `ingredient` become underscores (`chicken breast` →
  `chicken_breast`), matching the documented filter form.
- When both `query` and `ingredient` are given, the name-search records are
  filtered client-side to those whose ingredient list contains that ingredient
  name (case-insensitive exact match after normalizing underscores/spaces); no
  extra request is made.
- No matches is **not** an error: the result is `ok: true`, `count: 0`,
  `results: []` and a `note`.
- Errors are `ToolError` with `reason`: `invalid_query`, `invalid_kind`,
  `invalid_id`, `not_found`, `network`, `rate_limited`, `http`, `too_large`,
  `bad_upstream_response` or `invalid_config`.

### Normalized summary shape (`recipe_search` results)

```json
{
  "kind": "meal",
  "id": "52771",
  "name": "Spicy Arrabiata Penne",
  "category": "Vegetarian",
  "area": "Italian",
  "tags": ["Pasta", "Curry"],
  "image_url": "https://www.themealdb.com/images/media/meals/ustsqw1468250014.jpg"
}
```

```json
{
  "kind": "cocktail",
  "id": "11007",
  "name": "Margarita",
  "category": "Ordinary Drink",
  "alcoholic": "Alcoholic",
  "tags": ["IBA", "ContemporaryClassic"],
  "glass": "Cocktail glass",
  "image_url": "https://www.thecocktaildb.com/images/media/drink/5noda61589575158.jpg"
}
```

- `kind`, `id` and `name` are always present.
- `category`, `area` (meals), `alcoholic` and `glass` (cocktails), `tags` and
  `image_url` are omitted when upstream is null/blank.
- `tags` comes from the upstream comma-separated `strTags` string, cleaned,
  de-duplicated (case-insensitively) and returned as a list.
- Filter responses (`filter.php?i=`) are summary records upstream: cocktail
  filters carry only `idDrink`/`strDrink`/`strDrinkThumb`, and meal filters carry
  `idMeal`/`strMeal`/`strMealThumb` plus `strArea`/`strCountry` (area is often
  null). Those missing fields are simply absent from the normalized summary.
- At most 200 results are returned (`truncated: true`, `total` holds the raw
  count) to keep tool output bounded.

### Normalized detail shape (`recipe_detail`, `recipe_random`)

```json
{
  "kind": "meal",
  "id": "52772",
  "name": "Teriyaki Chicken Casserole",
  "category": "Chicken",
  "area": "Japanese",
  "tags": ["Meat", "Casserole"],
  "instructions": "Preheat oven to 350° F. ...",
  "instructions_truncated": false,
  "ingredients": [
    {"name": "soy sauce", "measure": "3/4 cup"},
    {"name": "water", "measure": "1/2 cup"},
    {"name": "brown sugar", "measure": "1/4 cup"},
    {"name": "ground ginger", "measure": "1/2 teaspoon"},
    {"name": "minced garlic", "measure": "1/2 teaspoon"},
    {"name": "cornstarch", "measure": "4 Tablespoons"},
    {"name": "chicken breasts", "measure": "2"},
    {"name": "stir-fry vegetables", "measure": "1 (12 oz.)"},
    {"name": "brown rice", "measure": "3 cups"}
  ],
  "image_url": "https://www.themealdb.com/images/media/meals/wvpsxx1468256321.jpg",
  "youtube_url": "https://www.youtube.com/watch?v=4aZr5hZXP_s",
  "source_url": "https://www.themealdb.com/meal/52772"
}
```

```json
{
  "kind": "cocktail",
  "id": "11007",
  "name": "Margarita",
  "category": "Ordinary Drink",
  "alcoholic": "Alcoholic",
  "tags": ["IBA", "ContemporaryClassic"],
  "glass": "Cocktail glass",
  "instructions": "Rub the rim of the glass with the lime slice ...",
  "instructions_truncated": false,
  "ingredients": [
    {"name": "Tequila", "measure": "1 1/2 oz"},
    {"name": "Triple sec", "measure": "1/2 oz"},
    {"name": "Lime juice", "measure": "1 oz"},
    {"name": "Salt"}
  ],
  "image_url": "https://www.thecocktaildb.com/images/media/drink/5noda61589575158.jpg",
  "source_url": "https://www.thecocktaildb.com/drink/11007"
}
```

- Ingredients pair `strIngredientN` with `strMeasureN` in order, skipping blank
  ingredient slots: up to **20** slots for meals, **15** for cocktails. Measure
  whitespace is trimmed; a blank measure is omitted (`{"name": "Salt"}`).
- `instructions` has line endings normalized to `\n` and is bounded at **4000
  characters**. If cut, the last character is `…` and `instructions_truncated`
  is `true`; otherwise it is `false`. Empty/missing upstream instructions become
  `""`.
- `image_url` and `youtube_url` (meal `strYoutube`, cocktail `strVideo`) are kept
  only when they are valid `https://` links (protocol-relative `//…` is upgraded
  to `https://`). They are links only — the plugin never fetches them.
- `source_url` is the canonical provider page:
  `https://www.themealdb.com/meal/{idMeal}` or
  `https://www.thecocktaildb.com/drink/{idDrink}` (both verified live HTTP 200 on
  2027-01-02).
- The normalized shape is a stable subset. Upstream fields such as `strCountry`,
  `strMealAlternate`/`strDrinkAlternate`, `strSource`, `strIBA`, non-English
  instruction translations and `dateModified` are not surfaced.

## CLI

```text
eva recipe status [--json]
eva recipe search [QUERY] [--ingredient INGREDIENT] [--kind meal|cocktail|all] [--json]
eva recipe detail ID --kind meal|cocktail [--json]
eva recipe random [--kind meal|cocktail] [--json]
```

- The CLI root is `eva recipe` — no other plugin or built-in command in the Eva
  checkouts claims it (checked statically; `cooklang-recipes` registers no CLI
  root). The `recipe-scout` name is only the plugin id, not a CLI fallback.
- `--kind` is required for `recipe detail` (ids are only unique within each
  service).
- CLI failures exit `1` with an `✗ …` message; success exits `0`. `eva recipe`
  with no subcommand prints usage.

## Data sources and live verification (2027-01-02)

Both services are called with the public test key `"1"` in the v1 path segment
(`https://www.themealdb.com/api/json/v1/1/...` and
`https://www.thecocktaildb.com/api/json/v1/1/...`).

### TheMealDB

| Call | URL | Observed shape (2027-01-02) |
|---|---|---|
| Search by name | `search.php?s=QUERY` | `{"meals": [...]}` full meal records (e.g. 1 hit for `Arrabiata`; 4 for `chicken curry`) |
| Lookup | `lookup.php?i=ID` | `{"meals": [...]}` one full record (e.g. `52772`) |
| Random | `random.php` | `{"meals": [...]}` one full record |
| Filter by ingredient | `filter.php?i=INGREDIENT` | `{"meals": [...]}` summary records: `idMeal`, `strMeal`, `strMealThumb`, `strArea` (nullable), `strCountry` (17 hits for `chicken_breast`) |
| Categories | `list.php?c=list` | `{"meals": [{"strCategory": "Beef"}, ...]}` |
| Unknown search/lookup/filter | — | HTTP 200 with `{"meals": null}` |

Full meal record fields include `idMeal`, `strMeal`, `strCategory`, `strArea`,
`strInstructions`, `strMealThumb`, `strTags` (comma string, nullable),
`strYoutube` (nullable or empty), `strSource` (nullable), `strIngredient1..20`,
`strMeasure1..20` (blanks/null after the last ingredient), `strCountry`,
`strImageSource`, `dateModified`.

### TheCocktailDB

| Call | URL | Observed shape (2027-01-02) |
|---|---|---|
| Search by name | `search.php?s=QUERY` | `{"drinks": [...]}` full drink records (6 hits for `Margarita`) |
| Lookup | `lookup.php?i=ID` | `{"drinks": [...]}` one full record (`11007`) |
| Random | `random.php` | `{"drinks": [...]}` one full record |
| Filter by ingredient | `filter.php?i=INGREDIENT` | `{"drinks": [...]}` summaries: `idDrink`, `strDrink`, `strDrinkThumb` (1 hit for `Vodka`) |
| Unknown search/lookup | — | HTTP 200 with `{"drinks": null}` |
| Unknown filter | — | HTTP 200 with `{"drinks": "no data found"}` — a **string**, treated as empty |

Full drink record fields include `idDrink`, `strDrink`, `strCategory`,
`strAlcoholic`, `strGlass`, `strInstructions`, `strDrinkThumb`, `strTags` (comma
string, nullable), `strVideo` (nullable), `strIngredient1..15`, `strMeasure1..15`,
`strIBA`, `strImageSource`, `dateModified`, plus localized instruction fields
(`strInstructionsDE`, `strInstructionsES`, …) that this plugin ignores.

### Transport

- Production transport is stdlib `urllib` only. Base URLs must be `https://`
  (credentials, query strings and fragments are rejected); no trailing-slash
  duplication.
- User input is encoded with `urllib.parse.urlencode`.
- Requests send `User-Agent: Eva Recipe Scout/0.1 (contact@example.invalid)` and
  `Accept: application/json`, with a per-request timeout
  (`request_timeout_seconds`, 1–120 s, default 15).
- Responses are read with a 4 MiB cap (gzip bodies starting with `\x1f\x8b` are
  decompressed with another 4 MiB check) and must parse as JSON.
- HTTP 429 becomes `ToolError` `rate_limited`; other non-2xx responses become
  `http`; network failures `network`; malformed bodies `bad_upstream_response`.

## Attribution, licence and caveats

- **Attribution** (per both providers' `AGENTS.md`, verified 2027-01-02):
  "Recipe data and imagery: TheMealDB (https://www.themealdb.com/) and
  TheCocktailDB (https://www.thecocktaildb.com/)." Credit both services when
  publishing or displaying results.
- **Public test key `"1"`.** Both projects state the development key is for
  development and educational use; publicly released applications and production
  services should obtain the appropriate access from the provider, and the API
  must not be resold. Check each site's documentation and terms
  (https://www.themealdb.com/documentation,
  https://www.thecocktaildb.com/documentation) before commercial use,
  redistribution or heavy usage.
- **No SLA / rate limits.** Neither provider publishes a numeric rate limit or
  uptime guarantee for the public test key in the material reviewed on
  2027-01-02. Treat calls as best-effort demo access: keep volume low, do not
  batch-scrape, and back off on HTTP 429. This plugin does not implement an
  automatic retry loop.
- **Code licence: MIT.** Recipe records and imagery remain the property of the
  providers and their contributors.
- **Recipes are informational only.** They are not food-safety, nutrition,
  medical or allergen advice. Ingredient lists and measures can be incomplete,
  ambiguous or wrong; the provider page is authoritative. For allergies, check
  every ingredient label and cross-contamination risk — do not treat the absence
  of an allergen in these records as proof it is safe.
- **Do not infer dietary/religious compliance** from a name, category, area or
  tag ("Vegetarian" tags on TheMealDB are contributor-supplied and not
  certified).
- **Preserve measures and instructions.** The providers ask integrators not to
  invent missing quantities or silently substitute ingredients. A filter hit
  does not prove a cook has everything needed — fetch the full recipe.
- **Cooking and alcohol.** The APIs supply no cooking temperatures or storage
  limits; apply ordinary food-safety practice. Cocktail records may be
  alcoholic — label them clearly, do not encourage excessive or underage
  drinking, and offer non-alcoholic alternatives when useful.
- **Images/audio/video are never fetched.** Only validated `https://` URLs are
  returned; the plugin does not download any media.

## Privacy and disclosure

- Explicit calls perform HTTPS GET requests only to the configured base URLs
  (default `www.themealdb.com` and `www.thecocktaildb.com`), with the
  User-Agent above and a bounded timeout.
- No API-key header, account, cookies, telemetry, subprocesses or local file
  writes. Nothing is cached or logged by the plugin.
- There is no hidden fallback host: the only hosts contacted are those in the
  two base-URL settings.

## Settings (`plugins.entries.recipe-scout.settings`)

| Key | Default | Meaning |
|---|---|---|
| `themealdb_base_url` | `https://www.themealdb.com/api/json/v1/1` | Must be `https://` and include the key path segment; trailing `/` stripped |
| `thecocktaildb_base_url` | `https://www.thecocktaildb.com/api/json/v1/1` | Must be `https://` and include the key path segment; trailing `/` stripped |
| `request_timeout_seconds` | `15` | Per-request timeout, clamped 1–120 |

Set with e.g.
`eva config set --force plugins.entries.recipe-scout.settings.request_timeout_seconds 20`.
An invalid base URL is listed in `recipe_status.config_errors` and makes data
calls fail with `ToolError` `invalid_config` (status itself still answers).

## Tests

Offline only — fixtures under `tests/fixtures/` (captured from live responses on
2027-01-02) plus a fake fetcher and monkeypatched `urllib.request.urlopen`; no
test touches the network.

```bash
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/recipe-scout/tests -q
```

## Platform notes

Pure Python standard library (`urllib`, `json`, `gzip`, `re`, `urllib.parse`)
on Linux, macOS, Windows, FreeBSD, NetBSD and Adamantium; no compiled
dependencies, no platform-specific code. Independent of `assets/` artwork:
the plugin runs without any image files.
