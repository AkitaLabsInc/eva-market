"""Offline tests for the JSON response cache under services.data_dir."""

from __future__ import annotations

from conftest import FakePolicy, FakeServices


def _cache(submodule, tmp_path, *, clock=1000.0, policy=None, filename="cache.json"):
    cache_mod = submodule("cache")
    services = FakeServices(profile_home=tmp_path, policy=policy).to_services()
    now = clock if callable(clock) else (lambda: clock)
    cache = cache_mod.JsonCache(services.data_dir, services, clock=now, filename=filename)
    return cache, services


def test_roundtrip_persists_under_data_dir_and_survives_reload(submodule, tmp_path):
    cache, services = _cache(submodule, tmp_path)
    assert cache.path == services.data_dir / "cache.json"
    assert cache.get("missing", 60) is None
    assert cache.set("meetings:upcoming", {"meetings": [1, 2, 3]}, ttl=60, fetched_at="2027-01-01T12:00:00Z") is True
    entry = cache.get("meetings:upcoming", 60)
    assert entry["value"] == {"meetings": [1, 2, 3]}
    assert entry["fresh"] is True
    assert entry["fetched_at"] == "2027-01-01T12:00:00Z"
    assert cache.path.is_file()
    assert not cache.path.with_name("cache.json.tmp").exists()

    cache_mod = submodule("cache")
    reloaded = cache_mod.JsonCache(services.data_dir, services, clock=lambda: 1000.0)
    assert reloaded.get("meetings:upcoming", 60)["value"] == {"meetings": [1, 2, 3]}


def test_zero_ttl_disables_cache(submodule, tmp_path):
    cache, _ = _cache(submodule, tmp_path)
    assert cache.set("key", {"value": 1}, ttl=0) is False
    assert not cache.path.exists()
    cache.set("key", {"value": 1}, ttl=60)
    assert cache.get("key", 0) is None


def test_expired_entries_are_not_fresh_and_get_pruned_on_write(submodule, tmp_path):
    now = [1000.0]
    cache, _ = _cache(submodule, tmp_path, clock=lambda: now[0])
    cache.set("old", {"a": 1}, ttl=10, fetched_at="2027-01-01T12:00:00Z")
    now[0] = 1011.0
    entry = cache.get("old", 10)
    assert entry is not None and entry["fresh"] is False
    assert entry["value"] == {"a": 1}
    assert entry["fetched_at"] == "2027-01-01T12:00:00Z"

    cache.set("new", {"b": 2}, ttl=60)
    # "old" expired at 1010 and is only pruned once it is a day past expiry.
    assert cache.get("old", 10) is not None
    now[0] = 1010.0 + 86400.0 + 1.0
    cache.get("old", 10)  # stale beyond a day -> None
    assert cache.get("old", 10) is None
    cache.set("newer", {"c": 3}, ttl=60)
    import json

    data = json.loads(cache.path.read_text(encoding="utf-8"))
    assert "old" not in data["entries"]
    assert "newer" in data["entries"]


def test_corrupt_and_odd_entries_are_ignored(submodule, tmp_path):
    cache, services = _cache(submodule, tmp_path)
    services.data_dir.mkdir(parents=True, exist_ok=True)
    cache.path.write_text("{not valid json", encoding="utf-8")
    assert cache.get("any", 60) is None
    assert cache.set("ok", {"x": 1}, ttl=60) is True
    assert cache.get("ok", 60)["value"] == {"x": 1}

    cache.path.write_text('{"version": 1, "entries": {"bad": "not-a-dict"}}', encoding="utf-8")
    assert cache.get("bad", 60) is None


def test_future_dated_entry_is_ignored(submodule, tmp_path):
    cache, _ = _cache(submodule, tmp_path, clock=1000.0)
    cache.set("future", {"x": 1}, ttl=60)
    future = submodule("cache").JsonCache(cache.directory, clock=lambda: 500.0)
    assert future.get("future", 60) is None


def test_policy_denied_reads_and_writes_are_ignored(submodule, tmp_path):
    cache_mod = submodule("cache")

    class _DenyPolicy(FakePolicy):
        def __init__(self, *, deny_reads: bool = False, deny_writes: bool = False) -> None:
            super().__init__()
            self._deny_reads = deny_reads
            self._deny_writes = deny_writes

        def check_read(self, path):
            return f"Read denied: {path}" if self._deny_reads else None

        def check_write(self, path):
            return f"Write denied: {path}" if self._deny_writes else None

    cache, _ = _cache(submodule, tmp_path / "w", policy=_DenyPolicy(deny_writes=True))
    assert cache.set("key", {"x": 1}, ttl=60) is False
    assert not cache.path.exists()

    writer, writer_services = _cache(submodule, tmp_path / "r")
    assert writer.set("key", {"x": 1}, ttl=60) is True
    denied = cache_mod.JsonCache(
        writer_services.data_dir,
        FakeServices(profile_home=tmp_path / "r", policy=_DenyPolicy(deny_reads=True)).to_services(),
        clock=lambda: 1000.0,
    )
    assert denied.get("key", 60) is None


def test_delete_prefix_and_clear(submodule, tmp_path):
    cache, _ = _cache(submodule, tmp_path)
    cache.set("meetings:a", {"x": 1}, ttl=60)
    cache.set("meetings:b", {"x": 2}, ttl=60)
    cache.set("recordings:a", {"x": 3}, ttl=60)
    assert cache.delete_prefix("meetings:") == 2
    assert cache.get("meetings:a", 60) is None
    assert cache.get("recordings:a", 60)["value"] == {"x": 3}
    assert cache.delete_prefix("nothing") == 0
    assert cache.delete("recordings:a") is True
    assert cache.delete("recordings:a") is False
    cache.set("k", {"y": 1}, ttl=60)
    assert cache.clear() is True
    assert cache.get("k", 60) is None
