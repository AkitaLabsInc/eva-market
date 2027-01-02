"""Climate Desk for Eva — keyless historical climate data via NASA POWER.

Tools (toolset ``climate-desk``):
- ``climate_status``   sources, resolution, parameter definitions and caveats (no network)
- ``climate_daily``    daily point time series (default last 30 days, max 366 days)
- ``climate_monthly``  monthly and annual point time series by year
- ``climate_normals``  monthly/annual climatology for a baseline (default 1991-2020)

No API key is required. HTTP is HTTPS-only to power.larc.nasa.gov with a
descriptive User-Agent, timeout and 4 MiB body cap; no cache, telemetry or
subprocess is used. NASA POWER meteorology is reanalysis/model data on a
0.5° × 0.625° grid — grid-cell averages, not station measurements or forecasts.
"""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ClimateDailyParams, ClimateMonthlyParams, ClimateNormalsParams

plugin = Plugin()
TOOLSET = "climate-desk"


@plugin.tool(toolset=TOOLSET, emoji="🌡️", summary="Climate Desk sources, resolution and caveats")
def climate_status(ctx: ToolCall) -> object:
    """Report NASA POWER endpoints, resolution, parameters, limits and caveats (no network).

    Returns {ok, plugin, version, keyless, verified_on, sources, coverage, resolution,
    latency, parameters, limits, settings, timeout_seconds, user_agent, attribution,
    licence, field_notes, caveats, notes}. Sources cover daily, monthly/annual and
    climatology point endpoints. Caveats state that NASA POWER is reanalysis/model
    data on a 0.5° latitude × 0.625° longitude grid (not station measurements, not
    forecasts), recent values can be fill (-999.0) until processed and may be
    revised, and monthly/climatology T2M_MAX/T2M_MIN are period extremes
    (exposed as tmax_extreme_c/tmin_extreme_c). Keyless; makes no request.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="📅", summary="Daily NASA POWER history")
def climate_daily(ctx: ToolCall, args: ClimateDailyParams) -> object:
    """Fetch daily historical climate values at a lat/lon from NASA POWER.

    `lat` (-90..90) and `lon` (-180..180) are required. `start_date` and `end_date`
    are YYYY-MM-DD (inclusive); omit both for the last 30 days ending today UTC.
    Range must be <=366 days, start >= 1981-01-01, end not in the future. Optional
    `parameters` is a comma-separated string or list subset of T2M (mean temp C),
    T2M_MAX/T2M_MIN (daily max/min C), PRECTOTCORR (precip mm), RH2M (%), WS2M
    (m/s); default all six.

    Returns {ok, plugin, lat, lon, start_date, end_date, parameters, days,
    summary, summary_units, missing_dates, field_notes, grid_cell, source,
    upstream_sources, time_standard, verified_on, attribution, notes}. Each day is
    {date, tmean_c, tmax_c, tmin_c, precip_mm, humidity_pct, wind_ms} with only
    the requested parameter fields present (null where NASA POWER returned its
    -999.0 fill). `summary` has {days, requested_days, days_with_data,
    missing_days, tmax_avg, tmin_avg, tmean_avg, precip_total_mm, precip_days,
    humidity_avg, wind_avg} for requested parameters (averages in C/%, wind m/s;
    precip_total_mm is the sum over available days). `grid_cell` reports the
    resolved 0.5°×0.625° cell centre and elevation.

    Values are modelled grid-cell reanalysis data (MERRA-2 / GEOS-IT), not
    station measurements or forecasts. Errors include invalid_coordinate,
    invalid_date, invalid_range, invalid_parameters, rate_limit (HTTP 429),
    upstream_error (NASA POWER 422), network, http, too_large and
    bad_upstream_response.
    """
    return _tools.daily(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🗓️", summary="Monthly NASA POWER history")
def climate_monthly(ctx: ToolCall, args: ClimateMonthlyParams) -> object:
    """Fetch monthly (and annual) historical climate values from NASA POWER.

    `lat` and `lon` are required. Give `year` (YYYY) for one year, or
    `start_year`+`end_year` for a range (max 10 years), or omit all three for the
    previous complete UTC year. Optional `parameters` (string/list subset of the
    six supported codes). Year range must be 1981..current UTC year.

    Returns {ok, plugin, lat, lon, start_year, end_year, parameters, months,
    annual, summary, field_notes, grid_cell, source, upstream_sources,
    time_standard, verified_on, attribution, notes}. Each month is {month:
    'YYYY-MM', tmean_c, tmax_extreme_c, tmin_extreme_c, precip_mm,
    precip_mm_per_day, humidity_pct, wind_ms} for requested parameters (null
    where fill). `annual` has one {year, ...same fields...} per year from NASA
    POWER's YYYY13 aggregate. `precip_mm` is DERIVED (upstream mean daily rate
    × calendar days); `precip_mm_per_day` is the upstream PRECTOTCORR rate.

    Upstream T2M_MAX/T2M_MIN for monthly data are period extremes (highest
    daily maximum / lowest daily minimum in the month), not average daily
    maximum/minimum, so they are named tmax_extreme_c/tmin_extreme_c.

    Errors include invalid_coordinate, invalid_year, invalid_range,
    invalid_parameters, rate_limit (HTTP 429), upstream_error (NASA POWER 422),
    network, http, too_large and bad_upstream_response.
    """
    return _tools.monthly(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="NASA POWER climate normals (climatology)")
def climate_normals(ctx: ToolCall, args: ClimateNormalsParams) -> object:
    """Fetch monthly and annual NASA POWER climatology for a baseline period.

    `lat` and `lon` are required. `baseline_start`/`baseline_end` default to
    1991 and 2020 (POWER's custom climatology, verified live); any 1981..current
    UTC year baseline up to 30 years is accepted. Optional `parameters`
    (string/list subset of the six supported codes).

    Returns {ok, plugin, lat, lon, baseline: 'YYYY-YYYY', baseline_start,
    baseline_end, parameters, months, annual, field_notes, grid_cell, source,
    upstream_sources, time_standard, header_range, verified_on, attribution,
    notes}. `months` has 12 entries keyed JAN..DEC with {month, tmean_c,
    tmax_extreme_c, tmin_extreme_c, precip_mm_per_day, humidity_pct, wind_ms}
    for requested parameters; `annual` has the ANN values in the same fields.
    `precip_mm_per_day` is a mean daily rate (mm/day), not a monthly total.

    Upstream climatology T2M_MAX/T2M_MIN are baseline extremes (highest daily
    maximum / lowest daily minimum across the baseline for that calendar
    month), not normal average daily maximum/minimum — exposed as
    tmax_extreme_c/tmin_extreme_c. Header time_standard is LST as reported by
    POWER. Errors include invalid_coordinate, invalid_year, invalid_range,
    invalid_parameters, rate_limit (HTTP 429), upstream_error (NASA POWER 422),
    network, http, too_large and bad_upstream_response.
    """
    return _tools.normals(ctx.services, args)


_cli.register(plugin)

__all__ = [
    "TOOLSET",
    "ClimateDailyParams",
    "ClimateMonthlyParams",
    "ClimateNormalsParams",
    "plugin",
    "climate_daily",
    "climate_monthly",
    "climate_normals",
    "climate_status",
]
