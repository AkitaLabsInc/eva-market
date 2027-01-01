"""Offline service tests for the highway-cameras plugin (no network; fake HTTP)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from conftest import (
    API_V2,
    CLOCK,
    LIST_FEED,
    NOMINATIM,
    FakeClock,
    bytes_response,
    default_routes,
    fixture_bytes,
    fixture_json,
    paged_list,
    submodule,
)

FETCHED_AT = "2027-01-01T22:45:00Z"


def _service_error():
    return submodule("service").CameraServiceError


def _sources():
    return submodule("sources")


def _geocode_route(results):
    return ("GET", NOMINATIM, results)


def _barrie_query(request_url: str) -> bool:
    return "q=Barrie" in request_url and "countrycodes=ca" in request_url


# ── public list catalogue ─────────────────────────────────────────────────────


def test_public_list_paginates_and_normalises_catalogue(build_service):
    service, http, _fake = build_service()

    out = service.search(limit=100)

    assert out["total_catalog"] == 8
    assert out["total"] == 8
    assert out["count"] == 8
    assert out["offset"] == 0 and out["limit"] == 100
    assert out["attribution"] == _sources().ATTRIBUTION
    catalog = out["catalog"]
    assert catalog["source"] == "public_list"
    assert catalog["fetched_at"] == FETCHED_AT
    assert catalog["cache_age_seconds"] == 0
    assert catalog["cached"] is False
    assert catalog["stale"] is False
    assert catalog["cache_error"] is None
    assert catalog["notice"] is None
    assert catalog["record_count"] == 8
    assert catalog["skipped_records"] == 0

    assert [camera["id"] for camera in out["cameras"]] == [138, 728, 729, 151, 157, 455, 1291, 1]

    requests = [item for item in http.requests if item["method"] == "POST"]
    assert len(requests) == 2
    assert requests[0]["json"] == {"draw": 1, "start": 0, "length": 100}
    assert requests[1]["json"] == {"draw": 1, "start": 4, "length": 100}
    headers = {key.lower(): value for key, value in requests[0]["headers"].items()}
    assert headers["user-agent"].startswith("EvaHighwayCameras/0.1")
    assert "application/json" in headers["accept"]
    assert "application/json" in headers["content-type"]
    assert http.count("GET", API_V2) == 0


def test_search_camera_shape_views_and_attribution(build_service):
    service, _http, _fake = build_service()

    out = service.search(roadway="QEW")

    assert out["total"] == 1
    camera = out["cameras"][0]
    assert camera["id"] == 1
    assert camera["source_id"] == "CR-1"
    assert camera["source"] == "RWIS (MTO)"
    assert camera["type"] == "RWIS"
    assert camera["roadway"] == "QEW"
    assert camera["location"] == "QEW West of Thompson Road"
    assert camera["county"] == "Niagara"
    assert camera["region"] == "Central"
    assert camera["latitude"] == pytest.approx(42.9142736713825)
    assert camera["longitude"] == pytest.approx(-78.9580061508579)
    assert camera["view_count"] == 3
    assert camera["available_view_count"] == 3
    assert camera["default_image_id"] == 1
    assert camera["views"][0] == {
        "image_id": 1,
        "description": "Looking Down",
        "image_url": "https://511on.ca/map/Cctv/1",
        "available": True,
        "disabled": False,
        "blocked": False,
    }
    assert camera["views"][2]["description"] == "Looking South"


def test_search_handles_undescribed_views(build_service):
    service, _http, _fake = build_service()
    out = service.search(query="Bethesda")
    assert out["total"] == 1
    camera = out["cameras"][0]
    assert camera["id"] == 455
    assert camera["views"][0]["description"] is None
    assert camera["views"][0]["available"] is True


# ── catalogue cache behaviour ─────────────────────────────────────────────────


def test_cache_hit_avoids_refetch_and_tracks_age(build_service):
    clock = FakeClock()
    service, http, _fake = build_service(clock=clock)
    service.search()
    assert http.count("POST", LIST_FEED) == 2

    clock.advance(60)
    out = service.search()
    assert http.count("POST", LIST_FEED) == 2
    assert out["catalog"]["cached"] is True
    assert out["catalog"]["stale"] is False
    assert out["catalog"]["cache_age_seconds"] == 60


def test_cache_expires_and_refetches(build_service):
    clock = FakeClock()
    service, http, _fake = build_service(clock=clock)
    service.search()
    clock.advance(21601)

    out = service.search()
    assert http.count("POST", LIST_FEED) == 4
    assert out["catalog"]["cached"] is False
    assert out["catalog"]["fetched_at"] == "2027-01-02T04:45:01Z"


def test_refresh_flag_bypasses_fresh_cache(build_service):
    service, http, _fake = build_service()
    service.search()
    service.search(refresh=True)
    assert http.count("POST", LIST_FEED) == 4


def test_failed_refresh_serves_stale_cache(build_service):
    calls = {"n": 0}

    def flaky(url, body):
        calls["n"] += 1
        if calls["n"] <= 2:
            return paged_list(url, body)
        return __import__("hermes_sdk").HttpResponse(
            status=503, headers={"Content-Type": "text/plain"}, body=b"down"
        )

    clock = FakeClock()
    service, http, _fake = build_service(
        routes=[("POST", LIST_FEED, flaky)], clock=clock
    )
    first = service.search()
    assert first["catalog"]["stale"] is False
    clock.advance(21601)

    out = service.search()
    assert out["total_catalog"] == 8
    assert out["catalog"]["stale"] is True
    assert out["catalog"]["cached"] is True
    assert "HTTP 503" in out["catalog"]["cache_error"]
    assert http.count("POST", LIST_FEED) == 4  # 2 success + 2 failed attempts


def test_failed_initial_fetch_raises_without_cache(build_service):
    from hermes_sdk import HttpResponse

    service, _http, _fake = build_service(
        routes=[
            (
                "POST",
                LIST_FEED,
                HttpResponse(status=503, headers={"Content-Type": "text/plain"}, body=b"down"),
            )
        ]
    )
    with pytest.raises(Exception) as info:
        service.search()
    assert info.value.kind == "http"
    assert info.value.status == 503


def test_cache_disabled_with_zero_ttl(build_service):
    service, http, _fake = build_service(settings={"catalog_cache_ttl_seconds": 0})
    first = service.search()
    second = service.search()
    assert first["catalog"]["cached"] is False
    assert second["catalog"]["cached"] is False
    assert http.count("POST", LIST_FEED) == 4


def test_malformed_rows_are_skipped_and_counted(build_service):
    page0 = fixture_json("list_page_0.json")
    page4 = fixture_json("list_page_4.json")

    def with_bad_row(url, body):
        if int(body.get("start", 0)) == 0:
            payload = copy.deepcopy(page0)
            payload["data"].append({"roadway": "no id here"})
            payload["recordsTotal"] = 9
            return payload
        return page4

    service, _http, _fake = build_service(routes=[("POST", LIST_FEED, with_bad_row)])
    out = service.search()
    assert out["total_catalog"] == 8
    assert out["catalog"]["skipped_records"] == 1
    assert out["catalog"]["record_count"] == 8


# ── developer API key path ────────────────────────────────────────────────────


def test_api_key_uses_v2_cameras_endpoint(build_service):
    service, http, _fake = build_service(
        routes=default_routes(api_v2=fixture_json("api_v2_cameras.json")),
        secrets={"ONTARIO_511_API_KEY": "test-key-123"},
    )

    out = service.search()

    assert out["total_catalog"] == 2
    assert out["catalog"]["source"] == "api_v2"
    assert out["catalog"]["notice"] is None
    assert "test-key-123" not in json.dumps(out)
    v2_requests = [item for item in http.requests if API_V2 in item["url"]]
    assert len(v2_requests) == 1
    assert v2_requests[0]["method"] == "GET"
    assert "key=test-key-123" in v2_requests[0]["query"]
    assert "format=json" in v2_requests[0]["query"]
    assert "lang=en" in v2_requests[0]["query"]
    assert http.count("POST", LIST_FEED) == 0


def test_api_v2_failure_falls_back_to_public_list(build_service):
    from hermes_sdk import HttpResponse

    service, http, _fake = build_service(
        routes=[
            (
                "GET",
                API_V2,
                HttpResponse(
                    status=400,
                    headers={"Content-Type": "application/xml"},
                    body=b"<Error><Message>Invalid Key</Message></Error>",
                ),
            ),
            ("POST", LIST_FEED, paged_list),
        ],
        secrets={"ONTARIO_511_API_KEY": "bad-key-999"},
    )

    out = service.search()

    assert out["total_catalog"] == 8
    assert out["catalog"]["source"] == "public_list"
    notice = out["catalog"]["notice"]
    assert notice is not None
    assert "developer API request failed" in notice
    assert "HTTP 400" in notice
    assert "bad-key-999" not in json.dumps(out)
    assert http.count("GET", API_V2) == 1
    assert http.count("POST", LIST_FEED) == 2


def test_api_v2_result_normalises_stage_host_and_status(build_service):
    service, _http, _fake = build_service(
        routes=default_routes(api_v2=fixture_json("api_v2_cameras.json")),
        secrets={"ONTARIO_511_API_KEY": "k"},
    )
    out = service.info("456")
    assert out["matched_by"] == "site_id"
    assert out["views"] == [
        {
            "image_id": 816,
            "description": "Looking West",
            "image_url": "https://511on.ca/map/Cctv/816",
            "available": False,
            "disabled": True,
            "blocked": False,
        },
        {
            "image_id": 817,
            "description": "Looking East",
            "image_url": "https://511on.ca/map/Cctv/817",
            "available": True,
            "disabled": False,
            "blocked": False,
        },
    ]
    assert out["default_image_id"] == 817
    assert out["county"] is None and out["region"] is None


# ── search filters and pagination ─────────────────────────────────────────────


def test_search_roadway_location_county_and_region_filters(build_service):
    service, _http, _fake = build_service()

    four01 = service.search(roadway="Highway 401")
    assert sorted(camera["id"] for camera in four01["cameras"]) == [151, 157, 728, 729]
    short = service.search(roadway="401")
    assert [camera["id"] for camera in short["cameras"]] == [camera["id"] for camera in four01["cameras"]]
    assert service.search(roadway="Highway 4")["total"] == 0
    assert [c["id"] for c in service.search(roadway="QEW")["cameras"]] == [1]
    assert [c["id"] for c in service.search(location="Thompson Road")["cameras"]] == [1]
    assert sorted(c["id"] for c in service.search(county="Niagara")["cameras"]) == [1, 1291]
    assert sorted(c["id"] for c in service.search(region="eastern")["cameras"]) == [157, 728, 729]
    frontenac = service.search(region="Eastern", county="Frontenac")
    assert [c["id"] for c in frontenac["cameras"]] == [728, 729]
    assert service.search(region="Eastern", roadway="QEW")["total"] == 0


def test_search_query_ranking_and_matches(build_service):
    service, _http, _fake = build_service()

    quinte = service.search(query="Quinte West")
    assert quinte["total"] >= 1 and quinte["cameras"][0]["id"] == 157

    bethesda = service.search(query="Bethesda")
    assert bethesda["total"] == 1 and bethesda["cameras"][0]["id"] == 455

    by_coords = service.search(query="Highway 401 near Highway 427")
    assert by_coords["cameras"][0]["id"] == 151
    ids = [camera["id"] for camera in by_coords["cameras"]]
    assert ids.index(151) == 0
    assert 728 in ids and 729 in ids and 157 in ids  # weaker roadway matches still listed

    toronto = service.search(query="Toronto")
    assert [camera["id"] for camera in toronto["cameras"]] == [151]

    assert service.search(query="zzzz nowhere")["total"] == 0


def test_search_pagination_and_validation(build_service):
    service, _http, _fake = build_service()

    page = service.search(limit=3)
    assert page["total"] == 8 and page["count"] == 3 and page["limit"] == 3
    last = service.search(limit=3, offset=6)
    assert last["total"] == 8 and last["count"] == 2
    assert [camera["id"] for camera in last["cameras"]] == [1291, 1]
    assert service.search(offset=8)["count"] == 0

    with pytest.raises(ValueError):
        service.search(limit=0)
    with pytest.raises(ValueError):
        service.search(limit=201)
    with pytest.raises(ValueError):
        service.search(offset=-1)
    with pytest.raises(Exception) as info:
        service.search(region="Atlantis")
    assert info.value.reason == "invalid_arguments"


# ── proximity search ──────────────────────────────────────────────────────────


def test_near_lat_lon_sorts_by_distance_and_applies_radius(build_service):
    service, _http, _fake = build_service()

    near_barrie = service.near(lat=44.3893208, lon=-79.6901302, radius_km=25.0)
    assert near_barrie["resolved_place"] is None
    assert near_barrie["geocode_attribution"] is None
    assert near_barrie["latitude"] == pytest.approx(44.3893208)
    assert near_barrie["longitude"] == pytest.approx(-79.6901302)
    assert near_barrie["total"] == 1 and near_barrie["count"] == 1
    assert near_barrie["cameras"][0]["id"] == 138
    assert near_barrie["cameras"][0]["distance_km"] == pytest.approx(9.81, abs=0.03)
    assert near_barrie["attribution"] == _sources().ATTRIBUTION

    wider = service.near(lat=44.3893208, lon=-79.6901302, radius_km=100.0)
    assert wider["total"] == 3
    distances = [camera["distance_km"] for camera in wider["cameras"]]
    assert distances == sorted(distances)
    assert [camera["id"] for camera in wider["cameras"]] == [138, 151, 455]

    limited = service.near(lat=44.3893208, lon=-79.6901302, radius_km=100.0, limit=2)
    assert limited["count"] == 2 and limited["total"] == 3


def test_near_place_geocodes_via_nominatim(build_service):
    service, http, _fake = build_service(
        routes=default_routes() + [_geocode_route(fixture_json("nominatim_barrie.json"))]
    )

    out = service.near(place="Barrie, Ontario", radius_km=25.0)

    assert out["total"] == 1
    assert out["cameras"][0]["id"] == 138
    assert out["cameras"][0]["distance_km"] == pytest.approx(9.81, abs=0.03)
    resolved = out["resolved_place"]
    assert resolved["display_name"] == "Barrie, Central Ontario, Ontario, Canada"
    assert resolved["latitude"] == pytest.approx(44.3893208)
    assert resolved["longitude"] == pytest.approx(-79.6901302)
    assert resolved["source"] == "nominatim"
    assert resolved["cached"] is False
    assert out["geocode_attribution"] == _sources().OSM_ATTRIBUTION

    geocode_requests = [item for item in http.requests if NOMINATIM in item["url"]]
    assert len(geocode_requests) == 1
    assert "q=Barrie%2C+Ontario" in geocode_requests[0]["query"]
    assert "format=jsonv2" in geocode_requests[0]["query"]
    assert "limit=1" in geocode_requests[0]["query"]
    assert "countrycodes=ca" in geocode_requests[0]["query"]
    headers = {key.lower(): value for key, value in geocode_requests[0]["headers"].items()}
    assert headers["user-agent"].startswith("EvaHighwayCameras/0.1")


def test_geocode_cache_is_reused_and_refresh_bypasses_it(build_service):
    service, http, _fake = build_service(
        routes=default_routes() + [_geocode_route(fixture_json("nominatim_barrie.json"))]
    )

    first = service.near(place="Barrie, Ontario")
    second = service.near(place="Barrie, Ontario")
    assert first["resolved_place"]["cached"] is False
    assert second["resolved_place"]["cached"] is True
    assert http.count("GET", NOMINATIM) == 1

    third = service.near(place="Barrie, Ontario", refresh=True)
    assert third["resolved_place"]["cached"] is False
    assert http.count("GET", NOMINATIM) == 2


def test_geocode_retries_worldwide_after_canada_miss(build_service):
    def nominatim(url, _body):
        if "countrycodes=ca" in url:
            return []
        return fixture_json("nominatim_buffalo.json")

    service, http, _fake = build_service(routes=default_routes() + [_geocode_route(nominatim)])

    out = service.near(place="Buffalo", radius_km=200.0)

    resolved = out["resolved_place"]
    assert resolved["display_name"].startswith("Buffalo, Erie County")
    assert resolved["latitude"] == pytest.approx(42.8863855)
    assert resolved["longitude"] == pytest.approx(-78.8783689)
    geocode_requests = [item for item in http.requests if NOMINATIM in item["url"]]
    assert len(geocode_requests) == 2
    assert "countrycodes=ca" in geocode_requests[0]["query"]
    assert "countrycodes" not in geocode_requests[1]["query"]


def test_near_geocode_errors(build_service):
    service, _http, _fake = build_service(routes=default_routes() + [_geocode_route([])])
    with pytest.raises(Exception) as info:
        service.near(place="Nowhereville")
    assert info.value.reason == "place_not_found"

    from hermes_sdk import HttpResponse

    service2, _http2, _fake2 = build_service(
        routes=default_routes()
        + [
            (
                "GET",
                NOMINATIM,
                HttpResponse(status=503, headers={"Content-Type": "text/plain"}, body=b"down"),
            )
        ]
    )
    with pytest.raises(Exception) as info2:
        service2.near(place="Barrie")
    assert info2.value.reason == "geocode_failed"


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"place": "Barrie", "lat": 44.0, "lon": -79.0},
        {"lat": 44.0},
        {"lon": -79.0},
        {"place": "Barrie", "radius_km": 0},
        {"place": "Barrie", "radius_km": 501},
        {"place": "Barrie", "limit": 0},
        {"place": "Barrie", "limit": 201},
        {"lat": 91.0, "lon": 0.0},
        {"lat": 0.0, "lon": 181.0},
    ],
)
def test_near_argument_validation(build_service, kwargs):
    service, _http, _fake = build_service()
    with pytest.raises(ValueError):
        service.near(**kwargs)


# ── camera lookup ─────────────────────────────────────────────────────────────


def test_info_by_site_source_image_and_name(build_service):
    service, _http, _fake = build_service()

    by_site = service.info(157)
    assert by_site["id"] == 157 and by_site["matched_by"] == "site_id"
    assert by_site["state"] == "Ontario" and by_site["country"] == "Canada"
    assert by_site["view_count"] == 3

    by_source = service.info("CR-11")
    assert by_source["id"] == 151 and by_source["matched_by"] == "source_id"

    by_image = service.info("1373")
    assert by_image["id"] == 728
    assert by_image["matched_by"] == "image_id"
    assert by_image["matched_image_id"] == 1373

    by_name = service.info("QEW West of Thompson Road")
    assert by_name["id"] == 1 and by_name["matched_by"] == "name"

    # A bare number that is both a camera-site id (455) and an image id (view 455 of site
    # 157) resolves to the camera site first.
    collision = service.info("455")
    assert collision["id"] == 455 and collision["matched_by"] == "site_id"


def test_info_ambiguous_not_found_and_blank(build_service):
    service, _http, _fake = build_service()

    with pytest.raises(Exception) as info:
        service.info("Highway 401 and Gardiners Road")
    assert info.value.reason == "ambiguous"
    assert "#728" in str(info.value) and "#729" in str(info.value)

    with pytest.raises(Exception) as info2:
        service.info("Timbuktu")
    assert info2.value.reason == "not_found"

    with pytest.raises(Exception) as info3:
        service.info("   ")
    assert info3.value.reason == "invalid_arguments"


# ── snapshots ─────────────────────────────────────────────────────────────────


def test_snapshot_downloads_default_view_jpeg_into_data_dir(build_service):
    jpeg = fixture_bytes("snapshot_455.jpg")
    service, http, _fake = build_service(
        routes=default_routes() + [("GET", "/map/Cctv/454", bytes_response(jpeg))]
    )

    out = service.snapshot(157)

    data_dir = Path(service.services.data_dir)
    expected_path = data_dir / "snapshots" / "camera-157-view-454-20270101T224500Z.jpg"
    assert out["path"] == str(expected_path.resolve())
    assert expected_path.read_bytes() == jpeg
    assert out["camera_id"] == 157
    assert out["image_id"] == 454
    assert out["view_description"] == "Looking Down"
    assert out["image_url"] == "https://511on.ca/map/Cctv/454"
    assert out["bytes"] == len(jpeg)
    assert out["content_type"] == "image/jpeg"
    assert out["fetched_at"] == FETCHED_AT
    assert out["matched_by"] == "site_id"
    assert out["attribution"] == _sources().ATTRIBUTION
    assert out["location"] == "Highway 401 near Quinte West RR 33"

    downloads = [item for item in http.requests if "/map/Cctv/454" in item["url"]]
    assert len(downloads) == 1
    headers = {key.lower(): value for key, value in downloads[0]["headers"].items()}
    assert headers["accept"] == "image/jpeg"


def test_snapshot_selects_view_by_description_or_image_id(build_service):
    jpeg = fixture_bytes("snapshot_455.jpg")
    service, _http, _fake = build_service(
        routes=default_routes()
        + [
            ("GET", "/map/Cctv/455", bytes_response(jpeg)),
            ("GET", "/map/Cctv/456", bytes_response(jpeg)),
        ]
    )

    by_view = service.snapshot(157, view="Looking West")
    assert by_view["image_id"] == 455
    assert by_view["view_description"] == "Looking West"
    assert by_view["image_url"] == "https://511on.ca/map/Cctv/455"

    by_id = service.snapshot(157, image_id=456)
    assert by_id["image_id"] == 456
    assert by_id["view_description"] == "Looking East"

    with pytest.raises(Exception) as no_view:
        service.snapshot(157, view="Northbound")
    assert no_view.value.reason == "view_not_found"

    with pytest.raises(Exception) as ambiguous_view:
        service.snapshot(157, view="Looking")
    assert ambiguous_view.value.reason == "view_ambiguous"

    with pytest.raises(Exception) as missing_view:
        service.snapshot(157, image_id=9999)
    assert missing_view.value.reason == "not_found"

    with pytest.raises(ValueError):
        service.snapshot(157, image_id=455, view="Looking West")


def test_snapshot_refuses_disabled_or_blocked_view(build_service):
    jpeg = fixture_bytes("snapshot_455.jpg")
    service, _http, _fake = build_service(
        routes=default_routes(api_v2=fixture_json("api_v2_cameras.json"))
        + [("GET", "/map/Cctv/817", bytes_response(jpeg))],
        secrets={"ONTARIO_511_API_KEY": "test-key"},
    )

    assert service.snapshot(456)["image_id"] == 817  # skips disabled view 816
    with pytest.raises(Exception) as info:
        service.snapshot(456, image_id=816)
    assert info.value.reason == "image_unavailable"


@pytest.mark.parametrize(
    "route_payload, expected_reason",
    [
        (bytes_response(b"<html>not an image</html>", content_type="text/html"), "bad_image"),
        (bytes_response(b"not a jpeg at all", content_type="image/jpeg"), "bad_image"),
    ],
)
def test_snapshot_rejects_non_jpeg_responses(build_service, route_payload, expected_reason):
    service, _http, _fake = build_service(
        routes=default_routes() + [("GET", "/map/Cctv/454", route_payload)]
    )
    with pytest.raises(Exception) as info:
        service.snapshot(157)
    assert info.value.reason == expected_reason


def test_snapshot_download_failure_propagates(build_service):
    from hermes_sdk import HttpResponse

    service, _http, _fake = build_service(
        routes=default_routes()
        + [
            (
                "GET",
                "/map/Cctv/454",
                HttpResponse(status=404, headers={"Content-Type": "text/plain"}, body=b"gone"),
            )
        ]
    )
    with pytest.raises(Exception) as info:
        service.snapshot(157)
    assert info.value.kind == "not_found"


def test_snapshot_write_failure_is_reported(build_service, monkeypatch):
    jpeg = fixture_bytes("snapshot_455.jpg")
    service, _http, _fake = build_service(
        routes=default_routes() + [("GET", "/map/Cctv/454", bytes_response(jpeg))]
    )
    service_mod = submodule("service")

    def boom(_src, _dst):
        raise OSError("disk full")

    monkeypatch.setattr(service_mod.os, "replace", boom)
    with pytest.raises(Exception) as info:
        service.snapshot(157)
    assert info.value.reason == "write_failed"
