"""Sources tests: payload validation, normalisation, timestamps, regions and matching."""

from __future__ import annotations

import pytest

from conftest import fixture_json, submodule


def _sources():
    return submodule("sources")


# ── list payloads ─────────────────────────────────────────────────────────────


def test_parse_list_page_returns_total_and_data():
    src = _sources()
    payload = {"draw": 1, "recordsTotal": 4, "data": [{"id": 351674}]}
    assert src.parse_list_page(payload) == (4, [{"id": 351674}])
    assert src.parse_list_page({"recordsTotal": "42", "data": []}) == (42, [])
    assert src.parse_list_page({"recordsTotal": True, "data": []}) == (None, [])
    assert src.parse_list_page({"data": []}) == (None, [])


@pytest.mark.parametrize(
    "payload",
    [None, [], "text", {"data": "nope"}, {"data": {"id": 1}}],
)
def test_parse_list_page_rejects_bad_shapes(payload):
    src = _sources()
    with pytest.raises(ValueError):
        src.parse_list_page(payload)


def test_parse_api_list_accepts_list_only():
    src = _sources()
    assert src.parse_api_list([{"ID": 1}]) == [{"ID": 1}]
    with pytest.raises(ValueError):
        src.parse_api_list({"data": []})


# ── timestamps ────────────────────────────────────────────────────────────────


def test_local_datetime_converts_ontario_time_to_utc():
    src = _sources()
    # Winter (EST, UTC-5)
    assert src.parse_local_datetime("27-1-1 2:47 PM") == "2027-01-01T19:47:00Z"
    assert src.parse_local_datetime("26-12-31 12:41 PM") == "2026-12-31T17:41:00Z"
    # Summer (EDT, UTC-4)
    assert src.parse_local_datetime("26-4-20 10:45 AM") == "2026-04-20T14:45:00Z"
    assert src.parse_local_datetime("26-7-1 12:00 PM") == "2026-07-01T16:00:00Z"


def test_local_datetime_accepts_iso_and_rejects_junk():
    src = _sources()
    assert src.parse_local_datetime("2027-01-01T19:47:00Z") == "2027-01-01T19:47:00Z"
    assert src.parse_local_datetime("not a date") is None
    assert src.parse_local_datetime(None) is None
    assert src.parse_local_datetime("") is None
    assert src.parse_local_datetime("32-13-40 99:99 XX") is None


def test_epoch_to_iso_and_rejects_unset():
    src = _sources()
    assert src.epoch_to_iso(1798829760) == "2027-01-01T18:56:00Z"
    assert src.epoch_to_iso("1798829760") == "2027-01-01T18:56:00Z"
    assert src.epoch_to_iso(0) is None
    assert src.epoch_to_iso(None) is None
    assert src.epoch_to_iso("soon") is None
    assert src.epoch_to_iso(True) is None


# ── regions ───────────────────────────────────────────────────────────────────


def test_region_lookup_normalises_names_and_aliases():
    src = _sources()
    assert src.region_lookup("central") == "Central"
    assert src.region_lookup("Northwestern") == "Northwestern"
    assert src.region_lookup("Northwest") == "Northwestern"
    assert src.region_lookup("southwest") == "Southwestern"
    assert src.region_lookup("Timbuktu") is None
    assert src.region_lookup("") is None


@pytest.mark.parametrize(
    "area,region",
    [
        ("NWR - Savant Lake - 47 A", "Northwestern"),
        ("NER - Dunchurch - 8", "Northeastern"),
        ("ER - Brockville - 51 E", "Eastern"),
        ("CR - Burlington - 20", "Central"),
        ("CR – Manchester – 62", "Central"),
        ("WR - Windsor - 1 W", "Southwestern"),
        ("Somewhere Else", None),
        (None, None),
    ],
)
def test_region_from_area(area, region):
    src = _sources()
    assert src.region_from_area(area) == region


# ── events ────────────────────────────────────────────────────────────────────


def test_normalize_public_event_incidents_and_closures():
    src = _sources()
    rows = fixture_json("traffic_page_0.json")["data"]
    incident = src.normalize_public_event(rows[0])
    assert incident["id"] == 351674
    assert incident["kind"] == "incident"
    assert incident["type"] == "Incidents"
    assert incident["layer"] == "Incidents"
    assert incident["roadway"] == "HWY 401"
    assert incident["direction"] == "Eastbound"
    assert incident["region"] == "Central"
    assert incident["source"] == "Ontario511"
    assert incident["source_id"] == "Ontario511"
    assert incident["description"].startswith("Construction, on HWY 401")
    assert incident["start"] == "2026-04-20T14:45:00Z"
    assert incident["end"] == "2028-07-31T14:45:00Z"
    assert incident["last_updated"] == "2026-12-31T17:41:00Z"
    assert incident["is_full_closure"] is False
    assert incident["restrictions"] is None

    closure = src.normalize_public_event(rows[3])
    assert closure["id"] == 362045
    assert closure["kind"] == "closure"
    assert closure["type"] == "Incident Closure"
    assert closure["layer"] == "SubIncidentClosures"
    assert closure["is_full_closure"] is True
    assert closure["region"] == "Central"


@pytest.mark.parametrize("row", [None, {}, {"id": 0}, {"id": -5}, {"id": "abc"}])
def test_normalize_public_event_rejects_bad_ids(row):
    src = _sources()
    with pytest.raises(ValueError):
        src.normalize_public_event(row)


def test_normalize_api_event_maps_types_and_restrictions():
    src = _sources()
    rows = fixture_json("api_v2_event.json")
    roadwork = src.normalize_api_event(rows[0])
    assert roadwork["id"] == 1963
    assert roadwork["kind"] == "roadwork"
    assert roadwork["type"] == "roadwork"
    assert roadwork["roadway"] == "HWY 401"
    assert roadwork["lanes"] == "1 Alternating Lane(s)"
    assert roadwork["source"] == "MTO"
    assert roadwork["start"] == "2025-04-08T03:59:00Z"
    assert roadwork["end"] == "2025-10-24T09:00:00Z"
    assert roadwork["restrictions"] is None
    assert roadwork["latitude"] == pytest.approx(43.63599)

    closure = src.normalize_api_event(rows[2])
    assert closure["id"] == 5001
    assert closure["kind"] == "closure"
    assert closure["is_full_closure"] is True
    assert closure["severity"] == "Major"
    assert closure["event_subtype"] == "COLLISION"

    incident = src.normalize_api_event(rows[3])
    assert incident["id"] == 5002
    assert incident["kind"] == "incident"
    assert incident["event_subtype"] == "DISABLED_VEHICLE"

    wide = src.normalize_api_event(rows[4])
    assert wide["restrictions"] == {"width": 12.5, "weight": 40.0}


def test_normalize_api_event_unknown_event_type_is_preserved():
    src = _sources()
    row = dict(fixture_json("api_v2_event.json")[0])
    row["EventType"] = "specialEvent"
    record = src.normalize_api_event(row)
    assert record["kind"] == "specialevent"


# ── construction ──────────────────────────────────────────────────────────────


def test_normalize_public_construction_roadwork_and_project():
    src = _sources()
    roadwork = src.normalize_public_construction(fixture_json("roadwork_page_0.json")["data"][0])
    assert roadwork["id"] == 239526
    assert roadwork["kind"] == "roadwork"
    assert roadwork["type"] == "Roadwork"
    assert roadwork["layer"] == "CurrentRoadwork"
    assert roadwork["roadway"] == "HWY 3"
    assert roadwork["lanes"] == "1 Right Lane(s)"
    assert roadwork["region"] == "Southwestern"

    project = src.normalize_public_construction(fixture_json("projects_page_0.json")["data"][0])
    assert project["id"] == 394
    assert project["kind"] == "project"
    assert project["type"] == "Construction"
    assert project["layer"] == "ConstructionProjects"
    assert project["contract_id"] == "2022-2022"


def test_normalize_public_construction_reads_restrictions():
    src = _sources()
    row = dict(fixture_json("roadwork_page_0.json")["data"][0])
    row.update(
        {
            "widthRestriction": "3.5 m",
            "heightRestriction": "4.2 m",
            "heightUnderRestriction": None,
            "lengthRestriction": "18 m",
            "weightRestriction": "40 t",
        }
    )
    record = src.normalize_public_construction(row)
    assert record["restrictions"] == {
        "width": "3.5 m",
        "height": "4.2 m",
        "length": "18 m",
        "weight": "40 t",
    }


def test_normalize_api_project():
    src = _sources()
    rows = fixture_json("api_v2_constructionprojects.json")
    project = src.normalize_api_project(rows[0])
    assert project["id"] == 725
    assert project["kind"] == "project"
    assert project["type"] == "roadwork"
    assert project["roadway"] == "7"
    assert project["source"] == "MTO-constructions"
    assert project["description"].startswith("Expect delays up to 10 minutes.")


@pytest.mark.parametrize("row", [None, {}, {"ID": 0}, {"ID": "x"}])
def test_construction_normalisers_reject_bad_ids(row):
    src = _sources()
    with pytest.raises(ValueError):
        src.normalize_public_construction(row)
    with pytest.raises(ValueError):
        src.normalize_api_project(row)


# ── road conditions ───────────────────────────────────────────────────────────


def test_normalize_public_condition_and_stale_flag():
    src = _sources()
    row = fixture_json("conditions_page_0.json")["data"][0]
    record = src.normalize_public_condition(row)
    assert record["id"] == 4142996
    assert record["roadway"] == "599"
    assert record["description"] == "Savant Lake Patrol Yard to Fitchie Lake"
    assert record["condition"] == "No Report"
    assert record["secondary_conditions"] == []
    assert record["visibility"] is None
    assert record["drifting"] is None
    assert record["region"] == "Northwestern"
    assert record["area"] == "NWR - Savant Lake - 47 A"
    assert record["stale"] is True
    assert record["last_updated"] == "2027-01-01T19:47:00Z"


def test_normalize_public_condition_keeps_secondary_conditions():
    src = _sources()
    row = dict(fixture_json("conditions_page_0.json")["data"][0])
    row.update(
        {
            "primaryCondition": "Partly snow covered",
            "secondaryConditions": ["Snow packed", "Drifting snow"],
            "visibility": "Fair",
            "drifting": "Yes",
            "stale": False,
        }
    )
    record = src.normalize_public_condition(row)
    assert record["condition"] == "Partly snow covered"
    assert record["secondary_conditions"] == ["Snow packed", "Drifting snow"]
    assert record["visibility"] == "Fair"
    assert record["drifting"] == "Yes"
    assert record["stale"] is False


def test_normalize_api_condition_splits_condition_list():
    src = _sources()
    rows = fixture_json("api_v3_roadconditions.json")
    record = src.normalize_api_condition(rows[0])
    assert record["id"] is None
    assert record["roadway"] == "17"
    assert record["description"] == "From Kenora to Ontario/Manitoba border"
    assert record["condition"] == "Bare and dry road"
    assert record["secondary_conditions"] == []
    assert record["visibility"] == "Good"
    assert record["drifting"] is None
    assert record["region"] == "Northwestern"
    assert record["area"] is None
    assert record["stale"] is False
    assert record["last_updated"] == "2020-02-04T14:00:42Z"


@pytest.mark.parametrize("row", [None, {}, {"id": -1}])
def test_condition_normalisers_reject_bad_ids(row):
    src = _sources()
    with pytest.raises(ValueError):
        src.normalize_public_condition(row)
    with pytest.raises(ValueError):
        src.normalize_api_condition(row)


# ── alerts ────────────────────────────────────────────────────────────────────


def test_parse_public_alerts_payload_and_hash():
    src = _sources()
    rows = fixture_json("alerts_updated.json")
    alerts, hash_value = src.parse_public_alerts_payload(rows)
    assert len(alerts) == 2
    assert hash_value == 0
    assert src.parse_public_alerts_payload({"alerts": [], "emergencyAlertHash": 7}) == (
        [],
        7,
    )
    assert src.parse_public_alerts_payload({}) == ([], 0)
    with pytest.raises(ValueError):
        src.parse_public_alerts_payload({"alerts": "no"})
    with pytest.raises(ValueError):
        src.parse_public_alerts_payload(None)


def test_normalize_public_alert_reads_message_lang1():
    src = _sources()
    rows = fixture_json("alerts_updated.json")["alerts"]
    first = src.normalize_public_alert(rows[0])
    assert first["id"] == 2001
    assert first["message"].startswith("HWY 6 Northbound")
    assert first["regions"] == ["Central", "Eastern"]
    assert first["high_importance"] is True
    assert first["filter_regions"] is True
    assert first["notes"] is None

    second = src.normalize_public_alert(rows[1])
    assert second["id"] == 2143
    assert second["regions"] == []
    assert second["high_importance"] is False


def test_normalize_public_alert_fallbacks():
    src = _sources()
    assert src.normalize_public_alert({"id": 5, "message": "Plain message"})["message"] == (
        "Plain message"
    )
    assert src.normalize_public_alert({"Message": "Upper", "id": 6})["message"] == "Upper"
    assert src.normalize_public_alert({"id": 7})["message"] is None
    with pytest.raises(ValueError):
        src.normalize_public_alert("nope")


def test_normalize_api_alert_reads_published_fields():
    src = _sources()
    rows = fixture_json("api_v2_alerts.json")
    first = src.normalize_api_alert(rows[0])
    assert first["id"] == 2001
    assert first["message"].startswith("HWY 6 Northbound")
    assert first["notes"].startswith("Argyle Street")
    assert first["regions"] == ["Central", "Eastern", "Northwestern"]
    assert first["high_importance"] is True
    assert first["send_notification"] is True
    assert first["start"] == "2018-01-11T05:00:00Z"
    assert first["end"] == "2018-02-03T05:00:00Z"
    assert first["last_updated"] == "2018-01-11T05:00:00Z"

    second = src.normalize_api_alert(rows[1])
    assert second["id"] == 2143
    assert second["high_importance"] is False
    assert second["last_updated"] is None


def test_normalize_emergency_payload():
    src = _sources()
    assert src.normalize_emergency_payload({"content": "<p>Road closed</p>"}) == {
        "active": True,
        "content": "Road closed",
    }
    assert src.normalize_emergency_payload({}) == {"active": False, "content": None}
    assert src.normalize_emergency_payload(None) == {"active": False, "content": None}
    with pytest.raises(ValueError):
        src.normalize_emergency_payload([])


# ── highway / text matching ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "filt,target,expected",
    [
        ("401", "HWY 401", True),
        ("Highway 401", "HWY 401", True),
        ("Hwy 401", "Highway 401", True),
        ("4", "HWY 401", False),
        ("17", "17", True),
        ("17", "17A", False),
        ("401", "HWY 404", False),
        ("QEW", "QEW West of Thompson Road", True),
        ("Highway 400", "Hwy 400 N HOV", True),
        ("400", "Hwy 400 N HOV", True),
        ("", "HWY 401", True),
        ("401", None, False),
    ],
)
def test_filter_highway(filt, target, expected):
    src = _sources()
    assert src.filter_highway(filt, target) is expected


def test_filter_matches_respects_token_coverage():
    src = _sources()
    assert src.filter_matches("snow packed", "Snow packed") is True
    assert src.filter_matches("snow packed", "Partly snow packed") is True
    assert src.filter_matches("snow packed", "Bare and wet road") is False
    assert src.filter_matches("", "anything") is True
    assert src.filter_matches("anything", "") is False


def test_query_scoring_prefers_strongest_field():
    src = _sources()
    event = src.normalize_public_event(fixture_json("traffic_page_0.json")["data"][0])
    assert src.score_event_query("Stevenson Rd", event) > 0
    assert src.score_event_query("Highway 401", event) > src.score_event_query(
        "401", event
    )
    assert src.score_event_query("Timbuktu", event) == 0

    condition = src.normalize_public_condition(fixture_json("conditions_page_0.json")["data"][0])
    assert src.score_condition_query("Savant Lake", condition) > 0
    assert src.score_condition_query("Timbuktu", condition) == 0

    alert = src.normalize_public_alert(fixture_json("alerts_updated.json")["alerts"][0])
    assert src.score_alert_query("Argyle Street", alert) > 0
    assert src.score_alert_query("Timbuktu", alert) == 0

    project = src.normalize_api_project(fixture_json("api_v2_constructionprojects.json")[0])
    assert src.score_construction_query("Silver Creek", project) > 0
    assert src.score_construction_query("Timbuktu", project) == 0
