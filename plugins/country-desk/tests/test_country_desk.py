"""Country Desk tests: manifest, normalization, lookup, search, postal (offline)."""

from __future__ import annotations

import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from country_desk_test_support import ROOT, load_package, submodule


def _country(**overrides):
    base = {
        "name": {"common": "Testland", "official": "Republic of Testland"},
        "cca2": "TL",
        "cca3": "TLD",
        "ccn3": "999",
        "capital": ["Testville"],
        "region": "Europe",
        "subregion": "Test Subregion",
        "population": 1234567,
        "area": 12345,
        "languages": {"eng": "English"},
        "currencies": {"TLD": {"name": "Testland dollar", "symbol": "$"}},
        "timezones": ["UTC+00:00"],
        "borders": ["FRA"],
        "flags": {
            "png": "https://flagcdn.com/w320/tl.png",
            "svg": "https://flagcdn.com/tl.svg",
        },
        "maps": {
            "googleMaps": "https://goo.gl/maps/tl",
            "openStreetMaps": "https://www.openstreetmap.org/relation/1",
        },
        "latlng": [10, 20],
        "idd": {"root": "+9", "suffixes": ["99"]},
        "car": {"signs": ["TL"], "side": "right"},
    }
    base.update(overrides)
    return base


CANADA = _country(
    name={"common": "Canada", "official": "Canada"},
    cca2="CA",
    cca3="CAN",
    ccn3="124",
    capital=["Ottawa"],
    region="Americas",
    subregion="North America",
    population=41651653,
    area=9984670,
    languages={"fra": "French", "eng": "English"},
    currencies={"CAD": {"name": "Canadian dollar", "symbol": "$"}},
    timezones=["UTC-08:00", "UTC-07:00", "UTC-05:00"],
    borders=["USA"],
    flags={"png": "https://flagcdn.com/w320/ca.png", "svg": "https://flagcdn.com/ca.svg"},
    maps={
        "googleMaps": "https://goo.gl/maps/ca",
        "openStreetMaps": "https://www.openstreetmap.org/relation/1428125",
    },
    latlng=[60, -95],
    idd={"root": "+1", "suffixes": [""]},
    car={"signs": ["CDN"], "side": "right"},
)

UNITED_STATES = _country(
    name={"common": "United States", "official": "United States of America"},
    cca2="US",
    cca3="USA",
    ccn3="840",
    capital=["Washington, D.C."],
    region="Americas",
    subregion="North America",
    population=340000000,
    area=9372610,
    languages={"eng": "English"},
    currencies={"USD": {"name": "United States dollar", "symbol": "$"}},
    timezones=["UTC-12:00", "UTC-05:00"],
    borders=["CAN", "MEX"],
    flags={"png": "https://flagcdn.com/w320/us.png", "svg": "https://flagcdn.com/us.svg"},
    maps={"googleMaps": "https://goo.gl/maps/us"},
    latlng=[38, -97],
    idd={"root": "+1", "suffixes": ["201", "202", "203"]},
)

FRANCE = _country(
    name={"common": "France", "official": "French Republic"},
    cca2="FR",
    cca3="FRA",
    ccn3="250",
    capital=["Paris"],
    region="Europe",
    subregion="Western Europe",
    population=68000000,
    area=551695,
    languages={"fra": "French"},
    currencies={"EUR": {"name": "Euro", "symbol": "€"}},
    timezones=["UTC+01:00"],
    borders=["AND", "BEL", "DEU", "ESP", "ITA", "LUX", "MCO", "CHE"],
    flags={"png": "https://flagcdn.com/w320/fr.png", "svg": "https://flagcdn.com/fr.svg"},
    maps={"googleMaps": "https://goo.gl/maps/fr"},
    latlng=[46, 2],
    idd={"root": "+3", "suffixes": ["3"]},
    car={"signs": ["F"], "side": "right"},
)

CURACAO = _country(
    name={"common": "Curaçao", "official": "Country of Curaçao"},
    cca2="CW",
    cca3="CUW",
    ccn3="531",
    capital=["Willemstad"],
    region="Americas",
    subregion="Caribbean",
    population=155014,
    area=444,
    languages={"nld": "Dutch", "pap": "Papiamento"},
    currencies={"ANG": {"name": "Netherlands Antillean guilder", "symbol": "ƒ"}},
    timezones=["UTC-04:00"],
    borders=[],
    flags={"png": "https://flagcdn.com/w320/cw.png", "svg": "https://flagcdn.com/cw.svg"},
    maps={"googleMaps": "https://goo.gl/maps/cw"},
    latlng=[12.116667, -68.933333],
    idd={"root": "+5", "suffixes": ["99"]},
)

GUINEA = _country(
    name={"common": "Guinea", "official": "Republic of Guinea"},
    cca2="GN",
    cca3="GIN",
    ccn3="324",
    capital=["Conakry"],
    region="Africa",
    subregion="Western Africa",
    population=13100000,
    area=245857,
    languages={"fra": "French"},
    currencies={"GNF": {"name": "Guinean franc", "symbol": "Fr"}},
    timezones=["UTC+00:00"],
    borders=["CIV", "GNB", "LBR", "MLI", "SEN", "SLE"],
    flags={"png": "https://flagcdn.com/w320/gn.png", "svg": "https://flagcdn.com/gn.svg"},
    maps={"googleMaps": "https://goo.gl/maps/gn"},
    latlng=[11, -10],
    idd={"root": "+2", "suffixes": ["24"]},
)

GUINEA_BISSAU = _country(
    name={"common": "Guinea-Bissau", "official": "Republic of Guinea-Bissau"},
    cca2="GW",
    cca3="GNB",
    ccn3="624",
    capital=["Bissau"],
    region="Africa",
    subregion="Western Africa",
    population=2100000,
    area=36125,
    languages={"por": "Portuguese"},
    currencies={"XOF": {"name": "West African CFA franc", "symbol": "Fr"}},
    timezones=["UTC+00:00"],
    borders=["GIN", "SEN"],
    flags={"png": "https://flagcdn.com/w320/gw.png", "svg": "https://flagcdn.com/gw.svg"},
    maps={"googleMaps": "https://goo.gl/maps/gw"},
    latlng=[12, -15],
    idd={"root": "+2", "suffixes": ["45"]},
)

PAPUA = _country(
    name={"common": "Papua New Guinea", "official": "Independent State of Papua New Guinea"},
    cca2="PG",
    cca3="PNG",
    ccn3="598",
    capital=["Port Moresby"],
    region="Oceania",
    subregion="Melanesia",
    population=10500000,
    area=462840,
    languages={"eng": "English", "tpi": "Tok Pisin"},
    currencies={"PGK": {"name": "Papua New Guinean kina", "symbol": "K"}},
    timezones=["UTC+10:00"],
    borders=["IDN"],
    flags={"png": "https://flagcdn.com/w320/pg.png", "svg": "https://flagcdn.com/pg.svg"},
    maps={"googleMaps": "https://goo.gl/maps/pg"},
    latlng=[-6, 147],
    idd={"root": "+6", "suffixes": ["75"]},
)

JAPAN = _country(
    name={"common": "Japan", "official": "Japan"},
    cca2="JP",
    cca3="JPN",
    ccn3="392",
    capital=["Tokyo"],
    region="Asia",
    subregion="Eastern Asia",
    population=123000000,
    area=377930,
    languages={"jpn": "Japanese"},
    currencies={"JPY": {"name": "Japanese yen", "symbol": "¥"}},
    timezones=["UTC+09:00"],
    borders=[],
    flags={"png": "https://flagcdn.com/w320/jp.png", "svg": "https://flagcdn.com/jp.svg"},
    maps={"googleMaps": "https://goo.gl/maps/jp"},
    latlng=[36, 138],
    idd={"root": "+8", "suffixes": ["1"]},
    car={"signs": ["J"], "side": "left"},
)

VATICAN = _country(
    name={"common": "Vatican City", "official": "Vatican City State"},
    cca2="VA",
    cca3="VAT",
    ccn3="336",
    capital=["Vatican City"],
    region="Europe",
    subregion="Southern Europe",
    population=825,
    area=0.44,
    languages={"ita": "Italian"},
    currencies={"EUR": {"name": "Euro", "symbol": "€"}},
    timezones=["UTC+01:00"],
    borders=["ITA"],
    flags={"png": "https://flagcdn.com/w320/va.png", "svg": "https://flagcdn.com/va.svg"},
    maps={"googleMaps": "https://goo.gl/maps/va"},
    latlng=[41.9, 12.45],
    idd={"root": "+3", "suffixes": ["906698", "79"]},
)

ANTARCTICA = {
    "name": {"common": "Antarctica", "official": "Antarctica"},
    "cca2": "AQ",
    "cca3": "ATA",
    "ccn3": "010",
    "capital": [],
    "region": "Antarctic",
    "population": 1000,
    "area": 14000000,
    "languages": {},
    "currencies": {},
    "timezones": ["UTC+01:00"],
    "borders": [],
    "latlng": [-90, 0],
    "idd": {"root": "", "suffixes": []},
    "car": {"side": "right"},
}

COUNTRIES = [
    CANADA,
    UNITED_STATES,
    FRANCE,
    CURACAO,
    GUINEA,
    GUINEA_BISSAU,
    PAPUA,
    JAPAN,
    VATICAN,
    ANTARCTICA,
]

POSTAL_US_90210 = {
    "country": "United States",
    "country abbreviation": "US",
    "post code": "90210",
    "places": [
        {
            "place name": "Beverly Hills",
            "longitude": "-118.4065",
            "latitude": "34.0901",
            "state": "California",
            "state abbreviation": "CA",
        }
    ],
}

POSTAL_US_HOLTSVILLE = {
    "country": "United States",
    "country abbreviation": "US",
    "post code": "00501",
    "places": [
        {
            "place name": "Holtsville",
            "longitude": "",
            "latitude": "not-a-number",
            "state": "New York",
            "state abbreviation": "NY",
        }
    ],
}

POSTAL_CA_M5V = {
    "country": "Canada",
    "country abbreviation": "CA",
    "post code": "M5V",
    "places": [
        {
            "place name": "Downtown Toronto (CN Tower / King and Spadina / Harbourfront West)",
            "longitude": "-79.3686",
            "latitude": "43.6525",
            "state": "Ontario",
            "state abbreviation": "ON",
        }
    ],
}

POSTAL_GB_SW1A = {
    "country": "Great Britain",
    "country abbreviation": "GB",
    "post code": "SW1A",
    "places": [
        {
            "place name": "Westminster Abbey",
            "longitude": "-0.1966",
            "latitude": "51.4841",
            "state": "England",
            "state abbreviation": "ENG",
        }
    ],
}

POSTAL_CZ_10000 = {
    "country": "Czech Republic",
    "country abbreviation": "CZ",
    "post code": "100 00",
    "places": [
        {
            "place name": "Praha 10-Vinohrady",
            "longitude": "14.4619",
            "latitude": "50.0036",
            "state": "Hlavní město Praha",
            "state abbreviation": "3100",
        },
        {
            "place name": "Vršovice",
            "longitude": "14.4619",
            "latitude": "50.0036",
            "state": "Hlavní město Praha",
            "state abbreviation": "3100",
        },
    ],
}

POSTAL_US_THREE = {
    "country": "United States",
    "country abbreviation": "US",
    "post code": "10001",
    "places": [
        {
            "place name": f"Place {index}",
            "longitude": "-73.99",
            "latitude": "40.75",
            "state": "New York",
            "state abbreviation": "NY",
        }
        for index in range(1, 4)
    ],
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=20):
        self.calls.append({"url": url, "timeout": timeout})
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {url}")


def _dataset_routes(*extra):
    return [("countriesV3.1.json", COUNTRIES), *extra]


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        ["country_status", "country_lookup", "country_search", "postal_lookup"]
    )
    for tool in module.plugin.tools:
        assert tool.toolset == "country"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: country-desk" in text
    assert "manifest_version: 2" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/country-desk"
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
    assert "tags:" in text
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "country",
        "country status",
        "country lookup",
        "country search",
        "country postal",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_sources_coverage_caveats_no_network(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "country-desk"
    assert result["keyless"] is True
    assert result["timeout_seconds"] == 20
    assert "countriesV3.1.json" in result["sources"]["countries"]
    assert "cdn.jsdelivr.net" in result["sources"]["countries_fallback"]
    assert "countries.version_deprecated" in result["sources"]["countries_legacy_api"]
    assert "requires an API key" in result["sources"]["countries_v5"]
    assert "api.zippopotam.us" in result["sources"]["postal"]
    assert result["coverage"]["postal_countries"] == 70
    assert "US" in result["coverage"]["postal_country_codes"]
    assert "CA" in result["coverage"]["postal_country_codes"]
    assert result["limits"]["search_max_limit"] == 50
    assert result["limits"]["search_default_limit"] == 20
    assert result["limits"]["postal_max_places"] == 50
    assert result["limits"]["max_body_bytes"] == 8 * 1024 * 1024
    assert result["verified"] == "2027-01-02"
    caveats = " ".join(result["caveats"]).lower()
    assert "not authoritative" in caveats or "not an official" in caveats
    assert "community" in caveats
    assert "zippopotam" in caveats
    assert any("countries.version_deprecated" in note for note in result["verified_notes"])
    assert any("401" in note for note in result["verified_notes"])
    assert any("70" in note for note in result["verified_notes"])
    assert any("urllib" in note for note in result["notes"])

    custom = store.status(_services(tmp_path, request_timeout_seconds=45))
    assert custom["timeout_seconds"] == 45
    assert store.status(_services(tmp_path, request_timeout_seconds=999))["timeout_seconds"] == 120
    assert store.status(_services(tmp_path, request_timeout_seconds=1))["timeout_seconds"] == 5
    assert store.status(_services(tmp_path, request_timeout_seconds="bad"))["timeout_seconds"] == 20


# ── lookup ────────────────────────────────────────────────────────────────────


def test_lookup_by_codes_normalizes_profile(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(_dataset_routes())
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)

    result = store.lookup(services, code="ca")
    assert result["ok"] is True
    assert result["service"] == "lookup"
    assert result["name"] == "Canada"
    assert result["official_name"] == "Canada"
    assert result["codes"] == {"cca2": "CA", "cca3": "CAN", "ccn3": "124"}
    assert result["capital"] == ["Ottawa"]
    assert result["region"] == "Americas"
    assert result["subregion"] == "North America"
    assert result["population"] == 41651653
    assert result["area_km2"] == 9984670
    assert result["languages"] == ["English", "French"]  # sorted
    assert result["currencies"] == [
        {"code": "CAD", "name": "Canadian dollar", "symbol": "$"}
    ]
    assert result["timezones"] == ["UTC-08:00", "UTC-07:00", "UTC-05:00"]
    assert result["borders"] == ["USA"]
    assert result["latlng"] == [60, -95]
    assert result["flag_png"] == "https://flagcdn.com/w320/ca.png"
    assert result["flag_svg"] == "https://flagcdn.com/ca.svg"
    assert result["map_url"] == "https://goo.gl/maps/ca"
    assert result["driving_side"] == "right"
    assert result["calling_code"] == "+1"
    assert result["source"] == "restcountries-dataset"
    assert result["source_url"] == store.DATASET_URL
    assert fake.calls[0]["timeout"] == 20

    # alpha-3 and numeric ccn3 codes resolve the same record
    assert store.lookup(services, code="CAN")["name"] == "Canada"
    assert store.lookup(services, code="124")["name"] == "Canada"
    # Calling-code derivations: root + single suffix, shared root, mixed suffix lengths
    assert store.lookup(services, code="FR")["calling_code"] == "+33"
    assert store.lookup(services, code="US")["calling_code"] == "+1"
    assert store.lookup(services, code="VA")["calling_code"] == "+379"
    assert store.lookup(services, code="CW")["calling_code"] == "+599"
    assert store.lookup(services, code="JP")["driving_side"] == "left"


def test_lookup_by_name_matching_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_dataset_routes()))
    services = _services(tmp_path)

    assert store.lookup(services, name="Canada")["name"] == "Canada"
    assert store.lookup(services, name="  canada  ")["name"] == "Canada"
    assert store.lookup(services, name="United States of America")["name"] == "United States"
    assert store.lookup(services, name="curacao")["name"] == "Curaçao"
    assert store.lookup(services, name="Republic of Guinea")["name"] == "Guinea"
    assert store.lookup(services, name="Guinea-Bissau")["name"] == "Guinea-Bissau"
    assert store.lookup(services, name="guinea")["name"] == "Guinea"

    error = pytest.raises(store.CountryError)
    with error as info:
        store.lookup(services, name="guin")
    assert info.value.reason == "ambiguous"
    assert "Guinea" in str(info.value) and "Papua New Guinea" in str(info.value)

    with pytest.raises(store.CountryError) as info:
        store.lookup(services, name="Atlantis")
    assert info.value.reason == "not_found"

    with pytest.raises(store.CountryError) as info:
        store.lookup(services, code="ZZ")
    assert info.value.reason == "not_found"

    with pytest.raises(store.CountryError) as info:
        store.lookup(services)
    assert info.value.reason == "invalid_input"

    with pytest.raises(store.CountryError) as info:
        store.lookup(services, code="CA", name="Canada")
    assert info.value.reason == "invalid_input"

    with pytest.raises(store.CountryError) as info:
        store.lookup(services, code="C1")
    assert info.value.reason == "invalid_code"

    with pytest.raises(store.CountryError) as info:
        store.lookup(services, name="   ")
    assert info.value.reason == "invalid_name"

    with pytest.raises(store.CountryError) as info:
        store.lookup(services, name="x" * 101)
    assert info.value.reason == "invalid_name"


def test_lookup_optional_fields_for_minimal_record(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_dataset_routes()))
    result = store.lookup(_services(tmp_path), code="AQ")
    assert result["name"] == "Antarctica"
    assert result["codes"] == {"cca2": "AQ", "cca3": "ATA", "ccn3": "010"}
    assert result["capital"] == []
    assert result["region"] == "Antarctic"
    assert "subregion" not in result
    assert result["population"] == 1000
    assert result["area_km2"] == 14000000
    assert result["languages"] == []
    assert result["currencies"] == []
    assert result["borders"] == []
    assert result["latlng"] == [-90, 0]
    assert result["driving_side"] == "right"
    for absent in ("flag_png", "flag_svg", "map_url", "calling_code"):
        assert absent not in result
    assert result["source_url"] == store.DATASET_URL


def test_lookup_dataset_fallback_and_malformed_payloads(tmp_path, monkeypatch):
    store = submodule("store")

    def fallback(url, timeout=20):
        if "raw.githubusercontent.com" in url:
            raise store.CountryError("primary down", reason="network_error")
        if "cdn.jsdelivr.net" in url:
            return COUNTRIES
        raise AssertionError(url)

    monkeypatch.setattr(store, "fetch_json", fallback)
    result = store.lookup(_services(tmp_path), code="FR")
    assert result["name"] == "France"
    assert result["source_url"] == store.DATASET_FALLBACK_URL

    monkeypatch.setattr(
        store,
        "fetch_json",
        lambda url, timeout=20: {"success": False, "errors": [{"message": "deprecated"}]},
    )
    with pytest.raises(store.CountryError) as info:
        store.lookup(_services(tmp_path), code="FR")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(store, "fetch_json", lambda url, timeout=20: [])
    with pytest.raises(store.CountryError) as info:
        store.lookup(_services(tmp_path), code="FR")
    assert info.value.reason == "invalid_response"


# ── search ────────────────────────────────────────────────────────────────────


def test_search_query_region_sorting_and_limit(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_dataset_routes()))
    services = _services(tmp_path)

    everything = store.search(services)
    assert everything["ok"] is True
    assert everything["service"] == "search"
    assert everything["query"] is None and everything["region"] is None
    assert everything["limit"] == 20
    assert everything["total_matched"] == 10
    names = [item["name"] for item in everything["results"]]
    assert names == sorted(
        [
            "Antarctica",
            "Canada",
            "Curaçao",
            "France",
            "Guinea",
            "Guinea-Bissau",
            "Japan",
            "Papua New Guinea",
            "United States",
            "Vatican City",
        ],
        key=store._fold,
    )
    canada = next(item for item in everything["results"] if item["cca2"] == "CA")
    assert canada == {
        "name": "Canada",
        "cca2": "CA",
        "cca3": "CAN",
        "capital": ["Ottawa"],
        "region": "Americas",
        "subregion": "North America",
        "population": 41651653,
    }

    guinea = store.search(services, query="guinea")
    assert guinea["count"] == 3
    assert guinea["total_matched"] == 3
    assert [item["name"] for item in guinea["results"]] == [
        "Guinea",
        "Guinea-Bissau",
        "Papua New Guinea",
    ]

    africa = store.search(services, region="  africa ")
    assert africa["count"] == 2
    assert [item["cca2"] for item in africa["results"]] == ["GN", "GW"]

    combined = store.search(services, query="guinea", region="Oceania")
    assert combined["count"] == 1
    assert combined["results"][0]["name"] == "Papua New Guinea"

    accent = store.search(services, query="curacao")
    assert [item["name"] for item in accent["results"]] == ["Curaçao"]

    states = store.search(services, query="states")
    assert [item["name"] for item in states["results"]] == ["United States"]

    limited = store.search(services, limit=2)
    assert limited["count"] == 2
    assert limited["total_matched"] == 10
    assert [item["name"] for item in limited["results"]] == ["Antarctica", "Canada"]

    none = store.search(services, query="zzzz")
    assert none["count"] == 0
    assert none["results"] == []
    assert "note" in none

    unknown_region = store.search(services, region="Atlantis")
    assert unknown_region["count"] == 0
    assert "note" in unknown_region


def test_search_validation_errors(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("validation must run before fetching")

    monkeypatch.setattr(store, "fetch_json", no_network)
    services = _services(tmp_path)
    for limit in (0, 51, -3, True, 2.5, "abc"):
        with pytest.raises(store.CountryError) as info:
            store.search(services, limit=limit)
        assert info.value.reason == "invalid_limit", limit
    for query in ("", "   ", 123, "x" * 101, "a\x00b"):
        with pytest.raises(store.CountryError) as info:
            store.search(services, query=query)
        assert info.value.reason == "invalid_query", query
    for region in ("", "  ", 5, "x" * 61, "a\x00b"):
        with pytest.raises(store.CountryError) as info:
            store.search(services, region=region)
        assert info.value.reason == "invalid_region", region


# ── postal ────────────────────────────────────────────────────────────────────


def test_postal_lookup_normalizes_places_and_urls(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("api.zippopotam.us/us/90210", POSTAL_US_90210),
            ("api.zippopotam.us/us/00501", POSTAL_US_HOLTSVILLE),
            ("api.zippopotam.us/ca/M5V", POSTAL_CA_M5V),
            ("api.zippopotam.us/gb/SW1A", POSTAL_GB_SW1A),
            ("api.zippopotam.us/cz/100%2000", POSTAL_CZ_10000),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)

    us = store.postal_lookup(services, "us", "90210")
    assert us["ok"] is True
    assert us["service"] == "postal"
    assert us["country"] == "United States"
    assert us["country_code"] == "US"
    assert us["postal_code"] == "90210"
    assert us["count"] == 1
    assert us["places"] == [
        {
            "name": "Beverly Hills",
            "state": "California",
            "state_abbr": "CA",
            "lat": 34.0901,
            "lon": -118.4065,
        }
    ]
    assert us["source_url"] == "https://api.zippopotam.us/us/90210"

    # Missing / non-numeric coordinates are omitted rather than guessed.
    holtsville = store.postal_lookup(services, "US", "00501")
    assert holtsville["places"] == [
        {"name": "Holtsville", "state": "New York", "state_abbr": "NY"}
    ]

    # Lowercase / padded inputs are normalised; URL path is lowercase country + quoted code.
    ca = store.postal_lookup(services, " ca ", " m5v ")
    assert ca["country"] == "Canada"
    assert ca["postal_code"] == "M5V"
    assert ca["places"][0]["name"].startswith("Downtown Toronto")
    assert ca["places"][0]["state"] == "Ontario"
    assert ca["places"][0]["state_abbr"] == "ON"
    assert ca["source_url"] == "https://api.zippopotam.us/ca/M5V"

    gb = store.postal_lookup(services, "GB", "sw1a")
    assert gb["country"] == "Great Britain"
    assert gb["postal_code"] == "SW1A"
    assert gb["places"][0]["state"] == "England"
    assert gb["places"][0]["state_abbr"] == "ENG"
    assert gb["places"][0]["lat"] == 51.4841
    assert gb["places"][0]["lon"] == -0.1966

    # Spaces inside a postal code are preserved and URL-encoded.
    cz = store.postal_lookup(services, "CZ", "100  00")
    assert cz["postal_code"] == "100 00"
    assert cz["count"] == 2
    assert cz["source_url"] == "https://api.zippopotam.us/cz/100%2000"
    assert fake.calls[-1]["url"] == "https://api.zippopotam.us/cz/100%2000"


def test_postal_cap_allowlist_validation_and_not_found(tmp_path, monkeypatch):
    store = submodule("store")
    assert len(store.POSTAL_COUNTRIES) == 70
    assert store.POSTAL_COUNTRIES["US"] == "United States"
    assert store.POSTAL_COUNTRIES["CA"] == "Canada"
    assert store.POSTAL_COUNTRIES["GB"] == "Great Britain"

    fake = FakeFetcher(
        [
            ("api.zippopotam.us/us/10001", POSTAL_US_THREE),
            (
                "api.zippopotam.us/us/00000",
                store.CountryError("HTTP 404", reason="not_found", status=404),
            ),
            (
                "api.zippopotam.us/us/99999",
                {"country": "United States", "post code": "99999", "places": []},
            ),
            ("api.zippopotam.us/us/88888", {"country": "United States"}),
            ("api.zippopotam.us/us/77777", []),
            (
                "api.zippopotam.us/us/66666",
                {"country": "United States", "places": [{"place name": ""}]},
            ),
            (
                "api.zippopotam.us/us/55555",
                store.CountryError("too many", reason="rate_limited", status=429),
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    monkeypatch.setattr(store, "MAX_POSTAL_PLACES", 2)
    services = _services(tmp_path)

    capped = store.postal_lookup(services, "US", "10001")
    assert capped["count"] == 2
    assert [place["name"] for place in capped["places"]] == ["Place 1", "Place 2"]
    assert "first 2 of 3" in capped["note"]

    # Country allowlist (case-insensitive input, but only listed codes pass).
    for bad in ("XX", "ZZ", "", "U", "USA", 12, None):
        with pytest.raises(store.CountryError) as info:
            store.postal_lookup(services, bad, "90210")
        assert info.value.reason == "invalid_country", bad

    for bad in ("", "   ", 90210, "x" * 17, "90210/../", "90_210", "90210-", "９０２１０"):
        with pytest.raises(store.CountryError) as info:
            store.postal_lookup(services, "US", bad)
        assert info.value.reason == "invalid_postal", bad

    with pytest.raises(store.CountryError) as info:
        store.postal_lookup(services, "US", "00000")
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert "00000" in str(info.value)

    with pytest.raises(store.CountryError) as info:
        store.postal_lookup(services, "US", "99999")
    assert info.value.reason == "not_found"

    with pytest.raises(store.CountryError) as info:
        store.postal_lookup(services, "US", "88888")
    assert info.value.reason == "invalid_response"

    with pytest.raises(store.CountryError) as info:
        store.postal_lookup(services, "US", "77777")
    assert info.value.reason == "invalid_response"

    with pytest.raises(store.CountryError) as info:
        store.postal_lookup(services, "US", "66666")
    assert info.value.reason == "not_found"

    with pytest.raises(store.CountryError) as info:
        store.postal_lookup(services, "US", "55555")
    assert info.value.reason == "rate_limited"


# ── tools through TestHost ────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        _dataset_routes(
            ("api.zippopotam.us/us/90210", POSTAL_US_90210),
            (
                "api.zippopotam.us/us/00000",
                store.CountryError("HTTP 404", reason="not_found", status=404),
            ),
        )
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="country-desk") as host:
        status = host.call_tool("country_status", {})
        assert status["keyless"] is True
        assert status["coverage"]["postal_countries"] == 70

        lookup = host.call_tool("country_lookup", {"code": "CA"})
        assert lookup["name"] == "Canada"
        assert lookup["codes"]["cca2"] == "CA"

        by_name = host.call_tool("country_lookup", {"name": "Canada"})
        assert by_name["codes"]["cca3"] == "CAN"

        found = host.call_tool(
            "country_search", {"query": "guinea", "region": "Africa", "limit": 5}
        )
        assert found["count"] == 2

        postal = host.call_tool(
            "postal_lookup", {"country_code": "US", "postal_code": "90210"}
        )
        assert postal["places"][0]["name"] == "Beverly Hills"

        both = host.call_tool("country_lookup", {"code": "CA", "name": "Canada"})
        assert isinstance(both, ToolError)
        assert both.details["reason"] == "invalid_input"

        missing = host.call_tool("country_lookup", {"code": "ZZ"})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "not_found"

        bad_postal = host.call_tool(
            "postal_lookup", {"country_code": "US", "postal_code": "00000"}
        )
        assert isinstance(bad_postal, ToolError)
        assert bad_postal.details["reason"] == "not_found"
        assert bad_postal.details["status"] == 404

        bad_country = host.call_tool(
            "postal_lookup", {"country_code": "XX", "postal_code": "90210"}
        )
        assert isinstance(bad_country, ToolError)
        assert bad_country.details["reason"] == "invalid_country"

        bad_limit = host.call_tool("country_search", {"limit": 99})
        assert isinstance(bad_limit, ToolError)
        assert bad_limit.details["reason"] == "invalid_limit"

        with pytest.raises(ArgumentError):
            host.call_tool("country_lookup", {"code": 123})
        with pytest.raises(ArgumentError):
            host.call_tool("country_search", {"limit": "10"})
        with pytest.raises(ArgumentError):
            host.call_tool("postal_lookup", {"country_code": "US"})
        with pytest.raises(ArgumentError):
            host.call_tool("country_status", {"bogus": True})


def test_tool_handlers_return_toolerror_for_store_and_unexpected_errors(tmp_path, monkeypatch):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)

    monkeypatch.setattr(
        store,
        "fetch_json",
        lambda url, timeout=20: (_ for _ in ()).throw(store.CountryError("gone", reason="not_found", status=404)),
    )
    error = tools.handle_lookup(services, tools.LookupParams(code="CA"))
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "not_found", "status": 404}

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_lookup(services, tools.LookupParams(code="CA")),
        tools.handle_search(services, tools.SearchParams(query="can")),
        tools.handle_postal(services, tools.PostalParams(country_code="US", postal_code="90210")),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    monkeypatch.setattr(tools, "_status", boom)
    status_error = tools.handle_status(services)
    assert isinstance(status_error, ToolError)
    assert status_error.details["reason"] == "internal_error"
