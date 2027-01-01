"""Plow Tracker for Eva — Town of Niagara-on-the-Lake snow plow portal (Telus FOCUS).

Tools (toolset ``plows``):
- ``plows_status``   current plow positions and the portal's generation time
- ``plows_roads``    street and sidewalk service records, filterable by street/status/layer
- ``plows_summary``  portal overview: plow count, layer/operation breakdowns and status totals

Data comes from the public Town of Niagara-on-the-Lake Snow Plow Tracker on
``notl.focus511.com`` (a Telus FOCUS citizen portal). No key, account or cookie is
used. The parsed portal snapshot is cached in profile plugin state for two minutes;
a failed refresh serves the last cached snapshot labelled ``stale``.

The Town describes the tracker as a pilot service: its disclaimer says the data is
provided "as is" and "as available", that display of serviced sections is delayed for
security reasons, and the Town's snow-procedures page says updates come roughly every
15 minutes and cover servicing within the past 48 hours. The positions feed can be
empty when no plows are reporting, and any part of the portal may lag or be
unavailable. This is informational only and does not confirm that a road is cleared
or safe.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from .tools import (
    RoadsParams,
    StatusParams,
    SummaryParams,
    handle_roads,
    handle_status,
    handle_summary,
)

plugin = Plugin()

TOOLSET = "plows"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚜",
    summary="Current snow plow positions and generation time in Niagara-on-the-Lake",
)
def plows_status(ctx: ToolCall, args: StatusParams) -> object:
    """Current snow plow positions from the Town of Niagara-on-the-Lake plow tracker.

    The plugin POSTs to https://notl.focus511.com/ajax/pfp_handler to discover the
    portal's cie_no and portal_id, then reads the portal's config, map and equipment
    JSON files. `refresh=true` bypasses the two-minute snapshot cache and fetches now.

    Returns {source, city, portal, portal_url, fetched_at, cached, stale,
    cache_age_seconds, cache_ttl_seconds, cache_error?, disclaimer_url,
    generation_time, generation_age_seconds, generation_interval_minutes,
    positions_enabled, active, plow_count, plows, ignored_features, notes}.

    `plows` lists the active vehicle positions reported by the portal: each entry is
    {id, latitude, longitude, operation_id, operation, layer_id, layer, properties}.
    Coordinates are decimal degrees (latitude north, longitude east); `operation` and
    `layer` are null when the portal's config does not map that vehicle id to an
    operation. `plow_count` is len(plows) and `active` is true only when at least one
    position is reported — an empty list means no plow positions are being reported
    right now (normal when no plows are working or when the Town's feed is delayed).
    `generation_time` is the portal's own properties.generation_date_gmt for the
    positions file; `generation_age_seconds` compares it with Eva's clock.
    `ignored_features` counts malformed entries skipped.

    The Town describes this as a pilot service whose data is provided "as is"; its
    snow-procedures page says the tracker updates about every 15 minutes and covers
    servicing within the past 48 hours (the feed advertises its own generation
    interval), and display of serviced sections is delayed for security reasons.
    Positions may be empty, late or incomplete, and this is not a confirmation that
    any road is clear or safe.
    """
    return handle_status(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🛣️",
    summary="Street and sidewalk service status in Niagara-on-the-Lake",
)
def plows_roads(ctx: ToolCall, args: RoadsParams) -> object:
    """Street and sidewalk service records from the Town of Niagara-on-the-Lake portal.

    The portal's map FeatureCollection assigns each segment a layer_hash of
    layer -> operation -> {level_of_service, state} code ids, translated through the
    portal config's text_hash into the Town's published English labels. Filters:
    `street` is a case-, accent- and punctuation-insensitive substring of a street
    name (merged spelling variants such as 'KING STREET' and 'King Street' are one
    street); `status` matches either a derived state category ('serviced',
    'no_recent_service', 'not_maintained', 'unknown') or a substring of the published
    state label; `layer` matches a substring of the layer name ('Streets',
    'Sidewalks'). A street is included when any of its service entries matches the
    status/layer filters, and all of its services are returned. `refresh=true`
    bypasses the two-minute cache.

    Returns {source, city, portal, portal_url, fetched_at, cached, stale,
    cache_age_seconds, cache_ttl_seconds, cache_error?, disclaimer_url,
    generation_time, generation_age_seconds, generation_interval_minutes,
    street_query, status_query, layer_query, limit, total_streets, matched_streets,
    count, truncated, ignored_features, streets, notes}.

    Each street is {street, street_key, segment_count, name_variants, services}.
    `segment_count` counts distinct map segments carrying that name; `name_variants`
    lists the raw spellings published by the portal. Each service is {layer,
    operation, level_of_service, state, state_category, segments, layer_id,
    operation_id, level_of_service_id, state_id}: `segments` counts map segments with
    that layer+operation+level+state combination (one segment normally appears once
    per operation, so service segment counts can exceed `segment_count`).
    `state_category` is derived from the published state label (it is not a Town
    field); the raw `state` label is always included. `matched_streets` is the number
    matching the filters before `limit`; `count` is len(streets) and `truncated` says
    whether rows were cut. No matching street is not an error. Untranslated code ids
    are returned verbatim as labels; malformed segments are counted in
    `ignored_features`. The feed can be empty or stale — `stale=true` means a failed
    refresh served cached data (`cache_error` says why).
    """
    return handle_roads(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📊",
    summary="Niagara-on-the-Lake plow tracker overview",
)
def plows_summary(ctx: ToolCall, args: SummaryParams) -> object:
    """Overview of the Town of Niagara-on-the-Lake plow tracker snapshot.

    `refresh=true` bypasses the two-minute cache. Returns {source, city, portal,
    portal_url, fetched_at, cached, stale, cache_age_seconds, cache_ttl_seconds,
    cache_error?, disclaimer_url, generation_time, generation_age_seconds,
    plows_generation_time, plows_generation_age_seconds,
    generation_interval_minutes, plows, streets, services, ignored_features, notes}.

    `generation_time` / `generation_age_seconds` are for the map data;
    `plows_generation_time` / `plows_generation_age_seconds` are for the vehicle
    positions. `plows` is {active, count, positions_enabled}. `streets` is {total,
    segments, by_layer} where each layer row is {layer, layer_id, streets, segments,
    operations}. `services` is {total, by_state_category, by_level_of_service,
    operations}: `total` counts service entries (segment x operation combinations —
    a street segment normally has one entry per operation, so this is not a segment
    count); `operations` rows are {layer, layer_id, operation, operation_id, segments,
    streets, by_level_of_service, by_state, by_state_category}. `state_category` is
    derived from the Town's published state labels; the raw labels are kept in
    by_state. `ignored_features` is {roads, plows}, counting malformed entries
    skipped. The portal can be empty or delayed: positions are often empty between
    storms, and this snapshot is informational only.
    """
    return handle_summary(ctx.services, args)


__all__ = [
    "RoadsParams",
    "StatusParams",
    "SummaryParams",
    "TOOLSET",
    "plugin",
    "plows_roads",
    "plows_status",
    "plows_summary",
]
