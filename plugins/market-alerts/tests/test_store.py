"""Offline tests for store.py (SQLite cache, watches, rules, alert log, policy)."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import CLOCK, DenyDbPolicy, submodule

from hermes_sdk.testing import FakeServices


@pytest.fixture
def store_mod():
    return submodule("store")


def make_services(tmp_path, **kwargs):
    return FakeServices(profile_home=tmp_path, **kwargs)


def test_db_path_is_under_data_dir(store_mod, tmp_path):
    fake = make_services(tmp_path)
    try:
        services = fake.to_services()
        path = store_mod.db_path(services)
        assert path.name == "market-alerts.sqlite3"
        assert path.parent == Path(services.data_dir)
    finally:
        fake.dispose()


def test_open_db_creates_schema_and_tables(store_mod, tmp_path):
    fake = make_services(tmp_path)
    try:
        services = fake.to_services()
        with store_mod.open_db(services) as conn:
            tables = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        assert {"meta", "cache", "watches", "rules", "alerts"} <= tables
        assert (Path(services.data_dir) / "market-alerts.sqlite3").exists()
    finally:
        fake.dispose()


def test_open_db_respects_policy_denial(store_mod, tmp_path):
    fake = make_services(tmp_path, policy=DenyDbPolicy())
    try:
        services = fake.to_services()
        with pytest.raises(store_mod.StoreError) as info:
            with store_mod.open_db(services):
                pass
        assert info.value.reason == "policy"
        assert not (Path(services.data_dir) / "market-alerts.sqlite3").exists()
    finally:
        fake.dispose()


def test_cache_round_trip_expiry_and_ttl_zero(store_mod, tmp_path):
    fake = make_services(tmp_path)
    try:
        services = fake.to_services()
        with store_mod.open_db(services) as conn:
            assert store_mod.cache_get(conn, "k") is None
            store_mod.cache_set(conn, "k", {"a": 1}, now_ts=1000.0, ttl_seconds=60)
            entry = store_mod.cache_get(conn, "k")
            assert entry["value"] == {"a": 1}
            assert entry["fetched_at"] == 1000.0 and entry["expires_at"] == 1060.0
            store_mod.cache_set(conn, "zero", {"b": 2}, now_ts=1000.0, ttl_seconds=0)
            assert store_mod.cache_get(conn, "zero") is None
            store_mod.cache_set(conn, "old", {"c": 3}, now_ts=1000.0, ttl_seconds=60)
            # writing later prunes entries that expired more than a day earlier
            store_mod.cache_set(conn, "new", {"d": 4}, now_ts=200000.0, ttl_seconds=60)
            assert store_mod.cache_get(conn, "old") is None
            assert store_mod.cache_get(conn, "k") is None
    finally:
        fake.dispose()


def test_watch_and_rule_crud(store_mod, tmp_path):
    fake = make_services(tmp_path)
    try:
        services = fake.to_services()
        with store_mod.open_db(services) as conn:
            watch = store_mod.add_watch(
                conn, symbol="BTC-USD", asset_class="crypto", label="Bitcoin",
                created_at="2026-12-31T00:00:00Z",
            )
            assert watch["symbol"] == "BTC-USD" and watch["label"] == "Bitcoin"
            assert store_mod.find_watch(conn, "btc-usd")["id"] == watch["id"]
            rule = store_mod.add_rule(
                conn,
                watch_id=watch["id"],
                rule_type="price_above",
                label="breakout",
                params={"threshold": 49000.0},
                cooldown_minutes=None,
                respect_quiet_hours=True,
                enabled=True,
                created_at="2026-12-31T00:00:00Z",
            )
            assert rule["params"] == {"threshold": 49000.0}
            assert rule["symbol"] == "BTC-USD" and rule["asset_class"] == "crypto"
            assert rule["cooldown_minutes"] is None and rule["enabled"] is True
            fetched = store_mod.fetch_rules(conn, enabled_only=True)
            assert [item["id"] for item in fetched] == [rule["id"]]

            updated = store_mod.update_rule_fields(
                conn, rule["id"], {"cooldown_minutes": 15, "enabled": False, "state": True}
            )
            assert updated["cooldown_minutes"] == 15
            assert updated["enabled"] is False and updated["state"] == 1
            assert store_mod.fetch_rules(conn, enabled_only=True) == []
            with pytest.raises(ValueError, match="Unknown rule field"):
                store_mod.update_rule_fields(conn, rule["id"], {"bogus": 1})

            reset = store_mod.reset_rule_state(conn, rule["id"], updated_at="2026-12-31T01:00:00Z")
            assert reset["state"] == 0 and reset["pending_alert"] == 0
            assert reset["last_alert_at"] is None and reset["last_value"] is None

            counts = store_mod.rule_counts(conn)
            assert counts[watch["id"]] == (1, 0)
            store_mod.update_rule_fields(conn, rule["id"], {"enabled": True})
            assert store_mod.rule_counts(conn)[watch["id"]] == (1, 1)

            removed_rule = store_mod.remove_rule(conn, rule["id"])
            assert removed_rule["id"] == rule["id"]
            assert store_mod.remove_rule(conn, rule["id"]) is None

            second = store_mod.add_rule(
                conn, watch_id=watch["id"], rule_type="price_below", label="",
                params={"threshold": 1000.0}, cooldown_minutes=0,
                respect_quiet_hours=False, enabled=True,
                created_at="2026-12-31T00:00:00Z",
            )
            removed, rules_removed = store_mod.remove_watch(conn, watch["id"])
            assert removed["symbol"] == "BTC-USD" and rules_removed == 1
            assert store_mod.get_rule(conn, second["id"]) is None
            assert store_mod.fetch_watches(conn) == []
    finally:
        fake.dispose()


def test_alert_log_insert_and_filters(store_mod, tmp_path):
    fake = make_services(tmp_path)
    try:
        services = fake.to_services()
        with store_mod.open_db(services) as conn:
            for index, (symbol, kind, ts) in enumerate(
                [
                    ("BTC-USD", "triggered", 1000.0),
                    ("AAPL", "resolved", 2000.0),
                    ("BTC-USD", "still_triggered", 3000.0),
                ]
            ):
                store_mod.insert_alert(
                    conn,
                    {
                        "rule_id": index + 1,
                        "watch_id": 1,
                        "symbol": symbol,
                        "rule_type": "price_above",
                        "type": kind,
                        "value": 1.5,
                        "condition": "price >= 1",
                        "note": "note",
                        "message": f"message {index}",
                        "deferred": index == 2,
                    },
                    now_ts=ts,
                )
            rows = store_mod.fetch_alerts(conn)
            assert [row["symbol"] for row in rows] == ["BTC-USD", "AAPL", "BTC-USD"]
            assert rows[0]["type"] == "still_triggered" and rows[0]["deferred"] is True
            assert rows[1]["at"] == store_mod.iso_from_ts(2000.0)
            assert store_mod.count_alerts(conn) == 3

            assert [row["type"] for row in store_mod.fetch_alerts(conn, symbol="btc-usd")] == [
                "still_triggered",
                "triggered",
            ]
            assert [row["symbol"] for row in store_mod.fetch_alerts(conn, alert_type="resolved")] == ["AAPL"]
            assert [row["id"] for row in store_mod.fetch_alerts(conn, since_ts=2500.0)] == [3]
            assert len(store_mod.fetch_alerts(conn, limit=1)) == 1
            assert store_mod.fetch_alerts(conn, symbol="EUR/USD") == []
    finally:
        fake.dispose()


def test_iso_from_ts(store_mod):
    assert store_mod.iso_from_ts(None) is None
    assert store_mod.iso_from_ts(CLOCK) == "2026-12-31T20:46:30Z"
