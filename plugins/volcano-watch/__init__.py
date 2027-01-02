"""Volcano Watch for Eva — USGS Volcano Hazards Program alert status via HANS."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import VolcanoDetailParams, VolcanoListParams

plugin = Plugin()
TOOLSET = "volcano-watch"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌋",
    summary="USGS volcano source status, coverage and caveats",
)
def volcano_status(ctx: ToolCall) -> object:
    """Offline metadata for the USGS HANS volcano alert source (no network).

    Returns the verified-live source endpoints (2027-01-02), coverage (USGS
    US volcanoes and territories), alert level and color code vocabularies,
    limits (`volcano_list` limit<=100, timeout), global context (Smithsonian
    GVP link-only), and safety caveats. Endpoints `getElevatedVolcanoes`,
    `getMonitoredVolcanoes`, `getUSVolcanoes`, `getVolcano/{vnum}` and
    `newestForVolcano/{vnum}` were verified live; `getVolcanoes` and
    `getVolcanoAlertLevel/{vnum}` are not HANS routes.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="⚠️",
    summary="Volcanoes currently at elevated USGS alert status",
)
def volcano_elevated(ctx: ToolCall) -> object:
    """USGS HANS `getElevatedVolcanoes`: volcanoes at YELLOW/ORANGE/RED and/or ADVISORY/WATCH/WARNING.

    Returns {ok, fetched_at, source, count, volcanoes, source_url, attribution,
    caveats, note}. Each volcano: {vnum, name, observatory, observatory_abbr,
    alert_level (NORMAL/ADVISORY/WATCH/WARNING or UNASSIGNED), color_code
    (GREEN/YELLOW/ORANGE/RED or UNASSIGNED), updated (ISO UTC), notice_type,
    notice_id, notice_url, notice_data_url, url, hans_url}. Alert levels are
    official USGS values but interim updates may lag; follow the official
    observatory for eruptions and do not use for aviation decisions. Returns a
    ToolError on upstream/format failure; an empty list is a valid result.
    """
    return _tools.elevated(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗺️",
    summary="List US volcanoes with current USGS alert status",
)
def volcano_list(ctx: ToolCall, args: VolcanoListParams) -> object:
    """List USGS `getUSVolcanoes` with alert status joined from `getMonitoredVolcanoes`.

    Optional `query` matches volcano names (case-insensitive substring);
    optional `region` matches the USGS region string (e.g. 'Alaska', 'Hawaii',
    'Washington', 'Northern Mariana Islands'; the API has no state field);
    `limit` is 1-100 (default 50). Returns {ok, fetched_at, source, count,
    total, limit, truncated, filters, volcanoes, errors, source_urls,
    attribution, caveats, note}. Each volcano: {vnum, name, observatory,
    observatory_abbr, volcano_cd, region, lat, lon, elevation_m,
    nvews_threat, icao_coordinates, alert_level, color_code, updated, url,
    volcano_url, hans_url}. alert_level/color_code are null when no current
    `getMonitoredVolcanoes` status row exists for that vnum — null is not
    NORMAL/GREEN and nothing is invented. If the monitored-status join fails
    the list still returns with the failure in `errors`. ToolError if
    `limit` is out of range or the US volcano list cannot be fetched.
    """
    return _tools.list_volcanoes(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📋",
    summary="Volcano detail and latest notice by Smithsonian vnum",
)
def volcano_detail(ctx: ToolCall, args: VolcanoDetailParams) -> object:
    """USGS HANS `getVolcano/{vnum}` plus current alert status and latest notice.

    `vnum` is required and must be 1-6 digits (normally six, e.g. '311120' for
    Great Sitkin); use volcano_list to find vnums. Returns {ok, fetched_at,
    source, volcano, warnings, source_urls, attribution, caveats, note}. The
    `volcano` record includes {vnum, name, observatory, observatory_abbr,
    volcano_cd, region, lat, lon, elevation_m, nvews_threat, icao_coordinates,
    alert_level, color_code, updated, status_available, status_source,
    status_notice_url, description (HTML stripped, capped), description_truncated,
    url, volcano_url, hans_url, hans_data_url, volcano_image_url,
    newest_notice_url, latest_notice}. `latest_notice` carries {notice_id,
    title, type, type_code, sent_utc, url, highest_alert_level,
    highest_color_code, highest_note, volcano_codes, summary,
    summary_truncated} or null when HANS has no notice for the volcano; its
    highest_* fields are notice-wide maxima for multi-volcano notices. Status
    and notice calls are supplementary: failures are reported in `warnings`
    while detail still returns. ToolError with reason 'not_found' for an
    unknown vnum, 'invalid_arguments' for a malformed vnum, or network/HTTP
    errors. Not for aviation decisions; official observatory warnings prevail.
    """
    return _tools.detail(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "VolcanoDetailParams",
    "VolcanoListParams",
    "plugin",
    "volcano_detail",
    "volcano_elevated",
    "volcano_list",
    "volcano_status",
]
