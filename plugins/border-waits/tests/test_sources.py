"""Parser and normalisation tests for the two official feeds (offline fixtures)."""

from __future__ import annotations

import copy
import json

import pytest

from conftest import cbp_body, cbsa_body, fixture_json, submodule


# ── CBP: US inbound ───────────────────────────────────────────────────────────


def test_cbp_fixture_lands_all_ports():
    sources = submodule("sources")
    crossings = sources.parse_cbp(cbp_body())
    assert len(crossings) == 13
    assert sum(1 for c in crossings if c["border"] == "canada") == 11
    assert sum(1 for c in crossings if c["border"] == "mexico") == 2
    assert all(c["direction"] == "into-us" and c["source"] == "cbp" for c in crossings)
    assert len({c["id"] for c in crossings}) == 13


def test_cbp_first_port_fields():
    sources = submodule("sources")
    first = sources.parse_cbp(cbp_body())[0]
    assert first["id"] == "cbp:070801"
    assert first["source"] == "cbp"
    assert first["direction"] == "into-us"
    assert first["border"] == "canada"
    assert first["port"] == "Alexandria Bay"
    assert first["crossing"] == "Thousand Islands Bridge"
    assert first["name"] == "Alexandria Bay — Thousand Islands Bridge"
    assert first["location"] == ""
    assert first["hours"] == "24 hrs/day"
    assert first["port_status"] == "open"
    assert first["updated_local"] == "2027-01-01T17:26:56"
    assert first["updated_utc"] == "2027-01-01T22:26:56Z"
    assert first["updated_text"] == "2027-01-01 17:26:56 EST"
    assert len(first["lanes"]) == 7


def test_cbp_lane_groups_and_statuses():
    sources = submodule("sources")
    crossing = sources.parse_cbp(cbp_body())[0]
    by_key = {(lane["vehicle"], lane["lane"]): lane for lane in crossing["lanes"]}

    standard = by_key[("passenger", "standard")]
    assert standard["status"] == "no_delay"
    assert standard["raw_status"] == "no delay"
    assert standard["delay_minutes"] == 0
    assert standard["delay_text"] == "No delay"
    assert standard["lanes_open"] == 2
    assert standard["maximum_lanes"] == 8
    assert standard["update_time"] == "At 5:00 pm EST"

    assert by_key[("passenger", "nexus")]["status"] == "closed"
    assert by_key[("passenger", "nexus")]["delay_minutes"] is None
    assert by_key[("passenger", "nexus")]["delay_text"] == "Lanes closed"
    assert by_key[("passenger", "ready")]["status"] == "not_applicable"
    assert by_key[("commercial", "fast")]["status"] == "not_applicable"
    assert by_key[("pedestrian", "standard")]["status"] == "not_applicable"
    assert by_key[("commercial", "standard")]["lanes_open"] == 1


def test_cbp_delay_reading_keeps_minutes():
    sources = submodule("sources")
    blaine = {c["crossing"]: c for c in sources.parse_cbp(cbp_body())}["Pacific Highway"]
    lane = next(l for l in blaine["lanes"] if l["vehicle"] == "passenger" and l["lane"] == "standard")
    assert lane["status"] == "delay"
    assert lane["delay_minutes"] == 70
    assert lane["delay_text"] == "1 hour 10 minutes"
    assert lane["lanes_open"] == 5
    assert lane["maximum_lanes"] == 10


def test_cbp_no_delay_status_keeps_reported_minutes():
    # CBP can publish operational_status "no delay" with a small non-zero delay_minutes
    # (Peace Bridge reports 4); the number is kept rather than forced to 0.
    sources = submodule("sources")
    peace = {c["crossing"]: c for c in sources.parse_cbp(cbp_body())}["Peace Bridge"]
    lane = next(l for l in peace["lanes"] if l["vehicle"] == "passenger" and l["lane"] == "standard")
    assert lane["status"] == "no_delay"
    assert lane["delay_minutes"] == 4
    assert lane["delay_text"] == "4 minutes"


def test_cbp_delay_minutes_without_status_delay():
    # "delay" with a non-numeric delay_minutes keeps the status but reports no minutes.
    sources = submodule("sources")
    payload = fixture_json("cbp_waittimes.json")
    payload[0]["passenger_vehicle_lanes"]["standard_lanes"] = {
        "update_time": "At 5:00 pm EST",
        "operational_status": "delay",
        "delay_minutes": "",
        "lanes_open": "1",
    }
    lane = sources.parse_cbp(json.dumps(payload))[0]["lanes"][0]
    assert lane["status"] == "delay"
    assert lane["delay_minutes"] is None
    assert lane["delay_text"] == "Delay (minutes not reported)"


def test_cbp_update_pending_is_no_data():
    sources = submodule("sources")
    point_roberts = {c["crossing"]: c for c in sources.parse_cbp(cbp_body())}["Point Roberts"]
    assert point_roberts["lanes"]
    for lane in point_roberts["lanes"]:
        assert lane["status"] == "no_data"
        assert lane["raw_status"] == "Update Pending"
        assert lane["delay_minutes"] is None
        assert lane["delay_text"] == "Update pending"
        assert lane["lanes_open"] is None


def test_cbp_closed_port_status():
    sources = submodule("sources")
    milltown = {c["crossing"]: c for c in sources.parse_cbp(cbp_body())}["Milltown"]
    assert milltown["port_status"] == "closed"
    lane = next(l for l in milltown["lanes"] if l["vehicle"] == "passenger" and l["lane"] == "standard")
    assert lane["status"] == "closed"
    assert lane["delay_minutes"] is None
    assert lane["delay_text"] == "Lanes closed"
    assert lane["lanes_open"] == 0


def test_cbp_utc_derived_from_zone_abbreviation():
    sources = submodule("sources")
    by_port = {c["port"]: c for c in sources.parse_cbp(cbp_body())}
    assert by_port["Alexandria Bay"]["updated_utc"] == "2027-01-01T22:26:56Z"
    # Andrade publishes PST: 15:26:56 PST is 23:26:56Z.
    assert by_port["Andrade"]["updated_utc"] == "2027-01-01T23:26:56Z"
    assert by_port["Andrade"]["updated_text"] == "2027-01-01 15:26:56 PST"
    assert by_port["Andrade"]["updated_local"] == "2027-01-01T15:26:56"


def test_cbp_missing_zone_leaves_utc_null():
    sources = submodule("sources")
    payload = fixture_json("cbp_waittimes.json")
    port = payload[0]
    for group in ("passenger_vehicle_lanes", "commercial_vehicle_lanes", "pedestrian_lanes"):
        for lane in port[group].values():
            if isinstance(lane, dict) and "operational_status" in lane:
                lane["update_time"] = ""
    crossing = sources.parse_cbp(json.dumps(payload))[0]
    assert crossing["updated_local"] == "2027-01-01T17:26:56"
    assert crossing["updated_utc"] is None
    assert crossing["updated_text"] == "2027-01-01 17:26:56 local time"


def test_cbp_trailing_space_and_empty_crossing_names():
    sources = submodule("sources")
    parsed = sources.parse_cbp(cbp_body())
    by_crossing = {c["crossing"]: c for c in parsed if c["crossing"]}
    assert "Gordie Howe International Bridge" in by_crossing
    assert "Gordie Howe International Bridge " not in by_crossing
    assert by_crossing["Gordie Howe International Bridge"]["name"] == (
        "Detroit — Gordie Howe International Bridge"
    )
    unnamed = [c for c in parsed if c["port"] == "Champlain"]
    assert len(unnamed) == 1
    assert unnamed[0]["crossing"] == ""
    assert unnamed[0]["name"] == "Champlain"


def test_cbp_port_number_ids_and_missing_port_number_fallback():
    sources = submodule("sources")
    assert sources.parse_cbp(cbp_body())[0]["id"] == "cbp:070801"
    payload = fixture_json("cbp_waittimes.json")
    del payload[0]["port_number"]
    crossing = sources.parse_cbp(json.dumps(payload))[0]
    assert crossing["id"] == "cbp:alexandria-bay-thousand-islands-bridge"


def test_cbp_border_and_port_status_mapping():
    sources = submodule("sources")
    payload = fixture_json("cbp_waittimes.json")
    payload[0]["border"] = "Something Else"
    payload[0]["port_status"] = "Open"
    crossing = sources.parse_cbp(json.dumps(payload))[0]
    assert crossing["border"] == "something-else"
    assert crossing["port_status"] == "open"


def test_cbp_invalid_payloads_raise_source_error():
    sources = submodule("sources")
    with pytest.raises(sources.SourceError, match="not valid JSON"):
        sources.parse_cbp(b"{not json")
    with pytest.raises(sources.SourceError, match="JSON array"):
        sources.parse_cbp('{"port_name": "X"}')
    assert sources.parse_cbp("[]") == []
    # Non-object rows and rows without any name are skipped, not fatal.
    assert sources.parse_cbp('[1, "x", {"port_name": "", "crossing_name": ""}]') == []


def test_cbp_unknown_lane_key_is_ignored():
    sources = submodule("sources")
    payload = fixture_json("cbp_waittimes.json")
    payload[0]["passenger_vehicle_lanes"]["mystery_lanes"] = {
        "update_time": "", "operational_status": "no delay", "delay_minutes": "0", "lanes_open": "1",
    }
    lanes = sources.parse_cbp(json.dumps(payload))[0]["lanes"]
    assert all(lane["lane"] in sources.LANE_ORDER for lane in lanes)
    assert len(lanes) == 7  # 3 passenger + 2 commercial + 2 pedestrian


# ── CBSA: Canada inbound ──────────────────────────────────────────────────────


def test_cbsa_fixture_lands_all_offices_despite_bom_and_doubled_columns():
    sources = submodule("sources")
    raw = cbsa_body()
    assert raw.startswith(b"\xef\xbb\xbf")
    crossings = sources.parse_cbsa(raw)
    assert len(crossings) == 10
    assert all(c["source"] == "cbsa" and c["direction"] == "into-canada" for c in crossings)
    assert all(c["border"] == "canada" for c in crossings)
    assert {c["id"] for c in crossings} >= {
        "cbsa:peace-bridge",
        "cbsa:ambassador-bridge",
        "cbsa:st-stephen-3rd-bridge",
    }


def test_cbsa_first_row_fields():
    sources = submodule("sources")
    first = sources.parse_cbsa(cbsa_body())[0]
    assert first["id"] == "cbsa:peace-bridge"
    assert first["port"] == "Peace Bridge"
    assert first["name"] == "Peace Bridge"
    assert first["location"] == "Fort Erie, ON/Buffalo, NY"
    assert first["hours"] is None
    assert first["port_status"] is None
    assert first["updated_local"] == "2027-01-01T17:20:00"
    assert first["updated_utc"] == "2027-01-01T22:20:00Z"
    assert first["updated_text"] == "2027-01-01 17:20:00 EST"
    assert [(l["vehicle"], l["lane"], l["status"], l["delay_minutes"]) for l in first["lanes"]] == [
        ("passenger", "standard", "delay", 6),
        ("commercial", "standard", "delay", 2),
    ]


def test_cbsa_delay_string_variants():
    sources = submodule("sources")
    by_port = {c["port"]: c for c in sources.parse_cbsa(cbsa_body())}

    def lane(port: str, vehicle: str) -> dict:
        return next(l for l in by_port[port]["lanes"] if l["vehicle"] == vehicle)

    assert lane("Pacific Highway", "passenger")["delay_minutes"] == 70
    assert lane("Pacific Highway", "passenger")["delay_text"] == "1 hour 10 minutes"
    assert lane("Rainbow Bridge", "commercial")["status"] == "not_applicable"
    assert lane("Rainbow Bridge", "commercial")["raw_status"] == "Not Applicable"
    assert lane("St. Stephen", "passenger")["status"] == "no_data"
    assert lane("St. Stephen", "passenger")["raw_status"] == "--"
    assert lane("St. Stephen", "commercial")["status"] == "not_applicable"
    assert lane("Coutts", "passenger")["status"] == "no_delay"
    assert lane("Coutts", "passenger")["delay_minutes"] == 0
    assert lane("Ambassador Bridge", "passenger")["delay_minutes"] == 120
    assert lane("Ambassador Bridge", "passenger")["delay_text"] == "2 hours"
    assert lane("St-Armand/Philipsburg", "commercial")["delay_minutes"] == 60
    assert lane("St-Armand/Philipsburg", "commercial")["delay_text"] == "1 hour"
    assert lane("Lacolle: Route 223", "passenger")["delay_minutes"] == 1
    assert lane("Lacolle: Route 223", "passenger")["delay_text"] == "1 minute"
    assert lane("St. Stephen 3rd Bridge", "passenger")["delay_minutes"] == 9
    assert lane("St. Stephen 3rd Bridge", "commercial")["delay_minutes"] == 0


def test_cbsa_timestamps_use_published_zone():
    sources = submodule("sources")
    by_port = {c["port"]: c for c in sources.parse_cbsa(cbsa_body())}
    # 15:20 PDT == 22:20Z
    assert by_port["Pacific Highway"]["updated_local"] == "2027-01-01T15:20:00"
    assert by_port["Pacific Highway"]["updated_utc"] == "2027-01-01T22:20:00Z"
    # 15:15 MDT == 21:15Z
    assert by_port["Coutts"]["updated_utc"] == "2027-01-01T21:15:00Z"
    # 17:49 AST == 21:49Z
    assert by_port["St. Stephen"]["updated_utc"] == "2027-01-01T21:49:00Z"


def test_cbsa_timestamp_without_zone_is_not_converted():
    sources = submodule("sources")
    local, utc, text = sources._parse_cbsa_updated("2027-01-01 17:49")
    assert local == "2027-01-01T17:49:00"
    assert utc is None
    assert text == "2027-01-01 17:49:00 local time"


def test_cbsa_unparseable_timestamp_keeps_raw_text():
    sources = submodule("sources")
    local, utc, text = sources._parse_cbsa_updated("not a date")
    assert (local, utc, text) == (None, None, "not a date")
    assert sources._parse_cbsa_updated("") == (None, None, None)


def test_cbsa_bad_header_raises():
    sources = submodule("sources")
    bad = "Customs Office;; Location;; Last updated;;\nA;; B;; C;;\n"
    with pytest.raises(sources.SourceError, match="unexpected CSV header"):
        sources.parse_cbsa(bad)
    with pytest.raises(sources.SourceError, match="empty CSV"):
        sources.parse_cbsa("\ufeff")


def test_cbsa_columns_located_by_label_not_by_position():
    # Reordered columns still parse: the parser maps header labels to indexes.
    sources = submodule("sources")
    text = (
        "\ufeffTravellers Flow - Canada bound;; Customs Office;; Commercial Flow - Canada bound;; "
        "Location;; Last updated;;;;\n"
        "8 minutes;; St. Elsewhere;; 1 hour 10 minutes;; Nowhere, ON/Somewhere, NY;; "
        "2027-01-01 17:00 AST;;;;\n"
    )
    crossing = sources.parse_cbsa(text)[0]
    assert crossing["port"] == "St. Elsewhere"
    assert crossing["location"] == "Nowhere, ON/Somewhere, NY"
    assert crossing["lanes"][0]["delay_minutes"] == 8
    assert crossing["lanes"][1]["delay_minutes"] == 70
    assert crossing["updated_utc"] == "2027-01-01T21:00:00Z"


# ── helpers ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("No Delay", ("no_delay", 0)),
        ("No delay", ("no_delay", 0)),
        ("no delays", ("no_delay", 0)),
        ("5 minutes", ("delay", 5)),
        ("1 minute", ("delay", 1)),
        ("45 minutes", ("delay", 45)),
        ("1 hour 10 minutes", ("delay", 70)),
        ("1 hour, 10 minutes", ("delay", 70)),
        ("2 hours", ("delay", 120)),
        ("1 hour", ("delay", 60)),
        ("0 minutes", ("no_delay", 0)),
        ("Not Applicable", ("not_applicable", None)),
        ("N/A", ("not_applicable", None)),
        ("--", ("no_data", None)),
        ("", ("no_data", None)),
        ("   ", ("no_data", None)),
        ("something odd", ("no_data", None)),
    ],
)
def test_parse_delay_text(raw, expected):
    sources = submodule("sources")
    assert sources.parse_delay_text(raw) == expected


@pytest.mark.parametrize(
    ("minutes", "text"),
    [
        (None, "No data"),
        (0, "No delay"),
        (1, "1 minute"),
        (45, "45 minutes"),
        (60, "1 hour"),
        (70, "1 hour 10 minutes"),
        (120, "2 hours"),
        (121, "2 hours 1 minute"),
    ],
)
def test_format_delay(minutes, text):
    sources = submodule("sources")
    assert sources.format_delay(minutes) == text


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("St. Stephen", "st stephen"),
        ("Saint-Bernard-de-Lacolle", "St-Bernard-de-Lacolle"),
        ("B&M Bridge", "B and M Bridge"),
        ("  Peace   Bridge ", "peace bridge"),
        ("St-Armand/Philipsburg", "st armand philipsburg"),
    ],
)
def test_normalize_name_equivalences(left, right):
    sources = submodule("sources")
    assert sources.normalize_name(left) == sources.normalize_name(right)


def test_slugify_and_crossing_name():
    sources = submodule("sources")
    assert sources.slugify("St. Stephen") == "st-stephen"
    assert sources.slugify("B&M Bridge") == "b-and-m-bridge"
    assert sources.crossing_name("Buffalo/Niagara Falls", "Peace Bridge") == (
        "Buffalo/Niagara Falls — Peace Bridge"
    )
    assert sources.crossing_name("Champlain", "") == "Champlain"
    assert sources.crossing_name("", "") == ""
    assert sources.crossing_name("Detroit", "Detroit") == "Detroit"


def test_find_zone_recognises_published_abbreviations():
    sources = submodule("sources")
    assert sources.find_zone("At 5:00 pm EST") == "EST"
    assert sources.find_zone("2027-01-01 15:20 PDT") == "PDT"
    assert sources.find_zone("2027-01-01 17:49 AST") == "AST"
    assert sources.find_zone("2027-01-01 17:26:56") is None
    assert sources.find_zone("") is None


def test_copies_are_independent():
    # parse_cbp must not mutate its input payload.
    sources = submodule("sources")
    payload = fixture_json("cbp_waittimes.json")
    snapshot = copy.deepcopy(payload)
    sources.parse_cbp(json.dumps(payload))
    assert payload == snapshot
