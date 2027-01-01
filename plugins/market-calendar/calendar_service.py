"""MarketCalendarService: profile plumbing, caching, source fetch and agenda assembly.

Every network request goes through ``services.http.request`` (the SDK host applies the
profile's network policy and public-address checks). Sources:

- Federal Reserve Board FOMC calendar page (keyless, HTML)
- FRED ``fred/releases/dates`` (optional free key ``EVA_FINANCE_FRED_API_KEY``)
- Nasdaq earnings and dividends calendar APIs (keyless, per-date JSON; the dividend
  calendar carries no yield field, so yields come from Nasdaq's per-symbol dividend page
  for a capped number of symbols)

Cache entries and reminder metadata live in one SQLite file under ``services.data_dir``
and are path-checked through ``services.policy``. Stdlib only.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hermes_sdk import HttpError

from . import fomc, fred, nasdaq
from .storage import Storage

logger = logging.getLogger(__name__)

PLUGIN_USER_AGENT = (
    "EvaMarketCalendar/0.1 (market-calendar Eva plugin; "
    "+https://github.com/AkitaLabsInc/eva-market)"
)
FOMC_URL = fomc.FOMC_PAGE_URL

DEFAULT_CACHE_TTL = 900
DEFAULT_FOMC_CACHE_TTL = 21600
DEFAULT_FRED_CACHE_TTL = 3600
MAX_CACHE_TTL = 86400
DEFAULT_LOOKAHEAD_DAYS = 14
MAX_LOOKAHEAD_DAYS = 31
DEFAULT_FOMC_LOOKAHEAD = 365
DEFAULT_FOMC_LOOKBACK = 365
MAX_FOMC_WINDOW_DAYS = 1825
MAX_RELEASES_SPAN_DAYS = 365  # inclusive range allows 366 days
DEFAULT_RELEASE_LIMIT = 200
MAX_RELEASE_LIMIT = 1000
DEFAULT_EARNINGS_LIMIT = 500
MAX_EARNINGS_LIMIT = 5000
DEFAULT_DIVIDENDS_LIMIT = 500
MAX_DIVIDENDS_LIMIT = 5000
MAX_RANGE_SPAN_DAYS = 30  # inclusive range allows 31 days
DEFAULT_YIELD_LOOKUP_LIMIT = 10
MAX_YIELD_LOOKUP_LIMIT = 50
DEFAULT_REMINDER_MINUTES_BEFORE = 30
MAX_REMINDER_MINUTES_BEFORE = 720
DEFAULT_REMINDER_TIME = "08:30"
DEFAULT_REMINDER_TZ = "America/New_York"
MAX_BODY_BYTES = 8 * 1024 * 1024

_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_HHMM_RE = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")

AGENDA_CATEGORIES = ("fomc", "releases", "earnings", "dividends")


class CalendarError(RuntimeError):
    """A calendar request that did not produce usable data."""

    def __init__(self, message: str, *, reason: str = "unavailable") -> None:
        super().__init__(message)
        self.reason = reason


def parse_iso_date(value: Any, *, field: str) -> date:
    text = str(value or "").strip()
    if not _ISO_DATE_RE.fullmatch(text):
        raise ValueError(f"{field} must be an ISO date YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field} is not a valid calendar date: {text}") from exc


def _parse_hhmm(value: Any, *, field: str = "time") -> dt_time:
    text = str(value or "").strip()
    match = _HHMM_RE.fullmatch(text)
    if not match:
        raise ValueError(f"{field} must be a 24-hour time HH:MM (e.g. 08:30 or 14:00)")
    return dt_time(int(match.group(1)), int(match.group(2)))


def _clamp(value: Any, default: float, low: float, high: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(low, min(high, number))


class MarketCalendarService:
    def __init__(
        self,
        services: Any = None,
        *,
        http: Any = None,
        clock=None,
        storage: Storage | None = None,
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
        if storage is not None:
            self.storage: Storage | None = storage
        elif directory is not None:
            self.storage = Storage(directory, services, clock=self._clock)
        else:
            self.storage = None

    # ── profile plumbing ─────────────────────────────────────────────────────

    def _setting(self, key: str, default: Any) -> Any:
        if self.services is None:
            return default
        try:
            value = self.services.settings.get(key)
        except Exception:
            return default
        return default if value is None else value

    @property
    def cache_ttl(self) -> float:
        return _clamp(
            self._setting("cache_ttl_seconds", DEFAULT_CACHE_TTL),
            DEFAULT_CACHE_TTL,
            0,
            MAX_CACHE_TTL,
        )

    @property
    def fomc_cache_ttl(self) -> float:
        return _clamp(
            self._setting("fomc_cache_ttl_seconds", DEFAULT_FOMC_CACHE_TTL),
            DEFAULT_FOMC_CACHE_TTL,
            0,
            MAX_CACHE_TTL,
        )

    @property
    def fred_cache_ttl(self) -> float:
        return _clamp(
            self._setting("fred_cache_ttl_seconds", DEFAULT_FRED_CACHE_TTL),
            DEFAULT_FRED_CACHE_TTL,
            0,
            MAX_CACHE_TTL,
        )

    @property
    def default_lookahead_days(self) -> int:
        return int(
            _clamp(
                self._setting("default_lookahead_days", DEFAULT_LOOKAHEAD_DAYS),
                DEFAULT_LOOKAHEAD_DAYS,
                1,
                MAX_LOOKAHEAD_DAYS,
            )
        )

    @property
    def yield_lookup_limit(self) -> int:
        return int(
            _clamp(
                self._setting("yield_lookup_limit", DEFAULT_YIELD_LOOKUP_LIMIT),
                DEFAULT_YIELD_LOOKUP_LIMIT,
                0,
                MAX_YIELD_LOOKUP_LIMIT,
            )
        )

    @property
    def default_reminder_minutes_before(self) -> int:
        return int(
            _clamp(
                self._setting(
                    "default_reminder_minutes_before", DEFAULT_REMINDER_MINUTES_BEFORE
                ),
                DEFAULT_REMINDER_MINUTES_BEFORE,
                0,
                MAX_REMINDER_MINUTES_BEFORE,
            )
        )

    @property
    def default_reminder_time(self) -> str:
        raw = str(self._setting("default_reminder_time", DEFAULT_REMINDER_TIME)).strip()
        try:
            parsed = _parse_hhmm(raw, field="default_reminder_time")
        except ValueError:
            return DEFAULT_REMINDER_TIME
        return f"{parsed.hour:02d}:{parsed.minute:02d}"

    @property
    def reminder_timezone(self) -> str:
        raw = str(self._setting("reminder_timezone", DEFAULT_REMINDER_TZ) or "").strip()
        if not raw:
            return DEFAULT_REMINDER_TZ
        try:
            ZoneInfo(raw)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("market-calendar: unknown reminder_timezone %r; using default", raw)
            return DEFAULT_REMINDER_TZ
        return raw

    @property
    def reminder_deliver(self) -> str | None:
        raw = str(self._setting("reminder_deliver", "") or "").strip()
        return raw or None

    def _secret(self, name: str) -> str:
        value = ""
        if self.services is not None:
            try:
                value = str(self.services.secrets.get(name) or "").strip()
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
        return datetime.fromtimestamp(float(self._clock()), tz=timezone.utc)

    def _now_iso(self) -> str:
        return self._now().strftime("%Y-%m-%dT%H:%M:%SZ")

    def _today(self) -> date:
        return self._now().date()

    # ── HTTP helpers (only services.http) ───────────────────────────────────

    def _request(
        self, provider: str, url: str, *, headers: dict[str, str] | None = None, timeout: float = 20.0
    ):
        http = self.http
        if http is None:
            raise CalendarError(
                "network access is unavailable: this host did not provide services.http",
                reason="unavailable",
            )
        try:
            response = http.request("GET", url, headers=headers or {}, timeout=timeout)
        except HttpError as exc:
            reason = "blocked" if getattr(exc, "reason", "failed") == "refused" else "unavailable"
            raise CalendarError(
                self._redact(f"{provider} request failed: {exc}"), reason=reason
            ) from exc
        body = getattr(response, "body", b"") or b""
        if len(body) > MAX_BODY_BYTES:
            raise CalendarError(
                f"{provider} response is too large ({len(body)} bytes; limit {MAX_BODY_BYTES})",
                reason="too_large",
            )
        return response

    @staticmethod
    def _ensure_ok(provider: str, response) -> None:
        try:
            status = int(response.status)
        except (TypeError, ValueError):
            status = 0
        if 200 <= status < 300:
            return
        if status == 429:
            raise CalendarError(
                f"{provider} rate limit reached (HTTP 429); try again later",
                reason="rate_limited",
            )
        if status in (401, 403):
            raise CalendarError(
                f"{provider} refused the request (HTTP {status})", reason="refused"
            )
        if status == 404:
            raise CalendarError(f"{provider} returned not found (HTTP 404)", reason="not_found")
        raise CalendarError(f"{provider} returned HTTP {status}", reason="unavailable")

    # ── FOMC ─────────────────────────────────────────────────────────────────

    def _fomc_calendar(self) -> dict[str, Any]:
        cached = (
            self.storage.get("fomc:calendars", self.fomc_cache_ttl)
            if self.storage is not None
            else None
        )
        if cached is not None:
            value, fresh = cached
            if fresh and isinstance(value, dict) and isinstance(value.get("meetings"), list):
                return {**value, "cache": {"hit": True, "stale": False}, "warning": None}
        try:
            response = self._request(
                "Federal Reserve",
                FOMC_URL,
                headers={
                    "User-Agent": PLUGIN_USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml",
                },
            )
            self._ensure_ok("Federal Reserve", response)
            meetings = fomc.parse_fomc_calendars(response.text)
        except fomc.FomcParseError as exc:
            if cached is not None and isinstance(cached[0], dict):
                return {
                    **cached[0],
                    "cache": {"hit": True, "stale": True},
                    "warning": f"using cached FOMC calendar: {exc}",
                }
            raise CalendarError(
                f"Could not parse the Federal Reserve FOMC calendar: {exc}",
                reason="parse",
            ) from exc
        except CalendarError as exc:
            if cached is not None and isinstance(cached[0], dict):
                return {
                    **cached[0],
                    "cache": {"hit": True, "stale": True},
                    "warning": f"using cached FOMC calendar: {exc}",
                }
            raise
        value = {
            "meetings": meetings,
            "source_url": FOMC_URL,
            "fetched_at": self._now_iso(),
            "years": sorted({int(meeting["start_date"][:4]) for meeting in meetings}),
        }
        if self.storage is not None:
            self.storage.set("fomc:calendars", value, self.fomc_cache_ttl)
        return {**value, "cache": {"hit": False, "stale": False}, "warning": None}

    @staticmethod
    def _decorate_meeting(meeting: dict[str, Any], today: date) -> dict[str, Any]:
        start = date.fromisoformat(meeting["start_date"])
        end = date.fromisoformat(meeting["end_date"])
        if today < start:
            status = "upcoming"
        elif today <= end:
            status = "in_progress"
        elif meeting.get("minutes_url"):
            status = "minutes_released"
        elif meeting.get("statement_url"):
            status = "statement_released"
        else:
            status = "past"
        decorated = dict(meeting)
        decorated.update(
            {
                "status": status,
                "days_until": (end - today).days,
                "days_until_start": (start - today).days,
                "statement_available": bool(meeting.get("statement_url")),
                "minutes_available": bool(meeting.get("minutes_url")),
            }
        )
        return decorated

    def _fomc_window(self, window_start: date, window_end: date) -> tuple[list[dict], dict]:
        calendar = self._fomc_calendar()
        today = self._today()
        meetings = []
        for meeting in calendar["meetings"]:
            start = date.fromisoformat(meeting["start_date"])
            end = date.fromisoformat(meeting["end_date"])
            if start <= window_end and end >= window_start:
                meetings.append(self._decorate_meeting(meeting, today))
        return meetings, calendar

    def fomc(
        self, lookahead_days: int | None = None, lookback_days: int | None = None
    ) -> dict[str, Any]:
        ahead = DEFAULT_FOMC_LOOKAHEAD if lookahead_days is None else int(lookahead_days)
        back = DEFAULT_FOMC_LOOKBACK if lookback_days is None else int(lookback_days)
        if not 0 <= ahead <= MAX_FOMC_WINDOW_DAYS:
            raise ValueError(
                f"lookahead_days must be between 0 and {MAX_FOMC_WINDOW_DAYS}"
            )
        if not 0 <= back <= MAX_FOMC_WINDOW_DAYS:
            raise ValueError(
                f"lookback_days must be between 0 and {MAX_FOMC_WINDOW_DAYS}"
            )
        today = self._today()
        window_start = today - timedelta(days=back)
        window_end = today + timedelta(days=ahead)
        meetings, calendar = self._fomc_window(window_start, window_end)
        upcoming = [m for m in meetings if date.fromisoformat(m["end_date"]) >= today]
        past = [m for m in meetings if date.fromisoformat(m["end_date"]) < today]
        notes = [
            "FOMC meeting dates are published by the Federal Reserve Board and are "
            "tentative until confirmed; `sep` marks meetings associated with a Summary "
            "of Economic Projections.",
        ]
        if calendar.get("warning"):
            notes.append(str(calendar["warning"]))
        if not meetings:
            notes.append(
                f"No FOMC meetings fall between {window_start.isoformat()} and "
                f"{window_end.isoformat()}."
            )
        return {
            "status": "ok",
            "source": "federalreserve",
            "source_name": "Federal Reserve Board — FOMC Calendars",
            "source_url": FOMC_URL,
            "fetched_at": self._now_iso(),
            "as_of": today.isoformat(),
            "window": {
                "start": window_start.isoformat(),
                "end": window_end.isoformat(),
                "lookahead_days": ahead,
                "lookback_days": back,
            },
            "count": len(meetings),
            "upcoming_count": len(upcoming),
            "past_count": len(past),
            "next_meeting": upcoming[0] if upcoming else None,
            "meetings": meetings,
            "years_available": calendar.get("years") or [],
            "cache": calendar.get("cache") or {"hit": False, "stale": False},
            "notes": notes,
        }

    # ── FRED release dates ──────────────────────────────────────────────────

    def _fred_fetch_window(self, start: date, end: date) -> tuple[list[dict], dict[str, Any]]:
        key = self._secret(fred.FRED_KEY_ENV)
        if not key:
            raise CalendarError(
                "FRED API key is not configured: set EVA_FINANCE_FRED_API_KEY (a free key "
                "from https://fred.stlouisfed.org/docs/api/api_key.html) in the profile's "
                "secrets or environment, then re-run calendar_releases. FOMC meetings "
                "(calendar_fomc), Nasdaq earnings (calendar_earnings) and dividends "
                "(calendar_dividends) do not need a key.",
                reason="missing_api_key",
            )
        cache_key = f"fred:releases:dates:{start.isoformat()}:{end.isoformat()}"
        cached = (
            self.storage.get(cache_key, self.fred_cache_ttl)
            if self.storage is not None
            else None
        )
        if cached is not None:
            value, fresh = cached
            if fresh and isinstance(value, dict) and isinstance(value.get("rows"), list):
                return value["rows"], {
                    "cache": {"hit": True, "stale": False},
                    "warning": None,
                    "total_count": value.get("total_count", len(value["rows"])),
                    "truncated": bool(value.get("truncated")),
                }
        rows: list[dict] = []
        total_count: int | None = None
        truncated = False
        try:
            offset = 0
            pages = 0
            while pages < 5:
                query = urlencode(
                    {
                        "api_key": key,
                        "file_type": "json",
                        "realtime_start": start.isoformat(),
                        "realtime_end": end.isoformat(),
                        "include_release_dates_with_no_data": "true",
                        "order_by": "release_date",
                        "sort_order": "asc",
                        "limit": "1000",
                        "offset": str(offset),
                    }
                )
                response = self._request(
                    "FRED",
                    f"{fred.RELEASES_DATES_URL}?{query}",
                    headers={
                        "User-Agent": PLUGIN_USER_AGENT,
                        "Accept": "application/json",
                    },
                )
                if int(response.status) != 200:
                    raise fred.error_from_response(int(response.status), response.text, key)
                try:
                    payload = json.loads(response.text or "")
                except (ValueError, TypeError) as exc:
                    raise CalendarError(
                        "FRED returned a response that was not JSON", reason="parse"
                    ) from exc
                page_rows = fred.parse_release_dates(payload)
                total_count = int(payload.get("count") or len(page_rows))
                rows.extend(page_rows)
                pages += 1
                page_limit = int(payload.get("limit") or 1000)
                offset += page_limit
                if not page_rows or len(rows) >= total_count or len(page_rows) < page_limit:
                    break
                if offset >= 5000:
                    truncated = True
                    break
            if total_count is not None and len(rows) < total_count:
                truncated = True
        except fred.FredError as exc:
            if cached is not None and isinstance(cached[0], dict):
                return cached[0]["rows"], {
                    "cache": {"hit": True, "stale": True},
                    "warning": f"using cached FRED release dates: {exc}",
                    "total_count": cached[0].get("total_count", len(cached[0]["rows"])),
                    "truncated": bool(cached[0].get("truncated")),
                }
            raise CalendarError(self._redact(str(exc)), reason=exc.reason) from exc
        except CalendarError as exc:
            if cached is not None and isinstance(cached[0], dict):
                return cached[0]["rows"], {
                    "cache": {"hit": True, "stale": True},
                    "warning": f"using cached FRED release dates: {exc}",
                    "total_count": cached[0].get("total_count", len(cached[0]["rows"])),
                    "truncated": bool(cached[0].get("truncated")),
                }
            raise
        # Deduplicate rows that a paginated fetch may repeat.
        deduped: list[dict] = []
        seen: set[tuple[str, int]] = set()
        for row in rows:
            marker = (row["date"], row["release_id"])
            if marker in seen:
                continue
            seen.add(marker)
            deduped.append(row)
        value = {
            "rows": deduped,
            "total_count": total_count if total_count is not None else len(deduped),
            "truncated": truncated,
        }
        if self.storage is not None:
            self.storage.set(cache_key, value, self.fred_cache_ttl)
        return deduped, {
            "cache": {"hit": False, "stale": False},
            "warning": None,
            "total_count": value["total_count"],
            "truncated": truncated,
        }

    def releases(
        self,
        start: str | None = None,
        end: str | None = None,
        days_ahead: int | None = None,
        days_back: int | None = None,
        release: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        today = self._today()
        if days_ahead is not None and not 0 <= int(days_ahead) <= 366:
            raise ValueError("days_ahead must be between 0 and 366")
        if days_back is not None and not 0 <= int(days_back) <= 366:
            raise ValueError("days_back must be between 0 and 366")
        if start is None and end is None:
            s = today - timedelta(days=int(days_back or 0))
            e = today + timedelta(
                days=int(days_ahead if days_ahead is not None else self.default_lookahead_days)
            )
        elif start is not None and end is None:
            s = parse_iso_date(start, field="start")
            ahead = days_ahead if days_ahead is not None else self.default_lookahead_days
            e = s + timedelta(days=int(ahead))
        elif start is None and end is not None:
            e = parse_iso_date(end, field="end")
            back = days_back if days_back is not None else 0
            s = e - timedelta(days=int(back))
        else:
            s = parse_iso_date(start, field="start")
            e = parse_iso_date(end, field="end")
        if e < s:
            raise ValueError("end must be on or after start")
        if (e - s).days > MAX_RELEASES_SPAN_DAYS:
            raise ValueError(
                f"date range too large: maximum is {MAX_RELEASES_SPAN_DAYS + 1} days"
            )
        limit_value = DEFAULT_RELEASE_LIMIT if limit is None else int(limit)
        if not 1 <= limit_value <= MAX_RELEASE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_RELEASE_LIMIT}")

        rows, meta = self._fred_fetch_window(s, e)
        query = str(release or "").strip() or None

        filtered: list[dict] = []
        for row in rows:
            if not (s.isoformat() <= row["date"] <= e.isoformat()):
                continue
            if query and not fred.matches_filter(row, query):
                continue
            item = dict(row)
            item["days_until"] = (date.fromisoformat(row["date"]) - today).days
            filtered.append(item)
        filtered.sort(key=lambda item: (item["date"], item["release_id"]))

        count = len(filtered)
        selected = filtered[:limit_value]
        notes = [
            "FRED release dates are published by the data sources and may not match when "
            "the data appears on FRED; the releases/dates response includes dates only, "
            "not release times. Future dates are requested with "
            "include_release_dates_with_no_data=true.",
        ]
        if meta.get("warning"):
            notes.append(str(meta["warning"]))
        if meta.get("truncated"):
            notes.append(
                "FRED reported more release dates than were retrieved; narrow the date "
                "window for a complete list."
            )
        if query:
            alias = fred.resolve_alias(query)
            if count == 0:
                if alias:
                    notes.append(
                        f"No {alias} releases are listed between {s.isoformat()} and "
                        f"{e.isoformat()}."
                    )
                else:
                    notes.append(
                        f"No FRED releases between {s.isoformat()} and {e.isoformat()} "
                        f"matched {query!r} (matched as a FRED release-name substring; "
                        "friendly names include CPI, PPI, JOBS, FOMC, GDP, PCE, JOLTS, "
                        "RETAIL, CLAIMS, TRADE, IMPORT_EXPORT_PRICES)."
                    )
        elif count == 0:
            notes.append(
                f"FRED lists no releases between {s.isoformat()} and {e.isoformat()}."
            )
        if count > limit_value:
            notes.append(f"Showing the first {limit_value} of {count} matching releases.")

        return {
            "status": "ok",
            "source": "fred",
            "source_name": "FRED (Federal Reserve Bank of St. Louis) — Releases/Dates",
            "source_url": fred.RELEASES_DATES_URL,
            "fetched_at": self._now_iso(),
            "as_of": today.isoformat(),
            "window": {"start": s.isoformat(), "end": e.isoformat()},
            "filter": {"release": query, "friendly_label": fred.resolve_alias(query) if query else None},
            "count": count,
            "returned": len(selected),
            "truncated": count > limit_value,
            "releases": selected,
            "cache": meta.get("cache") or {"hit": False, "stale": False},
            "notes": notes,
        }

    # ── Nasdaq day fetches ──────────────────────────────────────────────────

    def _nasdaq_day(self, kind: str, day: date) -> tuple[dict[str, Any], dict[str, Any]]:
        cache_key = f"nasdaq:{kind}:{day.isoformat()}"
        cached = (
            self.storage.get(cache_key, self.cache_ttl)
            if self.storage is not None
            else None
        )
        if cached is not None:
            value, fresh = cached
            if fresh and isinstance(value, dict) and isinstance(value.get("rows"), list):
                return value, {"hit": True, "stale": False, "warning": None}
        base = (
            nasdaq.NASDAQ_EARNINGS_URL
            if kind == "earnings"
            else nasdaq.NASDAQ_DIVIDENDS_URL
        )
        url = f"{base}?date={day.isoformat()}"
        try:
            response = self._request("Nasdaq", url, headers=nasdaq.nasdaq_headers(kind))
            self._ensure_ok("Nasdaq", response)
            if kind == "earnings":
                value = nasdaq.parse_earnings(response.text, day.isoformat())
            else:
                value = nasdaq.parse_dividends(response.text, day.isoformat())
        except nasdaq.NasdaqError as exc:
            if cached is not None and isinstance(cached[0], dict):
                return cached[0], {
                    "hit": True,
                    "stale": True,
                    "warning": f"{day.isoformat()}: {exc}",
                }
            raise CalendarError(
                self._redact(f"Nasdaq {kind} calendar: {exc}"), reason=exc.reason
            ) from exc
        except CalendarError as exc:
            if cached is not None and isinstance(cached[0], dict):
                return cached[0], {
                    "hit": True,
                    "stale": True,
                    "warning": f"{day.isoformat()}: {exc}",
                }
            raise
        if self.storage is not None:
            self.storage.set(cache_key, value, self.cache_ttl)
        return value, {"hit": False, "stale": False, "warning": None}

    def _nasdaq_quote_yield(self, symbol: str) -> dict[str, Any]:
        cached = None
        cache_key = f"nasdaq:quote-dividends:{symbol.upper()}"
        if self.storage is not None:
            cached = self.storage.get(cache_key, self.cache_ttl)
        if cached is not None:
            value, fresh = cached
            if fresh and isinstance(value, dict):
                return value
        try:
            response = self._request(
                "Nasdaq",
                nasdaq.quote_url(symbol),
                headers=nasdaq.nasdaq_headers("quote_dividends"),
            )
            self._ensure_ok("Nasdaq", response)
            parsed = nasdaq.parse_quote_dividends(response.text)
            value = {
                "symbol": symbol.upper(),
                "yield": parsed.get("yield"),
                "annual_dividend": parsed.get("annual_dividend"),
                "ex_dividend_date": parsed.get("ex_dividend_date"),
            }
        except (nasdaq.NasdaqError, CalendarError) as exc:
            if cached is not None and isinstance(cached[0], dict):
                return cached[0]
            if isinstance(exc, nasdaq.NasdaqError):
                raise CalendarError(
                    self._redact(f"Nasdaq quote dividends for {symbol}: {exc}"),
                    reason=exc.reason,
                ) from exc
            raise
        if self.storage is not None:
            self.storage.set(cache_key, value, self.cache_ttl)
        return value

    def _resolve_day_range(
        self, start: str | None, end: str | None, days_ahead: int | None
    ) -> tuple[date, date]:
        today = self._today()
        if days_ahead is not None and not 0 <= int(days_ahead) <= MAX_RANGE_SPAN_DAYS:
            raise ValueError(
                f"days_ahead must be between 0 and {MAX_RANGE_SPAN_DAYS}"
            )
        if start is None and end is None:
            s = today
            ahead = (
                self.default_lookahead_days - 1
                if days_ahead is None
                else int(days_ahead)
            )
            e = s + timedelta(days=ahead)
        elif start is not None and end is None:
            s = parse_iso_date(start, field="start")
            e = s if days_ahead is None else s + timedelta(days=int(days_ahead))
        elif start is None and end is not None:
            e = parse_iso_date(end, field="end")
            s = e if days_ahead is None else e - timedelta(days=int(days_ahead))
        else:
            s = parse_iso_date(start, field="start")
            e = parse_iso_date(end, field="end")
            if days_ahead is not None:
                raise ValueError("pass start and end together, or days_ahead, not both")
        if e < s:
            raise ValueError("end must be on or after start")
        if (e - s).days > MAX_RANGE_SPAN_DAYS:
            raise ValueError(
                f"date range too large: maximum is {MAX_RANGE_SPAN_DAYS + 1} days"
            )
        return s, e

    @staticmethod
    def _normalize_symbol(symbol: Any) -> str | None:
        if symbol is None:
            return None
        text = str(symbol).strip().upper()
        if not text:
            return None
        if not nasdaq.symbol_allowed(text):
            raise ValueError(
                "symbol must be 1-15 characters of letters, digits, '.', '-', '^' or '/'"
            )
        return text

    @staticmethod
    def _resolve_limit(limit: Any, default: int, maximum: int) -> int:
        value = default if limit is None else int(limit)
        if not 1 <= value <= maximum:
            raise ValueError(f"limit must be between 1 and {maximum}")
        return value

    # ── Nasdaq earnings ─────────────────────────────────────────────────────

    def earnings(
        self,
        start: str | None = None,
        end: str | None = None,
        days_ahead: int | None = None,
        symbol: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        today = self._today()
        s, e = self._resolve_day_range(start, end, days_ahead)
        sym = self._normalize_symbol(symbol)
        limit_value = self._resolve_limit(limit, DEFAULT_EARNINGS_LIMIT, MAX_EARNINGS_LIMIT)

        rows: list[dict] = []
        errors: list[dict] = []
        queried = 0
        days_with_data = 0
        cache_stats = {"hits": 0, "misses": 0, "stale": 0}
        warnings: list[str] = []
        day = s
        while day <= e:
            queried += 1
            try:
                data, cache_info = self._nasdaq_day("earnings", day)
            except CalendarError as exc:
                errors.append(
                    {"date": day.isoformat(), "reason": exc.reason, "message": self._redact(str(exc))}
                )
                day += timedelta(days=1)
                continue
            if cache_info.get("hit"):
                cache_stats["hits"] += 1
            else:
                cache_stats["misses"] += 1
            if cache_info.get("stale"):
                cache_stats["stale"] += 1
            if cache_info.get("warning"):
                warnings.append(str(cache_info["warning"]))
            day_rows = data.get("rows") or []
            if day_rows:
                days_with_data += 1
            for row in day_rows:
                if sym and row.get("symbol") != sym:
                    continue
                rows.append(row)
            day += timedelta(days=1)

        successful = queried - len(errors)
        if successful == 0 and errors:
            first = errors[0]
            raise CalendarError(
                f"Nasdaq earnings calendar unavailable for {s.isoformat()}..{e.isoformat()}: "
                f"{first['message']}",
                reason=first["reason"],
            )

        rows.sort(
            key=lambda row: (
                row["date"],
                row.get("market_cap") is None,
                -(row.get("market_cap") or 0),
                row["symbol"],
            )
        )
        count = len(rows)
        selected = rows[:limit_value]
        notes = [
            "Nasdaq's earnings calendar is published per date; `time_of_day` is only given "
            "where Nasdaq supplies it (pre-market / after-hours). EPS forecasts are "
            "consensus estimates as published by Nasdaq.",
        ]
        if errors:
            notes.append(
                f"{len(errors)} of {queried} dates could not be fetched from Nasdaq; see errors."
            )
        if count == 0:
            if sym:
                notes.append(
                    f"Nasdaq listed no earnings for {sym} between {s.isoformat()} and "
                    f"{e.isoformat()}."
                )
            else:
                notes.append(
                    f"Nasdaq listed no earnings between {s.isoformat()} and {e.isoformat()}."
                )
        if count > limit_value:
            notes.append(f"Showing the first {limit_value} of {count} earnings rows.")
        if warnings:
            notes.append(
                "Some dates came from a stale cache after a Nasdaq error: " + "; ".join(warnings[:3])
            )

        return {
            "status": "partial" if errors else "ok",
            "source": "nasdaq",
            "source_name": "Nasdaq — Earnings Calendar",
            "source_url": nasdaq.NASDAQ_EARNINGS_URL,
            "fetched_at": self._now_iso(),
            "as_of": today.isoformat(),
            "window": {"start": s.isoformat(), "end": e.isoformat(), "days": queried},
            "symbol": sym,
            "count": count,
            "returned": len(selected),
            "truncated": count > limit_value,
            "days_queried": queried,
            "days_with_data": days_with_data,
            "earnings": selected,
            "errors": errors,
            "cache": cache_stats,
            "notes": notes,
        }

    # ── Nasdaq dividends ────────────────────────────────────────────────────

    def dividends(
        self,
        start: str | None = None,
        end: str | None = None,
        days_ahead: int | None = None,
        symbol: str | None = None,
        include_yield: bool | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        today = self._today()
        s, e = self._resolve_day_range(start, end, days_ahead)
        sym = self._normalize_symbol(symbol)
        limit_value = self._resolve_limit(limit, DEFAULT_DIVIDENDS_LIMIT, MAX_DIVIDENDS_LIMIT)
        want_yield = True if include_yield is None else bool(include_yield)

        rows: list[dict] = []
        errors: list[dict] = []
        queried = 0
        days_with_data = 0
        cache_stats = {"hits": 0, "misses": 0, "stale": 0}
        warnings: list[str] = []
        day = s
        while day <= e:
            queried += 1
            try:
                data, cache_info = self._nasdaq_day("dividends", day)
            except CalendarError as exc:
                errors.append(
                    {"date": day.isoformat(), "reason": exc.reason, "message": self._redact(str(exc))}
                )
                day += timedelta(days=1)
                continue
            if cache_info.get("hit"):
                cache_stats["hits"] += 1
            else:
                cache_stats["misses"] += 1
            if cache_info.get("stale"):
                cache_stats["stale"] += 1
            if cache_info.get("warning"):
                warnings.append(str(cache_info["warning"]))
            day_rows = data.get("rows") or []
            if day_rows:
                days_with_data += 1
            for row in day_rows:
                if sym and row.get("symbol") != sym:
                    continue
                rows.append(row)
            day += timedelta(days=1)

        successful = queried - len(errors)
        if successful == 0 and errors:
            first = errors[0]
            raise CalendarError(
                f"Nasdaq dividends calendar unavailable for {s.isoformat()}..{e.isoformat()}: "
                f"{first['message']}",
                reason=first["reason"],
            )

        rows.sort(key=lambda row: (row["date"], row["symbol"]))
        count = len(rows)
        selected = rows[:limit_value]

        yield_info = {
            "enabled": want_yield,
            "lookup_limit": 0,
            "looked_up": 0,
            "available": 0,
            "rows_without_yield": len(selected),
            "errors": 0,
        }
        if want_yield and selected:
            cap = self.yield_lookup_limit
            yield_info["lookup_limit"] = cap
            if cap > 0:
                unique_symbols: list[str] = []
                for row in selected:
                    if row["symbol"] not in unique_symbols:
                        unique_symbols.append(row["symbol"])
                targets = unique_symbols[:cap]
                yields: dict[str, float] = {}
                for target in targets:
                    try:
                        quote = self._nasdaq_quote_yield(target)
                    except CalendarError:
                        yield_info["errors"] += 1
                        continue
                    yield_info["looked_up"] += 1
                    value = quote.get("yield")
                    if value is not None:
                        try:
                            yields[target] = float(value)
                        except (TypeError, ValueError):
                            pass
                for row in selected:
                    if row["symbol"] in yields:
                        row["yield"] = yields[row["symbol"]]
                        row["yield_source"] = "nasdaq_quote"
                yield_info["available"] = sum(
                    1 for row in selected if row.get("yield") is not None
                )
                yield_info["rows_without_yield"] = len(selected) - yield_info["available"]

        notes = [
            "Nasdaq's dividends calendar lists the ex-dividend date and the amount per "
            "share (`dividend`); dates and amounts can change or be cancelled. The calendar "
            "endpoint does not publish a yield.",
        ]
        if want_yield:
            notes.append(
                "`yield` (percent) is the latest published yield from Nasdaq's per-symbol "
                f"dividend page for up to {self.yield_lookup_limit} symbols per call "
                "(set include_yield=false to skip those extra requests); other rows have "
                "yield null. Yields are as published and can be stale."
            )
        else:
            notes.append("`yield` is null because include_yield is false.")
        if errors:
            notes.append(
                f"{len(errors)} of {queried} dates could not be fetched from Nasdaq; see errors."
            )
        if count == 0:
            if sym:
                notes.append(
                    f"Nasdaq listed no dividends for {sym} between {s.isoformat()} and "
                    f"{e.isoformat()}."
                )
            else:
                notes.append(
                    f"Nasdaq listed no dividends between {s.isoformat()} and {e.isoformat()}."
                )
        if count > limit_value:
            notes.append(f"Showing the first {limit_value} of {count} dividend rows.")
        if warnings:
            notes.append(
                "Some dates came from a stale cache after a Nasdaq error: " + "; ".join(warnings[:3])
            )

        return {
            "status": "partial" if errors else "ok",
            "source": "nasdaq",
            "source_name": "Nasdaq — Dividends Calendar",
            "source_url": nasdaq.NASDAQ_DIVIDENDS_URL,
            "fetched_at": self._now_iso(),
            "as_of": today.isoformat(),
            "window": {"start": s.isoformat(), "end": e.isoformat(), "days": queried},
            "symbol": sym,
            "count": count,
            "returned": len(selected),
            "truncated": count > limit_value,
            "days_queried": queried,
            "days_with_data": days_with_data,
            "dividends": selected,
            "yield_lookups": yield_info,
            "errors": errors,
            "cache": cache_stats,
            "notes": notes,
        }

    # ── Agenda ──────────────────────────────────────────────────────────────

    @staticmethod
    def _parse_include(include: Any) -> list[str]:
        if include is None:
            return list(AGENDA_CATEGORIES)
        if isinstance(include, (list, tuple)):
            raw_items = [str(item) for item in include]
        else:
            raw_items = str(include).split(",")
        items = [item.strip().lower() for item in raw_items if item.strip()]
        if not items:
            return list(AGENDA_CATEGORIES)
        if "all" in items:
            return list(AGENDA_CATEGORIES)
        unknown = [item for item in items if item not in AGENDA_CATEGORIES]
        if unknown:
            raise ValueError(
                "include must be a comma-separated subset of fomc, releases, earnings, "
                f"dividends (got {', '.join(unknown)})"
            )
        return [category for category in AGENDA_CATEGORIES if category in items]

    def agenda(
        self,
        start: str | None = None,
        days: int | None = None,
        include: str | None = None,
    ) -> dict[str, Any]:
        today = self._today()
        s = today if start is None else parse_iso_date(start, field="start")
        n = self.default_lookahead_days if days is None else int(days)
        if not 1 <= n <= MAX_LOOKAHEAD_DAYS:
            raise ValueError(f"days must be between 1 and {MAX_LOOKAHEAD_DAYS}")
        e = s + timedelta(days=n - 1)
        categories = self._parse_include(include)

        events_by_day: dict[str, list[dict]] = {}
        sources: dict[str, dict[str, Any]] = {}
        notes: list[str] = []

        def add_event(day_iso: str, event: dict[str, Any]) -> None:
            if s.isoformat() <= day_iso <= e.isoformat():
                events_by_day.setdefault(day_iso, []).append(event)

        if "fomc" in categories:
            try:
                meetings, calendar = self._fomc_window(s, e)
                for meeting in meetings:
                    decision = date.fromisoformat(meeting["end_date"])
                    start_date = date.fromisoformat(meeting["start_date"])
                    event_day = (
                        meeting["end_date"]
                        if s <= decision <= e
                        else meeting["start_date"]
                    )
                    if not (s <= start_date <= e or s <= decision <= e):
                        continue
                    add_event(
                        event_day,
                        {
                            "category": "fomc",
                            "type": "fomc_meeting",
                            "title": f"FOMC meeting — {meeting['label']}",
                            "date": event_day,
                            "start_date": meeting["start_date"],
                            "end_date": meeting["end_date"],
                            "status": meeting["status"],
                            "sep": meeting["sep"],
                            "statement_available": meeting["statement_available"],
                            "minutes_available": meeting["minutes_available"],
                            "note": meeting.get("note"),
                        },
                    )
                sources["fomc"] = {
                    "status": "ok",
                    "count": len(meetings),
                    "source": "federalreserve.gov",
                }
                if calendar.get("warning"):
                    notes.append(str(calendar["warning"]))
            except CalendarError as exc:
                sources["fomc"] = {
                    "status": "error",
                    "reason": exc.reason,
                    "message": self._redact(str(exc)),
                }
                notes.append(f"FOMC unavailable: {self._redact(str(exc))}")

        if "releases" in categories:
            if not self.fred_key_configured:
                message = (
                    "FRED API key not configured (EVA_FINANCE_FRED_API_KEY); macro release "
                    "dates are omitted."
                )
                sources["releases"] = {
                    "status": "unavailable",
                    "reason": "missing_api_key",
                    "message": message,
                }
                notes.append(message)
            else:
                try:
                    result = self.releases(start=s.isoformat(), end=e.isoformat(), limit=MAX_RELEASE_LIMIT)
                    for row in result["releases"]:
                        title = (
                            f"{row['label']}: {row['release_name']}"
                            if row.get("label")
                            else row["release_name"]
                        )
                        add_event(
                            row["date"],
                            {
                                "category": "releases",
                                "type": "macro_release",
                                "title": title,
                                "date": row["date"],
                                "release_id": row["release_id"],
                                "release_name": row["release_name"],
                                "label": row.get("label"),
                                "release_category": row.get("category"),
                            },
                        )
                    sources["releases"] = {
                        "status": "ok",
                        "count": result["count"],
                        "truncated": result["truncated"],
                        "source": "fred",
                    }
                    for note in result.get("notes") or []:
                        if "No " not in note and "Showing the first" not in note:
                            notes.append(note)
                except CalendarError as exc:
                    sources["releases"] = {
                        "status": "error",
                        "reason": exc.reason,
                        "message": self._redact(str(exc)),
                    }
                    notes.append(f"FRED releases unavailable: {self._redact(str(exc))}")

        if "earnings" in categories:
            try:
                result = self.earnings(start=s.isoformat(), end=e.isoformat(), limit=MAX_EARNINGS_LIMIT)
                for row in result["earnings"]:
                    suffix = f" — {row['time_of_day']}" if row.get("time_of_day") else ""
                    add_event(
                        row["date"],
                        {
                            "category": "earnings",
                            "type": "earnings",
                            "title": f"{row['name'] or row['symbol']} ({row['symbol']}) earnings{suffix}",
                            "date": row["date"],
                            "symbol": row["symbol"],
                            "name": row["name"],
                            "time_of_day": row.get("time_of_day"),
                            "eps_forecast": row.get("eps_forecast"),
                            "market_cap": row.get("market_cap"),
                        },
                    )
                sources["earnings"] = {
                    "status": result["status"],
                    "count": result["count"],
                    "days_with_data": result["days_with_data"],
                    "errors": result["errors"],
                    "source": "nasdaq",
                }
                if result["errors"]:
                    notes.append(
                        f"Nasdaq earnings: {len(result['errors'])} of {result['days_queried']} dates failed."
                    )
            except CalendarError as exc:
                sources["earnings"] = {
                    "status": "error",
                    "reason": exc.reason,
                    "message": self._redact(str(exc)),
                }
                notes.append(f"Nasdaq earnings unavailable: {self._redact(str(exc))}")

        if "dividends" in categories:
            try:
                result = self.dividends(
                    start=s.isoformat(),
                    end=e.isoformat(),
                    include_yield=False,
                    limit=MAX_DIVIDENDS_LIMIT,
                )
                for row in result["dividends"]:
                    amount = ""
                    if row.get("dividend") is not None:
                        try:
                            amount = f" ${float(row['dividend']):g}"
                        except (TypeError, ValueError):
                            amount = f" ${row['dividend']}"
                    add_event(
                        row["date"],
                        {
                            "category": "dividends",
                            "type": "dividend",
                            "title": f"{row['symbol']} ex-dividend{amount}",
                            "date": row["date"],
                            "symbol": row["symbol"],
                            "name": row["name"],
                            "dividend": row.get("dividend"),
                            "pay_date": row.get("pay_date"),
                            "yield": None,
                        },
                    )
                sources["dividends"] = {
                    "status": result["status"],
                    "count": result["count"],
                    "days_with_data": result["days_with_data"],
                    "errors": result["errors"],
                    "source": "nasdaq",
                }
                if result["errors"]:
                    notes.append(
                        f"Nasdaq dividends: {len(result['errors'])} of {result['days_queried']} dates failed."
                    )
                notes.append(
                    "Dividend yields are omitted in the agenda (per-symbol quote lookups are "
                    "skipped); use calendar_dividends for yields."
                )
            except CalendarError as exc:
                sources["dividends"] = {
                    "status": "error",
                    "reason": exc.reason,
                    "message": self._redact(str(exc)),
                }
                notes.append(f"Nasdaq dividends unavailable: {self._redact(str(exc))}")

        # If every requested source failed or was unavailable, report a ToolError.
        if sources and all(
            entry.get("status") in ("error", "unavailable") for entry in sources.values()
        ):
            if len(sources) == 1:
                only = next(iter(sources.values()))
                raise CalendarError(
                    str(only.get("message") or "calendar source unavailable"),
                    reason=str(only.get("reason") or "unavailable"),
                )
            detail = "; ".join(
                f"{name}: {entry.get('message') or entry.get('reason')}"
                for name, entry in sources.items()
            )
            raise CalendarError(
                f"All requested calendar sources failed: {detail}", reason="unavailable"
            )

        rank = {"fomc": 0, "releases": 1, "earnings": 2, "dividends": 3}
        totals = {category: 0 for category in AGENDA_CATEGORIES}
        days_payload: list[dict[str, Any]] = []
        for day_iso in sorted(events_by_day):
            events = events_by_day[day_iso]
            events.sort(
                key=lambda event: (
                    rank.get(event["category"], 9),
                    str(event.get("title") or ""),
                    str(event.get("symbol") or ""),
                )
            )
            counts = {category: 0 for category in AGENDA_CATEGORIES}
            for event in events:
                counts[event["category"]] = counts.get(event["category"], 0) + 1
                totals[event["category"]] = totals.get(event["category"], 0) + 1
            days_payload.append(
                {
                    "date": day_iso,
                    "weekday": date.fromisoformat(day_iso).strftime("%A"),
                    "event_count": len(events),
                    "counts": counts,
                    "events": events,
                }
            )

        partial = any(
            entry.get("status") not in ("ok",) for entry in sources.values()
        )
        if not days_payload and not partial:
            notes.append(
                f"No calendar events fall between {s.isoformat()} and {e.isoformat()}."
            )

        notes.append(
            "Sources: Federal Reserve Board (FOMC), FRED (macro release dates, needs "
            "EVA_FINANCE_FRED_API_KEY) and Nasdaq (earnings and dividends). Dates and "
            "forecasts are as published and may change; this is not investment advice."
        )

        return {
            "status": "partial" if partial else "ok",
            "generated_at": self._now_iso(),
            "as_of": today.isoformat(),
            "window": {"start": s.isoformat(), "end": e.isoformat(), "days": n},
            "include": categories,
            "counts": {**totals, "total": sum(totals.values())},
            "days": days_payload,
            "sources": sources,
            "notes": notes,
            "disclosure": "Public calendar data from federalreserve.gov, api.stlouisfed.org "
            "and api.nasdaq.com; not investment advice.",
        }
