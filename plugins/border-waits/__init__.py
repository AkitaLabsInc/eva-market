"""Border Waits for Eva — official US CBP and CBSA border wait times, keyless.

Tools (toolset ``border``):
- ``border_crossings``  list CBP ports (into the US) and CBSA customs offices (into Canada)
- ``border_waits``      wait time for one named crossing, vehicle group and lane
- ``border_summary``    delay counts, bands, averages and worst crossings per direction

CLI: ``eva border-waits crossings | waits DIRECTION CROSSING | summary``.

Two official, keyless feeds are read over HTTPS and cached briefly in profile state:
``bwt.cbp.gov`` (US CBP, travel **into the United States**, Canadian and Mexican borders) and
``www.cbsa-asfc.gc.ca`` (CBSA, travel **into Canada**, travellers and commercial flows; no
pedestrian lanes). Timestamps stay in the agencies' published local port time; a UTC instant
is added only when the feed publishes a zone abbreviation.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .service import DEFAULT_LIMIT, MAX_LIMIT, MAX_TOP
from .tools import CrossingsParams, SummaryParams, WaitsParams

plugin = Plugin()

TOOLSET = "border"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🛂",
    summary="List border crossings from US CBP and CBSA feeds",
)
def border_crossings(ctx: ToolCall, args: CrossingsParams) -> object:
    """List border crossings known to the two official feeds.

    `direction='into-us'` lists US CBP ports of entry on the Canadian and Mexican borders
    (the CBP feed, whose wait times describe travel into the United States);
    `direction='into-canada'` lists CBSA customs offices on the Canadian border (whose wait
    times describe travel into Canada); `direction='both'` (default) returns both. `border`
    filters the CBP list to 'canada' or 'mexico' (CBSA crossings are always Canadian).
    `query` ranks crossings by name match — port, crossing, bridge, city or CBSA location.

    Returns {count, total, crossings, sources}: `count` rows returned, `total` matched before
    `limit` (1-500, default 200), and `sources` with per-direction fetch metadata
    {source, cached, stale, fetched_at, cache_age_seconds, error?}. Each crossing is
    {id, direction, source, border, port, crossing, name, location, hours, port_status,
    vehicles, updated_text, updated_utc}. `port_status` and `hours` are null where the feed
    does not publish them (CBSA); `updated_utc` is null unless the feed printed a zone
    abbreviation. Names are unique within a direction; a query that matches several
    crossings returns them all in ranked order rather than picking one.
    """
    return _tools.handle_crossings(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⏱️",
    summary="Wait time for one border crossing",
)
def border_waits(ctx: ToolCall, args: WaitsParams) -> object:
    """Return the published wait time for one named crossing, vehicle group and lane.

    `direction='into-us'` reads the US CBP feed: entering the United States from Canada or
    Mexico. `direction='into-canada'` reads the CBSA feed: entering Canada at a Canadian
    border crossing (travellers and commercial only — there are no pedestrian lane readings
    for into-canada). `crossing` may be a bridge, port, customs office or city name; a name
    shared by several crossings (e.g. 'Blaine', 'Buffalo', 'Detroit') returns an error that
    lists the candidates, and an unknown name returns an error with the closest known names.

    `vehicle` is 'passenger' (default), 'commercial' or 'pedestrian'. `lane` is 'standard'
    (general-purpose lanes, default), 'nexus' (CBP passenger NEXUS/SENTRI lanes), 'fast'
    (CBP commercial FAST lanes), 'ready' (CBP ready lanes) or 'all' (every lane of the
    vehicle group). CBP lane data is per crossing; CBSA has one reading per flow, so only
    'standard'/'all' apply there.

    Returns the crossing identity {direction, source, source_label, id, name, port, crossing,
    border, location, vehicle, lane}, the selected reading {status, raw_status,
    delay_minutes, delay_text, lanes_open, maximum_lanes, update_time}, publication times
    {updated_text, updated_local, updated_utc}, feed context {port_status, hours}, every lane
    of that vehicle group under `lanes` [{lane, status, delay_minutes, delay_text,
    lanes_open, maximum_lanes, update_time}], and cache metadata {fetched_at,
    cache_age_seconds, stale, cache_error?}.

    `status` is one of: no_delay (0 min), delay (see delay_minutes), closed (lanes closed),
    not_applicable (the feed marks the lane N/A), no_data (update pending or not reported).
    `delay_minutes` is null unless status is no_delay or delay. `updated_utc` is derived from
    the feed's zone abbreviation and is null when the feed prints none; `updated_text` is
    always the agency's own local timestamp. When `stale` is true the live refresh failed and
    the last cached reading is being shown (cache_error explains why).
    """
    return _tools.handle_waits(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📊",
    summary="Summarize border delays by direction",
)
def border_summary(ctx: ToolCall, args: SummaryParams) -> object:
    """Summarize wait times per direction from the official feeds.

    For each requested direction (`'into-us'`, `'into-canada'` or `'both'`) and the chosen
    `vehicle` and `lane`, counts crossings and the selected lane's status: crossings (total),
    with_lane, reporting (a numeric delay was published), no_delay, delayed, closed,
    not_applicable and no_data. Numeric delays are bucketed into `bands` with thresholds
    {minor: 15, moderate: 30, major: 60}: 0 = no delay, 1-14 minor, 15-29 moderate, 30-59
    major, 60+ severe. Also reports average_delay_minutes, max_delay_minutes and the `top`
    worst crossings (default 5), and for into-us with border='all' a per-border digest under
    by_border {canada|mexico: {crossings, with_lane, reporting, average_delay_minutes,
    max_delay_minutes}}.

    `border` filters the CBP feed ('canada', 'mexico', 'all') and has no effect on CBSA.
    A direction whose feed could not be fetched is reported as a tool error; a failed refresh
    with cached data behind it is served as stale with `stale: true` and `cache_error`.
    """
    return _tools.handle_summary(ctx.services, args)


# ── CLI: eva border-waits crossings | waits | summary ─────────────────────────


@plugin.cli_command("border-waits", "Border wait times from US CBP and CBSA feeds")
def border_waits(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "border-waits crossings",
    "List border crossings (CBP ports into the US, CBSA offices into Canada)",
    arguments=(
        CliArgument(
            "--direction",
            help="into-us, into-canada or both",
            choices=("into-us", "into-canada", "both"),
            default="both",
        ),
        CliArgument(
            "--border",
            help="Filter the CBP list by border (canada, mexico or all)",
            choices=("canada", "mexico", "all"),
            default="all",
        ),
        CliArgument("--query", help="Name filter (port, bridge, city or location)"),
        CliArgument("--limit", kind=int, help=f"Maximum rows (1-{MAX_LIMIT}, default {DEFAULT_LIMIT})",
                    default=DEFAULT_LIMIT),
        CliArgument("--refresh", flag=True, help="Bypass the cached feed and fetch now"),
        CliArgument("--json", flag=True, help="Print JSON instead of a table"),
    ),
)
def border_waits_crossings(ctx: CliContext, args) -> CliResult:
    return _cli.crossings(ctx, args)


@plugin.cli_command(
    "border-waits waits",
    "Wait time for one named crossing, vehicle group and lane",
    arguments=(
        CliArgument("direction", help="Direction: into-us or into-canada",
                    choices=("into-us", "into-canada")),
        CliArgument("crossing", help="Crossing, bridge, port or customs-office name"),
        CliArgument(
            "--vehicle",
            help="passenger, commercial or pedestrian",
            choices=("passenger", "commercial", "pedestrian"),
            default="passenger",
        ),
        CliArgument(
            "--lane",
            help="standard, nexus, fast, ready or all",
            choices=("standard", "nexus", "fast", "ready", "all"),
            default="standard",
        ),
        CliArgument("--refresh", flag=True, help="Bypass the cached feed and fetch now"),
        CliArgument("--json", flag=True, help="Print JSON instead of text"),
    ),
)
def border_waits_waits(ctx: CliContext, args) -> CliResult:
    return _cli.waits(ctx, args)


@plugin.cli_command(
    "border-waits summary",
    "Counts, delay bands and worst crossings per direction",
    arguments=(
        CliArgument(
            "--direction",
            help="into-us, into-canada or both",
            choices=("into-us", "into-canada", "both"),
            default="both",
        ),
        CliArgument(
            "--border",
            help="Filter the CBP list by border (canada, mexico or all)",
            choices=("canada", "mexico", "all"),
            default="all",
        ),
        CliArgument(
            "--vehicle",
            help="passenger, commercial or pedestrian",
            choices=("passenger", "commercial", "pedestrian"),
            default="passenger",
        ),
        CliArgument(
            "--lane",
            help="standard, nexus, fast or ready",
            choices=("standard", "nexus", "fast", "ready"),
            default="standard",
        ),
        CliArgument("--top", kind=int, help=f"Worst crossings to list (1-{MAX_TOP}, default 5)",
                    default=5),
        CliArgument("--refresh", flag=True, help="Bypass the cached feed and fetch now"),
        CliArgument("--json", flag=True, help="Print JSON instead of text"),
    ),
)
def border_waits_summary(ctx: CliContext, args) -> CliResult:
    return _cli.summary(ctx, args)


__all__ = [
    "CrossingsParams",
    "SummaryParams",
    "TOOLSET",
    "WaitsParams",
    "border_crossings",
    "border_summary",
    "border_waits",
    "border_waits_crossings",
    "border_waits_summary",
    "border_waits_waits",
    "plugin",
]
