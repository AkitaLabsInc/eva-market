"""Site-config import, validation, hashing-at-rest and policy checks."""

from __future__ import annotations

import copy
import json
import sqlite3

import pytest

from conftest import NOW, assert_tool_error, fixture_path, import_fixture, submodule


def _site_data():
    return json.loads(fixture_path("site.json").read_text(encoding="utf-8"))


def _write(tmp_path, data, name="site.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_import_json_fixture(make_host):
    host = make_host()
    result = import_fixture(host)
    assert result["site"]["name"] == "Maple House"
    assert result["site"]["country"] == "CA"
    assert result["site"]["dial_number"] == "911"
    assert result["counts"] == {
        "zones": 4, "sensors": 6, "devices": 5, "contacts": 3,
        "users": 3, "schedules": 2, "rules": 8, "notifiers": 2,
    }
    assert result["state"]["state"] == "idle"
    assert result["state"]["mode"] == "disarmed"
    assert result["warnings"] == []


def test_import_yaml_fixture(make_host):
    host = make_host()
    result = import_fixture(host, "site.yaml")
    assert result["site"]["name"] == "Cedar Cottage"
    assert result["site"]["country"] == "GB"
    assert result["site"]["dial_number"] == "999"
    assert result["counts"]["sensors"] == 2
    assert result["state"]["state"] == "idle"


def test_import_denied_by_read_policy(make_host):
    from hermes_sdk.testing import FakePolicy
    denied = str(fixture_path("site.json").resolve())
    host = make_host(policy=FakePolicy(denied_reads={denied}))
    result = host.call_tool("home_import", {"path": str(fixture_path("site.json")), "now": NOW})
    err = assert_tool_error(result, "read_denied")
    assert denied in err.message or "denied" in err.message.lower()
    status = host.call_tool("home_status", {"now": NOW})
    assert status["configured"] is False


def test_import_missing_file(make_host, tmp_path):
    host = make_host()
    result = host.call_tool("home_import", {"path": str(tmp_path / "nope.json"), "now": NOW})
    assert_tool_error(result, "file_not_found")


def test_import_malformed_json(make_host, tmp_path):
    host = make_host()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    result = host.call_tool("home_import", {"path": str(bad), "now": NOW})
    assert_tool_error(result, "invalid_config")


def test_import_unsupported_country(make_host, tmp_path):
    data = _site_data()
    data["site"]["country"] = "Atlantis"
    path = _write(tmp_path, data)
    host = make_host()
    result = host.call_tool("home_import", {"path": str(path), "now": NOW})
    assert_tool_error(result, "unsupported_country")


def test_import_unknown_zone_rejected(make_host, tmp_path):
    data = _site_data()
    data["sensors"][0]["zone"] = "garage"
    path = _write(tmp_path, data)
    host = make_host()
    result = host.call_tool("home_import", {"path": str(path), "now": NOW})
    err = assert_tool_error(result, "invalid_config")
    assert "garage" in err.message


def test_import_duplicate_plaintext_code_rejected(make_host, tmp_path):
    data = _site_data()
    data["users"][1]["code"] = "1234"
    path = _write(tmp_path, data)
    host = make_host()
    result = host.call_tool("home_import", {"path": str(path), "now": NOW})
    err = assert_tool_error(result, "invalid_config")
    assert "same code" in err.message.lower()
    # The duplicate code itself must not be echoed in the error.
    assert "1234" not in err.message


def test_codes_are_hashed_and_never_stored_plaintext(make_host):
    host = make_host()
    import_fixture(host)
    db = host.services.data_dir / "home_security.db"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        creds = conn.execute("SELECT * FROM credentials ORDER BY credential_id").fetchall()
        assert len(creds) == 4  # alice primary + duress, dana, gwen
        assert all(len(row["salt"]) == 32 for row in creds)
        assert all(len(row["hash"]) == 64 for row in creds)
        assert all(row["hash"] not in ("1234", "9999", "2468", "1357") for row in creds)
        users_cols = [row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()]
        assert "code" not in users_cols and "pin" not in users_cols
        site_row = conn.execute("SELECT config_json FROM site WHERE id = 1").fetchone()
        config_json = site_row["config_json"]
        for plain in ("1234", "9999", "2468", "1357"):
            assert plain not in config_json
        assert "hash" not in config_json
        events = conn.execute("SELECT summary || ' ' || data_json AS text FROM events").fetchall()
        for row in events:
            for plain in ("1234", "9999", "2468", "1357"):
                assert plain not in row["text"]
    finally:
        conn.close()


def test_declared_entries_are_not_in_config_json(make_host):
    host = make_host()
    import_fixture(host)
    conn = sqlite3.connect(host.services.data_dir / "home_security.db")
    try:
        config_json = conn.execute("SELECT config_json FROM site WHERE id = 1").fetchone()[0]
    finally:
        conn.close()
    assert "EVA_HOMESEC_DEVICE_TOKEN" not in config_json
    assert "EVA_HOMESEC_NOTIFY_TOKEN" not in config_json
    assert "EVA_HOMESEC_VOICE_TOKEN" not in config_json
    assert "device-secret" not in config_json


def test_sensor_entry_delay_inheritance_and_null(make_host, tmp_path):
    from conftest import load_plugin
    config_mod = submodule("config")
    data = _site_data()
    data["sensors"][0]["entry_delay"] = None
    data["sensors"][1]["entry_delay"] = 7
    config = config_mod.normalize_config(data, source_path=str(tmp_path / "x.json"), now=1_800_000_000)
    sensors = {s["id"]: s for s in config["sensors"]}
    assert sensors["front_door"]["entry_delay"] == 3  # zone entry delay
    assert sensors["back_window"]["entry_delay"] == 7
    assert sensors["front_door"]["life_safety"] is False
    assert sensors["smoke_kitchen"]["life_safety"] is True
    assert sensors["smoke_kitchen"]["modes"] == ["away", "home", "night", "vacation"]


def test_device_webhook_requires_http_url(make_host, tmp_path):
    data = _site_data()
    data["devices"][4]["webhook_url"] = "ftp://device.example.test/siren"
    path = _write(tmp_path, data)
    host = make_host()
    result = host.call_tool("home_import", {"path": str(path), "now": NOW})
    assert_tool_error(result, "invalid_config")


def test_import_refuses_during_armed_without_force(make_host, tmp_path):
    host = make_host()
    import_fixture(host)
    host.call_tool("home_arm", {"mode": "away", "now": "2027-01-01T12:01:00Z"})
    host.call_tool("home_evaluate", {"now": "2027-01-01T12:01:06Z"})
    result = host.call_tool("home_import", {"path": str(fixture_path("site.yaml")), "now": "2027-01-01T12:02:00Z"})
    err = assert_tool_error(result, "invalid_state")
    assert "armed" in err.message
    forced = host.call_tool("home_import", {"path": str(fixture_path("site.yaml")), "now": "2027-01-01T12:02:00Z", "force": True})
    assert forced["imported"] is True
    assert forced["replaced"] is True
    assert forced["site"]["name"] == "Cedar Cottage"


def test_reimport_preserves_event_log_and_closes_open_incidents(make_host):
    host = make_host()
    import_fixture(host)
    host.call_tool("home_panic", {"note": "test panic", "now": "2027-01-01T12:01:00Z"})
    before = host.call_tool("home_events", {"now": "2027-01-01T12:01:01Z"})["total"]
    forced = host.call_tool("home_import", {"path": str(fixture_path("site.yaml")), "now": "2027-01-01T12:02:00Z", "force": True})
    assert forced["closed_incidents"]
    after = host.call_tool("home_events", {"now": "2027-01-01T12:02:01Z"})
    assert after["total"] >= before
    incidents = host.call_tool("home_incident", {"action": "list", "now": "2027-01-01T12:02:02Z"})
    assert incidents["incidents"][0]["status"] == "closed"


def test_import_invalid_timezone(make_host, tmp_path):
    data = _site_data()
    data["site"]["timezone"] = "Mars/Olympus"
    path = _write(tmp_path, data)
    host = make_host()
    result = host.call_tool("home_import", {"path": str(path), "now": NOW})
    assert_tool_error(result, "invalid_timezone")