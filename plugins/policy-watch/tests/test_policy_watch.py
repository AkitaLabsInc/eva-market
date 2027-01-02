"""Policy Watch: Federal Register, Congress.gov, GOV.UK, tools and CLI (offline)."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from policy_watch_test_support import ROOT, load_package, submodule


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
    base = {"request_timeout_seconds": 5, "congress_api_key": ""}
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def _store(tmp_path, fake, **settings):
    store_mod = submodule("store")
    return store_mod.PolicyStore(_services(tmp_path, **settings), fetcher=fake)


def _fr_payload():
    return {
        "count": 420,
        "total_pages": 42,
        "results": [
            {
                "title": "Basin Regulations; Water Code",
                "type": "Proposed Rule",
                "abstract": "The Commission proposes to amend its Water Code.",
                "document_number": "2026-20480",
                "html_url": "https://www.federalregister.gov/documents/2026/10/06/2026-20480/basin-regulations-water-code",
                "publication_date": "2026-10-06",
                "agencies": [{"name": "Example Commission", "raw_name": "EXAMPLE COMMISSION"}],
            }
        ],
    }


def _congress_payload():
    return {
        "bills": [
            {
                "congress": 119,
                "number": "123",
                "type": "HR",
                "title": "Water Infrastructure Modernization Act",
                "originChamber": "House",
                "introducedDate": "2026-02-01",
                "updateDate": "2026-03-05T12:00:00Z",
                "latestAction": {"actionDate": "2026-03-04", "text": "Referred to committee."},
                "url": "https://api.congress.gov/v3/bill/119/hr/123?format=json",
            },
            {
                "congress": 119,
                "number": "45",
                "type": "S",
                "title": "Water Quality Study Act",
                "originChamber": "Senate",
                "introducedDate": "2026-01-15",
                "updateDate": "2026-02-01T09:30:00Z",
                "latestAction": {"actionDate": "2026-01-30", "text": "Read twice."},
                "url": "https://api.congress.gov/v3/bill/119/s/45?format=json",
            },
            {
                "congress": 119,
                "number": "7",
                "type": "HR",
                "title": "Clean Energy Grants Act",
                "originChamber": "House",
                "introducedDate": "2026-01-10",
                "updateDate": "2026-01-20T08:00:00Z",
                "latestAction": {"actionDate": "2026-01-18", "text": "Introduced."},
                "url": "https://api.congress.gov/v3/bill/119/hr/7?format=json",
            },
        ],
        "pagination": {"count": 500},
    }


def _govuk_payload():
    return {
        "total": 88,
        "results": [
            {
                "title": "Water abstraction licences",
                "link": "/guidance/water-abstraction-licences",
                "description": "How to apply for and manage a water abstraction licence.",
                "public_timestamp": "2026-11-02T10:30:00Z",
                "format": "guidance",
                "document_type": "detailed_guide",
                "organisations": [{"title": "Environment Agency", "slug": "environment-agency"}],
            }
        ],
    }


# -- declarations -------------------------------------------------------------


def test_manifest_tools_and_cli_registration():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["policy_status", "policy_search"])
    assert all(tool.toolset == "policy" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: policy-watch" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "congress_api_key" in text
    cli_names = {
        extension.name for extension in module.plugin.extensions if type(extension).__name__ == "CliCommand"
    }
    assert {"policy", "policy status", "policy search"} <= cli_names


# -- Federal Register ---------------------------------------------------------


def test_federal_register_search_and_parsing(tmp_path):
    fake = FakeFetcher([json_reply(_fr_payload())])
    store = _store(tmp_path, fake)
    result = store.search(query="water code", sources="fr", limit=2)
    assert result["sources_requested"] == ["federal_register"]
    assert result["sources_ok"] == ["federal_register"]
    assert result["partial"] is False and result["errors"] == {}
    assert result["totals"] == {"federal_register": 420}
    assert result["count"] == 1
    item = result["results"][0]
    assert item["source"] == "federal_register"
    assert item["id"] == "2026-20480"
    assert item["date"] == "2026-10-06"
    assert item["type"] == "Proposed Rule"
    assert item["meta"]["agencies"] == ["Example Commission"]
    parsed = urlparse(fake.urls()[0])
    assert parsed.netloc == "www.federalregister.gov"
    assert parsed.path == "/api/v1/documents.json"
    query = parse_qs(parsed.query)
    assert query["conditions[term]"] == ["water code"]
    assert query["per_page"] == ["2"]
    assert query["order"] == ["newest"]
    assert "Eva Policy Watch" in fake.calls[0]["headers"]["User-Agent"]


# -- GOV.UK -------------------------------------------------------------------


def test_govuk_search_and_parsing(tmp_path):
    fake = FakeFetcher([json_reply(_govuk_payload())])
    store = _store(tmp_path, fake)
    result = store.search(query="water abstraction", sources="uk", limit=5)
    assert result["sources_ok"] == ["govuk"]
    assert result["totals"] == {"govuk": 88}
    item = result["results"][0]
    assert item["source"] == "govuk"
    assert item["id"] == "/guidance/water-abstraction-licences"
    assert item["url"] == "https://www.gov.uk/guidance/water-abstraction-licences"
    assert item["date"] == "2026-11-02"
    assert item["type"] == "guidance"
    assert item["meta"]["organisations"] == ["Environment Agency"]
    parsed = urlparse(fake.urls()[0])
    assert parsed.netloc == "www.gov.uk" and parsed.path == "/api/search.json"
    assert parse_qs(parsed.query) == {"q": ["water abstraction"], "count": ["5"]}


# -- Congress.gov -------------------------------------------------------------


def test_congress_search_filters_titles_locally_with_header_key(tmp_path):
    fake = FakeFetcher([json_reply(_congress_payload())])
    store = _store(tmp_path, fake, congress_api_key="test-congress-key")
    result = store.search(query="water infrastructure", sources="congress", limit=5)
    assert result["sources_ok"] == ["congress"]
    assert result["totals"] == {"congress": 500}
    assert result["count"] == 1
    item = result["results"][0]
    assert item["id"] == "HR 123"
    assert item["title"] == "Water Infrastructure Modernization Act"
    assert item["url"] == "https://www.congress.gov/bill/119th-congress/house-bill/123"
    assert item["meta"]["congress"] == 119
    assert item["meta"]["latest_action"] == "Referred to committee."
    assert "no keyword search" in result["notes"]["congress"]
    assert "Fetched 3 recent bill(s)" in result["notes"]["congress"]
    call = fake.calls[0]
    assert call["headers"]["X-Api-Key"] == "test-congress-key"
    assert "test-congress-key" not in call["url"]
    assert "test-congress-key" not in json.dumps(result)
    parsed = urlparse(call["url"])
    assert parsed.netloc == "api.congress.gov" and parsed.path == "/v3/bill"
    assert parse_qs(parsed.query) == {"format": ["json"], "limit": ["250"]}


def test_congress_missing_key_skipped_with_other_sources(tmp_path):
    fake = FakeFetcher([json_reply(_fr_payload()), json_reply(_govuk_payload())])
    store = _store(tmp_path, fake)
    result = store.search(query="water", sources="federal_register,congress,govuk", limit=3)
    assert result["sources_ok"] == ["federal_register", "govuk"]
    assert result["errors"]["congress"]["reason"] == "missing_api_key"
    assert "congress_api_key" in result["errors"]["congress"]["message"]
    assert result["partial"] is True
    assert result["count"] == 2
    assert len(fake.calls) == 2


def test_congress_missing_key_alone_is_error(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([])
    store = _store(tmp_path, fake)
    with pytest.raises(store_mod.PolicyError) as excinfo:
        store.search(query="water", sources="congress")
    assert excinfo.value.reason == "missing_api_key"
    assert "congress_api_key" in str(excinfo.value)
    assert fake.calls == []


def test_congress_key_rejected_maps_to_reason(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply({"error": {"code": "API_KEY_MISSING", "message": "No api_key was supplied."}}, status=403),
            json_reply({"error": {"code": "API_KEY_INVALID", "message": "Invalid key"}}, status=403),
        ]
    )
    store = _store(tmp_path, fake, congress_api_key="bad-key")
    with pytest.raises(store_mod.PolicyError) as missing:
        store.search(query="water", sources="congress")
    assert missing.value.reason == "missing_api_key"
    with pytest.raises(store_mod.PolicyError) as invalid:
        store.search(query="water", sources="congress")
    assert invalid.value.reason == "auth"


# -- combined search / errors -------------------------------------------------


def test_partial_failure_and_all_failed(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply({"errors": {"term": "is invalid"}}, status=500),
            json_reply(_govuk_payload()),
            json_reply({"message": "busy"}, status=503),
            json_reply({"message": "down"}, status=503),
            json_reply({"message": "busy"}, status=503),
        ]
    )
    store = _store(tmp_path, fake)
    partial = store.search(query="water", sources="federal_register,govuk", limit=1)
    assert partial["partial"] is True and partial["sources_ok"] == ["govuk"]
    assert partial["errors"]["federal_register"]["reason"] == "http"
    assert partial["count"] == 1

    with pytest.raises(store_mod.PolicyError) as failed:
        store.search(query="water", sources="govuk")
    assert failed.value.reason == "http" and "GOV.UK: HTTP 503" in str(failed.value)

    with pytest.raises(store_mod.PolicyError) as all_failed:
        store.search(query="water", sources="federal_register,govuk")
    assert all_failed.value.reason == "http" and "all sources failed" in str(all_failed.value)


def test_validation_aliases_and_limit_clamp(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([json_reply(_fr_payload()), json_reply(_govuk_payload())])
    store = _store(tmp_path, fake)
    with pytest.raises(store_mod.PolicyError) as bad_source:
        store.search(query="water", sources="wikipedia")
    assert bad_source.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.PolicyError) as blank:
        store.search(query="  ", sources="fr")
    assert blank.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.PolicyError) as too_long:
        store.search(query="x" * 201, sources="fr")
    assert too_long.value.reason == "invalid_arguments"
    assert fake.calls == []

    result = store.search(query="water", sources="fr, uk", limit=500)
    assert result["sources_requested"] == ["federal_register", "govuk"]
    assert result["limit_per_source"] == 100
    assert result["count"] == 2
    assert parse_qs(urlparse(fake.urls()[0]).query)["per_page"] == ["100"]
    assert parse_qs(urlparse(fake.urls()[1]).query)["count"] == ["100"]

    assert store_mod.parse_sources("all") == ["federal_register", "congress", "govuk"]
    assert store_mod.parse_sources("") == ["federal_register", "congress", "govuk"]


def test_status_reports_key_state_without_network(tmp_path):
    fake = FakeFetcher([])
    missing = _store(tmp_path, fake).status()
    assert missing["plugin"] == "policy-watch"
    assert missing["sources"]["congress"]["api_key_required"] is True
    assert missing["sources"]["congress"]["configured"] is False
    assert missing["sources"]["congress"]["status"] == "missing_api_key"
    assert missing["sources"]["federal_register"]["api_key_required"] is False
    assert missing["sources"]["govuk"]["api_key_required"] is False
    configured = _store(tmp_path, fake, congress_api_key="test-congress-key").status()
    assert configured["sources"]["congress"]["configured"] is True
    assert configured["sources"]["congress"]["status"] == "ready"
    assert "test-congress-key" not in json.dumps(configured)
    assert fake.calls == []


# -- tools and CLI ------------------------------------------------------------


def test_tools_and_cli_offline(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply(_fr_payload()),
            json_reply(_congress_payload()),
            json_reply(_govuk_payload()),
            json_reply(_fr_payload()),
            json_reply(_govuk_payload()),
            json_reply(_fr_payload()),
            json_reply(_govuk_payload()),
        ]
    )
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    services = FakeServices(
        profile_home=tmp_path,
        settings={"request_timeout_seconds": 5, "congress_api_key": "test-congress-key"},
    )
    with TestHost(module.plugin, services=services, plugin_id="policy-watch") as host:
        status = host.call_tool("policy_status", {})
        assert status["plugin"] == "policy-watch"
        assert status["settings"]["congress_api_key_configured"] is True
        assert len(fake.calls) == 0

        results = host.call_tool("policy_search", {"query": "water infrastructure", "limit": 2})
        assert results["sources_ok"] == ["federal_register", "congress", "govuk"]
        assert results["count"] == 3
        assert {item["source"] for item in results["results"]} == {
            "federal_register", "congress", "govuk"
        }

        invalid = host.call_tool("policy_search", {"query": "water", "sources": "wikipedia"})
        assert isinstance(invalid, ToolError) and invalid.details["reason"] == "invalid_arguments"

        cli_status = host.run_command("policy status", {"json": True})
        assert cli_status.status == 0
        assert json.loads(cli_status.text)["plugin"] == "policy-watch"
        cli_status_text = host.run_command("policy status", {})
        assert cli_status_text.status == 0 and "Congress.gov" in cli_status_text.text

        cli_search = host.run_command(
            "policy search", {"query": "water", "sources": "fr,uk", "limit": 1, "json": True}
        )
        assert cli_search.status == 0
        payload = json.loads(cli_search.text)
        assert payload["sources_ok"] == ["federal_register", "govuk"] and payload["count"] == 2

        cli_search_text = host.run_command(
            "policy search", {"query": "water", "sources": "fr,uk", "limit": 1}
        )
        assert cli_search_text.status == 0
        assert "[federal_register]" in cli_search_text.text and "[govuk]" in cli_search_text.text

        cli_fail = host.run_command("policy search", {"query": "water", "sources": "wikipedia"})
        assert cli_fail.status == 1 and cli_fail.text.startswith("✗")


def test_tools_missing_congress_key_returns_tool_error(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fake = FakeFetcher([])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    services = FakeServices(profile_home=tmp_path, settings={"request_timeout_seconds": 5})
    with TestHost(module.plugin, services=services, plugin_id="policy-watch") as host:
        result = host.call_tool("policy_search", {"query": "water", "sources": "congress"})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "missing_api_key"
        assert "congress_api_key" in result.message
        assert fake.calls == []
