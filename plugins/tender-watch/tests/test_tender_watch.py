"""Tender Watch: TED and USAspending queries, errors, tools and CLI (offline)."""
from __future__ import annotations

import json

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from tender_watch_test_support import ROOT, load_package, submodule


class FakeFetcher:
    """Ordered fake HTTP fetcher: records calls and returns queued (status, headers, body)."""

    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def __call__(self, method, url, *, headers=None, body=None, timeout=20.0):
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


def json_reply(payload, status=200):
    return (status, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8"))


def _services(tmp_path, **settings):
    base = {"request_timeout_seconds": 5, "ted_api_key": ""}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def _store(tmp_path, fake, **settings):
    store_mod = submodule("store")
    return store_mod.TenderStore(_services(tmp_path, **settings), fetcher=fake)


def _ted_payload():
    return {
        "notices": [
            {
                "publication-number": "900001-2027",
                "notice-title": {"hun": "Vízkezelés", "eng": "Water treatment plant upgrade"},
                "buyer-name": {"pol": ["Example Water Utility"]},
                "buyer-country": ["POL"],
                "publication-date": "2026-12-30+01:00",
                "notice-type": "cn-standard",
                "classification-cpv": ["45000000", "45000000", "45232130"],
                "deadline-receipt-tender-date-lot": ["2027-02-10+01:00"],
                "deadline-receipt-request": ["2027-02-10T10:00:00+01:00"],
                "estimated-value-lot": ["250000.50"],
                "links": {
                    "html": {
                        "POL": "https://ted.europa.eu/pl/notice/-/detail/900001-2027",
                        "ENG": "https://ted.europa.eu/en/notice/-/detail/900001-2027",
                    }
                },
            }
        ],
        "totalNoticeCount": 1234,
        "timedOut": False,
    }


def _us_payload():
    return {
        "spending_level": "awards",
        "limit": 2,
        "results": [
            {
                "Award ID": "AWARD-0001",
                "Recipient Name": "EXAMPLE CONTRACTOR LLC",
                "Award Amount": 1250000.0,
                "Description": "Water monitoring services",
                "Start Date": "2026-01-01",
                "End Date": "2027-12-31",
                "Awarding Agency": "Example Agency",
                "Awarding Sub Agency": "Example Sub Agency",
                "Contract Award Type": "DEFINITIVE CONTRACT",
                "generated_internal_id": "CONT_AWD_AWARD-0001",
            }
        ],
        "page_metadata": {"page": 1, "hasNext": True},
    }


# -- declarations -------------------------------------------------------------


def test_manifest_tools_and_cli_registration():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["tender_status", "tender_eu", "tender_us"])
    assert all(tool.toolset == "tender" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: tender-watch" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    cli_names = {
        extension.name for extension in module.plugin.extensions if type(extension).__name__ == "CliCommand"
    }
    assert {"tender", "tender status", "tender eu", "tender us"} <= cli_names


# -- TED ----------------------------------------------------------------------


def test_ted_query_building_and_notice_parsing(tmp_path):
    fake = FakeFetcher([json_reply(_ted_payload())])
    store = _store(tmp_path, fake)
    result = store.eu(query="water treatment", country="pol", cpv="45", limit=2)
    assert result["source"] == "ted"
    assert result["total"] == 1234 and result["count"] == 1
    assert result["query"]["expert_query"] == (
        'FT ~ "water treatment" AND buyer-country = POL AND classification-cpv = 45* '
        "SORT BY publication-number DESC"
    )
    notice = result["notices"][0]
    assert notice["publication_number"] == "900001-2027"
    assert notice["title"] == "Water treatment plant upgrade"
    assert notice["buyer"] == "Example Water Utility"
    assert notice["buyer_countries"] == ["POL"]
    assert notice["publication_date"] == "2026-12-30"
    assert notice["cpv_codes"] == ["45000000", "45232130"]
    assert notice["deadline_date"] == "2027-02-10"
    assert notice["deadline_timestamp"] == "2027-02-10T10:00:00+01:00"
    assert notice["estimated_value"] == 250000.5
    assert notice["url"] == "https://ted.europa.eu/en/notice/-/detail/900001-2027"

    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.ted.europa.eu/v3/notices/search"
    body = json.loads(call["body"].decode("utf-8"))
    assert body["limit"] == 2 and body["page"] == 1
    assert "publication-number" in body["fields"] and "links" in body["fields"]
    assert "X-API-Key" not in call["headers"]
    assert "Eva Tender Watch" in call["headers"]["User-Agent"]


def test_ted_validation_escaping_key_and_limit_clamp(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([json_reply({"notices": [], "totalNoticeCount": 0, "timedOut": False})])
    store = _store(tmp_path, fake, ted_api_key="test-ted-key")
    result = store.eu(query='say "hi"', cpv="45000000", limit=500)
    assert result["count"] == 0
    call = fake.calls[0]
    body = json.loads(call["body"].decode("utf-8"))
    assert body["query"] == 'FT ~ "say \\"hi\\"" AND classification-cpv = 45000000 SORT BY publication-number DESC'
    assert body["limit"] == 100
    assert call["headers"]["X-API-Key"] == "test-ted-key"

    with pytest.raises(store_mod.TenderError) as excinfo:
        store.eu(query="")
    assert excinfo.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.TenderError):
        store.eu(query="water", country="France")
    with pytest.raises(store_mod.TenderError):
        store.eu(query="water", cpv="abc")
    assert len(fake.calls) == 1


def test_ted_upstream_errors(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply({"message": "Syntax error in expert query at line 1"}, status=400),
            json_reply({"message": "Too many requests"}, status=429),
            json_reply({"message": "Invalid API key"}, status=403),
        ]
    )
    store = _store(tmp_path, fake)
    with pytest.raises(store_mod.TenderError) as bad:
        store.eu(query="water")
    assert bad.value.reason == "invalid_query" and "Syntax error" in str(bad.value)
    with pytest.raises(store_mod.TenderError) as limited:
        store.eu(query="water")
    assert limited.value.reason == "rate_limited"
    with pytest.raises(store_mod.TenderError) as auth:
        store.eu(query="water")
    assert auth.value.reason == "auth"


# -- USAspending --------------------------------------------------------------


def test_us_request_body_and_award_parsing(tmp_path):
    fake = FakeFetcher([json_reply(_us_payload())])
    store = _store(tmp_path, fake)
    result = store.us(keyword="water monitoring", limit=3)
    assert result["source"] == "usaspending"
    assert result["count"] == 1 and result["has_more"] is True
    award = result["awards"][0]
    assert award["award_id"] == "AWARD-0001"
    assert award["recipient_name"] == "EXAMPLE CONTRACTOR LLC"
    assert award["award_amount"] == 1250000.0
    assert award["awarding_agency"] == "Example Agency"
    assert award["contract_award_type"] == "DEFINITIVE CONTRACT"
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.usaspending.gov/api/v2/search/spending_by_award/"
    body = json.loads(call["body"].decode("utf-8"))
    assert body["filters"] == {"keywords": ["water monitoring"], "award_type_codes": ["A", "B", "C", "D"]}
    assert body["limit"] == 3 and body["page"] == 1
    assert body["sort"] == "Award Amount" and body["order"] == "desc"
    assert body["subawards"] is False
    assert "Award ID" in body["fields"] and "generated_internal_id" in body["fields"]


def test_us_validation_errors_and_empty(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply({"results": [], "page_metadata": {"hasNext": False}}),
            json_reply({"message": "Server error"}, status=500),
            (200, {}, b"not json"),
        ]
    )
    store = _store(tmp_path, fake)
    empty = store.us(keyword="nothing matches", limit=500)
    assert empty["count"] == 0 and empty["has_more"] is False
    assert json.loads(fake.calls[0]["body"].decode("utf-8"))["limit"] == 100
    with pytest.raises(store_mod.TenderError) as http_err:
        store.us(keyword="water")
    assert http_err.value.reason == "http" and http_err.value.status == 500
    with pytest.raises(store_mod.TenderError) as parse_err:
        store.us(keyword="water")
    assert parse_err.value.reason == "parse"
    with pytest.raises(store_mod.TenderError) as blank:
        store.us(keyword="   ")
    assert blank.value.reason == "invalid_arguments"


def test_status_reports_settings_without_network(tmp_path):
    fake = FakeFetcher([])
    store = _store(tmp_path, fake, ted_api_key="test-ted-key")
    result = store.status()
    assert result["plugin"] == "tender-watch"
    assert result["sources"]["ted"]["api_key_required"] is False
    assert result["sources"]["ted"]["api_key_configured"] is True
    assert result["sources"]["usaspending"]["api_key_required"] is False
    assert result["limits"]["max_limit"] == 100
    assert "test-ted-key" not in json.dumps(result)
    assert fake.calls == []


# -- tools and CLI ------------------------------------------------------------


def test_tools_and_cli_offline(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply(_ted_payload()),
            json_reply(_us_payload()),
            json_reply(_ted_payload()),
            json_reply(_us_payload()),
        ]
    )
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    services = FakeServices(profile_home=tmp_path, settings={"request_timeout_seconds": 5})
    with TestHost(module.plugin, services=services, plugin_id="tender-watch") as host:
        status = host.call_tool("tender_status", {})
        assert status["plugin"] == "tender-watch"
        assert len(fake.calls) == 0

        eu = host.call_tool("tender_eu", {"query": "water treatment", "country": "POL", "cpv": "45", "limit": 1})
        assert eu["count"] == 1 and eu["notices"][0]["publication_number"] == "900001-2027"

        us = host.call_tool("tender_us", {"keyword": "water monitoring", "limit": 2})
        assert us["awards"][0]["award_id"] == "AWARD-0001"

        invalid = host.call_tool("tender_eu", {"query": "water", "country": "France"})
        assert isinstance(invalid, ToolError) and invalid.details["reason"] == "invalid_arguments"

        cli_status = host.run_command("tender status", {"json": True})
        assert cli_status.status == 0
        assert json.loads(cli_status.text)["plugin"] == "tender-watch"
        cli_status_text = host.run_command("tender status", {})
        assert cli_status_text.status == 0 and "Tender Watch" in cli_status_text.text

        cli_eu = host.run_command(
            "tender eu", {"query": "water treatment", "country": "POL", "limit": 1, "json": True}
        )
        assert cli_eu.status == 0
        assert json.loads(cli_eu.text)["notices"][0]["publication_number"] == "900001-2027"

        cli_us = host.run_command("tender us", {"keyword": "water monitoring", "json": True})
        assert cli_us.status == 0
        assert json.loads(cli_us.text)["awards"][0]["award_id"] == "AWARD-0001"

        cli_fail = host.run_command("tender eu", {"query": "water", "country": "France"})
        assert cli_fail.status == 1 and cli_fail.text.startswith("✗")
