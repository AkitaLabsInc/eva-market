"""Camera service: cached Ontario 511 catalogue, search, proximity, lookup and snapshots.

``CameraService`` fetches the Ontario 511 camera catalogue (the keyless paged public list,
or the documented developer API when ``ONTARIO_511_API_KEY`` is configured), caches the
normalised list in profile plugin state for ``catalog_cache_ttl_seconds`` (default 6 h) and
serves four operations: free-text/filter search, proximity search around a coordinate or a
Nominatim-geocoded place, single-camera lookup, and JPEG snapshot download into the plugin
data directory.

A failed refresh serves the last cached catalogue labelled ``stale`` with the error
attached; with no cache the transport error propagates. Name lookups are deterministic:
site ids, source ids and image ids are matched first; anything else is scored against the
camera's location/roadway text, with near ties reported as ``ambiguous`` instead of guessing.
"""

from __future__ import annotations

import os
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from . import sources
from .transport import FetchError, HttpTransport

CACHE_KEY = "catalog"
GEOCODE_KEY = "geocode"

DEFAULT_CATALOG_TTL = 21600  # 6 hours
DEFAULT_GEOCODE_TTL = 2592000  # 30 days
DEFAULT_TIMEOUT = 15
DEFAULT_SEARCH_LIMIT = 25
MAX_LIMIT = 200
DEFAULT_NEAR_LIMIT = 20
DEFAULT_RADIUS_KM = 25.0
MIN_RADIUS_KM = 0.5
MAX_RADIUS_KM = 500.0
AMBIGUITY_WINDOW = 6
MIN_NAME_SCORE = 60
MAX_GEOCODE_CACHE = 500

REGIONS = ("Central", "Eastern", "Northeastern", "Northwestern", "Southwestern")


class CameraServiceError(RuntimeError):
    """An expected failure the tools report verbatim to the model or user."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _view_available(view: Mapping[str, Any]) -> bool:
    return bool(view.get("image_url")) and not view.get("disabled") and not view.get("blocked")


class CameraService:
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

    def _geocode_ttl(self) -> int:
        return self._setting_int("geocode_cache_ttl_seconds", DEFAULT_GEOCODE_TTL, 0, 31536000)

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

    # ── catalogue cache ───────────────────────────────────────────────────────

    def _cached_catalog(self) -> dict[str, Any] | None:
        entry = self.services.state.get(CACHE_KEY, None)
        if (
            isinstance(entry, Mapping)
            and isinstance(entry.get("items"), list)
            and isinstance(entry.get("fetched_ts"), (int, float))
            and not isinstance(entry.get("fetched_ts"), bool)
        ):
            return dict(entry)
        return None

    def _catalog_meta(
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
            "record_count": len(entry.get("items") or ()),
            "skipped_records": int(entry.get("skipped") or 0),
        }

    def _load_catalog(self, *, refresh: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        now = float(self._clock())
        ttl = self._catalog_ttl()
        cached = self._cached_catalog() if ttl > 0 else None
        if cached is not None and not refresh:
            age = now - float(cached["fetched_ts"])
            if 0 <= age < ttl:
                return cached["items"], self._catalog_meta(
                    cached, now, cached=True, stale=False, cache_error=None
                )
        try:
            entry = self._fetch_catalog(now)
        except FetchError as exc:
            if cached is not None:
                return cached["items"], self._catalog_meta(
                    cached,
                    now,
                    cached=True,
                    stale=True,
                    cache_error=self._safe(str(exc)),
                )
            raise
        if ttl > 0:
            self.services.state.set(CACHE_KEY, entry)
        return entry["items"], self._catalog_meta(
            entry, now, cached=False, stale=False, cache_error=None
        )

    def _make_entry(
        self,
        items: list[dict[str, Any]],
        skipped: int,
        source: str,
        now: float,
        notice: str | None,
    ) -> dict[str, Any]:
        return {
            "fetched_ts": now,
            "fetched_at": iso_utc(now),
            "source": source,
            "notice": notice,
            "skipped": skipped,
            "items": items,
        }

    def _fetch_catalog(self, now: float) -> dict[str, Any]:
        key = self._api_key()
        notice: str | None = None
        if key:
            try:
                items, skipped = self._fetch_api_v2(key)
                return self._make_entry(items, skipped, "api_v2", now, None)
            except FetchError as exc:
                notice = (
                    "Ontario 511 developer API request failed ("
                    + self._safe(str(exc))
                    + "); used the keyless public camera list instead."
                )
        items, skipped = self._fetch_public_list()
        return self._make_entry(items, skipped, "public_list", now, notice)

    def _fetch_api_v2(self, key: str) -> tuple[list[dict[str, Any]], int]:
        """Fetch all cameras from the documented keyed developer API (one request)."""
        query = urllib.parse.urlencode({"key": key, "format": "json", "lang": "en"})
        url = f"{sources.CAMERA_API_V2_URL}?{query}"
        payload = self._transport().get_json(
            "Ontario 511 API",
            url,
            headers={"Accept": "application/json"},
            allowed_hosts={sources.ONTARIO_511_HOST},
        )
        try:
            rows = sources.parse_api_v2_payload(payload)
        except ValueError as exc:
            raise FetchError(
                f"Ontario 511 API: {exc}", provider="Ontario 511 API", kind="parse"
            ) from exc
        items: list[dict[str, Any]] = []
        seen: set[int] = set()
        skipped = 0
        for row in rows:
            try:
                camera = sources.normalize_api_v2_record(row)
            except ValueError:
                skipped += 1
                continue
            if camera["id"] in seen:
                continue
            seen.add(camera["id"])
            items.append(camera)
        if not items:
            raise FetchError(
                "Ontario 511 API: no usable camera records",
                provider="Ontario 511 API",
                kind="parse",
            )
        return items, skipped

    def _fetch_public_list(self) -> tuple[list[dict[str, Any]], int]:
        """Fetch the full camera list from the keyless paged public feed (POST, 100/page)."""
        transport = self._transport()
        start = 0
        pages = 0
        records_total: int | None = None
        items: list[dict[str, Any]] = []
        seen: set[int] = set()
        skipped = 0
        while pages < sources.MAX_PAGES:
            payload = transport.post_json(
                "Ontario 511",
                sources.CAMERA_LIST_URL,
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
                    camera = sources.normalize_list_record(row)
                except ValueError:
                    skipped += 1
                    continue
                if camera["id"] in seen:
                    continue
                seen.add(camera["id"])
                items.append(camera)
            start += len(rows)
            if records_total is not None and start >= records_total:
                break
            if records_total is None and len(rows) < sources.PAGE_SIZE:
                break
        if not items:
            raise FetchError(
                "Ontario 511: camera list was empty", provider="Ontario 511", kind="parse"
            )
        return items, skipped

    # ── geocoding (Nominatim) ─────────────────────────────────────────────────

    def _geocode_cache(self) -> dict[str, Any]:
        raw = self.services.state.get(GEOCODE_KEY, None)
        if not isinstance(raw, Mapping):
            return {}
        return {str(key): dict(value) for key, value in raw.items() if isinstance(value, Mapping)}

    def _store_geocode_cache(self, cache: Mapping[str, Any]) -> None:
        if len(cache) > MAX_GEOCODE_CACHE:
            ordered = sorted(
                cache.items(),
                key=lambda item: float(item[1].get("fetched_ts", 0) or 0),
                reverse=True,
            )
            cache = dict(ordered[:MAX_GEOCODE_CACHE])
        self.services.state.set(GEOCODE_KEY, dict(cache))

    def _nominatim_lookup(self, place: str) -> dict[str, Any]:
        transport = self._transport()
        allowed = {"nominatim.openstreetmap.org"}

        def query(countrycodes: str | None) -> str:
            params = {
                "q": place,
                "format": "jsonv2",
                "limit": 1,
                "addressdetails": 1,
                "accept-language": "en",
            }
            if countrycodes:
                params["countrycodes"] = countrycodes
            return f"{sources.NOMINATIM_SEARCH_URL}?{urllib.parse.urlencode(params)}"

        try:
            # Bias to Canada first (the cameras are Ontario-only and Ontario toponyms like
            # London, Windsor or Cambridge collide with much larger cities elsewhere); if
            # nothing matches inside Canada, retry worldwide so near-border US places work.
            payload = transport.get_json(
                "Nominatim", query("ca"), headers={"Accept": "application/json"}, allowed_hosts=allowed
            )
            results = sources.parse_nominatim_results(payload)
            if not results:
                payload = transport.get_json(
                    "Nominatim",
                    query(None),
                    headers={"Accept": "application/json"},
                    allowed_hosts=allowed,
                )
                results = sources.parse_nominatim_results(payload)
        except FetchError as exc:
            raise CameraServiceError(
                f"Place lookup failed: {self._safe(str(exc))}", reason="geocode_failed"
            ) from exc
        except ValueError as exc:
            raise CameraServiceError(
                "Place lookup returned an unreadable response.", reason="geocode_failed"
            ) from exc
        if not results:
            raise CameraServiceError(f"No place found for '{place}'.", reason="place_not_found")
        first = results[0]
        return {
            "display_name": first["display_name"] or place,
            "latitude": first["latitude"],
            "longitude": first["longitude"],
        }

    def _geocode(self, place: str, *, refresh: bool = False) -> dict[str, Any]:
        key = sources.normalize_text(place)
        ttl = self._geocode_ttl()
        now = float(self._clock())
        if ttl > 0 and not refresh:
            cache = self._geocode_cache()
            entry = cache.get(key)
            if isinstance(entry, Mapping):
                try:
                    fetched_ts = float(entry.get("fetched_ts", -1))
                    latitude = float(entry["latitude"])
                    longitude = float(entry["longitude"])
                except (TypeError, ValueError, KeyError):
                    entry = None
                else:
                    age = now - fetched_ts
                    if 0 <= age < ttl:
                        return {
                            "display_name": str(entry.get("display_name") or place),
                            "latitude": latitude,
                            "longitude": longitude,
                            "cached": True,
                        }
        result = self._nominatim_lookup(place)
        if ttl > 0:
            cache = self._geocode_cache()
            cache[key] = {
                "display_name": result["display_name"],
                "latitude": result["latitude"],
                "longitude": result["longitude"],
                "fetched_ts": now,
            }
            self._store_geocode_cache(cache)
        result["cached"] = False
        return result

    # ── public projections ────────────────────────────────────────────────────

    @staticmethod
    def _public_view(view: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "image_id": view.get("image_id"),
            "description": view.get("description") or None,
            "image_url": view.get("image_url") or None,
            "available": _view_available(view),
            "disabled": bool(view.get("disabled")),
            "blocked": bool(view.get("blocked")),
        }

    def _public_camera(self, camera: Mapping[str, Any]) -> dict[str, Any]:
        views = [self._public_view(view) for view in camera.get("views") or ()]
        available = [view for view in views if view["available"]]
        return {
            "id": camera.get("id"),
            "source_id": camera.get("source_id"),
            "source": camera.get("source"),
            "type": camera.get("type"),
            "roadway": camera.get("roadway"),
            "direction": camera.get("direction"),
            "location": camera.get("location"),
            "county": camera.get("county"),
            "region": camera.get("region"),
            "latitude": camera.get("latitude"),
            "longitude": camera.get("longitude"),
            "view_count": len(views),
            "available_view_count": len(available),
            "default_image_id": available[0]["image_id"] if available else None,
            "views": views,
        }

    @staticmethod
    def _validate_limit(value: Any) -> int:
        try:
            limit = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("limit must be an integer") from exc
        if limit < 1 or limit > MAX_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_LIMIT}.")
        return limit

    @staticmethod
    def _label(camera: Mapping[str, Any]) -> str:
        location = camera.get("location") or "unnamed"
        label = f"#{camera.get('id')} {location}"
        return label if len(label) <= 90 else label[:89] + "…"

    # ── search ────────────────────────────────────────────────────────────────

    def search(
        self,
        *,
        query: Any = None,
        roadway: Any = None,
        location: Any = None,
        region: Any = None,
        county: Any = None,
        limit: Any = DEFAULT_SEARCH_LIMIT,
        offset: Any = 0,
        refresh: bool = False,
    ) -> dict[str, Any]:
        limit_n = self._validate_limit(limit)
        try:
            offset_n = int(offset)
        except (TypeError, ValueError) as exc:
            raise ValueError("offset must be an integer >= 0") from exc
        if offset_n < 0:
            raise ValueError("offset must be >= 0")

        query_text = str(query).strip() if query is not None else ""
        roadway_text = str(roadway).strip() if roadway is not None else ""
        location_text = str(location).strip() if location is not None else ""
        county_text = str(county).strip() if county is not None else ""
        region_key: str | None = None
        if region is not None and str(region).strip():
            lookup = {sources.normalize_text(item): item for item in REGIONS}
            wanted = sources.normalize_text(region)
            if wanted not in lookup:
                raise CameraServiceError(
                    f"Unknown region '{region}'. Use one of: {', '.join(REGIONS)}.",
                    reason="invalid_arguments",
                )
            region_key = wanted

        items, meta = self._load_catalog(refresh=refresh)
        ranked: list[tuple[int, dict[str, Any]]] = []
        for camera in items:
            if roadway_text and not sources.filter_matches(roadway_text, camera.get("roadway")):
                continue
            if location_text and not sources.filter_matches(location_text, camera.get("location")):
                continue
            if county_text and not sources.filter_matches(county_text, camera.get("county")):
                continue
            if region_key is not None:
                if sources.normalize_text(camera.get("region")) != region_key:
                    continue
            score = 0
            if query_text:
                score = sources.score_camera_query(query_text, camera)
                if score <= 0:
                    continue
            ranked.append((score, camera))

        if query_text:
            ranked.sort(
                key=lambda pair: (
                    -pair[0],
                    pair[1].get("roadway") or "",
                    pair[1].get("location") or "",
                    pair[1].get("id") or 0,
                )
            )
        else:
            ranked.sort(
                key=lambda pair: (
                    pair[1].get("roadway") or "",
                    pair[1].get("location") or "",
                    pair[1].get("id") or 0,
                )
            )
        total = len(ranked)
        page = [camera for _score, camera in ranked[offset_n : offset_n + limit_n]]
        return {
            "attribution": sources.ATTRIBUTION,
            "catalog": meta,
            "total_catalog": len(items),
            "total": total,
            "count": len(page),
            "offset": offset_n,
            "limit": limit_n,
            "cameras": [self._public_camera(camera) for camera in page],
        }

    # ── proximity ─────────────────────────────────────────────────────────────

    def near(
        self,
        *,
        place: Any = None,
        lat: Any = None,
        lon: Any = None,
        radius_km: Any = DEFAULT_RADIUS_KM,
        limit: Any = DEFAULT_NEAR_LIMIT,
        refresh: bool = False,
    ) -> dict[str, Any]:
        limit_n = self._validate_limit(limit)
        place_text = str(place).strip() if place is not None else ""
        has_place = bool(place_text)
        has_lat = lat is not None
        has_lon = lon is not None
        if has_place and (has_lat or has_lon):
            raise ValueError("provide either place or lat and lon, not both")
        if not has_place and not (has_lat and has_lon):
            raise ValueError("provide a place name, or both lat and lon")
        try:
            radius = float(radius_km)
        except (TypeError, ValueError) as exc:
            raise ValueError("radius_km must be a number") from exc
        if radius < MIN_RADIUS_KM or radius > MAX_RADIUS_KM:
            raise ValueError(f"radius_km must be between {MIN_RADIUS_KM} and {MAX_RADIUS_KM}.")

        resolved_place: dict[str, Any] | None = None
        if has_place:
            geocoded = self._geocode(place_text, refresh=refresh)
            latitude = float(geocoded["latitude"])
            longitude = float(geocoded["longitude"])
            resolved_place = {
                "display_name": geocoded["display_name"],
                "latitude": latitude,
                "longitude": longitude,
                "source": "nominatim",
                "cached": bool(geocoded.get("cached")),
            }
        else:
            try:
                latitude = float(lat)
                longitude = float(lon)
            except (TypeError, ValueError) as exc:
                raise ValueError("lat and lon must be numbers") from exc
            if not -90.0 <= latitude <= 90.0:
                raise ValueError("lat must be between -90 and 90.")
            if not -180.0 <= longitude <= 180.0:
                raise ValueError("lon must be between -180 and 180.")

        items, meta = self._load_catalog(refresh=refresh)
        within: list[tuple[float, dict[str, Any]]] = []
        for camera in items:
            cam_lat, cam_lon = camera.get("latitude"), camera.get("longitude")
            if cam_lat is None or cam_lon is None:
                continue
            distance = sources.haversine_km(latitude, longitude, float(cam_lat), float(cam_lon))
            if distance <= radius:
                within.append((distance, camera))
        within.sort(key=lambda pair: (pair[0], pair[1].get("id") or 0))
        total = len(within)
        cameras: list[dict[str, Any]] = []
        for distance, camera in within[:limit_n]:
            projected = self._public_camera(camera)
            projected["distance_km"] = round(distance, 2)
            cameras.append(projected)
        return {
            "attribution": sources.ATTRIBUTION,
            "geocode_attribution": sources.OSM_ATTRIBUTION if has_place else None,
            "catalog": meta,
            "place": place_text or None,
            "resolved_place": resolved_place,
            "latitude": latitude,
            "longitude": longitude,
            "radius_km": radius,
            "total_catalog": len(items),
            "total": total,
            "count": len(cameras),
            "cameras": cameras,
        }

    # ── reference resolution ──────────────────────────────────────────────────

    def _resolve(
        self, items: list[dict[str, Any]], reference: Any
    ) -> tuple[dict[str, Any], str, int | None]:
        text = "" if reference is None else str(reference).strip()
        if not text:
            raise CameraServiceError(
                "Provide a camera id, source id or name.", reason="invalid_arguments"
            )
        if text.isdigit():
            number = int(text)
            by_id = {camera.get("id"): camera for camera in items}
            if number in by_id:
                return by_id[number], "site_id", None
            for camera in items:
                for view in camera.get("views") or ():
                    if view.get("image_id") == number:
                        return camera, "image_id", number
            raise CameraServiceError(
                f"No camera or view image matches id {number}.", reason="not_found"
            )
        lowered = text.lower()
        for camera in items:
            source_id = (camera.get("source_id") or "").strip().lower()
            if source_id and source_id == lowered:
                return camera, "source_id", None
        scored: list[tuple[int, dict[str, Any]]] = []
        for camera in items:
            score = sources.score_camera_reference(text, camera)
            if score > 0:
                scored.append((score, camera))
        scored.sort(key=lambda pair: (-pair[0], pair[1].get("id") or 0))
        if not scored or scored[0][0] < MIN_NAME_SCORE:
            raise CameraServiceError(
                f"No camera matches '{text}'. Use cameras_search to find a camera id or exact "
                "location name.",
                reason="not_found",
            )
        top_score, top = scored[0]
        if len(scored) > 1 and top_score - scored[1][0] < AMBIGUITY_WINDOW:
            close = [
                camera
                for score, camera in scored
                if top_score - score < AMBIGUITY_WINDOW
            ][:5]
            labels = "; ".join(self._label(camera) for camera in close)
            raise CameraServiceError(
                f"Camera name '{text}' is ambiguous ({len(close)} close matches): {labels}. "
                "Use a camera id, a source id or a fuller location name.",
                reason="ambiguous",
            )
        return top, "name", None

    # ── info ──────────────────────────────────────────────────────────────────

    def info(self, camera: Any, *, refresh: bool = False) -> dict[str, Any]:
        items, meta = self._load_catalog(refresh=refresh)
        found, matched_by, matched_image_id = self._resolve(items, camera)
        out: dict[str, Any] = {
            "attribution": sources.ATTRIBUTION,
            "catalog": meta,
            "matched_by": matched_by,
        }
        if matched_image_id is not None:
            out["matched_image_id"] = matched_image_id
        out.update(self._public_camera(found))
        out["state"] = found.get("state")
        out["country"] = found.get("country")
        out["last_updated"] = found.get("last_updated")
        return out

    # ── snapshot ──────────────────────────────────────────────────────────────

    def _select_view(
        self,
        camera: Mapping[str, Any],
        *,
        image_id: int | None,
        view_text: str,
        preferred_image_id: int | None,
    ) -> dict[str, Any]:
        views = list(camera.get("views") or ())
        cam_id = camera.get("id")
        if image_id is not None:
            for view in views:
                if view.get("image_id") == image_id:
                    if not _view_available(view):
                        raise CameraServiceError(
                            f"View {image_id} of camera #{cam_id} is disabled or blocked.",
                            reason="image_unavailable",
                        )
                    return view
            raise CameraServiceError(
                f"Camera #{cam_id} has no view with image_id {image_id}.",
                reason="not_found",
            )
        if view_text:
            wanted = sources.normalize_text(view_text)
            matches = []
            for view in views:
                description = sources.normalize_text(view.get("description"))
                if wanted and (wanted == description or wanted in description):
                    matches.append(view)
            if not matches:
                descriptions = [
                    str(view.get("description")) for view in views if view.get("description")
                ]
                listing = ", ".join(repr(item) for item in descriptions[:8]) or "none"
                raise CameraServiceError(
                    f"No view of camera #{cam_id} matches '{view_text}'. Views: {listing}.",
                    reason="view_not_found",
                )
            available = [view for view in matches if _view_available(view)]
            pool = available or matches
            if len(pool) > 1:
                exact = [
                    view
                    for view in pool
                    if sources.normalize_text(view.get("description")) == wanted
                ]
                if len(exact) == 1:
                    pool = exact
            if len(pool) > 1:
                listing = "; ".join(
                    repr(str(view.get("description"))) for view in pool[:8]
                )
                raise CameraServiceError(
                    f"View '{view_text}' is ambiguous on camera #{cam_id}: {listing}.",
                    reason="view_ambiguous",
                )
            view = pool[0]
            if not _view_available(view):
                raise CameraServiceError(
                    f"View '{view.get('description')}' of camera #{cam_id} is disabled or blocked.",
                    reason="image_unavailable",
                )
            return view
        if preferred_image_id is not None:
            for view in views:
                if view.get("image_id") == preferred_image_id and _view_available(view):
                    return view
        for view in views:
            if _view_available(view):
                return view
        raise CameraServiceError(
            f"Camera #{cam_id} has no available snapshot view.", reason="no_available_image"
        )

    def snapshot(
        self,
        camera: Any,
        *,
        image_id: Any = None,
        view: Any = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        reference = "" if camera is None else str(camera).strip()
        if not reference:
            raise CameraServiceError(
                "Provide a camera id, source id or name.", reason="invalid_arguments"
            )
        view_text = "" if view is None else str(view).strip()
        if image_id is not None and view_text:
            raise ValueError("provide either image_id or view, not both")
        image_id_n: int | None = None
        if image_id is not None:
            try:
                image_id_n = int(image_id)
            except (TypeError, ValueError) as exc:
                raise ValueError("image_id must be a positive integer") from exc
            if image_id_n <= 0:
                raise ValueError("image_id must be a positive integer")

        items, meta = self._load_catalog(refresh=refresh)
        found, matched_by, preferred_image_id = self._resolve(items, reference)
        target = self._select_view(
            found,
            image_id=image_id_n,
            view_text=view_text,
            preferred_image_id=preferred_image_id,
        )
        url = target.get("image_url") or ""
        if not url:  # defensive: _select_view only returns available views
            raise CameraServiceError(
                f"Camera #{found.get('id')} has no downloadable snapshot view.",
                reason="no_available_image",
            )

        status, headers, body = self._transport().get_bytes(
            "Ontario 511",
            url,
            headers={"Accept": "image/jpeg"},
            allowed_hosts={sources.ONTARIO_511_HOST},
        )
        content_type = ""
        for key, value in headers.items():
            if str(key).lower() == "content-type":
                content_type = str(value).split(";", 1)[0].strip().lower()
        if content_type and not content_type.startswith("image/"):
            raise CameraServiceError(
                f"Ontario 511 returned {content_type} instead of a JPEG image for view "
                f"{target.get('image_id')}.",
                reason="bad_image",
            )
        if not body.startswith(b"\xff\xd8\xff"):
            raise CameraServiceError(
                f"Ontario 511 returned data that is not a JPEG image for view "
                f"{target.get('image_id')}.",
                reason="bad_image",
            )

        data_dir = getattr(self.services, "data_dir", None)
        if data_dir is None:
            raise CameraServiceError(
                "The plugin data directory is unavailable; cannot save the snapshot.",
                reason="data_dir_unavailable",
            )
        now = float(self._clock())
        stamp = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        snapshots_dir = Path(data_dir) / "snapshots"
        target_path = snapshots_dir / (
            f"camera-{found.get('id')}-view-{target.get('image_id')}-{stamp}.jpg"
        )
        tmp_path = target_path.with_name(target_path.name + ".part")
        try:
            snapshots_dir.mkdir(parents=True, exist_ok=True)
            with open(tmp_path, "wb") as handle:
                handle.write(body)
            os.replace(tmp_path, target_path)
        except OSError as exc:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise CameraServiceError(
                "Could not write the snapshot into the plugin data directory "
                f"({type(exc).__name__}).",
                reason="write_failed",
            ) from exc

        return {
            "attribution": sources.ATTRIBUTION,
            "catalog": meta,
            "camera_id": found.get("id"),
            "source_id": found.get("source_id"),
            "roadway": found.get("roadway"),
            "location": found.get("location"),
            "county": found.get("county"),
            "region": found.get("region"),
            "matched_by": matched_by,
            "image_id": target.get("image_id"),
            "view_description": target.get("description") or None,
            "image_url": url,
            "path": str(target_path.resolve()),
            "bytes": len(body),
            "content_type": content_type or "image/jpeg",
            "fetched_at": iso_utc(now),
        }
