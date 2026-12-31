"""Macro Data for Eva — keyless US Treasury yield curve plus optional-key FRED macro series.

Tools (toolset ``macro``):
- ``macro_yield_curve``   latest or dated US Treasury par yield curve with 10y-2y / 10y-3m spreads
- ``macro_series``        FRED observations by series ID or friendly name (date range, frequency)
- ``macro_series_search`` FRED series search by text
- ``macro_dashboard``     recession-watch snapshot: inversion flags, unemployment + Sahm-style
                          check, claims trend, CPI/PCE YoY, payrolls and policy rate

CLI: ``eva macro yield-curve | dashboard | series``.

Treasury data (home.treasury.gov) needs no key. FRED (api.stlouisfed.org) uses the free
key in ``EVA_FINANCE_FRED_API_KEY``, read through Eva's profile secrets with a process
environment fallback. All HTTP goes through ``services.http.request``; responses are
cached in SQLite under ``services.data_dir``. Stdlib only. Not investment advice.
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
from .tools import DashboardParams, SeriesParams, SeriesSearchParams, YieldCurveParams

plugin = Plugin()

TOOLSET = "macro"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📉",
    summary="US Treasury yield curve, spreads and inversion flags",
)
def macro_yield_curve(ctx: ToolCall, args: YieldCurveParams) -> object:
    """Return the US Treasury daily par yield curve — latest, or the curve published on or
    before a given date. Keyless; no API key needed.

    `date` is an optional ISO date YYYY-MM-DD (not in the future). Omit it (or pass
    'latest') for the newest published curve. Weekends and holidays have no published
    curve: the result then shows the most recent prior business day, with `as_of` set to
    that day, `requested_date` set to the date you asked for, `exact_match` false and an
    explanatory note. Maturities are standard Treasury par yields in percent: 1m, 1.5m, 2m,
    3m, 4m, 6m, 1y, 2y, 3y, 5y, 7y, 10y, 20y, 30y (null where Treasury did not publish
    one). `spreads` gives 10y_2y and 10y_3m in percentage points, each with `value` and
    `inverted` (value < 0); `inversion_flag` is true when either spread is negative.
    Source is the U.S. Department of the Treasury Daily Treasury Par Yield Curve Rates,
    published once per business day, so `delay` is 'eod'. `as_of` is the curve's
    observation date and `fetched_at` the UTC time this result was assembled. This is
    descriptive public data, not investment advice."""

    return _tools.handle_yield_curve(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📊",
    summary="FRED macro series observations by ID or friendly name",
)
def macro_series(ctx: ToolCall, args: SeriesParams) -> object:
    """Fetch FRED observations for one macro series. Requires EVA_FINANCE_FRED_API_KEY
    (a free key from https://fred.stlouisfed.org/docs/api/api_key.html); when it is not
    configured the tool returns a clear tool error naming that env var — it never fakes
    data. Treasury yield-curve data works without a key via macro_yield_curve.

    `series` accepts any FRED series ID (e.g. UNRATE, DGS10, T10Y2Y, MORTGAGE30US) or a
    friendly name: cpi -> CPIAUCSL, core_pce / pce -> PCEPILFE, unemployment -> UNRATE,
    payrolls -> PAYEMS, claims -> ICSA, fed_funds / policy_rate -> DFF, 10y_treasury ->
    DGS10, real_gdp -> GDPC1. Friendly names are case-insensitive and accept spaces
    ('core pce', '10 year treasury').

    Optional `start` and `end` are ISO dates YYYY-MM-DD; optional `frequency` resamples
    to d/w/m/q/sa/a (daily/weekly/monthly/quarterly/semiannual/annual) with
    `aggregation` avg, sum or eop (defaults: rates avg, claims sum, levels/indexes eop).
    `limit` caps observations (default 120, max 5000). Without `start`, the most recent
    `limit` observations are returned; observations are always sorted ascending by date.
    Result: {series_id, name, units, frequency, aggregation, observations: [{date, value}],
    count, missing_values, observation_range, requested_range, source: 'fred',
    fetched_at, notes}. FRED's missing marker '.' is returned as null; values are as
    published by FRED (not seasonally adjusted unless the series is). Not investment
    advice."""

    return _tools.handle_series(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔎",
    summary="Search FRED series by text",
)
def macro_series_search(ctx: ToolCall, args: SeriesSearchParams) -> object:
    """Search FRED series titles for a phrase (e.g. 'consumer price index', 'initial
    claims', 'unemployment rate'). Requires EVA_FINANCE_FRED_API_KEY; when the key is
    missing the tool returns a clear tool error naming the env var.

    Returns {query, count, returned, results: [...], source: 'fred', fetched_at} where
    count is FRED's total match count and each result has {series_id, title, units,
    frequency, seasonal_adjustment, observation_start, observation_end, last_updated,
    popularity}. Use a result's series_id with macro_series. `limit` is 1-50 (default
    10). Not investment advice."""

    return _tools.handle_series_search(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏛️",
    summary="Recession-watch snapshot from yield spreads, labour and inflation",
)
def macro_dashboard(ctx: ToolCall, args: DashboardParams) -> object:
    """Build a recession-watch snapshot from real published series. No arguments.

    Treasury (keyless): latest yield curve with 10y-2y and 10y-3m spreads and inversion
    flags. FRED (only when EVA_FINANCE_FRED_API_KEY is configured; otherwise those
    sections are returned as status 'unavailable' with reason 'missing_api_key', never
    fabricated):
    - unemployment: UNRATE latest, 1m/3m/12m changes, trend (3m change >= +0.1 pp rising,
      <= -0.1 pp falling, else stable), and a Sahm-rule-style check = current 3-month
      average minus the minimum of the prior 12 three-month averages; status 'ok' with
      triggered (gap >= threshold, default 0.50 pp) only with enough history (15 monthly
      observations), else status 'insufficient_history'.
    - claims: ICSA latest, 4-week average vs previous 4-week average, percent change and
      trend (>= +5% rising, <= -5% falling, else stable).
    - payrolls: PAYEMS latest month-over-month change in thousands of persons.
    - inflation: CPIAUCSL (CPI) and PCEPILFE (core PCE) YoY (same calendar month a year
      earlier) and MoM percent changes; status 'insufficient_history' until 13 monthly
      observations are available.
    - policy_rate: DFF effective federal funds rate latest.

    Result sections each carry status ('ok', 'unavailable', 'insufficient_history') and a
    series_id; `recession_watch` lists the evaluated signals with triggered true/false or
    null, plus flagged/evaluated counts. If every source fails the tool returns a
    ToolError; if only one source fails the rest of the dashboard is still returned with
    the failed sections marked unavailable. The snapshot is descriptive, not a forecast,
    and is not investment advice."""

    return _tools.handle_dashboard(ctx.services, args)


# ── CLI: eva macro yield-curve | dashboard | series ───────────────────────────


@plugin.cli_command("macro", "Macro data: yield curve, recession-watch dashboard, FRED series")
def macro(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "macro yield-curve",
    "US Treasury par yield curve, 10y-2y and 10y-3m spreads (no key needed)",
    arguments=(
        CliArgument(
            "--date",
            help="ISO date YYYY-MM-DD to show the curve published on or before that day",
        ),
    ),
)
def macro_yield_curve_cli(ctx: CliContext, args) -> CliResult:
    return _cli.yield_curve(ctx, args)


@plugin.cli_command(
    "macro dashboard",
    "Recession-watch snapshot: yield spreads, unemployment/Sahm, claims, CPI/PCE",
)
def macro_dashboard_cli(ctx: CliContext, args) -> CliResult:
    return _cli.dashboard(ctx, args)


@plugin.cli_command(
    "macro series",
    "FRED series observations by series ID or friendly name (needs a FRED key)",
    arguments=(
        CliArgument("series", help="FRED series ID or friendly name (cpi, unemployment, ...)"),
        CliArgument("--start", help="ISO start date YYYY-MM-DD"),
        CliArgument("--end", help="ISO end date YYYY-MM-DD"),
        CliArgument("--frequency", help="Resample frequency: d, w, m, q, sa, a"),
        CliArgument("--aggregation", help="Aggregation when resampling: avg, sum, eop"),
        CliArgument("--limit", kind=int, help="Maximum observations to fetch (default 120)"),
    ),
)
def macro_series_cli(ctx: CliContext, args) -> CliResult:
    return _cli.series(ctx, args)


__all__ = [
    "DashboardParams",
    "SeriesParams",
    "SeriesSearchParams",
    "TOOLSET",
    "ToolError",
    "ToolParams",
    "YieldCurveParams",
    "macro",
    "macro_dashboard",
    "macro_dashboard_cli",
    "macro_series",
    "macro_series_cli",
    "macro_series_search",
    "macro_yield_curve",
    "macro_yield_curve_cli",
    "plugin",
]
