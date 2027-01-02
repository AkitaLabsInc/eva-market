"""Drug Desk edge cases: malformed upstream payloads, XML quirks, auth paths, CLI errors."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost

from drug_desk_test_support import load_package, submodule

SETID = "44658b84-a5e6-40ef-b95f-b50b4cd8e38e"
OTHER_SETID = "5dcafd3e-db3f-4abf-804e-1bd20f9cd2f7"


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="drug-desk",
    )


def _as_result(value, store_mod):
    if isinstance(value, store_mod.HttpResult):
        return value
    if isinstance(value, tuple) and len(value) == 3:
        status, headers, payload = value
        return store_mod.HttpResult(status, headers, _bytes(payload))
    return store_mod.HttpResult(200, {}, _bytes(value))


def _bytes(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(value).encode("utf-8")


def _fetcher(routes):
    calls = []
    store_mod = submodule("store")

    def fetch(method, url, headers, data):
        calls.append({"method": method, "url": url, "headers": dict(headers), "data": data})
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return _as_result(value(method, url, headers, data), store_mod)
                return _as_result(value, store_mod)
        raise AssertionError(f"unexpected request: {method} {url}")

    return fetch, calls


def _dailymed(rows, total=None):
    return {
        "data": rows,
        "metadata": {"total_elements": total if total is not None else len(rows)},
    }


def _hit(setid=SETID, title="DEMO DRUG [ACME]", published="Jan 01, 2027"):
    return {"setid": setid, "title": title, "published_date": published, "spl_version": 1}


def _spl(section_xml, *, title="Root title", manufacturer="Acme", effective="20260102", ns=True):
    xmlns = ' xmlns="urn:hl7-org:v3"' if ns else ""
    return (
        f'<document{xmlns}><title>{title}</title>'
        f'<effectiveTime value="{effective}"/>'
        "<author><assignedEntity><representedOrganization>"
        f"<name>{manufacturer}</name>"
        "</representedOrganization></assignedEntity></author>"
        "<component><structuredBody>"
        f"{section_xml}"
        "</structuredBody></component></document>"
    ).encode("utf-8")


def _sec(code, text="", nested=""):
    return (
        "<component><section>"
        f'<code code="{code}"/>'
        "<title>Heading</title>"
        f"<text><paragraph>{text}</paragraph></text>"
        f"{nested}"
        "</section></component>"
    )


def _shortage_row(**overrides):
    row = {"id": 7, "brand_name": "DEMO", "company_name": "ACME", "status": "active_confirmed"}
    row.update(overrides)
    return row


def test_dpd_tolerates_dict_single_row_junk_and_missing_fields(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(
        {
            "drugproduct/": [
                {"brand_name": ""},  # neither name nor din -> skipped
                "junk",
                {
                    "drug_code": "12",
                    "brand_name": "  SINGLE   DRUG ",
                    "drug_identification_number": "02230711",
                    "company_name": None,
                    "descriptor": "",
                },
            ]
        }
    )
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)
    result = store.search("single", source="canada")
    assert result["count"] == 1
    row = result["results"][0]
    assert row["name"] == "SINGLE DRUG"
    assert row["drug_code"] == 12
    assert row["company"] is None
    assert row["descriptor"] is None

    fetch2, _ = _fetcher({"drugproduct/": {"brand_name": "ONE ROW", "drug_code": 5}})
    single = store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).search(
        "one", source="canada"
    )
    assert single["count"] == 1 and single["results"][0]["name"] == "ONE ROW"

    fetch3, _ = _fetcher({"drugproduct/": "not a list"})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch3).search(
            "x", source="canada"
        )
    assert excinfo.value.reason == "bad_upstream_response"


def test_dailymed_bad_payload_title_without_bracket_and_missing_metadata(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher({"spls.json": {"data": "nope"}})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch).search("x", source="us")
    assert excinfo.value.reason == "bad_upstream_response"

    fetch2, _ = _fetcher(
        {
            "spls.json": {
                "data": [
                    _hit(setid="", title="NO SETID"),
                    _hit(title="SIMPLE DRUG", published=None),
                    {"title": "NO SETID EITHER"},
                ]
            }
        }
    )
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).search(
        "simple", source="us"
    )
    assert result["count"] == 1
    assert result["results"][0]["name"] == "SIMPLE DRUG"
    assert result["results"][0]["company"] is None
    assert result["results"][0]["published_date"] is None
    assert result["totals"]["us-dailymed"] is None  # metadata had no total_elements


def test_search_all_both_sources_failing_reports_first_reason(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(
        {
            "drugproduct/": store_mod.DrugError("Health Canada DPD: HTTP 503", reason="http", status=503),
            "spls.json": store_mod.DrugError("DailyMed: network error (URLError)", reason="network"),
        }
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch).search("metformin")
    assert excinfo.value.reason == "http"
    assert "Health Canada DPD" in str(excinfo.value)
    assert "DailyMed" in str(excinfo.value)

    # The reverse order (US failing, Canada working) keeps Canada's hits.
    fetch2, _ = _fetcher(
        {
            "drugproduct/": [{"brand_name": "APO-METFORMIN", "drug_identification_number": "02167786"}],
            "spls.json": store_mod.DrugError("DailyMed: HTTP 500", reason="http", status=500),
        }
    )
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).search("metformin")
    assert result["count"] == 1
    assert result["results"][0]["source"] == "canada-dpd"
    assert result["errors"][0]["source"] == "us-dailymed"


def test_label_xml_namespaceless_nested_sections_and_missing_sections(tmp_path):
    store_mod = submodule("store")
    nested = _sec("42229-5", "5.1 Nested warning detail.")
    xml = _spl(
        _sec("43685-7", "", nested=nested) + _sec("34067-9", "1 INDICATIONS AND USAGE Uses."),
        ns=False,
        title="T" * 400,
    )
    fetch, _ = _fetcher({"spls.json": _dailymed([_hit()]), f"spls/{SETID}.xml": xml})
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch).label(
        query="demo", setid=SETID
    )
    assert result["section_keys"] == ["indications_and_usage", "warnings_and_cautions"]
    assert "5.1 Nested warning detail." in result["sections"]["warnings_and_cautions"]
    assert len(result["title"]) <= 400  # title comes from the search hit
    assert result["truncated"] is False

    # No curated sections at all: empty sections and no uses_short.
    xml_empty = _spl(_sec("99999-9", "uninteresting"))
    fetch2, _ = _fetcher(
        {"spls.json": _dailymed([_hit()]), f"spls/{SETID}.xml": xml_empty}
    )
    result2 = store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).label(query="demo")
    assert result2["sections"] == {}
    assert result2["section_keys"] == []
    assert result2["uses_short"] is None

    # Malformed XML.
    fetch3, _ = _fetcher(
        {"spls.json": _dailymed([_hit()]), f"spls/{SETID}.xml": "<document><broken"}
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch3).label(query="demo")
    assert excinfo.value.reason == "bad_upstream_response"


def test_label_total_cap_and_long_sections(tmp_path):
    store_mod = submodule("store")
    # Six curated sections x 1500 chars => total cap 6000 must cut the last one.
    codes = ["34066-1", "34067-9", "34070-3", "43685-7", "34084-4", "34073-7"]
    section_xml = "".join(_sec(code, chr(65 + i) * 2000) for i, code in enumerate(codes))
    xml = _spl(section_xml)
    fetch, _ = _fetcher({"spls.json": _dailymed([_hit()]), f"spls/{SETID}.xml": xml})
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch).label(query="demo")
    assert result["truncated"] is True
    total = sum(len(v) for v in result["sections"].values())
    assert total == 6000
    assert len(result["sections"]) == 4  # 4 x 1500 fills the total cap exactly
    assert all(len(v) <= 1500 for v in result["sections"].values())
    assert result["section_keys"][-1] == "warnings_and_cautions"


def test_label_lookup_failures(tmp_path):
    store_mod = submodule("store")
    # Search endpoint 404 -> not_found for the query path.
    fetch, _ = _fetcher({"spls.json": (404, {}, {"error": "gone"})})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch).label(query="demo")
    assert excinfo.value.reason == "not_found"

    # Empty search result -> not_found.
    fetch2, _ = _fetcher({"spls.json": _dailymed([], total=0)})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).label(query="demo")
    assert excinfo.value.reason == "not_found"
    assert "demo" in str(excinfo.value)

    # setid metadata exists but the XML is 404 -> not_found.
    fetch3, _ = _fetcher(
        {
            "spls.json": _dailymed([_hit()]),
            f"spls/{SETID}.xml": (404, {}, b""),
        }
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch3).label(setid=SETID)
    assert excinfo.value.reason == "not_found"

    # setid metadata lookup network failure propagates as network.
    fetch4, _ = _fetcher(
        {"spls.json": store_mod.DrugError("DailyMed: network error", reason="network")}
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch4).label(setid=SETID)
    assert excinfo.value.reason == "network"

    # Query limit is clamped and setid uppercase is normalized.
    fetch5, calls5 = _fetcher(
        {
            "spls.json": _dailymed([_hit()]),
            f"spls/{SETID}.xml": _spl(_sec("34067-9", "Uses.")),
        }
    )
    store5 = store_mod.DrugStore(_services(tmp_path), fetcher=fetch5)
    store5.label(query="demo", limit=99)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls5[0]["url"]).query)
    assert query["pagesize"] == ["10"]


def test_shortages_error_object_and_rate_limit(tmp_path):
    store_mod = submodule("store")
    base = {"shortages_api_email": "a@b.ca", "shortages_api_password": "pw"}
    login = (200, {"auth-token": "tok"}, {"user": {}})

    fetch, _ = _fetcher(
        {
            "/api/v1/login": login,
            "/api/v1/search": {"error": {"en": "Invalid parameters", "fr": "Paramètres invalides"}},
        }
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path, **base), fetcher=fetch).shortages()
    assert "Invalid parameters" in str(excinfo.value)
    assert excinfo.value.reason == "bad_upstream_response"

    fetch2, _ = _fetcher(
        {"/api/v1/login": login, "/api/v1/search": {"error": {"fr": "Seulement en français"}}}
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path, **base), fetcher=fetch2).shortages()
    assert "Seulement en français" in str(excinfo.value)

    fetch3, _ = _fetcher(
        {"/api/v1/login": login, "/api/v1/search": (429, {}, {"error": {"en": "slow down"}})}
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path, **base), fetcher=fetch3).shortages()
    assert excinfo.value.reason == "rate_limited"

    fetch4, _ = _fetcher({"/api/v1/login": login, "/api/v1/search": {"data": []}})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path, **base), fetcher=fetch4).shortages(query="zzz")
    assert excinfo.value.reason == "not_found"
    assert "zzz" in str(excinfo.value)

    fetch5, _ = _fetcher({"/api/v1/login": login, "/api/v1/search": {"data": "nope"}})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path, **base), fetcher=fetch5).shortages()
    assert excinfo.value.reason == "bad_upstream_response"


def test_shortages_login_400_and_network_are_distinct(tmp_path):
    store_mod = submodule("store")
    base = {"shortages_api_email": "a@b.ca", "shortages_api_password": "pw"}

    fetch, _ = _fetcher({"/api/v1/login": (400, {}, {"error": {"en": "Bad credentials"}})})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path, **base), fetcher=fetch).shortages()
    assert excinfo.value.reason == "auth_failed"
    assert "pw" not in str(excinfo.value)

    fetch2, _ = _fetcher(
        {"/api/v1/login": store_mod.DrugError("network down", reason="network")}
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path, **base), fetcher=fetch2).shortages()
    assert excinfo.value.reason == "network"


def test_shortages_prefers_settings_password_over_environment(tmp_path):
    store_mod = submodule("store")
    seen = {}
    fetch, _ = _fetcher(
        {
            "/api/v1/login": lambda method, url, headers, data: (
                seen.update(data=data) or (200, {"auth-token": "tok"}, {"user": {}})
            ),
            "/api/v1/search": {"data": [_shortage_row()]},
        }
    )
    services = FakeServices(
        profile_home=tmp_path,
        settings={
            "shortages_api_email": "a@b.ca",
            "shortages_api_password": "setting-pw",
        },
        secrets={"DRUG_DESK_SHORTAGES_PASSWORD": "env-pw"},
    ).to_services()
    store = store_mod.DrugStore(services, fetcher=fetch)
    status = store.status()
    assert status["sources"]["canada_shortages"]["credential_source"] == "settings"
    assert "setting-pw" not in json.dumps(status)
    assert "env-pw" not in json.dumps(status)
    store.shortages()
    assert b"setting-pw" in seen["data"]
    assert b"env-pw" not in seen["data"]


def test_interactions_dedupe_comma_string_and_query_sanitizing(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "rxcui.json": {"idGroup": {"rxnormId": ["11289"]}},
            "api.fda.gov": {
                "results": [
                    {
                        "set_id": SETID,
                        "drug_interactions": ["<p>7 DRUG INTERACTIONS &amp; bleeding risk.</p>"],
                        "openfda": {"spl_set_id": [SETID]},
                    }
                ]
            },
        }
    )
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)
    result = store.interactions(names="warfarin, warfarin, ibuprofen")
    assert result["drugs"] == [
        {"input": "warfarin", "name": "warfarin", "rxcui": "11289", "resolved": True},
        {"input": "ibuprofen", "name": "ibuprofen", "rxcui": "11289", "resolved": True},
    ]
    assert result["interactions"][0]["description"] == (
        "7 DRUG INTERACTIONS & bleeding risk."
    )

    # Quotes and backslashes in a name cannot break out of the openFDA search term.
    fetch2, calls2 = _fetcher(
        {
            "rxcui.json": {"idGroup": {}},
            "api.fda.gov": {"results": []},
        }
    )
    store2 = store_mod.DrugStore(_services(tmp_path), fetcher=fetch2)
    with pytest.raises(store_mod.DrugError):
        store2.interactions(names=['war"farin', "ibu\\profen"])
    openfda_urls = [call["url"] for call in calls2 if "api.fda.gov" in call["url"]]
    assert len(openfda_urls) == 2
    decoded = [urllib.parse.unquote_plus(url) for url in openfda_urls]
    assert 'generic_name:"war farin"' in decoded[0]
    assert any('generic_name:"ibu profen"' in item for item in decoded)
    assert all("\\" not in item for item in decoded)


def test_interactions_label_without_section_and_list_payload(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(
        {
            "rxcui.json": {"idGroup": {"rxnormId": ["11289"]}},
            "api.fda.gov": {
                "results": [
                    {"set_id": "a", "openfda": {}},
                    {"set_id": "b", "openfda": {}, "drug_interactions": []},
                ]
            },
        }
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch).interactions(
            names=["warfarin", "ibuprofen"]
        )
    assert excinfo.value.reason == "not_found"
    assert "No Drug Interactions label text" in str(excinfo.value)

    # drug_interactions_table fallback is used when drug_interactions is absent.
    fetch2, _ = _fetcher(
        {
            "rxcui.json": {"idGroup": {"rxnormId": ["11289"]}},
            "api.fda.gov": {
                "results": [
                    {
                        "set_id": SETID,
                        "drug_interactions_table": ["<b>Table</b> interaction text"],
                        "openfda": {"spl_set_id": [SETID]},
                    }
                ]
            },
        }
    )
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).interactions(
        names=["warfarin", "ibuprofen"]
    )
    assert result["interactions"][0]["description"] == "Table interaction text"


def test_interactions_lists_multiple_rxcui_candidates(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(
        {
            "rxcui.json": lambda method, url, headers, data: (
                {"idGroup": {"rxnormId": ["11289", "11290", "11291"]}}
                if "warfarin" in url
                else {"idGroup": {"rxnormId": ["5640"]}}
            ),
            "api.fda.gov": {
                "results": [
                    {"set_id": SETID, "drug_interactions": "Text.", "openfda": {}}
                ]
            },
        }
    )
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch).interactions(
        names=["warfarin", "ibuprofen"]
    )
    assert result["drugs"][0]["rxcui"] == "11289"
    assert result["drugs"][0]["rxcui_candidates"] == ["11289", "11290", "11291"]
    assert "rxcui_candidates" not in result["drugs"][1]


def test_interactions_rxnorm_failure_does_not_block_openfda(tmp_path):
    store_mod = submodule("store")

    def rxnorm(method, url, headers, data):
        raise store_mod.DrugError("RxNorm: network error (URLError)", reason="network")

    fetch, _ = _fetcher(
        {
            "rxcui.json": rxnorm,
            "api.fda.gov": {
                "results": [
                    {"set_id": SETID, "drug_interactions": "Text.", "openfda": {}}
                ]
            },
        }
    )
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch).interactions(
        names=["warfarin", "ibuprofen"]
    )
    assert len(result["interactions"]) == 2
    assert all(item["rxcui"] is None for item in result["interactions"])
    assert result["drugs"][0]["resolved"] is False
    assert len(result["errors"]) == 2
    assert result["errors"][0]["stage"] == "rxnorm"


def test_interactions_rxcui_unresolved_and_long_names(tmp_path):
    store_mod = submodule("store")
    fetch, _ = _fetcher(
        {
            "properties.json": lambda method, url, headers, data: (
                {"properties": {"name": "warfarin"}}
                if "/rxcui/11289/" in url
                else (404, {}, b"")
            ),
            "api.fda.gov": {
                "results": [
                    {"set_id": SETID, "drug_interactions": "Text.", "openfda": {}}
                ]
            },
        }
    )
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch).interactions(
        rxcuis=["11289", "999999"]
    )
    assert result["drugs"][1] == {
        "input": "999999",
        "name": None,
        "rxcui": "999999",
        "resolved": False,
    }
    assert result["missing"] == [
        {"drug": "999999", "rxcui": "999999", "reason": "rxnorm_name_unresolved"}
    ]
    assert len(result["interactions"]) == 1

    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch).interactions(
            names=["a" * 129, "b"]
        )
    assert excinfo.value.reason == "invalid_input"


def test_status_clamps_settings(tmp_path):
    store_mod = submodule("store")
    services = _services(
        tmp_path,
        request_timeout_seconds=0,
        default_search_limit=999,
        shortages_api_email="   ",
        shortages_api_password="   ",
    )
    status = store_mod.DrugStore(services).status()
    assert status["timeout_seconds"] == 1.0
    assert status["settings"]["default_search_limit"] == 25
    assert status["sources"]["canada_shortages"]["configured"] is False


def test_tool_interactions_and_status_toolerror_paths(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    err = tools_mod.interactions(
        services, tools_mod.DrugInteractionsParams(names=["only-one"])
    )
    assert isinstance(err, ToolError)
    assert err.details["reason"] == "invalid_input"

    err2 = tools_mod.interactions(
        services, tools_mod.DrugInteractionsParams(rxcuis=["abc", "11289"])
    )
    assert isinstance(err2, ToolError)
    assert err2.details["reason"] == "invalid_cui"

    # An unexpected exception inside the store is converted, never raised.
    def boom(self):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(store_mod.DrugStore, "status", boom)
    err3 = tools_mod.status(services)
    assert isinstance(err3, ToolError)
    assert err3.details["reason"] == "error"
    assert "RuntimeError" in err3.message


def test_cli_error_paths_and_formatters(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(url)
        decoded = urllib.parse.unquote(url)
        if "/api/v1/login" in url:
            return _FakeResponse({"user": {}}, headers={"auth-token": "tok"})
        if "api/v1/search" in url:
            return _FakeResponse(
                {"total": 2, "limit": 20, "offset": 0, "page": 1, "total_pages": 1,
                 "data": [_shortage_row()]}
            )
        if "rxcui.json" in url:
            return _FakeResponse({"idGroup": {"rxnormId": ["11289"]}})
        if "api.fda.gov" in url:
            if "warfarin" in decoded:
                return _FakeResponse(
                    {"results": [_fda_row("7 DRUG INTERACTIONS long text " + "x " * 400)]}
                )
            return _FakeResponse({"results": []})
        if "spls.json" in url:
            return _FakeResponse({"data": [], "metadata": {"total_elements": 0}})
        if "drugproduct/" in url:
            raise urllib.error.URLError("dpd down")
        raise AssertionError(url)

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        both = host.run_command(
            "drug interactions", ["--names", "warfarin,ibuprofen", "--rxcuis", "11289,5640"]
        )
        assert both.status == 1 and both.text.startswith("✗")
        assert "either rxcuis or names" in both.text

        alone = host.run_command("drug interactions", ["--names", "onlyone"])
        assert alone.status == 1 and "At least 2" in alone.text

        no_args = host.run_command("drug label")
        assert no_args.status == 1 and "query" in no_args.text

        bad_setid = host.run_command("drug label", ["--setid", "nope"])
        assert bad_setid.status == 1 and "setid" in bad_setid.text

        missing_label = host.run_command("drug label", ["zzz"])
        assert missing_label.status == 1 and missing_label.text.startswith("✗")
        assert "not found" in missing_label.text.lower() or "No drug label" in missing_label.text

        dpd_down = host.run_command("drug search", ["metformin", "--source", "canada"])
        assert dpd_down.status == 1 and dpd_down.text.startswith("✗")
        assert "network" in dpd_down.text.lower()

        partial = host.run_command("drug search", ["metformin", "--source", "all", "--json"])
        assert partial.status == 1  # canada fails; us has no hits -> not_found error

        inter = host.run_command("drug interactions", ["--names", "warfarin,ibuprofen"])
        assert inter.status == 0
        assert "Interaction label text (not a pairwise checker)" in inter.text
        assert "missing: ibuprofen" in inter.text

    host2 = _host(tmp_path, shortages_api_email="a@b.ca", shortages_api_password="pw")
    with host2:
        text = host2.run_command("drug shortages", ["metformin"])
        assert text.status == 0
        assert "1 shown of 2" in text.text
        assert "DEMO" in text.text
        json_out = host2.run_command("drug shortages", ["--json"])
        assert json_out.status == 0
        assert json.loads(json_out.text)["count"] == 1


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None, headers=None, status=200):
        self._body = raw if raw is not None else _bytes(payload)
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fda_row(interactions):
    return {
        "set_id": SETID,
        "drug_interactions": interactions,
        "openfda": {"spl_set_id": [SETID]},
    }


def test_decode_gzip_failure_and_fetcher_exception(tmp_path):
    store_mod = submodule("store")
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod._decode_json("test", b"\x1f\x8bnot really gzip")
    assert excinfo.value.reason == "bad_upstream_response"

    def broken(method, url, headers, data):
        raise RuntimeError("transport exploded")

    store = store_mod.DrugStore(_services(tmp_path), fetcher=broken)
    with pytest.raises(store_mod.DrugError) as excinfo:
        store.search("metformin", source="us")
    assert excinfo.value.reason == "network"
    assert "RuntimeError" in str(excinfo.value)
