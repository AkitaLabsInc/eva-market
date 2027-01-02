"""Court Desk tests: manifest, status, search, detail, courts, TestHost and CLI."""

from __future__ import annotations

import json
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from court_desk_test_support import ROOT, load_package, submodule

# ── fixtures ──────────────────────────────────────────────────────────────────

OPINION_SEARCH_RESPONSE = {
    "count": 1483,
    "next": "https://www.courtlistener.com/api/rest/v4/search/?cursor=abc&q=copyright&type=o",
    "previous": None,
    "results": [
        {
            "absolute_url": "/opinion/6613686/foo-v-foo/",
            "attorney": "",
            "caseName": "Foo v. Foo",
            "caseNameFull": "Foo v. Foo",
            "citation": ["101 Haw. 235", "65 P.3d 182"],
            "citeCount": 0,
            "cluster_id": 6613686,
            "court": "Hawaii Intermediate Court of Appeals",
            "court_citation_string": "Haw. App.",
            "court_id": "hawapp",
            "dateArgued": None,
            "dateFiled": "2003-01-10",
            "dateReargued": None,
            "dateReargumentDenied": None,
            "docketNumber": "24158",
            "docket_id": 63544014,
            "judge": "",
            "lexisCite": "",
            "meta": {
                "timestamp": "2024-06-22T10:26:35.320787Z",
                "date_created": "2022-06-26T23:24:18.926040Z",
                "score": {"bm25": 2.1369965},
            },
            "neutralCite": "",
            "non_participating_judge_ids": [],
            "opinions": [
                {
                    "author_id": None,
                    "cites": [],
                    "download_url": None,
                    "id": 6489975,
                    "joined_by_ids": [],
                    "local_path": None,
                    "meta": {"timestamp": "2024-06-24T21:14:41.408206Z"},
                    "per_curiam": False,
                    "sha1": "",
                    "snippet": "\nAffirmed in part, <mark>reversed</mark> in part\n",
                    "type": "lead-opinion",
                }
            ],
            "panel_ids": [],
            "panel_names": [],
            "posture": "",
            "procedural_history": "",
            "scdb_id": "",
            "sibling_ids": [6489975],
            "source": "U",
            "status": "Published",
            "suitNature": "",
            "syllabus": "",
        },
        {
            "absolute_url": "/opinion/6613690/bar-v-baz/",
            "caseName": "",
            "caseNameFull": "Bar v. Baz",
            "citation": ["42 F.3d 7"],
            "citeCount": 3,
            "cluster_id": 6613690,
            "court": "Second Circuit",
            "court_citation_string": "2d Cir.",
            "court_id": "ca2",
            "dateFiled": "1994-06-01",
            "docketNumber": "93-7001",
            "docket_id": 63544100,
            "opinions": [
                {"id": 6489980, "snippet": "", "type": "lead-opinion"},
                {
                    "id": 6489981,
                    "snippet": "<b>Held</b>: reversal &amp; remand",
                    "type": "dissent",
                },
            ],
            "status": "Published",
            "syllabus": "",
        },
        {
            "absolute_url": "/opinion/6613700/long-snippet-v-test/",
            "caseName": "Long Snippet v. Test",
            "caseNameFull": "Long Snippet v. Test",
            "citation": [],
            "cluster_id": 6613700,
            "court": "Second Circuit",
            "court_id": "ca2",
            "dateFiled": None,
            "docketNumber": None,
            "docket_id": None,
            "opinions": [
                {"id": 6489990, "snippet": "<mark>" + "alpha " * 80 + "</mark>"}
            ],
        },
    ],
}

DOCKET_SEARCH_RESPONSE = {
    "count": 2343,
    "next": None,
    "previous": None,
    "results": [
        {
            "docket_absolute_url": "/docket/63544014/foo-v-foo/",
            "caseName": "Foo v. Foo",
            "court": "Hawaii Intermediate Court of Appeals",
            "court_citation_string": "Haw. App.",
            "court_id": "hawapp",
            "dateFiled": "2003-01-10",
            "dateTerminated": "2004-05-01",
            "docketNumber": "24158",
            "docket_id": 63544014,
            "suitNature": "Other Statutory Actions",
            "recap_documents": [
                {
                    "id": 111,
                    "description": None,
                    "short_description": "",
                    "snippet": "\nOrder <mark>denying</mark> rehearing\n",
                }
            ],
            "meta": {"more_docs": False},
        },
        {
            "absolute_url": "/docket/4214664/old-docket/",
            "caseName": "Old Docket",
            "court": "District Court, District of Columbia",
            "court_id": "dcd",
            "dateFiled": "2016-04-21",
            "docketNumber": "1:16-cv-00745",
            "docket_id": 4214664,
            "recap_documents": [
                {"id": 222, "description": "Complaint filed", "snippet": ""}
            ],
        },
    ],
}

CLUSTER_RESPONSE = {
    "id": 6613686,
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/clusters/6613686/",
    "absolute_url": "/opinion/6613686/foo-v-foo/",
    "panel": [],
    "non_participating_judges": [],
    "docket_id": 63544014,
    "docket": "https://www.courtlistener.com/api/rest/v4/dockets/63544014/",
    "sub_opinions": [
        "https://www.courtlistener.com/api/rest/v4/opinions/6489975/"
    ],
    "citations": [
        {"volume": 101, "reporter": "Haw.", "page": 235, "type": 2},
        {"volume": 65, "reporter": "P.3d", "page": 182, "type": 3},
    ],
    "date_created": "2022-06-26T23:24:18.926040-07:00",
    "date_modified": "2024-06-22T10:26:35.320787-07:00",
    "judges": "Moon, Nakamura, Fujise",
    "date_filed": "2003-01-10",
    "date_filed_is_approximate": False,
    "slug": "foo-v-foo",
    "case_name_short": "Foo",
    "case_name": "Foo v. Foo",
    "case_name_full": "Foo v. Foo",
    "scdb_id": "",
    "source": "U",
    "procedural_history": "",
    "attorneys": "",
    "nature_of_suit": "",
    "posture": "",
    "syllabus": "<p>A syllabus with <b>markup</b> &amp; entities.</p>",
    "headnotes": "",
    "summary": "",
    "disposition": "",
    "history": "",
    "other_dates": "",
    "cross_reference": "",
    "correction": "",
    "citation_count": 12,
    "precedential_status": "Published",
    "date_blocked": None,
    "blocked": False,
    "headmatter": "",
}

OPINION_RESPONSE = {
    "id": 6489975,
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/opinions/6489975/",
    "absolute_url": "/opinion/6613686/foo-v-foo/",
    "cluster_id": 6613686,
    "cluster": "https://www.courtlistener.com/api/rest/v4/clusters/6613686/",
    "author_id": None,
    "author": None,
    "joined_by": [],
    "date_created": "2022-06-26T23:24:18.931912-07:00",
    "date_modified": "2024-06-24T21:14:41.408206-07:00",
    "author_str": "",
    "per_curiam": False,
    "joined_by_str": "",
    "type": "020lead",
    "sha1": "",
    "page_count": 5,
    "download_url": None,
    "local_path": None,
    "plain_text": "",
    "html": "",
    "html_lawbox": "",
    "html_columbia": "",
    "html_anon_2020": "",
    "xml_harvard": "",
    "xml_scan": "",
    "html_with_citations": (
        '<p>Opinion text with <span class="citation">101 Haw. 235</span> '
        "&amp; more.</p>"
    ),
    "extracted_by_ocr": False,
    "opinions_cited": [],
}

DOCKET_RESPONSE = {
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/dockets/63544014/",
    "id": 63544014,
    "court": "https://www.courtlistener.com/api/rest/v4/courts/hawapp/",
    "court_id": "hawapp",
    "absolute_url": "/docket/63544014/foo-v-foo/",
    "date_filed": "2003-01-10",
    "date_terminated": "2004-05-01",
    "case_name": "Foo v. Foo",
    "case_name_full": "",
    "docket_number": "24158",
    "assigned_to_str": "",
    "panel_str": "",
    "nature_of_suit": "",
    "cause": "",
    "pacer_case_id": "",
    "clusters": [
        "https://www.courtlistener.com/api/rest/v4/clusters/6613686/"
    ],
}

DOCKET_4214664_RESPONSE = {
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/dockets/4214664/",
    "id": 4214664,
    "court": "https://www.courtlistener.com/api/rest/v4/courts/dcd/",
    "court_id": "dcd",
    "absolute_url": (
        "/docket/4214664/"
        "national-veterans-legal-services-program-v-united-states/"
    ),
    "date_filed": "2016-04-21",
    "date_terminated": None,
    "case_name": "NATIONAL VETERANS LEGAL SERVICES PROGRAM v. United States",
    "case_name_full": "",
    "docket_number": "1:16-cv-00745",
    "assigned_to_str": "Paul L. Friedman",
    "panel_str": "",
    "nature_of_suit": "Other Statutory Actions",
    "cause": "28:1346 Tort Claim",
    "pacer_case_id": "178502",
    "clusters": [
        "https://www.courtlistener.com/api/rest/v4/clusters/9502621/"
    ],
}

COURT_HAWAPP_RESPONSE = {
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/courts/hawapp/",
    "id": "hawapp",
    "short_name": "Hawaii Intermediate Court of Appeals",
    "full_name": "Hawaii Intermediate Court of Appeals",
    "citation_string": "Haw. App.",
    "jurisdiction": "SA",
    "in_use": True,
    "url": "https://www.courts.state.hi.us/",
}

COURT_DCD_RESPONSE = {
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/courts/dcd/",
    "id": "dcd",
    "short_name": "District Court, District of Columbia",
    "full_name": "United States District Court for the District of Columbia",
    "citation_string": "D.D.C.",
    "jurisdiction": "FD",
    "in_use": True,
    "url": "https://www.dcd.uscourts.gov/",
}

SCOTUS_ROW = {
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/courts/scotus/",
    "id": "scotus",
    "pacer_court_id": None,
    "in_use": True,
    "position": 1.0,
    "citation_string": "SCOTUS",
    "short_name": "Supreme Court",
    "full_name": "Supreme Court of the United States",
    "url": "http://supremecourt.gov/",
    "start_date": "1789-09-24",
    "jurisdiction": "F",
    "parent_court": None,
}

CA1_ROW = {
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/courts/ca1/",
    "id": "ca1",
    "in_use": True,
    "citation_string": "1st Cir.",
    "short_name": "First Circuit",
    "full_name": "United States Court of Appeals for the First Circuit",
    "url": "https://www.ca1.uscourts.gov/",
    "jurisdiction": "F",
    "parent_court": None,
}

NYSD_ROW = {
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/courts/nysd/",
    "id": "nysd",
    "in_use": True,
    "citation_string": "S.D.N.Y.",
    "short_name": "Southern District of New York",
    "full_name": "United States District Court for the Southern District of New York",
    "url": None,
    "jurisdiction": "FD",
    "parent_court": None,
}

ALA_ROW = {
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/courts/ala/",
    "id": "ala",
    "in_use": True,
    "citation_string": "Ala.",
    "short_name": "Supreme Court of Alabama",
    "full_name": "Supreme Court of Alabama",
    "url": "https://judicial.alabama.gov/",
    "jurisdiction": "S",
}

OHIO_ROW = {
    "resource_uri": "https://www.courtlistener.com/api/rest/v4/courts/ohio/",
    "id": "ohio",
    "in_use": True,
    "citation_string": "Ohio",
    "short_name": "Supreme Court of Ohio",
    "full_name": "Supreme Court of Ohio",
    "url": "https://www.supremecourt.ohio.gov/",
    "jurisdiction": "S",
}

COURTS_PAGE = {
    "count": 3365,
    "next": "https://www.courtlistener.com/api/rest/v4/courts/?page=2",
    "previous": None,
    "results": [SCOTUS_ROW, CA1_ROW, NYSD_ROW],
}

COURTS_FD_PAGE = {
    "count": 127,
    "next": "https://www.courtlistener.com/api/rest/v4/courts/?jurisdiction=FD&page=2",
    "previous": None,
    "results": [NYSD_ROW, CA1_ROW],
}

SUPREME_SHORT_RESPONSE = {
    "count": 28,
    "next": "https://www.courtlistener.com/api/rest/v4/courts/?short_name__istartswith=Supreme&page=2",
    "previous": None,
    "results": [SCOTUS_ROW, ALA_ROW],
}

SUPREME_FULL_RESPONSE = {
    "count": 5,
    "next": None,
    "previous": None,
    "results": [SCOTUS_ROW, OHIO_ROW],
}

EMPTY_COURTS_RESPONSE = {"count": 0, "next": None, "previous": None, "results": []}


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
        api_name="CourtListener",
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


def _query(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _error(store, status, message, *, reason=None, payload=None, retry_after=None):
    if reason is None:
        reason = (
            "auth_required"
            if status in (401, 403)
            else (
                "not_found"
                if status == 404
                else ("rate_limited" if status == 429 else "http_error")
            )
        )
    return store.CourtDeskError(
        f"CourtListener request failed (HTTP {status}): {message}",
        reason=reason,
        status=status,
        payload=payload,
        retry_after=retry_after,
    )


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "court_courts",
        "court_detail",
        "court_search",
        "court_status",
    ]
    for tool in module.plugin.tools:
        assert tool.toolset == "court-desk"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: court-desk" in text
    assert "label: Court Desk" in text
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
    assert "COURTLISTENER_API_KEY" in text
    assert "optional_env:" in text
    assert "courtlistener_api_key:" in text
    assert "type: secret" in text
    assert "env: COURTLISTENER_API_KEY" in text
    assert "request_timeout_seconds:" in text
    assert "default: 15" in text
    assert "password: true" in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "court",
        "court status",
        "court search",
        "court detail",
        "court courts",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_lists_source_auth_limits_caveats_and_notes(tmp_path):
    store = submodule("store")
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "court-desk"
    assert result["toolset"] == "court-desk"
    assert result["tools"] == [
        "court_status",
        "court_search",
        "court_detail",
        "court_courts",
    ]
    assert result["verified_on"] == "2027-01-02"
    assert result["key_required"] is True
    assert result["auth_required"] is True
    assert result["auth_configured"] is False
    assert result["auth_source"] == "none"
    assert result["auth"]["token_setting"] == "courtlistener_api_key"
    assert result["auth"]["token_env_var"] == "COURTLISTENER_API_KEY"
    assert result["auth"]["header"] == "Authorization: Token <redacted>"
    assert result["auth"]["token_required_for"] == [
        "court_search",
        "court_detail",
    ]
    assert result["auth"]["keyless_for"] == ["court_status", "court_courts"]
    assert "CourtListener REST API v4" in result["source"]
    assert result["endpoints"]["api_root"] == (
        "https://www.courtlistener.com/api/rest/v4/"
    )
    assert result["endpoints"]["search"].startswith(
        "https://www.courtlistener.com/api/rest/v4/search/?q=&type=o|r"
    )
    assert result["endpoints"]["cluster"] == (
        "https://www.courtlistener.com/api/rest/v4/clusters/{id}/"
    )
    assert result["endpoints"]["opinion"] == (
        "https://www.courtlistener.com/api/rest/v4/opinions/{id}/"
    )
    assert result["endpoints"]["docket"] == (
        "https://www.courtlistener.com/api/rest/v4/dockets/{id}/"
    )
    assert "RECAP" in result["coverage"] and "PACER" in result["coverage"]
    assert result["limits"] == {
        "default_search_limit": 10,
        "max_search_limit": 20,
        "default_courts_limit": 10,
        "max_courts_limit": 20,
        "courts_per_page": 20,
        "max_query_chars": 300,
        "max_courts_query_chars": 100,
        "default_page": 1,
        "max_page": 200,
        "text_excerpt_chars": 3000,
        "search_types": ["opinions", "dockets"],
        "detail_kinds": ["opinion", "docket"],
        "order_by_choices": {
            "relevance": "score desc",
            "newest": "dateFiled desc (default)",
            "oldest": "dateFiled asc",
        },
    }
    assert result["rate_limits"]["authenticated_default"] == (
        "5 requests/minute, 50/hour, 125/day"
    )
    assert result["timeout_seconds"] == 15
    caveats = " ".join(result["caveats"])
    assert "Not legal advice" in caveats
    assert "published" in caveats
    assert "RECAP" in caveats and "incomplete" in caveats
    assert "±6%" in caveats
    assert "3,000" in caveats
    assert "cluster id" in caveats
    assert "5 requests/minute" in caveats
    notes = " ".join(result["notes"])
    assert "2027-01-02" in notes
    assert "HTTP 401" in notes
    assert "Authentication credentials were not provided" in notes
    assert "5/min" in notes
    assert "short_name__istartswith" in notes
    assert "Unknown filter parameters are not allowed" in notes
    assert "filed_after=2024-01-01" in notes
    assert "court/scotus" in notes
    assert "1,483" in notes


def test_status_auth_sources_precedence_and_no_secret_leak(tmp_path, monkeypatch):
    store = submodule("store")
    secret = "cl-super-secret-token-123"
    monkeypatch.delenv("COURTLISTENER_API_KEY", raising=False)

    from_settings = store.status(
        _services(tmp_path, settings={"courtlistener_api_key": secret})
    )
    assert from_settings["auth_configured"] is True
    assert from_settings["auth_source"] == "settings"
    assert secret not in json.dumps(from_settings)

    monkeypatch.setenv("COURTLISTENER_API_KEY", "env-secret-token-456")
    from_env = store.status(_services(tmp_path))
    assert from_env["auth_configured"] is True
    assert from_env["auth_source"] == "env"
    assert "env-secret-token-456" not in json.dumps(from_env)

    both = store.status(
        _services(tmp_path, settings={"courtlistener_api_key": secret})
    )
    assert both["auth_source"] == "settings"
    assert secret not in json.dumps(both)

    blank = store.status(
        _services(tmp_path, settings={"courtlistener_api_key": "   "})
    )
    assert blank["auth_configured"] is True
    assert blank["auth_source"] == "env"


def test_timeout_setting_is_clamped(tmp_path):
    store = submodule("store")
    assert store.timeout_seconds(
        _services(tmp_path, settings={"request_timeout_seconds": 3})
    ) == 5
    assert store.timeout_seconds(
        _services(tmp_path, settings={"request_timeout_seconds": 999})
    ) == 60
    assert store.timeout_seconds(
        _services(tmp_path, settings={"request_timeout_seconds": "nope"})
    ) == 15


# ── search ────────────────────────────────────────────────────────────────────


def test_search_requires_token_without_calling_network(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.search(_services(tmp_path), query="copyright")
    assert info.value.reason == "auth_required"
    message = str(info.value)
    assert "courtlistener_api_key" in message
    assert "COURTLISTENER_API_KEY" in message
    assert "profile/api-token" in message
    assert fetcher.calls == []


def test_search_builds_url_and_normalizes_opinions(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([("type=o", OPINION_SEARCH_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path, settings={"courtlistener_api_key": "test-token"})
    result = store.search(
        services,
        query="  copyright  ",
        type="opinions",
        court="CA9",
        filed_after="2024-01-01",
        filed_before="2024-12-31",
        limit=2,
    )
    assert result["ok"] is True
    assert result["query"] == "copyright"
    assert result["type"] == "opinions"
    assert result["court"] == "ca9"
    assert result["filed_after"] == "2024-01-01"
    assert result["filed_before"] == "2024-12-31"
    assert result["order_by"] == "dateFiled desc"
    assert result["limit"] == 2
    assert result["count"] == 2
    assert result["total_results"] == 1483
    assert result["has_more"] is True

    call = fetcher.calls[0]
    assert call["method"] == "GET"
    assert call["timeout"] == 15
    assert call["api_name"] == "CourtListener"
    assert call["headers"] == {"Authorization": "Token test-token"}
    assert call["kwargs"] == {"secret": "test-token"}
    parsed = urllib.parse.urlsplit(call["url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "www.courtlistener.com"
    assert parsed.path == "/api/rest/v4/search/"
    assert _query(call["url"]) == {
        "q": ["copyright"],
        "type": ["o"],
        "order_by": ["dateFiled desc"],
        "court": ["ca9"],
        "filed_after": ["2024-01-01"],
        "filed_before": ["2024-12-31"],
    }

    first = result["results"][0]
    assert first == {
        "id": 6613686,
        "kind": "opinion",
        "case_name": "Foo v. Foo",
        "court": "Hawaii Intermediate Court of Appeals",
        "court_id": "hawapp",
        "date_filed": "2003-01-10",
        "citations": ["101 Haw. 235", "65 P.3d 182"],
        "citation": "101 Haw. 235; 65 P.3d 182",
        "summary_short": "Affirmed in part, reversed in part",
        "docket_number": "24158",
        "docket_id": 63544014,
        "url": "https://www.courtlistener.com/opinion/6613686/foo-v-foo/",
        "source": "CourtListener",
    }
    second = result["results"][1]
    assert second["id"] == 6613690
    assert second["case_name"] == "Bar v. Baz"
    assert second["citations"] == ["42 F.3d 7"]
    assert second["citation"] == "42 F.3d 7"
    assert second["summary_short"] == "Held: reversal & remand"
    assert second["url"] == "https://www.courtlistener.com/opinion/6613690/bar-v-baz/"
    notes = " ".join(result["notes"])
    assert "trimmed to limit 2" in notes
    assert "published (precedential)" in notes


def test_search_defaults_order_limit_and_clips_long_snippet(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([("type=o", OPINION_SEARCH_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})
    result = store.search(services, query="copyright")
    assert result["limit"] == 10
    assert result["count"] == 3
    assert result["order_by"] == "dateFiled desc"
    assert _query(fetcher.calls[0]["url"]) == {
        "q": ["copyright"],
        "type": ["o"],
        "order_by": ["dateFiled desc"],
    }
    third = result["results"][2]
    assert third["id"] == 6613700
    assert len(third["summary_short"]) == 300
    assert third["summary_short"].endswith("…")
    assert third["date_filed"] is None
    assert third["citations"] == []
    assert third["citation"] is None
    assert not any("trimmed" in note for note in result["notes"])


def test_search_dockets_and_aliases(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([("type=r", DOCKET_SEARCH_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})
    result = store.search(services, query="Foo", type="Dockets")
    assert result["type"] == "dockets"
    assert _query(fetcher.calls[0]["url"])["type"] == ["r"]
    assert result["count"] == 2
    assert result["total_results"] == 2343
    assert result["has_more"] is False
    first = result["results"][0]
    assert first["id"] == 63544014
    assert first["kind"] == "docket"
    assert first["case_name"] == "Foo v. Foo"
    assert first["date_terminated"] == "2004-05-01"
    assert first["suit_nature"] == "Other Statutory Actions"
    assert first["summary_short"] == "Order denying rehearing"
    assert first["citations"] == []
    assert first["citation"] is None
    assert first["url"] == "https://www.courtlistener.com/docket/63544014/foo-v-foo/"
    assert "docket_id" not in first
    second = result["results"][1]
    assert second["id"] == 4214664
    assert second["summary_short"] == "Complaint filed"
    assert second["date_terminated"] is None
    assert second["suit_nature"] is None
    assert "±6%" in " ".join(result["notes"])
    # short alias
    fetcher2 = FakeFetcher([("type=r", DOCKET_SEARCH_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fetcher2)
    assert store.search(services, query="Foo", type="r")["type"] == "dockets"


def test_search_validation_errors(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})

    cases = [
        ({"query": "   "}, "invalid_query"),
        ({"query": "x" * 301}, "invalid_query"),
        ({"query": "x", "type": "judges"}, "invalid_type"),
        ({"query": "x", "court": "SCOTUS!"}, "invalid_court"),
        ({"query": "x", "filed_after": "01/01/2024"}, "invalid_date"),
        ({"query": "x", "filed_after": "2024-02-30"}, "invalid_date"),
        ({"query": "x", "filed_before": "not-a-date"}, "invalid_date"),
        (
            {
                "query": "x",
                "filed_after": "2024-12-31",
                "filed_before": "2024-01-01",
            },
            "invalid_date_range",
        ),
        ({"query": "x", "order_by": "cited"}, "invalid_order_by"),
        ({"query": "x", "limit": 0}, "invalid_limit"),
        ({"query": "x", "limit": 21}, "invalid_limit"),
        ({"query": "x", "limit": True}, "invalid_limit"),
    ]
    for kwargs, reason in cases:
        with pytest.raises(store.CourtDeskError) as info:
            store.search(services, **kwargs)
        assert info.value.reason == reason, kwargs
    assert fetcher.calls == []


def test_search_order_by_and_empty_date_strings(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher(
        [("type=o", {"count": 0, "next": None, "previous": None, "results": []})]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})
    result = store.search(
        services,
        query="x",
        order_by="Relevance",
        filed_after="",
        filed_before=None,
    )
    assert result["order_by"] == "score desc"
    assert result["filed_after"] is None
    assert result["results"] == []
    assert "No cases matched the search." in result["notes"]
    assert _query(fetcher.calls[0]["url"]) == {
        "q": ["x"],
        "type": ["o"],
        "order_by": ["score desc"],
    }
    store.search(services, query="x", order_by="oldest")
    assert _query(fetcher.calls[1]["url"])["order_by"] == ["dateFiled asc"]


def test_search_upstream_auth_errors_map_to_auth_required(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path, settings={"courtlistener_api_key": "bad-token"})
    for status in (401, 403):
        fetcher = FakeFetcher(
            [
                (
                    "search",
                    _error(
                        store,
                        status,
                        "Invalid token.",
                        payload={"detail": "Invalid token."},
                    ),
                )
            ]
        )
        monkeypatch.setattr(store, "fetch_json", fetcher)
        with pytest.raises(store.CourtDeskError) as info:
            store.search(services, query="copyright")
        assert info.value.reason == "auth_required"
        assert info.value.status == status
        message = str(info.value)
        assert "rejected the API token" in message
        assert "courtlistener_api_key" in message
        assert "COURTLISTENER_API_KEY" in message
        assert "bad-token" not in message


def test_search_upstream_other_errors(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})

    fetcher = FakeFetcher(
        [("search", _error(store, 404, "Not Found", payload={"detail": "Not Found"}))]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.search(services, query="x")
    assert info.value.reason == "not_found" and info.value.status == 404

    fetcher = FakeFetcher(
        [
            (
                "search",
                _error(
                    store,
                    429,
                    "Request was throttled. Rate limit exceeded: 5/min. "
                    "Expected available in 12 seconds.",
                    retry_after=12,
                ),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.search(services, query="x")
    assert info.value.reason == "rate_limited"
    assert info.value.retry_after == 12

    fetcher = FakeFetcher([("search", _error(store, 500, "Server Error"))])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.search(services, query="x")
    assert info.value.reason == "http_error" and info.value.status == 500

    fetcher = FakeFetcher([("search", {"count": 3, "results": "nope"})])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.search(services, query="x")
    assert info.value.reason == "invalid_response"

    fetcher = FakeFetcher(
        [("search", {"count": 1, "next": None, "results": [None, "x", {"cluster_id": 9}]})]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    out = store.search(services, query="x")
    assert out["count"] == 1
    assert out["results"][0]["id"] == 9
    assert out["results"][0]["case_name"] is None


# ── detail ────────────────────────────────────────────────────────────────────


def _detail_routes(store, *, cluster=CLUSTER_RESPONSE):
    return [
        ("clusters/6613686/", cluster),
        ("opinions/6489975/", OPINION_RESPONSE),
        ("dockets/63544014/", DOCKET_RESPONSE),
        ("courts/hawapp/", COURT_HAWAPP_RESPONSE),
    ]


def test_detail_opinion_normalizes_cluster_text_and_court(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher(_detail_routes(store))
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path, settings={"courtlistener_api_key": "test-token"})
    result = store.detail(services, id=6613686)
    assert result["ok"] is True
    assert result["id"] == 6613686
    assert result["kind"] == "opinion"
    assert result["case_name"] == "Foo v. Foo"
    assert result["court"] == "Hawaii Intermediate Court of Appeals"
    assert result["court_id"] == "hawapp"
    assert result["court_homepage"] == "https://www.courts.state.hi.us/"
    assert result["date_filed"] == "2003-01-10"
    assert result["citations"] == ["101 Haw. 235", "65 P.3d 182"]
    assert result["citation"] == "101 Haw. 235; 65 P.3d 182"
    assert result["judges"] == "Moon, Nakamura, Fujise"
    assert result["precedential_status"] == "Published"
    assert result["citation_count"] == 12
    assert result["syllabus"] == "A syllabus with markup & entities."
    expected_text = "Opinion text with 101 Haw. 235 & more."
    assert result["text_excerpt"] == expected_text
    assert result["text_truncated"] is False
    assert result["text_chars"] == len(expected_text)
    assert result["text_source"] == "html_with_citations"
    assert result["opinion_id"] == 6489975
    assert result["docket_id"] == 63544014
    assert result["docket_number"] == "24158"
    assert result["url"] == "https://www.courtlistener.com/opinion/6613686/foo-v-foo/"
    assert result["notes"] == []
    assert "CourtListener REST API v4" in result["attribution"]

    assert [call["url"] for call in fetcher.calls] == [
        "https://www.courtlistener.com/api/rest/v4/clusters/6613686/",
        "https://www.courtlistener.com/api/rest/v4/opinions/6489975/",
        "https://www.courtlistener.com/api/rest/v4/dockets/63544014/",
        "https://www.courtlistener.com/api/rest/v4/courts/hawapp/",
    ]
    assert fetcher.calls[0]["headers"] == {"Authorization": "Token test-token"}
    assert fetcher.calls[1]["headers"] == {"Authorization": "Token test-token"}
    assert fetcher.calls[2]["headers"] == {"Authorization": "Token test-token"}
    assert fetcher.calls[3]["headers"] == {}
    assert fetcher.calls[3]["kwargs"] == {}


def test_detail_opinion_plain_text_fallback_and_truncation(tmp_path, monkeypatch):
    store = submodule("store")
    plain = "<p>" + "word " * 700 + "</p>"
    normalized = " ".join(("word " * 700).split())
    cluster = {
        "id": 7000001,
        "case_name": "Long Opinion v. Test",
        "case_name_full": "",
        "case_name_short": "",
        "date_filed": "2020-05-04",
        "judges": "",
        "citations": [],
        "syllabus": "",
        "docket_id": None,
        "docket": None,
        "sub_opinions": [
            "https://www.courtlistener.com/api/rest/v4/opinions/7000002/"
        ],
        "absolute_url": "/opinion/7000001/long-opinion-v-test/",
        "precedential_status": "Published",
        "citation_count": 0,
    }
    opinion = {
        "id": 7000002,
        "cluster_id": 7000001,
        "html_with_citations": "",
        "plain_text": plain,
    }
    fetcher = FakeFetcher(
        [("clusters/7000001/", cluster), ("opinions/7000002/", opinion)]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})
    result = store.detail(services, id=7000001)
    assert result["text_source"] == "plain_text"
    assert result["text_truncated"] is True
    assert len(result["text_excerpt"]) == 3000
    assert result["text_excerpt"].endswith("…")
    assert result["text_chars"] == len(normalized)
    assert result["opinion_id"] == 7000002
    assert result["court"] is None
    assert result["court_id"] is None
    assert result["docket_number"] is None
    notes = " ".join(result["notes"])
    assert "does not link a docket id" in notes
    assert "no court id was resolved" in notes
    assert "Court name unavailable" in notes


def test_detail_opinion_degrades_when_later_requests_fail(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})

    # Opinion text rate limited; docket and court still resolve.
    cluster = dict(
        CLUSTER_RESPONSE,
        id=7100001,
        docket_id=7100003,
        sub_opinions=[
            "https://www.courtlistener.com/api/rest/v4/opinions/7100002/"
        ],
    )
    docket = dict(
        DOCKET_RESPONSE,
        id=7100003,
        clusters=["https://www.courtlistener.com/api/rest/v4/clusters/7100001/"],
    )
    fetcher = FakeFetcher(
        [
            ("clusters/7100001/", cluster),
            (
                "opinions/7100002/",
                _error(store, 429, "Rate limit exceeded: 5/min.", retry_after=20),
            ),
            ("dockets/7100003/", docket),
            ("courts/hawapp/", COURT_HAWAPP_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.detail(services, id=7100001)
    assert result["case_name"] == "Foo v. Foo"
    assert result["text_excerpt"] is None
    assert result["text_truncated"] is False
    assert result["text_chars"] == 0
    assert result["text_source"] is None
    assert result["opinion_id"] == 7100002
    assert result["court"] == "Hawaii Intermediate Court of Appeals"
    assert result["docket_number"] == "24158"
    notes = " ".join(result["notes"])
    assert "Opinion text was not fetched" in notes
    assert "rate limited" in notes

    # Docket metadata fails and no sub-opinions; court never fetched.
    cluster2 = dict(
        CLUSTER_RESPONSE,
        id=7200001,
        docket_id=7200003,
        sub_opinions=[],
        citations=[],
    )
    fetcher = FakeFetcher(
        [
            ("clusters/7200001/", cluster2),
            ("dockets/7200003/", _error(store, 500, "Server Error")),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.detail(services, id=7200001)
    assert result["text_excerpt"] is None
    assert result["court"] is None
    assert result["court_id"] is None
    assert result["docket_number"] is None
    notes = " ".join(result["notes"])
    assert "lists no sub-opinions" in notes
    assert "Docket 7200003 metadata was not fetched" in notes
    assert "no court id was resolved" in notes
    assert len(fetcher.calls) == 2

    # Court name lookup fails: court_id survives, court is None.
    fetcher = FakeFetcher(
        [
            ("clusters/6613686/", CLUSTER_RESPONSE),
            ("opinions/6489975/", OPINION_RESPONSE),
            ("dockets/63544014/", DOCKET_RESPONSE),
            (
                "courts/hawapp/",
                _error(store, 429, "Rate limit exceeded: 5/min.", retry_after=9),
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.detail(services, id=6613686)
    assert result["court"] is None
    assert result["court_id"] == "hawapp"
    assert result["court_homepage"] is None
    notes = " ".join(result["notes"])
    assert "Court name for 'hawapp' was not fetched" in notes
    assert "court_id is 'hawapp'" in notes


def test_detail_opinion_refuses_foreign_sub_opinion_url(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})
    cluster = dict(
        CLUSTER_RESPONSE,
        id=7300001,
        docket_id=None,
        docket=None,
        sub_opinions=["https://evil.example/api/rest/v4/opinions/1/"],
    )
    fetcher = FakeFetcher([("clusters/7300001/", cluster)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.detail(services, id=7300001)
    assert result["text_excerpt"] is None
    assert result["opinion_id"] is None
    assert len(fetcher.calls) == 1
    assert "was not a CourtListener opinions API URL" in " ".join(result["notes"])


def test_detail_opinion_errors_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})

    fetcher = FakeFetcher(
        [
            (
                "clusters/999/",
                _error(
                    store,
                    404,
                    "Not found.",
                    payload={"detail": "Not found."},
                ),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.detail(services, id=999)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    message = str(info.value)
    assert "No opinion cluster found for id 999" in message
    assert "cluster id" in message

    fetcher = FakeFetcher(
        [("clusters/1000/", _error(store, 401, "Invalid token."))]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.detail(services, id=1000)
    assert info.value.reason == "auth_required"
    assert "rejected the API token" in str(info.value)

    fetcher = FakeFetcher([("clusters/1001/", {"id": 1001, "unexpected": True})])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.detail(services, id=1001)
    assert info.value.reason == "invalid_response"

    for bad_id in (0, -5, "abc", True):
        with pytest.raises(store.CourtDeskError) as info:
            store.detail(services, id=bad_id)
        assert info.value.reason == "invalid_id"
    with pytest.raises(store.CourtDeskError) as info:
        store.detail(services, id=1, kind="judges")
    assert info.value.reason == "invalid_kind"

    with pytest.raises(store.CourtDeskError) as info:
        store.detail(_services(tmp_path), id=1)
    assert info.value.reason == "auth_required"


def test_detail_docket_normalizes_and_lists_clusters(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher(
        [
            ("dockets/4214664/", DOCKET_4214664_RESPONSE),
            ("courts/dcd/", COURT_DCD_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path, settings={"courtlistener_api_key": "test-token"})
    result = store.detail(services, id=4214664, kind="docket")
    assert result["ok"] is True
    assert result["id"] == 4214664
    assert result["kind"] == "docket"
    assert result["case_name"] == (
        "NATIONAL VETERANS LEGAL SERVICES PROGRAM v. United States"
    )
    assert result["court"] == (
        "United States District Court for the District of Columbia"
    )
    assert result["court_id"] == "dcd"
    assert result["court_homepage"] == "https://www.dcd.uscourts.gov/"
    assert result["date_filed"] == "2016-04-21"
    assert result["date_terminated"] is None
    assert result["docket_number"] == "1:16-cv-00745"
    assert result["judges"] == "Paul L. Friedman"
    assert result["nature_of_suit"] == "Other Statutory Actions"
    assert result["cause"] == "28:1346 Tort Claim"
    assert result["pacer_case_id"] == "178502"
    assert result["cluster_ids"] == [9502621]
    assert result["text_excerpt"] is None
    assert result["url"] == (
        "https://www.courtlistener.com/docket/4214664/"
        "national-veterans-legal-services-program-v-united-states/"
    )
    notes = " ".join(result["notes"])
    assert "A docket record carries no opinion text" in notes
    assert "kind='opinion'" in notes
    assert [call["url"] for call in fetcher.calls] == [
        "https://www.courtlistener.com/api/rest/v4/dockets/4214664/",
        "https://www.courtlistener.com/api/rest/v4/courts/dcd/",
    ]
    assert fetcher.calls[0]["headers"] == {"Authorization": "Token test-token"}
    assert fetcher.calls[1]["headers"] == {}


def test_detail_docket_without_clusters_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path, settings={"courtlistener_api_key": "tok"})
    docket = dict(
        DOCKET_4214664_RESPONSE,
        id=5000001,
        court_id="dcd",
        clusters=[],
        case_name="",
        case_name_full="Fallback Name",
    )
    fetcher = FakeFetcher(
        [
            ("dockets/5000001/", docket),
            ("courts/dcd/", _error(store, 429, "Rate limit exceeded: 5/min.")),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.detail(services, id=5000001, kind="docket")
    assert result["case_name"] == "Fallback Name"
    assert result["cluster_ids"] == []
    assert result["court"] is None
    assert result["court_id"] == "dcd"
    notes = " ".join(result["notes"])
    assert "links no opinion clusters" in notes
    assert "Court name for 'dcd' was not fetched" in notes

    fetcher = FakeFetcher(
        [
            (
                "dockets/5000002/",
                _error(
                    store,
                    404,
                    "No Docket matches the given query.",
                    payload={"detail": "No Docket matches the given query."},
                ),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.detail(services, id=5000002, kind="docket")
    assert info.value.reason == "not_found"
    assert "No docket found for id 5000002" in str(info.value)
    assert "docket id" in str(info.value)

    fetcher = FakeFetcher([("dockets/5000003/", {"unexpected": True})])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.detail(services, id=5000003, kind="docket")
    assert info.value.reason == "invalid_response"


# ── courts ────────────────────────────────────────────────────────────────────


def test_courts_no_query_normalizes_and_stays_keyless(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([("/courts/?", COURTS_PAGE)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.courts(_services(tmp_path))
    assert result["ok"] is True
    assert result["query"] is None
    assert result["jurisdiction"] is None
    assert result["page"] == 1
    assert result["limit"] == 10
    assert result["count"] == 3
    assert result["total_results"] == 3365
    assert result["api_counts"] is None
    assert result["notes"] == []
    assert _query(fetcher.calls[0]["url"]) == {"page": ["1"]}
    assert fetcher.calls[0]["headers"] == {}
    assert fetcher.calls[0]["kwargs"] == {}
    scotus = result["results"][0]
    assert scotus == {
        "id": "scotus",
        "short_name": "Supreme Court",
        "full_name": "Supreme Court of the United States",
        "jurisdiction": "F",
        "jurisdiction_label": "Federal Appellate",
        "citation_string": "SCOTUS",
        "in_use": True,
        "url": "https://www.courtlistener.com/api/rest/v4/courts/scotus/",
        "homepage": "http://supremecourt.gov/",
    }
    nysd = result["results"][2]
    assert nysd["jurisdiction"] == "FD"
    assert nysd["jurisdiction_label"] == "Federal District"
    assert nysd["homepage"] is None
    assert nysd["url"] == "https://www.courtlistener.com/api/rest/v4/courts/nysd/"


def test_courts_jurisdiction_limit_and_page(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([("/courts/?", COURTS_FD_PAGE)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path)
    result = store.courts(services, jurisdiction="fd", limit=1, page=2)
    assert result["jurisdiction"] == "FD"
    assert result["page"] == 2
    assert result["limit"] == 1
    assert result["count"] == 1
    assert result["total_results"] == 127
    assert _query(fetcher.calls[0]["url"]) == {
        "page": ["2"],
        "jurisdiction": ["FD"],
    }
    assert result["results"][0]["id"] == "nysd"
    assert "trimmed to limit 1" in " ".join(result["notes"])

    # Single-row page trimmed and empty page note
    single = {"count": 1, "next": None, "previous": None, "results": [SCOTUS_ROW]}
    fetcher = FakeFetcher([("/courts/?", single)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.courts(services, limit=5)
    assert result["count"] == 1
    assert result["notes"] == []

    fetcher = FakeFetcher([("/courts/?", EMPTY_COURTS_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.courts(services, jurisdiction="FD")
    assert result["count"] == 0
    assert result["total_results"] == 0
    assert "No courts matched the query." in result["notes"]


def test_courts_query_merges_prefix_searches(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher(
        [
            ("short_name__istartswith=Supreme", SUPREME_SHORT_RESPONSE),
            ("full_name__istartswith=Supreme", SUPREME_FULL_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path)
    result = store.courts(services, query="  Supreme  ", jurisdiction="S", limit=5)
    assert result["query"] == "Supreme"
    assert result["jurisdiction"] == "S"
    assert result["count"] == 3
    assert [row["id"] for row in result["results"]] == ["scotus", "ala", "ohio"]
    assert result["total_results"] is None
    assert result["api_counts"] == {"short_name": 28, "full_name": 5}
    notes = " ".join(result["notes"])
    assert "merged 3 unique courts" in notes
    assert "short_name=28" in notes and "full_name=5" in notes
    assert len(fetcher.calls) == 2
    first_q = _query(fetcher.calls[0]["url"])
    second_q = _query(fetcher.calls[1]["url"])
    assert first_q == {
        "page": ["1"],
        "jurisdiction": ["S"],
        "short_name__istartswith": ["Supreme"],
    }
    assert second_q == {
        "page": ["1"],
        "jurisdiction": ["S"],
        "full_name__istartswith": ["Supreme"],
    }

    # limit trims the merged list (short-name matches come first)
    fetcher2 = FakeFetcher(
        [
            ("short_name__istartswith=Supreme", SUPREME_SHORT_RESPONSE),
            ("full_name__istartswith=Supreme", SUPREME_FULL_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher2)
    trimmed = store.courts(services, query="Supreme", limit=2)
    assert [row["id"] for row in trimmed["results"]] == ["scotus", "ala"]
    assert "Trimmed to limit 2." in trimmed["notes"]

    # No hits at all
    fetcher3 = FakeFetcher(
        [
            ("short_name__istartswith=Zzz", EMPTY_COURTS_RESPONSE),
            ("full_name__istartswith=Zzz", EMPTY_COURTS_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher3)
    empty = store.courts(services, query="Zzz")
    assert empty["count"] == 0
    assert empty["results"] == []
    assert empty["api_counts"] == {"short_name": 0, "full_name": 0}
    assert "No courts matched the query." in empty["notes"]


def test_courts_validation_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path)
    cases = [
        ({"jurisdiction": "XX"}, "invalid_jurisdiction"),
        ({"jurisdiction": "F,FD"}, "invalid_jurisdiction"),
        ({"limit": 0}, "invalid_limit"),
        ({"limit": 21}, "invalid_limit"),
        ({"page": 0}, "invalid_page"),
        ({"page": 201}, "invalid_page"),
        ({"query": "q" * 101}, "invalid_query"),
    ]
    for kwargs, reason in cases:
        with pytest.raises(store.CourtDeskError) as info:
            store.courts(services, **kwargs)
        assert info.value.reason == reason, kwargs
    assert fetcher.calls == []

    fetcher = FakeFetcher([("/courts/?", {"results": "nope"})])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.courts(services)
    assert info.value.reason == "invalid_response"

    fetcher = FakeFetcher(
        [("/courts/?", _error(store, 429, "Rate limit exceeded: 5/min.", retry_after=7))]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.CourtDeskError) as info:
        store.courts(services)
    assert info.value.reason == "rate_limited"
    assert info.value.retry_after == 7


# ── TestHost end-to-end ───────────────────────────────────────────────────────


def _route_set(store):
    return [
        ("clusters/6613686/", CLUSTER_RESPONSE),
        ("opinions/6489975/", OPINION_RESPONSE),
        ("dockets/63544014/", DOCKET_RESPONSE),
        ("courts/hawapp/", COURT_HAWAPP_RESPONSE),
        ("dockets/4214664/", DOCKET_4214664_RESPONSE),
        ("courts/dcd/", COURT_DCD_RESPONSE),
        ("short_name__istartswith=Supreme", SUPREME_SHORT_RESPONSE),
        ("full_name__istartswith=Supreme", SUPREME_FULL_RESPONSE),
        ("type=o", OPINION_SEARCH_RESPONSE),
        ("type=r", DOCKET_SEARCH_RESPONSE),
        ("/courts/?", COURTS_PAGE),
    ]


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fetcher = FakeFetcher(_route_set(store))
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = FakeServices(
        profile_home=tmp_path, settings={"courtlistener_api_key": "host-token"}
    )
    with TestHost(module.plugin, services=services, plugin_id="court-desk") as host:
        status = host.call_tool("court_status", {})
        assert status["auth_configured"] is True
        assert status["auth_source"] == "settings"
        assert status["limits"]["max_search_limit"] == 20

        search = host.call_tool(
            "court_search", {"query": "copyright", "limit": 2}
        )
        assert search["count"] == 2
        assert search["total_results"] == 1483
        assert search["results"][0]["id"] == 6613686

        dockets = host.call_tool(
            "court_search", {"query": "Foo", "type": "dockets", "limit": 1}
        )
        assert dockets["type"] == "dockets"
        assert dockets["count"] == 1
        assert dockets["results"][0]["id"] == 63544014

        detail = host.call_tool("court_detail", {"id": 6613686})
        assert detail["kind"] == "opinion"
        assert detail["case_name"] == "Foo v. Foo"
        assert detail["court"] == "Hawaii Intermediate Court of Appeals"
        assert detail["text_excerpt"].startswith("Opinion text")

        docket = host.call_tool(
            "court_detail", {"id": 4214664, "kind": "docket"}
        )
        assert docket["kind"] == "docket"
        assert docket["cluster_ids"] == [9502621]

        courts = host.call_tool("court_courts", {"query": "Supreme", "limit": 2})
        assert courts["count"] == 2
        assert courts["api_counts"] == {"short_name": 28, "full_name": 5}

        listed = host.call_tool("court_courts", {})
        assert listed["total_results"] == 3365

        with pytest.raises(ArgumentError):
            host.call_tool("court_search", {})
        with pytest.raises(ArgumentError):
            host.call_tool("court_search", {"query": "x", "limit": "abc"})
        with pytest.raises(ArgumentError):
            host.call_tool("court_detail", {})
        with pytest.raises(ArgumentError):
            host.call_tool("court_courts", {"limit": "abc"})

        bad_type = host.call_tool("court_search", {"query": "x", "type": "judges"})
        assert isinstance(bad_type, ToolError)
        assert bad_type.details["reason"] == "invalid_type"

        bad_id = host.call_tool("court_detail", {"id": 0})
        assert isinstance(bad_id, ToolError)
        assert bad_id.details["reason"] == "invalid_id"

        bad_jur = host.call_tool("court_courts", {"jurisdiction": "XX"})
        assert isinstance(bad_jur, ToolError)
        assert bad_jur.details["reason"] == "invalid_jurisdiction"

        bad_query = host.call_tool("court_courts", {"query": "q" * 101})
        assert isinstance(bad_query, ToolError)
        assert bad_query.details["reason"] == "invalid_query"


def test_tools_without_token_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fetcher = FakeFetcher(_route_set(store))
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="court-desk") as host:
        status = host.call_tool("court_status", {})
        assert status["auth_configured"] is False
        assert status["auth_source"] == "none"

        search = host.call_tool("court_search", {"query": "copyright"})
        assert isinstance(search, ToolError)
        assert search.details["reason"] == "auth_required"
        assert "COURTLISTENER_API_KEY" in str(search)

        detail = host.call_tool("court_detail", {"id": 6613686})
        assert isinstance(detail, ToolError)
        assert detail.details["reason"] == "auth_required"

        courts = host.call_tool("court_courts", {})
        assert courts["count"] == 3
        assert courts["total_results"] == 3365


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fetcher = FakeFetcher(_route_set(store))
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = FakeServices(
        profile_home=tmp_path, settings={"courtlistener_api_key": "cli-token"}
    )
    with TestHost(module.plugin, services=services, plugin_id="court-desk") as host:
        root = host.run_command("court", {})
        assert root.status == 0 and "Usage:" in root.text
        assert "COURTLISTENER_API_KEY" in root.text

        status_json = host.run_command("court status", {"json": True})
        assert status_json.status == 0
        parsed = json.loads(status_json.text)
        assert parsed["verified_on"] == "2027-01-02"
        assert parsed["auth_source"] == "settings"
        status_text = host.run_command("court status", {})
        assert status_text.status == 0
        assert "Court desk:" in status_text.text
        assert "token configured (settings)" in status_text.text
        assert "not legal advice" in status_text.text

        search_json = host.run_command(
            "court search",
            {"query": "copyright", "limit": 2, "json": True},
        )
        assert search_json.status == 0
        assert json.loads(search_json.text)["count"] == 2

        search_text = host.run_command(
            "court search",
            {"query": "copyright", "type": "opinions", "limit": 2},
        )
        assert search_text.status == 0
        assert "Court search 'copyright' [opinions]" in search_text.text
        assert "2 shown of 1483 total" in search_text.text
        assert "6613686 — Foo v. Foo · Hawaii Intermediate Court of Appeals" in search_text.text
        assert "101 Haw. 235; 65 P.3d 182" in search_text.text
        assert "https://www.courtlistener.com/opinion/6613686/foo-v-foo/" in search_text.text
        assert "Affirmed in part, reversed in part" in search_text.text

        docket_search_text = host.run_command(
            "court search",
            {"query": "Foo", "type": "dockets", "limit": 1},
        )
        assert "[dockets]" in docket_search_text.text
        assert "63544014 — Foo v. Foo" in docket_search_text.text
        assert "±6%" in docket_search_text.text

        detail_json = host.run_command("court detail", {"id": 6613686, "json": True})
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["opinion_id"] == 6489975

        detail_text = host.run_command("court detail", {"id": 6613686})
        assert detail_text.status == 0
        assert "Foo v. Foo — opinion cluster 6613686 · Hawaii Intermediate Court of Appeals (hawapp)" in detail_text.text
        assert "judges Moon, Nakamura, Fujise" in detail_text.text
        assert "text excerpt (html_with_citations, opinion 6489975):" in detail_text.text
        assert "Opinion text with 101 Haw. 235 & more." in detail_text.text
        assert "https://www.courtlistener.com/opinion/6613686/foo-v-foo/" in detail_text.text

        docket_text = host.run_command(
            "court detail", {"id": 4214664, "kind": "docket"}
        )
        assert docket_text.status == 0
        assert "— docket 4214664" in docket_text.text
        assert "opinion clusters: 9502621" in docket_text.text
        assert "A docket record carries no opinion text" in docket_text.text

        courts_json = host.run_command("court courts", {"json": True})
        assert courts_json.status == 0
        assert json.loads(courts_json.text)["total_results"] == 3365
        courts_text = host.run_command("court courts", {})
        assert "Court registry — page 1: 3 shown of 3365 total" in courts_text.text
        assert "scotus — Supreme Court · F (Federal Appellate)" in courts_text.text
        assert "http://supremecourt.gov/" in courts_text.text

        supreme_text = host.run_command(
            "court courts", {"query": "Supreme", "limit": 2}
        )
        assert "Court registry prefix 'Supreme'" in supreme_text.text
        assert "2 shown" in supreme_text.text
        assert "merged 3 unique courts" in supreme_text.text

        failed_query = host.run_command("court search", {"query": "   "})
        assert failed_query.status == 1 and failed_query.text.startswith("✗")
        failed_court = host.run_command(
            "court search", {"query": "x", "court": "bad!"}
        )
        assert failed_court.status == 1 and failed_court.text.startswith("✗")
        failed_type = host.run_command(
            "court search", {"query": "x", "type": "dockets", "limit": 99}
        )
        assert failed_type.status == 1 and failed_type.text.startswith("✗")
        failed_detail = host.run_command("court detail", {"id": 0})
        assert failed_detail.status == 1 and failed_detail.text.startswith("✗")
        failed_jur = host.run_command("court courts", {"jurisdiction": "XX"})
        assert failed_jur.status == 1 and failed_jur.text.startswith("✗")


def test_cli_without_token_reports_clear_error(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fetcher = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="court-desk") as host:
        status_text = host.run_command("court status", {})
        assert "token NOT configured" in status_text.text
        assert "courtlistener_api_key" in status_text.text
        failed = host.run_command("court search", {"query": "copyright"})
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "courtlistener_api_key" in failed.text
        assert "COURTLISTENER_API_KEY" in failed.text
