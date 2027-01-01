"""Offline tests for store.py: SQLite cache, watch CRUD, evaluation and alert state."""

from __future__ import annotations

import sqlite3

import pytest


def _watch(**overrides):
    base = {
        "id": 1,
        "kind": "apy",
        "target": "pool-1",
        "label": "",
        "min_apy": 5.0,
        "max_apy": None,
        "max_deviation_pct": None,
        "cooldown_minutes": 360,
        "enabled": True,
        "state": 0,
        "last_value": None,
        "last_alert_kind": None,
        "last_alert_at": None,
        "last_checked_at": None,
        "last_note": None,
        "created_at": "2026-12-31T00:00:00Z",
    }
    base.update(overrides)
    return base


def _pool(**overrides):
    base = {
        "pool": "pool-1",
        "chain": "Ethereum",
        "project": "lido",
        "symbol": "STETH",
        "pool_meta": None,
        "tvl_usd": 1.0e9,
        "apy": 6.0,
        "stablecoin": False,
        "outlier": False,
    }
    base.update(overrides)
    return base


def _asset(**overrides):
    base = {
        "id": "1",
        "name": "Tether",
        "symbol": "USDT",
        "peg_type": "peggedUSD",
        "price": 0.994,
    }
    base.update(overrides)
    return base


# ── cache ──────────────────────────────────────────────────────────────────────


def test_open_db_creates_file_and_schema(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert {"meta", "cache", "watches"} <= tables
    assert (tmp_path / store_module.DB_NAME).exists()


def test_cache_roundtrip_replace_and_delete(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        assert store_module.cache_get(conn, "pools") is None
        store_module.cache_set(conn, "pools", "https://yields.llama.fi/pools", 100.0, '{"a":1}')
        store_module.cache_set(conn, "pools", "https://yields.llama.fi/pools", 200.0, '{"a":2}')
    with store_module.open_db(tmp_path) as conn:
        cached = store_module.cache_get(conn, "pools")
    assert cached == {
        "url": "https://yields.llama.fi/pools",
        "fetched_at": 200.0,
        "body": '{"a":2}',
    }
    with store_module.open_db(tmp_path) as conn:
        store_module.cache_delete(conn, "pools")
        assert store_module.cache_get(conn, "pools") is None


# ── watch CRUD ─────────────────────────────────────────────────────────────────


def test_add_list_find_get_and_remove_watch(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        assert store_module.list_watches(conn) == []
        added = store_module.add_watch(
            conn,
            kind="apy",
            target="pool-1",
            label="Lido",
            min_apy=2.0,
            max_apy=4.0,
            cooldown_minutes=60,
        )
        assert added["id"] == 1 and added["kind"] == "apy" and added["enabled"] is True
        assert added["state"] == 0 and added["min_apy"] == 2.0 and added["max_apy"] == 4.0
        peg = store_module.add_watch(
            conn,
            kind="peg",
            target="1",
            label="Tether (USDT)",
            max_deviation_pct=1.5,
        )
        assert peg["id"] == 2 and peg["max_deviation_pct"] == 1.5
        assert store_module.find_watch(conn, "apy", "pool-1")["id"] == 1
        assert store_module.find_watch(conn, "apy", "nope") is None
        assert store_module.find_watch(conn, "peg", "1")["id"] == 2
        listed = store_module.list_watches(conn)
        assert len(listed) == 2
        assert set(listed[0]) == {
            "id",
            "kind",
            "target",
            "label",
            "min_apy",
            "max_apy",
            "max_deviation_pct",
            "cooldown_minutes",
            "enabled",
            "state",
            "last_value",
            "last_alert_kind",
            "last_alert_at",
            "last_checked_at",
            "last_note",
            "created_at",
        }
        assert listed[0]["state"] == "ok" and listed[0]["last_alert_at"] is None
        assert store_module.get_watch(conn, 999) is None
        removed = store_module.remove_watch(conn, 1)
        assert removed["target"] == "pool-1"
        assert store_module.get_watch(conn, 1) is None
        assert store_module.remove_watch(conn, 1) is None
        assert len(store_module.list_watches(conn)) == 1


def test_add_watch_validates_kind_and_uniqueness(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        with pytest.raises(ValueError):
            store_module.add_watch(conn, kind="bogus", target="x")
        store_module.add_watch(conn, kind="apy", target="pool-1", min_apy=5.0)
        with pytest.raises(sqlite3.IntegrityError):
            store_module.add_watch(conn, kind="apy", target="pool-1", min_apy=6.0)
        # same target string with a different kind is allowed
        store_module.add_watch(conn, kind="peg", target="pool-1", max_deviation_pct=1.0)


def test_update_watch_and_reject_unknown_columns(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        raw = store_module.add_watch(conn, kind="apy", target="pool-1", min_apy=5.0)
        updated = store_module.update_watch(
            conn, raw["id"], {"max_apy": 9.0, "label": "Lido", "enabled": 0, "state": 0}
        )
        assert updated["max_apy"] == 9.0 and updated["label"] == "Lido"
        assert updated["enabled"] == 0 and updated["state"] == 0
        assert store_module.update_watch(conn, 999, {"label": "x"}) is None
        with pytest.raises(ValueError):
            store_module.update_watch(conn, raw["id"], {"evil": 1})
        # no changes returns the current row
        assert store_module.update_watch(conn, raw["id"], {})["id"] == raw["id"]


def test_watch_state_persists_across_connections(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        store_module.add_watch(conn, kind="peg", target="1", max_deviation_pct=1.0)
    with store_module.open_db(tmp_path) as conn:
        raw = store_module.get_watch(conn, 1)
        store_module.apply_result(
            conn, raw, True, -1.4, "Tether (USDT) — price $0.986, deviation -1.40%",
            repeat_alerts=False, now_ts=1000.0,
        )
    with store_module.open_db(tmp_path) as conn:
        stored = store_module.get_watch(conn, 1)
        assert stored["state"] == 1
        assert stored["last_value"] == -1.4
        assert stored["last_alert_kind"] == "triggered"
        assert stored["last_alert_at"] == 1000.0
        assert stored["last_checked_at"] == "1970-01-01T00:16:40Z"


# ── evaluate_condition ─────────────────────────────────────────────────────────


def test_evaluate_condition_apy_band_min_max(store_module):
    band = _watch(min_apy=5.0, max_apy=8.0)
    triggered, value, note = store_module.evaluate_condition(band, pool=_pool(apy=6.0))
    assert triggered is True and value == 6.0
    assert "lido STETH on Ethereum" in note and "APY 6.00%" in note
    assert store_module.evaluate_condition(band, pool=_pool(apy=5.0))[0] is True  # inclusive
    assert store_module.evaluate_condition(band, pool=_pool(apy=8.0))[0] is True  # inclusive
    assert store_module.evaluate_condition(band, pool=_pool(apy=4.9))[0] is False
    assert store_module.evaluate_condition(band, pool=_pool(apy=8.1))[0] is False

    min_only = _watch(min_apy=5.0, max_apy=None)
    assert store_module.evaluate_condition(min_only, pool=_pool(apy=4.99))[0] is False
    assert store_module.evaluate_condition(min_only, pool=_pool(apy=5.0))[0] is True
    max_only = _watch(min_apy=None, max_apy=3.0)
    assert store_module.evaluate_condition(max_only, pool=_pool(apy=3.0))[0] is True
    assert store_module.evaluate_condition(max_only, pool=_pool(apy=3.01))[0] is False


def test_evaluate_condition_apy_notes_and_missing_data(store_module):
    watch = _watch()
    _, _, note = store_module.evaluate_condition(
        watch, pool=_pool(pool_meta="0.3%", symbol="USDC-WETH", project="uniswap-v3")
    )
    assert "uniswap-v3 USDC-WETH (0.3%) on Ethereum" in note
    triggered, value, note = store_module.evaluate_condition(watch, pool=None)
    assert triggered is None and value is None and "pool not found" in note
    triggered, value, note = store_module.evaluate_condition(watch, pool=_pool(apy=None))
    assert triggered is None and value is None and "APY unavailable" in note
    # unknown kind cannot be evaluated
    triggered, value, note = store_module.evaluate_condition(_watch(kind="???"), pool=_pool())
    assert triggered is None and "unknown watch kind" in note


def test_evaluate_condition_peg(store_module):
    watch = _watch(kind="peg", min_apy=None, target="1", max_deviation_pct=0.5)
    triggered, value, note = store_module.evaluate_condition(watch, asset=_asset(price=0.994))
    assert triggered is True and value == pytest.approx(-0.6)
    assert "Tether (USDT)" in note and "deviation -0.60%" in note
    assert store_module.evaluate_condition(watch, asset=_asset(price=0.996))[0] is False
    higher = _watch(kind="peg", min_apy=None, target="1", max_deviation_pct=1.0)
    assert store_module.evaluate_condition(higher, asset=_asset(price=0.994))[0] is False
    # a positive deviation above the threshold also triggers (absolute value)
    triggered, value, _ = store_module.evaluate_condition(
        watch, asset=_asset(price=1.008)
    )
    assert triggered is True and value == pytest.approx(0.8)
    # threshold default is 1.0 when the row has None
    default_watch = _watch(kind="peg", min_apy=None, target="1", max_deviation_pct=None)
    assert store_module.evaluate_condition(default_watch, asset=_asset(price=0.989))[0] is True
    assert store_module.evaluate_condition(default_watch, asset=_asset(price=0.995))[0] is False


def test_evaluate_condition_peg_skips_missing_non_usd_and_unquoted(store_module):
    watch = _watch(kind="peg", min_apy=None, target="1", max_deviation_pct=1.0)
    triggered, value, note = store_module.evaluate_condition(watch, asset=None)
    assert triggered is None and "not found" in note
    triggered, value, note = store_module.evaluate_condition(
        watch, asset=_asset(peg_type="peggedEUR", price=1.05)
    )
    assert triggered is None and "peggedUSD" in note
    triggered, value, note = store_module.evaluate_condition(watch, asset=_asset(price=None))
    assert triggered is None and "price quote unavailable" in note


def test_condition_text(store_module):
    assert store_module.condition_text(_watch(min_apy=5.0, max_apy=8.0)) == "APY between 5.00% and 8.00%"
    assert store_module.condition_text(_watch(min_apy=5.0, max_apy=None)) == "APY ≥ 5.00%"
    assert store_module.condition_text(_watch(min_apy=None, max_apy=3.0)) == "APY ≤ 3.00%"
    assert (
        store_module.condition_text(_watch(kind="peg", max_deviation_pct=1.5))
        == "|deviation| ≥ 1.50%"
    )
    assert (
        store_module.condition_text(_watch(kind="peg", max_deviation_pct=None))
        == "|deviation| ≥ 1.00%"
    )


# ── apply_result state machine ─────────────────────────────────────────────────


def test_apply_result_trigger_resolve_cycle(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        store_module.add_watch(
            conn, kind="apy", target="pool-1", label="Lido", min_apy=5.0, cooldown_minutes=60
        )
        watch = store_module.get_watch(conn, 1)

        alert = store_module.apply_result(
            conn, watch, True, 6.2, "lido STETH on Ethereum — APY 6.20%",
            repeat_alerts=False, now_ts=1000.0,
        )
        assert alert is not None
        assert alert["type"] == "triggered" and alert["kind"] == "apy" and alert["watch_id"] == 1
        assert alert["label"] == "Lido" and alert["value"] == 6.2
        assert alert["condition"] == "APY ≥ 5.00%" and alert["at"] == "1970-01-01T00:16:40Z"
        assert set(alert) == {
            "type", "kind", "watch_id", "target", "label", "value",
            "min_apy", "max_apy", "max_deviation_pct", "condition", "note", "at",
        }
        stored = store_module.get_watch(conn, 1)
        assert stored["state"] == 1 and stored["last_alert_kind"] == "triggered"
        assert stored["last_alert_at"] == 1000.0 and stored["last_value"] == 6.2

        # unchanged triggered: no repeat under default repeat_alerts=False
        second = store_module.apply_result(
            conn, stored, True, 6.4, "APY 6.40%", repeat_alerts=False, now_ts=2000.0
        )
        assert second is None
        stored = store_module.get_watch(conn, 1)
        assert stored["state"] == 1 and stored["last_alert_at"] == 1000.0
        assert stored["last_value"] == 6.4 and stored["last_checked_at"] == "1970-01-01T00:33:20Z"

        # resolves: alert once, state back to 0
        resolved = store_module.apply_result(
            conn, stored, False, 4.0, "APY 4.00%", repeat_alerts=False, now_ts=3000.0
        )
        assert resolved is not None and resolved["type"] == "resolved"
        stored = store_module.get_watch(conn, 1)
        assert stored["state"] == 0 and stored["last_alert_kind"] == "resolved"
        assert stored["last_alert_at"] == 3000.0

        # unchanged ok: nothing
        assert (
            store_module.apply_result(
                conn, stored, False, 4.1, "APY 4.10%", repeat_alerts=False, now_ts=4000.0
            )
            is None
        )
        # re-trigger is a fresh change
        again = store_module.apply_result(
            conn, store_module.get_watch(conn, 1), True, 5.5, "APY 5.50%",
            repeat_alerts=False, now_ts=5000.0,
        )
        assert again is not None and again["type"] == "triggered"


def test_apply_result_repeat_alerts_respect_cooldown(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        store_module.add_watch(
            conn, kind="apy", target="pool-1", min_apy=5.0, cooldown_minutes=60
        )
        watch = store_module.get_watch(conn, 1)
        first = store_module.apply_result(
            conn, watch, True, 6.0, "APY 6.00%", repeat_alerts=False, now_ts=1000.0
        )
        assert first["type"] == "triggered"
        watch = store_module.get_watch(conn, 1)

        # repeat enabled, but not yet past the 60-minute cooldown
        assert (
            store_module.apply_result(
                conn, watch, True, 6.0, "APY 6.00%", repeat_alerts=True, now_ts=1000.0 + 59 * 60
            )
            is None
        )
        watch = store_module.get_watch(conn, 1)
        assert watch["last_alert_at"] == 1000.0

        # past the cooldown: a still_triggered reminder, and last_alert_at advances
        reminder = store_module.apply_result(
            conn, watch, True, 6.1, "APY 6.10%", repeat_alerts=True, now_ts=1000.0 + 60 * 60
        )
        assert reminder is not None and reminder["type"] == "still_triggered"
        assert reminder["value"] == 6.1
        watch = store_module.get_watch(conn, 1)
        assert watch["last_alert_at"] == 1000.0 + 60 * 60
        assert watch["last_alert_kind"] == "still_triggered"

        # another cooldown window must pass before the next reminder
        assert (
            store_module.apply_result(
                conn, watch, True, 6.1, "APY 6.10%", repeat_alerts=True, now_ts=1000.0 + 61 * 60
            )
            is None
        )
        # with repeat_alerts false the same still-triggered state stays silent
        watch = store_module.get_watch(conn, 1)
        assert (
            store_module.apply_result(
                conn, watch, True, 6.1, "APY 6.10%", repeat_alerts=False, now_ts=1000.0 + 500 * 60
            )
            is None
        )


def test_apply_result_cooldown_zero_repeats_every_time(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        store_module.add_watch(
            conn, kind="apy", target="pool-1", min_apy=5.0, cooldown_minutes=0
        )
        watch = store_module.get_watch(conn, 1)
        store_module.apply_result(conn, watch, True, 6.0, "n", repeat_alerts=False, now_ts=100.0)
        watch = store_module.get_watch(conn, 1)
        reminder = store_module.apply_result(
            conn, watch, True, 6.0, "n", repeat_alerts=True, now_ts=100.0
        )
        assert reminder is not None and reminder["type"] == "still_triggered"


def test_apply_result_none_evaluation_keeps_state(store_module, tmp_path):
    with store_module.open_db(tmp_path) as conn:
        store_module.add_watch(conn, kind="peg", target="1", max_deviation_pct=1.0)
        watch = store_module.get_watch(conn, 1)
        store_module.apply_result(
            conn, watch, True, -1.5, "breach", repeat_alerts=False, now_ts=1000.0
        )
        watch = store_module.get_watch(conn, 1)
        result = store_module.apply_result(
            conn, watch, None, None, "stablecoin price quote unavailable",
            repeat_alerts=False, now_ts=2000.0,
        )
        assert result is None
        stored = store_module.get_watch(conn, 1)
        assert stored["state"] == 1  # still triggered
        assert stored["last_alert_at"] == 1000.0
        assert stored["last_value"] == -1.5
        assert stored["last_note"] == "stablecoin price quote unavailable"
        assert stored["last_checked_at"] == "1970-01-01T00:33:20Z"
