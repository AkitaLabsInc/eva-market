"""Offline tests for FRED resolution, observations, search, error mapping and caching."""

from __future__ import annotations

import json

import pytest
from conftest import (
    CLOCK,
    FRED_KEY,
    fred_route,
    fixture_json,
    json_response,
    submodule,
    text_response,
)
from hermes_sdk import HttpError
from hermes_sdk.testing import FakeServices


def _macro_error():
    return submodule("macro_service").MacroError


# ── series resolution ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("UNRATE", "UNRATE"),
        ("unrate", "UNRATE"),
        ("unemployment", "UNRATE"),
        ("unemployment rate", "UNRATE"),
        ("cpi", "CPIAUCSL"),
        ("Inflation", "CPIAUCSL"),
        ("core_pce", "PCEPILFE"),
        ("core pce", "PCEPILFE"),
        ("pce", "PCEPILFE"),
        ("payrolls", "PAYEMS"),
        ("nonfarm payrolls", "PAYEMS"),
        ("claims", "ICSA"),
        ("initial claims", "ICSA"),
        ("fed_funds", "DFF"),
        ("policy rate", "DFF"),
        ("10y_treasury", "DGS10"),
        ("10 year treasury", "DGS10"),
        ("real_gdp", "GDPC1"),
        ("gdp", "GDPC1"),
    ],
)
def test_resolve_series_friendly_names(plugin_module, text, expected):
    fred = submodule("fred")
    series_id, meta = fred.resolve_series(text)
    assert series_id == expected
    assert meta is not None and meta["name"]


def test_resolve_series_unknown_id_passes_through(plugin_module):
    fred = submodule("fred")
    series_id, meta = fred.resolve_series("T10Y2Y")
    assert series_id == "T10Y2Y"
    assert meta is None


def test_resolve_series_rejects_garbage(plugin_module):
    fred = submodule("fred")
    with pytest.raises(ValueError) as info:
        fred.resolve_series("not a series!")
    assert "macro_series_search" in str(info.value)
    with pytest.raises(ValueError):
        fred.resolve_series("   ")


def test_frequency_and_aggregation_normalisation(plugin_module):
    fred = submodule("fred")
    assert fred.normalize_frequency("Daily") == "d"
    assert fred.normalize_frequency("monthly") == "m"
    assert fred.normalize_frequency("quarterly") == "q"
    assert fred.normalize_frequency("semi-annual") == "sa"
    assert fred.normalize_frequency("yearly") == "a"
    assert fred.normalize_frequency(None) is None
    assert fred.normalize_aggregation("AVG") == "avg"
    with pytest.raises(ValueError):
        fred.normalize_frequency("fortnightly")
    with pytest.raises(ValueError):
        fred.normalize_aggregation("median")
    assert fred.default_aggregation(fred.SERIES_CATALOG["UNRATE"]) == "avg"
    assert fred.default_aggregation(fred.SERIES_CATALOG["ICSA"]) == "sum"
    assert fred.default_aggregation(fred.SERIES_CATALOG["PAYEMS"]) == "eop"
    assert fred.default_aggregation(None) == "eop"


# ── observations ────────────────────────────────────────────────────────────


def test_series_fetches_observations_and_metadata(plugin_module, build_service):
    service, http, _ = build_service([fred_route("UNRATE")], secrets={FRED_KEY: "k-secret-123"})
    result = service.series("unemployment")
    assert result["status"] == "ok"
    assert result["series_id"] == "UNRATE"
    assert result["name"] == "Unemployment Rate"
    assert result["friendly_name"] == "unemployment"
    assert result["units"] == "percent"
    assert result["source"] == "fred"
    assert result["count"] == len(result["observations"]) == 24
    assert result["missing_values"] == 1
    assert result["observations"][-1] == {"date": "2026-11-01", "value": 4.0}
    assert result["observations"][0]["date"] == "2024-12-01"
    dates = [item["date"] for item in result["observations"]]
    assert dates == sorted(dates)
    assert result["observation_range"] == {"start": "2024-12-01", "end": "2026-11-01"}
    assert result["frequency"] is None
    assert result["aggregation"] is None
    assert result["fetched_at"] == "2026-12-31T21:00:00Z"
    request = http.requests[0]
    assert request["url"].startswith("https://api.stlouisfed.org/fred/series/observations?")
    assert "series_id=UNRATE" in request["url"]
    assert "api_key=k-secret-123" in request["url"]
    assert "sort_order=desc" in request["url"]
    assert "limit=120" in request["url"]
    assert "k-secret-123" not in json.dumps(result)


def test_series_keeps_missing_values_as_null(plugin_module, build_service):
    service, _, _ = build_service([fred_route("DGS10")], secrets={FRED_KEY: "k"})
    result = service.series("DGS10", limit=30)
    assert result["missing_values"] == 2
    missing = [item for item in result["observations"] if item["value"] is None]
    assert {item["date"] for item in missing} == {"2026-11-26", "2026-12-25"}
    assert result["count"] == 30


def test_series_passes_date_range_frequency_and_limit(plugin_module, build_service):
    service, http, _ = build_service([fred_route("UNRATE")], secrets={FRED_KEY: "k"})
    result = service.series(
        "unemployment",
        start="2025-01-01",
        end="2026-11-01",
        frequency="quarterly",
        limit=8,
    )
    url = http.requests[0]["url"]
    assert "observation_start=2025-01-01" in url
    assert "observation_end=2026-11-01" in url
    assert "frequency=q" in url
    assert "aggregation_method=avg" in url
    assert "sort_order=asc" in url
    assert "limit=8" in url
    assert result["frequency"] == "q"
    assert result["aggregation"] == "avg"
    assert result["requested_range"] == {"start": "2025-01-01", "end": "2026-11-01"}


def test_series_aggregation_defaults_by_series_kind(plugin_module, build_service):
    routes = [fred_route("PAYEMS"), fred_route("ICSA"), fred_route("UNRATE")]
    service, http, _ = build_service(routes, secrets={FRED_KEY: "k"})
    service.series("payrolls", frequency="quarterly")
    assert "aggregation_method=eop" in http.requests[0]["url"]
    service.series("initial claims", frequency="monthly")
    assert "aggregation_method=sum" in http.requests[1]["url"]
    service.series("unemployment", frequency="annual")
    assert "aggregation_method=avg" in http.requests[2]["url"]


def test_series_explicit_aggregation_wins(plugin_module, build_service):
    service, http, _ = build_service([fred_route("UNRATE")], secrets={FRED_KEY: "k"})
    service.series("UNRATE", frequency="q", aggregation="eop")
    assert "aggregation_method=eop" in http.requests[0]["url"]


def test_series_requires_fred_key(plugin_module, build_service):
    service, http, _ = build_service([fred_route("UNRATE")])
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    text = str(info.value)
    assert FRED_KEY in text
    assert "macro_yield_curve" in text
    assert "no key" in text
    assert getattr(info.value, "reason", None) == "missing_api_key"
    assert http.requests == []


def test_series_uses_process_env_fallback(plugin_module, build_service, monkeypatch):
    monkeypatch.setenv(FRED_KEY, "env-key-abc")
    service, http, _ = build_service([fred_route("UNRATE")])
    result = service.series("UNRATE", limit=5)
    assert result["count"] == 24  # stub answers with the fixture regardless of limit
    assert "api_key=env-key-abc" in http.requests[0]["url"]
    assert "env-key-abc" not in json.dumps(result)


def test_series_prefers_profile_secret_over_environment(plugin_module, build_service, monkeypatch):
    monkeypatch.setenv(FRED_KEY, "env-key-abc")
    service, http, _ = build_service([fred_route("UNRATE")], secrets={FRED_KEY: "profile-key-xyz"})
    service.series("UNRATE")
    url = http.requests[0]["url"]
    assert "api_key=profile-key-xyz" in url
    assert "env-key-abc" not in url


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"start": "2026-02-30"}, "valid calendar date"),
        ({"start": "01/02/2026"}, "YYYY-MM-DD"),
        ({"start": "2026-05-01", "end": "2026-01-01"}, "start must be on or before end"),
        ({"frequency": "fortnightly"}, "Unknown frequency"),
        ({"aggregation": "avg"}, "aggregation requires frequency"),
        ({"limit": 0}, "limit must be between"),
        ({"limit": 6000}, "limit must be between"),
        ({"aggregation": "median", "frequency": "q"}, "aggregation must be one of"),
    ],
)
def test_series_validates_arguments(plugin_module, build_service, kwargs, message):
    service, http, _ = build_service([fred_route("UNRATE")], secrets={FRED_KEY: "k"})
    with pytest.raises(ValueError) as info:
        service.series("UNRATE", **kwargs)
    assert message in str(info.value)
    assert http.requests == []


# ── FRED error mapping ──────────────────────────────────────────────────────


def test_fred_missing_key_body_maps_to_missing_api_key(plugin_module, build_service):
    routes = [
        ("GET", "series_id=UNRATE", json_response(fixture_json("fred_error_missing_key.json"), 400))
    ]
    service, _, _ = build_service(routes, secrets={FRED_KEY: "k"})
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    assert FRED_KEY in str(info.value)
    assert getattr(info.value, "reason", None) == "missing_api_key"


def test_fred_unknown_series_error(plugin_module, build_service):
    routes = [
        ("GET", "series_id=NOPE", json_response(fixture_json("fred_error_bad_series.json"), 400))
    ]
    service, _, _ = build_service(routes, secrets={FRED_KEY: "k"})
    with pytest.raises(Exception) as info:
        service.series("NOPE")
    text = str(info.value)
    assert "no such series" in text
    assert getattr(info.value, "reason", None) == "unknown_series"


def test_fred_invalid_key_error_scrubs_the_key(plugin_module, build_service):
    key = "super-secret-fred-key"
    body = json_response(
        {
            "error_code": 400,
            "error_message": (
                "Bad Request.  Invalid API key.  " + key + " api_key=" + key
            ),
        },
        400,
    )
    routes = [("GET", "series_id=UNRATE", body)]
    service, _, _ = build_service(routes, secrets={FRED_KEY: key})
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    text = str(info.value)
    assert "invalid or expired key" in text
    assert getattr(info.value, "reason", None) == "invalid_api_key"
    assert key not in text


def test_fred_error_body_with_key_is_scrubbed_in_generic_failure(plugin_module, build_service):
    key = "another-secret-key"
    routes = [
        (
            "GET",
            "series_id=UNRATE",
            json_response({"error_code": 400, "error_message": "Bad Request.  Bad key " + key}, 400),
        )
    ]
    service, _, _ = build_service(routes, secrets={FRED_KEY: key})
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    assert key not in str(info.value)


def test_fred_server_error_maps_to_unavailable(plugin_module, build_service):
    routes = [("GET", "series_id=UNRATE", text_response("upstream down", 503))]
    service, _, _ = build_service(routes, secrets={FRED_KEY: "k"})
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    assert "temporarily unavailable" in str(info.value)
    assert "503" in str(info.value)
    assert getattr(info.value, "reason", None) == "unavailable"


def test_fred_policy_refusal_maps_to_blocked(plugin_module, build_service):
    routes = [("GET", "series_id=UNRATE", HttpError("refused by policy", reason="refused"))]
    service, _, _ = build_service(routes, secrets={FRED_KEY: "k"})
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    assert "refused by policy" in str(info.value)
    assert getattr(info.value, "reason", None) == "blocked"


def test_fred_non_json_and_unexpected_shape(plugin_module, build_service):
    service, _, _ = build_service(
        [("GET", "series_id=UNRATE", text_response("not json", 200))], secrets={FRED_KEY: "k"}
    )
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    assert "not valid JSON" in str(info.value)
    assert getattr(info.value, "reason", None) == "parse"

    service, _, _ = build_service(
        [("GET", "series_id=UNRATE", json_response([1, 2, 3], 200))], secrets={FRED_KEY: "k"}
    )
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    assert "unexpected response shape" in str(info.value)


def test_fred_missing_observations_list_is_a_parse_error(plugin_module, build_service):
    routes = [("GET", "series_id=UNRATE", json_response({"count": 0}, 200))]
    service, _, _ = build_service(routes, secrets={FRED_KEY: "k"})
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    assert "observations list" in str(info.value)
    assert getattr(info.value, "reason", None) == "parse"


# ── series search ───────────────────────────────────────────────────────────


def test_search_returns_trimmed_results(plugin_module, build_service):
    routes = [
        ("GET", "series/search", json_response(fixture_json("fred_search_unemployment.json")))
    ]
    service, http, _ = build_service(routes, secrets={FRED_KEY: "search-key"})
    result = service.search("unemployment", 3)
    assert result["status"] == "ok"
    assert result["query"] == "unemployment"
    assert result["count"] == 3
    assert result["returned"] == 3
    assert result["results"][0]["series_id"] == "UNRATE"
    assert result["results"][0]["title"] == "Unemployment Rate"
    assert result["results"][0]["units"] == "Percent"
    assert result["results"][0]["frequency"] == "Monthly"
    assert result["results"][0]["seasonal_adjustment"] == "Seasonally Adjusted"
    assert result["results"][0]["popularity"] == 96
    assert "notes" not in result["results"][0]
    url = http.requests[0]["url"]
    assert url.startswith("https://api.stlouisfed.org/fred/series/search?")
    assert "search_text=unemployment" in url
    assert "order_by=search_rank" in url
    assert "limit=3" in url
    assert "api_key=search-key" in url
    assert "search-key" not in json.dumps(result)


def test_search_requires_key(plugin_module, build_service):
    service, http, _ = build_service()
    with pytest.raises(Exception) as info:
        service.search("unemployment")
    assert FRED_KEY in str(info.value)
    assert getattr(info.value, "reason", None) == "missing_api_key"
    assert http.requests == []


def test_search_validates_query_and_limit(plugin_module, build_service):
    service, http, _ = build_service(
        [("GET", "series/search", json_response(fixture_json("fred_search_unemployment.json")))],
        secrets={FRED_KEY: "k"},
    )
    with pytest.raises(ValueError):
        service.search("   ")
    with pytest.raises(ValueError):
        service.search("x" * 201)
    with pytest.raises(ValueError):
        service.search("unemployment", 0)
    with pytest.raises(ValueError):
        service.search("unemployment", 51)
    assert http.requests == []


# ── caching and transport discipline ────────────────────────────────────────


def test_series_is_cached_within_ttl_and_refetched_after(plugin_module, build_service):
    clock = {"now": CLOCK}
    service, http, _ = build_service(
        [fred_route("UNRATE")], secrets={FRED_KEY: "k"}, clock=lambda: clock["now"]
    )
    first = service.series("UNRATE")
    second = service.series("UNRATE")
    assert first["observations"] == second["observations"]
    assert http.count("series_id=UNRATE") == 1
    service.series("UNRATE", limit=10)  # different limit -> different cache key
    assert http.count("series_id=UNRATE") == 2
    clock["now"] = CLOCK + 3600
    service.series("UNRATE")
    assert http.count("series_id=UNRATE") == 3


def test_search_is_cached(plugin_module, build_service):
    routes = [
        ("GET", "series/search", json_response(fixture_json("fred_search_unemployment.json")))
    ]
    service, http, _ = build_service(routes, secrets={FRED_KEY: "k"})
    service.search("unemployment", 3)
    service.search("unemployment", 3)
    assert http.count("series/search") == 1


def test_cache_ttl_zero_disables_caching(plugin_module, build_service):
    service, http, _ = build_service(
        [fred_route("UNRATE")], secrets={FRED_KEY: "k"}, settings={"cache_ttl_seconds": 0}
    )
    service.series("UNRATE")
    service.series("UNRATE")
    assert http.count("series_id=UNRATE") == 2


def test_no_http_service_means_no_network_fallback(plugin_module, monkeypatch):
    monkeypatch.setenv(FRED_KEY, "k")
    service_mod = submodule("macro_service")
    service = service_mod.MacroService(None, clock=lambda: CLOCK)
    with pytest.raises(Exception) as info:
        service.yield_curve()
    assert "services.http" in str(info.value)
    with pytest.raises(Exception) as info:
        service.series("UNRATE")
    assert "services.http" in str(info.value)


def test_series_search_uses_services_http_timeout_and_user_agent(plugin_module, build_service):
    routes = [
        ("GET", "series/search", json_response(fixture_json("fred_search_unemployment.json")))
    ]
    service, http, _ = build_service(routes, secrets={FRED_KEY: "k"})
    service.search("unemployment", 3)
    request = http.requests[0]
    assert request["method"] == "GET"
    assert request["headers"]["Accept"] == "application/json"
    assert request["headers"]["User-Agent"].startswith("EvaMacroData/")
    assert request["timeout"] == 20.0
