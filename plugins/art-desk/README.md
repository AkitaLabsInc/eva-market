# art-desk

Eva plugin `art-desk` — keyless museum collection discovery across the Met Collection API,
the Art Institute of Chicago Artworks API and the Cleveland Museum of Art Open Access API.
Toolset `art-desk`; CLI `eva art status|search|detail`. See `plugin.yaml` for the manifest.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `art_status` | none | Sources, endpoints, coverage, limits, live-verification notes and licensing notes. No network. |
| `art_search` | `query` (1-200 chars), `source?` (`met` \| `aic` \| `cleveland` \| `all`, default `all`), `limit?` (1-25, default 10) | `{ok, query, source, limit, count, partial, results, sources, errors, notes, attribution, fetched_at}`. Each result: `{source, id, title, artist, date, medium, department, classification, public_domain, image_url, object_url}`. |
| `art_detail` | `source` (`met` \| `aic` \| `cleveland`), `id` (numeric id string) | Same normalized fields plus `credit_line`, `dimensions`, `classification`, `accession_number`, source extras and `license_note`, with `image_url`, `image_url_full` (Met) and `object_url`. |

- `id` is always returned as a string (Met `objectID`, AIC `id`, Cleveland `id`).
- `limit` is the maximum total results; results from `all` are merged round-robin across
  `met`, `aic`, `cleveland` and trimmed to `limit`.
- Per-source failures are reported in `errors` with `partial: true`; other sources' results
  are kept. When every requested source fails (or the only requested source fails), the tool
  returns a `ToolError` (`reason: all_sources_failed` for multi-source calls, or the source's
  own reason/status for single-source calls).
- The Met search API returns object IDs only, so `art_search` fetches
  `/v1/objects/{objectID}` details for at most the top **8** hits per call (bounded). Extra
  IDs are noted; 404 detail records are skipped with a note; other detail errors are listed
  in `errors`.

## CLI

```
eva art status [--json]
eva art search <query> [--source met|aic|cleveland|all] [--limit N] [--json]
eva art detail <source> <id> [--json]
```

Errors exit 1 with `✗ ...`. The CLI root `art` was checked statically on 2027-01-02 against
Eva's built-in commands and eva-market plugin CLI roots and does not conflict; no
`eva art-desk` fallback alias is needed.

## Endpoints (live-verified 2027-01-02 UTC)

- **Met Collection API**
  - Search: `https://collectionapi.metmuseum.org/public/collection/v1.1/search?q=&hasImages=true&offset=0&limit=`
    returned HTTP 200 `{total, objectIDs}` (e.g. `q=Monet&hasImages=true` → `total: 100`,
    IDs; `offset=98&limit=5` returned the last 2 IDs; `limit` is documented as max 500).
  - **The legacy `/public/collection/v1/search` was retired on 2026-10-01 and now returns
    HTTP 410** with a `replacement: /public/collection/v1.1/search` message. The plugin uses
    v1.1 only.
  - Object: `https://collectionapi.metmuseum.org/public/collection/v1/objects/{objectID}`
    returned HTTP 200 (e.g. `437980`, Van Gogh's *Cypresses*); a missing id returned HTTP
    404 `{"message": "ObjectID not found"}`.
- **Art Institute of Chicago API**
  - Documented endpoints: `https://api.artic.edu/api/v1/artworks/search?q=&limit=&page=&fields=...`
    and `https://api.artic.edu/api/v1/artworks/{id}?fields=...`; image URLs are built as
    `config.iiif_url + "/" + image_id + "/full/400,/0/default.jpg"`, object URLs as
    `{website_url}/artworks/{id}` (defaults `https://www.artic.edu/iiif/2` and
    `https://www.artic.edu`).
  - **Live caveat:** on 2027-01-02 every request to `api.artic.edu` and `www.artic.edu` from
    this host returned **HTTP 403 with a Cloudflare "Just a moment..." bot challenge**,
    including from a real browser. The `fields` parameter and `config.iiif_url` shape follow
    the documented AIC API v1 schema but could not be live-confirmed. Calls return per-source
    errors/partial results, and `art_search` with `source=all` still returns Met and
    Cleveland results.
- **Cleveland Museum of Art Open Access API**
  - Search: `https://openaccess-api.clevelandart.org/api/artworks/?q=&limit=&has_image=1`
    returned HTTP 200 `{info: {total, parameters}, data: [...]}` (full records, including
    `share_license_status`, `images.web.url`, `url`, `creators[].description`,
    `technique`, `department`, `type`, `creditline`, `measurements`).
  - Detail: `https://openaccess-api.clevelandart.org/api/artworks/{id}` returned HTTP 200
    `{data: {...}}`; a missing id returned HTTP 404 `{"detail": "Artwork not found"}`.

Production code uses only the Python standard library (`urllib`) — HTTPS GETs with a
descriptive `User-Agent` (`Eva Art Desk/0.1 ... contact@example.invalid`), per-request
timeout (default 15 s, 5-60) and a 4 MiB response cap. No keys, telemetry, subprocesses,
disk writes or image downloads.

## Attribution and licensing

- **Always cite the `object_url`** for every artwork shown; image URLs are references only.
- Open access varies **per object**:
  - Met: `isPublicDomain=true` is Met Open Access (CC0); otherwise rights may be held by
    others.
  - AIC: `is_public_domain=true` is public domain (AIC publishes those images under CC0);
    otherwise check the object page.
  - Cleveland: `share_license_status=CC0` is Open Access; any other value (e.g.
    `Copyrighted`) is not.
- The plugin surfaces a `license_note` on `art_detail`; check the object page before reusing
  an image or text.

## Tests

Offline only (fake fetcher / monkeypatched `urlopen`):

```
cd /srv/eva-agent && timeout 300 uv run --with pytest --no-project python -m pytest /srv/eva-market/plugins/art-desk/tests -q
```
