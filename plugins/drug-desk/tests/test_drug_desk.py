"""Drug Desk: DPD, DailyMed, shortages, RxNorm/openFDA interactions and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from drug_desk_test_support import ROOT, load_package, submodule

USER_AGENT = "Eva Drug Desk/0.1 (contact@example.invalid)"
SETID = "44658b84-a5e6-40ef-b95f-b50b4cd8e38e"


# -- helpers --------------------------------------------------------------------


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
        return store_mod.HttpResult(status, headers, _body_bytes(payload))
    return store_mod.HttpResult(200, {}, _body_bytes(value))


def _body_bytes(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(value).encode("utf-8")


def _fetcher(routes):
    calls = []
    store_mod = submodule("store")

    def fetch(method, url, headers, data):
        calls.append(
            {"method": method, "url": url, "headers": dict(headers), "data": data}
        )
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return _as_result(value(method, url, headers, data), store_mod)
                return _as_result(value, store_mod)
        raise AssertionError(f"unexpected request: {method} {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None, headers=None, status=200):
        self._body = raw if raw is not None else _body_bytes(payload)
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_urlopen(monkeypatch, routes):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(
            {
                "url": url,
                "method": request.get_method(),
                "headers": {k: v for k, v in request.header_items()},
                "data": request.data,
                "timeout": timeout,
            }
        )
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if isinstance(value, tuple) and len(value) == 3:
                    status, headers, payload = value
                    if status >= 400:
                        raise urllib.error.HTTPError(
                            url, status, "error", headers, None
                        )
                    return _FakeResponse(payload, headers=headers, status=status)
                if isinstance(value, dict) and set(value) == {"raw"}:
                    return _FakeResponse(raw=value["raw"])
                return _FakeResponse(value)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    return captured


def _dpd_row(**overrides):
    row = {
        "drug_code": 49973,
        "class_name": "Human",
        "drug_identification_number": "02230711",
        "brand_name": "LIPITOR",
        "descriptor": "",
        "number_of_ais": "1",
        "ai_group_no": "0133055001",
        "company_name": "BGP PHARMA ULC",
        "last_update_date": "2025-08-21",
    }
    row.update(overrides)
    return row


def _dailymed_payload(rows=None, total=None, pagesize=3):
    if rows is None:
        rows = [
            {
                "spl_version": 1,
                "published_date": "Jan 01, 2027",
                "title": (
                    "SITAGLIPTIN AND METFORMIN HYDROCHLORIDE (SITAGLIPTIN AND "
                    "METFORMIN HYDROCHLORIDE) TABLET, FILM COATED "
                    "[CAMBER PHARMACEUTICALS, INC.]"
                ),
                "setid": SETID,
            },
            {
                "spl_version": 2,
                "published_date": "Dec 01, 2026",
                "title": "METFORMIN HYDROCHLORIDE TABLET [ACME PHARMA]",
                "setid": "5dcafd3e-db3f-4abf-804e-1bd20f9cd2f7",
            },
        ]
    payload = {
        "data": rows,
        "metadata": {
            "db_published_date": "Jan 01, 2027 09:00:38PM EST",
            "elements_per_page": pagesize,
            "total_elements": total if total is not None else len(rows),
            "total_pages": 1,
            "current_page": 1,
        },
    }
    return payload


def _spl_xml(
    sections=None,
    *,
    title="These highlights do not include all the information needed to use DEMO DRUG safely.",
    manufacturer="Acme Pharma Inc.",
    effective="20260115",
    namespace="urn:hl7-org:v3",
    extra="",
):
    if sections is None:
        sections = [
            ("34066-1", "WARNING: SERIOUS RISK. " + "boxed " * 20),
            ("34067-9", "1 INDICATIONS AND USAGE Demo drug is indicated for demo use."),
            ("34070-3", "4 CONTRAINDICATIONS None."),
            ("43685-7", "5 WARNINGS AND PRECAUTIONS " + "warning " * 40),
            ("34084-4", "6 ADVERSE REACTIONS " + "adverse " * 40),
            ("34073-7", "7 DRUG INTERACTIONS " + "interaction " * 30),
            ("34068-7", "2 DOSAGE AND ADMINISTRATION Take 1 tablet daily."),
            ("34069-5", "16 HOW SUPPLIED Bottle of 30."),
        ]
    ns = f' xmlns="{namespace}"' if namespace else ""
    parts = []
    for code, text in sections:
        parts.append(
            "<component><section>"
            f'<code code="{code}" displayName="section"/>'
            "<title>Section</title>"
            f"<text><paragraph>{text}</paragraph></text>"
            "</section></component>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<document{ns}>"
        f"<title>{title}</title>"
        f'<effectiveTime value="{effective}"/>'
        '<setId root="x"/>'
        "<author><assignedEntity><representedOrganization>"
        f"<name>{manufacturer}</name>"
        "</representedOrganization></assignedEntity></author>"
        "<component><structuredBody>"
        + "".join(parts)
        + extra
        + "</structuredBody></component>"
        "</document>"
    ).encode("utf-8")


def _rxcui_lookup(cui="11289"):
    return {"idGroup": {"rxnormId": [cui]}}


def _openfda_payload(rows):
    return {"meta": {"results": {"total": len(rows)}}, "results": rows}


def _fda_label(name="warfarin", *, interactions=None, setid=SETID):
    row = {
        "id": "label-id",
        "set_id": setid,
        "openfda": {
            "brand_name": [name.title()],
            "generic_name": [name.upper()],
            "spl_set_id": [setid],
        },
    }
    if interactions is not None:
        row["drug_interactions"] = interactions
    return row


# -- tests ----------------------------------------------------------------------


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "drug_interactions",
        "drug_label",
        "drug_search",
        "drug_shortages",
        "drug_status",
    ]
    assert all(tool.toolset == "drug-desk" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: drug-desk" in text
    assert "label: Drug Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "  default_search_limit:" in text
    assert "  shortages_api_email:" in text
    assert "  shortages_api_password:" in text
    assert "DRUG_DESK_SHORTAGES_PASSWORD" in text
    assert "health-products.canada.ca" in text
    assert "dailymed.nlm.nih.gov" in text
    assert "rxnav.nlm.nih.gov" in text
    assert "api.fda.gov" in text
    assert "healthproductshortages.ca" in text
    assert "not medical advice" in text.lower()
    assert "no dosing advice" in text.lower()
    assert "no telemetry" in text.lower()
    assert "drugshortagescanada.ca" in text  # records the retired host
    assert "404" in text  # records the retired RxNav interaction endpoint

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "drug",
        "drug interactions",
        "drug label",
        "drug search",
        "drug shortages",
        "drug status",
    ]
    # The CLI must not have fallen back to a different root name.
    assert not any(name.startswith("drug-desk") for name in cli_names)


def test_status_is_offline_and_never_leaks_credentials(tmp_path):
    store_mod = submodule("store")
    called = []

    def fetch(*args, **kwargs):
        called.append(args)
        raise AssertionError("status must not use the network")

    with_secret = FakeServices(
        profile_home=tmp_path,
        settings={"shortages_api_email": "ops@example.ca"},
        secrets={"DRUG_DESK_SHORTAGES_PASSWORD": "hunter2-secret"},
    ).to_services()
    result = store_mod.DrugStore(with_secret, fetcher=fetch).status()
    assert called == []
    assert result["ok"] is True and result["plugin"] == "drug-desk"
    assert result["version"] == "0.1.0"
    assert set(result["keyless_sources"]) == {
        "canada-dpd",
        "us-dailymed",
        "rxnorm",
        "openfda",
    }
    assert result["auth_required_sources"] == ["canada-shortages"]
    assert result["countries"] == ["Canada", "United States"]
    assert result["sources"]["canada_dpd"]["base_url"] == (
        "https://health-products.canada.ca/api/drug/"
    )
    assert result["sources"]["us_dailymed"]["endpoints"]["detail"] == "spls/{setid}.xml"
    assert result["sources"]["canada_shortages"]["configured"] is True
    assert result["sources"]["canada_shortages"]["credential_source"] == "environment"
    assert result["settings"]["shortages_credentials_configured"] is True
    assert result["timeout_seconds"] == 15.0

    blob = json.dumps(result)
    assert "hunter2-secret" not in blob
    assert "ops@example.ca" not in blob
    assert any("not medical advice" in line.lower() for line in result["disclaimers"])
    assert any("no dosing advice" in line.lower() for line in result["disclaimers"])
    assert any("2024-01-02" in note for note in result["notes"])
    assert any("404" in note for note in result["notes"])
    assert any("retired" in note.lower() for note in result["notes"])

    # Default settings: nothing configured, settings honour overrides.
    services = _services(tmp_path, request_timeout_seconds=7, default_search_limit=4)
    flat = store_mod.DrugStore(services, fetcher=fetch).status()
    assert flat["sources"]["canada_shortages"]["configured"] is False
    assert flat["sources"]["canada_shortages"]["credential_source"] is None
    assert flat["timeout_seconds"] == 7.0
    assert flat["settings"]["default_search_limit"] == 4


def test_search_canada_by_din_and_brand(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"drugproduct/": [_dpd_row()]})
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)

    din = store.search(" 02230711 ", source="canada")
    assert din["source"] == "canada"
    assert din["count"] == 1
    row = din["results"][0]
    assert row["name"] == "LIPITOR"
    assert row["din"] == "02230711"
    assert row["company"] == "BGP PHARMA ULC"
    assert row["drug_code"] == 49973
    assert row["class_name"] == "Human"
    assert row["ingredient"] is None and row["status"] is None
    assert row["source"] == "canada-dpd"
    assert "din=02230711" in row["source_url"]
    assert "type=json" in row["source_url"]
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["url"]).query)
    assert query == {"din": ["02230711"], "lang": ["en"], "type": ["json"]}

    brand = store.search("metformin", source="canada", limit=2)
    assert brand["count"] == 1
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1]["url"]).query)
    assert query["brandname"] == ["metformin"]
    assert "pagesize" not in query  # DPD is not a paged search
    assert "/api/drug/drugproduct/?" in calls[1]["url"]


def test_search_us_normalizes_title_and_uses_paging(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"spls.json": _dailymed_payload(total=566)})
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)

    result = store.search("metformin", source="us", limit=2)
    assert result["source"] == "us"
    assert result["count"] == 2
    assert result["totals"]["us-dailymed"] == 566
    first = result["results"][0]
    assert first["name"] == (
        "SITAGLIPTIN AND METFORMIN HYDROCHLORIDE (SITAGLIPTIN AND "
        "METFORMIN HYDROCHLORIDE) TABLET, FILM COATED"
    )
    assert first["company"] == "CAMBER PHARMACEUTICALS, INC."
    assert first["setid"] == SETID
    assert first["source"] == "us-dailymed"
    assert first["source_url"] == (
        "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=" + SETID
    )
    assert first["din"] is None and first["status"] is None
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["url"]).query)
    assert query == {"drug_name": ["metformin"], "pagesize": ["2"], "page": ["1"]}


def test_search_all_survives_one_source_failing(tmp_path):
    store_mod = submodule("store")

    def dpd_down(method, url, headers, data):
        raise store_mod.DrugError("canada-dpd: network error (URLError)", reason="network")

    fetch, calls = _fetcher(
        {"drugproduct/": dpd_down, "spls.json": _dailymed_payload()}
    )
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)

    result = store.search("metformin", source="all", limit=3)
    assert result["count"] == 2
    assert result["source_counts"] == {"us-dailymed": 2}
    assert len(result["errors"]) == 1
    assert result["errors"][0]["source"] == "canada-dpd"
    assert result["errors"][0]["reason"] == "network"
    assert all(row["source"] == "us-dailymed" for row in result["results"])

    # source=canada must surface the failure as a ToolError instead of an empty answer.
    with pytest.raises(store_mod.DrugError) as excinfo:
        store.search("metformin", source="canada")
    assert excinfo.value.reason == "network"


def test_search_all_interleaves_sources_and_din_skips_us(tmp_path):
    store_mod = submodule("store")
    dpd_rows = [_dpd_row(), _dpd_row(drug_code=2, drug_identification_number="02230713")]
    fetch, calls = _fetcher(
        {"drugproduct/": dpd_rows, "spls.json": _dailymed_payload(total=9)}
    )
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)

    result = store.search("Lipitor", source="all", limit=4)
    assert [row["source"] for row in result["results"]] == [
        "canada-dpd",
        "us-dailymed",
        "canada-dpd",
        "us-dailymed",
    ]
    assert result["source_counts"] == {"canada-dpd": 2, "us-dailymed": 2}
    assert result["errors"] == []

    # 8-digit DIN: source=all only asks DPD and explains why DailyMed was skipped.
    fetch2, calls2 = _fetcher({"drugproduct/": [_dpd_row()]})
    store2 = store_mod.DrugStore(_services(tmp_path), fetcher=fetch2)
    din = store2.search("02230711", source="all")
    assert din["source_counts"] == {"canada-dpd": 1}
    assert "DIN" in din["note"] and "DailyMed" in din["note"]
    assert len(calls2) == 1


def test_search_not_found_and_validation(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "drugproduct/": [],
            "spls.json": _dailymed_payload(rows=[], total=0),
        }
    )
    services = _services(tmp_path, default_search_limit=10)
    store = store_mod.DrugStore(services, fetcher=fetch)

    with pytest.raises(store_mod.DrugError) as excinfo:
        store.search("   ")
    assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.DrugError) as excinfo:
        store.search("x" * 129)
    assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.DrugError) as excinfo:
        store.search("metformin", source="global")
    assert excinfo.value.reason == "invalid_source"
    with pytest.raises(store_mod.DrugError) as excinfo:
        store.search("zzznotadrug")
    assert excinfo.value.reason == "not_found"
    assert calls  # the empty result came from both sources

    # limit clamping: 0 -> 1, 999 -> 25, omitted -> default_search_limit
    fetch2, calls2 = _fetcher({"spls.json": _dailymed_payload(total=2)})
    store2 = store_mod.DrugStore(services, fetcher=fetch2)
    store2.search("metformin", source="us", limit=0)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls2[-1]["url"]).query)
    assert query["pagesize"] == ["1"]
    store2.search("metformin", source="us", limit=999)
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls2[-1]["url"]).query)
    assert query["pagesize"] == ["25"]
    store2.search("metformin", source="us")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls2[-1]["url"]).query)
    assert query["pagesize"] == ["10"]


def test_label_query_returns_top_match_sections_and_caps(tmp_path):
    store_mod = submodule("store")
    long_warning = "warning " * 400  # 3200 chars -> capped at 1500
    long_adverse = "adverse " * 400
    long_interaction = "interaction " * 300
    xml = _spl_xml(
        [
            ("34066-1", "WARNING: SERIOUS RISK. " + "boxed " * 30),
            ("34067-9", "1 INDICATIONS AND USAGE Demo drug is indicated for demo use."),
            ("34070-3", "4 CONTRAINDICATIONS None."),
            ("43685-7", "5 WARNINGS AND PRECAUTIONS " + long_warning),
            ("34084-4", "6 ADVERSE REACTIONS " + long_adverse),
            ("34073-7", "7 DRUG INTERACTIONS " + long_interaction),
            ("34068-7", "2 DOSAGE AND ADMINISTRATION Take 1 tablet daily."),
            ("42229-5", "Unclassified nested section should be ignored."),
            ("34069-5", "16 HOW SUPPLIED Bottle of 30."),
        ]
    )
    fetch, calls = _fetcher(
        {
            "spls.json": _dailymed_payload(total=12),
            f"spls/{SETID}.xml": xml,
        }
    )
    services = _services(tmp_path)
    store = store_mod.DrugStore(services, fetcher=fetch)

    result = store.label(query="metformin", limit=2)
    assert result["ok"] is True
    assert result["query"] == "metformin"
    assert result["setid"] == SETID
    assert result["title"].endswith("[CAMBER PHARMACEUTICALS, INC.]")
    assert result["manufacturer"] == "Acme Pharma Inc."
    assert result["effective_date"] == "2026-01-15"
    assert result["uses_short"].startswith("1 INDICATIONS AND USAGE Demo drug")
    assert result["section_keys"] == [
        "boxed_warning",
        "indications_and_usage",
        "contraindications",
        "warnings_and_cautions",
        "adverse_reactions",
        "drug_interactions",
        "how_supplied",
    ]
    assert "dosage_and_administration" not in result["sections"]
    assert "unclassified_nested" not in result["sections"]
    assert len(result["sections"]["warnings_and_cautions"]) <= 1500
    assert result["sections"]["warnings_and_cautions"].endswith("…")
    assert len(result["sections"]["adverse_reactions"]) <= 1500
    assert len(result["sections"]["drug_interactions"]) <= 1500
    assert sum(len(v) for v in result["sections"].values()) <= 6000
    assert result["truncated"] is True
    assert result["match_count"] == 12
    assert len(result["matches"]) == 2  # DailyMed page size == requested limit
    assert result["url"] == (
        "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=" + SETID
    )
    assert "DailyMed" in result["attribution"]
    assert "not medical advice" in result["disclaimer"].lower()

    search_url = calls[0]["url"]
    assert "spls.json" in search_url
    assert f"/spls/{SETID}.xml" in calls[1]["url"]


def test_label_setid_direct_and_invalid_setid(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "spls.json": _dailymed_payload(rows=[], total=0),
        }
    )
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)

    with pytest.raises(store_mod.DrugError) as excinfo:
        store.label(setid="not-a-uuid")
    assert excinfo.value.reason == "invalid_setid"
    assert calls == []  # rejected before any request

    with pytest.raises(store_mod.DrugError) as excinfo:
        store.label(setid="00000000-0000-0000-0000-000000000000")
    assert excinfo.value.reason == "not_found"
    assert "spls.json" in calls[0]["url"]
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]["url"]).query)
    assert query == {"setid": ["00000000-0000-0000-0000-000000000000"]}

    fetch2, calls2 = _fetcher(
        {
            "spls.json": _dailymed_payload(rows=[], total=0),
        }
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).label(query="   ")
    assert excinfo.value.reason == "invalid_query"
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).label()
    assert excinfo.value.reason == "invalid_query"


def test_label_direct_setid_returns_matches_empty(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "spls.json": _dailymed_payload(
                rows=[
                    {
                        "spl_version": 3,
                        "published_date": "Jan 01, 2027",
                        "title": "DEMO DRUG [ACME]",
                        "setid": SETID,
                    }
                ]
            ),
            f"spls/{SETID}.xml": _spl_xml(
                [("34067-9", "Demo uses."), ("34073-7", "Demo interactions.")]
            ),
        }
    )
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)
    result = store.label(setid=SETID.upper())
    assert result["setid"] == SETID  # lowercased
    assert result["title"] == "DEMO DRUG [ACME]"
    assert result["matches"] == []
    assert result["match_count"] is None
    assert result["section_keys"] == ["indications_and_usage", "drug_interactions"]
    assert "spls.json?setid=" in calls[0]["url"]
    assert calls[1]["url"].endswith(f"/spls/{SETID}.xml")


def _shortage_payload():
    return {
        "total": 2,
        "limit": 20,
        "offset": 0,
        "page": 1,
        "remaining": 0,
        "total_pages": 1,
        "data": [
            {
                "id": 1234,
                "brand_name": "APO-METFORMIN",
                "company_name": "APOTEX INC",
                "strength": "500 MG",
                "dosage_form": "Tablet",
                "status": "active_confirmed",
                "type": "shortage",
                "din": "02167786",
                "start_date": "2026-11-01",
                "estimated_end_date": "2027-02-28",
                "tier": 3,
                "updated_date": "2026-12-20",
            },
            {
                "id": 1235,
                "drug_name": "Metformin",
                "company": "Fallback Co",
                "form": "Tablet",
                "report_status": "resolved",
                "update_date": "2026-12-01",
            },
        ],
    }


def test_shortages_without_credentials_requires_account(tmp_path):
    store_mod = submodule("store")
    called = []

    def fetch(*args, **kwargs):
        called.append(args)
        raise AssertionError("must not call the network without credentials")

    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch).shortages()
    assert excinfo.value.reason == "auth_required"
    message = str(excinfo.value)
    assert "shortages_api_email" in message
    assert "DRUG_DESK_SHORTAGES_PASSWORD" in message
    assert "drugshortagescanada.ca" in message and "404" in message
    assert called == []

    # Email without password is still not configured.
    services = _services(tmp_path, shortages_api_email="ops@example.ca")
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(services, fetcher=fetch).shortages()
    assert excinfo.value.reason == "auth_required"

    # Password in settings but no email is not configured either.
    services = _services(tmp_path, shortages_api_password="pw-only")
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(services, fetcher=fetch).shortages()
    assert excinfo.value.reason == "auth_required"


def test_shortages_login_search_and_normalization(tmp_path):
    store_mod = submodule("store")
    seen = {}

    def login(method, url, headers, data):
        seen["login_method"] = method
        seen["login_headers"] = headers
        seen["login_data"] = data
        return (200, {"auth-token": "tok-abc", "expiry-date": "2027-01-03"}, {"user": {"id": 1}})

    fetch, calls = _fetcher(
        {
            "/api/v1/login": login,
            "/api/v1/search": _shortage_payload(),
        }
    )
    services = _services(
        tmp_path,
        shortages_api_email="ops@example.ca",
        shortages_api_password="s3cr3t-pw",
    )
    result = store_mod.DrugStore(services, fetcher=fetch).shortages(
        query="metformin", limit=5
    )
    assert seen["login_method"] == "POST"
    assert seen["login_headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    assert b"email=ops%40example.ca" in seen["login_data"]
    assert b"password=s3cr3t-pw" in seen["login_data"]

    search_call = calls[1]
    assert search_call["method"] == "GET"
    assert search_call["headers"]["auth-token"] == "tok-abc"
    query = urllib.parse.parse_qs(urllib.parse.urlparse(search_call["url"]).query)
    assert query == {
        "limit": ["5"],
        "offset": ["0"],
        "orderby": ["id"],
        "order": ["asc"],
        "term": ["metformin"],
    }
    assert search_call["url"].startswith("https://healthproductshortages.ca/api/v1/search?")

    assert result["ok"] is True
    assert result["count"] == 2
    assert result["total"] == 2
    assert result["limit"] == 5
    assert result["page"] == 1 and result["total_pages"] == 1
    first = result["shortages"][0]
    assert first["id"] == 1234
    assert first["drug"] == "APO-METFORMIN"
    assert first["company"] == "APOTEX INC"
    assert first["strength"] == "500 MG"
    assert first["dosage_form"] == "Tablet"
    assert first["status"] == "active_confirmed"
    assert first["type"] == "shortage"
    assert first["din"] == "02167786"
    assert first["start_date"] == "2026-11-01"
    assert first["estimated_end"] == "2027-02-28"
    assert first["tier"] == "3"
    assert first["source"] == "health-product-shortages-canada"
    assert first["source_url"] == "https://healthproductshortages.ca/"
    second = result["shortages"][1]
    assert second["drug"] == "Metformin"
    assert second["company"] == "Fallback Co"
    assert second["dosage_form"] == "Tablet"
    assert second["status"] == "resolved"
    assert second["updated_date"] == "2026-12-01"
    assert second["start_date"] is None

    blob = json.dumps(result)
    assert "s3cr3t-pw" not in blob
    assert "ops@example.ca" not in blob
    assert "Health Product Shortages Canada" in result["source"]


def test_shortages_din_query_uses_din_parameter(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "/api/v1/login": (200, {"auth-token": "tok"}, {"user": {}}),
            "/api/v1/search": _shortage_payload(),
        }
    )
    store = store_mod.DrugStore(
        _services(tmp_path, shortages_api_email="a@b.ca", shortages_api_password="pw"),
        fetcher=fetch,
    )
    store.shortages(query="02167786")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1]["url"]).query)
    assert query["din"] == ["02167786"]
    assert "term" not in query


def test_shortages_auth_failure_never_echoes_password(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"/api/v1/login": (403, {}, {"error": {"en": "denied"}})})
    store = store_mod.DrugStore(
        _services(tmp_path, shortages_api_email="a@b.ca", shortages_api_password="topsecret-pw"),
        fetcher=fetch,
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store.shortages(query="metformin")
    assert excinfo.value.reason == "auth_failed"
    assert "topsecret-pw" not in str(excinfo.value)
    assert "a@b.ca" not in str(excinfo.value)

    # A 200 login without an auth-token header is also an auth failure.
    fetch2, _ = _fetcher({"/api/v1/login": (200, {}, {"user": {}})})
    store2 = store_mod.DrugStore(
        _services(tmp_path, shortages_api_email="a@b.ca", shortages_api_password="pw"),
        fetcher=fetch2,
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store2.shortages()
    assert excinfo.value.reason == "auth_failed"

    # A token the search endpoint rejects.
    fetch3, _ = _fetcher(
        {
            "/api/v1/login": (200, {"auth-token": "bad-token"}, {"user": {}}),
            "/api/v1/search": (403, {}, {"error": {"en": "Invalid user token"}}),
        }
    )
    store3 = store_mod.DrugStore(
        _services(tmp_path, shortages_api_email="a@b.ca", shortages_api_password="pw"),
        fetcher=fetch3,
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store3.shortages()
    assert excinfo.value.reason == "auth_failed"
    assert "bad-token" not in str(excinfo.value)


def test_interactions_names_via_rxnorm_and_openfda(tmp_path):
    store_mod = submodule("store")

    def openfda(method, url, headers, data):
        decoded = urllib.parse.unquote(url)
        if 'generic_name:"warfarin"' in decoded:
            rows = [
                {"set_id": "no-interactions", "openfda": {"generic_name": ["WARFARIN"]}},
                _fda_label("warfarin", interactions=["7 DRUG INTERACTIONS " + "x " * 40]),
            ]
            return _openfda_payload(rows)
        if 'generic_name:"ibuprofen"' in decoded:
            return _openfda_payload(
                [_fda_label("ibuprofen", interactions="<p>7 DRUG INTERACTIONS&nbsp;bleeding.</p>")]
            )
        raise AssertionError(decoded)

    fetch, calls = _fetcher(
        {
            "rxcui.json": lambda method, url, headers, data: (
                _rxcui_lookup("11289") if "warfarin" in url else _rxcui_lookup("5640")
            ),
            "api.fda.gov": openfda,
        }
    )
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)
    result = store.interactions(names=["warfarin", "ibuprofen"])

    assert result["ok"] is True
    assert result["pairwise_available"] is False
    assert "retired" in result["note"] and "404" in result["note"]
    assert "2024-01-02" in result["note"]
    assert result["drugs"] == [
        {"input": "warfarin", "name": "warfarin", "rxcui": "11289", "resolved": True},
        {"input": "ibuprofen", "name": "ibuprofen", "rxcui": "5640", "resolved": True},
    ]
    assert len(result["interactions"]) == 2
    first = result["interactions"][0]
    assert first["severity"] is None
    assert first["drugs"] == ["warfarin"]
    assert first["drug"] == "warfarin"
    assert first["rxcui"] == "11289"
    assert first["label_set_id"] == SETID  # skipped the label without interaction text
    assert first["label_url"].endswith(SETID)
    assert len(first["description"]) <= 1200
    assert first["kind"] == "label_section"
    second = result["interactions"][1]
    assert second["description"] == "7 DRUG INTERACTIONS bleeding."
    assert result["missing"] == []
    assert any("api.fda.gov/drug/label.json" in call["url"] for call in calls)
    assert any("limit=5" in call["url"] for call in calls)


def test_interactions_rxcuis_resolve_name_via_properties(tmp_path):
    store_mod = submodule("store")

    def props(method, url, headers, data):
        if "/rxcui/11289/properties.json" in url:
            return {"properties": {"rxcui": "11289", "name": "warfarin"}}
        if "/rxcui/5640/properties.json" in url:
            return {"properties": {"rxcui": "5640", "name": "ibuprofen"}}
        raise AssertionError(url)

    fetch, calls = _fetcher(
        {
            "properties.json": props,
            "api.fda.gov": lambda method, url, headers, data: _openfda_payload(
                [_fda_label("drug", interactions="Interaction text.")]
            ),
        }
    )
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch).interactions(
        rxcuis=["11289", "5640"]
    )
    assert result["drugs"] == [
        {"input": "11289", "name": "warfarin", "rxcui": "11289", "resolved": True},
        {"input": "5640", "name": "ibuprofen", "rxcui": "5640", "resolved": True},
    ]
    assert len(result["interactions"]) == 2
    assert result["interactions"][0]["drug"] == "warfarin"
    assert result["interactions"][1]["drug"] == "ibuprofen"
    assert all(item["severity"] is None for item in result["interactions"])


def test_interactions_validation_and_not_found(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({})
    store = store_mod.DrugStore(_services(tmp_path), fetcher=fetch)

    for kwargs in (
        {},
        {"names": ["onlyone"]},
        {"rxcuis": ["11289"]},
        {"names": [f"drug{i}" for i in range(9)]},
        {"names": ["warfarin"], "rxcuis": ["11289", "5640"]},
        {"rxcuis": ["notdigits", "5640"]},
    ):
        with pytest.raises(store_mod.DrugError) as excinfo:
            store.interactions(**kwargs)
        assert excinfo.value.reason in ("invalid_input", "invalid_cui")
    assert calls == []

    # RxNorm cannot resolve either name -> not_found, no openFDA request.
    fetch2, calls2 = _fetcher(
        {"rxcui.json": {"idGroup": {}}, "api.fda.gov": (404, {}, {"error": {"code": "NOT_FOUND"}})}
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).interactions(
            names=["madeupone", "madeuptwo"]
        )
    assert excinfo.value.reason == "not_found"
    # Two RxNorm lookups plus two openFDA lookups by name (both 404 -> no_label).
    assert len(calls2) == 4


def test_interactions_partial_missing_and_errors(tmp_path):
    store_mod = submodule("store")

    def openfda(method, url, headers, data):
        if "warfarin" in urllib.parse.unquote(url):
            return _openfda_payload([_fda_label("warfarin", interactions="Label text.")])
        raise store_mod.DrugError("openfda: network error (URLError)", reason="network")

    fetch, _ = _fetcher(
        {
            "rxcui.json": lambda method, url, headers, data: (
                _rxcui_lookup("11289") if "warfarin" in url else _rxcui_lookup("5640")
            ),
            "api.fda.gov": openfda,
        }
    )
    result = store_mod.DrugStore(_services(tmp_path), fetcher=fetch).interactions(
        names=["warfarin", "ibuprofen"]
    )
    assert len(result["interactions"]) == 1
    assert result["interactions"][0]["drug"] == "warfarin"
    assert result["missing"] == [
        {"drug": "ibuprofen", "rxcui": "5640", "reason": "network"}
    ]
    assert result["errors"] and result["errors"][0]["stage"] == "openfda"

    # All openFDA requests failing -> the upstream error reason is surfaced.
    fetch2, _ = _fetcher(
        {
            "rxcui.json": _rxcui_lookup("11289"),
            "api.fda.gov": store_mod.DrugError("openfda: HTTP 429", reason="rate_limited"),
        }
    )
    with pytest.raises(store_mod.DrugError) as excinfo:
        store_mod.DrugStore(_services(tmp_path), fetcher=fetch2).interactions(
            names=["warfarin", "warfarin-extra"]
        )
    assert excinfo.value.reason == "rate_limited"


def test_tool_handlers_return_toolerror_instead_of_raising(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    services = _services(tmp_path)

    # Empty query is a ToolError, not an exception.
    bad = tools_mod.search(services, tools_mod.DrugSearchParams(query="  "))
    assert isinstance(bad, ToolError)
    assert bad.details["reason"] == "invalid_query"

    # Upstream 404 is a ToolError with reason not_found.
    _patch_urlopen(monkeypatch, {"spls.json": (404, {}, {"error": "nope"})})
    missing = tools_mod.label(services, tools_mod.DrugLabelParams(query="zzz"))
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "not_found"
    assert "DailyMed" in missing.message

    # Network failure in the transport is a ToolError with reason network.
    _patch_urlopen(
        monkeypatch,
        {"spls.json": urllib.error.URLError("dns fail")},
    )
    down = tools_mod.search(
        services, tools_mod.DrugSearchParams(query="metformin", source="us")
    )
    assert isinstance(down, ToolError)
    assert down.details["reason"] == "network"

    # Shortages without an account -> ToolError auth_required.
    auth = tools_mod.shortages(services, tools_mod.DrugShortagesParams())
    assert isinstance(auth, ToolError)
    assert auth.details["reason"] == "auth_required"

    # Status never raises.
    stat = tools_mod.status(services)
    assert isinstance(stat, dict) and stat["ok"] is True

    # Unknown kwargs are rejected by pydantic before the handler runs.
    host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("drug_search", {"query": "x", "bogus": 1})
        with pytest.raises(ArgumentError):
            host.call_tool("drug_search", {"query": "x", "limit": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("drug_label", {"query": "x", "limit": 11})
        with pytest.raises(ArgumentError):
            host.call_tool("drug_interactions", {"names": "warfarin,ibuprofen"})
        out = host.call_tool("drug_search", {"query": "metformin", "source": "us"})
        # default urllib path has no network stub here, so the call must come back
        # as a ToolError rather than raising.
        assert isinstance(out, ToolError)
        assert out.details["reason"] in ("network", "error")


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")

    xml = _spl_xml([("34067-9", "Demo uses."), ("34073-7", "Demo interactions.")])

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        decoded = urllib.parse.unquote(url)
        if "api/v1/login" in url:
            return _FakeResponse({"user": {"id": 1}}, headers={"auth-token": "tok"})
        if "api/v1/search" in url:
            return _FakeResponse(_shortage_payload())
        if "/api/v1/search" in url:
            return _FakeResponse(_shortage_payload())
        if "/properties.json" in url:
            if "/rxcui/11289/" in url:
                return _FakeResponse({"properties": {"rxcui": "11289", "name": "warfarin"}})
            return _FakeResponse({"properties": {"rxcui": "5640", "name": "ibuprofen"}})
        if "rxcui.json" in url:
            return _FakeResponse(_rxcui_lookup("11289" if "warfarin" in decoded else "5640"))
        if "api.fda.gov" in url:
            return _FakeResponse(
                _openfda_payload([_fda_label("warfarin", interactions="Drug interaction label text.")])
            )
        if "spls.json" in url and "setid=" in url:
            return _FakeResponse(
                _dailymed_payload(
                    rows=[{"spl_version": 1, "published_date": "Jan 01, 2027", "title": "DEMO DRUG [ACME]", "setid": SETID}],
                    total=1,
                )
            )
        if "spls.json" in url:
            return _FakeResponse(_dailymed_payload(total=3))
        if f"/spls/{SETID}.xml" in url:
            return _FakeResponse(raw=xml)
        if "drugproduct/" in url:
            return _FakeResponse([_dpd_row()])
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("drug")
        assert root.status == 0
        assert "eva drug search QUERY" in root.text
        assert "no dosing advice" in root.text.lower()

        status_text = host.run_command("drug status")
        assert status_text.status == 0
        assert "Drug Desk" in status_text.text
        assert "healthproductshortages.ca" in status_text.text
        assert "retired 2024-01-02" in status_text.text

        status_json = host.run_command("drug status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "drug-desk"
        assert payload["timeout_seconds"] == 15.0
        assert payload["sources"]["canada_shortages"]["configured"] is False

        search_json = host.run_command(
            "drug search", ["metformin", "--source", "us", "--limit", "2", "--json"]
        )
        assert search_json.status == 0
        search = json.loads(search_json.text)
        assert search["source"] == "us" and search["count"] == 2
        assert search["results"][0]["setid"] == SETID

        search_text = host.run_command("drug search", ["02230711", "--source", "canada"])
        assert search_text.status == 0
        assert "LIPITOR" in search_text.text
        assert "DIN 02230711" in search_text.text
        assert "not medical advice" in search_text.text.lower()

        label_json = host.run_command("drug label", ["metformin", "--json"])
        assert label_json.status == 0
        label = json.loads(label_json.text)
        assert label["setid"] == SETID
        assert label["section_keys"] == ["indications_and_usage", "drug_interactions"]
        assert label["url"].startswith("https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=")

        label_text = host.run_command("drug label", ["metformin"])
        assert label_text.status == 0
        assert "uses:" in label_text.text
        assert "indications_and_usage" in label_text.text

        inter_json = host.run_command(
            "drug interactions", ["--names", "warfarin,ibuprofen", "--json"]
        )
        assert inter_json.status == 0
        interactions = json.loads(inter_json.text)
        assert interactions["pairwise_available"] is False
        assert len(interactions["interactions"]) == 2

        inter_text = host.run_command(
            "drug interactions", ["--rxcuis", "11289", "--rxcuis", "5640"]
        )
        assert inter_text.status == 0
        assert "not a pairwise checker" in inter_text.text
        assert "retired" in inter_text.text

        # No account configured: shortages fails cleanly with the ✗ prefix.
        shortages_err = host.run_command("drug shortages", ["metformin"])
        assert shortages_err.status == 1
        assert shortages_err.text.startswith("✗")
        assert "shortages_api_email" in shortages_err.text

    # With credentials, shortages works through the CLI.
    host2 = _host(
        tmp_path, shortages_api_email="ops@example.ca", shortages_api_password="pw"
    )
    with host2:
        shortages_json = host2.run_command("drug shortages", ["metformin", "--json"])
        assert shortages_json.status == 0
        payload = json.loads(shortages_json.text)
        assert payload["count"] == 2
        assert payload["shortages"][0]["drug"] == "APO-METFORMIN"

        shortages_text = host2.run_command("drug shortages")
        assert shortages_text.status == 0
        assert "APO-METFORMIN" in shortages_text.text
        assert "Health Product Shortages Canada" in shortages_text.text

    # CLI error paths: bad source, bad JSON body.
    host3 = _host(tmp_path)
    with host3:
        bad_source = host3.run_command("drug search", ["metformin", "--source", "mars"])
        assert bad_source.status == 1 and bad_source.text.startswith("✗")
        empty = host3.run_command("drug search", ["   "])
        assert empty.status == 1 and empty.text.startswith("✗")


def test_transport_uses_https_timeout_user_agent_and_caps(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = _patch_urlopen(
        monkeypatch,
        {"spls.json": _dailymed_payload(total=1)},
    )
    services = _services(tmp_path, request_timeout_seconds=9)
    store = store_mod.DrugStore(services)
    store.search("metformin", source="us")

    call = captured[0]
    assert call["url"].startswith("https://dailymed.nlm.nih.gov/dailymed/services/v2/")
    assert call["method"] == "GET"
    assert call["timeout"] == 9.0
    headers = {k.lower(): v for k, v in call["headers"].items()}
    assert headers["user-agent"] == USER_AGENT
    assert headers["accept"] == "application/json"

    # gzip bodies are accepted.
    import gzip

    raw = gzip.compress(json.dumps(_dailymed_payload(total=1)).encode("utf-8"))
    assert store_mod._decode_json("test", raw)["metadata"]["total_elements"] == 1

    # A body over the cap is rejected.
    _patch_urlopen(monkeypatch, {"oversize": {"raw": b"x" * 64}})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store._fetch(
            "GET", "https://example.invalid/oversize", max_bytes=16, source="test"
        )
    assert excinfo.value.reason == "too_large"

    # HTTP errors map to the right reasons.
    for status, reason in ((404, "not_found"), (403, "auth_failed"), (429, "rate_limited")):
        _patch_urlopen(monkeypatch, {"err": (status, {}, {})})
        with pytest.raises(store_mod.DrugError) as excinfo:
            store._fetch("GET", "https://example.invalid/err", source="test")
        assert excinfo.value.reason == reason
        assert excinfo.value.status == status

    # Network exceptions become reason=network; bad JSON becomes bad_upstream_response.
    _patch_urlopen(monkeypatch, {"down": urllib.error.URLError("offline")})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store._fetch("GET", "https://example.invalid/down", source="test")
    assert excinfo.value.reason == "network"

    _patch_urlopen(monkeypatch, {"badjson": "<html>not json</html>"})
    with pytest.raises(store_mod.DrugError) as excinfo:
        store._get_json("test", "https://example.invalid/badjson")
    assert excinfo.value.reason == "bad_upstream_response"

    # DailyMed XML must not send Accept: application/xml (it answers 406).
    xml_store = store_mod.DrugStore(services)
    _fetch_headers = []
    xml_store._fetcher = lambda method, url, headers, data: (
        _fetch_headers.append(dict(headers)) or store_mod.HttpResult(200, {}, _spl_xml())
    )
    xml_store._label_detail(SETID)
    assert _fetch_headers[0]["Accept"] == "*/*"
