"""Tests for the SQLite store: OHLCV cache and saved strategies (store.py)."""

from __future__ import annotations

import pytest

from conftest import submodule

YAML = "version: 1\nname: mine\nindicators:\n  sma5: {type: sma, period: 5}\nentry: {left: close, op: '>', right: sma5}\n"


@pytest.fixture(scope="module")
def store_mod():
    return submodule("store")


def test_cache_roundtrip_ttl_and_clock_skew(store_mod, tmp_path):
    from hermes_sdk.testing import FakeServices

    fakes = FakeServices(profile_home=tmp_path)
    try:
        now = [1000.0]
        store = store_mod.SqliteStore(fakes.data_dir, fakes.to_services(), clock=lambda: now[0])
        assert store.get("missing", 60) is None
        assert store.set("k", {"bars": [1, 2], "n": 1.5}, 60) is True
        assert store.get("k", 60) == ({"bars": [1, 2], "n": 1.5}, True)
        now[0] = 1059.0
        assert store.get("k", 60) == ({"bars": [1, 2], "n": 1.5}, True)
        now[0] = 1061.0
        assert store.get("k", 60) == ({"bars": [1, 2], "n": 1.5}, False)
        assert store.get("k", 120) == ({"bars": [1, 2], "n": 1.5}, True)
        # A clock that jumps backwards makes the entry untrustworthy.
        now[0] = 500.0
        assert store.get("k", 60) is None
        # ttl <= 0 disables cache access.
        now[0] = 1000.0
        assert store.get("k", 0) is None
        assert store.set("k2", {"x": 1}, 0) is False
        assert store.path.name == "strategy-lab.sqlite3"
        assert store.path.parent == fakes.data_dir
    finally:
        fakes.dispose()


def test_strategy_crud(store_mod, tmp_path):
    from hermes_sdk.testing import FakeServices

    fakes = FakeServices(profile_home=tmp_path)
    try:
        now = [1000.0]
        store = store_mod.SqliteStore(fakes.data_dir, fakes.to_services(), clock=lambda: now[0])
        assert store.list_strategies() == []
        assert store.get_strategy("mine") is None
        saved = store.save_strategy("mine", YAML, "My strategy", overwrite=True)
        assert saved["name"] == "mine" and saved["created_at"] == 1000.0
        record = store.get_strategy("mine")
        assert record["yaml"] == YAML and record["description"] == "My strategy"
        assert record["created_at"] == record["updated_at"] == 1000.0
        # Overwrite keeps created_at, bumps updated_at.
        now[0] = 2000.0
        store.save_strategy("mine", YAML + "# v2\n", "Updated", overwrite=True)
        record = store.get_strategy("mine")
        assert record["created_at"] == 1000.0 and record["updated_at"] == 2000.0
        assert record["yaml"].endswith("# v2\n")
        # overwrite=False refuses.
        with pytest.raises(store_mod.StrategyError) as excinfo:
            store.save_strategy("mine", YAML, None, overwrite=False)
        assert excinfo.value.reason == "already_exists"
        # A second strategy lists sorted.
        store.save_strategy("alpha", YAML, None, overwrite=True)
        listed = store.list_strategies()
        assert [item["name"] for item in listed] == ["alpha", "mine"]
        assert store.delete_strategy("alpha") is True
        assert store.delete_strategy("alpha") is False
        assert [item["name"] for item in store.list_strategies()] == ["mine"]
    finally:
        fakes.dispose()


def test_store_policy_denials(store_mod, tmp_path):
    from hermes_sdk.testing import FakeServices

    from conftest import DenyReadPolicy, DenyWritePolicy

    fakes = FakeServices(profile_home=tmp_path, policy=DenyWritePolicy())
    try:
        store = store_mod.SqliteStore(fakes.data_dir, fakes.to_services())
        # Cache writes are silently skipped, saves fail loudly.
        assert store.set("k", {"a": 1}, 60) is False
        with pytest.raises(store_mod.StrategyError) as excinfo:
            store.save_strategy("mine", YAML, None)
        assert excinfo.value.reason == "storage_unavailable"
        with pytest.raises(store_mod.StrategyError):
            store.delete_strategy("mine")
    finally:
        fakes.dispose()

    fakes = FakeServices(profile_home=tmp_path, policy=DenyReadPolicy())
    try:
        store = store_mod.SqliteStore(fakes.data_dir, fakes.to_services())
        assert store.get("k", 60) is None
        with pytest.raises(store_mod.StrategyError) as excinfo:
            store.get_strategy("mine")
        assert excinfo.value.reason == "storage_unavailable"
        with pytest.raises(store_mod.StrategyError):
            store.list_strategies()
    finally:
        fakes.dispose()


def test_store_survives_a_corrupt_database_for_cache(store_mod, tmp_path):
    from hermes_sdk.testing import FakeServices

    fakes = FakeServices(profile_home=tmp_path)
    try:
        path = fakes.data_dir / "strategy-lab.sqlite3"
        fakes.data_dir.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"this is not a sqlite database")
        store = store_mod.SqliteStore(fakes.data_dir, fakes.to_services())
        assert store.get("k", 60) is None
        assert store.set("k", {"a": 1}, 60) is False
        with pytest.raises(store_mod.StrategyError) as excinfo:
            store.list_strategies()
        assert excinfo.value.reason == "storage_unavailable"
    finally:
        fakes.dispose()
