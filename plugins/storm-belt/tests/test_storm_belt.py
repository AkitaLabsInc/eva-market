"""Storm Belt: NHC feeds, KMZ tracks, outlook text, NWS alerts, CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import zipfile
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from storm_belt_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 5, 45, tzinfo=UTC).timestamp()
IN_SEASON = datetime(2026, 10, 23, 12, 0, tzinfo=UTC).timestamp()

CURRENT_STORMS_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"

VANCE = {
    "id": "ep222026",
    "binNumber": "EP2",
    "name": "Vance",
    "classification": "HU",
    "intensity": "75",
    "pressure": "982",
    "latitude": "10.9N",
    "longitude": "102.1W",
    "latitudeNumeric": 10.9,
    "longitudeNumeric": -102.1,
    "movementDir": 330,
    "movementSpeed": 6,
    "lastUpdate": "2026-10-23T09:00:00.000Z",
    "publicAdvisory": {
        "advNum": "008",
        "issuance": "2026-10-23T09:00:00.000Z",
        "url": "https://www.nhc.noaa.gov/text/MIATCPEP2.shtml",
    },
    "forecastAdvisory": {
        "advNum": "008",
        "issuance": "2026-10-23T09:00:00.000Z",
        "url": "https://www.nhc.noaa.gov/text/MIATCMEP2.shtml",
    },
    "windSpeedProbabilities": {
        "advNum": "008",
        "issuance": "2026-10-23T09:00:00.000Z",
        "url": "https://www.nhc.noaa.gov/text/MIAPWSEP2.shtml",
    },
    "forecastDiscussion": {
        "advNum": "008",
        "issuance": "2026-10-23T09:00:00.000Z",
        "url": "https://www.nhc.noaa.gov/text/MIATCDEP2.shtml",
    },
    "forecastGraphics": {
        "advNum": "008",
        "issuance": "2026-10-23T09:00:00.000Z",
        "url": "https://www.nhc.noaa.gov/graphics_ep2.shtml",
    },
    "forecastTrack": {
        "advNum": "008",
        "issuance": "2026-10-23T09:00:00.000Z",
        "zipFile": "https://www.nhc.noaa.gov/gis/forecast/archive/ep222026_5day_008.zip",
        "kmzFile": "https://www.nhc.noaa.gov/storm_graphics/api/EP222026_008adv_TRACK.kmz",
    },
    "trackCone": {
        "advNum": "008",
        "issuance": "2026-10-23T09:00:00.000Z",
        "zipFile": "https://www.nhc.noaa.gov/gis/forecast/archive/ep222026_5day_008.zip",
        "kmzFile": "https://www.nhc.noaa.gov/storm_graphics/api/EP222026_008adv_CONE.kmz",
    },
}

ISAIAS = {
    "id": "al092026",
    "binNumber": "AT4",
    "name": "Isaias",
    "classification": "PTC",
    "intensity": "30",
    "pressure": "1006",
    "latitude": "32.8N",
    "longitude": "86.8W",
    "latitudeNumeric": 32.8,
    "longitudeNumeric": -86.8,
    "movementDir": 355,
    "movementSpeed": 10,
    "lastUpdate": "2026-10-23T09:00:00.000Z",
    "publicAdvisory": {
        "advNum": "013",
        "issuance": "2026-10-23T09:00:00.000Z",
        "url": "https://www.nhc.noaa.gov/text/MIATCPAT4.shtml",
    },
    "forecastTrack": {
        "advNum": "013",
        "issuance": "2026-10-23T09:00:00.000Z",
        "kmzFile": "https://www.nhc.noaa.gov/storm_graphics/api/AL092026_013adv_TRACK.kmz",
    },
    "trackCone": None,
}

HONE = {
    "id": "cp012026",
    "binNumber": "CP1",
    "name": "Hone",
    "classification": "TD",
    "intensity": 30,
    "pressure": 1008,
    "latitude": "21.8N",
    "longitude": "174.7W",
    "latitude_numeric": 21.8,
    "longitude_numeric": -174.7,
    "lastUpdate": "2026-08-30T15:00:00.000Z",
}

CURRENT_STORMS = {"activeStorms": [VANCE, HONE, ISAIAS]}

GIS_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<rss version="2.0"><channel>'
    "<pubDate>Sat, 02 Jan 2027 05:40:08 GMT</pubDate>"
    "<title>National Hurricane Center GIS Data (Atlantic)</title>"
    "</channel></rss>"
)


def _point_placemark(hour, lat, lon, wind, gust, valid_at, style="h_point"):
    return f"""
    <Placemark>
      <description><![CDATA[<table>
        <tr><td><b>Hurricane Vance (EP222026)</b></td></tr>
        <tr><td>Advisory #8</td></tr>
        <tr><td>{hour} hr Forecast</td></tr>
        <tr><td nowrap>Valid at: {valid_at}</td></tr>
        <tr><td nowrap>Location: {abs(lat):.1f} N, {lon:.1f} W</td></tr>
        <tr><td nowrap>Maximum Wind: {wind} knots (100 mph)</td></tr>
        <tr><td nowrap>Wind Gusts: {gust} knots (120 mph)</td></tr>
      </table>]]></description>
      <styleUrl>#{style}</styleUrl>
      <Point><coordinates> {lon:.1f},{lat:.1f},0 </coordinates></Point>
    </Placemark>"""


TRACK_KML = f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2" xmlns:gx="http://www.google.com/kml/ext/2.2">
<Document>
  <Placemark>
    <description><![CDATA[<table><tr><td><b>Hurricane Vance (EP222026)</b></td></tr>
      <tr><td>72 Hour Forecast Track</td></tr></table>]]></description>
    <styleUrl>#72_line</styleUrl>
    <LineString><coordinates>-102.1,10.9,0 -102.5,11.5,0</coordinates></LineString>
    <ExtendedData>
      <Data name="atcfid"><value>EP222026</value></Data>
      <Data name="advisoryNum"><value>8</value></Data>
      <Data name="pubAdvTime"><value>300 AM CST Fri Oct 23 2026</value></Data>
      <Data name="stormType"><value>HU</value></Data>
      <Data name="basin"><value>ep</value></Data>
      <Data name="stormName"><value>Vance</value></Data>
      <Data name="storm"><value>Hurricane Vance</value></Data>
      <Data name="TCInitLocation"><value>10.9N, 102.1W</value></Data>
      <Data name="maxWindKnots"><value>75</value></Data>
    </ExtendedData>
  </Placemark>
  <Placemark>
    <description><![CDATA[<table><tr><td>Advisory Information</td></tr>
      <tr><td>Valid at: 3:00 AM CST October 23, 2026</td></tr>
      <tr><td>Location: 10.9 N, -102.1 W</td></tr>
      <tr><td>Maximum Wind: 75 knots (85 mph)</td></tr>
      <tr><td>Wind Gusts: 90 knots (105 mph)</td></tr></table>]]></description>
    <styleUrl>#initial_point</styleUrl>
    <Point><coordinates> -102.1,10.9,0 </coordinates></Point>
  </Placemark>
  {_point_placemark(24, 12.4, -103.0, 100, 120, "12:00 AM CST October 24, 2026", "m_point")}
  {_point_placemark(12, 11.5, -102.5, 85, 105, "12:00 PM CST October 23, 2026", "h_point")}
  {_point_placemark(48, 14.5, -103.8, 90, 110, "12:00 AM CST October 25, 2026", "h_point")}
  {_point_placemark(72, 16.4, -104.4, 90, 110, "12:00 AM CST October 26, 2026", "h_point")}
  {_point_placemark(120, 17.8, -104.7, 75, 90, "12:00 AM CST October 28, 2026", "h_point")}
</Document>
</kml>"""


def _kmz(content=TRACK_KML, name="ep222026_008adv_TRACK.kml"):
    if isinstance(content, str):
        content = content.encode("utf-8")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, content)
    return buffer.getvalue()


TRACK_KMZ = _kmz()

ATLANTIC_BODY = """000
ABNT20 KNHC 281503
TWOAT 

Special Tropical Weather Outlook
NWS National Hurricane Center Miami FL
1005 AM EST Mon Dec 28 2026

For the North Atlantic...Caribbean Sea and the Gulf of America:

Special Tropical Weather Outlook issued to discuss the potential for 
subtropical development over the central Subtropical Atlantic.

Central Subtropical Atlantic (AL95):
Shower and thunderstorm activity associated with a gale-force low is
not expected to develop further.

No additional Special Tropical Weather Outlooks are scheduled for 
this system unless conditions warrant. Regularly scheduled Tropical 
Weather Outlooks will resume on May 15, 2027, and Special Tropical 
Weather Outlooks will be issued as necessary during the remainder of 
the off-season.
"""

EPAC_BODY = """000
ABPZ20 KNHC 010516
TWOEP 

Tropical Weather Outlook
NWS National Hurricane Center Miami FL
1000 PM PST Mon Nov 30 2026

For the eastern and central North Pacific east of 180 longitude:

Tropical cyclone formation is not expected during the next 7 days.

This is the last regularly scheduled Tropical Weather Outlook of the 
2026 Hurricane Season. Routine issuance of the Tropical Weather 
Outlook will resume on May 15, 2027. During the off-season, Special 
Tropical Weather Outlooks will be issued as conditions warrant.
"""

CP_BODY = """444 
ACPN50 PHFO 011128
TWOCP 

Tropical Weather Outlook
NWS Central Pacific Hurricane Center Honolulu HI
Issued by NWS National Hurricane Center Miami FL
800 PM HST Mon Nov 30 2026

For the central North Pacific...between 140W and 180W:

Tropical cyclone formation is not expected during the next 7 days.

This is the last regularly scheduled Tropical Weather Outlook of the 
2026 Hurricane Season. During the off-season, Special Tropical Weather 
Outlooks will be issued as conditions warrant.
"""

IN_SEASON_BODY = """000
ABNT20 KNHC 151500
TWOAT 

Tropical Weather Outlook
NWS National Hurricane Center Miami FL
1100 AM EDT Sat Aug 15 2026

For the North Atlantic...Caribbean Sea and the Gulf of America:

Tropical cyclone formation is not expected during the next 7 days.
"""


def _outlook_page(body: str) -> str:
    return (
        '<!DOCTYPE html><html><body><pre><b><a href="/text/refresh/x">'
        f"en Español</a></b>\n\n{body}</pre></body></html>"
    )


NWS_ALERTS = {
    "type": "FeatureCollection",
    "title": "Current watches, warnings, and advisories for Florida",
    "updated": "2027-01-02T05:46:00+00:00",
    "features": [
        {
            "id": "https://api.weather.gov/alerts/urn:oid:test-tsw",
            "properties": {
                "id": "urn:oid:test-tsw",
                "@id": "https://api.weather.gov/alerts/urn:oid:test-tsw",
                "event": "Tropical Storm Warning",
                "severity": "Severe",
                "status": "actual",
                "messageType": "Alert",
                "headline": "Tropical Storm Warning issued January 2 at 4:00AM EST",
                "areaDesc": "Coastal Example, FL",
                "onset": "2027-01-02T04:00:00-05:00",
                "expires": "2027-01-02T18:00:00-05:00",
            },
        },
        {
            "id": "https://api.weather.gov/alerts/urn:oid:test-hw",
            "properties": {
                "id": "urn:oid:test-hw",
                "@id": "https://api.weather.gov/alerts/urn:oid:test-hw",
                "event": "Hurricane Watch",
                "severity": "Moderate",
                "status": "actual",
                "messageType": "Alert",
                "headline": "Hurricane Watch issued January 2",
                "areaDesc": "Example County, FL",
                "expires": "2027-01-03T12:00:00Z",
            },
        },
        {
            "properties": {
                "id": "urn:oid:flood",
                "event": "Flood Warning",
                "severity": "Severe",
                "status": "actual",
                "headline": "Flood Warning",
                "areaDesc": "Somewhere",
            },
        },
        {
            "properties": {
                "id": "urn:oid:test",
                "event": "Tropical Storm Warning",
                "severity": "Minor",
                "status": "Test",
                "headline": "Test Tropical Storm Warning",
            },
        },
        {
            "properties": {
                "id": "urn:oid:test-tsw",
                "event": "Tropical Storm Warning",
                "severity": "Severe",
                "status": "actual",
                "headline": "Duplicate",
            },
        },
        {
            "properties": {
                "id": "urn:oid:cancel",
                "event": "Hurricane Warning",
                "severity": "Extreme",
                "messageType": "Cancel",
                "headline": "Cancelled Hurricane Warning",
            },
        },
    ],
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _store(routes, tmp_path, clock=NOW, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    services = _services(tmp_path, **settings)
    store = store_mod.StormStore(services, fetcher=fetch, clock=lambda: clock)
    return store, calls


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, bytes):
            self._body = payload
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "storm_active",
        "storm_alerts",
        "storm_outlook",
        "storm_status",
        "storm_track",
    ]
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    for snippet in (
        "name: storm-belt",
        "label: Storm Belt",
        "kind: standalone",
        "version: 0.1.0",
        "author: Akita Labs",
        "license: MIT",
        "manifest_version: 2",
        'requires_hermes: ">=1.1.0"',
        "provides_hooks: []",
        "provides_middleware: []",
        "  request_timeout_seconds:",
        "  max_results:",
    ):
        assert snippet in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "storm",
        "storm active",
        "storm alerts",
        "storm outlook",
        "storm status",
        "storm track",
    ]


def test_active_normalizes_storms_and_filters_basin(tmp_path):
    store, calls = _store({"CurrentStorms.json": CURRENT_STORMS}, tmp_path)
    result = store.active()
    assert result["ok"] is True
    assert result["basin"] == "all"
    assert result["count"] == 3 and result["total_active"] == 3
    assert result["fetched_at"] == "2027-01-02T05:45:00Z"
    assert [storm["id"] for storm in result["storms"]] == [
        "al092026",
        "ep222026",
        "cp012026",
    ]
    assert result["season"]["atlantic"]["in_season"] is False
    assert "Off-season" in result["note"]

    vance = next(storm for storm in result["storms"] if storm["id"] == "ep222026")
    assert vance["name"] == "Vance"
    assert vance["basin"] == "east_pacific"
    assert vance["classification"] == "HU"
    assert vance["classification_name"] == "Hurricane"
    assert vance["intensity_kt"] == 75
    assert vance["pressure_mb"] == 982
    assert vance["movement"] == {
        "direction_deg": 330,
        "direction": "NNW",
        "speed_mph": 6,
        "text": "NNW at 6 mph",
    }
    assert vance["position"] == {"lat": 10.9, "lon": -102.1, "label": "10.9N, 102.1W"}
    assert vance["advisory_time"] == "2026-10-23T09:00:00Z"
    assert vance["last_update"] == "2026-10-23T09:00:00Z"
    assert vance["public_advisory_url"] == "https://www.nhc.noaa.gov/text/MIATCPEP2.shtml"
    assert vance["forecast_advisory_url"] == "https://www.nhc.noaa.gov/text/MIATCMEP2.shtml"
    assert vance["discussion_url"] == "https://www.nhc.noaa.gov/text/MIATCDEP2.shtml"
    assert vance["graphics_url"] == "https://www.nhc.noaa.gov/graphics_ep2.shtml"
    assert vance["forecast_track"] == {
        "adv_num": "008",
        "issuance": "2026-10-23T09:00:00Z",
        "zip_url": "https://www.nhc.noaa.gov/gis/forecast/archive/ep222026_5day_008.zip",
        "kmz_url": "https://www.nhc.noaa.gov/storm_graphics/api/EP222026_008adv_TRACK.kmz",
    }
    assert vance["track_cone"]["kmz_url"].endswith("EP222026_008adv_CONE.kmz")

    hone = next(storm for storm in result["storms"] if storm["id"] == "cp012026")
    assert hone["basin"] == "central_pacific"
    assert hone["position"]["label"] == "21.8N, 174.7W"
    assert hone["movement"] is None
    assert hone["advisory_time"] == "2026-08-30T15:00:00Z"
    assert hone["public_advisory_url"] is None
    assert hone["forecast_track"] is None
    assert hone["classification_name"] == "Tropical Depression"

    isaias = next(storm for storm in result["storms"] if storm["id"] == "al092026")
    assert isaias["basin"] == "atlantic"
    assert isaias["classification_name"] == "Post-Tropical Cyclone"
    assert isaias["movement"]["text"] == "N at 10 mph"
    assert isaias["track_cone"] is None

    url, headers = calls[0]
    assert url == CURRENT_STORMS_URL
    assert headers["User-Agent"].startswith("EvaStormBelt/0.1")
    assert headers["Accept"] == "application/json"

    atlantic = store.active(basin="atlantic")
    assert atlantic["count"] == 1 and atlantic["storms"][0]["id"] == "al092026"
    east = store.active(basin="east_pacific")
    assert east["count"] == 1 and east["storms"][0]["id"] == "ep222026"
    assert "Showing 1 active storm(s) in the Eastern Pacific basin." in east["note"]
    central = store.active(basin="central_pacific")
    assert central["count"] == 1 and central["storms"][0]["id"] == "cp012026"


def test_active_in_season_note_and_empty_basin_message(tmp_path):
    store, _ = _store({"CurrentStorms.json": CURRENT_STORMS}, tmp_path, clock=IN_SEASON)
    result = store.active()
    assert result["season"]["atlantic"]["in_season"] is True
    assert result["season"]["east_pacific"]["in_season"] is True
    assert result["season"]["central_pacific"]["in_season"] is True
    assert "In season" in result["note"]
    assert "No active tropical cyclones" not in result["note"]

    only_vance = {"activeStorms": [VANCE]}
    store, _ = _store({"CurrentStorms.json": only_vance}, tmp_path, clock=IN_SEASON)
    empty_atlantic = store.active(basin="atlantic")
    assert empty_atlantic["count"] == 0
    assert empty_atlantic["total_active"] == 1
    assert "No active storms are listed in the Atlantic basin." in empty_atlantic["note"]


def test_active_off_season_empty_is_normal(tmp_path):
    store, _ = _store({"CurrentStorms.json": {"activeStorms": []}}, tmp_path)
    result = store.active()
    assert result["ok"] is True and result["count"] == 0
    assert result["storms"] == []
    assert result["season"]["atlantic"]["in_season"] is False
    assert result["season"]["east_pacific"]["in_season"] is False
    assert result["season"]["central_pacific"]["in_season"] is False
    assert "Off-season" in result["note"]
    assert "normal" in result["note"]
    assert "No active tropical cyclones are currently listed." in result["note"]


def test_active_edge_normalization_and_bad_payloads(tmp_path):
    payload = {
        "activeStorms": [
            {
                "id": "al012026",
                "name": "Alpha",
                "classification": "TS",
                "intensity": "40",
                "pressure": None,
                "latitude": "15.0N",
                "longitude": "45.0W",
                "lastUpdate": "2026-08-01T12:00:00.000Z",
            },
            {
                "id": "ep022026",
                "name": "Beta",
                "classification": "TD",
                "intensity": 25,
                "pressure": "1009",
                "latitudeNumeric": 12.5,
                "longitudeNumeric": -110.0,
                "movementDir": 0,
                "movementSpeed": 0,
                "lastUpdate": "2026-08-01T09:00:00.000Z",
                "forecastTrack": {
                    "advNum": "001",
                    "kmzFile": "https://evil.example/track.kmz",
                },
            },
            "not-a-dict",
            {"foo": "bar"},
        ]
    }
    store, _ = _store({"CurrentStorms.json": payload}, tmp_path)
    result = store.active()
    assert result["count"] == 2
    alpha = result["storms"][0]
    assert alpha["position"] == {"lat": 15.0, "lon": -45.0, "label": "15.0N, 45.0W"}
    assert alpha["movement"] is None
    assert alpha["forecast_track"] is None
    assert alpha["intensity_kt"] == 40 and alpha["pressure_mb"] is None
    beta = result["storms"][1]
    assert beta["movement"] == {
        "direction_deg": 0,
        "direction": "N",
        "speed_mph": 0,
        "text": "N at 0 mph",
    }
    assert beta["forecast_track"]["kmz_url"] is None
    assert beta["forecast_track"]["kmz_rejected"] is True

    store_mod = submodule("store")
    bad, _ = _store({"CurrentStorms.json": {"activeStorms": "nope"}}, tmp_path)
    with pytest.raises(store_mod.StormError) as excinfo:
        bad.active()
    assert excinfo.value.reason == "bad_upstream_response"
    assert "unexpected response format" in str(excinfo.value)

    with pytest.raises(store_mod.StormError) as excinfo:
        store.active(basin="pacific")
    assert excinfo.value.reason == "invalid_arguments"


def test_track_parses_kmz_points(tmp_path):
    routes = {
        "CurrentStorms.json": CURRENT_STORMS,
        "EP222026_008adv_TRACK.kmz": TRACK_KMZ,
    }
    store, calls = _store(routes, tmp_path)
    result = store.track(storm="vance")
    assert result["ok"] is True
    assert result["track_available"] is True
    assert result["point_count"] == 5
    assert [point["hour"] for point in result["forecast_points"]] == [12, 24, 48, 72, 120]
    assert result["forecast_points"][0] == {
        "hour": 12,
        "valid_at": "12:00 PM CST October 23, 2026",
        "lat": 11.5,
        "lon": -102.5,
        "max_wind_kt": 85,
        "wind_gust_kt": 105,
    }
    assert result["forecast_points"][-1]["hour"] == 120
    assert result["forecast_points"][-1]["max_wind_kt"] == 75
    assert result["forecast_points"][-1]["valid_at"] == "12:00 AM CST October 28, 2026"
    assert result["kmz_url"] == (
        "https://www.nhc.noaa.gov/storm_graphics/api/EP222026_008adv_TRACK.kmz"
    )
    assert result["zip_url"] == (
        "https://www.nhc.noaa.gov/gis/forecast/archive/ep222026_5day_008.zip"
    )
    assert result["advisory"] == {
        "adv_num": "008",
        "issuance": "2026-10-23T09:00:00Z",
    }
    assert result["storm"]["id"] == "ep222026"
    assert result["track_cone"]["kmz_url"].endswith("EP222026_008adv_CONE.kmz")
    assert result["meta"] == {
        "atcfid": "EP222026",
        "advisory_num": "8",
        "public_advisory_time_text": "300 AM CST Fri Oct 23 2026",
        "storm_type": "HU",
        "storm_name": "Vance",
        "storm_label": "Hurricane Vance",
        "basin_code": "ep",
        "initial_location": "10.9N, 102.1W",
        "initial_max_wind_kt": 75,
    }
    assert result["links"]["public_advisory_url"] == (
        "https://www.nhc.noaa.gov/text/MIATCPEP2.shtml"
    )
    assert "KMZ" in result["disclosure"] and "not converted to UTC" in result["disclosure"]
    assert "message" not in result

    kmz_call = next(call for call in calls if "TRACK.kmz" in call[0])
    assert kmz_call[1]["Accept"].startswith("application/vnd.google-earth.kmz")
    assert store.track(storm="EP222026")["storm"]["id"] == "ep222026"


def test_track_missing_kmz_and_upstream_errors(tmp_path):
    store_mod = submodule("store")
    no_track = {
        "activeStorms": [
            {key: value for key, value in VANCE.items() if key != "forecastTrack"}
        ]
    }
    store, calls = _store({"CurrentStorms.json": no_track}, tmp_path)
    result = store.track(storm="Vance")
    assert result["track_available"] is False
    assert result["forecast_points"] == []
    assert result["point_count"] == 0
    assert result["kmz_url"] is None
    assert "no track coordinates were invented" in result["message"].lower()
    assert result["links"]["public_advisory_url"] == (
        "https://www.nhc.noaa.gov/text/MIATCPEP2.shtml"
    )
    assert len(calls) == 1

    empty, _ = _store({"CurrentStorms.json": {"activeStorms": []}}, tmp_path)
    with pytest.raises(store_mod.StormError) as excinfo:
        empty.track(storm="Vance")
    assert excinfo.value.reason == "no_active_storms"
    assert "off-season" in str(excinfo.value)

    store, _ = _store({"CurrentStorms.json": CURRENT_STORMS}, tmp_path)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.track(storm="Nobody")
    assert excinfo.value.reason == "not_found"
    assert "Vance (ep222026)" in str(excinfo.value)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.track(storm="   ")
    assert excinfo.value.reason == "invalid_arguments"


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://evil.example/track.kmz",
        "http://www.nhc.noaa.gov/storm_graphics/api/track.kmz",
        "https://www.nhc.noaa.gov.evil.example/track.kmz",
        "https://user:pass@www.nhc.noaa.gov/track.kmz",
        "https://www.nhc.noaa.gov:8443/track.kmz",
    ],
)
def test_track_rejects_non_allowlisted_kmz_url(tmp_path, bad_url):
    store_mod = submodule("store")
    storm = dict(
        VANCE,
        forecastTrack={"advNum": "008", "issuance": "2026-10-23T09:00:00.000Z", "kmzFile": bad_url},
    )
    store, calls = _store({"CurrentStorms.json": {"activeStorms": [storm]}}, tmp_path)
    active = store.active()
    assert active["storms"][0]["forecast_track"]["kmz_url"] is None
    assert active["storms"][0]["forecast_track"]["kmz_rejected"] is True
    with pytest.raises(store_mod.StormError) as excinfo:
        store.track(storm="vance")
    assert excinfo.value.reason == "bad_upstream_response"
    assert "allow" in str(excinfo.value).lower()
    assert all("evil" not in call[0] for call in calls)
    assert [call[0] for call in calls] == [CURRENT_STORMS_URL, CURRENT_STORMS_URL]


@pytest.mark.parametrize(
    "payload, expected",
    [
        (b"not a zip", "not a valid KMZ/ZIP"),
        (_kmz("<kml><Document><Placemark/></Document>", "notes.txt"), "no KML document"),
        (_kmz("<kml><Document><Placemark>"), "not valid XML"),
    ],
)
def test_track_bad_kmz_payloads(tmp_path, payload, expected):
    store_mod = submodule("store")
    routes = {"CurrentStorms.json": CURRENT_STORMS, "EP222026_008adv_TRACK.kmz": payload}
    store, _ = _store(routes, tmp_path)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.track(storm="vance")
    assert excinfo.value.reason == "bad_upstream_response"
    assert expected in str(excinfo.value)


def test_track_kmz_without_forecast_points(tmp_path):
    kml = (
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
        "<Placemark><description>No points here</description></Placemark>"
        "</Document></kml>"
    )
    routes = {"CurrentStorms.json": CURRENT_STORMS, "EP222026_008adv_TRACK.kmz": _kmz(kml)}
    store, _ = _store(routes, tmp_path)
    result = store.track(storm="vance")
    assert result["track_available"] is False
    assert result["forecast_points"] == []
    assert "no coordinates were invented" in result["message"].lower()
    assert result["meta"] == {}


def test_outlook_atlantic_special_off_season(tmp_path):
    routes = {"MIATWOAT.shtml": _outlook_page(ATLANTIC_BODY)}
    store, calls = _store(routes, tmp_path)
    result = store.outlook(basin="atlantic")
    assert result["ok"] is True
    assert result["basin"] == "atlantic"
    assert result["product"] == "MIATWOAT"
    assert result["source_url"] == "https://www.nhc.noaa.gov/text/MIATWOAT.shtml"
    assert result["wmo_header"] == "ABNT20 KNHC 281503"
    assert result["awips_id"] == "TWOAT"
    assert result["headline"] == "Special Tropical Weather Outlook"
    assert result["office"] == "NWS National Hurricane Center Miami FL"
    assert result["scope"] == "For the North Atlantic...Caribbean Sea and the Gulf of America:"
    assert result["issued_text"] == "1005 AM EST Mon Dec 28 2026"
    assert result["issued_date"] == "2026-12-28"
    assert result["off_season"] is True
    assert result["text"].startswith("000\nABNT20 KNHC 281503\nTWOAT")
    assert "en Español" not in result["text"]
    assert "Central Subtropical Atlantic (AL95):" in result["text"]
    assert "issued_text" in result["note"]

    url, headers = calls[0]
    assert url == "https://www.nhc.noaa.gov/text/MIATWOAT.shtml"
    assert headers["Accept"].startswith("text/html")


@pytest.mark.parametrize(
    "basin, product, body, headline, office, issued, date",
    [
        (
            "east_pacific",
            "MIATWOEP",
            EPAC_BODY,
            "Tropical Weather Outlook",
            "NWS National Hurricane Center Miami FL",
            "1000 PM PST Mon Nov 30 2026",
            "2026-11-30",
        ),
        (
            "central_pacific",
            "HFOTWOCP",
            CP_BODY,
            "Tropical Weather Outlook",
            "NWS Central Pacific Hurricane Center Honolulu HI",
            "800 PM HST Mon Nov 30 2026",
            "2026-11-30",
        ),
    ],
)
def test_outlook_other_basins(tmp_path, basin, product, body, headline, office, issued, date):
    marker = {
        "east_pacific": "MIATWOEP.shtml",
        "central_pacific": "HFOTWOCP.shtml",
    }[basin]
    store, _ = _store({marker: _outlook_page(body)}, tmp_path)
    result = store.outlook(basin=basin)
    assert result["product"] == product
    assert result["headline"] == headline
    assert result["office"] == office
    assert result["issued_text"] == issued
    assert result["issued_date"] == date
    assert result["off_season"] is True
    assert result["awips_id"] == ("TWOEP" if basin == "east_pacific" else "TWOCP")
    assert result["wmo_header"].startswith(("ABPZ20", "ACPN50"))
    assert result["text"].startswith(("000\nABPZ20", "444\nACPN50"))


def test_outlook_in_season_and_bad_pages(tmp_path):
    store_mod = submodule("store")
    store, _ = _store({"MIATWOAT.shtml": _outlook_page(IN_SEASON_BODY)}, tmp_path)
    result = store.outlook(basin="atlantic")
    assert result["off_season"] is False
    assert result["issued_date"] == "2026-08-15"
    assert result["headline"] == "Tropical Weather Outlook"
    assert "formation is not expected" in result["text"]

    for page in ("<html><body>no pre block</body></html>", "<html><body><pre>   </pre></body></html>"):
        store, _ = _store({"MIATWOAT.shtml": page}, tmp_path)
        with pytest.raises(store_mod.StormError) as excinfo:
            store.outlook(basin="atlantic")
        assert excinfo.value.reason == "bad_upstream_response"

    store, _ = _store({}, tmp_path)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.outlook(basin="indian")
    assert excinfo.value.reason == "invalid_arguments"


def test_status_reports_feeds_freshness_and_season(tmp_path):
    routes = {"CurrentStorms.json": CURRENT_STORMS, "gis-at.xml": GIS_XML}
    store, calls = _store(routes, tmp_path)
    result = store.status()
    assert result["ok"] is True
    assert result["plugin"] == "storm-belt" and result["version"] == "0.1.0"
    assert result["active_count"] == 3
    assert result["active_by_basin"] == {
        "atlantic": 1,
        "east_pacific": 1,
        "central_pacific": 1,
    }
    assert result["active_storms"] == [
        {"id": "al092026", "name": "Isaias", "basin": "atlantic", "classification": "PTC", "intensity_kt": 30},
        {"id": "ep222026", "name": "Vance", "basin": "east_pacific", "classification": "HU", "intensity_kt": 75},
        {"id": "cp012026", "name": "Hone", "basin": "central_pacific", "classification": "TD", "intensity_kt": 30},
    ]
    assert result["data_freshness"] == {
        "checked_at": "2027-01-02T05:45:00Z",
        "latest_storm_update": "2026-10-23T09:00:00Z",
        "gis_feed_published": "2027-01-02T05:40:08Z",
    }
    assert result["season"]["atlantic"]["in_season"] is False
    assert "Off-season" in result["season_note"]
    assert result["feeds"]["current_storms"]["url"] == CURRENT_STORMS_URL
    assert result["feeds"]["outlooks"]["central_pacific"]["product"] == "HFOTWOCP"
    assert result["feeds"]["gis_rss"]["east_pacific"]["url"].endswith("gis-ep.xml")
    assert result["feeds"]["nws_tropical_alerts"]["events"] == [
        "Hurricane Warning",
        "Hurricane Watch",
        "Tropical Storm Warning",
        "Tropical Storm Watch",
        "Storm Surge Warning",
        "Storm Surge Watch",
    ]
    assert result["settings"] == {"request_timeout_seconds": 15, "max_results": 50}
    assert result["errors"] == []
    assert [call[0] for call in calls] == [
        CURRENT_STORMS_URL,
        "https://www.nhc.noaa.gov/gis-at.xml",
    ]


def test_status_off_season_empty_and_partial_gis_failure(tmp_path):
    routes = {
        "CurrentStorms.json": {"activeStorms": []},
        "gis-at.xml": GIS_XML,
    }
    store, _ = _store(routes, tmp_path)
    result = store.status()
    assert result["active_count"] == 0
    assert result["active_storms"] == []
    assert result["data_freshness"]["latest_storm_update"] is None
    assert result["data_freshness"]["gis_feed_published"] == "2027-01-02T05:40:08Z"
    assert "No active tropical cyclones are currently listed" in result["season_note"]

    broken, _ = _store(
        {"CurrentStorms.json": CURRENT_STORMS, "gis-at.xml": RuntimeError("down")}, tmp_path
    )
    partial = broken.status()
    assert partial["active_count"] == 3
    assert partial["data_freshness"]["gis_feed_published"] is None
    assert partial["errors"] == [
        {"source": "gis-feed", "error": "gis-feed: request failed (RuntimeError)"}
    ]

    no_pubdate, _ = _store(
        {"CurrentStorms.json": CURRENT_STORMS, "gis-at.xml": "<rss><channel></channel></rss>"},
        tmp_path,
    )
    missing = no_pubdate.status()
    assert missing["errors"] == [
        {"source": "gis-feed", "error": "NHC GIS RSS feed had no pubDate"}
    ]


def test_status_settings_clamped_and_current_storms_failure(tmp_path):
    store_mod = submodule("store")
    routes = {"CurrentStorms.json": {"activeStorms": []}, "gis-at.xml": GIS_XML}
    store, _ = _store(
        routes, tmp_path, request_timeout_seconds=999, max_results=999
    )
    result = store.status()
    assert result["settings"] == {"request_timeout_seconds": 120, "max_results": 200}

    store, _ = _store({}, tmp_path)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.status()
    assert excinfo.value.reason == "network"
    assert "current-storms" in str(excinfo.value)


def test_alerts_state_filters_tropical_and_normalizes(tmp_path):
    routes = {"api.weather.gov/alerts/active": NWS_ALERTS}
    store, calls = _store(routes, tmp_path)
    result = store.alerts(state="fl")
    assert result["ok"] is True
    assert result["count"] == 2
    assert result["sources"] == ["nws"] and result["errors"] == []
    assert result["excluded_inactive"] == 2
    assert result["ignored_non_tropical"] == 1
    assert result["fetched_at"] == "2027-01-02T05:45:00Z"
    warning, watch = result["alerts"]
    assert warning == {
        "id": "urn:oid:test-tsw",
        "event": "Tropical Storm Warning",
        "severity": "severe",
        "headline": "Tropical Storm Warning issued January 2 at 4:00AM EST",
        "area": "Coastal Example, FL",
        "issued": "2027-01-02T09:00:00Z",
        "expires": "2027-01-02T23:00:00Z",
        "url": "https://api.weather.gov/alerts/urn:oid:test-tsw",
    }
    assert watch["event"] == "Hurricane Watch"
    assert watch["severity"] == "moderate"
    assert watch["issued"] is None
    assert watch["expires"] == "2027-01-03T12:00:00Z"
    assert result["query"]["state"] == "FL"
    assert "Tropical Storm Warning" in result["query"]["events"]
    assert "hazard-watch" in result["note"]

    url, headers = calls[0]
    assert url == "https://api.weather.gov/alerts/active?area=FL"
    assert headers["Accept"] == "application/geo+json, application/json"
    assert headers["User-Agent"].startswith("EvaStormBelt/0.1")


def test_alerts_point_query_and_validation(tmp_path):
    store_mod = submodule("store")
    routes = {"api.weather.gov/alerts/active": NWS_ALERTS}
    store, calls = _store(routes, tmp_path)
    result = store.alerts(lat=25.76, lon=-80.19)
    assert result["query"]["lat"] == 25.76 and result["query"]["lon"] == -80.19
    assert calls[0][0] == (
        "https://api.weather.gov/alerts/active?point=25.7600,-80.1900"
    )

    for kwargs in (
        {},
        {"state": "F1"},
        {"state": "FLX"},
        {"state": "FL", "lat": 25.0, "lon": -80.0},
        {"lat": 25.0},
        {"lon": -80.0},
        {"lat": 95.0, "lon": 0.0},
        {"lat": 0.0, "lon": -181.0},
        {"lat": "x", "lon": 0.0},
    ):
        with pytest.raises(store_mod.StormError) as excinfo:
            store.alerts(**kwargs)
        assert excinfo.value.reason == "invalid_arguments", kwargs


def test_alerts_upstream_errors(tmp_path):
    store_mod = submodule("store")
    store, _ = _store(
        {"api.weather.gov/alerts/active": {"features": "not-a-list"}}, tmp_path
    )
    with pytest.raises(store_mod.StormError) as excinfo:
        store.alerts(state="FL")
    assert excinfo.value.reason == "bad_upstream_response"

    store, _ = _store({"api.weather.gov/alerts/active": RuntimeError("down")}, tmp_path)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.alerts(state="FL")
    assert excinfo.value.reason == "network"

    def rate_limited(url, headers):
        raise store_mod.StormError("nws-alerts: HTTP 429", reason="http")

    services = _services(tmp_path)
    store = store_mod.StormStore(services, fetcher=rate_limited, clock=lambda: NOW)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.alerts(state="FL")
    assert excinfo.value.reason == "http" and "429" in str(excinfo.value)


def test_tool_handlers_return_toolerror_and_wire_params(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    seen = {}

    def fake_status(self):
        return {"ok": True, "kind": "status"}

    def fake_active(self, *, basin=None):
        seen["active"] = basin
        return {"ok": True, "kind": "active"}

    def fake_track(self, *, storm):
        seen["track"] = storm
        return {"ok": True, "kind": "track"}

    def fake_outlook(self, *, basin="atlantic"):
        seen["outlook"] = basin
        return {"ok": True, "kind": "outlook"}

    def fake_alerts(self, *, state=None, lat=None, lon=None):
        seen["alerts"] = (state, lat, lon)
        return {"ok": True, "kind": "alerts"}

    monkeypatch.setattr(store_mod.StormStore, "status", fake_status)
    monkeypatch.setattr(store_mod.StormStore, "active", fake_active)
    monkeypatch.setattr(store_mod.StormStore, "track", fake_track)
    monkeypatch.setattr(store_mod.StormStore, "outlook", fake_outlook)
    monkeypatch.setattr(store_mod.StormStore, "alerts", fake_alerts)

    assert tools.status(services) == {"ok": True, "kind": "status"}
    assert tools.active(services, tools.StormActiveParams(basin="central_pacific"))["kind"] == "active"
    assert seen["active"] == "central_pacific"
    assert tools.track(services, tools.StormTrackParams(storm="Vance"))["kind"] == "track"
    assert seen["track"] == "Vance"
    assert tools.outlook(services, tools.StormOutlookParams())["kind"] == "outlook"
    assert seen["outlook"] == "atlantic"
    assert tools.alerts(services, tools.StormAlertsParams(state="FL"))["kind"] == "alerts"
    assert seen["alerts"] == ("FL", None, None)
    assert tools.alerts(
        services, tools.StormAlertsParams(lat=25.0, lon=-80.0)
    )["kind"] == "alerts"
    assert seen["alerts"] == (None, 25.0, -80.0)

    def make_boom(name):
        def boom(self, *args, **kwargs):
            raise store_mod.StormError(f"{name} upstream failed", reason="http")

        return boom

    cases = [
        ("status", lambda: tools.status(services)),
        ("active", lambda: tools.active(services, tools.StormActiveParams())),
        ("track", lambda: tools.track(services, tools.StormTrackParams(storm="x"))),
        ("outlook", lambda: tools.outlook(services, tools.StormOutlookParams())),
        ("alerts", lambda: tools.alerts(services, tools.StormAlertsParams(state="FL"))),
    ]
    for name, call in cases:
        monkeypatch.setattr(store_mod.StormStore, name, make_boom(name))
        error = call()
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "http"
        assert f"{name} upstream failed" in error.message

    def catchall(self, *args, **kwargs):
        raise RuntimeError("weird failure")

    monkeypatch.setattr(store_mod.StormStore, "active", catchall)
    error = tools.active(services, tools.StormActiveParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "error"
    assert "RuntimeError" in error.message


def test_production_urlopen_headers_timeout_and_kmz(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=7)
    store = store_mod.StormStore(services, clock=lambda: NOW)
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append((request, timeout))
        if request.full_url == CURRENT_STORMS_URL:
            return _FakeResponse(CURRENT_STORMS)
        if request.full_url.endswith("EP222026_008adv_TRACK.kmz"):
            return _FakeResponse(TRACK_KMZ)
        raise AssertionError(f"unexpected URL: {request.full_url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    active = store.active()
    assert active["count"] == 3
    request, timeout = captured[0]
    assert request.full_url == CURRENT_STORMS_URL
    assert request.get_header("User-agent").startswith("EvaStormBelt/0.1")
    assert request.get_header("Accept") == "application/json"
    assert request.get_method() == "GET"
    assert timeout == 7.0

    track = store.track(storm="vance")
    assert track["point_count"] == 5
    kmz_request, _ = captured[-1]
    assert kmz_request.full_url.endswith("EP222026_008adv_TRACK.kmz")
    assert kmz_request.get_header("Accept").startswith("application/vnd.google-earth.kmz")


def test_production_urlopen_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    services = _services(tmp_path)
    store = store_mod.StormStore(services, clock=lambda: NOW)

    def http_error(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 503, "Service Unavailable", None, None)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", http_error)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.active()
    assert excinfo.value.reason == "http"
    assert "HTTP 503" in str(excinfo.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.active()
    assert excinfo.value.reason == "network"
    assert "network error (URLError)" in str(excinfo.value)

    def timeout_error(request, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", timeout_error)
    with pytest.raises(store_mod.StormError) as excinfo:
        store.active()
    assert excinfo.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.StormError) as excinfo:
        store.active()
    assert excinfo.value.reason == "bad_upstream_response"
    assert "not valid JSON" in str(excinfo.value)

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 20)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(b'{"activeStorms": []} trailing'),
    )
    with pytest.raises(store_mod.StormError) as excinfo:
        store.active()
    assert excinfo.value.reason == "too_large"


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="storm-belt", services=services)

    root = _cli_handler(module, "storm")(ctx, {})
    assert root.status == 0 and "eva storm status" in root.text

    status_payload = {
        "ok": True,
        "fetched_at": "2027-01-02T05:45:00Z",
        "active_count": 1,
        "active_by_basin": {"atlantic": 0, "east_pacific": 1, "central_pacific": 0},
        "active_storms": [
            {"id": "ep222026", "name": "Vance", "classification": "HU", "intensity_kt": 75}
        ],
        "data_freshness": {
            "checked_at": "2027-01-02T05:45:00Z",
            "latest_storm_update": "2026-10-23T09:00:00Z",
            "gis_feed_published": "2027-01-02T05:40:08Z",
        },
        "season_note": "In season test note.",
        "errors": [],
    }
    monkeypatch.setattr(store_mod.StormStore, "status", lambda self: status_payload)
    status_cmd = _cli_handler(module, "storm status")
    text_result = status_cmd(ctx, {})
    assert text_result.status == 0
    assert "Storm Belt: 1 active tropical cyclone(s)" in text_result.text
    assert "Vance (ep222026)" in text_result.text
    json_result = status_cmd(ctx, {"json": True})
    assert json_result.status == 0
    assert json.loads(json_result.text)["active_count"] == 1

    active_payload = {
        "ok": True,
        "count": 1,
        "fetched_at": "2027-01-02T05:45:00Z",
        "storms": [
            {
                "id": "ep222026",
                "name": "Vance",
                "basin": "east_pacific",
                "classification": "HU",
                "classification_name": "Hurricane",
                "intensity_kt": 75,
                "pressure_mb": 982,
                "position": {"lat": 10.9, "lon": -102.1, "label": "10.9N, 102.1W"},
                "movement": {"text": "NNW at 6 mph"},
                "advisory_time": "2026-10-23T09:00:00Z",
                "public_advisory_url": "https://www.nhc.noaa.gov/text/MIATCPEP2.shtml",
            }
        ],
        "note": "Note line.",
    }
    captured_basins = []

    def fake_active(self, *, basin=None):
        captured_basins.append(basin)
        return active_payload

    monkeypatch.setattr(store_mod.StormStore, "active", fake_active)
    active_cmd = _cli_handler(module, "storm active")
    active_text = active_cmd(ctx, {"basin": "east_pacific"})
    assert active_text.status == 0
    assert "Hurricane Vance (ep222026, east_pacific)" in active_text.text
    assert "75 kt" in active_text.text and "982 mb" in active_text.text
    assert "NNW at 6 mph" in active_text.text
    active_json = active_cmd(ctx, {"basin": None, "json": True})
    assert active_json.status == 0
    assert json.loads(active_json.text)["count"] == 1
    assert captured_basins == ["east_pacific", None]

    track_payload = {
        "ok": True,
        "storm": {"id": "ep222026", "name": "Vance"},
        "advisory": {"adv_num": "008", "issuance": "2026-10-23T09:00:00Z"},
        "track_available": True,
        "forecast_points": [
            {
                "hour": 12,
                "lat": 11.5,
                "lon": -102.5,
                "max_wind_kt": 85,
                "valid_at": "12:00 PM CST October 23, 2026",
            }
        ],
        "links": {"public_advisory_url": "https://www.nhc.noaa.gov/text/MIATCPEP2.shtml"},
        "kmz_url": "https://www.nhc.noaa.gov/storm_graphics/api/EP222026_008adv_TRACK.kmz",
        "disclosure": "Disclosure line.",
    }
    captured_storms = []

    def fake_track(self, *, storm):
        captured_storms.append(storm)
        return track_payload

    monkeypatch.setattr(store_mod.StormStore, "track", fake_track)
    track_cmd = _cli_handler(module, "storm track")
    missing = track_cmd(ctx, {})
    assert missing.status == 1 and missing.text.startswith("✗ ")
    assert "--storm" in missing.text
    track_text = track_cmd(ctx, {"storm": "vance"})
    assert track_text.status == 0
    assert "Forecast track: Vance (ep222026)" in track_text.text
    assert "+12h 11.5N, 102.5W" in track_text.text
    assert "85 kt" in track_text.text
    assert track_text.text.rstrip().endswith("Disclosure line.")
    assert captured_storms == ["vance"]

    outlook_payload = {
        "ok": True,
        "basin": "atlantic",
        "headline": "Special Tropical Weather Outlook",
        "issued_text": "1005 AM EST Mon Dec 28 2026",
        "source_url": "https://www.nhc.noaa.gov/text/MIATWOAT.shtml",
        "text": "000\nABNT20 KNHC 281503\nTWOAT\n",
        "off_season": True,
    }
    monkeypatch.setattr(store_mod.StormStore, "outlook", lambda self, basin="atlantic": outlook_payload)
    outlook_cmd = _cli_handler(module, "storm outlook")
    outlook_text = outlook_cmd(ctx, {"basin": "atlantic"})
    assert outlook_text.status == 0
    assert "Special Tropical Weather Outlook — atlantic" in outlook_text.text
    assert "ABNT20 KNHC 281503" in outlook_text.text
    assert "Off-season product" in outlook_text.text
    outlook_json = outlook_cmd(ctx, {"basin": "atlantic", "json": True})
    assert json.loads(outlook_json.text)["off_season"] is True

    alerts_payload = {
        "ok": True,
        "count": 1,
        "fetched_at": "2027-01-02T05:45:00Z",
        "alerts": [
            {
                "id": "urn:oid:test-tsw",
                "event": "Tropical Storm Warning",
                "severity": "severe",
                "headline": "Tropical Storm Warning issued January 2",
                "area": "Coastal Example, FL",
                "expires": "2027-01-02T23:00:00Z",
                "url": "https://api.weather.gov/alerts/urn:oid:test-tsw",
            }
        ],
        "errors": [],
        "note": "Alerts note.",
    }
    captured_alerts = []

    def fake_alerts(self, *, state=None, lat=None, lon=None):
        captured_alerts.append((state, lat, lon))
        return alerts_payload

    monkeypatch.setattr(store_mod.StormStore, "alerts", fake_alerts)
    alerts_cmd = _cli_handler(module, "storm alerts")
    no_target = alerts_cmd(ctx, {})
    assert no_target.status == 1 and no_target.text.startswith("✗ ")
    assert "--state" in no_target.text
    alerts_text = alerts_cmd(ctx, {"state": "FL", "lat": None, "lon": None})
    assert alerts_text.status == 0
    assert "NWS tropical alerts: 1" in alerts_text.text
    assert "Tropical Storm Warning — Coastal Example, FL" in alerts_text.text
    alerts_json = alerts_cmd(ctx, {"state": None, "lat": 25.0, "lon": -80.0, "json": True})
    assert json.loads(alerts_json.text)["count"] == 1
    assert captured_alerts == [("FL", None, None), (None, 25.0, -80.0)]

    def boom(self, *args, **kwargs):
        raise store_mod.StormError("upstream broke", reason="network")

    monkeypatch.setattr(store_mod.StormStore, "active", boom)
    failed = active_cmd(ctx, {})
    assert failed.status == 1
    assert failed.text == "✗ upstream broke"

    def weird(self, *args, **kwargs):
        raise RuntimeError("non-StormError")

    monkeypatch.setattr(store_mod.StormStore, "status", weird)
    weird_result = status_cmd(ctx, {})
    assert weird_result.status == 1
    assert weird_result.text.startswith("✗ storm status failed (RuntimeError)")
