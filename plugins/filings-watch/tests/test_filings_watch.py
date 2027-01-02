"""Filings Watch: SEC EDGAR tickers, submissions, facts, cache, tools and CLI (offline)."""
from __future__ import annotations

import json
from urllib.parse import urlparse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from filings_watch_test_support import ROOT, load_package, submodule

CLOCK = 1_800_000_000.0
CIK = 9990001
CIK10 = "0009990001"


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

    def urls(self):
        return [call["url"] for call in self.calls]


def json_reply(payload, status=200):
    return (status, {"Content-Type": "application/json"}, json.dumps(payload).encode("utf-8"))


def _services(tmp_path, **settings):
    base = {
        "request_timeout_seconds": 5,
        "sec_user_agent": "Eva Research contact@example.invalid",
        "ticker_cache_ttl_hours": 168,
    }
    base.update(settings)
    return FakeServices(profile_home=tmp_path, settings=base).to_services()


def _store(tmp_path, fake, clock=CLOCK, **settings):
    store_mod = submodule("store")
    return store_mod.FilingsStore(_services(tmp_path, **settings), fetcher=fake, clock=lambda: clock)


def _tickers_payload():
    return {
        "0": {"cik_str": CIK, "ticker": "EXMP", "title": "Example Corp"},
        "1": {"cik_str": 9990002, "ticker": "EXM-B", "title": "Example Holdings"},
    }


def _submissions_payload():
    return {
        "name": "Example Corp",
        "cik": str(CIK),
        "tickers": ["EXMP"],
        "filings": {
            "recent": {
                "accessionNumber": [
                    "0009990001-27-000010",
                    "0009990001-27-000005",
                    "0009990001-26-000020",
                ],
                "filingDate": ["2027-01-10", "2027-01-05", "2026-12-01"],
                "reportDate": ["2026-12-31", "", "2026-12-31"],
                "acceptanceDateTime": ["2027-01-10T16:00:00.000Z", "2027-01-05T08:00:00.000Z", "2026-12-01T09:00:00.000Z"],
                "form": ["10-K", "8-K", "10-K/A"],
                "items": ["", "2.02", ""],
                "isXBRL": [1, 0, 1],
                "primaryDocument": ["exmp-10k.htm", "exmp-8k.htm", ""],
                "primaryDocDescription": ["10-K", "8-K", ""],
            }
        },
    }


def _facts_payload():
    return {
        "cik": CIK,
        "entityName": "Example Corp",
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "label": "Revenues",
                    "description": "Amount of revenue recognized.",
                    "units": {
                        "USD": [
                            {
                                "start": "2026-01-01",
                                "end": "2026-09-30",
                                "val": 900,
                                "accn": "0009990001-26-000030",
                                "fy": 2026,
                                "fp": "Q3",
                                "form": "10-Q",
                                "filed": "2026-10-20",
                            },
                            {
                                "start": "2026-01-01",
                                "end": "2026-12-31",
                                "val": 1200,
                                "accn": "0009990001-27-000010",
                                "fy": 2026,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2027-01-10",
                            },
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": 1000,
                                "accn": "0009990001-26-000010",
                                "fy": 2025,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2026-01-15",
                            },
                        ]
                    },
                },
                "RevenuesCurrent": {
                    "label": "Current Revenues",
                    "units": {"USD": [{"end": "2026-12-31", "val": 400, "form": "10-K", "filed": "2027-01-10"}]},
                },
                "NetIncomeLoss": {
                    "label": "Net Income (Loss)",
                    "units": {"USD": [{"start": "2026-01-01", "end": "2026-12-31", "val": 250, "form": "10-K", "filed": "2027-01-10"}]},
                },
            },
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "label": "Common Stock Shares Outstanding",
                    "units": {"shares": [{"end": "2027-01-05", "val": 5000000, "form": "10-K", "filed": "2027-01-10"}]},
                }
            },
        },
    }


# -- declarations -------------------------------------------------------------


def test_manifest_tools_and_cli_registration():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["filings_status", "filings_recent", "filings_facts"])
    assert all(tool.toolset == "filings" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: filings-watch" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "sec_user_agent" in text and "contact@example.invalid" in text
    cli_names = {
        extension.name for extension in module.plugin.extensions if type(extension).__name__ == "CliCommand"
    }
    assert {"filings", "filings status", "filings recent", "filings facts"} <= cli_names


# -- recent filings -----------------------------------------------------------


def test_recent_filings_requests_parse_and_form_filter(tmp_path):
    fake = FakeFetcher([json_reply(_tickers_payload()), json_reply(_submissions_payload())])
    store = _store(tmp_path, fake, sec_user_agent="Example Research research@example.invalid")
    result = store.recent(ticker="exmp", forms="10-K", limit=1)
    assert result["ticker"] == "EXMP" and result["cik"] == CIK10
    assert result["company"] == "Example Corp"
    assert result["ticker_cache"] == "fetched"
    assert result["forms_filter"] == ["10-K"]
    assert result["total_recent"] == 3 and result["matched"] == 2
    assert result["count"] == 1 and result["truncated"] is True
    filing = result["filings"][0]
    assert filing["accession_number"] == "0009990001-27-000010"
    assert filing["form"] == "10-K"
    assert filing["filing_date"] == "2027-01-10" and filing["report_date"] == "2026-12-31"
    assert filing["is_xbrl"] is True
    assert filing["url"] == (
        "https://www.sec.gov/Archives/edgar/data/9990001/000999000127000010/exmp-10k.htm"
    )
    assert fake.urls() == [
        "https://www.sec.gov/files/company_tickers.json",
        f"https://data.sec.gov/submissions/CIK{CIK10}.json",
    ]
    for call in fake.calls:
        assert call["method"] == "GET"
        assert call["headers"]["User-Agent"] == "Example Research research@example.invalid"
        assert call["headers"]["Accept"] == "application/json"


def test_recent_forms_filter_matches_amendments_and_empty_result(tmp_path):
    fake = FakeFetcher([json_reply(_tickers_payload()), json_reply(_submissions_payload())])
    store = _store(tmp_path, fake)
    all_rows = store.recent(ticker="EXMP", limit=10)
    assert all_rows["matched"] == 3 and all_rows["count"] == 3 and all_rows["truncated"] is False
    assert all_rows["filings"][2]["form"] == "10-K/A"
    assert all_rows["filings"][2]["url"] is None

    fake2 = FakeFetcher([json_reply(_tickers_payload()), json_reply(_submissions_payload())])
    store2 = _store(tmp_path / "other", fake2)
    eight_k = store2.recent(ticker="EXMP", forms="8-K", limit=10)
    assert eight_k["matched"] == 1
    assert eight_k["filings"][0]["items"] == "2.02"
    assert eight_k["filings"][0]["is_xbrl"] is False

    fake3 = FakeFetcher([json_reply(_tickers_payload()), json_reply(_submissions_payload())])
    store3 = _store(tmp_path / "third", fake3)
    none = store3.recent(ticker="EXMP", forms="S-1", limit=10)
    assert none["matched"] == 0 and none["count"] == 0 and none["filings"] == []


def test_ticker_dot_dash_fallback(tmp_path):
    fake = FakeFetcher([json_reply(_tickers_payload()), json_reply(_submissions_payload())])
    store = _store(tmp_path, fake)
    result = store.recent(ticker="exm.b", limit=1)
    assert result["ticker"] == "EXM-B" and result["cik"] == "0009990002"


# -- ticker cache -------------------------------------------------------------


def test_ticker_cache_reused_and_expires(tmp_path):
    fake = FakeFetcher(
        [
            json_reply(_tickers_payload()),
            json_reply(_submissions_payload()),
            json_reply(_submissions_payload()),
            json_reply(_tickers_payload()),
            json_reply(_submissions_payload()),
        ]
    )
    services = _services(tmp_path, ticker_cache_ttl_hours=1)
    store_mod = submodule("store")
    clock = [CLOCK]
    store = store_mod.FilingsStore(services, fetcher=fake, clock=lambda: clock[0])
    first = store.recent(ticker="EXMP", limit=1)
    assert first["ticker_cache"] == "fetched" and len(fake.calls) == 2
    second = store_mod.FilingsStore(services, fetcher=fake, clock=lambda: clock[0]).recent(
        ticker="EXMP", limit=1
    )
    assert second["ticker_cache"] == "hit" and len(fake.calls) == 3
    assert fake.urls()[2] == f"https://data.sec.gov/submissions/CIK{CIK10}.json"
    clock[0] += 7200
    third = store_mod.FilingsStore(services, fetcher=fake, clock=lambda: clock[0]).recent(
        ticker="EXMP", limit=1
    )
    assert third["ticker_cache"] == "fetched" and len(fake.calls) == 5


def test_ticker_cache_disabled_with_zero_ttl(tmp_path):
    fake = FakeFetcher(
        [
            json_reply(_tickers_payload()),
            json_reply(_submissions_payload()),
            json_reply(_tickers_payload()),
            json_reply(_submissions_payload()),
        ]
    )
    services = _services(tmp_path, ticker_cache_ttl_hours=0)
    store_mod = submodule("store")
    store_mod.FilingsStore(services, fetcher=fake, clock=lambda: CLOCK).recent(ticker="EXMP", limit=1)
    store_mod.FilingsStore(services, fetcher=fake, clock=lambda: CLOCK).recent(ticker="EXMP", limit=1)
    assert len(fake.calls) == 4


# -- facts --------------------------------------------------------------------


def test_facts_with_concept_sorted_newest_first(tmp_path):
    fake = FakeFetcher([json_reply(_tickers_payload()), json_reply(_facts_payload())])
    store = _store(tmp_path, fake)
    result = store.facts(ticker="EXMP", concept="revenues", limit=2)
    assert result["found"] is True
    assert result["concept"] == "Revenues" and result["taxonomy"] == "us-gaap"
    assert result["label"] == "Revenues"
    assert result["units"] == ["USD"]
    assert result["total"] == 3 and result["count"] == 2 and result["truncated"] is True
    assert [fact["end"] for fact in result["facts"]] == ["2026-12-31", "2026-09-30"]
    assert result["facts"][0]["val"] == 1200 and result["facts"][0]["form"] == "10-K"
    assert result["facts"][0]["unit"] == "USD"
    assert fake.urls()[1] == f"https://data.sec.gov/api/xbrl/companyfacts/CIK{CIK10}.json"


def test_facts_without_concept_lists_taxonomies_and_names(tmp_path):
    fake = FakeFetcher([json_reply(_tickers_payload()), json_reply(_facts_payload())])
    result = _store(tmp_path, fake).facts(ticker="EXMP")
    assert result["found"] is None
    assert result["taxonomies"] == {"us-gaap": 3, "dei": 1}
    assert result["concept_count"] == 4
    assert result["concepts"][:3] == ["NetIncomeLoss", "Revenues", "RevenuesCurrent"]
    assert "EntityCommonStockSharesOutstanding" in result["concepts"]
    assert result["concepts_truncated"] is False


def test_facts_concept_not_found_suggests_and_dei_concept(tmp_path):
    fake = FakeFetcher(
        [
            json_reply(_tickers_payload()),
            json_reply(_facts_payload()),
            json_reply(_facts_payload()),
        ]
    )
    store = _store(tmp_path, fake)
    missing = store.facts(ticker="EXMP", concept="Revenue")
    assert missing["found"] is False
    assert "Revenues" in missing["suggestions"]
    assert "RevenuesCurrent" in missing["suggestions"]
    assert "not found" in missing["note"]

    dei = store.facts(ticker="EXMP", concept="EntityCommonStockSharesOutstanding")
    assert dei["found"] is True and dei["taxonomy"] == "dei"
    assert dei["units"] == ["shares"]
    assert dei["facts"][0]["val"] == 5000000


# -- errors -------------------------------------------------------------------


def test_validation_and_error_mapping(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([json_reply(_tickers_payload())])
    store = _store(tmp_path, fake)
    with pytest.raises(store_mod.FilingsError) as bad_ticker:
        store.recent(ticker="bad ticker!")
    assert bad_ticker.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.FilingsError) as bad_form:
        store.recent(ticker="EXMP", forms="10 K")
    assert bad_form.value.reason == "invalid_arguments"
    assert fake.calls == []

    unknown = _store(tmp_path / "unknown", FakeFetcher([json_reply(_tickers_payload())]))
    with pytest.raises(store_mod.FilingsError) as missing:
        unknown.recent(ticker="NOPE")
    assert missing.value.reason == "ticker_not_found"

    limited = _store(
        tmp_path / "rate",
        FakeFetcher([json_reply({"message": "Too many requests"}, status=429)]),
    )
    with pytest.raises(store_mod.FilingsError) as rate:
        limited.recent(ticker="EXMP")
    assert rate.value.reason == "rate_limited"

    forbidden = _store(
        tmp_path / "auth",
        FakeFetcher([json_reply({"message": "User-Agent required"}, status=403)]),
    )
    with pytest.raises(store_mod.FilingsError) as auth:
        forbidden.recent(ticker="EXMP")
    assert auth.value.reason == "auth"

    not_found = _store(
        tmp_path / "nf",
        FakeFetcher([json_reply(_tickers_payload()), json_reply({"message": "no such CIK"}, status=404)]),
    )
    with pytest.raises(store_mod.FilingsError) as nf:
        not_found.recent(ticker="EXMP")
    assert nf.value.reason == "not_found"

    bad_json = _store(
        tmp_path / "parse",
        FakeFetcher([json_reply(_tickers_payload()), (200, {}, b"not json")]),
    )
    with pytest.raises(store_mod.FilingsError) as parse:
        bad_json.recent(ticker="EXMP")
    assert parse.value.reason == "parse"


def test_user_agent_whitespace_collapsed_and_default_fallback(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([json_reply(_tickers_payload()), json_reply(_submissions_payload())])
    store = _store(tmp_path, fake, sec_user_agent="  Example Research\nresearch@example.invalid  ")
    store.recent(ticker="EXMP", limit=1)
    assert fake.calls[0]["headers"]["User-Agent"] == "Example Research research@example.invalid"
    fake2 = FakeFetcher([json_reply(_tickers_payload()), json_reply(_submissions_payload())])
    blank = _store(tmp_path / "blank", fake2, sec_user_agent="   ")
    blank.recent(ticker="EXMP", limit=1)
    assert fake2.calls[0]["headers"]["User-Agent"] == store_mod.DEFAULT_SEC_USER_AGENT


def test_status_reports_cache_and_agent_state_without_network(tmp_path):
    fake = FakeFetcher([json_reply(_tickers_payload()), json_reply(_submissions_payload())])
    services = _services(tmp_path)
    store_mod = submodule("store")
    before = store_mod.FilingsStore(services, fetcher=fake, clock=lambda: CLOCK).status()
    assert before["plugin"] == "filings-watch"
    assert before["ticker_cache"]["cached"] is False
    assert before["settings"]["sec_user_agent_is_default"] is True
    assert "contact@example.invalid" not in json.dumps(before)
    assert fake.calls == []

    store_mod.FilingsStore(services, fetcher=fake, clock=lambda: CLOCK).recent(ticker="EXMP", limit=1)
    after = store_mod.FilingsStore(services, fetcher=fake, clock=lambda: CLOCK).status()
    assert after["ticker_cache"]["cached"] is True
    assert after["ticker_cache"]["count"] == 2
    assert after["ticker_cache"]["fetched_at"] == "2027-01-15T08:00:00Z"
    custom = _store(tmp_path / "custom", FakeFetcher([]), sec_user_agent="Example Research research@example.invalid")
    assert custom.status()["settings"]["sec_user_agent_is_default"] is False


# -- tools and CLI ------------------------------------------------------------


def test_tools_and_cli_offline(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fake = FakeFetcher(
        [
            json_reply(_tickers_payload()),
            json_reply(_submissions_payload()),
            json_reply(_facts_payload()),
            json_reply(_submissions_payload()),
            json_reply(_facts_payload()),
        ]
    )
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    services = FakeServices(
        profile_home=tmp_path,
        settings={
            "request_timeout_seconds": 5,
            "sec_user_agent": "Eva Research contact@example.invalid",
            "ticker_cache_ttl_hours": 168,
        },
    )
    with TestHost(module.plugin, services=services, plugin_id="filings-watch") as host:
        status = host.call_tool("filings_status", {})
        assert status["plugin"] == "filings-watch"
        assert len(fake.calls) == 0

        recent = host.call_tool("filings_recent", {"ticker": "EXMP", "forms": "10-K", "limit": 1})
        assert recent["count"] == 1 and recent["matched"] == 2
        assert recent["ticker_cache"] == "fetched"

        facts = host.call_tool("filings_facts", {"ticker": "EXMP", "concept": "Revenues", "limit": 1})
        assert facts["found"] is True and facts["facts"][0]["val"] == 1200
        assert facts["ticker_cache"] == "hit"

        invalid = host.call_tool("filings_recent", {"ticker": "NOPE"})
        assert isinstance(invalid, ToolError) and invalid.details["reason"] == "ticker_not_found"

        cli_status = host.run_command("filings status", {"json": True})
        assert cli_status.status == 0
        assert json.loads(cli_status.text)["ticker_cache"]["count"] == 2
        cli_status_text = host.run_command("filings status", {})
        assert cli_status_text.status == 0 and "Filings Watch" in cli_status_text.text

        cli_recent = host.run_command("filings recent", {"ticker": "EXMP", "limit": 2, "json": True})
        assert cli_recent.status == 0
        assert json.loads(cli_recent.text)["count"] == 2

        cli_facts = host.run_command(
            "filings facts", {"ticker": "EXMP", "concept": "Revenues", "limit": 2, "json": True}
        )
        assert cli_facts.status == 0
        assert json.loads(cli_facts.text)["count"] == 2

        cli_fail = host.run_command("filings recent", {"ticker": "NOPE"})
        assert cli_fail.status == 1 and cli_fail.text.startswith("✗")
