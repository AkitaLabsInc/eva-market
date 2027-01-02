"""Lobby Desk tests: manifest, status, search, detail, registrants, TestHost and CLI."""

from __future__ import annotations

import json
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from lobby_desk_test_support import ROOT, load_package, submodule

# ── fixtures ──────────────────────────────────────────────────────────────────

UUID_RR = "4f33e46d-4018-4899-8926-c03bb9977ae2"
UUID_Q1 = "1b1e0584-7e23-4f4d-a41d-141aa86190b8"
UUID_Q4 = "c2c6179f-7006-4eaf-8e44-d34f18c71e73"
UUID_RA = "83ab320c-b36b-4763-a094-eb811e783cae"
UUID_Q2Y = "11111111-2222-3333-4444-555555555555"
UUID_A = "aaaaaaaa-1111-4111-8111-111111111111"
UUID_B = "bbbbbbbb-1111-4111-8111-111111111111"
UUID_C = "cccccccc-1111-4111-8111-111111111111"
UUID_D = "dddddddd-1111-4111-8111-111111111111"
UUID_UNKNOWN = "99999999-9999-4999-8999-999999999999"

REGISTRANT_COVENANT = {
    "id": 401109030,
    "url": "https://lda.gov/api/v1/registrants/401109030/",
    "house_registrant_id": 56732,
    "name": "COVENANT GOVERNMENT AFFAIRS, LLC",
    "description": None,
    "address_1": "38 S Blue Angel Pkwy",
    "address_2": "#214",
    "address_3": None,
    "address_4": None,
    "city": "Pensacola",
    "state": "FL",
    "state_display": "Florida",
    "zip": "32506",
    "country": "US",
    "country_display": "United States of America",
    "ppb_country": "US",
    "ppb_country_display": "United States of America",
    "contact_name": "RACHAEL AUGHTMAN",
    "contact_telephone": "+1 615-601-4694",
    "dt_updated": "2026-10-13T05:58:13.029914-04:00",
}

CLIENT_FUSE = {
    "id": 63333,
    "url": "https://lda.gov/api/v1/clients/63333/",
    "client_id": 63333,
    "name": "FUSE INTEGRATION, INC.",
    "general_description": "Manufacturing communications systems",
    "client_government_entity": None,
    "client_self_select": False,
    "state": "CA",
    "state_display": "California",
    "country": "US",
    "country_display": "United States of America",
    "ppb_state": "CA",
    "ppb_state_display": "California",
    "ppb_country": "US",
    "ppb_country_display": "United States of America",
    "effective_date": "2025-01-01",
}

REGISTRANT_LEGO = {
    "id": 401107919,
    "url": "https://lda.gov/api/v1/registrants/401107919/",
    "house_registrant_id": 56234,
    "name": "LEGO SYSTEMS, INC.",
    "description": None,
    "city": "Washington",
    "state": "DC",
    "country": "US",
}

CLIENT_LEGO = {
    "id": 57269,
    "url": "https://lda.gov/api/v1/clients/57269/",
    "client_id": 57269,
    "name": "LEGO SYSTEMS, INC.",
    "general_description": "LEGO Systems, Inc. is the US entity of the LEGO A/S",
    "state": "DC",
    "country": "US",
}

REGISTRANT_ML = {
    "id": 25603,
    "url": "https://lda.gov/api/v1/registrants/25603/",
    "house_registrant_id": 33962,
    "name": "ML STRATEGIES, LLC",
    "description": "Government relations consulting firm",
    "city": "Washington",
    "state": "DC",
    "country": "US",
}

CLIENT_GOOGLE = {
    "id": 52683,
    "url": "https://lda.gov/api/v1/clients/52683/",
    "client_id": 52683,
    "name": "GOOGLE CLIENT SERVICES LLC",
    "general_description": "Technology company",
    "state": "CA",
    "country": "US",
}

REGISTRANT_GOOGLE = {
    "id": 320510,
    "url": "https://lda.gov/api/v1/registrants/320510/",
    "house_registrant_id": 39479,
    "name": "GOOGLE CLIENT SERVICES LLC",
    "description": None,
    "address_1": "25 Massachusetts Avenue, NW",
    "address_2": "Ninth Floor - Google Inc.",
    "address_3": None,
    "address_4": None,
    "city": "Washington",
    "state": "DC",
    "state_display": "District of Columbia",
    "zip": "20001",
    "country": "US",
    "country_display": "United States of America",
    "ppb_country": "US",
    "ppb_country_display": "United States of America",
    "contact_name": "JOHN CONNELL",
    "contact_telephone": "+1 202-346-1100",
    "dt_updated": "2026-07-30T16:36:39.620866-04:00",
}

REGISTRANT_AK = {
    "id": 11,
    "url": "https://lda.gov/api/v1/registrants/11/",
    "house_registrant_id": 1,
    "name": "A-K ASSOC",
    "description": None,
    "city": None,
    "state": None,
    "country": "US",
    "contact_name": None,
    "dt_updated": None,
}


def _activity(code, name, description, *lobbyists):
    return {
        "general_issue_code": code,
        "general_issue_code_display": name,
        "description": description,
        "foreign_entity_issues": None,
        "lobbyists": [
            {
                "lobbyist": lobbyist,
                "covered_position": None,
                "new": False,
            }
            for lobbyist in lobbyists
        ],
        "government_entities": [],
    }


def _filing(uuid, **overrides):
    base = {
        "url": f"https://lda.gov/api/v1/filings/{uuid}/",
        "filing_uuid": uuid,
        "filing_type": "RR",
        "filing_type_display": "Registration",
        "filing_year": 2025,
        "filing_period": "first_quarter",
        "filing_period_display": "1st Quarter (Jan 1 - Mar 31)",
        "filing_document_url": f"https://lda.gov/filings/public/filing/{uuid}/print/",
        "filing_document_content_type": "text/html",
        "income": None,
        "expenses": None,
        "expenses_method": None,
        "expenses_method_display": None,
        "posted_by_name": "John Roberti",
        "dt_posted": "2025-01-01T12:03:08-05:00",
        "termination_date": None,
        "registrant_country": "United States of America",
        "registrant_ppb_country": None,
        "registrant_address_1": "38 S Blue Angel Pkwy",
        "registrant_address_2": "#214",
        "registrant_different_address": None,
        "registrant_city": "Pensacola",
        "registrant_state": "FL",
        "registrant_zip": "32506",
        "registrant": dict(REGISTRANT_COVENANT),
        "client": dict(CLIENT_FUSE),
        "lobbying_activities": [
            _activity(
                "BUD",
                "Budget/Appropriations",
                "FY26 defense appropriations and authorizations",
                {
                    "id": 148053,
                    "prefix": None,
                    "prefix_display": None,
                    "first_name": "JOHN",
                    "nickname": None,
                    "middle_name": None,
                    "last_name": "ROBERTI",
                    "suffix": None,
                    "suffix_display": None,
                },
            ),
            _activity(
                "DEF",
                "Defense",
                "FY26 defense appropriations and authorizations",
                {"id": 148053, "first_name": "JOHN", "last_name": "ROBERTI"},
                {
                    "id": 148054,
                    "first_name": "JANE",
                    "middle_name": "Q",
                    "last_name": "DOE",
                    "suffix": "JR",
                },
            ),
        ],
        "conviction_disclosures": [],
        "foreign_entities": [],
        "affiliated_organizations": [],
    }
    base.update(overrides)
    return base


FILING_RR = _filing(UUID_RR)

FILING_Q1 = _filing(
    UUID_Q1,
    filing_type="Q1",
    filing_type_display="1st Quarter - Report",
    expenses="100000.00",
    expenses_method="A",
    expenses_method_display="A",
    posted_by_name="Ryan Shay",
    dt_posted="2025-01-14T14:52:17-05:00",
    registrant=dict(REGISTRANT_LEGO),
    client=dict(CLIENT_LEGO),
    lobbying_activities=[
        _activity(
            "ENV",
            "Environment/Superfund",
            "Monitor issues related to sustainability and climate change.",
            {"id": 146721, "first_name": "RYAN", "last_name": "SHAY"},
            {"id": 144098, "first_name": "ANA", "last_name": "GIUGA"},
        ),
        _activity(
            "CSP",
            "Consumer Issues/Safety/Products",
            "Monitor issues related to safety and compliance",
            {"id": 146721, "first_name": "RYAN", "last_name": "SHAY"},
            {"id": 144098, "first_name": "ANA", "last_name": "GIUGA"},
        ),
    ],
)

FILING_Q4 = _filing(
    UUID_Q4,
    filing_type="Q4",
    filing_type_display="4th Quarter - Report",
    filing_year=2025,
    filing_period="fourth_quarter",
    filing_period_display="4th Quarter (Oct 1 - Dec 31)",
    income="125000.50",
    dt_posted="2026-12-29T16:09:27-05:00",
    posted_by_name="Jane Doe",
    registrant=dict(REGISTRANT_ML),
    client=dict(CLIENT_GOOGLE),
    lobbying_activities=[],
)

FILING_RA = _filing(
    UUID_RA,
    filing_type="RA",
    filing_type_display="Registration - Amendment",
    dt_posted="2026-12-28T14:25:12-05:00",
    posted_by_name="Jane Doe",
    registrant=dict(REGISTRANT_ML),
    client=dict(CLIENT_GOOGLE),
    lobbying_activities=[],
)

FILING_Q2Y = _filing(
    UUID_Q2Y,
    filing_type="Q2Y",
    filing_type_display="2nd Quarter - Report (No Activity)",
    filing_period="second_quarter",
    filing_period_display="2nd Quarter (Apr 1 - Jun 30)",
    dt_posted="2025-07-15T09:00:00-04:00",
    lobbying_activities=[],
)

FILINGS_PAGE = {
    "count": 109259,
    "next": (
        "https://lda.gov/api/v1/filings/?filing_year=2025&ordering=-dt_posted"
        "&page=2&page_size=3"
    ),
    "previous": None,
    "results": [FILING_RR, FILING_Q4, FILING_Q1],
}

FILINGS_YEAR_PAGE_2 = {
    "count": 109259,
    "next": None,
    "previous": "https://lda.gov/api/v1/filings/?filing_year=2025&page=1",
    "results": [FILING_Q1],
}

FILINGS_EMPTY = {"count": 0, "next": None, "previous": None, "results": []}

CLIENT_MATCH_RESPONSE = {
    "count": 90,
    "next": "https://lda.gov/api/v1/filings/?client_name=Google&page=2",
    "previous": None,
    "results": [
        _filing(
            UUID_A,
            dt_posted="2025-03-01T10:00:00-05:00",
            registrant=dict(REGISTRANT_ML),
            client=dict(CLIENT_GOOGLE),
            lobbying_activities=[],
        ),
        _filing(
            UUID_B,
            filing_type="Q1",
            filing_type_display="1st Quarter - Report",
            dt_posted="2025-05-01T10:00:00-04:00",
            registrant=dict(REGISTRANT_ML),
            client=dict(CLIENT_GOOGLE),
            lobbying_activities=[],
        ),
    ],
}

REGISTRANT_MATCH_RESPONSE = {
    "count": 12,
    "next": None,
    "previous": None,
    "results": [
        _filing(
            UUID_A,
            dt_posted="2025-03-01T10:00:00-05:00",
            registrant=dict(REGISTRANT_ML),
            client=dict(CLIENT_GOOGLE),
            lobbying_activities=[],
        ),
        _filing(
            UUID_C,
            filing_type="RA",
            filing_type_display="Registration - Amendment",
            dt_posted="2025-06-01T10:00:00-04:00",
            registrant=dict(REGISTRANT_ML),
            client=dict(CLIENT_GOOGLE),
            lobbying_activities=[],
        ),
    ],
}

LOBBYIST_MATCH_RESPONSE = {
    "count": 7,
    "next": None,
    "previous": None,
    "results": [
        _filing(
            UUID_D,
            dt_posted="2025-04-01T10:00:00-04:00",
            registrant=dict(REGISTRANT_ML),
            client=dict(CLIENT_GOOGLE),
            lobbying_activities=[],
        )
    ],
}

REGISTRANTS_RESPONSE = {
    "count": 1,
    "next": None,
    "previous": None,
    "results": [REGISTRANT_GOOGLE],
}

REGISTRANTS_ALL_RESPONSE = {
    "count": 17622,
    "next": "https://lda.gov/api/v1/registrants/?page=2&page_size=2",
    "previous": None,
    "results": [REGISTRANT_GOOGLE, REGISTRANT_AK],
}

REGISTRANTS_EMPTY = {"count": 0, "next": None, "previous": None, "results": []}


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
        api_name="Senate LDA API",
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
                else (
                    "rate_limited"
                    if status == 429
                    else ("invalid_request" if status == 400 else "http_error")
                )
            )
        )
    return store.LobbyDeskError(
        f"Senate LDA API request failed (HTTP {status}): {message}",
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
        "lobby_detail",
        "lobby_registrants",
        "lobby_search",
        "lobby_status",
    ]
    for tool in module.plugin.tools:
        assert tool.toolset == "lobby-desk"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: lobby-desk" in text
    assert "label: Lobby Desk" in text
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
    assert "LDA_API_KEY" in text
    assert "optional_env:" in text
    assert "lda_api_key:" in text
    assert "type: secret" in text
    assert "env: LDA_API_KEY" in text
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
        "lobby",
        "lobby status",
        "lobby search",
        "lobby detail",
        "lobby registrants",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_lists_source_auth_limits_caveats_and_notes(tmp_path):
    store = submodule("store")
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "lobby-desk"
    assert result["toolset"] == "lobby-desk"
    assert result["tools"] == [
        "lobby_status",
        "lobby_search",
        "lobby_detail",
        "lobby_registrants",
    ]
    assert result["verified_on"] == "2027-01-02"
    assert result["keyless"] is True
    assert result["key_required"] is False
    assert result["auth_required"] is False
    assert result["auth_configured"] is False
    assert result["auth_source"] == "none"
    assert result["auth"]["mode"] == "anonymous"
    assert result["auth"]["key_setting"] == "lda_api_key"
    assert result["auth"]["key_env_var"] == "LDA_API_KEY"
    assert result["auth"]["header"] == "Authorization: Token <redacted>"
    assert result["auth"]["anonymous_rate_limit"] == "15 requests/minute (900/hour)"
    assert result["auth"]["authenticated_rate_limit"] == (
        "120 requests/minute (7,200/hour)"
    )
    assert "Senate Office of Public Records" in result["source"]
    assert result["endpoints"]["root"] == "https://lda.gov/api/v1/"
    assert result["endpoints"]["filing"] == (
        "https://lda.gov/api/v1/filings/{filing_uuid}/"
    )
    assert result["endpoints"]["registrants"].startswith(
        "https://lda.gov/api/v1/registrants/?registrant_name="
    )
    assert result["endpoints"]["openapi"] == "https://lda.gov/api/openapi/v1/"
    assert "Lobbying Disclosure Act" in result["coverage"]
    assert "Not state or local" in result["coverage"]
    assert result["limits"] == {
        "default_search_limit": 10,
        "max_search_limit": 25,
        "api_page_size_max": 25,
        "default_registrants_limit": 10,
        "max_registrants_limit": 25,
        "max_query_chars": 150,
        "default_page": 1,
        "max_page": 100,
        "min_year": 2019,
        "max_year_current": store._current_year(),
        "match_values": ["any", "client", "registrant", "lobbyist"],
        "filing_type_count": 50,
    }
    assert result["rate_limits"]["anonymous"] == "15 requests/minute (900/hour), per IP"
    assert result["rate_limits"]["authenticated"] == (
        "120 requests/minute (7,200/hour)"
    )
    assert result["rate_limits"]["match_any_requests"] == 3
    assert result["timeout_seconds"] == 15
    caveats = " ".join(result["caveats"])
    assert "Self-reported data" in caveats
    assert "Amendments are common" in caveats
    assert "never zero" in caveats
    assert "not FARA" in caveats
    assert "Not legal advice" in caveats
    assert "lda.senate.gov is retired" in caveats
    notes = " ".join(result["notes"])
    assert "2027-01-02" in notes
    assert "lda.senate.gov" in notes and "2026-07-31" in notes
    assert "HTTP 404" in notes
    assert "No Filing matches the given query." in notes
    assert "429" in notes and "15/minute" in notes
    assert "page_size=100 returned 25 rows" in notes
    assert "ordering=-dt_posted" in notes
    assert "filing_year=2019" in notes and "80,047" in notes
    assert "Select a valid choice" in notes
    assert "50 {value, name} pairs" in notes
    assert "17,622" in notes
    assert "print/ returned HTTP 200" in notes


def test_status_auth_sources_precedence_and_no_secret_leak(tmp_path, monkeypatch):
    store = submodule("store")
    secret = "lda-super-secret-key-123"
    monkeypatch.delenv("LDA_API_KEY", raising=False)

    from_settings = store.status(
        _services(tmp_path, settings={"lda_api_key": secret})
    )
    assert from_settings["auth_configured"] is True
    assert from_settings["auth_source"] == "settings"
    assert from_settings["auth"]["mode"] == "token"
    assert secret not in json.dumps(from_settings)

    monkeypatch.setenv("LDA_API_KEY", "env-lda-key-456")
    from_env = store.status(_services(tmp_path))
    assert from_env["auth_configured"] is True
    assert from_env["auth_source"] == "env"
    assert from_env["auth"]["mode"] == "token"
    assert "env-lda-key-456" not in json.dumps(from_env)

    both = store.status(_services(tmp_path, settings={"lda_api_key": secret}))
    assert both["auth_source"] == "settings"
    assert secret not in json.dumps(both)

    blank = store.status(_services(tmp_path, settings={"lda_api_key": "  "}))
    assert blank["auth_configured"] is True
    assert blank["auth_source"] == "env"

    monkeypatch.delenv("LDA_API_KEY", raising=False)
    anonymous = store.status(_services(tmp_path))
    assert anonymous["auth_configured"] is False
    assert anonymous["auth"]["mode"] == "anonymous"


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


def test_search_without_filters_is_keyless_and_normalizes(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([("/filings/?", FILINGS_PAGE)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.search(_services(tmp_path))
    assert result["ok"] is True
    assert result["query"] is None
    assert result["match"] == "any"
    assert result["year"] is None
    assert result["filing_type"] is None
    assert result["limit"] == 10
    assert result["page"] == 1
    assert result["count"] == 3
    assert result["total_results"] == 109259
    assert result["has_more"] is True
    assert result["api_counts"] is None
    call = fetcher.calls[0]
    assert call["method"] == "GET"
    assert call["timeout"] == 15
    assert call["headers"] == {}
    assert call["kwargs"] == {"secret": ""}
    parsed = urllib.parse.urlsplit(call["url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "lda.gov"
    assert parsed.path == "/api/v1/filings/"
    assert _query(call["url"]) == {
        "page_size": ["10"],
        "ordering": ["-dt_posted"],
    }
    first = result["results"][0]
    assert first == {
        "id": UUID_RR,
        "client_name": "FUSE INTEGRATION, INC.",
        "client_id": 63333,
        "registrant_name": "COVENANT GOVERNMENT AFFAIRS, LLC",
        "registrant_id": 401109030,
        "filing_year": 2025,
        "filing_period": "first_quarter",
        "filing_period_label": "1st Quarter (Jan 1 - Mar 31)",
        "filing_type": "RR",
        "filing_type_label": "Registration",
        "income": None,
        "expenses": None,
        "dt_posted": "2025-01-01T12:03:08-05:00",
        "url": f"https://lda.gov/filings/public/filing/{UUID_RR}/print/",
    }
    q4 = result["results"][1]
    assert q4["id"] == UUID_Q4
    assert q4["income"] == 125000.5
    assert q4["expenses"] is None
    assert q4["filing_type"] == "Q4"
    q1 = result["results"][2]
    assert q1["expenses"] == 100000
    assert q1["income"] is None
    assert result["notes"] == []


def test_search_filters_year_type_limit_and_page(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([("/filings/?", FILINGS_YEAR_PAGE_2)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path)
    result = store.search(
        services, year=2025, filing_type="q1", limit=1, page=2
    )
    assert result["year"] == 2025
    assert result["filing_type"] == "Q1"
    assert result["limit"] == 1
    assert result["page"] == 2
    assert result["count"] == 1
    assert result["total_results"] == 109259
    assert result["has_more"] is False
    assert _query(fetcher.calls[0]["url"]) == {
        "page": ["2"],
        "page_size": ["1"],
        "ordering": ["-dt_posted"],
        "filing_year": ["2025"],
        "filing_type": ["Q1"],
    }
    assert result["results"][0]["id"] == UUID_Q1

    # Page 2 with a year filter but no query is allowed.
    fetcher2 = FakeFetcher([("/filings/?", FILINGS_YEAR_PAGE_2)])
    monkeypatch.setattr(store, "fetch_json", fetcher2)
    store.search(services, year=2025, page=2)
    assert _query(fetcher2.calls[0]["url"])["page"] == ["2"]

    # limit trimming is noted when the API returns more rows than limit
    fetcher3 = FakeFetcher([("/filings/?", FILINGS_PAGE)])
    monkeypatch.setattr(store, "fetch_json", fetcher3)
    trimmed = store.search(services, page=1, limit=2)
    assert trimmed["count"] == 2
    assert [row["id"] for row in trimmed["results"]] == [UUID_RR, UUID_Q4]
    assert "trimmed to limit 2" in " ".join(trimmed["notes"])


def test_search_match_client_registrant_lobbyist(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path, settings={"lda_api_key": "test-key"})
    for match, field in (
        ("client", "client_name"),
        ("registrant", "registrant_name"),
        ("lobbyist", "lobbyist_name"),
    ):
        fetcher = FakeFetcher([("/filings/?", FILINGS_YEAR_PAGE_2)])
        monkeypatch.setattr(store, "fetch_json", fetcher)
        result = store.search(services, query="Roberti", match=match, year=2025)
        assert result["match"] == match
        assert result["query"] == "Roberti"
        assert _query(fetcher.calls[0]["url"]) == {
            "page": ["1"],
            "page_size": ["10"],
            "ordering": ["-dt_posted"],
            "filing_year": ["2025"],
            field: ["Roberti"],
        }
        assert fetcher.calls[0]["headers"] == {"Authorization": "Token test-key"}
        assert fetcher.calls[0]["kwargs"] == {"secret": "test-key"}


def test_search_match_any_merges_three_queries(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher(
        [
            ("client_name=Google", CLIENT_MATCH_RESPONSE),
            ("registrant_name=Google", REGISTRANT_MATCH_RESPONSE),
            ("lobbyist_name=Google", LOBBYIST_MATCH_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.search(
        _services(tmp_path), query="Google", match="any", year=2025, limit=3
    )
    assert len(fetcher.calls) == 3
    assert _query(fetcher.calls[0]["url"])["client_name"] == ["Google"]
    assert _query(fetcher.calls[1]["url"])["registrant_name"] == ["Google"]
    assert _query(fetcher.calls[2]["url"])["lobbyist_name"] == ["Google"]
    assert result["match"] == "any"
    assert result["total_results"] is None
    assert result["api_counts"] == {"client": 90, "registrant": 12, "lobbyist": 7}
    assert result["has_more"] is True
    assert result["count"] == 3
    assert [row["id"] for row in result["results"]] == [UUID_C, UUID_B, UUID_D]
    notes = " ".join(result["notes"])
    assert "merged 4 unique filings" in notes
    assert "client=90" in notes and "registrant=12" in notes and "lobbyist=7" in notes
    assert "Trimmed to limit 3." in notes

    # limit large enough: all four unique rows, no trim note
    fetcher2 = FakeFetcher(
        [
            ("client_name=Google", CLIENT_MATCH_RESPONSE),
            ("registrant_name=Google", REGISTRANT_MATCH_RESPONSE),
            ("lobbyist_name=Google", LOBBYIST_MATCH_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher2)
    full = store.search(
        _services(tmp_path), query="Google", year=2025, limit=10
    )
    assert full["count"] == 4
    assert [row["id"] for row in full["results"]] == [
        UUID_C,
        UUID_B,
        UUID_D,
        UUID_A,
    ]
    assert not any("Trimmed" in note for note in full["notes"])


def test_search_validation_errors(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = _services(tmp_path)
    cases = [
        ({"query": "x" * 151}, "invalid_query"),
        ({"query": "x", "match": "everyone"}, "invalid_match"),
        ({"year": 2018}, "invalid_year"),
        ({"year": 2099}, "invalid_year"),
        ({"year": "abc"}, "invalid_year"),
        ({"year": True}, "invalid_year"),
        ({"filing_type": "ZZ"}, "invalid_filing_type"),
        ({"limit": 0}, "invalid_limit"),
        ({"limit": 26}, "invalid_limit"),
        ({"limit": True}, "invalid_limit"),
        ({"page": 0}, "invalid_page"),
        ({"page": 101}, "invalid_page"),
        ({"page": 2}, "invalid_page"),
        ({"match": "client", "page": 2}, "invalid_page"),
    ]
    for kwargs, reason in cases:
        with pytest.raises(store.LobbyDeskError) as info:
            store.search(services, **kwargs)
        assert info.value.reason == reason, kwargs
    assert fetcher.calls == []

    # boundary years are accepted (2019, current year)
    fetcher2 = FakeFetcher([("/filings/?", FILINGS_EMPTY)])
    monkeypatch.setattr(store, "fetch_json", fetcher2)
    assert store.search(services, year=2019)["year"] == 2019
    assert store.search(services, year=store._current_year())["year"] == (
        store._current_year()
    )
    # blank query behaves like no query, and page 2 with year works
    assert store.search(services, query="   ", year=2025, page=2)["query"] is None
    # match without query is ignored with a note
    ignored = store.search(services, match="client", year=2025)
    assert ignored["match"] == "client"
    assert any("match is ignored" in note for note in ignored["notes"])
    assert _query(fetcher2.calls[-1]["url"]) == {
        "page": ["1"],
        "page_size": ["10"],
        "ordering": ["-dt_posted"],
        "filing_year": ["2025"],
    }


def test_search_empty_and_upstream_errors(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)
    fetcher = FakeFetcher([("/filings/?", FILINGS_EMPTY)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    empty = store.search(services, query="Nobody", match="client")
    assert empty["count"] == 0
    assert empty["total_results"] == 0
    assert empty["has_more"] is False
    assert "No filings matched the search." in empty["notes"]

    # match='any' with no hits merges three empty queries
    fetcher = FakeFetcher([("/filings/?", FILINGS_EMPTY)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    empty_any = store.search(services, query="Nobody")
    assert empty_any["count"] == 0
    assert empty_any["total_results"] is None
    assert empty_any["api_counts"] == {"client": 0, "registrant": 0, "lobbyist": 0}
    assert "merged 0 unique filings" in " ".join(empty_any["notes"])
    assert "No filings matched the search." in empty_any["notes"]

    # invalid response shape
    fetcher = FakeFetcher([("/filings/?", {"results": "nope"})])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.search(services)
    assert info.value.reason == "invalid_response"

    # 400 validation error from the API
    fetcher = FakeFetcher(
        [
            (
                "/filings/?",
                _error(
                    store,
                    400,
                    "filing_type: Select a valid choice. ZZ is not one of the available choices.",
                    payload={"filing_type": ["Select a valid choice."]},
                ),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.search(services, filing_type="RR")
    assert info.value.reason == "invalid_request"
    assert info.value.status == 400

    # 429 with Retry-After
    fetcher = FakeFetcher(
        [
            (
                "/filings/?",
                _error(
                    store,
                    429,
                    "Request was throttled. Expected available in 8 seconds.",
                    retry_after=8,
                ),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.search(services)
    assert info.value.reason == "rate_limited"
    assert info.value.retry_after == 8

    # 500
    fetcher = FakeFetcher([("/filings/?", _error(store, 500, "Server Error"))])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.search(services)
    assert info.value.reason == "http_error" and info.value.status == 500

    # 401 with a configured key explains the key was rejected
    keyed = _services(tmp_path, settings={"lda_api_key": "bad-key"})
    fetcher = FakeFetcher([("/filings/?", _error(store, 401, "Invalid token."))])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.search(keyed)
    assert info.value.reason == "auth_required"
    message = str(info.value)
    assert "rejected the configured API key" in message
    assert "lda_api_key" in message and "LDA_API_KEY" in message
    assert "clear the key" in message
    assert "bad-key" not in message

    # 401 keyless mentions the settings too
    fetcher = FakeFetcher([("/filings/?", _error(store, 401, "Invalid token."))])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.search(services)
    assert info.value.reason == "auth_required"
    assert "lda_api_key" in str(info.value)


# ── detail ────────────────────────────────────────────────────────────────────


def test_detail_normalizes_filing_lobbyists_issues_and_amounts(tmp_path, monkeypatch):
    store = submodule("store")
    fetcher = FakeFetcher([(f"/filings/{UUID_RR}/", FILING_RR)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.detail(_services(tmp_path), id=UUID_RR.upper())
    assert result["ok"] is True
    assert result["id"] == UUID_RR
    assert result["client"] == "FUSE INTEGRATION, INC."
    assert result["client_id"] == 63333
    assert result["client_description"] == "Manufacturing communications systems"
    assert result["client_state"] == "CA"
    assert result["client_country"] == "US"
    assert result["registrant"] == "COVENANT GOVERNMENT AFFAIRS, LLC"
    assert result["registrant_id"] == 401109030
    assert result["house_registrant_id"] == 56732
    assert result["registrant_description"] is None
    assert result["year"] == 2025
    assert result["period"] == "first_quarter"
    assert result["period_label"] == "1st Quarter (Jan 1 - Mar 31)"
    assert result["type"] == "RR"
    assert result["type_label"] == "Registration"
    assert result["income"] is None
    assert result["expenses"] is None
    assert result["expenses_method"] is None
    assert result["expenses_method_label"] is None
    assert result["lobbyists"] == ["JOHN ROBERTI", "JANE Q DOE JR"]
    assert result["lobbyist_count"] == 2
    assert result["issues"] == [
        {
            "code": "BUD",
            "name": "Budget/Appropriations",
            "description": "FY26 defense appropriations and authorizations",
        },
        {
            "code": "DEF",
            "name": "Defense",
            "description": "FY26 defense appropriations and authorizations",
        },
    ]
    assert result["issue_count"] == 2
    assert result["posted_by"] == "John Roberti"
    assert result["dt_posted"] == "2025-01-01T12:03:08-05:00"
    assert result["termination_date"] is None
    assert result["foreign_entities"] == []
    assert result["affiliated_organizations"] == []
    assert result["conviction_disclosures"] == []
    assert result["url"] == (
        f"https://lda.gov/filings/public/filing/{UUID_RR}/print/"
    )
    assert result["api_url"] == f"https://lda.gov/api/v1/filings/{UUID_RR}/"
    assert result["notes"] == [
        "No income or expenses reported on this filing (typical for LD1 "
        "registrations and no-activity reports); null means not reported, not "
        "zero."
    ]
    assert fetcher.calls[0]["headers"] == {}
    assert fetcher.calls[0]["kwargs"] == {"secret": ""}
    assert "Senate Office of Public Records" in result["attribution"]


def test_detail_amounts_amendments_no_activity_and_extras(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    fetcher = FakeFetcher([(f"/filings/{UUID_Q1}/", FILING_Q1)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    q1 = store.detail(services, id=UUID_Q1)
    assert q1["client"] == "LEGO SYSTEMS, INC."
    assert q1["registrant"] == "LEGO SYSTEMS, INC."
    assert q1["income"] is None
    assert q1["expenses"] == 100000
    assert q1["expenses_method"] == "A"
    assert q1["expenses_method_label"] == "A"
    assert q1["lobbyists"] == ["RYAN SHAY", "ANA GIUGA"]
    assert q1["issues"][0] == {
        "code": "ENV",
        "name": "Environment/Superfund",
        "description": "Monitor issues related to sustainability and climate change.",
    }
    assert q1["notes"][0].startswith("Income and expenses are self-reported")

    # Amendment filing: text fields omit URLs -> url falls back to the print view
    amendment = _filing(
        UUID_RA,
        filing_type="RA",
        filing_type_display="Registration - Amendment",
        filing_document_url=None,
        foreign_entities=[
            {"name": "Acme Foreign Holdings", "country": "DE", "contribution": "5000.00", "ownership_percentage": "12.5"},
            {"name": None},
        ],
        affiliated_organizations=[
            {"name": "Affiliate One", "url": "https://affiliate.example/", "city": "Washington"},
            "not-a-dict",
        ],
        conviction_disclosures=[
            {
                "lobbyist": {"first_name": "JANE", "last_name": "DOE"},
                "date": "2024-01-15",
                "description": "<p>Minor <b>disclosure</b></p>",
                "contribution": "500.00",
            }
        ],
    )
    fetcher = FakeFetcher([(f"/filings/{UUID_RA}/", amendment)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    ra = store.detail(services, id=UUID_RA)
    notes = " ".join(ra["notes"])
    assert "amendment filing" in notes
    assert "No income or expenses reported" in notes
    assert ra["url"] == (
        f"https://lda.gov/filings/public/filing/{UUID_RA}/print/"
    )
    assert ra["foreign_entities"] == [
        {
            "name": "Acme Foreign Holdings",
            "country": "DE",
            "contribution": 5000,
            "ownership_percentage": 12.5,
        },
        {
            "name": None,
            "country": None,
            "contribution": None,
            "ownership_percentage": None,
        },
    ]
    assert ra["affiliated_organizations"] == [
        {"name": "Affiliate One", "url": "https://affiliate.example/"}
    ]
    assert ra["conviction_disclosures"] == [
        {
            "lobbyist": "JANE DOE",
            "date": "2024-01-15",
            "description": "Minor disclosure",
        }
    ]

    # No-activity filing
    fetcher = FakeFetcher([(f"/filings/{UUID_Q2Y}/", FILING_Q2Y)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    no_activity = store.detail(services, id=UUID_Q2Y)
    assert any("No-activity filing" in note for note in no_activity["notes"])
    assert not any("amendment" in note for note in no_activity["notes"])


def test_detail_errors_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)
    fetcher = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fetcher)

    for bad in (
        "",
        "not-a-uuid",
        "4f33e46d401848998926c03bb9977ae2",
        "zzzzzzzz-4018-4899-8926-c03bb9977ae2",
        None,
        123,
    ):
        with pytest.raises(store.LobbyDeskError) as info:
            store.detail(services, id=bad)
        assert info.value.reason == "invalid_id", bad
    assert fetcher.calls == []

    fetcher = FakeFetcher(
        [
            (
                f"/filings/{UUID_UNKNOWN}/",
                _error(
                    store,
                    404,
                    "No Filing matches the given query.",
                    payload={"detail": "No Filing matches the given query."},
                ),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.detail(services, id=UUID_UNKNOWN)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    message = str(info.value)
    assert f"No LDA filing found for id {UUID_UNKNOWN}" in message
    assert "filing UUID" in message

    fetcher = FakeFetcher([(f"/filings/{UUID_RR}/", {"unexpected": True})])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.detail(services, id=UUID_RR)
    assert info.value.reason == "invalid_response"

    fetcher = FakeFetcher(
        [(f"/filings/{UUID_RR}/", _error(store, 403, "Forbidden"))]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.detail(services, id=UUID_RR)
    assert info.value.reason == "auth_required"


# ── registrants ───────────────────────────────────────────────────────────────


def test_registrants_lookup_and_normalization(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)
    fetcher = FakeFetcher([("/registrants/?", REGISTRANTS_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    result = store.registrants(services, query="  Google ")
    assert result["ok"] is True
    assert result["query"] == "Google"
    assert result["limit"] == 10
    assert result["page"] == 1
    assert result["count"] == 1
    assert result["total_results"] == 1
    assert result["has_more"] is False
    assert result["notes"] == []
    assert _query(fetcher.calls[0]["url"]) == {
        "page": ["1"],
        "page_size": ["10"],
        "registrant_name": ["Google"],
    }
    assert fetcher.calls[0]["headers"] == {}
    assert result["results"][0] == {
        "id": 320510,
        "name": "GOOGLE CLIENT SERVICES LLC",
        "house_registrant_id": 39479,
        "description": None,
        "city": "Washington",
        "state": "DC",
        "country": "US",
        "contact_name": "JOHN CONNELL",
        "dt_updated": "2026-07-30T16:36:39.620866-04:00",
        "url": "https://lda.gov/api/v1/registrants/320510/",
    }

    fetcher = FakeFetcher([("/registrants/?", REGISTRANTS_ALL_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    listed = store.registrants(services, limit=1)
    assert listed["count"] == 1
    assert listed["total_results"] == 17622
    assert listed["has_more"] is True
    assert _query(fetcher.calls[0]["url"]) == {"page": ["1"], "page_size": ["1"]}
    assert "trimmed to limit 1" in " ".join(listed["notes"])
    assert listed["results"][0]["id"] == 320510

    fetcher = FakeFetcher([("/registrants/?", REGISTRANTS_EMPTY)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    empty = store.registrants(services, query="Nobody")
    assert empty["count"] == 0
    assert empty["total_results"] == 0
    assert "No registrants matched the query." in empty["notes"]

    no_filter_empty = store.registrants(services)
    assert "No registrants were returned." in no_filter_empty["notes"]


def test_registrants_validation_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)
    fetcher = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    for kwargs, reason in (
        ({"query": "x" * 151}, "invalid_query"),
        ({"limit": 0}, "invalid_limit"),
        ({"limit": 26}, "invalid_limit"),
        ({"page": 0}, "invalid_page"),
        ({"page": 101}, "invalid_page"),
    ):
        with pytest.raises(store.LobbyDeskError) as info:
            store.registrants(services, **kwargs)
        assert info.value.reason == reason, kwargs
    assert fetcher.calls == []

    fetcher = FakeFetcher([("/registrants/?", {"results": "nope"})])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.registrants(services)
    assert info.value.reason == "invalid_response"

    fetcher = FakeFetcher(
        [
            (
                "/registrants/?",
                _error(store, 429, "Request was throttled.", retry_after=15),
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fetcher)
    with pytest.raises(store.LobbyDeskError) as info:
        store.registrants(services)
    assert info.value.reason == "rate_limited"
    assert info.value.retry_after == 15


# ── TestHost end-to-end ───────────────────────────────────────────────────────


def _route_set(store):
    def path_has(path, *needles):
        def matcher(method, url, _):
            parsed = urllib.parse.urlsplit(url)
            return parsed.path == path and all(needle in url for needle in needles)

        return matcher

    return [
        (path_has(f"/api/v1/filings/{UUID_RR}/"), FILING_RR),
        (path_has(f"/api/v1/filings/{UUID_Q1}/"), FILING_Q1),
        (path_has(f"/api/v1/filings/{UUID_RA}/"), FILING_RA),
        (
            path_has("/api/v1/filings/", "client_name=Google"),
            CLIENT_MATCH_RESPONSE,
        ),
        (
            path_has("/api/v1/filings/", "registrant_name=Google"),
            REGISTRANT_MATCH_RESPONSE,
        ),
        (
            path_has("/api/v1/filings/", "lobbyist_name=Google"),
            LOBBYIST_MATCH_RESPONSE,
        ),
        (
            path_has("/api/v1/filings/", "filing_year=2025", "page=2"),
            FILINGS_YEAR_PAGE_2,
        ),
        (path_has("/api/v1/filings/", "filing_year=2025"), FILINGS_PAGE),
        (path_has("/api/v1/filings/"), FILINGS_PAGE),
        (
            path_has("/api/v1/registrants/", "registrant_name=Google"),
            REGISTRANTS_RESPONSE,
        ),
        (path_has("/api/v1/registrants/"), REGISTRANTS_ALL_RESPONSE),
    ]


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fetcher = FakeFetcher(_route_set(store))
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = FakeServices(
        profile_home=tmp_path, settings={"lda_api_key": "host-key"}
    )
    with TestHost(module.plugin, services=services, plugin_id="lobby-desk") as host:
        status = host.call_tool("lobby_status", {})
        assert status["key_required"] is False
        assert status["auth_configured"] is True
        assert status["auth"]["mode"] == "token"
        assert status["limits"]["max_search_limit"] == 25

        search = host.call_tool("lobby_search", {"year": 2025, "limit": 2})
        assert search["count"] == 2
        assert search["total_results"] == 109259

        merged = host.call_tool(
            "lobby_search", {"query": "Google", "match": "any", "year": 2025}
        )
        assert merged["total_results"] is None
        assert merged["api_counts"] == {"client": 90, "registrant": 12, "lobbyist": 7}

        detail = host.call_tool("lobby_detail", {"id": UUID_RR})
        assert detail["client"] == "FUSE INTEGRATION, INC."
        assert detail["lobbyists"] == ["JOHN ROBERTI", "JANE Q DOE JR"]

        registrants = host.call_tool(
            "lobby_registrants", {"query": "Google"}
        )
        assert registrants["count"] == 1
        assert registrants["results"][0]["name"] == "GOOGLE CLIENT SERVICES LLC"

        with pytest.raises(ArgumentError):
            host.call_tool("lobby_detail", {})
        with pytest.raises(ArgumentError):
            host.call_tool("lobby_search", {"limit": "abc"})
        with pytest.raises(ArgumentError):
            host.call_tool("lobby_registrants", {"page": "abc"})

        bad_type = host.call_tool("lobby_search", {"filing_type": "ZZ"})
        assert isinstance(bad_type, ToolError)
        assert bad_type.details["reason"] == "invalid_filing_type"

        bad_uuid = host.call_tool("lobby_detail", {"id": "not-a-uuid"})
        assert isinstance(bad_uuid, ToolError)
        assert bad_uuid.details["reason"] == "invalid_id"

        bad_page = host.call_tool("lobby_search", {"page": 2})
        assert isinstance(bad_page, ToolError)
        assert bad_page.details["reason"] == "invalid_page"

        bad_year = host.call_tool("lobby_search", {"year": 2018})
        assert isinstance(bad_year, ToolError)
        assert bad_year.details["reason"] == "invalid_year"


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fetcher = FakeFetcher(_route_set(store))
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = FakeServices(
        profile_home=tmp_path, settings={"lda_api_key": "cli-lda-key"}
    )
    with TestHost(module.plugin, services=services, plugin_id="lobby-desk") as host:
        root = host.run_command("lobby", {})
        assert root.status == 0 and "Usage:" in root.text
        assert "LDA_API_KEY" in root.text

        status_json = host.run_command("lobby status", {"json": True})
        assert status_json.status == 0
        parsed = json.loads(status_json.text)
        assert parsed["verified_on"] == "2027-01-02"
        assert parsed["auth"]["mode"] == "token"
        status_text = host.run_command("lobby status", {})
        assert status_text.status == 0
        assert "Lobby desk:" in status_text.text
        assert "API key configured (settings)" in status_text.text
        assert "not legal advice" in status_text.text
        assert "15/min" not in status_text.text

        search_json = host.run_command(
            "lobby search",
            {"query": "Google", "match": "client", "year": 2025, "json": True},
        )
        assert search_json.status == 0
        assert json.loads(search_json.text)["match"] == "client"

        search_text = host.run_command(
            "lobby search",
            {"query": "Google", "match": "client", "year": 2025},
        )
        assert search_text.status == 0
        assert "Lobby search 'Google' [match=client] year=2025" in search_text.text
        assert "2 shown of 90 total" in search_text.text
        assert "GOOGLE CLIENT SERVICES LLC" in search_text.text
        assert "ML STRATEGIES, LLC" in search_text.text
        assert f"https://lda.gov/filings/public/filing/{UUID_B}/print/" in search_text.text

        any_text = host.run_command(
            "lobby search", {"query": "Google", "match": "any", "year": 2025}
        )
        assert "total n/a; API counts: client=90, registrant=12, lobbyist=7" in any_text.text
        assert "merged 4 unique filings" in any_text.text

        year_text = host.run_command("lobby search", {"year": 2025, "limit": 2})
        assert "Lobby search (all filings) year=2025: 2 shown of 109259 total" in year_text.text
        assert "(limit 2, page 1)" in year_text.text

        detail_json = host.run_command(
            "lobby detail", {"id": UUID_RR, "json": True}
        )
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["house_registrant_id"] == 56732
        detail_text = host.run_command("lobby detail", {"id": UUID_RR})
        assert detail_text.status == 0
        assert "FUSE INTEGRATION, INC. ← COVENANT GOVERNMENT AFFAIRS, LLC" in detail_text.text
        assert f"(filing {UUID_RR})" in detail_text.text
        assert "2025 first_quarter · RR (Registration)" in detail_text.text
        assert "lobbyists (2): JOHN ROBERTI; JANE Q DOE JR" in detail_text.text
        assert "BUD Budget/Appropriations: FY26 defense appropriations and authorizations" in detail_text.text
        assert "No income or expenses reported" in detail_text.text
        assert f"document: https://lda.gov/filings/public/filing/{UUID_RR}/print/" in detail_text.text

        registrants_json = host.run_command("lobby registrants", {"json": True})
        assert registrants_json.status == 0
        assert json.loads(registrants_json.text)["total_results"] == 17622
        registrants_text = host.run_command(
            "lobby registrants", {"query": "Google"}
        )
        assert "LDA registrants 'Google': 1 shown of 1 total" in registrants_text.text
        assert "GOOGLE CLIENT SERVICES LLC" in registrants_text.text
        assert "Washington, DC" in registrants_text.text
        assert "House ID 39479" in registrants_text.text

        failed_uuid = host.run_command("lobby detail", {"id": "nope"})
        assert failed_uuid.status == 1 and failed_uuid.text.startswith("✗")
        failed_type = host.run_command("lobby search", {"filing_type": "ZZ"})
        assert failed_type.status == 1 and failed_type.text.startswith("✗")
        failed_page = host.run_command("lobby search", {"page": 2})
        assert failed_page.status == 1 and failed_page.text.startswith("✗")
        failed_year = host.run_command("lobby search", {"year": 2018})
        assert failed_year.status == 1 and failed_year.text.startswith("✗")
        failed_limit = host.run_command("lobby registrants", {"limit": 99})
        assert failed_limit.status == 1 and failed_limit.text.startswith("✗")


def test_cli_keyless_status(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fetcher = FakeFetcher([("/filings/?", FILINGS_EMPTY)])
    monkeypatch.setattr(store, "fetch_json", fetcher)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="lobby-desk") as host:
        status_text = host.run_command("lobby status", {})
        assert "keyless" in status_text.text
        assert "15 requests/minute" in status_text.text
        search_text = host.run_command("lobby search", {"query": "Nobody"})
        assert search_text.status == 0
        assert "No filings matched the search." in search_text.text
