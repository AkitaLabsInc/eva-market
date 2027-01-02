"""US Transit Desk: manifest, per-agency GTFS parsing/calendar, RT decode,
key-missing (CTA param / WMATA header incl. static / 511 param) + MBTA
optional-key + health-only / static-unavailable paths, transport, CLI (offline)."""
from __future__ import annotations

import io
import json
import struct
import zipfile
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from conftest import ROOT, load_package, submodule

# 2027-01-04 12:00 UTC = 07:00 EST (America/New_York) on Monday 2027-01-04.
NOW_MON = datetime(2027, 1, 4, 12, 0, tzinfo=UTC).timestamp()
# 2027-01-06 05:05 UTC = 00:05 EST Wednesday 2027-01-06.
NOW_WED_EARLY = datetime(2027, 1, 6, 5, 5, tzinfo=UTC).timestamp()


def _gtfs_files(tz: str = "America/New_York", *, frequencies: bool = False) -> dict[str, str]:
    files = {
        "agency.txt": f"agency_id,agency_name,agency_url,agency_timezone,agency_lang,agency_phone\n1,Test Transit,https://example.com,{tz},en,555-0100\n",
        "feed_info.txt": "feed_publisher_name,feed_publisher_url,feed_lang,feed_start_date,feed_end_date,feed_version\nTest Transit,https://example.com,en,20270101,20271231,TEST1\n",
        "routes.txt": (
            "route_id,agency_id,route_short_name,route_long_name,route_desc,route_type,route_url,route_color,route_text_color\n"
            "101,1,101,Dunn St.,,3,,07495f,ffffff\n"
            "408,1,408,Niagara Falls,,3,,123456,ffffff\n"
        ),
        "stops.txt": (
            "stop_id,stop_code,stop_name,stop_desc,stop_lat,stop_lon,zone_id,stop_url,location_type,parent_station,stop_timezone,wheelchair_boarding\n"
            "S1,1001,Main St + King St,,43.160000,-79.240000,,,,,,1\n"
            "S2,1002,Queen St + Dock St,,43.170000,-79.250000,,,,,,1\n"
            "S3,1003,Far Stop,,43.700000,-79.000000,,,,,,1\n"
            "S4,1004,Main St + King St,,,,,,,,\n"
        ),
        "trips.txt": (
            "trip_id,route_id,service_id,trip_headsign,direction_id\n"
            "T1,101,SVC1,Outbound,0\n"
            "T2,101,SVC1,Longer Trip,1\n"
            "T6,408,SVC6,Saturday Trip,0\n"
            "T7,408,SVC1,Late Night,0\n"
        ),
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
            "SVC1,1,1,1,1,1,0,0,20270101,20271231\n"
            "SVC6,0,0,0,0,0,1,0,20270101,20271231\n"
        ),
        # 2027-01-04 (Mon): SVC1 removed, SVC6 added.
        "calendar_dates.txt": (
            "service_id,date,exception_type\n"
            "SVC1,20270104,2\n"
            "SVC6,20270104,1\n"
        ),
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "T1,07:05:00,07:05:00,S1,1\n"
            "T1,07:15:00,07:15:00,S2,2\n"
            "T2,07:35:00,07:35:00,S1,1\n"
            "T2,07:45:00,07:45:00,S2,2\n"
            "T2,07:55:00,07:55:00,S3,3\n"
            "T6,09:00:00,09:00:00,S1,1\n"
            "T7,24:10:00,24:10:00,S1,1\n"
            "T7,24:20:00,24:20:00,S2,2\n"
        ),
    }
    if frequencies:
        files["frequencies.txt"] = "trip_id,start_time,end_time,headway_secs\nT1,07:00:00,09:00:00,1800\n"
    return files


def _gtfs_zip(files=None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in (files or _gtfs_files()).items():
            archive.writestr(name, text)
    return buffer.getvalue()


# -- tiny protobuf encoder for RT fixtures ------------------------------------


def _varint(number: int) -> bytes:
    out = bytearray()
    while True:
        byte = number & 0x7F
        number >>= 7
        if number:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _fd_varint(field: int, value: int) -> bytes:
    return _varint((field << 3) | 0) + _varint(value)


def _fd_bytes(field: int, payload: bytes) -> bytes:
    return _varint((field << 3) | 2) + _varint(len(payload)) + payload


def _fd_text(field: int, text: str) -> bytes:
    return _fd_bytes(field, text.encode())


def _fd_f32(field: int, value: float) -> bytes:
    return _varint((field << 3) | 5) + struct.pack("<f", value)


def _header() -> bytes:
    return _fd_bytes(1, _fd_text(1, "2.0") + _fd_varint(3, 1798914640))


def _vp_feed() -> bytes:
    trip = _fd_text(1, "T1") + _fd_text(5, "408")
    position = _fd_f32(1, 43.16) + _fd_f32(2, -79.24) + _fd_f32(3, 90.0) + _fd_f32(5, 5.5)
    vehicle_desc = _fd_text(1, "2034")
    vehicle = _fd_bytes(1, trip) + _fd_bytes(2, position) + _fd_varint(5, 1798914640) + _fd_bytes(8, vehicle_desc)
    entity1 = _fd_bytes(2, _fd_text(1, "1") + _fd_bytes(4, vehicle))
    entity2 = _fd_bytes(2, _fd_text(1, "2"))  # no vehicle field -> skipped
    bad_position = _fd_f32(1, 999.0) + _fd_f32(2, -79.0)
    bad_vehicle = _fd_bytes(2, bad_position) + _fd_bytes(8, _fd_text(1, "9999"))
    entity3 = _fd_bytes(2, _fd_text(1, "3") + _fd_bytes(4, bad_vehicle))
    far_position = _fd_f32(1, 43.70) + _fd_f32(2, -79.0)
    far_vehicle = _fd_bytes(2, far_position) + _fd_varint(5, 1798914600) + _fd_bytes(8, _fd_text(1, "2110"))
    entity4 = _fd_bytes(2, _fd_text(1, "4") + _fd_bytes(4, far_vehicle))
    return _header() + entity1 + entity2 + entity3 + entity4


def _alerts_feed() -> bytes:
    return _header()


def _tu_feed() -> bytes:
    return _header() + _fd_bytes(2, _fd_text(1, "tu1"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _make_fetcher(routes, calls=None):
    def fetch(url, headers):
        if calls is not None:
            calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, BaseException):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch


def _default_fetcher(calls=None, **overrides):
    # Marker order matters: host-specific markers first (dict preserves order).
    routes = {
        # static GTFS zips (host-distinguished; several agencies share filenames)
        "gtfs_subway.zip": _gtfs_zip(),
        "www3.septa.org/developer/google_bus.zip": _gtfs_zip(_gtfs_files(frequencies=True)),
        "www3.septa.org/developer/google_rail.zip": _gtfs_zip(),
        "metro.kingcounty.gov": _gtfs_zip(_gtfs_files(tz="America/Los_Angeles")),
        "gitlab.com/LACMTA/gtfs_bus": _gtfs_zip(_gtfs_files(tz="America/Los_Angeles")),
        "gitlab.com/LACMTA/gtfs_rail": _gtfs_zip(_gtfs_files(tz="America/Los_Angeles")),
        "data.texas.gov/download/r4v4-vz24": _gtfs_zip(_gtfs_files(tz="America/Chicago")),
        "cdn.mbta.com/MBTA_GTFS.zip": _gtfs_zip(),
        "transitchicago.com/downloads": _gtfs_zip(_gtfs_files(tz="America/Chicago")),
        "bus-gtfs-static.zip": _gtfs_zip(),
        "rail-gtfs-static.zip": _gtfs_zip(),
        "bart.gov/dev/schedules": _gtfs_zip(_gtfs_files(tz="America/Los_Angeles")),
        "muni-gtfs.apps.sfmta.com": _gtfs_zip(_gtfs_files(tz="America/Los_Angeles")),
        "rtd-denver.com/files/gtfs/": _gtfs_zip(_gtfs_files(tz="America/Denver")),
        "dart.org/transitdata": _gtfs_zip(_gtfs_files(tz="America/Chicago")),
        "itsmarta.com/google_transit_feed": _gtfs_zip(),
        "viainfo.net/BusService": _gtfs_zip(_gtfs_files(tz="America/Chicago")),
        "sdmts.com/google_transit_files": _gtfs_zip(_gtfs_files(tz="America/Los_Angeles")),
        "metro.resourcespace.com": _gtfs_zip(_gtfs_files(tz="America/Chicago")),
        "developer.trimet.org/schedule": _gtfs_zip(_gtfs_files(tz="America/Los_Angeles")),
        # GTFS-Realtime protobuf
        "gtfsrt.prod.obanyc.com/vehiclePositions": _vp_feed(),
        "gtfsrt.prod.obanyc.com/tripUpdates": _tu_feed(),
        "gtfsrt.prod.obanyc.com/alerts": _alerts_feed(),
        "rtVehiclePosition.pb": _vp_feed(),
        "rtTripUpdates.pb": _tu_feed(),
        "rtServiceAlerts.pb": _alerts_feed(),
        "kcm-alerts-realtime-prod/vehiclepositions.pb": _vp_feed(),
        "kcm-alerts-realtime-prod/tripupdates.pb": _tu_feed(),
        "kcm-alerts-realtime-prod/alerts.pb": _alerts_feed(),
        "goswift.ly/real-time/lametro-rail/gtfs-rt-vehicle-positions": _vp_feed(),
        "goswift.ly/real-time/lametro/gtfs-rt-vehicle-positions": _vp_feed(),
        "gtfs-rt-trip-updates": _tu_feed(),
        "gtfs-rt-alerts": _alerts_feed(),
        "eiei-9rpf": _vp_feed(),
        "rmk2-acnw": _tu_feed(),
        "cdn.mbta.com/realtime/VehiclePositions.pb": _vp_feed(),
        "cdn.mbta.com/realtime/TripUpdates.pb": _tu_feed(),
        "cdn.mbta.com/realtime/Alerts.pb": _alerts_feed(),
        "GtfsRealtime/VehiclePositions.pb": _vp_feed(),
        "GtfsRealtime/TripUpdates.pb": _tu_feed(),
        "GtfsRealtime/ServiceAlerts.pb": _alerts_feed(),
        "bus-gtfsrt-vehiclepositions.pb": _vp_feed(),
        "bus-gtfsrt-tripupdates.pb": _tu_feed(),
        "bus-gtfsrt-alerts.pb": _alerts_feed(),
        "rail-gtfsrt-vehiclepositions.pb": _vp_feed(),
        "rail-gtfsrt-tripupdates.pb": _tu_feed(),
        "rail-gtfsrt-alerts.pb": _alerts_feed(),
        "api.bart.gov/gtfsrt/tripupdate.aspx": _tu_feed(),
        "api.bart.gov/gtfsrt/alerts.aspx": _alerts_feed(),
        "api.511.org/transit/vehiclepositions": _vp_feed(),
        "api.511.org/transit/tripupdates": _tu_feed(),
        "api.511.org/transit/servicealerts": _alerts_feed(),
        "open-data.rtd-denver.com/files/gtfs-rt/rtd/VehiclePosition.pb": _vp_feed(),
        "open-data.rtd-denver.com/files/gtfs-rt/rtd/TripUpdate.pb": _tu_feed(),
        "open-data.rtd-denver.com/files/gtfs-rt/rtd/Alerts.pb": _alerts_feed(),
        "gtfs-rt.itsmarta.com/TMGTFSRealTimeWebService/vehicle/vehiclepositions.pb": _vp_feed(),
        "gtfs-rt.itsmarta.com/TMGTFSRealTimeWebService/tripupdate/tripupdates.pb": _tu_feed(),
        "gtfs-rt.itsmarta.com/TMGTFSRealTimeWebService/alert/alerts.pb": _alerts_feed(),
        "gtfs.viainfo.net/vehicle/vehiclepositions.pb": _vp_feed(),
        "gtfs.viainfo.net/tripupdate/tripupdates.pb": _tu_feed(),
        "gtfs.viainfo.net/alert/alerts.pb": _alerts_feed(),
        "realtime.sdmts.com/api/api/gtfs_realtime/vehicle-positions-for-agency/MTS.pb": _vp_feed(),
        "realtime.sdmts.com/api/api/gtfs_realtime/trip-updates-for-agency/MTS.pb": _tu_feed(),
        "api.ridemetro.org/GtfsRealtime/TripUpdates": _tu_feed(),
        "api.ridemetro.org/v2alertspb/alerts.pb": _alerts_feed(),
        "developer.trimet.org/ws/gtfs/VehiclePositions": _vp_feed(),
        "developer.trimet.org/ws/V1/TripUpdate": _tu_feed(),
        "developer.trimet.org/ws/V1/FeedSpecAlerts": _alerts_feed(),
    }
    routes.update(overrides)
    return _make_fetcher(routes, calls)


def _service(tmp_path, fetcher=None, clock_ts=NOW_MON, environ=None, **settings):
    service_mod = submodule("service")
    return service_mod.UsTransitService(
        _services(tmp_path, **settings),
        fetcher=fetcher or _default_fetcher(),
        clock=lambda: clock_ts,
        environ={} if environ is None else environ,
    )


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


EXPECTED_AGENCIES = [
    "bart", "capmetro", "cta", "dart-dallas", "king-county-metro", "la-metro-bus",
    "la-metro-rail", "marta-atlanta", "mbta", "metro-houston", "mta-nyc", "mts-san-diego",
    "rtd-denver", "septa-bus", "septa-rail", "sf-muni", "trimet-portland",
    "valley-metro-phoenix", "via-san-antonio", "wmata-bus", "wmata-rail",
]


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "transit_next",
        "transit_realtime",
        "transit_route_detail",
        "transit_routes",
        "transit_status",
        "transit_stops_near",
    ]
    assert all(tool.toolset == "us-transit" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: us-transit-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  cache_ttl_seconds:" in text and "default: 86400" in text
    assert "  request_timeout_seconds:" in text and "default: 30" in text
    assert "  cta_api_key:" in text and "type: secret" in text and "env: CTA_API_KEY" in text
    assert "  wmata_api_key:" in text and "env: WMATA_API_KEY" in text
    assert "  sf511_api_key:" in text and "env: SF511_API_KEY" in text
    assert "  mbta_api_key:" in text and "env: MBTA_API_KEY" in text
    for host in ("api.wmata.com", "transitdata.transitchicago.com", "api.511.org",
                 "cdn.mbta.com", "gtfs.viainfo.net", "gtfsrt.prod.obanyc.com",
                 "www3.septa.org", "gitlab.com"):
        assert host in text
    cli_names = sorted(
        item.name for item in module.plugin.extensions if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "us-transit",
        "us-transit next",
        "us-transit realtime",
        "us-transit route",
        "us-transit routes",
        "us-transit status",
        "us-transit stops",
    ]
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "eva-us-transit-desk"' in pyproject
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    assert (ROOT / ".gitignore").exists()
    assert (ROOT / "assets" / "banner.png").exists()


def test_agency_config_shape_and_aliases(tmp_path):
    service = _service(tmp_path)
    service_mod = submodule("service")
    assert sorted(service_mod.AGENCIES) == EXPECTED_AGENCIES
    for key, cfg in service_mod.AGENCIES.items():
        assert cfg["label"] and cfg["timezone"].startswith("America/")
        assert cfg.get("verification_static") and cfg.get("verification_rt")
        if cfg.get("static_unavailable"):
            assert key == "valley-metro-phoenix"
            assert not cfg.get("static_urls")
            assert cfg.get("static_probe_urls")
        else:
            assert cfg.get("static_urls"), key
        if key in ("wmata-bus", "wmata-rail"):
            assert cfg.get("static_auth") == "wmata_api_key"
            assert cfg.get("rt_auth") == "wmata_api_key"
        if key == "mbta":
            assert cfg.get("rt_optional_auth") is True
    # Aliases resolve to canonical keys.
    assert service.resolve_agency("nyc")[0] == "mta-nyc"
    assert service.resolve_agency("Seattle")[0] == "king-county-metro"
    assert service.resolve_agency("Boston")[0] == "mbta"
    assert service.resolve_agency("houston")[0] == "metro-houston"
    with pytest.raises(service_mod.UsTransitError) as info:
        service.resolve_agency("nowhere")
    assert info.value.reason == "unknown_agency"
    assert "mta-nyc" in str(info.value)
    # NJ Transit is deliberately omitted, not fabricated.
    assert "nj-transit" not in service_mod.AGENCIES


def test_routes_search_and_per_agency_cache(tmp_path):
    calls = []
    fetcher = _default_fetcher(calls)
    service = _service(tmp_path, fetcher=fetcher)

    result = service.transit_routes("mta-nyc")
    assert result["ok"] is True
    assert result["agency"] == "mta-nyc"
    assert result["total"] == 2 and result["count"] == 2
    assert result["feed"]["counts"]["routes"] == 2
    assert result["feed"]["timezone"] == "America/New_York"
    assert result["feed"]["cached"] is False

    filtered = service.transit_routes("mta-nyc", "dunn")
    assert filtered["total"] == 1 and filtered["routes"][0]["route_id"] == "101"
    assert filtered["feed"]["cached"] is True

    mta_calls = [url for url, _ in calls if "gtfs_subway.zip" in url]
    assert len(mta_calls) == 1  # second call served from cache

    # A different agency has its own cache entry / download.
    other = service.transit_routes("septa-bus")
    assert other["agency"] == "septa-bus"
    assert other["feed"]["cached"] is False
    assert other["feed"]["has_frequencies"] is True
    assert other["feed"]["counts"]["frequencies"] == 1

    refreshed = service.transit_routes("mta-nyc", refresh=True)
    assert refreshed["feed"]["cached"] is False
    assert len([url for url, _ in calls if "gtfs_subway.zip" in url]) == 2


def test_stops_near_and_feed_timezone(tmp_path):
    service = _service(tmp_path)
    result = service.transit_stops_near("mta-nyc", 43.16, -79.24, radius_km=2.0, limit=20)
    assert result["total"] == 2
    assert result["stops"][0]["stop_id"] == "S1"
    assert result["stops"][0]["distance_km"] == 0.0

    # sf-muni fixture feed declares America/Los_Angeles: the feed timezone wins
    # over the agency default (also America/Los_Angeles here, so check the
    # Denver fixture instead for a differing default).
    denver = service.transit_stops_near("rtd-denver", 43.16, -79.24, radius_km=2.0)
    assert denver["feed"]["timezone"] == "America/Denver"
    assert denver["feed"]["timezone_default"] == "America/Denver"

    with pytest.raises(submodule("service").UsTransitError) as info:
        service.transit_stops_near("mta-nyc", 999, -79.24)
    assert info.value.reason == "invalid_coordinates"


def test_next_calendar_exceptions_after_midnight_and_frequencies(tmp_path):
    service = _service(tmp_path)

    tue = service.transit_next("mta-nyc", "S1", date_value="2027-01-05", limit=10)
    assert tue["timezone"] == "America/New_York"
    times = [(d["trip_id"], d["scheduled_time_local"]) for d in tue["departures"]]
    assert times[0] == ("T1", "07:05:00")
    assert ("T7", "00:10:00") in times  # GTFS 24:10 on the service day

    mon = service.transit_next("mta-nyc", "1001", date_value="2027-01-04")
    assert [d["trip_id"] for d in mon["departures"]] == ["T6"]

    by_name = service.transit_next("mta-nyc", "Main St + King St", date_value="2027-01-05", limit=1)
    assert by_name["matched_stop_count"] == 2

    early = _service(tmp_path, clock_ts=NOW_WED_EARLY)
    wed = early.transit_next("mta-nyc", "S1", limit=10)
    assert wed["date"] == "2027-01-06"
    assert wed["departures"][0]["trip_id"] == "T7"
    assert wed["departures"][0]["service_date"] == "2027-01-05"

    # frequencies.txt present (septa-bus fixture): flagged in summary + note.
    septa_next = service.transit_next("septa-bus", "S1", date_value="2027-01-05", limit=10)
    assert septa_next["feed"]["has_frequencies"] is True
    assert "frequencies.txt" in septa_next["note"]

    with pytest.raises(submodule("service").UsTransitError) as info:
        service.transit_next("mta-nyc", "NOPE-STOP")
    assert info.value.reason == "stop_not_found"


def test_route_detail_order_and_active_trip(tmp_path):
    service = _service(tmp_path)
    detail = service.transit_route_detail("mta-nyc", "101", date_value="2027-01-05")
    assert detail["route"]["route_id"] == "101"
    assert detail["trip_id"] == "T2"
    assert detail["trip_active_on_date"] is True
    assert [s["stop_id"] for s in detail["stops"]] == ["S1", "S2", "S3"]

    with pytest.raises(submodule("service").UsTransitError) as info:
        service.transit_route_detail("mta-nyc", "ZZZ")
    assert info.value.reason == "route_not_found"


def test_realtime_decode_filters_and_health(tmp_path):
    service = _service(tmp_path)
    result = service.transit_realtime("mta-nyc")
    assert result["ok"] is True
    assert result["decoded"] is True
    assert result["mode"] == "decoded"
    assert result["agency"] == "mta-nyc"
    assert result["gtfs_realtime_version"] == "2.0"
    assert result["total"] == 2
    assert result["skipped"] == 2
    veh = result["vehicles"][0]
    assert veh["vehicle_id"] == "2034"
    assert veh["route_id"] == "408"
    assert veh["latitude"] == pytest.approx(43.16, abs=1e-4)
    assert veh["speed"] == pytest.approx(5.5, abs=0.01)
    assert result["alerts"]["ok"] is True and result["alerts"]["entities"] == 0
    assert result["tripupdates"]["ok"] is True
    # Honest MTA labelling: bus RT configured; subway no-position note present.
    assert "subway" in result["note"].lower()

    near = service.transit_realtime("mta-nyc", 43.16, -79.24, radius_km=1.0)
    assert near["total"] == 1 and near["vehicles"][0]["vehicle_id"] == "2034"

    routed = service.transit_realtime("mta-nyc", route="408")
    assert routed["total"] == 1

    with pytest.raises(submodule("service").UsTransitError) as info:
        service.transit_realtime("mta-nyc", lat=43.16)
    assert info.value.reason == "invalid_coordinates"


def test_realtime_undecodable_and_empty_feeds_are_honest(tmp_path):
    garbage = _service(tmp_path, fetcher=_default_fetcher(**{"gtfsrt.prod.obanyc.com/vehiclePositions": b"\xff\x01garbage"}))
    result = garbage.transit_realtime("mta-nyc")
    assert result["decoded"] is False
    assert result["mode"] == "unavailable"
    assert result["vehicles"] == []
    assert "no positions invented" in result["note"]

    # Header-only feed: decodes cleanly to zero vehicles and says so.
    empty = _service(tmp_path, fetcher=_default_fetcher(**{"gtfsrt.prod.obanyc.com/vehiclePositions": _header()}))
    empty_result = empty.transit_realtime("mta-nyc")
    assert empty_result["decoded"] is True
    assert empty_result["total"] == 0 and empty_result["vehicles"] == []
    assert "header-only" in empty_result["note"]


def test_cta_key_missing_and_param_key(tmp_path):
    # No key anywhere: labelled key-missing result, endpoint never called.
    calls = []
    service = _service(tmp_path, fetcher=_default_fetcher(calls), environ={})
    missing = service.transit_realtime("cta")
    assert missing["decoded"] is False
    assert missing["mode"] == "key_missing"
    assert missing["vehicles"] == []
    assert missing["vehiclepositions"]["reason"] == "key_missing"
    assert missing["realtime_auth"]["present"] is False
    assert missing["realtime_auth"]["type"] == "api_key_param"
    assert not [url for url, _ in calls if "transitchicago.com" in url]
    assert "no positions are invented" in missing["note"]

    # Key via environment: sent as ?key= param, never echoed in the result.
    calls2 = []
    keyed = _service(tmp_path, fetcher=_default_fetcher(calls2), environ={"CTA_API_KEY": "SECRET_CTA_KEY"})
    ok = keyed.transit_realtime("cta")
    assert ok["decoded"] is True and ok["total"] == 2
    assert ok["realtime_auth"]["source"] == "environment"
    vp_urls = [url for url, _ in calls2 if "GtfsRealtime/VehiclePositions.pb" in url]
    assert vp_urls and "key=SECRET_CTA_KEY" in vp_urls[0]
    # Displayed endpoint redacts the key; secret never appears in output.
    assert "key=***" in ok["vehiclepositions"]["endpoint"]
    assert "SECRET_CTA_KEY" not in json.dumps(ok)


def test_wmata_header_key_realtime_and_static(tmp_path):
    # No key: realtime key_missing labelled, endpoint never called; and the
    # static GTFS tools also fail labelled key_missing (keyed zip).
    calls = []
    service = _service(tmp_path, fetcher=_default_fetcher(calls), environ={})
    missing = service.transit_realtime("wmata-bus")
    assert missing["mode"] == "key_missing"
    assert missing["realtime_auth"]["type"] == "api_key_header"
    assert missing["realtime_auth"]["setting"] == "wmata_api_key"
    assert not [url for url, _ in calls if "api.wmata.com" in url]

    with pytest.raises(submodule("service").UsTransitError) as info:
        service.transit_routes("wmata-bus")
    assert info.value.reason == "key_missing"
    assert "wmata_api_key" in str(info.value)
    assert not [url for url, _ in calls if "api.wmata.com" in url]

    with pytest.raises(submodule("service").UsTransitError) as info2:
        service.transit_routes("wmata-rail")
    assert info2.value.reason == "key_missing"

    # Key via settings: sent as api_key HEADER on both RT and static calls,
    # never echoed anywhere.
    calls2 = []
    keyed = _service(tmp_path, fetcher=_default_fetcher(calls2), environ={}, wmata_api_key="SECRET_WMATA_KEY")
    ok = keyed.transit_realtime("wmata-bus")
    assert ok["decoded"] is True and ok["total"] == 2
    rt_calls = [(url, headers) for url, headers in calls2 if "bus-gtfsrt-vehiclepositions" in url]
    assert rt_calls and rt_calls[0][1].get("api_key") == "SECRET_WMATA_KEY"
    assert "SECRET_WMATA_KEY" not in json.dumps(ok)

    routes = keyed.transit_routes("wmata-bus")
    assert routes["total"] == 2
    static_calls = [(url, headers) for url, headers in calls2 if "bus-gtfs-static.zip" in url]
    assert static_calls and static_calls[0][1].get("api_key") == "SECRET_WMATA_KEY"
    assert "SECRET_WMATA_KEY" not in json.dumps(routes)

    # Key via environment only.
    env_keyed = _service(tmp_path, fetcher=_default_fetcher(), environ={"WMATA_API_KEY": "ENV_WMATA_KEY"})
    env_ok = env_keyed.transit_realtime("wmata-rail")
    assert env_ok["decoded"] is True
    assert env_ok["realtime_auth"]["source"] == "environment"
    assert "ENV_WMATA_KEY" not in json.dumps(env_ok)


def test_sf511_key_missing_and_param_key(tmp_path):
    calls = []
    service = _service(tmp_path, fetcher=_default_fetcher(calls), environ={})
    missing = service.transit_realtime("sf-muni")
    assert missing["mode"] == "key_missing"
    assert missing["realtime_auth"]["type"] == "api_key_param"
    assert missing["realtime_auth"]["setting"] == "sf511_api_key"
    assert not [url for url, _ in calls if "api.511.org" in url]

    calls2 = []
    keyed = _service(tmp_path, fetcher=_default_fetcher(calls2), environ={}, sf511_api_key="SECRET_511_KEY")
    ok = keyed.transit_realtime("sf-muni")
    assert ok["decoded"] is True and ok["total"] == 2
    assert ok["realtime_auth"]["source"] == "settings"
    vp_urls = [url for url, _ in calls2 if "api.511.org/transit/vehiclepositions" in url]
    assert vp_urls and "api_key=SECRET_511_KEY" in vp_urls[0]
    assert "agency=SF" in vp_urls[0]
    assert "api_key=***" in ok["vehiclepositions"]["endpoint"]
    assert "SECRET_511_KEY" not in json.dumps(ok)

    # Static SF Muni is keyless (SFMTA host) even with no 511 key configured.
    static_ok = service.transit_routes("sf-muni")
    assert static_ok["total"] == 2


def test_mbta_optional_key_keyless_and_keyed(tmp_path):
    # No key: standard .pb feeds are keyless — decodes, never key_missing.
    calls = []
    service = _service(tmp_path, fetcher=_default_fetcher(calls), environ={})
    result = service.transit_realtime("mbta")
    assert result["decoded"] is True and result["mode"] == "decoded"
    assert result["total"] == 2
    assert result["realtime_auth"]["type"] == "optional_api_key_param"
    assert result["realtime_auth"]["required"] is False
    assert result["realtime_auth"]["present"] is False
    vp_urls = [url for url, _ in calls if "cdn.mbta.com/realtime/VehiclePositions.pb" in url]
    assert vp_urls and "api_key=" not in vp_urls[0]

    # Key set (env): appended as api_key param, redacted in display URL.
    calls2 = []
    keyed = _service(tmp_path, fetcher=_default_fetcher(calls2), environ={"MBTA_API_KEY": "SECRET_MBTA_KEY"})
    ok = keyed.transit_realtime("mbta")
    assert ok["decoded"] is True
    assert ok["realtime_auth"]["source"] == "environment"
    assert ok["realtime_auth"]["present"] is True
    vp_urls2 = [url for url, _ in calls2 if "cdn.mbta.com/realtime/VehiclePositions.pb" in url]
    assert vp_urls2 and "api_key=SECRET_MBTA_KEY" in vp_urls2[0]
    assert "api_key=***" in ok["vehiclepositions"]["endpoint"]
    assert "SECRET_MBTA_KEY" not in json.dumps(ok)


def test_health_only_and_static_unavailable_agencies(tmp_path):
    calls = []
    service = _service(tmp_path, fetcher=_default_fetcher(calls))

    bart = service.transit_realtime("bart")
    assert bart["mode"] == "health_only" and bart["decoded"] is False
    assert bart["vehicles"] == []
    assert bart["vehiclepositions"]["reason"] == "not_configured"
    assert bart["tripupdates"]["ok"] is True  # tripupdate.aspx health probed

    la = service.transit_realtime("la-metro-bus")
    assert la["mode"] == "health_only" and la["decoded"] is False
    assert la["vehicles"] == []
    assert "Swiftly" in la["note"] or "goswift" in la["note"].lower() or "401" in str(la.get("vehiclepositions"))

    # Health-only with a configured VP URL: VP endpoint is health-probed
    # (offline fixture returns a feed; live probe recorded HTTP 401).
    assert la["vehiclepositions"]["endpoint"] and "goswift.ly" in la["vehiclepositions"]["endpoint"]
    assert la["vehiclepositions"]["ok"] is True

    dart = service.transit_realtime("dart-dallas")
    assert dart["mode"] == "health_only" and dart["vehicles"] == []
    assert dart["vehiclepositions"]["reason"] == "not_configured"

    valley = service.transit_realtime("valley-metro-phoenix")
    assert valley["mode"] == "health_only" and valley["vehicles"] == []

    # Valley Metro static tools refuse with the labelled reason.
    with pytest.raises(submodule("service").UsTransitError) as info:
        service.transit_routes("valley-metro-phoenix")
    assert info.value.reason == "static_unavailable"
    assert not [url for url, _ in calls if "phoenixopendata" in url]


def test_status_probe_and_no_probe(tmp_path):
    def exploding(url, headers):
        raise AssertionError("status(probe=False) must not fetch")

    service_mod = submodule("service")
    cold = service_mod.UsTransitService(
        _services(tmp_path), fetcher=exploding, clock=lambda: NOW_MON, environ={})
    status = cold.status(probe=False)
    assert status["ok"] is True
    assert status["plugin"] == "us-transit-desk"
    assert status["agency_count"] == 21
    assert status["settings"]["cache_ttl_seconds"] == 86400
    assert status["settings"]["request_timeout_seconds"] == 30
    assert status["settings"]["cta_api_key"]["present"] is False
    assert status["settings"]["wmata_api_key"]["present"] is False
    assert status["settings"]["sf511_api_key"]["present"] is False
    assert status["settings"]["mbta_api_key"]["present"] is False
    assert status["probes"] == []
    by_agency = {a["agency"]: a for a in status["agencies"]}
    assert by_agency["mta-nyc"]["realtime"]["mode"] == "keyless"
    assert by_agency["mbta"]["realtime"]["mode"] == "keyless"
    assert by_agency["mbta"]["realtime"]["auth"]["required"] is False
    assert by_agency["cta"]["realtime"]["mode"] == "api_key_required"
    assert by_agency["sf-muni"]["realtime"]["mode"] == "api_key_required"
    assert by_agency["wmata-bus"]["realtime"]["mode"] == "api_key_required"
    assert by_agency["wmata-bus"]["static"]["auth"]["type"] == "api_key_header"
    assert by_agency["bart"]["realtime"]["mode"] == "health_only"
    assert by_agency["valley-metro-phoenix"]["realtime"]["mode"] == "health_only"
    assert by_agency["valley-metro-phoenix"]["static"]["static_unavailable"] is True
    assert by_agency["valley-metro-phoenix"]["static"]["configured"] is False
    assert "api.wmata.com" in status["allowed_hosts"]
    assert "gtfs.viainfo.net" in status["allowed_hosts"]
    assert status["fallbacks"][0]["name"] == "NJ Transit (intentionally omitted)"

    # Single-agency probe: static load + RT health, key-missing for cta.
    service = _service(tmp_path, environ={})
    probed = service.status("mta-nyc", probe=True)
    names = {p["name"]: p for p in probed["probes"]}
    assert names["mta-nyc:static_gtfs"]["ok"] is True
    assert names["mta-nyc:static_gtfs"]["counts"]["routes"] == 2
    assert names["mta-nyc:vehiclepositions"]["ok"] is True
    assert names["mta-nyc:vehiclepositions"]["decoded_vehicles"] == 2

    cta_probed = service.status("cta", probe=True)
    cta_names = {p["name"]: p for p in cta_probed["probes"]}
    assert cta_names["cta:static_gtfs"]["ok"] is True  # static is keyless
    assert cta_names["cta:vehiclepositions"]["reason"] == "key_missing"

    wmata_probed = service.status("wmata-bus", probe=True)
    wmata_names = {p["name"]: p for p in wmata_probed["probes"]}
    assert wmata_names["wmata-bus:static_gtfs"]["reason"] == "key_missing"
    assert wmata_names["wmata-bus:vehiclepositions"]["reason"] == "key_missing"

    valley_probed = service.status("valley-metro-phoenix", probe=True)
    valley_names = {p["name"]: p for p in valley_probed["probes"]}
    assert valley_names["valley-metro-phoenix:static_gtfs"]["reason"] == "static_unavailable"


def test_status_all_agency_probe_does_not_download_static(tmp_path):
    calls = []

    def generic_fetch(url, headers):
        calls.append(url)
        if ".zip" in url:
            return _gtfs_zip()
        return _header()

    service = _service(tmp_path, fetcher=generic_fetch, environ={})
    probed = service.status(probe=True)
    assert probed["agency"] is None
    assert probed["probes"]
    # No static zip downloads in all-agency mode (RT health + cache only).
    assert not [u for u in calls if ".zip" in u]


def test_transport_guards(tmp_path):
    service_mod = submodule("service")
    transport_mod = submodule("transport")
    transport = transport_mod.HttpTransport(services=None, timeout=1.0)

    # VIA http allowed for its host only; other http refused.
    transport._check_url("x", "http://gtfs.viainfo.net/vehicle/vehiclepositions.pb", {"gtfs.viainfo.net"})
    with pytest.raises(transport_mod.FetchError):
        transport._check_url("x", "http://example.com/feed.pb", {"example.com"})
    # Non-allow-listed host refused even over https.
    with pytest.raises(transport_mod.FetchError):
        transport._check_url("x", "https://evil.example.com/feed.pb", {"gtfs.viainfo.net"})
    # Credentialed URL refused.
    with pytest.raises(transport_mod.FetchError):
        transport._check_url("x", "https://user:pw@cdn.mbta.com/realtime/VehiclePositions.pb", {"cdn.mbta.com"})
    # Redirect: CapMetro presigned S3 suffix allowed; other hosts refused.
    transport._check_redirect_url("x", "https://sa-core-blob.s3-fips.us-east-1.amazonaws.com/files/x", {"data.texas.gov"}, (".amazonaws.com",))
    with pytest.raises(transport_mod.FetchError):
        transport._check_redirect_url("x", "https://evil.example.com/x", {"data.texas.gov"}, (".amazonaws.com",))
    # Public-address guard: private IP literal refused even though http host check would pass.
    with pytest.raises(ValueError):
        transport_mod.ensure_public_http_url("http://10.0.0.5/feed.zip", allow_http_hosts=frozenset({"10.0.0.5"}))
    assert "gtfs.viainfo.net" in transport_mod.HTTP_HOSTS
    for host in ("api.wmata.com", "transitdata.transitchicago.com", "api.511.org",
                 "cdn.mbta.com", "gtfs.viainfo.net", "gtfsrt.prod.obanyc.com",
                 "www3.septa.org", "gitlab.com", "data.texas.gov"):
        assert host in service_mod.ALLOWED_HOSTS


def test_tool_handlers_and_params_validation(tmp_path, monkeypatch):
    module = load_package()
    tools_mod = submodule("tools")
    service_mod = submodule("service")
    services = _services(tmp_path)

    assert tools_mod.StatusParams().probe is True
    assert tools_mod.StatusParams().agency is None
    assert tools_mod.StopsNearParams(agency="mbta", lat=43.16, lon=-79.24).radius_km == 2.0
    assert tools_mod.NextParams(agency="mbta", stop="S1").limit == 10
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.StopsNearParams(agency="mbta", lat=999, lon=-79.24)
    with pytest.raises(ValidationError):
        tools_mod.NextParams(agency="mbta", stop="")
    with pytest.raises(ValidationError):
        tools_mod.RoutesParams(agency="mbta", limit=201)
    with pytest.raises(ValidationError):
        tools_mod.RealtimeParams(agency="mbta", limit=0)

    def boom(self, *args, **kwargs):
        raise service_mod.UsTransitError("nope.", reason="stop_not_found")

    monkeypatch.setattr(service_mod.UsTransitService, "transit_next", boom)
    failed = tools_mod.transit_next(services, tools_mod.NextParams(agency="mbta", stop="S1"))
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "stop_not_found"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(service_mod.UsTransitService, "transit_next", kaboom)
    generic = tools_mod.transit_next(services, tools_mod.NextParams(agency="mbta", stop="S1"))
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"

    for name in (
        "transit_status", "transit_routes", "transit_stops_near",
        "transit_next", "transit_route_detail", "transit_realtime",
    ):
        assert callable(getattr(module, name))


def test_cli_commands_and_json(tmp_path, monkeypatch):
    module = load_package()
    service_mod = submodule("service")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="us-transit-desk", services=services)

    root_cmd = _cli_handler(module, "us-transit")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva us-transit status" in root_result.text

    fixture = _default_fetcher()

    def fake_fetch(self, provider, url, *, allowed_hosts=None, accept="*/*", max_bytes=None, headers_extra=None, redirect_suffixes=()):
        payload = fixture(url, {"Accept": accept})
        if isinstance(payload, (dict, list)):
            return json.dumps(payload).encode()
        if isinstance(payload, str):
            return payload.encode()
        return payload

    monkeypatch.setattr(service_mod.UsTransitService, "_fetch_bytes", fake_fetch)

    status_cmd = _cli_handler(module, "us-transit status")
    human = status_cmd(ctx, {"agency": None, "no_probe": True, "json": False})
    assert human.status == 0
    assert "US Transit Desk" in human.text
    as_json = status_cmd(ctx, {"agency": None, "no_probe": True, "json": True})
    assert as_json.status == 0
    assert json.loads(as_json.text)["plugin"] == "us-transit-desk"

    routes_cmd = _cli_handler(module, "us-transit routes")
    missing_agency = routes_cmd(ctx, {"agency": None})
    assert missing_agency.status == 1
    routes_json = routes_cmd(ctx, {"agency": "mta-nyc", "query": "dunn", "limit": 50, "offset": 0, "refresh": False, "json": True})
    assert routes_json.status == 0
    payload = json.loads(routes_json.text)
    assert payload["agency"] == "mta-nyc" and payload["total"] == 1

    stops_cmd = _cli_handler(module, "us-transit stops")
    missing_lat = stops_cmd(ctx, {"agency": "mta-nyc", "lat": None, "lon": None})
    assert missing_lat.status == 1 and "--lat" in missing_lat.text
    stops_json = stops_cmd(ctx, {"agency": "mta-nyc", "lat": 43.16, "lon": -79.24, "radius_km": 2.0, "limit": 20, "refresh": False, "json": True})
    assert stops_json.status == 0
    assert json.loads(stops_json.text)["stops"][0]["stop_id"] == "S1"

    next_cmd = _cli_handler(module, "us-transit next")
    next_json = next_cmd(ctx, {"agency": "mta-nyc", "stop": "S1", "limit": 10, "date": "2027-01-05", "refresh": False, "json": True})
    assert next_json.status == 0
    assert json.loads(next_json.text)["departures"][0]["trip_id"] == "T1"

    route_cmd = _cli_handler(module, "us-transit route")
    route_human = route_cmd(ctx, {"agency": "mta-nyc", "route": "101", "date": "2027-01-05", "refresh": False, "json": False})
    assert route_human.status == 0
    assert "Far Stop" in route_human.text

    realtime_cmd = _cli_handler(module, "us-transit realtime")
    rt_json = realtime_cmd(ctx, {"agency": "mta-nyc", "lat": None, "lon": None, "radius_km": None, "route": None, "limit": 50, "json": True})
    assert rt_json.status == 0
    rt_payload = json.loads(rt_json.text)
    assert rt_payload["decoded"] is True and rt_payload["vehicles"][0]["vehicle_id"] == "2034"

    rt_key_missing = realtime_cmd(ctx, {"agency": "cta", "lat": None, "lon": None, "radius_km": None, "route": None, "limit": 50, "json": False})
    assert rt_key_missing.status == 0
    assert "key_missing" in rt_key_missing.text or "API key" in rt_key_missing.text

    bad_agency = routes_cmd(ctx, {"agency": "nowhere", "query": None, "limit": 50, "offset": 0, "refresh": False, "json": True})
    assert bad_agency.status == 1 and bad_agency.text.startswith("✗")
