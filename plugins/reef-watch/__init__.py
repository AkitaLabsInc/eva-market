"""Reef Watch for Eva — NOAA Coral Reef Watch bleaching heat stress via ERDDAP."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import ReefPointParams

plugin = Plugin()
TOOLSET = "reef-watch"


@plugin.tool(
    toolset=TOOLSET,
    emoji="🪸",
    summary="NOAA Coral Reef Watch datasets, grid and caveats",
)
def reef_status(ctx: ToolCall) -> object:
    """Offline metadata for the NOAA Coral Reef Watch ERDDAP source (no network).

    Returns verified-live datasets (2027-01-02): `noaacrwbaa7dDaily`
    (Bleaching Alert Area 7-day Maximum Composite, variable
    `bleaching_alert_area`, 0-4) and `noaacrwsstanomalyDaily` (SST anomaly,
    variable `sea_surface_temperature_anomaly`, degree_C), the 0.05-degree
    (~5 km) global grid (lat -89.975..89.975, lon -179.975..179.975, cell
    centers), time coverage/latest timestamps, limits, links and caveats.
    Satellite-derived heat stress is not a field survey; local reef conditions
    may differ; unofficial for navigation.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌡️",
    summary="Latest coral bleaching heat stress at a point",
)
def reef_point(ctx: ToolCall, args: ReefPointParams) -> object:
    """Latest NOAA Coral Reef Watch Bleaching Alert Area value for a point.

    `lat` (-90..90) and `lon` (-180..180) are required; the point is snapped
    to the nearest 0.05-degree (~5 km) grid-cell center and both requested and
    grid coordinates are reported. Fetches `bleaching_alert_area` and `mask`
    at `[last]` from ERDDAP dataset `noaacrwbaa7dDaily` (Bleaching Alert Area
    7-day maximum composite, product v3.1). Returns {ok, fetched_at, source,
    dataset, variable, lat, lon, grid_lat, grid_lon, grid_resolution_degrees,
    grid_note, time, bleaching_alert_area, label, known, mask, pixel,
    data_available, units, source_url, dataset_url, info_url, attribution,
    caveat, note}.

    Dataset numeric values map to labels as published by the dataset:
    0 No Stress, 1 Bleaching Watch, 2 Bleaching Warning, 3 Bleaching Alert
    Level 1, 4 Bleaching Alert Level 2. Values outside 0-4 are returned raw
    with known=false and label 'Unknown BAA value (<n>)'; no category is
    guessed. Masked cells (pixel land/ice/missing) return
    bleaching_alert_area=null, label=null, data_available=false. This is
    satellite-derived heat stress, not a field survey or confirmation of
    bleaching; local reef conditions may differ; unofficial for navigation.
    ToolError on network/HTTP/format failure or invalid coordinates.
    """
    return _tools.point(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🌊",
    summary="Latest NOAA Coral Reef Watch SST anomaly at a point",
)
def reef_sst(ctx: ToolCall, args: ReefPointParams) -> object:
    """Latest NOAA Coral Reef Watch sea surface temperature anomaly for a point.

    `lat` (-90..90) and `lon` (-180..180) are required; the point is snapped
    to the nearest 0.05-degree grid-cell center. Fetches
    `sea_surface_temperature_anomaly` and `mask` at `[last]` from ERDDAP
    dataset `noaacrwsstanomalyDaily` (CoralTemp v3.1 daily SST anomaly, 1985 to
    present). Returns {ok, fetched_at, source, dataset, variable, lat, lon,
    grid_lat, grid_lon, grid_resolution_degrees, grid_note, time,
    sst_anomaly_c, units (degree_C), mask, pixel, data_available, source_url,
    dataset_url, info_url, attribution, caveat, note}. Masked cells (land,
    ice, missing) return sst_anomaly_c=null and data_available=false. The
    anomaly is relative to the dataset climatology and is not a bleaching
    alert category. ToolError on network/HTTP/format failure or invalid
    coordinates.
    """
    return _tools.sst(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📖",
    summary="Bleaching Alert Area category and threshold legend",
)
def reef_legend(ctx: ToolCall) -> object:
    """Static NOAA Bleaching Alert Area legend and thresholds (no network).

    Returns the ERDDAP dataset's published numeric category map (0 No Stress,
    1 Bleaching Watch, 2 Bleaching Warning, 3 Bleaching Alert Level 1,
    4 Bleaching Alert Level 2), fill value, mask categories (0 valid-water,
    1 land, 2 missing, 4 ice), unknown-value handling, links, and NOAA's
    December 2023 extended scale (Alert Levels 0-5 with HotSpot/DHW
    conditions and potential bleaching/mortality wording) as context. Notes
    that the ERDDAP dataset's metadata and live values on 2027-01-02 still
    publish only 0-4, so values above 4 are labelled unknown rather than
    mapped to extended Alert Levels 3-5.
    """
    return _tools.legend(ctx.services)


_cli.register(plugin)


__all__ = [
    "ReefPointParams",
    "TOOLSET",
    "plugin",
    "reef_legend",
    "reef_point",
    "reef_sst",
    "reef_status",
]
