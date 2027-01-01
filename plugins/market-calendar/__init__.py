"""Market Calendar for Eva — combined FOMC, macro release, earnings and dividend calendar.

Tools (toolset ``mkt_calendar``):
- ``calendar_fomc``       Federal Reserve FOMC meeting dates with statement/minutes notes
- ``calendar_releases``   FRED US macro release calendar (optional-key EVA_FINANCE_FRED_API_KEY)
- ``calendar_earnings``   Nasdaq earnings calendar for a date range
- ``calendar_dividends``  Nasdaq dividend calendar for a date range (yield via per-symbol lookup)
- ``calendar_agenda``     one merged upcoming window grouped by day
- ``calendar_reminders``  one-shot Eva cron reminders for FOMC, earnings or custom dates

CLI: ``eva mkt-calendar agenda | fomc | releases | earnings | dividends | reminders``.

All HTTP goes through ``services.http.request``; cache and reminder metadata live in
SQLite under ``services.data_dir``. Stdlib only. Not investment advice.
"""

from __future__ import annotations

from hermes_sdk import (
    CliArgument,
    CliContext,
    CliResult,
    Plugin,
    ToolCall,
    ToolError,
    ToolParams,
)

from . import cli as _cli
from . import tools as _tools
from .tools import (
    AgendaParams,
    DividendsParams,
    EarningsParams,
    FomcParams,
    ReleasesParams,
    RemindersParams,
)

plugin = Plugin()

TOOLSET = "mkt_calendar"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="Federal Reserve FOMC meeting dates with statement/minutes notes",
)
def calendar_fomc(ctx: ToolCall, args: FomcParams) -> object:
    """List upcoming and past FOMC meeting dates from the Federal Reserve Board's official
    FOMC calendar (federalreserve.gov). Keyless; no API key needed.

    `lookahead_days` (default 365, max 1825) sets how far ahead to include meetings;
    `lookback_days` (default 365, max 1825) sets how far back past meetings are included
    (0 returns only meetings that have not finished). A meeting that overlaps the window
    is included, sorted ascending by start date.

    Each meeting has: start_date, end_date, label (e.g. 'January 26-27, 2027'), month,
    sep (true when the meeting is associated with a Summary of Economic Projections),
    status ('upcoming', 'in_progress', 'statement_released', 'minutes_released' or
    'past'), statement_available, minutes_available, statement_url, statement_pdf_url,
    implementation_note_url, press_conference_url, projection_materials_url,
    longer_run_goals_url, minutes_url, minutes_pdf_url, minutes_released (the
    '(Released ...)' date when known), note (e.g. 'notation vote' or 'Monetary Policy
    Strategy Meeting') and days_until/days_until_start relative to today. The result also
    has count, upcoming_count, past_count, next_meeting, window, years_available, cache
    and notes. FOMC dates are published by the Federal Reserve and are tentative until
    confirmed; this is informational, not investment advice."""

    return _tools.handle_fomc(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📅",
    summary="US macro data release calendar from FRED",
)
def calendar_releases(ctx: ToolCall, args: ReleasesParams) -> object:
    """US macro data release calendar from FRED's `fred/releases/dates` endpoint.

    Requires the optional free key EVA_FINANCE_FRED_API_KEY (https://fred.stlouisfed.org/
    docs/api/api_key.html). When the key is not configured this tool returns a clear tool
    error with reason 'missing_api_key' naming the env var — it never fabricates data.
    FOMC meetings, Nasdaq earnings and dividends work without a key.

    Choose a window with `start`/`end` (ISO YYYY-MM-DD), `days_ahead` (default from the
    plugin's default_lookahead_days, 14; max 366) and `days_back` (default 0). With no
    dates the window is today..today+days_ahead; with only `start`, the range runs from
    start for default_lookahead_days (or days_ahead) days; with only `end`, the range is
    `end` minus days_back. Maximum span 366 days.

    `release` optionally filters by a friendly tag — CPI, PPI, JOBS (Employment
    Situation), FOMC (FOMC Press Release), GDP, PCE (Personal Income and Outlays), JOLTS,
    RETAIL, CLAIMS, TRADE, IMPORT_EXPORT_PRICES — by FRED release_id, or by a substring
    of the FRED release name. A filter that matches nothing returns count 0 with a clear
    note, not an error.

    Each row: date, release_id, release_name, label (friendly tag or null), category
    (inflation, employment, rates, growth, consumer, trade or other) and days_until.
    The result has window, filter, count, returned, truncated, releases, cache (hit /
    stale flags for the plugin's SQLite cache) and notes. FRED release dates are
    published by the data sources, may differ from when data appears on FRED, and carry
    no release time. Not investment advice."""

    return _tools.handle_releases(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💼",
    summary="Nasdaq earnings calendar for a date range",
)
def calendar_earnings(ctx: ToolCall, args: EarningsParams) -> object:
    """Nasdaq earnings calendar for a date range (one public Nasdaq calendar request per
    date; responses cached in the plugin's SQLite cache). Keyless.

    Window: `start`/`end` ISO YYYY-MM-DD, or `days_ahead` (0-30 days past start). With
    only `start`, that single date is returned; with no dates, the plugin's
    default_lookahead_days window (default 14 days) is returned. Maximum range is 31 days
    inclusive. `symbol` optionally filters to one ticker; `limit` caps returned rows
    (default 500, max 5000).

    Each row: date, symbol, name, market_cap (USD number) with market_cap_display,
    eps_forecast (consensus EPS forecast as published; null when Nasdaq gives none) with
    eps_forecast_display, eps_estimate_count, time_of_day ('pre-market', 'after-hours',
    'during-market' or null), time_raw, fiscal_quarter_ending, last_year_eps and
    last_year_report_date. Rows are sorted by date then market cap (largest first).

    The result has status ('ok' or 'partial'), window, count, returned, truncated,
    days_queried, days_with_data, earnings, errors, cache and notes. If some dates fail
    the rest are still returned with status 'partial' and `errors` naming each date; if
    every date fails the tool returns a ToolError. An empty calendar is reported honestly
    with count 0 and a note. Earnings dates and forecasts can change; not investment
    advice."""

    return _tools.handle_earnings(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="💰",
    summary="Nasdaq dividend calendar for a date range with yields",
)
def calendar_dividends(ctx: ToolCall, args: DividendsParams) -> object:
    """Nasdaq dividend calendar for a date range (one public Nasdaq calendar request per
    date; cached). Keyless.

    Window: `start`/`end` ISO YYYY-MM-DD, or `days_ahead` (0-30 days past start). With
    only `start`, that single date is returned; with no dates, the plugin's
    default_lookahead_days window (default 14 days) is returned. Maximum range is 31 days
    inclusive. `symbol` optionally filters to one ticker; `limit` caps returned rows
    (default 500, max 5000).

    Each row: date, symbol, name, ex_date (the Nasdaq calendar date, ISO), record_date,
    pay_date, announcement_date, dividend (amount per share), annual_dividend_indicated,
    yield (percent) and yield_source. Nasdaq's calendar endpoint does not publish a
    yield, so by default the plugin looks up the latest yield on Nasdaq's per-symbol
    dividend page for up to `yield_lookup_limit` symbols per call (default 10; rows
    beyond the cap have yield null). Pass `include_yield=false` to skip those extra
    requests. Yields are as published and can be stale.

    The result has status ('ok' or 'partial'), window, count, returned, truncated,
    days_queried, days_with_data, dividends, yield_lookups (enabled, lookup_limit,
    looked_up, available, rows_without_yield, errors), errors, cache and notes. If some
    dates fail the rest are returned with status 'partial'; if every date fails the tool
    returns a ToolError. Dividend dates and amounts can change or be cancelled; not
    investment advice."""

    return _tools.handle_dividends(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗓️",
    summary="Merged upcoming market agenda grouped by day",
)
def calendar_agenda(ctx: ToolCall, args: AgendaParams) -> object:
    """One merged upcoming window combining FOMC meetings, US macro release dates, Nasdaq
    earnings and Nasdaq dividends, grouped by day. Keyless except the releases section,
    which needs EVA_FINANCE_FRED_API_KEY.

    `start` defaults to today; `days` defaults to the plugin's default_lookahead_days
    (14, max 31). `include` is an optional comma-separated subset of fomc, releases,
    earnings, dividends (default all four).

    Result: generation time, as_of, window, include, counts per category plus total,
    days [{date, weekday, event_count, counts, events}] (only days with events, sorted
    ascending), sources (per-source status/count/reason/message) and notes. Events carry
    a `category` and `type`:
    - fomc: title, start_date, end_date, status, sep, statement_available,
      minutes_available, note (placed on the decision day when it falls in the window).
    - releases: title (e.g. 'JOBS: Employment Situation'), release_id, release_name,
      label, release_category.
    - earnings: title, symbol, name, time_of_day, eps_forecast, market_cap.
    - dividends: title, symbol, name, dividend, pay_date, yield (null here — the agenda
      skips per-symbol yield lookups; use calendar_dividends for yields).

    A source that is unavailable (for example FRED without a key) is reported in
    `sources` with status 'unavailable' and reason 'missing_api_key' and the rest of the
    agenda still returns; if every requested source fails the tool returns a ToolError.
    An empty window returns count 0 with a clear note. Dates and forecasts can change;
    not investment advice."""

    return _tools.handle_agenda(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⏰",
    summary="Create, list or delete one-shot Eva cron reminders",
)
def calendar_reminders(ctx: ToolCall, args: RemindersParams) -> object:
    """Create, list or delete one-shot Eva cron reminders through Eva's cron service
    (`services.cron`). Each created reminder is a one-shot cron job whose prompt text is
    the reminder message; Eva delivers the job's reply once at the scheduled time.

    `action` is required:
    - 'create' needs `kind`:
      * 'fomc' — the next FOMC meeting from the Federal Reserve calendar (or a meeting
        covering `date`). The default reminder is `minutes_before` (default 30) before
        the policy statement anchor, 14:00 ET on the decision day; pass `time` HH:MM to
        override.
      * 'earnings' — `symbol` is required. Without `date`, searches Nasdaq's earnings
        calendar from today for up to `days_ahead` days (default 30, max 31) and uses
        the first listing; with `date`, uses that date. The default reminder is
        `minutes_before` before 09:30 for pre-market/unknown or 16:00 for after-hours
        earnings (in the reminder timezone); pass `time` to override.
      * 'custom' — `date` (YYYY-MM-DD) and `title` are required; `time` defaults to the
        plugin's default_reminder_time (08:30) in the reminder timezone. `minutes_before`
        is not used for custom reminders.
      `deliver` optionally sets the Eva cron delivery target (else the reminder_deliver
      setting or Eva's default). Times that have already passed are refused with reason
      'time_in_past'. A cron permission refusal is reported with reason 'cron_denied'.
    - 'list' returns this plugin's reminder jobs joined with the plugin's reminder
      metadata (job_id, name, kind, title, symbol, event_date, event_time, timezone,
      state, schedule, next_run_at, last_run_at, last_status, deliver, prompt, managed).
    - 'delete' needs `reminder_id` (the cron job id, or a unique prefix); the job is
      removed from Eva's cron store and its metadata deleted.

    Reminders are scheduled in the plugin's reminder_timezone setting (default
    America/New_York), which matches US market hours. Not investment advice."""

    return _tools.handle_reminders(ctx.services, args)


# ── CLI: eva mkt-calendar agenda | fomc | releases | earnings | dividends | reminders ──


@plugin.cli_command(
    "mkt-calendar",
    "Market calendar: FOMC, US macro releases, Nasdaq earnings/dividends, agenda, reminders",
)
def mkt_calendar(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "mkt-calendar agenda",
    "Merged window: FOMC + macro releases + Nasdaq earnings + dividends by day",
    arguments=(
        CliArgument("--start", help="ISO start date YYYY-MM-DD (default today)"),
        CliArgument("--days", kind=int, help="Days to cover (default from settings, 14; max 31)"),
        CliArgument("--include", help="Comma-separated subset: fomc,releases,earnings,dividends"),
    ),
)
def mkt_calendar_agenda_cli(ctx: CliContext, args) -> CliResult:
    return _cli.agenda(ctx, args)


@plugin.cli_command(
    "mkt-calendar fomc",
    "Federal Reserve FOMC meeting dates with statement/minutes notes",
    arguments=(
        CliArgument("--lookahead-days", kind=int, help="Days ahead to include (default 365)"),
        CliArgument("--lookback-days", kind=int, help="Days back to include (default 365)"),
    ),
)
def mkt_calendar_fomc_cli(ctx: CliContext, args) -> CliResult:
    return _cli.fomc(ctx, args)


@plugin.cli_command(
    "mkt-calendar releases",
    "FRED US macro data release calendar (needs EVA_FINANCE_FRED_API_KEY)",
    arguments=(
        CliArgument("--start", help="ISO start date YYYY-MM-DD"),
        CliArgument("--end", help="ISO end date YYYY-MM-DD"),
        CliArgument("--days-ahead", kind=int, help="Days ahead from start/today"),
        CliArgument("--days-back", kind=int, help="Days before today/end to include"),
        CliArgument("--release", help="Friendly tag (CPI, JOBS, FOMC, PPI...), id or name substring"),
        CliArgument("--limit", kind=int, help="Maximum rows (default 200, max 1000)"),
    ),
)
def mkt_calendar_releases_cli(ctx: CliContext, args) -> CliResult:
    return _cli.releases(ctx, args)


@plugin.cli_command(
    "mkt-calendar earnings",
    "Nasdaq earnings calendar for a date range",
    arguments=(
        CliArgument("--start", help="ISO start date YYYY-MM-DD"),
        CliArgument("--end", help="ISO end date YYYY-MM-DD"),
        CliArgument("--days-ahead", kind=int, help="Days after start (max 30)"),
        CliArgument("--symbol", help="Optional ticker filter (e.g. NVDA)"),
        CliArgument("--limit", kind=int, help="Maximum rows (default 500, max 5000)"),
    ),
)
def mkt_calendar_earnings_cli(ctx: CliContext, args) -> CliResult:
    return _cli.earnings(ctx, args)


@plugin.cli_command(
    "mkt-calendar dividends",
    "Nasdaq dividend calendar for a date range (yield via per-symbol lookup)",
    arguments=(
        CliArgument("--start", help="ISO start date YYYY-MM-DD"),
        CliArgument("--end", help="ISO end date YYYY-MM-DD"),
        CliArgument("--days-ahead", kind=int, help="Days after start (max 30)"),
        CliArgument("--symbol", help="Optional ticker filter (e.g. JOUT)"),
        CliArgument("--limit", kind=int, help="Maximum rows (default 500, max 5000)"),
        CliArgument("--no-yield", flag=True, help="Skip the per-symbol yield lookups"),
    ),
)
def mkt_calendar_dividends_cli(ctx: CliContext, args) -> CliResult:
    return _cli.dividends(ctx, args)


@plugin.cli_command(
    "mkt-calendar reminders",
    "List, create or delete one-shot Eva cron reminders",
    arguments=(
        CliArgument(
            "action",
            choices=("list", "create", "delete"),
            default="list",
            optional=True,
            help="Action: list (default), create or delete",
        ),
        CliArgument("--kind", choices=("fomc", "earnings", "custom"), help="Reminder kind for create"),
        CliArgument("--symbol", help="Ticker symbol for kind=earnings"),
        CliArgument("--date", help="ISO date YYYY-MM-DD (custom required; optional for fomc/earnings)"),
        CliArgument("--time", help="Reminder time HH:MM (24h) in reminder_timezone"),
        CliArgument("--title", help="Reminder title for kind=custom"),
        CliArgument("--minutes-before", kind=int, help="Lead time in minutes before the event anchor"),
        CliArgument("--id", help="Cron job id (or unique prefix) of the reminder to delete"),
        CliArgument("--deliver", help="Eva cron delivery target (e.g. telegram, discord, local)"),
        CliArgument("--days-ahead", kind=int, help="Earnings lookup window in days (default 30, max 31)"),
    ),
)
def mkt_calendar_reminders_cli(ctx: CliContext, args) -> CliResult:
    return _cli.reminders(ctx, args)


__all__ = [
    "AgendaParams",
    "DividendsParams",
    "EarningsParams",
    "FomcParams",
    "ReleasesParams",
    "RemindersParams",
    "TOOLSET",
    "ToolError",
    "ToolParams",
    "calendar_agenda",
    "calendar_dividends",
    "calendar_earnings",
    "calendar_fomc",
    "calendar_releases",
    "calendar_reminders",
    "mkt_calendar",
    "mkt_calendar_agenda_cli",
    "mkt_calendar_dividends_cli",
    "mkt_calendar_earnings_cli",
    "mkt_calendar_fomc_cli",
    "mkt_calendar_releases_cli",
    "mkt_calendar_reminders_cli",
    "plugin",
]
