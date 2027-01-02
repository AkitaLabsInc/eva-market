"""parliament-desk: OpenParliament, Hansard and OpenStates normalization (offline)."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from parliament_desk_test_support import ROOT, load_package, submodule

PLUGIN_ID = "parliament-desk"
CLOCK = 1_800_000_000.0  # 2027-01-15T08:00:00Z


class FakeFetcher:
    def __init__(self, routes):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.requests = []

    def __call__(self, url, *, method="GET", headers=None, body=None, timeout=20.0):
        self.requests.append({"url": url, "method": method, "headers": dict(headers or {}),
                              "body": body, "timeout": timeout})
        for fragment, payload in self.routes:
            if fragment in url:
                if callable(payload):
                    payload = payload(url, method, body)
                if isinstance(payload, tuple):
                    status, raw = payload[0], payload[1]
                    extra = payload[2] if len(payload) > 2 else {}
                else:
                    status, raw, extra = 200, payload, {}
                if isinstance(raw, (dict, list)):
                    raw = json.dumps(raw).encode()
                elif isinstance(raw, str):
                    raw = raw.encode()
                return status, dict(extra), raw
        raise AssertionError(f"unexpected fetch: {method} {url}")


POLITICIANS = {
    "objects": [
        {"name": "Ziad Aboultaif", "url": "/politicians/ziad-aboultaif/",
         "current_party": {"short_name": {"en": "Conservative"}},
         "current_riding": {"province": "AB", "name": {"en": "Edmonton Manning"}},
         "image": "/media/polpics/ziad-aboultaif.jpg"},
        {"name": "Don Davies", "url": "/politicians/don-davies/",
         "current_party": {"short_name": {"en": "NDP"}},
         "current_riding": {"province": "BC", "name": {"en": "Vancouver Kingsway"}},
         "image": "/media/polpics/don-davies.jpg"},
    ],
    "pagination": {"offset": 0, "limit": 2, "next_url": None, "previous_url": None},
}

HANSARD_MEMBERS = {
    "Results": [
        {"MemberId": 4514, "DisplayAs": "Sir Keir Starmer", "ListAs": "Starmer, Sir Keir",
         "Party": "Labour", "House": "Commons", "MemberFrom": "Holborn and St Pancras",
         "ConstituencyCountry": "E", "HouseStartDate": "2015-05-07T00:00:00", "HouseEndDate": None},
    ],
    "TotalResultCount": 1,
}

BILLS_LIST = {
    "objects": [
        {"session": "45-1", "legisinfo_id": 14335040, "introduced": "2026-11-18",
         "name": {"en": "An Act respecting certain measures related to affordability and housing",
                  "fr": "Loi visant certaines mesures liées à l'abordabilité et au logement"},
         "number": "C-42", "url": "/bills/45-1/C-42/"},
        {"session": "45-1", "legisinfo_id": 13543613, "introduced": "2025-06-03",
         "name": {"en": "An Act respecting certain measures relating to the security of the border",
                  "fr": "Loi concernant certaines mesures liées à la sécurité"},
         "number": "C-2", "url": "/bills/45-1/C-2/"},
    ],
    "pagination": {"offset": 0, "limit": 500, "next_url": None, "previous_url": None},
}

BILL_DETAIL_C42 = {
    "session": "45-1", "legisinfo_id": 14335040,
    "name": {"en": "An Act respecting certain measures related to affordability and housing"},
    "number": "C-42",
    "short_title": {"en": "Affordability and Housing Act", "fr": "Loi sur l'abordabilité et le logement"},
    "sponsor_politician_url": "/politicians/gary-anandasangaree/",
    "status_code": "HouseAt2ndReading", "status": {"en": "Second reading (House)"},
    "legisinfo_url": "https://www.parl.ca/legisinfo/en/bill/45-1/C-42",
    "url": "/bills/45-1/C-42/",
}

BILL_DETAIL_C2 = {
    "session": "45-1", "legisinfo_id": 13543613,
    "name": {"en": "An Act respecting certain measures relating to the security of the border"},
    "number": "C-2",
    "short_title": {"en": "Strong Borders Act", "fr": "Loi visant une sécurité rigoureuse à la frontière"},
    "sponsor_politician_url": "/politicians/gary-anandasangaree/",
    "status_code": "HouseAt2ndReading", "status": {"en": "Second reading (House)"},
    "legisinfo_url": "https://www.parl.ca/legisinfo/en/bill/45-1/C-2",
    "url": "/bills/45-1/C-2/",
}

OPENSTATES_BILLS = {
    "results": [
        {"id": "ocd-bill/abc", "session": "20252026",
         "jurisdiction": {"id": "ocd-jurisdiction/country:us/state:ca/government", "name": "California"},
         "identifier": "AB 1", "title": "Housing Affordability Act", "classification": ["bill"],
         "subject": ["HOUSING"], "first_action_date": "2026-12-01", "latest_action_date": "2026-12-10",
         "latest_action_description": "Read first time",
         "openstates_url": "https://openstates.org/ca/bills/20252026/AB1/",
         "sponsorships": [{"name": "Jane Doe", "person": {"name": "Jane Doe"}}]},
    ],
    "pagination": {"per_page": 2, "page": 1, "max_page": 1, "total_items": 1},
}

DEBATES_LIST = {
    "objects": [
        {"date": "2026-12-09", "number": "182",
         "most_frequent_word": {"en": "security", "fr": "pétition"}, "url": "/debates/2026/12/9/"},
        {"date": "2026-12-08", "number": "181",
         "most_frequent_word": {"en": "police", "fr": "mise"}, "url": "/debates/2026/12/8/"},
    ],
    "pagination": {"offset": 0, "limit": 1, "next_url": None, "previous_url": None},
}

SPEECHES = {
    "objects": [
        {"time": "2026-12-09 14:00:00", "attribution": {"en": "The Speaker", "fr": "Le Président"},
         "content": {"en": "<p>It being Wednesday, we will now have the singing of the national anthem.</p>"},
         "url": "/debates/2026/12/9/the-speaker-1/", "procedural": True},
        {"time": "2026-12-09 14:05:00",
         "attribution": {"en": "Don Davies (Vancouver Kingsway, NDP)", "fr": "Don Davies"},
         "content": {"en": "<p>Mr. Speaker, New Democrats know that building a prosperous country starts "
                           "with strong unions and the economy.</p>"},
         "url": "/debates/2026/12/9/don-davies-1/", "procedural": False},
        {"time": "2026-12-09 14:10:00", "attribution": {"en": "Some hon. members", "fr": "Des députés"},
         "content": {"en": "<p>Hear, hear!</p>"},
         "url": "/debates/2026/12/9/some-hon-members-1/", "procedural": False},
    ],
    "pagination": {"offset": 0, "limit": 5, "next_url": None, "previous_url": None},
}

HANSARD_DEBATES = {
    "Results": [
        {"DebateSection": "Westminster Hall", "SittingDate": "2026-12-16T00:00:00", "House": "Commons",
         "Title": "Scotland’s Economy", "Rank": 192,
         "DebateSectionExtId": "41ED9476-4657-4CB6-A2EC-549ED596C24E"},
    ],
    "TotalResultCount": 767,
}

VOTES_LIST = {
    "objects": [
        {"bill_url": "/bills/45-1/C-44/", "session": "45-1", "number": 250, "date": "2026-12-08",
         "description": {"en": "3rd reading and adoption of Bill C-44, An Act for granting to His Majesty "
                               "certain sums of money", "fr": "3e lecture et adoption du projet de loi C-44"},
         "result": "Passed", "yea_total": 168, "nay_total": 151, "paired_total": 8,
         "url": "/votes/45-1/250/"},
        {"bill_url": "/bills/45-1/C-44/", "session": "45-1", "number": 249, "date": "2026-12-08",
         "description": {"en": "Concurrence at report stage of Bill C-44", "fr": "Concurrence à l'étape du rapport"},
         "result": "Failed", "yea_total": 100, "nay_total": 200, "paired_total": 2,
         "url": "/votes/45-1/249/"},
    ],
    "pagination": {"offset": 0, "limit": 2, "next_url": None, "previous_url": None},
}

HANSARD_DIVISIONS = {
    "Results": [
        {"Id": 71480, "Time": "20:18:00", "Date": "2026-12-16T20:18:00",
         "ExternalId": "7E3812C3-FFB0-43CC-B8AF-FFB95EB8DA30", "AyesCount": 275, "NoesCount": 2,
         "House": "Commons", "DebateSection": "Defence Spending", "Number": "174",
         "TextAfterVote": "<em>Question accordingly agreed to.</em>"},
        {"Id": 71479, "Time": "20:05:00", "Date": "2026-12-16T20:05:00",
         "ExternalId": "2235598E-8474-49BA-8705-33D433C3630A", "AyesCount": 79, "NoesCount": 279,
         "House": "Commons", "DebateSection": "Defence Spending", "Number": "173",
         "TextAfterVote": "<em>Question accordingly negatived.</em>"},
        {"Id": 71478, "Time": "19:55:00", "Date": "2026-12-16T19:55:00",
         "ExternalId": "3235598E-8474-49BA-8705-33D433C3630B", "AyesCount": 100, "NoesCount": 90,
         "House": "Commons", "DebateSection": "Motion", "Number": "172", "TextAfterVote": ""},
    ],
    "TotalResultCount": 5385,
}

DEFAULT_ROUTES = [
    ("/politicians/?format=json&limit=500", (200, POLITICIANS)),
    ("/politicians/?format=json&limit=2", (200, POLITICIANS)),
    ("/search/members.json", (200, HANSARD_MEMBERS)),
    ("/bills/45-1/C-42/", (200, BILL_DETAIL_C42)),
    ("/bills/45-1/C-2/", (200, BILL_DETAIL_C2)),
    ("/bills/?format=json", (200, BILLS_LIST)),
    ("/bills?jurisdiction=ca", (200, OPENSTATES_BILLS)),
    ("/debates/?format=json", (200, DEBATES_LIST)),
    ("/speeches/?format=json", (200, SPEECHES)),
    ("/search/debates.json", (200, HANSARD_DEBATES)),
    ("/votes/?format=json", (200, VOTES_LIST)),
    ("/search/divisions.json", (200, HANSARD_DIVISIONS)),
]


def _settings(**extra):
    base = {"timeout_seconds": 20, "openstates_api_key": ""}
    base.update(extra)
    return base


def _store(tmp_path, fetcher, **settings):
    store_mod = submodule("store")
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings)).to_services()
    return store_mod.ParliamentStore(services, fetcher=fetcher, clock=lambda: CLOCK)


def _host(tmp_path, **settings):
    module = load_package()
    services = FakeServices(profile_home=tmp_path, settings=_settings(**settings))
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


def _query(url):
    return parse_qs(urlsplit(url).query)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["parliament_bills", "parliament_debates", "parliament_members",
                     "parliament_status", "parliament_votes"]
    assert {tool.toolset for tool in module.plugin.tools} == {"parliament-desk"}
    declarations = module.plugin.declarations()
    assert declarations["provides_tools"] == names
    assert declarations["provides_hooks"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: parliament-desk" in text and "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    for name in names:
        assert f"  - {name}" in text
    for key in ("timeout_seconds:", "openstates_api_key:"):
        assert key in text


# ── status ─────────────────────────────────────────────────────────────────────


def test_status_reports_sources_and_limits_without_network(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENSTATES_API_KEY", raising=False)
    fake = FakeFetcher([])
    status = _store(tmp_path, fake).status()
    assert status["ok"] is True and status["plugin"] == "parliament-desk"
    assert status["sources"]["openparliament"]["verified"] is True
    assert status["sources"]["hansard"]["verified"] is True
    assert status["sources"]["openstates"]["verified"] is False
    assert status["sources"]["openstates"]["key_required"] is True
    assert status["sources"]["openstates"]["configured"] is False
    assert status["coverage"]["ca"]["bills"] is True
    assert status["coverage"]["uk"]["bills"] is False
    assert status["limits"]["max_limit"] == 25 and status["limits"]["max_votes_limit"] == 20
    assert status["settings"]["openstates_configured"] is False
    assert fake.requests == []


def test_status_never_echoes_the_openstates_key(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENSTATES_API_KEY", raising=False)
    secret = "os-secret-key-123"
    status = _store(tmp_path, FakeFetcher([]), openstates_api_key=secret).status()
    assert status["sources"]["openstates"]["configured"] is True
    assert status["sources"]["openstates"]["key_source"] == "settings"
    assert secret not in json.dumps(status)


# ── members ────────────────────────────────────────────────────────────────────


def test_members_ca_list_and_local_filters(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.members("ca", limit=2)
    url = fake.requests[0]["url"]
    assert url == "https://api.openparliament.ca/politicians/?format=json&limit=2"
    assert fake.requests[0]["headers"].get("API-Version") == "v1"
    assert result["count"] == 2 and result["matched"] == 2 and result["truncated"] is False
    first = result["members"][0]
    assert first["name"] == "Ziad Aboultaif" and first["party"] == "Conservative"
    assert first["riding"] == "Edmonton Manning" and first["province"] == "AB"
    assert first["email"] is None
    assert first["url"] == "https://openparliament.ca/politicians/ziad-aboultaif/"
    assert first["source"] == "openparliament"

    by_name = store.members("ca", query="davies", limit=5)
    assert "/politicians/?format=json&limit=500" in fake.requests[-1]["url"]
    assert by_name["count"] == 1 and by_name["members"][0]["name"] == "Don Davies"
    assert by_name["matched"] == 1
    assert any("local" in note for note in by_name["notes"])

    by_riding = store.members("ca", riding="vancouver", limit=5)
    assert [m["name"] for m in by_riding["members"]] == ["Don Davies"]
    by_province = store.members("ca", riding="zzz", limit=5)
    assert by_province["count"] == 0
    assert any("No current MPs" in note for note in by_province["notes"])


def test_members_uk_search_and_validation(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.members("uk", query="Starmer", house="Commons", limit=1)
    url = fake.requests[0]["url"]
    params = _query(url)
    assert url.startswith("https://hansard-api.parliament.uk/search/members.json?")
    assert params["queryParameters.searchTerm"] == ["Starmer"]
    assert params["queryParameters.take"] == ["1"]
    assert params["queryParameters.house"] == ["Commons"]
    assert params["queryParameters.includeCurrent"] == ["true"]
    member = result["members"][0]
    assert member["name"] == "Sir Keir Starmer" and member["party"] == "Labour"
    assert member["riding"] == "Holborn and St Pancras" and member["province"] is None
    assert member["member_id"] == 4514 and member["house"] == "Commons"
    assert "queryParameters.memberId=4514" in member["url"]
    assert member["current"] is True and member["house_end_date"] is None
    assert member["source"] == "hansard"
    assert result["searched_former"] is False

    with pytest.raises(store_mod.StoreError) as exc:
        store.members("uk", house="European")
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.members("us")
    assert exc.value.reason == "unsupported_country"
    with pytest.raises(store_mod.StoreError) as exc:
        store.members("de")
    assert exc.value.reason == "invalid_arguments"


def test_members_uk_former_fallback(tmp_path):
    former = {
        "Results": [
            {"MemberId": 4514, "DisplayAs": "Sir Keir Starmer", "ListAs": "Starmer, Sir Keir",
             "Party": "Labour", "House": "Commons", "MemberFrom": "Holborn and St Pancras",
             "ConstituencyCountry": "E", "HouseEndDate": "2026-09-01T00:00:00"},
        ],
        "TotalResultCount": 1,
    }

    def payload(url, method, body):
        if "includeFormer=true" in url:
            return 200, former
        return 200, {"Results": [], "TotalResultCount": 0}

    fake = FakeFetcher([("/search/members.json", payload)])
    store = _store(tmp_path, fake)
    result = store.members("uk", query="Starmer", limit=1)
    assert len(fake.requests) == 2
    assert "includeFormer=true" in fake.requests[1]["url"]
    assert "includeCurrent=true" in fake.requests[1]["url"]
    assert result["searched_former"] is True and result["count"] == 1
    member = result["members"][0]
    assert member["current"] is False and member["house_end_date"] == "2026-09-01T00:00:00"
    assert any("former members" in note for note in result["notes"])


# ── bills ──────────────────────────────────────────────────────────────────────


def test_bills_ca_enriches_details_and_sorts(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.bills("ca", session="45-1", limit=2)
    list_url = fake.requests[0]["url"]
    assert list_url.startswith("https://api.openparliament.ca/bills/?")
    assert _query(list_url)["session"] == ["45-1"]
    assert _query(list_url)["limit"] == ["500"]
    assert "introduced__gt" not in list_url
    assert fake.requests[0]["headers"].get("API-Version") == "v1"
    assert result["count"] == 2 and result["session"] == "45-1"
    assert [b["number"] for b in result["bills"]] == ["C-42", "C-2"]
    first = result["bills"][0]
    assert first["id"] == "45-1/C-42" and first["number"] == "C-42"
    assert first["title"].startswith("An Act respecting certain measures")
    assert first["short_title"] == "Affordability and Housing Act"
    assert first["status"] == "Second reading (House)"
    assert first["status_code"] == "HouseAt2ndReading"
    assert first["sponsor"] == "Gary Anandasangaree"
    assert first["sponsor_url"] == "https://openparliament.ca/politicians/gary-anandasangaree/"
    assert first["introduced"] == "2026-11-18"
    assert first["url"] == "https://openparliament.ca/bills/45-1/C-42/"
    assert first["source"] == "openparliament"
    detail_urls = [r["url"] for r in fake.requests[1:]]
    assert detail_urls == [
        "https://api.openparliament.ca/bills/45-1/C-42/?format=json",
        "https://api.openparliament.ca/bills/45-1/C-2/?format=json",
    ]


def test_bills_ca_query_window_and_empty(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.bills("ca", query="border", session="45-1", limit=5)
    assert result["count"] == 1 and result["bills"][0]["number"] == "C-2"
    assert result["bills"][0]["short_title"] == "Strong Borders Act"
    assert any("matched locally" in note for note in result["notes"])

    windowed = store.bills("ca", limit=1)
    list_urls = [r["url"] for r in fake.requests if "/bills/?format=json" in r["url"]]
    assert any("introduced__gt=" in u for u in list_urls)
    assert windowed["count"] == 1 and windowed["bills"][0]["number"] == "C-42"

    empty = store.bills("ca", query="zzz-no-match", session="45-1")
    assert empty["count"] == 0 and empty["bills"] == []
    assert any("No bills matched" in note for note in empty["notes"])


def test_bills_ca_validation_and_detail_failure(tmp_path):
    store_mod = submodule("store")
    routes = [r for r in DEFAULT_ROUTES if not r[0].startswith("/bills/45-1/C-42/")]
    routes.append(("/bills/45-1/C-42/", (404, {"detail": "missing"})))
    fake = FakeFetcher(routes)
    store = _store(tmp_path, fake)
    result = store.bills("ca", session="45-1", limit=1)
    assert result["count"] == 1
    assert result["bills"][0]["status"] is None and result["bills"][0]["short_title"] is None
    assert any("detail lookup" in note for note in result["notes"])

    for kwargs in ({"session": "bad session"}, {"query": "x" * 121}, {"query": "bad\x00query"}):
        with pytest.raises(store_mod.StoreError) as exc:
            store.bills("ca", **kwargs)
        assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        store.bills("uk")
    assert exc.value.reason == "unsupported_country"


def test_bills_us_openstates_with_key_and_redaction(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENSTATES_API_KEY", raising=False)
    secret = "os-secret-key-123"
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake, openstates_api_key=secret)
    result = store.bills("us", query="housing", jurisdiction="CA", limit=2)
    request = fake.requests[0]
    url = request["url"]
    params = _query(url)
    assert url.startswith("https://v3.openstates.org/bills?")
    assert params["jurisdiction"] == ["ca"] and params["q"] == ["housing"]
    assert params["per_page"] == ["2"] and params["page"] == ["1"]
    assert params["include"] == ["sponsorships"]
    assert secret not in url
    assert request["headers"].get("X-API-Key") == secret
    assert result["count"] == 1 and result["matched"] == 1 and result["truncated"] is False
    bill = result["bills"][0]
    assert bill["id"] == "ocd-bill/abc" and bill["number"] == "AB 1"
    assert bill["title"] == "Housing Affordability Act"
    assert bill["status"] == "Read first time" and bill["sponsor"] == "Jane Doe"
    assert bill["introduced"] == "2026-12-01" and bill["jurisdiction"] == "California"
    assert bill["url"] == "https://openstates.org/ca/bills/20252026/AB1/"
    assert bill["source"] == "openstates"


def test_bills_us_missing_key_validation_and_rejected_key(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.delenv("OPENSTATES_API_KEY", raising=False)
    store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    with pytest.raises(store_mod.StoreError) as exc:
        store.bills("us", jurisdiction="ca", query="housing")
    assert exc.value.reason == "missing_key"
    assert "OPENSTATES_API_KEY" in str(exc.value)

    keyed = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES), openstates_api_key="k-1")
    with pytest.raises(store_mod.StoreError) as exc:
        keyed.bills("us", query="housing")
    assert exc.value.reason == "invalid_arguments"
    with pytest.raises(store_mod.StoreError) as exc:
        keyed.bills("us", jurisdiction="cali", query="housing")
    assert exc.value.reason == "invalid_arguments"

    rejected = _store(
        tmp_path, FakeFetcher([("/bills?jurisdiction=ca", (403, {"detail": "bad key"}))]),
        openstates_api_key="secret-key-xyz",
    )
    with pytest.raises(store_mod.StoreError) as exc:
        rejected.bills("us", jurisdiction="ca")
    assert exc.value.reason == "unauthorized" and exc.value.status == 403
    assert "secret-key-xyz" not in str(exc.value)

    monkeypatch.setenv("OPENSTATES_API_KEY", "env-key-456")
    env_store = _store(tmp_path, FakeFetcher(DEFAULT_ROUTES))
    assert env_store.status()["sources"]["openstates"]["key_source"] == "env"
    assert env_store.status()["sources"]["openstates"]["configured"] is True


# ── debates ────────────────────────────────────────────────────────────────────


def test_debates_ca_speeches_skip_procedural(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.debates("ca", limit=5)
    debates_url = fake.requests[0]["url"]
    assert debates_url == "https://api.openparliament.ca/debates/?format=json&limit=1"
    speeches_url = fake.requests[1]["url"]
    assert speeches_url.startswith("https://api.openparliament.ca/speeches/?")
    assert _query(speeches_url)["document"] == ["/debates/2026/12/9/"]
    assert result["scanned_sittings"] == 1 and result["count"] == 1
    first = result["debates"][0]
    assert first["date"] == "2026-12-09"
    assert first["speaker"] == "Don Davies (Vancouver Kingsway, NDP)"
    assert first["excerpt_short"].startswith("Mr. Speaker, New Democrats")
    assert "procedural" not in first["excerpt_short"]
    assert first["source"] == "openparliament"
    assert first["url"] == "https://openparliament.ca/debates/2026/12/9/don-davies-1/"
    assert first["sitting"] == "182" and first["most_frequent_word"] == "security"
    assert all(row["speaker"] != "The Speaker" for row in result["debates"])
    assert all(row["excerpt_short"] != "Hear, hear!" for row in result["debates"])


def test_debates_ca_query_is_local_and_bounded(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.debates("ca", query="unions", limit=1)
    debates_url = fake.requests[0]["url"]
    assert _query(debates_url)["limit"] == ["5"]
    assert result["count"] == 1 and result["debates"][0]["speaker"].startswith("Don Davies")
    assert result["scanned_sittings"] == 1
    assert any("matched locally" in note for note in result["notes"])

    none = store.debates("ca", query="zzz-not-there", limit=5)
    assert none["count"] == 0 and none["scanned_sittings"] == 2
    assert any("No matching" in note for note in none["notes"])
    with pytest.raises(submodule("store").StoreError) as exc:
        store.debates("us")
    assert exc.value.reason == "unsupported_country"


def test_debates_uk_search_shape(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.debates("uk", query="economy", house="Commons", limit=2)
    url = fake.requests[0]["url"]
    params = _query(url)
    assert url.startswith("https://hansard-api.parliament.uk/search/debates.json?")
    assert params["queryParameters.searchTerm"] == ["economy"]
    assert params["queryParameters.house"] == ["Commons"]
    assert params["queryParameters.take"] == ["2"]
    assert params["queryParameters.orderBy"] == ["SittingDateDesc"]
    row = result["debates"][0]
    assert row["topic"] == "Scotland’s Economy" and row["date"] == "2026-12-16"
    assert row["speaker"] is None and row["excerpt_short"] is None
    assert row["url"] == (
        "https://hansard-api.parliament.uk/debates/debate/41ED9476-4657-4CB6-A2EC-549ED596C24E.json"
    )
    assert row["location"] == "Westminster Hall"
    assert row["source"] == "hansard" and result["matched"] == 767 and result["truncated"] is True
    assert any("not in the search response" in note for note in result["notes"])


# ── votes ──────────────────────────────────────────────────────────────────────


def test_votes_ca_and_query_filter(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.votes("ca", limit=2)
    assert fake.requests[0]["url"] == "https://api.openparliament.ca/votes/?format=json&limit=2"
    assert result["count"] == 2
    first = result["votes"][0]
    assert first["date"] == "2026-12-08"
    assert first["subject"].startswith("3rd reading and adoption of Bill C-44")
    assert first["result"] == "Passed"
    assert first["votes_for"] == 168 and first["votes_against"] == 151 and first["paired"] == 8
    assert first["url"] == "https://openparliament.ca/votes/45-1/250/"
    assert first["bill_url"] == "https://openparliament.ca/bills/45-1/C-44/"
    assert first["source"] == "openparliament"

    filtered = store.votes("ca", query="report stage", limit=5)
    assert _query(fake.requests[-1]["url"])["limit"] == ["50"]
    assert filtered["count"] == 1 and filtered["votes"][0]["result"] == "Failed"
    assert any("matched locally" in note for note in filtered["notes"])

    none = store.votes("ca", query="zzz", limit=5)
    assert none["count"] == 0 and any("No votes matched" in note for note in none["notes"])


def test_votes_uk_divisions_and_derived_result(tmp_path):
    fake = FakeFetcher(DEFAULT_ROUTES)
    store = _store(tmp_path, fake)
    result = store.votes("uk", limit=3)
    url = fake.requests[0]["url"]
    params = _query(url)
    assert url.startswith("https://hansard-api.parliament.uk/search/divisions.json?")
    assert params["queryParameters.house"] == ["Commons"]
    assert params["queryParameters.take"] == ["3"]
    assert params["queryParameters.orderBy"] == ["SittingDateDesc"]
    assert result["count"] == 3 and result["matched"] == 5385 and result["truncated"] is True
    first = result["votes"][0]
    assert first["date"] == "2026-12-16" and first["subject"] == "Defence Spending"
    assert first["result"] == "Question accordingly agreed to."
    assert first["votes_for"] == 275 and first["votes_against"] == 2
    assert first["passed"] is True and first["result_derived"] is False
    assert first["url"] == (
        "https://hansard-api.parliament.uk/debates/division/7E3812C3-FFB0-43CC-B8AF-FFB95EB8DA30.json"
    )
    second = result["votes"][1]
    assert second["result"] == "Question accordingly negatived." and second["passed"] is False
    third = result["votes"][2]
    assert third["result"] == "Passed" and third["result_derived"] is True and third["passed"] is True
    assert any("derived" in note for note in result["notes"])

    with pytest.raises(submodule("store").StoreError) as exc:
        store.votes("uk", house="Welsh")
    assert exc.value.reason == "invalid_arguments"


# ── transport / errors ─────────────────────────────────────────────────────────


def test_urllib_fetch_refuses_non_https_without_network():
    store_mod = submodule("store")
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("http://api.openparliament.ca/politicians/")
    assert exc.value.reason == "invalid_url"
    with pytest.raises(store_mod.StoreError) as exc:
        store_mod.urllib_fetch("https://user:pass@api.openparliament.ca/politicians/")
    assert exc.value.reason == "invalid_url"


def test_http_parse_and_size_errors(tmp_path):
    store_mod = submodule("store")
    for status, reason in ((503, "upstream"), (404, "not_found"), (429, "rate_limit")):
        fake = FakeFetcher([("/politicians/", (status, b"error"))])
        with pytest.raises(store_mod.StoreError) as exc:
            _store(tmp_path, fake).members("ca", limit=1)
        assert exc.value.reason == reason
    bad = FakeFetcher([("/politicians/", (200, b"<html>not json</html>"))])
    with pytest.raises(store_mod.StoreError) as exc:
        _store(tmp_path, bad).members("ca", limit=1)
    assert exc.value.reason == "bad_response"
    big = FakeFetcher([("/politicians/", (200, b"{" + b" " * (4 * 1024 * 1024) + b"}"))])
    with pytest.raises(store_mod.StoreError) as exc:
        _store(tmp_path, big).members("ca", limit=1)
    assert exc.value.reason == "too_large"


# ── tools / CLI ────────────────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENSTATES_API_KEY", raising=False)
    tools_mod = submodule("tools")
    services = FakeServices(profile_home=tmp_path, settings=_settings()).to_services()
    result = tools_mod.handle_bills(services, tools_mod.BillsParams(country="uk"))
    assert isinstance(result, ToolError) and result.details["reason"] == "unsupported_country"
    result = tools_mod.handle_members(services, tools_mod.MembersParams(country="us"))
    assert isinstance(result, ToolError) and result.details["reason"] == "unsupported_country"
    result = tools_mod.handle_votes(services, tools_mod.VotesParams(country="us"))
    assert isinstance(result, ToolError) and result.details["reason"] == "unsupported_country"
    result = tools_mod.handle_debates(services, tools_mod.DebatesParams(country="us"))
    assert isinstance(result, ToolError) and result.details["reason"] == "unsupported_country"
    result = tools_mod.handle_bills(
        services, tools_mod.BillsParams(country="us", jurisdiction="ca", query="housing")
    )
    assert isinstance(result, ToolError) and result.details["reason"] == "missing_key"


def test_tools_through_testhost(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENSTATES_API_KEY", raising=False)
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path, openstates_api_key="test-key-123") as host:
        status = host.call_tool("parliament_status", {})
        assert status["plugin"] == "parliament-desk"
        assert status["sources"]["openstates"]["configured"] is True

        members = host.call_tool("parliament_members", {"country": "ca", "limit": 2})
        assert members["count"] == 2 and members["members"][0]["name"] == "Ziad Aboultaif"

        uk_members = host.call_tool("parliament_members", {"country": "uk", "query": "Starmer"})
        assert uk_members["members"][0]["party"] == "Labour"

        bills = host.call_tool("parliament_bills", {"country": "ca", "session": "45-1", "limit": 2})
        assert bills["bills"][0]["short_title"] == "Affordability and Housing Act"

        us_bills = host.call_tool("parliament_bills", {
            "country": "us", "jurisdiction": "ca", "query": "housing", "limit": 2,
        })
        assert us_bills["bills"][0]["number"] == "AB 1"

        debates = host.call_tool("parliament_debates", {"country": "uk", "query": "economy", "limit": 2})
        assert debates["debates"][0]["topic"] == "Scotland’s Economy"

        ca_debates = host.call_tool("parliament_debates", {"country": "ca", "limit": 5})
        assert ca_debates["count"] == 1

        votes = host.call_tool("parliament_votes", {"country": "uk", "limit": 3})
        assert votes["votes"][2]["result_derived"] is True

        ca_votes = host.call_tool("parliament_votes", {"country": "ca", "limit": 2})
        assert ca_votes["votes"][0]["votes_for"] == 168

        unsupported = host.call_tool("parliament_bills", {"country": "uk"})
        assert isinstance(unsupported, ToolError) and unsupported.details["reason"] == "unsupported_country"

        again = host.call_tool("parliament_members", {"country": "ca", "limit": 2})
        assert again["count"] == 2


def test_tool_argument_validation_and_missing_key(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENSTATES_API_KEY", raising=False)
    with _host(tmp_path) as host:
        with pytest.raises(ArgumentError):
            host.call_tool("parliament_members", {"country": "de"})
        with pytest.raises(ArgumentError):
            host.call_tool("parliament_members", {"country": "ca", "limit": 26})
        with pytest.raises(ArgumentError):
            host.call_tool("parliament_votes", {"country": "ca", "limit": 21})
        with pytest.raises(ArgumentError):
            host.call_tool("parliament_bills", {"country": "ca", "query": "x" * 121})
        with pytest.raises(ArgumentError):
            host.call_tool("parliament_debates", {"country": "ca", "house": "European"})
        missing = host.call_tool("parliament_bills", {"country": "us", "jurisdiction": "ca"})
        assert isinstance(missing, ToolError) and missing.details["reason"] == "missing_key"


def test_tool_http_failure_is_a_tool_error(tmp_path, monkeypatch):
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher([
        ("/politicians/", (503, b"down")),
        ("/bills/?format=json", (404, b"missing")),
    ]))
    with _host(tmp_path) as host:
        members = host.call_tool("parliament_members", {"country": "ca"})
        assert isinstance(members, ToolError) and members.details["reason"] == "upstream"
        bills = host.call_tool("parliament_bills", {"country": "ca"})
        assert isinstance(bills, ToolError) and bills.details["reason"] == "not_found"


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENSTATES_API_KEY", raising=False)
    store_mod = submodule("store")
    monkeypatch.setattr(store_mod, "urllib_fetch", FakeFetcher(DEFAULT_ROUTES))
    with _host(tmp_path, openstates_api_key="test-key-123") as host:
        root = host.run_command("parliament", [])
        assert root.status == 0 and "Usage: eva parliament status" in root.text

        status = host.run_command("parliament status", ["--json"])
        assert status.status == 0 and json.loads(status.text)["plugin"] == "parliament-desk"

        members = host.run_command("parliament members", ["ca", "--limit", "2", "--json"])
        assert members.status == 0 and json.loads(members.text)["count"] == 2

        human = host.run_command("parliament members", ["ca", "--limit", "2"])
        assert human.status == 0 and "Ziad Aboultaif" in human.text

        bills = host.run_command("parliament bills", ["ca", "--session", "45-1", "--limit", "2", "--json"])
        assert bills.status == 0 and json.loads(bills.text)["bills"][0]["number"] == "C-42"

        us_bills = host.run_command("parliament bills", [
            "us", "--jurisdiction", "ca", "--query", "housing", "--json",
        ])
        assert us_bills.status == 0 and json.loads(us_bills.text)["bills"][0]["number"] == "AB 1"

        debates = host.run_command("parliament debates", ["uk", "--query", "economy", "--json"])
        assert debates.status == 0 and json.loads(debates.text)["count"] == 1

        votes = host.run_command("parliament votes", ["uk", "--limit", "3", "--json"])
        assert votes.status == 0 and json.loads(votes.text)["count"] == 3

        bad_uk = host.run_command("parliament bills", ["uk"])
        assert bad_uk.status == 1 and bad_uk.text.startswith("✗")

        with pytest.raises(Exception):
            host.run_command("parliament votes", ["uk", "--house", "Welsh"])

    with _host(tmp_path) as host:
        missing = host.run_command("parliament bills", ["us", "--jurisdiction", "ca"])
        assert missing.status == 1 and missing.text.startswith("✗") and "OpenStates" in missing.text
