"""Recall Watch: openFDA, NHTSA VIN/recalls, watchlist, tools and CLI (offline)."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from recall_watch_test_support import ROOT, load_package, submodule

CLOCK = 1_800_000_000.0
VIN = "1M8GDM9AXKP042788"


class FakeFetcher:
    """Ordered fake HTTP fetcher: records calls and returns queued (status, headers, body)."""

    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def __call__(self, method, url, *, headers=None, body=None, timeout=15.0):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "body": body,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError(f"unexpected request: {method} {url}")
        item = self.responses.pop(0)
        if callable(item):
            item = item(self.calls[-1])
        if isinstance(item, BaseException):
            raise item
        return item

    def urls(self):
        return [call["url"] for call in self.calls]


def json_reply(payload, status=200):
    return (status, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8"))


def _services(tmp_path, **settings):
    base = {"request_timeout_seconds": 5, "fda_api_key": "", "max_watch_items": 10}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def _store(tmp_path, fake, **settings):
    store_mod = submodule("store")
    return store_mod.RecallStore(_services(tmp_path, **settings), fetcher=fake, clock=lambda: CLOCK)


def _fda_payload():
    return {
        "meta": {"results": {"skip": 0, "limit": 1, "total": 42}},
        "results": [
            {
                "recall_number": "F-0001-2027",
                "status": "Ongoing",
                "classification": "Class II",
                "product_type": "Food",
                "product_description": "Canned vegetable soup, 400 g",
                "reason_for_recall": "Undeclared milk allergen",
                "recalling_firm": "Example Foods Co",
                "report_date": "20270105",
                "recall_initiation_date": "20261220",
                "center_classification_date": "20270103",
                "voluntary_mandated": "Voluntary: Firm initiated",
                "distribution_pattern": "Regional retail stores",
                "state": "NY",
                "country": "United States",
                "event_id": "90001",
                "openfda": {"brand_name": ["Example Soup"], "generic_name": ["Vegetable Soup"]},
            }
        ],
    }


def _vehicle_payload():
    return {
        "Count": 2,
        "Message": "Results returned successfully",
        "results": [
            {
                "Manufacturer": "Example Motors",
                "NHTSACampaignNumber": "27V001000",
                "parkIt": False,
                "parkOutSide": False,
                "overTheAirUpdate": True,
                "ReportReceivedDate": "01/15/2027",
                "Component": "ELECTRICAL SYSTEM: SOFTWARE",
                "Summary": "Software may stall the display.",
                "Consequence": "Reduced visibility.",
                "Remedy": "Dealer software update.",
                "Notes": "Owners notified.",
                "Make": "EXAMPLE",
                "Model": "SEDAN",
                "ModelYear": "2020",
            },
            {
                "Manufacturer": "Example Motors",
                "NHTSACampaignNumber": "27V002000",
                "parkIt": True,
                "parkOutSide": False,
                "overTheAirUpdate": False,
                "ReportReceivedDate": "02/01/2027",
                "Component": "BRAKES",
                "Summary": "Brake line corrosion.",
                "Consequence": "Braking loss.",
                "Remedy": "Replace lines.",
                "Notes": "",
                "Make": "EXAMPLE",
                "Model": "SEDAN",
                "ModelYear": "2020",
            },
        ],
    }


def _vin_payload():
    return {
        "Count": 1,
        "Message": "Results returned successfully",
        "Results": [
            {
                "VIN": VIN,
                "Make": "EXAMPLE MOTORS",
                "Model": "Sample Van",
                "ModelYear": "1989",
                "Series": "SV",
                "Trim": "",
                "BodyClass": "Van",
                "VehicleType": "TRUCK",
                "FuelTypePrimary": "Gasoline",
                "EngineHP": "150",
                "DisplacementL": "4.3",
                "PlantCountry": "CANADA",
                "Manufacturer": "EXAMPLE MOTORS, INC.",
                "ErrorCode": "0",
                "ErrorText": "0 - VIN decoded clean.",
                "AdditionalErrorText": "",
            }
        ],
    }


# -- declarations -------------------------------------------------------------


def test_manifest_tools_and_cli_registration():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        ["recall_status", "recall_fda", "recall_vin", "recall_vehicle", "recall_watchlist"]
    )
    assert all(tool.toolset == "recall" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: recall-watch" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    cli_names = {
        extension.name for extension in module.plugin.extensions if type(extension).__name__ == "CliCommand"
    }
    assert {"recall", "recall status", "recall fda", "recall vin", "recall vehicle", "recall watchlist"} <= cli_names


# -- openFDA ------------------------------------------------------------------


def test_fda_request_parameters_and_parsing(tmp_path):
    fake = FakeFetcher([json_reply(_fda_payload())])
    store = _store(tmp_path, fake, fda_api_key="test-openfda-key")
    result = store.fda(category="food", search='product_description:"soup"', limit=5)
    assert result["source"] == "openfda_food"
    assert result["total"] == 42 and result["count"] == 1
    recall = result["recalls"][0]
    assert recall["recall_number"] == "F-0001-2027"
    assert recall["report_date"] == "2027-01-05"
    assert recall["recall_initiation_date"] == "2026-12-20"
    assert recall["brands"] == ["Example Soup"]
    call = fake.calls[0]
    assert call["method"] == "GET"
    parsed = urlparse(call["url"])
    assert parsed.netloc == "api.fda.gov" and parsed.path == "/food/enforcement.json"
    params = parse_qs(parsed.query)
    assert params["search"] == ['product_description:"soup"']
    assert params["limit"] == ["5"]
    assert params["api_key"] == ["test-openfda-key"]
    assert "Eva Recall Watch" in call["headers"]["User-Agent"]


def test_fda_drug_category_and_limit_clamp(tmp_path):
    fake = FakeFetcher([json_reply({"meta": {"results": {"total": 0}}, "results": []})])
    store = _store(tmp_path, fake)
    result = store.fda(category="drug", search="", limit=500)
    assert result["category"] == "drug" and result["count"] == 0
    parsed = urlparse(fake.urls()[0])
    assert parsed.path == "/drug/enforcement.json"
    assert parse_qs(parsed.query)["limit"] == ["100"]
    assert "api_key" not in parse_qs(parsed.query)
    with pytest.raises(submodule("store").RecallError) as excinfo:
        store.fda(category="cosmetic")
    assert excinfo.value.reason == "invalid_arguments"


def test_fda_not_found_is_empty_and_errors_are_clean(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply({"error": {"code": "NOT_FOUND", "message": "No matches found!"}}, status=404),
            json_reply({"error": {"code": "BAD_REQUEST", "message": "Unparseable search"}}, status=400),
            json_reply({"error": {"code": "OVER_RATE_LIMIT", "message": "Too many requests"}}, status=429),
        ]
    )
    store = _store(tmp_path, fake)
    empty = store.fda(search='recalling_firm:"No Such Firm"')
    assert empty["count"] == 0 and empty["total"] == 0 and empty["recalls"] == []
    with pytest.raises(store_mod.RecallError) as bad:
        store.fda(search="product_description:(")
    assert bad.value.reason == "invalid_query" and "Unparseable search" in str(bad.value)
    with pytest.raises(store_mod.RecallError) as limited:
        store.fda()
    assert limited.value.reason == "rate_limited"
    assert "test-openfda-key" not in str(limited.value)


def test_network_failure_wrapped(tmp_path):
    store_mod = submodule("store")

    def boom(*args, **kwargs):
        raise OSError("connection refused")

    store = _store(tmp_path, boom)
    with pytest.raises(store_mod.RecallError) as excinfo:
        store.fda()
    assert excinfo.value.reason == "network"


# -- NHTSA --------------------------------------------------------------------


def test_vin_decode_and_validation(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([json_reply(_vin_payload())])
    store = _store(tmp_path, fake)
    result = store.vin(VIN.lower())
    assert result["vin"] == VIN and result["clean_decode"] is True
    vehicle = result["vehicle"]
    assert vehicle["make"] == "EXAMPLE MOTORS"
    assert vehicle["model_year"] == 1989
    assert vehicle["engine_hp"] == 150.0 and vehicle["displacement_l"] == 4.3
    assert vehicle["trim"] is None
    parsed = urlparse(fake.urls()[0])
    assert parsed.netloc == "vpic.nhtsa.dot.gov"
    assert parsed.path == f"/api/vehicles/DecodeVinValues/{VIN}"
    assert parse_qs(parsed.query) == {"format": ["json"]}
    with pytest.raises(store_mod.RecallError) as bad:
        store.vin("12345")
    assert bad.value.reason == "invalid_vin"
    assert len(fake.calls) == 1


def test_vin_nonzero_error_code_is_reported(tmp_path):
    payload = _vin_payload()
    payload["Results"][0]["ErrorCode"] = "5"
    payload["Results"][0]["ErrorText"] = "5 - VIN has errors in some positions"
    fake = FakeFetcher([json_reply(payload)])
    result = _store(tmp_path, fake).vin(VIN)
    assert result["clean_decode"] is False
    assert result["error_code"] == "5"
    assert "errors" in result["error_text"]


def test_vehicle_recalls_query_and_limit(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([json_reply(_vehicle_payload())])
    store = _store(tmp_path, fake)
    result = store.vehicle(make="Example", model="Sedan", year=2020, limit=1)
    assert result["total"] == 2 and result["count"] == 1
    recall = result["recalls"][0]
    assert recall["campaign_number"] == "27V001000"
    assert recall["report_received_date"] == "2027-01-15"
    assert recall["model_year"] == 2020
    assert recall["over_the_air_update"] is True
    parsed = urlparse(fake.urls()[0])
    assert parsed.netloc == "api.nhtsa.gov" and parsed.path == "/recalls/recallsByVehicle"
    query = parse_qs(parsed.query)
    assert query == {"make": ["Example"], "model": ["Sedan"], "modelYear": ["2020"]}
    assert "year" not in query
    with pytest.raises(store_mod.RecallError) as bad:
        store.vehicle(make="Example", model="Sedan", year=1700)
    assert bad.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.RecallError):
        store.vehicle(make="", model="Sedan", year=2020)
    assert len(fake.calls) == 1


def test_vehicle_no_results_and_http_error(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply({"Count": 0, "Message": "Results returned successfully", "results": []}),
            json_reply({"Message": "Server error"}, status=500),
        ]
    )
    store = _store(tmp_path, fake)
    empty = store.vehicle(make="Example", model="Hatch", year=2021)
    assert empty["count"] == 0 and empty["total"] == 0 and empty["recalls"] == []
    with pytest.raises(store_mod.RecallError) as excinfo:
        store.vehicle(make="Example", model="Hatch", year=2021)
    assert excinfo.value.reason == "http" and excinfo.value.status == 500


# -- watchlist ----------------------------------------------------------------


def test_watchlist_add_list_duplicate_remove_and_check(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply(_fda_payload()),
            json_reply(_vehicle_payload()),
        ]
    )
    store = _store(tmp_path, fake)
    added_fda = store.watchlist(action="add", kind="fda", category="food", search='product_description:"soup"')
    assert added_fda["created"] is True and added_fda["item"]["id"] == 1
    duplicate = store.watchlist(action="add", kind="fda", category="food", search='PRODUCT_DESCRIPTION:"SOUP"')
    assert duplicate["created"] is False and duplicate["item"]["id"] == 1
    added_vehicle = store.watchlist(
        action="add", kind="vehicle", make="Example", model="Sedan", year=2020, label="Fleet sedan"
    )
    assert added_vehicle["created"] is True and added_vehicle["item"]["id"] == 2
    listed = store.watchlist(action="list")
    assert listed["count"] == 2
    assert [item["kind"] for item in listed["items"]] == ["fda", "vehicle"]
    assert listed["items"][0]["created_iso"] == "2027-01-15T08:00:00Z"

    checked = store.watchlist(action="check", limit=5)
    assert checked["checked"] == 2 and checked["matches"] == 3
    assert checked["items"][0]["matches"][0]["recall_number"] == "F-0001-2027"
    assert checked["items"][1]["count"] == 2
    assert checked["items"][1]["matches"][0]["campaign_number"] == "27V001000"
    assert 'search=product_description%3A%22soup%22' in fake.urls()[0]
    assert "modelYear=2020" in fake.urls()[1]

    removed = store.watchlist(action="remove", item_id=1)
    assert removed["removed"] == 1 and removed["count"] == 1
    with pytest.raises(store_mod.RecallError) as missing:
        store.watchlist(action="remove", item_id=99)
    assert missing.value.reason == "not_found"
    with pytest.raises(store_mod.RecallError) as invalid:
        store.watchlist(action="add", kind="vehicle", make="Example", model="Sedan", year=1800)
    assert invalid.value.reason == "invalid_arguments"


def test_watchlist_check_isolates_item_errors_and_caps_size(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([json_reply({"Message": "boom"}, status=503)])
    store = _store(tmp_path, fake, max_watch_items=1)
    store.watchlist(action="add", kind="fda", category="drug", search='recalling_firm:"No Such Firm"')
    with pytest.raises(store_mod.RecallError) as full:
        store.watchlist(action="add", kind="vehicle", make="Example", model="Sedan", year=2020)
    assert full.value.reason == "watchlist_full"
    checked = store.watchlist(action="check")
    assert checked["checked"] == 1 and checked["matches"] == 0
    report = checked["items"][0]
    assert report["count"] == 0 and report["reason"] == "http" and "503" in report["error"]


# -- tools and CLI ------------------------------------------------------------


def test_tools_and_cli_offline(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply(_fda_payload()),
            json_reply(_vin_payload()),
            json_reply(_vehicle_payload()),
        ]
    )
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    services = FakeServices(
        profile_home=tmp_path, settings={"request_timeout_seconds": 5, "max_watch_items": 10}
    )
    with TestHost(module.plugin, services=services, plugin_id="recall-watch") as host:
        status = host.call_tool("recall_status", {})
        assert status["plugin"] == "recall-watch"
        assert len(fake.calls) == 0

        fda = host.call_tool("recall_fda", {"category": "food", "search": "soup", "limit": 2})
        assert fda["count"] == 1 and fda["recalls"][0]["classification"] == "Class II"

        decoded = host.call_tool("recall_vin", {"vin": VIN})
        assert decoded["vehicle"]["make"] == "EXAMPLE MOTORS"

        recalls = host.call_tool("recall_vehicle", {"make": "Example", "model": "Sedan", "year": 2020, "limit": 2})
        assert recalls["count"] == 2

        invalid = host.call_tool("recall_vin", {"vin": "NOT-A-VIN"})
        assert isinstance(invalid, ToolError) and invalid.details["reason"] == "invalid_vin"

        cli_status = host.run_command("recall status", {"json": True})
        assert cli_status.status == 0
        assert json.loads(cli_status.text)["plugin"] == "recall-watch"
        cli_status_text = host.run_command("recall status", {})
        assert cli_status_text.status == 0 and "Recall Watch" in cli_status_text.text

        cli_fail = host.run_command("recall vin", {"vin": "bad"})
        assert cli_fail.status == 1 and cli_fail.text.startswith("✗")

        cli_watch = host.run_command(
            "recall watchlist",
            {"action": "add", "kind": "vehicle", "make": "Example", "model": "Sedan", "year": 2020, "json": True},
        )
        assert cli_watch.status == 0
        assert json.loads(cli_watch.text)["item"]["kind"] == "vehicle"
        cli_list = host.run_command("recall watchlist", {"json": True})
        assert json.loads(cli_list.text)["count"] == 1
