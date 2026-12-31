"""Offline tests for the sec-edgar plugin: client transport policy, domain functions, tools, CLI."""

from __future__ import annotations

import json

import pytest

from conftest import FakeHttp, USER_AGENT, submodule

from hermes_sdk import CliResult, ToolError


# ── client: transport policy, user agent, errors ───────────────────────────


def test_resolve_user_agent_precedence(services, tmp_path):
    client_mod = submodule("client")
    assert client_mod.resolve_user_agent(services) == USER_AGENT
    from hermes_sdk.testing import FakeServices

    bare = FakeServices(profile_home=tmp_path, secrets={}, settings={}).to_services()
    assert client_mod.resolve_user_agent(bare) == client_mod.DEFAULT_USER_AGENT
    with_setting = FakeServices(
        profile_home=tmp_path, secrets={}, settings={"user_agent": "Acme Research ops@acme.test"}
    ).to_services()
    assert client_mod.resolve_user_agent(with_setting) == "Acme Research ops@acme.test"


def test_validate_url_allows_only_sec_hosts():
    client_mod = submodule("client")
    url = "https://www.sec.gov/Archives/edgar/data/320193/0000320193-26-000026/index.json"
    assert client_mod.validate_url(url, client_mod.WWW_HOSTS) == url
    for bad in (
        "http://www.sec.gov/x",
        "https://evil.example.com/x",
        "https://user:pw@www.sec.gov/x",
        "https://www.sec.gov:8443/x",
    ):
        with pytest.raises(client_mod.EdgarInputError):
            client_mod.validate_url(bad, client_mod.WWW_HOSTS)


def test_requests_send_descriptive_user_agent(make_client, fake_http):
    client = make_client()
    client.ticker_index()
    assert fake_http.requests, "expected at least one request"
    headers = fake_http.requests[-1]["headers"]
    assert headers["User-Agent"] == USER_AGENT
    assert headers["Accept"] == "application/json"


def test_404_becomes_not_found_and_500_becomes_http_error(make_client, fake_http):
    client_mod = submodule("client")
    client = make_client(max_retries=0)
    fake_http.status_overrides["submissions/CIK"] = 404
    with pytest.raises(client_mod.EdgarNotFound):
        client.submissions(320193)
    fake_http.status_overrides["submissions/CIK"] = 500
    with pytest.raises(client_mod.EdgarHTTPError) as info:
        client.submissions(320193)
    assert info.value.status == 500


def test_cache_serves_second_call_without_network(make_client, fake_http):
    client = make_client()
    first = client.ticker_index()
    calls = len(fake_http.requests)
    second = client.ticker_index()
    assert first == second
    assert len(fake_http.requests) == calls


# ── domain functions ───────────────────────────────────────────────────────


def test_company_profile_by_ticker_and_cik(make_client):
    filings = submodule("filings")
    client = make_client()
    data = filings.get_company(client, "AAPL")
    assert data["name"] == "Apple Inc."
    assert data["cik"] == "0000320193"
    assert data["tickers"] == ["AAPL"]
    assert data["exchanges"] == ["Nasdaq"]
    assert data["sic"] == "3571"
    assert data["source_url"].endswith("CIK0000320193.json")
    by_cik = filings.get_company(client, "320193")
    assert by_cik["cik"] == "0000320193"


def test_unknown_company_raises_not_found(make_client):
    filings = submodule("filings")
    client_mod = submodule("client")
    with pytest.raises(client_mod.EdgarNotFound):
        filings.get_company(make_client(), "ZZZZNOTATICKER")


def test_filings_default_forms_and_filter(make_client):
    filings = submodule("filings")
    client = make_client()
    data = filings.get_filings(client, "AAPL", limit=5)
    assert data["company"] == "Apple Inc."
    assert data["forms"] == ["10-K", "10-Q", "8-K"]
    assert data["returned"] == len(data["filings"]) == 5
    first = data["filings"][0]
    assert {"form", "filed", "accession", "primary_document_url"} <= set(first)
    assert first["primary_document_url"].startswith("https://www.sec.gov/Archives/edgar/data/320193/")
    only4 = filings.get_filings(client, "AAPL", forms=["4"], limit=10)
    assert only4["filings"]
    assert all(row["form"] in ("4", "4/A") for row in only4["filings"])


def test_filings_limit_bounds_are_validated(make_client):
    filings = submodule("filings")
    client_mod = submodule("client")
    with pytest.raises(client_mod.EdgarInputError):
        filings.get_filings(make_client(), "AAPL", limit=0)


def test_full_text_search(make_client):
    filings = submodule("filings")
    data = filings.search(make_client(), "net income", limit=3)
    assert data["query"] == "net income"
    assert data["total"] == 1707
    assert data["returned"] == 3 == len(data["hits"])
    hit = data["hits"][0]
    assert {"company", "cik", "form", "filed", "accession", "url"} <= set(hit)
    assert hit["url"].startswith("https://www.sec.gov/Archives/edgar/data/")
    assert "caveat" in data


@pytest.mark.parametrize("kwargs", [{"query": ""}, {"query": "x", "limit": 0}, {"query": "x", "date_from": "12/31/2026"}])
def test_search_rejects_bad_input(make_client, kwargs):
    filings = submodule("filings")
    client_mod = submodule("client")
    with pytest.raises(client_mod.EdgarInputError):
        filings.search(make_client(), **kwargs)


def test_financials_income_statement(make_client):
    filings = submodule("filings")
    data = filings.get_financials(make_client(), "AAPL", "income")
    assert data["statement"] == "income"
    assert "revenue" in data["line_items"] and "net_income" in data["line_items"]
    period = data["periods"][0]
    assert period["values"]["revenue"]["value"] == 478834000000
    assert period["end"] == "2026-09-26"


def test_financials_bad_statement_is_rejected(make_client):
    filings = submodule("filings")
    client_mod = submodule("client")
    with pytest.raises(client_mod.EdgarInputError):
        filings.get_financials(make_client(), "AAPL", "profit")


def test_concept_lookup(make_client):
    filings = submodule("filings")
    data = filings.get_concept(make_client(), "AAPL", "NetIncomeLoss")
    assert data["tag"] == "NetIncomeLoss"
    assert data["taxonomy"] == "us-gaap"
    assert data["units"] == ["USD"]
    assert data["facts"] and data["facts"][0]["val"] == 132175000000


def test_concept_rejects_bad_tag(make_client):
    filings = submodule("filings")
    client_mod = submodule("client")
    with pytest.raises(client_mod.EdgarInputError):
        filings.get_concept(make_client(), "AAPL", "not a tag!")


def test_document_text_and_paging(make_client):
    filings = submodule("filings")
    client = make_client()
    rows = filings.get_filings(client, "AAPL", forms=["10-K"], limit=1)["filings"]
    url = rows[0]["primary_document_url"]
    doc = filings.get_document(client, url, max_chars=500, offset=0)
    assert doc["url"] == url
    assert doc["max_chars"] == 500
    assert doc["returned_chars"] <= 500
    assert doc["content_type"]
    page2 = filings.get_document(client, url, max_chars=500, offset=500)
    assert page2["offset"] == 500
    assert doc["truncated"] in (True, False)


def test_document_index_listing_by_accession(make_client):
    filings = submodule("filings")
    data = filings.get_document(make_client(), "0000320193-25-000073")
    assert data["documents"]
    assert all("name" in d and "url" in d for d in data["documents"])


def test_document_rejects_non_sec_url(make_client):
    filings = submodule("filings")
    client_mod = submodule("client")
    with pytest.raises(client_mod.EdgarInputError):
        filings.get_document(make_client(), "https://evil.example.com/10k.htm")


def test_insider_trades_parse_form4(make_client):
    filings = submodule("filings")
    data = filings.get_insider_trades(make_client(), "AAPL", limit=2)
    assert data["count"] == 2 == len(data["trades"])
    assert data["parsed_filings"] == 2
    trade = data["trades"][0]
    assert trade["filer"] == "Newstead Jennifer"
    assert "Officer" in trade["relationship"]
    assert trade["form"] == "4"
    assert trade["transaction_date"]


def test_filing_changes_since_days(make_client):
    filings = submodule("filings")
    data = filings.get_filing_changes(make_client(), "AAPL", 7)
    assert data["since_days"] == 7
    assert data["total"] == 1
    assert data["by_form"] == {"4": 1}
    row = data["filings"][0]
    assert row["form"] == "4" and row["primary_document_url"].startswith("https://www.sec.gov/")


# ── tools and CLI through TestHost ─────────────────────────────────────────


def test_tool_edgar_company(make_host):
    host = make_host()
    with host:
        out = host.call_tool("edgar_company", {"company": "AAPL"})
    assert out["name"] == "Apple Inc."
    assert out["cik"] == "0000320193"


def test_tool_edgar_filings_and_changes(make_host):
    host = make_host()
    with host:
        f = host.call_tool("edgar_filings", {"company": "AAPL", "forms": "10-K", "limit": 2})
        c = host.call_tool("edgar_filing_changes", {"company": "AAPL", "since_days": 7})
    assert f["forms"] == ["10-K"]
    assert f["returned"] == 2
    assert c["total"] == 1


def test_tool_edgar_search_error_becomes_toolerror(make_host):
    host = make_host()
    with host:
        out = host.call_tool("edgar_search", {"query": ""})
    assert isinstance(out, ToolError)
    assert "search query" in out.message
    assert out.details.get("reason") == "invalid_input"


def test_tool_edgar_document_and_insider(make_host):
    host = make_host()
    with host:
        d = host.call_tool("edgar_document", {"document": "0000320193-25-000073", "max_chars": 500})
        i = host.call_tool("edgar_insider_trades", {"company": "AAPL", "limit": 2})
    assert d["documents"]
    assert i["count"] == 2


def test_tool_schema_rejects_bad_arguments(make_host):
    host = make_host()
    with host:
        with pytest.raises(Exception):
            host.call_tool("edgar_filings", {"company": "AAPL", "limit": 0})


def test_cli_company_and_search(make_host):
    host = make_host()
    with host:
        root = host.run_command("edgar", [])
        assert isinstance(root, CliResult) and root.status == 0
        assert "company" in root.text and "filings" in root.text
        company = host.run_command("edgar company", ["AAPL"])
        assert company.status == 0
        assert "Apple Inc." in company.text and "0000320193" in company.text
        search = host.run_command("edgar search", ["net income", "--limit", "3"])
        assert search.status == 0
        assert "hits" in search.text
        bad = host.run_command("edgar company", ["ZZZZNOTATICKER"])
        assert bad.status == 1
