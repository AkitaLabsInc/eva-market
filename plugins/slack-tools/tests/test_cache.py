"""Offline tests for the SQLite lookup cache (TTL, policy checks, graceful failure)."""

from __future__ import annotations

from conftest import submodule
from hermes_sdk.testing import FakePolicy, FakeServices


def test_cache_roundtrip_and_ttl(plugin_module, tmp_path):
    cache_mod = submodule("cache")
    now = {"t": 1000.0}
    cache = cache_mod.SqliteCache(tmp_path, clock=lambda: now["t"])
    cache.set("k", {"a": 1, "b": ["x"]}, 60)
    assert cache.get("k", 60) == ({"a": 1, "b": ["x"]}, True)
    now["t"] = 1059.0
    assert cache.get("k", 60) == ({"a": 1, "b": ["x"]}, True)
    now["t"] = 1061.0
    assert cache.get("k", 60) == ({"a": 1, "b": ["x"]}, False)
    assert cache.get("missing", 60) is None
    cache.delete("k")
    assert cache.get("k", 60) is None
    assert (tmp_path / "slack-cache.sqlite3").exists()


def test_cache_ttl_zero_disables_reads_and_writes(plugin_module, tmp_path):
    cache_mod = submodule("cache")
    cache = cache_mod.SqliteCache(tmp_path)
    cache.set("zero", 1, 0)
    assert cache.get("zero", 60) is None
    cache.set("kept", 2, 60)
    assert cache.get("kept", 0) is None
    assert cache.get("kept", 60) == (2, True)


def test_cache_discards_entries_from_the_future(plugin_module, tmp_path):
    cache_mod = submodule("cache")
    now = {"t": 2000.0}
    cache = cache_mod.SqliteCache(tmp_path, clock=lambda: now["t"])
    cache.set("future", 1, 60)
    now["t"] = 1000.0  # clock moved backwards
    assert cache.get("future", 60) is None


def test_cache_clear_removes_entries(plugin_module, tmp_path):
    cache_mod = submodule("cache")
    cache = cache_mod.SqliteCache(tmp_path)
    cache.set("a", 1, 60)
    cache.set("b", 2, 60)
    cache.clear()
    assert cache.get("a", 60) is None
    assert cache.get("b", 60) is None


def test_cache_write_policy_denial_creates_nothing(plugin_module, tmp_path):
    cache_mod = submodule("cache")
    path = tmp_path / "slack-cache.sqlite3"
    policy = FakePolicy(denied_writes={str(path)})
    fake = FakeServices(profile_home=tmp_path, policy=policy)
    try:
        cache = cache_mod.SqliteCache(tmp_path, fake.to_services())
        cache.set("k", 1, 60)
        assert not path.exists()
        assert cache.get("k", 60) is None
    finally:
        fake.dispose()


def test_cache_read_policy_denial_returns_none(plugin_module, tmp_path):
    cache_mod = submodule("cache")
    path = tmp_path / "slack-cache.sqlite3"
    first = cache_mod.SqliteCache(tmp_path)
    first.set("k", 1, 60)
    assert path.exists()
    policy = FakePolicy(denied_reads={str(path)})
    fake = FakeServices(profile_home=tmp_path, policy=policy)
    try:
        cache = cache_mod.SqliteCache(tmp_path, fake.to_services())
        assert cache.get("k", 60) is None
    finally:
        fake.dispose()


def test_cache_survives_a_corrupt_database_file(plugin_module, tmp_path):
    cache_mod = submodule("cache")
    path = tmp_path / "slack-cache.sqlite3"
    path.write_bytes(b"this is not a sqlite database")
    cache = cache_mod.SqliteCache(tmp_path)
    assert cache.get("k", 60) is None
    cache.set("k", 1, 60)  # must not raise
    cache.delete("k")
    cache.clear()
