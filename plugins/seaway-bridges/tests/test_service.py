"""Service-level tests: cache behaviour, aggregation, closures and lookup (offline)."""

from __future__ import annotations

import pytest

from conftest import CLOCK, default_routes, group_html, make_services, submodule

GROUP_ORDER = (
    "st-catharines-thorold",
    "port-colborne",
    "salaberry-beauharnois-suroit",
    "montreal-south-shore",
    "kahnawake",
)


def _service(services, clock=None):
    service_mod = submodule("service")
    return service_mod.SeawayService(services, clock=clock)


def _error_reason(exc_info) -> str:
    return getattr(exc_info.value, "reason", "")


def _routes_without(group_key: str, replacement):
    return [
        route if group_key not in route[0] else (route[0], replacement)
        for route in default_routes()
    ]


# ── status aggregation ────────────────────────────────────────────────────────


def test_status_all_groups(service):
    svc, fake, _clock, _services = service()
    result = svc.status()
    assert result["generated_at"] == "2027-01-01T22:30:00Z"
    assert result["group"] == "all"
    assert result["complete"] is True
    assert result["bridge_count"] == 15
    assert result["closure_count"] == 1
    assert result["counts"] == {
        "available": 10, "raising_soon": 2, "unavailable": 3, "unknown": 0,
    }
    assert list(result["groups"]) == list(GROUP_ORDER)
    assert len(fake.requests) == 5
    assert "errors" not in result
    assert len(result["bridges"]) == 15
    assert len({bridge["id"] for bridge in result["bridges"]}) == 15
    assert result["closures"][0]["closure_id"] == "16903"

    for gid, meta in result["groups"].items():
        assert meta["group"] == gid
        assert meta["ok"] is True
        assert meta["cached"] is False
        assert meta["stale"] is False
        assert meta["cache_age_seconds"] == 0
        assert meta["fetched_at"] == "2027-01-01T22:30:00Z"
        assert meta["url"].startswith("https://seaway-greatlakes.com/bridgestatus/")
        assert meta["bridge_count"] == len([b for b in result["bridges"] if b["group"] == gid])
    assert result["groups"]["st-catharines-thorold"]["bridge_count"] == 5
    assert result["groups"]["st-catharines-thorold"]["closure_count"] == 1
    assert result["groups"]["port-colborne"]["closure_count"] == 0
    assert result["groups"]["kahnawake"]["bridge_count"] == 2


def test_status_single_group_and_short_alias(service):
    svc, fake, _clock, _services = service()
    one = svc.status(group="port-colborne")
    assert one["group"] == "port-colborne"
    assert one["complete"] is True
    assert one["bridge_count"] == 3
    assert one["closure_count"] == 0
    assert one["counts"] == {
        "available": 2, "raising_soon": 0, "unavailable": 1, "unknown": 0,
    }
    assert list(one["groups"]) == ["port-colborne"]
    assert {bridge["group"] for bridge in one["bridges"]} == {"port-colborne"}
    assert len(fake.requests) == 1

    alias = svc.status(group="sct")
    assert alias["group"] == "st-catharines-thorold"
    assert alias["bridge_count"] == 5
    assert alias["closure_count"] == 1
    assert len(fake.requests) == 2


def test_status_invalid_group_raises_invalid_arguments(service):
    svc, fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.status(group="Atlantis")
    assert _error_reason(info) == "invalid_arguments"
    assert "st-catharines-thorold" in str(info.value)
    assert fake.requests == []


# ── cache behaviour ───────────────────────────────────────────────────────────


def test_fresh_cache_avoids_second_fetch_within_default_45s(service):
    svc, fake, clock, services = service()
    first = svc.status(group="port-colborne")
    assert first["groups"]["port-colborne"]["cached"] is False
    assert len(fake.requests) == 1

    clock.advance(44)
    second = svc.status(group="port-colborne")
    assert len(fake.requests) == 1
    meta = second["groups"]["port-colborne"]
    assert meta["cached"] is True
    assert meta["stale"] is False
    assert meta["cache_age_seconds"] == 44
    assert meta["fetched_at"] == "2027-01-01T22:30:00Z"
    assert services.state.get("page.cache.port-colborne")["fetched_at"] == CLOCK

    clock.advance(2)  # age 46 > default TTL 45
    third = svc.status(group="port-colborne")
    assert len(fake.requests) == 2
    meta = third["groups"]["port-colborne"]
    assert meta["cached"] is False
    assert meta["cache_age_seconds"] == 0
    assert meta["fetched_at"] == "2027-01-01T22:30:46Z"


def test_cache_ttl_setting_is_honoured(service):
    svc, fake, clock, _services = service(settings={"cache_ttl_seconds": 30})
    svc.status(group="kahnawake")
    clock.advance(29)
    svc.status(group="kahnawake")
    assert len(fake.requests) == 1
    clock.advance(2)
    svc.status(group="kahnawake")
    assert len(fake.requests) == 2


def test_cache_ttl_zero_always_fetches_and_does_not_write(service):
    svc, fake, _clock, services = service(settings={"cache_ttl_seconds": 0})
    svc.status(group="kahnawake")
    svc.status(group="kahnawake")
    assert len(fake.requests) == 2
    assert services.state.get("page.cache.kahnawake") is None


def test_refresh_bypasses_cache(service):
    svc, fake, clock, _services = service()
    svc.status(group="kahnawake")
    clock.advance(5)
    refreshed = svc.status(group="kahnawake", refresh=True)
    assert len(fake.requests) == 2
    meta = refreshed["groups"]["kahnawake"]
    assert meta["cached"] is False
    assert meta["fetched_at"] == "2027-01-01T22:30:05Z"
    assert meta["cache_age_seconds"] == 0


def test_corrupt_state_entry_is_ignored_and_replaced(service):
    svc, fake, _clock, services = service()
    services.state.set("page.cache.kahnawake", {"fetched_at": "not-a-number", "bridges": []})
    result = svc.status(group="kahnawake")
    assert len(fake.requests) == 1
    assert result["groups"]["kahnawake"]["cached"] is False
    assert result["bridge_count"] == 2
    assert isinstance(services.state.get("page.cache.kahnawake")["bridges"], list)


def test_stale_cache_served_when_refresh_fails(tmp_path):
    state = {"sct": (200, group_html("st-catharines-thorold"))}
    routes = [("key=BridgeSCT", lambda _url: state["sct"])]
    services, fake = make_services(tmp_path, routes=routes)
    from conftest import FakeClock

    tick = FakeClock()
    svc = _service(services, clock=tick)
    fresh = svc.status(group="st-catharines-thorold")
    assert fresh["groups"]["st-catharines-thorold"]["stale"] is False
    assert "error" not in fresh["groups"]["st-catharines-thorold"]

    tick.advance(46)
    state["sct"] = (503, b"upstream unavailable")
    stale = svc.status(group="st-catharines-thorold")
    meta = stale["groups"]["st-catharines-thorold"]
    assert meta["stale"] is True
    assert meta["cached"] is True
    assert "503" in meta["error"]
    assert "seaway-greatlakes.com" not in meta["error"]
    assert meta["fetched_at"] == "2027-01-01T22:30:00Z"
    assert meta["cache_age_seconds"] == 46
    assert stale["bridge_count"] == 5
    assert stale["closure_count"] == 1
    assert stale["complete"] is True
    assert len(fake.requests) == 3  # 1 initial + 2 attempts on the failed refresh


def test_stale_cache_served_when_body_becomes_unparseable(tmp_path):
    state = {"sct": (200, group_html("st-catharines-thorold"))}
    routes = [("key=BridgeSCT", lambda _url: state["sct"])]
    services, fake = make_services(tmp_path, routes=routes)
    from conftest import FakeClock

    tick = FakeClock()
    svc = _service(services, clock=tick)
    svc.status(group="st-catharines-thorold")

    tick.advance(46)
    state["sct"] = (200, b"<html><body>Site maintenance</body></html>")
    stale = svc.status(group="st-catharines-thorold")
    meta = stale["groups"]["st-catharines-thorold"]
    assert meta["stale"] is True
    assert "markup may have changed" in meta["error"]
    assert stale["bridge_count"] == 5
    assert len(fake.requests) == 2  # 200 responses are not retried


def test_fetch_failure_without_cache_raises_service_error(service):
    svc, fake, _clock, _services = service(routes=[("key=BridgeSCT", (503, b"down"))])
    with pytest.raises(Exception) as info:
        svc.status(group="st-catharines-thorold")
    assert _error_reason(info) == "fetch_failed"
    assert info.value.group == "st-catharines-thorold"
    assert "St. Catharines / Thorold" in str(info.value)
    assert "503" in str(info.value)
    assert "seaway-greatlakes.com" not in str(info.value)
    assert len(fake.requests) == 2  # one attempt plus one retry


def test_parse_failure_without_cache_raises_service_error(service):
    svc, fake, _clock, _services = service(routes=[("key=BridgePC", (200, b"<html>nothing</html>"))])
    with pytest.raises(Exception) as info:
        svc.status(group="port-colborne")
    assert _error_reason(info) == "fetch_failed"
    assert "markup may have changed" in str(info.value)
    assert "Port Colborne" in str(info.value)
    assert len(fake.requests) == 1


# ── all-groups partial failures ───────────────────────────────────────────────


def test_all_groups_partial_failure_returns_the_other_groups(service):
    svc, fake, _clock, _services = service(
        routes=_routes_without("BridgeK", (503, b"down"))
    )
    result = svc.status()
    assert result["complete"] is False
    assert result["group"] == "all"
    assert result["bridge_count"] == 13
    assert result["closure_count"] == 1
    assert len(result["errors"]) == 1
    error = result["errors"][0]
    assert error["group"] == "kahnawake"
    assert error["label"] == "Kahnawake"
    assert error["reason"] == "fetch_failed"
    assert "503" in error["message"]
    assert "seaway-greatlakes.com" not in error["message"]
    meta = result["groups"]["kahnawake"]
    assert meta["ok"] is False
    assert meta["cached"] is False
    assert meta["stale"] is False
    assert meta["bridge_count"] == 0
    assert meta["error"] == error["message"]
    assert result["groups"]["st-catharines-thorold"]["ok"] is True
    assert len(fake.requests) == 6  # four groups plus two attempts for Kahnawake


def test_all_groups_total_failure_raises(service):
    keys = [route[0] for route in default_routes()]
    svc, fake, _clock, _services = service(
        routes=[(key, (503, b"down")) for key in keys]
    )
    with pytest.raises(Exception) as info:
        svc.status()
    assert _error_reason(info) == "fetch_failed"
    assert "Could not fetch any bridge-status page" in str(info.value)
    assert "seaway-greatlakes.com" not in str(info.value)
    assert len(fake.requests) == 10  # five groups, two attempts each


def test_all_groups_stale_fallback_is_not_a_group_error(tmp_path):
    state = {route[0]: route[1] for route in default_routes()}
    routes = [(key, (lambda _url, k=key: state[k])) for key in state]
    services, fake = make_services(tmp_path, routes=routes)
    from conftest import FakeClock

    tick = FakeClock()
    svc = _service(services, clock=tick)
    fresh = svc.status()
    assert fresh["complete"] is True
    assert len(fake.requests) == 5

    tick.advance(46)
    state["key=BridgeK"] = (503, b"down")
    stale = svc.status()
    assert stale["complete"] is True
    assert "errors" not in stale
    assert stale["bridge_count"] == 15
    meta = stale["groups"]["kahnawake"]
    assert meta["stale"] is True
    assert meta["ok"] is True
    assert "503" in meta["error"]
    assert len(fake.requests) == 11  # 5 initial + 4 refreshed + 2 failed attempts


# ── closures ──────────────────────────────────────────────────────────────────


def test_closures_all_and_single_group(service):
    svc, fake, _clock, _services = service()
    result = svc.closures()
    assert result["complete"] is True
    assert result["group"] == "all"
    assert result["count"] == 1
    assert result["closures"] == [{
        "id": "16903",
        "closure_id": "16903",
        "group": "st-catharines-thorold",
        "group_label": "St. Catharines / Thorold",
        "bridge": "Queenston St. (Bridge 4)",
        "text": "Queenston St. (Bridge 4) Closure. JAN 6, 2027 - JAN 6, 2027, 09:00 - 16:00.",
        "url": "https://seaway-greatlakes.com/bridgestatus/detailsclosure/16903",
    }]
    assert len(result["groups"]) == 5
    assert len(fake.requests) == 5

    one = svc.closures(group="pc")  # cached from the all-groups call above
    assert one["group"] == "port-colborne"
    assert one["count"] == 0
    assert one["closures"] == []
    assert list(one["groups"]) == ["port-colborne"]
    assert len(fake.requests) == 5

    sct = svc.closures(group="st-catharines-thorold")
    assert sct["count"] == 1
    assert len(fake.requests) == 5


def test_closures_partial_failure_marks_incomplete(service):
    svc, _fake, _clock, _services = service(
        routes=_routes_without("BridgeSBS", (500, b"boom"))
    )
    result = svc.closures()
    assert result["complete"] is False
    assert result["count"] == 1
    assert result["errors"][0]["group"] == "salaberry-beauharnois-suroit"


# ── lookup ────────────────────────────────────────────────────────────────────


def test_lookup_name_substring_is_case_and_accent_insensitive(service):
    svc, fake, _clock, _services = service()
    cases = [
        ("bridge 4", "st-catharines-thorold:queenston-st-bridge-4"),
        ("CLARENCE", "port-colborne:clarence-st-bridge-21"),
        ("recreo", "montreal-south-shore:sainte-catherine-recreoparc-bridge"),
        ("Sainte Catherine", "montreal-south-shore:sainte-catherine-recreoparc-bridge"),
        ("19a", "port-colborne:mellanby-ave-bridge-19a"),
    ]
    for query, expected_id in cases:
        result = svc.lookup(query)
        assert result["count"] == 1, query
        assert result["matches"][0]["id"] == expected_id
        assert result["query"] == query.strip()
        assert result["group"] == "all"
        assert result["complete"] is True
    assert len(fake.requests) == 5  # every lookup shared the cached pages

    cp = svc.lookup("cp railway")
    assert cp["count"] == 2
    assert {match["id"] for match in cp["matches"]} == {
        "kahnawake:cp-railway-bridge-7a", "kahnawake:cp-railway-bridge-7b",
    }


def test_lookup_no_match_returns_empty_list(service):
    svc, _fake, _clock, _services = service()
    result = svc.lookup("nonexistent bridge")
    assert result["count"] == 0
    assert result["matches"] == []
    assert result["complete"] is True


def test_lookup_ranking_is_exact_prefix_word_boundary_then_substring(service):
    svc, _fake, _clock, _services = service()
    exact = svc.lookup("Clarence St. (Bridge 21)")
    assert exact["count"] == 1
    assert exact["matches"][0]["id"] == "port-colborne:clarence-st-bridge-21"

    victoria = svc.lookup("victoria bridge")
    assert [m["id"] for m in victoria["matches"]] == [
        "montreal-south-shore:victoria-bridge-downstream",
        "montreal-south-shore:victoria-bridge-upstream-cycling-path",
    ]

    every = svc.lookup("bridge")
    assert every["count"] == 15
    assert every["matches"][0]["id"] == "st-catharines-thorold:carlton-st-bridge-3a"
    assert every["matches"][-1]["id"] == "kahnawake:cp-railway-bridge-7b"
    order = {name: index for index, name in enumerate(GROUP_ORDER)}
    group_indices = [order[m["group"]] for m in every["matches"]]
    assert group_indices == sorted(group_indices)


def test_lookup_group_filter(service):
    svc, _fake, _clock, _services = service()
    result = svc.lookup("bridge", group="kahnawake")
    assert result["group"] == "kahnawake"
    assert result["count"] == 2
    assert {match["group"] for match in result["matches"]} == {"kahnawake"}

    missing = svc.lookup("clarence", group="kahnawake")
    assert missing["count"] == 0


def test_lookup_rejects_blank_and_punctuation_only_queries(service):
    svc, fake, _clock, _services = service()
    for query in ("", "   ", "!!!", None):
        with pytest.raises(Exception) as info:
            svc.lookup(query)
        assert _error_reason(info) == "invalid_arguments"
    assert fake.requests == []


def test_lookup_invalid_group_raises_invalid_arguments(service):
    svc, fake, _clock, _services = service()
    with pytest.raises(Exception) as info:
        svc.lookup("bridge", group="Atlantis")
    assert _error_reason(info) == "invalid_arguments"
    assert fake.requests == []


def test_lookup_partial_failure_still_returns_matches(service):
    svc, _fake, _clock, _services = service(
        routes=_routes_without("BridgeK", (503, b"down"))
    )
    result = svc.lookup("bridge")
    assert result["complete"] is False
    assert result["count"] == 13
    assert result["errors"][0]["group"] == "kahnawake"
