"""StatCan Desk for Eva — Statistics Canada WDS and Bank of Canada Valet data.

Tools (toolset ``statcan-desk``):
- ``statcan_status``   endpoints, verified notes, settings and optional live probe
- ``statcan_cube``     cube metadata by product id (WDS getCubeMetadata)
- ``statcan_vectors``  latest data points for vector ids (WDS getDataFromVectorsAndLatestNPeriods)
- ``boc_series``       Bank of Canada Valet observations for one or more series
- ``boc_lists``        search Valet series or group lists

No API key is required. HTTP is HTTPS-only with fixed base URLs, timeout and size caps;
no cache, telemetry or subprocess is used.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    BocListsParams,
    BocSeriesParams,
    CubeParams,
    StatusParams,
    VectorsParams,
    handle_boc_lists,
    handle_boc_series,
    handle_cube,
    handle_status,
    handle_vectors,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "statcan-desk"


@plugin.tool(toolset=TOOLSET, emoji="🇨🇦", summary="Statistics Canada and Bank of Canada source status")
def statcan_status(ctx: ToolCall, args: StatusParams) -> object:
    """Report statcan-desk sources, settings and optional reachability probe.

    Without `probe` this is local only: base URLs, which endpoints were verified live and
    which follow the official WDS User Guide, timeout, default_latest_n and
    default_boc_limit. With `probe: true` the tool makes one light request to Statistics
    Canada WDS (cube metadata for product 18100004) and one to Bank of Canada Valet
    (FXUSDCAD, latest observation) and returns {probe: {statcan_wds: {reachable, error?},
    bank_of_canada_valet: {reachable, error?}}}. Probe failures are reported, not raised.
    Statistics Canada may block datacenter traffic with an HTTP 403 security check.
    """
    return handle_status(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Statistics Canada cube metadata by product id")
def statcan_cube(ctx: ToolCall, args: CubeParams) -> object:
    """Fetch Statistics Canada table (cube) metadata through WDS getCubeMetadata.

    `product_id` is the 8-digit product id (table number without dashes), e.g. 14100287 or
    18100004. Returns product_id, cansim_id, title_en, title_fr, start_date, end_date,
    frequency_code, frequency, series_count, datapoint_count, release_time,
    archive_status, subjects, surveys, dimensions (position, names, member_count,
    members capped at 40 names, members_truncated), footnotes (up to 5), issue_date,
    source, source_url and notes. Metadata only; use statcan_vectors for data points.
    Unknown product ids return a not_found tool error.
    """
    return handle_cube(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🔢", summary="Statistics Canada vector data points")
def statcan_vectors(ctx: ToolCall, args: VectorsParams) -> object:
    """Fetch the latest data points for Statistics Canada vector ids via WDS.

    `vector_ids` is a comma-separated string of up to 20 positive vector ids (e.g.
    '793469' or '793469,793470'). `latest_n` is the number of most recent periods per
    vector (1-25, default from settings: 5). Returns {requested_vectors, latest_n, count,
    vectors, errors, source, source_url, fetched_at, notes}. Each vector has vector_id,
    product_id, coordinate, status_code, points and latest. Each point has date (refPer),
    raw_period, value, value_scaled (when numeric; applies decimals and scalar factor),
    decimals, scalar_factor_code, scalar_factor, status_code, symbol_code, release_time
    and frequency_code. Invalid vector ids are reported in `errors` alongside valid
    vectors; if every vector fails the tool returns a not_found tool error.
    """
    return handle_vectors(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🏦", summary="Bank of Canada Valet series observations")
def boc_series(ctx: ToolCall, args: BocSeriesParams) -> object:
    """Fetch Bank of Canada Valet observations for one or more series.

    `series` is a comma-separated list of up to 10 Valet series names, e.g. 'FXUSDCAD' or
    'FXUSDCAD,FXEURCAD' (case-insensitive; names are uppercased). `start` and `end` are
    optional ISO dates YYYY-MM-DD. `limit` caps returned observations (1-500, default from
    settings: 60); when truncated the most recent observations are kept.

    Returns {series, observations, count, total, truncated, start_date, end_date,
    terms_url, source, source_url, fetched_at, notes}. `series` holds per-series label,
    description, unit, frequency and date_format. Each observation is {date, values:
    {SERIES: value}}. Valet path format is /valet/observations/{series}/json (the format
    is a path segment, not a .json suffix). Values are strings as published.
    """
    return handle_boc_series(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📚", summary="Search Bank of Canada Valet series or groups")
def boc_lists(ctx: ToolCall, args: BocListsParams) -> object:
    """Search the Bank of Canada Valet list of available series or groups.

    `kind` is 'series' (default) or 'groups'. `query` is an optional case-insensitive
    filter matched against the id, label and description. `limit` caps returned entries
    (1-200, default 25). Returns {kind, query, total, count, items, truncated, source,
    source_url, fetched_at, notes}; each item is {id, label, description}. The full series
    list is several MB, so filter with `query` and keep `limit` small.
    """
    return handle_boc_lists(ctx.services, args)


__all__ = [
    "BocListsParams",
    "BocSeriesParams",
    "CubeParams",
    "StatusParams",
    "TOOLSET",
    "VectorsParams",
    "boc_lists",
    "boc_series",
    "plugin",
    "statcan_cube",
    "statcan_status",
    "statcan_vectors",
]
