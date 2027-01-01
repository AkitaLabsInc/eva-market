"""Traffic service: cached Ontario 511 incident, construction, condition and alert feeds.

``TrafficService`` reads four Ontario 511 datasets, each cached separately in profile
plugin state for ``cache_ttl_seconds`` (default 120 s):

- events       the keyless ``List/GetData/traffic`` layer (incidents plus incident
               closures), or ``/api/v2/get/event`` when ``ONTARIO_511_API_KEY`` is set
- construction the keyless ``List/GetData/Roadwork`` + ``ConstructionProjects`` layers,
               or ``/api/v2/get/event`` (roadwork rows) + ``/api/v2/get/constructionprojects``
- conditions   the keyless ``List/GetData/RoadConditions`` layer, or
               ``/api/v3/get/roadconditions``
- alerts       the keyless ``/Alert/GetUpdatedAlerts`` + ``/Alert/GetEmergencyAlert``
               pair, or ``/api/v2/get/alerts`` plus the public emergency popup

A failed refresh serves the last cached dataset labelled ``stale`` with the error
attached; with no cache the transport error propagates. Every result carries the
Ontario 511 attribution; no logo is used or bundled.
"""

from __future__ import annotations

import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from . import sources
from .transport import FetchError, HttpTransport

CACHE_EVENTS = "events_feed"
CACHE_CONSTRUCTION = "construction_feed"
CACHE_CONDITIONS = "conditions_feed"
CACHE_ALERTS = "alerts_feed"

DEFAULT_CACHE_TTL = 120  # seconds
DEFAULT_TIMEOUT = 15
DEFAULT_LIMIT = 25
MAX_LIMIT = 200

EVENT_KINDS = ("all", "incidents", "closures")
CONSTRUCTION_KINDS = ("all", "roadwork", "projects")


class TrafficServiceError(RuntimeError):
    """An expected failure the tools report verbatim to the model or user."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TrafficService:
    def __init__(
        self,
        services: Any,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Any] = time.sleep,
    ) -> None:
        self.services = services
        self._clock = clock
        self._sleep = sleep

    # ── settings, secrets, transport ──────────────────────────────────────────

    def _setting_int(self, key: str, default: int, low: int, high: int) -> int:
        value: Any = default
        settings = getattr(self.services, "settings", None)
        if settings is not None:
            try:
                value = settings.get(key, default)
            except Exception:
                value = default
        if value is None:
            value = default
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = default
        return max(low, min(high, number))

    def _cache_ttl(self) -> int:
        return self._setting_int("cache_ttl_seconds", DEFAULT_CACHE_TTL, 0, 86400)

    def _timeout(self) -> int:
        return self._setting_int("request_timeout_seconds", DEFAULT_TIMEOUT, 1, 120)

    def _api_key(self) -> str:
        secrets = getattr(self.services, "secrets", None)
        if secrets is None:
            return ""
        try:
            value = secrets.get("ONTARIO_511_API_KEY")
        except Exception:
            return ""
        return str(value or "").strip()

    def _redact(self, text: str) -> str:
        redaction = getattr(self.services, "redaction", None)
        if redaction is not None:
            try:
                return str(redaction.redact(text))
            except Exception:
                pass
        return str(text)

    def _safe(self, text: str) -> str:
        clipped = " ".join(self._redact(str(text)).split())
        return clipped if len(clipped) <= 240 else clipped[:239] + "…"

    def _transport(self) -> HttpTransport:
        return HttpTransport(
            self.services, timeout=self._timeout(), sleep=self._sleep, redact=self._redact
        )

    def _api_url(self, base: str, key: str) -> str:
        query = urllib.parse.urlencode({"key": key, "format": "json", "lang": "en"})
        return f"{base}?{query}"

    # ── dataset cache ─────────────────────────────────────────────────────────

    def _cached_dataset(self, key: str) -> dict[str, Any] | None:
        entry = self.services.state.get(key, None)
        if (
            isinstance(entry, Mapping)
            and "items" in entry
            and isinstance(entry.get("fetched_ts"), (int, float))
            and not isinstance(entry.get("fetched_ts"), bool)
        ):
            return dict(entry)
        return None

    def _feed_meta(
        self,
        entry: Mapping[str, Any],
        now: float,
        *,
        cached: bool,
        stale: bool,
        cache_error: str | None,
    ) -> dict[str, Any]:
        try:
            fetched_ts = float(entry.get("fetched_ts") or 0.0)
        except (TypeError, ValueError):
            fetched_ts = 0.0
        return {
            "source": entry.get("source") or "public_list",
            "fetched_at": entry.get("fetched_at"),
            "cache_age_seconds": max(0, int(now - fetched_ts)),
            "cached": cached,
            "stale": stale,
            "cache_error": cache_error,
            "notice": entry.get("notice"),
            "record_count": int(entry.get("record_count") or 0),
            "skipped_records": int(entry.get("skipped") or 0),
        }

    def _load_dataset(
        self, key: str, fetch: Callable[[float], dict[str, Any]], *, refresh: bool = False
    ) -> tuple[Any, dict[str, Any]]:
        now = float(self._clock())
        ttl = self._cache_ttl()
        cached = self._cached_dataset(key) if ttl > 0 else None
        if cached is not None and not refresh:
            age = now - float(cached["fetched_ts"])
            if 0 <= age < ttl:
                return cached["items"], self._feed_meta(
                    cached, now, cached=True, stale=False, cache_error=None
                )
        try:
            entry = fetch(now)
        except FetchError as exc:
            if cached is not None:
                return cached["items"], self._feed_meta(
                    cached,
                    now,
                    cached=True,
                    stale=True,
                    cache_error=self._safe(str(exc)),
                )
            raise
        if ttl > 0:
            self.services.state.set(key, entry)
        return entry["items"], self._feed_meta(
            entry, now, cached=False, stale=False, cache_error=None
        )

    def _make_entry(
        self,
        items: Any,
        *,
        source: str,
        now: float,
        notice: str | None,
        skipped: int,
        record_count: int,
    ) -> dict[str, Any]:
        return {
            "fetched_ts": now,
            "fetched_at": iso_utc(now),
            "source": source,
            "notice": notice,
            "skipped": skipped,
            "record_count": record_count,
            "items": items,
        }

    # ── generic fetchers ──────────────────────────────────────────────────────

    def _fetch_public_layer(
        self, layer: str, normalize: Callable[[Mapping[str, Any]], dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], int]:
        """Page through ``POST /List/GetData/<layer>`` (the server caps pages at 100 rows)."""
        transport = self._transport()
        url = sources.LIST_URL_TEMPLATE.format(layer=layer)
        start = 0
        pages = 0
        records_total: int | None = None
        items: list[dict[str, Any]] = []
        seen: set[int] = set()
        skipped = 0
        while pages < sources.MAX_PAGES:
            payload = transport.post_json(
                "Ontario 511",
                url,
                {"draw": 1, "start": start, "length": sources.PAGE_SIZE},
                headers={"Accept": "application/json"},
                allowed_hosts={sources.ONTARIO_511_HOST},
            )
            try:
                page_total, rows = sources.parse_list_page(payload)
            except ValueError as exc:
                raise FetchError(
                    f"Ontario 511: {exc}", provider="Ontario 511", kind="parse"
                ) from exc
            pages += 1
            if records_total is None and page_total is not None:
                records_total = page_total
            if not rows:
                break
            for row in rows:
                try:
                    record = normalize(row)
                except ValueError:
                    skipped += 1
                    continue
                record_id = record.get("id")
                if isinstance(record_id, int):
                    if record_id in seen:
                        continue
                    seen.add(record_id)
                items.append(record)
            start += len(rows)
            if records_total is not None and start >= records_total:
                break
            if records_total is None and len(rows) < sources.PAGE_SIZE:
                break
        return items, skipped

    def _fetch_api_records(
        self, base: str, key: str, normalize: Callable[[Mapping[str, Any]], dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], int]:
        """Fetch one keyed developer-API list (single response, no paging)."""
        transport = self._transport()
        payload = transport.get_json(
            "Ontario 511 API",
            self._api_url(base, key),
            headers={"Accept": "application/json"},
            allowed_hosts={sources.ONTARIO_511_HOST},
        )
        try:
            rows = sources.parse_api_list(payload)
        except ValueError as exc:
            raise FetchError(
                f"Ontario 511 API: {exc}", provider="Ontario 511 API", kind="parse"
            ) from exc
        items: list[dict[str, Any]] = []
        seen: set[int] = set()
        skipped = 0
        for row in rows:
            try:
                record = normalize(row)
            except ValueError:
                skipped += 1
                continue
            record_id = record.get("id")
            if isinstance(record_id, int):
                if record_id in seen:
                    continue
                seen.add(record_id)
            items.append(record)
        return items, skipped

    # ── events ────────────────────────────────────────────────────────────────

    def _fetch_events(self, now: float) -> dict[str, Any]:
        key = self._api_key()
        notice: str | None = None
        if key:
            try:
                items, skipped = self._fetch_api_records(
                    sources.EVENT_API_URL, key, sources.normalize_api_event
                )
                items = [item for item in items if item.get("kind") != "roadwork"]
                return self._make_entry(
                    items,
                    source="api_v2",
                    now=now,
                    notice=None,
                    skipped=skipped,
                    record_count=len(items),
                )
            except FetchError as exc:
                notice = (
                    "Ontario 511 developer API request failed ("
                    + self._safe(str(exc))
                    + "); used the keyless public incident feed instead."
                )
        items, skipped = self._fetch_public_layer(
            sources.LAYER_TRAFFIC, sources.normalize_public_event
        )
        return self._make_entry(
            items,
            source="public_list",
            now=now,
            notice=notice,
            skipped=skipped,
            record_count=len(items),
        )

    # ── construction ──────────────────────────────────────────────────────────

    def _fetch_construction(self, now: float) -> dict[str, Any]:
        key = self._api_key()
        notice: str | None = None
        if key:
            try:
                events, skipped_events = self._fetch_api_records(
                    sources.EVENT_API_URL, key, sources.normalize_api_event
                )
                roadwork = [item for item in events if item.get("kind") == "roadwork"]
                projects, skipped_projects = self._fetch_api_records(
                    sources.PROJECTS_API_URL, key, sources.normalize_api_project
                )
                items = roadwork + projects
                return self._make_entry(
                    items,
                    source="api_v2",
                    now=now,
                    notice=None,
                    skipped=skipped_events + skipped_projects,
                    record_count=len(items),
                )
            except FetchError as exc:
                notice = (
                    "Ontario 511 developer API request failed ("
                    + self._safe(str(exc))
                    + "); used the keyless public roadwork and construction feeds instead."
                )
        items, skipped = self._fetch_public_layer(
            sources.LAYER_ROADWORK, sources.normalize_public_construction
        )
        projects, skipped_projects = self._fetch_public_layer(
            sources.LAYER_PROJECTS, sources.normalize_public_construction
        )
        combined = items + projects
        return self._make_entry(
            combined,
            source="public_list",
            now=now,
            notice=notice,
            skipped=skipped + skipped_projects,
            record_count=len(combined),
        )

    # ── conditions ────────────────────────────────────────────────────────────

    def _fetch_conditions(self, now: float) -> dict[str, Any]:
        key = self._api_key()
        notice: str | None = None
        if key:
            try:
                items, skipped = self._fetch_api_records(
                    sources.ROAD_CONDITIONS_API_URL, key, sources.normalize_api_condition
                )
                return self._make_entry(
                    items,
                    source="api_v3",
                    now=now,
                    notice=None,
                    skipped=skipped,
                    record_count=len(items),
                )
            except FetchError as exc:
                notice = (
                    "Ontario 511 developer API request failed ("
                    + self._safe(str(exc))
                    + "); used the keyless public road-conditions feed instead."
                )
        items, skipped = self._fetch_public_layer(
            sources.LAYER_ROAD_CONDITIONS, sources.normalize_public_condition
        )
        return self._make_entry(
            items,
            source="public_list",
            now=now,
            notice=notice,
            skipped=skipped,
            record_count=len(items),
        )

    # ── alerts ────────────────────────────────────────────────────────────────

    def _fetch_emergency(self) -> dict[str, Any]:
        transport = self._transport()
        payload = transport.get_json(
            "Ontario 511",
            f"{sources.EMERGENCY_ALERT_URL}?lang=en",
            headers={"Accept": "application/json"},
            allowed_hosts={sources.ONTARIO_511_HOST},
        )
        try:
            return sources.normalize_emergency_payload(payload)
        except ValueError as exc:
            raise FetchError(
                f"Ontario 511: {exc}", provider="Ontario 511", kind="parse"
            ) from exc

    def _fetch_alerts(self, now: float) -> dict[str, Any]:
        key = self._api_key()
        notice: str | None = None
        if key:
            try:
                alerts, skipped = self._fetch_api_records(
                    sources.ALERTS_API_URL, key, sources.normalize_api_alert
                )
                emergency = self._fetch_emergency()
                return self._make_entry(
                    {"alerts": alerts, "emergency": emergency},
                    source="api_v2",
                    now=now,
                    notice=None,
                    skipped=skipped,
                    record_count=len(alerts),
                )
            except FetchError as exc:
                notice = (
                    "Ontario 511 developer API request failed ("
                    + self._safe(str(exc))
                    + "); used the keyless public alerts feed instead."
                )
        transport = self._transport()
        payload = transport.get_json(
            "Ontario 511",
            f"{sources.ALERTS_PUBLIC_URL}?lang=en",
            headers={"Accept": "application/json"},
            allowed_hosts={sources.ONTARIO_511_HOST},
        )
        try:
            rows, _hash = sources.parse_public_alerts_payload(payload)
        except ValueError as exc:
            raise FetchError(
                f"Ontario 511: {exc}", provider="Ontario 511", kind="parse"
            ) from exc
        alerts: list[dict[str, Any]] = []
        skipped = 0
        for row in rows:
            try:
                alerts.append(sources.normalize_public_alert(row))
            except ValueError:
                skipped += 1
        emergency = self._fetch_emergency()
        return self._make_entry(
            {"alerts": alerts, "emergency": emergency},
            source="public_list",
            now=now,
            notice=notice,
            skipped=skipped,
            record_count=len(alerts),
        )

    # ── argument validation ───────────────────────────────────────────────────

    @staticmethod
    def _validate_limit(value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("limit must be an integer")
        try:
            limit = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("limit must be an integer") from exc
        if limit < 1 or limit > MAX_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_LIMIT}.")
        return limit

    @staticmethod
    def _validate_offset(value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError("offset must be an integer")
        try:
            offset = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("offset must be an integer") from exc
        if offset < 0:
            raise ValueError("offset must be >= 0")
        return offset

    def _region_filter(self, region: Any) -> str | None:
        if region is None:
            return None
        text = " ".join(str(region).split())
        if not text:
            return None
        canonical = sources.region_lookup(text)
        if canonical is None:
            raise TrafficServiceError(
                f"Unknown region '{text}'. Use one of: {', '.join(sources.REGIONS)}.",
                reason="invalid_arguments",
            )
        return canonical

    @staticmethod
    def _event_kind(kind: Any) -> str:
        text = " ".join(str(kind).split()).lower() if kind is not None else ""
        if not text:
            return "all"
        if text not in EVENT_KINDS:
            raise ValueError(f"kind must be one of: {', '.join(EVENT_KINDS)}.")
        return text

    @staticmethod
    def _construction_kind(kind: Any) -> str:
        text = " ".join(str(kind).split()).lower() if kind is not None else ""
        if not text:
            return "roadwork"
        if text not in CONSTRUCTION_KINDS:
            raise ValueError(f"kind must be one of: {', '.join(CONSTRUCTION_KINDS)}.")
        return text

    # ── public operations ─────────────────────────────────────────────────────

    def events(
        self,
        *,
        highway: Any = None,
        region: Any = None,
        kind: Any = "all",
        query: Any = None,
        limit: Any = DEFAULT_LIMIT,
        offset: Any = 0,
        refresh: bool = False,
    ) -> dict[str, Any]:
        limit_n = self._validate_limit(limit)
        offset_n = self._validate_offset(offset)
        region_n = self._region_filter(region)
        kind_n = self._event_kind(kind)
        highway_text = " ".join(str(highway).split()) if highway is not None else ""
        query_text = " ".join(str(query).split()) if query is not None else ""

        items, feed = self._load_dataset(CACHE_EVENTS, self._fetch_events, refresh=refresh)
        ranked: list[tuple[int, dict[str, Any]]] = []
        for event in items:
            if kind_n != "all" and event.get("kind") != kind_n:
                continue
            if highway_text and not sources.filter_highway(highway_text, event.get("roadway")):
                continue
            if region_n is not None and event.get("region") != region_n:
                continue
            score = 0
            if query_text:
                score = sources.score_event_query(query_text, event)
                if score <= 0:
                    continue
            ranked.append((score, event))
        if query_text:
            ranked.sort(key=lambda pair: (-pair[0], pair[1].get("id") or 0))
        else:
            ranked.sort(
                key=lambda pair: (pair[1].get("last_updated") or "", pair[1].get("id") or 0),
                reverse=True,
            )
        total = len(ranked)
        page = [event for _score, event in ranked[offset_n : offset_n + limit_n]]
        return {
            "attribution": sources.ATTRIBUTION,
            "feed": feed,
            "total": total,
            "count": len(page),
            "offset": offset_n,
            "limit": limit_n,
            "events": page,
        }

    def construction(
        self,
        *,
        kind: Any = "roadwork",
        highway: Any = None,
        region: Any = None,
        query: Any = None,
        limit: Any = DEFAULT_LIMIT,
        offset: Any = 0,
        refresh: bool = False,
    ) -> dict[str, Any]:
        limit_n = self._validate_limit(limit)
        offset_n = self._validate_offset(offset)
        region_n = self._region_filter(region)
        kind_n = self._construction_kind(kind)
        highway_text = " ".join(str(highway).split()) if highway is not None else ""
        query_text = " ".join(str(query).split()) if query is not None else ""

        items, feed = self._load_dataset(CACHE_CONSTRUCTION, self._fetch_construction, refresh=refresh)
        ranked: list[tuple[int, dict[str, Any]]] = []
        for record in items:
            if kind_n != "all" and record.get("kind") != kind_n:
                continue
            if highway_text and not sources.filter_highway(highway_text, record.get("roadway")):
                continue
            if region_n is not None and record.get("region") != region_n:
                continue
            score = 0
            if query_text:
                score = sources.score_construction_query(query_text, record)
                if score <= 0:
                    continue
            ranked.append((score, record))
        if query_text:
            ranked.sort(key=lambda pair: (-pair[0], pair[1].get("id") or 0))
        else:
            ranked.sort(
                key=lambda pair: (pair[1].get("last_updated") or "", pair[1].get("id") or 0),
                reverse=True,
            )
        total = len(ranked)
        page = [record for _score, record in ranked[offset_n : offset_n + limit_n]]
        return {
            "attribution": sources.ATTRIBUTION,
            "feed": feed,
            "total": total,
            "count": len(page),
            "offset": offset_n,
            "limit": limit_n,
            "construction": page,
        }

    @staticmethod
    def _roadway_sort_key(row: Mapping[str, Any]) -> tuple[int, int, str, int]:
        roadway = str(row.get("roadway") or "").strip()
        if roadway.isdigit():
            return (0, int(roadway), "", int(row.get("id") or 0))
        return (1, 0, sources.normalize_text(roadway), int(row.get("id") or 0))

    def conditions(
        self,
        *,
        highway: Any = None,
        region: Any = None,
        condition: Any = None,
        query: Any = None,
        limit: Any = DEFAULT_LIMIT,
        offset: Any = 0,
        refresh: bool = False,
    ) -> dict[str, Any]:
        limit_n = self._validate_limit(limit)
        offset_n = self._validate_offset(offset)
        region_n = self._region_filter(region)
        highway_text = " ".join(str(highway).split()) if highway is not None else ""
        condition_text = " ".join(str(condition).split()) if condition is not None else ""
        query_text = " ".join(str(query).split()) if query is not None else ""

        items, feed = self._load_dataset(CACHE_CONDITIONS, self._fetch_conditions, refresh=refresh)
        ranked: list[tuple[int, dict[str, Any]]] = []
        for row in items:
            if highway_text and not sources.filter_highway(highway_text, row.get("roadway")):
                continue
            if region_n is not None and row.get("region") != region_n:
                continue
            if condition_text:
                combined = " ".join(
                    [part for part in [row.get("condition")] + list(row.get("secondary_conditions") or []) if part]
                )
                if not sources.filter_matches(condition_text, combined):
                    continue
            score = 0
            if query_text:
                score = sources.score_condition_query(query_text, row)
                if score <= 0:
                    continue
            ranked.append((score, row))
        if query_text:
            ranked.sort(key=lambda pair: (-pair[0], pair[1].get("id") or 0))
        else:
            ranked.sort(key=lambda pair: self._roadway_sort_key(pair[1]))
        total = len(ranked)
        page = [row for _score, row in ranked[offset_n : offset_n + limit_n]]
        return {
            "attribution": sources.ATTRIBUTION,
            "feed": feed,
            "total": total,
            "count": len(page),
            "offset": offset_n,
            "limit": limit_n,
            "conditions": page,
        }

    def alerts(
        self,
        *,
        region: Any = None,
        high_importance_only: bool = False,
        query: Any = None,
        limit: Any = DEFAULT_LIMIT,
        offset: Any = 0,
        refresh: bool = False,
    ) -> dict[str, Any]:
        limit_n = self._validate_limit(limit)
        offset_n = self._validate_offset(offset)
        region_n = self._region_filter(region)
        query_text = " ".join(str(query).split()) if query is not None else ""

        payload, feed = self._load_dataset(CACHE_ALERTS, self._fetch_alerts, refresh=refresh)
        ranked: list[tuple[int, dict[str, Any]]] = []
        for alert in payload.get("alerts") or ():
            if region_n is not None:
                regions = alert.get("regions") or []
                # Alerts with no regions are province-wide and match every region filter.
                if regions and region_n not in regions:
                    continue
            if high_importance_only and not alert.get("high_importance"):
                continue
            score = 0
            if query_text:
                score = sources.score_alert_query(query_text, alert)
                if score <= 0:
                    continue
            ranked.append((score, alert))
        if query_text:
            ranked.sort(key=lambda pair: (-pair[0], pair[1].get("id") or 0))
        else:
            ranked.sort(
                key=lambda pair: (
                    -int(bool(pair[1].get("high_importance"))),
                    pair[1].get("id") or 0,
                )
            )
        total = len(ranked)
        page = [alert for _score, alert in ranked[offset_n : offset_n + limit_n]]
        return {
            "attribution": sources.ATTRIBUTION,
            "feed": feed,
            "total": total,
            "count": len(page),
            "offset": offset_n,
            "limit": limit_n,
            "alerts": page,
            "emergency": payload.get("emergency") or sources.normalize_emergency_payload(None),
        }
