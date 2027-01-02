"""Recall Watch for Eva — openFDA enforcement, NHTSA VIN decode/recalls and a watchlist."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import FdaParams, VehicleParams, VinParams, WatchlistParams

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "recall"


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="Recall Watch status and sources")
def recall_status(ctx: ToolCall) -> object:
    """Report the recall-watch sources, limits, settings and watchlist size.

    Sources: openFDA food/drug enforcement (api.fda.gov), NHTSA vPIC VIN decode
    (vpic.nhtsa.dot.gov) and NHTSA vehicle recalls (api.nhtsa.gov). No API key is
    required; an optional openFDA api_key setting is supported for higher rate limits.
    Returns {ok, plugin, sources, limits, watchlist, settings}. Makes no network request.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🥫", summary="Search openFDA food/drug enforcement recalls")
def recall_fda(ctx: ToolCall, args: FdaParams) -> object:
    """Search openFDA enforcement reports for food or drug recalls.

    `category` is 'food' (default) or 'drug'. `search` is an openFDA search expression,
    e.g. product_description:"water", recalling_firm:"Acme" or classification:"Class I";
    leave it empty for the most recent recalls. `limit` is clamped to 1-100 (default 10).
    Each result: {recall_number, status, classification, product_type, product_description,
    reason_for_recall, recalling_firm, report_date, recall_initiation_date,
    center_classification_date, voluntary_mandated, distribution_pattern, state, country,
    event_id, brands, generic_names}. Dates are ISO (YYYY-MM-DD). No matches is a normal
    empty result (count 0, total 0), not an error. An invalid search expression returns an
    invalid_query error; 429 returns rate_limited. Returns {source, category, search, limit,
    total, count, recalls}.
    """
    return _tools.fda(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🚗", summary="Decode a VIN with NHTSA vPIC")
def recall_vin(ctx: ToolCall, args: VinParams) -> object:
    """Decode a 17-character VIN into make, model, year and vehicle attributes (NHTSA vPIC).

    Validates the VIN shape (17 characters; letters I, O and Q are not allowed) before
    any request. Returns {source, vin, vehicle, clean_decode, error_code, error_text,
    additional_error_text}. `vehicle` carries {vin, make, model, model_year, series, trim,
    body_class, vehicle_type, fuel_type_primary, engine_hp, displacement_l, plant_country,
    manufacturer} with nulls where NHTSA has no data. `clean_decode` is true only when
    NHTSA's ErrorCode is 0; otherwise read error_text — missing fields do not prove a
    feature is absent. Invalid VIN syntax returns invalid_vin.
    """
    return _tools.vin(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🛠️", summary="List NHTSA recall campaigns for a vehicle")
def recall_vehicle(ctx: ToolCall, args: VehicleParams) -> object:
    """List NHTSA recall campaigns for a make, model and model year.

    `make`, `model` and `year` are required; matching is on the exact make/model names
    NHTSA uses (e.g. Toyota / Camry / 2020), not fuzzy. `limit` is clamped to 1-100
    (default 20). Returns {source, query, limit, total, count, recalls}; each recall has
    {campaign_number, component, summary, consequence, remedy, notes,
    report_received_date, make, model, model_year, manufacturer, park_it, park_outside,
    over_the_air_update}. An empty list is a normal answer (NHTSA found no campaigns for
    that exact combination). The request uses the documented `modelYear` parameter.
    """
    return _tools.vehicle(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📌", summary="Manage and check the local recall watchlist")
def recall_watchlist(ctx: ToolCall, args: WatchlistParams) -> object:
    """Keep a local watchlist of openFDA searches and vehicles, and check them for recalls.

    Stored in recall.db under the plugin data directory (no personal data required).
    Actions: `list` (default) returns saved items; `add` saves a watch item — for
    kind='fda' give `search` (and optional `category`), for kind='vehicle' give `make`,
    `model` and `year`; `remove` deletes one by `id`; `check` runs every saved item
    against openFDA or NHTSA (up to `limit` matches per item, 1-25) and returns matches
    grouped by item. Duplicate adds return the existing item with created=false. Errors:
    invalid_arguments, not_found, watchlist_full, plus upstream errors per item during
    `check` (recorded under that item instead of failing the whole call).
    """
    return _tools.watchlist(ctx.services, args)
