"""Offline tests for source parsing, normalisation, matching and geo helpers."""

from __future__ import annotations

import copy

import pytest

from conftest import fixture_json, submodule


def _sources():
    return submodule("sources")


def _cameras():
    sources = _sources()
    return [sources.normalize_list_record(row) for row in fixture_json("list_page_0.json")["data"]]


# ── WKT and snapshot URLs ─────────────────────────────────────────────────────


def test_parse_wkt_point_returns_lat_lon():
    sources = _sources()
    assert sources.parse_wkt_point("POINT (-78.9580061508579 42.9142736713825)") == (
        pytest.approx(42.9142736713825),
        pytest.approx(-78.9580061508579),
    )
    assert sources.parse_wkt_point("point(-79.1 43.0)") == (43.0, -79.1)


@pytest.mark.parametrize(
    "wkt",
    [
        None,
        "",
        "POINT EMPTY",
        "LINESTRING (0 0, 1 1)",
        "POINT (200 10)",
        "POINT (10 95)",
        "POINT (1)",
        "POINT (-79.1 43.0) extra",
    ],
)
def test_parse_wkt_point_rejects_non_points(wkt):
    assert _sources().parse_wkt_point(wkt) is None


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("/map/Cctv/455", "https://511on.ca/map/Cctv/455"),
        ("/map/Cctv/455/", "https://511on.ca/map/Cctv/455"),
        ("https://511on.ca/map/Cctv/815", "https://511on.ca/map/Cctv/815"),
        ("https://on.stage.traveliq.co/map/Cctv/815", "https://511on.ca/map/Cctv/815"),
        ("/map/Cctv/12?lang=en", "https://511on.ca/map/Cctv/12"),
    ],
)
def test_normalize_image_url_canonicalises_to_511on_ca(raw, expected):
    assert _sources().normalize_image_url(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "/map/Cctv/abc", "/map/Cctv/", "https://x/y", "/other/1"])
def test_normalize_image_url_rejects_non_cctv(raw):
    assert _sources().normalize_image_url(raw) == ""


# ── record normalisation ──────────────────────────────────────────────────────


def test_normalize_list_record_real_feed_shape():
    sources = _sources()
    row = fixture_json("list_page_0.json")["data"][0]
    cam = sources.normalize_list_record(row)

    assert cam["id"] == 1
    assert cam["source_id"] == "CR-1"
    assert cam["source"] == "RWIS (MTO)"
    assert cam["type"] == "RWIS"
    assert cam["roadway"] == "QEW"
    assert cam["direction"] == "Unknown"
    assert cam["location"] == "QEW West of Thompson Road"
    assert cam["county"] == "Niagara"
    assert cam["region"] == "Central"
    assert cam["state"] == "Ontario"
    assert cam["country"] == "Canada"
    assert cam["latitude"] == pytest.approx(42.9142736713825)
    assert cam["longitude"] == pytest.approx(-78.9580061508579)
    assert [view["image_id"] for view in cam["views"]] == [1, 2, 3]
    assert cam["views"][0] == {
        "image_id": 1,
        "description": "Looking Down",
        "image_url": "https://511on.ca/map/Cctv/1",
        "disabled": False,
        "blocked": False,
        "sort_order": 1,
    }
    assert cam["views"][1]["description"] == "Fort Erie Bound"


def test_normalize_list_record_blank_description_is_empty_string():
    sources = _sources()
    rows = fixture_json("list_page_4.json")["data"]
    cam = sources.normalize_list_record(rows[0])  # site 455 has one undescribed view
    assert cam["id"] == 455
    assert cam["views"][0]["image_id"] == 815
    assert cam["views"][0]["description"] == ""


def test_normalize_list_record_preserves_disabled_and_blocked_flags():
    sources = _sources()
    row = copy.deepcopy(fixture_json("list_page_0.json")["data"][0])
    row["images"][1]["disabled"] = True
    row["images"][2]["blocked"] = True
    cam = sources.normalize_list_record(row)
    assert [view["disabled"] for view in cam["views"]] == [False, True, False]
    assert [view["blocked"] for view in cam["views"]] == [False, False, True]


def test_normalize_list_record_orders_views_by_sort_order():
    sources = _sources()
    row = copy.deepcopy(fixture_json("list_page_0.json")["data"][0])
    row["images"] = list(reversed(row["images"]))
    cam = sources.normalize_list_record(row)
    assert [view["image_id"] for view in cam["views"]] == [1, 2, 3]


def test_normalize_list_record_tolerates_missing_geo_and_images():
    sources = _sources()
    cam = sources.normalize_list_record({"id": "7", "roadway": "QEW"})
    assert cam["id"] == 7
    assert cam["latitude"] is None and cam["longitude"] is None
    assert cam["views"] == []
    assert cam["county"] is None


@pytest.mark.parametrize("row", [None, [], "x", {}, {"id": 0}, {"id": -3}, {"id": "abc"}])
def test_normalize_list_record_rejects_bad_rows(row):
    with pytest.raises(ValueError):
        _sources().normalize_list_record(row)


def test_normalize_api_v2_record_maps_fields_and_views():
    sources = _sources()
    rows = fixture_json("api_v2_cameras.json")
    first = sources.normalize_api_v2_record(rows[0])
    assert first["id"] == 455
    assert first["source"] == "COMPASS - Central"
    assert first["source_id"] == "968-407 E/of Bethesda Rd"
    assert first["roadway"] == "Highway 407"
    assert first["location"] == "Highway 407 East of Bethesda"
    assert first["latitude"] == pytest.approx(43.992)
    assert first["longitude"] == pytest.approx(-78.6864)
    assert first["county"] is None and first["region"] is None
    assert first["state"] == "Ontario" and first["country"] == "Canada"
    assert first["views"] == [
        {
            "image_id": 815,
            "description": "",
            "image_url": "https://511on.ca/map/Cctv/815",
            "disabled": False,
            "blocked": False,
            "sort_order": 0,
        }
    ]

    second = sources.normalize_api_v2_record(rows[1])
    assert [view["image_id"] for view in second["views"]] == [816, 817]
    assert second["views"][0]["disabled"] is True  # Status: Disabled
    assert second["views"][1]["disabled"] is False
    assert second["views"][1]["description"] == "Looking East"


def test_parse_list_page_reports_total_and_data():
    sources = _sources()
    payload = fixture_json("list_page_0.json")
    total, rows = sources.parse_list_page(payload)
    assert total == 8
    assert len(rows) == 4
    assert sources.parse_list_page({"data": []}) == (None, [])


@pytest.mark.parametrize("payload", [None, [], {}, {"data": {}}, {"data": "x"}])
def test_parse_list_page_rejects_bad_payloads(payload):
    with pytest.raises(ValueError):
        _sources().parse_list_page(payload)


def test_parse_api_v2_and_nominatim_payloads():
    sources = _sources()
    assert len(sources.parse_api_v2_payload(fixture_json("api_v2_cameras.json"))) == 2
    with pytest.raises(ValueError):
        sources.parse_api_v2_payload({"Message": "Invalid Key"})

    results = sources.parse_nominatim_results(fixture_json("nominatim_barrie.json"))
    assert results == [
        {
            "display_name": "Barrie, Central Ontario, Ontario, Canada",
            "latitude": pytest.approx(44.3893208),
            "longitude": pytest.approx(-79.6901302),
        }
    ]
    assert sources.parse_nominatim_results(fixture_json("nominatim_empty.json")) == []
    assert sources.parse_nominatim_results([{"lat": "bad", "lon": "1"}, "junk"]) == []
    with pytest.raises(ValueError):
        sources.parse_nominatim_results({"not": "a list"})


# ── matching ──────────────────────────────────────────────────────────────────


def test_normalize_text_and_tokenize_handle_aliases_and_punctuation():
    sources = _sources()
    assert sources.normalize_text("O'Connor Street &  Hwy 401") == "oconnor street and hwy 401"
    assert sources.tokenize("Hwy401") == ["highway", "401"]
    assert sources.tokenize("Highway 7A") == ["highway", "7a"]
    assert sources.normalize_text(None) == ""


def test_filter_matches_roadway_and_location_words():
    sources = _sources()
    assert sources.filter_matches("401", "Highway 401")
    assert sources.filter_matches("hwy 401", "Highway 401")
    assert not sources.filter_matches("Highway 4", "Highway 401")
    assert not sources.filter_matches("4", "Highway 400")
    assert sources.filter_matches("QEW", "QEW")
    assert not sources.filter_matches("QEW", "Highway 401")
    assert sources.filter_matches("lakeshore", "Lake Shore Boulevard")
    assert sources.filter_matches("Gardiner", "Gardiner Expressway")
    assert sources.filter_matches("Thompson Road", "QEW West of Thompson Road")
    assert not sources.filter_matches("Thompson", "QEW West of Welland")
    assert sources.filter_matches("", "Highway 401")
    assert not sources.filter_matches("QEW", None)


def test_score_camera_query_matches_location_roadway_source_county_and_views():
    sources = _sources()
    cam = _cameras()[0]  # site 1, QEW West of Thompson Road, Niagara, Central
    assert sources.score_camera_query("QEW West of Thompson Road", cam) == 100
    assert sources.score_camera_query("Thompson Road", cam) >= 70
    assert sources.score_camera_query("CR-1", cam) >= 90
    assert sources.score_camera_query("Fort Erie Bound", cam) > 0  # view description
    assert sources.score_camera_query("Niagara", cam) > 0
    assert sources.score_camera_query("Timbuktu", cam) == 0
    assert sources.score_camera_query("", cam) == 0


def test_score_camera_reference_ranks_exact_location_and_short_names():
    sources = _sources()
    cam = _cameras()[0]
    assert sources.score_camera_reference("QEW West of Thompson Road", cam) == 100
    assert sources.score_camera_reference("CR-1", cam) >= 90
    assert sources.score_camera_reference("QEW", cam) >= 60
    assert sources.score_camera_reference("Thompson Road", cam) >= 60
    assert sources.score_camera_reference("Timbuktu", cam) == 0


def test_haversine_km_matches_known_distances():
    sources = _sources()
    assert sources.haversine_km(44.3893, -79.6901, 44.3893, -79.6901) == 0.0
    barrie = (44.3893208, -79.6901302)
    cam = _cameras()[1]  # site 138, Barrie-area camera
    distance = sources.haversine_km(
        barrie[0], barrie[1], cam["latitude"], cam["longitude"]
    )
    assert distance == pytest.approx(9.81, abs=0.03)
    # Toronto to Montreal is roughly 505 km great-circle
    assert sources.haversine_km(43.6532, -79.3832, 45.5017, -73.5673) == pytest.approx(
        504.5, abs=2.0
    )
    assert sources.haversine_km(43.6532, -79.3832, 45.5017, -73.5673) == pytest.approx(
        sources.haversine_km(45.5017, -73.5673, 43.6532, -79.3832)
    )


def test_attribution_and_user_agent_constants():
    sources = _sources()
    assert "Ontario 511" in sources.ATTRIBUTION
    assert "Open Government Licence - Ontario" in sources.ATTRIBUTION
    assert "openstreetmap" in sources.OSM_ATTRIBUTION.lower()
    assert sources.USER_AGENT.startswith("EvaHighwayCameras/0.1")
    assert "511on.ca" in sources.CAMERA_LIST_URL
    assert "api/v2/get/cameras" in sources.CAMERA_API_V2_URL
