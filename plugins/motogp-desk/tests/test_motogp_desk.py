"""MotoGP Desk tests: manifest, normalization, tools, fetch_json and TestHost (offline)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from motogp_desk_test_support import ROOT, load_package, submodule

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)

SEASON_2027 = "961b11ab-74b6-4eef-948f-e58568631d14"
SEASON_2026 = "e88b4e43-2209-47aa-8e83-0e0b1cedde6e"
SEASON_2025 = "ae6c6f0d-c652-44f8-94aa-420fc5b3dab4"
MOTOGP_UUID = "e8c110ad-64aa-4e8e-8a86-f2f152f6a942"
MOTO2_UUID = "549640b8-fd9c-4245-acfd-60e4bc38b25c"
MOTO3_UUID = "954f7e65-2ef2-4423-b949-4961cc603e45"

THAI_2026 = "f3fd8ba7-2966-46bd-8687-b92047f5e733"
VALENCIA_GP_2026 = "723031d1-27bd-4467-b59c-4cb8f7e081ab"
VALENCIA_TEST_2026 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
BARCELONA_TEST_2026 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
VALENCIA_TEST_2027 = "07de47da-64d3-4db8-b89e-ef945c0dae4d"
SEPANG_TEST_2027 = "89f05940-52b9-49b8-827d-30f1bb2d4fc9"

FP1 = "09b8ea49-a870-470e-91a1-3fc0a82f7c6a"
PR = "c1952164-7ff7-4e18-9406-0f7933ec891b"
FP2 = "26b3bed0-b810-4bc6-acd3-d326d86b299e"
Q1 = "b74018f0-bb19-449d-81ae-f0125505029f"
Q2 = "a78879a7-e82e-4feb-89ba-1c2291e0ce9d"
SPR = "d3e62405-3f19-40db-99f7-a8c943032512"
WUP = "5696b2ee-41fc-4382-9c00-f8b19bdbd1f4"
RAC = "656efa33-5c39-4d93-b8ef-8b669fdbec05"

VALENCIA_RAC = "11111111-1111-4111-8111-111111111111"
VALENCIA_TEST_FP = "100c8faf-1557-457d-bb50-1842ccc26cdd"


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


SEASONS = [
    {"id": SEASON_2027, "name": None, "year": 2027, "current": True},
    {"id": SEASON_2026, "name": None, "year": 2026, "current": False},
    {"id": SEASON_2025, "name": None, "year": 2025, "current": False},
]


def _event(
    event_uuid,
    name,
    short_name,
    date_start,
    date_end,
    *,
    test=False,
    status="FINISHED",
    sponsored_name=None,
    circuit="Circuit",
    place="Place",
    country="Country",
    iso="XX",
):
    return {
        "country": {"iso": iso, "name": country, "region_iso": ""},
        "circuit": {
            "id": "circuit-" + short_name,
            "name": circuit,
            "legacy_id": 1,
            "place": place,
            "nation": iso,
            "events_id": None,
        },
        "test": test,
        "sponsored_name": sponsored_name or name,
        "date_start": date_start,
        "date_end": date_end,
        "name": name,
        "short_name": short_name,
        "id": event_uuid,
        "status": status,
    }


EVENTS_2027 = [
    _event(
        VALENCIA_TEST_2027,
        "VALENCIA TEST",
        "VC1",
        "2026-12-01",
        "2026-12-01",
        test=True,
        circuit="Circuit Ricardo Tormo",
        place="Cheste",
        country="Spain",
        iso="ES",
    ),
    _event(
        SEPANG_TEST_2027,
        "SEPANG TEST",
        "MY3",
        "2027-01-31",
        "2027-02-01",
        test=True,
        status="NOT-STARTED",
        circuit="Petronas Sepang International Circuit",
        place="Sepang",
        country="Malaysia",
        iso="MY",
    ),
]

EVENTS_2026 = [
    _event(
        VALENCIA_GP_2026,
        "GRAND PRIX OF VALENCIA",
        "VAL",
        "2026-11-27",
        "2026-11-29",
        sponsored_name="MOTUL GRAND PRIX OF VALENCIA",
        circuit="Circuit Ricardo Tormo",
        place="Cheste",
        country="Spain",
        iso="ES",
    ),
    _event(
        THAI_2026,
        "GRAND PRIX OF THAILAND",
        "THA",
        "2026-02-27",
        "2026-03-01",
        sponsored_name="PT Grand Prix of Thailand",
        circuit="Chang International Circuit",
        place="Buriram",
        country="Thailand",
        iso="TH",
    ),
    _event(
        BARCELONA_TEST_2026,
        "BARCELONA TEST",
        "CT1",
        "2026-05-18",
        "2026-05-18",
        test=True,
        circuit="Circuit de Barcelona-Catalunya",
        place="Montmelo",
        country="Spain",
        iso="ES",
    ),
    _event(
        VALENCIA_TEST_2026,
        "VALENCIA TEST",
        "VC1",
        "2026-12-01",
        "2026-12-01",
        test=True,
        circuit="Circuit Ricardo Tormo",
        place="Cheste",
        country="Spain",
        iso="ES",
    ),
]


def _session(session_uuid, type_code, number, date, status="FINISHED"):
    return {
        "date": date,
        "number": number,
        "condition": {"track": "Dry", "air": "35º", "humidity": "42%"},
        "circuit": "Chang International Circuit",
        "session_files": {},
        "id": session_uuid,
        "type": type_code,
        "category": {"id": MOTOGP_UUID, "legacy_id": 3, "name": "MotoGP™"},
        "event": {"id": THAI_2026, "name": "GRAND PRIX OF THAILAND", "season": "2026"},
        "status": status,
    }


SESSIONS_THAI_MOTOGP = [
    _session(FP1, "FP", 1, "2026-02-27T10:45:00+00:00"),
    _session(PR, "PR", None, "2026-02-27T15:00:00+00:00"),
    _session(FP2, "FP", 2, "2026-02-28T10:10:00+00:00"),
    _session(Q1, "Q", 1, "2026-02-28T10:50:00+00:00"),
    _session(Q2, "Q", 2, "2026-02-28T11:15:00+00:00"),
    _session(SPR, "SPR", None, "2026-02-28T15:00:00+00:00"),
    _session(WUP, "WUP", None, "2026-03-01T10:40:00+00:00"),
    _session(RAC, "RAC", None, "2026-03-01T15:00:00+00:00"),
]

SESSIONS_VALENCIA_MOTOGP = [
    _session(VALENCIA_RAC, "RAC", None, "2026-11-29T14:00:00+00:00"),
]

SESSIONS_2027_TEST_MOTOGP = [
    _session(VALENCIA_TEST_FP, "FP", None, "2026-12-01T10:00:00+00:00"),
]

RIDER_BEZZECCHI = {
    "id": "ab06dbae-7d6e-47c3-b63f-b7ac6b7d3bcd",
    "full_name": "Marco Bezzecchi",
    "country": {"iso": "IT", "name": "Italy", "region_iso": ""},
    "legacy_id": 8688,
    "riders_id": "e622ec5b-5ccf-457c-a67f-ec028f0ddf6e",
    "number": 72,
    "riders_api_uuid": "e622ec5b-5ccf-457c-a67f-ec028f0ddf6e",
}

RIDER_MARTIN = {
    "id": "5cbd7eb6-ccfc-4b9f-aad1-ede25d394f7b",
    "full_name": "Jorge Martin",
    "country": {"iso": "ES", "name": "Spain", "region_iso": ""},
    "legacy_id": 9000,
    "number": 89,
}

RIDER_ACOSTA = {
    "id": "a6108385-dd4c-490d-b02e-542ed0275f79",
    "full_name": "Pedro Acosta",
    "country": {"iso": "ES", "name": "Spain", "region_iso": ""},
    "legacy_id": 8658,
    "number": 37,
}

TEAM_APRILIA = {
    "id": "6967d790-8342-4649-a687-7cf5b0d038dd",
    "name": "Aprilia Racing",
    "legacy_id": 20,
    "season": {"id": SEASON_2026, "year": 2026, "current": False, "active": True},
}

CONSTRUCTOR_APRILIA = {
    "id": "10d5e2bc-4b0b-4875-b936-3962fbb1b877",
    "name": "Aprilia",
    "legacy_id": 7,
}

CONSTRUCTOR_KTM = {
    "id": "be77c017-cc37-41eb-aa09-2977f1789b0f",
    "name": "KTM",
    "legacy_id": 298,
}

CLASSIFICATION_RAC = {
    "classification": [
        {
            "id": "eab4f5c1-0ad9-446e-b6c4-f7a23e592aa8",
            "position": 1,
            "rider": RIDER_BEZZECCHI,
            "team": TEAM_APRILIA,
            "constructor": CONSTRUCTOR_APRILIA,
            "average_speed": 179.3,
            "gap": {"first": "0.000", "lap": "0"},
            "total_laps": 26,
            "time": "39:36.270",
            "points": 25,
            "status": "INSTND",
        },
        {
            "id": "d58aded8-f23d-4bee-b03f-533465f0c273",
            "position": 2,
            "rider": RIDER_MARTIN,
            "team": TEAM_APRILIA,
            "constructor": CONSTRUCTOR_APRILIA,
            "average_speed": 178.9,
            "gap": {"first": "+0.673", "lap": "0"},
            "total_laps": 26,
            "points": 20,
            "status": "INSTND",
        },
    ],
    "records": [],
    "file": "https://resources.motogp.com/files/results/2026/THA/MotoGP/RAC/Classification.pdf",
    "files": None,
}

CLASSIFICATION_SPR = {
    "classification": [
        {
            "id": "152176f1-8087-4520-8448-f1f063abf38a",
            "position": 1,
            "rider": RIDER_ACOSTA,
            "team": {"id": "team-ktm", "name": "Red Bull KTM Factory Racing"},
            "constructor": CONSTRUCTOR_KTM,
            "average_speed": 180.7,
            "gap": {"first": "0.000", "lap": "0"},
            "total_laps": 13,
            "time": "19:39.155",
            "points": 12,
            "status": "INSTND",
        }
    ],
    "records": [],
    "file": "https://resources.motogp.com/files/results/2026/THA/MotoGP/SPR/Classification.pdf",
    "files": None,
}

CLASSIFICATION_Q2 = {
    "classification": [
        {
            "id": "95091329-1148-4217-92c5-247267858a12",
            "position": 1,
            "rider": RIDER_BEZZECCHI,
            "team": TEAM_APRILIA,
            "constructor": CONSTRUCTOR_APRILIA,
            "best_lap": {"number": 3, "time": "01:28.652"},
            "total_laps": 6,
            "top_speed": 345,
            "gap": {"first": "0.000", "prev": "0.000"},
            "status": "INSTND",
        }
    ],
    "records": [],
    "file": "https://resources.motogp.com/files/results/2026/THA/MotoGP/Q2/Classification.pdf",
    "files": None,
}

CLASSIFICATION_TEST_FP = {
    "classification": [
        {
            "id": "aa6c1222-e912-4104-93ed-c3b87355f5f1",
            "position": 1,
            "rider": {
                "id": "2614e0f6-7e02-4076-a746-50f43fe3143c",
                "full_name": "Fermin Aldeguer",
                "country": {"iso": "ES", "name": "Spain", "region_iso": ""},
                "legacy_id": 9867,
                "number": 54,
            },
            "team": {
                "id": None,
                "name": "Pertamina Enduro VR46 Racing Team",
                "legacy_id": None,
                "season": {"id": SEASON_2027, "year": 2027, "current": True},
            },
            "constructor": {
                "id": "b9d93efb-3cd0-4681-9de4-c412a866d568",
                "name": "Ducati",
                "legacy_id": 110,
            },
            "fastest_lap": "01:29.834",
            "gap": {"first": "0.000", "prev": "0.000"},
            "laps": 27,
            "total_laps": 28,
        }
    ],
    "records": [],
    "file": "https://resources.motogp.com/files/results/2027/VC1/MotoGP/FP1/Classification.pdf",
    "files": None,
}

STANDINGS_2026 = {
    "classification": {
        "rider": [
            {
                "id": "stand-1",
                "position": 1,
                "rider": {
                    "id": "f55b433d-38b8-4d1d-bb3a-a709c82a0260",
                    "full_name": "Marc Marquez",
                    "country": {"iso": "ES", "name": "Spain", "region_iso": ""},
                    "number": 93,
                },
                "constructor": {"id": "duc-id", "name": "Ducati", "legacy_id": 110},
                "team_name": "Ducati Lenovo Team",
                "session": "RAC",
                "points": 459,
                "race_wins": 7,
                "podiums": 9,
                "sprint_wins": 10,
            },
            {
                "id": "stand-2",
                "position": 2,
                "rider": RIDER_BEZZECCHI,
                "constructor": CONSTRUCTOR_APRILIA,
                "team_name": "Aprilia Racing",
                "session": "RAC",
                "points": 419,
                "race_wins": 7,
                "podiums": 13,
                "sprint_wins": 2,
            },
        ]
    },
    "files": [],
    "official": True,
}

STANDINGS_2026_MOTO2 = {
    "classification": {
        "rider": [
            {
                "id": "stand-m2-1",
                "position": 1,
                "rider": {
                    "id": "rider-m2-1",
                    "full_name": "Manuel Gonzalez",
                    "country": {"iso": "ES", "name": "Spain", "region_iso": ""},
                    "number": 18,
                },
                "constructor": {"id": "kalex-id", "name": "Kalex", "legacy_id": 447},
                "team_name": "SuperFile Trackhouse MotoGP™ Team",
                "points": 302.5,
                "race_wins": 5,
                "podiums": 8,
                "sprint_wins": 0,
            }
        ]
    },
    "files": [],
    "official": True,
}

RIDERS_DIRECTORY = [
    {
        "country": {
            "iso": "FR",
            "name": "France",
            "flag": "https://photos.motogp.com/countries/flags/iso2/FR.svg",
        },
        "birth_city": "Cannes",
        "birth_date": "1990-07-16",
        "start_year": 2017,
        "years_old": 36,
        "published": True,
        "birth_country": "France",
        "retired_year": None,
        "current_career_step": {
            "id": "step-zarco",
            "season": 2027,
            "number": 5,
            "sponsored_team": "God55 Castrol Honda LCR",
            "team": {
                "id": "team-lcr",
                "name": "God55 Castrol Honda LCR",
                "legacy_id": 12,
                "type": "Official",
                "constructor": {"id": "honda-id", "name": "Honda", "legacy_id": 3},
                "category": {"id": MOTOGP_UUID, "name": "MotoGP", "legacy_id": 3},
            },
            "category": {"id": MOTOGP_UUID, "name": "MotoGP", "legacy_id": 3},
            "in_grid": True,
            "short_nickname": "JZA05",
            "current": True,
        },
        "surname": "Zarco",
        "name": "Johann",
        "nickname": None,
        "legacy_id": 100,
        "retired": False,
        "id": "rider-zarco",
    },
    {
        "country": {
            "iso": "TR",
            "name": "Turkey",
            "flag": "https://photos.motogp.com/countries/flags/iso2/TR.svg",
        },
        "birth_city": "Alanya",
        "birth_date": "1996-10-16",
        "start_year": 2026,
        "years_old": 30,
        "published": True,
        "birth_country": "Turkey",
        "retired_year": None,
        "current_career_step": {
            "id": "step-toprak",
            "season": 2027,
            "number": 7,
            "sponsored_team": "Prima Pramac Yamaha MotoGP",
            "team": {
                "id": "team-pramac",
                "name": "Prima Pramac Yamaha MotoGP",
                "legacy_id": 13,
                "type": "Official",
                "constructor": {"id": "yamaha-id", "name": "Yamaha", "legacy_id": 4},
                "category": {"id": MOTOGP_UUID, "name": "MotoGP", "legacy_id": 3},
            },
            "category": {"id": MOTOGP_UUID, "name": "MotoGP", "legacy_id": 3},
            "in_grid": True,
            "current": True,
        },
        "surname": "Razgatlioglu",
        "name": "Toprak",
        "nickname": None,
        "legacy_id": 101,
        "retired": False,
        "id": "rider-toprak",
    },
    {
        "country": {
            "iso": "ES",
            "name": "Spain",
            "flag": "https://photos.motogp.com/countries/flags/iso2/ES.svg",
        },
        "birth_city": "Burriana",
        "birth_date": "2003-03-22",
        "start_year": 2019,
        "years_old": 23,
        "published": True,
        "birth_country": "Spain",
        "retired_year": None,
        "current_career_step": {
            "id": "step-garcia",
            "season": 2027,
            "number": 3,
            "sponsored_team": "ITALJET Gresini Moto2",
            "team": {
                "id": "team-gresini-m2",
                "name": "ITALJET Gresini Moto2",
                "legacy_id": 208,
                "type": "Official",
                "constructor": {"id": "kalex-id", "name": "Kalex", "legacy_id": 447},
                "category": {"id": MOTO2_UUID, "name": "Moto2", "legacy_id": 2},
            },
            "category": {"id": MOTO2_UUID, "name": "Moto2", "legacy_id": 2},
            "in_grid": False,
            "short_nickname": "SG03",
            "current": True,
        },
        "surname": "Garcia",
        "name": "Sergio",
        "nickname": None,
        "legacy_id": 9958,
        "retired": False,
        "id": "rider-garcia",
    },
]


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, timeout=20):
        self.calls.append({"url": url, "timeout": timeout})
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {url}")


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_tools_and_cli_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(
        [
            "motogp_status",
            "motogp_schedule",
            "motogp_results",
            "motogp_standings",
            "motogp_riders",
        ]
    )
    assert len(names) <= 5
    for tool in module.plugin.tools:
        assert tool.toolset == "motogp"
        assert tool.summary and "\n" not in tool.summary
        assert tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: motogp-desk" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert (
        "homepage: https://github.com/AkitaLabsInc/eva-market/tree/main/plugins/motogp-desk"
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
    cli_names = {
        ext.name for ext in module.plugin.extensions if type(ext).__name__ == "CliCommand"
    }
    assert {
        "motogp",
        "motogp status",
        "motogp schedule",
        "motogp results",
        "motogp standings",
        "motogp riders",
    } <= cli_names


# ── status ────────────────────────────────────────────────────────────────────


def test_status_reports_coverage_without_network(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)

    def no_network(*args, **kwargs):
        raise AssertionError("status must not call the network")

    monkeypatch.setattr(store, "fetch_json", no_network)
    result = store.status(_services(tmp_path))
    assert result["ok"] is True
    assert result["plugin"] == "motogp-desk"
    assert result["keyless"] is True
    assert result["current_season"] == 2027
    assert result["current_date"] == "2027-01-02"
    assert result["timeout_seconds"] == 20
    assert result["sources"]["seasons"].endswith("/motogp/v1/results/seasons")
    assert result["sources"]["world_standings"].startswith(
        "https://api.motogp.pulselive.com/motogp/v2/results/world-standings"
    )
    assert result["classes"]["MotoGP"] == MOTOGP_UUID
    assert result["classes"]["Moto2"] == MOTO2_UUID
    assert result["classes"]["Moto3"] == MOTO3_UUID
    assert "1949-2027" in result["coverage"]["seasons"]
    assert "not bypassed" in result["coverage"]["live_timing"]
    assert "1000 requests per" in result["rate_limits"]["observed_headers"]
    assert result["verified"] == "2027-01-02"
    assert len(result["verified_notes"]) >= 6
    assert any("seasonUuid" in note for note in result["verified_notes"])
    assert any("paid live timing" in caveat for caveat in result["timing_caveats"])


def test_status_timeout_clamped(tmp_path):
    store = submodule("store")
    assert store.status(_services(tmp_path, request_timeout_seconds=999))[
        "timeout_seconds"
    ] == 120
    assert store.status(_services(tmp_path, request_timeout_seconds=1))[
        "timeout_seconds"
    ] == 5
    assert store.status(_services(tmp_path, request_timeout_seconds="oops"))[
        "timeout_seconds"
    ] == 20


# ── schedule ──────────────────────────────────────────────────────────────────


def test_schedule_2027_tests_only_carries_note(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2027, EVENTS_2027),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    result = store.schedule(_services(tmp_path))
    assert result["ok"] is True
    assert result["season"] == 2027
    assert result["season_uuid"] == SEASON_2027
    assert result["count"] == 2
    assert result["grand_prix_count"] == 0
    assert result["test_count"] == 2
    assert [event["name"] for event in result["events"]] == [
        "VALENCIA TEST",
        "SEPANG TEST",
    ]
    assert all(event["test"] for event in result["events"])
    assert "only 2 test event(s)" in result["note"]
    assert result["events"][0]["circuit"] == "Circuit Ricardo Tormo"
    assert result["events"][0]["location"] == "Cheste"
    assert result["events"][0]["country"] == "Spain"
    assert result["events"][0]["country_iso"] == "ES"
    assert result["events"][1]["status"] == "NOT-STARTED"
    assert _query(fake.calls[1]["url"]) == {"seasonUuid": [SEASON_2027]}


def test_schedule_2026_normalizes_and_sorts(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2026, EVENTS_2026),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.schedule(_services(tmp_path), season=2026)
    assert result["count"] == 4
    assert result["grand_prix_count"] == 2
    assert result["test_count"] == 2
    assert [event["name"] for event in result["events"]] == [
        "GRAND PRIX OF THAILAND",
        "BARCELONA TEST",
        "GRAND PRIX OF VALENCIA",
        "VALENCIA TEST",
    ]
    first = result["events"][0]
    assert first == {
        "event_uuid": THAI_2026,
        "name": "GRAND PRIX OF THAILAND",
        "short_name": "THA",
        "sponsored_name": "PT Grand Prix of Thailand",
        "circuit": "Chang International Circuit",
        "location": "Buriram",
        "country": "Thailand",
        "country_iso": "TH",
        "date_start": "2026-02-27",
        "date_end": "2026-03-01",
        "status": "FINISHED",
        "test": False,
    }
    assert "note" not in result


def test_schedule_empty_and_season_errors(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2025, []),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.schedule(_services(tmp_path), season=2025)
    assert result["count"] == 0
    assert "No events are listed for 2025" in result["note"]

    with pytest.raises(store.MotoGpError) as info:
        store.schedule(_services(tmp_path), season=2028)
    assert info.value.reason == "not_found"
    assert info.value.status == 404
    assert "2028" in str(info.value)

    for bad in (1948, 2101, 0, True, 2027.5, "soon"):
        with pytest.raises(store.MotoGpError) as info:
            store.schedule(_services(tmp_path), season=bad)
        assert info.value.reason == "invalid_season", bad


# ── results ───────────────────────────────────────────────────────────────────


def _thai_routes():
    return [
        ("/motogp/v1/results/seasons", SEASONS),
        ("/motogp/v1/results/events?seasonUuid=" + SEASON_2026, EVENTS_2026),
        (
            "/motogp/v1/results/sessions?eventUuid="
            + THAI_2026
            + "&categoryUuid="
            + MOTOGP_UUID,
            SESSIONS_THAI_MOTOGP,
        ),
        ("/session/" + RAC + "/classification", CLASSIFICATION_RAC),
        ("/session/" + SPR + "/classification", CLASSIFICATION_SPR),
        ("/session/" + Q2 + "/classification", CLASSIFICATION_Q2),
        ("/session/" + Q1 + "/classification", CLASSIFICATION_Q2),
        ("/session/" + FP2 + "/classification", CLASSIFICATION_TEST_FP),
        ("/session/" + PR + "/classification", CLASSIFICATION_TEST_FP),
        ("/session/" + WUP + "/classification", CLASSIFICATION_TEST_FP),
    ]


def test_results_default_event_picks_latest_finished_gp(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2026, EVENTS_2026),
            (
                "/motogp/v1/results/sessions?eventUuid="
                + VALENCIA_GP_2026
                + "&categoryUuid="
                + MOTOGP_UUID,
                SESSIONS_VALENCIA_MOTOGP,
            ),
            ("/session/" + VALENCIA_RAC + "/classification", CLASSIFICATION_RAC),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.results(_services(tmp_path), season=2026)
    assert result["ok"] is True
    assert result["service"] == "results"
    assert result["season"] == 2026
    assert result["class"] == "MotoGP"
    assert result["event_uuid"] == VALENCIA_GP_2026
    assert result["event"]["name"] == "GRAND PRIX OF VALENCIA"
    assert result["session_type"] == "RAC"
    assert result["session_label"] == "Race"
    assert result["session_uuid"] == VALENCIA_RAC
    assert result["count"] == 2
    first, second = result["classification"]
    assert first["position"] == 1
    assert first["rider"] == "Marco Bezzecchi"
    assert first["number"] == 72
    assert first["nationality"] == "Italy"
    assert first["country_iso"] == "IT"
    assert first["team"] == "Aprilia Racing"
    assert first["manufacturer"] == "Aprilia"
    assert first["time"] == "39:36.270"
    assert first["gap"] == "0.000"
    assert first["gap_prev"] is None
    assert first["laps"] == 26
    assert first["points"] == 25
    assert first["status"] == "INSTND"
    assert first["average_speed"] == 179.3
    assert second["time"] is None
    assert second["gap"] == "+0.673"
    assert second["points"] == 20
    assert result["file"].endswith("/RAC/Classification.pdf")
    classification_call = fake.calls[-1]["url"]
    assert _query(classification_call) == {"test": ["false"]}
    assert "/motogp/v1/results/session/" + VALENCIA_RAC in classification_call


def test_results_event_matching_variants(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    def run(query):
        fake = FakeFetcher(_thai_routes())
        monkeypatch.setattr(store, "fetch_json", fake)
        return store.results(services, event=query, season=2026, session="race")

    assert run("thailand")["event_uuid"] == THAI_2026
    assert run("GRAND PRIX OF THAILAND")["event_uuid"] == THAI_2026
    assert run("tha")["event_uuid"] == THAI_2026
    assert run("Buriram")["event_uuid"] == THAI_2026
    assert run("Chang International Circuit")["event_uuid"] == THAI_2026
    assert run(THAI_2026)["event_uuid"] == THAI_2026
    assert run(THAI_2026.upper())["event_uuid"] == THAI_2026

    fake = FakeFetcher(_thai_routes())
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.MotoGpError) as info:
        store.results(services, event="valencia", season=2026)
    assert info.value.reason == "ambiguous_event"
    assert "GRAND PRIX OF VALENCIA" in str(info.value)
    assert "VALENCIA TEST" in str(info.value)

    with pytest.raises(store.MotoGpError) as info:
        store.results(services, event="nonexistent", season=2026)
    assert info.value.reason == "not_found"

    with pytest.raises(store.MotoGpError) as info:
        store.results(
            services,
            event="99999999-9999-4999-8999-999999999999",
            season=2026,
        )
    assert info.value.reason == "not_found"

    with pytest.raises(store.MotoGpError) as info:
        store.results(services, event=123, season=2026)
    assert info.value.reason == "invalid_event"


def test_results_event_matching_prefers_name_tier_over_places(tmp_path, monkeypatch):
    store = submodule("store")
    buriram_test = _event(
        "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        "BURIRAM TEST",
        "BT1",
        "2026-02-20",
        "2026-02-20",
        test=True,
        circuit="Chang International Circuit",
        place="Buriram",
        country="Thailand",
        iso="TH",
    )
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            (
                "/motogp/v1/results/events?seasonUuid=" + SEASON_2026,
                EVENTS_2026 + [buriram_test],
            ),
            (
                "/motogp/v1/results/sessions?eventUuid="
                + THAI_2026
                + "&categoryUuid="
                + MOTOGP_UUID,
                SESSIONS_THAI_MOTOGP,
            ),
            (
                "/motogp/v1/results/sessions?eventUuid=cccccccc-cccc-4ccc-8ccc-cccccccccccc&categoryUuid="
                + MOTOGP_UUID,
                SESSIONS_THAI_MOTOGP,
            ),
            ("/session/" + RAC + "/classification", CLASSIFICATION_RAC),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    # Country/location matches ("Thailand") must not make the GP ambiguous with
    # the earlier Buriram test event.
    result = store.results(services, event="thailand", season=2026)
    assert result["event_uuid"] == THAI_2026
    assert result["event"]["name"] == "GRAND PRIX OF THAILAND"

    # A name match (BURIRAM TEST) outranks the GP's location "Buriram".
    result = store.results(services, event="buriram", season=2026)
    assert result["event"]["name"] == "BURIRAM TEST"
    assert result["session_uuid"] == RAC


def test_results_session_selection(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    def run(session):
        fake = FakeFetcher(_thai_routes())
        monkeypatch.setattr(store, "fetch_json", fake)
        result = store.results(
            services, event="thailand", season=2026, session=session
        )
        return result, fake.calls[-1]["url"]

    race, _ = run("race")
    assert race["session_uuid"] == RAC
    sprint, spr_url = run("sprint")
    assert sprint["session_type"] == "SPR"
    assert sprint["session_label"] == "Sprint"
    assert sprint["classification"][0]["rider"] == "Pedro Acosta"
    assert sprint["classification"][0]["points"] == 12
    assert "/session/" + SPR + "/classification" in spr_url
    quali, q_url = run("qualifying")
    assert quali["session_uuid"] == Q2  # last Q session wins over Q1
    assert quali["session_label"] == "Qualifying 2"
    assert quali["classification"][0]["best_lap"] == "01:28.652"
    assert quali["classification"][0]["time"] == "01:28.652"
    assert quali["classification"][0]["points"] is None
    assert quali["classification"][0]["top_speed"] == 345.0
    assert "/session/" + Q2 + "/classification" in q_url
    practice, p_url = run("practice")
    assert practice["session_uuid"] == FP2
    assert practice["session_label"] == "Practice 2"
    assert practice["classification"][0]["time"] == "01:29.834"
    assert practice["classification"][0]["best_lap"] == "01:29.834"
    assert practice["classification"][0]["laps"] == 28
    explicit, e_url = run(Q1)
    assert explicit["session_uuid"] == Q1
    assert "/session/" + Q1 + "/classification" in e_url
    warmup, w_url = run("warmup")
    assert warmup["session_uuid"] == WUP
    assert warmup["session_label"] == "Warm-up"
    assert "/session/" + WUP + "/classification" in w_url

    fake = FakeFetcher(_thai_routes())
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.MotoGpError) as info:
        store.results(services, event="thailand", season=2026, session="nonsense")
    assert info.value.reason == "invalid_session"


def test_results_missing_session_and_test_event(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    # Moto3 session list has no sprint: request a class route with only FP/RAC.
    moto3_sessions = [
        _session(FP1, "FP", 1, "2026-02-27T10:45:00+00:00"),
        _session(RAC, "RAC", None, "2026-03-01T15:00:00+00:00"),
    ]
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2026, EVENTS_2026),
            (
                "/motogp/v1/results/sessions?eventUuid="
                + THAI_2026
                + "&categoryUuid="
                + MOTO3_UUID,
                moto3_sessions,
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.MotoGpError) as info:
        store.results(
            services, event="thailand", season=2026, cls="Moto3", session="sprint"
        )
    assert info.value.reason == "not_found"
    assert "No sprint session" in str(info.value)
    assert "FP1, RAC" in str(info.value)

    # 2027 default event: tests only, no Grand Prix yet.
    fake27 = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2027, EVENTS_2027),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake27)
    with pytest.raises(store.MotoGpError) as info:
        store.results(services, season=2027)
    assert info.value.reason == "not_found"
    assert "only pre-season tests" in str(info.value)

    # Explicit 2027 test event uses classification?test=true.
    fake_test = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2027, EVENTS_2027),
            (
                "/motogp/v1/results/sessions?eventUuid="
                + VALENCIA_TEST_2027
                + "&categoryUuid="
                + MOTOGP_UUID,
                SESSIONS_2027_TEST_MOTOGP,
            ),
            ("/session/" + VALENCIA_TEST_FP + "/classification", CLASSIFICATION_TEST_FP),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake_test)
    result = store.results(
        services, event="valencia test", season=2027, session="practice"
    )
    assert result["event"]["test"] is True
    assert result["session_uuid"] == VALENCIA_TEST_FP
    assert result["session_label"] == "Practice"
    assert result["classification"][0]["rider"] == "Fermin Aldeguer"
    assert result["classification"][0]["time"] == "01:29.834"
    assert result["classification"][0]["team"] == "Pertamina Enduro VR46 Racing Team"
    assert _query(fake_test.calls[-1]["url"]) == {"test": ["true"]}


def test_results_class_validation_and_classification_404(tmp_path, monkeypatch):
    store = submodule("store")
    services = _services(tmp_path)

    fake = FakeFetcher(_thai_routes())
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.results(
        services, event="thailand", season=2026, cls="MotoGP™"
    )
    assert result["class"] == "MotoGP"
    assert result["category_uuid"] == MOTOGP_UUID

    with pytest.raises(store.MotoGpError) as info:
        store.results(services, event="thailand", season=2026, cls="MotoE")
    assert info.value.reason == "invalid_class"

    missing = store.MotoGpError(
        "MotoGP API request failed (HTTP 404): not found", reason="not_found", status=404
    )
    fake404 = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2026, EVENTS_2026),
            (
                "/motogp/v1/results/sessions?eventUuid="
                + VALENCIA_GP_2026
                + "&categoryUuid="
                + MOTOGP_UUID,
                SESSIONS_VALENCIA_MOTOGP,
            ),
            ("/session/" + VALENCIA_RAC + "/classification", missing),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake404)
    result = store.results(services, season=2026)
    assert result["count"] == 0
    assert result["classification"] == []
    assert "No classification has been published" in result["note"]
    assert result["classification_note"] == result["note"]

    fake_empty_sessions = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2026, EVENTS_2026),
            (
                "/motogp/v1/results/sessions?eventUuid="
                + VALENCIA_GP_2026
                + "&categoryUuid="
                + MOTOGP_UUID,
                [],
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake_empty_sessions)
    with pytest.raises(store.MotoGpError) as info:
        store.results(services, season=2026)
    assert info.value.reason == "not_found"
    assert "sessions: none" in str(info.value)


# ── standings ─────────────────────────────────────────────────────────────────


def test_standings_uses_v2_with_season_param(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            (
                f"world-standings?season={SEASON_2026}&category={MOTOGP_UUID}&type=rider",
                STANDINGS_2026,
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(_services(tmp_path), season=2026)
    assert result["ok"] is True
    assert result["season"] == 2026
    assert result["season_uuid"] == SEASON_2026
    assert result["class"] == "MotoGP"
    assert result["official"] is True
    assert result["count"] == 2
    first, second = result["standings"]
    assert first == {
        "position": 1,
        "rider": "Marc Marquez",
        "rider_id": "f55b433d-38b8-4d1d-bb3a-a709c82a0260",
        "number": 93,
        "nationality": "Spain",
        "country_iso": "ES",
        "team": "Ducati Lenovo Team",
        "manufacturer": "Ducati",
        "points": 459,
        "wins": 7,
        "podiums": 9,
        "sprint_wins": 10,
    }
    assert second["rider"] == "Marco Bezzecchi"
    assert second["team"] == "Aprilia Racing"
    url = fake.calls[1]["url"]
    params = _query(url)
    assert params == {
        "season": [SEASON_2026],
        "category": [MOTOGP_UUID],
        "type": ["rider"],
    }
    assert "seasonUuid" not in url
    assert url.startswith(
        "https://api.motogp.pulselive.com/motogp/v2/results/world-standings?"
    )


def test_standings_2027_offseason_empty_with_note(tmp_path, monkeypatch):
    store = submodule("store")
    not_found = store.MotoGpError(
        "MotoGP API request failed (HTTP 404): Session with world standing not found.",
        reason="not_found",
        status=404,
    )
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            ("world-standings", not_found),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(_services(tmp_path), season=2027)
    assert result["count"] == 0
    assert result["standings"] == []
    assert result["official"] is None
    assert "session_not_found" in result["note"]
    assert "2027 MotoGP" in result["note"]


def test_standings_class_moto2_float_points_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", SEASONS),
            (
                f"world-standings?season={SEASON_2026}&category={MOTO2_UUID}&type=rider",
                STANDINGS_2026_MOTO2,
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.standings(
        _services(tmp_path), season=2026, cls="moto2"
    )
    assert result["class"] == "Moto2"
    assert result["category_uuid"] == MOTO2_UUID
    assert result["standings"][0]["rider"] == "Manuel Gonzalez"
    assert result["standings"][0]["points"] == 302.5

    with pytest.raises(store.MotoGpError) as info:
        store.standings(_services(tmp_path), season=2026, cls="MotoE")
    assert info.value.reason == "invalid_class"
    with pytest.raises(store.MotoGpError) as info:
        store.standings(_services(tmp_path), season=1800)
    assert info.value.reason == "invalid_season"


# ── riders ────────────────────────────────────────────────────────────────────


def test_riders_directory_filters_current_season_and_class(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher([("/motogp/v1/riders", RIDERS_DIRECTORY)])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.riders(_services(tmp_path))
    assert result["ok"] is True
    assert result["source"] == "riders-directory"
    assert result["season"] == 2027
    assert result["class"] == "MotoGP"
    assert result["count"] == 2
    assert [row["number"] for row in result["riders"]] == [5, 7]
    first = result["riders"][0]
    assert first["name"] == "Johann Zarco"
    assert first["nationality"] == "France"
    assert first["country_iso"] == "FR"
    assert first["team"] == "God55 Castrol Honda LCR"
    assert first["manufacturer"] == "Honda"
    assert first["class"] == "MotoGP"
    assert first["season"] == 2027
    assert first["in_grid"] is True
    assert result["available_classes"] == ["Moto2", "MotoGP"]
    assert result["directory_seasons"] == [2027]
    assert "seasonUuid" not in fake.calls[0]["url"]
    assert fake.calls[0]["url"].endswith("/motogp/v1/riders")
    assert len(fake.calls) == 1

    fake2 = FakeFetcher([("/motogp/v1/riders", RIDERS_DIRECTORY)])
    monkeypatch.setattr(store, "fetch_json", fake2)
    moto2 = store.riders(_services(tmp_path), cls="Moto2")
    assert moto2["source"] == "riders-directory"
    assert moto2["count"] == 1
    assert moto2["riders"][0]["name"] == "Sergio Garcia"
    assert moto2["riders"][0]["manufacturer"] == "Kalex"


def test_riders_historical_falls_back_to_standings(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/motogp/v1/riders", RIDERS_DIRECTORY),
            ("/motogp/v1/results/seasons", SEASONS),
            (
                f"world-standings?season={SEASON_2026}&category={MOTOGP_UUID}&type=rider",
                STANDINGS_2026,
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.riders(_services(tmp_path), season=2026)
    assert result["source"] == "world-standings"
    assert result["season"] == 2026
    assert result["count"] == 2
    first = result["riders"][0]
    assert first["name"] == "Marc Marquez"
    assert first["number"] == 93
    assert first["team"] == "Ducati Lenovo Team"
    assert first["manufacturer"] == "Ducati"
    assert first["position"] == 1
    assert first["points"] == 459
    assert first["season"] == 2026
    assert "current career step" in result["note"]
    assert "derived from that season's world standings" in result["note"]
    assert len(fake.calls) == 3
    assert "seasonUuid" not in fake.calls[0]["url"]


def test_riders_no_rows_anywhere_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    not_found = store.MotoGpError(
        "MotoGP API request failed (HTTP 404): Session with world standing not found.",
        reason="not_found",
        status=404,
    )
    fake = FakeFetcher(
        [
            ("/motogp/v1/riders", RIDERS_DIRECTORY),
            ("/motogp/v1/results/seasons", SEASONS),
            ("world-standings", not_found),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.riders(_services(tmp_path), season=2027, cls="Moto3")
    assert result["count"] == 0
    assert result["riders"] == []
    assert result["source"] == "world-standings"
    assert "No 2027 Moto3 riders are available" in result["note"]
    assert "MotoGP" in result["note"] and "Moto2" in result["note"]

    with pytest.raises(store.MotoGpError) as info:
        store.riders(_services(tmp_path), season=2026, cls="MotoE")
    assert info.value.reason == "invalid_class"
    with pytest.raises(store.MotoGpError) as info:
        store.riders(_services(tmp_path), season=1800)
    assert info.value.reason == "invalid_season"


# ── fetch_json ────────────────────────────────────────────────────────────────


class FakeResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self._raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def read(self, size=None):
        if size is None:
            return self._raw
        return self._raw[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.mark.parametrize(
    "url",
    [
        "http://api.motogp.pulselive.com/motogp/v1/results/seasons",
        "https://evil.example.com/motogp/v1/results/seasons",
        "https://user:pass@api.motogp.pulselive.com/motogp/v1/results/seasons",
        "https://api.motogp.pulselive.com.evil.com/motogp/v1/results/seasons",
        "https://api.motogp.com/motogp/v1/results/seasons",
        "",
        None,
    ],
)
def test_fetch_json_rejects_unsafe_urls(url):
    store = submodule("store")
    with pytest.raises(store.MotoGpError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_url"


def test_fetch_json_sets_user_agent_and_parses(monkeypatch):
    store = submodule("store")
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append((request.full_url, dict(request.header_items()), timeout))
        return FakeResponse([{"year": 2027}])

    monkeypatch.setattr(store.urllib.request, "urlopen", fake_urlopen)
    data = store.fetch_json(
        "https://api.motogp.pulselive.com/motogp/v1/results/seasons", timeout=7
    )
    assert data == [{"year": 2027}]
    url, headers, timeout = seen[0]
    assert url == "https://api.motogp.pulselive.com/motogp/v1/results/seasons"
    assert headers["User-agent"] == "EvaMotoGpDesk/0.1 (contact@example.invalid)"
    assert headers["Accept"] == "application/json"
    assert timeout == 7.0


def test_fetch_json_maps_http_network_size_and_json_errors(monkeypatch):
    store = submodule("store")
    url = "https://api.motogp.pulselive.com/motogp/v1/results/seasons"

    def raising(exc):
        def fake_urlopen(request, timeout=None):
            raise exc
        return fake_urlopen

    cases = [
        (
            urllib.error.HTTPError(
                url, 404, "Not Found", {}, io.BytesIO(b'{"error_type":"session_not_found","message":"Session with world standing not found."}')
            ),
            "not_found",
            404,
            "Session with world standing not found",
        ),
        (
            urllib.error.HTTPError(
                url, 410, "Gone", {}, io.BytesIO(b'{"error":"deprecated","message":"Use /motogp/v2/results/world-standings"}')
            ),
            "deprecated",
            410,
            "Use /motogp/v2/results/world-standings",
        ),
        (
            urllib.error.HTTPError(
                url, 400, "Bad Request", {}, io.BytesIO(b'{"details":"Required request parameter \'categoryUuid\' for method parameter type UUID is not present"}')
            ),
            "http_error",
            400,
            "Required request parameter",
        ),
        (
            urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b"slow down")),
            "rate_limited",
            429,
            "slow down",
        ),
        (
            urllib.error.HTTPError(url, 503, "Unavailable", {}, io.BytesIO(b"")),
            "http_error",
            503,
            "HTTP 503",
        ),
    ]
    for exc, reason, status, fragment in cases:
        monkeypatch.setattr(store.urllib.request, "urlopen", raising(exc))
        with pytest.raises(store.MotoGpError) as info:
            store.fetch_json(url)
        assert info.value.reason == reason
        assert info.value.status == status
        assert fragment in str(info.value)

    monkeypatch.setattr(
        store.urllib.request, "urlopen", raising(urllib.error.URLError("dns failure"))
    )
    with pytest.raises(store.MotoGpError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        store.urllib.request, "urlopen", raising(TimeoutError("timed out"))
    )
    with pytest.raises(store.MotoGpError) as info:
        store.fetch_json(url)
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        store.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * (store.MAX_BODY_BYTES + 1)),
    )
    with pytest.raises(store.MotoGpError) as info:
        store.fetch_json(url)
    assert info.value.reason == "response_too_large"

    monkeypatch.setattr(
        store.urllib.request, "urlopen", lambda request, timeout=None: FakeResponse(b"not json")
    )
    with pytest.raises(store.MotoGpError) as info:
        store.fetch_json(url)
    assert info.value.reason == "invalid_response"


def test_fetch_json_rejects_malformed_payloads(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher(
        [
            ("/motogp/v1/results/seasons", {"not": "a list"}),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    with pytest.raises(store.MotoGpError) as info:
        store.schedule(_services(tmp_path), season=2026)
    assert info.value.reason == "invalid_response"


# ── handlers and TestHost ─────────────────────────────────────────────────────


def test_handlers_return_toolerror_never_raise(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "fetch_json", boom)
    results = [
        tools.handle_schedule(services, tools.ScheduleParams(season=2026)),
        tools.handle_results(services, tools.ResultsParams(season=2026)),
        tools.handle_standings(services, tools.StandingsParams(season=2026)),
        tools.handle_riders(services, tools.RidersParams(season=2027)),
    ]
    for result in results:
        assert isinstance(result, ToolError), result
        assert result.details["reason"] == "internal_error"
        assert "RuntimeError" in result.message

    monkeypatch.setattr(
        store,
        "fetch_json",
        FakeFetcher([("/motogp/v1/results/seasons", SEASONS)]),
    )
    bad_class = tools.handle_standings(
        services, tools.StandingsParams(season=2026, **{"class": "MotoE"})
    )
    assert isinstance(bad_class, ToolError)
    assert bad_class.details["reason"] == "invalid_class"

    monkeypatch.setattr(store, "fetch_json", boom)
    bad = tools.handle_results(
        services, tools.ResultsParams(season=2026, session="nonsense")
    )
    assert isinstance(bad, ToolError)
    assert bad.details["reason"] == "internal_error"  # fetch boom happens first

    status_result = tools.handle_status(
        _services(tmp_path, request_timeout_seconds="oops")
    )
    assert status_result["ok"] is True


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    fake = FakeFetcher(
        [
            ("/motogp/v1/riders", RIDERS_DIRECTORY),
            ("/motogp/v1/results/seasons", SEASONS),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2027, EVENTS_2027),
            ("/motogp/v1/results/events?seasonUuid=" + SEASON_2026, EVENTS_2026),
            (
                "/motogp/v1/results/sessions?eventUuid="
                + THAI_2026
                + "&categoryUuid="
                + MOTOGP_UUID,
                SESSIONS_THAI_MOTOGP,
            ),
            ("/session/" + RAC + "/classification", CLASSIFICATION_RAC),
            (
                f"world-standings?season={SEASON_2026}&category={MOTOGP_UUID}&type=rider",
                STANDINGS_2026,
            ),
            (
                f"world-standings?season={SEASON_2026}&category={MOTO2_UUID}&type=rider",
                STANDINGS_2026_MOTO2,
            ),
            (
                f"world-standings?season={SEASON_2027}&category={MOTOGP_UUID}&type=rider",
                store.MotoGpError(
                    "MotoGP API request failed (HTTP 404): Session with world standing not found.",
                    reason="not_found",
                    status=404,
                ),
            ),
        ]
    )
    monkeypatch.setattr(store, "fetch_json", fake)
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="motogp-desk") as host:
        status = host.call_tool("motogp_status", {})
        assert status["current_season"] == 2027
        sched = host.call_tool("motogp_schedule", {"season": 2026})
        assert sched["grand_prix_count"] == 2
        result = host.call_tool(
            "motogp_results", {"event": "thailand", "season": 2026}
        )
        assert result["classification"][0]["rider"] == "Marco Bezzecchi"
        standings = host.call_tool(
            "motogp_standings", {"season": 2026, "class": "MotoGP"}
        )
        assert standings["count"] == 2
        off = host.call_tool("motogp_standings", {"season": 2027})
        assert off["count"] == 0
        assert "session_not_found" in off["note"]
        riders = host.call_tool("motogp_riders", {"season": 2027})
        assert riders["count"] == 2
        historical = host.call_tool(
            "motogp_riders", {"season": 2026, "class": "moto2"}
        )
        assert historical["source"] == "world-standings"
        assert historical["count"] == 1
        assert historical["riders"][0]["name"] == "Manuel Gonzalez"

        with pytest.raises(ArgumentError):
            host.call_tool("motogp_schedule", {"season": "next"})
        with pytest.raises(ArgumentError):
            host.call_tool("motogp_standings", {"class": 3})
        with pytest.raises(ArgumentError):
            host.call_tool("motogp_riders", {"bogus": True})
