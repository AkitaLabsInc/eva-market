"""Traffic for Eva — Ontario 511 incidents, construction, road conditions and alerts.

Tools (toolset ``traffic``):

- ``traffic_events``        active incidents and incident closures
- ``traffic_construction``  current roadwork notices and construction projects
- ``traffic_conditions``    road and visibility conditions by highway
- ``traffic_alerts``        site-wide Ontario 511 alerts and emergency banner

CLI: ``eva traffic events | construction | conditions | alerts``.

Data comes from Ontario 511 (``https://511on.ca``): the keyless paged
``List/GetData/<Layer>`` JSON layers and the keyless ``/Alert/GetUpdatedAlerts`` /
``/Alert/GetEmergencyAlert`` endpoints, or the documented developer API
(``/api/v2/get/event``, ``/api/v2/get/constructionprojects``,
``/api/v3/get/roadconditions``, ``/api/v2/get/alerts``) when the optional
``ONTARIO_511_API_KEY`` is set. Every result carries the required Ontario 511
attribution; no logo is used or bundled.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .service import (
    DEFAULT_LIMIT,
    EVENT_KINDS,
    CONSTRUCTION_KINDS,
)
from .tools import (
    TrafficAlertsParams,
    TrafficConditionsParams,
    TrafficConstructionParams,
    TrafficEventsParams,
)

plugin = Plugin()

TOOLSET = "traffic"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚧",
    summary="Active Ontario 511 incidents and incident closures",
)
def traffic_events(ctx: ToolCall, args: TrafficEventsParams) -> object:
    """Active traffic incidents and incident closures on Ontario 511.

    Reads the keyless public ``traffic`` layer (``POST https://511on.ca/List/GetData/traffic``
    — the incidents text report; it serves both Incidents and Incident Closure rows) or,
    when ``ONTARIO_511_API_KEY`` is configured, ``/api/v2/get/event`` with roadwork rows
    excluded. Filters combine with AND: `highway` matches the roadway (the Highway/Hwy
    prefix is ignored on both sides and numeric fragments match exactly, so '401' matches
    'HWY 401' but '17' never matches '17A'); `region` is one of Central, Eastern,
    Northeastern, Northwestern or Southwestern; `kind` picks 'all' (default), 'incidents'
    or 'closures'; `query` is free text matched across description, roadway, location,
    type, source, region and comment. `limit` (1-200, default 25) and `offset` page
    through matches; `refresh` bypasses the cached feed.

    Returns {attribution, feed, total, count, offset, limit, events}. `total` counts all
    matching events before limit/offset; `count` is len(events). `feed` is {source
    ('public_list' or 'api_v2'), fetched_at, cache_age_seconds, cached, stale,
    cache_error, notice, record_count, skipped_records}. Each event is {id, kind
    ('incident' or 'closure'), type, layer, roadway, direction, description, region,
    source, source_id, start, end, last_updated, is_full_closure, severity,
    event_subtype, lanes, location_description, detour_description, recurrence,
    comment, restrictions}. Timestamps are ISO 8601 UTC (the public feed's Ontario-local
    '27-1-1 4:56 PM' strings are converted to UTC); `restrictions` is null unless the
    feed publishes width/height/under-clearance/length/weight limits.

    Notes: `is_full_closure` is the feed's own boolean and is often false even when the
    description says 'All lanes closed' — read `description` rather than trusting the
    flag. Incidents are cached for cache_ttl_seconds (default 120 s); a failed refresh
    serves the cached list marked stale with `cache_error`. Source: Ontario 511
    (https://511on.ca), Open Government Licence - Ontario."""
    return _tools.handle_events(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🛠️",
    summary="Ontario 511 roadwork and construction projects",
)
def traffic_construction(ctx: ToolCall, args: TrafficConstructionParams) -> object:
    """Roadwork notices and construction projects on Ontario 511.

    Reads the keyless public layers ``Roadwork`` (current roadwork notices: Roadwork,
    Future Roadwork and Roadwork Closure) and ``ConstructionProjects``, or with
    ``ONTARIO_511_API_KEY`` the developer API's ``/api/v2/get/event`` (roadwork rows) and
    ``/api/v2/get/constructionprojects``. `kind` selects 'roadwork' (default; the Roadwork
    layer), 'projects' (the ConstructionProjects layer) or 'all' (both); the other
    filters (highway, region, query, limit, offset, refresh) work the same way as
    traffic_events, except `query` is matched across description, roadway, location,
    type, lanes, contract id, city, source and region.

    Returns {attribution, feed, total, count, offset, limit, construction}. Each record
    is {id, kind ('roadwork' or 'project'), type, layer, roadway, direction, description,
    region, source, source_id, start, end, last_updated, is_full_closure, severity,
    lanes, location_description, detour_description, recurrence, comment, restrictions,
    contract_id, city}. Timestamps are ISO 8601 UTC; `contract_id` and `city` are null
    for developer-API records, which do not publish them. Construction rows are cached
    for cache_ttl_seconds (default 120 s). Source: Ontario 511 (https://511on.ca), Open
    Government Licence - Ontario."""
    return _tools.handle_construction(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌨️",
    summary="Ontario 511 road and visibility conditions by highway",
)
def traffic_conditions(ctx: ToolCall, args: TrafficConditionsParams) -> object:
    """Ontario 511 road and visibility conditions by highway.

    Reads the keyless public ``RoadConditions`` layer (or ``/api/v3/get/roadconditions``
    when ``ONTARIO_511_API_KEY`` is set). Ontario publishes these as winter-season
    observations from MTO maintenance contractors, keyed by patrol area and highway:
    `highway` matches the roadway number/name ('401', 'Highway 17', '599', '7057
    (Willard Lake Rd)'), `region` filters Central/Eastern/Northeastern/Northwestern/
    Southwestern, `condition` requires every word to appear in the reported condition
    text (primary + secondary), and `query` ranks free text. `limit` (1-200, default 25)
    and `offset` page results; `refresh` bypasses the cache.

    Returns {attribution, feed, total, count, offset, limit, conditions}. Each row is
    {id, roadway, description, condition, secondary_conditions, visibility, drifting,
    region, area, stale, last_updated}. `condition` is the primary condition (e.g.
    'Bare and dry road', 'Snow packed', 'No Report'); `secondary_conditions` lists any
    additional published conditions; `stale` is Ontario 511's own stale/no-report flag
    (the three 'No Report' rows currently carry stale=true); `region` is derived from
    the MTO patrol-area code at the start of `area` (NWR, NER, ER, CR, WR) on the
    public feed, and taken directly from the published `Region` field on the developer
    API, where `area` is null. Timestamps are ISO 8601 UTC; a missing `last_updated` or
    `visibility`/`drifting` is null. Rows are cached for cache_ttl_seconds (default
    120 s). Source: Ontario 511 (https://511on.ca), Open Government Licence - Ontario."""
    return _tools.handle_conditions(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📢",
    summary="Ontario 511 site-wide alerts and emergency banner",
)
def traffic_alerts(ctx: ToolCall, args: TrafficAlertsParams) -> object:
    """Site-wide alerts and the emergency banner from Ontario 511.

    Reads the keyless ``/Alert/GetUpdatedAlerts?lang=en`` ticker JSON (normalised via
    its ``messages.messageLang1.message`` text, with ``message`` fallbacks) plus
    ``/Alert/GetEmergencyAlert?lang=en`` for the emergency popup, or
    ``/api/v2/get/alerts`` (plus the public emergency endpoint) when
    ``ONTARIO_511_API_KEY`` is set. `region` keeps alerts tagged with that region plus
    alerts with no regions (province-wide); `high_importance_only` keeps only alerts
    Ontario 511 flags as high importance; `query` ranks free text over message, notes
    and regions; `limit`/`offset` page results; `refresh` bypasses the cache.

    Returns {attribution, feed, total, count, offset, limit, alerts, emergency}. Each
    alert is {id, message, notes, regions, high_importance, send_notification, start,
    end, last_updated, filter_regions}; `emergency` is {active, content} and is NOT
    affected by the filters. The live ticker is frequently empty — an empty `alerts`
    array with `total` 0 is a normal answer, not an error. Alerts are cached for
    cache_ttl_seconds (default 120 s). Source: Ontario 511 (https://511on.ca), Open
    Government Licence - Ontario."""
    return _tools.handle_alerts(ctx.services, args)


# ── CLI: eva traffic events | construction | conditions | alerts ──────────────


@plugin.cli_command(
    "traffic",
    "Ontario 511 incidents, construction, road conditions and alerts",
)
def traffic(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "traffic events",
    "Active Ontario 511 incidents and incident closures",
    arguments=(
        CliArgument("--highway", help="Roadway filter, e.g. '401' or 'QEW'"),
        CliArgument("--region", help="Region: Central, Eastern, Northeastern, Northwestern or Southwestern"),
        CliArgument(
            "--kind",
            choices=EVENT_KINDS,
            default="all",
            help="Event category: all, incidents or closures",
        ),
        CliArgument("--query", help="Free-text query"),
        CliArgument("--limit", kind=int, default=DEFAULT_LIMIT, help="Maximum events to show"),
        CliArgument("--offset", kind=int, default=0, help="Matching events to skip"),
        CliArgument("--refresh", flag=True, help="Bypass the cached incident feed"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def traffic_events_cli(ctx: CliContext, args) -> CliResult:
    return _cli.events(ctx, args)


@plugin.cli_command(
    "traffic construction",
    "Ontario 511 roadwork notices and construction projects",
    arguments=(
        CliArgument(
            "--kind",
            choices=CONSTRUCTION_KINDS,
            default="roadwork",
            help="Feed: roadwork (default), projects or all",
        ),
        CliArgument("--highway", help="Roadway filter, e.g. '401' or 'QEW'"),
        CliArgument("--region", help="Region: Central, Eastern, Northeastern, Northwestern or Southwestern"),
        CliArgument("--query", help="Free-text query"),
        CliArgument("--limit", kind=int, default=DEFAULT_LIMIT, help="Maximum records to show"),
        CliArgument("--offset", kind=int, default=0, help="Matching records to skip"),
        CliArgument("--refresh", flag=True, help="Bypass the cached construction feed"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def traffic_construction_cli(ctx: CliContext, args) -> CliResult:
    return _cli.construction(ctx, args)


@plugin.cli_command(
    "traffic conditions",
    "Ontario 511 road and visibility conditions by highway",
    arguments=(
        CliArgument("--highway", help="Highway filter, e.g. '401' or '17'"),
        CliArgument("--region", help="Region: Central, Eastern, Northeastern, Northwestern or Southwestern"),
        CliArgument("--condition", help="Words in the reported condition text, e.g. 'snow packed'"),
        CliArgument("--query", help="Free-text query"),
        CliArgument("--limit", kind=int, default=DEFAULT_LIMIT, help="Maximum rows to show"),
        CliArgument("--offset", kind=int, default=0, help="Matching rows to skip"),
        CliArgument("--refresh", flag=True, help="Bypass the cached road-conditions feed"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def traffic_conditions_cli(ctx: CliContext, args) -> CliResult:
    return _cli.conditions(ctx, args)


@plugin.cli_command(
    "traffic alerts",
    "Ontario 511 site-wide alerts and emergency banner",
    arguments=(
        CliArgument("--region", help="Region: Central, Eastern, Northeastern, Northwestern or Southwestern"),
        CliArgument("--high-importance", flag=True, help="Only high-importance alerts"),
        CliArgument("--query", help="Free-text query"),
        CliArgument("--limit", kind=int, default=DEFAULT_LIMIT, help="Maximum alerts to show"),
        CliArgument("--offset", kind=int, default=0, help="Matching alerts to skip"),
        CliArgument("--refresh", flag=True, help="Bypass the cached alerts feed"),
        CliArgument("--json", flag=True, help="Print JSON"),
    ),
)
def traffic_alerts_cli(ctx: CliContext, args) -> CliResult:
    return _cli.alerts(ctx, args)


__all__ = [
    "CONSTRUCTION_KINDS",
    "EVENT_KINDS",
    "TOOLSET",
    "TrafficAlertsParams",
    "TrafficConditionsParams",
    "TrafficConstructionParams",
    "TrafficEventsParams",
    "plugin",
    "traffic",
    "traffic_alerts",
    "traffic_alerts_cli",
    "traffic_conditions",
    "traffic_conditions_cli",
    "traffic_construction",
    "traffic_construction_cli",
    "traffic_events",
    "traffic_events_cli",
]
