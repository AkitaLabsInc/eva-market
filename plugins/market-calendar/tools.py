"""Model-facing parameter models and tool handlers for market-calendar.

The SDK declarations live in ``__init__.py``. Handlers turn profile services into
JSON-serialisable values or ``ToolError`` and never include credentials or raw request
URLs in messages.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .calendar_service import CalendarError, MarketCalendarService
from .reminders import ReminderManager

logger = logging.getLogger(__name__)


class FomcParams(ToolParams):
    lookahead_days: int | None = Field(
        default=None,
        ge=0,
        le=1825,
        description=(
            "How many days ahead to include (default 365, max 1825). 0 excludes future "
            "meetings. FOMC meetings are listed by the Federal Reserve Board."
        ),
    )
    lookback_days: int | None = Field(
        default=None,
        ge=0,
        le=1825,
        description=(
            "How many days back to include past meetings (default 365, max 1825). 0 "
            "returns only meetings that have not finished."
        ),
    )


class ReleasesParams(ToolParams):
    start: str | None = Field(
        default=None,
        description="Optional ISO start date YYYY-MM-DD (default: today, or `end` minus days_back).",
    )
    end: str | None = Field(
        default=None,
        description=(
            "Optional ISO end date YYYY-MM-DD (default: today plus days_ahead or the "
            "plugin's default_lookahead_days)."
        ),
    )
    days_ahead: int | None = Field(
        default=None,
        ge=0,
        le=366,
        description=(
            "Days ahead when no explicit end is given (default from settings, 14). With "
            "no start/end, the window is today..today+days_ahead."
        ),
    )
    days_back: int | None = Field(
        default=None,
        ge=0,
        le=366,
        description="Days before today/end to include past release dates (default 0).",
    )
    release: str | None = Field(
        default=None,
        description=(
            "Optional filter: a friendly tag (CPI, PPI, JOBS, FOMC, GDP, PCE, JOLTS, "
            "RETAIL, CLAIMS, TRADE, IMPORT_EXPORT_PRICES), a FRED release_id, or a "
            "substring of the FRED release name (e.g. 'consumer price')."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=1000,
        description="Maximum release rows to return (default 200, max 1000).",
    )


class EarningsParams(ToolParams):
    start: str | None = Field(
        default=None,
        description="Optional ISO start date YYYY-MM-DD (default: today).",
    )
    end: str | None = Field(
        default=None,
        description=(
            "Optional ISO end date YYYY-MM-DD. If omitted with start, returns that single "
            "date; if both dates are omitted, returns the plugin's default lookahead window."
        ),
    )
    days_ahead: int | None = Field(
        default=None,
        ge=0,
        le=30,
        description=(
            "Days after start (or before end) to extend the range; max 30 (31 days "
            "inclusive). Cannot be combined with both start and end."
        ),
    )
    symbol: str | None = Field(
        default=None,
        description="Optional symbol filter (e.g. NVDA), case-insensitive.",
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=5000,
        description="Maximum earnings rows to return (default 500, max 5000).",
    )


class DividendsParams(ToolParams):
    start: str | None = Field(
        default=None,
        description="Optional ISO start date YYYY-MM-DD (default: today).",
    )
    end: str | None = Field(
        default=None,
        description=(
            "Optional ISO end date YYYY-MM-DD. If omitted with start, returns that single "
            "date; if both dates are omitted, returns the plugin's default lookahead window."
        ),
    )
    days_ahead: int | None = Field(
        default=None,
        ge=0,
        le=30,
        description=(
            "Days after start (or before end) to extend the range; max 30 (31 days "
            "inclusive). Cannot be combined with both start and end."
        ),
    )
    symbol: str | None = Field(
        default=None,
        description="Optional symbol filter (e.g. JOUT), case-insensitive.",
    )
    include_yield: bool | None = Field(
        default=None,
        description=(
            "Look up latest yield per symbol from Nasdaq's quote dividend page for up to "
            "yield_lookup_limit symbols (default true). Set false to skip those extra requests."
        ),
    )
    limit: int | None = Field(
        default=None,
        ge=1,
        le=5000,
        description="Maximum dividend rows to return (default 500, max 5000).",
    )


class AgendaParams(ToolParams):
    start: str | None = Field(
        default=None,
        description="Optional ISO start date YYYY-MM-DD (default: today).",
    )
    days: int | None = Field(
        default=None,
        ge=1,
        le=31,
        description=(
            "Number of days to cover starting at start (default from settings, 14; max 31)."
        ),
    )
    include: str | None = Field(
        default=None,
        description=(
            "Optional comma-separated subset of fomc, releases, earnings, dividends "
            "(default all four)."
        ),
    )


class RemindersParams(ToolParams):
    action: Literal["create", "list", "delete"] = Field(
        description="Reminder action: create a one-shot Eva cron reminder, list reminders, or delete one.",
    )
    kind: Literal["fomc", "earnings", "custom"] | None = Field(
        default=None,
        description=(
            "Reminder kind for action=create: 'fomc' (next FOMC meeting), 'earnings' "
            "(next earnings date for `symbol`), or 'custom' (a date/time with `title`)."
        ),
    )
    symbol: str | None = Field(
        default=None,
        description="Ticker symbol for kind=earnings (e.g. NVDA).",
    )
    date: str | None = Field(
        default=None,
        description=(
            "Optional ISO date YYYY-MM-DD: required for kind=custom; optional for "
            "kind=fomc (a date inside the meeting) or kind=earnings (a specific earnings date)."
        ),
    )
    time: str | None = Field(
        default=None,
        description=(
            "Optional reminder time HH:MM (24-hour) in the plugin's reminder timezone. "
            "Defaults: FOMC minutes_before (default 30) before 14:00 ET; earnings "
            "minutes_before before market open/close (pre-market 09:30, after-hours "
            "16:00); custom default_reminder_time."
        ),
    )
    title: str | None = Field(
        default=None,
        description="Reminder title/text for kind=custom (required for custom).",
    )
    minutes_before: int | None = Field(
        default=None,
        ge=0,
        le=720,
        description=(
            "Lead time in minutes before the event anchor (default from settings, 30). "
            "Ignored when `time` is given."
        ),
    )
    reminder_id: str | None = Field(
        default=None,
        description="Job id (or unique prefix) of the reminder to delete for action=delete.",
    )
    deliver: str | None = Field(
        default=None,
        description=(
            "Optional Eva cron delivery target for the created job (e.g. telegram, "
            "discord, local). Empty uses the reminder_deliver setting or Eva's default."
        ),
    )
    days_ahead: int | None = Field(
        default=None,
        ge=0,
        le=31,
        description=(
            "For kind=earnings without a date: how many days ahead to search Nasdaq's "
            "earnings calendar for the symbol (default 30, max 31)."
        ),
    )


def _service(services: Services) -> MarketCalendarService:
    return MarketCalendarService(services)


def _error(services: Services, exc: BaseException) -> str:
    text = str(exc) or type(exc).__name__
    redaction = getattr(services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(text)
        except Exception:
            return text
    return text


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _run(services: Services, label: str, call):
    try:
        return call()
    except ValueError as exc:
        return ToolError(_error(services, exc), {"reason": "invalid_arguments"})
    except CalendarError as exc:
        return ToolError(_error(services, exc), {"reason": exc.reason})
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - tool boundary
        logger.error("%s failed (%s)", label, type(exc).__name__)
        return ToolError(f"{label} failed ({type(exc).__name__}).")


def handle_fomc(services: Services, args: FomcParams) -> object:
    def call():
        return _service(services).fomc(
            lookahead_days=args.lookahead_days, lookback_days=args.lookback_days
        )

    return _run(services, "FOMC calendar request", call)


def handle_releases(services: Services, args: ReleasesParams) -> object:
    def call():
        return _service(services).releases(
            start=_clean(args.start),
            end=_clean(args.end),
            days_ahead=args.days_ahead,
            days_back=args.days_back,
            release=_clean(args.release),
            limit=args.limit,
        )

    return _run(services, "FRED release calendar request", call)


def handle_earnings(services: Services, args: EarningsParams) -> object:
    def call():
        return _service(services).earnings(
            start=_clean(args.start),
            end=_clean(args.end),
            days_ahead=args.days_ahead,
            symbol=_clean(args.symbol),
            limit=args.limit,
        )

    return _run(services, "Nasdaq earnings calendar request", call)


def handle_dividends(services: Services, args: DividendsParams) -> object:
    def call():
        return _service(services).dividends(
            start=_clean(args.start),
            end=_clean(args.end),
            days_ahead=args.days_ahead,
            symbol=_clean(args.symbol),
            include_yield=args.include_yield,
            limit=args.limit,
        )

    return _run(services, "Nasdaq dividends calendar request", call)


def handle_agenda(services: Services, args: AgendaParams) -> object:
    def call():
        return _service(services).agenda(
            start=_clean(args.start),
            days=args.days,
            include=_clean(args.include),
        )

    return _run(services, "Market agenda request", call)


def handle_reminders(services: Services, args: RemindersParams) -> object:
    def call():
        manager = ReminderManager(_service(services))
        if args.action == "list":
            return manager.list()
        if args.action == "delete":
            return manager.delete(_clean(args.reminder_id))
        if args.action == "create":
            if not args.kind:
                raise ValueError(
                    "kind is required for action=create (fomc, earnings or custom)"
                )
            return manager.create(
                kind=args.kind,
                symbol=_clean(args.symbol),
                date_text=_clean(args.date),
                time_text=_clean(args.time),
                title=_clean(args.title),
                minutes_before=args.minutes_before,
                deliver=_clean(args.deliver),
                days_ahead=args.days_ahead,
            )
        raise ValueError("action must be create, list or delete")

    return _run(services, "Calendar reminder request", call)
