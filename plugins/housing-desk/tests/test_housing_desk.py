"""housing-desk: HUD normalization, auth handling, errors, tools and CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from email.message import Message

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from housing_desk_test_support import ROOT, load_package, submodule

PLUGIN_ID = "housing-desk"


class FakeFetcher:
    """Routes fetches by URL substring; returns (status, headers, bytes)."""

    def __init__(self, routes, *, default=None):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.default = default
        self.requests = []

    def __call__(self, url, *, headers=None, timeout=20.0):
        self.requests.append(
            {"url": url, "headers": dict(headers or {}), "timeout": timeout}
        )
        for fragment, payload in self.routes:
            if fragment in url:
                return self._payload(url, payload)
        if self.default is not None:
            return self._payload(url, self.default)
        raise AssertionError(f"unexpected fetch: {url}")

    @staticmethod
    def _payload(url, payload):
        if callable(payload):
            payload = payload(url)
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


def _params(url):
    return {
        key: values[0]
        for key, values in urllib.parse.parse_qs(
            urllib.parse.urlsplit(url).query, keep_blank_values=True
        ).items()
    }


FMR_MA = {
    "data": {
        "year": "2026",
        "metroareas": [
            {
                "code": "METRO12700M12700",
                "name": "Barnstable Town, MA MSA",
                "state_name": "Massachusetts",
                "state_code": "MA",
                "Efficiency": "925.0",
                "One-Bedroom": "1048.0",
                "Two-Bedroom": "1394.0",
                "Three-Bedroom": "1757.0",
                "Four-Bedroom": "1919.0",
                "smallarea_status": 0,
            },
            {
                "code": "METRO38340N25003",
                "name": "Berkshire County, MA (part) HUD Metro FMR Area",
                "state_name": "Massachusetts",
                "state_code": "MA",
                "Efficiency": 836,
                "One-Bedroom": 849,
                "Two-Bedroom": 988,
                "Three-Bedroom": 1239,
                "Four-Bedroom": 1441,
                "smallarea_status": "0",
            },
        ],
        "counties": [
            {
                "town_name": "Abington town",
                "county_name": "Plymouth County",
                "metro_name": "Brockton, MA HUD Metro FMR Area",
                "fips_code": "2502300170",
                "Efficiency": 1064,
                "One-Bedroom": 1160,
                "Two-Bedroom": 1528,
                "Three-Bedroom": 1918,
                "Four-Bedroom": 2240,
                "FMR Percentile": 40,
                "statename": "Massachusetts",
                "statecode": "MA",
                "smallarea_status": 0,
            },
            {
                "town_name": "Acton town",
                "county_name": "Middlesex County",
                "metro_name": "Boston-Cambridge-Quincy, MA-NH HUD Metro FMR Area",
                "fips_code": "2501700380",
                "Efficiency": "1715.0",
                "One-Bedroom": 1900,
                "Two-Bedroom": 2311,
                "Three-Bedroom": 2880,
                "Four-Bedroom": 3131,
                "FMR Percentile": "40",
                "statename": "Massachusetts",
                "statecode": "MA",
                "smallarea_status": 1,
            },
        ],
    }
}

FMR_SPARSE = {
    "data": {
        "year": "2025",
        "counties": [
            {"county_name": "Sparse County", "statecode": "VT", "Two-Bedroom": "1200"},
        ],
    }
}


def _flat_il_payload():
    very_low = {f"il50_p{n}": 30000 + n * 1000 for n in range(1, 9)}
    extremely_low = {f"il30_p{n}": 18000 + n * 500 for n in range(1, 9)}
    low = {f"il80_p{n}": 45000 + n * 1500 for n in range(1, 9)}
    return {
        "data": {
            "year": "2026",
            "statecode": "CA",
            "stateID": "06",
            "median_income": 108700,
            "very_low": very_low,
            "extremely_low": extremely_low,
            "low": low,
        }
    }


IL_TX_ARRAYS = {
    "data": {
        "year": "2026",
        "metroareas": [
            {
                "area_name": "Austin-Round Rock, TX MSA",
                "area_code": "METRO12420M12420",
                "county_name": "",
                "state_name": "Texas",
                "year": "2026",
                "median_income": 110000,
                "VeryLow": {f"l{n}": 38000 + n * 1000 for n in range(1, 9)},
                "ExtVeryLow": {f"l{n}": 22000 + n * 500 for n in range(1, 9)},
                "Low": {f"l{n}": 60000 + n * 1500 for n in range(1, 9)},
            }
        ],
        "counties": [
            {
                "county_name": "Harris County, TX",
                "fips_code": "4820199999",
                "statecode": "TX",
                "median_income": "88000",
                "very_low": {"il50_p1": "33000", "il50_p4": 55000},
                "extremely_low": {"il30_p4": "33000"},
                "low": {"il80_p4": "88000"},
            }
        ],
    }
}


def _store(tmp_path, fetcher=None, *, settings=None, secrets=None, environ=None):
    store_mod = submodule("store")
    base = {"timeout_seconds": 20}
    if settings:
        base.update(settings)
    services = FakeServices(
        profile_home=tmp_path, settings=base, secrets=secrets or {}
    ).to_services()
    env = {} if environ is None else environ
    return store_mod.HousingStore(services, fetcher=fetcher, environ=env)


def _host(tmp_path, **settings):
    module = load_package()
    base = {"timeout_seconds": 20}
    base.update(settings)
    services = FakeServices(profile_home=tmp_path, settings=base)
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("HUD_API_TOKEN", raising=False)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_tool_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "housing_fmr",
        "housing_income_limits",
        "housing_search",
        "housing_status",
    ]
    assert {tool.toolset for tool in module.plugin.tools} == {"housing-desk"}
    declarations = module.plugin.declarations()
    assert declarations["provides_tools"] == names
    assert declarations["provides_hooks"] == []
    assert declarations["provides_middleware"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: housing-desk" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "kind: standalone" in text
    assert "hud_api_token:" in text and "HUD_API_TOKEN" in text
    assert "timeout_seconds:" in text
    for name in names:
        assert f"  - {name}" in text
    assert (ROOT / "assets" / "banner.png").is_file()
    assert (ROOT / "LICENSE").stat().st_size > 0
    assert (ROOT / "README.md").stat().st_size > 800


# ── status / token resolution ─────────────────────────────────────────────────


def test_status_no_key_and_with_keys(tmp_path):
    fetcher = FakeFetcher([])
    store = _store(tmp_path, fetcher)
    status = store.status()
    assert status["plugin"] == "housing-desk"
    assert status["key_configured"] is False and status["key_source"] is None
    assert status["api_base"] == "https://www.huduser.gov/hudapi/public"
    assert "fmr/statedata" in status["endpoints"]["fmr_statedata"]
    assert "401" in " ".join(status["verified_notes"])
    assert status["caveats"]

    store = _store(tmp_path, fetcher, settings={"hud_api_token": "SETTING_TOKEN"})
    status = store.status()
    assert status["key_configured"] is True and status["key_source"] == "setting"
    assert "SETTING_TOKEN" not in json.dumps(status)

    store = _store(tmp_path, fetcher, environ={"HUD_API_TOKEN": "ENV_TOKEN"})
    status = store.status()
    assert status["key_configured"] is True and status["key_source"] == "env"
    assert "ENV_TOKEN" not in json.dumps(status)

    # Setting wins over environment.
    store = _store(
        tmp_path, fetcher,
        settings={"hud_api_token": "SETTING_TOKEN"},
        environ={"HUD_API_TOKEN": "ENV_TOKEN"},
    )
    assert store.status()["key_source"] == "setting"

    # Profile secret is the last fallback.
    store = _store(tmp_path, fetcher, secrets={"HUD_API_TOKEN": "SECRET_TOKEN"})
    status = store.status()
    assert status["key_configured"] is True and status["key_source"] == "secret"
    assert "SECRET_TOKEN" not in json.dumps(status)


# ── FMR ────────────────────────────────────────────────────────────────────────


def test_fmr_request_and_normalization(tmp_path):
    fake = FakeFetcher([("/fmr/statedata/MA", FMR_MA)])
    store = _store(
        tmp_path, fake,
        settings={"hud_api_token": "TOKEN_ABC", "timeout_seconds": 12},
    )
    result = store.fmr("ma", 2026)
    request = fake.requests[0]
    assert request["url"] == "https://www.huduser.gov/hudapi/public/fmr/statedata/MA?year=2026"
    assert request["headers"]["Authorization"] == "Bearer TOKEN_ABC"
    assert request["headers"]["Accept"] == "application/json"
    assert request["timeout"] == 12.0
    assert _params(request["url"]) == {"year": "2026"}

    assert result["state"] == "MA" and result["state_name"] == "Massachusetts"
    assert result["year"] == "2026"
    assert result["count"] == 4
    assert result["counts"] == {"metroareas": 2, "counties": 2}
    metro = result["areas"][0]
    assert metro["area_type"] == "metro"
    assert metro["code"] == "METRO12700M12700"
    assert metro["name"] == "Barnstable Town, MA MSA"
    assert metro["small_area"] is False
    assert metro["rents"] == {"br0": 925, "br1": 1048, "br2": 1394, "br3": 1757, "br4": 1919}
    county = result["areas"][2]
    assert county["area_type"] == "county"
    assert county["code"] == "2502300170"
    assert county["name"] == "Abington town, Plymouth County"
    assert county["town_name"] == "Abington town"
    assert county["county_name"] == "Plymouth County"
    assert county["metro_name"] == "Brockton, MA HUD Metro FMR Area"
    assert county["fmr_percentile"] == 40
    assert county["state"] == "MA" and county["state_name"] == "Massachusetts"
    assert county["rents"]["br4"] == 2240
    assert result["areas"][3]["small_area"] is True
    assert "TOKEN_ABC" not in json.dumps(result)
    assert "TOKEN" not in result["source_url"]


def test_fmr_without_year_omits_query_and_handles_missing_rents(tmp_path):
    fake = FakeFetcher([("/fmr/statedata/VT", FMR_SPARSE)])
    store = _store(tmp_path, fake, settings={"hud_api_token": "T"})
    result = store.fmr("VT")
    assert fake.requests[0]["url"] == "https://www.huduser.gov/hudapi/public/fmr/statedata/VT"
    assert result["year"] == "2025"
    area = result["areas"][0]
    assert area["name"] == "Sparse County"
    assert area["state"] == "VT"
    assert area["state_name"] == "Vermont"
    assert area["rents"] == {
        "br0": None, "br1": None, "br2": 1200, "br3": None, "br4": None,
    }


def test_fmr_empty_areas_note(tmp_path):
    fake = FakeFetcher([("/fmr/statedata/GU", {"data": {"year": "2026", "metroareas": [], "counties": []}})])
    store = _store(tmp_path, fake, settings={"hud_api_token": "T"})
    result = store.fmr("GU")
    assert result["count"] == 0
    assert any("no FMR areas" in note for note in result["notes"])


# ── income limits ──────────────────────────────────────────────────────────────


def test_income_limits_flat_state_summary(tmp_path):
    fake = FakeFetcher([("/il/statedata/CA", _flat_il_payload())])
    store = _store(tmp_path, fake, settings={"hud_api_token": "TOKEN_IL"})
    result = store.income_limits("ca", 2026)
    request = fake.requests[0]
    assert request["url"] == "https://www.huduser.gov/hudapi/public/il/statedata/CA?year=2026"
    assert request["headers"]["Authorization"] == "Bearer TOKEN_IL"
    assert result["year"] == "2026"
    assert result["household_sizes"] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert result["count"] == 1
    area = result["areas"][0]
    assert area["area_type"] == "state"
    assert area["code"] == "06" and area["name"] == "California"
    assert area["median_family_income"] == 108700
    assert area["limits"]["extremely_low_30"]["1"] == 18500
    assert area["limits"]["extremely_low_30"]["8"] == 22000
    assert area["limits"]["very_low_50"]["4"] == 34000
    assert area["limits"]["low_80"]["8"] == 57000
    assert len(area["limits"]["very_low_50"]) == 8
    assert "TOKEN_IL" not in json.dumps(result)


def test_income_limits_array_and_variant_shapes(tmp_path):
    fake = FakeFetcher([("/il/statedata/TX", IL_TX_ARRAYS)])
    store = _store(tmp_path, fake, settings={"hud_api_token": "T"})
    result = store.income_limits("TX")
    assert result["count"] == 2
    metro, county = result["areas"]
    assert metro["area_type"] == "metro"
    assert metro["code"] == "METRO12420M12420"
    assert metro["name"] == "Austin-Round Rock, TX MSA"
    assert metro["median_family_income"] == 110000
    assert metro["limits"]["very_low_50"]["2"] == 40000
    assert metro["limits"]["extremely_low_30"]["8"] == 26000
    assert metro["limits"]["low_80"]["1"] == 61500
    assert county["area_type"] == "county"
    assert county["code"] == "4820199999"
    assert county["name"] == "Harris County, TX"
    assert county["median_family_income"] == 88000
    assert county["limits"]["very_low_50"] == {
        "1": 33000, "2": None, "3": None, "4": 55000,
        "5": None, "6": None, "7": None, "8": None,
    }
    assert county["limits"]["extremely_low_30"]["4"] == 33000
    assert county["limits"]["low_80"]["4"] == 88000
    assert county["limits"]["low_80"]["1"] is None


def test_income_limits_empty_arrays_note(tmp_path):
    fake = FakeFetcher([("/il/statedata/WY", {"data": {"metroareas": [], "counties": []}})])
    store = _store(tmp_path, fake, settings={"hud_api_token": "T"})
    result = store.income_limits("WY")
    assert result["count"] == 0
    assert any("no income-limit areas" in note for note in result["notes"])


# ── search ─────────────────────────────────────────────────────────────────────


def test_search_lists_states_without_key_or_network(tmp_path):
    def boom(url, **kwargs):
        raise AssertionError("network must not be used when listing states")

    store = _store(tmp_path, boom)
    result = store.search()
    assert result["mode"] == "states"
    assert result["count"] == 56
    assert result["returned"] == 56 and result["truncated"] is False
    codes = [row["code"] for row in result["states"]]
    assert codes[0] == "AL"
    for code in ("CA", "DC", "PR", "AS", "GU", "MP", "VI"):
        assert code in codes

    filtered = store.search(query="new york")
    assert filtered["count"] == 1
    assert filtered["states"] == [{"code": "NY", "name": "New York"}]

    capped = store.search(limit=5)
    assert capped["returned"] == 5 and capped["truncated"] is True
    assert capped["count"] == 56

    unmatched = store.search(query="zzzz")
    assert unmatched["count"] == 0 and unmatched["returned"] == 0
    assert any("No states matched" in note for note in unmatched["notes"])


def test_search_filters_state_fmr_areas(tmp_path):
    fake = FakeFetcher([("/fmr/statedata/MA", FMR_MA)])
    store = _store(tmp_path, fake, settings={"hud_api_token": "T"})
    result = store.search(state="ma", query="abington")
    assert result["mode"] == "areas"
    assert result["state"] == "MA" and result["year"] == "2026"
    assert result["query"] == "abington"
    assert result["count"] == 1 and result["returned"] == 1
    assert result["areas"][0]["code"] == "2502300170"
    assert result["areas"][0]["rents"]["br2"] == 1528

    # Multi-word / cross-field matching: "boston middlesex" matches town + metro fields.
    multi = store.search(state="MA", query="boston middlesex")
    assert multi["count"] == 1
    assert multi["areas"][0]["code"] == "2501700380"

    capped = store.search(state="MA", limit=3)
    assert capped["count"] == 4 and capped["returned"] == 3
    assert capped["truncated"] is True

    none = store.search(state="MA", query="essex")
    assert none["count"] == 0 and none["returned"] == 0
    assert any("No FMR areas in MA matched" in note for note in none["notes"])

    with_year = store.search(state="MA", year=2026)
    assert _params(fake.requests[-1]["url"]) == {"year": "2026"}
    assert with_year["count"] == 4


def test_search_with_state_requires_token(tmp_path):
    store = _store(tmp_path, FakeFetcher([]))
    with pytest.raises(submodule("store").HousingError) as exc:
        store.search(state="CA")
    assert exc.value.reason == "missing_key"


# ── validation and error mapping ───────────────────────────────────────────────


def test_validation_errors(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher([]), settings={"hud_api_token": "T"})
    for bad in ("C", "", "California", "C1", None):
        with pytest.raises(store_mod.HousingError) as exc:
            store.fmr(bad)
        assert exc.value.reason == "invalid_state"
    for bad_year in (1800, 3000, "abc", True):
        with pytest.raises(store_mod.HousingError) as exc:
            store.fmr("CA", bad_year)
        assert exc.value.reason == "invalid_year"
    for bad_limit in (0, 201, "abc", True):
        with pytest.raises(store_mod.HousingError) as exc:
            store.search(limit=bad_limit)
        assert exc.value.reason == "invalid_limit"
    with pytest.raises(store_mod.HousingError) as exc:
        store.search(query="x" * 101)
    assert exc.value.reason == "invalid_query"


def test_missing_key_for_data_tools(tmp_path):
    store = _store(tmp_path, FakeFetcher([]))
    for call in (
        lambda: store.fmr("CA"),
        lambda: store.income_limits("CA"),
        lambda: store.search(state="CA"),
    ):
        with pytest.raises(submodule("store").HousingError) as exc:
            call()
        assert exc.value.reason == "missing_key"
        assert "HUD_API_TOKEN" in str(exc.value)


def test_http_status_errors_and_token_redaction(tmp_path):
    store_mod = submodule("store")
    cases = {
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        400: "invalid_request",
        429: "rate_limited",
        500: "http_error",
    }
    for status, reason in cases.items():
        fake = FakeFetcher([], default=(status, {"error": "failure TOKEN_XYZ"}, {}))
        store = _store(tmp_path, fake, settings={"hud_api_token": "TOKEN_XYZ"})
        with pytest.raises(store_mod.HousingError) as exc:
            store.fmr("CA")
        assert exc.value.reason == reason and exc.value.status == status
        assert "TOKEN_XYZ" not in str(exc.value)
        if status == 401:
            assert "HUD_API_TOKEN" in str(exc.value)
            assert "***" in str(exc.value)


def test_malformed_payloads(tmp_path):
    store_mod = submodule("store")
    bad_payloads = [
        b"",
        b"not json",
        b"[]",
        {"data": {"year": "2026"}},  # no metroareas/counties
        {"data": {"metroareas": "nope"}},
        {"data": {"counties": {"name": "x"}}},
    ]
    for payload in bad_payloads:
        fake = FakeFetcher([], default=payload)
        store = _store(tmp_path, fake, settings={"hud_api_token": "T"})
        with pytest.raises(store_mod.HousingError) as exc:
            store.fmr("CA")
        assert exc.value.reason == "invalid_response"

    for payload in (b"", b"not json", b"[]", {"data": {"median_income": None}}, {"data": {"counties": "x"}}):
        fake = FakeFetcher([], default=payload)
        store = _store(tmp_path, fake, settings={"hud_api_token": "T"})
        with pytest.raises(store_mod.HousingError) as exc:
            store.income_limits("CA")
        assert exc.value.reason == "invalid_response"


# ── urllib transport with monkeypatched urlopen ────────────────────────────────


def test_urllib_fetch_allowlist_and_monkeypatched_urlopen(monkeypatch):
    store_mod = submodule("store")
    good = "https://www.huduser.gov/hudapi/public/fmr/statedata/CA"
    for url in (
        "http://www.huduser.gov/hudapi/public/fmr/statedata/CA",
        "https://evil.example/hudapi/public/fmr/statedata/CA",
        "https://user:pass@www.huduser.gov/hudapi/public/fmr/statedata/CA",
        "https://www.huduser.gov/portal/dataset/fmr-api.html",
        "ftp://www.huduser.gov/hudapi/public/fmr/statedata/CA",
    ):
        with pytest.raises(store_mod.HousingError) as exc:
            store_mod.urllib_fetch(url)
        assert exc.value.reason == "invalid_url"

    captured = {}

    class FakeResponse:
        status = 200
        headers = {"Content-Type": "application/json"}

        def geturl(self):
            return good

        def read(self, n=-1):
            return b'{"data": {"year": "2026", "counties": []}}'

        def close(self):
            captured["closed"] = True

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    status, headers, raw = store_mod.urllib_fetch(
        good, headers={"Authorization": "Bearer TOK"}, timeout=7
    )
    assert status == 200 and headers["content-type"] == "application/json"
    assert b"counties" in raw
    assert captured["url"] == good and captured["timeout"] == 7.0
    assert captured["closed"] is True
    lowered = {k.lower(): v for k, v in captured["headers"].items()}
    assert lowered["user-agent"].startswith("EvaHousingDesk/")
    assert lowered["authorization"] == "Bearer TOK"

    def raise_http(status, body):
        def fake(request, timeout=None):
            message = Message()
            message["Content-Type"] = "application/json"
            raise urllib.error.HTTPError(good, status, "err", message, io.BytesIO(body))
        return fake

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", raise_http(401, b'{"error":"Unauthenticated"}'))
    with pytest.raises(store_mod.HousingError) as exc:
        store_mod.urllib_fetch(good)
    assert exc.value.reason == "unauthorized"

    def fake_network_error(request, timeout=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_network_error)
    with pytest.raises(store_mod.HousingError) as exc:
        store_mod.urllib_fetch(good)
    assert exc.value.reason == "network_error"

    # Size cap is enforced while reading.
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 8)

    class BigResponse(FakeResponse):
        def read(self, n=-1):
            return b"x" * 9

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", lambda request, timeout=None: BigResponse())
    with pytest.raises(store_mod.HousingError) as exc:
        store_mod.urllib_fetch(good)
    assert exc.value.reason == "response_too_large"


# ── tools through TestHost ─────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fake = FakeFetcher([
        ("/fmr/statedata/MA", FMR_MA),
        ("/il/statedata/CA", _flat_il_payload()),
    ])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path, hud_api_token="SECRET_TOOL_KEY") as host:
        status = host.call_tool("housing_status", {})
        assert status["plugin"] == "housing-desk" and status["key_configured"] is True
        assert "SECRET_TOOL_KEY" not in json.dumps(status)

        fmr = host.call_tool("housing_fmr", {"state": "MA", "year": 2026})
        assert fmr["count"] == 4 and fmr["areas"][0]["rents"]["br0"] == 925
        assert "SECRET_TOOL_KEY" not in json.dumps(fmr)

        income = host.call_tool("housing_income_limits", {"state": "CA"})
        assert income["areas"][0]["limits"]["very_low_50"]["4"] == 34000

        found = host.call_tool("housing_search", {"state": "MA", "query": "Abington"})
        assert found["mode"] == "areas" and found["count"] == 1
        assert "SECRET_TOOL_KEY" not in json.dumps(found)

        listed = host.call_tool("housing_search", {})
        assert listed["mode"] == "states" and listed["count"] == 56

        bad_state = host.call_tool("housing_fmr", {"state": "ZZZ"})
        assert isinstance(bad_state, ToolError) and bad_state.details["reason"] == "invalid_state"

        bad_year = host.call_tool("housing_fmr", {"state": "CA", "year": 1800})
        assert isinstance(bad_year, ToolError) and bad_year.details["reason"] == "invalid_year"

        bad_limit = host.call_tool("housing_search", {"state": "MA", "limit": 500})
        assert isinstance(bad_limit, ToolError) and bad_limit.details["reason"] == "invalid_limit"

        with pytest.raises(ArgumentError):
            host.call_tool("housing_fmr", {"state": "CA", "bogus": True})
        with pytest.raises(ArgumentError):
            host.call_tool("housing_fmr", {})

    with _host(tmp_path) as host:
        missing = host.call_tool("housing_fmr", {"state": "CA"})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "missing_key"
        assert "HUD_API_TOKEN" in missing.message
        missing_il = host.call_tool("housing_income_limits", {"state": "CA"})
        assert isinstance(missing_il, ToolError) and missing_il.details["reason"] == "missing_key"
        missing_search = host.call_tool("housing_search", {"state": "CA"})
        assert isinstance(missing_search, ToolError) and missing_search.details["reason"] == "missing_key"
        # Listing states stays keyless.
        states = host.call_tool("housing_search", {})
        assert states["count"] == 56


def test_tool_internal_error_is_returned_not_raised(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom SECRET_TOKEN")

    monkeypatch.setattr(store_mod.HousingStore, "fmr", boom)
    with _host(tmp_path, hud_api_token="SECRET_TOKEN") as host:
        result = host.call_tool("housing_fmr", {"state": "CA"})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "internal"
        assert "housing_fmr failed (RuntimeError)" in result.message
        assert "SECRET_TOKEN" not in result.message


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_commands(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fake = FakeFetcher([
        ("/fmr/statedata/MA", FMR_MA),
        ("/il/statedata/CA", _flat_il_payload()),
    ])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path, hud_api_token="SECRET_CLI_KEY") as host:
        root = host.run_command("housing", [])
        assert root.status == 0 and "Usage: eva housing status" in root.text

        status_json = host.run_command("housing status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "housing-desk" and payload["key_configured"] is True
        assert "SECRET_CLI_KEY" not in status_json.text

        status_text = host.run_command("housing status", [])
        assert status_text.status == 0 and "token configured (setting)" in status_text.text

        fmr_json = host.run_command("housing fmr", ["MA", "--year", "2026", "--json"])
        assert fmr_json.status == 0
        fmr_payload = json.loads(fmr_json.text)
        assert fmr_payload["areas"][0]["rents"]["br0"] == 925
        assert "SECRET_CLI_KEY" not in fmr_json.text

        fmr_text = host.run_command("housing fmr", ["MA", "--limit", "1"])
        assert fmr_text.status == 0
        assert "Barnstable Town" in fmr_text.text and "more area(s)" in fmr_text.text

        income_json = host.run_command("housing income-limits", ["CA", "--json"])
        assert income_json.status == 0
        income_payload = json.loads(income_json.text)
        assert income_payload["areas"][0]["median_family_income"] == 108700
        income_text = host.run_command("housing income-limits", ["CA"])
        assert income_text.status == 0 and "median_family_income=" in income_text.text

        search_json = host.run_command("housing search", ["--state", "MA", "--query", "Abington", "--json"])
        assert search_json.status == 0
        assert json.loads(search_json.text)["count"] == 1
        search_text = host.run_command("housing search", ["--state", "MA", "--query", "Abington"])
        assert search_text.status == 0 and "Abington" in search_text.text

        states_text = host.run_command("housing search", [])
        assert states_text.status == 0 and "AL — Alabama" in states_text.text

        bad_state = host.run_command("housing fmr", ["ZZZ"])
        assert bad_state.status == 1 and bad_state.text.startswith("✗")
        bad_year = host.run_command("housing fmr", ["CA", "--year", "1800"])
        assert bad_year.status == 1 and bad_year.text.startswith("✗")

    with _host(tmp_path) as host:
        no_key = host.run_command("housing fmr", ["CA"])
        assert no_key.status == 1 and no_key.text.startswith("✗")
        assert "HUD_API_TOKEN" in no_key.text
