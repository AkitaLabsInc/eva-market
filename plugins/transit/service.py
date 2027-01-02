"""Transit service: catalog discovery, Transitland, TTC, TfL, keyed agency feeds and alerts.

``TransitService`` is the single orchestrator behind every tool and CLI command:

- Mobility Database catalog discovery (GitHub catalog JSON, CSV bulk fallback)
- Transitland v2 stop search, departures and feed alerts (TRANSITLAND_API_KEY)
- keyless TTC GTFS-RT textproto (vehicles, subway/surface trips, alerts)
- keyless TfL Unified API line statuses (alerts) and arrival predictions (departures)
- keyed agency realtime feeds: GO/Metrolinx JSON, STM and TransLink protobuf
- Nominatim place geocoding for proximity search (cached in profile state)

Only the Mobility Database catalog and geocode lookups are cached; every realtime feed is
fetched fresh on each call. Error messages never include API keys or URLs that carry them.
"""

from __future__ import annotations

import math
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from . import catalog, gtfsrt, tfl, transitland, ttc
from .gtfsrt import ProtobufError
from .transport import FetchError, HttpTransport

# ── constants ──────────────────────────────────────────────────────────────────

CATALOG_ATTRIBUTION = (
    "Mobility Database catalog metadata (https://mobilitydatabase.org) — CC0 1.0; "
    "each feed keeps its own licence (see license_url)"
)
NOMINATIM_HOST = "nominatim.openstreetmap.org"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
GEOCODE_ATTRIBUTION = "© OpenStreetMap contributors (Nominatim, ODbL)"

DEFAULT_CATALOG_TTL = 86400
DEFAULT_GEOCODE_TTL = 2592000
DEFAULT_TIMEOUT = 15
DEFAULT_DETAIL_FETCH_LIMIT = 30
MIN_DETAIL_FETCH_LIMIT = 1
MAX_DETAIL_FETCH_LIMIT = 100
MAX_RAW_CACHE = 200
MAX_GEOCODE_CACHE = 500

DEFAULT_FEED_LIMIT = 20
MAX_FEED_LIMIT = 100
DEFAULT_NEARBY_LIMIT = 10
MAX_NEARBY_LIMIT = 50
DEFAULT_RADIUS_M = 800
MIN_RADIUS_M = 100
MAX_RADIUS_M = 10000
DEFAULT_DEPARTURE_LIMIT = 10
MAX_DEPARTURE_LIMIT = 50
DEFAULT_NEXT_SECONDS = 3600
MIN_NEXT_SECONDS = 60
MAX_NEXT_SECONDS = 86400
DEFAULT_TTC_LIMIT = 50
MAX_TTC_LIMIT = 500
DEFAULT_ALERT_LIMIT = 25
MAX_ALERT_LIMIT = 200
DEFAULT_AGENCY_LIMIT = 50
MAX_AGENCY_LIMIT = 500
MIN_RADIUS_KM = 0.1
MAX_RADIUS_KM = 50.0

RELATIVE_DATES = (
    "TODAY", "YESTERDAY", "TOMORROW",
    "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY",
    "NEXT_MONDAY", "NEXT_TUESDAY", "NEXT_WEDNESDAY", "NEXT_THURSDAY", "NEXT_FRIDAY",
    "NEXT_SATURDAY", "NEXT_SUNDAY",
)

ALERT_SOURCES = ("ttc", "transitland", "go", "translink", "tfl")
AGENCIES = ("go", "stm", "translink")
AGENCY_KINDS = ("vehicles", "trip_updates", "alerts")
DEPARTURE_SOURCES = ("transitland", "tfl")

# Agency realtime endpoints (base URL, path per kind, auth style, format, attribution)
AGENCY_ENDPOINTS: dict[str, dict[str, Any]] = {
    "go": {
        "base": "https://api.openmetrolinx.com/OpenDataAPI/api/V1/Gtfs/Feed/",
        "paths": {"vehicles": "VehiclePosition", "trip_updates": "TripUpdates", "alerts": "Alerts"},
        "param": "key",
        "header": None,
        "secret": "GO_API_KEY",
        "format": "json",
        "host": "api.openmetrolinx.com",
        "label": "GO Transit (Metrolinx)",
        "attribution": (
            "GO Transit / Metrolinx GTFS-Realtime (https://www.gotransit.com) — data as "
            "published by Metrolinx under the Open Government Licence – Ontario – Metrolinx"
        ),
    },
    "stm": {
        "base": "https://api.stm.info/pub/od/gtfs-rt/ic/v2/",
        "paths": {"vehicles": "vehiclePositions", "trip_updates": "tripUpdates", "alerts": None},
        "param": None,
        "header": "apiKey",
        "secret": "STM_API_KEY",
        "format": "protobuf",
        "host": "api.stm.info",
        "label": "STM (Montréal)",
        "attribution": (
            "Société de transport de Montréal (STM) GTFS-Realtime (https://api.stm.info) — "
            "data as published by the STM"
        ),
    },
    "translink": {
        "base": "https://gtfsapi.translink.ca/v3/",
        "paths": {"vehicles": "gtfsposition", "trip_updates": "gtfsrealtime", "alerts": "gtfsalerts"},
        "param": "apikey",
        "header": None,
        "secret": "TRANSLINK_API_KEY",
        "format": "protobuf",
        "host": "gtfsapi.translink.ca",
        "label": "TransLink (Metro Vancouver)",
        "attribution": (
            "TransLink GTFS-Realtime (https://gtfsapi.translink.ca) — data as published by "
            "TransLink"
        ),
    },
}

SECRET_ENV = {
    "transitland": "TRANSITLAND_API_KEY",
    "go": "GO_API_KEY",
    "stm": "STM_API_KEY",
    "translink": "TRANSLINK_API_KEY",
}


class TransitServiceError(RuntimeError):
    """An expected failure the tools report verbatim to the model or user."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# ── small shared helpers ───────────────────────────────────────────────────────


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres between two WGS84 points."""
    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def _now_iso(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _split_filter(value: str | None) -> set[str]:
    if not value:
        return set()
    return {part.strip().lower() for part in str(value).split(",") if part.strip()}


def _match_query_text(query: str | None, *parts: Any) -> bool:
    """All whitespace-separated query tokens must appear in the lowercased haystack."""
    if not query or not str(query).strip():
        return True
    haystack = " ".join(str(part) for part in parts if part).lower()
    tokens = [token for token in str(query).lower().split() if token]
    return all(token in haystack for token in tokens)


def _paging(items: list[Any], limit: int, offset: int) -> tuple[list[Any], int, int]:
    total = len(items)
    page = items[offset : offset + limit]
    return page, total, len(page)


class TransitService:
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

    def _catalog_ttl(self) -> int:
        return self._setting_int("catalog_cache_ttl_seconds", DEFAULT_CATALOG_TTL, 0, 604800)

    def _setting_str(self, key: str, default: str = "") -> str:
        value: Any = default
        settings = getattr(self.services, "settings", None)
        if settings is not None:
            try:
                value = settings.get(key, default)
            except Exception:
                value = default
        if value is None:
            return default
        return str(value).strip()

    def _tfl_app_key(self) -> str:
        return self._setting_str("tfl_app_key")

    def _geocode_ttl(self) -> int:
        return self._setting_int("geocode_cache_ttl_seconds", DEFAULT_GEOCODE_TTL, 0, 31536000)

    def _timeout(self) -> int:
        return self._setting_int("request_timeout_seconds", DEFAULT_TIMEOUT, 1, 120)

    def _detail_limit(self) -> int:
        return self._setting_int(
            "catalog_detail_fetch_limit",
            DEFAULT_DETAIL_FETCH_LIMIT,
            MIN_DETAIL_FETCH_LIMIT,
            MAX_DETAIL_FETCH_LIMIT,
        )

    def _secret(self, name: str) -> str:
        secrets = getattr(self.services, "secrets", None)
        if secrets is None:
            return ""
        try:
            value = secrets.get(name)
        except Exception:
            return ""
        return str(value or "").strip()

    def _require_key(self, source: str) -> str:
        env_name = SECRET_ENV.get(source, "TRANSITLAND_API_KEY")
        key = self._secret(env_name)
        if not key:
            hint = {
                "transitland": "a free Transitland v2 API key from https://www.transit.land/documentation/rest-api/",
                "go": "a GO Transit / Metrolinx OpenDataAPI key from https://api.openmetrolinx.com/OpenDataAPI/Help",
                "stm": "an STM API key from https://portail.developpeurs.stm.info/apihub/",
                "translink": "a TransLink Open API key from https://www.translink.ca/about-us/doing-business-with-translink/app-developer-resources",
            }.get(source, "")
            if hint:
                raise TransitServiceError(
                    f"{env_name} is not configured. Set it with `eva secrets set "
                    f"{env_name}` ({hint}).",
                    reason="missing_api_key",
                )
            raise TransitServiceError(
                f"{env_name} is not configured.", reason="missing_api_key"
            )
        return key

    def _redact(self, text: str) -> str:
        redacted = str(text)
        redaction = getattr(self.services, "redaction", None)
        if redaction is not None:
            try:
                redacted = str(redaction.redact(redacted))
            except Exception:
                pass
        for name in (
            "TRANSITLAND_API_KEY",
            "GO_API_KEY",
            "STM_API_KEY",
            "TRANSLINK_API_KEY",
        ):
            key = self._secret(name)
            if key and len(key) >= 4:
                redacted = redacted.replace(key, "***")
        app_key = self._tfl_app_key()
        if app_key and len(app_key) >= 4:
            redacted = redacted.replace(app_key, "***")
        return redacted

    def _safe(self, text: str) -> str:
        clipped = " ".join(self._redact(str(text)).split())
        return clipped if len(clipped) <= 240 else clipped[:239] + "…"

    def _transport(self) -> HttpTransport:
        return HttpTransport(
            self.services, timeout=self._timeout(), sleep=self._sleep, redact=self._redact
        )

    # ── state caches ──────────────────────────────────────────────────────────

    def _state_get(self, key: str, default: Any = None) -> Any:
        state = getattr(self.services, "state", None)
        if state is None:
            return default
        try:
            return state.get(key, default)
        except Exception:
            return default

    def _state_set(self, key: str, value: Any) -> None:
        state = getattr(self.services, "state", None)
        if state is None:
            return
        try:
            state.set(key, value)
        except Exception:
            pass

    def _data_dir(self) -> Path | None:
        try:
            directory = getattr(self.services, "data_dir", None)
            return Path(directory) if directory is not None else None
        except Exception:
            return None

    # ── Nominatim geocoding ───────────────────────────────────────────────────

    def _geocode_cache(self) -> dict[str, Any]:
        raw = self._state_get("geocode", None)
        if not isinstance(raw, Mapping):
            return {}
        return {str(key): dict(value) for key, value in raw.items() if isinstance(value, Mapping)}

    def _geocode(self, place: str, *, refresh: bool = False) -> dict[str, Any]:
        cleaned = " ".join(str(place).split())
        if not cleaned:
            raise ValueError("place must not be blank")
        key = cleaned.lower()
        now = float(self._clock())
        ttl = self._geocode_ttl()
        cache = self._geocode_cache()
        cached = cache.get(key)
        if (
            cached is not None
            and not refresh
            and ttl > 0
            and 0 <= now - float(cached.get("fetched_ts") or 0) < ttl
        ):
            return {
                "display_name": cached.get("display_name"),
                "latitude": cached.get("latitude"),
                "longitude": cached.get("longitude"),
                "source": "nominatim",
                "cached": True,
            }
        query = urllib.parse.urlencode(
            {"q": cleaned, "format": "jsonv2", "limit": 1, "accept-language": "en"}
        )
        payload = self._transport().get_json(
            "OpenStreetMap Nominatim",
            f"{NOMINATIM_URL}?{query}",
            headers={"Accept": "application/json"},
            allowed_hosts={NOMINATIM_HOST},
        )
        if not isinstance(payload, list) or not payload:
            raise TransitServiceError(
                f"Place not found: {cleaned!r} (try a nearby town or pass lat/lon).",
                reason="place_not_found",
            )
        first = payload[0] if isinstance(payload[0], Mapping) else {}
        try:
            lat = float(first.get("lat"))
            lon = float(first.get("lon"))
        except (TypeError, ValueError) as exc:
            raise TransitServiceError(
                f"Geocoding returned no coordinates for {cleaned!r}.", reason="geocode_failed"
            ) from exc
        resolved = {
            "display_name": str(first.get("display_name") or cleaned),
            "latitude": lat,
            "longitude": lon,
        }
        if ttl > 0:
            cache[key] = {**resolved, "fetched_ts": now}
            if len(cache) > MAX_GEOCODE_CACHE:
                ordered = sorted(
                    cache.items(),
                    key=lambda item: float(item[1].get("fetched_ts") or 0),
                    reverse=True,
                )
                cache = dict(ordered[:MAX_GEOCODE_CACHE])
            self._state_set("geocode", cache)
        return {**resolved, "source": "nominatim", "cached": False}

    # ── Mobility Database catalog ─────────────────────────────────────────────

    def _load_tree(self, *, refresh: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        now = float(self._clock())
        ttl = self._catalog_ttl()
        cached = self._state_get("catalog_tree", None)
        cached_entries = None
        if (
            isinstance(cached, Mapping)
            and isinstance(cached.get("entries"), list)
            and isinstance(cached.get("fetched_ts"), (int, float))
        ):
            cached_entries = cached
        if cached_entries is not None and not refresh and ttl > 0:
            age = now - float(cached_entries["fetched_ts"])
            if 0 <= age < ttl:
                return list(cached_entries["entries"]), {
                    "source": "github_catalog_json",
                    "fetched_at": cached_entries.get("fetched_at"),
                    "cache_age_seconds": max(0, int(age)),
                    "cached": True,
                    "stale": False,
                    "cache_error": None,
                }
        try:
            payload = self._transport().get_json(
                "Mobility Database catalog",
                catalog.TREE_URL,
                headers={"Accept": "application/vnd.github+json"},
                allowed_hosts=catalog.GITHUB_HOSTS,
            )
            entries = catalog.parse_catalog_tree(payload)
        except FetchError as exc:
            if cached_entries is not None:
                now = float(self._clock())
                return list(cached_entries["entries"]), {
                    "source": "github_catalog_json",
                    "fetched_at": cached_entries.get("fetched_at"),
                    "cache_age_seconds": max(0, int(now - float(cached_entries["fetched_ts"]))),
                    "cached": True,
                    "stale": True,
                    "cache_error": self._safe(str(exc)),
                }
            raise
        entry = {"fetched_ts": now, "fetched_at": _now_iso(now), "entries": entries}
        if ttl > 0:
            self._state_set("catalog_tree", entry)
        return entries, {
            "source": "github_catalog_json",
            "fetched_at": entry["fetched_at"],
            "cache_age_seconds": 0,
            "cached": False,
            "stale": False,
            "cache_error": None,
        }

    def _csv_path(self) -> Path | None:
        directory = self._data_dir()
        if directory is None:
            return None
        return directory / "catalog" / "feeds_v2.csv"

    def _load_csv(self, *, refresh: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        now = float(self._clock())
        ttl = self._catalog_ttl()
        meta = self._state_get("catalog_csv", None)
        path = self._csv_path()
        usable_meta = (
            isinstance(meta, Mapping)
            and isinstance(meta.get("fetched_ts"), (int, float))
            and path is not None
            and path.is_file()
        )
        if usable_meta and not refresh and ttl > 0:
            age = now - float(meta["fetched_ts"])
            if 0 <= age < ttl:
                try:
                    records = catalog.parse_csv_catalog(path.read_text(encoding="utf-8"))
                    return records, {
                        "source": "mobility_database_csv",
                        "fetched_at": meta.get("fetched_at"),
                        "cache_age_seconds": max(0, int(age)),
                        "cached": True,
                        "stale": False,
                        "cache_error": None,
                    }
                except OSError:
                    pass
        try:
            _, _, body = self._transport().get_bytes(
                "Mobility Database catalog",
                catalog.CSV_URL,
                headers={"Accept": "text/csv, */*;q=0.5"},
                allowed_hosts=catalog.CSV_HOSTS,
                max_bytes=12 * 1024 * 1024,
            )
            text = body.decode("utf-8", "replace")
            records = catalog.parse_csv_catalog(text)
            if not records:
                raise FetchError(
                    "Mobility Database catalog: CSV export had no GTFS feeds",
                    provider="Mobility Database catalog",
                    kind="parse",
                )
            if path is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".csv.tmp")
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(path)
        except FetchError as exc:
            if usable_meta:
                try:
                    records = catalog.parse_csv_catalog(path.read_text(encoding="utf-8"))
                    return records, {
                        "source": "mobility_database_csv",
                        "fetched_at": meta.get("fetched_at"),
                        "cache_age_seconds": max(0, int(now - float(meta["fetched_ts"]))),
                        "cached": True,
                        "stale": True,
                        "cache_error": self._safe(str(exc)),
                    }
                except OSError:
                    pass
            raise
        except OSError as exc:
            raise FetchError(
                f"Mobility Database catalog: could not cache CSV export ({type(exc).__name__})",
                provider="Mobility Database catalog",
                kind="error",
            ) from exc
        entry = {
            "fetched_ts": now,
            "fetched_at": _now_iso(now),
            "record_count": len(records),
        }
        if ttl > 0:
            self._state_set("catalog_csv", entry)
        return records, {
            "source": "mobility_database_csv",
            "fetched_at": entry["fetched_at"],
            "cache_age_seconds": 0,
            "cached": False,
            "stale": False,
            "cache_error": None,
        }

    def _raw_feed_cache(self) -> dict[str, Any]:
        raw = self._state_get("catalog_raw", None)
        if not isinstance(raw, Mapping):
            return {}
        return {str(key): dict(value) for key, value in raw.items() if isinstance(value, Mapping)}

    def _raw_feed_json(
        self, entry: Mapping[str, Any], *, refresh: bool = False
    ) -> dict[str, Any]:
        path = str(entry.get("path") or "")
        now = float(self._clock())
        ttl = self._catalog_ttl()
        cache = self._raw_feed_cache()
        cached = cache.get(path)
        if (
            cached is not None
            and not refresh
            and ttl > 0
            and 0 <= now - float(cached.get("fetched_ts") or 0) < ttl
            and isinstance(cached.get("payload"), Mapping)
        ):
            return dict(cached["payload"])
        payload = self._transport().get_json(
            "Mobility Database catalog",
            str(entry.get("raw_url") or ""),
            headers={"Accept": "application/json"},
            allowed_hosts=catalog.GITHUB_HOSTS,
        )
        if not isinstance(payload, Mapping):
            raise FetchError(
                "Mobility Database catalog: feed JSON was not an object",
                provider="Mobility Database catalog",
                kind="parse",
            )
        if ttl > 0:
            cache[path] = {"fetched_ts": now, "payload": dict(payload)}
            if len(cache) > MAX_RAW_CACHE:
                ordered = sorted(
                    cache.items(),
                    key=lambda item: float(item[1].get("fetched_ts") or 0),
                    reverse=True,
                )
                cache = dict(ordered[:MAX_RAW_CACHE])
            self._state_set("catalog_raw", cache)
        return dict(payload)

    def _feed_detail(
        self,
        entry: Mapping[str, Any],
        schedule_by_id: Mapping[int, Mapping[str, Any]],
        *,
        refresh: bool = False,
    ) -> dict[str, Any]:
        payload = self._raw_feed_json(entry, refresh=refresh)
        static_payload = None
        if entry.get("kind") == "realtime":
            refs = payload.get("static_reference")
            ref_list = refs if isinstance(refs, list) else ([refs] if refs else [])
            wanted: list[int] = []
            for ref in ref_list:
                text = str(ref).strip()
                if text.lower().startswith("mdb-"):
                    text = text[4:]
                if text.isdigit():
                    wanted.append(int(text))
            if wanted and not isinstance(payload.get("location"), Mapping):
                static_entry = schedule_by_id.get(wanted[0])
                if static_entry is not None:
                    try:
                        static_payload = self._raw_feed_json(static_entry, refresh=refresh)
                    except FetchError:
                        static_payload = None
        try:
            return catalog.normalize_feed_json(payload, entry, static_payload=static_payload)
        except ValueError as exc:
            raise FetchError(
                f"Mobility Database catalog: {exc}",
                provider="Mobility Database catalog",
                kind="parse",
            ) from exc

    def _fetch_details(
        self,
        entries: list[Mapping[str, Any]],
        schedule_by_id: Mapping[int, Mapping[str, Any]],
        *,
        refresh: bool,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        records: list[dict[str, Any]] = []
        errors: list[str] = []
        first_error: FetchError | None = None
        for entry in entries:
            try:
                records.append(self._feed_detail(entry, schedule_by_id, refresh=refresh))
            except FetchError as exc:
                if first_error is None:
                    first_error = exc
                errors.append(self._safe(str(exc)))
        if entries and not records and first_error is not None:
            raise first_error
        return records, errors

    def _feeds_transitland(
        self,
        *,
        query: str | None,
        data_type: str,
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        if data_type not in catalog.DATA_TYPES:
            raise ValueError("data_type must be 'all', 'gtfs' or 'gtfs_rt'")
        key = self._require_key("transitland")
        spec = {"gtfs": "gtfs", "gtfs_rt": "gtfs-rt"}.get(data_type)
        fetched_limit = min(transitland.MAX_FEED_LIMIT, limit + offset)
        feeds = transitland.search_feeds(
            self._transport(), key, query=query, spec=spec, limit=fetched_limit
        )
        page = feeds[offset : offset + limit]
        now = float(self._clock())
        return {
            "attribution": transitland.ATTRIBUTION,
            "catalog": {
                "source": "transitland",
                "fetched_at": _now_iso(now),
                "cache_age_seconds": 0,
                "cached": False,
                "stale": False,
                "cache_error": None,
                "notice": None,
                "index_entries": None,
                "candidates": len(feeds),
                "truncated": False,
            },
            "total": len(feeds),
            "count": len(page),
            "offset": offset,
            "limit": limit,
            "feeds": page,
        }

    def feeds(
        self,
        *,
        query: str | None = None,
        country: str | None = None,
        data_type: str = "all",
        entity_type: str | None = None,
        mdb_id: int | None = None,
        status: str = "any",
        source: str = "mobility_database",
        limit: int = DEFAULT_FEED_LIMIT,
        offset: int = 0,
        refresh: bool = False,
    ) -> dict[str, Any]:
        if limit < 1 or limit > MAX_FEED_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_FEED_LIMIT}")
        if offset < 0:
            raise ValueError("offset must be 0 or greater")
        if source == "transitland":
            if country or entity_type or mdb_id is not None or status != "any":
                raise ValueError(
                    "country, entity_type, mdb_id and status filters apply to the "
                    "mobility_database source only"
                )
            return self._feeds_transitland(
                query=query, data_type=data_type, limit=limit, offset=offset
            )
        if source != "mobility_database":
            raise ValueError("source must be 'mobility_database' or 'transitland'")
        if data_type not in catalog.DATA_TYPES:
            raise ValueError("data_type must be 'all', 'gtfs' or 'gtfs_rt'")
        if entity_type is not None and entity_type not in catalog.ENTITY_TYPES:
            raise ValueError("entity_type must be 'vp', 'tu' or 'sa'")
        if status not in catalog.STATUSES:
            raise ValueError(f"status must be one of {', '.join(catalog.STATUSES)}")
        if query is not None and not str(query).strip():
            query = None
        if country is not None and not str(country).strip():
            country = None

        detail_limit = self._detail_limit()
        tree_error: str | None = None
        entries: list[dict[str, Any]] | None = None
        tree_meta: dict[str, Any] | None = None
        try:
            entries, tree_meta = self._load_tree(refresh=refresh)
        except FetchError as exc:
            tree_error = self._safe(str(exc))

        ranked: list[tuple[int, Mapping[str, Any]]] | None = None
        total_candidates = 0
        if entries is not None:
            ranked = catalog.index_matches(
                entries,
                query=query,
                country=country,
                data_type=data_type,
                entity_type=entity_type,
                mdb_id=mdb_id,
            )
            total_candidates = len(ranked)
            if status == "any" and total_candidates <= detail_limit:
                schedule_by_id = {
                    int(item["mdb_source_id"]): item
                    for item in entries
                    if item.get("kind") == "schedule" and item.get("mdb_source_id") is not None
                }
                page_entries = [entry for _, entry in ranked[offset : offset + limit]]
                feeds, errors = self._fetch_details(
                    page_entries, schedule_by_id, refresh=refresh
                )
                notice = None
                if errors:
                    notice = f"Skipped {len(errors)} catalog file(s) that could not be fetched."
                return {
                    "attribution": CATALOG_ATTRIBUTION,
                    "catalog": {
                        "source": "github_catalog_json",
                        "fetched_at": tree_meta.get("fetched_at"),
                        "cache_age_seconds": tree_meta.get("cache_age_seconds"),
                        "cached": tree_meta.get("cached"),
                        "stale": tree_meta.get("stale"),
                        "cache_error": tree_meta.get("cache_error"),
                        "notice": notice,
                        "index_entries": len(entries),
                        "candidates": total_candidates,
                        "truncated": False,
                    },
                    "total": total_candidates,
                    "count": len(feeds),
                    "offset": offset,
                    "limit": limit,
                    "feeds": feeds,
                }

        # Broad query (or a status filter, or the GitHub listing failed): use the CSV export.
        csv_error: str | None = None
        try:
            records, csv_meta = self._load_csv(refresh=refresh)
        except FetchError as exc:
            csv_error = self._safe(str(exc))
            if entries is None:
                raise
            schedule_by_id = {
                int(item["mdb_source_id"]): item
                for item in entries
                if item.get("kind") == "schedule" and item.get("mdb_source_id") is not None
            }
            page_entries = [entry for _, entry in (ranked or [])[offset : offset + limit]]
            feeds, errors = self._fetch_details(page_entries, schedule_by_id, refresh=refresh)
            if status != "any":
                feeds = [feed for feed in feeds if (feed.get("status") or "") == status]
            fetched_total = min(total_candidates, offset + len(page_entries))
            notice = (
                "Mobility Database CSV export unavailable; examined only the first "
                f"{len(page_entries)} of {total_candidates} matching catalog file(s)."
            )
            if errors:
                notice += f" Skipped {len(errors)} file(s) that could not be fetched."
            return {
                "attribution": CATALOG_ATTRIBUTION,
                "catalog": {
                    "source": "github_catalog_json",
                    "fetched_at": tree_meta.get("fetched_at") if tree_meta else None,
                    "cache_age_seconds": tree_meta.get("cache_age_seconds") if tree_meta else None,
                    "cached": tree_meta.get("cached") if tree_meta else None,
                    "stale": tree_meta.get("stale") if tree_meta else None,
                    "cache_error": tree_meta.get("cache_error") if tree_meta else None,
                    "notice": notice,
                    "index_entries": len(entries),
                    "candidates": total_candidates,
                    "truncated": True,
                },
                "total": total_candidates if status == "any" else len(feeds),
                "count": len(feeds),
                "offset": offset,
                "limit": limit,
                "feeds": feeds,
            }

        matches = catalog.search_csv_records(
            records,
            query=query,
            country=country,
            data_type=data_type,
            entity_type=entity_type,
            mdb_id=mdb_id,
            status=status,
        )
        total = len(matches)
        page = matches[offset : offset + limit]
        notice = None
        if csv_error:
            notice = f"Mobility Database CSV export refresh failed ({csv_error}); served cached data."
        elif tree_error:
            notice = f"GitHub catalog listing unavailable ({tree_error}); used the Mobility Database CSV export."
        elif total_candidates > detail_limit and status == "any":
            notice = (
                f"{total_candidates} catalog entries matched; used the Mobility Database CSV "
                "export (which also lists sources beyond the GitHub catalog files)."
            )
        return {
            "attribution": CATALOG_ATTRIBUTION,
            "catalog": {
                "source": "mobility_database_csv",
                "fetched_at": csv_meta.get("fetched_at"),
                "cache_age_seconds": csv_meta.get("cache_age_seconds"),
                "cached": csv_meta.get("cached"),
                "stale": csv_meta.get("stale"),
                "cache_error": csv_meta.get("cache_error"),
                "notice": notice,
                "index_entries": len(records),
                "candidates": total,
                "truncated": False,
            },
            "total": total,
            "count": len(page),
            "offset": offset,
            "limit": limit,
            "feeds": page,
        }

    # ── Transitland: nearby stops and departures ──────────────────────────────

    def nearby(
        self,
        *,
        place: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        radius_m: int = DEFAULT_RADIUS_M,
        limit: int = DEFAULT_NEARBY_LIMIT,
        routes: bool = True,
        alerts: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        if limit < 1 or limit > MAX_NEARBY_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_NEARBY_LIMIT}")
        if radius_m < MIN_RADIUS_M or radius_m > MAX_RADIUS_M:
            raise ValueError(
                f"radius_m must be between {MIN_RADIUS_M} and {MAX_RADIUS_M} "
                "(Transitland's maximum search radius is 10 km)"
            )
        has_place = bool(place and str(place).strip())
        has_coords = lat is not None or lon is not None
        if has_place and has_coords:
            raise ValueError("provide either place OR both lat and lon, not both")
        if not has_place and (lat is None or lon is None):
            raise ValueError("provide a place name OR both lat and lon")
        if lat is not None and not (-90 <= float(lat) <= 90):
            raise ValueError("lat must be between -90 and 90")
        if lon is not None and not (-180 <= float(lon) <= 180):
            raise ValueError("lon must be between -180 and 180")

        resolved_place = None
        geocode_attribution = None
        if has_place:
            resolved_place = self._geocode(str(place), refresh=refresh)
            center_lat = float(resolved_place["latitude"])
            center_lon = float(resolved_place["longitude"])
            geocode_attribution = GEOCODE_ATTRIBUTION
        else:
            center_lat = float(lat)  # type: ignore[arg-type]
            center_lon = float(lon)  # type: ignore[arg-type]

        key = self._require_key("transitland")
        now = float(self._clock())
        stops = transitland.stops_near(
            self._transport(),
            key,
            lat=center_lat,
            lon=center_lon,
            radius_m=int(radius_m),
            limit=int(limit),
            include_routes=bool(routes),
            include_alerts=bool(alerts),
        )
        for stop in stops:
            stop_lat, stop_lon = stop.get("latitude"), stop.get("longitude")
            if stop_lat is None or stop_lon is None:
                stop["distance_m"] = None
            else:
                stop["distance_m"] = round(
                    haversine_m(center_lat, center_lon, float(stop_lat), float(stop_lon)), 1
                )
        stops.sort(key=lambda item: (item.get("distance_m") is None, item.get("distance_m") or 0))
        return {
            "attribution": transitland.ATTRIBUTION,
            "geocode_attribution": geocode_attribution,
            "place": str(place).strip() if has_place else None,
            "resolved_place": resolved_place,
            "latitude": center_lat,
            "longitude": center_lon,
            "radius_m": int(radius_m),
            "total": len(stops),
            "count": len(stops),
            "limit": int(limit),
            "stops": stops,
        }

    def _tfl_departures(
        self,
        *,
        stop_key: str,
        limit: int,
        next_seconds: int,
        route: str | None,
        relative_date: str | None,
    ) -> dict[str, Any]:
        if relative_date:
            raise ValueError("relative_date applies to source='transitland' only")
        now = float(self._clock())
        app_key = self._tfl_app_key()
        transport = self._transport()
        resolved = tfl.resolve_stop(transport, app_key, stop_key)
        stop_id = resolved["stop_id"]
        fetched = tfl.fetch_arrivals(transport, app_key, stop_id)
        items = [tfl.normalize_arrival(raw) for raw in fetched["predictions"]]
        horizon = now + int(next_seconds)

        def within_window(item: Mapping[str, Any]) -> bool:
            tts = item.get("time_to_station_seconds")
            if isinstance(tts, int):
                return tts <= int(next_seconds)
            estimated = item.get("estimated_utc")
            if estimated:
                epoch, _ = tfl.parse_iso(estimated)
                if epoch is not None:
                    return epoch <= horizon
            return True

        items = [item for item in items if within_window(item)]
        wanted = _split_filter(route)
        if wanted:
            items = [
                item
                for item in items
                if str(item.get("route_id") or "").lower() in wanted
                or str(item.get("route_short_name") or "").lower() in wanted
            ]
        items.sort(
            key=lambda item: (
                item.get("time_to_station_seconds") is None,
                item.get("time_to_station_seconds") or 0,
                str(item.get("estimated_utc") or "9999"),
                str(item.get("trip_id") or ""),
            )
        )
        selected = items[: int(limit)]
        stop_name = resolved.get("name") or next(
            (
                item.get("station_name")
                for item in selected
                if item.get("station_name")
            ),
            None,
        )
        stop_info = {
            "stop_id": stop_id,
            "onestop_id": None,
            "name": stop_name,
            "code": None,
            "timezone": "Europe/London",
            "latitude": resolved.get("lat"),
            "longitude": resolved.get("lon"),
            "modes": resolved.get("modes") or [],
            "resolved_from": resolved.get("resolved_from"),
        }
        return {
            "attribution": tfl.ATTRIBUTION,
            "source": "tfl",
            "feed": {
                "endpoint": fetched["endpoint"],
                "fetched_at": _now_iso(now),
            },
            "stop": stop_info,
            "stop_alerts": [],
            "window_seconds": int(next_seconds),
            "relative_date": None,
            "route": route,
            "total": len(items),
            "count": len(selected),
            "limit": int(limit),
            "truncated": len(items) > len(selected),
            "notes": [
                "TfL arrivals are live predictions only; scheduled times and alerts are not "
                "included (use transit_alerts(source='tfl') for line status)."
            ],
            "departures": selected,
        }

    def departures(
        self,
        *,
        stop: str,
        limit: int = DEFAULT_DEPARTURE_LIMIT,
        next_seconds: int = DEFAULT_NEXT_SECONDS,
        route: str | None = None,
        relative_date: str | None = None,
        alerts: bool = True,
        source: str = "transitland",
    ) -> dict[str, Any]:
        stop_key = str(stop or "").strip()
        if not stop_key:
            raise ValueError("stop must not be blank")
        if limit < 1 or limit > MAX_DEPARTURE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_DEPARTURE_LIMIT}")
        if next_seconds < MIN_NEXT_SECONDS or next_seconds > MAX_NEXT_SECONDS:
            raise ValueError(
                f"next_seconds must be between {MIN_NEXT_SECONDS} and {MAX_NEXT_SECONDS}"
            )
        if source not in DEPARTURE_SOURCES:
            raise ValueError("source must be 'transitland' or 'tfl'")
        rel = str(relative_date).strip().upper() if relative_date else None
        if rel is not None and rel not in RELATIVE_DATES:
            raise ValueError(f"relative_date must be one of {', '.join(RELATIVE_DATES)}")
        if source == "tfl":
            return self._tfl_departures(
                stop_key=stop_key,
                limit=int(limit),
                next_seconds=int(next_seconds),
                route=route,
                relative_date=rel,
            )
        key = self._require_key("transitland")
        now = float(self._clock())
        result = transitland.departures(
            self._transport(),
            key,
            stop_key=stop_key,
            limit=int(limit),
            next_seconds=int(next_seconds),
            include_alerts=bool(alerts),
            relative_date=rel,
            now=now,
        )
        items = result["departures"]
        wanted = _split_filter(route)
        if wanted:
            items = [
                item
                for item in items
                if str(item.get("route_id") or "").lower() in wanted
                or str(item.get("route_short_name") or "").lower() in wanted
            ]
        return {
            "attribution": transitland.ATTRIBUTION,
            "stop": result["stop"],
            "stop_alerts": result["stop_alerts"],
            "window_seconds": int(next_seconds),
            "relative_date": rel,
            "route": route,
            "total": len(items),
            "count": len(items),
            "limit": int(limit),
            "departures": items,
        }

    # ── alert filtering ───────────────────────────────────────────────────────

    @staticmethod
    def _filter_alerts(
        alerts: list[dict[str, Any]],
        *,
        route: str | None = None,
        stop: str | None = None,
        query: str | None = None,
        active_only: bool = True,
    ) -> list[dict[str, Any]]:
        routes = _split_filter(route)
        stop_ids = _split_filter(stop)
        result: list[dict[str, Any]] = []
        for alert in alerts:
            if active_only and not alert.get("active"):
                continue
            entities = alert.get("informed_entities") or []
            if routes:
                if not any(
                    str(item.get("route_id") or "").lower() in routes for item in entities
                ):
                    continue
            if stop_ids:
                if not any(
                    str(item.get("stop_id") or "").lower() in stop_ids for item in entities
                ):
                    continue
            if query and not _match_query_text(
                query,
                alert.get("header_text"),
                alert.get("description_text"),
                alert.get("tts_header_text"),
                alert.get("tts_description_text"),
                alert.get("cause"),
                alert.get("effect"),
                " ".join(
                    str(item.get("route_id") or "") for item in entities
                ),
                " ".join(str(item.get("stop_id") or "") for item in entities),
            ):
                continue
            result.append(alert)
        return result

    # ── TTC ───────────────────────────────────────────────────────────────────

    @staticmethod
    def _filter_vehicles(
        vehicles: list[dict[str, Any]],
        *,
        route: str | None = None,
        vehicle: str | None = None,
        stop: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        radius_km: float | None = None,
    ) -> list[dict[str, Any]]:
        routes = _split_filter(route)
        vehicle_id = str(vehicle).strip().lower() if vehicle and str(vehicle).strip() else None
        stop_id = str(stop).strip().lower() if stop and str(stop).strip() else None
        result: list[dict[str, Any]] = []
        for item in vehicles:
            if routes and str(item.get("route_id") or "").lower() not in routes:
                continue
            if vehicle_id is not None:
                candidates = {
                    str(item.get("vehicle_id") or "").lower(),
                    str(item.get("label") or "").lower(),
                    str(item.get("entity_id") or "").lower(),
                }
                if vehicle_id not in candidates:
                    continue
            if stop_id is not None and str(item.get("stop_id") or "").lower() != stop_id:
                continue
            if lat is not None and lon is not None:
                vlat, vlon = item.get("latitude"), item.get("longitude")
                if vlat is None or vlon is None:
                    continue
                distance_km = round(
                    haversine_m(float(lat), float(lon), float(vlat), float(vlon)) / 1000.0, 2
                )
                if radius_km is not None and distance_km > float(radius_km):
                    continue
                item["distance_km"] = distance_km
            result.append(item)
        if lat is not None and lon is not None:
            result.sort(key=lambda item: item.get("distance_km") or 0)
        return result

    @staticmethod
    def _filter_trip_updates(
        trip_updates: list[dict[str, Any]],
        *,
        route: str | None = None,
        vehicle: str | None = None,
        stop: str | None = None,
    ) -> list[dict[str, Any]]:
        routes = _split_filter(route)
        vehicle_id = str(vehicle).strip().lower() if vehicle and str(vehicle).strip() else None
        stop_id = str(stop).strip().lower() if stop and str(stop).strip() else None
        result: list[dict[str, Any]] = []
        for item in trip_updates:
            if routes and str(item.get("route_id") or "").lower() not in routes:
                continue
            if vehicle_id is not None:
                candidates = {
                    str(item.get("vehicle_id") or "").lower(),
                    str(item.get("vehicle_label") or "").lower(),
                    str(item.get("entity_id") or "").lower(),
                }
                if vehicle_id not in candidates:
                    continue
            if stop_id is not None:
                if not any(
                    str(update.get("stop_id") or "").lower() == stop_id
                    for update in item.get("stop_time_updates") or []
                ):
                    continue
            result.append(item)
        return result

    def ttc(
        self,
        *,
        kind: str = "vehicles",
        route: str | None = None,
        vehicle: str | None = None,
        stop: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
        radius_km: float | None = None,
        query: str | None = None,
        active_only: bool = True,
        limit: int = DEFAULT_TTC_LIMIT,
        offset: int = 0,
    ) -> dict[str, Any]:
        if kind not in ttc.TTC_KINDS:
            raise ValueError(f"kind must be one of {', '.join(ttc.TTC_KINDS)}")
        if limit < 1 or limit > MAX_TTC_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_TTC_LIMIT}")
        if offset < 0:
            raise ValueError("offset must be 0 or greater")
        if (lat is None) != (lon is None):
            raise ValueError("provide both lat and lon, or neither")
        if lat is not None and not (-90 <= float(lat) <= 90):
            raise ValueError("lat must be between -90 and 90")
        if lon is not None and not (-180 <= float(lon) <= 180):
            raise ValueError("lon must be between -180 and 180")
        radius = float(radius_km) if radius_km is not None else 1.0
        if radius < MIN_RADIUS_KM or radius > MAX_RADIUS_KM:
            raise ValueError(
                f"radius_km must be between {MIN_RADIUS_KM} and {MAX_RADIUS_KM}"
            )
        payload_key = ttc.KINDS[kind]["payload"]
        if lat is not None and payload_key != "vehicles":
            raise ValueError("lat/lon/radius_km filtering applies to kind='vehicles' only")
        if query and str(query).strip() and payload_key != "alerts":
            raise ValueError("query text filtering applies to alert kinds only")

        now = float(self._clock())
        fetched = ttc.fetch_ttc(self._transport(), kind, now=now)
        items = fetched[payload_key]
        if payload_key == "vehicles":
            items = self._filter_vehicles(
                items,
                route=route,
                vehicle=vehicle,
                stop=stop,
                lat=float(lat) if lat is not None else None,
                lon=float(lon) if lon is not None else None,
                radius_km=radius if lat is not None else None,
            )
        elif payload_key == "trip_updates":
            items = self._filter_trip_updates(items, route=route, vehicle=vehicle, stop=stop)
        else:
            items = self._filter_alerts(
                items, route=route, stop=stop, query=query, active_only=active_only
            )
        page, total, count = _paging(items, int(limit), int(offset))
        result = {
            "attribution": ttc.ATTRIBUTION,
            "source": "ttc",
            "kind": kind,
            "feed": {
                "endpoint": fetched["endpoint"],
                "fetched_at": _now_iso(now),
                "header": fetched["header"],
            },
            "total": total,
            "count": count,
            "offset": int(offset),
            "limit": int(limit),
            payload_key: page,
        }
        if payload_key == "alerts":
            result["active_only"] = bool(active_only)
        return result

    # ── keyed agency feeds (GO / STM / TransLink) ─────────────────────────────

    def _fetch_agency_feed(self, agency: str, kind: str) -> dict[str, Any]:
        meta = AGENCY_ENDPOINTS[agency]
        path = meta["paths"].get(kind)
        endpoint = meta["base"] + (path or "")
        label = meta["label"]
        if path is None:
            raise TransitServiceError(
                f"{label} does not publish a GTFS-Realtime {kind.replace('_', ' ')} feed "
                "through this API (only vehicle positions and trip updates).",
                reason="unsupported_source",
            )
        key = self._require_key(agency)
        headers: dict[str, str] = {}
        url = endpoint
        if meta["param"]:
            url = f"{endpoint}?{urllib.parse.urlencode({meta['param']: key})}"
        if meta["header"]:
            headers[meta["header"]] = key
        transport = self._transport()
        if meta["format"] == "json":
            headers.setdefault("Accept", "application/json")
            payload = transport.get_json(
                label, url, headers=headers, allowed_hosts={meta["host"]}, max_bytes=12 * 1024 * 1024
            )
        else:
            headers.setdefault("Accept", "application/x-protobuf")
            _, _, body = transport.get_bytes(
                label, url, headers=headers, allowed_hosts={meta["host"]}, max_bytes=12 * 1024 * 1024
            )
            try:
                payload = gtfsrt.decode_feed_message(body)
            except ProtobufError as exc:
                raise FetchError(
                    f"{label}: response was not a GTFS-RT protobuf feed ({exc})",
                    provider=label,
                    kind="parse",
                ) from exc
        now = float(self._clock())
        try:
            normalized = gtfsrt.normalize_feed(payload, now)
        except ValueError as exc:
            raise FetchError(
                f"{label}: response was not a readable GTFS-RT feed ({exc})",
                provider=label,
                kind="parse",
            ) from exc
        return {
            "endpoint": endpoint,
            "header": normalized["header"],
            "now": now,
            "vehicles": normalized["vehicles"],
            "trip_updates": normalized["trip_updates"],
            "alerts": normalized["alerts"],
        }

    def realtime(
        self,
        *,
        agency: str,
        kind: str = "vehicles",
        route: str | None = None,
        vehicle: str | None = None,
        stop: str | None = None,
        query: str | None = None,
        active_only: bool = True,
        limit: int = DEFAULT_AGENCY_LIMIT,
        offset: int = 0,
    ) -> dict[str, Any]:
        if agency not in AGENCIES:
            raise ValueError(f"agency must be one of {', '.join(AGENCIES)}")
        if kind not in AGENCY_KINDS:
            raise ValueError(f"kind must be one of {', '.join(AGENCY_KINDS)}")
        if limit < 1 or limit > MAX_AGENCY_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_AGENCY_LIMIT}")
        if offset < 0:
            raise ValueError("offset must be 0 or greater")
        if query and str(query).strip() and kind != "alerts":
            raise ValueError("query text filtering applies to kind='alerts' only")
        fetched = self._fetch_agency_feed(agency, kind)
        meta = AGENCY_ENDPOINTS[agency]
        if kind == "vehicles":
            items = self._filter_vehicles(
                fetched["vehicles"], route=route, vehicle=vehicle, stop=stop
            )
            payload_key = "vehicles"
        elif kind == "trip_updates":
            items = self._filter_trip_updates(
                fetched["trip_updates"], route=route, vehicle=vehicle, stop=stop
            )
            payload_key = "trip_updates"
        else:
            items = self._filter_alerts(
                fetched["alerts"], route=route, stop=stop, query=query, active_only=active_only
            )
            payload_key = "alerts"
        page, total, count = _paging(items, int(limit), int(offset))
        result = {
            "attribution": meta["attribution"],
            "source": agency,
            "agency": agency,
            "kind": kind,
            "feed": {
                "endpoint": fetched["endpoint"],
                "fetched_at": _now_iso(fetched["now"]),
                "header": fetched["header"],
            },
            "total": total,
            "count": count,
            "offset": int(offset),
            "limit": int(limit),
            payload_key: page,
        }
        if payload_key == "alerts":
            result["active_only"] = bool(active_only)
        return result

    # ── unified alerts ────────────────────────────────────────────────────────

    def alerts(
        self,
        *,
        source: str = "ttc",
        feed: str | None = None,
        route: str | None = None,
        stop: str | None = None,
        query: str | None = None,
        active_only: bool = True,
        limit: int = DEFAULT_ALERT_LIMIT,
        offset: int = 0,
        mode: str | None = None,
    ) -> dict[str, Any]:
        if source not in ALERT_SOURCES:
            raise ValueError(f"source must be one of {', '.join(ALERT_SOURCES)}")
        if limit < 1 or limit > MAX_ALERT_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_ALERT_LIMIT}")
        if offset < 0:
            raise ValueError("offset must be 0 or greater")
        if mode is not None and str(mode).strip() and source != "tfl":
            raise ValueError("mode applies to source='tfl' only")
        if source == "tfl":
            if feed is not None and str(feed).strip():
                raise ValueError("feed applies to source='transitland' only")
            now = float(self._clock())
            modes = tfl.validate_modes(mode)
            fetched = tfl.fetch_line_status(
                self._transport(), self._tfl_app_key(), modes, now=now
            )
            items = self._filter_alerts(
                fetched["alerts"],
                route=route,
                stop=stop,
                query=query,
                active_only=active_only,
            )
            page, total, count = _paging(items, int(limit), int(offset))
            return {
                "attribution": tfl.ATTRIBUTION,
                "source": "tfl",
                "feed": {
                    "endpoint": fetched["endpoint"],
                    "fetched_at": _now_iso(now),
                    "header": {
                        "modes": ",".join(modes),
                        "line_count": len(fetched["lines"]),
                    },
                },
                "mode": ",".join(modes),
                "line_statuses": fetched["lines"],
                "active_only": bool(active_only),
                "total": total,
                "count": count,
                "offset": int(offset),
                "limit": int(limit),
                "alerts": page,
            }
        if source == "ttc":
            result = self.ttc(
                kind="alerts",
                route=route,
                stop=stop,
                query=query,
                active_only=active_only,
                limit=limit,
                offset=offset,
            )
            return {
                "attribution": result["attribution"],
                "source": "ttc",
                "feed": result["feed"],
                "active_only": bool(active_only),
                "total": result["total"],
                "count": result["count"],
                "offset": result["offset"],
                "limit": result["limit"],
                "alerts": result["alerts"],
            }
        if source == "transitland":
            feed_key = str(feed or "").strip()
            if not feed_key:
                raise ValueError("feed is required when source='transitland' (a Transitland feed Onestop ID such as f-trimet~rt)")
            key = self._require_key("transitland")
            now = float(self._clock())
            normalized = transitland.feed_rt_alerts(
                self._transport(), key, feed_key=feed_key, now=now
            )
            items = self._filter_alerts(
                normalized["alerts"], route=route, stop=stop, query=query, active_only=active_only
            )
            page, total, count = _paging(items, int(limit), int(offset))
            endpoint = f"{transitland.BASE_URL}/feeds/{feed_key}/download_latest_rt/alerts.json"
            return {
                "attribution": transitland.ATTRIBUTION,
                "source": "transitland",
                "feed": {
                    "onestop_id": feed_key,
                    "endpoint": endpoint,
                    "fetched_at": _now_iso(now),
                    "header": normalized["header"],
                },
                "active_only": bool(active_only),
                "total": total,
                "count": count,
                "offset": int(offset),
                "limit": int(limit),
                "alerts": page,
            }
        fetched = self._fetch_agency_feed(source, "alerts")
        meta = AGENCY_ENDPOINTS[source]
        items = self._filter_alerts(
            fetched["alerts"], route=route, stop=stop, query=query, active_only=active_only
        )
        page, total, count = _paging(items, int(limit), int(offset))
        return {
            "attribution": meta["attribution"],
            "source": source,
            "feed": {
                "endpoint": fetched["endpoint"],
                "fetched_at": _now_iso(fetched["now"]),
                "header": fetched["header"],
            },
            "active_only": bool(active_only),
            "total": total,
            "count": count,
            "offset": int(offset),
            "limit": int(limit),
            "alerts": page,
        }


__all__ = [
    "ALERT_SOURCES",
    "AGENCIES",
    "AGENCY_ENDPOINTS",
    "AGENCY_KINDS",
    "CATALOG_ATTRIBUTION",
    "DEFAULT_FEED_LIMIT",
    "DEFAULT_NEARBY_LIMIT",
    "DEFAULT_DEPARTURE_LIMIT",
    "DEFAULT_TTC_LIMIT",
    "DEFAULT_ALERT_LIMIT",
    "DEFAULT_AGENCY_LIMIT",
    "DEFAULT_NEXT_SECONDS",
    "DEFAULT_RADIUS_M",
    "DEPARTURE_SOURCES",
    "RELATIVE_DATES",
    "TransitService",
    "TransitServiceError",
    "haversine_m",
]
