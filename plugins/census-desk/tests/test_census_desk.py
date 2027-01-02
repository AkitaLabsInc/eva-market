"""census-desk: ACS profile normalization, key handling, errors, tools and CLI (offline)."""
from __future__ import annotations

import io
import json
import math
import urllib.error
import urllib.parse
from datetime import UTC, datetime
from email.message import Message

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from census_desk_test_support import ROOT, load_package, submodule

PLUGIN_ID = "census-desk"
FIXED_CLOCK = 1_800_000_000.0
FIXED_ISO = datetime.fromtimestamp(FIXED_CLOCK, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeFetcher:
    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.requests = []

    def __call__(self, url, *, method="GET", headers=None, body=None, timeout=20.0):
        self.requests.append({
            "url": url, "method": method, "headers": dict(headers or {}),
            "body": body, "timeout": timeout,
        })
        for fragment, payload in self.routes:
            if fragment in url:
                if callable(payload):
                    payload = payload(url, method, body)
                if isinstance(payload, tuple):
                    status, raw = payload[0], payload[1]
                    extra = payload[2] if len(payload) > 2 else {}
                else:
                    status, raw, extra = 200, payload, {}
                if isinstance(raw, (dict, list)):
                    raw = json.dumps(raw).encode()
                elif isinstance(raw, str):
                    raw = raw.encode()
                return status, dict(extra), raw
        raise AssertionError(f"unexpected fetch: {method} {url}")


def _params(url):
    return {
        key: values[0]
        for key, values in urllib.parse.parse_qs(
            urllib.parse.urlsplit(url).query, keep_blank_values=True
        ).items()
    }


CA_VALUES = {
    "B01003_001E": "38965193", "B01003_001M": "-555555555",
    "B01002_001E": "37.6", "B01002_001M": "0.1",
    "B19013_001E": "95521", "B19013_001M": "493",
    "B25003_001E": "13000000", "B25003_001M": "12000",
    "B25003_002E": "7000000", "B25003_002M": "9000",
    "B25003_003E": "6000000", "B25003_003M": "8000",
    "B23025_003E": "19000000", "B23025_003M": "10000",
    "B23025_005E": "950000", "B23025_005M": "3000",
    "B15003_001E": "26000000", "B15003_001M": "2000",
    "B15003_022E": "5000000", "B15003_022M": "3000",
    "B15003_023E": "2000000", "B15003_023M": "2000",
    "B15003_024E": "500000", "B15003_024M": "1000",
    "B15003_025E": "400000", "B15003_025M": "800",
}

NY_VALUES = {
    "B01003_001E": "19571216", "B01003_001M": "0",
    "B01002_001E": "39.1", "B01002_001M": "0.1",
    "B19013_001E": "82695", "B19013_001M": "400",
    "B25003_001E": "7500000", "B25003_001M": "8000",
    "B25003_002E": "4000000", "B25003_002M": "6000",
    "B25003_003E": "3500000", "B25003_003M": "5500",
    "B23025_003E": "10000000", "B23025_003M": "9000",
    "B23025_005E": "500000", "B23025_005M": "2500",
    "B15003_001E": "15000000", "B15003_001M": "1500",
    "B15003_022E": "3000000", "B15003_022M": "2500",
    "B15003_023E": "1500000", "B15003_023M": "1800",
    "B15003_024E": "300000", "B15003_024M": "700",
    "B15003_025E": "250000", "B15003_025M": "600",
}

COUNTY_SENTINEL = dict(NY_VALUES)
COUNTY_SENTINEL.update({
    "B19013_001E": "-666666666", "B19013_001M": "-222222222",
    "B01003_001M": "-555555555",
    "B15003_025E": None, "B15003_025M": None,
})


def _payload(store_mod, rows, geo_cols):
    header = list(store_mod.FETCH_VARIABLES) + list(geo_cols)
    out = [header]
    for name, values, geo in rows:
        row = [name]
        for var in store_mod.FETCH_VARIABLES[1:]:
            value = values.get(var, "")
            if value is None:
                row.append(None)
            elif isinstance(value, (int, float)):
                row.append(str(value))
            else:
                row.append(value)
        for col in geo_cols:
            row.append(geo.get(col, ""))
        out.append(row)
    return out


def _county_payload(store_mod):
    return _payload(store_mod, [
        ("New York County, New York", COUNTY_SENTINEL, {"state": "36", "county": "061"}),
        ("Kings County, New York", NY_VALUES, {"state": "36", "county": "047"}),
    ], ["state", "county"])


def _place_payload(store_mod):
    return _payload(store_mod, [
        ("New York city, New York", NY_VALUES, {"state": "36", "place": "51000"}),
        ("Buffalo city, New York", CA_VALUES, {"state": "36", "place": "18000"}),
    ], ["state", "place"])


def _default_handler(store_mod):
    ca = _payload(store_mod, [("California", CA_VALUES, {"state": "06"})], ["state"])
    states = _payload(store_mod, [
        ("California", CA_VALUES, {"state": "06"}),
        ("New York", NY_VALUES, {"state": "36"}),
    ], ["state"])
    counties = _county_payload(store_mod)
    county_061 = _payload(store_mod, [
        ("New York County, New York", COUNTY_SENTINEL, {"state": "36", "county": "061"}),
    ], ["state", "county"])
    places = _place_payload(store_mod)
    place_51000 = _payload(store_mod, [
        ("New York city, New York", NY_VALUES, {"state": "36", "place": "51000"}),
    ], ["state", "place"])

    def handler(url, method, body):
        params = _params(url)
        if "/variables/B01003_001E.json" in url:
            return {"name": "B01003_001E", "label": "Estimate!!Total"}
        target = params.get("for")
        if target == "state:06":
            return ca
        if target == "state:*":
            return states
        if target == "county:*":
            return counties
        if target == "county:061":
            return county_061
        if target == "place:*":
            return places
        if target == "place:51000":
            return place_51000
        raise AssertionError(f"unexpected census query: {url}")

    return handler


def _store(tmp_path, fetcher, *, settings=None, secrets=None, environ=None):
    store_mod = submodule("store")
    base = {"timeout_seconds": 20}
    if settings:
        base.update(settings)
    services = FakeServices(
        profile_home=tmp_path, settings=base, secrets=secrets or {}
    ).to_services()
    env = {} if environ is None else environ
    return store_mod.CensusStore(
        services, fetcher=fetcher, clock=lambda: FIXED_CLOCK, environ=env
    )


def _host(tmp_path, **settings):
    module = load_package()
    base = {"timeout_seconds": 20}
    base.update(settings)
    services = FakeServices(profile_home=tmp_path, settings=base)
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["census_indicators", "census_profile", "census_status"]
    assert {tool.toolset for tool in module.plugin.tools} == {"census-desk"}
    declarations = module.plugin.declarations()
    assert declarations["provides_tools"] == names
    assert declarations["provides_hooks"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: census-desk" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    assert "census_api_key:" in text and "CENSUS_API_KEY" in text
    assert "type: secret" in text
    assert "timeout_seconds:" in text


def test_fetch_variables_are_unique_and_within_limit():
    store_mod = submodule("store")
    variables = store_mod.FETCH_VARIABLES
    assert variables[0] == "NAME"
    assert len(variables) == 27
    assert len(set(variables)) == len(variables)
    assert len(variables) <= store_mod.MAX_GET_VARIABLES
    for code in ("B01003_001E", "B01003_001M", "B19013_001E", "B19013_001M",
                 "B15003_022E", "B15003_025M", "B23025_003E", "B23025_005M"):
        assert code in variables


# ── indicators ─────────────────────────────────────────────────────────────────


def test_indicators_static(tmp_path):
    fake = FakeFetcher([])
    store = _store(tmp_path, fake)
    result = store.indicators()
    assert fake.requests == []
    assert result["ok"] is True and result["dataset"] == "acs/acs5"
    assert result["year_default"] == 2024 and result["available_years"] == [2021, 2022, 2023, 2024]
    assert result["count"] == 9 and result["derived_count"] == 5
    keys = [item["key"] for item in result["variables"]]
    assert keys == ["population", "median_age", "median_household_income", "households",
                    "owner_occupied", "renter_occupied", "labor_force", "unemployed",
                    "adults_25_plus"]
    population = result["variables"][0]
    assert population["estimate"] == "B01003_001E" and population["moe"] == "B01003_001M"
    assert population["table"] == "B01003" and population["unit"] == "people"
    derived_keys = [item["key"] for item in result["derived"]]
    assert derived_keys == ["bachelors_or_higher", "pct_bachelors_or_higher", "owner_occupied_pct",
                            "renter_occupied_pct", "unemployment_rate"]
    assert len(result["education_components"]) == 4
    assert any("survey estimates" in caveat for caveat in result["caveats"])


# ── status / key resolution ────────────────────────────────────────────────────


def test_status_without_probe_and_key_sources(tmp_path):
    fake = FakeFetcher([])
    store = _store(tmp_path, fake)
    status = store.status()
    assert fake.requests == []
    assert status["ok"] is True and status["dataset"] == "acs/acs5"
    assert status["available_years"] == [2021, 2022, 2023, 2024]
    assert status["latest_verified_year"] == 2024
    assert status["key_required"] is True and status["key_configured"] is False
    assert status["key_source"] is None
    assert status["limits"]["get_max_variables"] == 50
    assert status["key_signup_url"] == "https://api.census.gov/data/key_signup.html"
    assert any("survey estimates" in caveat for caveat in status["caveats"])

    setting_store = _store(tmp_path, fake, settings={"census_api_key": "SECRET_SETTING_KEY"})
    setting_status = setting_store.status()
    assert setting_status["key_configured"] is True and setting_status["key_source"] == "setting"
    assert "SECRET_SETTING_KEY" not in json.dumps(setting_status)

    env_store = _store(tmp_path, fake, environ={"CENSUS_API_KEY": "SECRET_ENV_KEY"})
    env_status = env_store.status()
    assert env_status["key_configured"] is True and env_status["key_source"] == "env"
    assert "SECRET_ENV_KEY" not in json.dumps(env_status)

    secret_store = _store(tmp_path, fake, secrets={"CENSUS_API_KEY": "SECRET_PROFILE_KEY"})
    secret_status = secret_store.status()
    assert secret_status["key_configured"] is True and secret_status["key_source"] == "secret"
    assert "SECRET_PROFILE_KEY" not in json.dumps(secret_status)

    # Precedence: setting → env → profile secret.
    precedence = _store(
        tmp_path, fake,
        settings={"census_api_key": "FROM_SETTING"},
        secrets={"CENSUS_API_KEY": "FROM_SECRET"},
        environ={"CENSUS_API_KEY": "FROM_ENV"},
    )
    assert precedence.status()["key_source"] == "setting"
    env_wins = _store(
        tmp_path, fake,
        secrets={"CENSUS_API_KEY": "FROM_SECRET"},
        environ={"CENSUS_API_KEY": "FROM_ENV"},
    )
    assert env_wins.status()["key_source"] == "env"


def test_status_probe_metadata_only_without_key(tmp_path):
    fake = FakeFetcher([("variables/B01003_001E.json", {"name": "B01003_001E", "label": "Estimate!!Total"})])
    store = _store(tmp_path, fake)
    result = store.status(probe=True)
    assert result["probe"]["metadata"] == {"reachable": True, "keyless": True}
    assert result["probe"]["data_query"]["reachable"] is False
    assert result["probe"]["data_query"]["reason"] == "key_required"
    assert len(fake.requests) == 1
    assert "variables/B01003_001E.json" in fake.requests[0]["url"]
    assert "key=" not in fake.requests[0]["url"]

    failing = _store(tmp_path, FakeFetcher([("variables/B01003_001E.json", (500, b"down"))]))
    degraded = failing.status(probe=True)
    assert degraded["ok"] is True
    assert degraded["probe"]["metadata"]["reachable"] is False
    assert degraded["probe"]["metadata"]["reason"] == "upstream"


def test_status_probe_with_key(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    data = [["NAME", "B01003_001E"], ["California", "38965193"]]
    fake = FakeFetcher([
        ("variables/B01003_001E.json", {"name": "B01003_001E", "label": "Estimate!!Total"}),
        ("api.census.gov/data/", data),
    ])
    store = _store(tmp_path, fake, settings={"census_api_key": "SECRET_PROBE_KEY"})
    result = store.status(probe=True)
    assert result["probe"]["metadata"] == {"reachable": True, "keyless": True}
    assert result["probe"]["data_query"] == {"reachable": True, "keyless": False}
    assert len(fake.requests) == 2
    data_request = fake.requests[1]
    assert _params(data_request["url"])["key"] == "SECRET_PROBE_KEY"
    assert _params(data_request["url"])["for"] == "state:06"
    assert "SECRET_PROBE_KEY" not in json.dumps(result)

    # A key rejection during probe is reported, not raised, and stays redacted.
    rejected = _store(tmp_path, FakeFetcher([
        ("variables/B01003_001E.json", {"name": "B01003_001E"}),
        ("api.census.gov/data/", (302, b"", {
            "Location": "https://api.census.gov/data/invalid_key.html",
            "x-datawebapi-keyerror": "1",
        })),
    ]), settings={"census_api_key": "SECRET_PROBE_KEY"})
    degraded = rejected.status(probe=True)
    assert degraded["ok"] is True
    assert degraded["probe"]["data_query"]["reachable"] is False
    assert degraded["probe"]["data_query"]["reason"] == "invalid_key"
    assert "SECRET_PROBE_KEY" not in json.dumps(degraded)
    assert "SECRET_PROBE_KEY" not in degraded["probe"]["data_query"]["error"]


# ── profile: state ─────────────────────────────────────────────────────────────


def test_profile_state_single_normalization(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    fake = FakeFetcher([("api.census.gov/data/", _payload(store_mod, [
        ("California", CA_VALUES, {"state": "06"}),
    ], ["state"]))])
    store = _store(tmp_path, fake, settings={"census_api_key": "SECRET_CA_KEY"})
    result = store.profile(state="CA")

    assert len(fake.requests) == 1
    url = fake.requests[0]["url"]
    assert url.startswith("https://api.census.gov/data/2024/acs/acs5?")
    params = _params(url)
    assert params["get"] == ",".join(store_mod.FETCH_VARIABLES)
    assert params["for"] == "state:06"
    assert params["key"] == "SECRET_CA_KEY"

    assert result["ok"] is True and result["level"] == "state"
    assert result["year"] == 2024 and result["period"] == "2020-2024"
    assert result["geography"] == {"state": "06", "county": None, "place": None}
    assert result["count"] == 1 and result["matched"] == 1 and result["truncated"] is False
    assert result["fetched_at"] == FIXED_ISO
    assert "SECRET_CA_KEY" not in result["source_url"]
    assert "SECRET_CA_KEY" not in json.dumps(result)
    assert "for=state:06" in result["source_url"] and "key=" not in result["source_url"]
    assert any("survey estimates" in note for note in result["notes"])

    row = result["rows"][0]
    assert row["name"] == "California" and row["level"] == "state" and row["state"] == "06"
    assert "county" not in row and "place" not in row
    variables = row["variables"]
    assert variables["population"] == {
        "value": 38965193, "moe": 0,
        "note": "margin of error not applicable: estimate controlled (Census code -555555555 treated as 0)",
    }
    assert variables["median_age"] == {"value": 37.6, "moe": 0.1}
    assert variables["median_household_income"] == {"value": 95521, "moe": 493}
    assert variables["households"] == {"value": 13000000, "moe": 12000}
    assert variables["owner_occupied"] == {"value": 7000000, "moe": 9000}
    assert variables["renter_occupied"] == {"value": 6000000, "moe": 8000}
    assert variables["labor_force"] == {"value": 19000000, "moe": 10000}
    assert variables["unemployed"] == {"value": 950000, "moe": 3000}
    assert variables["adults_25_plus"] == {"value": 26000000, "moe": 2000}

    bachelors = variables["bachelors_or_higher"]
    assert bachelors["value"] == 7900000 and bachelors["derived"] is True
    assert bachelors["moe"] == pytest.approx(math.sqrt(14_640_000), rel=1e-4)
    assert "root-sum-square" in bachelors["note"]
    assert variables["pct_bachelors_or_higher"]["value"] == 30.4
    assert variables["pct_bachelors_or_higher"]["moe"] is None
    assert variables["pct_bachelors_or_higher"]["derived"] is True
    assert variables["owner_occupied_pct"]["value"] == 53.8
    assert variables["renter_occupied_pct"]["value"] == 46.2
    assert variables["unemployment_rate"]["value"] == 5

    # FIPS input and lowercase abbreviations resolve to the same query.
    for state_input in ("06", "ca", " CA "):
        other = _store(tmp_path, fake, settings={"census_api_key": "SECRET_CA_KEY"})
        other.profile(state=state_input)
        assert _params(fake.requests[-1]["url"])["for"] == "state:06"

    # Different vintage changes both the path and the period.
    older = _store(tmp_path, fake, settings={"census_api_key": "SECRET_CA_KEY"})
    vintage = older.profile(state="CA", year=2023)
    assert fake.requests[-1]["url"].startswith("https://api.census.gov/data/2023/acs/acs5?")
    assert vintage["year"] == 2023 and vintage["period"] == "2019-2023"


def test_profile_state_all_and_limit(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    fake = FakeFetcher([("api.census.gov/data/", _payload(store_mod, [
        ("California", CA_VALUES, {"state": "06"}),
        ("New York", NY_VALUES, {"state": "36"}),
    ], ["state"]))])
    store = _store(tmp_path, fake, settings={"census_api_key": "SECRET_ALL_KEY"})
    result = store.profile()
    params = _params(fake.requests[0]["url"])
    assert params["for"] == "state:*" and "in" not in params
    assert result["count"] == 2 and result["matched"] == 2
    assert result["truncated"] is False and result["limit"] == 60
    assert result["geography"] == {"state": None, "county": None, "place": None}
    assert [row["name"] for row in result["rows"]] == ["California", "New York"]
    assert result["rows"][1]["variables"]["population"]["value"] == 19571216

    limited = store.profile(limit=1)
    assert limited["count"] == 1 and limited["matched"] == 2 and limited["truncated"] is True
    assert limited["limit"] == 1

    for bad_limit in (0, 101, "many"):
        with pytest.raises(store_mod.StoreError) as exc:
            store.profile(limit=bad_limit)
        assert exc.value.reason == "invalid_arguments"


# ── profile: county ────────────────────────────────────────────────────────────


def test_profile_county_listing_and_sentinels(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    fake = FakeFetcher([("api.census.gov/data/", _county_payload(store_mod))])
    store = _store(tmp_path, fake, settings={"census_api_key": "SECRET_COUNTY_KEY"})
    result = store.profile(level="county", state="NY")
    params = _params(fake.requests[0]["url"])
    assert params["for"] == "county:*" and params["in"] == "state:36"
    assert result["geography"] == {"state": "36", "county": None, "place": None}
    assert result["level"] == "county"
    assert result["count"] == 2 and result["matched"] == 2 and result["limit"] == 25
    assert [row["name"] for row in result["rows"]] == ["New York County, New York", "Kings County, New York"]
    sentinel_row, normal_row = result["rows"]
    assert sentinel_row["state"] == "36" and sentinel_row["county"] == "061"
    assert "place" not in sentinel_row
    assert normal_row["county"] == "047"

    variables = sentinel_row["variables"]
    assert variables["median_household_income"]["value"] is None
    assert variables["median_household_income"]["moe"] is None
    assert "insufficient sample observations" in variables["median_household_income"]["note"]
    assert "-666666666" in variables["median_household_income"]["note"]
    assert "-222222222" in variables["median_household_income"]["note"]
    assert variables["population"]["moe"] == 0
    assert "controlled" in variables["population"]["note"]
    assert variables["bachelors_or_higher"]["value"] is None
    assert variables["bachelors_or_higher"]["moe"] is None
    assert "doctorate_degree" in variables["bachelors_or_higher"]["note"]
    assert variables["pct_bachelors_or_higher"]["value"] is None

    assert normal_row["variables"]["median_household_income"] == {"value": 82695, "moe": 400}
    assert normal_row["variables"]["bachelors_or_higher"]["value"] == 5050000


def test_profile_county_single_and_validation(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    fake = FakeFetcher([("api.census.gov/data/", _payload(store_mod, [
        ("New York County, New York", COUNTY_SENTINEL, {"state": "36", "county": "061"}),
    ], ["state", "county"]))])
    store = _store(tmp_path, fake, settings={"census_api_key": "SECRET_COUNTY_KEY"})
    result = store.profile(level="county", state="36", county="61")
    params = _params(fake.requests[0]["url"])
    assert params["for"] == "county:061" and params["in"] == "state:36"
    assert result["geography"] == {"state": "36", "county": "061", "place": None}
    assert result["count"] == 1 and result["rows"][0]["county"] == "061"

    for bad_county in ("abc", "1234", "6a"):
        with pytest.raises(store_mod.StoreError) as exc:
            store.profile(level="county", state="NY", county=bad_county)
        assert exc.value.reason == "invalid_arguments"

    requests_before = len(fake.requests)
    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(level="county", state=None)
    assert exc.value.reason == "invalid_arguments" and "state is required" in str(exc.value)
    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(level="county", state="NY", county="061", place="51000")
    assert exc.value.reason == "invalid_arguments"
    assert len(fake.requests) == requests_before


# ── profile: place ─────────────────────────────────────────────────────────────


def test_profile_place_listing_single_and_validation(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    fake = FakeFetcher([("api.census.gov/data/", _place_payload(store_mod))])
    store = _store(tmp_path, fake, settings={"census_api_key": "SECRET_PLACE_KEY"})
    result = store.profile(level="place", state="NY")
    params = _params(fake.requests[0]["url"])
    assert params["for"] == "place:*" and params["in"] == "state:36"
    assert result["geography"] == {"state": "36", "county": None, "place": None}
    assert result["count"] == 2 and result["limit"] == 25
    assert [row["place"] for row in result["rows"]] == ["51000", "18000"]

    single_store = _store(tmp_path, fake, settings={"census_api_key": "SECRET_PLACE_KEY"})
    single = single_store.profile(level="place", state="36", place="51000")
    params = _params(fake.requests[-1]["url"])
    assert params["for"] == "place:51000" and params["in"] == "state:36"
    assert single["geography"] == {"state": "36", "county": None, "place": "51000"}
    assert single["count"] == 2  # fake returns both places regardless of the filter

    padded = _store(tmp_path, fake, settings={"census_api_key": "SECRET_PLACE_KEY"})
    padded.profile(level="place", state="NY", place="510")
    assert _params(fake.requests[-1]["url"])["for"] == "place:00510"

    for bad_place in ("abc", "123456"):
        with pytest.raises(store_mod.StoreError) as exc:
            store.profile(level="place", state="NY", place=bad_place)
        assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(level="place", state=None)
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(level="place", state="NY", place="51000", county="061")
    assert exc.value.reason == "invalid_arguments"


# ── validation and missing key ─────────────────────────────────────────────────


def test_validation_and_missing_key(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    fake = FakeFetcher([])
    store = _store(tmp_path, fake)

    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(state="CA")
    assert exc.value.reason == "key_required"
    assert "census_api_key" in str(exc.value) and "CENSUS_API_KEY" in str(exc.value)
    assert store_mod.KEY_SIGNUP_URL in str(exc.value)
    assert fake.requests == []

    keyed = _store(tmp_path, fake, settings={"census_api_key": "SECRET_KEY"})
    with pytest.raises(store_mod.StoreError) as exc:
        keyed.profile(level="tract", state="CA")
    assert exc.value.reason == "invalid_arguments"
    for bad_year in (2020, 2025, "abcd", True):
        with pytest.raises(store_mod.StoreError) as exc:
            keyed.profile(state="CA", year=bad_year)
        assert exc.value.reason == "invalid_arguments"
    for bad_state in ("ZZ", "99", "California", "0"):
        with pytest.raises(store_mod.StoreError) as exc:
            keyed.profile(state=bad_state)
        assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        keyed.profile(state="CA", county="061")
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        keyed.profile(state="CA", place="51000")
    assert exc.value.reason == "invalid_arguments"
    assert fake.requests == []
    assert store_mod._resolve_state("all") is None
    assert store_mod._resolve_state("*") is None


# ── HTTP error mapping, redaction and sentinels ────────────────────────────────


def test_key_error_redirects_and_http_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    key = "SECRET_KEY_12345"

    def build(status, body=b"", headers=None):
        return _store(tmp_path, FakeFetcher([("api.census.gov/data/", (status, body, headers or {}))]),
                      settings={"census_api_key": key})

    missing = build(302, b"", {"Location": "https://api.census.gov/data/missing_key.html",
                                "x-datawebapi-keyerror": "1"})
    with pytest.raises(store_mod.StoreError) as exc:
        missing.profile(state="CA")
    assert exc.value.reason == "key_required" and exc.value.status == 302

    invalid = build(302, b"", {"Location": "https://api.census.gov/data/invalid_key.html",
                                "X-DataWebAPI-KeyError": "1"})
    with pytest.raises(store_mod.StoreError) as exc:
        invalid.profile(state="CA")
    assert exc.value.reason == "invalid_key"

    header_only = build(302, b"", {"x-datawebapi-keyerror": "1"})
    with pytest.raises(store_mod.StoreError) as exc:
        header_only.profile(state="CA")
    assert exc.value.reason == "key_required"

    bad_request = build(400, f"error: unknown variable 'B999' (key={key})".encode())
    with pytest.raises(store_mod.StoreError) as exc:
        bad_request.profile(state="CA")
    assert exc.value.reason == "bad_request" and exc.value.status == 400
    assert "unknown variable" in str(exc.value)
    assert key not in str(exc.value) and "***" in str(exc.value)

    for status, expected in ((401, "unauthorized"), (403, "forbidden"), (404, "not_found"),
                             (422, "bad_request"), (429, "rate_limit"), (500, "upstream")):
        failing = build(status, b"upstream failure")
        with pytest.raises(store_mod.StoreError) as exc:
            failing.profile(state="CA")
        assert exc.value.reason == expected and exc.value.status == status

    for status, body in ((204, b""), (200, b"   ")):
        empty = build(status, body)
        with pytest.raises(store_mod.StoreError) as exc:
            empty.profile(state="CA")
        assert exc.value.reason == "not_found"

    bad_json = build(200, b"<html>not json</html>")
    with pytest.raises(store_mod.StoreError) as exc:
        bad_json.profile(state="CA")
    assert exc.value.reason == "bad_response"


def test_malformed_payloads(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher([("api.census.gov/data/", {"not": "a list"})]),
                   settings={"census_api_key": "SECRET_KEY"})
    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(state="CA")
    assert exc.value.reason == "bad_response"

    store = _store(tmp_path, FakeFetcher([("api.census.gov/data/", [])]),
                   settings={"census_api_key": "SECRET_KEY"})
    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(state="CA")
    assert exc.value.reason == "bad_response"

    store = _store(tmp_path, FakeFetcher([("api.census.gov/data/", [["WRONG", "HEADER"]])]),
                   settings={"census_api_key": "SECRET_KEY"})
    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(state="CA")
    assert exc.value.reason == "bad_response"

    short_row = _payload(store_mod, [("California", CA_VALUES, {"state": "06"})], ["state"])
    short_row[1] = short_row[1][:-2]
    store = _store(tmp_path, FakeFetcher([("api.census.gov/data/", short_row)]),
                   settings={"census_api_key": "SECRET_KEY"})
    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(state="CA")
    assert exc.value.reason == "bad_response"

    header_only = [list(store_mod.FETCH_VARIABLES) + ["state"]]
    store = _store(tmp_path, FakeFetcher([("api.census.gov/data/", header_only)]),
                   settings={"census_api_key": "SECRET_KEY"})
    with pytest.raises(store_mod.StoreError) as exc:
        store.profile(state="CA")
    assert exc.value.reason == "not_found"


def test_urllib_fetch_and_parse_helpers(monkeypatch):
    store_mod = submodule("store")
    for url in ("http://api.census.gov/data/2024/acs/acs5?get=NAME&for=state:06",
                "https://user:pass@api.census.gov/data/2024/acs/acs5",
                "ftp://api.census.gov/data/2024/acs/acs5"):
        with pytest.raises(store_mod.StoreError) as exc:
            store_mod.urllib_fetch(url)
        assert exc.value.reason == "invalid_url"

    def http_error(status, headers, body=b""):
        message = Message()
        for name, value in headers.items():
            message[name] = value
        return urllib.error.HTTPError(
            "https://api.census.gov/data/2024/acs/acs5", status, "error", message, io.BytesIO(body)
        )

    class FakeOpener:
        def __init__(self, error):
            self.error = error

        def open(self, request, timeout=None):
            raise self.error

    monkeypatch.setattr(
        store_mod.urllib.request, "build_opener",
        lambda *handlers: FakeOpener(http_error(302, {
            "Location": "https://api.census.gov/data/missing_key.html",
            "x-datawebapi-keyerror": "1",
        })),
    )
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("https://api.census.gov/data/2024/acs/acs5?get=NAME&for=state:06")
    assert exc.value.reason == "key_required"

    monkeypatch.setattr(
        store_mod.urllib.request, "build_opener",
        lambda *handlers: FakeOpener(http_error(400, {}, b"error: bad variable")),
    )
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("https://api.census.gov/data/2024/acs/acs5?get=NAME")
    assert exc.value.reason == "bad_request" and "bad variable" in str(exc.value)

    assert store_mod._parse_estimate("38965193") == (38965193, None)
    assert store_mod._parse_estimate("37.6") == (37.6, None)
    assert store_mod._parse_estimate("-666666666")[0] is None
    assert "-666666666" in store_mod._parse_estimate("-666666666")[1]
    assert store_mod._parse_estimate("-999999999")[0] is None
    assert store_mod._parse_estimate("-888888888")[0] is None
    assert store_mod._parse_moe("-555555555") == (
        0, "margin of error not applicable: estimate controlled (Census code -555555555 treated as 0)"
    )
    assert store_mod._parse_moe("-222222222")[0] is None
    assert "-222222222" in store_mod._parse_moe("-222222222")[1]
    assert store_mod._parse_moe("-333333333")[0] is None
    assert store_mod._parse_moe("") == (None, None)
    assert store_mod._parse_moe("N") == (None, None)


def test_derived_edge_cases():
    store_mod = submodule("store")
    zero = dict(NY_VALUES)
    zero.update({
        "B25003_001E": "0", "B23025_003E": "0", "B15003_001E": "0",
        "B15003_022E": "0", "B15003_023E": "0", "B15003_024E": "0", "B15003_025E": "0",
        "B15003_022M": "0", "B15003_023M": "0", "B15003_024M": "0", "B15003_025M": "0",
    })
    variables = store_mod._build_variables(zero)
    assert variables["bachelors_or_higher"]["value"] == 0
    assert variables["bachelors_or_higher"]["moe"] == 0
    assert variables["pct_bachelors_or_higher"]["value"] is None
    assert variables["owner_occupied_pct"]["value"] is None
    assert variables["renter_occupied_pct"]["value"] is None
    assert variables["unemployment_rate"]["value"] is None

    missing_moe = dict(NY_VALUES)
    missing_moe["B15003_024M"] = "-222222222"
    variables = store_mod._build_variables(missing_moe)
    assert variables["bachelors_or_higher"]["value"] == 5050000
    assert variables["bachelors_or_higher"]["moe"] is None
    assert "professional_degree" in variables["bachelors_or_higher"]["note"]
    assert "margin of error not computed" in variables["bachelors_or_higher"]["note"]


# ── tools through TestHost ─────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    fake = FakeFetcher([("api.census.gov/data/", _default_handler(store_mod))])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path, census_api_key="SECRET_TOOL_KEY") as host:
        status = host.call_tool("census_status", {})
        assert status["plugin"] == "census-desk" and status["key_configured"] is True
        assert "SECRET_TOOL_KEY" not in json.dumps(status)

        probed = host.call_tool("census_status", {"probe": True})
        assert probed["probe"]["metadata"]["reachable"] is True
        assert probed["probe"]["data_query"]["reachable"] is True

        indicators = host.call_tool("census_indicators", {})
        assert indicators["count"] == 9 and indicators["derived_count"] == 5

        ca = host.call_tool("census_profile", {"state": "CA"})
        assert ca["rows"][0]["name"] == "California"
        assert ca["rows"][0]["variables"]["population"]["value"] == 38965193
        assert "SECRET_TOOL_KEY" not in json.dumps(ca)

        counties = host.call_tool("census_profile", {"level": "county", "state": "NY", "limit": 1})
        assert counties["count"] == 1 and counties["truncated"] is True
        assert counties["rows"][0]["county"] == "061"

        place = host.call_tool("census_profile", {"level": "place", "state": "NY", "place": "51000"})
        assert place["rows"][0]["place"] == "51000"

        bad_year = host.call_tool("census_profile", {"state": "CA", "year": 2025})
        assert isinstance(bad_year, ToolError) and bad_year.details["reason"] == "invalid_arguments"

        bad_state = host.call_tool("census_profile", {"state": "ZZ"})
        assert isinstance(bad_state, ToolError) and bad_state.details["reason"] == "invalid_arguments"

        too_many = host.call_tool("census_profile", {"state": "CA", "limit": 101})
        assert isinstance(too_many, ToolError) and too_many.details["reason"] == "invalid_arguments"

        with pytest.raises(ArgumentError):
            host.call_tool("census_profile", {"state": "CA", "bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("census_profile", {"year": "not-a-year"})

    with _host(tmp_path) as host:
        missing_key = host.call_tool("census_profile", {"state": "CA"})
        assert isinstance(missing_key, ToolError)
        assert missing_key.details["reason"] == "key_required"
        assert "CENSUS_API_KEY" in missing_key.message


def test_tool_internal_error_is_returned_not_raised(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.CensusStore, "profile", boom)
    with _host(tmp_path, census_api_key="SECRET_KEY") as host:
        result = host.call_tool("census_profile", {"state": "CA"})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "internal"
        assert "census_profile failed (RuntimeError)" in result.message


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_commands(tmp_path, monkeypatch):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    store_mod = submodule("store")
    fake = FakeFetcher([("api.census.gov/data/", _default_handler(store_mod))])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path, census_api_key="SECRET_CLI_KEY") as host:
        root = host.run_command("census", [])
        assert root.status == 0 and "Usage: eva census status" in root.text

        status_json = host.run_command("census status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "census-desk" and payload["key_configured"] is True
        assert "SECRET_CLI_KEY" not in status_json.text

        status_text = host.run_command("census status", [])
        assert status_text.status == 0
        assert "API key: configured" in status_text.text

        probed = host.run_command("census status", ["--probe"])
        assert probed.status == 0 and "probe metadata: reachable" in probed.text
        assert "probe data_query: reachable" in probed.text

        indicators = host.run_command("census indicators", ["--json"])
        assert indicators.status == 0 and json.loads(indicators.text)["count"] == 9

        indicators_text = host.run_command("census indicators", [])
        assert indicators_text.status == 0 and "B01003_001E" in indicators_text.text

        ca_json = host.run_command("census profile", ["--state", "CA", "--json"])
        assert ca_json.status == 0
        ca_payload = json.loads(ca_json.text)
        assert ca_payload["rows"][0]["name"] == "California"
        assert "SECRET_CLI_KEY" not in ca_json.text

        ca_text = host.run_command("census profile", ["--state", "CA"])
        assert ca_text.status == 0
        assert "California" in ca_text.text and "ACS 5-year 2024" in ca_text.text

        county_json = host.run_command(
            "census profile", ["--level", "county", "--state", "NY", "--county", "61", "--json"]
        )
        assert county_json.status == 0
        county_payload = json.loads(county_json.text)
        assert county_payload["rows"][0]["county"] == "061"

        place_json = host.run_command(
            "census profile", ["--level", "place", "--state", "NY", "--place", "51000", "--json"]
        )
        assert place_json.status == 0
        assert json.loads(place_json.text)["rows"][0]["place"] == "51000"

        bad_state = host.run_command("census profile", ["--state", "ZZ"])
        assert bad_state.status == 1 and bad_state.text.startswith("✗")

        bad_year = host.run_command("census profile", ["--state", "CA", "--year", "2025"])
        assert bad_year.status == 1 and bad_year.text.startswith("✗")

    with _host(tmp_path) as host:
        no_key = host.run_command("census profile", ["--state", "CA"])
        assert no_key.status == 1 and no_key.text.startswith("✗")
        assert "CENSUS_API_KEY" in no_key.text
