# Test fixtures — documented feed shapes

These fixtures are **hand-built, trimmed examples** of the two official feeds this plugin
reads. They are not live captures: values are chosen to exercise the parsers and the matcher
and match the field names, types and quirks documented for each feed. Every value that the
live feeds publish as a string is a string here too.

## `cbp_waittimes.json`

Shape of `GET https://bwt.cbp.gov/api/waittimes` (US CBP Border Wait Times):

- a JSON **array** of port objects;
- `port_number`, `border` (`"Canadian Border"` / `"Mexican Border"`), `port_name`,
  `crossing_name` (may be `""` or have trailing spaces), `hours`, `date` (`M/D/YYYY`),
  `time` (`HH:MM:SS`, local to the port), `port_status` (`Open` / `Closed`),
  `construction_notice`;
- three lane groups, each an object with `maximum_lanes` and one object per lane type:
  - `passenger_vehicle_lanes`: `standard_lanes`, `NEXUS_SENTRI_lanes`, `ready_lanes`
  - `commercial_vehicle_lanes`: `standard_lanes`, `FAST_lanes`
  - `pedestrian_lanes`: `standard_lanes`, `ready_lanes`
- every lane object carries `update_time` (`At 5:00 pm EST`), `operational_status`
  (`no delay`, `delay`, `Lanes Closed`, `N/A`, `Update Pending`), `delay_minutes`
  (numeric string, `""` when not reported) and `lanes_open` (numeric string, `""`).
- `maximum_lanes` may be `"N/A"`.

## `cbsa_bwt.csv`

Shape of `GET https://www.cbsa-asfc.gc.ca/bwt-taf/bwt-eng.csv` (CBSA Border Wait Times):

- UTF-8 with a leading BOM;
- semicolon-separated with **every field followed by an empty filler field** (`;;`), so the
  real column indexes are 0, 2, 4, 6, 8, 10, 12 and the header also ends with `;;`;
- header: `Customs Office`, `Location` (`City, PROV/US City, ST`), `Last updated`
  (`YYYY-MM-DD HH:MM TZ`), `Commercial Flow - Canada bound`, `Commercial Flow - U.S. bound`,
  `Travellers Flow - Canada bound`, `Travellers Flow - U.S. bound`;
- delays are written as `No Delay`, `N minutes`, `1 minute`, `1 hour`, `N hours`,
  `1 hour 10 minutes`, `Not Applicable` or `--` (not reported).

## Timestamp used

All fixture rows describe the same moment: **2027-01-01** (times are the agencies' local
port times as published; the tests derive UTC only where a zone abbreviation is present).
