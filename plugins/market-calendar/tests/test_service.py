"""Offline service-level tests for market-calendar (FOMC, FRED, Nasdaq, agenda, cache)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import (
    CLOCK,
    FRED_KEY,
    FakeHttp,
    calendar_routes,
    dividends_route,
    earnings_route,
    fomc_route,
    fred_route,
    json_response,
    quote_route,
    submodule,
    text_response,
)
from hermes_sdk import HttpError
from hermes_sdk.testing import FakePolicy


@pytest.fixture(scope="module")
def service_module(plugin_module):
    return submodule("calendar_service")


class _DenyAllPolicy(FakePolicy):
    def check_read(self, path):
        return "denied"

    def check_write(self, path):
        return "denied"


# ── FOMC ────────────────────────────────────────────────────────────────────────


def test_fomc_defaults_and_statuses(build_service):
    service, http, _ = build_service([fomc_route()])
    result = service.fomc()
    assert result["status"] == "ok"
    assert result["source"] == "federalreserve"
    assert result["as_of"] == "2027-01-01"
    assert result["window"] == {
        "start": "2026-01-01",
        "end": "2028-01-01",
        "lookahead_days": 365,
        "lookback_days": 365,
    }
    assert result["count"] == 16
    assert result["upcoming_count"] == 8
    assert result["past_count"] == 8
    assert result["next_meeting"]["start_date"] == "2027-01-26"
    assert result["next_meeting"]["status"] == "upcoming"
    assert result["next_meeting"]["days_until"] == 26
    by_start = {meeting["start_date"]: meeting for meeting in result["meetings"]}
    jan26 = by_start["2026-01-27"]
    assert jan26["status"] == "minutes_released"
    assert jan26["statement_available"] is True
    assert jan26["minutes_available"] is True
    assert jan26["minutes_released"] == "2026-02-18"
    assert by_start["2027-03-16"]["sep"] is True
    assert by_start["2027-01-26"]["statement_available"] is False
    assert all(
        result["meetings"][i]["start_date"] <= result["meetings"][i + 1]["start_date"]
        for i in range(len(result["meetings"]) - 1)
    )
    assert http.count("fomccalendars.htm") == 1
    headers = http.requests[0]["headers"]
    assert "Accept" in headers and "text/html" in headers["Accept"]
    assert any("tentative" in note for note in result["notes"])


def test_fomc_lookahead_and_lookback_zero(build_service):
    service, _, _ = build_service([fomc_route()])
    upcoming_only = service.fomc(lookahead_days=0, lookback_days=0)
    assert upcoming_only["count"] == 0  # today is not a meeting day and lookahead is 0
    july = service.fomc(lookahead_days=400, lookback_days=0)
    assert july["count"] == 8
    assert all(m["status"] == "upcoming" for m in july["meetings"])
    past_only = service.fomc(lookahead_days=0, lookback_days=400)
    # 400 days back from 2027-01-01 is 2025-11-27, which also catches the
    # December 9-10, 2025 meeting: eight from 2026 plus that one.
    assert past_only["count"] == 9
    assert all(m["status"] == "minutes_released" for m in past_only["meetings"])


def test_fomc_cache_hit_and_stale_fallback(build_service):
    now = [CLOCK]
    http = FakeHttp([fomc_route()])
    service, _, _ = build_service(http=http, clock=lambda: now[0])
    first = service.fomc()
    assert first["cache"] == {"hit": False, "stale": False}
    second = service.fomc()
    assert second["cache"] == {"hit": True, "stale": False}
    assert http.count("fomccalendars.htm") == 1

    now[0] += 7 * 3600  # beyond the default 6 hour FOMC cache TTL
    http.routes[0] = ("GET", "fomccalendars.htm", text_response("down", 503))
    stale = service.fomc()
    assert stale["status"] == "ok"
    assert stale["cache"] == {"hit": True, "stale": True}
    assert stale["count"] == 16
    assert any("using cached FOMC calendar" in note for note in stale["notes"])
    assert http.count("fomccalendars.htm") == 2


def test_fomc_parse_failure_raises_parse_error(build_service):
    service, _, _ = build_service([fomc_route("<html><body>changed layout</body></html>")])
    with pytest.raises(service_module_error("CalendarError")) as excinfo:
        service.fomc()
    assert excinfo.value.reason == "parse"


def test_fomc_invalid_windows(build_service):
    service, _, _ = build_service([fomc_route()])
    with pytest.raises(ValueError):
        service.fomc(lookahead_days=-1)
    with pytest.raises(ValueError):
        service.fomc(lookback_days=2000)


def test_fomc_http_error_and_policy_refusal(build_service):
    service, _, _ = build_service([("GET", "fomccalendars.htm", text_response("down", 503))])
    with pytest.raises(Exception) as excinfo:
        service.fomc()
    assert getattr(excinfo.value, "reason", None) == "unavailable"
    service2, _, _ = build_service(
        [("GET", "fomccalendars.htm", HttpError("blocked by policy", reason="refused"))]
    )
    with pytest.raises(Exception) as excinfo:
        service2.fomc()
    assert getattr(excinfo.value, "reason", None) == "blocked"


# ── FRED releases ───────────────────────────────────────────────────────────────


def test_releases_missing_key_is_clear_and_makes_no_request(build_service):
    service, http, _ = build_service([], secrets={})
    assert service.fred_key_configured is False
    with pytest.raises(Exception) as excinfo:
        service.releases()
    assert getattr(excinfo.value, "reason", None) == "missing_api_key"
    message = str(excinfo.value)
    assert FRED_KEY in message
    assert "calendar_fomc" in message
    assert "calendar_releases" in message
    assert http.requests == []


def test_releases_with_key_request_shape_and_default_window(build_service):
    key = "k" * 32
    service, http, _ = build_service([fred_route()], secrets={FRED_KEY: key})
    result = service.releases()
    assert result["status"] == "ok"
    assert result["source"] == "fred"
    assert result["window"] == {"start": "2027-01-01", "end": "2027-01-15"}
    # Jan 1-15 2027 real fixture dates: JOLTS 5, JOBS 8, CPI 13, PPI 14, Import/Export 15
    assert result["count"] == 5
    assert [row["label"] for row in result["releases"]] == [
        "JOLTS",
        "JOBS",
        "CPI",
        "PPI",
        "IMPORT_EXPORT_PRICES",
    ]
    assert result["releases"][1]["date"] == "2027-01-08"
    assert result["releases"][1]["days_until"] == 7
    url = http.requests[0]["url"]
    assert "api.stlouisfed.org/fred/releases/dates" in url
    assert f"api_key={key}" in url
    assert "file_type=json" in url
    assert "realtime_start=2027-01-01" in url
    assert "realtime_end=2027-01-15" in url
    assert "include_release_dates_with_no_data=true" in url
    assert "order_by=release_date" in url
    assert "sort_order=asc" in url
    assert key not in json.dumps(result)
    assert result["cache"] == {"hit": False, "stale": False}


def test_releases_env_key_fallback(build_service, monkeypatch):
    monkeypatch.setenv(FRED_KEY, "e" * 32)
    service, http, _ = build_service([fred_route()], secrets={})
    assert service.fred_key_configured is True
    result = service.releases(start="2027-01-01", end="2027-01-31", release="JOBS")
    assert result["count"] == 1
    assert f"api_key={'e' * 32}" in http.requests[0]["url"]


def test_releases_filters_by_friendly_name_and_id(build_service):
    key = "k" * 32
    service, _, _ = build_service([fred_route()], secrets={FRED_KEY: key})
    jobs = service.releases(start="2027-01-01", end="2027-01-31", release="JOBS")
    assert jobs["count"] == 1
    assert jobs["releases"][0]["date"] == "2027-01-08"
    assert jobs["filter"] == {"release": "JOBS", "friendly_label": "JOBS"}
    cpi = service.releases(start="2027-01-01", end="2027-12-31", release="cpi")
    assert cpi["count"] == 12
    assert all(row["label"] == "CPI" for row in cpi["releases"])
    by_id = service.releases(start="2027-01-01", end="2027-01-31", release="101")
    assert by_id["count"] == 1
    assert by_id["releases"][0]["label"] == "FOMC"
    unknown = service.releases(start="2027-01-01", end="2027-01-31", release="no-such-release")
    assert unknown["count"] == 0
    assert any("no-such-release" in note for note in unknown["notes"])


def test_releases_limit_and_days_back(build_service):
    key = "k" * 32
    service, _, _ = build_service([fred_route()], secrets={FRED_KEY: key})
    limited = service.releases(start="2027-01-01", end="2027-01-31", limit=3)
    assert limited["count"] == 8
    assert limited["returned"] == 3
    assert limited["truncated"] is True
    assert any("Showing the first 3 of 8" in note for note in limited["notes"])
    back = service.releases(end="2027-01-31", days_back=30, release="JOBS")
    assert back["window"] == {"start": "2027-01-01", "end": "2027-01-31"}
    assert back["count"] == 1


def test_releases_validation(build_service):
    key = "k" * 32
    service, _, _ = build_service([fred_route()], secrets={FRED_KEY: key})
    with pytest.raises(ValueError):
        service.releases(start="2027-02-01", end="2027-01-01")
    with pytest.raises(ValueError):
        service.releases(start="2027-01-01", end="2027-12-31", limit=0)
    with pytest.raises(ValueError):
        service.releases(start="2027-01-01", end="2028-12-31")
    with pytest.raises(ValueError):
        service.releases(start="not-a-date")
    with pytest.raises(ValueError):
        service.releases(days_ahead=367)


def test_releases_error_mapping_scrubs_key(build_service):
    key = "secret-key-1234567890abcdefghijkl"
    body = {
        "error_code": 400,
        "error_message": "Bad Request.  The value for variable api_key is not a 32 character alpha-numeric lower-case string.",
    }
    service, _, _ = build_service([fred_route(body, status=400)], secrets={FRED_KEY: key})
    with pytest.raises(Exception) as excinfo:
        service.releases()
    assert getattr(excinfo.value, "reason", None) == "invalid_api_key"
    assert key not in str(excinfo.value)
    assert "EVA_FINANCE_FRED_API_KEY" in str(excinfo.value)

    service2, _, _ = build_service(
        [fred_route({"error_code": 429, "error_message": "Too many requests"}, status=429)],
        secrets={FRED_KEY: key},
    )
    with pytest.raises(Exception) as excinfo:
        service2.releases()
    assert getattr(excinfo.value, "reason", None) == "rate_limited"

    service3, _, _ = build_service(
        [("GET", "releases/dates", text_response("not json", 200))], secrets={FRED_KEY: key}
    )
    with pytest.raises(Exception) as excinfo:
        service3.releases()
    assert getattr(excinfo.value, "reason", None) == "parse"


def test_releases_cache_hit_and_stale_fallback(build_service):
    key = "k" * 32
    now = [CLOCK]
    http = FakeHttp([fred_route()])
    service, _, _ = build_service(http=http, secrets={FRED_KEY: key}, clock=lambda: now[0])
    first = service.releases()
    second = service.releases()
    assert first["cache"] == {"hit": False, "stale": False}
    assert second["cache"] == {"hit": True, "stale": False}
    assert http.count("releases/dates") == 1

    now[0] += 2 * 3600
    http.routes[0] = ("GET", "releases/dates", text_response("down", 503))
    stale = service.releases()
    assert stale["count"] == 5
    assert stale["cache"] == {"hit": True, "stale": True}
    assert any("using cached FRED release dates" in note for note in stale["notes"])
    assert http.count("releases/dates") == 2


def test_releases_pagination_uses_offsets(build_service):
    key = "k" * 32
    pages = [
        {
            "count": 2,
            "limit": 1,
            "offset": 0,
            "release_dates": [
                {"release_id": 10, "release_name": "Consumer Price Index", "release_date": "2027-01-13"}
            ],
        },
        {
            "count": 2,
            "limit": 1,
            "offset": 1,
            "release_dates": [
                {"release_id": 50, "release_name": "Employment Situation", "release_date": "2027-01-08"}
            ],
        },
    ]
    calls = []

    def respond(url):
        calls.append(url)
        return json_response(pages[min(len(calls) - 1, len(pages) - 1)])

    http = FakeHttp([("GET", "releases/dates", respond)])
    service, _, _ = build_service(http=http, secrets={FRED_KEY: key})
    result = service.releases(start="2027-01-01", end="2027-01-31")
    assert result["count"] == 2
    assert len(calls) == 2
    assert "offset=0" in calls[0] and "offset=1" in calls[1]


# ── Nasdaq earnings ─────────────────────────────────────────────────────────────


def test_earnings_single_day_fields_and_headers(build_service):
    service, http, _ = build_service([earnings_route()])
    result = service.earnings(start="2027-01-28")
    assert result["status"] == "ok"
    assert result["window"] == {"start": "2027-01-28", "end": "2027-01-28", "days": 1}
    assert result["count"] == 12
    assert result["returned"] == 12
    assert result["days_with_data"] == 1
    first = result["earnings"][0]
    assert first["symbol"] == "GE"
    assert first["market_cap"] == 363150868000
    assert first["eps_forecast"] == pytest.approx(2.03)
    assert first["time_of_day"] is None
    by_symbol = {row["symbol"]: row for row in result["earnings"]}
    assert by_symbol["TMUS"]["time_of_day"] == "after-hours"
    assert by_symbol["VLO"]["time_of_day"] == "pre-market"
    assert result["errors"] == []
    assert http.count("api/calendar/earnings?date=2027-01-28") == 1
    headers = http.requests[0]["headers"]
    assert "Mozilla/5.0" in headers["User-Agent"]
    assert headers["Accept"] == "application/json, text/plain, */*"
    assert headers["Origin"] == "https://www.nasdaq.com"
    assert "earnings" in headers["Referer"]


def test_earnings_range_empty_dates_symbol_and_limit(build_service):
    service, http, _ = build_service([earnings_route()])
    result = service.earnings(start="2027-01-04", end="2027-01-28")
    assert result["days_queried"] == 25
    assert result["days_with_data"] == 2
    assert result["count"] == 18
    assert result["status"] == "ok"
    assert result["errors"] == []
    assert http.count("api/calendar/earnings") == 25
    dates = {row["date"] for row in result["earnings"]}
    assert dates == {"2027-01-04", "2027-01-28"}

    filtered = service.earnings(start="2027-01-28", symbol="ge")
    assert filtered["count"] == 1
    assert filtered["earnings"][0]["symbol"] == "GE"

    limited = service.earnings(start="2027-01-28", limit=2)
    assert limited["returned"] == 2
    assert limited["truncated"] is True
    assert [row["symbol"] for row in limited["earnings"]] == ["GE", "INTC"]

    empty = service.earnings(start="2027-01-02")
    assert empty["count"] == 0
    assert any("no earnings" in note.lower() for note in empty["notes"])


def test_earnings_cache_hits_second_call(build_service):
    service, http, _ = build_service([earnings_route()])
    service.earnings(start="2027-01-28")
    again = service.earnings(start="2027-01-28")
    assert http.count("api/calendar/earnings") == 1
    assert again["cache"]["hits"] == 1


def test_earnings_partial_and_total_failure(build_service):
    routes = [
        ("GET", "api/calendar/earnings?date=2027-01-28", text_response("down", 503)),
        earnings_route(),
    ]
    service, _, _ = build_service(routes)
    partial = service.earnings(start="2027-01-28", end="2027-01-29")
    assert partial["status"] == "partial"
    assert len(partial["errors"]) == 1
    assert partial["errors"][0]["date"] == "2027-01-28"
    assert partial["count"] == 0

    service2, _, _ = build_service(
        [("GET", "api/calendar/earnings", text_response("down", 503))]
    )
    with pytest.raises(Exception) as excinfo:
        service2.earnings(start="2027-01-28")
    assert getattr(excinfo.value, "reason", None) == "unavailable"


def test_earnings_validation(build_service):
    service, _, _ = build_service([earnings_route()])
    with pytest.raises(ValueError):
        service.earnings(start="2027-01-01", end="2027-02-15")
    with pytest.raises(ValueError):
        service.earnings(days_ahead=31)
    with pytest.raises(ValueError):
        service.earnings(start="01/28/2027")
    with pytest.raises(ValueError):
        service.earnings(start="2027-01-28", end="2027-01-29", days_ahead=1)
    with pytest.raises(ValueError):
        service.earnings(symbol="BAD SYMBOL")


# ── Nasdaq dividends ────────────────────────────────────────────────────────────


def test_dividends_default_yield_lookup(build_service):
    service, http, _ = build_service([dividends_route(), quote_route()])
    result = service.dividends(start="2027-01-14")
    assert result["status"] == "ok"
    assert result["count"] == 9
    assert result["returned"] == 9
    by_symbol = {row["symbol"]: row for row in result["dividends"]}
    jout = by_symbol["JOUT"]
    assert jout["ex_date"] == "2027-01-14"
    assert jout["pay_date"] == "2027-01-28"
    assert jout["dividend"] == pytest.approx(0.33)
    assert jout["annual_dividend_indicated"] == pytest.approx(1.32)
    assert jout["yield"] == pytest.approx(5.12)
    assert jout["yield_source"] == "nasdaq_quote"
    assert by_symbol["CHAD"]["yield"] is None
    lookups = result["yield_lookups"]
    assert lookups["enabled"] is True
    assert lookups["lookup_limit"] == 10
    assert lookups["looked_up"] == 9
    assert lookups["available"] == 1
    assert lookups["rows_without_yield"] == 8
    assert http.count("/quote/") == 9
    assert any("does not publish a yield" in note for note in result["notes"])


def test_dividends_include_yield_false_and_symbol_filter(build_service):
    service, http, _ = build_service([dividends_route(), quote_route()])
    no_yield = service.dividends(start="2027-01-14", include_yield=False)
    assert no_yield["count"] == 9
    assert no_yield["yield_lookups"]["enabled"] is False
    assert all(row["yield"] is None for row in no_yield["dividends"])
    assert http.count("/quote/") == 0

    jout = service.dividends(start="2027-01-14", symbol="JOUT")
    assert jout["count"] == 1
    assert jout["dividends"][0]["symbol"] == "JOUT"
    assert jout["dividends"][0]["yield"] == pytest.approx(5.12)
    assert http.count("/quote/") == 1


def test_dividends_yield_cap_and_quote_errors(build_service):
    service, http, _ = build_service(
        [dividends_route(), quote_route()], settings={"yield_lookup_limit": 1}
    )
    capped = service.dividends(start="2027-01-14")
    assert capped["yield_lookups"]["lookup_limit"] == 1
    assert capped["yield_lookups"]["looked_up"] == 1
    assert capped["yield_lookups"]["available"] == 0
    assert http.count("/quote/") == 1

    failing, http2, _ = build_service(
        [dividends_route(), ("GET", "/quote/", text_response("down", 503))]
    )
    result = failing.dividends(start="2027-01-14", symbol="JOUT")
    assert result["status"] == "ok"
    assert result["count"] == 1
    assert result["dividends"][0]["yield"] is None
    assert result["yield_lookups"]["errors"] == 1
    assert http2.count("/quote/") == 1


def test_dividends_range_and_validation(build_service):
    service, http, _ = build_service([dividends_route(), quote_route()])
    result = service.dividends(start="2027-01-04", end="2027-01-14", include_yield=False)
    assert result["days_queried"] == 11
    assert result["days_with_data"] == 2
    assert result["count"] == 21
    assert result["window"] == {"start": "2027-01-04", "end": "2027-01-14", "days": 11}
    assert http.count("/quote/") == 0
    with pytest.raises(ValueError):
        service.dividends(days_ahead=40)
    with pytest.raises(ValueError):
        service.dividends(start="2027-01-14", end="2027-01-01")


# ── Agenda ──────────────────────────────────────────────────────────────────────


def test_agenda_merges_all_sources_by_day(build_service):
    key = "k" * 32
    service, http, _ = build_service(calendar_routes(), secrets={FRED_KEY: key})
    result = service.agenda(start="2027-01-01", days=31)
    assert result["status"] == "ok"
    assert result["counts"] == {
        "fomc": 1,
        "releases": 8,
        "earnings": 18,
        "dividends": 21,
        "total": 48,
    }
    assert len(result["days"]) == 8
    days = {day["date"]: day for day in result["days"]}
    assert list(days) == sorted(days)
    assert days["2027-01-04"]["counts"]["earnings"] == 6
    assert days["2027-01-04"]["counts"]["dividends"] == 12
    assert days["2027-01-08"]["counts"]["releases"] == 1
    jan08 = days["2027-01-08"]["events"][0]
    assert jan08["category"] == "releases"
    assert jan08["label"] == "JOBS"
    assert jan08["title"] == "JOBS: Employment Situation"
    assert days["2027-01-08"]["weekday"] == "Friday"

    jan27 = days["2027-01-27"]
    cats = {event["category"] for event in jan27["events"]}
    assert cats == {"fomc", "releases"}
    assert [event["category"] for event in jan27["events"]] == ["fomc", "releases"]
    fomc_event = next(event for event in jan27["events"] if event["category"] == "fomc")
    assert fomc_event["start_date"] == "2027-01-26"
    assert fomc_event["end_date"] == "2027-01-27"
    assert fomc_event["title"] == "FOMC meeting — January 26-27, 2027"

    jan28 = days["2027-01-28"]
    assert jan28["weekday"] == "Thursday"
    assert jan28["counts"]["earnings"] == 12
    assert jan28["counts"]["releases"] == 2
    ge = next(event for event in jan28["events"] if event.get("symbol") == "GE")
    assert ge["eps_forecast"] == pytest.approx(2.03)
    assert ge["time_of_day"] is None
    div_event = next(
        event for day in result["days"] for event in day["events"] if event["category"] == "dividends"
    )
    assert div_event["yield"] is None

    assert set(result["sources"]) == {"fomc", "releases", "earnings", "dividends"}
    assert all(entry["status"] == "ok" for entry in result["sources"].values())
    assert any("Dividend yields are omitted" in note for note in result["notes"])
    assert http.count("/quote/") == 0  # agenda skips yield lookups


def test_agenda_without_fred_key_is_partial_not_failed(build_service):
    service, http, _ = build_service(
        [fomc_route(), earnings_route(), dividends_route()], secrets={}
    )
    result = service.agenda(start="2027-01-01", days=31)
    assert result["status"] == "partial"
    assert result["sources"]["releases"]["status"] == "unavailable"
    assert result["sources"]["releases"]["reason"] == "missing_api_key"
    assert result["counts"]["total"] == 40
    assert result["counts"]["releases"] == 0
    assert any(FRED_KEY in note for note in result["notes"])
    assert http.count("releases/dates") == 0


def test_agenda_include_subset_and_validation(build_service):
    key = "k" * 32
    service, http, _ = build_service(calendar_routes(), secrets={FRED_KEY: key})
    subset = service.agenda(start="2027-01-01", days=31, include="fomc,releases")
    assert subset["include"] == ["fomc", "releases"]
    assert set(subset["sources"]) == {"fomc", "releases"}
    assert subset["counts"]["fomc"] == 1
    assert subset["counts"]["releases"] == 8
    assert subset["counts"]["earnings"] == 0
    assert http.count("api/calendar") == 0

    only_earnings = service.agenda(start="2027-01-28", days=1, include="earnings")
    assert only_earnings["counts"]["earnings"] == 12
    assert set(only_earnings["sources"]) == {"earnings"}

    with pytest.raises(ValueError):
        service.agenda(include="fomc,weather")
    with pytest.raises(ValueError):
        service.agenda(days=0)
    with pytest.raises(ValueError):
        service.agenda(days=32)
    with pytest.raises(ValueError):
        service.agenda(start="2027-13-01")


def test_agenda_all_sources_failing_raises(build_service):
    service, _, _ = build_service([fomc_route("<html>nope</html>")])
    with pytest.raises(Exception) as excinfo:
        service.agenda(include="fomc")
    assert getattr(excinfo.value, "reason", None) == "parse"
    assert "FOMC" in str(excinfo.value)


def test_agenda_empty_window_reports_honest_empty(build_service):
    key = "k" * 32
    service, _, _ = build_service(calendar_routes(), secrets={FRED_KEY: key})
    result = service.agenda(start="2027-07-05", days=1)
    assert result["status"] == "ok"
    assert result["counts"]["total"] == 0
    assert result["days"] == []
    assert any("No calendar events" in note for note in result["notes"])


def test_storage_policy_denial_does_not_break_calendar(build_service):
    service, http, fake_services = build_service(
        [fomc_route(), earnings_route()], policy=_DenyAllPolicy()
    )
    assert service.storage is not None
    assert not Path(fake_services.data_dir, "market-calendar.sqlite3").exists()
    result = service.fomc()
    second = service.fomc()
    assert result["status"] == "ok" and result["count"] == 16
    assert second["cache"] == {"hit": False, "stale": False}  # no cache available
    assert http.count("fomccalendars.htm") == 2
    earnings = service.earnings(start="2027-01-28")
    assert earnings["count"] == 12


def service_module_error(name: str):
    return submodule("calendar_service").CalendarError
