"""statcan-desk: WDS/Valet normalization, errors, tools and CLI (offline)."""
from __future__ import annotations

import json

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from statcan_desk_test_support import ROOT, load_package, submodule

PLUGIN_ID = "statcan-desk"


class FakeFetcher:
    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.requests = []

    def __call__(self, url, *, method="GET", headers=None, body=None, timeout=20.0):
        self.requests.append({"url": url, "method": method, "headers": dict(headers or {}),
                              "body": body, "timeout": timeout})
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


WDS_CUBE = [{
    "status": "SUCCESS",
    "object": {
        "responseStatusCode": 0,
        "productId": "14100287",
        "cansimId": "18-10-0004-01",
        "cubeTitleEn": "Consumer Price Index, monthly",
        "cubeTitleFr": "Indice des prix à la consommation, mensuel",
        "cubeStartDate": "2002-01-01",
        "cubeEndDate": "2027-11-01",
        "frequencyCode": 6,
        "nbSeriesCube": 120,
        "nbDatapointsCube": 5000,
        "releaseTime": "2026-12-16T08:30",
        "archiveStatusCode": "2",
        "archiveStatusEn": "CURRENT - a cube available to the public and that is current",
        "subjectCode": ["2210"],
        "surveyCode": ["2301"],
        "dimension": [{
            "dimensionPositionId": 1,
            "dimensionNameEn": "Geography",
            "dimensionNameFr": "Géographie",
            "hasUom": False,
            "member": [
                {"memberId": 1, "memberNameEn": "Canada", "memberNameFr": "Canada"},
                {"memberId": 2, "memberNameEn": "Ontario", "memberNameFr": "Ontario"},
            ],
        }],
        "footnote": [{"footnoteId": 1, "footnotesEn": "Source: Statistics Canada, Consumer Price Index."}],
        "correctionFootnote": [],
        "issueDate": "2026-12-01",
    },
}]

WDS_VECTORS = [
    {
        "status": "SUCCESS",
        "object": {
            "responseStatusCode": 0,
            "productId": 14100287,
            "coordinate": "1.1.0.0.0.0.0.0.0.0",
            "vectorId": 793469,
            "vectorDataPoint": [
                {"refPer": "2026-09-01", "refPerRaw": "2026-09-01", "refPer2": "", "value": "3.1",
                 "decimals": 1, "scalarFactorCode": 0, "symbolCode": 0, "statusCode": 0,
                 "releaseTime": "2026-10-20T08:30", "frequencyCode": 6},
                {"refPer": "2026-10-01", "refPerRaw": "2026-10-01", "refPer2": "", "value": "1234",
                 "decimals": 0, "scalarFactorCode": 3, "symbolCode": 0, "statusCode": 0,
                 "releaseTime": "2026-11-17T08:30", "frequencyCode": 6},
                {"refPer": "2026-11-01", "refPerRaw": "2026-11-01", "refPer2": "", "value": "..",
                 "decimals": 1, "scalarFactorCode": 0, "symbolCode": 1, "statusCode": 1,
                 "releaseTime": "2026-12-16T08:30", "frequencyCode": 6},
            ],
        },
    },
    {"status": "FAILED", "object": "VectorId 999 is invalid"},
]

BOC_SERIES = {
    "terms": {"url": "https://www.bankofcanada.ca/terms/"},
    "seriesDetail": {
        "FXUSDCAD": {
            "label": "USD/CAD",
            "description": "Daily average exchange rate of the US dollar in Canadian dollars.",
            "dimension": {"key": "d", "name": "Date"},
            "dateFormat": "daily",
            "metadata": {"unit": "Canadian dollars per US dollar", "frequency": "Business daily"},
        }
    },
    "observations": [
        {"d": "2024-01-02", "FXUSDCAD": {"v": "1.3316"}},
        {"d": "2024-01-03", "FXUSDCAD": {"v": "1.3356"}},
        {"d": "2024-01-04", "FXUSDCAD": {"v": "1.3354"}},
    ],
}

BOC_LISTS_SERIES = {
    "terms": {"url": "https://www.bankofcanada.ca/terms/"},
    "series": {
        "FXUSDCAD": {"label": "USD/CAD",
                     "description": "Daily average exchange rate of the US dollar in Canadian dollars."},
        "FXEURCAD": {"label": "EUR/CAD", "description": "Daily average exchange rate of the euro."},
        "A.AGRI": {"label": "Annual BCPI Agriculture", "description": "Annual commodity price index."},
    },
}

BOC_LISTS_GROUPS = {
    "terms": {"url": "https://www.bankofcanada.ca/terms/"},
    "groups": {
        "FX_RATES_DAILY": {"label": "Daily exchange rates", "description": "Daily average exchange rates."},
        "BCPI": {"label": "Commodity price index", "description": "Monthly commodity price indexes."},
    },
}

DEFAULT_ROUTES = [
    ("getCubeMetadata", (200, WDS_CUBE)),
    ("getDataFromVectorsAndLatestNPeriods", (200, WDS_VECTORS)),
    ("bankofcanada.ca/valet/observations/", (200, BOC_SERIES)),
    ("bankofcanada.ca/valet/lists/series/json", (200, BOC_LISTS_SERIES)),
    ("bankofcanada.ca/valet/lists/groups/json", (200, BOC_LISTS_GROUPS)),
]


def _settings(**extra):
    base = {"timeout_seconds": 20, "default_latest_n": 5, "default_boc_limit": 60}
    base.update(extra)
    return base


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings)).to_services()
    return store_mod.StatcanStore(services, fetcher=fetcher, clock=lambda: 1_800_000_000.0)


def _host(tmp_path, **settings):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings))
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["boc_lists", "boc_series", "statcan_cube", "statcan_status", "statcan_vectors"]
    assert {tool.toolset for tool in module.plugin.tools} == {"statcan-desk"}
    assert module.plugin.declarations()["provides_tools"] == names
    assert module.plugin.declarations()["provides_hooks"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: statcan-desk" in text and "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    for key in ("timeout_seconds:", "default_latest_n:", "default_boc_limit:"):
        assert key in text


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_without_and_with_probe(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    status = store.status()
    assert status["ok"] is True and "probe" not in status
    assert status["sources"]["bank_of_canada_valet"]["verified"] is True
    assert status["sources"]["statcan_wds"]["verified"] == "documentation"
    assert fake.requests == []

    probed = store.status(probe=True)
    assert probed["probe"]["statcan_wds"] == {"reachable": True}
    assert probed["probe"]["bank_of_canada_valet"] == {"reachable": True}
    assert len(fake.requests) == 2
    cube_req = next(r for r in fake.requests if "getCubeMetadata" in r["url"])
    assert cube_req["method"] == "POST"
    assert json.loads(cube_req["body"]) == [{"productId": 18100004}]

    failing = _store(tmp_path, FakeFetcher([
        ("getCubeMetadata", (403, b"Security Check")),
        ("bankofcanada.ca/valet/observations/", (503, b"down")),
    ]))
    degraded = failing.status(probe=True)
    assert degraded["ok"] is True
    assert degraded["probe"]["statcan_wds"]["reachable"] is False
    assert degraded["probe"]["statcan_wds"]["reason"] == "forbidden"
    assert degraded["probe"]["bank_of_canada_valet"]["reachable"] is False


# ── WDS cube ───────────────────────────────────────────────────────────────────


def test_cube_normalization_and_request_shape(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    cube = store.cube(14100287)
    req = fake.requests[0]
    assert req["url"] == "https://www150.statcan.gc.ca/t1/wds/rest/getCubeMetadata"
    assert req["method"] == "POST"
    assert json.loads(req["body"]) == [{"productId": 14100287}]
    assert req["headers"]["Content-Type"] == "application/json"
    assert cube["product_id"] == "14100287" and cube["cansim_id"] == "18-10-0004-01"
    assert cube["title_en"].startswith("Consumer Price Index")
    assert cube["frequency_code"] == 6 and cube["frequency"] == "Monthly"
    assert cube["series_count"] == 120 and cube["datapoint_count"] == 5000
    assert cube["dimensions"][0]["name_en"] == "Geography"
    assert cube["dimensions"][0]["members"] == ["Canada", "Ontario"]
    assert cube["dimensions"][0]["members_truncated"] is False
    assert cube["footnotes"] == ["Source: Statistics Canada, Consumer Price Index."]
    assert cube["subjects"] == ["2210"] and cube["surveys"] == ["2301"]
    assert cube["source_url"].endswith("pid=14100287")


def test_cube_errors(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher([("getCubeMetadata", (200, [{"status": "FAILED", "object": "no such cube"}]))]))
    with pytest.raises(store_mod.StoreError) as not_found:
        store.cube(99999999)
    assert not_found.value.reason == "not_found"
    with pytest.raises(store_mod.StoreError) as invalid:
        store.cube("abc")
    assert invalid.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as zero:
        store.cube(0)
    assert zero.value.reason == "invalid_arguments"


# ── WDS vectors ────────────────────────────────────────────────────────────────


def test_vectors_normalization_scaling_and_errors(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.vectors("793469, 999", latest_n=2)
    req = fake.requests[0]
    assert req["url"].endswith("/getDataFromVectorsAndLatestNPeriods")
    assert json.loads(req["body"]) == [{"vectorId": 793469, "latestN": 2}, {"vectorId": 999, "latestN": 2}]
    assert result["count"] == 1
    assert result["errors"] == [{"vector_id": "", "error": "VectorId 999 is invalid"}]
    vector = result["vectors"][0]
    assert vector["vector_id"] == "793469" and vector["product_id"] == "14100287"
    assert vector["count"] == 2  # latest 2 of 3
    first, second = vector["points"]
    assert first["date"] == "2026-10-01" and first["value"] == "1234"
    assert first["scalar_factor"] == "thousands" and first["value_scaled"] == "1234000"
    assert second["date"] == "2026-11-01" and second["value"] == ".."
    assert "value_scaled" not in second
    assert vector["latest"]["date"] == "2026-11-01"


def test_vectors_defaults_and_validation(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([("getDataFromVectorsAndLatestNPeriods", (200, WDS_VECTORS))])
    store = _store(tmp_path, fake, default_latest_n=2)
    result = store.vectors("793469")
    assert json.loads(fake.requests[0]["body"]) == [{"vectorId": 793469, "latestN": 2}]
    assert result["latest_n"] == 2
    for bad in ("abc", "0", "-5", "", "793469,abc"):
        with pytest.raises(store_mod.StoreError) as exc:
            store.vectors(bad)
        assert exc.value.reason == "invalid_arguments"
    too_many = ",".join(str(i) for i in range(1, 22))
    with pytest.raises(store_mod.StoreError) as exc:
        store.vectors(too_many)
    assert exc.value.reason == "invalid_arguments"

    all_failed = _store(tmp_path, FakeFetcher([
        ("getDataFromVectorsAndLatestNPeriods", (200, [{"status": "FAILED", "object": "VectorId 1 is invalid"}])),
    ]))
    with pytest.raises(store_mod.StoreError) as exc:
        all_failed.vectors("1")
    assert exc.value.reason == "not_found"


# ── Bank of Canada Valet ───────────────────────────────────────────────────────


def test_boc_series_normalization_url_and_truncation(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.boc_series("fxusdcad", start="2024-01-01", end="2024-01-04", limit=2)
    url = fake.requests[0]["url"]
    assert url == ("https://www.bankofcanada.ca/valet/observations/FXUSDCAD/json"
                   "?start_date=2024-01-01&end_date=2024-01-04")
    assert result["count"] == 2 and result["total"] == 3 and result["truncated"] is True
    assert [row["date"] for row in result["observations"]] == ["2024-01-03", "2024-01-04"]
    assert result["observations"][0]["values"] == {"FXUSDCAD": "1.3356"}
    meta = result["series"][0]
    assert meta["series"] == "FXUSDCAD" and meta["label"] == "USD/CAD"
    assert meta["unit"] == "Canadian dollars per US dollar"
    assert meta["frequency"] == "Business daily"
    assert result["terms_url"] == "https://www.bankofcanada.ca/terms/"
    assert result["start_date"] == "2024-01-01" and result["end_date"] == "2024-01-04"


def test_boc_series_validation_and_errors(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    for kwargs in ({"start": "2024/01/01"}, {"end": "2024-13-40"},
                   {"start": "2024-02-02", "end": "2024-01-01"}):
        with pytest.raises(store_mod.StoreError) as exc:
            store.boc_series("FXUSDCAD", **kwargs)
        assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.boc_series("bad series!")
    assert exc.value.reason == "invalid_arguments"

    missing = _store(tmp_path, FakeFetcher([("valet/observations/", (404, {"message": "Series NOPE not found"}))]))
    with pytest.raises(store_mod.StoreError) as exc:
        missing.boc_series("NOPE")
    assert exc.value.reason == "not_found" and exc.value.status == 404

    bad_json = _store(tmp_path, FakeFetcher([("valet/observations/", (200, b"not json"))]))
    with pytest.raises(store_mod.StoreError) as exc:
        bad_json.boc_series("FXUSDCAD")
    assert exc.value.reason == "bad_response"


def test_boc_lists_filtering_and_kinds(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    series = store.boc_lists("series", "usd")
    assert fake.requests[0]["url"].endswith("/valet/lists/series/json")
    assert series["total"] == 1 and series["count"] == 1
    assert series["items"][0]["id"] == "FXUSDCAD"
    assert series["truncated"] is False

    all_series = store.boc_lists("series", limit=2)
    assert all_series["total"] == 3 and all_series["count"] == 2 and all_series["truncated"] is True
    assert all_series["query"] is None

    groups = store.boc_lists("groups", "rate")
    assert groups["kind"] == "groups"
    assert groups["items"][0]["id"] == "FX_RATES_DAILY"
    with pytest.raises(store_mod.StoreError) as exc:
        store.boc_lists("unknown")
    assert exc.value.reason == "invalid_arguments"


def test_urllib_fetch_refuses_non_https_without_network():
    store_mod = submodule("store")
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("http://www150.statcan.gc.ca/t1/wds/rest/getAllCubesListLite")
    assert exc.value.reason == "invalid_url"


# ── tools through TestHost ─────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def cube_route(url, method, body):
        payload = json.loads(body) if body else []
        if payload and payload[0].get("productId") == 12345678:
            return {"status": "FAILED", "object": "no such cube"}
        return WDS_CUBE

    fake = FakeFetcher([("getCubeMetadata", cube_route)] + DEFAULT_ROUTES[1:])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path) as host:
        status = host.call_tool("statcan_status", {})
        assert status["plugin"] == "statcan-desk"

        cube = host.call_tool("statcan_cube", {"product_id": 14100287})
        assert cube["product_id"] == "14100287" and cube["frequency"] == "Monthly"

        vectors = host.call_tool("statcan_vectors", {"vector_ids": "793469", "latest_n": 2})
        assert vectors["count"] == 1 and vectors["vectors"][0]["count"] == 2

        boc = host.call_tool("boc_series", {"series": "FXUSDCAD", "start": "2024-01-01", "limit": 2})
        assert boc["count"] == 2

        lists = host.call_tool("boc_lists", {"kind": "series", "query": "usd"})
        assert lists["total"] == 1

        missing = host.call_tool("statcan_cube", {"product_id": 12345678})
        assert isinstance(missing, ToolError) and missing.details["reason"] in {"not_found", "upstream"}

        bad = host.call_tool("boc_series", {"series": "bad series!"})
        assert isinstance(bad, ToolError) and bad.details["reason"] == "invalid_arguments"


def test_tool_fetch_failure_is_a_tool_error(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher([
        ("getCubeMetadata", (403, b"Security Check")),
        ("bankofcanada.ca/valet/observations/", (503, b"down")),
    ]))
    with _host(tmp_path) as host:
        cube = host.call_tool("statcan_cube", {"product_id": 14100287})
        assert isinstance(cube, ToolError) and cube.details["reason"] == "forbidden"
        assert "403" in cube.message
        boc = host.call_tool("boc_series", {"series": "FXUSDCAD"})
        assert isinstance(boc, ToolError) and boc.details["reason"] == "upstream"


def test_tool_argument_validation(tmp_path):
    with _host(tmp_path) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("statcan_cube", {"product_id": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("statcan_cube", {"product_id": "14100287"})
        with pytest.raises(ArgumentError):
            host.call_tool("statcan_vectors", {"vector_ids": "793469", "latest_n": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("boc_lists", {"kind": "series", "limit": 201})


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path) as host:
        root = host.run_command("statcan", [])
        assert root.status == 0 and "Usage: eva statcan status" in root.text

        status = host.run_command("statcan status", ["--json"])
        assert status.status == 0 and json.loads(status.text)["plugin"] == "statcan-desk"

        probed = host.run_command("statcan status", ["--probe"])
        assert probed.status == 0 and "reachable" in probed.text

        cube = host.run_command("statcan cube", ["14100287", "--json"])
        assert cube.status == 0 and json.loads(cube.text)["product_id"] == "14100287"

        vectors = host.run_command("statcan vectors", ["793469", "--latest-n", "2"])
        assert vectors.status == 0 and "793469" in vectors.text

        boc = host.run_command("statcan boc", ["FXUSDCAD", "--start", "2024-01-01", "--json"])
        assert boc.status == 0 and json.loads(boc.text)["count"] == 3

        lists = host.run_command("statcan boc-lists", ["--query", "usd", "--json"])
        assert lists.status == 0 and json.loads(lists.text)["total"] == 1

        bad_id = host.run_command("statcan cube", ["abc"])
        assert bad_id.status == 1 and bad_id.text.startswith("✗")

        bad_series = host.run_command("statcan boc", ["bad series!"])
        assert bad_series.status == 1 and bad_series.text.startswith("✗")
