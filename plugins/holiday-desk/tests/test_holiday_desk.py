"""Holiday Desk tests: manifest, normalization, next/long-weekend, tools and CLI (offline)."""

from __future__ import annotations

import json
from datetime import date

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from holiday_desk_test_support import ROOT, load_package, submodule

COUNTRIES_PAYLOAD = [
    {"countryCode": "CA", "name": "Canada"},
    {"countryCode": "US", "name": "United States"},
    {"countryCode": "FR", "name": "France"},
    {"countryCode": "DE", "name": "Germany"},
    {"countryCode": "AD", "name": "Andorra"},
    {"countryCode": "AG", "name": "Antigua and Barbuda"},
    {"countryCode": "AI", "name": "Anguilla"},
    {"countryCode": "AL", "name": "Albania"},
]

CA_2027_PAYLOAD = [
    {
        "date": "2027-12-25",
        "localName": "Christmas Day",
        "name": "Christmas Day",
        "countryCode": "CA",
        "fixed": False,
        "global": True,
        "counties": None,
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-02-15",
        "localName": "Family Day",
        "name": "Family Day",
        "countryCode": "CA",
        "fixed": False,
        "global": False,
        "counties": ["CA-AB", "CA-BC", "CA-NB", "CA-ON", "CA-SK"],
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-01-01",
        "localName": "New Year's Day",
        "name": "New Year's Day",
        "countryCode": "CA",
        "fixed": False,
        "global": True,
        "counties": None,
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-02-15",
        "localName": "Louis Riel Day",
        "name": "Louis Riel Day",
        "countryCode": "CA",
        "fixed": False,
        "global": False,
        "counties": ["CA-MB"],
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-12-26",
        "localName": "Boxing Day",
        "name": "St. Stephen's Day",
        "countryCode": "CA",
        "fixed": False,
        "global": False,
        "counties": ["CA-AB", "CA-NB", "CA-NS", "CA-ON", "CA-PE"],
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-07-01",
        "localName": "Canada Day",
        "name": "Canada Day",
        "countryCode": "CA",
        "fixed": False,
        "global": True,
        "counties": None,
        "launchYear": None,
        "types": ["Public"],
    },
]

FR_2027_PAYLOAD = [
    {
        "date": "2027-01-01",
        "localName": "Jour de l'an",
        "name": "New Year's Day",
        "countryCode": "FR",
        "fixed": False,
        "global": True,
        "counties": None,
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-03-29",
        "localName": "Lundi de Pâques",
        "name": "Easter Monday",
        "countryCode": "FR",
        "fixed": False,
        "global": True,
        "counties": None,
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-05-01",
        "localName": "Fête du Travail",
        "name": "Labour Day",
        "countryCode": "FR",
        "fixed": False,
        "global": True,
        "counties": None,
        "launchYear": None,
        "types": ["Public"],
    },
]

NEXT_WORLDWIDE_PAYLOAD = [
    {
        "date": "2027-01-04",
        "localName": "Viti i Ri",
        "name": "New Year's Day",
        "countryCode": "AL",
        "fixed": False,
        "global": True,
        "counties": None,
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-01-02",
        "localName": "Ամանոր",
        "name": "New Year's Day",
        "countryCode": "AM",
        "fixed": False,
        "global": True,
        "counties": None,
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-01-02",
        "localName": "Berchtoldstag",
        "name": "St. Berchtold's Day",
        "countryCode": "CH",
        "fixed": False,
        "global": False,
        "counties": ["CH-BE", "CH-FR"],
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-01-07",
        "localName": "Božić (za pravoslavce)",
        "name": "Christmas Day (Orthodox)",
        "countryCode": "BA",
        "fixed": False,
        "global": False,
        "counties": ["BA-SRP"],
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-01-06",
        "localName": "Reis",
        "name": "Epiphany",
        "countryCode": "AD",
        "fixed": False,
        "global": True,
        "counties": None,
        "launchYear": None,
        "types": ["Public"],
    },
]

NEXT_CA_PAYLOAD = [
    {
        "date": "2027-03-17",
        "localName": "Saint Patrick's Day",
        "name": "Saint Patrick's Day",
        "countryCode": "CA",
        "fixed": False,
        "global": False,
        "counties": ["CA-NL"],
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-02-15",
        "localName": "Louis Riel Day",
        "name": "Louis Riel Day",
        "countryCode": "CA",
        "fixed": False,
        "global": False,
        "counties": ["CA-MB"],
        "launchYear": None,
        "types": ["Public"],
    },
    {
        "date": "2027-02-15",
        "localName": "Islander Day",
        "name": "Islander Day",
        "countryCode": "CA",
        "fixed": False,
        "global": False,
        "counties": ["CA-PE"],
        "launchYear": None,
        "types": ["Public"],
    },
]

LONG_WEEKEND_CA_PAYLOAD = [
    {
        "startDate": "2027-01-01",
        "endDate": "2027-01-03",
        "dayCount": 3,
        "needBridgeDay": False,
        "bridgeDays": [],
    },
    {
        "startDate": "2027-07-01",
        "endDate": "2027-07-04",
        "dayCount": 4,
        "needBridgeDay": True,
        "bridgeDays": ["2027-07-02"],
    },
    {
        "startDate": "2027-03-26",
        "endDate": "2027-03-28",
        "dayCount": 3,
        "needBridgeDay": False,
        "bridgeDays": [],
    },
    {
        "startDate": "2027-09-30",
        "endDate": "2027-10-03",
        "dayCount": 4,
        "needBridgeDay": True,
        "bridgeDays": ["2027-10-01"],
    },
]


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=20):
        self.calls.append({"url": url, "timeout": timeout})
        matches = [(fragment, payload) for fragment, payload in self.routes if fragment in url]
        if not matches:
            raise AssertionError(f"unexpected request: {url}")
        _fragment, payload = max(matches, key=lambda item: len(item[0]))
        if isinstance(payload, BaseException):
            raise payload
        if callable(payload):
            payload = payload(url)
        return payload


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        [
            "holiday_status",
            "holiday_countries",
            "holiday_list",
            "holiday_next",
            "holiday_long_weekend",
        ]
    )
    for tool in module.plugin.tools:
        assert tool.toolset == "holiday"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: holiday-desk" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/holiday-desk"
        in text
    )
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [
        line.strip()[2:].strip()
        for line in block.splitlines()
        if line.strip().startswith("- ")
    ]
    assert sorted(declared) == names
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "request_timeout_seconds:" in text
    assert "date.nager.at" in text
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "holiday",
        "holiday status",
        "holiday countries",
        "holiday list",
        "holiday next",
        "holiday long-weekend",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_endpoints_limits_caveats_no_network(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "holiday-desk"
    assert result["keyless"] is True
    assert result["api_base"] == "https://date.nager.at/api/v3"
    assert result["timeout_seconds"] == 20
    assert result["limits"] == {
        "year_min": 2020,
        "year_max": 2035,
        "countries_limit_max": 200,
        "next_limit_max": 10,
        "query_max_chars": 100,
    }
    sources = result["sources"]
    assert sources["countries"].endswith("/AvailableCountries")
    assert sources["list"].endswith("/PublicHolidays/{year}/{country}")
    assert sources["next_worldwide"].endswith("/NextPublicHolidaysWorldwide")
    assert sources["next_country"].endswith("/NextPublicHolidays/{country}")
    assert sources["long_weekend"].endswith("/LongWeekend/{year}/{country}")
    caveats = " ".join(result["caveats"]).lower()
    assert "community-maintained" in caveats
    assert "official" in caveats
    assert "global=false" in caveats
    assert "longweekend" in caveats
    assert "205" in result["coverage"]
    assert result["verified"] == "2027-01-02"
    notes = " ".join(result["verified_notes"])
    assert "205 entries" in notes
    assert "LongWeekend/2027/CA" in notes
    assert "HTTP 500" in notes
    assert "2020-2035" in notes

    custom = store.status(_services(tmp_path, request_timeout_seconds=45))
    assert custom["timeout_seconds"] == 45
    assert store.status(_services(tmp_path, request_timeout_seconds=999))["timeout_seconds"] == 120
    assert store.status(_services(tmp_path, request_timeout_seconds=0))["timeout_seconds"] == 5


# ── countries ─────────────────────────────────────────────────────────────────


def test_countries_sorted_filtered_and_limited(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("AvailableCountries", COUNTRIES_PAYLOAD)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.countries(_services(tmp_path))
    assert result["ok"] is True
    assert result["service"] == "countries"
    assert result["query"] is None
    assert result["limit"] == 200
    assert result["count"] == 8
    assert result["matched"] == 8
    assert result["total"] == 8
    assert [row["code"] for row in result["countries"]] == [
        "AL",
        "AD",
        "AI",
        "AG",
        "CA",
        "FR",
        "DE",
        "US",
    ]
    assert result["countries"][0] == {"code": "AL", "name": "Albania"}
    assert result["countries"][4] == {"code": "CA", "name": "Canada"}
    assert "note" not in result
    assert fake.calls[0]["timeout"] == 20

    by_name = store.countries(_services(tmp_path), query="can")
    assert by_name["query"] == "can"
    assert by_name["countries"] == [{"code": "CA", "name": "Canada"}]
    assert by_name["matched"] == 1
    assert by_name["total"] == 8

    by_code = store.countries(_services(tmp_path), query="ca")
    assert by_code["countries"] == [{"code": "CA", "name": "Canada"}]

    by_code_exact = store.countries(_services(tmp_path), query="AG")
    assert by_code_exact["countries"] == [
        {"code": "AG", "name": "Antigua and Barbuda"}
    ]
    # A query is a substring of the name OR an exact code, so "AD" matches Andorra by
    # code and Canada by the "ad" inside "Canada".
    by_code_and_name = store.countries(_services(tmp_path), query="AD")
    assert [row["code"] for row in by_code_and_name["countries"]] == ["AD", "CA"]

    by_shared = store.countries(_services(tmp_path), query="and")
    assert [row["code"] for row in by_shared["countries"]] == ["AD", "AG"]

    none = store.countries(_services(tmp_path), query="Zzz")
    assert none["count"] == 0
    assert none["matched"] == 0
    assert "no nager.date country matched" in none["note"].lower()

    limited = store.countries(_services(tmp_path), limit=3)
    assert limited["count"] == 3
    assert limited["matched"] == 8
    assert limited["total"] == 8
    assert [row["code"] for row in limited["countries"]] == ["AL", "AD", "AI"]
    assert "showing 3 of 8" in limited["note"].lower()


def test_countries_malformed_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    payload = [
        {"countryCode": "", "name": "Bad"},
        {"countryCode": "ZZ"},
        "nope",
        {"countryCode": "ca", "name": "Canada"},
        {"countryCode": "CA", "name": "Canada"},
    ]
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("AvailableCountries", payload)]))
    result = store.countries(services)
    assert result["countries"] == [{"code": "CA", "name": "Canada"}]
    assert result["total"] == 1

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("AvailableCountries", {"not": "a list"})])
    )
    error = tools.handle_countries(services, tools.CountriesParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"

    for bad_limit in (0, 201, -5):
        error = tools.handle_countries(services, tools.CountriesParams(limit=bad_limit))
        assert isinstance(error, ToolError), bad_limit
        assert error.details["reason"] == "invalid_limit", bad_limit
    for bad_query in ("q" * 101, "bad\x00query"):
        error = tools.handle_countries(services, tools.CountriesParams(query=bad_query))
        assert isinstance(error, ToolError), bad_query
        assert error.details["reason"] == "invalid_query", bad_query
    with pytest.raises(store.HolidayError) as info:
        store.countries(services, limit=True)
    assert info.value.reason == "invalid_limit"
    with pytest.raises(store.HolidayError) as info:
        store.countries(services, limit=2.5)
    assert info.value.reason == "invalid_limit"
    with pytest.raises(store.HolidayError) as info:
        store.countries(services, query=123)
    assert info.value.reason == "invalid_query"
    # Blank query behaves like no filter.
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("AvailableCountries", payload)]))
    assert store.countries(services, query="  ")["query"] is None


# ── list ──────────────────────────────────────────────────────────────────────


def test_list_normalizes_sorts_and_defaults_year(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/PublicHolidays/2027/CA", CA_2027_PAYLOAD)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.list_holidays(_services(tmp_path), " ca ", year=2027)
    assert fake.calls[0]["url"] == "https://date.nager.at/api/v3/PublicHolidays/2027/CA"
    assert fake.calls[0]["timeout"] == 20
    assert result["ok"] is True
    assert result["service"] == "list"
    assert result["country"] == "CA"
    assert result["year"] == 2027
    assert result["count"] == 6
    assert result["regional_count"] == 3
    assert [row["date"] for row in result["holidays"]] == [
        "2027-01-01",
        "2027-02-15",
        "2027-02-15",
        "2027-07-01",
        "2027-12-25",
        "2027-12-26",
    ]
    assert [row["name"] for row in result["holidays"]] == [
        "New Year's Day",
        "Family Day",
        "Louis Riel Day",
        "Canada Day",
        "Christmas Day",
        "St. Stephen's Day",
    ]
    first = result["holidays"][0]
    assert first == {
        "date": "2027-01-01",
        "name": "New Year's Day",
        "local_name": "New Year's Day",
        "global": True,
        "types": ["Public"],
    }
    family = result["holidays"][1]
    assert family["global"] is False
    assert family["counties"] == ["CA-AB", "CA-BC", "CA-NB", "CA-ON", "CA-SK"]
    assert "fixed" not in family and "launchYear" not in family
    boxing = result["holidays"][-1]
    assert boxing["name"] == "St. Stephen's Day"
    assert boxing["local_name"] == "Boxing Day"
    assert boxing["global"] is False
    assert "regional/local" in result["note"].lower()

    # Default year is the current UTC year.
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    defaulted = store.list_holidays(_services(tmp_path), "CA")
    assert defaulted["year"] == 2027

    # Distinct localName is preserved (France).
    fr_fake = FakeFetcher([("/PublicHolidays/2027/FR", FR_2027_PAYLOAD)])
    monkeypatch.setattr(store, "fetch_json", fr_fake)
    fr = store.list_holidays(_services(tmp_path), "FR", year=2027)
    assert fr["regional_count"] == 0
    assert "note" not in fr
    assert fr["holidays"][0]["local_name"] == "Jour de l'an"
    assert fr["holidays"][1]["name"] == "Easter Monday"
    assert fr["holidays"][1]["local_name"] == "Lundi de Pâques"


def test_list_validation_empty_malformed_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    for bad_country in ("", "USA", "U1", "ca-1"):
        error = tools.handle_list(services, tools.ListParams(country=bad_country, year=2027))
        assert isinstance(error, ToolError), bad_country
        assert error.details["reason"] == "invalid_country", bad_country
    with pytest.raises(Exception):
        tools.ListParams(country=12, year=2027)
    for bad_year in (2019, 2036, 0, -1):
        error = tools.handle_list(services, tools.ListParams(country="CA", year=bad_year))
        assert isinstance(error, ToolError), bad_year
        assert error.details["reason"] == "invalid_year", bad_year
    for bad in (True, 2027.5, "year"):
        with pytest.raises(store.HolidayError) as info:
            store.list_holidays(services, "CA", year=bad)
        assert info.value.reason == "invalid_year"

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/PublicHolidays/2027/CA", [])]))
    empty = store.list_holidays(services, "CA", year=2027)
    assert empty["count"] == 0
    assert empty["regional_count"] == 0
    assert "no public holidays" in empty["note"].lower()

    mixed = [
        {"date": "bad-date", "name": "Broken", "countryCode": "CA"},
        {"date": "2027-01-01", "name": ""},
        "nope",
        {"date": "2027-01-01", "name": "Kept", "types": ["Public", "Bank"]},
    ]
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/PublicHolidays/2027/CA", mixed)]))
    result = store.list_holidays(services, "CA", year=2027)
    assert result["count"] == 1
    assert result["holidays"] == [
        {"date": "2027-01-01", "name": "Kept", "types": ["Public", "Bank"]}
    ]

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("/PublicHolidays/2027/CA", {"data": []})])
    )
    error = tools.handle_list(services, tools.ListParams(country="CA", year=2027))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"

    unknown = store.HolidayError(
        "Nager.Date request failed (HTTP 404): The country code provided is invalid or "
        "not recognized.",
        reason="not_found",
        status=404,
    )
    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("/PublicHolidays/2027/XX", unknown)])
    )
    error = tools.handle_list(services, tools.ListParams(country="XX", year=2027))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "not_found", "status": 404}
    assert "not recognized" in error.message


# ── next ──────────────────────────────────────────────────────────────────────


def test_next_worldwide_sorted_named_and_limited(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/NextPublicHolidaysWorldwide", NEXT_WORLDWIDE_PAYLOAD),
            ("/AvailableCountries", COUNTRIES_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.next_holidays(_services(tmp_path), limit=3)
    assert [call["url"] for call in fake.calls] == [
        "https://date.nager.at/api/v3/NextPublicHolidaysWorldwide",
        "https://date.nager.at/api/v3/AvailableCountries",
    ]
    assert fake.calls[0]["timeout"] == 20
    assert result["ok"] is True
    assert result["service"] == "next"
    assert result["scope"] == "worldwide"
    assert result["country"] is None
    assert result["limit"] == 3
    assert result["count"] == 3
    assert result["total"] == 5
    assert [row["date"] for row in result["holidays"]] == [
        "2027-01-02",
        "2027-01-02",
        "2027-01-04",
    ]
    assert [row["country_code"] for row in result["holidays"]] == ["AM", "CH", "AL"]
    am = result["holidays"][0]
    assert am == {
        "date": "2027-01-02",
        "name": "New Year's Day",
        "local_name": "Ամանոր",
        "global": True,
        "types": ["Public"],
        "country_code": "AM",
    }
    # AM is not in the trimmed fixture list, so no country_name is attached.
    assert "country_name" not in am
    ch = result["holidays"][1]
    assert ch["country_code"] == "CH"
    assert ch["global"] is False
    assert ch["counties"] == ["CH-BE", "CH-FR"]
    al = result["holidays"][2]
    assert al["country_code"] == "AL"
    assert al["country_name"] == "Albania"
    assert al["local_name"] == "Viti i Ri"
    assert "showing the first 3 of 5" in result["note"].lower()


def test_next_country_specific_and_name_map(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/NextPublicHolidays/CA", NEXT_CA_PAYLOAD),
            ("/AvailableCountries", COUNTRIES_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.next_holidays(_services(tmp_path), country="ca")
    assert fake.calls[0]["url"] == "https://date.nager.at/api/v3/NextPublicHolidays/CA"
    assert result["scope"] == "country"
    assert result["country"] == "CA"
    assert result["count"] == 3
    assert result["total"] == 3
    assert "note" not in result
    assert [row["date"] for row in result["holidays"]] == [
        "2027-02-15",
        "2027-02-15",
        "2027-03-17",
    ]
    assert [row["name"] for row in result["holidays"]] == [
        "Islander Day",
        "Louis Riel Day",
        "Saint Patrick's Day",
    ]
    for row in result["holidays"]:
        assert row["country_code"] == "CA"
        assert row["country_name"] == "Canada"


def test_next_country_name_best_effort(tmp_path, monkeypatch):
    store = submodule("store")
    down = store.HolidayError("Nager.Date request failed (network error): down", reason="network_error")
    fake = FakeFetcher(
        [
            ("/NextPublicHolidaysWorldwide", NEXT_WORLDWIDE_PAYLOAD),
            ("/AvailableCountries", down),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.next_holidays(_services(tmp_path))
    assert result["count"] == 5
    assert all("country_name" not in row for row in result["holidays"])


def test_next_errors_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    for bad_limit in (0, 11, -1):
        error = tools.handle_next(services, tools.NextParams(limit=bad_limit))
        assert isinstance(error, ToolError), bad_limit
        assert error.details["reason"] == "invalid_limit", bad_limit
    error = tools.handle_next(services, tools.NextParams(country="USA"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_country"

    # Unknown country: NextPublicHolidays returns 404; AvailableCountries confirms absence.
    unknown = store.HolidayError(
        "Nager.Date request failed (HTTP 404): Not Found",
        reason="not_found",
        status=404,
    )
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                ("/NextPublicHolidays/XX", unknown),
                ("/AvailableCountries", COUNTRIES_PAYLOAD),
            ]
        ),
    )
    error = tools.handle_next(services, tools.NextParams(country="XX"))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "not_found", "status": 404}
    assert "Unknown Nager.Date country code" in error.message

    # Unknown country returning HTTP 500 with an empty body (observed live for XX).
    empty_500 = store.HolidayError(
        "Nager.Date request failed (HTTP 500): request failed",
        reason="http_error",
        status=500,
    )
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                ("/NextPublicHolidays/XX", empty_500),
                ("/AvailableCountries", COUNTRIES_PAYLOAD),
            ]
        ),
    )
    error = tools.handle_next(services, tools.NextParams(country="XX"))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "not_found", "status": 404}

    # Known country returning HTTP 500 stays a provider error.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                ("/NextPublicHolidays/CA", empty_500),
                ("/AvailableCountries", COUNTRIES_PAYLOAD),
            ]
        ),
    )
    error = tools.handle_next(services, tools.NextParams(country="CA"))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "provider_error", "status": 500}
    assert "could not return upcoming holidays" in error.message

    # If the country list is also unavailable, the original error propagates.
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                ("/NextPublicHolidays/XX", empty_500),
                ("/AvailableCountries", store.HolidayError("network down", reason="network_error")),
            ]
        ),
    )
    error = tools.handle_next(services, tools.NextParams(country="XX"))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "http_error", "status": 500}

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                ("/NextPublicHolidaysWorldwide", {"not": "a list"}),
                ("/AvailableCountries", COUNTRIES_PAYLOAD),
            ]
        ),
    )
    error = tools.handle_next(services, tools.NextParams())
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                ("/NextPublicHolidaysWorldwide", []),
                ("/AvailableCountries", COUNTRIES_PAYLOAD),
            ]
        ),
    )
    empty = store.next_holidays(services)
    assert empty["count"] == 0
    assert "no upcoming holidays" in empty["note"].lower()


# ── long weekend ──────────────────────────────────────────────────────────────


def test_long_weekend_normalizes_sorts_and_bridge_days(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("/LongWeekend/2027/CA", LONG_WEEKEND_CA_PAYLOAD)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.long_weekend(_services(tmp_path), "ca", year=2027)
    assert fake.calls[0]["url"] == "https://date.nager.at/api/v3/LongWeekend/2027/CA"
    assert result["ok"] is True
    assert result["service"] == "long_weekend"
    assert result["country"] == "CA"
    assert result["year"] == 2027
    assert result["count"] == 4
    assert [row["start_date"] for row in result["long_weekends"]] == [
        "2027-01-01",
        "2027-03-26",
        "2027-07-01",
        "2027-09-30",
    ]
    assert result["long_weekends"][0] == {
        "start_date": "2027-01-01",
        "end_date": "2027-01-03",
        "day_count": 3,
        "need_bridge_day": False,
        "bridge_days": [],
    }
    bridge = result["long_weekends"][2]
    assert bridge == {
        "start_date": "2027-07-01",
        "end_date": "2027-07-04",
        "day_count": 4,
        "need_bridge_day": True,
        "bridge_days": ["2027-07-02"],
    }
    assert "note" not in result

    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    defaulted = store.long_weekend(_services(tmp_path), "CA")
    assert defaulted["year"] == 2027


def test_long_weekend_validation_empty_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    for bad_country in ("", "CAN", "1A"):
        error = tools.handle_long_weekend(
            services, tools.LongWeekendParams(country=bad_country, year=2027)
        )
        assert isinstance(error, ToolError), bad_country
        assert error.details["reason"] == "invalid_country", bad_country
    with pytest.raises(Exception):
        tools.LongWeekendParams(country=12, year=2027)
    for bad_year in (2019, 2036):
        error = tools.handle_long_weekend(
            services, tools.LongWeekendParams(country="CA", year=bad_year)
        )
        assert isinstance(error, ToolError), bad_year
        assert error.details["reason"] == "invalid_year", bad_year

    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/LongWeekend/2027/CA", [])]))
    empty = store.long_weekend(services, "CA", year=2027)
    assert empty["count"] == 0
    assert "no long-weekend suggestions" in empty["note"].lower()

    mixed = [
        {"startDate": "bad", "endDate": "2027-01-03", "dayCount": 3},
        {"startDate": "2027-05-01", "endDate": "2027-05-03", "dayCount": "3", "needBridgeDay": "yes", "bridgeDays": ["bad", "2027-05-02"]},
        "nope",
    ]
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("/LongWeekend/2027/CA", mixed)]))
    result = store.long_weekend(services, "CA", year=2027)
    assert result["long_weekends"] == [
        {
            "start_date": "2027-05-01",
            "end_date": "2027-05-03",
            "day_count": 3,
            "need_bridge_day": False,
            "bridge_days": ["2027-05-02"],
        }
    ]

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("/LongWeekend/2027/CA", {"data": []})])
    )
    error = tools.handle_long_weekend(
        services, tools.LongWeekendParams(country="CA", year=2027)
    )
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"

    unknown = store.HolidayError(
        "Nager.Date request failed (HTTP 404): Not Found",
        reason="not_found",
        status=404,
    )
    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("/LongWeekend/2027/XX", unknown)])
    )
    error = tools.handle_long_weekend(
        services, tools.LongWeekendParams(country="XX", year=2027)
    )
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "not_found", "status": 404}


# ── handlers and hosts ────────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_countries(services, tools.CountriesParams()),
        tools.handle_list(services, tools.ListParams(country="CA", year=2027)),
        tools.handle_next(services, tools.NextParams()),
        tools.handle_long_weekend(
            services, tools.LongWeekendParams(country="CA", year=2027)
        ),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    status = tools.handle_status(services)
    assert isinstance(status, dict) and status["ok"] is True


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/AvailableCountries", COUNTRIES_PAYLOAD),
            ("/PublicHolidays/2027/CA", CA_2027_PAYLOAD),
            ("/NextPublicHolidaysWorldwide", NEXT_WORLDWIDE_PAYLOAD),
            ("/LongWeekend/2027/CA", LONG_WEEKEND_CA_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="holiday-desk") as host:
        status = host.call_tool("holiday_status", {})
        assert status["keyless"] is True
        countries = host.call_tool("holiday_countries", {"query": "can"})
        assert countries["countries"] == [{"code": "CA", "name": "Canada"}]
        listed = host.call_tool("holiday_list", {"country": "CA", "year": 2027})
        assert listed["count"] == 6
        upcoming = host.call_tool("holiday_next", {"limit": 3})
        assert upcoming["count"] == 3
        weekend = host.call_tool(
            "holiday_long_weekend", {"country": "CA", "year": 2027}
        )
        assert weekend["count"] == 4

        tool_error = host.call_tool("holiday_list", {"country": "CA", "year": 2036})
        assert isinstance(tool_error, ToolError)
        assert tool_error.details["reason"] == "invalid_year"
        tool_error = host.call_tool("holiday_next", {"limit": 99})
        assert isinstance(tool_error, ToolError)
        assert tool_error.details["reason"] == "invalid_limit"
        with pytest.raises(ArgumentError):
            host.call_tool("holiday_list", {"country": "CA", "year": "2027"})
        with pytest.raises(ArgumentError):
            host.call_tool("holiday_countries", {"bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("holiday_status", {"bogus": True})


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_commands_and_error_paths(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/AvailableCountries", COUNTRIES_PAYLOAD),
            ("/PublicHolidays/2027/CA", CA_2027_PAYLOAD),
            ("/NextPublicHolidaysWorldwide", NEXT_WORLDWIDE_PAYLOAD),
            ("/LongWeekend/2027/CA", LONG_WEEKEND_CA_PAYLOAD),
            (
                "/PublicHolidays/2027/XX",
                store.HolidayError(
                    "Nager.Date request failed (HTTP 404): The country code provided is "
                    "invalid or not recognized.",
                    reason="not_found",
                    status=404,
                ),
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="holiday-desk") as host:
        root = host.run_command("holiday", {})
        assert root.status == 0
        assert "Usage: eva holiday status" in root.text

        status_text = host.run_command("holiday status", {})
        assert status_text.status == 0
        assert "Holiday desk: Nager.Date v3" in status_text.text
        assert "community-maintained" in status_text.text
        status_json = host.run_command("holiday status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["plugin"] == "holiday-desk"

        countries_text = host.run_command("holiday countries", ["canada"])
        assert countries_text.status == 0
        assert "CA — Canada" in countries_text.text
        countries_json = host.run_command(
            "holiday countries", {"query": "can", "limit": 10, "json": True}
        )
        assert countries_json.status == 0
        assert json.loads(countries_json.text)["countries"] == [
            {"code": "CA", "name": "Canada"}
        ]

        list_text = host.run_command("holiday list", ["CA", "--year", "2027"])
        assert list_text.status == 0
        assert "Public holidays for CA 2027: 6 (3 regional)" in list_text.text
        assert "New Year's Day" in list_text.text
        assert "St. Stephen's Day (Boxing Day)" in list_text.text
        list_json = host.run_command(
            "holiday list", {"country": "CA", "year": 2027, "json": True}
        )
        assert list_json.status == 0
        payload = json.loads(list_json.text)
        assert payload["count"] == 6
        assert payload["regional_count"] == 3

        next_text = host.run_command("holiday next", {"limit": 3})
        assert next_text.status == 0
        assert "Upcoming holidays (worldwide): 3 shown of 5" in next_text.text
        assert "Albania" in next_text.text
        next_json = host.run_command("holiday next", {"limit": 3, "json": True})
        assert next_json.status == 0
        assert json.loads(next_json.text)["count"] == 3

        weekend_text = host.run_command(
            "holiday long-weekend", ["CA", "--year", "2027"]
        )
        assert weekend_text.status == 0
        assert "Long weekends for CA 2027: 4" in weekend_text.text
        assert "bridge day: 2027-07-02" in weekend_text.text
        weekend_json = host.run_command(
            "holiday long-weekend", {"country": "CA", "year": 2027, "json": True}
        )
        assert weekend_json.status == 0
        assert json.loads(weekend_json.text)["count"] == 4

        missing = host.run_command("holiday list", ["XX", "--year", "2027"])
        assert missing.status == 1
        assert missing.text.startswith("✗")
        bad_year = host.run_command("holiday list", ["CA", "--year", "2036"])
        assert bad_year.status == 1
        assert bad_year.text.startswith("✗")
        bad_country = host.run_command("holiday countries", {"query": "q" * 101})
        assert bad_country.status == 1
        assert bad_country.text.startswith("✗")
        bad_limit = host.run_command("holiday next", {"limit": 99})
        assert bad_limit.status == 1
        assert bad_limit.text.startswith("✗")


def test_cli_catches_unexpected_exceptions(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    cli = submodule("cli")
    services = FakeServices(profile_home=tmp_path, settings={})

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    with TestHost(module.plugin, services=services, plugin_id="holiday-desk") as host:
        result = host.run_command("holiday countries", {})
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text

    monkeypatch.setattr(
        cli,
        "status",
        lambda services: (_ for _ in ()).throw(RuntimeError("status boom")),
    )
    services2 = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services2, plugin_id="holiday-desk") as host:
        result = host.run_command("holiday status", {})
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text
