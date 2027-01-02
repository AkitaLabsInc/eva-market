# Test fixtures

Every test in this suite runs offline. Nothing here is fetched at test time.

## Captured from public sources (1 January 2027)

| Fixture | Source | Notes |
|---|---|---|
| `mobdb_tree.json` | `api.github.com/repos/MobilityData/mobility-database-catalogs/git/trees/main?recursive=1` | 22 real entries selected from the Mobility Database catalog tree, including malformed filenames (`-3213-.json`, `-2430.json.json`) and a multi-entity realtime file (`vp-sa-tu`). |
| `mobdb_rt_ttc_2140.json` | `raw.githubusercontent.com/MobilityData/mobility-database-catalogs/main/catalogs/sources/gtfs/realtime/ca-ontario-toronto-transit-commission-gtfs-rt-vp-2140.json` | TTC vehicle-position feed (no `name`/`location`; references static feed 2253). |
| `mobdb_sched_ttc_2253.json`, `mobdb_sched_ttc_732.json` | …`/gtfs/schedule/ca-ontario-toronto-transit-commission-gtfs-*.json` | Static reference (name + location + bbox) for the TTC realtime feed. |
| `mobdb_rt_stm_3345.json`, `mobdb_rt_stm_3346.json`, `mobdb_rt_stm_3347.json` | …`/gtfs/realtime/ca-quebec-stm-gtfs-rt-*.json` | STM alerts / trip updates / vehicle positions (header key `apiKey`, auth type 2). |
| `mobdb_sched_stm_2126.json` | …`/gtfs/schedule/ca-quebec-societe-de-transport-de-montreal-stm-gtfs-2126.json` | STM static feed. |
| `mobdb_rt_translink_sa_3348.json`, `mobdb_rt_translink_3349.json`, `mobdb_rt_translink_3350.json` | …`/gtfs/realtime/ca-british-columbia-translink-vancouver-gtfs-rt-*.json` | TransLink alerts / trip updates / vehicle positions (query `apikey`, auth type 1). |
| `mobdb_sched_translink_1222.json` | …`/gtfs/schedule/ca-british-columbia-translink-vancouver-gtfs-1222.json` | TransLink static feed. |
| `mobdb_rt_canberra_2676.json`, `mobdb_sched_canberra_2675.json` | …/`au-*canberra*` | Realtime feed with query-param auth (`authorization`, auth type 1). |
| `mobdb_sched_abudhabi_1329.json`, `mobdb_sched_sncf_1069.json`, `mobdb_sched_trimet_247.json`, `mobdb_rt_trimet_sa_1709.json` | …/`ae-*`, `fr-*`, `us-oregon-trimet-*` | Name/location/bbox and auth examples. |
| `mobdb_feeds_v2.csv` | `https://files.mobilitydatabase.org/feeds_v2.csv` | Header + 18 real rows (TTC, STM, TransLink, TriMet, SNCF, GO Transit, Abu Dhabi, …) trimmed from the 3.2 MB export. |
| `ttc_vehicles.txt` | `https://gtfsrt.ttc.ca/vehicles/position?format=text` | 17 entities trimmed from the live capture (1 231 entities), keeping a no-trip vehicle, a `FEW_SEATS_AVAILABLE`, a vehicle without occupancy and `STOPPED_AT`/`INCOMING_AT` examples. |
| `ttc_trips_subway.txt` | `https://gtfsrt.ttc.ca/trips/subway?format=text` | 9 entities trimmed from the live capture (73), including one with 14 `stop_time_update`s. |
| `ttc_alerts.txt` | `https://gtfsrt.ttc.ca/alerts/all?format=text` | 6 entities trimmed from 38: 4 classic textproto alerts (4 active, 2 expired) and the file's final 2 **JSON-style** `entity { "id": … }` blocks that mix JSON syntax into textproto. |
| `ttc_bus_alerts.txt` | `https://bustime.ttc.ca/gtfsrt/alerts?debug=true` | 3 entities trimmed from 16 (all without active periods). |
| `mbta_vehicle_positions.pb` | `https://cdn.mbta.com/realtime/VehiclePositions.pb` | A real keyless GTFS-RT protobuf capture (391 vehicles) used to prove the minimal protobuf decoder against real-world bytes. |
| `tfl_line_status.json` | `https://api.tfl.gov.uk/Line/Mode/tube,dlr,overground,elizabeth-line,tram/Status?detail=true` (captured 2 January 2027) | 4 real line objects (Bakerloo good service, Victoria severe + minor delays, Elizabeth line part closure, DLR with a synthetic future planned-closure status and validity periods adjusted to straddle the test clock). |
| `tfl_search_kgx.json` | `https://api.tfl.gov.uk/StopPoint/Search/Kings%20Cross?modes=tube,dlr,overground,elizabeth-line,tram,bus&includeHubs=false&maxResults=5` (captured 2 January 2027) | Real match resolving King's Cross to NaPTAN `940GZZLUKSX`. |
| `tfl_arrivals.json` | `https://api.tfl.gov.uk/StopPoint/940GZZLUKSX/Arrivals` (captured 2 January 2027) | 6 real predictions trimmed from 69, covering Circle, Hammersmith & City and Metropolitan with varied `timeToStation`. |
| `tfl_404.json` | `https://api.tfl.gov.uk/StopPoint/940GZZLUNOPE/Arrivals` (captured 2 January 2027) | Real TfL ApiError 404 shape. |

Captured fixtures were re-serialised as pretty JSON where they came from JSON; field names
and values are unchanged except where a row notes synthetic or clock-adjusted values.

## Synthesised from published schemas

No Transitland, GO, STM or TransLink API keys were available while the plugin was built,
so these fixtures follow the published response schemas and are labelled synthetic:

| Fixture | Schema source |
|---|---|
| `transitland_feeds.json`, `transitland_stops.json`, `transitland_departures.json`, `transitland_rt_alerts.json`, `transitland_error.json` | `https://transit.land/api/v2/rest/openapi.json` (and the REST docs' example JSON). `route_stops` mirrors `server/rest/stop_request.gql`; camelCase GTFS-RT JSON mirrors the GTFS-RT JSON mapping. |
| `go_vehicles.json`, `go_trips.json`, `go_alerts.json` | Metrolinx OpenDataAPI Help samples (`api/V1/Gtfs/Feed/...` → `{"header": {gtfs_realtime_version…}, "entity": []}`), snake_case GTFS-RT JSON. |
| `nominatim_search.json` | Nominatim `format=jsonv2` response shape. |
| `stm_vehicles.pb`, `stm_trips.pb`, `translink_vehicles.pb`, `translink_alerts.pb` | Encoded by `generate_protobuf_fixtures.py` from the official GTFS-Realtime protobuf field numbers (`google/transit` `gtfs-realtime.proto`). Re-run the script to regenerate them deterministically. |

`generate_protobuf_fixtures.py` also documents the exact field numbers used for each
message (`FeedMessage`, `FeedHeader`, `FeedEntity`, `TripUpdate`, `StopTimeUpdate`,
`VehiclePosition`, `Position`, `Alert`, `EntitySelector`, `TranslatedString`).
