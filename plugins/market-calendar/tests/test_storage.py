"""Offline tests for the plugin's SQLite cache and reminder metadata storage."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from conftest import submodule


class _DenyPolicy:
    def check_read(self, path):
        return f"read denied: {path}"

    def check_write(self, path):
        return f"write denied: {path}"


class _AllowPolicy:
    def __init__(self):
        self.reads = 0
        self.writes = 0

    def check_read(self, path):
        self.reads += 1
        return None

    def check_write(self, path):
        self.writes += 1
        return None


@pytest.fixture(scope="module")
def storage_module(plugin_module):
    return submodule("storage")


def test_cache_roundtrip_ttl_and_expiry(storage_module, tmp_path):
    now = [1000.0]
    store = storage_module.Storage(tmp_path, None, clock=lambda: now[0])
    assert store.path == tmp_path / "market-calendar.sqlite3"
    assert store.get("missing", 60) is None

    store.set("k", {"a": [1, 2]}, 60)
    value, fresh = store.get("k", 60)
    assert value == {"a": [1, 2]} and fresh is True

    now[0] = 1061.0
    value, fresh = store.get("k", 60)
    assert value == {"a": [1, 2]} and fresh is False

    store.delete("k")
    assert store.get("k", 60) is None
    store.set("a", 1, 60)
    store.set("b", 2, 60)
    store.clear()
    assert store.get("a", 60) is None


def test_cache_zero_ttl_disables(storage_module, tmp_path):
    store = storage_module.Storage(tmp_path, None, clock=lambda: 1000.0)
    store.set("k", "v", 0)
    assert store.get("k", 60) is None
    assert not store.path.exists()


def test_policy_checks_guard_reads_and_writes(storage_module, tmp_path):
    policy = _DenyPolicy()
    store = storage_module.Storage(
        tmp_path / "denied", SimpleNamespace(policy=policy), clock=lambda: 1000.0
    )
    store.set("k", "v", 60)
    assert store.get("k", 60) is None
    assert store.delete("k") is None
    store.clear()
    assert not store.path.exists()
    assert store.add_reminder(job_id="j1", kind="custom", title="t") is False
    assert store.list_reminders() == []
    assert store.delete_reminder("j1") is False

    allow = _AllowPolicy()
    allowed = storage_module.Storage(
        tmp_path / "allowed", SimpleNamespace(policy=allow), clock=lambda: 1000.0
    )
    allowed.set("k", "v", 60)
    assert allowed.get("k", 60) == ("v", True)
    assert allow.reads >= 1 and allow.writes >= 1


def test_reminder_metadata_crud(storage_module, tmp_path):
    store = storage_module.Storage(tmp_path, None, clock=lambda: 1000.0)
    assert store.add_reminder(
        job_id="job1",
        kind="fomc",
        title="FOMC meeting January 26-27, 2027",
        symbol=None,
        event_date="2027-01-27",
        event_time="13:30",
        timezone_name="America/New_York",
        prompt="Reminder prompt",
        deliver="telegram",
        created_at="2027-01-01T10:00:00Z",
    )
    assert store.add_reminder(
        job_id="job2",
        kind="earnings",
        title="GE earnings (2027-01-28)",
        symbol="GE",
        event_date="2027-01-28",
        event_time="09:00",
        timezone_name="America/New_York",
        prompt="Earnings prompt",
        deliver=None,
        created_at="2027-01-01T10:01:00Z",
    )
    rows = store.list_reminders()
    assert [row["job_id"] for row in rows] == ["job1", "job2"]
    assert rows[0]["kind"] == "fomc" and rows[0]["deliver"] == "telegram"
    assert rows[1]["symbol"] == "GE" and rows[1]["deliver"] is None
    one = store.get_reminder("job2")
    assert one["event_time"] == "09:00" and one["prompt"] == "Earnings prompt"
    assert store.delete_reminder("job1") is True
    assert store.delete_reminder("job1") is False
    assert [row["job_id"] for row in store.list_reminders()] == ["job2"]
    assert store.get_reminder("missing") is None


def test_corrupt_database_is_tolerated(storage_module, tmp_path):
    store = storage_module.Storage(tmp_path, None, clock=lambda: 1000.0)
    store.path.write_text("this is not sqlite")
    assert store.get("k", 60) is None
    store.set("k", "v", 60)  # must not raise
    assert store.list_reminders() == []
    with pytest.raises(sqlite3.DatabaseError):
        sqlite3.connect(str(store.path)).execute("SELECT 1 FROM cache")
