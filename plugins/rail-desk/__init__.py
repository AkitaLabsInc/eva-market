"""Rail Desk for Eva — rail and transit alerts, arrivals and train boards.

Tools (toolset ``rail-desk``):
- ``rail_status``   verified rail sources, optional TfL app_key configuration and limits
- ``rail_alerts``   TfL line status/disruptions (keyless) or MTA service alerts (keyless JSON)
- ``rail_arrivals`` TfL stop arrivals by NaPTAN stop id (keyless)
- ``rail_trains``   Amtraker v3 active train positions (keyless, third-party community)

TfL and MTA are keyless; TfL accepts an optional free app_key (tfl_app_key /
TFL_APP_KEY) that is never echoed. Amtraker is a community service requiring
attribution to amtraker.com. VIA Rail (GTFS only) and 511 SF Bay (key required,
unverified) are link-only/not implemented. HTTPS only, fixed URLs, timeouts,
urlencode, 4 MB body cap; no telemetry or subprocesses.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    AlertsParams,
    ArrivalsParams,
    TrainsParams,
    handle_alerts,
    handle_arrivals,
    handle_status,
    handle_trains,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "rail-desk"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚆",
    summary="Rail Desk sources, coverage, optional key and limits",
)
def rail_status(ctx: ToolCall) -> object:
    """Summarize rail-desk sources, coverage, optional key configuration and limits.

    No network request. Returns {ok, plugin, version, sources, timeout_seconds,
    limits, attribution, verified, verified_notes, notes}. sources.tfl reports
    configured/key_source for the optional app_key (never the key); sources.mta
    and sources.amtraker are keyless; sources.via_rail is link-only (GTFS only)
    and sources.sf511 is skipped (needs a key, unverified).
    """
    return handle_status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚧",
    summary="TfL line alerts or MTA service alerts",
)
def rail_alerts(ctx: ToolCall, args: AlertsParams) -> object:
    """Fetch rail alerts for TfL (default) or MTA.

    `network='tfl'` (or alias 'london') calls the TfL Unified API line status
    endpoint for all four modes (tube, dlr, overground, elizabeth-line) or a
    single `line` id; Good Service rows are omitted unless
    `include_good_service=true`. `network='mta'` reads the MTA all-alerts JSON
    flavor of GTFS-RT (subway, bus, LIRR, Metro-North), optionally filtered by
    `line` route id. `limit` is 1-50 (default 25).

    Returns {ok, network, line, limit, count, alerts, source, fetched_at,
    attribution, notes} (TfL adds lines_scanned/include_good_service; MTA adds
    entities_scanned). Each row is {line_id, line_name, mode, status_code,
    status_severity, description, reason, valid_from, valid_to, url} plus
    alert_id/routes/agencies for MTA rows.
    """
    return handle_alerts(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚉",
    summary="TfL stop arrivals board",
)
def rail_arrivals(ctx: ToolCall, args: ArrivalsParams) -> object:
    """Fetch upcoming TfL arrivals for a NaPTAN stop id.

    `stop_id` is a TfL NaPTAN id such as '940GZZLUVIC' (Victoria Underground
    Station). `line` optionally filters by line id or line name. `limit` is
    1-20 (default 10). Results are sorted by time to station.

    Returns {ok, stop_id, line, limit, count, arrivals, source, fetched_at,
    attribution, notes}; each arrival is {line, towards, destination_name,
    expected_arrival, time_to_station_min, platform} plus line_id/station_name/mode.
    """
    return handle_arrivals(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚄",
    summary="Active train positions via Amtraker",
)
def rail_trains(ctx: ToolCall, args: TrainsParams) -> object:
    """Fetch active North American train positions from Amtraker v3.

    `provider` is 'amtraker' (the only implemented provider). `train_num`
    optionally filters by train number or train id (e.g. '1' or '1-2').
    `limit` is 1-25 (default 10). Amtraker is a third-party community service
    (Amtrak, Brightline and VIA Rail per its docs), not official operator data;
    attribution/link back to https://amtraker.com is required.

    Returns {ok, provider, train_num, limit, scanned, count, trains, source,
    attribution, fetched_at, notes}; each train is {train_num, route_name, lat,
    lon, speed, status, last_updated} plus train_id/provider/origin/destination.
    `speed` is Amtraker's `velocity` value (units not documented in its API).
    """
    return handle_trains(ctx.services, args)


__all__ = [
    "AlertsParams",
    "ArrivalsParams",
    "TOOLSET",
    "TrainsParams",
    "plugin",
    "rail_alerts",
    "rail_arrivals",
    "rail_status",
    "rail_trains",
]
