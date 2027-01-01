"""DeFiLlama data access for defi-yields: fetching, normalisation and filtering.

All network traffic goes through Eva's HostPolicy-checked HTTP service
(``services.http.request``). Nothing in this module imports Eva internals.

Large payloads
--------------
Eva's plugin HTTP service caps one response body at 10 MiB (decoded). The
DeFiLlama yields listing (``https://yields.llama.fi/pools``) is larger than
that (about 13.5 MB on 2026-12-31), so it is downloaded in HTTP byte-range
chunks from the same host (``Range: bytes=...``, ``Accept-Encoding: identity``)
and reassembled. The host serves ``Accept-Ranges: bytes`` and a stable ETag;
chunks are checked against both so a mid-download change is reported instead
of silently splicing two snapshots. When a large response is not available in
ranges, the fetch fails with a clear message — it is never fetched behind the
host's back.

The module contains no file I/O and no telemetry. ``__init__.py`` caches the
parsed payloads in the plugin's SQLite database and adapts these functions to
tools and CLI commands.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any, Sequence
from urllib.parse import urlsplit

from hermes_sdk import HttpError

USER_AGENT = (
    "EvaDefiYields/0.1 (defi-yields Eva plugin; "
    "+https://github.com/AkitaLabsInc/eva-market)"
)

POOLS_URL = "https://yields.llama.fi/pools"
PROTOCOLS_URL = "https://api.llama.fi/protocols"
PROTOCOL_URL = "https://api.llama.fi/protocol/{slug}"
STABLECOINS_URL = "https://stablecoins.llama.fi/stablecoins?includePrices=true"

#: Eva's plugin HTTP response cap (decoded bytes). Responses above this are
#: fetched as byte ranges; responses below it use a single GET.
HOST_RESPONSE_LIMIT = 10 * 1024 * 1024
#: Size of each ranged request (4 MiB keeps every request well under the cap).
CHUNK_BYTES = 4 * 1024 * 1024
#: Upper bound on ranged requests for one payload (96 MiB at 4 MiB chunks).
MAX_CHUNKS = 24
REQUEST_TIMEOUT = 30.0

SLUG_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

POOL_SORTS = ("tvl", "apy", "apy_base", "apy_reward", "apy_mean_30d")
PROTOCOL_SORTS = ("tvl", "change_1d", "change_7d")
STABLECOIN_SORTS = ("supply", "deviation", "flow_1d", "flow_7d", "flow_30d")

#: Stablecoin pegs whose ``price`` is directly comparable with the peg unit
#: (``price`` is the USD price of one coin, so only USD pegs have reference 1.0).
USD_PEG_TYPE = "peggedUSD"


class FetchError(RuntimeError):
    """A DeFiLlama request or payload could not be used. Safe to show the user."""


# ── time helpers ───────────────────────────────────────────────────────────────


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(moment: datetime) -> str:
    """Second-precision UTC ISO 8601, e.g. ``2026-12-31T21:00:00Z``."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (
        moment.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _num(value: object) -> float | None:
    """A finite float, or None for missing, boolean, NaN or infinite values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())


# ── HTTP through the Eva SDK ───────────────────────────────────────────────────


def _header(headers: object, name: str) -> str:
    if not headers:
        return ""
    try:
        items = headers.items()  # type: ignore[union-attr]
    except AttributeError:
        return ""
    wanted = name.lower()
    for key, value in items:
        if str(key).lower() == wanted:
            return "" if value is None else str(value)
    return ""


def _request(
    services: Any,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = REQUEST_TIMEOUT,
):
    try:
        return services.http.request(method, url, headers=headers, timeout=timeout)
    except HttpError as exc:
        raise FetchError(f"DeFiLlama request failed: {exc}") from exc
    except Exception as exc:  # network sandbox, offline host, timeout
        message = _clean(str(exc)) or exc.__class__.__name__
        raise FetchError(f"DeFiLlama request failed: {message}") from exc


def _content_range_total(headers: object) -> int | None:
    """Total length from ``Content-Range: bytes start-end/total`` (None if absent)."""
    text = _header(headers, "content-range").strip()
    if "/" not in text:
        return None
    tail = text.rsplit("/", 1)[1].strip()
    if tail == "*":
        return None
    try:
        return int(tail)
    except ValueError:
        return None


def _fetch_ranges(
    services: Any,
    url: str,
    length: int,
    headers: dict[str, str],
    timeout: float,
    *,
    chunk_bytes: int,
    expected_etag: str = "",
) -> bytes:
    """Download *url* in byte-range chunks and reassemble the exact body."""
    host = urlsplit(url).hostname or "DeFiLlama"
    size_limit_mb = HOST_RESPONSE_LIMIT / (1024 * 1024)
    if chunk_bytes <= 0:
        raise FetchError("Internal error: byte-range chunk size must be positive.")
    base_headers = {**headers, "Accept-Encoding": "identity"}
    validator = expected_etag
    parts: list[bytes] = []
    start = 0
    chunks = 0
    while start < length:
        chunks += 1
        if chunks > MAX_CHUNKS:
            raise FetchError(
                f"{host} response is {length / (1024 * 1024):.1f} MiB; refusing to "
                f"fetch more than {MAX_CHUNKS} byte-range chunks."
            )
        end = min(start + chunk_bytes - 1, length - 1)
        response = _request(
            services,
            "GET",
            url,
            headers={**base_headers, "Range": f"bytes={start}-{end}"},
            timeout=timeout,
        )
        status = int(getattr(response, "status", 0) or 0)
        if status != 206:
            raise FetchError(
                f"{host} ignored the byte-range request (HTTP {status}); the payload "
                f"exceeds Eva's {size_limit_mb:.0f} MiB plugin HTTP response limit and "
                "cannot be fetched in chunks."
            )
        body = bytes(getattr(response, "body", b"") or b"")
        expected = end - start + 1
        if len(body) != expected:
            raise FetchError(
                f"{host} returned {len(body)} bytes for a {expected}-byte range."
            )
        total = _content_range_total(getattr(response, "headers", None))
        if total is not None and total != length:
            raise FetchError(
                f"{host} response size changed during the download "
                f"({length} bytes then {total} bytes); try again."
            )
        chunk_etag = _header(getattr(response, "headers", None), "etag")
        if chunk_etag:
            if not validator:
                validator = chunk_etag
            elif chunk_etag != validator:
                raise FetchError(
                    f"{host} data changed while it was being downloaded; try again."
                )
        parts.append(body)
        start = end + 1
    return b"".join(parts)


def fetch_bytes(
    services: Any,
    url: str,
    *,
    timeout: float = REQUEST_TIMEOUT,
    allow_ranges: bool = False,
    chunk_bytes: int = CHUNK_BYTES,
    max_inline: int = HOST_RESPONSE_LIMIT,
) -> bytes:
    """Fetch one JSON document through services.http; range-chunk it when large.

    ``allow_ranges`` first asks the host (HEAD) for the body length and range
    support. A response larger than ``max_inline`` is fetched in byte-range
    chunks; otherwise a single GET is used. ``max_inline``, ``chunk_bytes`` exist
    so tests can exercise the chunked path with small fixtures.
    """
    headers = {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if allow_ranges:
        head = _request(
            services,
            "HEAD",
            url,
            headers={**headers, "Accept-Encoding": "identity"},
            timeout=timeout,
        )
        head_status = int(getattr(head, "status", 0) or 0)
        length = 0
        try:
            declared = _header(getattr(head, "headers", None), "content-length").strip()
            if declared:
                length = int(declared)
        except ValueError:
            length = 0
        accepts = _header(getattr(head, "headers", None), "accept-ranges").lower()
        if head_status == 200 and length > max_inline:
            host = urlsplit(url).hostname or "DeFiLlama"
            if "bytes" not in accepts:
                raise FetchError(
                    f"{host} response is {length / (1024 * 1024):.1f} MiB, above Eva's "
                    f"{max_inline / (1024 * 1024):.1f} MiB plugin HTTP response limit, "
                    "and the server does not support byte ranges."
                )
            validator = _header(getattr(head, "headers", None), "etag")
            body = _fetch_ranges(
                services,
                url,
                length,
                headers,
                timeout,
                chunk_bytes=chunk_bytes,
                expected_etag=validator,
            )
            return body
    response = _request(services, "GET", url, headers=headers, timeout=timeout)
    status = int(getattr(response, "status", 0) or 0)
    if status != 200:
        raise FetchError(f"DeFiLlama answered HTTP {status}.")
    return bytes(getattr(response, "body", b"") or b"")


def fetch_json(
    services: Any,
    url: str,
    *,
    timeout: float = REQUEST_TIMEOUT,
    allow_ranges: bool = False,
    chunk_bytes: int = CHUNK_BYTES,
    max_inline: int = HOST_RESPONSE_LIMIT,
) -> Any:
    raw = fetch_bytes(
        services,
        url,
        timeout=timeout,
        allow_ranges=allow_ranges,
        chunk_bytes=chunk_bytes,
        max_inline=max_inline,
    )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FetchError("DeFiLlama returned invalid JSON.") from exc


# ── yields pools ───────────────────────────────────────────────────────────────


def normalise_pool(item: dict) -> dict:
    predictions = item.get("predictions") if isinstance(item.get("predictions"), dict) else {}
    return {
        "pool": str(item.get("pool") or ""),
        "chain": str(item.get("chain") or ""),
        "project": str(item.get("project") or ""),
        "symbol": str(item.get("symbol") or ""),
        "pool_meta": item.get("poolMeta") if item.get("poolMeta") is not None else None,
        "tvl_usd": _num(item.get("tvlUsd")),
        "apy": _num(item.get("apy")),
        "apy_base": _num(item.get("apyBase")),
        "apy_reward": _num(item.get("apyReward")),
        "apy_mean_30d": _num(item.get("apyMean30d")),
        "apy_pct_7d": _num(item.get("apyPct7D")),
        "stablecoin": bool(item.get("stablecoin")),
        "il_risk": item.get("ilRisk") if item.get("ilRisk") is not None else None,
        "exposure": item.get("exposure") if item.get("exposure") is not None else None,
        "outlier": bool(item.get("outlier")),
        "predicted_class": predictions.get("predictedClass"),
    }


def parse_pools(payload: object) -> list[dict]:
    """Normalise a ``yields.llama.fi/pools`` response into pool rows."""
    if isinstance(payload, dict):
        status = payload.get("status")
        if status not in (None, "success"):
            raise FetchError(f"DeFiLlama yields API returned status {status!r}.")
        raw_rows = payload.get("data")
    else:
        raw_rows = payload
    if not isinstance(raw_rows, list):
        raise FetchError("DeFiLlama yields response has no pool list.")
    rows: list[dict] = []
    for item in raw_rows:
        if not isinstance(item, dict):
            continue
        row = normalise_pool(item)
        if row["pool"]:
            rows.append(row)
    return rows


def filter_pools(
    pools: Sequence[dict],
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
) -> tuple[int, list[dict]]:
    """Filter and sort normalised pools; returns ``(matched_count, page)``."""
    if sort not in POOL_SORTS:
        raise ValueError(f"Unknown sort {sort!r}; use one of: {', '.join(POOL_SORTS)}.")
    chain_key = _clean(chain).casefold()
    project_key = _clean(project).casefold()
    symbol_key = _clean(symbol).casefold()
    floor_tvl = 0.0 if min_tvl is None else max(0.0, float(min_tvl))
    matched: list[dict] = []
    for pool in pools:
        if not include_outliers and pool.get("outlier"):
            continue
        if chain_key and str(pool.get("chain") or "").casefold() != chain_key:
            continue
        if project_key and str(pool.get("project") or "").casefold() != project_key:
            continue
        if symbol_key and str(pool.get("symbol") or "").casefold() != symbol_key:
            continue
        if stablecoin_only and not pool.get("stablecoin"):
            continue
        tvl = pool.get("tvl_usd")
        if tvl is None or tvl < floor_tvl:
            continue
        apy = pool.get("apy")
        if min_apy is not None and (apy is None or apy < float(min_apy)):
            continue
        if max_apy is not None and (apy is None or apy > float(max_apy)):
            continue
        matched.append(pool)
    key = "tvl_usd" if sort == "tvl" else sort
    matched.sort(
        key=lambda pool: (
            pool.get(key) is None,
            -(pool.get(key) or 0.0),
            str(pool.get("pool") or ""),
        )
    )
    capped = max(1, min(int(limit), 500))
    return len(matched), matched[:capped]


# ── protocol TVL ───────────────────────────────────────────────────────────────


def parse_protocols(payload: object) -> list[dict]:
    """Normalise an ``api.llama.fi/protocols`` listing."""
    if isinstance(payload, dict):
        raw_rows = payload.get("protocols") if "protocols" in payload else None
    else:
        raw_rows = payload
    if not isinstance(raw_rows, list):
        raise FetchError("DeFiLlama protocols response is not a list.")
    rows: list[dict] = []
    for item in raw_rows:
        if not isinstance(item, dict):
            continue
        slug = _clean(item.get("slug") or item.get("id"))
        if not slug:
            continue
        chains = item.get("chains")
        rows.append(
            {
                "protocol": slug,
                "name": _clean(item.get("name")) or slug,
                "symbol": _clean(item.get("symbol")) or None,
                "category": _clean(item.get("category")) or None,
                "chains": [str(c) for c in chains if c] if isinstance(chains, list) else [],
                "tvl_usd": _num(item.get("tvl")),
                "change_1d_pct": _num(item.get("change_1d")),
                "change_7d_pct": _num(item.get("change_7d")),
                "mcap_usd": _num(item.get("mcap")),
                "url": item.get("url") if isinstance(item.get("url"), str) else None,
            }
        )
    return rows


def filter_protocols(
    protocols: Sequence[dict],
    *,
    chain: str | None = None,
    category: str | None = None,
    min_tvl: float | None = 0.0,
    sort: str = "tvl",
    limit: int = 15,
) -> tuple[int, list[dict]]:
    if sort not in PROTOCOL_SORTS:
        raise ValueError(
            f"Unknown sort {sort!r}; use one of: {', '.join(PROTOCOL_SORTS)}."
        )
    chain_key = _clean(chain).casefold()
    category_key = _clean(category).casefold()
    floor_tvl = 0.0 if min_tvl is None else max(0.0, float(min_tvl))
    matched: list[dict] = []
    for row in protocols:
        tvl = row.get("tvl_usd")
        if tvl is None or tvl < floor_tvl:
            continue
        if chain_key and not any(str(c).casefold() == chain_key for c in row.get("chains") or []):
            continue
        if category_key and str(row.get("category") or "").casefold() != category_key:
            continue
        matched.append(row)
    key = "tvl_usd" if sort == "tvl" else ("change_1d_pct" if sort == "change_1d" else "change_7d_pct")
    matched.sort(
        key=lambda row: (
            row.get(key) is None,
            -(row.get(key) or 0.0),
            str(row.get("protocol") or ""),
        )
    )
    capped = max(1, min(int(limit), 500))
    return len(matched), matched[:capped]


def valid_slug(raw: object) -> str | None:
    """A protocol slug that is safe to place in the DeFiLlama URL path, or None."""
    slug = _clean(raw)
    if not slug or not SLUG_PATTERN.fullmatch(slug):
        return None
    return slug


def _point_tvl(point: object) -> float | None:
    if not isinstance(point, dict):
        return None
    value = _num(point.get("totalLiquidityUSD"))
    if value is None:
        value = _num(point.get("tvl"))
    return value


def parse_protocol_history(payload: object, slug: str) -> dict:
    """Normalise ``/protocol/{slug}``: full TVL point series and metadata."""
    if not isinstance(payload, dict):
        raise FetchError("DeFiLlama protocol history response is not an object.")
    raw_points = payload.get("tvl")
    points: list[dict] = []
    seen: set[int] = set()
    if isinstance(raw_points, list):
        for point in raw_points:
            if not isinstance(point, dict):
                continue
            stamp = _num(point.get("date"))
            value = _point_tvl(point)
            if stamp is None or value is None:
                continue
            ts = int(stamp)
            if ts in seen:
                continue
            seen.add(ts)
            points.append(
                {
                    "timestamp": ts,
                    "date": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d"),
                    "tvl_usd": value,
                }
            )
    points.sort(key=lambda point: point["timestamp"])
    # Ten years is far more than the API returns; bound a hostile payload.
    if len(points) > 3660:
        points = points[-3660:]
    chains = payload.get("chains") if isinstance(payload.get("chains"), list) else []
    chain_tvls: list[dict] = []
    current = payload.get("currentChainTvls")
    if isinstance(current, dict):
        for name, raw_value in current.items():
            value = _num(raw_value)
            if value is None or value == 0:
                continue
            chain_tvls.append({"chain": str(name), "tvl_usd": value})
        chain_tvls.sort(key=lambda row: (-row["tvl_usd"], row["chain"]))
    return {
        "protocol": slug,
        "name": _clean(payload.get("name")) or slug,
        "symbol": _clean(payload.get("symbol")) or None,
        "category": _clean(payload.get("category")) or None,
        "chains": [str(c) for c in chains if c],
        "current_tvl_usd": points[-1]["tvl_usd"] if points else None,
        "point_count": len(points),
        "points": points,
        "chain_tvls": chain_tvls[:30],
    }


def history_change_pct(points: Sequence[dict], now_ts: float | None = None) -> dict:
    """Percent change from the closest point at or before N days ago to the latest point."""
    result: dict[str, float | None] = {}
    if not points:
        return {f"{days}d": None for days in (1, 7, 30, 90)}
    latest = points[-1]
    latest_ts = float(latest["timestamp"])
    latest_value = float(latest["tvl_usd"])
    reference_now = float(now_ts) if now_ts is not None else latest_ts
    for days in (1, 7, 30, 90):
        target = reference_now - days * 86400
        past: dict | None = None
        for point in points:
            if float(point["timestamp"]) <= target:
                past = point
            else:
                break
        if past is None or float(past["tvl_usd"]) <= 0 or latest_value <= 0:
            result[f"{days}d"] = None
        else:
            result[f"{days}d"] = (latest_value - float(past["tvl_usd"])) / float(past["tvl_usd"]) * 100.0
    return result


def window_history(history: dict, *, days: int = 90, max_points: int = 400) -> dict:
    """A copy of *history* limited to the last *days* days of TVL points."""
    points = list(history.get("points") or [])
    if points:
        latest_ts = float(points[-1]["timestamp"])
        cutoff = latest_ts - max(1, int(days)) * 86400
        points = [point for point in points if float(point["timestamp"]) >= cutoff]
    if max_points > 0 and len(points) > max_points:
        points = points[-max_points:]
    result = dict(history)
    result["points"] = points
    result["days"] = int(days)
    result["point_count"] = len(points)
    result["change_pct"] = history_change_pct(history.get("points") or [])
    return result


# ── stablecoins ────────────────────────────────────────────────────────────────


def _peg_value(mapping: object, peg_type: str) -> float | None:
    if not isinstance(mapping, dict):
        return None
    return _num(mapping.get(peg_type))


def _flow(current: float | None, previous: float | None) -> dict:
    if current is None or previous is None:
        return {"abs": None, "pct": None}
    delta = current - previous
    pct = (delta / previous * 100.0) if previous > 0 else None
    return {"abs": delta, "pct": pct}


def normalise_stablecoin(item: dict) -> dict:
    peg_type = _clean(item.get("pegType"))
    price = _num(item.get("price"))
    circulating = _peg_value(item.get("circulating"), peg_type)
    prev_day = _peg_value(item.get("circulatingPrevDay"), peg_type)
    prev_week = _peg_value(item.get("circulatingPrevWeek"), peg_type)
    prev_month = _peg_value(item.get("circulatingPrevMonth"), peg_type)
    circulating_usd = (
        circulating * price if circulating is not None and price is not None else None
    )
    if peg_type == USD_PEG_TYPE and price is not None:
        deviation: float | None = (price - 1.0) * 100.0
        deviation_note = None
    elif price is None:
        deviation = None
        deviation_note = "no price quote"
    else:
        deviation = None
        deviation_note = "non-USD peg; deviation needs an FX reference"
    chains = item.get("chains") if isinstance(item.get("chains"), list) else []
    return {
        "id": str(item.get("id") or ""),
        "name": _clean(item.get("name")),
        "symbol": _clean(item.get("symbol")),
        "peg_type": peg_type,
        "peg_mechanism": _clean(item.get("pegMechanism")) or None,
        "price": price,
        "circulating": circulating,
        "circulating_usd": circulating_usd,
        "peg_deviation_pct": deviation,
        "deviation_note": deviation_note,
        "flows": {
            "day": _flow(circulating, prev_day),
            "week": _flow(circulating, prev_week),
            "month": _flow(circulating, prev_month),
        },
        "chain_count": len(chains),
    }


def parse_stablecoins(payload: object) -> list[dict]:
    if isinstance(payload, dict):
        raw_rows = payload.get("peggedAssets")
    else:
        raw_rows = payload
    if not isinstance(raw_rows, list):
        raise FetchError("DeFiLlama stablecoins response has no peggedAssets list.")
    rows: list[dict] = []
    for item in raw_rows:
        if not isinstance(item, dict):
            continue
        row = normalise_stablecoin(item)
        if row["id"] and row["symbol"]:
            rows.append(row)
    return rows


def normalise_peg_type(raw: object) -> str | None:
    """``usd``/``peggedUSD`` → ``peggedUSD``; ``all``/``*``/empty → None (no filter)."""
    text = _clean(raw)
    if not text or text.lower() in ("all", "*"):
        return None
    if not text.lower().startswith("pegged"):
        return "pegged" + text.upper()
    return "pegged" + text[6:].upper()


def filter_stablecoins(
    rows: Sequence[dict],
    *,
    peg_type: str | None = USD_PEG_TYPE,
    symbol: str | None = None,
    min_supply_usd: float | None = 0.0,
    sort: str = "supply",
    limit: int = 20,
) -> tuple[int, list[dict]]:
    if sort not in STABLECOIN_SORTS:
        raise ValueError(
            f"Unknown sort {sort!r}; use one of: {', '.join(STABLECOIN_SORTS)}."
        )
    peg_key = normalise_peg_type(peg_type)
    symbol_key = _clean(symbol).casefold()
    floor = 0.0 if min_supply_usd is None else max(0.0, float(min_supply_usd))
    matched: list[dict] = []
    for row in rows:
        if peg_key is not None and str(row.get("peg_type") or "").lower() != peg_key.lower():
            continue
        if symbol_key and str(row.get("symbol") or "").casefold() != symbol_key:
            continue
        if floor > 0:
            supply = row.get("circulating_usd")
            if supply is None or supply < floor:
                continue
        matched.append(row)

    def sort_key(row: dict):
        if sort == "supply":
            value = row.get("circulating_usd")
        elif sort == "deviation":
            dev = row.get("peg_deviation_pct")
            value = abs(dev) if dev is not None else None
        else:
            flow_key = {"flow_1d": "day", "flow_7d": "week", "flow_30d": "month"}[sort]
            flow = (row.get("flows") or {}).get(flow_key) or {}
            value = flow.get("abs")
        return (value is None, -(value or 0.0), str(row.get("symbol") or ""), str(row.get("id") or ""))

    matched.sort(key=sort_key)
    capped = max(1, min(int(limit), 500))
    return len(matched), matched[:capped]
