"""Niagara Region Desk: manifest, GTFS parsing/calendar, RT decode, waste, CKAN, news, CLI (offline)."""
from __future__ import annotations

import io
import json
import struct
import urllib.parse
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

GTFS_FILES = {
    "agency.txt": "agency_id,agency_name,agency_url,agency_timezone,agency_lang,agency_phone\n1,Niagara Region Transit,http://nrtransit.ca,America/Toronto,en,1-833-678-5463\n",
    "feed_info.txt": "feed_publisher_name,feed_publisher_url,feed_lang,feed_start_date,feed_end_date,feed_version\nNiagara Region Transit,http://nrtransit.ca,en,20270101,20271231,TEST1\n",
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

CKAN_PAYLOAD = {
    "success": True,
    "result": {
        "count": 2,
        "results": [
            {
                "name": "waste-collection",
                "title": "Waste Collection",
                "notes": "  Collection   schedule. ",
                "organization": {"name": "niagara-region", "title": "Niagara Region"},
                "num_resources": 1,
                "license_title": "Open Government License 2.0 (Niagara Region)",
                "metadata_created": "2024-01-01T00:00:00",
                "metadata_modified": "2026-12-01T00:00:00",
                "resources": [{"name": "CSV", "format": "CSV", "url": "https://example.org/waste.csv"}],
            },
            "junk",
            {"name": "bare", "title": "", "notes": "x" * 500, "organization": "niagara-region", "resources": []},
        ],
    },
}

NEWS_HTML = """
<html><body>
<a href="/news-and-notices/posts/first-post/" title="x" class="gs-feed-list-title heading h3">First <b>Post</b></a>
<a href="/news-and-notices/posts/second-post/" class="gs-feed-list-title">Second &amp; Final</a>
<a href="/news-and-notices/posts/first-post/">First Post duplicate</a>
<a href="/other/">Not a post</a>
</body></html>
"""

WASTE_HTML = "<html><script>var _recollect_config={area:'NiagaraRegionON'};</script></html>"


def _gtfs_zip(files=None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in (files or GTFS_FILES).items():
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
    # Entity without a vehicle field -> skipped.
    entity2 = _fd_bytes(2, _fd_text(1, "2"))
    # Entity with implausible latitude -> skipped.
    bad_position = _fd_f32(1, 999.0) + _fd_f32(2, -79.0)
    bad_vehicle = _fd_bytes(2, bad_position) + _fd_bytes(8, _fd_text(1, "9999"))
    entity3 = _fd_bytes(2, _fd_text(1, "3") + _fd_bytes(4, bad_vehicle))
    # Second good vehicle far away, different route, no trip.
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
    routes = {
        "GTFSExport.zip": _gtfs_zip(),
        "vehiclepositions": _vp_feed(),
        "tripupdates": _tu_feed(),
        "gtfs.niagaratransit.ca/alerts": _alerts_feed(),
        "package_search": CKAN_PAYLOAD,
        "news-and-notices": NEWS_HTML,
        "find-your-collection-day": WASTE_HTML,
    }
    routes.update(overrides)
    return _make_fetcher(routes, calls)


def _service(tmp_path, fetcher=None, clock_ts=NOW_MON, **settings):
    service_mod = submodule("service")
    return service_mod.NiagaraService(
        _services(tmp_path, **settings),
        fetcher=fetcher or _default_fetcher(),
        clock=lambda: clock_ts,
    )


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "opendata_search",
        "region_news",
        "region_status",
        "transit_next",
        "transit_realtime",
        "transit_route_detail",
        "transit_routes",
        "transit_stops_near",
        "waste_lookup",
    ]
    assert all(tool.toolset == "niagara-region" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: niagara-region-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  cache_ttl_seconds:" in text and "default: 86400" in text
    assert "  request_timeout_seconds:" in text and "default: 30" in text
    for host in ("68.71.24.110", "maps.niagararegion.ca", "gtfs.niagaratransit.ca", "niagaraopendata.ca", "www.niagararegion.ca"):
        assert host in text
    assert "Week A" in text and "Week B" in text
    cli_names = sorted(
        item.name for item in module.plugin.extensions if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "niagara-region",
        "niagara-region news",
        "niagara-region next",
        "niagara-region opendata",
        "niagara-region realtime",
        "niagara-region route",
        "niagara-region routes",
        "niagara-region status",
        "niagara-region stops",
        "niagara-region waste",
    ]
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "eva-niagara-region-desk"' in pyproject
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    assert (ROOT / ".gitignore").exists()


def test_routes_search_and_cache(tmp_path):
    calls = []
    fetcher = _default_fetcher(calls)
    service_mod = submodule("service")
    services = _services(tmp_path)
    service = service_mod.NiagaraService(services, fetcher=fetcher, clock=lambda: NOW_MON)

    result = service.transit_routes()
    assert result["ok"] is True
    assert result["total"] == 2 and result["count"] == 2
    assert result["feed"]["counts"]["routes"] == 2
    assert result["feed"]["counts"]["stops"] == 4
    assert result["feed"]["cached"] is False
    assert result["feed"]["agency"]["agency_name"] == "Niagara Region Transit"
    assert [r["route_id"] for r in result["routes"]] == ["101", "408"]

    filtered = service.transit_routes("dunn")
    assert filtered["total"] == 1 and filtered["routes"][0]["route_id"] == "101"
    assert filtered["feed"]["cached"] is True

    gtfs_calls = [url for url, _ in calls if "GTFSExport.zip" in url]
    assert len(gtfs_calls) == 1  # second/third calls served from cache

    refreshed = service.transit_routes(refresh=True)
    assert refreshed["feed"]["cached"] is False
    assert len([url for url, _ in calls if "GTFSExport.zip" in url]) == 2

    # A fresh service instance over the same profile state also hits the cache.
    service2 = service_mod.NiagaraService(services, fetcher=fetcher, clock=lambda: NOW_MON)
    cached = service2.transit_routes()
    assert cached["feed"]["cached"] is True
    assert len([url for url, _ in calls if "GTFSExport.zip" in url]) == 2


def test_stops_near(tmp_path):
    service = _service(tmp_path)
    result = service.transit_stops_near(43.16, -79.24, radius_km=2.0, limit=20)
    assert result["total"] == 2
    assert result["stops"][0]["stop_id"] == "S1"
    assert result["stops"][0]["distance_km"] == 0.0
    assert result["stops"][1]["stop_id"] == "S2"
    assert 1.0 < result["stops"][1]["distance_km"] < 2.0

    narrow = service.transit_stops_near(43.16, -79.24, radius_km=0.5)
    assert [s["stop_id"] for s in narrow["stops"]] == ["S1"]

    with pytest.raises(submodule("service").NiagaraError) as info:
        service.transit_stops_near(999, -79.24)
    assert info.value.reason == "invalid_coordinates"


def test_next_calendar_exceptions_and_after_midnight(tmp_path):
    service = _service(tmp_path)

    # Tuesday 2027-01-05: SVC1 active; explicit date -> reference at local midnight.
    tue = service.transit_next("S1", date_value="2027-01-05", limit=10)
    assert tue["stop"]["stop_id"] == "S1"
    assert tue["matched_stop_count"] == 1
    times = [(d["trip_id"], d["scheduled_time_local"]) for d in tue["departures"]]
    assert times[0] == ("T1", "07:05:00")
    assert ("T2", "07:35:00") in times
    assert ("T7", "00:10:00") in times  # GTFS 24:10 on the service day
    tue_t7 = [d for d in tue["departures"] if d["trip_id"] == "T7"][0]
    assert tue_t7["departure_time"] == "24:10:00"
    assert all(d["service_id"] == "SVC1" for d in tue["departures"])

    # Monday 2027-01-04: SVC1 removed, SVC6 added by calendar_dates.
    mon = service.transit_next("1001", date_value="2027-01-04")
    assert [d["trip_id"] for d in mon["departures"]] == ["T6"]

    # Name resolution with two identical stop names reports ambiguity.
    by_name = service.transit_next("Main St + King St", date_value="2027-01-05", limit=1)
    assert by_name["matched_stop_count"] == 2
    assert by_name["matched_stops"] is not None

    # After-midnight: clock Wed 00:05; yesterday's (Tue) 24:10 trip shows for today.
    early = _service(tmp_path, clock_ts=NOW_WED_EARLY)
    wed = early.transit_next("S1", limit=10)
    assert wed["date"] == "2027-01-06"
    first_times = [(d["trip_id"], d["service_date"]) for d in wed["departures"]]
    assert first_times[0] == ("T7", "2027-01-05")
    assert wed["departures"][0]["in_minutes"] == pytest.approx(5.0, abs=0.6)

    with pytest.raises(submodule("service").NiagaraError) as info:
        service.transit_next("NOPE-STOP")
    assert info.value.reason == "stop_not_found"


def test_route_detail_order_and_active_trip(tmp_path):
    service = _service(tmp_path)
    detail = service.transit_route_detail("101", date_value="2027-01-05")
    assert detail["route"]["route_id"] == "101"
    assert detail["trip_id"] == "T2"  # longest trip active on that date
    assert detail["trip_active_on_date"] is True
    assert [s["stop_id"] for s in detail["stops"]] == ["S1", "S2", "S3"]
    assert [s["stop_sequence"] for s in detail["stops"]] == ["1", "2", "3"]
    assert detail["stops"][0]["stop_name"] == "Main St + King St"

    by_long_name = service.transit_route_detail("dunn st.", date_value="2027-01-05")
    assert by_long_name["route"]["route_id"] == "101"

    with pytest.raises(submodule("service").NiagaraError) as info:
        service.transit_route_detail("ZZZ")
    assert info.value.reason == "route_not_found"


def test_realtime_decode_filters_and_health(tmp_path):
    service = _service(tmp_path)
    result = service.transit_realtime()
    assert result["ok"] is True
    assert result["decoded"] is True
    assert result["gtfs_realtime_version"] == "2.0"
    assert result["total"] == 2
    assert result["skipped"] == 2
    veh = result["vehicles"][0]
    assert veh["vehicle_id"] == "2034"
    assert veh["route_id"] == "408"
    assert veh["trip_id"] == "T1"
    assert veh["latitude"] == pytest.approx(43.16, abs=1e-4)
    assert veh["longitude"] == pytest.approx(-79.24, abs=1e-4)
    assert veh["bearing"] == 90.0
    assert veh["speed"] == pytest.approx(5.5, abs=0.01)
    assert veh["timestamp"] == 1798914640
    assert veh["timestamp_iso"] == "2027-01-02T18:30:40Z"
    assert result["alerts"]["ok"] is True and result["alerts"]["entities"] == 0
    assert result["tripupdates"]["ok"] is True and result["tripupdates"]["entities"] == 1

    near = service.transit_realtime(43.16, -79.24, radius_km=1.0)
    assert near["total"] == 1 and near["vehicles"][0]["vehicle_id"] == "2034"
    assert near["vehicles"][0]["distance_km"] == pytest.approx(0.0, abs=0.05)

    routed = service.transit_realtime(route="408")
    assert routed["total"] == 1

    with pytest.raises(submodule("service").NiagaraError) as info:
        service.transit_realtime(lat=43.16)
    assert info.value.reason == "invalid_coordinates"


def test_realtime_undecodable_is_health_only(tmp_path):
    fetcher = _default_fetcher(**{"vehiclepositions": b"\xff\x01garbage"})
    service = _service(tmp_path, fetcher=fetcher)
    result = service.transit_realtime()
    assert result["ok"] is True
    assert result["decoded"] is False
    assert result["vehicles"] == []
    assert result["vehiclepositions"]["bytes"] == len(b"\xff\x01garbage")
    assert "no positions invented" in result["note"]


def test_waste_lookup_mapping(tmp_path):
    service = _service(tmp_path)

    stc = service.waste_lookup(municipality="St. Catharines")
    assert stc["mode"] == "guide_based"
    assert stc["municipality"]["name"] == "St. Catharines"
    assert stc["municipality"]["garbage_week"] == "Week A"
    assert stc["rules"]["curb_by"] == "7:00 a.m. on collection day."
    assert "weekly" in stc["rules"]["organics_green_bin"].lower()
    assert stc["finder_url"].startswith("https://www.niagararegion.ca/")
    assert stc["app"]["package"] == "ca.niagararegion.recollect.waste"

    falls = service.waste_lookup(address="123 Queen St, Niagara Falls, ON")
    assert falls["municipality"]["name"] == "Niagara Falls"
    assert falls["municipality"]["garbage_week"] == "Week B"
    assert falls["municipality"]["matched_via"] == "address_text"

    town = service.waste_lookup(municipality="Town of Lincoln")
    assert town["municipality"]["name"] == "Lincoln"
    assert town["municipality"]["garbage_week"] == "Week B"

    unknown_addr = service.waste_lookup(address="1Nowhere Lane")
    assert unknown_addr["municipality"] is None
    assert unknown_addr["week_a"] == submodule("service").WEEK_A

    none = service.waste_lookup()
    assert none["municipality"] is None and len(none["week_b"]) == 5

    with pytest.raises(submodule("service").NiagaraError) as info:
        service.waste_lookup(municipality="Toronto")
    assert info.value.reason == "invalid_municipality"


def test_opendata_search(tmp_path):
    calls = []
    service = _service(tmp_path, fetcher=_default_fetcher(calls))
    result = service.opendata_search("waste", org="niagara-region", limit=5, offset=10)
    assert result["ok"] is True
    assert result["total"] == 2
    assert result["count"] == 2  # junk row skipped
    first = result["datasets"][0]
    assert first["name"] == "waste-collection"
    assert first["organization"] == "niagara-region"
    assert first["resources"][0]["url"] == "https://example.org/waste.csv"
    assert result["datasets"][1]["notes"].endswith("…")
    assert len(result["datasets"][1]["notes"]) == 300
    url = calls[-1][0]
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert qs == {"q": ["waste"], "rows": ["5"], "start": ["10"], "fq": ["organization:niagara-region"]}

    failing = _service(tmp_path, fetcher=_default_fetcher(**{"package_search": {"success": False}}))
    with pytest.raises(submodule("service").NiagaraError) as info:
        failing.opendata_search("x")
    assert info.value.reason == "upstream_error"

    with pytest.raises(submodule("service").NiagaraError) as info:
        service.opendata_search(org="bad org!")
    assert info.value.reason == "invalid_org"


def test_region_news(tmp_path):
    service = _service(tmp_path)
    result = service.region_news(limit=10)
    assert result["count"] == 2
    assert result["posts"][0] == {
        "title": "First Post",
        "url": "https://www.niagararegion.ca/news-and-notices/posts/first-post/",
    }
    assert result["posts"][1]["title"] == "Second & Final"
    assert result["total_on_page"] == 2


def test_status_probe_and_no_probe(tmp_path):
    def exploding(url, headers):
        raise AssertionError("status(probe=False) must not fetch")

    service_mod = submodule("service")
    cold = service_mod.NiagaraService(_services(tmp_path), fetcher=exploding, clock=lambda: NOW_MON)
    status = cold.status(probe=False)
    assert status["ok"] is True
    assert status["plugin"] == "niagara-region-desk"
    assert status["cache"]["present"] is False
    assert status["settings"] == {"cache_ttl_seconds": 86400, "request_timeout_seconds": 30}
    assert status["probes"] == []
    assert "68.71.24.110" in status["allowed_hosts"]
    assert status["waste"]["week_a"][0] == "Fort Erie"

    service = _service(tmp_path)
    probed = service.status(probe=True)
    by_name = {p["name"]: p for p in probed["probes"]}
    assert by_name["static_gtfs"]["ok"] is True
    assert by_name["static_gtfs"]["counts"]["routes"] == 2
    assert by_name["vehiclepositions"]["ok"] is True
    assert by_name["vehiclepositions"]["entities"] == 4
    assert by_name["alerts"]["entities"] == 0
    assert by_name["opendata_ckan"]["organization_dataset_count"] == 2
    assert by_name["region_news"]["posts_on_page"] == 2
    assert by_name["waste_finder"]["recollect_widget_present"] is True
    assert probed["cache"]["present"] is True


def test_gtfs_mirror_fallback_and_bad_zip(tmp_path):
    service_mod = submodule("service")

    def flaky(url, headers):
        if "68.71.24.110" in url:
            raise RuntimeError("connection reset")
        return _gtfs_zip()

    service = service_mod.NiagaraService(_services(tmp_path), fetcher=flaky, clock=lambda: NOW_MON)
    result = service.transit_routes()
    assert result["feed"]["source_url"] == service_mod.GTFS_MIRROR_URL

    broken_files = {k: v for k, v in GTFS_FILES.items() if k != "stop_times.txt"}
    bad = _service(tmp_path, fetcher=_default_fetcher(**{"GTFSExport.zip": _gtfs_zip(broken_files), "NiagaraRegionTransit.zip": _gtfs_zip(broken_files)}))
    with pytest.raises(service_mod.NiagaraError) as info:
        bad.transit_routes()
    assert info.value.reason == "bad_upstream_response"


def test_transport_allowlist(tmp_path):
    transport_mod = submodule("transport")
    service_mod = submodule("service")
    transport = transport_mod.HttpTransport(None)
    # Legacy GTFS host over http is allowed by the checker.
    transport._check_url("x", "http://68.71.24.110/gtfs/GTFSExport.zip", {"68.71.24.110"})
    transport._check_url("x", "https://gtfs.niagaratransit.ca/alerts", {"gtfs.niagaratransit.ca"})
    for bad_url, hosts in (
        ("http://example.org/feed.zip", {"example.org"}),
        ("https://evil.example/alerts", {"gtfs.niagaratransit.ca"}),
        ("https://user:pass@gtfs.niagaratransit.ca/alerts", {"gtfs.niagaratransit.ca"}),
        ("https://gtfs.niagaratransit.ca:8443/alerts", {"gtfs.niagaratransit.ca"}),
        ("ftp://gtfs.niagaratransit.ca/alerts", {"gtfs.niagaratransit.ca"}),
    ):
        with pytest.raises(transport_mod.FetchError):
            transport._check_url("x", bad_url, hosts)
    # Public-address guard: private IP literal refused even on http.
    with pytest.raises(ValueError):
        transport_mod.ensure_public_http_url("http://10.0.0.5/feed.zip", allow_http_hosts=frozenset({"10.0.0.5"}))
    assert transport_mod.ensure_public_http_url("http://68.71.24.110/gtfs/GTFSExport.zip").startswith("http://68.71.24.110/")
    assert sorted(service_mod.ALLOWED_HOSTS) == [
        "68.71.24.110",
        "gtfs.niagaratransit.ca",
        "maps.niagararegion.ca",
        "niagaraopendata.ca",
        "www.niagararegion.ca",
    ]


def test_tool_handlers_and_params_validation(tmp_path, monkeypatch):
    module = load_package()
    tools_mod = submodule("tools")
    service_mod = submodule("service")
    services = _services(tmp_path)

    # Params defaults / bounds enforced by pydantic.
    assert tools_mod.StatusParams().probe is True
    assert tools_mod.StopsNearParams(lat=43.16, lon=-79.24).radius_km == 2.0
    assert tools_mod.NextParams(stop="S1").limit == 10
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools_mod.StopsNearParams(lat=999, lon=-79.24)
    with pytest.raises(ValidationError):
        tools_mod.StopsNearParams(lat=43.16, lon=-79.24, radius_km=0)
    with pytest.raises(ValidationError):
        tools_mod.NextParams(stop="")
    with pytest.raises(ValidationError):
        tools_mod.OpendataParams(limit=101)
    with pytest.raises(ValidationError):
        tools_mod.NewsParams(limit=0)

    # Tool handler boundary: NiagaraError -> ToolError with reason.
    def boom(self, *args, **kwargs):
        raise service_mod.NiagaraError("nope.", reason="stop_not_found")

    monkeypatch.setattr(service_mod.NiagaraService, "transit_next", boom)
    failed = tools_mod.transit_next(services, tools_mod.NextParams(stop="S1"))
    assert isinstance(failed, ToolError)
    assert failed.details["reason"] == "stop_not_found"

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(service_mod.NiagaraService, "transit_next", kaboom)
    generic = tools_mod.transit_next(services, tools_mod.NextParams(stop="S1"))
    assert isinstance(generic, ToolError)
    assert generic.details["reason"] == "error"
    assert "RuntimeError" in str(generic.message)

    # Every registered tool is importable/callable via its handler function name.
    for name in (
        "region_status", "transit_routes", "transit_stops_near", "transit_next",
        "transit_route_detail", "transit_realtime", "waste_lookup", "opendata_search", "region_news",
    ):
        assert callable(getattr(module, name))


def test_cli_commands_and_json(tmp_path, monkeypatch):
    module = load_package()
    service_mod = submodule("service")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="niagara-region-desk", services=services)

    root_cmd = _cli_handler(module, "niagara-region")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva niagara-region status" in root_result.text

    # Inject the offline fetcher by patching the service constructor's fetcher default:
    # simplest is to monkeypatch NiagaraService._fetch_bytes to the fixture fetcher.
    fixture = _default_fetcher()

    def fake_fetch(self, provider, url, *, allowed_hosts, accept="*/*", max_bytes=8 * 1024 * 1024):
        payload = fixture(url, {"Accept": accept})
        if isinstance(payload, (dict, list)):
            return json.dumps(payload).encode()
        if isinstance(payload, str):
            return payload.encode()
        return payload

    monkeypatch.setattr(service_mod.NiagaraService, "_fetch_bytes", fake_fetch)

    status_cmd = _cli_handler(module, "niagara-region status")
    human = status_cmd(ctx, {"no_probe": True, "json": False})
    assert human.status == 0
    assert "Niagara Region Desk" in human.text
    as_json = status_cmd(ctx, {"no_probe": True, "json": True})
    assert as_json.status == 0
    assert json.loads(as_json.text)["plugin"] == "niagara-region-desk"

    routes_cmd = _cli_handler(module, "niagara-region routes")
    routes_human = routes_cmd(ctx, {"query": None, "limit": 50, "offset": 0, "refresh": False, "json": False})
    assert routes_human.status == 0
    assert "101" in routes_human.text
    routes_json = routes_cmd(ctx, {"query": "dunn", "limit": 50, "offset": 0, "refresh": False, "json": True})
    assert routes_json.status == 0
    payload = json.loads(routes_json.text)
    assert payload["total"] == 1 and payload["routes"][0]["route_id"] == "101"

    stops_cmd = _cli_handler(module, "niagara-region stops")
    missing = stops_cmd(ctx, {"lat": None, "lon": None})
    assert missing.status == 1 and "--lat" in missing.text
    stops_json = stops_cmd(ctx, {"lat": 43.16, "lon": -79.24, "radius_km": 2.0, "limit": 20, "refresh": False, "json": True})
    assert stops_json.status == 0
    assert json.loads(stops_json.text)["stops"][0]["stop_id"] == "S1"

    next_cmd = _cli_handler(module, "niagara-region next")
    missing_stop = next_cmd(ctx, {"stop": None})
    assert missing_stop.status == 1 and "--stop" in missing_stop.text
    next_json = next_cmd(ctx, {"stop": "S1", "limit": 10, "date": "2027-01-05", "refresh": False, "json": True})
    assert next_json.status == 0
    assert json.loads(next_json.text)["departures"][0]["trip_id"] == "T1"

    route_cmd = _cli_handler(module, "niagara-region route")
    route_human = route_cmd(ctx, {"route": "101", "date": "2027-01-05", "refresh": False, "json": False})
    assert route_human.status == 0
    assert "Far Stop" in route_human.text

    realtime_cmd = _cli_handler(module, "niagara-region realtime")
    rt_json = realtime_cmd(ctx, {"lat": None, "lon": None, "radius_km": None, "route": None, "limit": 50, "json": True})
    assert rt_json.status == 0
    rt_payload = json.loads(rt_json.text)
    assert rt_payload["decoded"] is True and rt_payload["vehicles"][0]["vehicle_id"] == "2034"

    waste_cmd = _cli_handler(module, "niagara-region waste")
    waste_human = waste_cmd(ctx, {"address": None, "municipality": "Welland", "json": False})
    assert waste_human.status == 0
    assert "Week B" in waste_human.text and "guide-based" in waste_human.text.lower()
    waste_bad = waste_cmd(ctx, {"address": None, "municipality": "Toronto", "json": False})
    assert waste_bad.status == 1 and waste_bad.text.startswith("✗")

    opendata_cmd = _cli_handler(module, "niagara-region opendata")
    od_json = opendata_cmd(ctx, {"query": "waste", "org": "niagara-region", "limit": 10, "offset": 0, "json": True})
    assert od_json.status == 0
    assert json.loads(od_json.text)["datasets"][0]["name"] == "waste-collection"

    news_cmd = _cli_handler(module, "niagara-region news")
    news_human = news_cmd(ctx, {"limit": 10, "json": False})
    assert news_human.status == 0
    assert "First Post" in news_human.text
