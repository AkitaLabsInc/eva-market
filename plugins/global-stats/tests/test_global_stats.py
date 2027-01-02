"""Global Stats: World Bank + WHO GHO shapes, errors, codespaces and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from global_stats_test_support import ROOT, load_package, submodule

USER_AGENT = "Eva Global Stats/0.1"
WB_COUNTRIES_URL = "https://api.worldbank.org/v2/country?format=json&per_page=300"

WB_COUNTRIES_PAYLOAD = [
    {"page": 1, "pages": 1, "per_page": "300", "total": 5},
    [
        {
            "id": "ABW",
            "iso2Code": "AW",
            "name": "Aruba",
            "region": {"id": "LCN", "value": "Latin America & Caribbean "},
            "incomeLevel": {"id": "HIC", "value": "High income"},
        },
        {
            "id": "CAN",
            "iso2Code": "CA",
            "name": "Canada",
            "region": {"id": "NAC", "value": "North America "},
            "incomeLevel": {"id": "HIC", "value": "High income"},
        },
        {
            "id": "AFE",
            "iso2Code": "ZH",
            "name": "Africa Eastern and Southern",
            "region": {"id": "NA", "value": "Aggregates"},
            "incomeLevel": {"id": "NA", "value": "Aggregates"},
        },
        {
            "id": "IND",
            "iso2Code": "IN",
            "name": "India",
            "region": {"id": "SAS", "value": "South Asia "},
            "incomeLevel": {"id": "LMC", "value": "Lower middle income"},
        },
        {
            "id": "XKX",
            "iso2Code": "XK",
            "name": "Kosovo",
            "region": {"value": ""},
            "incomeLevel": {"value": ""},
        },
    ],
]

WB_CATALOG_PAYLOAD = [
    {"page": 1, "pages": 296, "per_page": "3", "total": 29544},
    [
        {
            "id": "NY.GDP.MKTP.CD",
            "name": "GDP (current US$)",
            "topics": [{"id": "3", "value": "Economy & Growth "}],
        },
        {
            "id": "SP.POP.TOTL",
            "name": "Population, total",
            "topics": [{"id": "19", "value": "Climate Change"}, {"id": "8", "value": "Health "}],
        },
        {"id": "BAD", "name": ""},
    ],
]

WB_EXACT_GDP_PAYLOAD = [
    {"page": 1, "pages": 1, "per_page": "50", "total": 1},
    [
        {
            "id": "NY.GDP.MKTP.CD",
            "name": "GDP (current US$)",
            "topics": [{"id": "3", "value": "Economy & Growth "}],
        }
    ],
]

WB_INVALID_PAYLOAD = [
    {"message": [{"id": "120", "key": "Invalid value", "value": "The provided parameter value is not valid"}]}
]

WB_DATA_PAYLOAD = [
    {"page": 1, "pages": 1, "per_page": "5", "total": 4, "sourceid": "2", "lastupdated": "2026-12-16"},
    [
        {
            "indicator": {"id": "NY.GDP.MKTP.CD", "value": "GDP (current US$)"},
            "country": {"id": "CA", "value": "Canada"},
            "countryiso3code": "CAN",
            "date": "2024",
            "value": 2270076189683.46,
            "unit": "",
            "obs_status": "",
            "decimal": 0,
        },
        {
            "indicator": {"id": "NY.GDP.MKTP.CD", "value": "GDP (current US$)"},
            "country": {"id": "CA", "value": "Canada"},
            "countryiso3code": "CAN",
            "date": "2023",
            "value": 2196593836347.42,
            "unit": "",
            "obs_status": "E",
            "decimal": 0,
        },
        {
            "indicator": {"id": "NY.GDP.MKTP.CD", "value": "GDP (current US$)"},
            "country": {"id": "CA", "value": "Canada"},
            "countryiso3code": "CAN",
            "date": "2022",
            "value": None,
            "unit": "",
            "obs_status": "",
            "decimal": 0,
        },
        {
            "indicator": {"id": "NY.GDP.MKTP.CD", "value": "GDP (current US$)"},
            "country": {"id": "CA", "value": "Canada"},
            "countryiso3code": "CAN",
            "date": "2021",
            "value": 2000000000000,
            "unit": "",
            "obs_status": "",
            "decimal": 0,
        },
    ],
]

WB_EMPTY_DATA_PAYLOAD = [
    {"page": 0, "pages": 0, "per_page": 0, "total": 0, "sourceid": None, "lastupdated": None},
    None,
]

WHO_INDICATORS_PAYLOAD = {
    "@odata.context": "https://ghoapi.azureedge.net/api/$metadata#Indicator(IndicatorCode,IndicatorName)",
    "value": [
        {"IndicatorCode": "WHOSIS_000001", "IndicatorName": "Life expectancy at birth (years)"},
        {"IndicatorCode": "WHOSIS_000015", "IndicatorName": "Life expectancy at age 60 (years)"},
        {"IndicatorCode": "Adult_curr_cig_smoking", "IndicatorName": "Archived, see TOBACCO_INDICATOR"},
        {"IndicatorCode": "GOE_Q203", "IndicatorName": "Lack of integration between various health services"},
    ],
}

WHO_META_PAYLOAD = {
    "@odata.context": "https://ghoapi.azureedge.net/api/$metadata#Indicator(IndicatorCode,IndicatorName)",
    "value": [
        {"IndicatorCode": "WHOSIS_000001", "IndicatorName": "Life expectancy at birth (years)"}
    ],
}

WHO_DATA_PAYLOAD = {
    "@odata.context": "https://ghoapi.azureedge.net/api/$metadata#WHOSIS_000001",
    "value": [
        {
            "Id": 1,
            "IndicatorCode": "WHOSIS_000001",
            "SpatialDim": "CAN",
            "TimeDim": 2023,
            "Dim1": "SEX_BTSX",
            "Value": "81.4 [80.6-82.2]",
            "NumericValue": 81.4,
            "Low": 80.6,
            "High": 82.2,
            "Comments": None,
            "Date": "2026-10-01T16:11:13.08+02:00",
        },
        {
            "Id": 2,
            "IndicatorCode": "WHOSIS_000001",
            "SpatialDim": "CAN",
            "TimeDim": 2023,
            "Dim1": "SEX_FMLE",
            "Value": "83.4 [82.7-84.2]",
            "NumericValue": 83.4,
            "Low": 82.7,
            "High": 84.2,
            "Comments": "",
            "Date": "2026-10-01T16:11:13.08+02:00",
        },
        {
            "Id": 3,
            "IndicatorCode": "WHOSIS_000001",
            "SpatialDim": "CAN",
            "TimeDim": 2022,
            "Dim1": "SEX_BTSX",
            "Value": "80.9 [80.6-81.1]",
            "NumericValue": 80.9,
            "Low": 80.6,
            "High": 81.1,
            "Date": "2026-10-01T16:11:13.08+02:00",
        },
        {
            "Id": 4,
            "IndicatorCode": "WHOSIS_000001",
            "SpatialDim": "CAN",
            "TimeDim": 2021,
            "Dim1": None,
            "Value": "79.8",
            "NumericValue": None,
            "Date": "2026-10-01T16:11:13.08+02:00",
        },
        {
            "Id": 5,
            "IndicatorCode": "WHOSIS_000001",
            "SpatialDim": "CAN",
            "TimeDim": 2020,
            "Value": None,
            "NumericValue": None,
        },
    ],
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="global-stats",
    )


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append({"url": url, "headers": headers})
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None):
        self._body = raw if raw is not None else json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "global_countries",
        "global_data",
        "global_indicators",
        "global_status",
    ]
    assert all(tool.toolset == "global-stats" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: global-stats" in text
    assert "label: Global Stats" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in ("request_timeout_seconds", "default_limit"):
        assert f"  {key}:" in text
    assert "api.worldbank.org" in text
    assert "ghoapi.azureedge.net" in text
    assert "CC BY 4.0" in text
    assert "29,544" in text and "3,099" in text
    assert "not real-time" in text.lower()
    assert "telemetry" in text.lower()

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "global",
        "global countries",
        "global data",
        "global indicators",
        "global status",
    ]
    assert not any(name.startswith("global-stats") for name in cli_names)


def test_status_without_network(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("network used")),
    )
    services = _services(tmp_path)
    store = store_mod.GlobalStore(services)
    status = store.status()
    assert status["ok"] is True and status["keyless"] is True
    assert status["plugin"] == "global-stats" and status["version"] == "0.1.0"
    assert status["probed_on"] == "2027-01-02"
    assert status["timeout_seconds"] == 45.0
    assert status["sources"]["world_bank"]["base_url"] == "https://api.worldbank.org/v2"
    assert status["sources"]["who"]["base_url"] == "https://ghoapi.azureedge.net/api"
    assert "296" in " ".join(status["sources"]["world_bank"]["notes"])
    assert "29,544" in " ".join(status["sources"]["world_bank"]["notes"])
    assert "3,099" in " ".join(status["sources"]["who"]["notes"])
    assert "substringof" in " ".join(status["sources"]["who"]["notes"])
    limits = status["limits"]
    assert limits["countries_max_limit"] == 100
    assert limits["indicators_max_limit"] == 50
    assert limits["data_max_limit"] == 20
    assert limits["response_bytes_max"] == 8 * 1024 * 1024
    assert status["settings"] == {"request_timeout_seconds": 45.0, "default_limit": 20}
    assert "CC BY 4.0" in status["attribution"]["world_bank"]["licence"]
    assert "© WHO" in status["attribution"]["who"]["licence"]
    assert any("not real-time" in caveat for caveat in status["caveats"])
    assert any("codespaces" in caveat for caveat in status["caveats"])
    assert any("22.6" in note for note in status["notes"])

    host = _host(tmp_path)
    with host:
        result = host.call_tool("global_status", {})
        assert result["ok"] is True and result["keyless"] is True


def test_countries_normalization_query_and_errors(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({WB_COUNTRIES_URL: WB_COUNTRIES_PAYLOAD})
    store = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch)

    result = store.countries()
    assert result["ok"] is True and result["source"] == "wb"
    assert result["count"] == 5 and result["total_matched"] == 5 and result["total_countries"] == 5
    assert result["limit"] == 20
    names = [row["name"] for row in result["countries"]]
    assert names == ["Africa Eastern and Southern", "Aruba", "Canada", "India", "Kosovo"]
    canada = next(row for row in result["countries"] if row["iso3"] == "CAN")
    assert canada == {
        "iso2": "CA",
        "iso3": "CAN",
        "name": "Canada",
        "region": "North America",
        "income_level": "High income",
    }
    kosovo = next(row for row in result["countries"] if row["iso3"] == "XKX")
    assert kosovo["region"] is None and kosovo["income_level"] is None
    assert "CC BY 4.0" in result["attribution"]
    assert "aggregates" in result["note"].lower()
    assert calls[0]["url"] == WB_COUNTRIES_URL
    assert calls[0]["headers"]["User-Agent"] == USER_AGENT
    assert calls[0]["headers"]["Accept"] == "application/json"

    fetch2, _ = _fetcher({WB_COUNTRIES_URL: WB_COUNTRIES_PAYLOAD})
    store2 = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch2)
    filtered = store2.countries("can")
    assert filtered["count"] == 1 and filtered["countries"][0]["iso3"] == "CAN"
    assert filtered["query"] == "can"
    assert store2.countries(source="wb")["count"] == 5
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store2.countries(source="who")
    assert excinfo.value.reason == "invalid_source"
    aggregates = store2.countries("AGGREGATES")
    assert [row["iso3"] for row in aggregates["countries"]] == ["AFE"]
    by_income = store2.countries("high income")
    assert [row["iso3"] for row in by_income["countries"]] == ["ABW", "CAN"]
    limited = store2.countries(limit=2)
    assert limited["count"] == 2 and limited["total_matched"] == 5
    assert [row["iso3"] for row in limited["countries"]] == ["AFE", "ABW"]

    with pytest.raises(store_mod.GlobalError) as excinfo:
        store2.countries("   ")
    assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.GlobalError):
        store2.countries(limit=101)
    with pytest.raises(store_mod.GlobalError):
        store2.countries(limit=0)

    fetch_bad, _ = _fetcher({WB_COUNTRIES_URL: {"unexpected": True}})
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store_mod.GlobalStore(_services(tmp_path), fetcher=fetch_bad).countries()
    assert excinfo.value.reason == "bad_upstream_response"

    fetch_err, _ = _fetcher(
        {WB_COUNTRIES_URL: [{"message": [{"id": "120", "key": "Invalid value", "value": "boom"}]}]}
    )
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store_mod.GlobalStore(_services(tmp_path), fetcher=fetch_err).countries()
    assert excinfo.value.reason == "upstream_error" and "boom" in str(excinfo.value)


def test_wb_indicators_catalog_exact_and_curated(tmp_path):
    store_mod = submodule("store")
    catalog_url = "https://api.worldbank.org/v2/indicator?format=json&per_page=20&page=1"
    fetch, calls = _fetcher({catalog_url: WB_CATALOG_PAYLOAD})
    result = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch).indicators("wb")
    assert result["source"] == "wb" and result["query"] is None
    assert result["count"] == 2 and result["total_matched"] == 29544
    assert result["total_catalog"] == 29544
    assert result["indicators"] == [
        {"code": "NY.GDP.MKTP.CD", "name": "GDP (current US$)", "source": "wb", "topic": "Economy & Growth"},
        {"code": "SP.POP.TOTL", "name": "Population, total", "source": "wb", "topic": "Climate Change, Health"},
    ]
    assert "no server-side text search" in result["note"]
    assert calls[0]["url"] == catalog_url

    # Exact code lookup returns live name/topic.
    exact_url = "https://api.worldbank.org/v2/indicator/NY.GDP.MKTP.CD?format=json"
    fetch2, calls2 = _fetcher({exact_url: WB_EXACT_GDP_PAYLOAD})
    exact = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch2).indicators("wb", "NY.GDP.MKTP.CD")
    assert exact["count"] == 1 and exact["total_matched"] == 1
    assert exact["search_scope"] == "exact"
    assert exact["indicators"][0] == {
        "code": "NY.GDP.MKTP.CD",
        "name": "GDP (current US$)",
        "source": "wb",
        "topic": "Economy & Growth",
    }
    assert calls2[0]["url"] == exact_url

    # Text query: exact token lookup returns an API error, then curated match.
    fetch3, calls3 = _fetcher(
        {
            "indicator/gdp?format=json": WB_INVALID_PAYLOAD,
            exact_url: WB_EXACT_GDP_PAYLOAD,
        }
    )
    curated = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch3).indicators("wb", "gdp", limit=2)
    assert curated["search_scope"] == "curated"
    assert curated["count"] == 2 and curated["total_matched"] == 11
    assert [row["code"] for row in curated["indicators"]] == ["NY.GDP.MKTP.CD", "NY.GDP.MKTP.KD.ZG"]
    assert "29,544" in curated["note"] and "curated" in curated["note"]
    assert calls3[0]["url"] == "https://api.worldbank.org/v2/indicator/gdp?format=json"

    fetch4, calls4 = _fetcher({"indicator/zzz?format=json": WB_INVALID_PAYLOAD})
    empty = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch4).indicators("wb", "zzz")
    assert empty["count"] == 0 and empty["total_matched"] == 0
    assert empty["search_scope"] == "none"
    assert empty["indicators"] == []
    assert "NY.GDP.MKTP.CD" in empty["note"]
    assert len(calls4) == 1

    # Queries with spaces skip the exact-token lookup and match curated names.
    fetch5, calls5 = _fetcher({})
    life = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch5).indicators("wb", "life expectancy")
    assert [row["code"] for row in life["indicators"]] == ["SP.DYN.LE00.IN"]
    assert calls5 == []

    fetch6, _ = _fetcher({})
    store6 = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch6)
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store6.indicators("wb", "   ")
    assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store6.indicators("imf")
    assert excinfo.value.reason == "invalid_source"
    with pytest.raises(store_mod.GlobalError):
        store6.indicators("wb", limit=51)


def test_who_indicators_search_and_errors(tmp_path):
    store_mod = submodule("store")
    url = "https://ghoapi.azureedge.net/api/Indicator?$select=IndicatorCode,IndicatorName"
    fetch, calls = _fetcher({url: WHO_INDICATORS_PAYLOAD})
    store = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch)

    listing = store.indicators("who")
    assert listing["source"] == "who" and listing["query"] is None
    assert listing["count"] == 4 and listing["total_catalog"] == 4
    assert [row["code"] for row in listing["indicators"]] == [
        "Adult_curr_cig_smoking",
        "GOE_Q203",
        "WHOSIS_000015",
        "WHOSIS_000001",
    ]
    assert all(row["topic"] is None and row["source"] == "who" for row in listing["indicators"])
    parsed = urllib.parse.urlparse(calls[0]["url"])
    assert parsed.netloc == "ghoapi.azureedge.net" and parsed.path == "/api/Indicator"
    assert parsed.query == "$select=IndicatorCode,IndicatorName"

    life = store.indicators("who", "LIFE", limit=5)
    assert life["count"] == 2 and life["total_matched"] == 2
    assert [row["code"] for row in life["indicators"]] == ["WHOSIS_000015", "WHOSIS_000001"]

    exact = store.indicators("who", "whosis_000001")
    assert exact["count"] == 1 and exact["indicators"][0]["code"] == "WHOSIS_000001"

    health = store.indicators("who", "HEALTH")
    assert [row["code"] for row in health["indicators"]] == ["GOE_Q203"]

    fetch_bad, _ = _fetcher({url: {"value": "not-a-list"}})
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store_mod.GlobalStore(_services(tmp_path), fetcher=fetch_bad).indicators("who")
    assert excinfo.value.reason == "bad_upstream_response"

    with pytest.raises(store_mod.GlobalError) as excinfo:
        store.indicators("who", "  ")
    assert excinfo.value.reason == "invalid_query"


def test_wb_data_normalization_and_empty_range(tmp_path):
    store_mod = submodule("store")
    data_url = (
        "https://api.worldbank.org/v2/country/CAN/indicator/NY.GDP.MKTP.CD?"
        "format=json&per_page=20&date=2020%3A2024"
    )
    fetch, calls = _fetcher({data_url: WB_DATA_PAYLOAD})
    result = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch).data(
        "wb", country="can", indicator="NY.GDP.MKTP.CD", year_from=2020, year_to=2024
    )
    assert result["ok"] is True and result["source"] == "wb"
    assert result["country"] == "Canada" and result["iso3"] == "CAN"
    assert result["indicator_code"] == "NY.GDP.MKTP.CD"
    assert result["indicator_name"] == "GDP (current US$)"
    assert result["count"] == 3 and result["limit"] == 20
    assert result["values"] == [
        {"year": 2024, "value": 2270076189683.46, "unit": None, "status": None},
        {"year": 2023, "value": 2196593836347.42, "unit": None, "status": "E"},
        {"year": 2021, "value": 2000000000000, "unit": None, "status": None},
    ]
    assert result["meta"] == {
        "page": 1,
        "pages": 1,
        "total": 4,
        "last_updated": "2026-12-16",
        "missing_skipped": 1,
    }
    assert "CC BY 4.0" in result["attribution"]
    assert calls[0]["url"] == data_url

    limited_url = (
        "https://api.worldbank.org/v2/country/CAN/indicator/NY.GDP.MKTP.CD?"
        "format=json&per_page=1&date=2020%3A2024"
    )
    fetch_lim, _ = _fetcher({limited_url: WB_DATA_PAYLOAD})
    limited = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch_lim).data(
        "wb", country="CAN", indicator="NY.GDP.MKTP.CD", year_from=2020, year_to=2024, limit=1
    )
    assert limited["count"] == 1 and limited["values"][0]["year"] == 2024
    assert limited["limit"] == 1

    # Empty observation range: indicator metadata is fetched for the name.
    empty_url = (
        "https://api.worldbank.org/v2/country/CAN/indicator/NY.GDP.MKTP.CD?"
        "format=json&per_page=20&date=2030"
    )
    exact_url = "https://api.worldbank.org/v2/indicator/NY.GDP.MKTP.CD?format=json"
    fetch_empty, calls_empty = _fetcher(
        {empty_url: WB_EMPTY_DATA_PAYLOAD, exact_url: WB_EXACT_GDP_PAYLOAD}
    )
    empty = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch_empty).data(
        "wb", country="CAN", indicator="NY.GDP.MKTP.CD", year_from=2030
    )
    assert empty["count"] == 0 and empty["values"] == []
    assert empty["indicator_name"] == "GDP (current US$)"
    assert "No non-null observations" in empty["note"]
    assert len(calls_empty) == 2

    # Helpful error for an invalid World Bank country/indicator or cross-source code.
    fetch_err, _ = _fetcher({"country/CAN/indicator/WHOSIS_000001": WB_INVALID_PAYLOAD})
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store_mod.GlobalStore(_services(tmp_path), fetcher=fetch_err).data(
            "wb", country="CAN", indicator="WHOSIS_000001"
        )
    assert excinfo.value.reason == "invalid_request"
    assert "source='who'" in str(excinfo.value)
    assert "NY.GDP.MKTP.CD" in str(excinfo.value)

    fetch_shape, _ = _fetcher({"country/CAN/indicator/NY.GDP.MKTP.CD": {"bad": 1}})
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store_mod.GlobalStore(_services(tmp_path), fetcher=fetch_shape).data(
            "wb", country="CAN", indicator="NY.GDP.MKTP.CD"
        )
    assert excinfo.value.reason == "bad_upstream_response"


def test_data_validation_before_fetch(tmp_path):
    store_mod = submodule("store")
    called = []

    def fetch(url, headers):
        called.append(url)
        return {}

    store = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch)
    cases = [
        ({"source": "imf", "country": "CAN", "indicator": "NY.GDP.MKTP.CD"}, "invalid_source"),
        ({"country": "CANADA", "indicator": "NY.GDP.MKTP.CD"}, "invalid_country"),
        ({"country": "ZZ", "indicator": "NY.GDP.MKTP.CD"}, "invalid_country"),
        ({"country": 124, "indicator": "NY.GDP.MKTP.CD"}, "invalid_country"),
        ({"country": "CAN", "indicator": "NY GDP"}, "invalid_indicator"),
        ({"country": "CAN", "indicator": "bad/code"}, "invalid_indicator"),
        ({"country": "CAN", "indicator": ""}, "invalid_indicator"),
        (
            {"country": "CAN", "indicator": "NY.GDP.MKTP.CD", "year_from": 2025, "year_to": 2020},
            "invalid_year_range",
        ),
        ({"country": "CAN", "indicator": "NY.GDP.MKTP.CD", "year_from": 1800}, "invalid_args"),
        ({"country": "CAN", "indicator": "NY.GDP.MKTP.CD", "limit": 21}, "invalid_args"),
        ({"country": "CAN", "indicator": "NY.GDP.MKTP.CD", "limit": 0}, "invalid_args"),
    ]
    for kwargs, reason in cases:
        source = kwargs.pop("source", "wb")
        with pytest.raises(store_mod.GlobalError) as excinfo:
            store.data(source, **kwargs)
        assert excinfo.value.reason == reason
    assert called == []


def test_who_data_normalization_years_and_errors(tmp_path):
    store_mod = submodule("store")
    meta_url = (
        "https://ghoapi.azureedge.net/api/Indicator?"
        "$filter=IndicatorCode+eq+%27WHOSIS_000001%27&$select=IndicatorCode,IndicatorName"
    )
    data_url = (
        "https://ghoapi.azureedge.net/api/WHOSIS_000001?"
        "$filter=SpatialDim+eq+%27CAN%27+and+TimeDim+ge+2020+and+TimeDim+le+2023"
        "&$orderby=TimeDim+desc&$top=3"
    )
    fetch, calls = _fetcher(
        {meta_url: WHO_META_PAYLOAD, data_url: WHO_DATA_PAYLOAD}
    )
    result = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch).data(
        "who",
        country="can",
        indicator="WHOSIS_000001",
        year_from=2020,
        year_to=2023,
        limit=3,
    )
    assert result["ok"] is True and result["source"] == "who"
    assert result["country"] == "CAN" and result["iso3"] == "CAN"
    assert result["indicator_code"] == "WHOSIS_000001"
    assert result["indicator_name"] == "Life expectancy at birth (years)"
    assert result["count"] == 3 and result["limit"] == 3
    assert [entry["year"] for entry in result["values"]] == [2023, 2023, 2022]
    assert result["values"][0] == {
        "year": 2023,
        "value": 81.4,
        "unit": None,
        "status": None,
        "display": "81.4 [80.6-82.2]",
        "dim1": "SEX_BTSX",
        "low": 80.6,
        "high": 82.2,
    }
    assert result["values"][1]["dim1"] == "SEX_FMLE"
    assert result["values"][1]["status"] is None
    assert result["meta"]["vintage"] == "2026-10-01T16:11:13.08+02:00"
    assert "© WHO" in result["attribution"]
    assert any("dim1" in note for note in result["notes"])
    assert len(calls) == 2
    assert calls[0]["url"] == meta_url
    assert calls[1]["url"] == data_url

    # Year-bounded URL parse check (metadata route first, data route second).
    parsed = urllib.parse.urlparse(data_url)
    assert parsed.path == "/api/WHOSIS_000001"
    query = urllib.parse.parse_qs(parsed.query)
    assert query == {
        "$filter": ["SpatialDim eq 'CAN' and TimeDim ge 2020 and TimeDim le 2023"],
        "$orderby": ["TimeDim desc"],
        "$top": ["3"],
    }

    # Value fallback from the display string and no dim1.
    meta_url2 = meta_url.replace("WHOSIS_000001", "WHOSIS_000002")
    data_url2 = (
        "https://ghoapi.azureedge.net/api/WHOSIS_000002?"
        "$filter=SpatialDim+eq+%27CAN%27&$orderby=TimeDim+desc&$top=20"
    )
    fetch2, _ = _fetcher(
        {
            meta_url2: {"value": [{"IndicatorCode": "WHOSIS_000002", "IndicatorName": "HALE"}]},
            data_url2: WHO_DATA_PAYLOAD,
        }
    )
    result2 = store_mod.GlobalStore(_services(tmp_path), fetcher=fetch2).data(
        "who", country="CAN", indicator="WHOSIS_000002"
    )
    assert result2["count"] == 4
    assert result2["values"][-1] == {
        "year": 2021,
        "value": 79.8,
        "unit": None,
        "status": None,
        "display": "79.8",
    }

    # Unknown WHO code: empty metadata → helpful cross-source error.
    fetch_missing, calls_missing = _fetcher({meta_url: {"value": []}})
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store_mod.GlobalStore(_services(tmp_path), fetcher=fetch_missing).data(
            "who", country="CAN", indicator="WHOSIS_000001"
        )
    assert excinfo.value.reason == "not_found"
    assert "source='wb'" in str(excinfo.value)
    assert "NY.GDP.MKTP.CD" in str(excinfo.value)
    assert len(calls_missing) == 1

    fetch_bad, _ = _fetcher({meta_url: ["not-a-dict"]})
    with pytest.raises(store_mod.GlobalError) as excinfo:
        store_mod.GlobalStore(_services(tmp_path), fetcher=fetch_bad).data(
            "who", country="CAN", indicator="WHOSIS_000001"
        )
    assert excinfo.value.reason == "bad_upstream_response"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(
            {
                "url": request.full_url,
                "headers": {key.lower(): value for key, value in request.header_items()},
                "timeout": timeout,
                "method": request.get_method(),
            }
        )
        if "/country?" in request.full_url:
            return _FakeResponse(WB_COUNTRIES_PAYLOAD)
        return _FakeResponse(WHO_INDICATORS_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7, default_limit=2)
    store = store_mod.GlobalStore(services)
    countries = store.countries()
    assert countries["count"] == 2
    who = store.indicators("who", "life")
    assert who["count"] == 2

    first = captured[0]
    assert first["url"] == WB_COUNTRIES_URL
    assert first["headers"]["user-agent"] == USER_AGENT
    assert first["headers"]["accept"] == "application/json"
    assert first["timeout"] == 7.0
    assert first["method"] == "GET"
    assert captured[1]["timeout"] == 7.0
    assert "ghoapi.azureedge.net/api/Indicator" in captured[1]["url"]


def test_default_urllib_gzip_and_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    body = gzip.compress(json.dumps(WB_COUNTRIES_PAYLOAD).encode("utf-8"))
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=body),
    )
    assert store_mod.GlobalStore(services).countries()["count"] == 5

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    def run_data():
        return tools_mod.data(
            services,
            tools_mod.GlobalDataParams(source="wb", country="CAN", indicator="NY.GDP.MKTP.CD"),
        )

    raise_exc(urllib.error.HTTPError("https://x", 429, "Too Many Requests", {}, None))
    result = run_data()
    assert isinstance(result, ToolError) and result.details["reason"] == "rate_limited"
    assert "429" in result.message

    raise_exc(urllib.error.HTTPError("https://x", 404, "Not Found", {}, None))
    result = run_data()
    assert isinstance(result, ToolError) and result.details["reason"] == "not_found"

    raise_exc(urllib.error.HTTPError("https://x", 500, "Server Error", {}, None))
    result = run_data()
    assert isinstance(result, ToolError) and result.details["reason"] == "http"
    assert "500" in result.message

    raise_exc(urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None))
    result = run_data()
    assert isinstance(result, ToolError) and result.details["reason"] == "http"

    raise_exc(urllib.error.URLError("offline"))
    result = run_data()
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = run_data()
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = run_data()
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 64)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 256),
    )
    result = run_data()
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"

    # WHO HTTP 400 detail surfaces the OData error message.
    raw = json.dumps({"error": {"code": "", "message": "unknown function substringof"}}).encode()
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 8 * 1024 * 1024)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: (_ for _ in ()).throw(
            urllib.error.HTTPError("https://x", 400, "Bad Request", {}, io_bytes(raw))
        ),
    )
    result = tools_mod.indicators(
        services, tools_mod.GlobalIndicatorsParams(source="who", query="life")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "bad_request"
    assert "substringof" in result.message


def io_bytes(raw: bytes):
    import io

    return io.BytesIO(raw)


def test_tool_layer_strictness_and_handler_boundary(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        if "/country?" in request.full_url:
            return _FakeResponse(WB_COUNTRIES_PAYLOAD)
        if "/country/CAN/indicator/" in request.full_url:
            return _FakeResponse(WB_DATA_PAYLOAD)
        if "/indicator/NY.GDP.MKTP.CD?" in request.full_url:
            return _FakeResponse(WB_EXACT_GDP_PAYLOAD)
        raise AssertionError(request.full_url)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        assert host.call_tool("global_countries", {})["count"] == 5
        assert host.call_tool("global_countries", {"query": "can"})["count"] == 1
        indicators = host.call_tool(
            "global_indicators", {"source": "wb", "query": "NY.GDP.MKTP.CD"}
        )
        assert indicators["count"] == 1 and indicators["search_scope"] == "exact"
        data = host.call_tool(
            "global_data",
            {
                "source": "wb",
                "country": "CAN",
                "indicator": "NY.GDP.MKTP.CD",
                "year_from": 2020,
                "year_to": 2024,
                "limit": 2,
            },
        )
        assert data["count"] == 2 and data["values"][0]["year"] == 2024

        for tool, args in (
            ("global_countries", {"limit": 101}),
            ("global_countries", {"limit": 0}),
            ("global_indicators", {"source": "imf"}),
            ("global_indicators", {"limit": 51}),
            ("global_indicators", {"query": 42}),
            ("global_data", {"country": "CAN"}),
            ("global_data", {"indicator": "NY.GDP.MKTP.CD"}),
            ("global_data", {"country": "CAN", "indicator": "NY.GDP.MKTP.CD", "source": "imf"}),
            ("global_data", {"country": "CAN", "indicator": "NY.GDP.MKTP.CD", "limit": 21}),
            ("global_data", {"country": "CAN", "indicator": "NY.GDP.MKTP.CD", "year_from": 1800}),
            ("global_data", {"country": "CAN", "indicator": "NY.GDP.MKTP.CD", "extra": 1}),
        ):
            with pytest.raises(ArgumentError):
                host.call_tool(tool, args)

        bad_country = host.call_tool(
            "global_data", {"country": "CANADA", "indicator": "NY.GDP.MKTP.CD"}
        )
        assert isinstance(bad_country, ToolError)
        assert bad_country.details["reason"] == "invalid_country"

        bad_indicator = host.call_tool(
            "global_data", {"country": "CAN", "indicator": "bad code"}
        )
        assert isinstance(bad_indicator, ToolError)
        assert bad_indicator.details["reason"] == "invalid_indicator"

        bad_years = host.call_tool(
            "global_data",
            {
                "country": "CAN",
                "indicator": "NY.GDP.MKTP.CD",
                "year_from": 2025,
                "year_to": 2020,
            },
        )
        assert isinstance(bad_years, ToolError)
        assert bad_years.details["reason"] == "invalid_year_range"

        # Non-urllib exception is caught at the handler boundary.
        monkeypatch.setattr(
            store_mod.urllib.request,
            "urlopen",
            lambda request, timeout=None: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        boundary = host.call_tool("global_countries", {})
        assert isinstance(boundary, ToolError)
        assert boundary.details["reason"] == "error"
        assert "RuntimeError" in boundary.message


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(url)
        if "/v2/country?format=json" in url:
            return _FakeResponse(WB_COUNTRIES_PAYLOAD)
        if "/v2/indicator?format=json" in url:
            return _FakeResponse(WB_CATALOG_PAYLOAD)
        if "/v2/indicator/NY.GDP.MKTP.CD?" in url:
            return _FakeResponse(WB_EXACT_GDP_PAYLOAD)
        if "/v2/indicator/" in url:
            return _FakeResponse(WB_INVALID_PAYLOAD)
        if "/v2/country/CAN/indicator/WHOSIS_000001" in url:
            return _FakeResponse(WB_INVALID_PAYLOAD)
        if "/v2/country/CAN/indicator/" in url:
            return _FakeResponse(WB_DATA_PAYLOAD)
        if "ghoapi.azureedge.net/api/Indicator?" in url:
            if "$filter" in url:
                return _FakeResponse(WHO_META_PAYLOAD)
            return _FakeResponse(WHO_INDICATORS_PAYLOAD)
        if "ghoapi.azureedge.net/api/WHOSIS_000001?" in url:
            return _FakeResponse(WHO_DATA_PAYLOAD)
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("global")
        assert root.status == 0 and "eva global data --country CAN --indicator CODE" in root.text

        status_text = host.run_command("global status")
        assert status_text.status == 0
        assert "World Bank" in status_text.text and "WHO GHO" in status_text.text
        assert "CC BY 4.0" in status_text.text

        status_json = host.run_command("global status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True and payload["timeout_seconds"] == 45.0

        countries_text = host.run_command("global countries", ["--query", "can"])
        assert countries_text.status == 0
        assert "Canada" in countries_text.text and "North America" in countries_text.text

        countries_json = host.run_command("global countries", ["--query", "can", "--json"])
        assert countries_json.status == 0
        data = json.loads(countries_json.text)
        assert data["count"] == 1 and data["countries"][0]["iso3"] == "CAN"

        limited = host.run_command("global countries", ["--limit", "2", "--json"])
        assert limited.status == 0
        assert json.loads(limited.text)["count"] == 2

        ind_text = host.run_command("global indicators", ["--source", "who", "--query", "life"])
        assert ind_text.status == 0
        assert "WHOSIS_000001" in ind_text.text and "Life expectancy at birth" in ind_text.text

        ind_json = host.run_command(
            "global indicators",
            ["--source", "wb", "--query", "NY.GDP.MKTP.CD", "--json"],
        )
        assert ind_json.status == 0
        ind = json.loads(ind_json.text)
        assert ind["count"] == 1 and ind["search_scope"] == "exact"

        wb_data_text = host.run_command(
            "global data", ["--country", "CAN", "--indicator", "NY.GDP.MKTP.CD"]
        )
        assert wb_data_text.status == 0
        assert "Canada (CAN)" in wb_data_text.text and "GDP (current US$)" in wb_data_text.text
        assert "2024:" in wb_data_text.text and "CC BY 4.0" in wb_data_text.text

        who_data_json = host.run_command(
            "global data",
            ["--source", "who", "--country", "CAN", "--indicator", "WHOSIS_000001", "--json"],
        )
        assert who_data_json.status == 0
        who_data = json.loads(who_data_json.text)
        assert who_data["indicator_name"] == "Life expectancy at birth (years)"
        assert who_data["values"][0]["display"] == "81.4 [80.6-82.2]"

        who_data_text = host.run_command(
            "global data",
            ["--source", "who", "--country", "CAN", "--indicator", "WHOSIS_000001"],
        )
        assert who_data_text.status == 0
        assert "SEX_BTSX" in who_data_text.text and "© WHO" in who_data_text.text

        # CLI errors exit 1 with a cross.
        missing = host.run_command("global data", ["--country", "CAN"])
        assert missing.status == 1 and missing.text.startswith("✗")
        assert "--indicator" in missing.text

        bad_code = host.run_command(
            "global data", ["--country", "CAN", "--indicator", "WHOSIS_000001"]
        )
        assert bad_code.status == 1 and bad_code.text.startswith("✗")
        assert "source='who'" in bad_code.text

        bad_limit = host.run_command("global data", ["--country", "CAN", "--indicator", "NY.GDP.MKTP.CD", "--limit", "21"])
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")

        bad_years = host.run_command(
            "global data",
            [
                "--country",
                "CAN",
                "--indicator",
                "NY.GDP.MKTP.CD",
                "--year-from",
                "2025",
                "--year-to",
                "2020",
            ],
        )
        assert bad_years.status == 1 and bad_years.text.startswith("✗")

        bad_country = host.run_command(
            "global data", ["--country", "CANADA", "--indicator", "NY.GDP.MKTP.CD"]
        )
        assert bad_country.status == 1 and bad_country.text.startswith("✗")

        def offline(request, timeout=None):
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
        failed = host.run_command("global countries")
        assert failed.status == 1 and failed.text.startswith("✗")
        assert "network" in failed.text.lower()


def test_readme_licence_and_gitignore_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "api.worldbank.org" in readme and "ghoapi.azureedge.net" in readme
    assert "CC BY 4.0" in readme and "© WHO" in readme
    assert "29,544" in readme and "3,099" in readme
    assert "not real-time" in readme.lower()
    assert "global_status" in readme and "global_countries" in readme
    assert "global_indicators" in readme and "global_data" in readme
    assert "LICENSE" in {p.name for p in ROOT.iterdir()}
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
    assert (ROOT / ".gitignore").is_file()
