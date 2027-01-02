"""Trial Scout: ClinicalTrials.gov search, detail, errors and CLI (offline)."""
from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from trial_scout_test_support import ROOT, load_package, submodule

FIXTURES = ROOT / "tests" / "fixtures"

USER_AGENT = "Eva Trial Scout/0.1 (contact@example.invalid)"

SEARCH_RESULT_KEYS = {
    "nct_id",
    "title",
    "status",
    "phase",
    "study_type",
    "sponsor",
    "enrollment",
    "conditions",
    "interventions",
    "start_date",
    "completion_date",
    "primary_completion_date",
    "locations_top",
    "locations_count",
    "url",
}

DETAIL_KEYS = {
    "nct_id",
    "title",
    "official_title",
    "status",
    "status_verified_date",
    "phase",
    "study_type",
    "sponsor",
    "collaborators",
    "enrollment",
    "enrollment_type",
    "conditions",
    "interventions",
    "design",
    "start_date",
    "primary_completion_date",
    "completion_date",
    "first_posted_date",
    "last_update_posted_date",
    "brief_summary",
    "brief_summary_truncated",
    "brief_summary_chars",
    "eligibility",
    "primary_outcomes",
    "primary_outcomes_total",
    "primary_outcomes_truncated",
    "locations_top",
    "locations_count",
    "contacts_top",
    "contacts_count",
    "has_results",
    "source_url",
    "attribution",
    "disclaimer",
}

ELIGIBILITY_KEYS = {
    "sex",
    "minimum_age",
    "maximum_age",
    "healthy_volunteers",
    "std_ages",
    "criteria",
    "criteria_truncated",
    "criteria_chars",
}


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="trial-scout",
    )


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


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None):
        self._body = raw if raw is not None else json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["trial_detail", "trial_search", "trial_status"]
    assert all(tool.toolset == "trial-scout" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: trial-scout" in text
    assert "label: Trial Scout" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  default_search_limit:" in text
    assert "clinicaltrials.gov" in text
    assert "no api key" in text.lower()
    assert "telemetry" in text.lower()
    assert "not medical advice" in text.lower()
    # status filter safety: ALL must be documented as omitting the API filter.
    assert "rejects ALL" in text or "omits the filter" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["trial", "trial detail", "trial search", "trial status"]
    # The CLI must not have needed the trial-scout fallback root name.
    assert not any(name.startswith("trial-scout") for name in cli_names)


def test_status_reports_sources_limits_and_disclaimer_without_network(tmp_path):
    store_mod = submodule("store")
    called = []
    services = _services(tmp_path, request_timeout_seconds=7, default_search_limit=5)
    store = store_mod.TrialStore(
        services, fetcher=lambda url, headers: called.append(url)
    )
    result = store.status()
    assert called == []

    assert result["ok"] is True
    assert result["plugin"] == "trial-scout"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["timeout_seconds"] == 7.0
    assert result["settings"] == {
        "request_timeout_seconds": 7.0,
        "default_search_limit": 5,
    }
    assert result["sources"]["search"]["endpoint"] == (
        "https://clinicaltrials.gov/api/v2/studies"
    )
    assert result["sources"]["detail"]["endpoint"] == (
        "https://clinicaltrials.gov/api/v2/studies/{nct_id}"
    )
    assert "query.cond" in result["sources"]["search"]["params"]
    assert "filter.overallStatus" in result["sources"]["search"]["params"]
    limits = result["limits"]
    assert limits["search_limit_max"] == 25
    assert limits["default_search_limit"] == 5
    assert limits["nct_id_format"].startswith("NCT########")
    assert "RECRUITING" in limits["status_filter"]
    assert "ALL" in limits["status_filter"]
    assert limits["response_bytes_max"] == 8 * 1024 * 1024
    assert result["not_medical_advice"] is True
    disclaimer = result["disclaimer"].lower()
    assert "not medical advice" in disclaimer
    assert "clinician" in disclaimer
    caveats = " ".join(result["caveats"]).lower()
    assert "self-reported" in caveats
    assert "truncated" in caveats
    assert "study team" in caveats
    notes = " ".join(result["notes"]).lower()
    assert "no api key" in notes
    assert "2027-01-02" in notes
    assert "all" in notes


def test_settings_clamp_to_documented_ranges(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, request_timeout_seconds=999, default_search_limit=99)
    status = store_mod.TrialStore(services).status()
    assert status["timeout_seconds"] == 120.0
    assert status["settings"]["default_search_limit"] == 25

    services = _services(tmp_path, request_timeout_seconds=0, default_search_limit=0)
    status = store_mod.TrialStore(services).status()
    assert status["timeout_seconds"] == 1.0
    assert status["settings"]["default_search_limit"] == 1


def test_search_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"clinicaltrials.gov": _fixture("search_diabetes.json")})
    services = _services(tmp_path)
    result = store_mod.TrialStore(services, fetcher=fetch).search(
        "  type 2 diabetes ", location="Toronto", term=" survodutide ", limit=3
    )

    assert result["ok"] is True
    assert result["condition"] == "type 2 diabetes"
    assert result["location"] == "Toronto"
    assert result["term"] == "survodutide"
    assert result["status"] == "RECRUITING"
    assert result["limit"] == 3
    assert result["count"] == 52
    assert result["returned"] == 3
    assert "ClinicalTrials.gov" in result["attribution"]
    assert "not medical advice" in result["disclaimer"].lower()
    assert len(result["results"]) == 3
    for row in result["results"]:
        assert set(row) == SEARCH_RESULT_KEYS

    first = result["results"][0]
    assert first["nct_id"] == "NCT07754461"
    assert first["title"] == "A Study of Survodutide in Type 2 Diabetes"
    assert first["status"] == "RECRUITING"
    assert first["phase"] == "PHASE3"
    assert first["study_type"] == "INTERVENTIONAL"
    assert first["sponsor"] == "Boehringer Ingelheim"
    assert first["enrollment"] == 600
    assert first["conditions"] == ["Type 2 Diabetes"]
    assert first["interventions"] == ["Placebo", "Survodutide"]  # deduped case-insensitively
    assert first["start_date"] == "2026-08-24"
    assert first["completion_date"] == "2028-05-01"
    assert first["primary_completion_date"] == "2028-01-17"
    assert first["url"] == "https://clinicaltrials.gov/study/NCT07754461"
    assert len(first["locations_top"]) == 5
    assert first["locations_count"] == 8  # 8 valid unique locations upstream
    assert first["locations_top"][0] == {
        "facility": "Site A",
        "city": "Toronto",
        "state": "Ontario",
        "country": "Canada",
    }
    assert first["locations_top"][-1]["facility"] == "Site E"

    sparse = result["results"][1]
    assert sparse["nct_id"] == "NCT00000002"
    assert sparse["status"] == "ACTIVE_NOT_RECRUITING"
    assert sparse["phase"] is None
    assert sparse["study_type"] == "OBSERVATIONAL"
    assert sparse["sponsor"] is None
    assert sparse["enrollment"] is None
    assert sparse["conditions"] == []
    assert sparse["interventions"] == []
    assert sparse["locations_top"] == []
    assert sparse["locations_count"] == 0
    assert sparse["url"] == "https://clinicaltrials.gov/study/NCT00000002"

    multi = result["results"][2]
    assert multi["phase"] == "PHASE1, PHASE2"
    assert multi["enrollment"] == 45  # numeric string parsed

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "clinicaltrials.gov"
    assert parsed.path == "/api/v2/studies"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["query.cond"] == ["type 2 diabetes"]
    assert query["query.locn"] == ["Toronto"]
    assert query["query.term"] == ["survodutide"]
    assert query["filter.overallStatus"] == ["RECRUITING"]
    assert query["pageSize"] == ["3"]
    assert query["countTotal"] == ["true"]
    assert query["fields"] == [",".join(store_mod.SEARCH_FIELDS)]
    assert headers["User-Agent"] == USER_AGENT
    assert headers["Accept"] == "application/json"


def test_search_status_filter_variants(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    fetch, calls = _fetcher({"clinicaltrials.gov": _fixture("search_diabetes.json")})
    store = store_mod.TrialStore(services, fetcher=fetch)

    # ALL omits filter.overallStatus entirely (the API rejects ALL).
    result = store.search("diabetes", status="ALL")
    assert result["status"] == "ALL"
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert "filter.overallStatus" not in query

    # Comma-separated statuses are canonicalized and sent as one parameter.
    result = store.search(
        "diabetes", status=" recruiting , not_yet_recruiting ", limit=1
    )
    assert result["status"] == "RECRUITING,NOT_YET_RECRUITING"
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["filter.overallStatus"] == ["RECRUITING,NOT_YET_RECRUITING"]
    assert query["pageSize"] == ["1"]

    # Default is RECRUITING.
    result = store.search("diabetes")
    assert result["status"] == "RECRUITING"
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert query["filter.overallStatus"] == ["RECRUITING"]

    for bad in ("ENROLLING", "ALL,RECRUITING", "BOGUS", " ", ","):
        with pytest.raises(store_mod.TrialError) as excinfo:
            store.search("diabetes", status=bad)
        assert excinfo.value.reason == "invalid_status"


def test_search_query_validation_and_limits(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path, default_search_limit=4)
    fetch, calls = _fetcher({"clinicaltrials.gov": _fixture("search_diabetes.json")})
    store = store_mod.TrialStore(services, fetcher=fetch)

    # Condition or term is required.
    for condition, term in ((None, None), ("  ", ""), (None, "   ")):
        with pytest.raises(store_mod.TrialError) as excinfo:
            store.search(condition, term=term)
        assert excinfo.value.reason == "invalid_query"

    result = store.search(None, term=" CAR-T ", location="Boston")
    assert result["condition"] is None
    assert result["term"] == "CAR-T"
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)
    assert "query.cond" not in query
    assert query["query.term"] == ["CAR-T"]
    assert query["query.locn"] == ["Boston"]
    assert query["pageSize"] == ["4"]  # default_search_limit setting

    # Store boundary clamps out-of-range limits defensively.
    store.search("diabetes", limit=0)
    assert urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)["pageSize"] == ["1"]
    store.search("diabetes", limit=99)
    assert urllib.parse.parse_qs(urllib.parse.urlparse(calls[-1][0]).query)["pageSize"] == ["25"]

    with pytest.raises(store_mod.TrialError) as excinfo:
        store.search("x" * 257)
    assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.TrialError) as excinfo:
        store.search("diabetes", location="y" * 129)
    assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.TrialError) as excinfo:
        store.search("diabetes", term="z" * 257)
    assert excinfo.value.reason == "invalid_query"


def test_search_bad_upstream_payloads(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    for payload in (["no"], {"no_studies": True}, {"studies": "nope"}):
        fetch, _ = _fetcher({"clinicaltrials.gov": payload})
        with pytest.raises(store_mod.TrialError) as excinfo:
            store_mod.TrialStore(services, fetcher=fetch).search("diabetes")
        assert excinfo.value.reason == "bad_upstream_response"

    # Missing totalCount falls back to the number of returned studies.
    payload = {"studies": [{"protocolSection": {"identificationModule": {"nctId": "NCT00000009"}}}, 7]}
    fetch, _ = _fetcher({"clinicaltrials.gov": payload})
    result = store_mod.TrialStore(services, fetcher=fetch).search("diabetes")
    assert result["count"] == 1
    assert result["returned"] == 1
    assert result["results"][0]["nct_id"] == "NCT00000009"


def test_detail_normalizes_live_shape(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"clinicaltrials.gov": _fixture("study_detail.json")})
    services = _services(tmp_path)
    result = store_mod.TrialStore(services, fetcher=fetch).detail(" NCT07754461 ")

    assert set(result) == DETAIL_KEYS
    assert result["nct_id"] == "NCT07754461"
    assert result["title"] == "A Study of Survodutide in Type 2 Diabetes"
    assert result["official_title"].startswith("A Phase III, Randomised")
    assert result["status"] == "RECRUITING"
    assert result["status_verified_date"] == "2026-12"
    assert result["phase"] == "PHASE3"
    assert result["study_type"] == "INTERVENTIONAL"
    assert result["sponsor"] == "Boehringer Ingelheim"
    assert result["collaborators"] == ["Partner University", "Site Foundation"]
    assert result["enrollment"] == 600
    assert result["enrollment_type"] == "ESTIMATED"
    assert result["conditions"] == ["Type 2 Diabetes", "Obesity"]
    assert result["interventions"] == [
        {"name": "Placebo", "type": "DRUG"},
        {"name": "Survodutide", "type": "DRUG"},
    ]
    assert result["design"] == {
        "allocation": "RANDOMIZED",
        "intervention_model": "PARALLEL",
        "primary_purpose": "TREATMENT",
        "masking": "QUADRUPLE",
    }
    assert result["start_date"] == "2026-08-24"
    assert result["primary_completion_date"] == "2028-01-17"
    assert result["completion_date"] == "2028-05-01"
    assert result["first_posted_date"] == "2026-08-10"
    assert result["last_update_posted_date"] == "2026-12-22"

    # Long text is truncated with a flag and the original character count.
    assert result["brief_summary_truncated"] is True
    assert result["brief_summary"].endswith("…")
    assert len(result["brief_summary"]) <= store_mod.BRIEF_SUMMARY_MAX_CHARS
    assert result["brief_summary_chars"] == 2368

    eligibility = result["eligibility"]
    assert set(eligibility) == ELIGIBILITY_KEYS
    assert eligibility["sex"] == "ALL"
    assert eligibility["minimum_age"] == "18 Years"
    assert eligibility["maximum_age"] is None
    assert eligibility["healthy_volunteers"] is False
    assert eligibility["std_ages"] == ["ADULT", "OLDER_ADULT"]
    assert eligibility["criteria_truncated"] is True
    assert eligibility["criteria"].endswith("…")
    assert len(eligibility["criteria"]) <= store_mod.CRITERIA_MAX_CHARS
    assert eligibility["criteria_chars"] == 8703

    assert result["primary_outcomes_total"] == 6
    assert result["primary_outcomes_truncated"] is True
    assert len(result["primary_outcomes"]) == 5
    assert result["primary_outcomes"][0]["measure"].startswith("Primary endpoint 1:")
    assert result["primary_outcomes"][0]["timeframe"] == "Baseline and Week 8"
    assert result["primary_outcomes"][0]["description"] is None
    assert result["primary_outcomes"][1]["description"] == "Endpoint description 2"

    assert result["locations_count"] == 12
    assert len(result["locations_top"]) == 10
    assert result["locations_top"][0] == {
        "facility": "Research Site 01",
        "city": "City01",
        "state": "Ontario",
        "country": "Canada",
    }
    assert result["contacts_count"] == 4
    assert len(result["contacts_top"]) == 3
    assert result["contacts_top"][0]["email"] == "triage@example.org"
    assert result["has_results"] is False
    assert result["source_url"] == "https://clinicaltrials.gov/study/NCT07754461"
    assert "ClinicalTrials.gov" in result["attribution"]
    assert "not medical advice" in result["disclaimer"].lower()

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlparse(url)
    assert parsed.path == "/api/v2/studies/NCT07754461"
    assert parsed.query == ""
    assert headers["User-Agent"] == USER_AGENT
    assert headers["Accept"] == "application/json"


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "   ",
        None,
        "NCT1234567",  # 7 digits
        "NCT123456789",  # 9 digits
        "nct07754461",  # lowercase prefix
        "NCT0775446X",  # letter in digits
        "07754461",
        "NCT-07754461",
        "NCT 07754461",
        7754461,
    ],
)
def test_invalid_nct_ids_are_rejected_before_any_fetch(tmp_path, bad_id):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    called = []
    services = _services(tmp_path)
    store = store_mod.TrialStore(services, fetcher=lambda url, headers: called.append(url))

    with pytest.raises(store_mod.TrialError) as excinfo:
        store.detail(bad_id)
    assert excinfo.value.reason == "invalid_nct_id"

    if isinstance(bad_id, str):
        result = tools_mod.detail(services, tools_mod.TrialDetailParams(nct_id=bad_id))
        assert isinstance(result, ToolError)
        assert result.details.get("reason") == "invalid_nct_id"
    assert called == []


def test_detail_bad_upstream_payloads(tmp_path):
    store_mod = submodule("store")
    services = _services(tmp_path)
    for payload in (["no"], {"protocolSection": "nope"}, {"nothing": True}):
        fetch, _ = _fetcher({"clinicaltrials.gov": payload})
        with pytest.raises(store_mod.TrialError) as excinfo:
            store_mod.TrialStore(services, fetcher=fetch).detail("NCT07754461")
        assert excinfo.value.reason == "bad_upstream_response"


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        if "/NCT07754461" in request.full_url:
            return _FakeResponse(_fixture("study_detail.json"))
        return _FakeResponse(_fixture("search_diabetes.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path, request_timeout_seconds=7)
    store = store_mod.TrialStore(services)

    search = store.search("diabetes", location="Toronto", limit=2)
    assert search["returned"] == 3  # fixture has 3 studies; limit is a request cap
    assert captured["url"].startswith("https://clinicaltrials.gov/api/v2/studies?")
    assert captured["headers"]["user-agent"] == USER_AGENT
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 7.0
    assert captured["method"] == "GET"

    detail = store.detail("NCT07754461")
    assert detail["nct_id"] == "NCT07754461"
    assert captured["url"] == "https://clinicaltrials.gov/api/v2/studies/NCT07754461"


def test_default_urllib_decodes_gzip_responses(tmp_path, monkeypatch):
    store_mod = submodule("store")
    body = gzip.compress(json.dumps(_fixture("study_detail.json")).encode("utf-8"))
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=body),
    )
    services = _services(tmp_path)
    result = store_mod.TrialStore(services).detail("NCT07754461")
    assert result["nct_id"] == "NCT07754461"


def test_urllib_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    def raise_exc(exc):
        def fake_urlopen(request, timeout=None):
            raise exc

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)

    # 404 on a study -> not_found.
    raise_exc(urllib.error.HTTPError("https://x", 404, "Not Found", {}, None))
    result = tools_mod.detail(services, tools_mod.TrialDetailParams(nct_id="NCT99999999"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "not_found"
    assert "NCT99999999" in result.message

    # 400 error message text from the API is surfaced.
    class _BadBody(urllib.error.HTTPError):
        def read(self, size=-1):
            return b"Invalid value in parameter `overallStatus`: `BOGUS`"

    raise_exc(_BadBody("https://x", 400, "Bad Request", {}, None))
    result = tools_mod.search(
        services, tools_mod.TrialSearchParams(condition="diabetes")
    )
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "http"
    assert "400" in result.message
    assert "Invalid value" in result.message

    # Server error without a body.
    raise_exc(urllib.error.HTTPError("https://x", 500, "Server Error", {}, None))
    result = tools_mod.search(
        services, tools_mod.TrialSearchParams(condition="diabetes")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "http"
    assert "500" in result.message

    raise_exc(urllib.error.URLError("offline"))
    result = tools_mod.detail(services, tools_mod.TrialDetailParams(nct_id="NCT07754461"))
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    raise_exc(TimeoutError("slow"))
    result = tools_mod.search(
        services, tools_mod.TrialSearchParams(condition="diabetes")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "network"

    # Malformed JSON.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"<html>not json</html>"),
    )
    result = tools_mod.detail(services, tools_mod.TrialDetailParams(nct_id="NCT07754461"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "bad_upstream_response"

    # Response size cap.
    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: _FakeResponse(raw=b"x" * 64),
    )
    result = tools_mod.search(
        services, tools_mod.TrialSearchParams(condition="diabetes")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "too_large"
    assert "too large" in result.message.lower()


def test_fetcher_exception_maps_to_network_error(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"clinicaltrials.gov": RuntimeError("boom")})
    services = _services(tmp_path)
    with pytest.raises(store_mod.TrialError) as excinfo:
        store_mod.TrialStore(services, fetcher=fetch).search("diabetes")
    assert excinfo.value.reason == "network"
    assert "boom" not in str(excinfo.value)


def test_tool_schema_strictness_and_toolerror_paths(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def fake_urlopen(request, timeout=None):
        if "/NCT07754461" in request.full_url:
            return _FakeResponse(_fixture("study_detail.json"))
        return _FakeResponse(_fixture("search_diabetes.json"))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        status = host.call_tool("trial_status", {})
        assert status["ok"] is True and status["keyless"] is True
        assert status["not_medical_advice"] is True

        search = host.call_tool(
            "trial_search", {"condition": "diabetes", "location": "Toronto"}
        )
        assert search["returned"] == 3
        assert search["limit"] == 10  # default_search_limit setting

        detail = host.call_tool("trial_detail", {"nct_id": "NCT07754461"})
        assert detail["nct_id"] == "NCT07754461"
        assert detail["eligibility"]["sex"] == "ALL"

        bad = host.call_tool("trial_detail", {"nct_id": "NCT123"})
        assert isinstance(bad, ToolError)
        assert bad.details["reason"] == "invalid_nct_id"

        bad_status = host.call_tool(
            "trial_search", {"condition": "diabetes", "status": "ENROLLING"}
        )
        assert isinstance(bad_status, ToolError)
        assert bad_status.details["reason"] == "invalid_status"

        empty = host.call_tool("trial_search", {"condition": "   "})
        assert isinstance(empty, ToolError)
        assert empty.details["reason"] == "invalid_query"

        missing = host.call_tool("trial_search", {})
        assert isinstance(missing, ToolError)
        assert missing.details["reason"] == "invalid_query"

        with pytest.raises(ArgumentError):
            host.call_tool("trial_detail", {})
        with pytest.raises(ArgumentError):
            host.call_tool("trial_detail", {"nct_id": "NCT07754461", "extra": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("trial_search", {"condition": "diabetes", "limit": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("trial_search", {"condition": "diabetes", "limit": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("trial_search", {"condition": 42})  # type: ignore[arg-type]


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        captured.append(request.full_url)
        if "/api/v2/studies/NCT07754461" in request.full_url:
            payload = _fixture("study_detail.json")
        elif "zzz-no-match" in urllib.parse.unquote(request.full_url):
            payload = {"totalCount": 0, "studies": []}
        else:
            payload = _fixture("search_diabetes.json")
        return _FakeResponse(payload)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("trial")
        assert root.status == 0 and "eva trial search" in root.text

        status_text = host.run_command("trial status")
        assert status_text.status == 0
        assert "ClinicalTrials.gov API v2" in status_text.text
        assert "Not medical advice" in status_text.text or "not medical advice" in status_text.text.lower()

        status_json = host.run_command("trial status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["keyless"] is True
        assert payload["timeout_seconds"] == 15.0
        assert payload["not_medical_advice"] is True

        search_json = host.run_command(
            "trial search",
            ["diabetes", "--location", "Toronto", "--limit", "2", "--json"],
        )
        assert search_json.status == 0
        search = json.loads(search_json.text)
        assert search["condition"] == "diabetes"
        assert search["limit"] == 2
        assert search["count"] == 52
        assert search["results"][0]["nct_id"] == "NCT07754461"
        last_query = urllib.parse.parse_qs(urllib.parse.urlparse(captured[-1]).query)
        assert last_query["query.cond"] == ["diabetes"]
        assert last_query["query.locn"] == ["Toronto"]
        assert last_query["pageSize"] == ["2"]
        assert last_query["filter.overallStatus"] == ["RECRUITING"]

        search_text = host.run_command("trial search", ["diabetes"])
        assert search_text.status == 0
        assert "NCT07754461" in search_text.text
        assert "Survodutide" in search_text.text
        assert "ClinicalTrials.gov" in search_text.text

        # CLI --limit above the cap is clamped to 25.
        clamped = host.run_command("trial search", ["diabetes", "--limit", "99", "--json"])
        assert clamped.status == 0
        assert json.loads(clamped.text)["limit"] == 25

        no_match = host.run_command("trial search", ["zzz-no-match"])
        assert no_match.status == 0
        assert "No trials found" in no_match.text

        detail_json = host.run_command("trial detail", ["NCT07754461", "--json"])
        assert detail_json.status == 0
        detail = json.loads(detail_json.text)
        assert detail["nct_id"] == "NCT07754461"
        assert detail["eligibility"]["minimum_age"] == "18 Years"
        assert detail["locations_count"] == 12

        detail_text = host.run_command("trial detail", ["NCT07754461"])
        assert detail_text.status == 0
        assert "A Study of Survodutide in Type 2 Diabetes" in detail_text.text
        assert "NCT NCT07754461" in detail_text.text
        assert "https://clinicaltrials.gov/study/NCT07754461" in detail_text.text
        assert "Not medical advice" in detail_text.text or "not medical advice" in detail_text.text.lower()

        bad_id = host.run_command("trial detail", ["NCT123"])
        assert bad_id.status == 1
        assert bad_id.text.startswith("✗")
        assert "NCT########" in bad_id.text

        empty_query = host.run_command("trial search", ["   "])
        assert empty_query.status == 1
        assert empty_query.text.startswith("✗")

        # CLI network error path.
        def offline(request, timeout=None):
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", offline)
        failed = host.run_command("trial detail", ["NCT07754461"])
        assert failed.status == 1
        assert failed.text.startswith("✗")
        assert "network" in failed.text.lower()


def test_readme_and_licence_files_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "clinicaltrials.gov" in readme
    assert "Filter.overallStatus" in readme or "filter.overallStatus" in readme
    assert "Not medical advice" in readme
    assert "trial_status" in readme and "trial_search" in readme and "trial_detail" in readme
    assert "LICENSE" in {p.name for p in ROOT.iterdir()}
    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in licence and "Akita Labs" in licence
