"""FX Desk for Eva — keyless reference exchange rates via the Frankfurter API v2.

Tools (toolset ``fx``):
- ``fx_status``   source, provider, coverage, limits and caveats (no network)
- ``fx_rates``    latest reference rates for a base currency
- ``fx_convert``  convert an amount between two currencies (rounded to 2 decimals)
- ``fx_history``  daily reference-rate points for one pair (max 90 calendar days)

CLI: ``eva fx status | rates | convert | history``.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ConvertParams, HistoryParams, RatesParams

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "fx"


@plugin.tool(
    toolset=TOOLSET,
    emoji="💱",
    summary="Show FX desk source and coverage",
)
def fx_status(ctx: ToolCall) -> object:
    """Report Frankfurter v2 source, provider, coverage, limits, caveats and probe notes.

    No network request. Returns {ok, plugin, keyless, provider, source, api_base,
    docs_url, default_base, timeout_seconds, coverage, limits, sources, caveats,
    verified, verified_notes, notes}. By default provider=ecb pins
    providers=ecb on Frankfurter v2 so rates are ECB reference rates (30 active
    currencies, working days only, no weekend/holiday updates); provider=blend
    opts into Frankfurter's blended rates (219 currencies + 39 assets from 138
    providers). Reference rates are not transaction rates: verify material
    amounts with your bank.
    """
    return _tools.handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📈",
    summary="Fetch latest reference exchange rates",
)
def fx_rates(ctx: ToolCall, args: RatesParams) -> object:
    """Fetch the latest reference rates for a base currency.

    `base` is an optional 3-letter currency code (default: the plugin's
    default_base setting, usually USD). `symbols` is an optional comma-separated
    string or list of target codes (max 30); omit it for all currencies the
    provider quotes. Codes are validated against ^[A-Za-z]{3}$ and upper-cased.
    Returns {ok, service, base, date, rates:{CODE: number}, count, provider,
    source, request_url}. Unknown or unquoted codes return a tool error with
    reason not_found; malformed codes return reason invalid_currency. With
    provider=ecb (default) the date is the latest ECB working day (e.g.
    2026-12-31 when queried on 2027-01-02).
    """
    return _tools.handle_rates(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🧮",
    summary="Convert an amount between currencies",
)
def fx_convert(ctx: ToolCall, args: ConvertParams) -> object:
    """Convert an amount with the latest reference rate, rounded to 2 decimals.

    `amount` must be greater than 0; `from` and `to` are 3-letter currency codes
    (validated and upper-cased). Returns {ok, service, amount, from, to, result,
    rate, date, provider, source, request_url, note}. Same-currency conversion
    returns the identity rate 1. Unknown or unquoted codes return a tool error
    with reason not_found; malformed codes return reason invalid_currency.
    """
    return _tools.handle_convert(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗓️",
    summary="Fetch a daily exchange-rate history",
)
def fx_history(ctx: ToolCall, args: HistoryParams) -> object:
    """Fetch daily reference-rate points for one currency pair over a date range.

    `from` and `to` are 3-letter currency codes and must differ; `start_date`
    and `end_date` are YYYY-MM-DD inclusive and may cover at most 90 calendar
    days. Returns {ok, service, base, target, start, end, count, points:
    [{date, rate}], provider, source, request_url, note?}. Points are sorted
    and filtered to the requested range; ECB (default) publishes on working
    days only, so weekends, holidays and unsupported dates are omitted (an
    empty range returns count=0 with a note). Errors: invalid_currency,
    invalid_pair, invalid_date, invalid_date_range, not_found.
    """
    return _tools.handle_history(ctx.services, args)


__all__ = [
    "ConvertParams",
    "HistoryParams",
    "RatesParams",
    "TOOLSET",
    "fx_convert",
    "fx_history",
    "fx_rates",
    "fx_status",
    "plugin",
]
