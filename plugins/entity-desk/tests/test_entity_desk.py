"""Entity Desk tests: manifest, store normalization, relationships, tools and CLI (offline)."""

from __future__ import annotations

import json
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from entity_desk_test_support import ROOT, load_package, submodule

APPLE_LEI = "HWUPKR0MPOU8FGXBT394"
BLOOMBERG_LEI = "5493001KJTIIGC8Y1R12"
BLOOMBERG_PARENT_LEI = "549300B56MD0ZC402L06"
CHILD_LEI = "254900T9TWKK7IPMMJ83"
SECOND_CHILD_LEI = "549300ABCDEFGHIJKLMN"

APPLE_RECORD = {
    "type": "lei-records",
    "id": APPLE_LEI,
    "attributes": {
        "lei": APPLE_LEI,
        "entity": {
            "legalName": {"name": "Apple Inc.", "language": "en"},
            "otherNames": [
                {
                    "name": "Apple Computer, Inc.",
                    "language": "en",
                    "type": "PREVIOUS_LEGAL_NAME",
                }
            ],
            "legalAddress": {
                "language": "en",
                "addressLines": [
                    "C/O C T Corporation System",
                    "330 N. Brand Blvd",
                    "Suite 700",
                ],
                "addressNumber": None,
                "city": "Glendale",
                "region": "US-CA",
                "country": "US",
                "postalCode": "91203",
            },
            "headquartersAddress": {
                "language": "en",
                "addressLines": ["One Apple Park Way"],
                "addressNumber": None,
                "city": "Cupertino",
                "region": "US-CA",
                "country": "US",
                "postalCode": "95014",
            },
            "registeredAt": {"id": "RA000598", "other": None},
            "registeredAs": "806592",
            "jurisdiction": "US-CA",
            "category": "GENERAL",
            "legalForm": {"id": "H1UM", "other": None},
            "status": "ACTIVE",
        },
        "registration": {
            "initialRegistrationDate": "2012-06-06T15:53:00Z",
            "lastUpdateDate": "2026-03-03T16:34:33Z",
            "status": "ISSUED",
            "nextRenewalDate": "2027-03-08T17:27:20Z",
            "managingLou": "5493001KJTIIGC8Y1R12",
            "corroborationLevel": "FULLY_CORROBORATED",
        },
        "bic": ["APLEUS66XXX"],
        "conformityFlag": "CONFORMING",
    },
    "links": {"self": f"https://api.gleif.org/api/v1/lei-records/{APPLE_LEI}"},
}

APPLE_DETAIL_PAYLOAD = {
    "meta": {"goldenCopy": {"publishDate": "2027-01-02T08:00:00Z"}},
    "data": APPLE_RECORD,
}

APPLE_MANAGEMENT_RECORD = {
    "type": "lei-records",
    "id": "254900TWD71M3MX9I453",
    "attributes": {
        "lei": "254900TWD71M3MX9I453",
        "entity": {
            "legalName": {"name": "APPLE MANAGEMENT INC.", "language": "en"},
            "legalAddress": {
                "addressLines": ["50th Street"],
                "city": "Panama",
                "region": None,
                "country": "PA",
                "postalCode": None,
            },
            "jurisdiction": "PA",
            "status": "ACTIVE",
        },
        "registration": {"status": "LAPSED"},
    },
}

SEARCH_PAYLOAD = {
    "meta": {
        "goldenCopy": {"publishDate": "2027-01-02T08:00:00Z"},
        "pagination": {
            "currentPage": 1,
            "perPage": 5,
            "from": 1,
            "to": 2,
            "total": 24,
            "lastPage": 5,
        },
    },
    "data": [APPLE_RECORD, APPLE_MANAGEMENT_RECORD],
    "links": {"self": "https://api.gleif.org/api/v1/lei-records?filter%5Bentity.legalName%5D=Apple+Inc."},
}


def _record(lei, name, country="US", city="Wilmington", status="ACTIVE", registration="ISSUED"):
    return {
        "type": "lei-records",
        "id": lei,
        "attributes": {
            "lei": lei,
            "entity": {
                "legalName": {"name": name, "language": "en"},
                "legalAddress": {"city": city, "country": country},
                "status": status,
            },
            "registration": {"status": registration},
        },
    }


BLOOMBERG_DETAIL_PAYLOAD = {
    "meta": {"goldenCopy": {"publishDate": "2027-01-02T08:00:00Z"}},
    "data": _record(BLOOMBERG_LEI, "Bloomberg Finance L.P.", city="Wilmington"),
}

PARENT_PAYLOAD = {
    "meta": {"goldenCopy": {"publishDate": "2027-01-02T08:00:00Z"}},
    "data": _record(BLOOMBERG_PARENT_LEI, "Bloomberg L.P.", city="Wilmington"),
}

CHILDREN_PAYLOAD = {
    "meta": {
        "goldenCopy": {"publishDate": "2027-01-02T08:00:00Z"},
        "pagination": {
            "currentPage": 1,
            "perPage": 5,
            "from": 1,
            "to": 2,
            "total": 2,
            "lastPage": 1,
        },
    },
    "data": [
        _record(CHILD_LEI, "Canoe Software Inc.", city="New York"),
        _record(SECOND_CHILD_LEI, "Second Child LLC", city="Dover"),
    ],
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=20):
        self.calls.append({"url": url, "timeout": timeout})
        matches = [(fragment, payload) for fragment, payload in self.routes if fragment in url]
        if not matches:
            raise AssertionError(f"unexpected request: {url}")
        _fragment, payload = max(matches, key=lambda item: len(item[0]))
        if isinstance(payload, BaseException):
            raise payload
        if callable(payload):
            payload = payload(url)
        return payload


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        [
            "entity_status",
            "entity_search",
            "entity_detail",
            "entity_relationships",
        ]
    )
    for tool in module.plugin.tools:
        assert tool.toolset == "entity"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: entity-desk" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/entity-desk"
        in text
    )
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
    assert "api.gleif.org" in text
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "entity",
        "entity status",
        "entity search",
        "entity detail",
        "entity relationships",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_endpoints_limits_caveats_no_network(tmp_path, monkeypatch):
    store = submodule("store")

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "entity-desk"
    assert result["keyless"] is True
    assert result["source"] == "GLEIF LEI API v1"
    assert result["api_base"] == "https://api.gleif.org/api/v1"
    assert result["timeout_seconds"] == 20
    assert result["limits"]["search_limit_max"] == 25
    assert result["limits"]["relationship_limit_max"] == 25
    assert result["limits"]["api_page_size_max"] == 200
    sources = result["sources"]
    assert sources["search"].startswith(
        "https://api.gleif.org/api/v1/lei-records?filter[entity.legalName]="
    )
    assert sources["detail"].endswith("/lei-records/{lei}")
    assert sources["direct_parent"].endswith("/direct-parent")
    assert sources["direct_children"].startswith(
        "https://api.gleif.org/api/v1/lei-records/{lei}/direct-children"
    )
    assert sources["record_page"] == "https://search.gleif.org/#/record/{lei}"
    joined = " ".join(result["caveats"]).lower()
    assert "company-registry" in joined
    assert "reporting exception" in joined
    assert "coverage varies" in result["coverage"].lower()
    assert result["verified"] == "2027-01-02"
    asserted = " ".join(result["verified_notes"])
    assert "filter[entity.legalName]" in asserted
    assert "Related resource not found" in asserted
    assert "conformingLegislationJurisdiction" in asserted

    custom = store.status(_services(tmp_path, request_timeout_seconds=45))
    assert custom["timeout_seconds"] == 45
    assert store.status(_services(tmp_path, request_timeout_seconds=999))["timeout_seconds"] == 120
    assert store.status(_services(tmp_path, request_timeout_seconds=1))["timeout_seconds"] == 5


# ── search ────────────────────────────────────────────────────────────────────


def test_search_normalizes_results_and_query_params(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("lei-records?", SEARCH_PAYLOAD)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "  Apple   Inc. ", country="us", page=2, limit=5)
    assert result["ok"] is True
    assert result["service"] == "search"
    assert result["source"] == "gleif-lei"
    assert result["query"] == "Apple Inc."
    assert result["country"] == "US"
    assert result["page"] == 2
    assert result["limit"] == 5
    assert result["count"] == 2
    assert result["total"] == 24
    assert result["pages"] == 5
    assert result["request_url"] == fake.calls[0]["url"]
    assert fake.calls[0]["timeout"] == 20
    params = _query(fake.calls[0]["url"])
    assert params == {
        "filter[entity.legalName]": ["Apple Inc."],
        "filter[entity.legalAddress.country]": ["US"],
        "page[size]": ["5"],
        "page[number]": ["2"],
    }
    first, second = result["results"]
    assert first == {
        "lei": APPLE_LEI,
        "name": "Apple Inc.",
        "country": "US",
        "city": "Glendale",
        "status": "ACTIVE",
        "entity_status": "ACTIVE",
        "registration_status": "ISSUED",
        "jurisdiction": "US-CA",
        "url": f"https://search.gleif.org/#/record/{APPLE_LEI}",
    }
    assert second["lei"] == "254900TWD71M3MX9I453"
    assert second["name"] == "APPLE MANAGEMENT INC."
    assert second["country"] == "PA"
    assert second["city"] == "Panama"
    assert second["status"] == "ACTIVE"
    assert second["entity_status"] == "ACTIVE"
    assert second["registration_status"] == "LAPSED"
    assert second["jurisdiction"] == "PA"
    assert second["url"].endswith("/254900TWD71M3MX9I453")


def test_search_without_country_and_empty_result(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            (
                "lei-records?",
                {"meta": {"pagination": {"total": 0, "lastPage": 1}}, "data": []},
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(_services(tmp_path), "Nothing Zzz Corp")
    assert result["country"] is None
    assert result["count"] == 0
    assert result["results"] == []
    assert result["total"] == 0
    assert result["pages"] == 1
    assert "no gleif lei records matched" in result["note"].lower()
    params = _query(fake.calls[0]["url"])
    assert "filter[entity.legalAddress.country]" not in params
    assert params["page[size]"] == ["10"]
    assert params["page[number]"] == ["1"]

    # Unknown country codes simply return zero rows upstream; the plugin reports them.
    empty_ca = store.search(_services(tmp_path), "Apple", country="CA")
    assert empty_ca["country"] == "CA"
    assert "in country CA" in empty_ca["note"]


def test_search_malformed_items_and_payload(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    garbage = {
        "meta": {"pagination": {"total": 5, "lastPage": 1}},
        "data": [
            {"id": "not-a-valid-lei"},
            {"attributes": {"lei": "short"}},
            "nope",
            APPLE_RECORD,
        ],
    }
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("lei-records?", garbage)]))
    result = store.search(_services(tmp_path), "Apple")
    assert result["count"] == 1
    assert result["results"][0]["lei"] == APPLE_LEI
    assert result["total"] == 5

    monkeypatch.setattr(
        store, "fetch_json", FakeFetcher([("lei-records?", {"data": {"not": "a list"}})])
    )
    error = tools.handle_search(_services(tmp_path), tools.SearchParams(query="Apple"))
    assert isinstance(error, ToolError)
    assert error.details["reason"] == "invalid_response"

    # Missing name/address fields still normalize with None/empty values.
    sparse = {
        "data": [
            {
                "type": "lei-records",
                "id": APPLE_LEI,
                "attributes": {
                    "lei": APPLE_LEI,
                    "entity": {"legalName": {}, "status": None},
                    "registration": {},
                },
            }
        ]
    }
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("lei-records?", sparse)]))
    result = store.search(_services(tmp_path), "Apple")
    item = result["results"][0]
    assert item["lei"] == APPLE_LEI
    assert item["name"] is None
    assert item["country"] is None
    assert item["city"] is None
    assert item["status"] is None
    assert item["entity_status"] is None
    assert item["registration_status"] is None
    assert item["jurisdiction"] is None


def test_search_validation(tmp_path, monkeypatch):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    for bad_query in ("", "   ", "q" * 201, "bad\x00query"):
        error = tools.handle_search(services, tools.SearchParams(query=bad_query))
        assert isinstance(error, ToolError), bad_query
        assert error.details["reason"] == "invalid_query", bad_query
    for bad_country in ("USA", "U1", "U", "us-ca"):
        error = tools.handle_search(
            services, tools.SearchParams(query="Apple", country=bad_country)
        )
        assert isinstance(error, ToolError), bad_country
        assert error.details["reason"] == "invalid_country", bad_country
    with pytest.raises(Exception):
        tools.SearchParams(query="Apple", country=12)
    for bad_limit in (0, 26, -1):
        error = tools.handle_search(
            services, tools.SearchParams(query="Apple", limit=bad_limit)
        )
        assert isinstance(error, ToolError), bad_limit
        assert error.details["reason"] == "invalid_limit", bad_limit
    for bad_page in (0, 10001, -3):
        error = tools.handle_search(
            services, tools.SearchParams(query="Apple", page=bad_page)
        )
        assert isinstance(error, ToolError), bad_page
        assert error.details["reason"] == "invalid_page", bad_page
    for bad in (True, 2.5, "ten"):
        with pytest.raises(store.EntityError) as info:
            store.search(services, "Apple", limit=bad)
        assert info.value.reason == "invalid_limit"
    with pytest.raises(store.EntityError) as info:
        store.search(services, 123)
    assert info.value.reason == "invalid_query"
    with pytest.raises(store.EntityError) as info:
        store.search(services, "Apple", page=True)
    assert info.value.reason == "invalid_page"
    with pytest.raises(store.EntityError) as info:
        store.search(services, "Apple", country=123)
    assert info.value.reason == "invalid_country"

    # Blank country is treated as no filter.
    fake = FakeFetcher([("lei-records?", SEARCH_PAYLOAD)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.search(services, "Apple", country="  ")
    assert result["country"] is None


# ── detail ────────────────────────────────────────────────────────────────────


def test_detail_normalizes_apple_record(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([(f"/lei-records/{APPLE_LEI}", APPLE_DETAIL_PAYLOAD)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.detail(_services(tmp_path), f"  {APPLE_LEI.lower()} ")
    assert fake.calls[0]["url"] == f"https://api.gleif.org/api/v1/lei-records/{APPLE_LEI}"
    assert fake.calls[0]["timeout"] == 20
    assert result["ok"] is True
    assert result["service"] == "detail"
    assert result["source"] == "gleif-lei"
    assert result["lei"] == APPLE_LEI
    assert result["name"] == "Apple Inc."
    assert result["legal_address"] == {
        "lines": ["C/O C T Corporation System", "330 N. Brand Blvd", "Suite 700"],
        "city": "Glendale",
        "region": "US-CA",
        "country": "US",
        "postal_code": "91203",
    }
    assert result["headquarters_address"] == {
        "lines": ["One Apple Park Way"],
        "city": "Cupertino",
        "region": "US-CA",
        "country": "US",
        "postal_code": "95014",
    }
    assert result["jurisdiction"] == "US-CA"
    assert result["legal_form"] == {"id": "H1UM", "other": None}
    assert result["entity_status"] == "ACTIVE"
    assert result["registration_status"] == "ISSUED"
    assert result["initial_registration"] == "2012-06-06T15:53:00Z"
    assert result["last_update"] == "2026-03-03T16:34:33Z"
    assert result["next_renewal"] == "2027-03-08T17:27:20Z"
    assert result["managing_lou"] == "5493001KJTIIGC8Y1R12"
    assert result["category"] == "GENERAL"
    assert result["registered_as"] == "806592"
    assert result["registered_at"] == "RA000598"
    assert result["conformity_flag"] == "CONFORMING"
    assert result["other_names"] == ["Apple Computer, Inc."]
    assert result["url"] == f"https://search.gleif.org/#/record/{APPLE_LEI}"
    assert result["request_url"] == f"https://api.gleif.org/api/v1/lei-records/{APPLE_LEI}"


def test_detail_minimal_record_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    minimal = {
        "data": {
            "type": "lei-records",
            "id": BLOOMBERG_LEI,
            "attributes": {
                "lei": BLOOMBERG_LEI,
                "entity": {"legalName": {"name": "Bloomberg Finance L.P."}},
                "registration": {},
            },
        }
    }
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([(BLOOMBERG_LEI, minimal)]))
    result = store.detail(services, BLOOMBERG_LEI)
    assert result["name"] == "Bloomberg Finance L.P."
    assert result["legal_address"] is None
    assert result["headquarters_address"] is None
    assert result["legal_form"] is None
    assert result["entity_status"] is None
    assert result["registration_status"] is None
    assert result["initial_registration"] is None
    assert result["managing_lou"] is None
    assert result["category"] is None
    assert result["conformity_flag"] is None
    assert result["other_names"] == []

    for bad in ("", "NOTANLEI", "HWUPKR0MPOU8FGXBT39", "HWUPKR0MPOU8FGXBT3944", "HWUPKR0MPOU8FGXBT39!"):
        error = tools.handle_detail(services, tools.DetailParams(lei=bad))
        assert isinstance(error, ToolError), bad
        assert error.details["reason"] == "invalid_lei", bad

    missing = store.EntityError(
        "GLEIF request failed (HTTP 404): Resource lei-records with id "
        "00000000000000000000 does not exist.",
        reason="not_found",
        status=404,
    )
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("00000000000000000000", missing)]))
    error = tools.handle_detail(
        services, tools.DetailParams(lei="00000000000000000000")
    )
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "not_found", "status": 404}
    assert "does not exist" in error.message

    for payload in ({"data": None}, {"data": []}, [], "nope"):
        monkeypatch.setattr(store, "fetch_json", FakeFetcher([(APPLE_LEI, payload)]))
        error = tools.handle_detail(services, tools.DetailParams(lei=APPLE_LEI))
        assert isinstance(error, ToolError), payload
        assert error.details["reason"] == "invalid_response", payload


# ── relationships ─────────────────────────────────────────────────────────────


def test_relationships_parent_and_children(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            (f"/lei-records/{BLOOMBERG_LEI}/direct-parent", PARENT_PAYLOAD),
            (f"/lei-records/{BLOOMBERG_LEI}/direct-children", CHILDREN_PAYLOAD),
            (f"/lei-records/{BLOOMBERG_LEI}", BLOOMBERG_DETAIL_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.relationships(_services(tmp_path), BLOOMBERG_LEI, limit=5)
    urls = [call["url"] for call in fake.calls]
    assert urls[0] == f"https://api.gleif.org/api/v1/lei-records/{BLOOMBERG_LEI}"
    assert urls[1] == (
        f"https://api.gleif.org/api/v1/lei-records/{BLOOMBERG_LEI}/direct-parent"
    )
    assert urls[2].startswith(
        f"https://api.gleif.org/api/v1/lei-records/{BLOOMBERG_LEI}/direct-children?"
    )
    assert _query(urls[2]) == {"page[size]": ["5"], "page[number]": ["1"]}
    assert result["ok"] is True
    assert result["service"] == "relationships"
    assert result["source"] == "gleif-lei"
    assert result["lei"] == BLOOMBERG_LEI
    assert result["name"] == "Bloomberg Finance L.P."
    assert result["parent"] == {
        "lei": BLOOMBERG_PARENT_LEI,
        "name": "Bloomberg L.P.",
    }
    assert result["children"] == [
        {"lei": CHILD_LEI, "name": "Canoe Software Inc."},
        {"lei": SECOND_CHILD_LEI, "name": "Second Child LLC"},
    ]
    assert result["children_total"] == 2
    assert result["truncated"] is False
    assert result["limit"] == 5
    assert result["request_url"] == urls[2]
    assert result["url"] == f"https://search.gleif.org/#/record/{BLOOMBERG_LEI}"
    assert "note" not in result


def test_relationships_truncation_and_sparse_children(tmp_path, monkeypatch):
    store = submodule("store")
    payload = {
        "meta": {"pagination": {"total": 8, "lastPage": 2}},
        "data": [
            {"id": "bad"},
            _record(CHILD_LEI, "Canoe Software Inc."),
            _record(SECOND_CHILD_LEI, "Second Child LLC"),
        ],
    }
    fake = FakeFetcher(
        [
            (f"/lei-records/{APPLE_LEI}/direct-parent", PARENT_PAYLOAD),
            (f"/lei-records/{APPLE_LEI}/direct-children", payload),
            (f"/lei-records/{APPLE_LEI}", APPLE_DETAIL_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.relationships(_services(tmp_path), APPLE_LEI, limit=1)
    assert result["children"] == [{"lei": CHILD_LEI, "name": "Canoe Software Inc."}]
    assert result["children_total"] == 8
    assert result["truncated"] is True

    # Unknown pagination total: no truncation claim.
    payload["meta"] = {}
    result = store.relationships(_services(tmp_path), APPLE_LEI, limit=25)
    assert result["children_total"] is None
    assert result["truncated"] is False
    assert len(result["children"]) == 2


def test_relationships_no_parent_and_unavailable_endpoint(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    no_parent = store.EntityError(
        "GLEIF request failed (HTTP 404): Related resource not found.",
        reason="not_found",
        status=404,
    )
    fake = FakeFetcher(
        [
            (f"/lei-records/{APPLE_LEI}/direct-parent", no_parent),
            (f"/lei-records/{APPLE_LEI}/direct-children", {"data": []}),
            (f"/lei-records/{APPLE_LEI}", APPLE_DETAIL_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.relationships(services, APPLE_LEI)
    assert result["parent"] is None
    assert result["children"] == []
    assert result["children_total"] is None
    assert "no direct parent" in result["note"]

    # A bare 404 (no "Related resource not found" detail) means the endpoint itself
    # is unavailable and must surface as a ToolError.
    bare_404 = store.EntityError(
        "GLEIF request failed (HTTP 404): Not Found", reason="not_found", status=404
    )
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                (f"/lei-records/{APPLE_LEI}/direct-parent", bare_404),
                (f"/lei-records/{APPLE_LEI}", APPLE_DETAIL_PAYLOAD),
            ]
        ),
    )
    error = tools.handle_relationships(
        services, tools.RelationshipsParams(lei=APPLE_LEI)
    )
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "endpoint_unavailable", "status": 404}
    assert "direct-parent" in error.message


def test_relationships_errors_and_unknown_lei(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    unknown = store.EntityError(
        "GLEIF request failed (HTTP 404): Resource lei-records with id "
        "00000000000000000000 does not exist.",
        reason="not_found",
        status=404,
    )
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("00000000000000000000", unknown)]))
    error = tools.handle_relationships(
        services, tools.RelationshipsParams(lei="00000000000000000000")
    )
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "not_found", "status": 404}

    unavailable = store.EntityError(
        "GLEIF request failed (HTTP 503): Service Unavailable",
        reason="http_error",
        status=503,
    )
    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher(
            [
                (f"/lei-records/{APPLE_LEI}/direct-parent", PARENT_PAYLOAD),
                (f"/lei-records/{APPLE_LEI}/direct-children", unavailable),
                (f"/lei-records/{APPLE_LEI}", APPLE_DETAIL_PAYLOAD),
            ]
        ),
    )
    error = tools.handle_relationships(
        services, tools.RelationshipsParams(lei=APPLE_LEI)
    )
    assert isinstance(error, ToolError)
    assert error.details == {"reason": "http_error", "status": 503}

    for parent_payload, child_payload in (
        (PARENT_PAYLOAD, {"data": {"bad": True}}),
        ({"data": []}, {"data": []}),
        ({"data": None}, {"data": []}),
    ):
        monkeypatch.setattr(
            store,
            "fetch_json",
            FakeFetcher(
                [
                    (f"/lei-records/{APPLE_LEI}/direct-parent", parent_payload),
                    (f"/lei-records/{APPLE_LEI}/direct-children", child_payload),
                    (f"/lei-records/{APPLE_LEI}", APPLE_DETAIL_PAYLOAD),
                ]
            ),
        )
        error = tools.handle_relationships(
            services, tools.RelationshipsParams(lei=APPLE_LEI)
        )
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "invalid_response", (parent_payload, child_payload)

    for bad_limit in (0, 26):
        error = tools.handle_relationships(
            services, tools.RelationshipsParams(lei=APPLE_LEI, limit=bad_limit)
        )
        assert isinstance(error, ToolError)
        assert error.details["reason"] == "invalid_limit"


# ── handlers and hosts ────────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_search(services, tools.SearchParams(query="Apple")),
        tools.handle_detail(services, tools.DetailParams(lei=APPLE_LEI)),
        tools.handle_relationships(services, tools.RelationshipsParams(lei=APPLE_LEI)),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    status = tools.handle_status(services)
    assert isinstance(status, dict) and status["ok"] is True


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("lei-records?", SEARCH_PAYLOAD),
            (f"/lei-records/{APPLE_LEI}", APPLE_DETAIL_PAYLOAD),
            (f"/lei-records/{APPLE_LEI}/direct-parent", PARENT_PAYLOAD),
            (f"/lei-records/{APPLE_LEI}/direct-children", CHILDREN_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="entity-desk") as host:
        status = host.call_tool("entity_status", {})
        assert status["keyless"] is True
        found = host.call_tool("entity_search", {"query": "Apple Inc.", "limit": 2})
        assert found["count"] == 2
        detail = host.call_tool("entity_detail", {"lei": APPLE_LEI})
        assert detail["name"] == "Apple Inc."
        rel = host.call_tool(
            "entity_relationships", {"lei": APPLE_LEI, "limit": 1}
        )
        assert rel["parent"]["lei"] == BLOOMBERG_PARENT_LEI
        assert rel["truncated"] is True

        tool_error = host.call_tool("entity_search", {"query": "Apple", "limit": 99})
        assert isinstance(tool_error, ToolError)
        assert tool_error.details["reason"] == "invalid_limit"
        bad_lei = host.call_tool("entity_detail", {"lei": "NOTANLEI"})
        assert isinstance(bad_lei, ToolError)
        assert bad_lei.details["reason"] == "invalid_lei"
        with pytest.raises(ArgumentError):
            host.call_tool("entity_search", {"query": "x", "limit": "10"})
        with pytest.raises(ArgumentError):
            host.call_tool("entity_detail", {"lei": 123})
        with pytest.raises(ArgumentError):
            host.call_tool("entity_status", {"bogus": True})


# ── CLI ───────────────────────────────────────────────────────────────────────


def test_cli_commands_and_error_paths(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("lei-records?", SEARCH_PAYLOAD),
            (f"/lei-records/{APPLE_LEI}/direct-parent", PARENT_PAYLOAD),
            (f"/lei-records/{APPLE_LEI}/direct-children", CHILDREN_PAYLOAD),
            (f"/lei-records/{APPLE_LEI}", APPLE_DETAIL_PAYLOAD),
            (
                "/lei-records/00000000000000000000",
                store.EntityError(
                    "GLEIF request failed (HTTP 404): Resource lei-records with id "
                    "00000000000000000000 does not exist.",
                    reason="not_found",
                    status=404,
                ),
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="entity-desk") as host:
        root = host.run_command("entity", {})
        assert root.status == 0
        assert "Usage: eva entity status" in root.text

        status_text = host.run_command("entity status", {})
        assert status_text.status == 0
        assert "Entity desk: GLEIF LEI API" in status_text.text
        assert "company-registry" in status_text.text
        status_json = host.run_command("entity status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["plugin"] == "entity-desk"

        search_text = host.run_command(
            "entity search", ["Apple Inc.", "--country", "US", "--limit", "2"]
        )
        assert search_text.status == 0
        assert "Apple Inc." in search_text.text
        assert APPLE_LEI in search_text.text
        search_json = host.run_command(
            "entity search",
            {"query": "Apple Inc.", "country": "US", "limit": 2, "json": True},
        )
        assert search_json.status == 0
        payload = json.loads(search_json.text)
        assert payload["count"] == 2
        assert payload["country"] == "US"

        detail_text = host.run_command("entity detail", [APPLE_LEI])
        assert detail_text.status == 0
        assert "Apple Inc." in detail_text.text
        assert "Legal address:" in detail_text.text
        assert "US-CA" in detail_text.text
        detail_json = host.run_command("entity detail", {"lei": APPLE_LEI, "json": True})
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["legal_form"] == {"id": "H1UM", "other": None}

        rel_text = host.run_command("entity relationships", [APPLE_LEI, "--limit", "1"])
        assert rel_text.status == 0
        assert "Parent: Bloomberg L.P." in rel_text.text
        assert "Direct children: 1 of 2" in rel_text.text
        rel_json = host.run_command(
            "entity relationships", {"lei": APPLE_LEI, "limit": 1, "json": True}
        )
        assert rel_json.status == 0
        rel_payload = json.loads(rel_json.text)
        assert rel_payload["parent"]["lei"] == BLOOMBERG_PARENT_LEI
        assert rel_payload["truncated"] is True

        missing = host.run_command("entity detail", ["00000000000000000000"])
        assert missing.status == 1
        assert missing.text.startswith("✗")
        bad_lei = host.run_command("entity detail", ["NOTANLEI"])
        assert bad_lei.status == 1
        assert bad_lei.text.startswith("✗")
        bad_limit = host.run_command("entity search", {"query": "x", "limit": 99})
        assert bad_limit.status == 1
        assert bad_limit.text.startswith("✗")
        bad_country = host.run_command(
            "entity search", {"query": "x", "country": "USA"}
        )
        assert bad_country.status == 1
        assert bad_country.text.startswith("✗")


def test_cli_catches_unexpected_exceptions(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    cli = submodule("cli")
    services = FakeServices(profile_home=tmp_path, settings={})

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    with TestHost(module.plugin, services=services, plugin_id="entity-desk") as host:
        result = host.run_command("entity search", ["Apple"])
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text

    monkeypatch.setattr(
        cli,
        "status",
        lambda services: (_ for _ in ()).throw(RuntimeError("status boom")),
    )
    services2 = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services2, plugin_id="entity-desk") as host:
        result = host.run_command("entity status", {})
        assert result.status == 1
        assert result.text.startswith("✗")
        assert "RuntimeError" in result.text
