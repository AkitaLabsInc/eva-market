"""City Services for Eva — multi-city 311 requests and residential waste schedules."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import City311Params, CityWasteParams

plugin = Plugin()
TOOLSET = "city-services"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏙️",
    summary="City registry, verified datasets and caveats",
)
def city_status(ctx: ToolCall) -> object:
    """Supported cities, verified 311/waste datasets, fields and freshness notes.

    No network request. Returns {ok, plugin, version, verified_at, checked_at,
    capabilities, cities, settings, notes}. `cities` holds one entry per registered
    city (nyc, toronto, vancouver, calgary) with per-capability status:
    - 311: nyc (Socrata erm2-nwe9) and vancouver (OpenDataSoft 3-1-1-service-requests)
      are verified; toronto is unavailable via an API (the named Open311 dataset was
      retired 2021-12-05 and the current dataset is annual ZIP downloads only);
      calgary is not covered.
    - waste: toronto (CKAN solid-waste-pickup-schedule datastore + ArcGIS
      cot_geospatial21 layer 3 collection areas; area-level, no address lookup) and
      calgary (Socrata jq4t-b745 address/community weekday + season windows) are
      verified; nyc and vancouver are not covered.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📞",
    summary="311 service requests for a city",
)
def city_311(ctx: ToolCall, args: City311Params) -> object:
    """Recent 311 service requests for NYC or Vancouver.

    - nyc: Socrata dataset erm2-nwe9, GET with $where (created_date >= now - days,
      optional free-text filter on complaint type, descriptor, address, borough),
      $order=created_date DESC and $limit. Normalized records are {city, id, type,
      descriptor?, status?, created?, address?, area (borough)?, url?, lat, lon}.
    - vancouver: OpenDataSoft v2.1 dataset 3-1-1-service-requests, where
      service_request_open_timestamp >= date'(now - days)' plus optional
      search("query"), order_by timestamp desc, limit. The dataset publishes no
      request id, so id is null; department is mapped to descriptor and local_area
      to area.
    - toronto: returns a ToolError (reason unavailable) explaining its 311 data is
      annual ZIP downloads only; no API is invented.
    - unknown city: ToolError (reason unknown_city) listing supported cities.

    `days` 1-30 (default 7), `limit` 1-25 (default 15). Returns {ok, fetched_at,
    city, label, source, days, since, query, count, retrieved, records, dataset_url,
    note, ...}; feeds can lag.
    """
    return _tools.city_311(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🗑️",
    summary="Residential waste collection schedule",
)
def city_waste(ctx: ToolCall, args: CityWasteParams) -> object:
    """Residential waste collection schedule for Toronto or Calgary.

    - toronto: query='Tuesday1' (a Calendar area such as Tuesday1..Friday2) returns
      dated rows from the latest active pickup-schedule-YYYY CKAN datastore resource
      (WeekStarting, GreenBin/Garbage/Recycling/YardWaste/ChristmasTree mapped to
      collection_type organics/garbage/recycling/yard/christmas_tree and weekday day).
      query='Tuesday' returns rows for all areas on that weekday. No query, or a query
      that looks like an address, returns the area-level schedule from ArcGIS
      cot_geospatial21 layer 3 (Tuesday1..Friday2 + No Collection) with a note that
      address lookup is unavailable.
    - calgary: query is required and matches address or community substrings against
      Socrata jq4t-b745; returns per-bin rows (Black->garbage, Blue->recycling,
      Green->organics) with collection day (winter/summer per current_season) and
      season window. date is always null because Calgary publishes no per-date schedule.

    `limit` 1-25 (default 25). Returns {ok, fetched_at, city, label, source, query,
    count, retrieved, records, dataset_url, note, ...}. Always check the returned
    note for schedule-year freshness and coverage caveats.
    """
    return _tools.city_waste(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "City311Params",
    "CityWasteParams",
    "city_311",
    "city_status",
    "city_waste",
    "plugin",
]
