"""elections-desk: Google Civic normalization, key handling, errors, tools and CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from email.message import Message

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from elections_desk_test_support import ROOT, load_package, submodule

PLUGIN_ID = "elections-desk"
ADDRESS = "1600 Pennsylvania Ave NW, Washington, DC 20500"


class FakeFetcher:
    """Routes fetches by URL substring; returns (status, headers, bytes)."""

    def __init__(self, routes, *, default=None):
        self.routes = sorted(routes, key=lambda item: -len(item[0]))
        self.default = default
        self.requests = []

    def __call__(self, url, *, headers=None, timeout=20.0):
        self.requests.append(
            {"url": url, "headers": dict(headers or {}), "timeout": timeout}
        )
        for fragment, payload in self.routes:
            if fragment in url:
                return self._payload(url, payload)
        if self.default is not None:
            return self._payload(url, self.default)
        raise AssertionError(f"unexpected fetch: {url}")

    @staticmethod
    def _payload(url, payload):
        if callable(payload):
            payload = payload(url)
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


def _params(url):
    return {
        key: values[0]
        for key, values in urllib.parse.parse_qs(
            urllib.parse.urlsplit(url).query, keep_blank_values=True
        ).items()
    }


ELECTIONS = {
    "kind": "civicinfo#electionsQueryResponse",
    "elections": [
        {"id": 2000, "name": "VIP Test Election", "electionDay": "2027-11-02",
         "ocdDivisionId": "ocd-division/country:us"},
        {"id": "2020", "name": "General Election", "electionDay": "2026-11-03",
         "ocdDivisionId": "ocd-division/country:us"},
        {"id": 2002, "name": "Primary", "electionDay": "2027-06-15"},
        "malformed",
        {"name": ""},
    ],
}

VOTER_INFO = {
    "kind": "civicinfo#voterInfoResponse",
    "election": {
        "id": 2000, "name": "VIP Test Election", "electionDay": "2027-11-02",
        "ocdDivisionId": "ocd-division/country:us",
    },
    "otherElections": [
        {"id": "2001", "name": "Local Runoff", "electionDay": "2027-06-15",
         "ocdDivisionId": "ocd-division/country:us/state:dc"},
    ],
    "normalizedInput": {
        "locationName": "", "line1": "1600 Pennsylvania Ave NW", "line2": "", "line3": "",
        "city": "Washington", "state": "DC", "zip": "20500",
    },
    "mailOnly": False,
    "pollingLocations": [
        {
            "address": {
                "locationName": "Precinct 1", "line1": "1350 Pennsylvania Ave NW",
                "line2": "", "line3": "", "city": "Washington", "state": "DC", "zip": "20004",
            },
            "notes": "Enter on 14th St",
            "pollingHours": "7am-8pm",
            "latitude": "38.8951",
            "longitude": -77.0364,
            "sources": [{"name": "DC BOE", "official": True}],
        },
        {
            "name": "Precinct 2",
            "address": {"line1": "2000 K St NW", "city": "Washington", "state": "DC", "zip": "20006"},
            "pollingHours": "7am-8pm",
        },
        "malformed",
    ],
    "earlyVoteSites": [
        {
            "name": "Early Center",
            "address": {"line1": "441 4th St NW", "city": "Washington", "state": "DC", "zip": "20001"},
            "pollingHours": "8:30am-7pm",
            "startDate": "2027-10-25",
            "endDate": "2027-11-01",
            "voterServices": "Early voting",
        }
    ],
    "dropOffLocations": [
        {
            "name": "Drop Box 1",
            "address": {"line1": "441 4th St NW", "city": "Washington", "state": "DC", "zip": "20001"},
            "pollingHours": "24 hours",
        }
    ],
    "contests": [
        {
            "type": "General",
            "office": "Mayor",
            "level": ["locality"],
            "roles": ["headOfGovernment"],
            "district": {"name": "District of Columbia", "scope": "cityWide", "id": "dc"},
            "numberElected": 1,
            "numberVotingFor": 1,
            "ballotPlacement": 1,
            "special": "No",
            "candidates": [
                {
                    "name": "Jane Doe", "party": "Independent",
                    "candidateUrl": "https://example.invalid/jane", "phone": "202-555-0100",
                    "orderOnBallot": 1, "channels": [{"type": "Twitter", "id": "janedoe"}],
                },
                {"name": "John Roe", "party": "Example Party", "email": "john@example.invalid"},
            ],
            "sources": [{"name": "DC BOE", "official": True}],
        },
        {
            "type": "Referendum",
            "ballotTitle": "Initiative 1",
            "referendumTitle": "Initiative 1",
            "referendumText": "Shall the example be adopted?",
            "referendumBallotResponses": ["Yes", "No"],
            "special": "Yes",
            "level": ["statewide"],
            "roles": [],
        },
        "bogus",
    ],
    "state": [
        {
            "name": "District of Columbia",
            "electionAdministrationBody": {
                "name": "D.C. Board of Elections",
                "electionInfoUrl": "https://example.invalid/elections",
                "electionRegistrationUrl": "https://example.invalid/register",
                "electionRegistrationConfirmationUrl": "https://example.invalid/confirm",
                "absenteeVotingInfoUrl": "https://example.invalid/absentee",
                "votingLocationFinderUrl": "https://example.invalid/find",
                "ballotInfoUrl": "https://example.invalid/ballot",
                "electionRulesUrl": "https://example.invalid/rules",
                "voter_services": ["Absentee voting"],
                "hoursOfOperation": "8:30am-4:30pm",
                "physicalAddress": {"line1": "1015 Half St SE", "city": "Washington", "state": "DC", "zip": "20003"},
                "correspondenceAddress": {"line1": "PO Box 1", "city": "Washington", "state": "DC", "zip": "20003"},
                "electionOfficials": [
                    {
                        "name": "Eve Example", "title": "Executive Director",
                        "officePhoneNumber": "202-555-0199", "faxNumber": "202-555-0198",
                        "emailAddress": "eve@example.invalid",
                    }
                ],
            },
            "local_jurisdiction": {
                "name": "DC Local",
                "electionAdministrationBody": {
                    "name": "Local Board",
                    "ballotInfoUrl": "https://example.invalid/local-ballot",
                },
            },
            "sources": [{"name": "DC BOE", "official": True}],
        }
    ],
}

REPS = {
    "kind": "civicinfo#representativeInfoResponse",
    "normalizedInput": {
        "line1": "1600 Pennsylvania Ave NW", "city": "Washington", "state": "DC", "zip": "20500",
    },
    "divisions": {
        "ocd-division/country:us": {"name": "United States", "officeIndices": [0]},
        "ocd-division/country:us/state:dc": {
            "name": "District of Columbia", "alsoKnownAs": ["DC"], "officeIndices": [1],
        },
    },
    "offices": [
        {
            "name": "President of the United States",
            "divisionId": "ocd-division/country:us",
            "levels": ["country"],
            "roles": ["headOfState", "headOfGovernment"],
            "sources": [{"name": "Gov Project", "official": False}],
            "officialIndices": [0],
        },
        {
            "name": "Mayor",
            "divisionId": "ocd-division/country:us/state:dc",
            "levels": ["locality"],
            "roles": ["headOfGovernment"],
            "officialIndices": [1, 99],
        },
    ],
    "officials": [
        {
            "name": "Alex Example", "party": "Independent",
            "phones": ["202-555-0100"], "urls": ["https://example.invalid/president"],
            "emails": ["alex@example.invalid"], "photoUrl": "https://example.invalid/photo.jpg",
            "address": [{"line1": "The White House", "city": "Washington", "state": "DC", "zip": "20500"}],
            "channels": [{"type": "Twitter", "id": "alexexample"}],
        },
        {
            "name": "Dana Example", "party": "Example Party",
            "phones": ["202-555-0200", ""], "urls": ["https://example.invalid/mayor"],
            "address": {"line1": "441 4th St NW", "city": "Washington", "state": "DC", "zip": "20001"},
        },
    ],
}


def _store(tmp_path, fetcher=None, *, settings=None, secrets=None, environ=None):
    store_mod = submodule("store")
    base = {"timeout_seconds": 20}
    if settings:
        base.update(settings)
    services = FakeServices(
        profile_home=tmp_path, settings=base, secrets=secrets or {}
    ).to_services()
    env = {} if environ is None else environ
    return store_mod.ElectionsStore(services, fetcher=fetcher, environ=env)


def _host(tmp_path, **settings):
    module = load_package()
    base = {"timeout_seconds": 20}
    base.update(settings)
    services = FakeServices(profile_home=tmp_path, settings=base)
    return TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("GOOGLE_CIVIC_API_KEY", raising=False)


# ── manifest / declarations ────────────────────────────────────────────────────


def test_manifest_tool_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "elections_list",
        "elections_representatives",
        "elections_status",
        "elections_voter_info",
    ]
    assert {tool.toolset for tool in module.plugin.tools} == {"elections-desk"}
    declarations = module.plugin.declarations()
    assert declarations["provides_tools"] == names
    assert declarations["provides_hooks"] == []
    assert declarations["provides_middleware"] == []
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: elections-desk" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "kind: standalone" in text
    assert "google_civic_api_key:" in text and "GOOGLE_CIVIC_API_KEY" in text
    assert "timeout_seconds:" in text
    for name in names:
        assert f"  - {name}" in text
    assert (ROOT / "assets" / "banner.png").is_file()
    assert (ROOT / "LICENSE").stat().st_size > 0
    assert (ROOT / "README.md").stat().st_size > 800


# ── status / key resolution ───────────────────────────────────────────────────


def test_status_and_key_resolution(tmp_path):
    fetcher = FakeFetcher([])
    status = _store(tmp_path, fetcher).status()
    assert status["plugin"] == "elections-desk"
    assert status["key_configured"] is False and status["key_source"] is None
    assert status["api_base"] == "https://www.googleapis.com/civicinfo/v2"
    assert "2025-04-30" in status["availability"]["representatives"]
    assert "access_key" not in json.dumps(status).lower()  # no accidental key names
    joined_notes = " ".join(status["verified_notes"])
    assert "403" in joined_notes and "API_KEY_INVALID" in joined_notes
    assert "INVALID_TEST_KEY" in joined_notes
    canada = status["canada"]
    assert canada["status"] == "link_only" and canada["clean_keyless_api"] is False
    assert "elections.ca" in canada["voter_information_service_url"]
    assert status["caveats"]

    status = _store(tmp_path, fetcher, settings={"google_civic_api_key": "SETTING_KEY"}).status()
    assert status["key_configured"] is True and status["key_source"] == "setting"
    assert "SETTING_KEY" not in json.dumps(status)

    status = _store(tmp_path, fetcher, environ={"GOOGLE_CIVIC_API_KEY": "ENV_KEY"}).status()
    assert status["key_configured"] is True and status["key_source"] == "env"
    assert "ENV_KEY" not in json.dumps(status)

    status = _store(
        tmp_path, fetcher,
        settings={"google_civic_api_key": "SETTING_KEY"},
        environ={"GOOGLE_CIVIC_API_KEY": "ENV_KEY"},
    ).status()
    assert status["key_source"] == "setting"

    status = _store(tmp_path, fetcher, secrets={"GOOGLE_CIVIC_API_KEY": "SECRET_KEY"}).status()
    assert status["key_configured"] is True and status["key_source"] == "secret"
    assert "SECRET_KEY" not in json.dumps(status)


# ── elections list ─────────────────────────────────────────────────────────────


def test_list_elections_request_and_normalization(tmp_path):
    fake = FakeFetcher([("/civicinfo/v2/elections", ELECTIONS)])
    store = _store(
        tmp_path, fake,
        settings={"google_civic_api_key": "KEY_ABC", "timeout_seconds": 15},
    )
    result = store.list_elections(limit=2)
    request = fake.requests[0]
    parsed = urllib.parse.urlsplit(request["url"])
    assert parsed.path == "/civicinfo/v2/elections"
    assert _params(request["url"]) == {"key": "KEY_ABC"}
    assert request["headers"]["Accept"] == "application/json"
    assert request["timeout"] == 15.0
    assert parsed.hostname == "www.googleapis.com" and parsed.scheme == "https"

    assert result["limit"] == 2 and result["count"] == 2 and result["total"] == 3
    assert result["truncated"] is True
    first = result["elections"][0]
    assert first == {
        "id": "2000", "name": "VIP Test Election", "election_day": "2027-11-02",
        "ocd_division_id": "ocd-division/country:us",
    }
    assert result["elections"][1]["id"] == "2020"
    assert any("Skipped 2 malformed" in note for note in result["notes"])
    assert "KEY_ABC" not in json.dumps(result)
    assert "key" not in _params(result["source_url"])
    assert "KEY_ABC" not in result["source_url"]

    full = store.list_elections()
    assert full["limit"] == 20 and full["count"] == 3 and full["truncated"] is False
    assert full["elections"][2] == {
        "id": "2002", "name": "Primary", "election_day": "2027-06-15",
        "ocd_division_id": None,
    }


def test_list_elections_empty_and_validation(tmp_path):
    store_mod = submodule("store")
    fake = FakeFetcher([("/civicinfo/v2/elections", {"kind": "civicinfo#electionsQueryResponse", "elections": []})])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
    result = store.list_elections(limit=50)
    assert result["limit"] == 50 and result["count"] == 0 and result["total"] == 0
    assert any("no available elections" in note for note in result["notes"])

    for bad in (0, 51, -1, True, "abc"):
        with pytest.raises(store_mod.ElectionsError) as exc:
            store.list_elections(limit=bad)
        assert exc.value.reason == "invalid_limit"


# ── voter info ─────────────────────────────────────────────────────────────────


def test_voter_info_request_and_normalization(tmp_path):
    fake = FakeFetcher([("/civicinfo/v2/voterinfo", VOTER_INFO)])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "KEY_VI"})
    result = store.voter_info(ADDRESS, "2000")
    request = fake.requests[0]
    params = _params(request["url"])
    assert urllib.parse.urlsplit(request["url"]).path == "/civicinfo/v2/voterinfo"
    assert params == {"address": ADDRESS, "electionId": "2000", "key": "KEY_VI"}
    assert request["headers"]["Accept"] == "application/json"
    assert "key" not in _params(result["source_url"])
    assert "KEY_VI" not in json.dumps(result)

    assert result["election_id"] == "2000"
    assert result["election"]["id"] == "2000"
    assert result["election"]["name"] == "VIP Test Election"
    assert result["other_elections"] == [{
        "id": "2001", "name": "Local Runoff", "election_day": "2027-06-15",
        "ocd_division_id": "ocd-division/country:us/state:dc",
    }]
    normalized = result["normalized_address"]
    assert normalized["formatted"] == ADDRESS
    assert normalized["line1"] == "1600 Pennsylvania Ave NW"
    assert normalized["city"] == "Washington" and normalized["state"] == "DC"
    assert result["mail_only"] is False

    assert len(result["polling_locations"]) == 2
    first = result["polling_locations"][0]
    assert first["name"] == "Precinct 1"
    assert first["address"]["formatted"] == "1350 Pennsylvania Ave NW, Washington, DC 20004"
    assert first["address"]["location_name"] == "Precinct 1"
    assert first["polling_hours"] == "7am-8pm"
    assert first["notes"] == "Enter on 14th St"
    assert first["latitude"] == 38.8951 and first["longitude"] == -77.0364
    assert first["sources"] == [{"name": "DC BOE", "official": True}]
    second = result["polling_locations"][1]
    assert second["name"] == "Precinct 2"
    assert second["address"]["formatted"] == "2000 K St NW, Washington, DC 20006"
    assert second["sources"] == []

    assert len(result["early_vote_sites"]) == 1
    early = result["early_vote_sites"][0]
    assert early["name"] == "Early Center"
    assert early["start_date"] == "2027-10-25" and early["end_date"] == "2027-11-01"
    assert early["voter_services"] == "Early voting"
    assert len(result["drop_off_locations"]) == 1
    assert result["drop_off_locations"][0]["name"] == "Drop Box 1"

    assert len(result["contests"]) == 2
    mayor, referendum = result["contests"]
    assert mayor["type"] == "General" and mayor["office"] == "Mayor"
    assert mayor["special"] is False
    assert mayor["levels"] == ["locality"] and mayor["roles"] == ["headOfGovernment"]
    assert mayor["district"] == {
        "name": "District of Columbia", "scope": "cityWide", "id": "dc",
    }
    assert mayor["number_elected"] == 1 and mayor["number_voting_for"] == 1
    assert mayor["ballot_placement"] == 1
    assert [c["name"] for c in mayor["candidates"]] == ["Jane Doe", "John Roe"]
    jane = mayor["candidates"][0]
    assert jane["candidate_url"] == "https://example.invalid/jane"
    assert jane["phone"] == "202-555-0100" and jane["order_on_ballot"] == 1
    assert jane["channels"] == [{"type": "Twitter", "id": "janedoe"}]
    assert mayor["referendum"] is None
    assert referendum["type"] == "Referendum" and referendum["special"] is True
    assert referendum["ballot_title"] == "Initiative 1"
    assert referendum["levels"] == ["statewide"]
    assert referendum["referendum"]["title"] == "Initiative 1"
    assert referendum["referendum"]["text"] == "Shall the example be adopted?"
    assert referendum["referendum"]["ballot_responses"] == ["Yes", "No"]

    assert len(result["election_officials"]) == 1
    jurisdiction = result["election_officials"][0]
    assert jurisdiction["name"] == "District of Columbia"
    body = jurisdiction["administration_body"]
    assert body["name"] == "D.C. Board of Elections"
    assert body["election_info_url"] == "https://example.invalid/elections"
    assert body["absentee_voting_info_url"] == "https://example.invalid/absentee"
    assert body["ballot_info_url"] == "https://example.invalid/ballot"
    assert body["voter_services"] == ["Absentee voting"]
    assert body["hours_of_operation"] == "8:30am-4:30pm"
    assert body["physical_address"]["formatted"] == "1015 Half St SE, Washington, DC 20003"
    assert body["election_officials"][0] == {
        "name": "Eve Example", "title": "Executive Director",
        "office_phone_number": "202-555-0199", "fax_number": "202-555-0198",
        "email_address": "eve@example.invalid",
    }
    local = jurisdiction["local_jurisdiction"]
    assert local["name"] == "DC Local"
    assert local["administration_body"]["ballot_info_url"] == "https://example.invalid/local-ballot"
    assert local["local_jurisdiction"] is None

    links = result["voting_links"]
    assert links["absentee_voting_info_urls"] == ["https://example.invalid/absentee"]
    assert links["ballot_info_urls"] == [
        "https://example.invalid/ballot", "https://example.invalid/local-ballot",
    ]
    assert links["voting_location_finder_urls"] == ["https://example.invalid/find"]
    assert links["election_info_urls"] == ["https://example.invalid/elections"]
    assert result["counts"] == {
        "other_elections": 1, "polling_locations": 2, "early_vote_sites": 1,
        "drop_off_locations": 1, "contests": 2, "election_officials": 1,
    }


def test_voter_info_without_election_id_and_defensive_fields(tmp_path):
    fake = FakeFetcher([("/civicinfo/v2/voterinfo", VOTER_INFO)])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
    result = store.voter_info(ADDRESS)
    params = _params(fake.requests[0]["url"])
    assert params == {"address": ADDRESS, "key": "K"}
    assert result["election_id"] is None

    sparse = {
        "kind": "civicinfo#voterInfoResponse",
        "mailOnly": "true",
        "pollingLocations": "not-a-list",
        "contests": [None, 5],
        "state": [{"name": "Nowhere"}],
        "normalizedInput": {},
    }
    fake = FakeFetcher([("/civicinfo/v2/voterinfo", sparse)])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
    result = store.voter_info(ADDRESS, "2000")
    assert result["polling_locations"] == []
    assert result["early_vote_sites"] == [] and result["drop_off_locations"] == []
    assert result["contests"] == []
    assert result["mail_only"] is True
    assert result["election"] is None and result["other_elections"] == []
    assert result["normalized_address"]["formatted"] is None
    assert any("non-list pollingLocations" in note for note in result["notes"])
    assert len(result["election_officials"]) == 1
    assert result["election_officials"][0]["administration_body"] is None
    assert result["voting_links"]["absentee_voting_info_urls"] == []
    assert result["counts"]["polling_locations"] == 0


def test_voter_info_validation(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher([]), settings={"google_civic_api_key": "K"})
    for bad in ("", "   ", None, 123):
        with pytest.raises(store_mod.ElectionsError) as exc:
            store.voter_info(bad)
        assert exc.value.reason == "missing_address"
    with pytest.raises(store_mod.ElectionsError) as exc:
        store.voter_info("x" * 501)
    assert exc.value.reason == "invalid_address"
    for bad in ("abc", "12x", "-1", "123456789012345678901", True):
        with pytest.raises(store_mod.ElectionsError) as exc:
            store.voter_info(ADDRESS, bad)
        assert exc.value.reason == "invalid_election_id"
    # Blank election_id is treated as omitted (validated before any network call using a route).
    fake = FakeFetcher([("/civicinfo/v2/voterinfo", VOTER_INFO)])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
    assert store.voter_info(ADDRESS, "   ")["election_id"] is None
    assert "electionId" not in _params(fake.requests[0]["url"])


# ── representatives ────────────────────────────────────────────────────────────


def test_representatives_request_and_normalization(tmp_path):
    fake = FakeFetcher([("/civicinfo/v2/representatives", REPS)])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "KEY_REP"})
    result = store.representatives(ADDRESS)
    request = fake.requests[0]
    assert urllib.parse.urlsplit(request["url"]).path == "/civicinfo/v2/representatives"
    assert _params(request["url"]) == {"address": ADDRESS, "key": "KEY_REP"}
    assert "key" not in _params(result["source_url"])
    assert "KEY_REP" not in json.dumps(result)

    assert result["normalized_address"]["formatted"] == ADDRESS
    assert result["count"] == 2
    alex, dana = result["officials"]
    assert alex["name"] == "Alex Example" and alex["party"] == "Independent"
    assert alex["phones"] == ["202-555-0100"]
    assert alex["urls"] == ["https://example.invalid/president"]
    assert alex["emails"] == ["alex@example.invalid"]
    assert alex["photo_url"] == "https://example.invalid/photo.jpg"
    assert alex["addresses"][0]["formatted"] == "The White House, Washington, DC 20500"
    assert alex["channels"] == [{"type": "Twitter", "id": "alexexample"}]
    assert alex["offices"] == [{
        "name": "President of the United States", "division_id": "ocd-division/country:us",
        "levels": ["country"], "roles": ["headOfState", "headOfGovernment"],
    }]
    assert dana["name"] == "Dana Example" and dana["party"] == "Example Party"
    assert dana["phones"] == ["202-555-0200"]
    assert dana["urls"] == ["https://example.invalid/mayor"]
    assert dana["emails"] == [] and dana["photo_url"] is None and dana["channels"] == []
    assert dana["addresses"][0]["formatted"] == "441 4th St NW, Washington, DC 20001"
    assert dana["offices"][0]["name"] == "Mayor"

    assert len(result["offices"]) == 2
    president, mayor = result["offices"]
    assert president["name"] == "President of the United States"
    assert president["official_indices"] == [0]
    assert president["official_names"] == ["Alex Example"]
    assert president["sources"] == [{"name": "Gov Project", "official": False}]
    assert mayor["name"] == "Mayor"
    assert mayor["official_indices"] == [1]  # index 99 is out of range and dropped
    assert mayor["official_names"] == ["Dana Example"]

    assert set(result["divisions"]) == {
        "ocd-division/country:us", "ocd-division/country:us/state:dc",
    }
    assert result["divisions"]["ocd-division/country:us/state:dc"] == {
        "name": "District of Columbia", "also_known_as": ["DC"], "office_indices": [1],
    }
    assert result["counts"] == {"officials": 2, "offices": 2, "divisions": 2}
    assert any("turned down" in note and "2025-04-30" in note for note in result["notes"])


def test_representatives_deprecation_and_error_messages(tmp_path):
    store_mod = submodule("store")
    not_found = {"error": {"code": 404, "message": "Not Found", "status": "NOT_FOUND"}}
    fake = FakeFetcher([("/civicinfo/v2/representatives", (404, not_found))])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
    with pytest.raises(store_mod.ElectionsError) as exc:
        store.representatives(ADDRESS)
    assert exc.value.reason == "not_found"
    assert "turned down" in str(exc.value) and "2025-04-30" in str(exc.value)

    denied = {"error": {"code": 403, "message": "Permission denied on the service.",
                        "status": "PERMISSION_DENIED"}}
    fake = FakeFetcher([("/civicinfo/v2/representatives", (403, denied))])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
    with pytest.raises(store_mod.ElectionsError) as exc:
        store.representatives(ADDRESS)
    assert exc.value.reason == "permission_denied"
    assert "turned down" in str(exc.value)

    invalid_key = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                             "status": "INVALID_ARGUMENT",
                             "errors": [{"reason": "badRequest", "message": "API key not valid."}],
                             "details": [{"reason": "API_KEY_INVALID"}]}}
    fake = FakeFetcher([("/civicinfo/v2/representatives", (400, invalid_key))])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
    with pytest.raises(store_mod.ElectionsError) as exc:
        store.representatives(ADDRESS)
    assert exc.value.reason == "invalid_key"
    assert "GOOGLE_CIVIC_API_KEY" in str(exc.value)

    # A 404 on /elections does NOT get the representatives turndown note.
    fake = FakeFetcher([("/civicinfo/v2/elections", (404, not_found))])
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
    with pytest.raises(store_mod.ElectionsError) as exc:
        store.list_elections()
    assert exc.value.reason == "not_found"
    assert "turned down" not in str(exc.value)


def test_representatives_malformed_payloads(tmp_path):
    store_mod = submodule("store")
    for payload in (
        {"foo": 1},
        {"kind": "civicinfo#representativeInfoResponse", "officials": "nope"},
        {"kind": "civicinfo#representativeInfoResponse", "offices": {}},
        [],
        {"kind": "civicinfo#representativeInfoResponse", "officials": [None, 5], "offices": []},
    ):
        fake = FakeFetcher([("/civicinfo/v2/representatives", payload)])
        store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
        if payload == {"kind": "civicinfo#representativeInfoResponse", "officials": [None, 5], "offices": []}:
            result = store.representatives(ADDRESS)
            assert result["count"] == 0 and result["offices"] == []
            assert any("Skipped 2 malformed" in note for note in result["notes"])
            continue
        with pytest.raises(store_mod.ElectionsError) as exc:
            store.representatives(ADDRESS)
        assert exc.value.reason == "invalid_response"


# ── errors / malformed / missing key ──────────────────────────────────────────


def test_missing_key_for_data_tools(tmp_path):
    store_mod = submodule("store")
    store = _store(tmp_path, FakeFetcher([]))
    for call in (
        lambda: store.list_elections(),
        lambda: store.voter_info(ADDRESS),
        lambda: store.representatives(ADDRESS),
    ):
        with pytest.raises(store_mod.ElectionsError) as exc:
            call()
        assert exc.value.reason == "missing_key"
        assert "GOOGLE_CIVIC_API_KEY" in str(exc.value)


def test_http_status_errors_and_redaction(tmp_path):
    store_mod = submodule("store")
    cases = {
        401: "unauthorized",
        403: "permission_denied",
        404: "not_found",
        429: "rate_limited",
        500: "http_error",
    }
    for status, reason in cases.items():
        fake = FakeFetcher([], default=(status, {"error": {"message": "failure KEY_XYZ", "status": "ERR"}}))
        store = _store(tmp_path, fake, settings={"google_civic_api_key": "KEY_XYZ"})
        with pytest.raises(store_mod.ElectionsError) as exc:
            store.list_elections()
        assert exc.value.reason == reason and exc.value.status == status
        assert "KEY_XYZ" not in str(exc.value)
        assert "***" in str(exc.value)

    bad_request = {"error": {"message": "bad address parameter", "status": "INVALID_ARGUMENT"}}
    fake = FakeFetcher([], default=(400, bad_request))
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "KEY_XYZ"})
    with pytest.raises(store_mod.ElectionsError) as exc:
        store.voter_info(ADDRESS)
    assert exc.value.reason == "invalid_request" and "bad address" in str(exc.value)

    api_key_invalid = {
        "error": {
            "code": 400, "message": "API key not valid. Please pass a valid API key.",
            "status": "INVALID_ARGUMENT",
            "errors": [{"message": "API key not valid.", "reason": "badRequest"}],
            "details": [{"reason": "API_KEY_INVALID"}],
        }
    }
    fake = FakeFetcher([], default=(400, api_key_invalid))
    store = _store(tmp_path, fake, settings={"google_civic_api_key": "KEY_XYZ"})
    with pytest.raises(store_mod.ElectionsError) as exc:
        store.list_elections()
    assert exc.value.reason == "invalid_key" and exc.value.status == 400
    assert "google_civic_api_key" in str(exc.value)


def test_malformed_payloads(tmp_path):
    store_mod = submodule("store")
    for payload in (
        b"", b"not json", b"[]", {"elections": "x"}, {"foo": 1},
        {"kind": "civicinfo#electionsQueryResponse"},
    ):
        fake = FakeFetcher([], default=(200, payload))
        store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
        with pytest.raises(store_mod.ElectionsError) as exc:
            store.list_elections()
        assert exc.value.reason == "invalid_response"

    for payload in (b"", b"not json", b"[]", {"foo": 1}):
        fake = FakeFetcher([], default=(200, payload))
        store = _store(tmp_path, fake, settings={"google_civic_api_key": "K"})
        with pytest.raises(store_mod.ElectionsError) as exc:
            store.voter_info(ADDRESS)
        assert exc.value.reason == "invalid_response"


# ── urllib transport with monkeypatched urlopen ────────────────────────────────


def test_urllib_fetch_allowlist_and_monkeypatched_urlopen(monkeypatch):
    store_mod = submodule("store")
    good = "https://www.googleapis.com/civicinfo/v2/elections?key=TOK"
    for url in (
        "http://www.googleapis.com/civicinfo/v2/elections?key=TOK",
        "https://evil.example/civicinfo/v2/elections?key=TOK",
        "https://user:pass@www.googleapis.com/civicinfo/v2/elections?key=TOK",
        "https://www.googleapis.com/civicinfo/v1/elections",
        "ftp://www.googleapis.com/civicinfo/v2/elections",
    ):
        with pytest.raises(store_mod.ElectionsError) as exc:
            store_mod.urllib_fetch(url)
        assert exc.value.reason == "invalid_url"

    captured = {}

    class FakeResponse:
        status = 200
        headers = {"Content-Type": "application/json"}

        def geturl(self):
            return good

        def read(self, n=-1):
            return b'{"elections": []}'

        def close(self):
            captured["closed"] = True

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    status, headers, raw = store_mod.urllib_fetch(good, timeout=9)
    assert status == 200 and headers["content-type"] == "application/json"
    assert b"elections" in raw
    assert captured["url"] == good and captured["timeout"] == 9.0
    assert captured["closed"] is True
    lowered = {k.lower(): v for k, v in captured["headers"].items()}
    assert lowered["user-agent"].startswith("EvaElectionsDesk/")
    assert lowered["accept"] == "application/json"

    def raise_http(status, body):
        def fake(request, timeout=None):
            message = Message()
            message["Content-Type"] = "application/json"
            raise urllib.error.HTTPError(good, status, "err", message, io.BytesIO(body))
        return fake

    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        raise_http(403, b'{"error":{"message":"Permission denied on the service.","status":"PERMISSION_DENIED"}}'),
    )
    with pytest.raises(store_mod.ElectionsError) as exc:
        store_mod.urllib_fetch(good)
    assert exc.value.reason == "permission_denied"

    monkeypatch.setattr(
        store_mod.urllib.request, "urlopen",
        raise_http(400, json.dumps({
            "error": {
                "message": "API key not valid. Please pass a valid API key.",
                "status": "INVALID_ARGUMENT",
                "details": [{"reason": "API_KEY_INVALID"}],
            }
        }).encode()),
    )
    with pytest.raises(store_mod.ElectionsError) as exc:
        store_mod.urllib_fetch(good)
    assert exc.value.reason == "invalid_key"

    def fake_network_error(request, timeout=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_network_error)
    with pytest.raises(store_mod.ElectionsError) as exc:
        store_mod.urllib_fetch(good)
    assert exc.value.reason == "network_error"

    monkeypatch.setattr(store_mod, "MAX_BODY_BYTES", 8)

    class BigResponse(FakeResponse):
        def read(self, n=-1):
            return b"x" * 9

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", lambda request, timeout=None: BigResponse())
    with pytest.raises(store_mod.ElectionsError) as exc:
        store_mod.urllib_fetch(good)
    assert exc.value.reason == "response_too_large"


# ── tools through TestHost ─────────────────────────────────────────────────────


def test_tools_through_testhost(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fake = FakeFetcher([
        ("/civicinfo/v2/elections", ELECTIONS),
        ("/civicinfo/v2/voterinfo", VOTER_INFO),
        ("/civicinfo/v2/representatives", REPS),
    ])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path, google_civic_api_key="SECRET_TOOL_KEY") as host:
        status = host.call_tool("elections_status", {})
        assert status["plugin"] == "elections-desk" and status["key_configured"] is True
        assert "SECRET_TOOL_KEY" not in json.dumps(status)

        listed = host.call_tool("elections_list", {"limit": 2})
        assert listed["count"] == 2 and listed["total"] == 3 and listed["truncated"] is True
        assert "SECRET_TOOL_KEY" not in json.dumps(listed)

        voter = host.call_tool("elections_voter_info", {"address": ADDRESS, "election_id": "2000"})
        assert voter["election"]["id"] == "2000"
        assert voter["counts"]["polling_locations"] == 2 and voter["counts"]["contests"] == 2
        assert "SECRET_TOOL_KEY" not in json.dumps(voter)

        reps = host.call_tool("elections_representatives", {"address": ADDRESS})
        assert reps["count"] == 2 and reps["officials"][0]["phones"] == ["202-555-0100"]
        assert "SECRET_TOOL_KEY" not in json.dumps(reps)

        bad_limit = host.call_tool("elections_list", {"limit": 51})
        assert isinstance(bad_limit, ToolError) and bad_limit.details["reason"] == "invalid_limit"

        blank_address = host.call_tool("elections_voter_info", {"address": "   "})
        assert isinstance(blank_address, ToolError)
        assert blank_address.details["reason"] == "missing_address"

        bad_eid = host.call_tool("elections_voter_info", {"address": ADDRESS, "election_id": "abc"})
        assert isinstance(bad_eid, ToolError)
        assert bad_eid.details["reason"] == "invalid_election_id"

        with pytest.raises(ArgumentError):
            host.call_tool("elections_voter_info", {})
        with pytest.raises(ArgumentError):
            host.call_tool("elections_list", {"limit": "many"})
        with pytest.raises(ArgumentError):
            host.call_tool("elections_list", {"bogus": True})

    with _host(tmp_path) as host:
        missing = host.call_tool("elections_list", {})
        assert isinstance(missing, ToolError) and missing.details["reason"] == "missing_key"
        assert "GOOGLE_CIVIC_API_KEY" in missing.message
        for name in ("elections_voter_info", "elections_representatives"):
            result = host.call_tool(name, {"address": ADDRESS})
            assert isinstance(result, ToolError)
            assert result.details["reason"] == "missing_key"


def test_tool_internal_error_is_returned_not_raised(tmp_path, monkeypatch):
    store_mod = submodule("store")

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom SECRET_TOKEN")

    monkeypatch.setattr(store_mod.ElectionsStore, "list_elections", boom)
    with _host(tmp_path, google_civic_api_key="SECRET_TOKEN") as host:
        result = host.call_tool("elections_list", {})
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "internal"
        assert "elections_list failed (RuntimeError)" in result.message
        assert "SECRET_TOKEN" not in result.message


# ── CLI ────────────────────────────────────────────────────────────────────────


def test_cli_commands(tmp_path, monkeypatch):
    store_mod = submodule("store")
    fake = FakeFetcher([
        ("/civicinfo/v2/elections", ELECTIONS),
        ("/civicinfo/v2/voterinfo", VOTER_INFO),
        ("/civicinfo/v2/representatives", REPS),
    ])
    monkeypatch.setattr(store_mod, "urllib_fetch", fake)
    with _host(tmp_path, google_civic_api_key="SECRET_CLI_KEY") as host:
        root = host.run_command("elections", [])
        assert root.status == 0 and "Usage: eva elections status" in root.text

        status_json = host.run_command("elections status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "elections-desk" and payload["key_configured"] is True
        assert "SECRET_CLI_KEY" not in status_json.text

        status_text = host.run_command("elections status", [])
        assert status_text.status == 0 and "key configured (setting)" in status_text.text

        list_json = host.run_command("elections list", ["--limit", "2", "--json"])
        assert list_json.status == 0
        list_payload = json.loads(list_json.text)
        assert list_payload["count"] == 2 and list_payload["truncated"] is True
        assert "SECRET_CLI_KEY" not in list_json.text

        list_text = host.run_command("elections list", ["--limit", "2"])
        assert list_text.status == 0 and "VIP Test Election" in list_text.text

        voter_json = host.run_command(
            "elections voter-info",
            ["--address", ADDRESS, "--election-id", "2000", "--json"],
        )
        assert voter_json.status == 0
        voter_payload = json.loads(voter_json.text)
        assert voter_payload["election"]["id"] == "2000"
        assert voter_payload["mail_only"] is False
        assert "SECRET_CLI_KEY" not in voter_json.text

        voter_text = host.run_command(
            "elections voter-info", ["--address", ADDRESS, "--election-id", "2000"]
        )
        assert voter_text.status == 0
        assert "Polling locations: 2" in voter_text.text
        assert "Early vote sites: 1" in voter_text.text
        assert "Contests: 2" in voter_text.text
        assert "Mayor" in voter_text.text
        assert "D.C. Board of Elections" not in voter_text.text  # not printed in text view

        reps_json = host.run_command("elections representatives", ["--address", ADDRESS, "--json"])
        assert reps_json.status == 0
        reps_payload = json.loads(reps_json.text)
        assert reps_payload["count"] == 2 and reps_payload["officials"][0]["name"] == "Alex Example"
        assert "SECRET_CLI_KEY" not in reps_json.text

        reps_text = host.run_command("elections representatives", ["--address", ADDRESS])
        assert reps_text.status == 0
        assert "Alex Example" in reps_text.text and "202-555-0100" in reps_text.text
        assert "turned down" in reps_text.text

        bad_limit = host.run_command("elections list", ["--limit", "51"])
        assert bad_limit.status == 1 and bad_limit.text.startswith("✗")
        bad_eid = host.run_command(
            "elections voter-info", ["--address", ADDRESS, "--election-id", "abc"]
        )
        assert bad_eid.status == 1 and bad_eid.text.startswith("✗")
        blank = host.run_command("elections voter-info", ["--address", "   "])
        assert blank.status == 1 and blank.text.startswith("✗")

    with _host(tmp_path) as host:
        no_key = host.run_command("elections list", [])
        assert no_key.status == 1 and no_key.text.startswith("✗")
        assert "GOOGLE_CIVIC_API_KEY" in no_key.text
