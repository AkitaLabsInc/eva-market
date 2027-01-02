"""Border-waits service: cached feed access, crossing lookup and summary statistics.

``BorderService`` wraps the two official feeds with a short-lived cache kept in the profile's
plugin state (``cache_ttl_seconds``, default 120 s). A failed refresh serves the last cached
data labelled ``stale`` with the error attached; with no cache it raises ``BorderError``.

Crossing lookup is name-based and deterministic: every crossing is scored against the query
across its primary name, its ``port crossing`` form, the port alone and any CBSA location
parts. A clear winner is returned; a near tie raises an ``ambiguous`` error listing the
candidates, and no match raises ``not_found`` with the closest names.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping

from . import sources
from .sources import DIRECTION_SOURCES, SourceError, normalize_name
from .transport import FetchError, HttpTransport

DEFAULT_CACHE_TTL = 120
DEFAULT_TIMEOUT = 15
DEFAULT_LIMIT = 200
MAX_LIMIT = 500
MAX_TOP = 20
AMBIGUITY_WINDOW = 4

BAND_THRESHOLDS = {"minor": 15, "moderate": 30, "major": 60}

CACHE_KEYS = {"cbp": "feed.cache.cbp", "cbsa": "feed.cache.cbsa"}

DIRECTIONS_ALL = ("into-us", "into-canada")
BORDERS_ALL = ("canada", "mexico", "all")
VEHICLES = ("passenger", "commercial", "pedestrian")
LANES = ("standard", "nexus", "fast", "ready", "all")


class BorderError(RuntimeError):
    """An expected failure the tools report verbatim to the model or user."""

    def __init__(self, message: str, *, reason: str = "error", source: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.source = source


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── name matching ──────────────────────────────────────────────────────────────


def _variants(crossing: Mapping[str, Any]) -> list[tuple[str, int]]:
    """Searchable texts for a crossing with their base score (higher = stronger name)."""
    port = str(crossing.get("port") or "")
    cross = str(crossing.get("crossing") or "")
    out: list[tuple[str, int]] = []
    if cross:
        out.append((cross, 100))
        if port and normalize_name(port) != normalize_name(cross):
            out.append((f"{port} {cross}", 94))
    if port:
        out.append((port, 86))
    location = str(crossing.get("location") or "")
    if location:
        out.append((location, 74))
        for part in location.split("/"):
            city = part.split(",")[0].strip()
            if city:
                out.append((city, 80))
    return out


def _match_penalty(q: str, q_compact: str, q_tokens: frozenset[str], text: str) -> int | None:
    """Penalty subtracted from a variant's base score, or ``None`` when nothing matches."""
    if not text or not q:
        return None
    if q == text:
        return 0
    t_compact = text.replace(" ", "")
    if len(q_compact) >= 5 and q_compact == t_compact:
        return 6
    if len(q) >= 4 and len(text) >= 4 and text.startswith(q):
        return 10
    if len(q) >= 4 and len(text) >= 4 and q.startswith(text):
        return 30
    t_tokens = text.split()
    t_set = frozenset(t_tokens)
    if q_tokens <= t_set:
        return 18 + 2 * (len(t_set) - len(q_tokens))
    if t_set <= q_tokens:
        return 26
    if len(q_compact) >= 5 and (q_compact in t_compact or t_compact in q_compact):
        return 32
    if len(q) >= 4 and (q in text or text in q):
        return 36
    shared = q_tokens & t_set
    if shared:
        return 44 + int(round(14 * (1 - len(shared) / max(len(q_tokens), len(t_set)))))
    return None


def score_crossing(query: str, crossing: Mapping[str, Any]) -> int:
    """Score how well *query* names *crossing* (0 = no evidence, max 100)."""
    q = normalize_name(query)
    if not q:
        return 0
    q_compact = q.replace(" ", "")
    q_tokens = frozenset(q.split())
    best = 0
    for text, base in _variants(crossing):
        normalized = normalize_name(text)
        penalty = _match_penalty(q, q_compact, q_tokens, normalized)
        if penalty is None:
            continue
        best = max(best, base - penalty)
    return max(0, best)


def ranked_matches(crossings: Iterable[Mapping[str, Any]], query: str) -> list[tuple[int, Mapping[str, Any]]]:
    scored = []
    for crossing in crossings:
        score = score_crossing(query, crossing)
        if score > 0:
            scored.append((score, crossing))
    scored.sort(key=lambda item: (-item[0], str(item[1].get("name") or "")))
    return scored


def near_matches(
    crossings: Iterable[Mapping[str, Any]],
    query: str,
    window: int = AMBIGUITY_WINDOW,
) -> list[tuple[int, Mapping[str, Any]]]:
    """Matches within *window* points of the best score (drops weak also-rans)."""
    scored = ranked_matches(crossings, query)
    if not scored:
        return []
    cutoff = scored[0][0] - max(0, window)
    return [item for item in scored if item[0] >= cutoff]


def _closest_names(crossings: Iterable[Mapping[str, Any]], query: str, limit: int = 5) -> list[str]:
    """Loose token-overlap suggestions for a query that matched nothing."""
    q_tokens = set(normalize_name(query).split())
    if not q_tokens:
        return []
    scored: list[tuple[float, str]] = []
    for crossing in crossings:
        haystack = normalize_name(
            " ".join(str(crossing.get(key) or "") for key in ("port", "crossing", "location"))
        )
        t_tokens = set(haystack.split())
        shared = q_tokens & t_tokens
        if not shared:
            continue
        ratio = len(shared) / max(len(q_tokens), len(t_tokens))
        scored.append((ratio, str(crossing.get("name") or "")))
    scored.sort(key=lambda item: (-item[0], item[1]))
    names: list[str] = []
    for _, name in scored:
        if name and name not in names:
            names.append(name)
        if len(names) >= limit:
            break
    return names


# ── service ────────────────────────────────────────────────────────────────────


class BorderService:
    """Cached access to the CBP and CBSA feeds plus lookup and summary helpers."""

    def __init__(
        self,
        services: Any,
        *,
        transport: Any = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._clock = clock
        timeout = self._positive_setting("request_timeout_seconds", DEFAULT_TIMEOUT)
        socks_proxy = self._setting("socks_proxy", "") or ""
        self._transport = transport or HttpTransport(
            services, timeout=timeout,
            socks_proxy=str(socks_proxy).strip() or None,
        )

    # ── settings and cache plumbing ──────────────────────────────────────────

    def _setting(self, key: str, default: Any) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key, default)
        except Exception:  # settings service unavailable or refuses the key
            return default
        return default if value is None else value

    def _positive_setting(self, key: str, default: int) -> int:
        value = self._setting(key, default)
        try:
            number = int(value)
        except (TypeError, ValueError):
            return default
        return number if number > 0 else default

    def _cache_ttl(self) -> int:
        value = self._setting("cache_ttl_seconds", DEFAULT_CACHE_TTL)
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return DEFAULT_CACHE_TTL

    def _read_cache(self, source: str) -> dict[str, Any] | None:
        state = getattr(self._services, "state", None)
        if state is None:
            return None
        try:
            entry = state.get(CACHE_KEYS[source])
        except Exception:
            return None
        if not isinstance(entry, dict):
            return None
        fetched_at = entry.get("fetched_at")
        crossings = entry.get("crossings")
        if not isinstance(fetched_at, (int, float)) or not isinstance(crossings, list):
            return None
        if not all(isinstance(c, dict) and c.get("source") == source for c in crossings):
            return None
        return {"fetched_at": float(fetched_at), "crossings": crossings}

    def _write_cache(self, source: str, entry: dict[str, Any]) -> None:
        state = getattr(self._services, "state", None)
        if state is None:
            return
        try:
            state.set(CACHE_KEYS[source], entry)
        except Exception:
            pass

    def _load_feed(self, source: str, *, refresh: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Return ``(crossings, meta)`` for a source, using the cache when fresh."""
        ttl = self._cache_ttl()
        now = self._clock()
        cached = None if refresh or ttl <= 0 else self._read_cache(source)
        if cached is not None:
            age = now - cached["fetched_at"]
            if 0 <= age < ttl:
                meta = {
                    "source": source,
                    "cached": True,
                    "stale": False,
                    "fetched_at": iso_utc(cached["fetched_at"]),
                    "cache_age_seconds": int(age),
                }
                return list(cached["crossings"]), meta

        feed = DIRECTION_SOURCES["into-us" if source == "cbp" else "into-canada"]
        try:
            _status, _headers, body = self._transport.get(
                feed["url"], source=source, allowed_hosts=feed["hosts"]
            )
            crossings = sources.parse_cbp(body) if source == "cbp" else sources.parse_cbsa(body)
        except (FetchError, SourceError) as exc:
            if cached is not None:
                age = max(0, now - cached["fetched_at"])
                meta = {
                    "source": source,
                    "cached": True,
                    "stale": True,
                    "fetched_at": iso_utc(cached["fetched_at"]),
                    "cache_age_seconds": int(age),
                    "error": str(exc),
                }
                return list(cached["crossings"]), meta
            raise BorderError(str(exc), reason="fetch_failed", source=source) from exc

        if ttl > 0:
            self._write_cache(source, {"fetched_at": now, "crossings": crossings})
        meta = {
            "source": source,
            "cached": False,
            "stale": False,
            "fetched_at": iso_utc(now),
            "cache_age_seconds": 0,
        }
        return crossings, meta

    # ── validation helpers ───────────────────────────────────────────────────

    @staticmethod
    def _directions(direction: str) -> list[str]:
        if direction == "both":
            return list(DIRECTIONS_ALL)
        if direction not in DIRECTIONS_ALL:
            raise BorderError(
                "direction must be 'into-us', 'into-canada' or 'both'.", reason="invalid_arguments"
            )
        return [direction]

    @staticmethod
    def _check_border(border: str) -> None:
        if border not in BORDERS_ALL:
            raise BorderError(
                "border must be 'canada', 'mexico' or 'all'.", reason="invalid_arguments"
            )

    @staticmethod
    def _check_vehicle(vehicle: str) -> None:
        if vehicle not in VEHICLES:
            raise BorderError(
                "vehicle must be 'passenger', 'commercial' or 'pedestrian'.",
                reason="invalid_arguments",
            )

    @staticmethod
    def _check_lane(lane: str) -> None:
        if lane not in LANES:
            raise BorderError(
                "lane must be 'standard', 'nexus', 'fast', 'ready' or 'all'.",
                reason="invalid_arguments",
            )

    # ── public operations ────────────────────────────────────────────────────

    def crossings(
        self,
        direction: str = "both",
        border: str = "all",
        query: str | None = None,
        limit: int = DEFAULT_LIMIT,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """List border crossings, optionally filtered by direction, border and name query."""
        directions = self._directions(direction)
        self._check_border(border)
        text = (query or "").strip()
        limit = max(1, min(MAX_LIMIT, int(limit)))

        pairs: list[tuple[int, dict[str, Any]]] = []
        meta_by_direction: dict[str, Any] = {}
        for name in directions:
            feed, meta = self._load_feed(DIRECTION_SOURCES[name]["source"], refresh=refresh)
            meta_by_direction[name] = meta
            pool = [c for c in feed if border == "all" or c["border"] == border]
            if text:
                pairs.extend(near_matches(pool, text))
            else:
                pairs.extend((0, c) for c in pool)

        if text:
            pairs.sort(key=lambda item: -item[0])
        total = len(pairs)
        rows = [self._crossing_row(c) for _score, c in pairs[:limit]]
        return {"count": len(rows), "total": total, "crossings": rows, "sources": meta_by_direction}

    def waits(
        self,
        direction: str,
        crossing: str,
        vehicle: str = "passenger",
        lane: str = "standard",
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Resolve one crossing by name and return its wait reading for vehicle/lane."""
        if direction not in DIRECTIONS_ALL:
            if direction == "both":
                raise BorderError(
                    "border_waits needs one direction: 'into-us' or 'into-canada' "
                    "(use border_summary for both).",
                    reason="invalid_arguments",
                )
            raise BorderError(
                "direction must be 'into-us' or 'into-canada'.", reason="invalid_arguments"
            )
        self._check_vehicle(vehicle)
        self._check_lane(lane)
        query = (crossing or "").strip()
        if not query:
            raise BorderError("A crossing or port name is required.", reason="invalid_arguments")

        feed_spec = DIRECTION_SOURCES[direction]
        if direction == "into-canada":
            if vehicle == "pedestrian":
                raise BorderError(
                    "CBSA's feed publishes traveller and commercial wait times only — it has "
                    "no pedestrian lanes for travel into Canada. Use direction 'into-us' for "
                    "pedestrian crossings.",
                    reason="unsupported_vehicle",
                    source="cbsa",
                )
            if lane not in {"standard", "all"}:
                raise BorderError(
                    "CBSA's feed publishes a single wait per flow with no NEXUS/FAST/ready "
                    "lane breakdown; use lane 'standard' or 'all'.",
                    reason="unsupported_lane",
                    source="cbsa",
                )
        feed, meta = self._load_feed(feed_spec["source"], refresh=refresh)

        scored = ranked_matches(feed, query)
        if not scored:
            suggestions = _closest_names(feed, query)
            if suggestions:
                tail = f" Closest known names: {'; '.join(suggestions)}."
            else:
                tail = (
                    " Use border_crossings with a query to see the available names "
                    f"(e.g. {', '.join(str(c['name']) for c in feed[:3])} ...)."
                )
            raise BorderError(
                f"No {direction.replace('-', ' ')} crossing matches '{query}'.{tail}",
                reason="not_found",
                source=feed_spec["source"],
            )
        top_score = scored[0][0]
        near = [c for score, c in scored if score >= top_score - AMBIGUITY_WINDOW]
        if len(near) > 1:
            listed = "; ".join(str(c["name"]) for c in near[:6])
            more = f" (+{len(near) - 6} more)" if len(near) > 6 else ""
            raise BorderError(
                f"'{query}' matches several {direction.replace('-', ' ')} crossings: "
                f"{listed}{more}. Use a more specific name (crossing, bridge or port).",
                reason="ambiguous",
                source=feed_spec["source"],
            )
        match = scored[0][1]
        return self._wait_result(direction, feed_spec, match, vehicle, lane, meta)

    def summary(
        self,
        direction: str = "both",
        border: str = "all",
        vehicle: str = "passenger",
        lane: str = "standard",
        top: int = 5,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Aggregate delay counts and bands per direction (and per border for into-us)."""
        directions = self._directions(direction)
        self._check_border(border)
        self._check_vehicle(vehicle)
        if lane == "all" or lane not in LANES:
            raise BorderError(
                "summary needs one lane ('standard', 'nexus', 'fast' or 'ready'); 'all' would "
                "double-count lanes.",
                reason="invalid_arguments",
            )
        top = max(1, min(MAX_TOP, int(top)))
        if "into-canada" in directions:
            if vehicle == "pedestrian":
                raise BorderError(
                    "CBSA's feed publishes traveller and commercial wait times only — it has "
                    "no pedestrian lanes for travel into Canada. Use direction 'into-us' for "
                    "pedestrian crossings.",
                    reason="unsupported_vehicle",
                    source="cbsa",
                )
            if lane != "standard":
                raise BorderError(
                    "CBSA's feed publishes a single wait per flow with no NEXUS/FAST/ready "
                    "lane breakdown; summarize with lane 'standard' or choose 'into-us'.",
                    reason="unsupported_lane",
                    source="cbsa",
                )
        now = self._clock()

        sections: dict[str, Any] = {}
        for name in directions:
            spec = DIRECTION_SOURCES[name]
            feed, meta = self._load_feed(spec["source"], refresh=refresh)
            pool = [c for c in feed if border == "all" or c["border"] == border]
            stats = self._stats(pool, vehicle, lane, top)
            section: dict[str, Any] = {
                "source": spec["source"],
                "source_label": spec["label"],
                **stats,
                "updated_utc": self._latest_update(pool),
                "fetched_at": meta["fetched_at"],
                "cache_age_seconds": meta["cache_age_seconds"],
                "stale": meta["stale"],
            }
            if meta.get("error"):
                section["cache_error"] = meta["error"]
            if name == "into-us" and border == "all":
                section["by_border"] = {
                    b: self._border_digest([c for c in pool if c["border"] == b], vehicle, lane)
                    for b in ("canada", "mexico")
                }
            sections[name] = section

        return {
            "generated_at": iso_utc(now),
            "vehicle": vehicle,
            "lane": lane,
            "thresholds": dict(BAND_THRESHOLDS),
            "directions": sections,
        }

    # ── result builders ──────────────────────────────────────────────────────

    @staticmethod
    def _crossing_row(crossing: Mapping[str, Any]) -> dict[str, Any]:
        vehicles = [v for v in sources.VEHICLE_ORDER
                    if any(lane["vehicle"] == v for lane in crossing.get("lanes") or ())]
        return {
            "id": crossing["id"],
            "direction": crossing["direction"],
            "source": crossing["source"],
            "border": crossing["border"],
            "port": crossing["port"],
            "crossing": crossing.get("crossing") or None,
            "name": crossing["name"],
            "location": crossing.get("location") or None,
            "hours": crossing.get("hours") or None,
            "port_status": crossing.get("port_status") or None,
            "vehicles": vehicles,
            "updated_text": crossing.get("updated_text"),
            "updated_utc": crossing.get("updated_utc"),
        }

    def _wait_result(
        self,
        direction: str,
        spec: Mapping[str, Any],
        crossing: Mapping[str, Any],
        vehicle: str,
        lane: str,
        meta: Mapping[str, Any],
    ) -> dict[str, Any]:
        readings = sources.lanes_for(crossing, vehicle)
        if not readings:
            available = sorted({v for v in sources.VEHICLE_ORDER
                                if sources.vehicle_available(crossing, v)})
            raise BorderError(
                f"{crossing['name']} publishes no {vehicle} lanes in this feed "
                f"(available: {', '.join(available) or 'none'}).",
                reason="no_lane",
                source=spec["source"],
            )
        if lane == "all":
            selected = next((r for r in readings if r["lane"] == "standard"), readings[0])
            lanes_out = readings
        else:
            selected = next((r for r in readings if r["lane"] == lane), None)
            if selected is None:
                available = ", ".join(r["lane"] for r in readings)
                raise BorderError(
                    f"{crossing['name']} has no {lane} lane for {vehicle} in this feed "
                    f"(available lanes: {available}).",
                    reason="no_lane",
                    source=spec["source"],
                )
            lanes_out = readings

        result: dict[str, Any] = {
            "direction": direction,
            "source": spec["source"],
            "source_label": spec["label"],
            "id": crossing["id"],
            "name": crossing["name"],
            "port": crossing["port"],
            "crossing": crossing.get("crossing") or None,
            "border": crossing["border"],
            "location": crossing.get("location") or None,
            "vehicle": vehicle,
            "lane": lane,
            "status": selected["status"],
            "raw_status": selected["raw_status"],
            "delay_minutes": selected["delay_minutes"],
            "delay_text": selected["delay_text"],
            "lanes_open": selected["lanes_open"],
            "maximum_lanes": selected["maximum_lanes"],
            "update_time": selected.get("update_time") or None,
            "port_status": crossing.get("port_status") or None,
            "hours": crossing.get("hours") or None,
            "updated_text": crossing.get("updated_text"),
            "updated_local": crossing.get("updated_local"),
            "updated_utc": crossing.get("updated_utc"),
            "lanes": [
                {
                    "lane": reading["lane"],
                    "status": reading["status"],
                    "delay_minutes": reading["delay_minutes"],
                    "delay_text": reading["delay_text"],
                    "lanes_open": reading["lanes_open"],
                    "maximum_lanes": reading["maximum_lanes"],
                    "update_time": reading.get("update_time") or None,
                }
                for reading in lanes_out
            ],
            "fetched_at": meta["fetched_at"],
            "cache_age_seconds": meta["cache_age_seconds"],
            "stale": meta["stale"],
        }
        if meta.get("error"):
            result["cache_error"] = meta["error"]
        return result

    # ── statistics ───────────────────────────────────────────────────────────

    @staticmethod
    def _reading(crossing: Mapping[str, Any], vehicle: str, lane: str) -> Mapping[str, Any] | None:
        for reading in crossing.get("lanes") or ():
            if reading["vehicle"] == vehicle and reading["lane"] == lane:
                return reading
        return None

    @staticmethod
    def _band(minutes: int) -> str:
        if minutes <= 0:
            return "no_delay"
        if minutes < BAND_THRESHOLDS["minor"]:
            return "minor"
        if minutes < BAND_THRESHOLDS["moderate"]:
            return "moderate"
        if minutes < BAND_THRESHOLDS["major"]:
            return "major"
        return "severe"

    def _stats(self, crossings: Iterable[Mapping[str, Any]], vehicle: str, lane: str,
               top: int) -> dict[str, Any]:
        crossings = list(crossings)
        counts = {"no_delay": 0, "delayed": 0, "closed": 0, "not_applicable": 0, "no_data": 0}
        bands = {"no_delay": 0, "minor": 0, "moderate": 0, "major": 0, "severe": 0}
        with_lane = 0
        numeric: list[int] = []
        worst: list[tuple[int, str, Mapping[str, Any], Mapping[str, Any]]] = []
        for crossing in crossings:
            reading = self._reading(crossing, vehicle, lane)
            if reading is None:
                continue
            with_lane += 1
            status = reading["status"]
            minutes = reading["delay_minutes"]
            if status == "no_delay":
                counts["no_delay"] += 1
                value = minutes if minutes is not None else 0
                numeric.append(value)
                bands[self._band(value)] += 1
            elif status == "delay":
                counts["delayed"] += 1
                if minutes is not None:
                    numeric.append(minutes)
                    bands[self._band(minutes)] += 1
                    worst.append((minutes, str(crossing["name"]), crossing, reading))
            elif status in counts:
                counts[status] += 1
            else:
                counts["no_data"] += 1
        worst.sort(key=lambda item: (-item[0], item[1]))
        worst_rows = [
            {
                "name": name,
                "port": crossing["port"],
                "crossing": crossing.get("crossing") or None,
                "border": crossing["border"],
                "delay_minutes": minutes,
                "delay_text": reading["delay_text"],
                "lanes_open": reading["lanes_open"],
                "updated_utc": crossing.get("updated_utc"),
            }
            for minutes, name, crossing, reading in worst[:top]
        ]
        return {
            "crossings": len(crossings),
            "with_lane": with_lane,
            "reporting": len(numeric),
            "no_delay": counts["no_delay"],
            "delayed": counts["delayed"],
            "closed": counts["closed"],
            "not_applicable": counts["not_applicable"],
            "no_data": counts["no_data"],
            "bands": bands,
            "average_delay_minutes": round(sum(numeric) / len(numeric), 1) if numeric else None,
            "max_delay_minutes": max(numeric) if numeric else None,
            "worst": worst_rows,
        }

    def _border_digest(self, crossings: Iterable[Mapping[str, Any]], vehicle: str,
                       lane: str) -> dict[str, Any]:
        crossings = list(crossings)
        stats = self._stats(crossings, vehicle, lane, top=0)
        return {
            "crossings": len(crossings),
            "with_lane": stats["with_lane"],
            "reporting": stats["reporting"],
            "average_delay_minutes": stats["average_delay_minutes"],
            "max_delay_minutes": stats["max_delay_minutes"],
        }

    @staticmethod
    def _latest_update(crossings: Iterable[Mapping[str, Any]]) -> str | None:
        stamps = [c["updated_utc"] for c in crossings if c.get("updated_utc")]
        return max(stamps) if stamps else None
