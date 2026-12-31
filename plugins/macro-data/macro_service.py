"""MacroService: profile plumbing, caching, Treasury/FRED fetching and dashboard assembly.

Every network request goes through ``services.http.request`` (the SDK host applies the
profile's network policy and public-address checks). The FRED API key is read from
``services.secrets.get('EVA_FINANCE_FRED_API_KEY')`` with a process-environment fallback,
is only ever placed in the FRED query string, and is scrubbed from every error message.
Cache entries live in one SQLite file under ``services.data_dir`` and are path-checked
through ``services.policy``.
"""

from __future__ import annotations

import hashlib
import json as _json
import logging
import math
import os
import re
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from hermes_sdk import HttpError

from . import analysis, fred, treasury
from .cache import SqliteCache

logger = logging.getLogger(__name__)

USER_AGENT = "EvaMacroData/0.1 (macro-data Eva plugin; +https://github.com/AkitaLabsInc/eva-market)"
DEFAULT_CACHE_TTL = 900
MAX_CACHE_TTL = 86400
DEFAULT_SERIES_LIMIT = 120
MAX_SERIES_LIMIT = 5000
MAX_SEARCH_LIMIT = 50
MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_SAHM_THRESHOLD = 0.5
MIN_DATE = date(1990, 1, 1)

_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_DASHBOARD_SERIES: tuple[tuple[str, int], ...] = (
    ("UNRATE", 36),
    ("ICSA", 24),
    ("CPIAUCSL", 24),
    ("PCEPILFE", 24),
    ("PAYEMS", 14),
    ("DFF", 5),
)


class MacroError(RuntimeError):
    """A macro data request that did not produce usable data."""

    def __init__(self, message: str, *, reason: str = "unavailable") -> None:
        super().__init__(message)
        self.reason = reason


def _parse_iso_date(value: Any, *, field: str) -> date:
    text = str(value or "").strip()
    if not _ISO_DATE_RE.fullmatch(text):
        raise ValueError(f"{field} must be an ISO date YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field} is not a valid calendar date: {text}") from exc


def _parse_optional_date(value: Any, *, field: str) -> date | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return _parse_iso_date(text, field=field)


def _prev_month(month: str) -> str:
    year, mon = int(month[:4]), int(month[4:6])
    if mon == 1:
        return f"{year - 1:04d}12"
    return f"{year:04d}{mon - 1:02d}"


class MacroService:
    def __init__(
        self,
        services: Any = None,
        *,
        http: Any = None,
        clock=None,
        cache: SqliteCache | None = None,
    ) -> None:
        self.services = services
        self._clock = clock or time.time
        self.http = http if http is not None else getattr(services, "http", None)
        directory: Path | None = None
        if services is not None:
            try:
                value = services.data_dir
                directory = Path(value) if value is not None else None
            except Exception:
                directory = None
        if cache is not None:
            self.cache: SqliteCache | None = cache
        elif directory is not None:
            self.cache = SqliteCache(directory, services, clock=self._clock)
        else:
            self.cache = None

    # ── profile plumbing ─────────────────────────────────────────────────────

    def _setting(self, key: str, default: Any) -> Any:
        services = self.services
        if services is None:
            return default
        try:
            value = services.settings.get(key)
        except Exception:
            return default
        return default if value is None else value

    @property
    def cache_ttl(self) -> float:
        raw = self._setting("cache_ttl_seconds", DEFAULT_CACHE_TTL)
        if isinstance(raw, bool):
            value = DEFAULT_CACHE_TTL
        else:
            try:
                value = int(float(raw))
            except (TypeError, ValueError):
                value = DEFAULT_CACHE_TTL
        return float(max(0, min(MAX_CACHE_TTL, value)))

    @property
    def sahm_threshold(self) -> float:
        raw = self._setting("sahm_threshold", DEFAULT_SAHM_THRESHOLD)
        if isinstance(raw, bool):
            return DEFAULT_SAHM_THRESHOLD
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = DEFAULT_SAHM_THRESHOLD
        if not math.isfinite(value):
            value = DEFAULT_SAHM_THRESHOLD
        return max(0.0, min(10.0, value))

    def _secret(self, name: str) -> str:
        value = ""
        services = self.services
        if services is not None:
            try:
                value = str(services.secrets.get(name) or "").strip()
            except Exception:
                value = ""
        if not value:
            try:
                value = str(os.environ.get(name) or "").strip()
            except Exception:
                value = ""
        return value

    @property
    def fred_key_configured(self) -> bool:
        return bool(self._secret(fred.FRED_KEY_ENV))

    def _redact(self, text: str) -> str:
        out = fred.scrub_secret(text, self._secret(fred.FRED_KEY_ENV))
        redaction = getattr(self.services, "redaction", None) if self.services is not None else None
        if redaction is not None:
            try:
                out = redaction.redact(out)
            except Exception:
                pass
        return out

    def _now(self) -> datetime:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC)

    def _now_iso(self) -> str:
        return self._now().strftime("%Y-%m-%dT%H:%M:%SZ")

    def _today(self) -> date:
        return self._now().date()

    # ── HTTP (only services.http) ────────────────────────────────────────────

    def _http_get(
        self, provider: str, url: str, *, accept: str
    ) -> tuple[int, dict[str, str], bytes]:
        http = self.http
        if http is None:
            raise MacroError(
                "network access is unavailable: this host did not provide services.http"
            )
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        try:
            response = http.request("GET", url, headers=headers, timeout=20.0)
        except HttpError as exc:
            reason = getattr(exc, "reason", "failed")
            raise MacroError(
                f"{provider}: {self._redact(str(exc) or 'request failed')}",
                reason="blocked" if reason == "refused" else "unavailable",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - host transport boundary
            raise MacroError(
                f"{provider}: request failed ({type(exc).__name__})", reason="unavailable"
            ) from exc
        status = int(getattr(response, "status", 0) or 0)
        raw_headers = dict(getattr(response, "headers", {}) or {})
        headers_out = {str(key).lower(): str(value) for key, value in raw_headers.items()}
        body = bytes(getattr(response, "body", b"") or b"")
        if len(body) > MAX_BODY_BYTES:
            raise MacroError(
                f"{provider}: response exceeds the {MAX_BODY_BYTES // (1024 * 1024)} MiB limit",
                reason="unavailable",
            )
        return status, headers_out, body

    def _http_text(self, provider: str, url: str, *, accept: str) -> str:
        status, _headers, body = self._http_get(provider, url, accept=accept)
        text = body.decode("utf-8", "replace")
        if 200 <= status < 300:
            return text
        if 300 <= status < 400:
            raise MacroError(
                f"{provider}: unexpected redirect (HTTP {status}); the endpoint may have moved",
                reason="unavailable",
            )
        detail = self._redact(" ".join(text.split())[:180])
        suffix = f": {detail}" if detail else ""
        raise MacroError(
            f"{provider}: HTTP {status}{suffix}",
            reason="not_found" if status == 404 else "unavailable",
        )

    def _fred_get_json(self, url: str, api_key: str) -> dict[str, Any]:
        status, _headers, body = self._http_get("FRED", url, accept="application/json")
        text = body.decode("utf-8", "replace")
        if 200 <= status < 300:
            try:
                payload = _json.loads(text)
            except (ValueError, TypeError) as exc:
                raise MacroError(
                    "FRED returned a response that was not valid JSON", reason="parse"
                ) from exc
            if not isinstance(payload, dict):
                raise MacroError("FRED returned an unexpected response shape", reason="parse")
            return payload
        reason, message = fred.describe_error(status, text, api_key)
        raise MacroError(self._redact(message), reason=reason)

    # ── cache helpers ────────────────────────────────────────────────────────

    def _cached(self, key: str) -> Any | None:
        cache = self.cache
        ttl = self.cache_ttl
        if cache is None or ttl <= 0:
            return None
        hit = cache.get(key, ttl)
        if hit is None:
            return None
        value, fresh = hit
        return value if fresh else None

    def _store(self, key: str, value: Any) -> None:
        cache = self.cache
        ttl = self.cache_ttl
        if cache is not None and ttl > 0:
            cache.set(key, value, ttl)

    # ── Treasury yield curve ─────────────────────────────────────────────────

    def _treasury_month_rows(self, month: str) -> list[dict[str, Any]]:
        cache_key = f"treasury:xml:{month}"
        cached = self._cached(cache_key)
        if isinstance(cached, list):
            return cached
        url = treasury.TREASURY_XML_URL.format(month=month)
        text = self._http_text(
            "US Treasury", url, accept="application/xml, text/xml;q=0.9, */*;q=0.5"
        )
        try:
            rows = treasury.parse_treasury_xml(text)
        except Exception as exc:  # noqa: BLE001 - parser boundary
            raise MacroError(
                "US Treasury: the yield-curve feed could not be parsed (invalid XML)",
                reason="parse",
            ) from exc
        if rows:
            self._store(cache_key, rows)
        return rows

    def _treasury_year_rows(self, year: int) -> list[dict[str, Any]]:
        cache_key = f"treasury:csv:{year}"
        cached = self._cached(cache_key)
        if isinstance(cached, list):
            return cached
        url = treasury.TREASURY_CSV_URL.format(year=year)
        text = self._http_text(
            "US Treasury", url, accept="text/csv, text/plain;q=0.9, */*;q=0.5"
        )
        try:
            rows = treasury.parse_treasury_csv(text)
        except Exception as exc:  # noqa: BLE001 - parser boundary
            raise MacroError(
                "US Treasury: the yearly CSV download could not be parsed", reason="parse"
            ) from exc
        if rows:
            self._store(cache_key, rows)
        return rows

    def _latest_treasury_row(self, today: date) -> dict[str, Any] | None:
        month = today.strftime("%Y%m")
        errors: list[str] = []
        for candidate in (month, _prev_month(month)):
            try:
                rows = self._treasury_month_rows(candidate)
            except MacroError as exc:
                errors.append(str(exc))
                continue
            eligible = [row for row in rows if str(row.get("date", "")) <= today.isoformat()]
            if eligible:
                return eligible[-1]
        try:
            rows = self._treasury_year_rows(today.year)
        except MacroError as exc:
            errors.append(str(exc))
        else:
            eligible = [row for row in rows if str(row.get("date", "")) <= today.isoformat()]
            if eligible:
                return eligible[-1]
        if errors:
            raise MacroError("US Treasury: " + "; ".join(errors[:2]), reason="unavailable")
        return None

    def _treasury_row_for_date(self, requested: date) -> dict[str, Any] | None:
        month = requested.strftime("%Y%m")
        errors: list[str] = []
        for candidate in (month, _prev_month(month)):
            try:
                rows = self._treasury_month_rows(candidate)
            except MacroError as exc:
                errors.append(str(exc))
                continue
            eligible = [row for row in rows if str(row.get("date", "")) <= requested.isoformat()]
            if eligible:
                return eligible[-1]
        if errors:
            try:
                rows = self._treasury_year_rows(requested.year)
            except MacroError as exc:
                errors.append(str(exc))
            else:
                eligible = [
                    row for row in rows if str(row.get("date", "")) <= requested.isoformat()
                ]
                if eligible:
                    return eligible[-1]
            raise MacroError("US Treasury: " + "; ".join(errors[:2]), reason="unavailable")
        return None

    def yield_curve(self, date_text: str | None = None) -> dict[str, Any]:
        """Latest Treasury par yield curve, or the curve published on/before ``date_text``."""
        today = self._today()
        raw = "" if date_text is None else str(date_text).strip()
        requested: date | None = None
        if raw and raw.lower() not in {"latest", "today", "now"}:
            requested = _parse_iso_date(raw, field="date")
            if requested > today:
                raise ValueError(f"date must not be in the future (today is {today.isoformat()})")
            if requested < MIN_DATE:
                raise ValueError(f"date must be on or after {MIN_DATE.isoformat()}")
        fetched_at = self._now_iso()
        if requested is None:
            row = self._latest_treasury_row(today)
            if row is None:
                raise MacroError(
                    "US Treasury: no yield-curve rates were published for the current or "
                    "previous month",
                    reason="no_data",
                )
            return treasury.build_curve(row, fetched_at=fetched_at)
        row = self._treasury_row_for_date(requested)
        if row is None:
            raise MacroError(
                f"US Treasury: no yield curve is published on or before {requested.isoformat()}",
                reason="no_data",
            )
        return treasury.build_curve(
            row, requested_date=requested.isoformat(), fetched_at=fetched_at
        )

    # ── FRED ─────────────────────────────────────────────────────────────────

    def _missing_key_message(self) -> str:
        return (
            "FRED API key is not configured. Set EVA_FINANCE_FRED_API_KEY in the profile .env "
            f"(free key: {fred.FRED_KEY_URL}) to fetch FRED macro series. "
            "The US Treasury yield curve (macro_yield_curve) needs no key."
        )

    def _require_fred_key(self) -> str:
        key = self._secret(fred.FRED_KEY_ENV)
        if not key:
            raise MacroError(self._missing_key_message(), reason="missing_api_key")
        return key

    def series(
        self,
        series: str,
        *,
        start: str | None = None,
        end: str | None = None,
        frequency: str | None = None,
        aggregation: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Fetch FRED observations for a series ID or friendly name."""
        series_id, meta = fred.resolve_series(series)
        start_date = _parse_optional_date(start, field="start")
        end_date = _parse_optional_date(end, field="end")
        if start_date is not None and end_date is not None and start_date > end_date:
            raise ValueError("start must be on or before end")
        freq = fred.normalize_frequency(frequency)
        agg = fred.normalize_aggregation(aggregation)
        if agg is not None and freq is None:
            raise ValueError("aggregation requires frequency (e.g. frequency='q', aggregation='eop')")
        if freq is not None and agg is None:
            agg = fred.default_aggregation(meta)
        if limit is None:
            limit_value = DEFAULT_SERIES_LIMIT
        else:
            if isinstance(limit, bool):
                raise ValueError("limit must be an integer")
            try:
                limit_value = int(limit)
            except (TypeError, ValueError) as exc:
                raise ValueError("limit must be an integer") from exc
        if limit_value < 1 or limit_value > MAX_SERIES_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_SERIES_LIMIT}")

        api_key = self._require_fred_key()
        sort_desc = start_date is None
        cache_key = "fred:obs:" + hashlib.sha256(
            _json.dumps(
                {
                    "series_id": series_id,
                    "start": start_date.isoformat() if start_date else None,
                    "end": end_date.isoformat() if end_date else None,
                    "frequency": freq,
                    "aggregation": agg if freq else None,
                    "limit": limit_value,
                    "sort": "desc" if sort_desc else "asc",
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        cached = self._cached(cache_key)
        if isinstance(cached, dict) and isinstance(cached.get("observations"), list):
            observations = cached["observations"]
            missing = cached.get("missing_values")
        else:
            url = fred.observations_url(
                series_id,
                api_key,
                start=start_date.isoformat() if start_date else None,
                end=end_date.isoformat() if end_date else None,
                frequency=freq,
                aggregation=agg if freq else None,
                limit=limit_value,
                sort_order="desc" if sort_desc else "asc",
            )
            payload = self._fred_get_json(url, api_key)
            try:
                parsed = fred.parse_observations(payload)
            except fred.FredParseError as exc:
                raise MacroError(f"FRED: {exc}", reason="parse") from exc
            observations = list(parsed["observations"])
            observations.sort(key=lambda item: str(item.get("date", "")))
            missing = parsed["missing_values"]
            self._store(
                cache_key,
                {"observations": observations, "missing_values": missing},
            )
        first_date = observations[0]["date"] if observations else None
        last_date = observations[-1]["date"] if observations else None
        notes = [
            "Values are as published by FRED; missing observations are returned as null.",
            "Observations are sorted ascending by date.",
        ]
        if sort_desc:
            notes.append(
                f"No start date given: the most recent {limit_value} observations were requested."
            )
        return {
            "status": "ok",
            "series_id": series_id,
            "name": meta.get("name") if meta else None,
            "friendly_name": meta.get("friendly") if meta else None,
            "units": meta.get("units") if meta else None,
            "frequency": freq,
            "aggregation": agg if freq else None,
            "observations": observations,
            "count": len(observations),
            "missing_values": int(missing or 0),
            "observation_range": {"start": first_date, "end": last_date},
            "requested_range": {
                "start": start_date.isoformat() if start_date else None,
                "end": end_date.isoformat() if end_date else None,
            },
            "source": fred.FRED_SOURCE,
            "source_name": fred.FRED_SOURCE_NAME,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    def search(self, query: str, limit: int = 10) -> dict[str, Any]:
        """Search FRED series by text."""
        text = " ".join(str(query or "").split())
        if not text:
            raise ValueError("query must not be empty")
        if len(text) > 200:
            raise ValueError("query must be at most 200 characters")
        if isinstance(limit, bool):
            raise ValueError("limit must be an integer")
        try:
            limit_value = int(limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("limit must be an integer") from exc
        if limit_value < 1 or limit_value > MAX_SEARCH_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_SEARCH_LIMIT}")
        api_key = self._require_fred_key()
        cache_key = "fred:search:" + hashlib.sha256(
            f"{text.lower()}|{limit_value}".encode("utf-8")
        ).hexdigest()
        cached = self._cached(cache_key)
        if isinstance(cached, dict) and isinstance(cached.get("results"), list):
            results = cached["results"]
            total = int(cached.get("count") or len(results))
        else:
            url = fred.search_url(text, api_key, limit=limit_value)
            payload = self._fred_get_json(url, api_key)
            try:
                results, total = fred.parse_search(payload)
            except fred.FredParseError as exc:
                raise MacroError(f"FRED: {exc}", reason="parse") from exc
            self._store(cache_key, {"results": results, "count": total})
        return {
            "status": "ok",
            "query": text,
            "count": total,
            "returned": len(results),
            "results": results,
            "source": fred.FRED_SOURCE,
            "source_name": fred.FRED_SOURCE_NAME,
            "fetched_at": self._now_iso(),
            "notes": [
                "count is FRED's total number of matches; results are the top matches for this query."
            ],
        }

    # ── recession-watch dashboard ────────────────────────────────────────────

    def dashboard(self) -> dict[str, Any]:
        """Build the recession-watch snapshot; partial data is reported as unavailable sections."""
        generated = self._now_iso()
        errors: list[str] = []
        try:
            curve = self.yield_curve(None)
        except (ValueError, MacroError) as exc:
            curve = {"status": "unavailable", "error": self._redact(str(exc))}
            errors.append(str(exc))
        key_configured = self.fred_key_configured
        series_map: dict[str, dict[str, Any]] = {}
        if key_configured:
            for series_id, count in _DASHBOARD_SERIES:
                try:
                    result = self.series(series_id, limit=count)
                except (ValueError, MacroError) as exc:
                    series_map[series_id] = {
                        "status": "unavailable",
                        "reason": getattr(exc, "reason", "unavailable"),
                        "error": self._redact(str(exc)),
                    }
                    errors.append(str(exc))
                else:
                    series_map[series_id] = {
                        "status": "ok",
                        "observations": result.get("observations") or [],
                        "name": result.get("name"),
                        "units": result.get("units"),
                    }
        else:
            message = self._missing_key_message()
            for series_id, _count in _DASHBOARD_SERIES:
                series_map[series_id] = {
                    "status": "unavailable",
                    "reason": "missing_api_key",
                    "error": message,
                }
        if curve.get("status") != "ok" and not any(
            entry.get("status") == "ok" for entry in series_map.values()
        ):
            detail = "; ".join(errors[:2]) if errors else "no data source returned usable data"
            raise MacroError(f"Macro dashboard unavailable: {detail}", reason="unavailable")
        return analysis.build_dashboard(
            curve=curve,
            series_map=series_map,
            now_iso=generated,
            threshold=self.sahm_threshold,
            key_configured=key_configured,
        )
