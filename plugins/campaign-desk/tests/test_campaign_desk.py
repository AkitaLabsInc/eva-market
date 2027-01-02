"""Campaign Desk: manifest, OpenFEC normalization, errors, CLI and redaction (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from campaign_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()
ENV_NAMES = ("OPENFEC_API_KEY", "FEC_API_KEY", "OPENSFEC_API_KEY")

CANDIDATES_PAYLOAD = {
    "api_version": "1.0",
    "pagination": {"count": 4, "is_count_exact": True, "page": 1, "pages": 2, "per_page": 2},
    "results": [
        {
            "candidate_id": "P80000722",
            "name": "BIDEN, JOSEPH R JR",
            "office": "P",
            "office_full": "President",
            "party": "DEM",
            "party_full": "DEMOCRATIC PARTY",
            "state": "US",
            "district": "00",
            "cycles": [1988, 2008, 2020, 2024, 2026],
            "election_years": [1988, 2008, 2020, 2024],
            "active_through": 2024,
            "has_raised_funds": True,
            "last_file_date": "2023-09-05",
            "load_date": "2025-03-18T15:34:07",
            "candidate_inactive": False,
        },
        {
            "candidate_id": "H0NY12345",
            "name": "SMITH, JANE",
            "office": "H",
            "state": "NY",
            "cycles": [2026],
        },
        {"name": "NO CANDIDATE ID"},
        "junk",
    ],
}

CANDIDATE_COMMITTEES_PAYLOAD = {
    "api_version": "1.0",
    "pagination": {"count": 2, "is_count_exact": True, "page": 1, "pages": 1, "per_page": 20},
    "results": [
        {
            "committee_id": "C00213652",
            "name": "BIDEN FOR PRESIDENT",
            "committee_type": "P",
            "committee_type_full": "Presidential",
            "designation": "P",
            "designation_full": "Principal campaign committee",
            "candidate_ids": ["P80000722"],
            "cycles": [1988, 1990],
            "party": None,
            "state": "DE",
            "treasurer_name": "EDWARD E KAUFMAN",
        },
        {
            "committee_id": "C00431916",
            "name": "BIDEN FOR PRESIDENT",
            "committee_type": "P",
            "committee_type_full": "Presidential",
            "designation": "P",
            "designation_full": "Principal campaign committee",
            "candidate_ids": ["P80000722"],
            "cycles": [2008, 2010, 2012],
            "state": "DE",
        },
        {"name": "NO COMMITTEE ID"},
    ],
}

COMMITTEE_DETAIL_PAYLOAD = {
    "api_version": "1.0",
    "pagination": {"count": 1, "is_count_exact": True, "page": 1, "pages": 1, "per_page": 20},
    "results": [
        {
            "committee_id": "C00703975",
            "name": "HARRIS FOR PRESIDENT",
            "committee_type": "P",
            "committee_type_full": "Presidential",
            "designation": "P",
            "designation_full": "Principal campaign committee",
            "candidate_ids": ["P00009423", "P80000722"],
            "cycles": [2020, 2022, 2024, 2026, 2028],
            "party": None,
            "state": "PA",
            "treasurer_name": "SPENCER, KEANA",
            "affiliated_committee_name": "HARRIS VICTORY FUND",
            "filing_frequency": "Q",
            "email": "FEC@EXAMPLE.COM",
        }
    ],
}

TOTALS_PAYLOAD = {
    "api_version": "1.0",
    "pagination": {"count": 1, "is_count_exact": True, "page": 1, "pages": 1, "per_page": 20},
    "results": [
        {
            "cycle": 2024,
            "receipts": 1175189365.41,
            "disbursements": 1175214805.8,
            "last_cash_on_hand_end_period": 1762056.63,
            "cash_on_hand_end_period": None,
            "individual_contributions": 613557356.86,
            "coverage_start_date": "2023-01-01T00:00:00",
            "coverage_end_date": "2024-12-31T00:00:00",
            "committee_id": "C00703975",
            "committee_name": "HARRIS FOR PRESIDENT",
        }
    ],
}

SCHEDULE_A_PAYLOAD = {
    "api_version": "1.0",
    "pagination": {
        "count": 11237988,
        "is_count_exact": False,
        "page": 1,
        "pages": 11237988,
        "per_page": 1,
        "last_indexes": {"last_contribution_receipt_date": "2024-12-31", "last_index": "4051220251193566101"},
    },
    "results": [
        {
            "contributor_name": "AMALGAMATED BANK",
            "contributor_first_name": None,
            "contributor_last_name": None,
            "contributor_employer": None,
            "contributor_occupation": None,
            "contribution_receipt_amount": 3506.2,
            "contribution_receipt_date": "2024-12-31",
            "contributor_city": "NEW YORK",
            "contributor_state": "NY",
            "receipt_type": None,
            "receipt_type_desc": None,
            "receipt_type_full": None,
            "is_individual": False,
            "entity_type": "ORG",
            "amendment_indicator": "N",
            "sub_id": "4051220251193566101",
            "committee": {"committee_id": "C00703975"},
        },
        {
            "contributor_name": None,
            "contributor_first_name": "JANE",
            "contributor_last_name": "DOE",
            "contributor_employer": "ACME CORP",
            "contributor_occupation": "ENGINEER",
            "contribution_receipt_amount": "100.00",
            "contribution_receipt_date": "2024-10-01",
            "contributor_city": "ALBANY",
            "contributor_state": "NY",
            "receipt_type": "15",
            "receipt_type_desc": "CONTRIBUTION",
            "is_individual": True,
            "entity_type": "IND",
            "amendment_indicator": "A",
            "sub_id": "123",
        },
        "junk",
    ],
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _services(tmp_path, *, secrets=None, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings, secrets=secrets).to_services()


def _fetcher(routes):
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


def _q(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")


class _FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        else:
            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(url, code, body=b"", headers=None):
    return urllib.error.HTTPError(url, code, "error", headers or {}, io.BytesIO(body))


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "campaign_candidates",
        "campaign_committee",
        "campaign_contributions",
        "campaign_status",
    ]
    assert all(tool.toolset == "campaign-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: campaign-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  openfec_api_key:" in text
    assert "  allow_demo_key:" in text
    assert "  request_timeout_seconds:" in text
    assert "name: OPENFEC_API_KEY" in text
    assert "name: FEC_API_KEY" in text
    assert "api.open.fec.gov" in text
    assert "40 calls per hour" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "campaign",
        "campaign candidates",
        "campaign committees",
        "campaign contributions",
        "campaign status",
    ]


def test_status_no_network_and_key_resolution(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path, request_timeout_seconds=9)

    def fetch(url, headers):
        raise AssertionError("status must not fetch")

    store = store_mod.CampaignStore(services, fetcher=fetch, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True
    assert status["plugin"] == "campaign-desk"
    assert status["version"] == "0.1.0"
    assert status["checked_at"] == "2027-01-02T16:00:00Z"
    assert "OpenFEC" in status["source"]
    assert status["verified"] is True
    assert status["verified_at"] == "2027-01-02"
    assert status["endpoint"] == "https://api.open.fec.gov/v1/"
    for key in ("candidates", "candidate", "candidate_committees", "committee", "committee_totals", "schedule_a"):
        assert key in status["endpoints"]
    auth = status["auth"]
    assert auth["configured"] is False
    assert auth["source"] == "demo"
    assert auth["demo_fallback"] is True
    assert auth["demo_key_in_use"] is True
    assert auth["allow_demo_key"] is True
    assert auth["setting"] == "openfec_api_key"
    assert auth["env_names"] == list(ENV_NAMES)
    assert "40 calls per hour" in status["rate_limit"]["demo_key"]
    assert "rate_limited" in status["rate_limit"]["behavior"]
    limits = status["limits"]
    assert limits["candidate_limit"] == {"default": 10, "max": 20}
    assert limits["committee_limit"] == {"default": 20, "max": 50}
    assert limits["contribution_limit"] == {"default": 10, "max": 25}
    assert limits["cycle"]["default_contributions"] == 2026
    assert limits["offices"]["president"] == "P"
    assert status["timeout_seconds"] == 9.0
    assert status["settings_errors"] == []
    assert "/v1/candidates/" in status["verification"]
    assert "429" in status["verification"]
    assert "OVER_RATE_LIMIT" in status["verification"]
    assert status["unverified"]
    caveats = " ".join(status["caveats"]).lower()
    assert "amended" in caveats
    assert "self-reported" in caveats
    assert "itemized receipts" in caveats
    assert "voting advice" in caveats
    assert "429" in caveats
    assert "No network" in status["notes"][0]

    # Personal key in settings: never echoed back.
    secret = "settings-secret-key-12345"
    keyed = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key=secret), fetcher=fetch, clock=lambda: NOW
    ).status()
    assert keyed["auth"]["configured"] is True
    assert keyed["auth"]["source"] == "settings"
    assert keyed["auth"]["demo_fallback"] is False
    assert keyed["auth"]["demo_key_in_use"] is False
    assert keyed["settings"]["openfec_api_key"] == "configured"
    assert secret not in json.dumps(keyed)

    # allow_demo_key=false without a key: missing_api_key, no DEMO_KEY use.
    services_no_demo = _services(tmp_path, allow_demo_key=False)
    no_demo = store_mod.CampaignStore(services_no_demo, fetcher=fetch, clock=lambda: NOW)
    assert no_demo.status()["auth"]["source"] is None
    assert no_demo.status()["auth"]["demo_key_in_use"] is False
    with pytest.raises(store_mod.CampaignError) as info:
        no_demo.candidates("Biden")
    assert info.value.reason == "missing_api_key"
    err = tools_mod.candidates(services_no_demo, tools_mod.CandidatesParams(query="Biden"))
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "missing_api_key"
    assert "allow_demo_key" in str(err.message)

    # Profile secret store (FEC_API_KEY alias).
    env_secret = "secrets-store-key-98765"
    secret_services = _services(tmp_path, secrets={"FEC_API_KEY": env_secret})
    env_status = store_mod.CampaignStore(secret_services, fetcher=fetch, clock=lambda: NOW).status()
    assert env_status["auth"]["configured"] is True
    assert env_status["auth"]["source"] == "env"
    assert env_status["auth"]["demo_fallback"] is False
    assert env_secret not in json.dumps(env_status)

    # OS environment (OPENSFEC_API_KEY alias from the task).
    monkeypatch.setenv("OPENSFEC_API_KEY", "os-env-key-24680")
    os_status = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW).status()
    assert os_status["auth"]["configured"] is True
    assert os_status["auth"]["source"] == "env"
    assert "os-env-key-24680" not in json.dumps(os_status)

    # Settings take precedence over env.
    both = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key="settings-wins-key"),
        fetcher=fetch,
        clock=lambda: NOW,
    )
    key, source = both._resolve_key()
    assert (key, source) == ("settings-wins-key", "settings")


def test_candidates_search_filters_and_normalization(tmp_path):
    store_mod = submodule("store")
    payload = CANDIDATES_PAYLOAD
    fetch, calls = _fetcher({"api.open.fec.gov/v1/candidates/": payload})
    secret = "test-key-abcdef123456"
    store = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key=secret), fetcher=fetch, clock=lambda: NOW
    )
    result = store.candidates("Biden", state="ny", office="senate", cycle=2026, limit=5)

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "api.open.fec.gov"
    assert parsed.path == "/v1/candidates/"
    assert _q(url) == {
        "per_page": ["5"],
        "q": ["Biden"],
        "state": ["NY"],
        "office": ["S"],
        "cycle": ["2026"],
        "api_key": [secret],
    }
    assert headers["User-Agent"].startswith("EvaCampaignDesk/0.1")
    assert headers["Accept"] == "application/json"

    assert result["ok"] is True
    assert result["fetched_at"] == "2027-01-02T16:00:00Z"
    assert result["source"] == "OpenFEC API"
    assert result["endpoint"] == "https://api.open.fec.gov/v1/candidates/"
    assert result["query"] == "Biden"
    assert result["state"] == "NY"
    assert result["office"] == "S"
    assert result["cycle"] == 2026
    assert result["limit"] == 5
    assert result["retrieved"] == 4
    assert result["skipped"] == 2
    assert result["count"] == 2
    assert result["pagination"] == {
        "count": 4, "is_count_exact": True, "page": 1, "pages": 2, "per_page": 2,
    }
    assert result["api_key_source"] == "settings"
    assert "self-reported" in result["note"]
    assert any("amended" in c for c in result["caveats"])

    first = result["candidates"][0]
    assert set(first) == {
        "candidate_id", "name", "party", "party_full", "office", "office_full", "state",
        "district", "cycles", "election_years", "active_through", "has_raised_funds",
        "last_file_date", "url",
    }
    assert first["candidate_id"] == "P80000722"
    assert first["name"] == "BIDEN, JOSEPH R JR"
    assert first["party"] == "DEM"
    assert first["party_full"] == "DEMOCRATIC PARTY"
    assert first["office"] == "P"
    assert first["office_full"] == "President"
    assert first["state"] == "US"
    assert first["district"] == "00"
    assert first["cycles"] == [1988, 2008, 2020, 2024, 2026]
    assert first["election_years"] == [1988, 2008, 2020, 2024]
    assert first["active_through"] == 2024
    assert first["has_raised_funds"] is True
    assert first["last_file_date"] == "2023-09-05"
    assert first["url"] == "https://www.fec.gov/data/candidate/P80000722/"

    second = result["candidates"][1]
    assert second["candidate_id"] == "H0NY12345"
    assert second["name"] == "SMITH, JANE"
    assert second["party"] is None
    assert second["party_full"] is None
    assert second["office_full"] is None
    assert second["district"] is None
    assert second["election_years"] is None
    assert second["active_through"] is None
    assert second["has_raised_funds"] is None
    assert second["last_file_date"] is None
    assert second["url"] == "https://www.fec.gov/data/candidate/H0NY12345/"

    assert secret not in json.dumps(result)
    assert "api_key=REDACTED" in result["source_url"]
    assert secret not in result["source_url"]


def test_candidates_office_mapping_limits_and_filters(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.open.fec.gov/v1/candidates/": {"results": []}})
    store = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW)

    for value, expected in (
        ("house", "H"), ("senate", "S"), ("president", "P"),
        ("H", "H"), ("S", "S"), ("P", "P"),
    ):
        result = store.candidates(office=value)
        assert result["office"] == expected
        assert _q(calls[-1][0])["office"] == [expected]
        assert "q" not in _q(calls[-1][0])

    # Default limit 10; 999 clamps to 20; 0 clamps to 1; blank query ignored, state kept.
    store.candidates("  ", state="ca")
    query = _q(calls[-1][0])
    assert query["state"] == ["CA"]
    assert query["per_page"] == ["10"]
    assert "q" not in query

    assert store.candidates("x", limit=999)["limit"] == 20
    assert _q(calls[-1][0])["per_page"] == ["20"]
    assert store.candidates("x", limit=0)["limit"] == 1
    assert _q(calls[-1][0])["per_page"] == ["1"]
    assert store.candidates("x", cycle=2024)["cycle"] == 2024

    # Empty results carry a no-match note and caveats.
    empty = store.candidates("Nobody Here")
    assert empty["count"] == 0
    assert empty["candidates"] == []
    assert "No matching candidates" in empty["note"]
    assert empty["api_key_source"] == "demo"


def test_candidates_validation_and_upstream_shapes(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.open.fec.gov": {"results": []}})
    store = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch)

    with pytest.raises(store_mod.CampaignError) as info:
        store.candidates()
    assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.CampaignError) as info:
        store.candidates("   ")
    assert info.value.reason == "invalid_arguments"

    for bad_state in ("XX", "CAN", "C1", "N Y"):
        with pytest.raises(store_mod.CampaignError) as info:
            store.candidates("x", state=bad_state)
        assert info.value.reason == "invalid_state"
    for bad_office in ("governor", "H ", "senator"):
        if bad_office.strip() in ("H", "S", "P"):
            continue
        with pytest.raises(store_mod.CampaignError) as info:
            store.candidates("x", office=bad_office)
        assert info.value.reason == "invalid_office"
    for bad_cycle in (2025, 1978, 2032, "abc", True, 2024.5):
        with pytest.raises(store_mod.CampaignError) as info:
            store.candidates("x", cycle=bad_cycle)
        assert info.value.reason == "invalid_cycle"
    for bad_query in ("line\nbreak", "tab\there", "x" * 101):
        with pytest.raises(store_mod.CampaignError) as info:
            store.candidates(bad_query)
        assert info.value.reason == "invalid_query"
    for bad_limit in (True, "abc", 2.5):
        with pytest.raises(store_mod.CampaignError) as info:
            store.candidates("x", limit=bad_limit)
        assert info.value.reason == "invalid_limit"

    # Upstream shape errors.
    for payload, reason in (
        ({"wrong": []}, "bad_upstream_response"),
        ([], "bad_upstream_response"),
        ("not a dict", "bad_upstream_response"),
        ({"error": "bad search"}, "upstream_error"),
        ({"message": "something broke"}, "upstream_error"),
    ):
        fetch_bad, _ = _fetcher({"api.open.fec.gov": payload})
        bad_store = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch_bad)
        with pytest.raises(store_mod.CampaignError) as info:
            bad_store.candidates("x")
        assert info.value.reason == reason

    fetch_net, _ = _fetcher({"api.open.fec.gov": RuntimeError("boom")})
    net_store = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch_net)
    with pytest.raises(store_mod.CampaignError) as info:
        net_store.candidates("x")
    assert info.value.reason == "network"


def test_committee_by_candidate(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/v1/candidate/P80000722/committees/": CANDIDATE_COMMITTEES_PAYLOAD})
    store = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key="key-12345678"), fetcher=fetch, clock=lambda: NOW
    )
    result = store.committee(candidate_id="p80000722", limit=1)

    assert len(calls) == 1
    url = calls[0][0]
    assert urllib.parse.urlsplit(url).path == "/v1/candidate/P80000722/committees/"
    assert _q(url) == {"per_page": ["1"], "api_key": ["key-12345678"]}

    assert result["ok"] is True
    assert result["mode"] == "candidate"
    assert result["candidate_id"] == "P80000722"
    assert result["committee_id"] is None
    assert result["limit"] == 1
    assert result["retrieved"] == 3
    assert result["skipped"] == 1
    assert result["count"] == 1
    assert result["committee"] is None
    assert result["totals"] is None
    assert result["totals_note"] is None
    assert result["totals_source_url"] is None
    assert "associated with this FEC candidate" in result["note"]
    committee = result["committees"][0]
    assert set(committee) == {
        "committee_id", "name", "type", "type_code", "designation", "designation_code",
        "candidate_ids", "cycles", "party", "state", "url",
    }
    assert committee["committee_id"] == "C00213652"
    assert committee["name"] == "BIDEN FOR PRESIDENT"
    assert committee["type"] == "Presidential"
    assert committee["type_code"] == "P"
    assert committee["designation"] == "Principal campaign committee"
    assert committee["designation_code"] == "P"
    assert committee["candidate_ids"] == ["P80000722"]
    assert committee["cycles"] == [1988, 1990]
    assert committee["state"] == "DE"
    assert committee["url"] == "https://www.fec.gov/data/committee/C00213652/"

    # Limit clamps to 50.
    assert store.committee(candidate_id="P80000722", limit=999)["limit"] == 50
    assert _q(calls[-1][0])["per_page"] == ["50"]

    # Empty committee list.
    fetch_empty, _ = _fetcher({"api.open.fec.gov": {"results": []}})
    empty_store = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch_empty)
    empty = empty_store.committee(candidate_id="P80000722")
    assert empty["count"] == 0
    assert empty["committees"] == []
    assert "No committees returned" in empty["note"]


def test_committee_detail_with_totals(tmp_path):
    store_mod = submodule("store")
    routes = {
        "/v1/committee/C00703975/totals/": TOTALS_PAYLOAD,
        "/v1/committee/C00703975/": COMMITTEE_DETAIL_PAYLOAD,
    }
    fetch, calls = _fetcher(routes)
    store = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key="key-12345678"), fetcher=fetch, clock=lambda: NOW
    )
    result = store.committee(committee_id="c00703975", cycle=2024)

    assert len(calls) == 2
    detail_url, totals_url = calls[0][0], calls[1][0]
    assert urllib.parse.urlsplit(detail_url).path == "/v1/committee/C00703975/"
    assert _q(detail_url) == {"api_key": ["key-12345678"]}
    assert urllib.parse.urlsplit(totals_url).path == "/v1/committee/C00703975/totals/"
    assert _q(totals_url) == {"cycle": ["2024"], "api_key": ["key-12345678"]}

    assert result["mode"] == "committee"
    assert result["committee_id"] == "C00703975"
    assert result["candidate_id"] is None
    assert result["count"] == 1
    assert result["retrieved"] == 1
    assert result["cycle"] == 2024
    assert result["totals_note"] is None
    detail = result["committee"]
    assert result["committees"] == [detail]
    assert detail["committee_id"] == "C00703975"
    assert detail["name"] == "HARRIS FOR PRESIDENT"
    assert detail["type"] == "Presidential"
    assert detail["designation"] == "Principal campaign committee"
    assert detail["candidate_ids"] == ["P00009423", "P80000722"]
    assert detail["treasurer_name"] == "SPENCER, KEANA"
    assert detail["affiliated_committee_name"] == "HARRIS VICTORY FUND"
    assert detail["filing_frequency"] == "Q"
    assert detail["email"] == "FEC@EXAMPLE.COM"
    assert detail["url"] == "https://www.fec.gov/data/committee/C00703975/"

    totals = result["totals"]
    assert totals == {
        "cycle": 2024,
        "receipts": 1175189365.41,
        "disbursements": 1175214805.8,
        "cash_on_hand": 1762056.63,
        "individual_contributions": 613557356.86,
        "coverage_start_date": "2023-01-01T00:00:00",
        "coverage_end_date": "2024-12-31T00:00:00",
    }
    assert "api_key=REDACTED" in result["totals_source_url"]
    assert "key-12345678" not in json.dumps(result)

    # include_totals=False skips the second request.
    fetch2, calls2 = _fetcher(routes)
    store2 = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch2, clock=lambda: NOW)
    skipped = store2.committee(committee_id="C00703975", include_totals=False)
    assert len(calls2) == 1
    assert skipped["totals"] is None
    assert skipped["totals_source_url"] is None
    assert "skipped" in skipped["totals_note"]

    # No cycle: picks the newest totals row and does not send cycle.
    multi = {
        "results": [
            {"cycle": 2022, "receipts": 10.0, "disbursements": 5.0, "cash_on_hand_end_period": 1.0},
            {"cycle": 2024, "receipts": 20.0, "disbursements": 8.0, "last_cash_on_hand_end_period": 2.5},
        ]
    }
    fetch3, calls3 = _fetcher({
        "/v1/committee/C00703975/totals/": multi,
        "/v1/committee/C00703975/": COMMITTEE_DETAIL_PAYLOAD,
    })
    newest = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch3).committee(
        committee_id="C00703975"
    )
    assert "cycle" not in _q(calls3[1][0])
    assert newest["totals"]["cycle"] == 2024
    assert newest["totals"]["receipts"] == 20.0
    assert newest["totals"]["cash_on_hand"] == 2.5

    # Requested cycle missing from totals rows -> null totals with a note.
    fetch4, _ = _fetcher({
        "/v1/committee/C00703975/totals/": TOTALS_PAYLOAD,
        "/v1/committee/C00703975/": COMMITTEE_DETAIL_PAYLOAD,
    })
    missing = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch4).committee(
        committee_id="C00703975", cycle=2020
    )
    assert missing["totals"] is None
    assert "No totals row returned for cycle 2020" in missing["totals_note"]

    # Totals 404 degrades to null totals with a note; detail still returned.
    fetch5, _ = _fetcher({
        "/v1/committee/C00703975/totals/": _http_error("https://api.open.fec.gov/x", 404, b'{"error": "not found"}'),
        "/v1/committee/C00703975/": COMMITTEE_DETAIL_PAYLOAD,
    })
    degraded = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key="key-12345678"), fetcher=fetch5
    ).committee(committee_id="C00703975", cycle=2024)
    assert degraded["committee"]["committee_id"] == "C00703975"
    assert degraded["totals"] is None
    assert "HTTP 404" in degraded["totals_note"]

    # Argument validation.
    with pytest.raises(store_mod.CampaignError) as info:
        store.committee()
    assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.CampaignError) as info:
        store.committee(candidate_id="P80000722", committee_id="C00703975")
    assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.CampaignError) as info:
        store.committee(candidate_id="BAD")
    assert info.value.reason == "invalid_candidate_id"
    with pytest.raises(store_mod.CampaignError) as info:
        store.committee(committee_id="C123")
    assert info.value.reason == "invalid_committee_id"

    # Empty detail results -> not_found.
    fetch6, _ = _fetcher({"/v1/committee/C00703975/": {"results": []}})
    empty = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch6)
    with pytest.raises(store_mod.CampaignError) as info:
        empty.committee(committee_id="C00703975", include_totals=False)
    assert info.value.reason == "not_found"


def test_contributions_normalization_and_cap(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/v1/schedules/schedule_a/": SCHEDULE_A_PAYLOAD})
    store = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key="key-12345678"), fetcher=fetch, clock=lambda: NOW
    )
    result = store.contributions("c00703975")

    assert len(calls) == 1
    url = calls[0][0]
    assert urllib.parse.urlsplit(url).path == "/v1/schedules/schedule_a/"
    assert _q(url) == {
        "committee_id": ["C00703975"],
        "two_year_transaction_period": ["2026"],
        "per_page": ["10"],
        "api_key": ["key-12345678"],
    }

    assert result["ok"] is True
    assert result["committee_id"] == "C00703975"
    assert result["cycle"] == 2026
    assert result["limit"] == 10
    assert result["retrieved"] == 3
    assert result["skipped"] == 1
    assert result["count"] == 2
    assert result["pagination"] == {
        "count": 11237988,
        "is_count_exact": False,
        "page": 1,
        "pages": 11237988,
        "per_page": 1,
    }
    assert "itemized receipts" in result["note"]
    first, second = result["contributions"]
    assert set(first) == {
        "contributor_name", "employer", "occupation", "amount", "date", "city", "state",
        "receipt_type", "is_individual", "entity_type", "amendment_indicator", "sub_id",
    }
    assert first["contributor_name"] == "AMALGAMATED BANK"
    assert first["employer"] is None
    assert first["occupation"] is None
    assert first["amount"] == 3506.2
    assert first["date"] == "2024-12-31"
    assert first["city"] == "NEW YORK"
    assert first["state"] == "NY"
    assert first["receipt_type"] is None
    assert first["is_individual"] is False
    assert first["entity_type"] == "ORG"
    assert first["amendment_indicator"] == "N"
    assert first["sub_id"] == "4051220251193566101"

    assert second["contributor_name"] == "JANE DOE"
    assert second["employer"] == "ACME CORP"
    assert second["occupation"] == "ENGINEER"
    assert second["amount"] == 100.0
    assert second["date"] == "2024-10-01"
    assert second["city"] == "ALBANY"
    assert second["receipt_type"] == "15"
    assert second["is_individual"] is True
    assert second["entity_type"] == "IND"
    assert second["amendment_indicator"] == "A"
    assert second["sub_id"] == "123"

    # Cycle and limit handling.
    assert store.contributions("C00703975", cycle=2024)["cycle"] == 2024
    assert _q(calls[-1][0])["two_year_transaction_period"] == ["2024"]
    assert store.contributions("C00703975", limit=999)["limit"] == 25
    assert _q(calls[-1][0])["per_page"] == ["25"]
    assert store.contributions("C00703975", limit=0)["limit"] == 1

    with pytest.raises(store_mod.CampaignError) as info:
        store.contributions("C00703975", cycle=2025)
    assert info.value.reason == "invalid_cycle"
    for bad_id in (None, "", "C123", "P80000722", "C123456789"):
        with pytest.raises(store_mod.CampaignError) as info:
            store.contributions(bad_id)
        assert info.value.reason == "invalid_committee_id"

    # Empty result set.
    fetch_empty, _ = _fetcher({"/v1/schedules/schedule_a/": {"results": []}})
    empty = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch_empty).contributions(
        "C00703975", cycle=2024
    )
    assert empty["count"] == 0
    assert "No itemized Schedule A receipts" in empty["note"]


def test_tool_handlers_return_toolerror(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    # Handler boundary for argument errors (never raises).
    blank = tools_mod.candidates(services, tools_mod.CandidatesParams())
    assert isinstance(blank, ToolError)
    assert blank.details["reason"] == "invalid_arguments"
    both = tools_mod.committee(
        services,
        tools_mod.CommitteeParams(candidate_id="P80000722", committee_id="C00703975"),
    )
    assert isinstance(both, ToolError)
    assert both.details["reason"] == "invalid_arguments"
    bad_id = tools_mod.contributions(
        services, tools_mod.ContributionsParams(committee_id="C007")
    )
    assert isinstance(bad_id, ToolError)
    assert bad_id.details["reason"] == "invalid_committee_id"

    def limited(self, *args, **kwargs):
        raise store_mod.CampaignError(
            "OpenFEC API: rate limited (HTTP 429).", reason="rate_limited"
        )

    monkeypatch.setattr(store_mod.CampaignStore, "candidates", limited)
    result = tools_mod.candidates(services, tools_mod.CandidatesParams(query="Biden"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"
    assert "rate limited" in str(result.message)

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    for method_name, handler, args in (
        ("status", tools_mod.status, None),
        ("candidates", tools_mod.candidates, tools_mod.CandidatesParams(query="x")),
        ("committee", tools_mod.committee, tools_mod.CommitteeParams(candidate_id="P80000722")),
        ("contributions", tools_mod.contributions, tools_mod.ContributionsParams(committee_id="C00703975")),
    ):
        monkeypatch.setattr(store_mod.CampaignStore, method_name, kaboom)
        generic = handler(services) if args is None else handler(services, args)
        assert isinstance(generic, ToolError)
        assert generic.details["reason"] == "error"
        assert "RuntimeError" in str(generic.message)

    from pydantic import ValidationError

    defaults = tools_mod.CandidatesParams(query="Biden")
    assert defaults.limit == 10
    assert defaults.cycle is None
    assert defaults.office is None
    with pytest.raises(ValidationError):
        tools_mod.CandidatesParams(query="")
    with pytest.raises(ValidationError):
        tools_mod.CandidatesParams(query="x" * 101)
    with pytest.raises(ValidationError):
        tools_mod.CandidatesParams(query="x", limit=21)
    with pytest.raises(ValidationError):
        tools_mod.CandidatesParams(query="x", limit=0)
    with pytest.raises(ValidationError):
        tools_mod.CandidatesParams(query="x", office="governor")
    with pytest.raises(ValidationError):
        tools_mod.CandidatesParams(query="x", cycle=1970)
    with pytest.raises(ValidationError):
        tools_mod.CommitteeParams(candidate_id="P80000722", limit=51)
    with pytest.raises(ValidationError):
        tools_mod.ContributionsParams(committee_id="C00703975", limit=26)
    with pytest.raises(ValidationError):
        tools_mod.ContributionsParams(committee_id="")
    with pytest.raises(ValidationError):
        tools_mod.ContributionsParams()


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(CANDIDATES_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    secret = "urllib-secret-key-12345"
    store = store_mod.CampaignStore(
        _services(tmp_path, request_timeout_seconds=9, openfec_api_key=secret),
        clock=lambda: NOW,
    )
    result = store.candidates("Biden", state="NY")
    assert result["count"] == 2
    assert captured["url"].startswith("https://api.open.fec.gov/v1/candidates/?")
    assert _q(captured["url"])["api_key"] == [secret]
    assert _q(captured["url"])["q"] == ["Biden"]
    assert _q(captured["url"])["state"] == ["NY"]
    assert captured["headers"]["user-agent"].startswith("EvaCampaignDesk/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"
    assert secret not in json.dumps(result)
    assert "api_key=REDACTED" in result["source_url"]

    # 429 with DEMO_KEY fallback: graceful ToolError-ready error with hints.
    body = json.dumps({
        "error": {
            "code": "OVER_RATE_LIMIT",
            "message": (
                "You have exceeded your rate limit of 40 calls per hour for the DEMO_KEY, "
                "1000 calls per hour for a personal key, or 120 calls per minute for an "
                "upgraded key. You can either try again later, sign up for a personal key at "
                "https://api.data.gov/signup/, or email apiinfo@fec.gov to upgrade your key."
            ),
        }
    }).encode()
    demo_store = store_mod.CampaignStore(_services(tmp_path), clock=lambda: NOW)

    def rate_limited(request, timeout=None):
        raise _http_error(request.full_url, 429, body, {"Retry-After": "3600"})

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limited)
    with pytest.raises(store_mod.CampaignError) as info:
        demo_store.candidates("Biden")
    exc = info.value
    assert exc.reason == "rate_limited"
    assert exc.status == 429
    text = str(exc)
    assert "rate limited" in text
    assert "40 calls per hour" in text
    assert "Retry-After: 3600 seconds" in text
    assert "DEMO_KEY fallback" in text
    assert "openfec_api_key" in text
    assert "api_key=DEMO_KEY" not in text

    # Same 429 with a personal key: personal-key hint, still no key leak.
    with pytest.raises(store_mod.CampaignError) as info:
        store.candidates("Biden")
    text = str(info.value)
    assert info.value.reason == "rate_limited"
    assert "1,000 calls per hour" in text
    assert secret not in text

    # 401 body echoing the key is redacted.
    def unauthorized(request, timeout=None):
        raise _http_error(
            request.full_url, 401,
            f'{{"error": "invalid key {secret}"}}'.encode(),
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", unauthorized)
    with pytest.raises(store_mod.CampaignError) as info:
        store.candidates("Biden")
    assert info.value.reason == "auth_failed"
    assert "rejected the API key" in str(info.value)
    assert secret not in str(info.value)
    assert "***" in str(info.value)

    # 404, 400, 500, network, bad JSON, empty body, too large.
    for code, reason, needle in (
        (404, "not_found", "HTTP 404"),
        (400, "bad_request", "HTTP 400"),
        (500, "http", "HTTP 500"),
    ):
        def error(request, timeout=None, code=code):
            raise _http_error(request.full_url, code, b'{"message": "upstream detail"}')

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", error)
        with pytest.raises(store_mod.CampaignError) as info:
            store.candidates("Biden")
        assert info.value.reason == reason
        assert needle in str(info.value)
        assert "upstream detail" in str(info.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.CampaignError) as info:
        store.candidates("Biden")
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.CampaignError) as info:
        store.candidates("Biden")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        lambda request, timeout=None: _FakeResponse(b"   "),
    )
    with pytest.raises(store_mod.CampaignError) as info:
        store.candidates("Biden")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        lambda request, timeout=None: _FakeResponse(CANDIDATES_PAYLOAD),
    )
    with pytest.raises(store_mod.CampaignError) as info:
        store.candidates("Biden")
    assert info.value.reason == "too_large"


def test_fetcher_http_errors_and_redaction(tmp_path):
    store_mod = submodule("store")
    secret = "fetcher-secret-key-67890"

    err = _http_error(
        "https://api.open.fec.gov/v1/candidates/", 429,
        b'{"error": {"code": "OVER_RATE_LIMIT", "message": "Too many calls"}}',
        {"Retry-After": "120"},
    )
    fetch_429, _ = _fetcher({"api.open.fec.gov": err})
    demo_store = store_mod.CampaignStore(_services(tmp_path), fetcher=fetch_429)
    with pytest.raises(store_mod.CampaignError) as info:
        demo_store.candidates("Biden")
    assert info.value.reason == "rate_limited"
    assert "Too many calls" in str(info.value)
    assert "Retry-After: 120 seconds" in str(info.value)
    assert "DEMO_KEY" in str(info.value)

    err_auth = _http_error(
        "https://api.open.fec.gov/v1/candidates/", 401,
        f'{{"error": "bad key {secret}"}}'.encode(),
    )
    fetch_auth, _ = _fetcher({"api.open.fec.gov": err_auth})
    keyed_store = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key=secret), fetcher=fetch_auth
    )
    with pytest.raises(store_mod.CampaignError) as info:
        keyed_store.candidates("Biden")
    assert info.value.reason == "auth_failed"
    assert secret not in str(info.value)
    assert "***" in str(info.value)

    fetch_net, _ = _fetcher({"api.open.fec.gov": RuntimeError(f"boom {secret}")})
    net_store = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key=secret), fetcher=fetch_net
    )
    with pytest.raises(store_mod.CampaignError) as info:
        net_store.candidates("Biden")
    assert info.value.reason == "network"
    assert secret not in str(info.value)

    # Every successful response keeps the key out of source_url and payload.
    fetch_ok, _ = _fetcher({"api.open.fec.gov": SCHEDULE_A_PAYLOAD})
    ok_store = store_mod.CampaignStore(
        _services(tmp_path, openfec_api_key=secret), fetcher=fetch_ok
    )
    payload = ok_store.contributions("C00703975")
    blob = json.dumps(payload)
    assert secret not in blob
    assert "api_key=REDACTED" in payload["source_url"]


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="campaign-desk", services=services)

    root_cmd = _cli_handler(module, "campaign")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva campaign status" in root_result.text
    assert "not voting advice" in root_result.text

    status_cmd = _cli_handler(module, "campaign status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "Campaign Desk: OpenFEC API" in status_result.text
    assert "DEMO_KEY fallback" in status_result.text
    json_status = status_cmd(ctx, {"json": True})
    assert json_status.status == 0
    parsed = json.loads(json_status.text)
    assert parsed["ok"] is True
    assert parsed["auth"]["demo_key_in_use"] is True

    def fake_request(self, source, endpoint, params, *, key, key_source):
        shown = f"{endpoint}?api_key=REDACTED"
        if endpoint == store_mod.SCHEDULE_A_ENDPOINT:
            return SCHEDULE_A_PAYLOAD, shown
        if endpoint.endswith("/totals/"):
            return TOTALS_PAYLOAD, shown
        if endpoint.endswith("/committees/"):
            return CANDIDATE_COMMITTEES_PAYLOAD, shown
        if "/v1/committee/" in endpoint:
            return COMMITTEE_DETAIL_PAYLOAD, shown
        return CANDIDATES_PAYLOAD, shown

    monkeypatch.setattr(store_mod.CampaignStore, "_request", fake_request)

    candidates_cmd = _cli_handler(module, "campaign candidates")
    missing = candidates_cmd(ctx, {"query": None, "state": None, "office": None, "cycle": None, "limit": None, "json": False})
    assert missing.status == 1
    assert missing.text.startswith("✗")
    assert "at least one" in missing.text

    human = candidates_cmd(ctx, {
        "query": "Biden", "state": "NY", "office": "senate", "cycle": 2026,
        "limit": 5, "json": False,
    })
    assert human.status == 0
    assert "Campaign candidates: 2 result(s)" in human.text
    assert "BIDEN, JOSEPH R JR" in human.text
    assert "not a ranked list" in human.text
    as_json = candidates_cmd(ctx, {
        "query": "Biden", "state": None, "office": None, "cycle": None,
        "limit": 5, "json": True,
    })
    assert as_json.status == 0
    assert json.loads(as_json.text)["count"] == 2

    committees_cmd = _cli_handler(module, "campaign committees")
    by_candidate = committees_cmd(ctx, {
        "candidate_id": "P80000722", "committee_id": None, "cycle": None,
        "limit": 10, "no_totals": False, "json": False,
    })
    assert by_candidate.status == 0
    assert "FEC committees for candidate P80000722" in by_candidate.text
    assert "C00213652" in by_candidate.text

    by_committee = committees_cmd(ctx, {
        "candidate_id": None, "committee_id": "C00703975", "cycle": 2024,
        "limit": 20, "no_totals": False, "json": False,
    })
    assert by_committee.status == 0
    assert "FEC committee C00703975" in by_committee.text
    assert "receipts $1,175,189,365.41" in by_committee.text
    assert "cash on hand $1,762,056.63" in by_committee.text

    no_totals = committees_cmd(ctx, {
        "candidate_id": None, "committee_id": "C00703975", "cycle": None,
        "limit": 20, "no_totals": True, "json": True,
    })
    assert no_totals.status == 0
    assert json.loads(no_totals.text)["totals"] is None

    neither = committees_cmd(ctx, {
        "candidate_id": None, "committee_id": None, "cycle": None,
        "limit": 20, "no_totals": False, "json": False,
    })
    assert neither.status == 1 and neither.text.startswith("✗")
    both = committees_cmd(ctx, {
        "candidate_id": "P80000722", "committee_id": "C00703975", "cycle": None,
        "limit": 20, "no_totals": False, "json": False,
    })
    assert both.status == 1 and both.text.startswith("✗")

    contributions_cmd = _cli_handler(module, "campaign contributions")
    no_id = contributions_cmd(ctx, {"committee_id": None, "cycle": None, "limit": None, "json": False})
    assert no_id.status == 1
    assert no_id.text.startswith("✗")
    assert "--committee-id is required" in no_id.text

    contrib_human = contributions_cmd(ctx, {
        "committee_id": "C00703975", "cycle": 2026, "limit": 10, "json": False,
    })
    assert contrib_human.status == 0
    assert "FEC Schedule A receipts for C00703975 · cycle 2026" in contrib_human.text
    assert "AMALGAMATED BANK" in contrib_human.text
    assert "JANE DOE" in contrib_human.text
    assert "ACME CORP" in contrib_human.text
    contrib_json = contributions_cmd(ctx, {
        "committee_id": "C00703975", "cycle": 2024, "limit": 10, "json": True,
    })
    assert contrib_json.status == 0
    payload = json.loads(contrib_json.text)
    assert payload["count"] == 2
    assert payload["cycle"] == 2024

    invalid = contributions_cmd(ctx, {
        "committee_id": "C00703975", "cycle": 2025, "limit": 10, "json": False,
    })
    assert invalid.status == 1 and invalid.text.startswith("✗")
    assert "cycle" in invalid.text

    def boom(self, *args, **kwargs):
        raise store_mod.CampaignError(
            "OpenFEC API: rate limited (HTTP 429). DEMO_KEY fallback has low shared limits.",
            reason="rate_limited",
        )

    monkeypatch.setattr(store_mod.CampaignStore, "_request", boom)
    failed = contributions_cmd(ctx, {
        "committee_id": "C00703975", "cycle": 2024, "limit": 10, "json": False,
    })
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "rate limited" in failed.text
    failed_search = candidates_cmd(ctx, {
        "query": "Biden", "state": None, "office": None, "cycle": None,
        "limit": 5, "json": False,
    })
    assert failed_search.status == 1 and failed_search.text.startswith("✗")
    failed_status = _cli_handler(module, "campaign status")
    monkeypatch.setattr(store_mod.CampaignStore, "status", boom)
    assert failed_status(ctx, {}).status == 1
