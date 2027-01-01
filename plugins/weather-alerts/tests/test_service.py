"""Offline service tests for the weather-alerts plugin (no network; fake HTTP)."""

from __future__ import annotations

import copy

import pytest
from hermes_sdk import HttpError

from conftest import ECCC_ITEMS, NWS_ACTIVE, NWS_ALERTS, fixture_json, json_response, submodule

FETCHED_AT = "2027-01-01T22:45:00Z"


def _fetch_error():
    return submodule("transport").FetchError


def _alert_ids(payload):
    return [feature["properties"]["id"] for feature in payload["features"]]


def _headers_lower(request):
    return {str(key).lower(): value for key, value in request["headers"].items()}


# ── alerts_active: NWS ─────────────────────────────────────────────────────────


def test_active_nws_normalizes_orders_and_sends_user_agent(build_service):
    ak = fixture_json("nws_active_ak.json")
    service, http, _ = build_service([("GET", NWS_ACTIVE + "?area=AK", json_response(ak))])

    out = service.active("ak")

    assert out["source"] == "nws"
    assert out["area"] == "AK"
    assert out["severity_filter"] is None
    assert out["fetched_at"] == FETCHED_AT
    assert out["updated"] == ak["updated"]
    assert out["total"] == 4
    assert out["count"] == 4
    assert out["excluded_inactive"] == 0
    assert out["notes"] == []

    alerts = out["alerts"]
    assert [a["severity"] for a in alerts] == ["extreme", "severe", "severe", "moderate"]
    assert [a["event"] for a in alerts] == [
        "Blizzard Warning",
        "Winter Storm Watch",
        "Winter Storm Warning",
        "Winter Weather Advisory",
    ]
    assert [a["id"] for a in alerts] == [
        ak["features"][3]["properties"]["id"],
        ak["features"][0]["properties"]["id"],
        ak["features"][1]["properties"]["id"],
        ak["features"][2]["properties"]["id"],
    ]

    blizzard_feature = ak["features"][3]
    props = blizzard_feature["properties"]
    first = alerts[0]
    assert first == {
        "id": props["id"],
        "source": "nws",
        "event": "Blizzard Warning",
        "headline": props["headline"],
        "severity": "extreme",
        "severity_basis": "feed",
        "urgency": "expected",
        "certainty": "likely",
        "status": "actual",
        "alert_type": None,
        "alert_code": "BZW",
        "area": "Pribilof Islands",
        "province": None,
        "sent": props["sent"],
        "effective": props["effective"],
        "onset": props["onset"],
        "expires": props["expires"],
        "ends": props["ends"],
        "description": first["description"],
        "description_truncated": True,
        "detail_url": blizzard_feature["id"],
    }
    assert first["description"].endswith("...")
    assert len(first["description"]) <= 403
    assert "instruction" not in first and "risk_colour" not in first

    assert len(http.requests) == 1
    request = http.requests[0]
    assert request["method"] == "GET"
    assert request["path"] == "/alerts/active"
    assert request["query"] == "area=AK"
    headers = _headers_lower(request)
    assert headers["user-agent"].startswith("EvaWeatherAlerts/0.1")
    assert "github.com/AkitaLabsInc/eva-market" in headers["user-agent"]
    assert "application/geo+json" in headers["accept"]


def test_active_nws_summary_description_truncation_threshold(build_service):
    nd = fixture_json("nws_active_nd.json")
    service, _, _ = build_service([("GET", NWS_ACTIVE, json_response(nd))])

    out = service.active("ND")

    assert [a["severity"] for a in out["alerts"]] == ["moderate", "moderate"]
    # Newest sent first: 15:16 CST then 13:19 CST.
    assert [a["id"] for a in out["alerts"]] == _alert_ids(nd)
    short, long = out["alerts"]
    assert short["description"] == nd["features"][0]["properties"]["description"]
    assert short["description_truncated"] is False
    assert long["description"].endswith("...")
    assert long["description_truncated"] is True
    assert len(long["description"]) <= 403


def test_active_nws_severity_filter_matches_exactly(build_service):
    ak = fixture_json("nws_active_ak.json")
    service, _, _ = build_service([("GET", NWS_ACTIVE, json_response(ak))])

    extreme = service.active("AK", "Extreme")
    assert extreme["severity_filter"] == ["extreme"]
    assert extreme["total"] == 1 and extreme["count"] == 1
    assert [a["event"] for a in extreme["alerts"]] == ["Blizzard Warning"]

    top_two = service.active("AK", "SEVERE, extreme")
    assert top_two["severity_filter"] == ["extreme", "severe"]
    assert top_two["total"] == 3
    assert [a["severity"] for a in top_two["alerts"]] == ["extreme", "severe", "severe"]

    moderate = service.active("AK", "moderate")
    assert [a["event"] for a in moderate["alerts"]] == ["Winter Weather Advisory"]

    none = service.active("AK", "minor")
    assert none["severity_filter"] == ["minor"]
    assert none["total"] == 0 and none["count"] == 0 and none["alerts"] == []


def test_active_nws_limit_applies_after_filtering_and_keeps_total(build_service):
    ak = fixture_json("nws_active_ak.json")
    service, _, _ = build_service([("GET", NWS_ACTIVE, json_response(ak))])

    out = service.active("AK", limit=2)

    assert out["total"] == 4
    assert out["count"] == 2
    assert [a["event"] for a in out["alerts"]] == ["Blizzard Warning", "Winter Storm Watch"]


def test_active_nws_empty_collection_returns_zero_alerts(build_service):
    empty = fixture_json("nws_active_empty_ny.json")
    service, http, _ = build_service([("GET", NWS_ACTIVE, json_response(empty))])

    out = service.active("NY")

    assert out["source"] == "nws" and out["area"] == "NY"
    assert out["updated"] == empty["updated"]
    assert out["total"] == 0 and out["count"] == 0 and out["alerts"] == []
    assert out["excluded_inactive"] == 0
    assert "area=NY" in http.urls()[0]


def test_active_nws_excludes_non_actual_entries_with_a_note(build_service):
    nd = copy.deepcopy(fixture_json("nws_active_nd.json"))
    test_id = nd["features"][0]["properties"]["id"]
    nd["features"][0]["properties"]["status"] = "Test"
    service, _, _ = build_service([("GET", NWS_ACTIVE, json_response(nd))])

    out = service.active("ND")

    assert out["total"] == 1 and out["count"] == 1
    assert out["excluded_inactive"] == 1
    assert out["alerts"][0]["id"] != test_id
    assert any("status other than 'actual'" in note for note in out["notes"])
    assert any("test or draft" in note for note in out["notes"])


def test_active_nws_rejects_non_collection_payload(build_service):
    service, _, _ = build_service([("GET", NWS_ACTIVE, {"type": "Feature"})])
    with pytest.raises(_fetch_error()) as info:
        service.active("NY")
    assert info.value.kind == "parse"


@pytest.mark.parametrize("area", ["", "   ", "ZZ", "NY, NJ", "12"])
def test_active_rejects_unknown_or_missing_area(area, build_service):
    service, http, _ = build_service()
    with pytest.raises(ValueError) as info:
        service.active(area)
    message = str(info.value)
    assert "area is required" in message or "Unknown area code" in message
    assert http.requests == []  # validated before any network call


@pytest.mark.parametrize("severity", ["critical", "severe, critical", "high"])
def test_active_rejects_unknown_severity(severity, build_service):
    service, http, _ = build_service()
    with pytest.raises(ValueError) as info:
        service.active("NY", severity)
    assert "Unknown severity" in str(info.value)
    assert http.requests == []


@pytest.mark.parametrize("limit", [0, -1, 101, 1000, True, 1.5])
def test_active_rejects_out_of_range_limit(limit, build_service):
    service, http, _ = build_service()
    with pytest.raises(ValueError):
        service.active("NY", None, limit)
    assert http.requests == []


# ── alerts_active: ECCC ────────────────────────────────────────────────────────


def test_active_eccc_normalizes_derived_severity_and_excludes_ended(build_service):
    on = fixture_json("eccc_province_on.json")
    service, http, _ = build_service([("GET", ECCC_ITEMS, json_response(on))])

    out = service.active("on")

    assert out["source"] == "eccc"
    assert out["area"] == "ON"
    assert out["severity_filter"] is None
    assert out["updated"] == on["timeStamp"]
    assert out["fetched_at"] == FETCHED_AT
    assert out["total"] == 1
    assert out["count"] == 1
    assert out["excluded_inactive"] == 1

    active_feature = on["features"][1]
    props = active_feature["properties"]
    alert = out["alerts"][0]
    assert alert == {
        "id": active_feature["id"],
        "source": "eccc",
        "event": "special weather statement",
        "headline": "special weather statement: Town of Parry Sound - Rosseau - Killbear Park",
        "severity": "minor",
        "severity_basis": "derived",
        "urgency": None,
        "certainty": None,
        "status": "continued",
        "alert_type": "statement",
        "alert_code": "SPS",
        "area": "Town of Parry Sound - Rosseau - Killbear Park",
        "province": "ON",
        "sent": props["publication_datetime"],
        "effective": props["validity_datetime"],
        "onset": None,
        "expires": props["expiration_datetime"],
        "ends": props["event_end_datetime"],
        "description": alert["description"],
        "description_truncated": True,
        "detail_url": f"https://api.weather.gc.ca/collections/weather-alerts/items/{active_feature['id']}",
    }
    assert alert["description"].startswith("Winter weather travel statement in effect.")
    assert alert["description"].endswith("...")
    assert len(alert["description"]) <= 403
    assert "instruction" not in alert and "risk_colour" not in alert

    notes = " ".join(out["notes"])
    assert "ended ECCC alert(s) were excluded" in notes
    assert "derived from alert_type" in notes
    assert "warning=severe" in notes

    request = http.requests[0]
    assert request["path"] == "/collections/weather-alerts/items"
    assert request["query"] == "f=json&province=ON&limit=500"


def test_active_eccc_filters_on_derived_severity(build_service):
    on = fixture_json("eccc_province_on.json")
    service, _, _ = build_service([("GET", ECCC_ITEMS, json_response(on))])

    minor = service.active("ON", "minor")
    assert minor["severity_filter"] == ["minor"]
    assert minor["total"] == 1

    severe = service.active("ON", "severe")
    assert severe["severity_filter"] == ["severe"]
    assert severe["total"] == 0 and severe["alerts"] == []


def test_active_eccc_pages_through_items(build_service, monkeypatch):
    service_mod = submodule("alerts_service")
    on = fixture_json("eccc_province_on.json")
    page_one = copy.deepcopy(on)
    page_one["numberMatched"] = 3
    page_one["numberReturned"] = 2
    page_two = copy.deepcopy(on)
    page_two["features"] = [on["features"][1]]
    page_two["numberMatched"] = 3
    page_two["numberReturned"] = 1
    monkeypatch.setattr(service_mod, "ECCC_PAGE_SIZE", 2)
    monkeypatch.setattr(service_mod, "ECCC_MAX_PAGES", 4)
    service, http, _ = build_service(
        [
            ("GET", "offset=2", json_response(page_two)),
            ("GET", ECCC_ITEMS, json_response(page_one)),
        ]
    )

    out = service.active("ON")

    assert len(http.requests) == 2
    assert "limit=2" in http.requests[0]["query"] and "offset" not in http.requests[0]["query"]
    assert "offset=2" in http.requests[1]["query"]
    # 2 features from page one + 1 from page two; the ended one is still excluded.
    assert out["excluded_inactive"] == 1
    assert out["total"] == 2
    assert [a["id"] for a in out["alerts"]] == [on["features"][1]["id"]] * 2


def test_active_eccc_reports_truncation_when_page_cap_is_reached(build_service, monkeypatch):
    service_mod = submodule("alerts_service")
    on = fixture_json("eccc_province_on.json")
    page = copy.deepcopy(on)
    page["numberMatched"] = 10
    page["numberReturned"] = 2
    monkeypatch.setattr(service_mod, "ECCC_MAX_PAGES", 1)
    service, http, _ = build_service([("GET", ECCC_ITEMS, json_response(page))])

    out = service.active("ON")

    assert len(http.requests) == 1
    assert any("pages through" in note for note in out["notes"])


def test_active_eccc_rejects_non_collection_payload(build_service):
    service, _, _ = build_service([("GET", ECCC_ITEMS, {"type": "Feature"})])
    with pytest.raises(_fetch_error()) as info:
        service.active("ON")
    assert info.value.kind == "parse"


# ── alert_detail ───────────────────────────────────────────────────────────────


def test_detail_nws_returns_full_untruncated_record(build_service):
    detail = fixture_json("nws_alert_detail.json")
    props = detail["properties"]
    service, http, _ = build_service([("GET", NWS_ALERTS, json_response(detail))])

    out = service.detail(props["id"])

    assert out["fetched_at"] == FETCHED_AT
    assert out["notes"] == []
    alert = out["alert"]
    assert alert["id"] == props["id"]
    assert alert["source"] == "nws"
    assert alert["event"] == "Flash Flood Warning"
    assert alert["severity"] == "severe"
    assert alert["severity_basis"] == "feed"
    assert alert["instruction"] == props["instruction"]
    assert alert["description"] == props["description"]
    assert alert["description_truncated"] is False
    assert len(alert["description"]) > 400
    assert alert["risk_colour"] is None
    assert alert["detail_url"] == detail["id"]

    request = http.requests[0]
    assert request["path"] == f"/alerts/{props['id']}"
    assert request["query"] == ""


def test_detail_nws_accepts_detail_url_and_explicit_prefix(build_service):
    detail = fixture_json("nws_alert_detail.json")
    props = detail["properties"]
    service, http, _ = build_service([("GET", NWS_ALERTS, json_response(detail))])

    from_url = service.detail(detail["id"])
    from_prefix = service.detail(f"nws:{props['id']}")

    assert from_url["alert"]["id"] == props["id"]
    assert from_prefix["alert"]["id"] == props["id"]
    assert [request["path"] for request in http.requests] == [
        f"/alerts/{props['id']}",
        f"/alerts/{props['id']}",
    ]


def test_detail_eccc_returns_full_untruncated_record(build_service):
    detail = fixture_json("eccc_alert_detail.json")
    props = detail["properties"]
    service, http, _ = build_service([("GET", ECCC_ITEMS, json_response(detail))])

    out = service.detail(detail["id"])

    alert = out["alert"]
    assert alert["id"] == detail["id"]
    assert alert["source"] == "eccc"
    assert alert["status"] == "ended"
    assert alert["severity"] == "minor"
    assert alert["severity_basis"] == "derived"
    assert alert["alert_type"] == "statement"
    assert alert["province"] == "ON"
    assert alert["description"] == props["alert_text_en"]
    assert alert["description_truncated"] is False
    assert alert["instruction"] is None
    assert alert["risk_colour"] is None
    notes = " ".join(out["notes"])
    assert "derived from alert_type" in notes
    assert "marked ended" in notes

    request = http.requests[0]
    assert request["path"] == f"/collections/weather-alerts/items/{detail['id']}"
    assert request["query"] == "f=json"


def test_detail_eccc_accepts_detail_url_and_explicit_prefix(build_service):
    detail = fixture_json("eccc_alert_detail.json")
    service, http, _ = build_service([("GET", ECCC_ITEMS, json_response(detail))])

    url = f"https://api.weather.gc.ca/collections/weather-alerts/items/{detail['id']}"
    assert service.detail(url)["alert"]["id"] == detail["id"]
    assert service.detail(f"eccc:{detail['id']}")["alert"]["id"] == detail["id"]
    assert [request["path"] for request in http.requests] == [
        f"/collections/weather-alerts/items/{detail['id']}",
        f"/collections/weather-alerts/items/{detail['id']}",
    ]


@pytest.mark.parametrize(
    "reference",
    [
        "",
        "   ",
        "not-an-alert-id",
        "https://evil.example/alerts/urn:oid:abc",
        "https://api.weather.gov/zones/forecast/XYZ",
        "https://api.weather.gc.ca/collections/other/items/abc",
        "nws:",
        "eccc:",
    ],
)
def test_detail_rejects_unrecognized_references_without_network(reference, build_service):
    service, http, _ = build_service()
    with pytest.raises(ValueError):
        service.detail(reference)
    assert http.requests == []


def test_detail_not_found_raises_alert_not_found(build_service):
    service_mod = submodule("alerts_service")
    problem = fixture_json("nws_problem_bad_area.json")
    service, _, _ = build_service([("GET", NWS_ALERTS, json_response(problem, status=404))])
    with pytest.raises(service_mod.AlertNotFound) as info:
        service.detail("urn:oid:2.49.0.1.840.0.doesnotexist")
    assert "expired" in str(info.value)

    eccc_error = {"code": "NotFound", "type": "NotFound", "description": "identifier not found"}
    service, _, _ = build_service([("GET", ECCC_ITEMS, json_response(eccc_error, status=404))])
    with pytest.raises(service_mod.AlertNotFound):
        service.detail("2217080341281030701202612300503_fea1-0000")


def test_detail_rejects_non_feature_payload(build_service):
    service, _, _ = build_service([("GET", NWS_ALERTS, fixture_json("nws_point_socal.json"))])
    with pytest.raises(_fetch_error()) as info:
        service.detail("urn:oid:missing")
    assert info.value.kind == "parse"


# ── alerts_for_point ───────────────────────────────────────────────────────────


def test_for_point_us_point_merges_nws_and_empty_eccc(build_service):
    point = fixture_json("nws_point_socal.json")
    empty = fixture_json("eccc_province_empty.json")
    service, http, _ = build_service(
        [
            ("GET", "point=40.71,-74.01", json_response(point)),
            ("GET", "bbox=", json_response(empty)),
        ]
    )

    out = service.for_point(40.71, -74.01)

    assert out["latitude"] == 40.71 and out["longitude"] == -74.01
    assert out["fetched_at"] == FETCHED_AT
    assert out["sources_queried"] == ["nws", "eccc"]
    assert out["errors"] == {}
    assert out["count"] == 3
    assert [a["severity"] for a in out["alerts"]] == ["severe", "severe", "moderate"]
    assert [a["event"] for a in out["alerts"]] == [
        "Flash Flood Warning",
        "Flood Watch",
        "Wind Advisory",
    ]
    assert all(a["source"] == "nws" for a in out["alerts"])
    assert out["notes"] == []

    urls = http.urls()
    assert urls[0] == "https://api.weather.gov/alerts/active?point=40.71,-74.01"
    assert "https://api.weather.gc.ca/collections/weather-alerts/items?" in urls[1]
    assert "bbox=-74.26,40.46,-73.76,40.96" in urls[1]
    assert "limit=500" in urls[1]


def test_for_point_canadian_point_uses_eccc_polygon_and_notes_nws_coverage(build_service):
    problem = fixture_json("nws_problem_invalid_point.json")
    bbox = fixture_json("eccc_bbox_parry_sound.json")
    service, http, _ = build_service(
        [
            ("GET", "point=45.1971,-79.9056", json_response(problem, status=400)),
            ("GET", "bbox=", json_response(bbox)),
        ]
    )

    out = service.for_point(45.1971, -79.9056)

    assert out["sources_queried"] == ["nws", "eccc"]
    assert out["errors"] == {}
    assert out["count"] == 1
    alert = out["alerts"][0]
    assert alert["source"] == "eccc"
    assert alert["id"] == bbox["features"][0]["id"]
    assert alert["severity"] == "minor" and alert["severity_basis"] == "derived"
    assert alert["status"] == "continued"
    assert alert["province"] == "ON"
    assert alert["description_truncated"] is True

    notes = " ".join(out["notes"])
    assert "HTTP 400" in notes and "United States" in notes
    assert "derived from alert_type" in notes


def test_for_point_refines_eccc_candidates_by_polygon_containment(build_service):
    problem = fixture_json("nws_problem_invalid_point.json")
    bbox = fixture_json("eccc_bbox_parry_sound.json")
    service, http, _ = build_service(
        [
            ("GET", "point=45.5,-79", json_response(problem, status=400)),
            ("GET", "bbox=", json_response(bbox)),
        ]
    )

    # The stubbed ECCC response is the Parry Sound polygon, which does not contain this
    # point, so the local point-in-polygon check must drop it.
    out = service.for_point(45.5, -79.0)

    assert out["count"] == 0
    assert out["alerts"] == []
    assert out["errors"] == {}
    assert any("HTTP 400" in note for note in out["notes"])
    assert not any("derived from alert_type" in note for note in out["notes"])


def test_for_point_keeps_answering_source_when_the_other_fails(build_service):
    point = fixture_json("nws_point_socal.json")
    service, http, _ = build_service(
        [
            ("GET", "point=40.71,-74.01", json_response(point)),
            ("GET", "bbox=", HttpError("Eva policy refused the host", reason="refused")),
        ]
    )

    out = service.for_point(40.71, -74.01)

    assert out["count"] == 3
    assert out["sources_queried"] == ["nws", "eccc"]
    assert "eccc" in out["errors"]
    assert "Eva policy refused the host" in out["errors"]["eccc"]
    assert any("Some feeds failed" in note for note in out["notes"])


def test_for_point_raises_when_every_queried_source_fails(build_service):
    service_mod = submodule("alerts_service")
    service, _, _ = build_service(
        [
            ("GET", "point=40.71,-74.01", json_response({"error": "nws down"}, status=500)),
            ("GET", "bbox=", json_response({"error": "eccc down"}, status=500)),
        ]
    )

    with pytest.raises(service_mod.ServiceError) as info:
        service.for_point(40.71, -74.01)
    message = str(info.value)
    assert "Could not fetch weather alerts" in message
    assert "nws" in message and "eccc" in message


def test_for_point_skips_eccc_query_outside_its_extent(build_service):
    problem = fixture_json("nws_problem_invalid_point.json")
    service, http, _ = build_service(
        [("GET", "point=51.5,-0.12", json_response(problem, status=400))]
    )

    out = service.for_point(51.5, -0.12)

    assert out["sources_queried"] == ["nws"]  # London is outside ECCC's extent
    assert out["count"] == 0
    assert out["errors"] == {}
    assert http.count("weather.gc.ca") == 0
    assert any("HTTP 400" in note for note in out["notes"])


def test_for_point_formats_zero_coordinates_cleanly(build_service):
    problem = fixture_json("nws_problem_invalid_point.json")
    service, http, _ = build_service(
        [("GET", "point=0,0", json_response(problem, status=400))]
    )

    service.for_point(0.0, -0.0)

    assert http.urls() == ["https://api.weather.gov/alerts/active?point=0,0"]


@pytest.mark.parametrize(
    "lat,lon",
    [(91, 0), (-90.1, 0), (0, 181), (0, -180.5), (float("nan"), 0), ("x", 0)],
)
def test_for_point_rejects_invalid_coordinates(lat, lon, build_service):
    service, http, _ = build_service()
    with pytest.raises(ValueError):
        service.for_point(lat, lon)
    assert http.requests == []


# ── geometry helper ────────────────────────────────────────────────────────────


def _square(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]


def test_point_in_feature_handles_polygon_holes_multipolygon_and_missing_geometry():
    service_mod = submodule("alerts_service")
    point_in_feature = service_mod.point_in_feature

    polygon = {"geometry": {"type": "Polygon", "coordinates": [_square(-80, 44, -79, 45)]}}
    assert point_in_feature(polygon, 44.5, -79.5) is True
    assert point_in_feature(polygon, 46.0, -79.5) is False

    holed = {
        "geometry": {
            "type": "Polygon",
            "coordinates": [_square(-80, 44, -79, 45), _square(-79.75, 44.25, -79.25, 44.75)],
        }
    }
    assert point_in_feature(holed, 44.5, -79.5) is False  # inside the hole
    assert point_in_feature(holed, 44.1, -79.9) is True

    multi = {
        "geometry": {
            "type": "MultiPolygon",
            "coordinates": [[_square(-80, 44, -79, 45)], [_square(-70, 40, -69, 41)]],
        }
    }
    assert point_in_feature(multi, 40.5, -69.5) is True
    assert point_in_feature(multi, 50.0, -69.5) is False

    assert point_in_feature({"geometry": None}, 0, 0) is False
    assert point_in_feature({}, 0, 0) is False
    assert point_in_feature({"geometry": {"type": "Point", "coordinates": [0, 0]}}, 0, 0) is False
    assert point_in_feature({"geometry": {"type": "Polygon", "coordinates": "bad"}}, 0, 0) is False
