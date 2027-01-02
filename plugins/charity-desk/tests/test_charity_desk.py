"""Charity Desk tests: manifest, status, search, detail, HTTP and CLI (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from charity_desk_test_support import ROOT, load_package, submodule

SEARCH_RESPONSE = {
    "total_results": 6,
    "organizations": [
        {
            "ein": 142007220,
            "strein": "14-2007220",
            "name": "Pro Publica Inc",
            "sub_name": "Pro Publica Inc",
            "city": "New York",
            "state": "NY",
            "ntee_code": "A20",
            "raw_ntee_code": "A20",
            "subseccd": 3,
            "has_subseccd": True,
            "have_filings": None,
            "have_extracts": None,
            "have_pdfs": None,
            "score": 110.475105,
        },
        {
            "ein": 474015033,
            "strein": "47-4015033",
            "name": "Pro Bono Publico",
            "sub_name": "Pro Bono Publico Corpus Christi Taxes",
            "city": "Ocean Shores",
            "state": "WA",
            "ntee_code": "I80",
            "raw_ntee_code": "I80",
            "subseccd": 3,
            "has_subseccd": True,
            "have_filings": None,
            "have_extracts": None,
            "have_pdfs": None,
            "score": 92.5,
        },
        {
            "ein": 12345,
            "strein": "00-0012345",
            "name": "Tiny Test Charity",
            "sub_name": "",
            "city": "Rochester",
            "state": "NY",
            "ntee_code": "B20",
            "raw_ntee_code": "B20",
            "subseccd": 3,
            "has_subseccd": True,
            "have_filings": None,
            "have_extracts": None,
            "have_pdfs": None,
            "score": 40.0,
        },
    ],
    "num_pages": 1,
    "cur_page": 0,
    "page_offset": 0,
    "per_page": 25,
    "search_query": "propublica",
    "selected_state": None,
    "selected_ntee": None,
    "selected_code": None,
    "data_source": "ProPublica Nonprofit Explorer API: "
    "https://projects.propublica.org/nonprofits/api/",
    "api_version": 2,
}

SEARCH_STATE_RESPONSE = {
    "total_results": 1,
    "organizations": [
        {
            "ein": 142007220,
            "strein": "14-2007220",
            "name": "Pro Publica Inc",
            "sub_name": "Pro Publica Inc",
            "city": "New York",
            "state": "NY",
            "ntee_code": "A20",
            "raw_ntee_code": "A20",
            "subseccd": 3,
            "has_subseccd": True,
            "have_filings": None,
            "have_extracts": None,
            "have_pdfs": None,
            "score": 110.475105,
        }
    ],
    "num_pages": 1,
    "cur_page": 0,
    "page_offset": 0,
    "per_page": 25,
    "search_query": "propublica",
    "selected_state": "NY",
    "selected_ntee": None,
    "selected_code": None,
    "data_source": "ProPublica Nonprofit Explorer API: "
    "https://projects.propublica.org/nonprofits/api/",
    "api_version": 2,
}

OUT_OF_RANGE_BODY = {
    "total_results": 6,
    "organizations": [],
    "num_pages": 1,
    "cur_page": 2,
    "page_offset": 50,
    "per_page": 25,
    "search_query": "propublica",
    "selected_state": None,
    "selected_ntee": None,
    "selected_code": None,
    "data_source": "ProPublica Nonprofit Explorer API: "
    "https://projects.propublica.org/nonprofits/api/",
    "api_version": 2,
}

PDF_2024 = (
    "https://projects.propublica.org/nonprofits/download-filing?"
    "path=IRS%2F142007220_202412_990_2026021923939429.pdf"
)
PDF_2023 = (
    "https://projects.propublica.org/nonprofits/download-filing?"
    "path=IRS%2F142007220_202312_990_2025021923939429.pdf"
)
PDF_2010 = (
    "https://projects.propublica.org/nonprofits/download-filing?"
    "path=2011_08_EO%2F14-2007220_990_201012.pdf"
)

ORG_RESPONSE = {
    "organization": {
        "id": 142007220,
        "ein": 142007220,
        "name": "Pro Publica Inc",
        "careofname": None,
        "address": "155 AVE AMERICA 13 FL",
        "city": "New York",
        "state": "NY",
        "zipcode": "10013-0000",
        "exemption_number": 0,
        "subsection_code": 3,
        "affiliation_code": 3,
        "classification_codes": "1000",
        "ruling_date": "2008-02-01",
        "deductibility_code": 1,
        "foundation_code": 15,
        "activity_codes": "000000000",
        "organization_code": 1,
        "exempt_organization_status_code": 1,
        "tax_period": "2025-12-01",
        "asset_code": 9,
        "income_code": 9,
        "filing_requirement_code": 1,
        "pf_filing_requirement_code": 0,
        "accounting_period": 12,
        "asset_amount": 135243183,
        "income_amount": 131622214,
        "revenue_amount": 74807964,
        "ntee_code": "A20",
        "sort_name": None,
        "created_at": "2023-05-09T20:23:36.543Z",
        "updated_at": "2026-12-19T00:58:39.184Z",
        "data_source": "current_2026_12_18",
        "have_extracts": None,
        "have_pdfs": None,
        "latest_object_id": "202642669349301029",
    },
    "filings_with_data": [
        {
            "tax_prd": 202412,
            "tax_prd_yr": 2024,
            "formtype": 0,
            "pdf_url": PDF_2024,
            "updated": "2026-11-20T01:40:49.209Z",
            "totrevenue": 64268632,
            "totfuncexpns": 45741720,
            "totassetsend": 108058174,
            "totliabend": 10000765,
            "pct_compnsatncurrofcr": 0.0,
            "tax_pd": None,
            "subseccd": 3,
            "unrelbusinccd": "Y",
        },
        {
            "tax_prd": 202312,
            "tax_prd_yr": 2023,
            "formtype": 0,
            "pdf_url": PDF_2023,
            "updated": "2025-11-20T01:40:49.209Z",
            "totrevenue": 55000000,
            "totfuncexpns": 42000000,
            "totassetsend": 98000000,
            "totliabend": 9000000,
        },
    ],
    "filings_without_data": [
        {
            "tax_prd": 201012,
            "tax_prd_yr": 2010,
            "formtype": 0,
            "formtype_str": "990",
            "pdf_url": PDF_2010,
        }
    ],
    "data_source": "ProPublica Nonprofit Explorer API: "
    "https://projects.propublica.org/nonprofits/api/",
    "api_version": 2,
}

ORG_EZ_RESPONSE = {
    "organization": {
        "id": 12345678,
        "ein": 12345678,
        "name": "Tiny Test Charity",
        "address": "",
        "city": "Rochester",
        "state": "NY",
        "zipcode": "14604",
        "subsection_code": 3,
        "ntee_code": "B20",
    },
    "filings_with_data": [
        {
            "tax_prd": 202312,
            "tax_prd_yr": 2023,
            "formtype": 1,
            "pdf_url": None,
            "totrevenue": 100000,
            "totfuncexpns": 90000,
            "totassetsend": None,
            "totliabend": 5000,
        }
    ],
    "filings_without_data": [
        {
            "tax_prd": 202212,
            "tax_prd_yr": 2022,
            "formtype": 2,
            "formtype_str": "990PF",
            "pdf_url": "https://projects.propublica.org/nonprofits/download-filing?"
            "path=2013_08_T%2F00-0012345_990PF_202212.pdf",
        }
    ],
    "data_source": "ProPublica Nonprofit Explorer API: "
    "https://projects.propublica.org/nonprofits/api/",
    "api_version": 2,
}

UNKNOWN_ORG_RESPONSE = {
    "organization": {
        "id": 0,
        "ein": 0,
        "name": "Unknown Organization",
        "address": None,
        "city": None,
        "state": None,
        "zipcode": None,
        "subsection_code": None,
        "ntee_code": None,
    },
    "filings_with_data": [],
    "filings_without_data": [
        {
            "tax_prd": 201212,
            "tax_prd_yr": 2012,
            "formtype": 1,
            "formtype_str": "990EZ",
            "pdf_url": "https://projects.propublica.org/nonprofits/download-filing?"
            "path=2013_09_EO%2F00-0000000_990EZ_201212.pdf",
        }
    ],
    "data_source": "ProPublica Nonprofit Explorer API: "
    "https://projects.propublica.org/nonprofits/api/",
    "api_version": 2,
}

NO_FILINGS_RESPONSE = {
    "organization": {
        "id": 999999999,
        "ein": 999999999,
        "name": "No Filings Charity",
        "address": "1 MAIN ST",
        "city": "Buffalo",
        "state": "NY",
        "zipcode": "14202",
        "subsection_code": 3,
        "ntee_code": "Z99",
    },
    "filings_with_data": [],
    "filings_without_data": [],
    "data_source": "ProPublica Nonprofit Explorer API: "
    "https://projects.propublica.org/nonprofits/api/",
    "api_version": 2,
}

PDF_ONLY_RESPONSE = {
    "organization": {
        "id": 888888888,
        "ein": 888888888,
        "name": "PDF Only Charity",
        "address": None,
        "city": "Albany",
        "state": "NY",
        "zipcode": "12207",
        "subsection_code": 92,
        "ntee_code": "A99",
    },
    "filings_with_data": [],
    "filings_without_data": [
        {
            "tax_prd": 202212,
            "tax_prd_yr": 2022,
            "formtype": 1,
            "formtype_str": "990EZ",
            "pdf_url": "https://projects.propublica.org/nonprofits/download-filing?"
            "path=2023_01_EO%2F88-8888888_990EZ_202212.pdf",
        }
    ],
    "data_source": "ProPublica Nonprofit Explorer API: "
    "https://projects.propublica.org/nonprofits/api/",
    "api_version": 2,
}


def _services(tmp_path, *, settings=None):
    return FakeServices(profile_home=tmp_path, settings=settings or {}).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(
        self,
        method,
        url,
        *,
        timeout=15,
        headers=None,
        api_name="ProPublica Nonprofit Explorer",
        **kwargs,
    ):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "timeout": timeout,
                "headers": dict(headers or {}),
                "api_name": api_name,
                "kwargs": kwargs,
            }
        )
        for matcher, payload in self.routes:
            matched = matcher(method, url, None) if callable(matcher) else matcher in url
            if not matched:
                continue
            if isinstance(payload, BaseException):
                raise payload
            if callable(payload):
                payload = payload(method, url, None)
            return payload
        raise AssertionError(f"unexpected request: {method} {url}")


def _charity_error(store, status: int, message: str, payload=None):
    reason = (
        "not_found"
        if status == 404
        else ("rate_limited" if status == 429 else "http_error")
    )
    return store.CharityError(
        f"ProPublica Nonprofit Explorer request failed (HTTP {status}): {message}",
        reason=reason,
        status=status,
        payload=payload,
    )


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["charity_detail", "charity_search", "charity_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "charity-desk"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: charity-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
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
    assert "default: 15" in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "charity",
        "charity status",
        "charity search",
        "charity detail",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_lists_source_coverage_limits_caveats_and_notes(tmp_path):
    store = submodule("store")
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "charity-desk"
    assert result["toolset"] == "charity-desk"
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert "ProPublica Nonprofit Explorer API v2" in result["source"]
    assert result["endpoints"]["search"] == (
        "https://projects.propublica.org/nonprofits/api/v2/search.json"
        "?q=&page=&state[id]="
    )
    assert result["endpoints"]["organization"] == (
        "https://projects.propublica.org/nonprofits/api/v2/organizations/"
        "{ein}.json"
    )
    assert result["endpoints"]["api_docs"] == (
        "https://projects.propublica.org/nonprofits/api"
    )
    assert "990" in result["coverage"]
    assert "Business Master File" in result["coverage"]
    assert result["limits"] == {
        "default_search_limit": 10,
        "max_search_limit": 25,
        "api_results_per_page": 25,
        "max_query_chars": 200,
        "ein_digits": 9,
        "search_page_zero_indexed": True,
        "max_page": 1000,
    }
    assert result["timeout_seconds"] == 15
    caveats = " ".join(result["caveats"])
    assert "IRS" in caveats and "ProPublica" in caveats
    assert "self-reported" in caveats
    assert "not legal" in caveats.lower() and "tax" in caveats.lower()
    assert "verify the ein" in caveats.lower()
    assert "501(c)(3)" in caveats
    notes = " ".join(result["notes"])
    assert "2027-01-02" in notes
    assert "HTTP 404" in notes and "beyond num_pages" in notes
    assert "state[id]=XX" in notes and "silently ignored" in notes
    assert "filings.json" in notes
    assert "Unknown Organization" in notes
    assert "per_page:25" in notes.replace(" ", "")


def test_timeout_setting_is_clamped(tmp_path):
    store = submodule("store")
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": 3})) == 5
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": 999})) == 60
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": "nope"})) == 15


# ── search ────────────────────────────────────────────────────────────────────


def test_search_builds_url_and_normalizes_results(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("search.json", SEARCH_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.search(
        _services(tmp_path), query="  propublica  ", state="ny", page=0, limit=10
    )

    assert result["ok"] is True
    assert result["query"] == "propublica"
    assert result["state"] == "NY"
    assert result["page"] == 0
    assert result["limit"] == 10
    assert result["count"] == 3
    assert result["total_results"] == 6
    assert result["num_pages"] == 1
    assert result["cur_page"] == 0
    assert result["api_per_page"] == 25
    assert result["notes"] == []
    assert result["attribution"].startswith("Source: ProPublica Nonprofit Explorer")
    assert result["fetched_at"].endswith("Z")

    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["method"] == "GET"
    parsed = urllib.parse.urlsplit(call["url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "projects.propublica.org"
    assert parsed.path == "/nonprofits/api/v2/search.json"
    assert urllib.parse.parse_qs(parsed.query) == {
        "q": ["propublica"],
        "page": ["0"],
        "state[id]": ["NY"],
    }
    assert "state%5Bid%5D=NY" in call["url"]
    assert call["timeout"] == 15
    assert call["kwargs"] == {}

    first = result["results"][0]
    assert first == {
        "ein": "142007220",
        "name": "Pro Publica Inc",
        "city": "New York",
        "state": "NY",
        "ntee_code": "A20",
        "url": "https://projects.propublica.org/nonprofits/organizations/142007220",
    }
    assert result["results"][1]["ein"] == "474015033"
    assert result["results"][2]["ein"] == "000012345"
    assert result["results"][2]["name"] == "Tiny Test Charity"


def test_search_without_state_trims_to_limit(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("search.json", SEARCH_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.search(_services(tmp_path), query="propublica", limit=1)

    assert result["state"] is None
    assert result["count"] == 1
    assert len(result["results"]) == 1
    assert any("trimmed to limit 1" in note for note in result["notes"])
    parsed = urllib.parse.urlsplit(fake.calls[0]["url"])
    assert urllib.parse.parse_qs(parsed.query) == {
        "q": ["propublica"],
        "page": ["0"],
    }
    assert "state" not in fake.calls[0]["url"]


def test_search_out_of_range_page_returns_empty_with_note(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [("search.json", _charity_error(store, 404, "Not Found", payload=OUT_OF_RANGE_BODY))]
    )
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.search(_services(tmp_path), query="propublica", page=2)

    assert result["ok"] is True
    assert result["page"] == 2
    assert result["count"] == 0
    assert result["results"] == []
    assert result["total_results"] == 6
    assert result["num_pages"] == 1
    assert result["cur_page"] == 2
    assert any("beyond the last page" in note for note in result["notes"])
    assert any("total_results: 6" in note for note in result["notes"])


def test_search_plain_404_is_not_found_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher(
        [("search.json", _charity_error(store, 404, "Not Found", payload={"detail": "Not Found"}))]
    )
    monkeypatch.setattr(store, "fetch_json", fake)

    result = tools.handle_search(
        _services(tmp_path), tools.SearchParams(query="propublica")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_found"
    assert result.details["status"] == 404


def test_search_empty_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher(
        [
            (
                "search.json",
                {
                    "total_results": 0,
                    "organizations": [],
                    "num_pages": 0,
                    "cur_page": 0,
                    "per_page": 25,
                    "api_version": 2,
                },
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)

    empty = store.search(services, query="zzzznotreal")
    assert empty["count"] == 0
    assert empty["results"] == []
    assert empty["total_results"] == 0
    assert any("No organizations matched" in note for note in empty["notes"])

    for query in ("", "   ", "x" * 201):
        with pytest.raises(store.CharityError) as info:
            store.search(services, query=query)
        assert info.value.reason == "invalid_query"
    for state in ("XX", "California", "N", "12"):
        with pytest.raises(store.CharityError) as info:
            store.search(services, query="propublica", state=state)
        assert info.value.reason == "invalid_state"
    for page in (-1, 1001, "abc", True):
        with pytest.raises(store.CharityError) as info:
            store.search(services, query="propublica", page=page)
        assert info.value.reason == "invalid_page"
    for limit in (0, 26, -1):
        with pytest.raises(store.CharityError) as info:
            store.search(services, query="propublica", limit=limit)
        assert info.value.reason == "invalid_limit"

    result = tools.handle_search(services, tools.SearchParams(query="   "))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_query"
    result = tools.handle_search(
        services, tools.SearchParams(query="propublica", state="XX")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_state"


def test_search_malformed_and_upstream_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    fake = FakeFetcher([("search.json", {"organizations": "nope"})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_search(services, tools.SearchParams(query="propublica"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"

    fake = FakeFetcher(
        [("search.json", _charity_error(store, 429, "Too Many Requests"))]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_search(services, tools.SearchParams(query="propublica"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"
    assert result.details["status"] == 429
    assert "429" in result.message


# ── detail ────────────────────────────────────────────────────────────────────


def test_detail_normalizes_profile_and_filings(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("organizations/142007220.json", ORG_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.detail(_services(tmp_path), "142007220")

    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == (
        "https://projects.propublica.org/nonprofits/api/v2/organizations/"
        "142007220.json"
    )
    assert call["timeout"] == 15
    assert result["ok"] is True
    assert result["ein"] == "142007220"
    assert result["name"] == "Pro Publica Inc"
    assert result["address"] == "155 AVE AMERICA 13 FL"
    assert result["city"] == "New York"
    assert result["state"] == "NY"
    assert result["zip"] == "10013-0000"
    assert result["ntee_code"] == "A20"
    assert result["subsection"] == "501(c)(3)"
    assert result["subsection_code"] == 3
    assert result["ruling_date"] == "2008-02-01"
    assert result["filing_count"] == 3
    assert result["filings_with_figures"] == 2
    assert result["filings_pdf_only"] == 1
    assert result["url"] == (
        "https://projects.propublica.org/nonprofits/organizations/142007220"
    )
    assert result["fetched_at"].endswith("Z")
    assert any("self-reported" in note for note in result["notes"])
    assert result["attribution"].startswith("Source: ProPublica Nonprofit Explorer")

    assert result["filings"] == [
        {
            "year": 2024,
            "tax_period": 202412,
            "form": "990",
            "pdf_url": PDF_2024,
            "revenue": 64268632,
            "expenses": 45741720,
            "assets": 108058174,
            "liabilities": 10000765,
        },
        {
            "year": 2023,
            "tax_period": 202312,
            "form": "990",
            "pdf_url": PDF_2023,
            "revenue": 55000000,
            "expenses": 42000000,
            "assets": 98000000,
            "liabilities": 9000000,
        },
        {
            "year": 2010,
            "tax_period": 201012,
            "form": "990",
            "pdf_url": PDF_2010,
            "revenue": None,
            "expenses": None,
            "assets": None,
            "liabilities": None,
        },
    ]


def test_detail_zero_pads_ein_and_maps_form_types(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("organizations/012345678.json", ORG_EZ_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.detail(_services(tmp_path), "01-2345678")

    assert fake.calls[0]["url"] == (
        "https://projects.propublica.org/nonprofits/api/v2/organizations/"
        "012345678.json"
    )
    assert result["ein"] == "012345678"
    assert result["name"] == "Tiny Test Charity"
    assert result["address"] is None
    assert result["subsection"] == "501(c)(3)"
    assert result["filing_count"] == 2
    assert result["filings_with_figures"] == 1
    assert result["filings_pdf_only"] == 1
    assert result["filings"] == [
        {
            "year": 2023,
            "tax_period": 202312,
            "form": "990-EZ",
            "pdf_url": None,
            "revenue": 100000,
            "expenses": 90000,
            "assets": None,
            "liabilities": 5000,
        },
        {
            "year": 2022,
            "tax_period": 202212,
            "form": "990-PF",
            "pdf_url": "https://projects.propublica.org/nonprofits/download-filing?"
            "path=2013_08_T%2F00-0012345_990PF_202212.pdf",
            "revenue": None,
            "expenses": None,
            "assets": None,
            "liabilities": None,
        },
    ]


def test_detail_unknown_and_no_filings(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher(
        [
            ("organizations/000000000.json", UNKNOWN_ORG_RESPONSE),
            ("organizations/999999999.json", NO_FILINGS_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)

    missing = tools.handle_detail(services, tools.DetailParams(ein="000000000"))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "not_found"
    assert "Unknown Organization" in missing.message
    assert "status" not in missing.details

    empty = store.detail(services, "999999999")
    assert empty["ein"] == "999999999"
    assert empty["name"] == "No Filings Charity"
    assert empty["filings"] == []
    assert empty["filing_count"] == 0
    assert empty["filings_with_figures"] == 0
    assert empty["filings_pdf_only"] == 0
    assert any("No filings were returned" in note for note in empty["notes"])


def test_detail_pdf_only_note_and_subsection_92(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("organizations/888888888.json", PDF_ONLY_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.detail(_services(tmp_path), "888888888")

    assert result["subsection"] == "4947(a)(1)"
    assert result["subsection_code"] == 92
    assert result["filing_count"] == 1
    assert result["filings_with_figures"] == 0
    assert result["filings_pdf_only"] == 1
    assert result["filings"] == [
        {
            "year": 2022,
            "tax_period": 202212,
            "form": "990-EZ",
            "pdf_url": "https://projects.propublica.org/nonprofits/download-filing?"
            "path=2023_01_EO%2F88-8888888_990EZ_202212.pdf",
            "revenue": None,
            "expenses": None,
            "assets": None,
            "liabilities": None,
        }
    ]
    assert any("only as PDFs" in note for note in result["notes"])


def test_detail_validation_and_malformed(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher(
        [
            ("organizations/142007220.json", {"organization": []}),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)

    for bad_ein in ("", "123", "1234567890", "12-345678", "abcdefghi", "12345678a"):
        result = tools.handle_detail(services, tools.DetailParams(ein=bad_ein))
        assert isinstance(result, ToolError), bad_ein
        assert result.details["reason"] == "invalid_ein", bad_ein

    malformed = tools.handle_detail(
        services, tools.DetailParams(ein="142007220")
    )
    assert isinstance(malformed, ToolError)
    assert malformed.details["reason"] == "invalid_response"


# ── HTTP layer ────────────────────────────────────────────────────────────────


def test_fetch_json_refuses_non_https():
    store = submodule("store")
    with pytest.raises(store.CharityError) as info:
        store.fetch_json(
            "GET", "http://projects.propublica.org/nonprofits/api/v2/search.json?q=x"
        )
    assert info.value.reason == "invalid_url"


def test_fetch_json_headers_and_error_mapping(monkeypatch):
    store = submodule("store")
    seen = {}

    def fake_404(request, timeout=0):
        seen["url"] = request.full_url
        seen["method"] = request.get_method()
        seen["ua"] = request.get_header("User-agent")
        seen["accept"] = request.get_header("Accept")
        seen["timeout"] = timeout
        body = json.dumps(OUT_OF_RANGE_BODY).encode()
        raise urllib.error.HTTPError(
            request.full_url, 404, "Not Found", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_404)
    with pytest.raises(store.CharityError) as info:
        store.fetch_json(
            "GET",
            "https://projects.propublica.org/nonprofits/api/v2/search.json?q=x&page=2",
            timeout=12,
        )
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert isinstance(info.value.payload, dict)
    assert info.value.payload["num_pages"] == 1
    assert seen["method"] == "GET"
    assert seen["ua"].startswith("Eva Charity Desk/0.1")
    assert "eva-market" in seen["ua"]
    assert seen["accept"] == "application/json"
    assert seen["timeout"] == 12

    def fake_429(request, timeout=0):
        body = json.dumps({"detail": "Request was throttled."}).encode()
        raise urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_429)
    with pytest.raises(store.CharityError) as info:
        store.fetch_json(
            "GET",
            "https://projects.propublica.org/nonprofits/api/v2/search.json?q=x",
        )
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429
    assert "throttled" in str(info.value)

    def fake_500(request, timeout=0):
        body = b"<html><head><title>Server Error</title></head><body>x</body></html>"
        raise urllib.error.HTTPError(
            request.full_url, 500, "Server Error", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_500)
    with pytest.raises(store.CharityError) as info:
        store.fetch_json(
            "GET",
            "https://projects.propublica.org/nonprofits/api/v2/search.json?q=x",
        )
    assert info.value.reason == "http_error"
    assert info.value.status == 500
    assert "Server Error" in str(info.value)

    def dns_fail(request, timeout=0):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(urllib.request, "urlopen", dns_fail)
    with pytest.raises(store.CharityError) as info:
        store.fetch_json(
            "GET",
            "https://projects.propublica.org/nonprofits/api/v2/search.json?q=x",
        )
    assert info.value.reason == "network_error"
    assert "name resolution failed" in str(info.value)

    def timeout_fail(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", timeout_fail)
    with pytest.raises(store.CharityError) as info:
        store.fetch_json(
            "GET",
            "https://projects.propublica.org/nonprofits/api/v2/search.json?q=x",
        )
    assert info.value.reason == "network_error"


def test_fetch_json_invalid_json_too_large_and_success(monkeypatch):
    store = submodule("store")

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b"not-json"),
    )
    with pytest.raises(store.CharityError) as info:
        store.fetch_json(
            "GET",
            "https://projects.propublica.org/nonprofits/api/v2/search.json?q=x",
        )
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b'{"organizations": []}'),
    )
    with pytest.raises(store.CharityError) as info:
        store.fetch_json(
            "GET",
            "https://projects.propublica.org/nonprofits/api/v2/search.json?q=x",
        )
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 4 * 1024 * 1024)
    captured = {}

    def ok_urlopen(request, timeout=0):
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeUrlResponse(b'{"organizations": []}')

    monkeypatch.setattr(urllib.request, "urlopen", ok_urlopen)
    assert store.fetch_json(
        "GET",
        "https://projects.propublica.org/nonprofits/api/v2/search.json?q=x",
        timeout=9,
    ) == {"organizations": []}
    assert captured["timeout"] == 9
    assert captured["method"] == "GET"


# ── tools / CLI through TestHost ──────────────────────────────────────────────


def _search_router(method, url, body):
    if "state%5Bid%5D=NY" in url:
        return SEARCH_STATE_RESPONSE
    return SEARCH_RESPONSE


def _route_set(store):
    return [
        (
            "page=2",
            _charity_error(store, 404, "Not Found", payload=OUT_OF_RANGE_BODY),
        ),
        ("organizations/142007220.json", ORG_RESPONSE),
        ("organizations/012345678.json", ORG_EZ_RESPONSE),
        ("organizations/999999999.json", NO_FILINGS_RESPONSE),
        ("organizations/000000000.json", UNKNOWN_ORG_RESPONSE),
        ("search.json", _search_router),
    ]


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_route_set(store)))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="charity-desk") as host:
        status = host.call_tool("charity_status", {})
        assert status["keyless"] is True
        assert status["limits"]["max_search_limit"] == 25

        search = host.call_tool(
            "charity_search", {"query": "propublica", "limit": 2}
        )
        assert search["count"] == 2
        assert search["total_results"] == 6
        assert search["results"][0]["ein"] == "142007220"

        filtered = host.call_tool(
            "charity_search", {"query": "propublica", "state": "NY"}
        )
        assert filtered["count"] == 1
        assert filtered["state"] == "NY"
        assert filtered["results"][0]["name"] == "Pro Publica Inc"

        detail = host.call_tool("charity_detail", {"ein": "142007220"})
        assert detail["name"] == "Pro Publica Inc"
        assert detail["subsection"] == "501(c)(3)"
        assert detail["filing_count"] == 3
        assert detail["filings"][0]["revenue"] == 64268632

        padded = host.call_tool("charity_detail", {"ein": "01-2345678"})
        assert padded["ein"] == "012345678"
        assert padded["filings"][0]["form"] == "990-EZ"

        with pytest.raises(ArgumentError):
            host.call_tool("charity_search", {})
        with pytest.raises(ArgumentError):
            host.call_tool("charity_search", {"query": "x", "page": "abc"})
        with pytest.raises(ArgumentError):
            host.call_tool("charity_detail", {})

        bad_state = host.call_tool(
            "charity_search", {"query": "propublica", "state": "XX"}
        )
        assert isinstance(bad_state, ToolError)
        assert bad_state.details["reason"] == "invalid_state"

        bad_ein = host.call_tool("charity_detail", {"ein": "123"})
        assert isinstance(bad_ein, ToolError)
        assert bad_ein.details["reason"] == "invalid_ein"

        missing = host.call_tool("charity_detail", {"ein": "000000000"})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "not_found"
        assert "status" not in missing.details


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_route_set(store)))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="charity-desk") as host:
        root = host.run_command("charity", {})
        assert root.status == 0 and "Usage:" in root.text

        status_json = host.run_command("charity status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["verified_on"] == "2027-01-02"
        status_text = host.run_command("charity status", {})
        assert "Charity desk" in status_text.text
        assert "not legal/tax advice" in status_text.text

        search_json = host.run_command(
            "charity search",
            {"query": "propublica", "limit": 2, "json": True},
        )
        assert search_json.status == 0
        assert json.loads(search_json.text)["count"] == 2
        search_text = host.run_command(
            "charity search", {"query": "propublica", "limit": 2}
        )
        assert "Charity search 'propublica'" in search_text.text
        assert "142007220" in search_text.text
        assert "Pro Publica Inc" in search_text.text
        assert "https://projects.propublica.org/nonprofits/organizations/142007220" in search_text.text

        state_text = host.run_command(
            "charity search", {"query": "propublica", "state": "NY"}
        )
        assert "[NY]" in state_text.text
        assert "1 shown of 1 total" in state_text.text

        page_text = host.run_command(
            "charity search", {"query": "propublica", "page": 2}
        )
        assert "0 shown of 6 total (page 2, limit 10)" in page_text.text
        assert "beyond the last page" in page_text.text

        detail_json = host.run_command(
            "charity detail", {"ein": "142007220", "json": True}
        )
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["subsection"] == "501(c)(3)"
        detail_text = host.run_command("charity detail", {"ein": "142007220"})
        assert "Pro Publica Inc (EIN 142007220) — 501(c)(3)" in detail_text.text
        assert "2024 990" in detail_text.text
        assert "$64,268,632" in detail_text.text
        assert "$10,000,765" in detail_text.text
        assert "filings: 3" in detail_text.text

        ez_text = host.run_command("charity detail", {"ein": "01-2345678"})
        assert "Tiny Test Charity (EIN 012345678)" in ez_text.text
        assert "990-EZ" in ez_text.text
        assert "990-PF" in ez_text.text

        failed_query = host.run_command("charity search", {"query": "   "})
        assert failed_query.status == 1 and failed_query.text.startswith("✗")
        failed_state = host.run_command(
            "charity search", {"query": "propublica", "state": "XX"}
        )
        assert failed_state.status == 1 and failed_state.text.startswith("✗")
        failed_ein = host.run_command("charity detail", {"ein": "123"})
        assert failed_ein.status == 1 and failed_ein.text.startswith("✗")
        missing = host.run_command("charity detail", {"ein": "000000000"})
        assert missing.status == 1 and missing.text.startswith("✗")
