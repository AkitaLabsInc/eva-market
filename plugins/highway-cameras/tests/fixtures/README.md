# Test fixtures

Offline fixtures for the highway-cameras test suite. All data is shaped like the real
services and was captured or derived on 2027-01-01 (UTC); nothing in the suite touches the
network.

| File | Provenance |
|---|---|
| `list_page_0.json` | First page (start 0) of a synthetic 2-page capture: full raw records copied from `POST https://511on.ca/List/GetData/Cameras` (`{"draw":1,"start":0,"length":100}`) for camera sites **1, 138, 151, 157**, wrapped with `recordsTotal: 8`. The real feed returns up to 100 rows per page; the reduced page size (4) exercises the paging loop without a 100-record fixture. |
| `list_page_4.json` | Second page (start 4): raw records for camera sites **455, 728, 729, 1291**, same `recordsTotal: 8`. |
| `api_v2_cameras.json` | Hand-built from the JSON sample in the Ontario 511 developer API documentation (`https://511on.ca/help/endpoint/cameras`, `GET /api/v2/get/cameras`) for Ids 455/456, with the stage-host view URL kept on purpose so normalisation to `https://511on.ca/map/Cctv/<id>` is tested. Camera 456 carries one `Disabled` view. |
| `nominatim_barrie.json` | Live `GET https://nominatim.openstreetmap.org/search?q=Barrie,+Ontario&format=jsonv2&limit=1&addressdetails=1&accept-language=en&countrycodes=ca` response (Barrie, Central Ontario). |
| `nominatim_buffalo.json` | Hand-built Nominatim-shaped response for Buffalo, NY (used to test the worldwide retry after the Canada-biased query returns nothing). |
| `nominatim_empty.json` | `[]` — a geocoder miss. |
| `snapshot_455.jpg` | Live JPEG from `GET https://511on.ca/map/Cctv/455` (Ontario 511, Open Government Licence - Ontario). Used as the body for every snapshot download test. |

Camera data is published by Ontario 511 (https://511on.ca) under the Open Government
Licence - Ontario; no Ontario 511 logo is used or implied.
