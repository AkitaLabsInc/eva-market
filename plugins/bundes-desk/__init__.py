"""Bundes Desk for Eva — German public data: holidays, Autobahn, DWD warnings.

Tools (toolset ``bundes-desk``):
- ``bundes_status``     verified sources, limits and notes (no network)
- ``bundes_holidays``   German public holidays by year and optional state (feiertage-api.de)
- ``bundes_autobahn``   Autobahn roadworks, warnings, closures, webcams, charging (Autobahn App API)
- ``bundes_warnings``   current DWD weather warnings (DWD warnings.json, JSONP wrapper stripped)

All sources are keyless. HTTPS only, fixed base URLs, timeouts, 4 MB body cap, no
redirects; no cache, telemetry or subprocesses.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    AutobahnParams,
    HolidaysParams,
    WarningsParams,
    handle_autobahn,
    handle_holidays,
    handle_status,
    handle_warnings,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "bundes-desk"


@plugin.tool(toolset=TOOLSET, emoji="🇩🇪", summary="Bundes Desk sources, limits and notes")
def bundes_status(ctx: ToolCall) -> object:
    """Summarize the bundes-desk sources, coverage, state codes and safety limits.

    No network request is made. Returns {ok, plugin, version, sources, coverage, tools,
    settings, limits, state_codes, dwd_level_legend, notes}. `sources.feiertage`,
    `sources.autobahn` and `sources.dwd` carry verified flags and notes from live probes on
    2027-01-02; DWD is a JSONP endpoint and is marked format=jsonp.
    """
    return handle_status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📅", summary="German public holidays by year/state")
def bundes_holidays(ctx: ToolCall, args: HolidaysParams) -> object:
    """List German public holidays for a year, nationwide or for one federal state.

    `year` is 2020-2035. `state` is an optional two-letter code (BW, BY, BE, BB, HB, HH,
    HE, MV, NI, NW, RP, SL, SN, ST, SH, TH); omit it for nationwide (NATIONAL) holidays
    only. feiertage-api.de is a free community service based on Wikipedia's German
    holiday table, not an official government API.

    Returns {year, state, state_name, scope, count, holidays, source, source_url,
    fetched_at, notes}. Each holiday is {date, name, state, note?} sorted by date.
    """
    return handle_holidays(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🛣️", summary="Autobahn roadworks, warnings, closures, webcams, charging")
def bundes_autobahn(ctx: ToolCall, args: AutobahnParams) -> object:
    """Read live Autobahn data for one road from the Autobahn App API.

    `road` is an Autobahn id like 'A1', 'A3', 'A7', 'A99' (validated against the live
    road list). `service` is roadworks (default), warnings (traffic warnings), closures,
    webcams or charging (electric charging stations). `limit` is 1-25 (default 10).
    The live API serves warnings/closures/webcams on singular service paths; the plugin
    uses the verified paths. Empty lists are normal (no entries reported).

    Returns {road, service, service_path, count, total, truncated, items, source,
    source_url, fetched_at, notes}. Each item is {id, road, service, title, subtitle,
    description, start, end, lat, lon, is_blocked, future, display_type, ...}; webcam
    rows may include image_url/link_url/operator (links only) and warning rows add
    traffic_type/average_speed/delay_minutes/data_source.
    """
    return handle_autobahn(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⚠️", summary="Current DWD weather warnings")
def bundes_warnings(ctx: ToolCall, args: WarningsParams) -> object:
    """List current official DWD weather warnings, optionally filtered to one state.

    `state` is an optional two-letter state code (BW, BY, BE, BB, HB, HH, HE, MV, NI, NW,
    RP, SL, SN, ST, SH, TH); omit for all of Germany. `limit` is 1-25 (default 10).
    The DWD warnings.json endpoint is JSONP (warnWetter.loadWarnings({...})); the plugin
    strips the wrapper and parses the JSON payload. DWD warnings are informational and
    not a safety guarantee.

    Returns {state, state_name, count, matched, total, truncated, warnings, issued,
    copyright, source, source_url, fetched_at, notes}. Each warning is {state,
    state_short, state_code, region, event, headline, description, instruction, level,
    type, start, end, advance, altitude_start, altitude_end, source}; DWD state codes
    NS/NRW/SA are mapped to NI/NW/ST in state_code.
    """
    return handle_warnings(ctx.services, args)


__all__ = [
    "AutobahnParams",
    "HolidaysParams",
    "TOOLSET",
    "WarningsParams",
    "bundes_autobahn",
    "bundes_holidays",
    "bundes_status",
    "bundes_warnings",
    "plugin",
]
