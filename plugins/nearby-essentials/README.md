# nearby-essentials

Eva plugin `nearby-essentials` — nearby public infrastructure lookup through the keyless OpenStreetMap Overpass API. Three tools on the `nearby-essentials` toolset (`nearby_status`, `nearby_categories`, `nearby_search`) and `eva nearby status|categories|search`. Tests: `uv run --with pytest --no-project python -m pytest /path/to/eva-market/plugins/nearby-essentials/tests -q`.

## Endpoints and policy

- Primary: `POST https://overpass-api.de/api/interpreter` with form field `data=<Overpass QL>`.
- Fallback: `POST https://overpass.kumi.systems/api/interpreter`, attempted at most once only if the primary fails (network, timeout, HTTP 429 or 5xx).
- User-Agent: `Eva Nearby Essentials/0.1`; `Accept: application/json`; `Content-Type: application/x-www-form-urlencoded`.
- Query timeout 25 s (`[out:json][timeout:25]`); HTTP timeout default 25 s (setting `request_timeout_seconds`); response cap 8 MiB.
- Radius 100–5000 m (default 700); limit 1–50 (default 20); Overpass is asked for at most 50 candidates (`out center 50`), then results are sorted by Haversine distance and trimmed.
- No external names or URLs are accepted as arguments: the QL query contains only validated numbers and a fixed allowlisted category tag pair.

Overpass is a shared, best-effort community service with no keyless quota. Keep radii small, do not poll or bulk-harvest, and back off on HTTP 429/504. Live probe 2027-01-02: the primary returned HTTP 200 for a 500 m pharmacy query around Toronto (43.6532, -79.3832), 9 elements; the kumi.systems mirror returned HTTP 504 "server is probably too busy" at probe time, so it is only a best-effort fallback.

## Categories and OSM tags

`hospital` (`amenity=hospital`), `clinic` (`amenity=clinic`), `pharmacy` (`amenity=pharmacy`), `aed` (`emergency=defibrillator` — Taginfo probe 2027-01-02 showed ~183,701 uses for `emergency=defibrillator` and 0 for `emergency=aed`), `fire_station`, `police`, `toilets`, `drinking_water`, `playground` (`leisure=playground`), `charging_station`, `shelter`, `bicycle_repair` (`amenity=bicycle_repair_station`).

## Results

`nearby_search` returns `{ok, query, count, candidates, results, endpoint, fallback_used, http_attempts, attribution, caveats, note}`. Each result is `{osm_type, osm_id, name, category, lat, lon, address_short, phone, opening_hours, wheelchair, website, osm_url, distance_m}`; ways and relations use Overpass `center` coordinates and missing fields are `null`.

## Attribution and caveats

Data is © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0 — attribution is required and share-alike applies to derived databases (https://www.openstreetmap.org/copyright). Coverage, names, phone numbers, opening hours and accessibility tags vary and may be missing or stale; `aed` does not mean a defibrillator is present or working, and `charging_station` does not report live occupancy. This is not an emergency service — call local emergency numbers. Code is MIT licensed.
