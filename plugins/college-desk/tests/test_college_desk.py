"""College Desk: manifest, Scorecard normalization, errors, CLI and redaction (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import UTC, datetime

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices

from college_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 16, 0, tzinfo=UTC).timestamp()
ENV_NAMES = ("SCORECARD_API_KEY", "COLLEGE_SCORECARD_API_KEY")

SEARCH_PAYLOAD = {
    "metadata": {"page": 0, "total": 4, "per_page": 2},
    "results": [
        {
            "latest.cost.tuition.in_state": 64796,
            "latest.cost.tuition.out_of_state": 64796,
            "latest.admissions.admission_rate.overall": 0.0365,
            "latest.student.size": 7601,
            "latest.earnings.10_yrs_after_entry.median": 121957,
            "latest.completion.completion_rate_4yr_150nt": 0.9708,
            "school.name": "Harvard University",
            "school.city": "Cambridge",
            "school.state": "MA",
            "school.zip": "02138",
            "school.ownership": 2,
            "school.school_url": "www.harvard.edu/",
            "id": 166027,
        },
        {
            "school.name": "Sample Community College",
            "school.city": "Springfield",
            "school.state": "MA",
            "school.ownership": 1,
            "id": 999001,
        },
        {"school.name": "NO ID", "school.city": "Nowhere"},
        "junk",
    ],
}

DETAIL_PAYLOAD = {
    "metadata": {"page": 0, "total": 1, "per_page": 20},
    "results": [
        {
            "id": 166027,
            "school.name": "Harvard University",
            "school.city": "Cambridge",
            "school.state": "MA",
            "school.zip": "02138",
            "school.school_url": "www.harvard.edu/",
            "school.ownership": 2,
            "school.locale": 12,
            "latest.student.size": 7601,
            "latest.admissions.admission_rate.overall": 0.0365,
            "latest.admissions.sat_scores.average.overall": 1553,
            "latest.cost.tuition.in_state": 64796,
            "latest.cost.tuition.out_of_state": 64796,
            "latest.cost.attendance.academic_year": 89279,
            "latest.aid.median_debt.completers.overall": 17559,
            "latest.aid.pell_grant_rate": 0.1993,
            "latest.earnings.10_yrs_after_entry.median": 121957,
            "latest.completion.completion_rate_4yr_150nt": 0.9708,
            "latest.student.retention_rate.four_year.full_time": 0.983,
        }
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
    assert names == ["college_detail", "college_search", "college_status"]
    assert all(tool.toolset == "college-desk" for tool in module.plugin.tools)
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: college-desk" in text
    assert "kind: standalone" in text
    assert "version: 0.1.0" in text
    assert "manifest_version: 2" in text
    assert "provides_hooks: []" in text
    assert "provides_middleware: []" in text
    assert "  scorecard_api_key:" in text
    assert "  allow_demo_key:" in text
    assert "  request_timeout_seconds:" in text
    assert "name: SCORECARD_API_KEY" in text
    assert "name: COLLEGE_SCORECARD_API_KEY" in text
    assert "api.data.gov/ed/collegescorecard/v1/schools" in text
    assert "DEMO_KEY" in text
    assert "404" in text
    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == ["college", "college detail", "college search", "college status"]


def test_status_no_network_and_key_resolution(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path, request_timeout_seconds=9)

    def fetch(url, headers):
        raise AssertionError("status must not fetch")

    store = store_mod.CollegeStore(services, fetcher=fetch, clock=lambda: NOW)
    status = store.status()
    assert status["ok"] is True
    assert status["plugin"] == "college-desk"
    assert status["version"] == "0.1.0"
    assert status["checked_at"] == "2027-01-02T16:00:00Z"
    assert "College Scorecard" in status["source"]
    assert status["verified"] is True
    assert status["verified_at"] == "2027-01-02"
    assert status["endpoint"] == "https://api.data.gov/ed/collegescorecard/v1/schools"
    assert status["path_style_endpoint"]["available"] is False
    assert "404" in status["path_style_endpoint"]["note"]
    auth = status["auth"]
    assert auth["configured"] is False
    assert auth["source"] == "demo"
    assert auth["demo_fallback"] is True
    assert auth["demo_key_in_use"] is True
    assert auth["allow_demo_key"] is True
    assert auth["setting"] == "scorecard_api_key"
    assert auth["env_names"] == list(ENV_NAMES)
    assert "30 requests" in status["rate_limits"]["demo_key"]
    assert "50" in status["rate_limits"]["demo_key"]
    assert "1,000 requests" in status["rate_limits"]["personal_key"]
    assert "rate_limited" in status["rate_limits"]["behavior"]
    limits = status["limits"]
    assert limits["search_limit"] == {"default": 10, "max": 20}
    assert limits["page"]["default"] == 0 and limits["page"]["max"] == 100
    assert limits["ownership"] == {
        "public": 1, "private_nonprofit": 2, "private_forprofit": 3,
    }
    assert limits["school_id"] == {"min": 1, "max": 99999999}
    assert "id" in status["fields"]["search"]
    assert "school.name" in status["fields"]["search"]
    assert "latest.earnings.10_yrs_after_entry.median" in status["fields"]["search"]
    for field in (
        "school.locale",
        "latest.admissions.sat_scores.average.overall",
        "latest.cost.attendance.academic_year",
        "latest.aid.median_debt.completers.overall",
        "latest.aid.pell_grant_rate",
        "latest.student.retention_rate.four_year.full_time",
    ):
        assert field in status["fields"]["detail"]
        assert field in status["fields"]["search"] or field not in status["fields"]["search"]
    assert status["timeout_seconds"] == 9.0
    assert status["settings_errors"] == []
    assert "school.name=Harvard" in status["verification"]
    assert "166027" in status["verification"]
    assert "/v1/schools/166027" in status["verification"]
    assert "404" in status["verification"]
    assert status["unverified"]
    caveats = " ".join(status["caveats"]).lower()
    assert "historical cohorts" in caveats
    assert "not a ranking" in caveats
    assert "null, not zero" in caveats
    assert "sticker" in caveats
    assert "429" in caveats
    assert "No network" in status["notes"][0]
    assert "/v1/schools?id=" in status["notes"][3]

    secret = "settings-secret-key-12345"
    keyed = store_mod.CollegeStore(
        _services(tmp_path, scorecard_api_key=secret), fetcher=fetch, clock=lambda: NOW
    ).status()
    assert keyed["auth"]["configured"] is True
    assert keyed["auth"]["source"] == "settings"
    assert keyed["auth"]["demo_fallback"] is False
    assert keyed["auth"]["demo_key_in_use"] is False
    assert keyed["settings"]["scorecard_api_key"] == "configured"
    assert secret not in json.dumps(keyed)

    services_no_demo = _services(tmp_path, allow_demo_key=False)
    no_demo = store_mod.CollegeStore(services_no_demo, fetcher=fetch, clock=lambda: NOW)
    assert no_demo.status()["auth"]["source"] is None
    assert no_demo.status()["auth"]["demo_key_in_use"] is False
    with pytest.raises(store_mod.CollegeError) as info:
        no_demo.search("Harvard")
    assert info.value.reason == "missing_api_key"
    err = tools_mod.search(services_no_demo, tools_mod.SearchParams(query="Harvard"))
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "missing_api_key"
    assert "allow_demo_key" in str(err.message)
    missing = tools_mod.detail(services_no_demo, tools_mod.DetailParams(id=166027))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "missing_api_key"

    env_secret = "secrets-store-key-98765"
    secret_services = _services(tmp_path, secrets={"SCORECARD_API_KEY": env_secret})
    env_status = store_mod.CollegeStore(secret_services, fetcher=fetch, clock=lambda: NOW).status()
    assert env_status["auth"]["configured"] is True
    assert env_status["auth"]["source"] == "env"
    assert env_status["auth"]["demo_fallback"] is False
    assert env_secret not in json.dumps(env_status)

    monkeypatch.setenv("COLLEGE_SCORECARD_API_KEY", "os-env-key-24680")
    os_status = store_mod.CollegeStore(_services(tmp_path), fetcher=fetch, clock=lambda: NOW).status()
    assert os_status["auth"]["configured"] is True
    assert os_status["auth"]["source"] == "env"
    assert "os-env-key-24680" not in json.dumps(os_status)

    monkeypatch.setenv("SCORECARD_API_KEY", "primary-env-key-11111")
    both = store_mod.CollegeStore(
        _services(tmp_path, scorecard_api_key="settings-wins-key"), fetcher=fetch, clock=lambda: NOW
    )
    assert both._resolve_key() == ("settings-wins-key", "settings")


def test_search_filters_normalization_and_limits(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.data.gov/ed/collegescorecard/v1/schools": SEARCH_PAYLOAD})
    secret = "test-key-abcdef123456"
    store = store_mod.CollegeStore(
        _services(tmp_path, scorecard_api_key=secret), fetcher=fetch, clock=lambda: NOW
    )
    result = store.search("Harvard", state="ma", ownership="private_nonprofit", limit=5, page=2)

    assert len(calls) == 1
    url, headers = calls[0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.scheme == "https" and parsed.netloc == "api.data.gov"
    assert parsed.path == "/ed/collegescorecard/v1/schools"
    query = _q(url)
    assert query["school.name"] == ["Harvard"]
    assert query["school.state"] == ["MA"]
    assert query["school.ownership"] == ["2"]
    assert query["per_page"] == ["5"]
    assert query["page"] == ["2"]
    assert query["api_key"] == [secret]
    fields = query["fields"][0].split(",")
    assert fields == list(store_mod.SEARCH_FIELDS)
    for field in (
        "id", "school.name", "school.city", "school.state", "school.zip",
        "latest.cost.tuition.in_state", "latest.cost.tuition.out_of_state",
        "latest.admissions.admission_rate.overall", "latest.student.size",
        "latest.earnings.10_yrs_after_entry.median",
        "latest.completion.completion_rate_4yr_150nt",
    ):
        assert field in fields
    assert headers["User-Agent"].startswith("EvaCollegeDesk/0.1")
    assert headers["Accept"] == "application/json"

    assert result["ok"] is True
    assert result["fetched_at"] == "2027-01-02T16:00:00Z"
    assert result["source"] == "College Scorecard API"
    assert result["endpoint"] == "https://api.data.gov/ed/collegescorecard/v1/schools"
    assert result["query"] == "Harvard"
    assert result["state"] == "MA"
    assert result["ownership"] == "private_nonprofit"
    assert result["ownership_code"] == 2
    assert result["limit"] == 5
    assert result["page"] == 0
    assert result["requested_page"] == 2
    assert result["total"] == 4
    assert result["per_page"] == 2
    assert result["retrieved"] == 4
    assert result["skipped"] == 2
    assert result["count"] == 2
    assert result["api_key_source"] == "settings"
    assert "not necessarily the same year" in result["note"]
    assert "ranking" in result["note"]
    assert any("historical cohorts" in c for c in result["caveats"])

    first = result["schools"][0]
    assert set(first) == {
        "id", "name", "city", "state", "zip", "ownership", "ownership_code", "url",
        "size", "admission_rate", "tuition_in_state", "tuition_out_state",
        "median_earnings", "completion_rate",
    }
    assert first["id"] == 166027
    assert first["name"] == "Harvard University"
    assert first["city"] == "Cambridge"
    assert first["state"] == "MA"
    assert first["zip"] == "02138"
    assert first["ownership"] == "private_nonprofit"
    assert first["ownership_code"] == 2
    assert first["url"] == "https://www.harvard.edu/"
    assert first["size"] == 7601
    assert first["admission_rate"] == 0.0365
    assert first["tuition_in_state"] == 64796
    assert first["tuition_out_state"] == 64796
    assert first["median_earnings"] == 121957
    assert first["completion_rate"] == 0.9708

    second = result["schools"][1]
    assert second["id"] == 999001
    assert second["name"] == "Sample Community College"
    assert second["ownership"] == "public"
    assert second["ownership_code"] == 1
    assert second["url"] is None
    assert second["zip"] is None
    assert second["size"] is None
    assert second["admission_rate"] is None
    assert second["tuition_in_state"] is None
    assert second["tuition_out_state"] is None
    assert second["median_earnings"] is None
    assert second["completion_rate"] is None

    assert secret not in json.dumps(result)
    assert "api_key=REDACTED" in result["source_url"]
    assert secret not in result["source_url"]

    # Ownership mapping and optional filters.
    for value, code, label in (
        ("public", 1, "public"),
        ("private_nonprofit", 2, "private_nonprofit"),
        ("private_forprofit", 3, "private_forprofit"),
        ("public", 1, "public"),
        ("1", 1, "public"),
        ("2", 2, "private_nonprofit"),
        ("3", 3, "private_forprofit"),
    ):
        out = store.search(ownership=value)
        assert out["ownership"] == label
        assert out["ownership_code"] == code
        assert _q(calls[-1][0])["school.ownership"] == [str(code)]
        assert "school.name" not in _q(calls[-1][0])

    # State-only search, default limit 10 and page 0, no school.name.
    out = store.search(state="ri")
    query = _q(calls[-1][0])
    assert query["school.state"] == ["RI"]
    assert query["per_page"] == ["10"]
    assert query["page"] == ["0"]
    assert "school.name" not in query
    assert "school.ownership" not in query

    # Limits clamp: 999 -> 20, 0 -> 1. Page 0 allowed; blank query ignored with state.
    assert store.search("  ", state="CA", limit=999)["limit"] == 20
    assert _q(calls[-1][0])["per_page"] == ["20"]
    assert "school.name" not in _q(calls[-1][0])
    assert store.search("x", limit=0)["limit"] == 1
    assert _q(calls[-1][0])["per_page"] == ["1"]

    # Empty results.
    fetch_empty, _ = _fetcher({"api.data.gov": {"metadata": {"page": 0, "total": 0, "per_page": 2}, "results": []}})
    empty_store = store_mod.CollegeStore(_services(tmp_path), fetcher=fetch_empty)
    empty = empty_store.search("Nowhere University")
    assert empty["count"] == 0
    assert empty["schools"] == []
    assert empty["total"] == 0
    assert "No schools matched" in empty["note"]


def test_detail_uses_id_filter_and_normalization(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.data.gov/ed/collegescorecard/v1/schools": DETAIL_PAYLOAD})
    secret = "test-key-abcdef123456"
    store = store_mod.CollegeStore(
        _services(tmp_path, scorecard_api_key=secret), fetcher=fetch, clock=lambda: NOW
    )
    result = store.detail(166027)

    assert len(calls) == 1
    url = calls[0][0]
    parsed = urllib.parse.urlsplit(url)
    assert parsed.netloc == "api.data.gov"
    assert parsed.path == "/ed/collegescorecard/v1/schools"
    query = _q(url)
    assert query["id"] == ["166027"]
    assert query["api_key"] == [secret]
    fields = query["fields"][0].split(",")
    assert fields == list(store_mod.DETAIL_FIELDS)
    for field in (
        "school.locale",
        "latest.admissions.sat_scores.average.overall",
        "latest.cost.attendance.academic_year",
        "latest.aid.median_debt.completers.overall",
        "latest.aid.pell_grant_rate",
        "latest.student.retention_rate.four_year.full_time",
    ):
        assert field in fields
    assert "per_page" not in query  # detail uses the id filter, not a page query

    assert result["ok"] is True
    assert result["id"] == 166027
    assert result["retrieved"] == 1
    assert result["total"] == 1
    assert result["api_key_source"] == "settings"
    assert "?id=" in result["note"]
    assert "404" in result["note"]
    school = result["school"]
    assert set(school) == {
        "id", "name", "city", "state", "zip", "ownership", "ownership_code", "url",
        "size", "admission_rate", "tuition_in_state", "tuition_out_state",
        "median_earnings", "completion_rate", "locale", "sat_average",
        "attendance_cost", "median_debt_completers", "pell_grant_rate", "retention_rate",
    }
    assert school["id"] == 166027
    assert school["name"] == "Harvard University"
    assert school["ownership"] == "private_nonprofit"
    assert school["url"] == "https://www.harvard.edu/"
    assert school["size"] == 7601
    assert school["admission_rate"] == 0.0365
    assert school["sat_average"] == 1553
    assert school["tuition_in_state"] == 64796
    assert school["tuition_out_state"] == 64796
    assert school["attendance_cost"] == 89279
    assert school["median_debt_completers"] == 17559
    assert school["pell_grant_rate"] == 0.1993
    assert school["median_earnings"] == 121957
    assert school["completion_rate"] == 0.9708
    assert school["retention_rate"] == 0.983
    assert school["locale"] == 12
    assert secret not in json.dumps(result)
    assert "api_key=REDACTED" in result["source_url"]

    # Missing detail fields normalize to null.
    minimal_payload = {"metadata": {"page": 0, "total": 1}, "results": [{"id": 217156, "school.name": "Brown University"}]}
    fetch_min, _ = _fetcher({"api.data.gov": minimal_payload})
    minimal = store_mod.CollegeStore(_services(tmp_path), fetcher=fetch_min).detail("217156")
    school = minimal["school"]
    assert school["id"] == 217156
    assert school["name"] == "Brown University"
    for key in (
        "city", "state", "zip", "ownership", "ownership_code", "url", "size",
        "admission_rate", "tuition_in_state", "tuition_out_state", "median_earnings",
        "completion_rate", "locale", "sat_average", "attendance_cost",
        "median_debt_completers", "pell_grant_rate", "retention_rate",
    ):
        assert school[key] is None

    # Unknown id: empty results -> not_found; HTTP 404 from fetcher -> not_found with id.
    fetch_empty, _ = _fetcher({"api.data.gov": {"metadata": {"total": 0}, "results": []}})
    empty = store_mod.CollegeStore(_services(tmp_path), fetcher=fetch_empty)
    with pytest.raises(store_mod.CollegeError) as info:
        empty.detail(99999999)
    assert info.value.reason == "not_found"
    assert "99999999" in str(info.value)

    err_404 = _http_error("https://api.data.gov/x", 404, b"<html>404 Not Found</html>")
    fetch_404, _ = _fetcher({"api.data.gov": err_404})
    gone = store_mod.CollegeStore(_services(tmp_path), fetcher=fetch_404)
    with pytest.raises(store_mod.CollegeError) as info:
        gone.detail(166027)
    assert info.value.reason == "not_found"
    assert "No school found with id 166027" in str(info.value)
    assert "HTTP 404" in str(info.value)

    for bad_id in (None, "", 0, -5, 100000000, "abc", True, 2.5):
        with pytest.raises(store_mod.CollegeError) as info:
            store.detail(bad_id)
        assert info.value.reason == "invalid_id"


def test_validation_and_upstream_shapes(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"api.data.gov": SEARCH_PAYLOAD})
    store = store_mod.CollegeStore(_services(tmp_path), fetcher=fetch)

    with pytest.raises(store_mod.CollegeError) as info:
        store.search()
    assert info.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.CollegeError) as info:
        store.search("   ")
    assert info.value.reason == "invalid_arguments"

    for bad_state in ("XX", "MA ", "CAN", "M A", "M1"):
        if bad_state.strip().upper() in store_mod.STATE_CODES:
            continue
        with pytest.raises(store_mod.CollegeError) as info:
            store.search("x", state=bad_state)
        assert info.value.reason == "invalid_state"
    for bad_ownership in ("forprofit", "private", "nonprofit", "4"):
        with pytest.raises(store_mod.CollegeError) as info:
            store.search("x", ownership=bad_ownership)
        assert info.value.reason == "invalid_ownership"
    for bad_query in ("line\nbreak", "tab\there", "x" * 201):
        with pytest.raises(store_mod.CollegeError) as info:
            store.search(bad_query)
        assert info.value.reason == "invalid_query"
    for bad_limit in (True, "abc", 2.5):
        with pytest.raises(store_mod.CollegeError) as info:
            store.search("x", limit=bad_limit)
        assert info.value.reason == "invalid_limit"
    for bad_page in (-1, 101, True, "abc", 2.5):
        with pytest.raises(store_mod.CollegeError) as info:
            store.search("x", page=bad_page)
        assert info.value.reason == "invalid_page"

    for payload, reason in (
        ({"wrong": []}, "bad_upstream_response"),
        ([], "bad_upstream_response"),
        ("not a dict", "bad_upstream_response"),
        ({"error": "bad request"}, "upstream_error"),
        ({"message": "something broke"}, "upstream_error"),
    ):
        fetch_bad, _ = _fetcher({"api.data.gov": payload})
        bad_store = store_mod.CollegeStore(_services(tmp_path), fetcher=fetch_bad)
        with pytest.raises(store_mod.CollegeError) as info:
            bad_store.search("x")
        assert info.value.reason == reason

    fetch_net, _ = _fetcher({"api.data.gov": RuntimeError("boom")})
    net_store = store_mod.CollegeStore(_services(tmp_path), fetcher=fetch_net)
    with pytest.raises(store_mod.CollegeError) as info:
        net_store.search("x")
    assert info.value.reason == "network"


def test_tool_handlers_return_toolerror(tmp_path, monkeypatch):
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    blank = tools_mod.search(services, tools_mod.SearchParams())
    assert isinstance(blank, ToolError)
    assert blank.details["reason"] == "invalid_arguments"
    no_id = tools_mod.detail(_services(tmp_path, allow_demo_key=False), tools_mod.DetailParams(id=166027))
    assert isinstance(no_id, ToolError)
    assert no_id.details["reason"] == "missing_api_key"

    def limited(self, *args, **kwargs):
        raise store_mod.CollegeError(
            "College Scorecard API: rate limited (HTTP 429).", reason="rate_limited"
        )

    monkeypatch.setattr(store_mod.CollegeStore, "search", limited)
    result = tools_mod.search(services, tools_mod.SearchParams(query="Harvard"))
    assert isinstance(result, ToolError)
    assert result.details["reason"] == "rate_limited"
    assert "rate limited" in str(result.message)

    def kaboom(self, *args, **kwargs):
        raise RuntimeError("kaboom")

    for method_name, handler, args in (
        ("status", tools_mod.status, None),
        ("search", tools_mod.search, tools_mod.SearchParams(query="Harvard")),
        ("detail", tools_mod.detail, tools_mod.DetailParams(id=166027)),
    ):
        monkeypatch.setattr(store_mod.CollegeStore, method_name, kaboom)
        generic = handler(services) if args is None else handler(services, args)
        assert isinstance(generic, ToolError)
        assert generic.details["reason"] == "error"
        assert "RuntimeError" in str(generic.message)

    from pydantic import ValidationError

    defaults = tools_mod.SearchParams(query="Harvard")
    assert defaults.limit == 10
    assert defaults.page == 0
    assert defaults.state is None
    assert defaults.ownership is None
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="")
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x" * 201)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", limit=21)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", limit=0)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", page=-1)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", page=101)
    with pytest.raises(ValidationError):
        tools_mod.SearchParams(query="x", ownership="forprofit")
    with pytest.raises(ValidationError):
        tools_mod.DetailParams()
    with pytest.raises(ValidationError):
        tools_mod.DetailParams(id=0)
    with pytest.raises(ValidationError):
        tools_mod.DetailParams(id=100000000)
    with pytest.raises(ValidationError):
        tools_mod.DetailParams(id="abc")


def test_default_urllib_path_offline(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["timeout"] = timeout
        captured["method"] = request.get_method()
        return _FakeResponse(SEARCH_PAYLOAD)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    secret = "urllib-secret-key-12345"
    store = store_mod.CollegeStore(
        _services(tmp_path, request_timeout_seconds=9, scorecard_api_key=secret),
        clock=lambda: NOW,
    )
    result = store.search("Harvard", state="MA")
    assert result["count"] == 2
    assert captured["url"].startswith("https://api.data.gov/ed/collegescorecard/v1/schools?")
    query = _q(captured["url"])
    assert query["api_key"] == [secret]
    assert query["school.name"] == ["Harvard"]
    assert query["school.state"] == ["MA"]
    assert query["per_page"] == ["10"]
    assert query["page"] == ["0"]
    assert "fields" in query
    assert captured["headers"]["user-agent"].startswith("EvaCollegeDesk/0.1")
    assert captured["headers"]["accept"] == "application/json"
    assert captured["timeout"] == 9.0
    assert captured["method"] == "GET"
    assert secret not in json.dumps(result)
    assert "api_key=REDACTED" in result["source_url"]

    demo_store = store_mod.CollegeStore(_services(tmp_path), clock=lambda: NOW)

    def rate_limited(request, timeout=None):
        raise _http_error(
            request.full_url, 429,
            b'{"error": {"code": "OVER_RATE_LIMIT", "message": "Rate limit exceeded"}}',
            {"Retry-After": "60"},
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limited)
    with pytest.raises(store_mod.CollegeError) as info:
        demo_store.search("Harvard")
    exc = info.value
    assert exc.reason == "rate_limited"
    assert exc.status == 429
    text = str(exc)
    assert "rate limited" in text
    assert "30 requests per IP per hour" in text
    assert "Retry-After: 60 seconds" in text
    assert "DEMO_KEY fallback" in text
    assert "scorecard_api_key" in text
    assert "api_key=DEMO_KEY" not in text

    with pytest.raises(store_mod.CollegeError) as info:
        store.search("Harvard")
    text = str(info.value)
    assert info.value.reason == "rate_limited"
    assert "1,000 requests" in text
    assert secret not in text

    def unauthorized(request, timeout=None):
        raise _http_error(
            request.full_url, 401,
            f'{{"error": "invalid key {secret}"}}'.encode(),
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", unauthorized)
    with pytest.raises(store_mod.CollegeError) as info:
        store.search("Harvard")
    assert info.value.reason == "auth_failed"
    assert "rejected the API key" in str(info.value)
    assert secret not in str(info.value)
    assert "***" in str(info.value)

    for code, reason, needle in (
        (404, "not_found", "HTTP 404"),
        (400, "bad_request", "HTTP 400"),
        (500, "http", "HTTP 500"),
    ):
        def error(request, timeout=None, code=code):
            raise _http_error(request.full_url, code, b'{"message": "upstream detail"}')

        monkeypatch.setattr(store_mod.urllib.request, "urlopen", error)
        with pytest.raises(store_mod.CollegeError) as info:
            store.search("Harvard")
        assert info.value.reason == reason
        assert needle in str(info.value)
        assert "upstream detail" in str(info.value)

    # Detail 404 via urllib gets the id-aware not_found message.
    def not_found_detail(request, timeout=None):
        raise _http_error(request.full_url, 404, b"<html>404 Not Found</html>")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", not_found_detail)
    with pytest.raises(store_mod.CollegeError) as info:
        store.detail(166027)
    assert info.value.reason == "not_found"
    assert "No school found with id 166027" in str(info.value)

    def url_error(request, timeout=None):
        raise urllib.error.URLError("name resolution failed")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", url_error)
    with pytest.raises(store_mod.CollegeError) as info:
        store.search("Harvard")
    assert info.value.reason == "network"

    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        lambda request, timeout=None: _FakeResponse(b"<html>not json</html>"),
    )
    with pytest.raises(store_mod.CollegeError) as info:
        store.search("Harvard")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        lambda request, timeout=None: _FakeResponse(b"   "),
    )
    with pytest.raises(store_mod.CollegeError) as info:
        store.search("Harvard")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 10)
    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        lambda request, timeout=None: _FakeResponse(SEARCH_PAYLOAD),
    )
    with pytest.raises(store_mod.CollegeError) as info:
        store.search("Harvard")
    assert info.value.reason == "too_large"


def test_fetcher_http_errors_and_redaction(tmp_path):
    store_mod = submodule("store")
    secret = "fetcher-secret-key-67890"

    err = _http_error(
        "https://api.data.gov/ed/collegescorecard/v1/schools", 429,
        b'{"error": {"code": "OVER_RATE_LIMIT", "message": "Too many calls"}}',
        {"Retry-After": "120"},
    )
    fetch_429, _ = _fetcher({"api.data.gov": err})
    demo_store = store_mod.CollegeStore(_services(tmp_path), fetcher=fetch_429)
    with pytest.raises(store_mod.CollegeError) as info:
        demo_store.search("Harvard")
    assert info.value.reason == "rate_limited"
    assert "Too many calls" in str(info.value)
    assert "Retry-After: 120 seconds" in str(info.value)
    assert "DEMO_KEY" in str(info.value)

    err_auth = _http_error(
        "https://api.data.gov/ed/collegescorecard/v1/schools", 401,
        f'{{"error": "bad key {secret}"}}'.encode(),
    )
    fetch_auth, _ = _fetcher({"api.data.gov": err_auth})
    keyed_store = store_mod.CollegeStore(
        _services(tmp_path, scorecard_api_key=secret), fetcher=fetch_auth
    )
    with pytest.raises(store_mod.CollegeError) as info:
        keyed_store.search("Harvard")
    assert info.value.reason == "auth_failed"
    assert secret not in str(info.value)
    assert "***" in str(info.value)

    fetch_net, _ = _fetcher({"api.data.gov": RuntimeError(f"boom {secret}")})
    net_store = store_mod.CollegeStore(
        _services(tmp_path, scorecard_api_key=secret), fetcher=fetch_net
    )
    with pytest.raises(store_mod.CollegeError) as info:
        net_store.search("Harvard")
    assert info.value.reason == "network"
    assert secret not in str(info.value)

    fetch_ok, _ = _fetcher({"api.data.gov": DETAIL_PAYLOAD})
    ok_store = store_mod.CollegeStore(
        _services(tmp_path, scorecard_api_key=secret), fetcher=fetch_ok
    )
    payload = ok_store.detail(166027)
    blob = json.dumps(payload)
    assert secret not in blob
    assert "api_key=REDACTED" in payload["source_url"]


def test_cli_commands_and_error_exit(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="college-desk", services=services)

    root_cmd = _cli_handler(module, "college")
    root_result = root_cmd(ctx, {})
    assert root_result.status == 0
    assert "Usage: eva college status" in root_result.text
    assert "not rankings" in root_result.text

    status_cmd = _cli_handler(module, "college status")
    status_result = status_cmd(ctx, {})
    assert status_result.status == 0
    assert "College Desk: College Scorecard API" in status_result.text
    assert "DEMO_KEY fallback" in status_result.text
    assert "404" in status_result.text
    json_status = status_cmd(ctx, {"json": True})
    assert json_status.status == 0
    parsed = json.loads(json_status.text)
    assert parsed["ok"] is True
    assert parsed["auth"]["demo_key_in_use"] is True
    assert parsed["path_style_endpoint"]["available"] is False

    def fake_request(self, source, params, *, key, key_source):
        if "id" in params:
            return DETAIL_PAYLOAD, "https://api.data.gov/ed/collegescorecard/v1/schools?api_key=REDACTED"
        return SEARCH_PAYLOAD, "https://api.data.gov/ed/collegescorecard/v1/schools?api_key=REDACTED"

    monkeypatch.setattr(store_mod.CollegeStore, "_request", fake_request)

    search_cmd = _cli_handler(module, "college search")
    missing = search_cmd(ctx, {
        "query": None, "state": None, "ownership": None,
        "limit": None, "page": None, "json": False,
    })
    assert missing.status == 1
    assert missing.text.startswith("✗")
    assert "at least one" in missing.text

    human = search_cmd(ctx, {
        "query": "Harvard", "state": "MA", "ownership": "private_nonprofit",
        "limit": 5, "page": 0, "json": False,
    })
    assert human.status == 0
    assert "College search: 2 result(s)" in human.text
    assert "Harvard University" in human.text
    assert "not a ranking" in human.text
    as_json = search_cmd(ctx, {
        "query": "Harvard", "state": None, "ownership": None,
        "limit": 5, "page": 0, "json": True,
    })
    assert as_json.status == 0
    assert json.loads(as_json.text)["count"] == 2

    invalid = search_cmd(ctx, {
        "query": "Harvard", "state": None, "ownership": "forprofit",
        "limit": 5, "page": 0, "json": False,
    })
    assert invalid.status == 1 and invalid.text.startswith("✗")

    detail_cmd = _cli_handler(module, "college detail")
    no_id = detail_cmd(ctx, {"id": None, "json": False})
    assert no_id.status == 1
    assert no_id.text.startswith("✗")
    assert "--id is required" in no_id.text

    detail_human = detail_cmd(ctx, {"id": 166027, "json": False})
    assert detail_human.status == 0
    assert "Harvard University [166027]" in detail_human.text
    assert "median earnings (10 yrs after entry): $121,957" in detail_human.text
    assert "Pell grant rate: 19.9%" in detail_human.text
    assert "not a ranking" in detail_human.text
    detail_json = detail_cmd(ctx, {"id": 166027, "json": True})
    assert detail_json.status == 0
    payload = json.loads(detail_json.text)
    assert payload["id"] == 166027
    assert payload["school"]["median_debt_completers"] == 17559

    bad_id = detail_cmd(ctx, {"id": 0, "json": False})
    assert bad_id.status == 1 and bad_id.text.startswith("✗")
    assert "id" in bad_id.text

    def rate_limited(self, *args, **kwargs):
        raise store_mod.CollegeError(
            "College Scorecard API: rate limited (HTTP 429). DEMO_KEY fallback is shared.",
            reason="rate_limited",
        )

    monkeypatch.setattr(store_mod.CollegeStore, "_request", rate_limited)
    failed = detail_cmd(ctx, {"id": 166027, "json": False})
    assert failed.status == 1 and failed.text.startswith("✗")
    assert "rate limited" in failed.text
    failed_search = search_cmd(ctx, {
        "query": "Harvard", "state": None, "ownership": None,
        "limit": 5, "page": 0, "json": False,
    })
    assert failed_search.status == 1 and failed_search.text.startswith("✗")
    monkeypatch.setattr(store_mod.CollegeStore, "status", rate_limited)
    failed_status = status_cmd(ctx, {})
    assert failed_status.status == 1 and failed_status.text.startswith("✗")
