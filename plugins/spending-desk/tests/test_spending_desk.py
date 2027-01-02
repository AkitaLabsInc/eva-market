"""Spending Desk tests: manifest, status, search, by-agency, detail, HTTP and CLI (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import date

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from spending_desk_test_support import ROOT, load_package, submodule

CONTRACT_DETAIL_ID = "CONT_AWD_HT940216C0001_9700_-NONE-_-NONE-"
GRANT_DETAIL_ID = "ASST_NON_NY-2024-057_069"

SEARCH_RESPONSE = {
    "spending_level": "awards",
    "limit": 2,
    "results": [
        {
            "internal_id": 141484146,
            "Award ID": "HT940216C0001",
            "Recipient Name": "HUMANA GOVERNMENT BUSINESS INC",
            "Award Amount": 51274827023.03,
            "Awarding Agency": "Department of Defense",
            "Awarding Sub Agency": "Defense Health Agency",
            "Start Date": "2016-08-01",
            "End Date": "2025-12-31",
            "Description": "IGF::OT::IGF",
            "recipient_id": "1068e466-707d-6b6f-367f-0255fab79b8c-C",
            "award_id": None,
            "awarding_agency_id": 1173,
            "agency_slug": "department-of-defense",
            "generated_internal_id": CONTRACT_DETAIL_ID,
        },
        {
            "internal_id": 129022950,
            "Award ID": "DEAC0494AL85000",
            "Recipient Name": "LOCKHEED MARTIN CORP",
            "Award Amount": 48063737196.35,
            "Awarding Agency": "Department of Energy",
            "Awarding Sub Agency": "Department of Energy",
            "Start Date": "1993-10-15",
            "End Date": "2017-04-30",
            "Description": None,
            "recipient_id": "6e7a895c-aa57-8600-2a8a-4e237f6213f6-C",
            "award_id": None,
            "awarding_agency_id": 930,
            "agency_slug": "department-of-energy",
            "generated_internal_id": "CONT_AWD_DEAC0494AL85000_8900_-NONE-_-NONE-",
        },
    ],
    "page_metadata": {
        "page": 1,
        "hasNext": True,
        "last_record_unique_id": 129022950,
        "last_record_sort_value": "4806373719635",
    },
    "messages": [
        "For searches, time period start and end dates are currently limited to "
        "an earliest date of 2007-10-01.  For data going back to 2000-10-01, use "
        "either the Custom Award Download feature on the website or one of our "
        "download or bulk_download API endpoints as listed on "
        "https://api.usaspending.gov/docs/endpoints."
    ],
}

GRANT_SEARCH_RESPONSE = {
    "spending_level": "awards",
    "limit": 5,
    "results": [
        {
            "internal_id": 100816968,
            "Award ID": "NY-2024-057",
            "Recipient Name": "METROPOLITAN TRANSPORTATION AUTHORITY",
            "Award Amount": 2220089132.0,
            "Awarding Agency": "Department of Transportation",
            "Awarding Sub Agency": "Federal Transit Administration",
            "Start Date": "2024-09-09",
            "End Date": "2025-12-01",
            "Description": "APPLICATION PURPOSE: THIS AWARD WILL REIMBURSE THE MTA "
            "FOR NYCT VEHICLE NON-VEHICLE AND FACILITY PREVENTIVE MAINTENANCE.",
            "recipient_id": "2ce738ef-21fe-9457-767f-49e9fb2ecbd4-R",
            "award_id": None,
            "awarding_agency_id": 731,
            "agency_slug": "department-of-transportation",
            "generated_internal_id": GRANT_DETAIL_ID,
        },
        {
            "internal_id": 100816927,
            "Award ID": "NY-2024-015",
            "Recipient Name": "GATEWAY DEVELOPMENT COMMISSION",
            "Award Amount": 2200000000.0,
            "Awarding Agency": "Department of Transportation",
            "Awarding Sub Agency": "Federal Transit Administration",
            "Start Date": "2024-07-08",
            "End Date": "2041-03-11",
            "Description": "APPLICATION PURPOSE: THE PURPOSE IS TO CONSTRUCT THE "
            "HUDSON TUNNEL PROJECT (HTP).",
            "recipient_id": "80e6e360-211c-09f5-5d7e-67c495a15169-R",
            "award_id": None,
            "awarding_agency_id": 731,
            "agency_slug": "department-of-transportation",
            "generated_internal_id": "ASST_NON_NY-2024-015_069",
        },
    ],
    "page_metadata": {"page": 1, "hasNext": False},
    "messages": [
        "For searches, time period start and end dates are currently limited to "
        "an earliest date of 2007-10-01.  For data going back to 2000-10-01, use "
        "either the Custom Award Download feature on the website or one of our "
        "download or bulk_download API endpoints as listed on "
        "https://api.usaspending.gov/docs/endpoints."
    ],
}

CATEGORY_RESPONSE = {
    "category": "awarding_agency",
    "spending_level": "transactions",
    "limit": 5,
    "page_metadata": {
        "page": 1,
        "next": 2,
        "previous": None,
        "hasNext": True,
        "hasPrevious": False,
    },
    "results": [
        {
            "id": 1173,
            "code": "DOD",
            "name": "Department of Defense",
            "agency_slug": "department-of-defense",
            "amount": 90129528954.77,
            "total_outlays": None,
        },
        {
            "id": 561,
            "code": "VA",
            "name": "Department of Veterans Affairs",
            "agency_slug": "department-of-veterans-affairs",
            "amount": 20130361039.87,
            "total_outlays": None,
        },
        {
            "id": 930,
            "code": "DOE",
            "name": "Department of Energy",
            "agency_slug": "department-of-energy",
            "amount": 13408162848.15,
            "total_outlays": None,
        },
        {
            "id": 766,
            "code": "DHS",
            "name": "Department of Homeland Security",
            "agency_slug": "department-of-homeland-security",
            "amount": 10478317754.44,
            "total_outlays": None,
        },
        {
            "id": 614,
            "code": "GSA",
            "name": "General Services Administration",
            "agency_slug": "general-services-administration",
            "amount": 3876195480.56,
            "total_outlays": None,
        },
    ],
    "messages": [
        "For searches, time period start and end dates are currently limited to "
        "an earliest date of 2007-10-01.  For data going back to 2000-10-01, use "
        "either the Custom Award Download feature on the website or one of our "
        "download or bulk_download API endpoints as listed on "
        "https://api.usaspending.gov/docs/endpoints.",
        "'subawards' will be deprecated in the future. Set ‘spending_level’ to "
        "‘subawards’ instead. See documentation for more information.",
    ],
}

CATEGORY_GRANTS_RESPONSE = {
    "category": "awarding_agency",
    "spending_level": "transactions",
    "limit": 5,
    "page_metadata": {"page": 1, "hasNext": False},
    "results": [
        {
            "id": 1068,
            "code": "ED",
            "name": "Department of Education",
            "agency_slug": "department-of-education",
            "amount": 24723957507.19,
            "total_outlays": None,
        },
        {
            "id": 95,
            "code": "USDA",
            "name": "Department of Agriculture",
            "agency_slug": "department-of-agriculture",
            "amount": 13244745441.29,
            "total_outlays": None,
        },
        {
            "id": 1173,
            "code": "DOD",
            "name": "Department of Defense",
            "agency_slug": "department-of-defense",
            "amount": 5000000000.0,
            "total_outlays": None,
        },
    ],
    "messages": [],
}

DETAIL_CONTRACT = {
    "id": 141484146,
    "generated_unique_award_id": CONTRACT_DETAIL_ID,
    "piid": "HT940216C0001",
    "category": "contract",
    "type": "D",
    "type_description": "DEFINITIVE CONTRACT",
    "description": "IGF::OT::IGF",
    "total_obligation": 51274827023.03,
    "subaward_count": 0,
    "total_subaward_amount": 0,
    "date_signed": "2016-08-01",
    "period_of_performance": {
        "start_date": "2016-08-01",
        "end_date": "2025-12-31",
        "last_modified_date": "2026-09-29",
        "potential_end_date": "2025-12-31 00:00:00",
    },
    "place_of_performance": {
        "location_country_code": "USA",
        "country_name": "UNITED STATES",
        "city_name": "LOUISVILLE",
        "state_code": "KY",
        "state_name": "KENTUCKY",
        "zip5": "40201",
    },
    "awarding_agency": {
        "id": 1225,
        "has_agency_page": True,
        "toptier_agency": {
            "name": "Department of Defense",
            "code": "097",
            "abbreviation": "DOD",
            "slug": "department-of-defense",
        },
        "subtier_agency": {
            "name": "Defense Health Agency",
            "code": "97DH",
            "abbreviation": "DHA",
        },
        "office_agency_name": "DEFENSE HEALTH AGENCY",
    },
    "recipient": {
        "recipient_hash": "1234",
        "recipient_name": "HUMANA GOVERNMENT BUSINESS INC",
        "recipient_uei": "ZE6ZM6NKSV43",
        "recipient_unique_id": None,
    },
    "naics_hierarchy": {
        "toptier_code": {"code": "52", "description": "Finance and Insurance"},
        "midtier_code": {"code": "5241", "description": "Insurance Carriers"},
        "base_code": {
            "code": "524114",
            "description": "Direct Health and Medical Insurance Carriers",
        },
    },
    "psc_hierarchy": {
        "toptier_code": {"code": "Q", "description": "MEDICAL SERVICES"},
        "midtier_code": {"code": "Q2", "description": "GENERAL HEALTH CARE SERVICES"},
        "subtier_code": {},
        "base_code": {
            "code": "Q201",
            "description": "MEDICAL- MANAGED HEALTHCARE",
        },
    },
    "latest_transaction_contract_data": {
        "naics": "524114",
        "naics_description": "DIRECT HEALTH AND MEDICAL INSURANCE CARRIERS",
        "product_or_service_code": "Q201",
        "product_or_service_description": "MEDICAL- MANAGED HEALTHCARE",
    },
}

DETAIL_GRANT = {
    "id": 100816968,
    "generated_unique_award_id": GRANT_DETAIL_ID,
    "fain": "NY-2024-057",
    "uri": None,
    "piid": None,
    "category": "grant",
    "type": "03",
    "type_description": "FORMULA GRANT (A)",
    "description": "APPLICATION PURPOSE: THIS AWARD WILL REIMBURSE THE MTA "
    "FOR NYCT VEHICLE NON-VEHICLE AND FACILITY PREVENTIVE MAINTENANCE.",
    "total_obligation": 2220089132.0,
    "date_signed": "2024-09-09",
    "period_of_performance": {
        "start_date": "2024-09-09",
        "end_date": "2025-12-01",
        "last_modified_date": "2025-01-15",
    },
    "place_of_performance": {
        "country_name": "UNITED STATES",
        "city_name": "NEW YORK",
        "state_code": "NY",
        "state_name": "NEW YORK",
    },
    "awarding_agency": {
        "id": 731,
        "toptier_agency": {
            "name": "Department of Transportation",
            "code": "069",
            "abbreviation": "DOT",
            "slug": "department-of-transportation",
        },
        "subtier_agency": {
            "name": "Federal Transit Administration",
            "code": "6953",
            "abbreviation": "FTA",
        },
    },
    "recipient": {
        "recipient_name": "METROPOLITAN TRANSPORTATION AUTHORITY",
        "recipient_uei": "Q7Y3L6M9B2D1",
        "recipient_unique_id": None,
    },
    "naics_hierarchy": None,
    "psc_hierarchy": None,
    "cfda_info": [
        {
            "cfda_number": "20.507",
            "cfda_title": "Federal Transit Formula Grants",
            "cfda_popular_name": "Urbanized Area Formula Grants",
        }
    ],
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
        timeout=20,
        headers=None,
        body=None,
        api_name="USAspending API",
    ):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "timeout": timeout,
                "headers": dict(headers or {}),
                "body": body,
                "api_name": api_name,
            }
        )
        for matcher, payload in self.routes:
            matched = matcher(method, url, body) if callable(matcher) else matcher in url
            if not matched:
                continue
            if isinstance(payload, BaseException):
                raise payload
            if callable(payload):
                payload = payload(method, url, body)
            return payload
        raise AssertionError(f"unexpected request: {method} {url} body={body!r}")


def _award_router(method, url, body):
    codes = ((body or {}).get("filters") or {}).get("award_type_codes") or []
    if "02" in codes:
        return GRANT_SEARCH_RESPONSE
    return SEARCH_RESPONSE


def _category_router(method, url, body):
    codes = ((body or {}).get("filters") or {}).get("award_type_codes") or []
    if "02" in codes:
        return CATEGORY_GRANTS_RESPONSE
    return CATEGORY_RESPONSE


def _detail_router(method, url, body):
    return DETAIL_GRANT if "ASST_NON" in url else DETAIL_CONTRACT


def _spending_error(store, status: int, message: str, reason: str | None = None):
    if reason is None:
        reason = (
            "not_found"
            if status == 404
            else ("rate_limited" if status == 429 else "http_error")
        )
    return store.SpendingError(
        f"USAspending API request failed (HTTP {status}): {message}",
        reason=reason,
        status=status,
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
    assert names == [
        "spending_by_agency",
        "spending_detail",
        "spending_search",
        "spending_status",
    ]
    for tool in module.plugin.tools:
        assert tool.toolset == "spending-desk"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: spending-desk" in text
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
    assert "default: 20" in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name
        for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {
        "spending",
        "spending status",
        "spending search",
        "spending by-agency",
        "spending detail",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_lists_endpoints_limits_caveats_and_notes(tmp_path):
    store = submodule("store")
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "spending-desk"
    assert result["toolset"] == "spending-desk"
    assert result["keyless"] is True
    assert result["verified_on"] == "2027-01-02"
    assert result["source"].startswith("USAspending.gov API v2")
    assert result["endpoints"]["award_search"] == (
        "https://api.usaspending.gov/api/v2/search/spending_by_award/"
    )
    assert result["endpoints"]["agency_totals"] == (
        "https://api.usaspending.gov/api/v2/search/spending_by_category/"
        "awarding_agency/"
    )
    assert "generated_unique_award_id" in result["endpoints"]["award_detail"]
    assert result["endpoints"]["documentation"] == (
        "https://api.usaspending.gov/docs/intro-tutorial"
    )
    assert result["award_type_codes"] == {
        "contracts": ["A", "B", "C", "D"],
        "grants": ["02", "03", "04", "05"],
    }
    assert result["limits"] == {
        "default_limit": 10,
        "max_limit": 25,
        "default_agency_limit": 10,
        "max_agency_limit": 15,
        "api_max_limit": 100,
        "max_query_chars": 200,
        "default_window_days": 90,
        "earliest_start_date": "2007-10-01",
    }
    assert result["timeout_seconds"] == 20
    caveats = " ".join(result["caveats"])
    assert "obligations" in caveats and "outlays" in caveats
    assert "prime awards" in caveats and "Subawards" in caveats
    assert "FPDS" in caveats and "FAADS" in caveats and "lag" in caveats
    assert "political" in caveats
    notes = " ".join(result["notes"])
    assert "2027-01-02" in notes
    assert "HTTP 422" in notes
    assert "spending_by_category/awarding_agency/" in notes
    assert "reference/agency/?page=1" in notes and "404" in notes
    assert "2007-10-01" in notes


def test_timeout_setting_is_clamped(tmp_path):
    store = submodule("store")
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": 3})) == 5
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": 999})) == 60
    assert store.timeout_seconds(_services(tmp_path, settings={"request_timeout_seconds": "nope"})) == 20


# ── search ────────────────────────────────────────────────────────────────────


def test_search_builds_post_body_and_normalizes_results(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("search/spending_by_award/", SEARCH_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.search(
        _services(tmp_path),
        query="  lockheed  ",
        recipient="humana",
        agency="Department of Defense",
        award_type="contracts",
        state="ny",
        start_date="2025-01-01",
        end_date="2025-12-31",
        limit=2,
    )

    assert result["ok"] is True
    assert result["query"] == "lockheed"
    assert result["recipient"] == "humana"
    assert result["agency"] == "Department of Defense"
    assert result["award_type"] == "contracts"
    assert result["state"] == "NY"
    assert result["start_date"] == "2025-01-01"
    assert result["end_date"] == "2025-12-31"
    assert result["limit"] == 2
    assert result["count"] == 2
    assert result["has_next"] is True
    assert result["notes"] == []
    assert len(result["api_messages"]) == 1
    assert "2007-10-01" in result["api_messages"][0]
    assert result["attribution"].startswith("Federal spending data from USAspending.gov")
    assert result["fetched_at"].endswith("Z")

    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.usaspending.gov/api/v2/search/spending_by_award/"
    assert call["timeout"] == 20
    assert call["body"] == {
        "fields": [
            "Award ID",
            "Recipient Name",
            "Award Amount",
            "Awarding Agency",
            "Awarding Sub Agency",
            "Start Date",
            "End Date",
            "Description",
            "recipient_id",
            "award_id",
        ],
        "filters": {
            "award_type_codes": ["A", "B", "C", "D"],
            "time_period": [{"start_date": "2025-01-01", "end_date": "2025-12-31"}],
            "keywords": ["lockheed"],
            "recipient_search_text": ["humana"],
            "agencies": [
                {"type": "awarding", "tier": "toptier", "name": "Department of Defense"}
            ],
            "place_of_performance_locations": [{"country": "USA", "state": "NY"}],
        },
        "page": 1,
        "limit": 2,
        "sort": "Award Amount",
        "order": "desc",
    }

    first = result["results"][0]
    assert first == {
        "award_id": "HT940216C0001",
        "detail_id": CONTRACT_DETAIL_ID,
        "recipient": "HUMANA GOVERNMENT BUSINESS INC",
        "amount": 51274827023.03,
        "agency": "Department of Defense",
        "sub_agency": "Defense Health Agency",
        "description_short": "IGF::OT::IGF",
        "start_date": "2016-08-01",
        "end_date": "2025-12-31",
        "url": f"https://www.usaspending.gov/award/{CONTRACT_DETAIL_ID}",
    }
    second = result["results"][1]
    assert second["award_id"] == "DEAC0494AL85000"
    assert second["recipient"] == "LOCKHEED MARTIN CORP"
    assert second["description_short"] is None
    assert second["amount"] == 48063737196.35


def test_search_defaults_dates_to_last_90_days(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("search/spending_by_award/", SEARCH_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))

    result = store.search(_services(tmp_path), limit=1)

    assert result["start_date"] == "2026-10-05"
    assert result["end_date"] == "2027-01-02"
    assert result["limit"] == 1
    assert any("No query, recipient or agency filter" in note for note in result["notes"])
    assert any("highest-amount awards" in note for note in result["notes"])
    body = fake.calls[0]["body"]
    assert body["filters"] == {
        "award_type_codes": ["A", "B", "C", "D"],
        "time_period": [{"start_date": "2026-10-05", "end_date": "2027-01-02"}],
    }
    assert body["limit"] == 1


def test_search_grants_uses_grant_codes_and_state_filter(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("search/spending_by_award/", GRANT_SEARCH_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.search(
        _services(tmp_path),
        award_type="grants",
        state="NY",
        start_date="2025-10-01",
        end_date="2025-12-31",
        limit=5,
    )

    assert result["award_type"] == "grants"
    assert result["count"] == 2
    assert result["has_next"] is False
    body = fake.calls[0]["body"]
    assert body["filters"]["award_type_codes"] == ["02", "03", "04", "05"]
    assert body["filters"]["place_of_performance_locations"] == [
        {"country": "USA", "state": "NY"}
    ]
    assert "keywords" not in body["filters"]
    assert "recipient_search_text" not in body["filters"]
    assert "agencies" not in body["filters"]
    first = result["results"][0]
    assert first["award_id"] == "NY-2024-057"
    assert first["detail_id"] == GRANT_DETAIL_ID
    assert first["recipient"] == "METROPOLITAN TRANSPORTATION AUTHORITY"
    assert first["amount"] == 2220089132.0
    assert first["agency"] == "Department of Transportation"
    assert first["sub_agency"] == "Federal Transit Administration"
    assert first["description_short"].startswith("APPLICATION PURPOSE:")
    assert first["url"] == f"https://www.usaspending.gov/award/{GRANT_DETAIL_ID}"


def test_search_both_splits_requests_merges_and_trims(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("search/spending_by_award/", _award_router)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.search(
        _services(tmp_path),
        award_type="both",
        start_date="2025-01-01",
        end_date="2025-12-31",
        limit=3,
    )

    assert len(fake.calls) == 2
    codes = [
        call["body"]["filters"]["award_type_codes"] for call in fake.calls
    ]
    assert codes == [["A", "B", "C", "D"], ["02", "03", "04", "05"]]
    assert [call["body"]["limit"] for call in fake.calls] == [3, 3]
    assert result["award_type"] == "both"
    assert result["count"] == 3
    assert result["has_next"] is True
    assert [row["award_id"] for row in result["results"]] == [
        "HT940216C0001",
        "DEAC0494AL85000",
        "NY-2024-057",
    ]
    assert any("award_type=both" in note for note in result["notes"])
    assert any("merged by amount descending" in note for note in result["notes"])


def test_search_empty_results_returns_count_zero_with_note(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            (
                "search/spending_by_award/",
                {
                    "spending_level": "awards",
                    "limit": 5,
                    "results": [],
                    "page_metadata": {"page": 1, "hasNext": False},
                    "messages": [],
                },
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.search(
        _services(tmp_path),
        query="zzzznotarealrecipientxyz",
        start_date="2026-10-01",
        end_date="2026-12-31",
    )

    assert result["count"] == 0
    assert result["results"] == []
    assert result["has_next"] is False
    assert any("returned zero results" in note for note in result["notes"])
    assert not any("No query, recipient or agency filter" in note for note in result["notes"])


def test_search_validation_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher([])
    monkeypatch.setattr(store, "fetch_json", fake)

    cases = [
        ({"query": "x" * 201}, "invalid_query"),
        ({"recipient": "x" * 201}, "invalid_recipient"),
        ({"agency": "x" * 201}, "invalid_agency"),
        ({"award_type": "loans"}, "invalid_award_type"),
        ({"state": "XX"}, "invalid_state"),
        ({"state": "California"}, "invalid_state"),
        ({"state": "N"}, "invalid_state"),
        ({"start_date": "01/01/2026"}, "invalid_date"),
        ({"start_date": "2027-02-30"}, "invalid_date"),
        ({"start_date": "2007-09-30"}, "invalid_date_range"),
        ({"start_date": "2025-02-01", "end_date": "2025-01-01"}, "invalid_date_range"),
        ({"end_date": "2006-12-31"}, "invalid_date_range"),
        ({"limit": 0}, "invalid_limit"),
        ({"limit": 26}, "invalid_limit"),
        ({"limit": -1}, "invalid_limit"),
    ]
    for kwargs, reason in cases:
        with pytest.raises(store.SpendingError) as info:
            store.search(services, **kwargs)
        assert info.value.reason == reason, kwargs

    result = tools.handle_search(services, tools.SearchParams(state="XX"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_state"
    result = tools.handle_search(services, tools.SearchParams(start_date="2007-09-30"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_date_range"
    assert fake.calls == []


def test_search_malformed_response_is_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([("search/spending_by_award/", {"results": "nope"})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_search(
        _services(tmp_path), tools.SearchParams(query="lockheed")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"


def test_search_upstream_error_surfaces_status(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher(
        [("search/spending_by_award/", _spending_error(store, 429, "Too Many Requests"))]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_search(
        _services(tmp_path), tools.SearchParams(query="lockheed")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"
    assert result.details["status"] == 429
    assert "429" in result.message


# ── by agency ─────────────────────────────────────────────────────────────────


def test_by_agency_request_and_normalization(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("spending_by_category/awarding_agency/", CATEGORY_RESPONSE)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.by_agency(
        _services(tmp_path),
        start_date="2025-10-01",
        end_date="2025-12-31",
        limit=5,
    )

    assert result["ok"] is True
    assert result["award_type"] == "contracts"
    assert result["start_date"] == "2025-10-01"
    assert result["end_date"] == "2025-12-31"
    assert result["limit"] == 5
    assert result["count"] == 5
    assert result["has_next"] is True
    assert result["spending_level"] == "transactions"
    assert result["notes"] == []
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == (
        "https://api.usaspending.gov/api/v2/search/spending_by_category/"
        "awarding_agency/"
    )
    assert call["body"] == {
        "filters": {
            "award_type_codes": ["A", "B", "C", "D"],
            "time_period": [{"start_date": "2025-10-01", "end_date": "2025-12-31"}],
        },
        "page": 1,
        "limit": 5,
    }
    first = result["results"][0]
    assert first == {
        "agency": "Department of Defense",
        "code": "DOD",
        "amount": 90129528954.77,
    }
    assert "count" not in first
    assert result["results"][1]["agency"] == "Department of Veterans Affairs"
    assert any("subawards" in message for message in result["api_messages"])


def test_by_agency_both_merges_and_sums(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("spending_by_category/awarding_agency/", _category_router)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.by_agency(
        _services(tmp_path),
        award_type="both",
        start_date="2025-01-01",
        end_date="2025-12-31",
        limit=3,
    )

    assert len(fake.calls) == 2
    assert [c["body"]["filters"]["award_type_codes"] for c in fake.calls] == [
        ["A", "B", "C", "D"],
        ["02", "03", "04", "05"],
    ]
    assert [c["body"]["limit"] for c in fake.calls] == [100, 100]
    assert result["count"] == 3
    assert result["has_next"] is True
    assert [row["agency"] for row in result["results"]] == [
        "Department of Defense",
        "Department of Education",
        "Department of Veterans Affairs",
    ]
    assert result["results"][0]["amount"] == 95129528954.77
    assert result["results"][1]["amount"] == 24723957507.19
    assert any("summed per agency" in note for note in result["notes"])
    assert any("trimmed to the top 3" in note for note in result["notes"])


def test_by_agency_empty_trim_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher(
        [
            (
                "spending_by_category/awarding_agency/",
                {
                    "category": "awarding_agency",
                    "spending_level": "transactions",
                    "limit": 10,
                    "page_metadata": {"page": 1, "hasNext": False},
                    "results": [],
                    "messages": [],
                },
            )
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    empty = store.by_agency(services, start_date="2025-10-01", end_date="2025-12-31")
    assert empty["count"] == 0
    assert empty["results"] == []
    assert any("returned zero results" in note for note in empty["notes"])

    for limit in (0, 16, -1):
        with pytest.raises(store.SpendingError) as info:
            store.by_agency(services, limit=limit)
        assert info.value.reason == "invalid_limit"
    result = tools.handle_by_agency(services, tools.ByAgencyParams(limit=16))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_limit"

    trimmed_fake = FakeFetcher(
        [("spending_by_category/awarding_agency/", CATEGORY_RESPONSE)]
    )
    monkeypatch.setattr(store, "fetch_json", trimmed_fake)
    trimmed = store.by_agency(
        services,
        start_date="2025-10-01",
        end_date="2025-12-31",
        limit=3,
    )
    assert trimmed["count"] == 3
    assert trimmed["has_next"] is True
    assert [row["code"] for row in trimmed["results"]] == ["DOD", "VA", "DOE"]
    assert any("trimmed to the top 3" in note for note in trimmed["notes"])


# ── detail ────────────────────────────────────────────────────────────────────


def test_detail_generated_id_direct_contract(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("api/v2/awards/", DETAIL_CONTRACT)])
    monkeypatch.setattr(store, "fetch_json", fake)

    result = store.detail(_services(tmp_path), CONTRACT_DETAIL_ID)

    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == (
        f"https://api.usaspending.gov/api/v2/awards/{CONTRACT_DETAIL_ID}/"
    )
    assert call["body"] is None
    assert result["award_id"] == "HT940216C0001"
    assert result["detail_id"] == CONTRACT_DETAIL_ID
    assert result["category"] == "contract"
    assert result["recipient"] == "HUMANA GOVERNMENT BUSINESS INC"
    assert result["recipient_uei"] == "ZE6ZM6NKSV43"
    assert result["amount"] == 51274827023.03
    assert result["agency"] == "Department of Defense"
    assert result["sub_agency"] == "Defense Health Agency"
    assert result["description"] == "IGF::OT::IGF"
    assert result["dates"] == {
        "start_date": "2016-08-01",
        "end_date": "2025-12-31",
        "last_modified_date": "2026-09-29",
    }
    assert result["place"] == {
        "city": "LOUISVILLE",
        "state": "KENTUCKY",
        "state_code": "KY",
        "country": "UNITED STATES",
    }
    assert result["naics"] == {
        "code": "524114",
        "description": "Direct Health and Medical Insurance Carriers",
    }
    assert result["psc"] == {
        "code": "Q201",
        "description": "MEDICAL- MANAGED HEALTHCARE",
    }
    assert result["cfda"] is None
    assert result["resolved_via"] == "direct"
    assert result["url"] == f"https://www.usaspending.gov/award/{CONTRACT_DETAIL_ID}"
    assert result["attribution"].startswith("Federal spending data from USAspending.gov")
    assert result["fetched_at"].endswith("Z")


def test_detail_plain_award_id_resolves_via_search_then_get(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("api/v2/awards/", DETAIL_CONTRACT),
            ("search/spending_by_award/", SEARCH_RESPONSE),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))

    result = store.detail(_services(tmp_path), "HT940216C0001")

    assert len(fake.calls) == 2
    lookup, detail_call = fake.calls
    assert lookup["method"] == "POST"
    assert lookup["url"] == "https://api.usaspending.gov/api/v2/search/spending_by_award/"
    assert lookup["body"] == {
        "fields": ["Award ID", "generated_internal_id"],
        "filters": {
            "award_type_codes": ["A", "B", "C", "D"],
            "time_period": [{"start_date": "2007-10-01", "end_date": "2027-01-02"}],
            "award_ids": ["HT940216C0001"],
        },
        "page": 1,
        "limit": 2,
    }
    assert detail_call["method"] == "GET"
    assert detail_call["url"] == (
        f"https://api.usaspending.gov/api/v2/awards/{CONTRACT_DETAIL_ID}/"
    )
    assert result["award_id"] == "HT940216C0001"
    assert result["resolved_via"] == "award_ids_search"


def test_detail_plain_grant_resolves_after_empty_contract_search(tmp_path, monkeypatch):
    store = submodule("store")

    def lookup_router(method, url, body):
        codes = ((body or {}).get("filters") or {}).get("award_type_codes") or []
        if "02" in codes:
            return {
                "spending_level": "awards",
                "limit": 2,
                "results": [
                    {
                        "Award ID": "NY-2024-057",
                        "generated_internal_id": GRANT_DETAIL_ID,
                    }
                ],
                "page_metadata": {"page": 1, "hasNext": False},
                "messages": [],
            }
        return {
            "spending_level": "awards",
            "limit": 2,
            "results": [],
            "page_metadata": {"page": 1, "hasNext": False},
            "messages": [],
        }

    fake = FakeFetcher(
        [("api/v2/awards/", DETAIL_GRANT), ("search/spending_by_award/", lookup_router)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))

    result = store.detail(_services(tmp_path), "NY-2024-057")

    assert len(fake.calls) == 3
    assert [call["body"]["filters"]["award_type_codes"] for call in fake.calls[:2]] == [
        ["A", "B", "C", "D"],
        ["02", "03", "04", "05"],
    ]
    detail_call = fake.calls[2]
    assert detail_call["method"] == "GET"
    assert detail_call["url"] == (
        f"https://api.usaspending.gov/api/v2/awards/{GRANT_DETAIL_ID}/"
    )
    assert result["award_id"] == "NY-2024-057"
    assert result["detail_id"] == GRANT_DETAIL_ID
    assert result["category"] == "grant"
    assert result["recipient"] == "METROPOLITAN TRANSPORTATION AUTHORITY"
    assert result["amount"] == 2220089132.0
    assert result["agency"] == "Department of Transportation"
    assert result["sub_agency"] == "Federal Transit Administration"
    assert result["dates"] == {
        "start_date": "2024-09-09",
        "end_date": "2025-12-01",
        "last_modified_date": "2025-01-15",
    }
    assert result["place"] == {
        "city": "NEW YORK",
        "state": "NEW YORK",
        "state_code": "NY",
        "country": "UNITED STATES",
    }
    assert result["naics"] is None
    assert result["psc"] is None
    assert result["cfda"] == {
        "number": "20.507",
        "title": "Federal Transit Formula Grants",
    }
    assert result["resolved_via"] == "award_ids_search"


def test_detail_plain_award_id_lowercase_retries_uppercased(tmp_path, monkeypatch):
    store = submodule("store")

    def lookup_router(method, url, body):
        wanted = ((body or {}).get("filters") or {}).get("award_ids") or []
        if wanted == ["HT940216C0001"]:
            return {
                "spending_level": "awards",
                "limit": 2,
                "results": [
                    {
                        "Award ID": "HT940216C0001",
                        "generated_internal_id": CONTRACT_DETAIL_ID,
                    }
                ],
                "page_metadata": {"page": 1, "hasNext": False},
                "messages": [],
            }
        return {
            "spending_level": "awards",
            "limit": 2,
            "results": [],
            "page_metadata": {"page": 1, "hasNext": False},
            "messages": [],
        }

    fake = FakeFetcher(
        [("api/v2/awards/", DETAIL_CONTRACT), ("search/spending_by_award/", lookup_router)]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))

    result = store.detail(_services(tmp_path), "ht940216c0001")

    assert result["award_id"] == "HT940216C0001"
    assert result["resolved_via"] == "award_ids_search"
    searched = [c["body"]["filters"]["award_ids"] for c in fake.calls[:-1]]
    assert searched == [["ht940216c0001"], ["ht940216c0001"], ["HT940216C0001"]]
    assert fake.calls[-1]["method"] == "GET"


def test_detail_not_found_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    fake = FakeFetcher(
        [
            (
                "api/v2/awards/",
                _spending_error(
                    store,
                    404,
                    "No Award found with: {'generated_unique_award_id_legacy': 'CONT_AWD_NOPE_9700_-NONE-_-NONE-'}",
                ),
            ),
            (
                "search/spending_by_award/",
                {
                    "spending_level": "awards",
                    "limit": 2,
                    "results": [],
                    "page_metadata": {"page": 1, "hasNext": False},
                    "messages": [],
                },
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)

    missing = tools.handle_detail(
        services, tools.DetailParams(award_id="CONT_AWD_NOPE_9700_-NONE-_-NONE-")
    )
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "not_found"
    assert missing.details["status"] == 404
    assert "No Award found" in missing.message

    plain_missing = tools.handle_detail(
        services, tools.DetailParams(award_id="NOPE123")
    )
    assert isinstance(plain_missing, ToolError)
    assert plain_missing.details["reason"] == "not_found"
    assert "No award found matching Award ID 'NOPE123'" in plain_missing.message

    for bad_id in ("", "  ", "a b", "../x", "x" * 200, "-leading"):
        result = tools.handle_detail(
            services, tools.DetailParams(award_id=bad_id)
        )
        assert isinstance(result, ToolError), bad_id
        assert result.details["reason"] == "invalid_award_id", bad_id


def test_detail_malformed_record_is_tool_error(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([("api/v2/awards/", {"results": []})])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = tools.handle_detail(
        _services(tmp_path), tools.DetailParams(award_id=CONTRACT_DETAIL_ID)
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "invalid_response"


# ── HTTP layer ────────────────────────────────────────────────────────────────


def test_fetch_json_refuses_non_https():
    store = submodule("store")
    with pytest.raises(store.SpendingError) as info:
        store.fetch_json("GET", "http://api.usaspending.gov/api/v2/search/spending_by_award/")
    assert info.value.reason == "invalid_url"


def test_fetch_json_post_sets_headers_and_body(monkeypatch):
    store = submodule("store")
    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["method"] = request.get_method()
        seen["ua"] = request.get_header("User-agent")
        seen["accept"] = request.get_header("Accept")
        seen["content_type"] = request.get_header("Content-type")
        seen["body"] = json.loads(request.data.decode("utf-8"))
        seen["timeout"] = timeout
        return _FakeUrlResponse(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    payload = {"fields": ["Award ID"], "filters": {}}
    assert store.fetch_json(
        "POST",
        "https://api.usaspending.gov/api/v2/search/spending_by_award/",
        timeout=12,
        body=payload,
    ) == {"ok": True}
    assert seen["url"] == (
        "https://api.usaspending.gov/api/v2/search/spending_by_award/"
    )
    assert seen["method"] == "POST"
    assert seen["ua"].startswith("Eva Spending Desk/0.1")
    assert "eva-market" in seen["ua"]
    assert seen["accept"] == "application/json"
    assert seen["content_type"] == "application/json"
    assert seen["body"] == payload
    assert seen["timeout"] == 12


def test_fetch_json_error_mapping_and_headers(monkeypatch):
    store = submodule("store")

    def fake_404(request, timeout=0):
        body = json.dumps({"detail": "No Award found with: {'generated_unique_award_id_legacy': 'X'}"}).encode()
        raise urllib.error.HTTPError(
            request.full_url, 404, "Not Found", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_404)
    with pytest.raises(store.SpendingError) as info:
        store.fetch_json(
            "GET",
            "https://api.usaspending.gov/api/v2/awards/CONT_AWD_X/",
            timeout=12,
            api_name="USAspending award detail",
        )
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert "No Award found with" in str(info.value)
    assert str(info.value).startswith(
        "USAspending award detail request failed (HTTP 404)"
    )
    assert isinstance(info.value.payload, dict)

    def fake_422(request, timeout=0):
        body = json.dumps(
            {
                "message": "'award_type_codes' must only contain types from one group.",
                "award_type_groups": {"contracts": {"A": "BPA Call"}},
            }
        ).encode()
        raise urllib.error.HTTPError(
            request.full_url, 422, "Unprocessable", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_422)
    with pytest.raises(store.SpendingError) as info:
        store.fetch_json("POST", "https://api.usaspending.gov/api/v2/search/spending_by_award/", body={})
    assert info.value.reason == "http_error"
    assert info.value.status == 422
    assert "must only contain types from one group" in str(info.value)

    def fake_429(request, timeout=0):
        body = json.dumps({"detail": "Request was throttled."}).encode()
        raise urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_429)
    with pytest.raises(store.SpendingError) as info:
        store.fetch_json("GET", "https://api.usaspending.gov/api/v2/awards/X/")
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429

    def fake_500(request, timeout=0):
        body = b"<html><head><title>Server Error</title></head><body>x</body></html>"
        raise urllib.error.HTTPError(
            request.full_url, 500, "Server Error", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_500)
    with pytest.raises(store.SpendingError) as info:
        store.fetch_json("GET", "https://api.usaspending.gov/api/v2/awards/X/")
    assert info.value.reason == "http_error"
    assert info.value.status == 500
    assert "Server Error" in str(info.value)


def test_fetch_json_network_invalid_json_too_large_and_success(monkeypatch):
    store = submodule("store")

    def dns_fail(request, timeout=0):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(urllib.request, "urlopen", dns_fail)
    with pytest.raises(store.SpendingError) as info:
        store.fetch_json("GET", "https://api.usaspending.gov/api/v2/awards/X/")
    assert info.value.reason == "network_error"
    assert "name resolution failed" in str(info.value)

    def timeout_fail(request, timeout=0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", timeout_fail)
    with pytest.raises(store.SpendingError) as info:
        store.fetch_json("GET", "https://api.usaspending.gov/api/v2/awards/X/")
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b"not-json"),
    )
    with pytest.raises(store.SpendingError) as info:
        store.fetch_json("GET", "https://api.usaspending.gov/api/v2/awards/X/")
    assert info.value.reason == "invalid_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=0: _FakeUrlResponse(b'{"results": []}'),
    )
    with pytest.raises(store.SpendingError) as info:
        store.fetch_json("GET", "https://api.usaspending.gov/api/v2/awards/X/")
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 4 * 1024 * 1024)
    captured = {}

    def ok_urlopen(request, timeout=0):
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeUrlResponse(b'{"results": []}')

    monkeypatch.setattr(urllib.request, "urlopen", ok_urlopen)
    assert store.fetch_json(
        "GET",
        "https://api.usaspending.gov/api/v2/awards/X/",
        timeout=9,
    ) == {"results": []}
    assert captured["timeout"] == 9
    assert captured["method"] == "GET"


# ── tools / CLI through TestHost ──────────────────────────────────────────────


def _route_set(store):
    return [
        (
            "api/v2/awards/CONT_AWD_NOPE",
            _spending_error(
                store,
                404,
                "No Award found with: {'generated_unique_award_id_legacy': "
                "'CONT_AWD_NOPE_9700_-NONE-_-NONE-'}",
            ),
        ),
        ("api/v2/awards/", _detail_router),
        ("spending_by_category/awarding_agency/", _category_router),
        ("search/spending_by_award/", _award_router),
    ]


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_route_set(store)))
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="spending-desk") as host:
        status = host.call_tool("spending_status", {})
        assert status["keyless"] is True
        assert status["limits"]["max_limit"] == 25

        search = host.call_tool(
            "spending_search", {"query": "lockheed", "limit": 2}
        )
        assert search["count"] == 2
        assert search["results"][0]["award_id"] == "HT940216C0001"

        agency = host.call_tool("spending_by_agency", {"limit": 3})
        assert agency["count"] == 3
        assert agency["results"][0]["code"] == "DOD"

        detail = host.call_tool(
            "spending_detail", {"award_id": "HT940216C0001"}
        )
        assert detail["award_id"] == "HT940216C0001"
        assert detail["naics"]["code"] == "524114"

        grant = host.call_tool(
            "spending_detail", {"award_id": "NY-2024-057"}
        )
        assert grant["category"] == "grant"
        assert grant["cfda"]["number"] == "20.507"

        with pytest.raises(ArgumentError):
            host.call_tool("spending_search", {"award_type": "loans"})
        with pytest.raises(ArgumentError):
            host.call_tool("spending_search", {"limit": "three"})
        with pytest.raises(ArgumentError):
            host.call_tool("spending_detail", {})

        bad_state = host.call_tool("spending_search", {"state": "XX"})
        assert isinstance(bad_state, ToolError)
        assert bad_state.details["reason"] == "invalid_state"

        bad_date = host.call_tool(
            "spending_by_agency", {"start_date": "2007-09-30"}
        )
        assert isinstance(bad_date, ToolError)
        assert bad_date.details["reason"] == "invalid_date_range"

        missing = host.call_tool(
            "spending_detail", {"award_id": "CONT_AWD_NOPE_9700_-NONE-_-NONE-"}
        )
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "not_found"
        assert missing.details["status"] == 404


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher(_route_set(store)))
    monkeypatch.setattr(store, "_utc_today", lambda: date(2027, 1, 2))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="spending-desk") as host:
        root = host.run_command("spending", {})
        assert root.status == 0 and "Usage:" in root.text

        status_json = host.run_command("spending status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["verified_on"] == "2027-01-02"
        status_text = host.run_command("spending status", {})
        assert "Spending desk" in status_text.text
        assert "obligations" in status_text.text

        search_json = host.run_command(
            "spending search",
            {"query": "lockheed", "limit": 2, "json": True},
        )
        assert search_json.status == 0
        assert json.loads(search_json.text)["count"] == 2
        search_text = host.run_command(
            "spending search", {"query": "lockheed", "limit": 2}
        )
        assert "Spending search" in search_text.text
        assert "HT940216C0001" in search_text.text
        assert "HUMANA GOVERNMENT BUSINESS INC" in search_text.text
        assert "https://www.usaspending.gov/award/" in search_text.text

        search_grants_text = host.run_command(
            "spending search",
            {
                "query": "lockheed",
                "award_type": "grants",
                "state": "NY",
                "start_date": "2026-10-01",
                "end_date": "2026-12-31",
            },
        )
        assert "Spending search [grants]" in search_grants_text.text
        assert "NY-2024-057" in search_grants_text.text

        agency_json = host.run_command(
            "spending by-agency", {"limit": 3, "json": True}
        )
        assert agency_json.status == 0
        assert json.loads(agency_json.text)["count"] == 3
        agency_text = host.run_command("spending by-agency", {"limit": 3})
        assert "Spending by agency" in agency_text.text
        assert "Department of Defense" in agency_text.text
        agency_both = host.run_command(
            "spending by-agency", {"award_type": "both", "limit": 3}
        )
        assert "Spending by agency [both]" in agency_both.text
        assert "Department of Education" in agency_both.text

        detail_json = host.run_command(
            "spending detail", {"award_id": "HT940216C0001", "json": True}
        )
        assert detail_json.status == 0
        assert json.loads(detail_json.text)["naics"]["code"] == "524114"
        detail_text = host.run_command(
            "spending detail", {"award_id": CONTRACT_DETAIL_ID}
        )
        assert "Award HT940216C0001" in detail_text.text
        assert "Defense Health Agency" in detail_text.text
        assert "obligations, not outlays" in detail_text.text

        failed_id = host.run_command("spending detail", {"award_id": "bad id"})
        assert failed_id.status == 1 and failed_id.text.startswith("✗")
        failed_state = host.run_command("spending search", {"state": "XX"})
        assert failed_state.status == 1 and failed_state.text.startswith("✗")
        failed_limit = host.run_command("spending by-agency", {"limit": 99})
        assert failed_limit.status == 1 and failed_limit.text.startswith("✗")
