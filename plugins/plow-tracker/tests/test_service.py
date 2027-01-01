"""Offline service tests for the plow-tracker plugin (no network; fake HTTP)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    CLOCK,
    CONFIG_FRAGMENT,
    DISCOVERY_FRAGMENT,
    EQUIPMENT_FRAGMENT,
    GEOJSON_FRAGMENT,
    fixture_json,
    json_response,
    standard_routes,
    submodule,
)

FETCHED_AT = "2027-01-01T22:58:00Z"
ROADS_GENERATION = "2027-01-01T22:55:40Z"
ACTIVE_EQUIPMENT_GENERATION = "2027-01-01T22:56:55Z"


def _plow_error():
    return submodule("service").PlowError


def _headers_lower(request):
    return {str(key).lower(): value for key, value in request["headers"].items()}


def _active_config(equipment_id: str = "truck_9554", operation_id: str = "operation_262"):
    config = fixture_json("portal-config-135.json")
    config["operation_hash"][operation_id]["equipment_array"] = [equipment_id]
    return config


def _serviced_geojson():
    """Derived fixture: real features with states swapped to valid 'serviced' codes."""
    geojson = fixture_json("portal-geojson-135.json")
    for feature in geojson["features"]:
        name = feature["properties"]["street_name"]
        layers = feature["properties"]["layer_hash"]
        if name == "Griffiths Gate":
            layers["layer_66"]["operation_234"]["state"] = "state_768"  # Serviced Within Last 8 Hrs
            layers["layer_66"]["operation_262"]["state"] = "state_852"  # Serviced Within Last 8 Hrs
        elif name == "Byron Street" and feature["id"] == "1450266":
            layers["layer_66"]["operation_234"]["state"] = "state_846"  # 8-16 Hrs
            layers["layer_66"]["operation_262"]["state"] = "state_854"  # 8-16 Hrs
        elif feature["id"] == "1453170":
            layers["layer_82"]["operation_258"]["state"] = "state_862"  # 12 Hrs
    return geojson


def _assert_honest_notes(notes):
    joined = " ".join(notes)
    assert "pilot service" in joined
    assert "15 minutes" in joined
    assert "48 hours" in joined
    assert "5 minutes" in joined
    assert "Informational only" in joined


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_fetches_discovery_then_config_map_and_equipment(build_service):
    service, http, _ = build_service()

    out = service.status()

    assert out["source"] == (
        "Town of Niagara-on-the-Lake Snow Plow Tracker (Telus FOCUS)"
    )
    assert out["city"] == "Town of Niagara-on-the-Lake"
    assert out["portal"] == {"cie_no": 2235, "portal_id": 135}
    assert out["portal_url"] == "https://notl.focus511.com/"
    assert out["fetched_at"] == FETCHED_AT
    assert out["cached"] is False and out["stale"] is False
    assert out["cache_age_seconds"] == 0
    assert out["cache_ttl_seconds"] == 120
    assert out["disclaimer_url"] == (
        "https://www.notl.com/town-services/roads-infrastructure/snow-procedures"
    )
    assert out["generation_time"] == ROADS_GENERATION
    assert out["generation_age_seconds"] == 140
    assert out["generation_interval_minutes"] == 5
    assert out["positions_enabled"] is True
    assert out["active"] is False
    assert out["plow_count"] == 0
    assert out["plows"] == []
    assert out["ignored_features"] == 0
    assert "cache_error" not in out

    assert [request["method"] for request in http.requests] == ["POST", "GET", "GET", "GET"]
    assert http.requests[0]["url"] == "https://notl.focus511.com/ajax/pfp_handler"
    assert http.requests[0]["content"] == b""
    assert [request["path"] for request in http.requests[1:]] == [
        "/2235/portal-config-135.json",
        "/2235/portal-geojson-135.json",
        "/2235/portal-equipment-135.json",
    ]
    headers = _headers_lower(http.requests[0])
    assert headers["user-agent"].startswith("EvaPlowTracker/0.1")
    assert "github.com/AkitaLabsInc/eva-market" in headers["user-agent"]
    assert "application/json" in headers["accept"]
    assert http.requests[0]["auth"] is None


def test_status_notes_are_honest_and_explain_empty_positions(build_service):
    service, _, _ = build_service()

    out = service.status()

    _assert_honest_notes(out["notes"])
    assert any("No plow positions are being reported" in note for note in out["notes"])
    assert any("between storms" in note for note in out["notes"])


def test_second_call_serves_fresh_cache_without_http(build_service):
    service, http, fake_services = build_service()

    first = service.status()
    second = service.status()

    assert first["cached"] is False
    assert second["cached"] is True
    assert second["stale"] is False
    assert second["cache_age_seconds"] == 0
    assert second["fetched_at"] == FETCHED_AT
    assert second["plows"] == first["plows"]
    assert len(http.requests) == 4

    entry = fake_services.state.get("snapshot.notl")
    assert entry["schema"] == 1
    assert entry["fetched_at"] == CLOCK
    assert entry["snapshot"]["city"] == "Town of Niagara-on-the-Lake"
    assert len(entry["snapshot"]["roads"]["streets"]) == 353
    assert "geometry" not in str(entry["snapshot"]["roads"]["streets"][0])


def test_cache_expires_after_two_minutes_and_refetches(build_service):
    now = [CLOCK]
    service, http, _ = build_service(clock=lambda: now[0])

    service.status()
    now[0] = CLOCK + 119
    cached = service.status()
    assert cached["cached"] is True
    assert cached["cache_age_seconds"] == 119
    assert len(http.requests) == 4

    now[0] = CLOCK + 120
    refreshed = service.status()
    assert refreshed["cached"] is False
    assert refreshed["cache_age_seconds"] == 0
    assert refreshed["fetched_at"] == "2027-01-01T23:00:00Z"
    assert len(http.requests) == 8


def test_refresh_bypasses_fresh_cache(build_service):
    service, http, _ = build_service()

    service.status()
    out = service.status(refresh=True)

    assert out["cached"] is False
    assert out["stale"] is False
    assert len(http.requests) == 8


def test_ttl_zero_disables_caching(build_service):
    service, http, fake_services = build_service(settings={"cache_ttl_seconds": 0})

    first = service.status()
    second = service.status()

    assert first["cached"] is False and second["cached"] is False
    assert second["cache_ttl_seconds"] == 0
    assert len(http.requests) == 8
    assert fake_services.state.get("snapshot.notl") is None


def test_expired_cache_falls_back_to_stale_when_refresh_fails(build_service):
    now = [CLOCK]
    service, http, _ = build_service(clock=lambda: now[0])
    fresh = service.status()

    now[0] = CLOCK + 500
    http.routes[:] = [
        ("POST", DISCOVERY_FRAGMENT, json_response({"message": "portal down"}, status=500))
    ]
    stale = service.status()

    assert stale["cached"] is True
    assert stale["stale"] is True
    assert stale["cache_age_seconds"] == 500
    assert stale["fetched_at"] == FETCHED_AT
    assert "HTTP 500" in stale["cache_error"]
    assert "portal down" in stale["cache_error"]
    assert stale["plow_count"] == fresh["plow_count"]
    assert stale["generation_time"] == fresh["generation_time"]
    assert any("cached snapshot" in note for note in stale["notes"])


def test_refresh_failure_with_existing_cache_serves_stale(build_service):
    service, http, _ = build_service()
    service.status()
    http.routes[:] = [
        ("POST", DISCOVERY_FRAGMENT, json_response({"message": "down"}, status=500))
    ]

    out = service.status(refresh=True)

    assert out["cached"] is True and out["stale"] is True
    assert "HTTP 500" in out["cache_error"]
    assert len(http.requests) == 5


def test_failure_with_no_cache_raises_fetch_failed(build_service):
    service, http, _ = build_service(
        routes=[
            ("POST", DISCOVERY_FRAGMENT, json_response({"message": "portal down"}, status=500))
        ]
    )

    with pytest.raises(_plow_error()) as info:
        service.status()

    assert info.value.reason == "fetch_failed"
    assert "HTTP 500" in str(info.value)
    assert "portal down" in str(info.value)
    assert len(http.requests) == 1


def test_parse_error_with_no_cache_raises_bad_upstream_response(build_service):
    routes = standard_routes()
    routes = [
        (method, target, "not json" if target == GEOJSON_FRAGMENT else payload)
        for method, target, payload in routes
    ]
    service, _, _ = build_service(routes=routes)

    with pytest.raises(_plow_error()) as info:
        service.status()

    assert info.value.reason == "bad_upstream_response"
    assert "not valid JSON" in str(info.value)


def test_parse_error_on_refresh_serves_stale_cache(build_service):
    service, http, _ = build_service()
    service.status()
    routes = standard_routes()
    routes = [
        (
            method,
            target,
            {"type": "FeatureCollection"} if target == GEOJSON_FRAGMENT else payload,
        )
        for method, target, payload in routes
    ]
    http.routes[:] = routes

    out = service.status(refresh=True)

    assert out["stale"] is True and out["cached"] is True
    assert "no features list" in out["cache_error"]
    assert out["plow_count"] == 0


def test_portal_disabled_on_refresh_serves_stale_cache(build_service):
    service, http, _ = build_service()
    service.status()
    handler = fixture_json("pfp_handler.json")
    handler["config"]["is_enabled"] = False
    http.routes[:] = [("POST", DISCOVERY_FRAGMENT, handler)]

    out = service.status(refresh=True)

    assert out["stale"] is True
    assert "disabled" in out["cache_error"]


@pytest.mark.parametrize(
    "handler",
    [
        {"mStatus": "ok"},
        {"config": "nope"},
        {"config": {"is_enabled": True, "portal_id": 135}},
        {"config": {"is_enabled": True, "cie_no": 0, "portal_id": 135}},
        {"config": {"is_enabled": True, "cie_no": "abc", "portal_id": 135}},
        {"config": {"is_enabled": True, "cie_no": 2235, "portal_id": -1}},
    ],
)
def test_discovery_validation_rejects_malformed_responses(handler, build_service):
    service, _, _ = build_service(
        routes=[("POST", DISCOVERY_FRAGMENT, json_response(handler))]
    )
    with pytest.raises(_plow_error()) as info:
        service.status()
    assert info.value.reason == "bad_upstream_response"


def test_discovery_accepts_numeric_strings_and_missing_city(build_service):
    handler = {
        "config": {
            "is_enabled": True,
            "cie_no": "2235",
            "portal_id": "135",
        },
        "mStatus": "ok",
    }
    service, http, _ = build_service(
        routes=[
            ("POST", DISCOVERY_FRAGMENT, json_response(handler)),
            *standard_routes()[1:],
        ]
    )

    out = service.status()

    assert out["city"] == "Town of Niagara-on-the-Lake"
    assert out["portal"] == {"cie_no": 2235, "portal_id": 135}
    assert http.requests[1]["path"] == "/2235/portal-config-135.json"


@pytest.mark.parametrize(
    "fragment,replacement,message",
    [
        (CONFIG_FRAGMENT, [], "portal config response was not a JSON object"),
        (GEOJSON_FRAGMENT, {"type": "FeatureCollection"}, "no features list"),
        (EQUIPMENT_FRAGMENT, {"type": "FeatureCollection", "features": "nope"}, "no features list"),
        (GEOJSON_FRAGMENT, [], "portal map response was not a JSON object"),
    ],
)
def test_malformed_portal_files_raise_bad_upstream(fragment, replacement, message, build_service):
    routes = standard_routes()
    routes = [
        (method, target, replacement if target == fragment else payload)
        for method, target, payload in routes
    ]
    service, _, _ = build_service(routes=routes)
    with pytest.raises(_plow_error()) as info:
        service.status()
    assert info.value.reason == "bad_upstream_response"
    assert message in str(info.value)


def test_status_active_plow_maps_operation_from_config(build_service):
    service, _, _ = build_service(
        routes=standard_routes(
            config=_active_config(),
            equipment=fixture_json("portal-equipment-active.json"),
        )
    )

    out = service.status()

    assert out["active"] is True
    assert out["plow_count"] == 1
    assert out["generation_time"] == ACTIVE_EQUIPMENT_GENERATION
    assert out["generation_age_seconds"] == 65
    assert out["plows"] == [
        {
            "id": "truck_9554",
            "latitude": 43.6281522,
            "longitude": -79.8003837,
            "operation_id": "operation_262",
            "operation": "Salt/ Sanding",
            "layer_id": "layer_66",
            "layer": "Streets",
            "properties": {},
        }
    ]
    assert not any("No plow positions" in note for note in out["notes"])
    assert out["ignored_features"] == 0


def test_status_unmapped_plow_keeps_position_with_null_operation(build_service):
    service, _, _ = build_service(
        routes=standard_routes(equipment=fixture_json("portal-equipment-active.json"))
    )

    plow = service.status()["plows"][0]

    assert plow["id"] == "truck_9554"
    assert plow["latitude"] == 43.6281522
    assert plow["operation"] is None
    assert plow["operation_id"] is None
    assert plow["layer"] is None
    assert plow["layer_id"] is None


def test_status_skips_malformed_positions_and_keeps_scalar_properties(build_service):
    equipment = {
        "type": "FeatureCollection",
        "features": [
            {
                "id": "truck_1",
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-79.1, 43.2]},
                "properties": {
                    "speed": 12.5,
                    "name": "Truck 1",
                    "flag": True,
                    "nested": {"x": 1},
                },
            },
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-79.1, 43.2]}},
            {
                "id": "truck_2",
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-79.1, 43.2], [-79.2, 43.3]],
                },
            },
            {
                "id": "truck_3",
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [200, 43.2]},
            },
            {
                "id": "truck_4",
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": ["-79.1", 43.2]},
            },
            {
                "id": "truck_5",
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-79.1, 43.2, 100]},
            },
        ],
        "properties": {"generation_date_gmt": "2027-01-01T22:55:40Z"},
    }
    service, _, _ = build_service(
        routes=standard_routes(config=_active_config("truck_1"), equipment=equipment)
    )

    out = service.status()

    assert out["plow_count"] == 2
    assert [plow["id"] for plow in out["plows"]] == ["truck_1", "truck_5"]
    assert out["plows"][0]["latitude"] == 43.2
    assert out["plows"][0]["longitude"] == -79.1
    assert out["plows"][0]["properties"] == {
        "speed": 12.5,
        "name": "Truck 1",
        "flag": True,
    }
    assert out["plows"][1]["properties"] == {}
    assert out["ignored_features"] == 4


def test_status_notes_when_positions_are_disabled_in_config(build_service):
    config = fixture_json("portal-config-135.json")
    config["is_equipment_location_active"] = 0
    service, _, _ = build_service(routes=standard_routes(config=config))

    out = service.status()

    assert out["positions_enabled"] is False
    assert any("disabled" in note for note in out["notes"])
    assert any("is_equipment_location_active" in note for note in out["notes"])


def test_missing_generation_times_return_null_age(build_service):
    geojson = fixture_json("portal-geojson-135.json")
    geojson.pop("properties")
    equipment = {"type": "FeatureCollection", "features": []}
    config = fixture_json("portal-config-135.json")
    config.pop("properties")
    service, _, _ = build_service(
        routes=standard_routes(config=config, geojson=geojson, equipment=equipment)
    )

    out = service.status()

    assert out["generation_time"] is None
    assert out["generation_age_seconds"] is None
    assert out["generation_interval_minutes"] == 5
    assert any("5 minutes" in note for note in out["notes"])


def test_future_cache_timestamp_is_not_trusted(build_service):
    service, http, fake_services = build_service()
    service.status()
    entry = fake_services.state.get("snapshot.notl")
    entry["fetched_at"] = CLOCK + 600
    fake_services.state.set("snapshot.notl", entry)

    out = service.status()

    assert out["cached"] is False
    assert len(http.requests) == 8


@pytest.mark.parametrize(
    "corrupt",
    [
        {"schema": 99, "fetched_at": CLOCK, "snapshot": {}},
        {"schema": 1, "fetched_at": "yesterday", "snapshot": {}},
        {"schema": 1, "fetched_at": CLOCK, "snapshot": {"city": "x"}},
        {"schema": 1, "fetched_at": CLOCK, "snapshot": {"city": "x", "portal": {}, "roads": {"streets": "no"}, "plows": [], "generation": {}}},
        "not-a-dict",
    ],
)
def test_corrupt_cache_entry_is_ignored_and_refetched(corrupt, build_service):
    service, http, fake_services = build_service()
    fake_services.state.set("snapshot.notl", corrupt)

    out = service.status()

    assert out["cached"] is False
    assert len(http.requests) == 4


# ── roads ──────────────────────────────────────────────────────────────────────


def test_roads_default_limit_truncates_but_reports_totals(build_service):
    service, _, _ = build_service()

    out = service.roads()

    assert out["total_streets"] == 353
    assert out["matched_streets"] == 353
    assert out["count"] == 50
    assert out["limit"] == 50
    assert out["truncated"] is True
    assert out["street_query"] is None
    assert out["status_query"] is None
    assert out["layer_query"] is None
    assert len(out["streets"]) == 50
    assert out["streets"][0]["street"] == "Aberdeen Lane North"
    assert out["generation_time"] == ROADS_GENERATION
    assert out["generation_age_seconds"] == 140
    assert out["ignored_features"] == 0
    _assert_honest_notes(out["notes"])


def test_roads_limit_all_returns_every_street_sorted(build_service):
    service, _, _ = build_service()

    out = service.roads(limit=500)

    assert out["count"] == 353
    assert out["truncated"] is False
    keys = [row["street_key"] for row in out["streets"]]
    assert keys == sorted(keys)
    assert out["streets"][-1]["street"] == "Zinfandel Court"


def test_roads_street_filter_merges_case_variants(build_service):
    service, _, _ = build_service()

    out = service.roads(street="king")

    assert out["matched_streets"] == 1
    assert out["count"] == 1
    assert out["truncated"] is False
    street = out["streets"][0]
    assert street["street"] == "King Street"
    assert street["street_key"] == "king street"
    assert street["segment_count"] == 40
    assert street["name_variants"] == ["KING STREET", "King Street"]
    assert [service_row["segments"] for service_row in street["services"]] == [20, 19, 1, 19, 1]
    assert {row["state"] for row in street["services"]} == {"No Recent Servicing"}
    assert {row["state_category"] for row in street["services"]} == {"no_recent_service"}


def test_roads_street_filter_is_case_and_punctuation_insensitive(build_service):
    service, _, _ = build_service()

    exact = service.roads(street="KING STREET")
    assert exact["streets"][0]["street_key"] == "king street"

    shaws = service.roads(street="shaws")
    assert shaws["matched_streets"] == 1
    assert shaws["streets"][0]["street"] == "Shaw's Lane"
    assert shaws["streets"][0]["name_variants"] == [
        "SHAW'S LANE",
        "SHAWS LANE",
        "Shaw's Lane",
    ]
    assert service.roads(street="shaw's")["streets"][0]["street_key"] == "shaws lane"
    assert service.roads(street="shaw\u2019s")["streets"][0]["street_key"] == "shaws lane"

    hyphenated = service.roads(street="niagara on the green")
    assert hyphenated["streets"][0]["street"] == "Niagara-on-the-Green Boulevard"

    dotted = service.roads(street="st andrews")
    assert dotted["matched_streets"] == 2
    assert dotted["streets"][0]["street"] == "St. Andrews Lane North"
    assert service.roads(street="st. andrews")["matched_streets"] == 2


def test_roads_street_filter_no_match_is_not_an_error(build_service):
    service, _, _ = build_service()

    out = service.roads(street="zzzz")

    assert out["matched_streets"] == 0
    assert out["count"] == 0
    assert out["streets"] == []
    assert out["truncated"] is False
    assert out["street_query"] == "zzzz"


def test_roads_street_filter_ranks_exact_prefix_word_boundary_substring(build_service):
    service, _, _ = build_service()

    village = service.roads(street="village")
    assert [row["street"] for row in village["streets"]] == [
        "Village Road",
        "Garrison Village Drive",
    ]

    john = service.roads(street="john street")
    assert [row["street"] for row in john["streets"]] == [
        "JOHN STREET",
        "John Street East",
        "John Street West",
    ]

    anne = service.roads(street="anne")
    assert [row["street_key"] for row in anne["streets"]] == [
        "anne st",
        "anne street",
        "annemarie drive",
        "cannery drive",
    ]


def test_roads_status_filter_by_category_and_label_substring(build_service):
    service, _, _ = build_service()

    by_category = service.roads(status="not_maintained", limit=500)
    by_hyphen = service.roads(status="not-maintained", limit=500)
    by_label = service.roads(status="Not Town", limit=500)
    assert by_category["matched_streets"] == 115
    assert by_category["count"] == 115
    assert by_category["truncated"] is False
    assert [row["street_key"] for row in by_hyphen["streets"]] == [
        row["street_key"] for row in by_category["streets"]
    ]
    assert [row["street_key"] for row in by_label["streets"]] == [
        row["street_key"] for row in by_category["streets"]
    ]
    assert all(
        any(s["state_category"] == "not_maintained" for s in row["services"])
        for row in by_category["streets"]
    )

    serviced = service.roads(status="serviced")
    assert serviced["matched_streets"] == 0
    assert serviced["streets"] == []

    recent = service.roads(status="no recent service", limit=500)
    assert recent["matched_streets"] > 0
    assert all(
        any(s["state_category"] == "no_recent_service" for s in row["services"])
        for row in recent["streets"]
    )


def test_roads_layer_filter_streets_and_sidewalks(build_service):
    service, _, _ = build_service()

    sidewalks = service.roads(layer="sidewalk", limit=500)
    assert sidewalks["matched_streets"] == 145
    assert sidewalks["count"] == 145
    assert all(
        any(s["layer"] == "Sidewalks" for s in row["services"])
        for row in sidewalks["streets"]
    )

    streets = service.roads(layer="Streets", limit=500)
    assert streets["matched_streets"] == 345
    assert streets["count"] == 345
    assert all(
        any(s["layer"] == "Streets" for s in row["services"]) for row in streets["streets"]
    )

    none = service.roads(layer="parking")
    assert none["matched_streets"] == 0


def test_roads_combined_filters_keep_full_street_records(build_service):
    service, _, _ = build_service()

    combined = service.roads(street="king", layer="sidewalks")
    assert combined["matched_streets"] == 1
    assert len(combined["streets"][0]["services"]) == 5  # all services still listed

    none = service.roads(street="king", status="serviced")
    assert none["matched_streets"] == 0

    private = service.roads(street="aberdeen", status="not_maintained")
    assert private["matched_streets"] == 2
    assert [row["street"] for row in private["streets"]] == [
        "Aberdeen Lane North",
        "Aberdeen Lane South",
    ]
    assert all(
        s["level_of_service"] == "Private" and s["state"] == "Not Town Maintained"
        for row in private["streets"]
        for s in row["services"]
    )


def test_roads_truncation_flag_tracks_limit(build_service):
    service, _, _ = build_service()

    one = service.roads(street="aberdeen", limit=1)
    assert one["matched_streets"] == 2 and one["count"] == 1 and one["truncated"] is True

    two = service.roads(street="aberdeen", limit=2)
    assert two["matched_streets"] == 2 and two["count"] == 2 and two["truncated"] is False


def test_roads_serviced_states_from_derived_fixture(build_service):
    service, _, _ = build_service(routes=standard_routes(geojson=_serviced_geojson()))

    griffiths = service.roads(street="griffiths")
    street = griffiths["streets"][0]
    assert street["street"] == "Griffiths Gate"
    assert street["segment_count"] == 2
    assert [(s["operation"], s["state"], s["state_category"], s["segments"]) for s in street["services"]] == [
        ("Plowing", "No Recent Servicing", "no_recent_service", 1),
        ("Salt/ Sanding", "Serviced Within Last 8 Hrs", "serviced", 1),
        ("Snow Clearing", "Serviced Within Last 8 Hrs", "serviced", 1),
    ]

    byron = service.roads(street="byron")["streets"][0]
    assert byron["segment_count"] == 7
    byron_states = {
        (s["operation"], s["state"], s["state_category"], s["segments"])
        for s in byron["services"]
    }
    assert ("Snow Clearing", "Serviced Within Last 8-16 Hrs", "serviced", 1) in byron_states
    assert ("Snow Clearing", "No Recent Servicing", "no_recent_service", 2) in byron_states

    serviced = service.roads(status="serviced", limit=500)
    assert serviced["matched_streets"] == 3
    assert [row["street_key"] for row in serviced["streets"]] == [
        "byron street",
        "front street north",
        "griffiths gate",
    ]
    front = serviced["streets"][1]
    assert front["street"] == "Front Street North"
    front_serviced = [
        s for s in front["services"] if s["state_category"] == "serviced"
    ]
    assert [(s["operation"], s["state"]) for s in front_serviced] == [
        ("Plowing", "Serviced Within Last 12 Hrs"),
    ]


def test_summary_counts_reflect_serviced_derived_fixture(build_service):
    service, _, _ = build_service(routes=standard_routes(geojson=_serviced_geojson()))

    out = service.summary()

    assert out["services"]["total"] == 3493
    assert out["services"]["by_state_category"] == {
        "serviced": 5,
        "no_recent_service": 2436,
        "not_maintained": 1052,
        "unknown": 0,
    }
    operations = {row["operation"]: row for row in out["services"]["operations"]}
    assert operations["Plowing"]["by_state_category"]["serviced"] == 1
    assert operations["Snow Clearing"]["by_state_category"]["serviced"] == 2
    assert operations["Salt/ Sanding"]["by_state_category"]["serviced"] == 2
    assert operations["Snow Clearing"]["by_state"]["Serviced Within Last 8 Hrs"] == 1
    assert operations["Snow Clearing"]["by_state"]["Serviced Within Last 8-16 Hrs"] == 1
    assert operations["Plowing"]["by_state"]["Serviced Within Last 12 Hrs"] == 1


def test_roads_ignored_features_counted(build_service):
    geojson = fixture_json("portal-geojson-135.json")
    geojson["features"] = [
        None,
        {"properties": {}},
        {"properties": {"street_name": "   ", "layer_hash": {}}},
        {"properties": {"street_name": "No Layer Road"}},
        *geojson["features"],
    ]
    service, _, _ = build_service(routes=standard_routes(geojson=geojson))

    out = service.roads(limit=500)
    summary = service.summary()

    assert out["ignored_features"] == 4
    assert out["total_streets"] == 353
    assert summary["ignored_features"] == {"roads": 4, "plows": 0}


def test_roads_limit_and_filter_validation_happen_before_any_request(build_service):
    service, http, _ = build_service()

    for kwargs in (
        {"limit": 0},
        {"limit": 501},
        {"limit": "10"},
        {"limit": True},
        {"street": 42},
        {"status": ["serviced"]},
        {"layer": 5},
    ):
        with pytest.raises(_plow_error()) as info:
            service.roads(**kwargs)
        assert info.value.reason == "invalid_arguments"

    assert http.requests == []


def test_blank_filters_mean_no_filter(build_service):
    service, _, _ = build_service()

    out = service.roads(street="   ", status="", layer="  ")

    assert out["street_query"] is None
    assert out["status_query"] is None
    assert out["layer_query"] is None
    assert out["matched_streets"] == 353


# ── summary ────────────────────────────────────────────────────────────────────


def test_summary_real_fixture_exact_shape_and_totals(build_service):
    service, _, _ = build_service()

    out = service.summary()

    assert out["fetched_at"] == FETCHED_AT
    assert out["generation_time"] == ROADS_GENERATION
    assert out["generation_age_seconds"] == 140
    assert out["plows_generation_time"] == ROADS_GENERATION
    assert out["plows_generation_age_seconds"] == 140
    assert out["generation_interval_minutes"] == 5
    assert out["plows"] == {"active": False, "count": 0, "positions_enabled": True}
    assert out["streets"] == {
        "total": 353,
        "segments": 2073,
        "by_layer": [
            {
                "layer": "Sidewalks",
                "layer_id": "layer_82",
                "streets": 145,
                "segments": 653,
                "operations": ["Plowing"],
            },
            {
                "layer": "Streets",
                "layer_id": "layer_66",
                "streets": 345,
                "segments": 1420,
                "operations": ["Salt/ Sanding", "Snow Clearing"],
            },
        ],
    }
    assert out["services"]["total"] == 3493
    assert out["services"]["by_state_category"] == {
        "serviced": 0,
        "no_recent_service": 2441,
        "not_maintained": 1052,
        "unknown": 0,
    }
    assert out["services"]["by_level_of_service"] == {
        "Other Jurisdiction": 764,
        "Primary": 370,
        "Private": 288,
        "Secondary": 1418,
        "Sidewalk": 653,
    }
    operations = out["services"]["operations"]
    assert [row["operation"] for row in operations] == [
        "Plowing",
        "Salt/ Sanding",
        "Snow Clearing",
    ]
    plowing, sanding, clearing = operations
    assert plowing == {
        "layer": "Sidewalks",
        "layer_id": "layer_82",
        "operation": "Plowing",
        "operation_id": "operation_258",
        "segments": 653,
        "streets": 145,
        "by_level_of_service": {"Sidewalk": 653},
        "by_state": {"No Recent Servicing": 653},
        "by_state_category": {
            "serviced": 0,
            "no_recent_service": 653,
            "not_maintained": 0,
            "unknown": 0,
        },
    }
    for row in (sanding, clearing):
        assert row["segments"] == 1420
        assert row["streets"] == 345
        assert row["by_level_of_service"] == {
            "Other Jurisdiction": 382,
            "Primary": 185,
            "Private": 144,
            "Secondary": 709,
        }
        assert row["by_state"] == {
            "No Recent Servicing": 894,
            "Not Town Maintained": 526,
        }
        assert row["by_state_category"] == {
            "serviced": 0,
            "no_recent_service": 894,
            "not_maintained": 526,
            "unknown": 0,
        }
    assert out["ignored_features"] == {"roads": 0, "plows": 0}
    _assert_honest_notes(out["notes"])
    assert out["disclaimer_url"] == (
        "https://www.notl.com/town-services/roads-infrastructure/snow-procedures"
    )


def test_summary_with_active_plow_reports_count(build_service):
    service, _, _ = build_service(
        routes=standard_routes(
            config=_active_config(),
            equipment=fixture_json("portal-equipment-active.json"),
        )
    )

    out = service.summary()

    assert out["plows"] == {"active": True, "count": 1, "positions_enabled": True}
    assert out["plows_generation_time"] == ACTIVE_EQUIPMENT_GENERATION
    assert out["plows_generation_age_seconds"] == 65
    assert out["generation_time"] == ROADS_GENERATION


def test_unknown_codes_fall_back_to_raw_ids_and_unknown_category(build_service):
    geojson = fixture_json("portal-geojson-135.json")
    first = geojson["features"][0]
    first["properties"]["layer_hash"]["layer_999"] = {
        "operation_999": {
            "level_of_service": "level_of_service_999",
            "state": "state_999",
        }
    }
    service, _, _ = build_service(routes=standard_routes(geojson=geojson))

    roads = service.roads(street="griffiths")
    extra = [
        s for s in roads["streets"][0]["services"] if s["layer_id"] == "layer_999"
    ]
    assert extra == [
        {
            "layer": "layer_999",
            "operation": "operation_999",
            "level_of_service": "level_of_service_999",
            "state": "state_999",
            "state_category": "unknown",
            "segments": 1,
            "layer_id": "layer_999",
            "operation_id": "operation_999",
            "level_of_service_id": "level_of_service_999",
            "state_id": "state_999",
        }
    ]
    summary = service.summary()
    assert summary["services"]["total"] == 3494
    assert summary["services"]["by_state_category"]["unknown"] == 1
    assert any(row["layer"] == "layer_999" for row in summary["streets"]["by_layer"])
    layer_row = next(
        row for row in summary["streets"]["by_layer"] if row["layer"] == "layer_999"
    )
    assert layer_row == {
        "layer": "layer_999",
        "layer_id": "layer_999",
        "streets": 1,
        "segments": 1,
        "operations": ["operation_999"],
    }
    unknown_op = next(
        row for row in summary["services"]["operations"] if row["operation_id"] == "operation_999"
    )
    assert unknown_op["by_state"] == {"state_999": 1}
    assert unknown_op["by_level_of_service"] == {"level_of_service_999": 1}
    assert unknown_op["by_state_category"] == {
        "serviced": 0,
        "no_recent_service": 0,
        "not_maintained": 0,
        "unknown": 1,
    }


def test_missing_text_translation_falls_back_to_code_id(build_service):
    config = fixture_json("portal-config-135.json")
    config["text_hash"].pop("status_4234")  # state_770's label
    service, _, _ = build_service(routes=standard_routes(config=config))

    out = service.roads(street="griffiths")
    states = {(s["state_id"], s["state"], s["state_category"]) for s in out["streets"][0]["services"]}
    assert ("state_770", "state_770", "unknown") in states

    summary = service.summary()
    assert summary["services"]["by_state_category"]["unknown"] == 894
    assert summary["services"]["by_state_category"]["no_recent_service"] == 1547
    assert summary["services"]["by_state_category"]["not_maintained"] == 1052


# ── cache sharing across tools and misc ────────────────────────────────────────


def test_all_three_tools_share_one_cached_snapshot(build_service):
    service, http, _ = build_service()

    status = service.status()
    roads = service.roads(street="king")
    summary = service.summary()

    assert len(http.requests) == 4
    assert status["cached"] is False
    assert roads["cached"] is True and summary["cached"] is True
    assert roads["fetched_at"] == summary["fetched_at"] == FETCHED_AT
    assert {row["street"] for row in roads["streets"]} == {"King Street"}


def test_all_tools_share_provenance_and_notes(build_service):
    service, _, _ = build_service()

    outputs = [service.status(), service.roads(limit=1), service.summary()]
    for out in outputs:
        assert out["source"] == (
            "Town of Niagara-on-the-Lake Snow Plow Tracker (Telus FOCUS)"
        )
        assert out["city"] == "Town of Niagara-on-the-Lake"
        assert out["portal"] == {"cie_no": 2235, "portal_id": 135}
        assert out["portal_url"] == "https://notl.focus511.com/"
        assert out["disclaimer_url"] == (
            "https://www.notl.com/town-services/roads-infrastructure/snow-procedures"
        )
        _assert_honest_notes(out["notes"])


def test_geojson_and_equipment_generation_times_are_independent(build_service):
    equipment = {
        "type": "FeatureCollection",
        "features": [],
        "properties": {"generation_date_gmt": "2027-01-01T22:56:30Z"},
    }
    service, _, _ = build_service(routes=standard_routes(equipment=equipment))

    status = service.status()
    summary = service.summary()

    assert status["generation_time"] == "2027-01-01T22:56:30Z"
    assert status["generation_age_seconds"] == 90
    assert summary["generation_time"] == ROADS_GENERATION
    assert summary["generation_age_seconds"] == 140
    assert summary["plows_generation_time"] == "2027-01-01T22:56:30Z"
    assert summary["plows_generation_age_seconds"] == 90


def test_generation_age_never_negative_when_portal_clock_is_ahead(build_service):
    equipment = {
        "type": "FeatureCollection",
        "features": [],
        "properties": {"generation_date_gmt": "2027-01-01T23:05:00Z"},
    }
    service, _, _ = build_service(routes=standard_routes(equipment=equipment))

    out = service.status()

    assert out["generation_time"] == "2027-01-01T23:05:00Z"
    assert out["generation_age_seconds"] == 0


def test_parse_iso_utc_and_match_key_helpers():
    service_mod = submodule("service")
    assert service_mod.match_key("  Shaw\u2019s  Lane ") == "shaws lane"
    assert service_mod.match_key("Niagara-on-the-Green Boulevard") == (
        "niagara on the green boulevard"
    )
    assert service_mod.match_key("Caf\u00e9 Road") == "cafe road"
    assert service_mod.match_key(None) == ""
    assert service_mod.parse_iso_utc("2027-01-01T22:55:40Z") == (
        datetime(2027, 1, 1, 22, 55, 40, tzinfo=timezone.utc).timestamp()
    )
    assert service_mod.parse_iso_utc("not-a-date") is None
    assert service_mod.parse_iso_utc("") is None
    assert service_mod.state_category("Serviced Within Last 8 Hrs") == "serviced"
    assert service_mod.state_category("No Recent Servicing") == "no_recent_service"
    assert service_mod.state_category("Not Town Maintained") == "not_maintained"
    assert service_mod.state_category("Something else") == "unknown"
    assert service_mod.state_category(None) == "unknown"
    assert service_mod.age_seconds(CLOCK, "garbage") is None
