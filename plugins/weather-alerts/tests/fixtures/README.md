# Offline test fixtures

Every file here is a real response shape from the official public feeds, captured on
2027-01-01 between 22:30 and 22:45 UTC. Tests never touch the network; HTTP is served
from these payloads by an in-memory fake.

| File | Upstream request | Notes |
|---|---|---|
| `nws_active_ak.json` | `GET https://api.weather.gov/alerts/active?area=AK` | Trimmed to four features (Severe Winter Storm Watch, Severe Winter Storm Warning, Moderate Winter Weather Advisory, Extreme Blizzard Warning); envelope keys unchanged. |
| `nws_active_nd.json` | `GET https://api.weather.gov/alerts/active?area=ND` | Full response (two Moderate Special Weather Statements). |
| `nws_active_empty_ny.json` | `GET https://api.weather.gov/alerts/active?area=NY` | Full empty `FeatureCollection` (no active alerts in NY at capture time). |
| `nws_point_socal.json` | `GET https://api.weather.gov/alerts/active?point=34.05,-117.5` | Full response (Wind Advisory, Flash Flood Warning, Flood Watch). |
| `nws_alert_detail.json` | `GET https://api.weather.gov/alerts/urn:oid:2.49.0.1.840.0.f09199cdb7a644d3e547ed46bba608bffdb07d24.001.1` | Full single `Feature` used by `alert_detail`. |
| `nws_problem_bad_area.json` | `GET https://api.weather.gov/alerts/active?area=ZZ` (HTTP 400) | NWS problem+json body. |
| `nws_problem_invalid_point.json` | `GET https://api.weather.gov/alerts/active?point=invalid` (HTTP 400) | NWS problem+json body; also stands in for the HTTP 400 NWS returns for points outside US coverage. |
| `eccc_province_on.json` | `GET https://api.weather.gc.ca/collections/weather-alerts/items?f=json&province=ON` | Full response: one `ended` and one `continued` special weather statement for Ontario. |
| `eccc_province_empty.json` | `GET https://api.weather.gc.ca/collections/weather-alerts/items?f=json&province=ZZ` | Full empty OGC `FeatureCollection`. |
| `eccc_bbox_parry_sound.json` | `GET https://api.weather.gc.ca/collections/weather-alerts/items?f=json&bbox=-80.1556,44.9471,-79.6556,45.4471` | Full response: one `continued` polygon covering 45.1971, -79.9056. |
| `eccc_alert_detail.json` | `GET https://api.weather.gc.ca/collections/weather-alerts/items/2217080341281030701202612300503_fea1-1217?f=json` | Full single `Feature` used by `alert_detail`. |

All requests used the plugin's `User-Agent` header. Feature geometries are the publishers'
own polygons; no values were invented. The NWS GeoJSON `FeatureCollection` and
`Feature` shapes and the ECCC OGC API Features shapes (with `numberMatched`,
`numberReturned`, `links`, `timeStamp`) are exactly as served.
