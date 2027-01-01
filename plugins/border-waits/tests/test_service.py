"""Service-level tests: cache behaviour, name matching, waits and summaries (offline)."""

from __future__ import annotations

import pytest

from conftest import cbp_body, cbsa_body, make_services, submodule


def _service(services, clock=None):
    service_mod = submodule("service")
    return service_mod.BorderService(services, clock=clock)


def _error_reason(exc_info) -> str:
    return getattr(exc_info.value, "reason", "")


# ── crossing listings ─────────────────────────────────────────────────────────


def test_crossings_lists_both_directions(service):
    svc, fake, _clock, _services = service()
    result = svc.crossings()
    assert result["total"] == 23
    assert result["count"] == 23
    assert set(result["sources"]) == {"into-us", "into-canada"}
    assert result["sources"]["into-us"]["source"] == "cbp"
    assert result["sources"]["into-canada"]["source"] == "cbsa"
    assert len({row["id"] for row in result["crossings"]}) == 23
    assert len(fake.requests) == 2


def test_crossings_row_shape(service):
    svc, _fake, _clock, _services = service()
    rows = {row["name"]: row for row in svc.crossings(direction="into-us")["crossings"]}
    peace = rows["Buffalo/Niagara Falls — Peace Bridge"]
    assert peace == {
        "id": "cbp:090101",
        "direction": "into-us",
        "source": "cbp",
        "border": "canada",
        "port": "Buffalo/Niagara Falls",
        "crossing": "Peace Bridge",
        "name": "Buffalo/Niagara Falls — Peace Bridge",
        "location": None,
        "hours": "24 hrs/day",
        "port_status": "open",
        "vehicles": ["passenger", "commercial", "pedestrian"],
        "updated_text": "2027-01-01 17:26:56 EST",
        "updated_utc": "2027-01-01T22:26:56Z",
    }


def test_crossings_direction_and_border_filters(service):
    svc, _fake, _clock, _services = service()
    assert svc.crossings(direction="into-us")["total"] == 13
    assert svc.crossings(direction="into-canada")["total"] == 10
    mexico = svc.crossings(direction="into-us", border="mexico")
    assert mexico["total"] == 2
    assert {row["name"] for row in mexico["crossings"]} == {"Andrade", "B&M Bridge"}
    empty = svc.crossings(direction="into-canada", border="mexico")
    assert empty["total"] == 0 and empty["count"] == 0 and empty["crossings"] == []


def test_crossings_query_ranks_matches(service):
    svc, _fake, _clock, _services = service()
    result = svc.crossings(direction="into-us", query="niagara")
    assert result["total"] == 2
    assert {row["crossing"] for row in result["crossings"]} == {"Peace Bridge", "Rainbow Bridge"}


def test_crossings_query_unknown_returns_empty_list(service):
    svc, _fake, _clock, _services = service()
    result = svc.crossings(query="Timbuktu")
    assert result["total"] == 0 and result["count"] == 0


def test_crossings_limit_keeps_total(service):
    svc, _fake, _clock, _services = service()
    result = svc.crossings(limit=5)
    assert result["count"] == 5
    assert result["total"] == 23


def test_crossings_canada_rows_have_no_location_and_null_status(service):
    svc, _fake, _clock, _services = service()
    result = svc.crossings(direction="into-canada", query="peace bridge")
    assert result["count"] == 1
    row = result["crossings"][0]
    assert row["source"] == "cbsa"
    assert row["location"] == "Fort Erie, ON/Buffalo, NY"
    assert row["hours"] is None
    assert row["port_status"] is None
    assert row["vehicles"] == ["passenger", "commercial"]
    assert row["updated_utc"] == "2027-01-01T22:20:00Z"


def test_crossings_invalid_arguments(service):
    svc, _fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.crossings(direction="sideways")
    assert _error_reason(info) == "invalid_arguments"
    with pytest.raises(Exception) as info:
        svc.crossings(border="mars")
    assert _error_reason(info) == "invalid_arguments"


# ── cache behaviour ───────────────────────────────────────────────────────────


def test_fresh_cache_avoids_second_fetch(service):
    svc, fake, clock, _services = service()
    first = svc.waits("into-us", "Peace Bridge")
    assert len(fake.requests) == 1
    clock.advance(7)
    second = svc.waits("into-us", "Peace Bridge")
    assert len(fake.requests) == 1
    assert first["fetched_at"] == "2027-01-01T22:30:00Z"
    assert second["cache_age_seconds"] == 7
    assert second["stale"] is False


def test_cache_ttl_zero_always_fetches(service):
    svc, fake, _clock, _services = service(settings={"cache_ttl_seconds": 0})
    svc.waits("into-us", "Peace Bridge")
    svc.waits("into-us", "Peace Bridge")
    assert len(fake.requests) == 2


def test_refresh_bypasses_cache(service):
    svc, fake, clock, _services = service()
    svc.waits("into-us", "Peace Bridge")
    clock.advance(5)
    refreshed = svc.waits("into-us", "Peace Bridge", refresh=True)
    assert len(fake.requests) == 2
    assert refreshed["fetched_at"] == "2027-01-01T22:30:05Z"
    assert refreshed["cache_age_seconds"] == 0


def test_expired_cache_refetches(service):
    svc, fake, clock, _services = service()
    svc.waits("into-us", "Peace Bridge")
    clock.advance(121)
    svc.waits("into-us", "Peace Bridge")
    assert len(fake.requests) == 2


def test_stale_cache_served_when_refresh_fails(tmp_path):
    state = {"cbp": (200, cbp_body())}
    routes = [
        ("bwt.cbp.gov", lambda _url: state["cbp"]),
        ("cbsa-asfc.gc.ca", (200, cbsa_body())),
    ]
    services, fake = make_services(tmp_path, routes=routes)
    from conftest import FakeClock

    tick = FakeClock()
    svc = _service(services, clock=tick)
    fresh = svc.waits("into-us", "Peace Bridge")
    assert fresh["stale"] is False
    assert "cache_error" not in fresh

    # Expire the cache, then make the feed fail with HTTP 503.
    tick.advance(121)
    state["cbp"] = (503, b"upstream unavailable")
    stale = svc.waits("into-us", "Peace Bridge")
    assert stale["stale"] is True
    assert "503" in stale["cache_error"]
    assert stale["delay_minutes"] == 4
    assert stale["fetched_at"] == "2027-01-01T22:30:00Z"
    assert len(fake.requests) == 3  # 1 initial + 2 attempts on the failed refresh


def test_stale_cache_served_when_feed_body_is_unparseable(tmp_path):
    state = {"cbp": (200, cbp_body())}
    routes = [
        ("bwt.cbp.gov", lambda _url: state["cbp"]),
        ("cbsa-asfc.gc.ca", (200, cbsa_body())),
    ]
    services, fake = make_services(tmp_path, routes=routes)
    from conftest import FakeClock

    tick = FakeClock()
    svc = _service(services, clock=tick)
    listing = svc.crossings(direction="into-us")
    assert listing["sources"]["into-us"]["stale"] is False

    tick.advance(121)
    state["cbp"] = (200, b"<html>not json</html>")
    listing = svc.crossings(direction="into-us")
    meta = listing["sources"]["into-us"]
    assert meta["stale"] is True
    assert "not valid JSON" in meta["error"]
    assert listing["total"] == 13
    assert len(fake.requests) == 2  # 1 initial + 1 unparseable refresh


def test_fetch_failure_without_cache_raises_service_error(service):
    svc, fake, _clock, _services = service(routes=[("bwt.cbp.gov", (503, b"down"))])
    with pytest.raises(Exception) as info:
        svc.waits("into-us", "Peace Bridge")
    assert _error_reason(info) == "fetch_failed"
    assert "cbp" in str(info.value)
    assert "503" in str(info.value)
    assert "bwt.cbp.gov" not in str(info.value)
    assert len(fake.requests) == 2  # one attempt plus one retry


def test_parse_failure_without_cache_raises_service_error(service):
    svc, _fake, _clock, _services = service(routes=[("bwt.cbp.gov", (200, b"not json"))])
    with pytest.raises(Exception) as info:
        svc.crossings(direction="into-us")
    assert _error_reason(info) == "fetch_failed"
    assert "not valid JSON" in str(info.value)


def test_cache_is_not_written_when_ttl_zero(tmp_path):
    services, _fake = make_services(tmp_path, settings={"cache_ttl_seconds": 0})
    from conftest import FakeClock

    svc = _service(services, clock=FakeClock())
    svc.crossings(direction="into-us")
    assert services.state.get("feed.cache.cbp") is None


# ── waits: into-us (CBP) ──────────────────────────────────────────────────────


def test_waits_into_us_peace_bridge(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-us", "Peace Bridge")
    assert result["direction"] == "into-us"
    assert result["source"] == "cbp"
    assert result["source_label"] == "US CBP Border Wait Times"
    assert result["id"] == "cbp:090101"
    assert result["name"] == "Buffalo/Niagara Falls — Peace Bridge"
    assert result["port"] == "Buffalo/Niagara Falls"
    assert result["crossing"] == "Peace Bridge"
    assert result["border"] == "canada"
    assert result["location"] is None
    assert result["vehicle"] == "passenger"
    assert result["lane"] == "standard"
    assert result["status"] == "no_delay"
    assert result["raw_status"] == "no delay"
    assert result["delay_minutes"] == 4
    assert result["delay_text"] == "4 minutes"
    assert result["lanes_open"] == 6
    assert result["maximum_lanes"] == 8
    assert result["update_time"] == "At 4:00 pm EST"
    assert result["port_status"] == "open"
    assert result["hours"] == "24 hrs/day"
    assert result["updated_local"] == "2027-01-01T17:26:56"
    assert result["updated_utc"] == "2027-01-01T22:26:56Z"
    assert result["updated_text"] == "2027-01-01 17:26:56 EST"
    assert result["stale"] is False
    assert len(result["lanes"]) == 3
    assert {lane["lane"] for lane in result["lanes"]} == {"standard", "nexus", "ready"}
    assert "cache_error" not in result


def test_waits_lane_all_mirrors_standard_and_lists_every_lane(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-us", "Blaine Pacific Highway", lane="all")
    assert result["lane"] == "all"
    assert result["delay_minutes"] == 70
    assert [lane["lane"] for lane in result["lanes"]] == ["standard", "nexus", "ready"]
    assert [lane["delay_minutes"] for lane in result["lanes"]] == [70, 0, None]
    assert [lane["status"] for lane in result["lanes"]] == ["delay", "no_delay", "not_applicable"]


def test_waits_nexus_lane(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-us", "Blaine Pacific Highway", lane="nexus")
    assert result["status"] == "no_delay"
    assert result["delay_minutes"] == 0
    assert result["delay_text"] == "No delay"
    assert result["lanes_open"] == 2
    assert result["maximum_lanes"] == 10


def test_waits_ready_lane_not_applicable(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-us", "Blaine Pacific Highway", lane="ready")
    assert result["status"] == "not_applicable"
    assert result["raw_status"] == "N/A"
    assert result["delay_minutes"] is None
    assert result["delay_text"] == "Not applicable"


def test_waits_commercial_fast_lane(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-us", "Alexandria Bay", vehicle="commercial", lane="fast")
    assert result["vehicle"] == "commercial"
    assert result["lane"] == "fast"
    assert result["status"] == "not_applicable"  # fixture: FAST_lanes N/A at Alexandria Bay
    result = svc.waits("into-us", "Peace Bridge", vehicle="commercial", lane="fast")
    assert result["status"] == "no_delay"
    assert result["delay_minutes"] == 0
    assert result["lanes_open"] == 1
    assert result["maximum_lanes"] == 4


def test_waits_closed_lane(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-us", "Windsor Tunnel", vehicle="commercial")
    assert result["status"] == "closed"
    assert result["raw_status"] == "Lanes Closed"
    assert result["delay_minutes"] is None
    assert result["delay_text"] == "Lanes closed"


def test_waits_pedestrian_lane(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-us", "Andrade", vehicle="pedestrian", lane="all")
    assert result["vehicle"] == "pedestrian"
    assert result["delay_minutes"] == 0
    assert [lane["lane"] for lane in result["lanes"]] == ["standard", "ready"]
    assert result["location"] is None


def test_waits_no_data_port(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-us", "Blaine Point Roberts")
    assert result["status"] == "no_data"
    assert result["raw_status"] == "Update Pending"
    assert result["delay_minutes"] is None
    assert result["delay_text"] == "Update pending"
    assert result["lanes_open"] is None


# ── waits: matching ───────────────────────────────────────────────────────────


def test_waits_ambiguous_shared_port_name(service):
    svc, _fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.waits("into-us", "Blaine")
    message = str(info.value)
    assert _error_reason(info) == "ambiguous"
    for name in ("Blaine — Pacific Highway", "Blaine — Peace Arch", "Blaine — Point Roberts"):
        assert name in message


def test_waits_port_plus_crossing_disambiguates(service):
    svc, _fake, _clock, _services = service()
    assert svc.waits("into-us", "Blaine Pacific")["name"] == "Blaine — Pacific Highway"
    assert svc.waits("into-us", "Blaine Peace")["name"] == "Blaine — Peace Arch"


def test_waits_compact_name_matches(service):
    svc, _fake, _clock, _services = service()
    # No space between "Peace" and "Bridge" still resolves through the compact comparison.
    assert svc.waits("into-us", "Peacebridge")["name"] == "Buffalo/Niagara Falls — Peace Bridge"
    # "Gordie Howe" is a prefix of the full crossing name.
    assert svc.waits("into-us", "Gordie Howe")["name"] == "Detroit — Gordie Howe International Bridge"


def test_waits_exact_office_beats_longer_office(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-canada", "St. Stephen")
    assert result["name"] == "St. Stephen"
    assert result["source"] == "cbsa"
    # The longer office wins only when named.
    result = svc.waits("into-canada", "St. Stephen 3rd Bridge")
    assert result["name"] == "St. Stephen 3rd Bridge"
    assert result["delay_minutes"] == 9


def test_waits_saint_spelling_matches_cbsa_office(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-canada", "Saint-Bernard-de-Lacolle")
    assert result["name"] == "St-Bernard-de-Lacolle"
    assert result["delay_minutes"] == 45
    assert result["delay_text"] == "45 minutes"


def test_waits_location_city_matching(service):
    svc, _fake, _clock, _services = service()
    # "Blaine" is not in the CBSA office name; it matches Pacific Highway's location part.
    result = svc.waits("into-canada", "Blaine")
    assert result["name"] == "Pacific Highway"
    assert result["location"] == "Surrey, BC/Blaine, WA"
    # A city plus the crossing name resolves through the office name.
    result = svc.waits("into-canada", "Pacific Highway Surrey")
    assert result["name"] == "Pacific Highway"


def test_waits_unknown_crossing_suggests_known_names(service):
    svc, _fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.waits("into-us", "Timbuktu")
    assert _error_reason(info) == "not_found"
    assert "Use border_crossings with a query" in str(info.value)
    assert "Alexandria Bay — Thousand Islands Bridge" in str(info.value)


def test_waits_no_lane_available(service):
    svc, _fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.waits("into-us", "Norton", lane="nexus")
    assert _error_reason(info) == "no_lane"
    assert "available lanes: standard" in str(info.value)


# ── waits: direction / vehicle / lane validation ──────────────────────────────


def test_waits_into_canada_peace_bridge(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-canada", "Peace Bridge")
    assert result["direction"] == "into-canada"
    assert result["source"] == "cbsa"
    assert result["source_label"] == "CBSA Border Wait Times"
    assert result["id"] == "cbsa:peace-bridge"
    assert result["name"] == "Peace Bridge"
    assert result["location"] == "Fort Erie, ON/Buffalo, NY"
    assert result["status"] == "delay"
    assert result["delay_minutes"] == 6
    assert result["delay_text"] == "6 minutes"
    assert result["lanes_open"] is None
    assert result["maximum_lanes"] is None
    assert result["update_time"] is None
    assert result["port_status"] is None
    assert result["hours"] is None
    assert result["updated_local"] == "2027-01-01T17:20:00"
    assert result["updated_utc"] == "2027-01-01T22:20:00Z"
    assert result["lanes"] == [
        {
            "lane": "standard",
            "status": "delay",
            "delay_minutes": 6,
            "delay_text": "6 minutes",
            "lanes_open": None,
            "maximum_lanes": None,
            "update_time": None,
        }
    ]


def test_waits_into_canada_commercial(service):
    svc, _fake, _clock, _services = service()
    result = svc.waits("into-canada", "Ambassador Bridge", vehicle="commercial")
    assert result["delay_minutes"] == 0
    assert result["status"] == "no_delay"
    assert result["delay_text"] == "No delay"


def test_waits_into_canada_rejects_pedestrian(service):
    svc, _fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.waits("into-canada", "Peace Bridge", vehicle="pedestrian")
    assert _error_reason(info) == "unsupported_vehicle"
    assert "no pedestrian lanes" in str(info.value)


def test_waits_into_canada_rejects_lane_breakdown(service):
    svc, _fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.waits("into-canada", "Peace Bridge", lane="nexus")
    assert _error_reason(info) == "unsupported_lane"
    assert "no NEXUS/FAST/ready" in str(info.value)


def test_waits_rejects_both_directions_and_blank_names(service):
    svc, _fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.waits("both", "Peace Bridge")
    assert _error_reason(info) == "invalid_arguments"
    with pytest.raises(Exception) as info:
        svc.waits("into-us", "   ")
    assert _error_reason(info) == "invalid_arguments"
    with pytest.raises(Exception) as info:
        svc.waits("into-us", "Peace Bridge", vehicle="bicycle")
    assert _error_reason(info) == "invalid_arguments"
    with pytest.raises(Exception) as info:
        svc.waits("into-us", "Peace Bridge", lane="express")
    assert _error_reason(info) == "invalid_arguments"


# ── summary ───────────────────────────────────────────────────────────────────


def test_summary_into_us_canada_border(service):
    svc, _fake, _clock, _services = service()
    result = svc.summary(direction="into-us", border="canada")
    assert result["vehicle"] == "passenger"
    assert result["lane"] == "standard"
    assert result["thresholds"] == {"minor": 15, "moderate": 30, "major": 60}
    assert result["generated_at"] == "2027-01-01T22:30:00Z"
    section = result["directions"]["into-us"]
    assert section["source"] == "cbp"
    assert section["crossings"] == 11
    assert section["with_lane"] == 11
    assert section["reporting"] == 9
    assert section["no_delay"] == 4
    assert section["delayed"] == 5
    assert section["closed"] == 1
    assert section["not_applicable"] == 0
    assert section["no_data"] == 1
    assert section["bands"] == {"no_delay": 3, "minor": 3, "moderate": 1, "major": 0, "severe": 2}
    assert section["average_delay_minutes"] == 21.6
    assert section["max_delay_minutes"] == 80
    assert section["stale"] is False
    assert section["updated_utc"] == "2027-01-01T22:26:56Z"
    assert [row["name"] for row in section["worst"]] == [
        "Blaine — Peace Arch",
        "Blaine — Pacific Highway",
        "Buffalo/Niagara Falls — Rainbow Bridge",
        "Detroit — Gordie Howe International Bridge",
        "Detroit — Windsor Tunnel",
    ]
    assert [row["delay_minutes"] for row in section["worst"]] == [80, 70, 20, 10, 10]
    assert "by_border" not in section
    assert set(result["directions"]) == {"into-us"}


def test_summary_into_us_all_borders_with_by_border(service):
    svc, _fake, _clock, _services = service()
    section = svc.summary(direction="into-us")["directions"]["into-us"]
    assert section["crossings"] == 13
    assert section["reporting"] == 11
    assert section["no_delay"] == 5
    assert section["delayed"] == 6
    assert section["average_delay_minutes"] == 20.4
    assert section["max_delay_minutes"] == 80
    assert section["by_border"]["canada"] == {
        "crossings": 11,
        "with_lane": 11,
        "reporting": 9,
        "average_delay_minutes": 21.6,
        "max_delay_minutes": 80,
    }
    assert section["by_border"]["mexico"] == {
        "crossings": 2,
        "with_lane": 2,
        "reporting": 2,
        "average_delay_minutes": 15.0,
        "max_delay_minutes": 30,
    }


def test_summary_into_canada_passenger(service):
    svc, _fake, _clock, _services = service()
    result = svc.summary(direction="into-canada")
    section = result["directions"]["into-canada"]
    assert section["source"] == "cbsa"
    assert section["crossings"] == 10
    assert section["with_lane"] == 10
    assert section["reporting"] == 9
    assert section["no_delay"] == 2
    assert section["delayed"] == 7
    assert section["closed"] == 0
    assert section["not_applicable"] == 0
    assert section["no_data"] == 1
    assert section["bands"] == {"no_delay": 2, "minor": 4, "moderate": 0, "major": 1, "severe": 2}
    assert section["average_delay_minutes"] == 28.7
    assert section["max_delay_minutes"] == 120
    assert [row["name"] for row in section["worst"]] == [
        "Ambassador Bridge",
        "Pacific Highway",
        "St-Bernard-de-Lacolle",
        "St. Stephen 3rd Bridge",
        "Rainbow Bridge",
    ]
    assert section["updated_utc"] == "2027-01-01T22:20:00Z"


def test_summary_into_canada_commercial(service):
    svc, _fake, _clock, _services = service()
    section = svc.summary(direction="into-canada", vehicle="commercial")["directions"]["into-canada"]
    assert section["crossings"] == 10
    assert section["reporting"] == 8
    assert section["no_delay"] == 5
    assert section["delayed"] == 3
    assert section["not_applicable"] == 2
    assert section["no_data"] == 0
    assert section["bands"] == {"no_delay": 5, "minor": 2, "moderate": 0, "major": 0, "severe": 1}
    assert section["average_delay_minutes"] == 9.0
    assert section["max_delay_minutes"] == 60


def test_summary_top_limits_worst_list(service):
    svc, _fake, _clock, _services = service()
    section = svc.summary(direction="into-us", border="canada", top=2)["directions"]["into-us"]
    assert len(section["worst"]) == 2
    assert [row["delay_minutes"] for row in section["worst"]] == [80, 70]


def test_summary_both_directions(service):
    svc, _fake, _clock, _services = service()
    result = svc.summary()
    assert set(result["directions"]) == {"into-us", "into-canada"}
    assert result["directions"]["into-canada"]["crossings"] == 10


def test_summary_rejects_cbsa_unsupported_combinations(service):
    svc, _fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.summary(direction="into-canada", vehicle="pedestrian")
    assert _error_reason(info) == "unsupported_vehicle"
    with pytest.raises(Exception) as info:
        svc.summary(direction="both", vehicle="pedestrian")
    assert _error_reason(info) == "unsupported_vehicle"
    with pytest.raises(Exception) as info:
        svc.summary(direction="into-canada", lane="nexus")
    assert _error_reason(info) == "unsupported_lane"
    with pytest.raises(Exception) as info:
        svc.summary(direction="into-us", lane="all")
    assert _error_reason(info) == "invalid_arguments"


def test_summary_into_us_pedestrian_lane(service):
    svc, _fake, _clock, _services = service()
    section = svc.summary(direction="into-us", vehicle="pedestrian")["directions"]["into-us"]
    # Only Andrade publishes a pedestrian reading (no delay); every other port is N/A.
    assert section["with_lane"] == 13
    assert section["reporting"] == 1
    assert section["no_delay"] == 1
    assert section["closed"] == 2
    assert section["not_applicable"] == 9
    assert section["no_data"] == 1
    assert section["average_delay_minutes"] == 0.0
    assert section["max_delay_minutes"] == 0


# ── score helper (direct) ─────────────────────────────────────────────────────


def test_score_crossing_orders_stronger_matches_higher(service):
    service_mod = submodule("service")
    peace = {
        "port": "Buffalo/Niagara Falls",
        "crossing": "Peace Bridge",
        "location": "",
    }
    assert service_mod.score_crossing("Peace Bridge", peace) == 100
    assert service_mod.score_crossing("peacebridge", peace) == 94
    assert service_mod.score_crossing("Buffalo", peace) == 84
    assert service_mod.score_crossing("Peace", peace) == 90
    assert service_mod.score_crossing("Peace Bridge", peace) > service_mod.score_crossing("Buffalo", peace)
    assert service_mod.score_crossing("Timbuktu", peace) == 0
    assert service_mod.score_crossing("", peace) == 0
