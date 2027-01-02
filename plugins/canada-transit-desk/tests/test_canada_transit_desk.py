"""Canada Transit Desk: manifest, per-agency GTFS parsing/calendar, RT decode,
key-missing / health-only / licence-gated paths, transport, CLI (offline)."""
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

# 2027-01-04 12:00 UTC = 07:00 EST (America/Toronto) on Monday 2027-01-04.
NOW_MON = datetime(2027, 1, 4, 12, 0, tzinfo=UTC).timestamp()
# 2027-01-06 05:05 UTC = 00:05 EST Wednesday 2027-01-06.
NOW_WED_EARLY = datetime(2027, 1, 6, 5, 5, tzinfo=UTC).timestamp()


def _gtfs_files(tz: str = "America/Toronto", *, frequencies: bool = False) -> dict[str, str]:
    files = {
        "agency.txt": f"agency_id,agency_name,agency_url,agency_timezone,agency_lang,agency_phone\n1,Test Transit,https://example.ca,{tz},en,555-0100\n",
        "feed_info.txt": "feed_publisher_name,feed_publisher_url,feed_lang,feed_start_date,feed_end_date,feed_version\nTest Transit,https://example.ca,en,20270101,20271231,TEST1\n",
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
    # Marker order matters: more specific markers first (dict preserves order).
    routes = {
        "opendata_ttc_schedules.zip": _gtfs_zip(),
        "gtfs_stm.zip": _gtfs_zip(_gtfs_files(tz="America/Montreal")),
        "GTFS/GTFS.zip": _gtfs_zip(_gtfs_files(tz="America/Vancouver", frequencies=True)),
        "google_transit.zip": _gtfs_zip(_gtfs_files(tz="America/Vancouver", frequencies=True)),
        "gtfs-miway": _gtfs_zip(),
        "gtfsrt/vehicles": _vp_feed(),
        "vehiclePositions": _vp_feed(),
        "vehiclepositions": _vp_feed(),
        "VehiclePositions.pb": _vp_feed(),
        "merged_VehiclePosition.pb": _vp_feed(),
        "vehicleupdates.pb": _vp_feed(),
        "gtfsposition": _vp_feed(),
        "gtfsrealtime": _tu_feed(),
        "gtfsalerts": _alerts_feed(),
        "gtfsrt/trips": _tu_feed(),
        "gtfsrt/alerts": _alerts_feed(),
        "TripUpdates": _tu_feed(),
        "Alerts.pb": _alerts_feed(),
        "tripUpdates": _tu_feed(),
        "tripupdates": _tu_feed(),
        "alerts": _alerts_feed(),
    }
    routes.update(overrides)
    return _make_fetcher(routes, calls)


def _service(tmp_path, fetcher=None, clock_ts=NOW_MON, environ=None, **settings):
    service_mod = submodule("service")
    return service_mod.CanadaTransitService(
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
    "barrie", "bctransit-kamloops", "bctransit-victoria", "brampton", "calgary",
    "ets", "london", "milton", "miway", "regina", "rtc", "sarnia", "stm",
    "translink", "ttc", "whitehorse", "yellowknife",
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
    assert all(tool.toolset == "canada-transit" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: canada-transit-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  cache_ttl_seconds:" in text and "default: 86400" in text
    assert "  request_timeout_seconds:" in text and "default: 30" in text
    assert "  stm_api_key:" in text and "type: secret" in text and "env: STM_API_KEY" in text
    assert "  translink_api_key:" in text and "env: TRANSLINK_API_KEY" in text
    for host in ("bustime.ttc.ca", "api.stm.info", "gtfsapi.translink.ca", "gtfs.ltconline.ca", "metrolinx.tmix.se", "passio3.com"):
        assert host in text
    cli_names = sorted(
        item.name for item in module.plugin.extensions if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "canada-transit",
        "canada-transit next",
        "canada-transit realtime",
        "canada-transit route",
        "canada-transit routes",
        "canada-transit status",
        "canada-transit stops",
    ]
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "eva-canada-transit-desk"' in pyproject
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    assert (ROOT / ".gitignore").exists()


def test_agency_config_shape_and_aliases(tmp_path):
    service = _service(tmp_path)
    service_mod = submodule("service")
    assert sorted(service_mod.AGENCIES) == EXPECTED_AGENCIES
    for key, cfg in service_mod.AGENCIES.items():
        assert cfg["label"] and cfg["timezone"].startswith("America/")
        assert cfg.get("verification_static") and cfg.get("verification_rt")
        if cfg.get("licence_gated"):
            assert key == "barrie"
            assert not cfg.get("static_urls")
        elif key != "barrie":
            assert cfg.get("static_urls"), key
    # Aliases resolve to canonical keys.
    assert service.resolve_agency("Toronto")[0] == "ttc"
    assert service.resolve_agency("victoria")[0] == "bctransit-victoria"
    assert service.resolve_agency("Edmonton")[0] == "ets"
    with pytest.raises(service_mod.CanadaTransitError) as info:
        service.resolve_agency("nowhere")
    assert info.value.reason == "unknown_agency"
    assert "ttc" in str(info.value)


def test_routes_search_and_per_agency_cache(tmp_path):
    calls = []
    fetcher = _default_fetcher(calls)
    service = _service(tmp_path, fetcher=fetcher)

    result = service.transit_routes("ttc")
    assert result["ok"] is True
    assert result["agency"] == "ttc"
    assert result["total"] == 2 and result["count"] == 2
    assert result["feed"]["counts"]["routes"] == 2
    assert result["feed"]["timezone"] == "America/Toronto"
    assert result["feed"]["cached"] is False

    filtered = service.transit_routes("ttc", "dunn")
    assert filtered["total"] == 1 and filtered["routes"][0]["route_id"] == "101"
    assert filtered["feed"]["cached"] is True

    ttc_calls = [url for url, _ in calls if "opendata_ttc_schedules.zip" in url]
    assert len(ttc_calls) == 1  # second call served from cache

    # A different agency has its own cache entry / download.
    other = service.transit_routes("ets")
    assert other["agency"] == "ets"
    assert other["feed"]["cached"] is False
    assert other["feed"]["has_frequencies"] is True
    assert other["feed"]["counts"]["frequencies"] == 1

    refreshed = service.transit_routes("ttc", refresh=True)
    assert refreshed["feed"]["cached"] is False
    assert len([url for url, _ in calls if "opendata_ttc_schedules.zip" in url]) == 2


def test_stops_near_and_feed_timezone(tmp_path):
    service = _service(tmp_path)
    result = service.transit_stops_near("ttc", 43.16, -79.24, radius_km=2.0, limit=20)
    assert result["total"] == 2
    assert result["stops"][0]["stop_id"] == "S1"
    assert result["stops"][0]["distance_km"] == 0.0

    # ets fixture feed declares America/Vancouver: the feed timezone wins
    # over the agency default (America/Edmonton).
    ets = service.transit_stops_near("ets", 43.16, -79.24, radius_km=2.0)
    assert ets["feed"]["timezone"] == "America/Vancouver"
    assert ets["feed"]["timezone_default"] == "America/Edmonton"

    with pytest.raises(submodule("service").CanadaTransitError) as info:
        service.transit_stops_near("ttc", 999, -79.24)
    assert info.value.reason == "invalid_coordinates"


def test_next_calendar_exceptions_after_midnight_and_frequencies(tmp_path):
    service = _service(tmp_path)

    tue = service.transit_next("ttc", "S1", date_value="2027-01-05", limit=10)
    assert tue["timezone"] == "America/Toronto"
    times = [(d["trip_id"], d["scheduled_time_local"]) for d in tue["departures"]]
    assert times[0] == ("T1", "07:05:00")
    assert ("T7", "00:10:00") in times  # GTFS 24:10 on the service day

    mon = service.transit_next("ttc", "1001", date_value="2027-01-04")
    assert [d["trip_id"] for d in mon["departures"]] == ["T6"]

    by_name = service.transit_next("ttc", "Main St + King St", date_value="2027-01-05", limit=1)
    assert by_name["matched_stop_count"] == 2

    early = _service(tmp_path, clock_ts=NOW_WED_EARLY)
    wed = early.transit_next("ttc", "S1", limit=10)
    assert wed["date"] == "2027-01-06"
    assert wed["departures"][0]["trip_id"] == "T7"
    assert wed["departures"][0]["service_date"] == "2027-01-05"

    # frequencies.txt present (ets fixture): flagged in summary + note.
    ets_next = service.transit_next("ets", "S1", date_value="2027-01-05", limit=10)
    assert ets_next["feed"]["has_frequencies"] is True
    assert "frequencies.txt" in ets_next["note"]

    with pytest.raises(submodule("service").CanadaTransitError) as info:
        service.transit_next("ttc", "NOPE-STOP")
    assert info.value.reason == "stop_not_found"


def test_route_detail_order_and_active_trip(tmp_path):
    service = _service(tmp_path)
    detail = service.transit_route_detail("ttc", "101", date_value="2027-01-05")
    assert detail["route"]["route_id"] == "101"
    assert detail["trip_id"] == "T2"
    assert detail["trip_active_on_date"] is True
    assert [s["stop_id"] for s in detail["stops"]] == ["S1", "S2", "S3"]

    with pytest.raises(submodule("service").CanadaTransitError) as info:
        service.transit_route_detail("ttc", "ZZZ")
    assert info.value.reason == "route_not_found"


def test_realtime_decode_filters_and_health(tmp_path):
    service = _service(tmp_path)
    result = service.transit_realtime("ttc")
    assert result["ok"] is True
    assert result["decoded"] is True
    assert result["mode"] == "decoded"
    assert result["agency"] == "ttc"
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

    near = service.transit_realtime("ttc", 43.16, -79.24, radius_km=1.0)
    assert near["total"] == 1 and near["vehicles"][0]["vehicle_id"] == "2034"

    routed = service.transit_realtime("ttc", route="408")
    assert routed["total"] == 1

    with pytest.raises(submodule("service").CanadaTransitError) as info:
        service.transit_realtime("ttc", lat=43.16)
    assert info.value.reason == "invalid_coordinates"


def test_realtime_undecodable_and_empty_feeds_are_honest(tmp_path):
    garbage = _service(tmp_path, fetcher=_default_fetcher(**{"gtfsrt/vehicles": b"\xff\x01garbage"}))
    result = garbage.transit_realtime("ttc")
    assert result["decoded"] is False
    assert result["mode"] == "unavailable"
    assert result["vehicles"] == []
    assert "no positions invented" in result["note"]

    # Header-only feed (like Calgary/BC Transit vehicle feeds at probe time):
    # decodes cleanly to zero vehicles and says so.
    empty = _service(tmp_path, fetcher=_default_fetcher(**{"gtfsrt/vehicles": _header()}))
    empty_result = empty.transit_realtime("ttc")
    assert empty_result["decoded"] is True
    assert empty_result["total"] == 0 and empty_result["vehicles"] == []
    assert "header-only" in empty_result["note"]


def test_stm_key_missing_and_header_key(tmp_path):
    # No key anywhere: labelled key-missing result, endpoint never called.
    calls = []
    service = _service(tmp_path, fetcher=_default_fetcher(calls), environ={})
    missing = service.transit_realtime("stm")
    assert missing["decoded"] is False
    assert missing["mode"] == "key_missing"
    assert missing["vehicles"] == []
    assert missing["vehiclepositions"]["reason"] == "key_missing"
    assert missing["realtime_auth"]["present"] is False
    assert not [url for url, _ in calls if "api.stm.info" in url]
    assert "no positions are invented" in missing["note"]

    # Key via settings: sent as apiKey header, never echoed in the result.
    calls2 = []
    keyed = _service(tmp_path, fetcher=_default_fetcher(calls2), environ={}, stm_api_key="SECRET_STM_KEY")
    ok = keyed.transit_realtime("stm")
    assert ok["decoded"] is True and ok["total"] == 2
    assert ok["realtime_auth"] == {"type": "api_key_header", "setting": "stm_api_key", "environment": "STM_API_KEY", "present": True, "source": "settings"}
    vp_calls = [(url, headers) for url, headers in calls2 if "vehiclePositions" in url]
    assert vp_calls and vp_calls[0][1].get("apiKey") == "SECRET_STM_KEY"
    assert "SECRET_STM_KEY" not in json.dumps(ok)

    # Key via environment only.
    env_keyed = _service(tmp_path, fetcher=_default_fetcher(), environ={"STM_API_KEY": "ENV_STM_KEY"})
    env_ok = env_keyed.transit_realtime("stm")
    assert env_ok["realtime_auth"]["source"] == "environment"
    assert "ENV_STM_KEY" not in json.dumps(env_ok)


def test_translink_key_missing_and_param_key(tmp_path):
    calls = []
    service = _service(tmp_path, fetcher=_default_fetcher(calls), environ={})
    missing = service.transit_realtime("translink")
    assert missing["mode"] == "key_missing"
    assert missing["realtime_auth"]["type"] == "api_key_param"
    assert not [url for url, _ in calls if "gtfsapi.translink.ca" in url]

    calls2 = []
    keyed = _service(tmp_path, fetcher=_default_fetcher(calls2), environ={"TRANSLINK_API_KEY": "SECRET_TL_KEY"})
    ok = keyed.transit_realtime("translink")
    assert ok["decoded"] is True
    vp_urls = [url for url, _ in calls2 if "gtfsposition" in url]
    assert vp_urls and "apikey=SECRET_TL_KEY" in vp_urls[0]
    # Displayed endpoint redacts the key; secret never appears in output.
    assert "apikey=***" in ok["vehiclepositions"]["endpoint"]
    assert "SECRET_TL_KEY" not in json.dumps(ok)
    assert ok["realtime_auth"]["source"] == "environment"


def test_health_only_and_licence_gated_agencies(tmp_path):
    calls = []
    service = _service(tmp_path, fetcher=_default_fetcher(calls))

    rtc = service.transit_realtime("rtc")
    assert rtc["mode"] == "health_only" and rtc["decoded"] is False
    assert rtc["vehicles"] == []
    assert rtc["vehiclepositions"]["reason"] == "not_configured"

    milton = service.transit_realtime("milton")
    assert milton["mode"] == "health_only"
    assert milton["vehicles"] == []
    assert "Sarnia" in milton["note"]

    regina = service.transit_realtime("regina")
    assert regina["mode"] == "health_only"
    assert regina["alerts"]["ok"] is True  # alerts.pb health probed

    barrie = service.transit_realtime("barrie")
    assert barrie["mode"] == "licence_gated"
    assert barrie["vehicles"] == []
    assert barrie["page_url"].startswith("https://www.barrie.ca/")
    assert not [url for url, _ in calls if "myridebarrie" in url]

    # Barrie static tools refuse with the labelled reason (gate not bypassed).
    with pytest.raises(submodule("service").CanadaTransitError) as info:
        service.transit_routes("barrie")
    assert info.value.reason == "licence_gated"
    assert "barrie.ca" in str(info.value)


def test_status_probe_and_no_probe(tmp_path):
    def exploding(url, headers):
        raise AssertionError("status(probe=False) must not fetch")

    service_mod = submodule("service")
    cold = service_mod.CanadaTransitService(
        _services(tmp_path), fetcher=exploding, clock=lambda: NOW_MON, environ={})
    status = cold.status(probe=False)
    assert status["ok"] is True
    assert status["plugin"] == "canada-transit-desk"
    assert status["agency_count"] == 17
    assert status["settings"]["cache_ttl_seconds"] == 86400
    assert status["settings"]["request_timeout_seconds"] == 30
    assert status["settings"]["stm_api_key"]["present"] is False
    assert status["settings"]["translink_api_key"]["present"] is False
    assert status["probes"] == []
    by_agency = {a["agency"]: a for a in status["agencies"]}
    assert by_agency["ttc"]["realtime"]["mode"] == "keyless"
    assert by_agency["stm"]["realtime"]["mode"] == "api_key_required"
    assert by_agency["rtc"]["realtime"]["mode"] == "health_only"
    assert by_agency["barrie"]["realtime"]["mode"] == "licence_gated"
    assert by_agency["barrie"]["static"]["licence_gated"] is True
    assert "bustime.ttc.ca" in status["allowed_hosts"]
    assert status["fallbacks"][0]["url"].startswith("https://www150.statcan.gc.ca/")

    # Single-agency probe: static load + RT health, key-missing for stm.
    service = _service(tmp_path, environ={})
    probed = service.status("ttc", probe=True)
    names = {p["name"]: p for p in probed["probes"]}
    assert names["ttc:static_gtfs"]["ok"] is True
    assert names["ttc:static_gtfs"]["counts"]["routes"] == 2
    assert names["ttc:vehiclepositions"]["ok"] is True
    assert names["ttc:vehiclepositions"]["decoded_vehicles"] == 2

    stm_probed = service.status("stm", probe=True)
    stm_names = {p["name"]: p for p in stm_probed["probes"]}
    assert stm_names["stm:vehiclepositions"]["reason"] == "key_missing"

    barrie_probed = service.status("barrie", probe=True)
    barrie_names = {p["name"]: p for p in barrie_probed["probes"]}
    assert barrie_names["barrie:static_gtfs"]["reason"] == "licence_gated"


def test_status_all_agency_probe_does_not_download_static(tmp_path):
    calls = []

    def generic_fetch(url, headers):
        calls.append(url)
        if url.endswith(".zip") or "google_transit" in url or "download/" in url and "application%2Fzip" in url:
            return _gtfs_zip()
        if "bct.tmix.se" in url and "gtfs/?" in url:
            return _gtfs_zip()
        return _header()

    service = _service(tmp_path, fetcher=generic_fetch, environ={})
    probed = service.status(probe=True)
    assert probed["agency"] is None
    assert probed["probes"]
    # No static zip downloads in all-agency mode (RT health + cache only).
    assert not [u for u in calls if u.endswith(".zip") or "google_transit" in u]
    # barrie never fetched at all.
    assert not [u for u in calls if "barrie" in u]


def test_bad_zip_and_missing_stop_times(tmp_path):
    broken = {k: v for k, v in _gtfs_files().items() if k != "stop_times.txt"}
    service = _service(tmp_path, fetcher=_default_fetcher(**{"opendata_ttc_schedules.zip": _gtfs_zip(broken)}))
    with pytest.raises(submodule("service").CanadaTransitError) as info:
        service.transit_routes("ttc")
    assert info.value.reason == "bad_upstream_response"


def test_transport_allowlist_and_redirects(tmp_path):
    transport_mod = submodule("transport")
    service_mod = submodule("service")
    transport = transport_mod.HttpTransport(None)
    # London RT over http is the one plain-http exception.
    transport._check_url("x", "http://gtfs.ltconline.ca/Vehicle/VehiclePositions.pb", {"gtfs.ltconline.ca"})
    transport._check_url("x", "https://bustime.ttc.ca/gtfsrt/vehicles", {"bustime.ttc.ca"})
    transport._check_url("x", "https://www.stm.info/sites/default/files/gtfs/gtfs_stm.zip", {"www.stm.info"})
    for bad_url, hosts in (
        ("http://www.stm.info/gtfs_stm.zip", {"www.stm.info"}),
        ("https://evil.example/alerts", {"bustime.ttc.ca"}),
        ("https://user:pass@bustime.ttc.ca/gtfsrt/vehicles", {"bustime.ttc.ca"}),
        ("https://bustime.ttc.ca:8443/gtfsrt/vehicles", {"bustime.ttc.ca"}),
        ("ftp://bustime.ttc.ca/gtfsrt/vehicles", {"bustime.ttc.ca"}),
        ("https://sa-core-blob-storage.s3.amazonaws.com/blob", {"data.calgary.ca"}),
    ):
        with pytest.raises(transport_mod.FetchError):
            transport._check_url("x", bad_url, hosts)
    # Calgary's presigned S3 redirect is allowed only via the suffix list.
    transport._check_redirect_url(
        "x",
        "https://sa-core-blob-storage-us-east-1-fedramp-prod.s3-fips.us-east-1.amazonaws.com/files/abc/blob?sig=1",
        {"data.calgary.ca"},
        (".amazonaws.com",),
    )
    transport._check_redirect_url("x", "https://www.stm.info/getcontentasset/abc", {"www.stm.info"}, ())
    with pytest.raises(transport_mod.FetchError):
        transport._check_redirect_url("x", "https://evil.amazonaws.com.evil.example/blob", {"data.calgary.ca"}, (".amazonaws.com",))
    with pytest.raises(transport_mod.FetchError):
        transport._check_redirect_url("x", "http://data.calgary.ca/download/x", {"data.calgary.ca"}, (".amazonaws.com",))
    # Public-address guard: private IP literal refused even though http host check would pass.
    with pytest.raises(ValueError):
        transport_mod.ensure_public_http_url("http://10.0.0.5/feed.zip", allow_http_hosts=frozenset({"10.0.0.5"}))
    assert "gtfs.ltconline.ca" in transport_mod.HTTP_HOSTS
    for host in ("bustime.ttc.ca", "api.stm.info", "gtfsapi.translink.ca", "data.calgary.ca", "gtfs.ltconline.ca", "metrolinx.tmix.se"):
        assert host in service_mod.ALLOWED_HOSTS


def test_tool_handlers_and_params_validation(tmp_path, monkeypatch):
    module = load_package()
    tools_mod = submodule("tools")
    service_mod = submodule("service")
    services = _services(tmp_path)

    assert tools_mod.StatusParams().probe is True
    assert tools_mod.StatusParams().agency is None
    assert tools_mod.StopsNearParams(agency="ttc", lat=43.16, lon=-79.24).radius_km == 2.0
    assert tools_mod.NextParams(agency="ttc", stop="S1").limit == 10
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.StopsNearParams(agency="ttc", lat=999, lon=-79.24)
    with pytest.raises(ValidationError):
        tools_mod.NextParams(agency="ttc", stop="")
    with pytest.raises(ValidationError):
        tools_mod.RoutesParams(agency="ttc", limit=201)
    with pytest.raises(ValidationError):
        tools_mod.RealtimeParams(agency="ttc", limit=0)

    def boom(self, *args, **kwargs):
        raise service_mod.CanadaTransitError("nope.", reason="stop_not_found")

    monkeypatch.setattr(service_mod.CanadaTransitService, "transit_next", boom)
    failed = tools_mod.transit_next(services, tools_mod.NextParams(agency="ttc", stop="S1"))
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "stop_not_found"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(service_mod.CanadaTransitService, "transit_next", kaboom)
    generic = tools_mod.transit_next(services, tools_mod.NextParams(agency="ttc", stop="S1"))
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
    ctx = CliContext(plugin_id="canada-transit-desk", services=services)

    root_cmd = _cli_handler(module, "canada-transit")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva canada-transit status" in root_result.text

    fixture = _default_fetcher()

    def fake_fetch(self, provider, url, *, allowed_hosts=None, accept="*/*", max_bytes=None, headers_extra=None, redirect_suffixes=()):
        payload = fixture(url, {"Accept": accept})
        if isinstance(payload, (dict, list)):
            return json.dumps(payload).encode()
        if isinstance(payload, str):
            return payload.encode()
        return payload

    monkeypatch.setattr(service_mod.CanadaTransitService, "_fetch_bytes", fake_fetch)

    status_cmd = _cli_handler(module, "canada-transit status")
    human = status_cmd(ctx, {"agency": None, "no_probe": True, "json": False})
    assert human.status == 0
    assert "Canada Transit Desk" in human.text
    as_json = status_cmd(ctx, {"agency": None, "no_probe": True, "json": True})
    assert as_json.status == 0
    assert json.loads(as_json.text)["plugin"] == "canada-transit-desk"

    routes_cmd = _cli_handler(module, "canada-transit routes")
    missing_agency = routes_cmd(ctx, {"agency": None})
    assert missing_agency.status == 1
    routes_json = routes_cmd(ctx, {"agency": "ttc", "query": "dunn", "limit": 50, "offset": 0, "refresh": False, "json": True})
    assert routes_json.status == 0
    payload = json.loads(routes_json.text)
    assert payload["agency"] == "ttc" and payload["total"] == 1

    stops_cmd = _cli_handler(module, "canada-transit stops")
    missing_lat = stops_cmd(ctx, {"agency": "ttc", "lat": None, "lon": None})
    assert missing_lat.status == 1 and "--lat" in missing_lat.text
    stops_json = stops_cmd(ctx, {"agency": "ttc", "lat": 43.16, "lon": -79.24, "radius_km": 2.0, "limit": 20, "refresh": False, "json": True})
    assert stops_json.status == 0
    assert json.loads(stops_json.text)["stops"][0]["stop_id"] == "S1"

    next_cmd = _cli_handler(module, "canada-transit next")
    next_json = next_cmd(ctx, {"agency": "ttc", "stop": "S1", "limit": 10, "date": "2027-01-05", "refresh": False, "json": True})
    assert next_json.status == 0
    assert json.loads(next_json.text)["departures"][0]["trip_id"] == "T1"

    route_cmd = _cli_handler(module, "canada-transit route")
    route_human = route_cmd(ctx, {"agency": "ttc", "route": "101", "date": "2027-01-05", "refresh": False, "json": False})
    assert route_human.status == 0
    assert "Far Stop" in route_human.text

    realtime_cmd = _cli_handler(module, "canada-transit realtime")
    rt_json = realtime_cmd(ctx, {"agency": "ttc", "lat": None, "lon": None, "radius_km": None, "route": None, "limit": 50, "json": True})
    assert rt_json.status == 0
    rt_payload = json.loads(rt_json.text)
    assert rt_payload["decoded"] is True and rt_payload["vehicles"][0]["vehicle_id"] == "2034"

    rt_key_missing = realtime_cmd(ctx, {"agency": "stm", "lat": None, "lon": None, "radius_km": None, "route": None, "limit": 50, "json": False})
    assert rt_key_missing.status == 0
    assert "key_missing" in rt_key_missing.text or "API key" in rt_key_missing.text

    bad_agency = routes_cmd(ctx, {"agency": "nowhere", "query": None, "limit": 50, "offset": 0, "refresh": False, "json": True})
    assert bad_agency.status == 1 and bad_agency.text.startswith("✗")
