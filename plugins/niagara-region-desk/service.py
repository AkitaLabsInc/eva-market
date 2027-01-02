"""Niagara Region service: static GTFS, GTFS-Realtime, waste guide, CKAN, news.

Single orchestrator behind every tool and CLI command:

- Static GTFS (``http://68.71.24.110/gtfs/GTFSExport.zip``, historic mirror
  ``https://maps.niagararegion.ca/googletransit/NiagaraRegionTransit.zip``):
  downloaded via the allow-listed transport, parsed with stdlib
  ``csv``/``zipfile``. Small tables (routes, stops, trips, calendar) are cached
  as JSON in profile plugin state; ``stop_times.txt`` (tens of MB) is cached as a
  file under the plugin data dir. Both honour ``cache_ttl_seconds``
  (default 86400; 0 disables).
- GTFS-Realtime vehicle positions decoded with a minimal protobuf wire parser
  (see ``gtfsrt.py``). If decoding is not reliably verifiable the tool reports
  endpoint health + byte counts honestly, never invented positions. The
  trip-updates and alerts endpoints are reported as health-only (bytes +
  entity counts).
- Waste: the Region's address finder is a JS ReCollect widget
  (``assets.ca.recollect.net/api/widget.js``, area ``NiagaraRegionON``) with no
  clean keyless server-side address endpoint verified on 2027-01-02, so
  ``waste_lookup`` returns the 2027 Waste Collection Guide Week A / Week B
  municipality mapping plus the finder deep link, labelled guide-based.
- Open data: CKAN ``package_search`` on niagaraopendata.ca.
- News: latest posts parsed from the Region news-and-notices listing page.

Only public municipal/Region information is used; no personal data.
"""
from __future__ import annotations

import csv
import html
import io
import json
import math
import re
import time
import urllib.parse
import zipfile
from datetime import UTC, datetime, time as dt_time, timedelta, date as date_cls
from pathlib import Path
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from . import gtfsrt
from .transport import FetchError, HttpTransport

VERSION = "0.1.0"
VERIFIED_AT = "2027-01-02"
TIMEZONE = "America/Toronto"

GTFS_PRIMARY_URL = "http://68.71.24.110/gtfs/GTFSExport.zip"
GTFS_MIRROR_URL = "https://maps.niagararegion.ca/googletransit/NiagaraRegionTransit.zip"
RT_VEHICLEPOSITIONS_URL = "https://gtfs.niagaratransit.ca/vehiclepositions"
RT_TRIPUPDATES_URL = "https://gtfs.niagaratransit.ca/tripupdates"
RT_ALERTS_URL = "https://gtfs.niagaratransit.ca/alerts"
CKAN_PACKAGE_SEARCH_URL = "https://niagaraopendata.ca/api/3/action/package_search"
NEWS_URL = "https://www.niagararegion.ca/news-and-notices/"
WASTE_FINDER_URL = "https://www.niagararegion.ca/garbage-and-organics/residential-waste-collection/find-your-collection-day/"
WASTE_GUIDE_URL = "https://www.niagararegion.ca/media/fp4j1ghm/2027-waste-collection-guide.pdf"
WASTE_APP_PACKAGE = "ca.niagararegion.recollect.waste"

GTFS_HOSTS = frozenset({"68.71.24.110", "maps.niagararegion.ca"})
RT_HOST = "gtfs.niagaratransit.ca"
CKAN_HOST = "niagaraopendata.ca"
REGION_HOST = "www.niagararegion.ca"
ALLOWED_HOSTS = frozenset({*GTFS_HOSTS, RT_HOST, CKAN_HOST, REGION_HOST})

DEFAULT_CACHE_TTL = 86400
DEFAULT_TIMEOUT = 30
MAX_GTFS_ZIP_BYTES = 32 * 1024 * 1024
MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_ROUTE_LIMIT = 50
MAX_ROUTE_LIMIT = 200
DEFAULT_NEAR_LIMIT = 20
MAX_NEAR_LIMIT = 100
DEFAULT_NEXT_LIMIT = 10
MAX_NEXT_LIMIT = 50
DEFAULT_REALTIME_LIMIT = 50
MAX_REALTIME_LIMIT = 500
DEFAULT_OPENDATA_LIMIT = 10
MAX_OPENDATA_LIMIT = 100
DEFAULT_NEWS_LIMIT = 10
MAX_NEWS_LIMIT = 50
MAX_NOTES_LENGTH = 300

WEEK_A = ["Fort Erie", "Niagara-on-the-Lake", "Pelham", "St. Catharines", "Thorold", "Wainfleet", "West Lincoln"]
WEEK_B = ["Grimsby", "Lincoln", "Niagara Falls", "Port Colborne", "Welland"]
WASTE_WEEKS: dict[str, str] = {name: "Week A" for name in WEEK_A} | {name: "Week B" for name in WEEK_B}

WEEKDAY_FIELDS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

CAVEATS = [
    "Static GTFS is a snapshot feed (feed_info date range in region_status/transit_routes cache info); schedules can change between feed publications and do not reflect delays. Check transit_realtime for live vehicle positions.",
    "GTFS-Realtime vehicle positions are decoded from the Region's protobuf feed with a minimal wire parser verified on 2027-01-02; entities without a plausible position are skipped and counted, never invented. Trip updates and alerts endpoints are health-only here (bytes + entity counts).",
    "transit_next evaluates calendar.txt plus calendar_dates.txt exceptions for the America/Toronto service day and lists scheduled (not realtime-adjusted) departures.",
    "waste_lookup is guide-based: the Region's address finder is the JS ReCollect widget (area NiagaraRegionON); no clean keyless address endpoint was verifiable on 2027-01-02, so no per-address collection day is claimed. Week A/B is the garbage cycle from the 2027 Waste Collection Guide; green bin (organics) is weekly and items must be at the curb by 7 a.m. Confirm your exact day in the finder/app.",
    "Niagara Open Data CKAN datasets include historical/unmaintained packages (e.g. the Dec 2020 transit routes dataset notes it is no longer maintained); check metadata_modified per dataset.",
    "Region news posts are parsed from the public news-and-notices listing; titles and links only, no article body is fetched.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class NiagaraError(RuntimeError):
    """An expected failure returned to the model as a ToolError / CLI error."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _float_or_none(value: Any) -> float | None:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError, AttributeError):
        return None
    return number if math.isfinite(number) else None


def _parse_gtfs_date(text: str | None) -> date_cls | None:
    cleaned = _clean(text)
    if not cleaned:
        return None
    try:
        return datetime.strptime(cleaned, "%Y%m%d").date()
    except ValueError:
        return None


def _parse_iso_date(text: Any) -> date_cls:
    cleaned = _clean(text)
    if not cleaned:
        raise NiagaraError("date is required (YYYY-MM-DD).", reason="invalid_date")
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError as exc:
        raise NiagaraError(f"date must be YYYY-MM-DD, got {cleaned!r}.", reason="invalid_date") from exc


def _gtfs_time_seconds(text: Any) -> int | None:
    cleaned = _clean(text)
    if not cleaned:
        return None
    parts = cleaned.split(":")
    try:
        if len(parts) == 3:
            hours, minutes, seconds = (int(part) for part in parts)
        elif len(parts) == 2:
            hours, minutes, seconds = int(parts[0]), int(parts[1]), 0
        else:
            return None
    except ValueError:
        return None
    if minutes > 59 or seconds > 59 or hours < 0:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _match_tokens(query: str | None, *parts: Any) -> bool:
    if not query or not str(query).strip():
        return True
    haystack = " ".join(str(part) for part in parts if part).lower()
    return all(token in haystack for token in str(query).lower().split() if token)


def _bounded_int(value: Any, default: int, low: int, high: int, label: str) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise NiagaraError(f"{label} must be an integer.", reason=f"invalid_{label}")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise NiagaraError(f"{label} must be an integer.", reason=f"invalid_{label}") from exc
    return max(low, min(number, high))


def _csv_rows(text: str) -> list[dict[str, Any]]:
    if not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    rows: list[dict[str, Any]] = []
    for raw in reader:
        if raw is None:
            continue
        rows.append({str(key): (value if value is not None else "") for key, value in raw.items() if key is not None})
    return rows


class NiagaraService:
    def __init__(self, services: Any, *, fetcher: Fetcher | None = None, clock: Callable[[], float] = time.time) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock
        self._memory_feed: dict[str, Any] | None = None

    # -- settings / state ------------------------------------------------------

    def _setting_int(self, key: str, default: int, low: int, high: int) -> int:
        value: Any = default
        settings = getattr(self._services, "settings", None)
        if settings is not None:
            try:
                value = settings.get(key, default)
            except Exception:
                value = default
        if value is None or isinstance(value, bool):
            value = default
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = default
        return max(low, min(number, high))

    def _cache_ttl(self) -> int:
        return self._setting_int("cache_ttl_seconds", DEFAULT_CACHE_TTL, 0, 604800)

    def _timeout(self) -> int:
        return self._setting_int("request_timeout_seconds", DEFAULT_TIMEOUT, 1, 120)

    def settings(self) -> dict[str, Any]:
        return {"cache_ttl_seconds": self._cache_ttl(), "request_timeout_seconds": self._timeout()}

    def _state_get(self, key: str) -> Any:
        state = getattr(self._services, "state", None)
        if state is None:
            return None
        try:
            return state.get(key, None)
        except Exception:
            return None

    def _state_set(self, key: str, value: Any) -> None:
        state = getattr(self._services, "state", None)
        if state is None:
            return
        try:
            state.set(key, value)
        except Exception:
            pass

    def _data_dir(self) -> Path | None:
        try:
            directory = getattr(self._services, "data_dir", None)
            return Path(directory) if directory is not None else None
        except Exception:
            return None

    def _stop_times_path(self) -> Path | None:
        directory = self._data_dir()
        return (directory / "gtfs" / "stop_times.txt") if directory is not None else None

    # -- HTTP ------------------------------------------------------------------

    def _transport(self) -> HttpTransport:
        return HttpTransport(self._services, timeout=float(self._timeout()))

    def _fetch_bytes(self, provider: str, url: str, *, allowed_hosts, accept: str = "*/*", max_bytes: int = MAX_BODY_BYTES) -> bytes:
        headers = {"Accept": accept}
        if self._fetcher is not None:
            from .transport import DEFAULT_USER_AGENT

            headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": accept}
            try:
                payload = self._fetcher(url, headers)
            except NiagaraError:
                raise
            except Exception as exc:  # injected transport boundary
                raise NiagaraError(f"{provider}: request failed ({type(exc).__name__}).", reason="network") from exc
            if isinstance(payload, (bytes, bytearray)):
                body = bytes(payload)
            elif isinstance(payload, str):
                body = payload.encode("utf-8")
            elif isinstance(payload, (dict, list)):
                body = json.dumps(payload).encode("utf-8")
            else:
                raise NiagaraError(f"{provider}: unexpected fetcher payload ({type(payload).__name__}).", reason="bad_upstream_response")
            if len(body) > max_bytes:
                raise NiagaraError(f"{provider}: response too large.", reason="too_large")
            return body
        try:
            _, _, body = self._transport().get_bytes(provider, url, headers=headers, allowed_hosts=set(allowed_hosts), max_bytes=max_bytes)
        except FetchError as exc:
            kind = exc.kind or "network"
            reason = {"rate_limit": "rate_limited", "too_large": "too_large", "parse": "bad_upstream_response"}.get(kind, kind)
            raise NiagaraError(str(exc), reason=reason, status=exc.status) from exc
        return body

    def _fetch_json(self, provider: str, url: str, *, allowed_hosts) -> Any:
        body = self._fetch_bytes(provider, url, allowed_hosts=allowed_hosts, accept="application/json")
        if not body.strip():
            raise NiagaraError(f"{provider}: empty response.", reason="bad_upstream_response")
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise NiagaraError(f"{provider}: response was not valid JSON.", reason="bad_upstream_response") from exc

    # -- static GTFS -----------------------------------------------------------

    def _parse_feed_zip(self, blob: bytes, source_url: str) -> dict[str, Any]:
        try:
            archive = zipfile.ZipFile(io.BytesIO(blob))
        except (zipfile.BadZipFile, OSError) as exc:
            raise NiagaraError("Niagara Region Transit GTFS: response was not a valid zip archive.", reason="bad_upstream_response") from exc
        names = {name.rsplit("/", 1)[-1]: name for name in archive.namelist()}

        def read_csv(key: str, *, required: bool = False) -> list[dict[str, Any]]:
            member = names.get(key)
            if member is None:
                if required:
                    raise NiagaraError(f"Niagara Region Transit GTFS: archive is missing {key}.", reason="bad_upstream_response")
                return []
            try:
                text = archive.read(member).decode("utf-8-sig", "replace")
            except (OSError, RuntimeError) as exc:
                raise NiagaraError(f"Niagara Region Transit GTFS: could not read {key}.", reason="bad_upstream_response") from exc
            return _csv_rows(text)

        stops: list[dict[str, Any]] = []
        for row in read_csv("stops.txt", required=True):
            stop_id = _clean(row.get("stop_id"))
            if not stop_id:
                continue
            stops.append(
                {
                    "stop_id": stop_id,
                    "stop_code": _clean(row.get("stop_code")),
                    "stop_name": _clean(row.get("stop_name")) or stop_id,
                    "stop_desc": _clean(row.get("stop_desc")),
                    "latitude": _float_or_none(row.get("stop_lat")),
                    "longitude": _float_or_none(row.get("stop_lon")),
                    "zone_id": _clean(row.get("zone_id")),
                    "wheelchair_boarding": _clean(row.get("wheelchair_boarding")),
                }
            )
        routes: list[dict[str, Any]] = []
        for row in read_csv("routes.txt", required=True):
            route_id = _clean(row.get("route_id"))
            if not route_id:
                continue
            routes.append(
                {
                    "route_id": route_id,
                    "agency_id": _clean(row.get("agency_id")),
                    "route_short_name": _clean(row.get("route_short_name")),
                    "route_long_name": _clean(row.get("route_long_name")),
                    "route_desc": _clean(row.get("route_desc")),
                    "route_type": _clean(row.get("route_type")),
                    "route_url": _clean(row.get("route_url")),
                    "route_color": _clean(row.get("route_color")),
                }
            )
        trips: dict[str, Any] = {}
        for row in read_csv("trips.txt"):
            trip_id = _clean(row.get("trip_id"))
            if not trip_id:
                continue
            trips[trip_id] = {
                "trip_id": trip_id,
                "route_id": _clean(row.get("route_id")),
                "service_id": _clean(row.get("service_id")),
                "trip_headsign": _clean(row.get("trip_headsign")),
                "direction_id": _clean(row.get("direction_id")),
            }
        calendar: dict[str, Any] = {}
        for row in read_csv("calendar.txt"):
            service_id = _clean(row.get("service_id"))
            if not service_id:
                continue
            calendar[service_id] = {
                "weekday": [str(row.get(day) or "0").strip() == "1" for day in WEEKDAY_FIELDS],
                "start_date": _clean(row.get("start_date")),
                "end_date": _clean(row.get("end_date")),
            }
        added: list[str] = []
        removed: list[str] = []
        for row in read_csv("calendar_dates.txt"):
            service_id = _clean(row.get("service_id"))
            day = _clean(row.get("date"))
            exception = _clean(row.get("exception_type"))
            if not service_id or not day:
                continue
            entry = f"{service_id}|{day}"
            if exception == "1":
                added.append(entry)
            elif exception == "2":
                removed.append(entry)
        agency_rows = read_csv("agency.txt")
        feed_rows = read_csv("feed_info.txt")
        stop_times_member = names.get("stop_times.txt")
        if stop_times_member is None:
            raise NiagaraError("Niagara Region Transit GTFS: archive is missing stop_times.txt.", reason="bad_upstream_response")
        try:
            stop_times_text = archive.read(stop_times_member).decode("utf-8-sig", "replace")
        except (OSError, RuntimeError) as exc:
            raise NiagaraError("Niagara Region Transit GTFS: could not read stop_times.txt.", reason="bad_upstream_response") from exc
        stop_times_rows = max(0, stop_times_text.count("\n") - 1) if stop_times_text.strip() else 0
        now = float(self._clock())
        return {
            "source_url": source_url,
            "fetched_ts": now,
            "fetched_at": iso_utc(now),
            "zip_bytes": len(blob),
            "stop_times_bytes": len(stop_times_text.encode("utf-8")),
            "counts": {"routes": len(routes), "stops": len(stops), "trips": len(trips), "stop_times": stop_times_rows, "services": len(calendar)},
            "routes": routes,
            "stops": stops,
            "trips": trips,
            "calendar": calendar,
            "calendar_dates_added": added,
            "calendar_dates_removed": removed,
            "agency": agency_rows[0] if agency_rows else {},
            "feed_info": feed_rows[0] if feed_rows else {},
            "stop_times_text": stop_times_text,
            "stop_times_path": None,
        }

    def _persist_feed(self, feed: dict[str, Any]) -> None:
        ttl = self._cache_ttl()
        path = self._stop_times_path()
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(str(feed.get("stop_times_text") or ""), encoding="utf-8")
                tmp.replace(path)
                feed["stop_times_path"] = str(path)
            except OSError:
                path = None
        if ttl > 0:
            meta = {key: feed.get(key) for key in (
                "source_url", "fetched_ts", "fetched_at", "zip_bytes", "stop_times_bytes", "counts",
                "routes", "stops", "calendar", "calendar_dates_added", "calendar_dates_removed", "agency", "feed_info",
            )}
            meta["trips"] = list(feed.get("trips", {}).values())
            meta["has_stop_times_file"] = bool(feed.get("stop_times_path"))
            self._state_set("gtfs_feed_v1", meta)

    def _feed_from_cache(self) -> dict[str, Any] | None:
        ttl = self._cache_ttl()
        if ttl <= 0:
            return None
        meta = self._state_get("gtfs_feed_v1")
        if not isinstance(meta, Mapping) or not isinstance(meta.get("fetched_ts"), (int, float)):
            return None
        age = float(self._clock()) - float(meta["fetched_ts"])
        if age < 0 or age >= ttl:
            return None
        path = self._stop_times_path()
        stop_times_path: str | None = None
        stop_times_text: str | None = None
        if path is not None and path.is_file():
            stop_times_path = str(path)
        elif self._memory_feed is not None and self._memory_feed.get("fetched_ts") == meta.get("fetched_ts"):
            stop_times_text = self._memory_feed.get("stop_times_text")
            stop_times_path = self._memory_feed.get("stop_times_path")
        if stop_times_path is None and stop_times_text is None:
            return None
        trips_raw = meta.get("trips") if isinstance(meta.get("trips"), list) else []
        trips = {str(t.get("trip_id")): t for t in trips_raw if isinstance(t, Mapping) and t.get("trip_id")}
        return {
            "source_url": meta.get("source_url"),
            "fetched_ts": meta.get("fetched_ts"),
            "fetched_at": meta.get("fetched_at"),
            "zip_bytes": meta.get("zip_bytes"),
            "stop_times_bytes": meta.get("stop_times_bytes"),
            "counts": meta.get("counts") or {},
            "routes": meta.get("routes") or [],
            "stops": meta.get("stops") or [],
            "trips": trips,
            "calendar": meta.get("calendar") or {},
            "calendar_dates_added": meta.get("calendar_dates_added") or [],
            "calendar_dates_removed": meta.get("calendar_dates_removed") or [],
            "agency": meta.get("agency") or {},
            "feed_info": meta.get("feed_info") or {},
            "stop_times_text": stop_times_text,
            "stop_times_path": stop_times_path,
            "cached": True,
            "cache_age_seconds": int(age),
        }

    def _download_feed(self) -> dict[str, Any]:
        errors: list[str] = []
        last_exc: NiagaraError | None = None
        for url in (GTFS_PRIMARY_URL, GTFS_MIRROR_URL):
            try:
                blob = self._fetch_bytes(
                    "Niagara Region Transit GTFS",
                    url,
                    allowed_hosts=GTFS_HOSTS,
                    accept="application/zip, */*;q=0.5",
                    max_bytes=MAX_GTFS_ZIP_BYTES,
                )
                feed = self._parse_feed_zip(blob, url)
                feed["cached"] = False
                feed["cache_age_seconds"] = 0
                self._persist_feed(feed)
                self._memory_feed = feed
                return feed
            except NiagaraError as exc:
                last_exc = exc
                errors.append(f"{url}: {exc}")
                continue
        detail = "; ".join(errors)
        raise NiagaraError(f"Niagara Region Transit GTFS: download failed. {detail}", reason=(last_exc.reason if last_exc else "network")) from last_exc

    def _load_feed(self, *, refresh: bool = False) -> dict[str, Any]:
        if not refresh:
            cached = self._feed_from_cache()
            if cached is not None:
                return cached
            if self._memory_feed is not None:
                # No usable profile-state/data-dir cache (e.g. services=None offline
                # use): reuse this instance's feed while it is within the TTL.
                ttl = self._cache_ttl()
                age = float(self._clock()) - float(self._memory_feed.get("fetched_ts") or 0)
                if ttl > 0 and 0 <= age < ttl:
                    return self._memory_feed
        return self._download_feed()

    def _cache_info(self) -> dict[str, Any]:
        meta = self._state_get("gtfs_feed_v1")
        ttl = self._cache_ttl()
        if not isinstance(meta, Mapping) or not isinstance(meta.get("fetched_ts"), (int, float)):
            return {"present": False, "fetched_at": None, "age_seconds": None, "ttl_seconds": ttl, "source_url": None, "counts": None, "zip_bytes": None, "stop_times_bytes": None, "has_stop_times_file": False}
        age = max(0, int(float(self._clock()) - float(meta["fetched_ts"])))
        return {
            "present": True,
            "fetched_at": meta.get("fetched_at"),
            "age_seconds": age,
            "ttl_seconds": ttl,
            "fresh": bool(ttl > 0 and age < ttl),
            "source_url": meta.get("source_url"),
            "counts": meta.get("counts"),
            "zip_bytes": meta.get("zip_bytes"),
            "stop_times_bytes": meta.get("stop_times_bytes"),
            "has_stop_times_file": bool(meta.get("has_stop_times_file")),
            "feed_info": meta.get("feed_info") or {},
            "agency": meta.get("agency") or {},
        }

    def _iter_stop_times(self, feed: Mapping[str, Any]):
        path = feed.get("stop_times_path")
        if path:
            try:
                with open(str(path), "r", encoding="utf-8-sig", newline="") as handle:
                    yield from csv.DictReader(handle)
                return
            except OSError as exc:
                raise NiagaraError("Niagara Region Transit GTFS: cached stop_times.txt could not be read.", reason="bad_upstream_response") from exc
        text = feed.get("stop_times_text")
        if text is None:
            raise NiagaraError("Niagara Region Transit GTFS: stop_times cache is unavailable; retry (it will re-download).", reason="bad_upstream_response")
        yield from csv.DictReader(io.StringIO(str(text).lstrip("\ufeff")))

    def _service_active(self, feed: Mapping[str, Any], service_id: str | None, day: date_cls) -> bool:
        if not service_id:
            return False
        stamp = day.strftime("%Y%m%d")
        key = f"{service_id}|{stamp}"
        if key in set(feed.get("calendar_dates_removed") or []):
            return False
        if key in set(feed.get("calendar_dates_added") or []):
            return True
        entry = (feed.get("calendar") or {}).get(service_id)
        if not isinstance(entry, Mapping):
            return False
        start = _parse_gtfs_date(entry.get("start_date"))
        end = _parse_gtfs_date(entry.get("end_date"))
        if start is not None and day < start:
            return False
        if end is not None and day > end:
            return False
        weekday = day.weekday()  # Monday=0
        flags = entry.get("weekday") or []
        return bool(flags[weekday]) if weekday < len(flags) else False

    def _selected_date(self, value: Any) -> date_cls:
        if value is None or (isinstance(value, str) and not value.strip()):
            return datetime.fromtimestamp(float(self._clock()), tz=ZoneInfo(TIMEZONE)).date()
        if isinstance(value, date_cls) and not isinstance(value, datetime):
            return value
        return _parse_iso_date(value)

    def _reference_now(self, selected: date_cls) -> datetime:
        tz = ZoneInfo(TIMEZONE)
        now_local = datetime.fromtimestamp(float(self._clock()), tz=tz)
        if selected != now_local.date():
            return datetime.combine(selected, dt_time.min, tzinfo=tz)
        return now_local

    # -- public tools ----------------------------------------------------------

    def transit_routes(self, query: Any = None, *, limit: Any = DEFAULT_ROUTE_LIMIT, offset: Any = 0, refresh: bool = False) -> dict[str, Any]:
        feed = self._load_feed(refresh=bool(refresh))
        lim = _bounded_int(limit, DEFAULT_ROUTE_LIMIT, 1, MAX_ROUTE_LIMIT, "limit")
        off = _bounded_int(offset, 0, 0, 100000, "offset")
        matched = [r for r in feed.get("routes") or [] if _match_tokens(query, r.get("route_id"), r.get("route_short_name"), r.get("route_long_name"))]
        matched.sort(key=lambda r: (str(r.get("route_short_name") or r.get("route_id")), str(r.get("route_id"))))
        page = matched[off : off + lim]
        return {
            "ok": True,
            "source": GTFS_PRIMARY_URL,
            "feed": self._feed_summary(feed),
            "query": _clean(query),
            "total": len(matched),
            "count": len(page),
            "offset": off,
            "limit": lim,
            "routes": page,
        }

    def _feed_summary(self, feed: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "source_url": feed.get("source_url"),
            "fetched_at": feed.get("fetched_at"),
            "cached": bool(feed.get("cached")),
            "cache_age_seconds": feed.get("cache_age_seconds"),
            "zip_bytes": feed.get("zip_bytes"),
            "counts": feed.get("counts") or {},
            "feed_info": feed.get("feed_info") or {},
            "agency": feed.get("agency") or {},
            "timezone": TIMEZONE,
        }

    def transit_stops_near(self, lat: Any, lon: Any, *, radius_km: Any = 2.0, limit: Any = DEFAULT_NEAR_LIMIT, refresh: bool = False) -> dict[str, Any]:
        lat_f, lon_f = self._validate_lat_lon(lat, lon)
        if radius_km is None or radius_km == "":
            radius = 2.0
        elif isinstance(radius_km, bool):
            raise NiagaraError("radius_km must be a number.", reason="invalid_radius_km")
        else:
            try:
                radius = float(radius_km)
            except (TypeError, ValueError) as exc:
                raise NiagaraError("radius_km must be a number.", reason="invalid_radius_km") from exc
        if not math.isfinite(radius) or radius <= 0 or radius > 50:
            raise NiagaraError("radius_km must be between 0 and 50.", reason="invalid_radius_km")
        lim = _bounded_int(limit, DEFAULT_NEAR_LIMIT, 1, MAX_NEAR_LIMIT, "limit")
        feed = self._load_feed(refresh=bool(refresh))
        results: list[dict[str, Any]] = []
        for stop in feed.get("stops") or []:
            s_lat, s_lon = stop.get("latitude"), stop.get("longitude")
            if s_lat is None or s_lon is None:
                continue
            dist = haversine_km(lat_f, lon_f, float(s_lat), float(s_lon))
            if dist <= radius:
                results.append({**stop, "distance_km": round(dist, 3)})
        results.sort(key=lambda s: (s["distance_km"], str(s.get("stop_name"))))
        return {
            "ok": True,
            "source": GTFS_PRIMARY_URL,
            "feed": self._feed_summary(feed),
            "latitude": lat_f,
            "longitude": lon_f,
            "radius_km": radius,
            "total": len(results),
            "count": len(results[:lim]),
            "limit": lim,
            "stops": results[:lim],
        }

    def _validate_lat_lon(self, lat: Any, lon: Any) -> tuple[float, float]:
        if isinstance(lat, bool) or isinstance(lon, bool):
            raise NiagaraError("lat and lon must be numbers.", reason="invalid_coordinates")
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError) as exc:
            raise NiagaraError("lat and lon must be numbers.", reason="invalid_coordinates") from exc
        if not (math.isfinite(lat_f) and -90 <= lat_f <= 90 and math.isfinite(lon_f) and -180 <= lon_f <= 180):
            raise NiagaraError("lat must be -90..90 and lon -180..180.", reason="invalid_coordinates")
        return lat_f, lon_f

    def _resolve_stop(self, feed: Mapping[str, Any], stop_query: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        query = _clean(stop_query)
        if not query:
            raise NiagaraError("stop is required (stop_id, stop_code or stop name).", reason="invalid_stop")
        stops = feed.get("stops") or []
        for stop in stops:
            if str(stop.get("stop_id")) == query:
                return stop, [stop]
        for stop in stops:
            if _clean(stop.get("stop_code")) == query:
                return stop, [stop]
        lowered = query.lower()
        exact_name = [s for s in stops if str(s.get("stop_name") or "").lower() == lowered]
        if exact_name:
            exact_name.sort(key=lambda s: str(s.get("stop_id")))
            return exact_name[0], exact_name
        matched = [s for s in stops if _match_tokens(query, s.get("stop_name"), s.get("stop_code"), s.get("stop_id"))]
        if not matched:
            raise NiagaraError(f"No stop matching {query!r} in the static GTFS feed.", reason="stop_not_found")
        matched.sort(key=lambda s: (str(s.get("stop_name")), str(s.get("stop_id"))))
        return matched[0], matched

    def transit_next(self, stop_query: Any, *, limit: Any = DEFAULT_NEXT_LIMIT, date_value: Any = None, refresh: bool = False) -> dict[str, Any]:
        lim = _bounded_int(limit, DEFAULT_NEXT_LIMIT, 1, MAX_NEXT_LIMIT, "limit")
        feed = self._load_feed(refresh=bool(refresh))
        stop, candidates = self._resolve_stop(feed, stop_query)
        stop_id = str(stop.get("stop_id"))
        selected = self._selected_date(date_value)
        tz = ZoneInfo(TIMEZONE)
        reference = self._reference_now(selected)
        trips: Mapping[str, Any] = feed.get("trips") or {}
        routes_by_id = {str(r.get("route_id")): r for r in feed.get("routes") or []}
        departures: list[dict[str, Any]] = []
        # Precompute active services for the two candidate service days.
        service_days = [selected - timedelta(days=1), selected]
        active_cache: dict[tuple[str, date_cls], bool] = {}
        for row in self._iter_stop_times(feed):
            if _clean(row.get("stop_id")) != stop_id:
                continue
            trip_id = _clean(row.get("trip_id"))
            trip = trips.get(trip_id or "", {}) if trip_id else {}
            service_id = trip.get("service_id")
            seconds = _gtfs_time_seconds(row.get("departure_time") or row.get("arrival_time"))
            if seconds is None or not service_id:
                continue
            for service_day in service_days:
                key = (str(service_id), service_day)
                if key not in active_cache:
                    active_cache[key] = self._service_active(feed, str(service_id), service_day)
                if not active_cache[key]:
                    continue
                dep_dt = datetime.combine(service_day, dt_time.min, tzinfo=tz) + timedelta(seconds=seconds)
                if dep_dt < reference:
                    continue
                route = routes_by_id.get(str(trip.get("route_id"))) or {}
                departures.append(
                    {
                        "trip_id": trip_id,
                        "route_id": trip.get("route_id"),
                        "route_short_name": route.get("route_short_name"),
                        "route_long_name": route.get("route_long_name"),
                        "trip_headsign": trip.get("trip_headsign"),
                        "direction_id": trip.get("direction_id"),
                        "service_id": service_id,
                        "service_date": service_day.isoformat(),
                        "scheduled_departure": dep_dt.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "scheduled_time_local": dep_dt.strftime("%H:%M:%S"),
                        "arrival_time": _clean(row.get("arrival_time")),
                        "departure_time": _clean(row.get("departure_time")),
                        "stop_sequence": _clean(row.get("stop_sequence")),
                        "in_minutes": round((dep_dt - reference).total_seconds() / 60.0, 1) if selected == reference.date() else None,
                    }
                )
        departures.sort(key=lambda d: (d["scheduled_departure"], str(d.get("route_short_name")), str(d.get("trip_id"))))
        return {
            "ok": True,
            "source": GTFS_PRIMARY_URL,
            "feed": self._feed_summary(feed),
            "stop": stop,
            "matched_stops": candidates if len(candidates) > 1 else None,
            "matched_stop_count": len(candidates),
            "date": selected.isoformat(),
            "timezone": TIMEZONE,
            "reference_now": reference.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "count": len(departures[:lim]),
            "limit": lim,
            "departures": departures[:lim],
            "note": "Scheduled departures from calendar.txt/calendar_dates.txt for the America/Toronto service day (previous service day included for trips past midnight scheduled at 24:00+). Not realtime-adjusted; see transit_realtime for live vehicles.",
        }

    def transit_route_detail(self, route_query: Any, *, date_value: Any = None, refresh: bool = False) -> dict[str, Any]:
        query = _clean(route_query)
        if not query:
            raise NiagaraError("route is required (route_id, short name or long name).", reason="invalid_route")
        feed = self._load_feed(refresh=bool(refresh))
        routes = feed.get("routes") or []
        route: dict[str, Any] | None = None
        candidates: list[dict[str, Any]] = []
        for candidate in routes:
            if str(candidate.get("route_id")) == query:
                route, candidates = candidate, [candidate]
                break
        if route is None:
            for candidate in routes:
                if _clean(candidate.get("route_short_name")) == query:
                    route, candidates = candidate, [candidate]
                    break
        if route is None:
            for candidate in routes:
                if (_clean(candidate.get("route_long_name")) or "").lower() == query.lower():
                    route, candidates = candidate, [candidate]
                    break
        if route is None:
            matched = [r for r in routes if _match_tokens(query, r.get("route_id"), r.get("route_short_name"), r.get("route_long_name"))]
            if not matched:
                raise NiagaraError(f"No route matching {query!r} in the static GTFS feed.", reason="route_not_found")
            matched.sort(key=lambda r: (str(r.get("route_short_name")), str(r.get("route_id"))))
            route, candidates = matched[0], matched
        route_id = str(route.get("route_id"))
        trips = feed.get("trips") or {}
        route_trip_ids = {tid for tid, t in trips.items() if str(t.get("route_id")) == route_id}
        by_trip: dict[str, list[dict[str, Any]]] = {tid: [] for tid in route_trip_ids}
        for row in self._iter_stop_times(feed):
            trip_id = _clean(row.get("trip_id"))
            if trip_id in by_trip:
                by_trip[trip_id].append(row)
        selected = self._selected_date(date_value)
        active_trips = [tid for tid in route_trip_ids if by_trip.get(tid) and self._service_active(feed, str((trips.get(tid) or {}).get("service_id")), selected)]
        pool = active_trips or [tid for tid in route_trip_ids if by_trip.get(tid)]
        chosen_trip_id: str | None = None
        chosen_rows: list[dict[str, Any]] = []
        if pool:
            chosen_trip_id = sorted(pool, key=lambda tid: (-len(by_trip[tid]), tid))[0]
            chosen_rows = by_trip[chosen_trip_id]
        stops_by_id = {str(s.get("stop_id")): s for s in feed.get("stops") or []}

        def seq_key(row: Mapping[str, Any]) -> tuple[int, str]:
            seq = _clean(row.get("stop_sequence"))
            try:
                return (int(seq), str(trip_id or ""))
            except (TypeError, ValueError):
                return (10**9, str(seq or ""))

        chosen_rows = sorted(chosen_rows, key=seq_key)
        stops_out: list[dict[str, Any]] = []
        for row in chosen_rows:
            sid = _clean(row.get("stop_id"))
            stop = stops_by_id.get(sid or "", {})
            stops_out.append(
                {
                    "stop_sequence": _clean(row.get("stop_sequence")),
                    "stop_id": sid,
                    "stop_name": stop.get("stop_name"),
                    "stop_code": stop.get("stop_code"),
                    "latitude": stop.get("latitude"),
                    "longitude": stop.get("longitude"),
                    "arrival_time": _clean(row.get("arrival_time")),
                    "departure_time": _clean(row.get("departure_time")),
                }
            )
        trip_info = trips.get(chosen_trip_id or "", {}) if chosen_trip_id else {}
        return {
            "ok": True,
            "source": GTFS_PRIMARY_URL,
            "feed": self._feed_summary(feed),
            "route": route,
            "matched_routes": candidates if len(candidates) > 1 else None,
            "date": selected.isoformat(),
            "trip_id": chosen_trip_id,
            "trip_headsign": trip_info.get("trip_headsign"),
            "direction_id": trip_info.get("direction_id"),
            "service_id": trip_info.get("service_id"),
            "trip_active_on_date": chosen_trip_id in active_trips if chosen_trip_id else False,
            "count": len(stops_out),
            "stops": stops_out,
            "note": "Stops are for one representative trip of this route (the longest trip active on the selected date, else the longest trip in the feed), in stop_sequence order.",
        }

    # -- GTFS-Realtime ---------------------------------------------------------

    def _rt_health(self, provider: str, url: str) -> dict[str, Any]:
        try:
            body = self._fetch_bytes(provider, url, allowed_hosts={RT_HOST}, accept="application/x-protobuf, */*;q=0.5")
        except NiagaraError as exc:
            return {"endpoint": url, "ok": False, "status": exc.status, "bytes": None, "entities": None, "error": str(exc), "reason": exc.reason}
        try:
            entities = gtfsrt.count_entities(body)
            version = gtfsrt.feed_header_version(body)
        except gtfsrt.ProtobufError as exc:
            return {"endpoint": url, "ok": False, "status": 200, "bytes": len(body), "entities": None, "gtfs_realtime_version": None, "error": f"protobuf decode failed: {exc}", "reason": "bad_upstream_response"}
        return {"endpoint": url, "ok": True, "status": 200, "bytes": len(body), "entities": entities, "gtfs_realtime_version": version, "error": None}

    def transit_realtime(self, lat: Any = None, lon: Any = None, *, radius_km: Any = None, route: Any = None, limit: Any = DEFAULT_REALTIME_LIMIT) -> dict[str, Any]:
        lim = _bounded_int(limit, DEFAULT_REALTIME_LIMIT, 1, MAX_REALTIME_LIMIT, "limit")
        near: tuple[float, float, float] | None = None
        if lat is not None or lon is not None:
            if lat is None or lon is None:
                raise NiagaraError("lat and lon must be provided together.", reason="invalid_coordinates")
            lat_f, lon_f = self._validate_lat_lon(lat, lon)
            if radius_km is None or radius_km == "":
                radius_f = 2.0
            elif isinstance(radius_km, bool):
                raise NiagaraError("radius_km must be a number.", reason="invalid_radius_km")
            else:
                try:
                    radius_f = float(radius_km)
                except (TypeError, ValueError) as exc:
                    raise NiagaraError("radius_km must be a number.", reason="invalid_radius_km") from exc
            if not math.isfinite(radius_f) or radius_f <= 0 or radius_f > 50:
                raise NiagaraError("radius_km must be between 0 and 50.", reason="invalid_radius_km")
            near = (lat_f, lon_f, radius_f)
        route_query = _clean(route)
        # Vehicle positions first: this is the feed we decode.
        try:
            body = self._fetch_bytes("Niagara Region Transit GTFS-Realtime vehiclepositions", RT_VEHICLEPOSITIONS_URL, allowed_hosts={RT_HOST}, accept="application/x-protobuf, */*;q=0.5")
        except NiagaraError as exc:
            health = {"endpoint": RT_VEHICLEPOSITIONS_URL, "ok": False, "status": exc.status, "bytes": None, "entities": None, "error": str(exc), "reason": exc.reason}
            return {
                "ok": True,
                "decoded": False,
                "source": RT_VEHICLEPOSITIONS_URL,
                "fetched_at": iso_utc(self._clock()),
                "vehiclepositions": health,
                "tripupdates": self._rt_health("Niagara Region Transit GTFS-Realtime tripupdates", RT_TRIPUPDATES_URL),
                "alerts": self._rt_health("Niagara Region Transit GTFS-Realtime alerts", RT_ALERTS_URL),
                "total": 0,
                "skipped": 0,
                "count": 0,
                "vehicles": [],
                "note": "Vehiclepositions endpoint could not be fetched; reporting health only, no positions invented.",
                "caveats": list(CAVEATS),
            }
        vehicles: list[dict[str, Any]] = []
        skipped = 0
        decoded = True
        decode_error: str | None = None
        version: str | None = None
        try:
            version = gtfsrt.feed_header_version(body)
            vehicles, skipped = gtfsrt.decode_vehicle_positions(body)
        except gtfsrt.ProtobufError as exc:
            decoded = False
            decode_error = str(exc)
            vehicles, skipped = [], 0
        now_ts = float(self._clock())
        enriched: list[dict[str, Any]] = []
        for vehicle in vehicles:
            item = dict(vehicle)
            ts = item.get("timestamp")
            item["timestamp_iso"] = iso_utc(ts) if isinstance(ts, (int, float)) else None
            item["age_seconds"] = int(now_ts - ts) if isinstance(ts, (int, float)) else None
            if near is not None:
                dist = haversine_km(near[0], near[1], float(item["latitude"]), float(item["longitude"]))
                if dist > near[2]:
                    continue
                item["distance_km"] = round(dist, 3)
            if route_query and not _match_tokens(route_query, item.get("route_id"), item.get("trip_id")):
                # route filter also matches exact route_id equality via token logic
                if str(item.get("route_id")) != route_query:
                    continue
            enriched.append(item)
        if near is not None:
            enriched.sort(key=lambda v: (v.get("distance_km") if v.get("distance_km") is not None else 1e18, str(v.get("vehicle_id"))))
        total_before_limit = len(enriched)
        page = enriched[:lim]
        alerts_health = self._rt_health("Niagara Region Transit GTFS-Realtime alerts", RT_ALERTS_URL)
        tu_health = self._rt_health("Niagara Region Transit GTFS-Realtime tripupdates", RT_TRIPUPDATES_URL)
        if decoded:
            note = "Vehicle positions decoded with the minimal protobuf wire parser (FeedEntity.vehicle -> VehiclePosition position/timestamp/vehicle, TripDescriptor route_id field 5). Trip-updates and alerts endpoints are health-only (bytes + entity counts). Entities without a plausible position are counted as skipped."
        else:
            note = f"Vehiclepositions protobuf could not be decoded reliably ({decode_error}); reporting endpoint health and byte counts only — no positions invented."
        return {
            "ok": True,
            "decoded": decoded,
            "source": RT_VEHICLEPOSITIONS_URL,
            "fetched_at": iso_utc(now_ts),
            "gtfs_realtime_version": version,
            "vehiclepositions": {"endpoint": RT_VEHICLEPOSITIONS_URL, "ok": decoded, "status": 200, "bytes": len(body), "entities": total_before_limit + skipped if decoded else None, "error": decode_error},
            "tripupdates": tu_health,
            "alerts": alerts_health,
            "route": route_query,
            "near": {"latitude": near[0], "longitude": near[1], "radius_km": near[2]} if near else None,
            "total": total_before_limit,
            "skipped": skipped,
            "count": len(page),
            "limit": lim,
            "vehicles": page,
            "note": note,
            "caveats": list(CAVEATS),
        }

    # -- waste -----------------------------------------------------------------

    @staticmethod
    def _normalize_municipality(text: str) -> str:
        cleaned = text.lower().strip()
        cleaned = re.sub(r"[^a-z0-9 ]+", " ", cleaned)
        cleaned = " ".join(cleaned.split())
        for prefix in ("town of ", "city of ", "township of ", "municipality of ", "the "):
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix) :]
                break
        return cleaned

    def waste_lookup(self, address: Any = None, municipality: Any = None) -> dict[str, Any]:
        address_text = _clean(address)
        muni_text = _clean(municipality)
        normalized_map = {self._normalize_municipality(name): name for name in WASTE_WEEKS}
        matched_name: str | None = None
        matched_via: str | None = None
        unknown_explicit: str | None = None
        if muni_text:
            key = self._normalize_municipality(muni_text)
            if key in normalized_map:
                matched_name, matched_via = normalized_map[key], "municipality_argument"
            else:
                unknown_explicit = muni_text
        if matched_name is None and address_text:
            lowered = " " + self._normalize_municipality(address_text) + " "
            for norm, display in normalized_map.items():
                if f" {norm} " in lowered or f" {norm}," in lowered:
                    matched_name, matched_via = display, "address_text"
                    break
        if unknown_explicit is not None:
            raise NiagaraError(
                f"Unknown municipality {unknown_explicit!r}. Known municipalities: {', '.join(sorted(WASTE_WEEKS))}.",
                reason="invalid_municipality",
            )
        result_muni = None
        if matched_name:
            week = WASTE_WEEKS[matched_name]
            result_muni = {
                "name": matched_name,
                "garbage_week": week,
                "garbage_cycle": f"Garbage is collected every other week on the {week} cycle in {matched_name} (exact weekday from the finder/app for your address).",
                "matched_via": matched_via,
            }
        rules = {
            "garbage": "Biweekly, alternating Week A / Week B by municipality (see week_a/week_b).",
            "organics_green_bin": "Weekly.",
            "recycling_and_leaf_yard": "See the 2027 Waste Collection Guide / finder for your address (schedules vary by stream and season).",
            "curb_by": "7:00 a.m. on collection day.",
        }
        if matched_name:
            note = (
                f"Guide-based lookup: {matched_name} is a {WASTE_WEEKS[matched_name]} municipality for garbage in the 2027 Waste Collection Guide. "
                "No per-address collection day is claimed — the Region's address finder is the JS ReCollect widget; confirm your exact day there or in the Region Waste App."
            )
        elif address_text:
            note = (
                "Guide-based lookup: no municipality was recognised in the address text, so no Week A/B assignment is claimed for your address. "
                "Use the collection-day finder (enter your address) or the app, or pass municipality= explicitly. The full Week A/B mapping from the 2027 guide is included."
            )
        else:
            note = (
                "Guide-based lookup: pass municipality= (or an address naming the municipality) for the Week A/B garbage cycle. "
                "Your exact collection day depends on your address — use the finder/app."
            )
        return {
            "ok": True,
            "mode": "guide_based",
            "source": WASTE_GUIDE_URL,
            "address": address_text,
            "municipality": result_muni,
            "week_a": list(WEEK_A),
            "week_b": list(WEEK_B),
            "rules": rules,
            "finder_url": WASTE_FINDER_URL,
            "guide_url": WASTE_GUIDE_URL,
            "app": {"name": "Region Waste App", "package": WASTE_APP_PACKAGE, "note": "Official ReCollect-powered Region of Niagara waste app (package ca.niagararegion.recollect.waste)."},
            "verification": "2027-01-02: find-your-collection-day page returned HTTP 200 with the ReCollect widget (assets.ca.recollect.net/api/widget.js, area NiagaraRegionON); it is JS-driven with no clean keyless address endpoint verified, hence guide-based results. Guide PDF and the task-supplied Week A/B mapping agree.",
            "note": note,
            "caveats": list(CAVEATS),
        }

    # -- CKAN open data --------------------------------------------------------

    def opendata_search(self, query: Any = None, *, org: Any = None, limit: Any = DEFAULT_OPENDATA_LIMIT, offset: Any = 0) -> dict[str, Any]:
        lim = _bounded_int(limit, DEFAULT_OPENDATA_LIMIT, 1, MAX_OPENDATA_LIMIT, "limit")
        off = _bounded_int(offset, 0, 0, 100000, "offset")
        org_text = _clean(org)
        if org_text and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", org_text):
            raise NiagaraError("org must be a CKAN organization slug (letters, digits, '-' or '_').", reason="invalid_org")
        params: dict[str, Any] = {"rows": lim, "start": off}
        query_text = _clean(query)
        if query_text:
            params["q"] = query_text
        if org_text:
            params["fq"] = f"organization:{org_text}"
        url = f"{CKAN_PACKAGE_SEARCH_URL}?{urllib.parse.urlencode(params)}"
        payload = self._fetch_json("Niagara Open Data CKAN", url, allowed_hosts={CKAN_HOST})
        if not isinstance(payload, dict):
            raise NiagaraError("Niagara Open Data CKAN: unexpected response (expected a JSON object).", reason="bad_upstream_response")
        if payload.get("success") is False:
            raise NiagaraError("Niagara Open Data CKAN: upstream reported failure.", reason="upstream_error")
        result = payload.get("result")
        if not isinstance(result, Mapping):
            raise NiagaraError("Niagara Open Data CKAN: unexpected response (missing result).", reason="bad_upstream_response")
        raw_results = result.get("results") if isinstance(result.get("results"), list) else []
        datasets: list[dict[str, Any]] = []
        for raw in raw_results:
            if not isinstance(raw, Mapping):
                continue
            org_obj = raw.get("organization") if isinstance(raw.get("organization"), Mapping) else {}
            resources_out: list[dict[str, Any]] = []
            for res in raw.get("resources") or []:
                if not isinstance(res, Mapping):
                    continue
                resources_out.append({"name": _clean(res.get("name")), "format": _clean(res.get("format")), "url": _clean(res.get("url"))})
            notes = _clean(raw.get("notes"))
            if notes and len(notes) > MAX_NOTES_LENGTH:
                notes = notes[: MAX_NOTES_LENGTH - 1].rstrip() + "…"
            datasets.append(
                {
                    "name": _clean(raw.get("name")),
                    "title": _clean(raw.get("title")),
                    "notes": notes,
                    "organization": _clean(org_obj.get("name") or raw.get("organization")),
                    "organization_title": _clean(org_obj.get("title")),
                    "num_resources": raw.get("num_resources"),
                    "license_title": _clean(raw.get("license_title")),
                    "metadata_created": _clean(raw.get("metadata_created")),
                    "metadata_modified": _clean(raw.get("metadata_modified")),
                    "resources": resources_out,
                }
            )
        return {
            "ok": True,
            "source": CKAN_PACKAGE_SEARCH_URL,
            "query": query_text,
            "org": org_text,
            "total": result.get("count"),
            "count": len(datasets),
            "offset": off,
            "limit": lim,
            "datasets": datasets,
            "source_url": url,
            "caveats": list(CAVEATS),
        }

    # -- region news -----------------------------------------------------------

    @staticmethod
    def _parse_news_posts(text: str) -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        pattern = re.compile(r'<a\b[^>]*\bhref="(/news-and-notices/posts/[^"\s]+)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
        for match in pattern.finditer(text):
            href, inner = match.group(1), match.group(2)
            title = html.unescape(re.sub(r"<[^>]*>", " ", inner))
            title = " ".join(title.split())
            if not title:
                continue
            url = urllib.parse.urljoin(NEWS_URL, href)
            if url in seen:
                continue
            seen.add(url)
            posts.append({"title": title[:300], "url": url})
        return posts

    def region_news(self, limit: Any = DEFAULT_NEWS_LIMIT) -> dict[str, Any]:
        lim = _bounded_int(limit, DEFAULT_NEWS_LIMIT, 1, MAX_NEWS_LIMIT, "limit")
        body = self._fetch_bytes("Niagara Region news", NEWS_URL, allowed_hosts={REGION_HOST}, accept="text/html, */*;q=0.5")
        text = body.decode("utf-8", "replace")
        posts = self._parse_news_posts(text)
        return {
            "ok": True,
            "source": NEWS_URL,
            "fetched_at": iso_utc(self._clock()),
            "bytes": len(body),
            "total_on_page": len(posts),
            "count": len(posts[:lim]),
            "limit": lim,
            "posts": posts[:lim],
            "note": "Latest posts parsed from the Region news-and-notices listing page. No RSS feed was present on that page on 2027-01-02; article bodies are not fetched." if posts else "No news posts were parsed from the listing page; the page may have changed its markup.",
            "caveats": list(CAVEATS),
        }

    # -- status ----------------------------------------------------------------

    def status(self, *, probe: bool = True) -> dict[str, Any]:
        cache = self._cache_info()
        sources = [
            {"name": "Niagara Region Transit static GTFS", "url": GTFS_PRIMARY_URL, "mirror_url": GTFS_MIRROR_URL, "verified_at": VERIFIED_AT, "verification": "2027-01-02: primary feed HTTP 200, application/zip, 8464175 bytes, Last-Modified 2026-12-22; parsed 99 routes / 1892 stops / 21035 trips. Historic mirror maps.niagararegion.ca/googletransit/NiagaraRegionTransit.zip reset the TLS connection on 2027-01-02 and is only tried if the primary fails."},
            {"name": "GTFS-Realtime vehiclepositions", "url": RT_VEHICLEPOSITIONS_URL, "verified_at": VERIFIED_AT, "verification": "2027-01-02: HTTP 200 application/x-protobuf, 5060 bytes; minimal wire parser decoded 93 entities (lat/lon near 43.1/-79.2, vehicle ids, TripDescriptor route_id field 5, timestamps)."},
            {"name": "GTFS-Realtime tripupdates", "url": RT_TRIPUPDATES_URL, "verified_at": VERIFIED_AT, "verification": "2027-01-02: HTTP 200, 32992 bytes, health-only here (bytes + entity count); not decoded for delays."},
            {"name": "GTFS-Realtime alerts", "url": RT_ALERTS_URL, "verified_at": VERIFIED_AT, "verification": "2027-01-02: HTTP 200, 15 bytes (FeedHeader version 2.0 only, 0 entities); health-only here."},
            {"name": "Niagara Open Data CKAN", "url": CKAN_PACKAGE_SEARCH_URL, "verified_at": VERIFIED_AT, "verification": "2027-01-02: package_search HTTP 200 JSON; organization:niagara-region filter returned count 99."},
            {"name": "Region waste collection finder + 2027 guide", "url": WASTE_FINDER_URL, "verified_at": VERIFIED_AT, "verification": "2027-01-02: finder page HTTP 200 with ReCollect widget (assets.ca.recollect.net/api/widget.js, area NiagaraRegionON); no clean keyless address endpoint verified, so waste_lookup is guide-based. Guide PDF HTTP 200 (2734420 bytes)."},
            {"name": "Region news listing", "url": NEWS_URL, "verified_at": VERIFIED_AT, "verification": "2027-01-02: HTTP 200; post links (class gs-feed-list-title, /news-and-notices/posts/...) parsed from the listing. No RSS alternate found on the page."},
        ]
        result: dict[str, Any] = {
            "ok": True,
            "plugin": "niagara-region-desk",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "toolset": "niagara-region",
            "timezone": TIMEZONE,
            "verified": True,
            "verified_at": VERIFIED_AT,
            "settings": self.settings(),
            "settings_errors": [],
            "cache": cache,
            "sources": sources,
            "allowed_hosts": sorted(ALLOWED_HOSTS),
            "waste": {"week_a": list(WEEK_A), "week_b": list(WEEK_B), "finder_url": WASTE_FINDER_URL, "guide_url": WASTE_GUIDE_URL, "app_package": WASTE_APP_PACKAGE},
            "caveats": list(CAVEATS),
            "probes": [],
        }
        if not probe:
            result["note"] = "probe=False: no network calls made; feed reachability reflects the 2027-01-02 verification above and the cache state."
            return result
        probes: list[dict[str, Any]] = []
        # Static GTFS via cache/download.
        try:
            feed = self._load_feed()
            probes.append({"name": "static_gtfs", "ok": True, "source_url": feed.get("source_url"), "zip_bytes": feed.get("zip_bytes"), "counts": feed.get("counts"), "cached": bool(feed.get("cached")), "fetched_at": feed.get("fetched_at")})
        except NiagaraError as exc:
            probes.append({"name": "static_gtfs", "ok": False, "error": str(exc), "reason": exc.reason})
        # Realtime health (VP decode count without depending on it for status).
        vp = self._rt_health("Niagara Region Transit GTFS-Realtime vehiclepositions", RT_VEHICLEPOSITIONS_URL)
        probes.append({"name": "vehiclepositions", **vp})
        probes.append({"name": "tripupdates", **self._rt_health("Niagara Region Transit GTFS-Realtime tripupdates", RT_TRIPUPDATES_URL)})
        probes.append({"name": "alerts", **self._rt_health("Niagara Region Transit GTFS-Realtime alerts", RT_ALERTS_URL)})
        # CKAN.
        try:
            ckan = self._fetch_json("Niagara Open Data CKAN", f"{CKAN_PACKAGE_SEARCH_URL}?{urllib.parse.urlencode({'rows': 1, 'fq': 'organization:niagara-region'})}", allowed_hosts={CKAN_HOST})
            count = ((ckan.get("result") or {}).get("count") if isinstance(ckan, Mapping) else None)
            probes.append({"name": "opendata_ckan", "ok": True, "organization_dataset_count": count})
        except NiagaraError as exc:
            probes.append({"name": "opendata_ckan", "ok": False, "error": str(exc), "reason": exc.reason})
        # News.
        try:
            body = self._fetch_bytes("Niagara Region news", NEWS_URL, allowed_hosts={REGION_HOST}, accept="text/html, */*;q=0.5")
            posts = self._parse_news_posts(body.decode("utf-8", "replace"))
            probes.append({"name": "region_news", "ok": True, "bytes": len(body), "posts_on_page": len(posts)})
        except NiagaraError as exc:
            probes.append({"name": "region_news", "ok": False, "error": str(exc), "reason": exc.reason})
        # Waste finder page (widget presence only; no address lookup attempted).
        try:
            body = self._fetch_bytes("Niagara Region waste finder", WASTE_FINDER_URL, allowed_hosts={REGION_HOST}, accept="text/html, */*;q=0.5")
            lowered = body.decode("utf-8", "replace").lower()
            probes.append({"name": "waste_finder", "ok": True, "bytes": len(body), "recollect_widget_present": "recollect" in lowered, "mode": "guide_based"})
        except NiagaraError as exc:
            probes.append({"name": "waste_finder", "ok": False, "error": str(exc), "reason": exc.reason})
        result["probes"] = probes
        result["cache"] = self._cache_info()
        result["note"] = "Live probes attempted per source; failures are reported per-probe (ok=false) rather than failing the whole status call."
        return result
