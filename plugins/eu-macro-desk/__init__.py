"""EU Macro Desk for Eva — Eurostat and ECB Data Portal macro data.

Tools (toolset ``eu-macro-desk``):
- ``macro_status``       endpoints, verified notes, settings and limits (no network)
- ``eurostat_dataset``   Eurostat JSON-stat dataset query with validated filters
- ``ecb_series``         ECB Data Portal SDMX 2.1 series query

Both sources are keyless. Responses are summarized (latest observations, bounded series
count and category labels) so a tool call never dumps an entire dataset. HTTPS only,
fixed base URLs, timeout and 4 MB body cap; no cache, telemetry or subprocesses.
"""

from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from .tools import (
    EcbParams,
    EurostatParams,
    handle_ecb,
    handle_eurostat,
    handle_status,
)

plugin = Plugin()
_cli.register(plugin)

TOOLSET = "eu-macro-desk"


@plugin.tool(toolset=TOOLSET, emoji="🇪🇺", summary="Eurostat and ECB macro source status and limits")
def macro_status(ctx: ToolCall) -> object:
    """Summarize the eu-macro-desk sources, settings and safety limits.

    Returns {ok, plugin, version, sources, tools, allowed_eurostat_params, settings,
    limits, notes}. `sources.eurostat` and `sources.ecb` carry base URLs, verified flags
    and a note on what was verified live on 2027-01-02. No network request is made.
    """
    return handle_status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📈", summary="Eurostat dataset query (JSON-stat)")
def eurostat_dataset(ctx: ToolCall, args: EurostatParams) -> object:
    """Query a Eurostat dataset through the dissemination API and summarize its values.

    `dataset` is a Eurostat code such as 'une_rt_m', 'prc_hicp_manr' or 'nama_10_gdp'.
    `filters` is an optional object of allowlisted Eurostat query parameters: geo, time,
    sinceTimePeriod, untilTimePeriod, lastTimePeriod, unit, freq, sex, age, coicop,
    na_item, s_adj, indic_bt, nace_r2, currency, bop_item, geoLevel. Values are codes
    (comma-separated for several). When no time filter is supplied, lastTimePeriod is set
    from the plugin setting (default 8) so the response stays small. `limit` caps returned
    latest observations (1-100, default 24).

    Returns {dataset, label, source, updated, filters, dimensions, total, count,
    truncated, observations, source_url, fetched_at, notes}. Each observation is
    {period, value, codes, labels} (plus `status` when Eurostat publishes one); the latest
    observations are kept in time order. `dimensions` lists id, label, category_count and
    up to 40 category labels per dimension. If Eurostat returns no values for the filter
    combination, `total` is 0 and `notes` says so.
    """
    return handle_eurostat(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🏛️", summary="ECB Data Portal series (SDMX-JSON)")
def ecb_series(ctx: ToolCall, args: EcbParams) -> object:
    """Query the ECB Data Portal SDMX 2.1 API for a flow and dimension key.

    `flow_ref` is an ECB dataflow such as 'EXR', 'SST' or 'ICP'. `key` is the dotted
    dimension key in flow order, e.g. 'D.USD.EUR.SP00.A' for EXR daily USD/EUR; empty
    dimensions are consecutive dots. `start`/`end` accept YYYY, YYYY-MM or YYYY-MM-DD
    (ECB startPeriod/endPeriod). `limit` caps latest non-null observations per series
    (1-100, default 24); `max_series` caps returned series (1-20, default 5).

    Returns {flow_ref, key, title, prepared, start_period, end_period, series_total,
    series_returned, limit, max_series, observations, truncated, source, source_url,
    fetched_at, notes}. Each observation entry is {series: {DIM: value}, points: [{period,
    value}], count, truncated}. If the flow/key/period matches no series, `series_total`
    is 0 and `notes` says so; an unknown flow or key returns a not_found tool error.
    """
    return handle_ecb(ctx.services, args)


__all__ = [
    "EcbParams",
    "EurostatParams",
    "TOOLSET",
    "ecb_series",
    "eurostat_dataset",
    "macro_status",
    "plugin",
]
