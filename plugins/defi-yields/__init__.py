"""DeFi Yields for Eva — keyless DeFiLlama yields, TVL, stablecoins and watch alerts.

Tools (toolset ``defi``): ``defi_yields``, ``defi_protocols``, ``defi_stablecoins``,
``defi_watch`` and ``defi_poll``. CLI: ``eva defi`` with ``yields``, ``tvl``,
``stablecoins``, ``watch``, ``poll`` and ``schedule``.

Data comes from three public, keyless DeFiLlama endpoints:

* ``https://yields.llama.fi/pools`` — yield pools with APY and TVL.
* ``https://api.llama.fi/protocols`` and ``https://api.llama.fi/protocol/{slug}`` —
  protocol TVL listing and per-protocol TVL history.
* ``https://stablecoins.llama.fi/stablecoins?includePrices=true`` — stablecoin
  supply, prices, previous day/week/month supply (flows) and peg data.

Every request uses Eva's HostPolicy-checked ``services.http.request``. Responses
are cached in one SQLite file under ``services.data_dir`` (``defi-yields.sqlite3``)
together with the watch list and alert state. No wallet keys, no signing, no
subprocesses, no telemetry. Data is DeFiLlama's and may be delayed or
incomplete. Not financial advice.
"""

from __future__ import annotations

import json
import logging
import math
from typing import Literal

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    Plugin,
    ToolCall,
    ToolError,
    ToolParams,
)
from pydantic import Field

from . import defillama, store

logger = logging.getLogger(__name__)
plugin = Plugin()

TOOLSET = "defi"
JOB_NAME = "defi-yields-poll"
MAX_TEXT_ALERTS = 50
DEFAULT_PEG_THRESHOLD_PCT = 1.0

# ── settings ───────────────────────────────────────────────────────────────────


def _raw_setting(services, key: str, default: object) -> object:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _bool_setting(services, key: str, default: bool) -> bool:
    value = _raw_setting(services, key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return default


def _int_setting(services, key: str, default: int, low: int, high: int) -> int:
    value = _raw_setting(services, key, default)
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _float_setting(services, key: str, default: float, low: float, high: float) -> float:
    value = _raw_setting(services, key, default)
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        number = default
    return max(low, min(high, number))


def _config(services) -> dict:
    return {
        "pools_cache_minutes": _int_setting(services, "pools_cache_minutes", 10, 0, 1440),
        "protocols_cache_minutes": _int_setting(services, "protocols_cache_minutes", 60, 0, 1440),
        "stablecoins_cache_minutes": _int_setting(services, "stablecoins_cache_minutes", 10, 0, 1440),
        "alert_cooldown_minutes": _int_setting(services, "alert_cooldown_minutes", 360, 0, 10080),
        "repeat_alerts": _bool_setting(services, "repeat_alerts", False),
        "default_peg_threshold_pct": _float_setting(
            services, "default_peg_threshold_pct", DEFAULT_PEG_THRESHOLD_PCT, 0.01, 100.0
        ),
        "request_timeout_seconds": _int_setting(services, "request_timeout_seconds", 30, 5, 120),
        "deliver": str(_raw_setting(services, "deliver", "") or "").strip(),
    }


# ── dataset loading with SQLite cache ──────────────────────────────────────────


def _load_dataset(services, cfg: dict, *, key: str, url: str, allow_ranges: bool, ttl_minutes: int, parser,
                  allow_stale: bool = True):
    """Fetch (or reuse cached) DeFiLlama data; falls back to a stale cache if a refresh fails.

    ``allow_stale=False`` forbids the stale fallback (used by the alert poller so a failed
    refresh is reported instead of silently evaluating alerts against old data).
    """
    now_ts = defillama.utcnow().timestamp()
    cached = None
    with store.open_db(services.data_dir) as conn:
        cached = store.cache_get(conn, key)
    if cached is not None and ttl_minutes > 0 and (now_ts - cached["fetched_at"]) < ttl_minutes * 60:
        try:
            return parser(json.loads(cached["body"])), cached["fetched_at"], False
        except (ValueError, defillama.FetchError):
            cached = None  # corrupt cache row: refetch below
    try:
        payload = defillama.fetch_json(
            services,
            url,
            timeout=float(cfg["request_timeout_seconds"]),
            allow_ranges=allow_ranges,
        )
        data = parser(payload)
    except defillama.FetchError:
        if allow_stale and cached is not None:
            try:
                return parser(json.loads(cached["body"])), cached["fetched_at"], True
            except (ValueError, defillama.FetchError):
                pass
        raise
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    with store.open_db(services.data_dir) as conn:
        store.cache_set(conn, key, url, now_ts, body)
    return data, now_ts, False


def _load_pools(services, cfg: dict, *, allow_stale: bool = True):
    return _load_dataset(
        services,
        cfg,
        key="pools",
        url=defillama.POOLS_URL,
        allow_ranges=True,
        ttl_minutes=cfg["pools_cache_minutes"],
        parser=defillama.parse_pools,
        allow_stale=allow_stale,
    )


def _load_protocols(services, cfg: dict):
    return _load_dataset(
        services,
        cfg,
        key="protocols",
        url=defillama.PROTOCOLS_URL,
        allow_ranges=True,
        ttl_minutes=cfg["protocols_cache_minutes"],
        parser=defillama.parse_protocols,
    )


def _load_stablecoins(services, cfg: dict, *, allow_stale: bool = True):
    return _load_dataset(
        services,
        cfg,
        key="stablecoins",
        url=defillama.STABLECOINS_URL,
        allow_ranges=False,
        ttl_minutes=cfg["stablecoins_cache_minutes"],
        parser=defillama.parse_stablecoins,
        allow_stale=allow_stale,
    )


def _load_protocol_history(services, cfg: dict, slug: str):
    return _load_dataset(
        services,
        cfg,
        key=f"protocol:{slug}",
        url=defillama.PROTOCOL_URL.format(slug=slug),
        allow_ranges=False,
        ttl_minutes=cfg["protocols_cache_minutes"],
        parser=lambda payload: defillama.parse_protocol_history(payload, slug),
    )


# ── queries (shared by tools and CLI) ──────────────────────────────────────────


def _clamp_int(value: object, default: int, low: int, high: int) -> int:
    try:
        number = int(value) if value is not None else default  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _finite(value: object, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number.")
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number.") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number.")
    return number


def _query_yields(
    services,
    cfg: dict,
    *,
    chain: str | None = None,
    project: str | None = None,
    symbol: str | None = None,
    min_tvl: float | None = 0.0,
    min_apy: float | None = None,
    max_apy: float | None = None,
    stablecoin_only: bool = False,
    include_outliers: bool = False,
    sort: str = "tvl",
    limit: int = 15,
) -> dict:
    floor_tvl = _finite(min_tvl, "min_tvl") or 0.0
    floor_apy = _finite(min_apy, "min_apy")
    ceil_apy = _finite(max_apy, "max_apy")
    if floor_apy is not None and ceil_apy is not None and floor_apy > ceil_apy:
        raise ValueError("min_apy cannot be greater than max_apy.")
    max_rows = _clamp_int(limit, 15, 1, 200)
    pools, fetched_at, stale = _load_pools(services, cfg)
    matched, rows = defillama.filter_pools(
        pools,
        chain=chain,
        project=project,
        symbol=symbol,
        min_tvl=max(0.0, floor_tvl),
        min_apy=floor_apy,
        max_apy=ceil_apy,
        stablecoin_only=bool(stablecoin_only),
        include_outliers=bool(include_outliers),
        sort=sort,
        limit=max_rows,
    )
    return {
        "pools": rows,
        "count": matched,
        "returned": len(rows),
        "filters": {
            "chain": (chain or None),
            "project": (project or None),
            "symbol": (symbol or None),
            "min_tvl": max(0.0, floor_tvl),
            "min_apy": floor_apy,
            "max_apy": ceil_apy,
            "stablecoin_only": bool(stablecoin_only),
            "include_outliers": bool(include_outliers),
            "sort": sort,
            "limit": max_rows,
        },
        "source": "DeFiLlama yields (yields.llama.fi/pools)",
        "fetched_at": store.iso_from_ts(fetched_at),
        "stale": stale,
    }


def _query_protocols(
    services,
    cfg: dict,
    *,
    chain: str | None = None,
    category: str | None = None,
    min_tvl: float | None = 0.0,
    sort: str = "tvl",
    limit: int = 15,
) -> dict:
    floor_tvl = _finite(min_tvl, "min_tvl") or 0.0
    max_rows = _clamp_int(limit, 15, 1, 200)
    protocols, fetched_at, stale = _load_protocols(services, cfg)
    matched, rows = defillama.filter_protocols(
        protocols,
        chain=chain,
        category=category,
        min_tvl=max(0.0, floor_tvl),
        sort=sort,
        limit=max_rows,
    )
    return {
        "protocols": rows,
        "count": matched,
        "returned": len(rows),
        "filters": {
            "chain": (chain or None),
            "category": (category or None),
            "min_tvl": max(0.0, floor_tvl),
            "sort": sort,
            "limit": max_rows,
        },
        "source": "DeFiLlama protocols (api.llama.fi/protocols)",
        "fetched_at": store.iso_from_ts(fetched_at),
        "stale": stale,
    }


def _query_protocol_history(services, cfg: dict, protocol: str | None, days: int = 90) -> dict:
    slug = defillama.valid_slug(protocol)
    if not slug:
        raise ValueError(
            "protocol must be a DeFiLlama protocol slug such as 'uniswap-v3' "
            "(letters, digits, '.', '_' or '-')."
        )
    window_days = _clamp_int(days, 90, 7, 3650)
    try:
        history, fetched_at, stale = _load_protocol_history(services, cfg, slug)
    except defillama.FetchError as exc:
        raise defillama.FetchError(f"Could not load TVL history for {slug!r}: {exc}") from exc
    window = defillama.window_history(history, days=window_days)
    window["source"] = "DeFiLlama protocol TVL (api.llama.fi/protocol/{slug})"
    window["fetched_at"] = store.iso_from_ts(fetched_at)
    window["stale"] = stale
    return window


def _query_stablecoins(
    services,
    cfg: dict,
    *,
    peg_type: str = "peggedUSD",
    symbol: str | None = None,
    min_supply_usd: float | None = 0.0,
    sort: str = "supply",
    limit: int = 20,
) -> dict:
    floor_supply = _finite(min_supply_usd, "min_supply_usd") or 0.0
    max_rows = _clamp_int(limit, 20, 1, 200)
    rows_all, fetched_at, stale = _load_stablecoins(services, cfg)
    matched, rows = defillama.filter_stablecoins(
        rows_all,
        peg_type=peg_type,
        symbol=symbol,
        min_supply_usd=max(0.0, floor_supply),
        sort=sort,
        limit=max_rows,
    )
    normalised_peg = defillama.normalise_peg_type(peg_type)
    return {
        "stablecoins": rows,
        "count": matched,
        "returned": len(rows),
        "filters": {
            "peg_type": normalised_peg or "all",
            "symbol": (symbol or None),
            "min_supply_usd": max(0.0, floor_supply),
            "sort": sort,
            "limit": max_rows,
        },
        "notes": [
            "peg_deviation_pct is (price - 1) * 100 for peggedUSD assets with a price quote; "
            "non-USD pegs report deviation_note instead because their USD price is not a deviation from their peg.",
            "flows compare current circulating supply with DeFiLlama's previous day/week/month figures, "
            "in the asset's peg units (USD for peggedUSD).",
        ],
        "source": "DeFiLlama stablecoins (stablecoins.llama.fi/stablecoins?includePrices=true)",
        "fetched_at": store.iso_from_ts(fetched_at),
        "stale": stale,
    }


# ── watches ────────────────────────────────────────────────────────────────────

_COOLDOWN_RANGE = (0, 10080)


def _public(watch: dict) -> dict:
    return store.public_watch(watch)


def _validate_cooldown(value: object, default: int) -> int:
    if value is None:
        return int(default)
    number = _clamp_int(value, default, *_COOLDOWN_RANGE)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if int(value) < _COOLDOWN_RANGE[0] or int(value) > _COOLDOWN_RANGE[1]:
            raise ValueError("cooldown_minutes must be between 0 and 10080.")
    return number


def _resolve_stablecoin(reference: str, rows: list[dict]) -> dict:
    """Find one stablecoin by numeric id or exact symbol; explain ambiguity."""
    ref = " ".join(str(reference or "").split())
    if not ref:
        raise ValueError("A stablecoin symbol or numeric id is required.")
    if ref.isdigit():
        match = next((row for row in rows if str(row.get("id")) == ref), None)
        if match is None:
            raise ValueError(f"No stablecoin with id {ref} in DeFiLlama's stablecoin list.")
        return match
    matches = [
        row for row in rows if str(row.get("symbol") or "").casefold() == ref.casefold()
    ]
    if not matches:
        raise ValueError(f"No stablecoin symbol matches {ref!r} in DeFiLlama's list.")
    if len(matches) > 1:
        candidates = ", ".join(
            f"{row['symbol']} (id {row['id']}, {row['peg_type']})" for row in matches[:6]
        )
        raise ValueError(
            f"Symbol {ref!r} is ambiguous: {candidates}. Use the numeric id with stablecoin=<id>."
        )
    return matches[0]


def _watch_add(
    services,
    cfg: dict,
    *,
    kind: str,
    pool: str | None = None,
    stablecoin: str | None = None,
    label: str | None = None,
    min_apy: float | None = None,
    max_apy: float | None = None,
    max_deviation_pct: float | None = None,
    cooldown_minutes: int | None = None,
) -> dict:
    kind = str(kind or "").strip().lower()
    if kind not in store.WATCH_KINDS:
        raise ValueError("kind must be 'apy' (yield pool) or 'peg' (stablecoin).")
    cooldown = _validate_cooldown(cooldown_minutes, cfg["alert_cooldown_minutes"])
    label_text = " ".join(str(label or "").split())
    with store.open_db(services.data_dir) as conn:
        if kind == "apy":
            if max_deviation_pct is not None:
                raise ValueError("max_deviation_pct applies to peg watches only.")
            target = " ".join(str(pool or "").split())
            if not target:
                raise ValueError(
                    "An apy watch needs pool=<pool id from defi_yields> (the `pool` field)."
                )
            if len(target) > 128 or any(ch.isspace() for ch in target):
                raise ValueError("pool must be a DeFiLlama pool id (no spaces).")
            floor_apy = _finite(min_apy, "min_apy")
            ceil_apy = _finite(max_apy, "max_apy")
            if floor_apy is None and ceil_apy is None:
                raise ValueError("An apy watch needs min_apy and/or max_apy.")
            if floor_apy is not None and ceil_apy is not None and floor_apy > ceil_apy:
                raise ValueError("min_apy cannot be greater than max_apy.")
            existing = store.find_watch(conn, "apy", target)
            if existing is not None:
                raise ValueError(
                    f"A pool APY watch for {target} already exists (watch_id {existing['id']}). "
                    "Use action=settings to change it."
                )
            raw = store.add_watch(
                conn,
                kind="apy",
                target=target,
                label=label_text,
                min_apy=floor_apy,
                max_apy=ceil_apy,
                cooldown_minutes=cooldown,
            )
            return {"action": "add", "watch": _public(raw)}

        if min_apy is not None or max_apy is not None:
            raise ValueError("min_apy/max_apy apply to apy watches only.")
        rows, _, _ = _load_stablecoins(services, cfg)
        asset = _resolve_stablecoin(stablecoin or "", rows)
        if asset.get("peg_type") != "peggedUSD":
            raise ValueError(
                f"Peg deviation alerts support peggedUSD stablecoins only; {asset['symbol']} is "
                f"{asset['peg_type']}, whose USD price is not a deviation from its own peg."
            )
        threshold = (
            cfg["default_peg_threshold_pct"]
            if max_deviation_pct is None
            else _finite(max_deviation_pct, "max_deviation_pct")
        )
        if threshold is None or not 0.01 <= float(threshold) <= 100.0:
            raise ValueError("max_deviation_pct must be between 0.01 and 100.")
        target = str(asset["id"])
        existing = store.find_watch(conn, "peg", target)
        if existing is not None:
            raise ValueError(
                f"A peg watch for {asset['symbol']} (id {target}) already exists "
                f"(watch_id {existing['id']}). Use action=settings to change it."
            )
        raw = store.add_watch(
            conn,
            kind="peg",
            target=target,
            label=label_text or f"{asset['name']} ({asset['symbol']})",
            max_deviation_pct=float(threshold),
            cooldown_minutes=cooldown,
        )
        return {"action": "add", "watch": _public(raw)}


def _watch_remove(
    services,
    *,
    watch_id: int | None = None,
    kind: str | None = None,
    pool: str | None = None,
    stablecoin: str | None = None,
) -> dict:
    with store.open_db(services.data_dir) as conn:
        raw: dict | None
        if watch_id is not None:
            raw = store.get_watch(conn, int(watch_id))
            if raw is None:
                raise ValueError(f"No watch with id {watch_id}.")
        else:
            kind_text = str(kind or "").strip().lower()
            if kind_text not in store.WATCH_KINDS:
                raise ValueError(
                    "remove needs watch_id, or kind ('apy'/'peg') plus pool/stablecoin."
                )
            if kind_text == "apy":
                target = " ".join(str(pool or "").split())
                if not target:
                    raise ValueError("remove kind=apy needs pool=<pool id>.")
            else:
                reference = " ".join(str(stablecoin or "").split())
                if not reference:
                    raise ValueError("remove kind=peg needs stablecoin=<symbol or id>.")
                if reference.isdigit():
                    target = reference
                else:
                    cfg = _config(services)
                    rows, _, _ = _load_stablecoins(services, cfg)
                    target = str(_resolve_stablecoin(reference, rows)["id"])
            raw = store.find_watch(conn, kind_text, target)
            if raw is None:
                raise ValueError(f"No {kind_text} watch matches target {target!r}.")
        removed = store.remove_watch(conn, int(raw["id"]))
        if removed is None:  # pragma: no cover - guarded above
            raise ValueError(f"No watch with id {raw['id']}.")
        return {"action": "remove", "removed": _public(removed)}


def _watch_settings(services, watch_id: int, changes: dict) -> dict:
    if not changes:
        raise ValueError(
            "Nothing to update: pass min_apy, max_apy, max_deviation_pct, "
            "cooldown_minutes, enabled or label."
        )
    with store.open_db(services.data_dir) as conn:
        raw = store.get_watch(conn, int(watch_id))
        if raw is None:
            raise ValueError(f"No watch with id {watch_id}.")
        kind = raw["kind"]
        updates: dict = {}
        reset_state = False
        if "label" in changes:
            updates["label"] = " ".join(str(changes["label"] or "").split())
        if "enabled" in changes:
            enabled = bool(changes["enabled"])
            updates["enabled"] = 1 if enabled else 0
            if enabled and not raw["enabled"]:
                reset_state = True  # re-enabling evaluates fresh on the next poll
        if "cooldown_minutes" in changes:
            updates["cooldown_minutes"] = _validate_cooldown(
                changes["cooldown_minutes"], raw["cooldown_minutes"]
            )
        if kind == "apy":
            if "max_deviation_pct" in changes:
                raise ValueError("max_deviation_pct applies to peg watches only.")
            floor_apy = raw.get("min_apy")
            ceil_apy = raw.get("max_apy")
            if "min_apy" in changes:
                floor_apy = _finite(changes["min_apy"], "min_apy")
                updates["min_apy"] = floor_apy
            if "max_apy" in changes:
                ceil_apy = _finite(changes["max_apy"], "max_apy")
                updates["max_apy"] = ceil_apy
            if floor_apy is None and ceil_apy is None:
                raise ValueError("An apy watch needs min_apy and/or max_apy.")
            if floor_apy is not None and ceil_apy is not None and floor_apy > ceil_apy:
                raise ValueError("min_apy cannot be greater than max_apy.")
            if "min_apy" in changes or "max_apy" in changes:
                reset_state = True
        else:
            if "min_apy" in changes or "max_apy" in changes:
                raise ValueError("min_apy/max_apy apply to apy watches only.")
            if "max_deviation_pct" in changes:
                threshold = _finite(changes["max_deviation_pct"], "max_deviation_pct")
                if threshold is None or not 0.01 <= threshold <= 100.0:
                    raise ValueError("max_deviation_pct must be between 0.01 and 100.")
                updates["max_deviation_pct"] = threshold
                reset_state = True
        if reset_state:
            updates["state"] = 0
            updates["last_alert_kind"] = None
            updates["last_alert_at"] = None
        updated = store.update_watch(conn, int(watch_id), updates)
        return {"action": "settings", "watch": _public(updated)}


def _watch_list(services, cfg: dict) -> dict:
    with store.open_db(services.data_dir) as conn:
        watches = store.list_watches(conn)
    return {
        "watches": watches,
        "count": len(watches),
        "settings": {
            "alert_cooldown_minutes": cfg["alert_cooldown_minutes"],
            "repeat_alerts": cfg["repeat_alerts"],
            "default_peg_threshold_pct": cfg["default_peg_threshold_pct"],
        },
    }


# ── polling ────────────────────────────────────────────────────────────────────

_ALERT_LABELS = {
    "triggered": "TRIGGERED",
    "resolved": "RESOLVED",
    "still_triggered": "STILL TRIGGERED",
}


def _alert_message(alert: dict) -> str:
    title = alert.get("label") or f"watch #{alert['watch_id']}"
    if alert["type"] == "triggered":
        verb = "met"
    elif alert["type"] == "resolved":
        verb = "no longer met"
    else:
        verb = "still meets"
    return f"{title} — {alert['note']} — {verb} condition: {alert['condition']}"


def _render_alert_text(alerts: list[dict]) -> str:
    if not alerts:
        return ""
    counts = {
        "triggered": sum(1 for a in alerts if a["type"] == "triggered"),
        "resolved": sum(1 for a in alerts if a["type"] == "resolved"),
        "still_triggered": sum(1 for a in alerts if a["type"] == "still_triggered"),
    }
    parts = [f"{counts['triggered']} triggered", f"{counts['resolved']} resolved"]
    if counts["still_triggered"]:
        parts.append(f"{counts['still_triggered']} still triggered")
    lines = [f"DeFi watch: {len(alerts)} alert(s) ({', '.join(parts)})"]
    for alert in alerts[:MAX_TEXT_ALERTS]:
        lines.append(
            f"- [{_ALERT_LABELS.get(alert['type'], alert['type'].upper())}] "
            f"{alert['kind'].upper()} {_alert_message(alert)}"
        )
    if len(alerts) > MAX_TEXT_ALERTS:
        lines.append(f"...and {len(alerts) - MAX_TEXT_ALERTS} more.")
    return "\n".join(lines)


def _run_poll(services, *, deliver_text: bool = False) -> dict:
    """Evaluate every enabled watch against fresh (or cached) DeFiLlama data.

    Only changed conditions produce alerts: false→true (``triggered``) and
    true→false (``resolved``). A watch that stays triggered produces nothing
    unless the ``repeat_alerts`` setting is true and its cooldown has elapsed,
    in which case a ``still_triggered`` reminder is emitted.
    """
    cfg = _config(services)
    now_ts = defillama.utcnow().timestamp()
    with store.open_db(services.data_dir) as conn:
        watches = store.fetch_watches(conn, enabled_only=True)
    errors: list[dict] = []
    skipped: list[dict] = []
    alerts: list[dict] = []
    pools_by_id: dict[str, dict] = {}
    stable_by_id: dict[str, dict] = {}
    need_pools = any(watch["kind"] == "apy" for watch in watches)
    need_stables = any(watch["kind"] == "peg" for watch in watches)
    got_pools = False
    got_stables = False
    if need_pools:
        try:
            pools, _, _ = _load_pools(services, cfg, allow_stale=False)
            pools_by_id = {pool["pool"]: pool for pool in pools}
            got_pools = True
        except defillama.FetchError as exc:
            errors.append({"dataset": "pools", "error": str(exc)})
    if need_stables:
        try:
            rows, _, _ = _load_stablecoins(services, cfg, allow_stale=False)
            stable_by_id = {row["id"]: row for row in rows}
            got_stables = True
        except defillama.FetchError as exc:
            errors.append({"dataset": "stablecoins", "error": str(exc)})

    checked = 0
    with store.open_db(services.data_dir) as conn:
        for watch in watches:
            if watch["kind"] == "apy":
                if not got_pools:
                    continue
                triggered, value, note = store.evaluate_condition(
                    watch, pool=pools_by_id.get(watch["target"])
                )
            else:
                if not got_stables:
                    continue
                triggered, value, note = store.evaluate_condition(
                    watch, asset=stable_by_id.get(watch["target"])
                )
            if triggered is None:
                store.apply_result(
                    conn, watch, None, None, note, repeat_alerts=cfg["repeat_alerts"], now_ts=now_ts
                )
                skipped.append({"watch_id": watch["id"], "reason": note})
                continue
            checked += 1
            alert = store.apply_result(
                conn,
                watch,
                triggered,
                value,
                note,
                repeat_alerts=cfg["repeat_alerts"],
                now_ts=now_ts,
            )
            if alert is not None:
                alert["message"] = _alert_message(alert)
                alerts.append(alert)
        conn.commit()
    result = {
        "watches": len(watches),
        "checked": checked,
        "alerts": alerts,
        "errors": errors,
        "skipped": skipped,
    }
    if deliver_text:
        result["text"] = _render_alert_text(alerts)
    return result


# ── tool inputs ────────────────────────────────────────────────────────────────


class YieldsArgs(ToolParams, extra="ignore"):
    chain: str | None = Field(
        default=None, description="Only pools on this chain, e.g. Ethereum, Arbitrum, Base (case-insensitive)"
    )
    project: str | None = Field(
        default=None, description="Only this DeFiLlama project slug, e.g. aave-v3, lido, morpho-blue"
    )
    symbol: str | None = Field(
        default=None, description="Only this exact pool symbol, e.g. USDC or USDC-WETH (case-insensitive)"
    )
    min_tvl: float = Field(default=0.0, description="Minimum pool TVL in USD (default 0)")
    min_apy: float | None = Field(
        default=None, description="Minimum current APY in percent; pools without an APY are excluded"
    )
    max_apy: float | None = Field(
        default=None, description="Maximum current APY in percent; pools without an APY are excluded"
    )
    stablecoin_only: bool = Field(default=False, description="Only stablecoin pools")
    include_outliers: bool = Field(
        default=False, description="Include pools DeFiLlama flags as APY outliers (excluded by default)"
    )
    sort: Literal["tvl", "apy", "apy_base", "apy_reward", "apy_mean_30d"] = Field(
        default="tvl", description="Sort key, highest first: tvl, apy, apy_base, apy_reward or apy_mean_30d"
    )
    limit: int = Field(default=15, description="Pools to return (1-200)")


class ProtocolsArgs(ToolParams, extra="ignore"):
    action: Literal["list", "history"] = Field(
        default="list", description="'list' protocols by TVL, or 'history' for one protocol slug"
    )
    protocol: str | None = Field(
        default=None, description="Protocol slug for action=history, e.g. uniswap-v3, lido-liquid-staking, aave-v3"
    )
    chain: str | None = Field(
        default=None, description="list: only protocols with TVL on this chain (case-insensitive)"
    )
    category: str | None = Field(
        default=None, description="list: only this category, e.g. Lending, Dexs, Liquid Staking, CDP"
    )
    min_tvl: float = Field(default=0.0, description="list: minimum TVL in USD (default 0)")
    sort: Literal["tvl", "change_1d", "change_7d"] = Field(
        default="tvl", description="list: sort key, highest first: tvl, change_1d or change_7d"
    )
    limit: int = Field(default=15, description="list: protocols to return (1-200)")
    days: int = Field(default=90, description="history: days of TVL points to return (7-3650)")


class StablecoinsArgs(ToolParams, extra="ignore"):
    peg_type: str = Field(
        default="peggedUSD",
        description="Peg filter: peggedUSD (default), any DeFiLlama pegType such as peggedEUR, or 'all'",
    )
    symbol: str | None = Field(
        default=None, description="Only this exact stablecoin symbol (case-insensitive), e.g. USDT"
    )
    min_supply_usd: float = Field(
        default=0.0,
        description="Minimum circulating supply in USD; assets without a price quote are excluded when > 0",
    )
    sort: Literal["supply", "deviation", "flow_1d", "flow_7d", "flow_30d"] = Field(
        default="supply",
        description="Sort key, highest first: supply, deviation (absolute), or 1d/7d/30d flow",
    )
    limit: int = Field(default=20, description="Stablecoins to return (1-200)")


class WatchArgs(ToolParams, extra="ignore"):
    action: Literal["list", "add", "remove", "settings"] = Field(
        default="list", description="list watches, add a watch, remove a watch, or change a watch's settings"
    )
    kind: Literal["apy", "peg"] | None = Field(
        default=None,
        description="add: 'apy' for a yield pool APY band, 'peg' for a USD stablecoin peg deviation; optional with remove",
    )
    pool: str | None = Field(default=None, description="add kind=apy: DeFiLlama pool id from defi_yields; remove kind=apy target")
    stablecoin: str | None = Field(
        default=None, description="add kind=peg: stablecoin symbol (USDT) or numeric DeFiLlama id; remove kind=peg target"
    )
    label: str | None = Field(default=None, description="Optional display label; settings: change it")
    min_apy: float | None = Field(default=None, description="APY watch lower bound in percent (inclusive)")
    max_apy: float | None = Field(default=None, description="APY watch upper bound in percent (inclusive)")
    max_deviation_pct: float | None = Field(
        default=None,
        description="Peg watch threshold in percent: alert when |price - $1| reaches this (default from default_peg_threshold_pct)",
    )
    cooldown_minutes: int | None = Field(
        default=None, description="Minutes between repeat reminders for this watch (0-10080)"
    )
    enabled: bool | None = Field(default=None, description="settings: enable or disable the watch")
    watch_id: int | None = Field(default=None, description="Watch id for remove or settings")


class PollArgs(ToolParams, extra="ignore"):
    deliver_text: bool = Field(
        default=False,
        description="Include `text`: alert lines for changed watches (empty string when nothing changed)",
    )


# ── tools ──────────────────────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="🌾", summary="DeFi yield pools from DeFiLlama with TVL/APY/stablecoin filters")
def defi_yields(ctx: ToolCall, args: YieldsArgs) -> dict | ToolError:
    """List DeFi yield pools from DeFiLlama's yields API (yields.llama.fi/pools).
    Filter by `chain`, `project` (DeFiLlama slug such as aave-v3), `symbol`,
    `min_tvl` (USD), `min_apy`/`max_apy` (percent, inclusive), `stablecoin_only`
    and `include_outliers` (DeFiLlama's anomalous-APY flag; excluded by default).
    Sort highest-first by `sort` (tvl, apy, apy_base, apy_reward, apy_mean_30d)
    and cap with `limit` (1-200). Each pool has pool (id), chain, project,
    symbol, pool_meta, tvl_usd, apy, apy_base, apy_reward, apy_mean_30d,
    apy_pct_7d, stablecoin, il_risk, exposure, outlier and predicted_class.
    Use the `pool` id as the target of a defi_watch apy watch. Responses are
    cached briefly (pools_cache_minutes) and are DeFiLlama data, not advice."""
    services = ctx.services
    try:
        return _query_yields(
            services,
            _config(services),
            chain=args.chain,
            project=args.project,
            symbol=args.symbol,
            min_tvl=args.min_tvl,
            min_apy=args.min_apy,
            max_apy=args.max_apy,
            stablecoin_only=bool(args.stablecoin_only),
            include_outliers=bool(args.include_outliers),
            sort=args.sort,
            limit=args.limit,
        )
    except ValueError as exc:
        return ToolError(str(exc))
    except defillama.FetchError as exc:
        return ToolError(str(exc))
    except Exception as exc:
        return ToolError(f"defi-yields: {exc}")


@plugin.tool(toolset=TOOLSET, emoji="🏦", summary="Protocol TVL listing or one protocol's TVL history from DeFiLlama")
def defi_protocols(ctx: ToolCall, args: ProtocolsArgs) -> dict | ToolError:
    """DeFi protocol TVL from DeFiLlama. `action=list` (default) lists protocols
    from api.llama.fi/protocols, filterable by `chain` (a chain in the
    protocol's chain list), `category` (Lending, Dexs, Liquid Staking, CDP,
    ...), `min_tvl` (USD), sorted highest-first by `sort` (tvl, change_1d,
    change_7d) with `limit` (1-200). `action=history` needs `protocol`, a
    DeFiLlama slug such as uniswap-v3 or lido-liquid-staking; it returns
    current_tvl_usd, change_pct for 1d/7d/30d/90d, chain_tvls and daily TVL
    `points` for the last `days` days (7-3650). Very large protocol payloads
    (for example aave) can exceed Eva's 10 MiB HTTP response cap; those
    history calls return a clear error instead of partial data."""
    services = ctx.services
    cfg = _config(services)
    try:
        if args.action == "history":
            if not args.protocol:
                return ToolError("defi_protocols action=history needs a protocol slug, e.g. uniswap-v3.")
            return _query_protocol_history(services, cfg, args.protocol, days=args.days)
        return _query_protocols(
            services,
            cfg,
            chain=args.chain,
            category=args.category,
            min_tvl=args.min_tvl,
            sort=args.sort,
            limit=args.limit,
        )
    except ValueError as exc:
        return ToolError(str(exc))
    except defillama.FetchError as exc:
        return ToolError(str(exc))
    except Exception as exc:
        return ToolError(f"defi-yields protocols failed: {exc}")


@plugin.tool(toolset=TOOLSET, emoji="💵", summary="Stablecoin list with peg deviation and 1d/7d/30d supply flows")
def defi_stablecoins(ctx: ToolCall, args: StablecoinsArgs) -> dict | ToolError:
    """List stablecoins from DeFiLlama with price, circulating supply,
    peg deviation and flows. `peg_type` defaults to peggedUSD; pass another
    DeFiLlama pegType (peggedEUR, ...) or 'all'. Each row has id, name, symbol,
    peg_type, peg_mechanism, price (USD), circulating (in peg units),
    circulating_usd (circulating * price when a quote exists), peg_deviation_pct
    ((price - 1) * 100, computed for peggedUSD assets only; null otherwise with
    deviation_note explaining why), flows for day/week/month (absolute and
    percent change vs DeFiLlama's previous day/week/month supply) and
    chain_count. Filter by `symbol`, `min_supply_usd`, sort highest-first by
    supply, deviation (absolute), flow_1d, flow_7d or flow_30d, and cap with
    `limit` (1-200). Not financial advice."""
    services = ctx.services
    try:
        return _query_stablecoins(
            services,
            _config(services),
            peg_type=args.peg_type,
            symbol=args.symbol,
            min_supply_usd=args.min_supply_usd,
            sort=args.sort,
            limit=args.limit,
        )
    except ValueError as exc:
        return ToolError(str(exc))
    except defillama.FetchError as exc:
        return ToolError(str(exc))
    except Exception as exc:
        return ToolError(f"defi-yields stablecoins failed: {exc}")


@plugin.tool(toolset=TOOLSET, emoji="👀", summary="Manage DeFi watch alerts for pool APY bands and stablecoin peg deviation")
def defi_watch(ctx: ToolCall, args: WatchArgs) -> dict | ToolError:
    """Maintain the persistent DeFi watch list used by defi_poll. Watches live
    in the plugin's SQLite database and survive restarts.

    `action=list` returns watches (id, kind, target, label, thresholds, state
    ok/triggered, last_value, last_alert_kind, last_alert_at, last_checked_at,
    last_note) and the default alert settings.

    `action=add` with `kind="apy"` needs `pool` (the pool id from defi_yields)
    and `min_apy` and/or `max_apy` (percent, inclusive); the watch triggers when
    the pool's APY is inside the band. `kind="peg"` needs `stablecoin` (symbol
    like USDT or numeric DeFiLlama id); `max_deviation_pct` defaults to the
    default_peg_threshold_pct setting (1.0) and triggers when |price - $1| is at
    least that; only peggedUSD stablecoins are supported. Optional `label` and
    `cooldown_minutes` (0-10080, default from alert_cooldown_minutes).

    `action=settings` needs `watch_id` plus one or more of `min_apy`, `max_apy`,
    `max_deviation_pct`, `cooldown_minutes`, `enabled` or `label`; threshold
    changes reset the watch so the next poll evaluates fresh.

    `action=remove` takes `watch_id`, or `kind` plus `pool`/`stablecoin`.
    `defi_poll` reports only changed states (triggered/resolved); repeat
    reminders for still-triggered watches need repeat_alerts=true."""
    services = ctx.services
    cfg = _config(services)
    action = str(args.action or "list").strip().lower()
    try:
        if action == "list":
            return _watch_list(services, cfg)
        if action == "add":
            if not args.kind:
                return ToolError("defi_watch add needs kind: 'apy' or 'peg'.")
            return _watch_add(
                services,
                cfg,
                kind=args.kind,
                pool=args.pool,
                stablecoin=args.stablecoin,
                label=args.label,
                min_apy=args.min_apy,
                max_apy=args.max_apy,
                max_deviation_pct=args.max_deviation_pct,
                cooldown_minutes=args.cooldown_minutes,
            )
        if action == "remove":
            return _watch_remove(
                services,
                watch_id=args.watch_id,
                kind=args.kind,
                pool=args.pool,
                stablecoin=args.stablecoin,
            )
        if action == "settings":
            if args.watch_id is None:
                return ToolError("defi_watch settings needs watch_id.")
            changes: dict = {}
            for name in (
                "label",
                "enabled",
                "cooldown_minutes",
                "min_apy",
                "max_apy",
                "max_deviation_pct",
            ):
                value = getattr(args, name)
                if value is not None:
                    changes[name] = value
            return _watch_settings(services, int(args.watch_id), changes)
    except ValueError as exc:
        return ToolError(str(exc))
    except defillama.FetchError as exc:
        return ToolError(str(exc))
    except Exception as exc:
        return ToolError(f"defi-yields watch {action} failed: {exc}")
    return ToolError("unknown action")


@plugin.tool(toolset=TOOLSET, emoji="📡", summary="Poll DeFi watches and return only changed APY/peg alerts")
def defi_poll(ctx: ToolCall, args: PollArgs) -> dict | ToolError:
    """Evaluate every enabled defi watch against DeFiLlama data and return only
    changed alerts. A watch that becomes true is reported once as `triggered`;
    one that stops being true is reported once as `resolved`. A watch that
    stays triggered is silent unless the repeat_alerts setting is true and its
    cooldown has elapsed (then `still_triggered`). Each alert has type, kind,
    watch_id, target, label, value, thresholds, condition, note, at and
    message. The result has watches (enabled count), checked (evaluated),
    alerts, errors (a dataset that failed to load; other watches still run),
    skipped (watches that could not be evaluated, with a reason) and, with
    deliver_text=true, `text`: one header line and one line per alert, empty
    when nothing changed. Fetched data is cached (10/60/10 min by default)."""
    services = ctx.services
    try:
        return _run_poll(services, deliver_text=bool(args.deliver_text))
    except Exception as exc:
        return ToolError(f"defi-yields poll failed: {exc}")


# ── CLI formatting ─────────────────────────────────────────────────────────────

_STALE_SUFFIX = " — stale cache"


def _fmt_usd(value: float | None) -> str:
    if value is None:
        return "—"
    magnitude = abs(float(value))
    if magnitude >= 1e12:
        return f"${value / 1e12:,.2f}T"
    if magnitude >= 1e9:
        return f"${value / 1e9:,.2f}B"
    if magnitude >= 1e6:
        return f"${value / 1e6:,.2f}M"
    if magnitude >= 1e3:
        return f"${value / 1e3:,.1f}K"
    return f"${value:,.2f}"


def _fmt_usd_signed(value: float | None) -> str:
    if value is None:
        return "—"
    sign = "+" if value >= 0 else "-"
    return sign + _fmt_usd(abs(float(value)))


def _fmt_pct(value: float | None, *, signed: bool = False) -> str:
    if value is None:
        return "—"
    return f"{value:+.2f}%" if signed else f"{value:.2f}%"


def _fmt_price(value: float | None) -> str:
    if value is None:
        return "—"
    return "$" + format(float(value), ".6g")


def _source_line(result: dict) -> str:
    fetched = result.get("fetched_at") or "unknown time"
    suffix = _STALE_SUFFIX if result.get("stale") else ""
    return f"{result.get('source', 'DeFiLlama')}; fetched {fetched}{suffix}"


def _format_pool_line(index: int, pool: dict) -> str:
    meta = f" ({pool['pool_meta']})" if pool.get("pool_meta") else ""
    flags: list[str] = []
    if pool.get("stablecoin"):
        flags.append("stable")
    if pool.get("il_risk") == "yes":
        flags.append("IL risk")
    if pool.get("outlier"):
        flags.append("outlier")
    flag_text = f"  [{', '.join(flags)}]" if flags else ""
    return (
        f"{index:>2}. {pool.get('project', '?')} {pool.get('symbol', '?')}{meta} on {pool.get('chain', '?')}  "
        f"TVL {_fmt_usd(pool.get('tvl_usd'))}  APY {_fmt_pct(pool.get('apy'))} "
        f"(base {_fmt_pct(pool.get('apy_base'))}, reward {_fmt_pct(pool.get('apy_reward'))})  "
        f"30d {_fmt_pct(pool.get('apy_mean_30d'))}{flag_text}\n"
        f"    pool {pool.get('pool', '')}"
    )


def _format_protocol_line(index: int, row: dict) -> str:
    chains = row.get("chains") or []
    return (
        f"{index:>2}. {row.get('name', '?')} ({row.get('protocol', '?')})  "
        f"[{row.get('category') or '—'}]  TVL {_fmt_usd(row.get('tvl_usd'))}  "
        f"1d {_fmt_pct(row.get('change_1d_pct'), signed=True)}  "
        f"7d {_fmt_pct(row.get('change_7d_pct'), signed=True)}  "
        f"{len(chains)} chain(s)"
    )


def _format_stablecoin_line(index: int, row: dict) -> str:
    deviation = row.get("peg_deviation_pct")
    dev_text = (
        f"{deviation:+.2f}%" if deviation is not None else (row.get("deviation_note") or "—")
    )
    flows = row.get("flows") or {}

    def flow_text(key: str) -> str:
        flow = flows.get(key) or {}
        if flow.get("abs") is None:
            return "—"
        text = _fmt_usd_signed(flow.get("abs"))
        if flow.get("pct") is not None:
            text += f" ({flow['pct']:+.2f}%)"
        return text

    return (
        f"{index:>2}. {row.get('symbol', '?')} — {row.get('name', '?')}  "
        f"price {_fmt_price(row.get('price'))}  deviation {dev_text}  "
        f"supply {_fmt_usd(row.get('circulating_usd'))}  "
        f"flows 1d {flow_text('day')}, 7d {flow_text('week')}, 30d {flow_text('month')}  "
        f"[{row.get('peg_type', '?')}, {row.get('chain_count', 0)} chain(s)]"
    )


def _format_watch_line(watch: dict) -> str:
    state = watch.get("state", "ok")
    enabled = "enabled" if watch.get("enabled") else "disabled"
    if watch.get("kind") == "apy":
        condition = (
            f"min {_fmt_pct(watch.get('min_apy'))} max {_fmt_pct(watch.get('max_apy'))}"
        )
        target = f"pool {watch.get('target')}"
    else:
        threshold = watch.get("max_deviation_pct")
        condition = f"max deviation {_fmt_pct(threshold if threshold is not None else 1.0)}"
        target = f"stablecoin id {watch.get('target')}"
    label = f'  label "{watch["label"]}"' if watch.get("label") else ""
    last = (
        f"  last {_fmt_pct(watch.get('last_value'), signed=watch.get('kind') == 'peg')}"
        if watch.get("last_value") is not None
        else ""
    )
    alert = f"  last alert {watch['last_alert_kind']} at {watch['last_alert_at']}" if watch.get("last_alert_kind") else ""
    return (
        f"[{watch.get('id')}] {watch.get('kind')}  {target}{label}  {condition}  "
        f"state {state}{last}  cooldown {watch.get('cooldown_minutes', 0)}m  {enabled}{alert}"
    )


def _format_history(history: dict) -> str:
    lines = [
        f"{history.get('name') or history.get('protocol')} ({history.get('protocol')}) — DeFiLlama protocol TVL"
        + (f"  [{history.get('category')}]" if history.get("category") else "")
    ]
    if history.get("stale"):
        lines.append("(stale cache)")
    lines.append(f"Current TVL: {_fmt_usd(history.get('current_tvl_usd'))}")
    changes = history.get("change_pct") or {}
    lines.append(
        "Change: "
        + "  ".join(
            f"{label} {_fmt_pct(changes.get(label), signed=True)}"
            for label in ("1d", "7d", "30d", "90d")
        )
    )
    chain_tvls = history.get("chain_tvls") or []
    if chain_tvls:
        shown = ", ".join(f"{row['chain']} {_fmt_usd(row['tvl_usd'])}" for row in chain_tvls[:8])
        if len(chain_tvls) > 8:
            shown += f", … (+{len(chain_tvls) - 8} more)"
        lines.append(f"Chains: {shown}")
    points = history.get("points") or []
    lines.append(
        f"TVL history (last {history.get('days', 90)} day(s), {len(points)} point(s)):"
    )
    if not points:
        lines.append("  (no TVL points)")
    elif len(points) <= 12:
        lines.extend(f"  {point['date']}  {_fmt_usd(point['tvl_usd'])}" for point in points)
    else:
        step = (len(points) - 1) / 11
        indexes = sorted({round(index * step) for index in range(12)})
        lines.extend(
            f"  {points[index]['date']}  {_fmt_usd(points[index]['tvl_usd'])}"
            for index in indexes
        )
        lines.append(f"  (sampled {len(indexes)} of {len(points)} points)")
    lines.append(_source_line(history))
    return "\n".join(lines)


# ── CLI ────────────────────────────────────────────────────────────────────────


@plugin.cli_command(
    "defi",
    "DeFiLlama yields, protocol TVL, stablecoins and watch alerts",
)
def defi_cli(ctx: CliContext, args) -> CliResult:
    return CliResult(
        "DeFi Yields — keyless DeFiLlama yield pools, protocol TVL, stablecoins and watch alerts.\n"
        "Subcommands: yields, tvl, stablecoins, watch, poll, schedule.\n"
        "Run `eva defi <subcommand> --help` for options."
    )


@plugin.cli_command(
    "defi yields",
    "List DeFi yield pools with TVL, APY, stablecoin and outlier filters",
    arguments=(
        CliArgument("--chain", help="Only this chain (e.g. Ethereum, Arbitrum, Base)"),
        CliArgument("--project", help="Only this DeFiLlama project slug (e.g. aave-v3, lido)"),
        CliArgument("--symbol", help="Only this exact pool symbol (e.g. USDC)"),
        CliArgument("--min-tvl", kind=float, help="Minimum TVL in USD"),
        CliArgument("--min-apy", kind=float, help="Minimum APY in percent"),
        CliArgument("--max-apy", kind=float, help="Maximum APY in percent"),
        CliArgument("--stable", flag=True, help="Only stablecoin pools"),
        CliArgument("--include-outliers", flag=True, help="Include pools DeFiLlama flags as outliers"),
        CliArgument("--sort", choices=defillama.POOL_SORTS, default="tvl", help="Sort key, highest first"),
        CliArgument("--limit", kind=int, default=15, help="Pools to show (1-200, default 15)"),
    ),
)
def defi_yields_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    try:
        result = _query_yields(
            services,
            _config(services),
            chain=args.get("chain"),
            project=args.get("project"),
            symbol=args.get("symbol"),
            min_tvl=args.get("min_tvl") or 0.0,
            min_apy=args.get("min_apy"),
            max_apy=args.get("max_apy"),
            stablecoin_only=bool(args.get("stable")),
            include_outliers=bool(args.get("include_outliers")),
            sort=args.get("sort") or "tvl",
            limit=args.get("limit") if args.get("limit") is not None else 15,
        )
    except (ValueError, defillama.FetchError) as exc:
        return CliResult(str(exc), 1)
    except Exception as exc:
        return CliResult(f"defi-yields: {exc}", 1)
    if not result["pools"]:
        return CliResult("No yield pools match those filters.")
    lines = [
        f"DeFi yield pools — {result['returned']} shown of {result['count']} matched "
        f"({_source_line(result)})"
    ]
    lines.extend(
        _format_pool_line(index, pool) for index, pool in enumerate(result["pools"], 1)
    )
    return CliResult("\n".join(lines))


@plugin.cli_command(
    "defi tvl",
    "List protocol TVL or show one protocol's TVL history",
    arguments=(
        CliArgument("--protocol", help="Protocol slug for history (e.g. uniswap-v3)"),
        CliArgument("--chain", help="Only protocols with TVL on this chain"),
        CliArgument("--category", help="Only this category (e.g. Lending, Dexs)"),
        CliArgument("--min-tvl", kind=float, help="Minimum TVL in USD"),
        CliArgument("--sort", choices=defillama.PROTOCOL_SORTS, default="tvl", help="Sort key, highest first"),
        CliArgument("--limit", kind=int, default=15, help="Protocols to show (1-200, default 15)"),
        CliArgument("--days", kind=int, default=90, help="History days (7-3650, default 90)"),
    ),
)
def defi_tvl_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    cfg = _config(services)
    try:
        if args.get("protocol"):
            history = _query_protocol_history(
                services, cfg, args.get("protocol"), days=args.get("days") or 90
            )
            return CliResult(_format_history(history))
        result = _query_protocols(
            services,
            cfg,
            chain=args.get("chain"),
            category=args.get("category"),
            min_tvl=args.get("min_tvl") or 0.0,
            sort=args.get("sort") or "tvl",
            limit=args.get("limit") if args.get("limit") is not None else 15,
        )
    except (ValueError, defillama.FetchError) as exc:
        return CliResult(str(exc), 1)
    except Exception as exc:
        return CliResult(f"defi-yields tvl failed: {exc}", 1)
    if not result["protocols"]:
        return CliResult("No protocols match those filters.")
    lines = [
        f"DeFi protocol TVL — {result['returned']} shown of {result['count']} matched "
        f"({_source_line(result)})"
    ]
    lines.extend(
        _format_protocol_line(index, row) for index, row in enumerate(result["protocols"], 1)
    )
    return CliResult("\n".join(lines))


@plugin.cli_command(
    "defi stablecoins",
    "List stablecoins with peg deviation and 1d/7d/30d supply flows",
    arguments=(
        CliArgument("--peg", default="peggedUSD", help="Peg type: peggedUSD, peggedEUR, ... or all"),
        CliArgument("--symbol", help="Only this exact symbol (e.g. USDT)"),
        CliArgument("--min-supply", kind=float, help="Minimum circulating supply in USD"),
        CliArgument("--sort", choices=defillama.STABLECOIN_SORTS, default="supply", help="Sort key, highest first"),
        CliArgument("--limit", kind=int, default=20, help="Stablecoins to show (1-200, default 20)"),
    ),
)
def defi_stablecoins_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    try:
        result = _query_stablecoins(
            services,
            _config(services),
            peg_type=args.get("peg") or "peggedUSD",
            symbol=args.get("symbol"),
            min_supply_usd=args.get("min_supply") or 0.0,
            sort=args.get("sort") or "supply",
            limit=args.get("limit") if args.get("limit") is not None else 20,
        )
    except (ValueError, defillama.FetchError) as exc:
        return CliResult(str(exc), 1)
    except Exception as exc:
        return CliResult(f"defi-yields stablecoins failed: {exc}", 1)
    if not result["stablecoins"]:
        return CliResult("No stablecoins match those filters.")
    lines = [
        f"Stablecoins ({result['filters']['peg_type']}) — {result['returned']} shown of "
        f"{result['count']} matched ({_source_line(result)})",
        "Peg deviation is measured against $1.00 for peggedUSD assets only; flows are "
        "changes in circulating supply.",
    ]
    lines.extend(
        _format_stablecoin_line(index, row)
        for index, row in enumerate(result["stablecoins"], 1)
    )
    return CliResult("\n".join(lines))


@plugin.cli_command(
    "defi watch",
    "List, add, change or remove APY and peg-deviation watches",
    arguments=(
        CliArgument("--add-apy", help="Add an APY watch for this pool id (with --min-apy and/or --max-apy)"),
        CliArgument("--add-peg", help="Add a peg watch for this stablecoin symbol or numeric id"),
        CliArgument("--min-apy", kind=float, help="APY lower bound in percent"),
        CliArgument("--max-apy", kind=float, help="APY upper bound in percent"),
        CliArgument("--max-deviation", kind=float, help="Peg deviation threshold in percent"),
        CliArgument("--cooldown-minutes", kind=int, help="Minutes between repeat reminders (0-10080)"),
        CliArgument("--remove", kind=int, help="Remove the watch with this id"),
        CliArgument("--set", kind=int, help="Change settings of the watch with this id"),
        CliArgument("--label", help="Display label for --add-* or --set"),
        CliArgument("--enable", flag=True, help="With --set: enable the watch"),
        CliArgument("--disable", flag=True, help="With --set: disable the watch"),
    ),
)
def defi_watch_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    cfg = _config(services)
    actions = [
        name
        for name in ("add_apy", "add_peg", "remove", "set")
        if args.get(name) is not None
    ]
    if len(actions) > 1:
        return CliResult("Choose one of --add-apy, --add-peg, --remove or --set.", 1)
    try:
        if args.get("add_apy"):
            result = _watch_add(
                services,
                cfg,
                kind="apy",
                pool=args.get("add_apy"),
                label=args.get("label"),
                min_apy=args.get("min_apy"),
                max_apy=args.get("max_apy"),
                cooldown_minutes=args.get("cooldown_minutes"),
            )
            return CliResult(
                f"Added APY watch #{result['watch']['id']}.\n{_format_watch_line(result['watch'])}"
            )
        if args.get("add_peg"):
            result = _watch_add(
                services,
                cfg,
                kind="peg",
                stablecoin=args.get("add_peg"),
                label=args.get("label"),
                max_deviation_pct=args.get("max_deviation"),
                cooldown_minutes=args.get("cooldown_minutes"),
            )
            return CliResult(
                f"Added peg watch #{result['watch']['id']}.\n{_format_watch_line(result['watch'])}"
            )
        if args.get("remove") is not None:
            result = _watch_remove(services, watch_id=int(args["remove"]))
            return CliResult(
                f"Removed watch #{result['removed']['id']}: "
                f"{result['removed']['kind']} {result['removed']['target']}."
            )
        if args.get("set") is not None:
            if args.get("enable") and args.get("disable"):
                return CliResult("Choose either --enable or --disable, not both.", 1)
            changes: dict = {}
            if args.get("min_apy") is not None:
                changes["min_apy"] = args["min_apy"]
            if args.get("max_apy") is not None:
                changes["max_apy"] = args["max_apy"]
            if args.get("max_deviation") is not None:
                changes["max_deviation_pct"] = args["max_deviation"]
            if args.get("cooldown_minutes") is not None:
                changes["cooldown_minutes"] = args["cooldown_minutes"]
            if args.get("label") is not None:
                changes["label"] = args["label"]
            if args.get("enable"):
                changes["enabled"] = True
            if args.get("disable"):
                changes["enabled"] = False
            if not changes:
                return CliResult(
                    "--set needs at least one of --min-apy, --max-apy, --max-deviation, "
                    "--cooldown-minutes, --label, --enable, --disable.",
                    1,
                )
            result = _watch_settings(services, int(args["set"]), changes)
            return CliResult(
                f"Updated watch #{result['watch']['id']}.\n{_format_watch_line(result['watch'])}"
            )
        listed = _watch_list(services, cfg)
    except ValueError as exc:
        return CliResult(str(exc), 1)
    except defillama.FetchError as exc:
        return CliResult(str(exc), 1)
    except Exception as exc:
        return CliResult(f"defi-yields watch failed: {exc}", 1)
    watches = listed["watches"]
    if not watches:
        return CliResult(
            "No DeFi watches yet. Add one with:\n"
            "  eva defi watch --add-apy <pool-id> --min-apy 5\n"
            "  eva defi watch --add-peg USDT --max-deviation 1"
        )
    lines = [f"DeFi watch list ({len(watches)}):"]
    lines.extend(_format_watch_line(watch) for watch in watches)
    settings = listed["settings"]
    lines.append(
        f"Defaults: cooldown {settings['alert_cooldown_minutes']}m, "
        f"repeat_alerts {str(settings['repeat_alerts']).lower()}, "
        f"peg threshold {_fmt_pct(settings['default_peg_threshold_pct'])}"
    )
    return CliResult("\n".join(lines))


@plugin.cli_command(
    "defi poll",
    "Evaluate watches now and show only changed alerts",
    arguments=(
        CliArgument(
            "--text",
            flag=True,
            help="Print only the alert text (or 'DeFi watch: no changes.'), for cron delivery",
        ),
    ),
)
def defi_poll_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    try:
        result = _run_poll(services, deliver_text=False)
    except Exception as exc:
        return CliResult(f"defi-yields poll failed: {exc}", 1)
    alert_text = _render_alert_text(result["alerts"])
    error_lines = [
        f"- {error.get('dataset', 'data')}: {error.get('error', 'failed')}"
        for error in result["errors"]
    ]
    if args.get("text"):
        lines = [alert_text or "DeFi watch: no changes."]
        if error_lines:
            lines.append("Poll errors:")
            lines.extend(error_lines)
        status = 1 if (result["errors"] and result["checked"] == 0 and result["watches"] > 0) else 0
        return CliResult("\n".join(lines), status)
    lines = [
        f"DeFi watch: checked {result['checked']} of {result['watches']} enabled watch(es), "
        f"{len(result['alerts'])} alert(s)."
    ]
    if alert_text:
        lines.append(alert_text)
    if result["skipped"]:
        lines.append("Skipped:")
        lines.extend(
            f"- watch #{entry['watch_id']}: {entry['reason']}" for entry in result["skipped"]
        )
    if error_lines:
        lines.append("Poll errors:")
        lines.extend(error_lines)
    status = 1 if (result["errors"] and result["checked"] == 0 and result["watches"] > 0) else 0
    return CliResult("\n".join(lines), status)


def _poll_prompt() -> str:
    return (
        "Poll the defi-yields watch list and report only changed alerts. "
        "Call the defi_poll tool with deliver_text=true. "
        "Reply with the returned text exactly as given and nothing else. "
        "If the text is empty, reply exactly: DeFi watch: no changes."
    )


@plugin.cli_command(
    "defi schedule",
    "Create or remove the Eva cron job that polls DeFi watches and delivers alerts",
    arguments=(
        CliArgument("--minutes", kind=int, help="Poll every N minutes (1-1440); default from alert settings"),
        CliArgument("--off", flag=True, help="Remove the scheduled poll job"),
    ),
)
def defi_schedule_cli(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    cfg = _config(services)
    try:
        cron = services.cron
        jobs = [job for job in cron.list() if getattr(job, "name", "") == JOB_NAME]
    except Exception:
        return CliResult("not scheduled: Eva's cron service did not confirm it", 1)
    if args.get("off"):
        if not jobs:
            return CliResult("No defi-yields poll job is scheduled.")
        try:
            for job in jobs:
                cron.remove(job.id)
        except Exception:
            return CliResult("not scheduled: Eva's cron service did not confirm it", 1)
        return CliResult(f"Removed the defi-yields poll job ({len(jobs)}).")
    minutes = args.get("minutes")
    if minutes is None:
        minutes = 60
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        return CliResult("--minutes must be a whole number of minutes (1-1440).", 1)
    if not 1 <= minutes <= 1440:
        return CliResult("--minutes must be between 1 and 1440.", 1)
    try:
        job = cron.create(
            f"{minutes}m",
            _poll_prompt(),
            name=JOB_NAME,
            deliver=cfg["deliver"] or None,
        )
    except PermissionError:
        return CliResult("not scheduled: this is a cron run and cron.allow_agent_scheduling is off", 1)
    except ValueError as exc:
        return CliResult(f"not scheduled: {exc}", 1)
    except Exception:
        return CliResult("not scheduled: Eva's cron service did not confirm it", 1)
    for old in jobs:
        if old.id == job.id:
            continue
        try:
            cron.remove(old.id)
        except Exception:
            logger.warning("defi-yields: could not remove previous poll job %s", old.id)
    return CliResult(f"Scheduled defi-yields poll every {minutes} minute(s) (job {job.id}).")


__all__ = [
    "JOB_NAME",
    "PollArgs",
    "ProtocolsArgs",
    "StablecoinsArgs",
    "TOOLSET",
    "WatchArgs",
    "YieldsArgs",
    "defi_cli",
    "defi_poll",
    "defi_poll_cli",
    "defi_protocols",
    "defi_schedule_cli",
    "defi_stablecoins",
    "defi_stablecoins_cli",
    "defi_tvl_cli",
    "defi_watch",
    "defi_watch_cli",
    "defi_yields",
    "defi_yields_cli",
    "plugin",
]
