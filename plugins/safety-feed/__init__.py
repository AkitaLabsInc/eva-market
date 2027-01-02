"""Safety Feed for Eva — verified open-city public-safety incident feeds (Seattle Fire, SFPD)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import IncidentsParams

plugin = Plugin()
TOOLSET = "safety-feed"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚨",
    summary="Verified public-safety feeds, lag notes and ethics",
)
def safety_status(ctx: ToolCall) -> object:
    """Verified public-safety feed status, coverage, update lag and ethics. No network.

    Returns {ok, plugin, version, checked_at, verified_at, verified_cities,
    supported_cities, unsupported_note, sources, filters, timezone, timeout_seconds,
    settings, settings_errors, emergency, ethics, disclaimer, notes}. Only Seattle Fire
    911 dispatch (dataset kzjm-xkqj) and SFPD incident reports (dataset wg3w-h783) are
    supported, both live-verified on 2027-01-02. Public open data only: no scanner
    audio, no credentials, no personal identification. Not for emergencies — call 911.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="Supported safety datasets, endpoints and field mappings",
)
def safety_sources(ctx: ToolCall) -> object:
    """Catalog of supported city safety datasets and their normalized field mappings.

    No network. Returns {ok, checked_at, verified_at, count, supported_cities,
    sources, field_mapping, disclaimer, notes}. Each source includes city, label,
    dataset_id, name, agency, source, verified, verified_at, api_endpoint, portal_url,
    update_cadence, timezone, timezone_note, coverage, lag_note, aliases, description,
    redaction, verification, fields and normalized_fields. Only verified cities are
    listed; no other city is guessed or fetched.
    """
    return _tools.sources(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📍",
    summary="Recent incidents from a verified open city safety feed",
)
def safety_incidents(ctx: ToolCall, args: IncidentsParams) -> object:
    """Recent public-safety incidents from Seattle Fire 911 dispatch or SFPD reports.

    `city` is 'seattle' or 'sf' (aliases such as 'san-francisco' work). `since_hours`
    is 1-48 (default 6), computed in UTC and converted to Pacific wall-clock time for
    the Socrata SoQL filter because both feeds publish naive local Pacific timestamps.
    `type` is an optional case-insensitive substring filter on the normalized type
    (Seattle dispatch type / SF incident_category). `limit` is 1-25 (default 20).

    Queries only the fixed verified Socrata endpoint with $where, $order and $limit;
    requests a little extra then deduplicates by incident id (SF can publish several
    offense rows per incident_number). Returns {ok, fetched_at, city, label, source,
    dataset_id, source_url, portal_url, since_hours, type_filter, limit, retrieved,
    skipped, deduplicated, filtered_out, count, incidents, latest_incident_at,
    feed_latest_incident_at, feed_data_as_of, feed_data_loaded_at, feed_latest_queried,
    query, request_url, timezone, note, notes, disclaimer}.

    Each incident is normalized to {city, id, type, address, datetime, lat, lon,
    status, source, source_url}; missing coordinates/address are null. Seattle has no
    status column (null); SF status is the published resolution. When the window has no
    rows, one follow-up one-row query reports the newest matching item in the feed so
    lag (especially SFPD's multi-day lag) is stated honestly instead of implying
    nothing happened. Public open data — delayed, redacted, not for emergencies
    (call 911), no scanner audio or personal identification.
    """
    return _tools.incidents(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "IncidentsParams",
    "plugin",
    "safety_incidents",
    "safety_sources",
    "safety_status",
]
