"""Keyless public hazard feeds for the hazard-watch plugin.

Every source is a fixed public HTTPS JSON endpoint queried with ``urlencode``:

- US National Weather Service active alerts by point (GeoJSON FeatureCollection)
- UK Environment Agency flood warnings by latitude/longitude/radius
- USGS earthquake events (GeoJSON FeatureCollection)
- Environment and Climate Change Canada GeoMet OGC API weather alerts
  (collection ``weather-alerts`` verified) and hydrometric monitoring stations
  (collection ``hydrometric-stations`` verified)
- GDACS global disaster alerts (EU JRC / UN OCHA) via the SEARCH event list:
  ``geteventlist/SEARCH`` (GeoJSON FeatureCollection; filters fromDate/toDate,
  eventlist and alertlevel verified live 2027-01-02)

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON so tests
never touch the network. Production uses stdlib ``urllib`` with a timeout and a
descriptive User-Agent. No API keys, files, subprocesses or telemetry are used.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

USER_AGENT = "EvaHazardWatch/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024

NWS_BASE = "https://api.weather.gov/alerts/active"
EA_FLOOD_BASE = "https://environment.data.gov.uk/flood-monitoring/id/floods"
USGS_QUAKE_BASE = "https://earthquake.usgs.gov/fdsnws/event/1/query"
GEOMET_API = "https://api.weather.gc.ca"
GDACS_SEARCH_BASE = (
    "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
)
GDACS_EVENT_TYPES = ("EQ", "TC", "FL", "VO", "WF", "DR")
GDACS_ALERT_LEVELS = ("Green", "Orange", "Red")
GDACS_SEVERITY = {"Red": "extreme", "Orange": "severe", "Green": "moderate"}

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "max_results": 50,
    "enabled_countries": "us,ca",
    "enabled_flood_sources": "uk,ca",
    "ca_alert_collection": "weather-alerts",
    "ca_hydrometric_collection": "hydrometric-stations",
    "ca_bbox_delta_degrees": 0.25,
    "ea_flood_radius_km": 25,
}

SEVERITY_ORDER = {"extreme": 0, "severe": 1, "moderate": 2, "minor": 3, "unknown": 4}
SEVERITY_ALIASES = {
    "extreme": "extreme",
    "severe": "severe",
    "moderate": "moderate",
    "minor": "minor",
    "unknown": "unknown",
    "warning": "severe",
    "watch": "moderate",
    "advisory": "minor",
    "statement": "minor",
}
EA_FLOOD_SEVERITY = {1: "severe", 2: "moderate", 3: "minor"}
INACTIVE_ECCC_EN = {"ended", "cancelled", "canceled", "expired", "complete", "archived"}
INACTIVE_ECCC_FR = {"terminé", "annulé", "annulée", "expiré", "expirée", "complet", "archivé"}
INACTIVE_STATION = {"discontinued", "inactive", "closed", "archived"}

COLLECTION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

Fetcher = Callable[[str, dict[str, str]], Any]


class HazardError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    return int(number) if number is not None and float(number).is_integer() else None


def normalize_severity(value: Any) -> str:
    text = _clean(value)
    if not text:
        return "unknown"
    return SEVERITY_ALIASES.get(text.lower(), "unknown")


def quake_severity(magnitude: Any) -> str:
    """Derived severity from magnitude (USGS publishes magnitude, not a severity)."""
    mag = _num(magnitude)
    if mag is None:
        return "unknown"
    if mag >= 7.0:
        return "extreme"
    if mag >= 6.0:
        return "severe"
    if mag >= 4.5:
        return "moderate"
    return "minor"


def _bbox_delta(lat: float, lon: float, delta: float) -> str:
    delta = max(0.01, min(float(delta), 5.0))
    min_lat = max(-90.0, lat - delta)
    max_lat = min(90.0, lat + delta)
    min_lon = max(-180.0, lon - delta)
    max_lon = min(180.0, lon + delta)
    return f"{min_lon:.4f},{min_lat:.4f},{max_lon:.4f},{max_lat:.4f}"


def _http_url(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return text
    return None


def _point_from_geometry(geometry: Any) -> dict[str, float] | None:
    if not isinstance(geometry, dict):
        return None
    if str(geometry.get("type") or "").lower() != "point":
        return None
    coords = geometry.get("coordinates")
    if not isinstance(coords, (list, tuple)) or len(coords) < 2:
        return None
    lon = _num(coords[0])
    lat = _num(coords[1])
    if lat is None or lon is None:
        return None
    return {"lat": lat, "lon": lon}


def _normalize_item(raw: dict[str, Any]) -> dict[str, Any]:
    source = _clean(raw.get("source")) or "unknown"
    title = _clean(raw.get("title")) or "Hazard"
    item: dict[str, Any] = {
        "source": source,
        "id": _clean(raw.get("id")) or f"{source}:{title}",
        "title": title,
        "severity": normalize_severity(raw.get("severity")),
        "area": _clean(raw.get("area")),
        "expires": _clean(raw.get("expires")),
        "url": _clean(raw.get("url")),
    }
    coords = raw.get("coords")
    if isinstance(coords, dict) and coords:
        item["coords"] = coords
    if raw.get("magnitude") is not None:
        item["magnitude"] = raw["magnitude"]
    return item


def dedupe_and_sort(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Normalize fields, drop duplicate ids, order worst severity first, cap results."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for raw in items:
        if not isinstance(raw, dict):
            continue
        item = _normalize_item(raw)
        key = (item["source"], item["id"])
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    out.sort(
        key=lambda item: (
            SEVERITY_ORDER.get(item["severity"], 4),
            item["source"],
            (item["title"] or "").lower(),
        )
    )
    return out[: max(1, int(limit))]


class HazardStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        value = _int_or_none(self._setting(key))
        if value is None:
            value = default
        return max(low, min(high, value))

    def _float_setting(self, key: str, default: float, low: float, high: float) -> float:
        value = _num(self._setting(key))
        if value is None:
            value = default
        return max(low, min(high, float(value)))

    def _csv(self, key: str) -> list[str]:
        return [
            item.strip().lower()
            for item in str(self._setting(key) or "").split(",")
            if item.strip()
        ]

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _max_results(self) -> int:
        return self._int_setting("max_results", 50, 1, 500)

    def _collection(self, key: str, default: str) -> str:
        value = str(self._setting(key) or default).strip()
        if not COLLECTION_RE.match(value):
            raise HazardError(
                f"invalid ECCC GeoMet collection name for {key}: {value!r}",
                reason="invalid_settings",
            )
        return value

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(
        self,
        source: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        if self._fetcher is not None:
            try:
                return self._fetcher(url, merged)
            except HazardError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise HazardError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from exc
        request = urllib.request.Request(url, headers=merged, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise HazardError(
                        f"{source}: response too large", reason="too_large"
                    )
                return json.loads(body.decode("utf-8", "replace"))
        except HazardError:
            raise
        except urllib.error.HTTPError as exc:
            raise HazardError(
                f"{source}: HTTP {int(exc.code)}", reason="http"
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise HazardError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise HazardError(
                f"{source}: response was not valid JSON", reason="bad_upstream_response"
            ) from exc

    # -- source normalizers ---------------------------------------------------

    def nws_alerts(self, lat: float, lon: float) -> tuple[list[dict[str, Any]], int]:
        query = urllib.parse.urlencode(
            {"point": f"{lat:.4f},{lon:.4f}"}, safe=","
        )
        url = f"{NWS_BASE}?{query}"
        payload = self._fetch_json(
            "nws", url, headers={"Accept": "application/geo+json, application/json"}
        )
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list):
            raise HazardError(
                "nws: unexpected response format", reason="bad_upstream_response"
            )
        items: list[dict[str, Any]] = []
        skipped = 0
        for index, feature in enumerate(features, start=1):
            if not isinstance(feature, dict):
                continue
            props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
            status = str(props.get("status") or "").strip().lower()
            if status and status != "actual":
                skipped += 1
                continue
            fid = (
                _clean(props.get("id"))
                or _clean(feature.get("id"))
                or f"nws-{index}"
            )
            web = _clean(props.get("web")) or _clean(props.get("@id"))
            if not web:
                web = (
                    fid
                    if fid.startswith("http")
                    else f"https://api.weather.gov/alerts/{urllib.parse.quote(fid, safe='')}"
                )
            event = _clean(props.get("event"))
            items.append(
                {
                    "source": "nws",
                    "id": fid,
                    "title": _clean(props.get("headline")) or event or "NWS alert",
                    "severity": normalize_severity(props.get("severity")),
                    "area": _clean(props.get("areaDesc")),
                    "expires": _clean(props.get("expires")) or _clean(props.get("ends")),
                    "url": web,
                }
            )
        return items, skipped

    def ea_floods(
        self, lat: float, lon: float
    ) -> tuple[list[dict[str, Any]], int]:
        radius = self._int_setting("ea_flood_radius_km", 25, 1, 200)
        query = urllib.parse.urlencode(
            [
                ("lat", f"{lat:.4f}"),
                ("long", f"{lon:.4f}"),
                ("dist", str(radius)),
            ]
        )
        url = f"{EA_FLOOD_BASE}?{query}"
        payload = self._fetch_json("ea-flood", url)
        raw = payload.get("items") if isinstance(payload, dict) else None
        if isinstance(raw, dict):
            raw = [raw]
        if not isinstance(raw, list):
            raise HazardError(
                "ea-flood: unexpected response format", reason="bad_upstream_response"
            )
        items: list[dict[str, Any]] = []
        skipped = 0
        for index, entry in enumerate(raw, start=1):
            if not isinstance(entry, dict):
                continue
            level = _int_or_none(entry.get("severityLevel"))
            if level == 4:
                skipped += 1
                continue
            description = _clean(entry.get("description"))
            severity_text = _clean(entry.get("severity")) or "Flood warning"
            if description and severity_text.lower() not in description.lower():
                title = f"{severity_text}: {description}"
            else:
                title = description or severity_text
            fid = (
                _clean(entry.get("@id"))
                or _clean(entry.get("floodAreaID"))
                or f"ea-{index}"
            )
            flood_area = (
                entry.get("floodArea") if isinstance(entry.get("floodArea"), dict) else {}
            )
            severity = EA_FLOOD_SEVERITY.get(level)
            if severity is None:
                severity = normalize_severity(severity_text)
            web = (
                fid
                if fid.startswith("http")
                else f"https://environment.data.gov.uk/flood-monitoring/id/floods/{urllib.parse.quote(fid, safe='')}"
            )
            items.append(
                {
                    "source": "ea-flood",
                    "id": fid,
                    "title": title,
                    "severity": severity,
                    "area": _clean(entry.get("eaAreaName"))
                    or _clean(flood_area.get("county"))
                    or _clean(entry.get("floodAreaID")),
                    "expires": None,
                    "url": web,
                }
            )
        return items, skipped

    def geomet_alerts(
        self, lat: float, lon: float
    ) -> tuple[list[dict[str, Any]], int]:
        collection = self._collection("ca_alert_collection", "weather-alerts")
        delta = self._float_setting("ca_bbox_delta_degrees", 0.25, 0.01, 5.0)
        query = urllib.parse.urlencode(
            [
                ("f", "json"),
                ("bbox", _bbox_delta(lat, lon, delta)),
                ("limit", str(self._max_results())),
                ("lang", "en"),
            ],
            safe=",",
        )
        url = f"{GEOMET_API}/collections/{collection}/items?{query}"
        payload = self._fetch_json("eccc-alerts", url)
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list):
            raise HazardError(
                "eccc-alerts: unexpected response format", reason="bad_upstream_response"
            )
        items: list[dict[str, Any]] = []
        skipped = 0
        for index, feature in enumerate(features, start=1):
            if not isinstance(feature, dict):
                continue
            props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
            status_en = str(props.get("status_en") or "").strip().lower()
            status_fr = str(props.get("status_fr") or "").strip().lower()
            if status_en in INACTIVE_ECCC_EN or status_fr in INACTIVE_ECCC_FR:
                skipped += 1
                continue
            fid = (
                _clean(feature.get("id"))
                or _clean(props.get("feature_id"))
                or f"eccc-{index}"
            )
            alert_type = _clean(props.get("alert_type")) or ""
            title = (
                _clean(props.get("alert_name_en"))
                or _clean(props.get("alert_short_name_en"))
                or alert_type.title()
                or "ECCC weather alert"
            )
            feature_name = _clean(props.get("feature_name_en"))
            province = _clean(props.get("province"))
            area = ", ".join(part for part in (feature_name, province) if part) or None
            web = (
                fid
                if fid.startswith("http")
                else f"{GEOMET_API}/collections/{collection}/items/{urllib.parse.quote(fid, safe='')}?lang=en"
            )
            items.append(
                {
                    "source": "eccc-alerts",
                    "id": fid,
                    "title": title,
                    "severity": normalize_severity(alert_type),
                    "area": area,
                    "expires": _clean(props.get("expiration_datetime"))
                    or _clean(props.get("event_end_datetime")),
                    "url": web,
                }
            )
        return items, skipped

    def geomet_hydrometric(
        self, lat: float, lon: float
    ) -> tuple[list[dict[str, Any]], int]:
        collection = self._collection(
            "ca_hydrometric_collection", "hydrometric-stations"
        )
        delta = self._float_setting("ca_bbox_delta_degrees", 0.25, 0.01, 5.0)
        query = urllib.parse.urlencode(
            [
                ("f", "json"),
                ("bbox", _bbox_delta(lat, lon, delta)),
                ("limit", str(self._max_results())),
                ("lang", "en"),
            ],
            safe=",",
        )
        url = f"{GEOMET_API}/collections/{collection}/items?{query}"
        payload = self._fetch_json("eccc-hydrometric", url)
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list):
            raise HazardError(
                "eccc-hydrometric: unexpected response format",
                reason="bad_upstream_response",
            )
        items: list[dict[str, Any]] = []
        skipped = 0
        for index, feature in enumerate(features, start=1):
            if not isinstance(feature, dict):
                continue
            props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
            status = str(props.get("STATUS_EN") or "").strip().lower()
            if status in INACTIVE_STATION:
                skipped += 1
                continue
            fid = (
                _clean(feature.get("id"))
                or _clean(props.get("STATION_NUMBER"))
                or f"eccc-station-{index}"
            )
            name = _clean(props.get("STATION_NAME")) or f"Station {fid}"
            web = (
                fid
                if fid.startswith("http")
                else f"{GEOMET_API}/collections/{collection}/items/{urllib.parse.quote(fid, safe='')}?lang=en"
            )
            item: dict[str, Any] = {
                "source": "eccc-hydrometric",
                "id": fid,
                "title": f"Hydrometric station: {name}",
                "severity": "unknown",
                "area": _clean(props.get("PROV_TERR_STATE_LOC")),
                "expires": None,
                "url": web,
            }
            coords = _point_from_geometry(feature.get("geometry"))
            if coords:
                item["coords"] = coords
            items.append(item)
        return items, skipped

    # -- aggregators ----------------------------------------------------------

    def _selected_sources(
        self,
        value: str | None,
        setting_key: str,
        allowed: tuple[str, ...],
    ) -> list[str]:
        if value is None or value == "all":
            configured = [item for item in self._csv(setting_key) if item in allowed]
            return configured or list(allowed)
        if value not in allowed:
            raise HazardError(
                f"unsupported source or country '{value}'", reason="invalid_arguments"
            )
        return [value]

    def alerts(
        self, *, lat: float, lon: float, country: str | None = None
    ) -> dict[str, Any]:
        selected = self._selected_sources(country, "enabled_countries", ("us", "ca"))
        items: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        sources: list[str] = []
        skipped = 0
        last_exc: HazardError | None = None
        if "us" in selected:
            try:
                got, excluded = self.nws_alerts(lat, lon)
                items.extend(got)
                skipped += excluded
                sources.append("nws")
            except HazardError as exc:
                errors.append({"source": "nws", "error": str(exc)})
                last_exc = exc
        if "ca" in selected:
            try:
                got, excluded = self.geomet_alerts(lat, lon)
                items.extend(got)
                skipped += excluded
                sources.append("eccc-alerts")
            except HazardError as exc:
                errors.append({"source": "eccc-alerts", "error": str(exc)})
                last_exc = exc
        if not sources:
            if len(selected) == 1 and last_exc is not None:
                raise last_exc
            detail = (
                "; ".join(f"{err['source']}: {err['error']}" for err in errors)
                or "no enabled sources"
            )
            raise HazardError(f"hazard alerts failed: {detail}", reason="upstream")
        normalized = dedupe_and_sort(items, self._max_results())
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "count": len(normalized),
            "alerts": normalized,
            "sources": sources,
            "errors": errors,
            "excluded_inactive": skipped,
            "query": {"lat": lat, "lon": lon, "country": country or "enabled"},
            "note": (
                "Public hazard feeds only; NWS covers the US, ECCC alerts cover Canada. "
                "ECCC severity is derived from alert_type (warning=severe, watch=moderate, "
                "advisory/statement=minor). Not official advice for life-safety decisions."
            ),
        }

    def flood(
        self, *, lat: float, lon: float, country: str | None = None
    ) -> dict[str, Any]:
        selected = self._selected_sources(
            country, "enabled_flood_sources", ("uk", "ca")
        )
        items: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        sources: list[str] = []
        skipped = 0
        last_exc: HazardError | None = None
        if "uk" in selected:
            try:
                got, excluded = self.ea_floods(lat, lon)
                items.extend(got)
                skipped += excluded
                sources.append("ea-flood")
            except HazardError as exc:
                errors.append({"source": "ea-flood", "error": str(exc)})
                last_exc = exc
        if "ca" in selected:
            try:
                got, excluded = self.geomet_hydrometric(lat, lon)
                items.extend(got)
                skipped += excluded
                sources.append("eccc-hydrometric")
            except HazardError as exc:
                errors.append({"source": "eccc-hydrometric", "error": str(exc)})
                last_exc = exc
        if not sources:
            if len(selected) == 1 and last_exc is not None:
                raise last_exc
            detail = (
                "; ".join(f"{err['source']}: {err['error']}" for err in errors)
                or "no enabled sources"
            )
            raise HazardError(f"hazard flood lookup failed: {detail}", reason="upstream")
        normalized = dedupe_and_sort(items, self._max_results())
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "count": len(normalized),
            "floods": normalized,
            "sources": sources,
            "errors": errors,
            "excluded_inactive": skipped,
            "query": {"lat": lat, "lon": lon, "country": country or "enabled"},
            "note": (
                "UK EA entries are official flood warnings/alerts for the point; "
                "ECCC 'eccc-hydrometric' entries are nearby water-level/flow monitoring "
                "stations, not flood warnings. No safety-critical guarantee."
            ),
        }

    def quakes(
        self,
        *,
        lat: float,
        lon: float,
        radius_km: float = 100.0,
        min_magnitude: float = 2.5,
        days: int = 7,
    ) -> dict[str, Any]:
        radius = max(1.0, min(float(radius_km), 2000.0))
        magnitude = max(0.0, min(float(min_magnitude), 10.0))
        window = max(1, min(int(days), 90))
        starttime = (datetime.fromtimestamp(self._clock(), tz=UTC) - timedelta(days=window)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        query = urllib.parse.urlencode(
            [
                ("format", "geojson"),
                ("latitude", f"{lat:.4f}"),
                ("longitude", f"{lon:.4f}"),
                ("maxradiuskm", f"{radius:g}"),
                ("minmagnitude", f"{magnitude:g}"),
                ("starttime", starttime),
                ("orderby", "time"),
                ("eventtype", "earthquake"),
                ("limit", str(self._max_results())),
            ],
            safe=",",
        )
        url = f"{USGS_QUAKE_BASE}?{query}"
        payload = self._fetch_json("usgs", url)
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list):
            raise HazardError(
                "usgs: unexpected response format", reason="bad_upstream_response"
            )
        items: list[dict[str, Any]] = []
        for index, feature in enumerate(features, start=1):
            if not isinstance(feature, dict):
                continue
            props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
            fid = (
                _clean(feature.get("id"))
                or _clean(props.get("ids"))
                or _clean(props.get("code"))
                or f"usgs-{index}"
            )
            magnitude_value = _num(props.get("mag"))
            place = _clean(props.get("place"))
            title = _clean(props.get("title"))
            if not title:
                base = (
                    f"M{magnitude_value:g} earthquake"
                    if magnitude_value is not None
                    else "Earthquake"
                )
                title = f"{base} - {place}" if place else base
            item: dict[str, Any] = {
                "source": "usgs",
                "id": fid,
                "title": title,
                "severity": quake_severity(magnitude_value),
                "area": place,
                "expires": None,
                "url": _clean(props.get("url")),
                "magnitude": magnitude_value,
            }
            geometry = feature.get("geometry")
            if isinstance(geometry, dict):
                coords = geometry.get("coordinates")
                if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                    qlon = _num(coords[0])
                    qlat = _num(coords[1])
                    depth = _num(coords[2]) if len(coords) >= 3 else None
                    if qlat is not None and qlon is not None:
                        point: dict[str, Any] = {"lat": qlat, "lon": qlon}
                        if depth is not None:
                            point["depth_km"] = depth
                        item["coords"] = point
            items.append(item)
        normalized = dedupe_and_sort(items, self._max_results())
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "count": len(normalized),
            "quakes": normalized,
            "sources": ["usgs"],
            "errors": [],
            "query": {
                "lat": lat,
                "lon": lon,
                "radius_km": radius,
                "min_magnitude": magnitude,
                "days": window,
                "starttime": starttime,
            },
            "note": (
                "USGS earthquake catalogue (global). Severity is derived from magnitude "
                "(>=7 extreme, >=6 severe, >=4.5 moderate, below minor)."
            ),
        }

    def global_alerts(
        self,
        *,
        type: str | None = "all",
        min_alert: str | None = "Orange",
        limit: int = 25,
        days: int = 7,
    ) -> dict[str, Any]:
        raw_type = _clean(type)
        if raw_type is None or raw_type.lower() in ("all", "*"):
            types = list(GDACS_EVENT_TYPES)
        else:
            code = raw_type.upper()
            if code not in GDACS_EVENT_TYPES:
                raise HazardError(
                    f"unsupported GDACS event type '{raw_type}' (use all or "
                    + ", ".join(GDACS_EVENT_TYPES)
                    + ")",
                    reason="invalid_arguments",
                )
            types = [code]
        raw_alert = _clean(min_alert) or "Orange"
        level = raw_alert.capitalize()
        if level not in GDACS_ALERT_LEVELS:
            raise HazardError(
                f"unsupported min_alert '{raw_alert}' (use Green, Orange or Red)",
                reason="invalid_arguments",
            )
        levels = list(GDACS_ALERT_LEVELS[GDACS_ALERT_LEVELS.index(level):])
        try:
            days_value = max(1, min(int(days), 30))
        except (TypeError, ValueError):
            days_value = 7
        try:
            limit_value = max(1, min(int(limit), 25))
        except (TypeError, ValueError):
            limit_value = 25
        now = datetime.fromtimestamp(self._clock(), tz=UTC)
        to_date = now.date().isoformat()
        from_date = (now - timedelta(days=days_value)).date().isoformat()
        query = urllib.parse.urlencode(
            [
                ("fromDate", from_date),
                ("toDate", to_date),
                ("alertlevel", ";".join(levels)),
                ("eventlist", ",".join(types)),
                ("limit", str(limit_value)),
            ]
        )
        url = f"{GDACS_SEARCH_BASE}?{query}"
        payload = self._fetch_json("gdacs", url)
        if not isinstance(payload, dict):
            raise HazardError(
                "gdacs: unexpected response format", reason="bad_upstream_response"
            )
        error = payload.get("error")
        if error:
            detail = error.get("message") if isinstance(error, dict) else error
            raise HazardError(
                f"gdacs: {_clean(detail) or 'upstream error'}", reason="upstream"
            )
        features = payload.get("features")
        if not isinstance(features, list):
            raise HazardError(
                "gdacs: unexpected response format", reason="bad_upstream_response"
            )
        min_rank = GDACS_ALERT_LEVELS.index(level)
        items: list[dict[str, Any]] = []
        for raw in features:
            if not isinstance(raw, dict):
                continue
            props = raw.get("properties") if isinstance(raw.get("properties"), dict) else {}
            event_type = (_clean(props.get("eventtype")) or "").upper()
            event_id = _clean(props.get("eventid"))
            if not event_id:
                continue
            if len(types) != len(GDACS_EVENT_TYPES) and event_type not in types:
                continue
            alert_text = (
                _clean(props.get("alertlevel"))
                or _clean(props.get("episodealertlevel"))
                or ""
            )
            alert_level = alert_text.capitalize()
            if alert_level not in GDACS_SEVERITY:
                continue
            if GDACS_ALERT_LEVELS.index(alert_level) < min_rank:
                continue
            episode_id = _clean(props.get("episodeid"))
            fid = f"{event_type}-{event_id}" if event_type else str(event_id)
            if episode_id:
                fid = f"{fid}-{episode_id}"
            title = (
                _clean(props.get("name"))
                or _clean(props.get("eventname"))
                or _clean(props.get("description"))
                or _clean(props.get("htmldescription"))
                or (f"{event_type} event" if event_type else "GDACS event")
            )
            urls = props.get("url") if isinstance(props.get("url"), dict) else {}
            web = _http_url(urls.get("report")) or _http_url(urls.get("details"))
            if not web and event_type:
                report: list[tuple[str, str]] = [
                    ("eventid", str(event_id)),
                    ("eventtype", event_type),
                ]
                if episode_id:
                    report.append(("episodeid", str(episode_id)))
                web = "https://www.gdacs.org/report.aspx?" + urllib.parse.urlencode(report)
            item: dict[str, Any] = {
                "source": "GDACS",
                "id": fid,
                "title": title,
                "severity": GDACS_SEVERITY[alert_level],
                "area": _clean(props.get("country")),
                "expires": _clean(props.get("todate")),
                "url": web,
            }
            coords = _point_from_geometry(raw.get("geometry"))
            if coords:
                item["coords"] = coords
            items.append(item)
        normalized = dedupe_and_sort(items, limit_value)
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "count": len(normalized),
            "alerts": normalized,
            "sources": ["gdacs"],
            "errors": [],
            "query": {
                "type": "all" if len(types) > 1 else types[0],
                "min_alert": level,
                "alert_levels": levels,
                "limit": limit_value,
                "days": days_value,
                "from_date": from_date,
                "to_date": to_date,
            },
            "note": (
                "GDACS global disaster alerts (EU JRC / UN OCHA) filtered by date "
                "window, event type and alert level. Severity maps GDACS alert levels "
                "Red=extreme, Orange=severe, Green=moderate. GDACS levels are "
                "model-derived global estimates; official local warnings and evacuation "
                "orders prevail. Upstream returned "
                f"{len(features)} feature(s); results capped locally to {len(normalized)} "
                f"(limit {limit_value}; GDACS may ignore the limit parameter)."
            ),
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "hazard-watch",
            "version": "0.2.0",
            "sources": {
                "nws": {
                    "requires_key": False,
                    "coverage": "United States (point alerts)",
                    "endpoint": NWS_BASE,
                },
                "ea-flood": {
                    "requires_key": False,
                    "coverage": "England (UK EA flood warnings)",
                    "endpoint": EA_FLOOD_BASE,
                },
                "usgs": {
                    "requires_key": False,
                    "coverage": "Global earthquakes",
                    "endpoint": USGS_QUAKE_BASE,
                },
                "eccc-alerts": {
                    "requires_key": False,
                    "coverage": "Canada weather alerts",
                    "collection": str(self._setting("ca_alert_collection") or "weather-alerts"),
                    "endpoint": f"{GEOMET_API}/collections",
                },
                "eccc-hydrometric": {
                    "requires_key": False,
                    "coverage": "Canada hydrometric stations (monitoring, not warnings)",
                    "collection": str(
                        self._setting("ca_hydrometric_collection")
                        or "hydrometric-stations"
                    ),
                    "endpoint": f"{GEOMET_API}/collections",
                },
                "gdacs": {
                    "requires_key": False,
                    "coverage": "Global disaster alerts (earthquakes, cyclones, floods, volcanoes, wildfires, droughts)",
                    "endpoint": GDACS_SEARCH_BASE,
                },
            },
            "settings": {
                "request_timeout_seconds": self._int_setting(
                    "request_timeout_seconds", 15, 1, 120
                ),
                "max_results": self._max_results(),
                "enabled_countries": self._csv("enabled_countries"),
                "enabled_flood_sources": self._csv("enabled_flood_sources"),
                "ca_alert_collection": str(
                    self._setting("ca_alert_collection") or "weather-alerts"
                ),
                "ca_hydrometric_collection": str(
                    self._setting("ca_hydrometric_collection")
                    or "hydrometric-stations"
                ),
                "ca_bbox_delta_degrees": self._float_setting(
                    "ca_bbox_delta_degrees", 0.25, 0.01, 5.0
                ),
                "ea_flood_radius_km": self._int_setting(
                    "ea_flood_radius_km", 25, 1, 200
                ),
            },
            "notes": [
                "All feeds are keyless public HTTPS JSON endpoints; no files, cache, "
                "telemetry or background polling.",
                "ECCC GeoMet collection names verified: weather-alerts and "
                "hydrometric-stations. Collection names are configurable.",
                "ECCC severity and earthquake severity are derived, not publisher ratings.",
                "GDACS severity maps alert level (Red=extreme, Orange=severe, Green=moderate); "
                "GDACS levels are model-derived estimates, not official local warnings.",
                "Public feeds may lag or be unavailable; never use as the sole source for "
                "life-safety decisions — follow local emergency officials.",
            ],
        }
