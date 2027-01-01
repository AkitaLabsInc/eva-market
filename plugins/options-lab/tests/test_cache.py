"""Offline tests for the SQLite cache and IV snapshot history (cache.py)."""

from __future__ import annotations

import pytest
from conftest import CLOCK, DenyReadPolicy, DenyWritePolicy, submodule


@pytest.fixture
def store_factory(build_service):
    def _make(clock=None, **kwargs):
        service, _http, fake = build_service([], clock=clock or CLOCK, **kwargs)
        return service.store, fake

    return _make


def test_cache_roundtrip_ttl_and_stale_read(store_factory):
    now = [CLOCK]
    store, fake = store_factory(clock=lambda: now[0])
    assert store.path == fake.data_dir / "options-lab.sqlite3"
    assert store.get("chain:x", 120) is None
    assert store.set("chain:x", {"rows": [1, 2]}, 120) is True
    assert store.get("chain:x", 120) == ({"rows": [1, 2]}, True)
    now[0] += 60
    assert store.get("chain:x", 120) == ({"rows": [1, 2]}, True)
    now[0] += 61
    assert store.get("chain:x", 120) == ({"rows": [1, 2]}, False)
    # A huge TTL returns the stale value as "fresh" — the service's stale fallback.
    assert store.get("chain:x", 10**12) == ({"rows": [1, 2]}, True)
    # TTL 0 disables both reads and writes.
    assert store.get("chain:x", 0) is None
    assert store.set("chain:y", {"a": 1}, 0) is False
    store.delete("chain:x")
    assert store.get("chain:x", 10**12) is None


def test_snapshot_upsert_and_history_window(store_factory):
    now = [CLOCK]
    store, _ = store_factory(clock=lambda: now[0])
    assert store.snapshot_history("AAPL", "cboe", "2026-01-01", "2026-12-31") is None  # no file yet
    assert store.record_snapshot("AAPL", "cboe", "2026-12-30", 0.20, 330.5) is True
    assert store.record_snapshot("AAPL", "cboe", "2026-12-31", 0.22, 336.63) is True
    # Same day upserts rather than duplicating.
    assert store.record_snapshot("AAPL", "cboe", "2026-12-31", 0.25, 337.0) is True
    # Other symbol/source are isolated.
    assert store.record_snapshot("AAPL", "marketdata", "2026-12-31", 0.30, 339.75) is True
    assert store.record_snapshot("MSFT", "cboe", "2026-12-31", 0.18, 400.0) is True
    now[0] += 3600

    history = store.snapshot_history("AAPL", "cboe", "2026-12-01", "2026-12-31")
    assert history == [
        {"date": "2026-12-30", "atm_iv": 0.20, "underlying_price": 330.5},
        {"date": "2026-12-31", "atm_iv": 0.25, "underlying_price": 337.0},
    ]
    window = store.snapshot_history("AAPL", "cboe", "2026-12-31", "2026-12-31")
    assert len(window) == 1 and window[0]["atm_iv"] == 0.25
    assert store.snapshot_history("AAPL", "cboe", "2027-01-01", "2027-12-31") == []
    assert len(store.snapshot_history("AAPL", "marketdata", "2026-12-01", "2026-12-31")) == 1
    assert len(store.snapshot_history("MSFT", "cboe", "2026-12-01", "2026-12-31")) == 1


def test_policy_denied_writes_do_not_create_storage(store_factory):
    store, fake = store_factory(policy=DenyWritePolicy())
    assert store.set("chain:x", {"a": 1}, 120) is False
    assert store.record_snapshot("AAPL", "cboe", "2026-12-31", 0.2, 100.0) is False
    assert store.get("chain:x", 120) is None
    assert store.snapshot_history("AAPL", "cboe", "2026-01-01", "2026-12-31") is None
    assert not store.path.exists()


def test_policy_denied_reads_are_ignored(store_factory):
    now = [CLOCK]
    store, _ = store_factory(clock=lambda: now[0])
    assert store.set("chain:x", {"a": 1}, 120) is True
    cache_mod = submodule("cache")

    class _Svc:
        policy = DenyReadPolicy()

    denied = cache_mod.SqliteStore(store.directory, _Svc(), clock=lambda: now[0])
    assert denied.get("chain:x", 120) is None
    assert denied.snapshot_history("AAPL", "cboe", "2026-01-01", "2026-12-31") is None
    assert denied.set("chain:x", 2, 120) is False
    assert denied.record_snapshot("AAPL", "cboe", "2026-12-31", 0.2, 1.0) is False
    # The original store still reads its own data.
    assert store.get("chain:x", 120) == ({"a": 1}, True)


def test_corrupt_database_is_ignored(store_factory):
    store, _ = store_factory()
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_bytes(b"this is not a sqlite database")
    assert store.get("chain:x", 120) is None
    assert store.set("chain:x", {"a": 1}, 120) is False
    assert store.record_snapshot("AAPL", "cboe", "2026-12-31", 0.2, 100.0) is False
    assert store.snapshot_history("AAPL", "cboe", "2026-01-01", "2026-12-31") is None
