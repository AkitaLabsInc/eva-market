"""Mechanic Desk for Eva — VIN, recalls, complaints, safety, fuel and OBD triage."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import (
    ComplaintsParams,
    DiagnoseParams,
    FuelParams,
    RecallsParams,
    SafetyParams,
    VinParams,
)

plugin = Plugin()
_cli.register(plugin)
TOOLSET = "mechanic-desk"


@plugin.tool(toolset=TOOLSET, emoji="🔧", summary="Mechanic Desk sources, limits and caveats")
def mechanic_status(ctx: ToolCall) -> object:
    """Mechanic Desk sources, verification notes, limits and caveats (offline, no network).

    Returns {ok, plugin, version, keyless, verified_date, coverage, sources, links,
    limits, config, caveats, notes}. `sources` documents each adapter's status:
    NHTSA vPIC VIN decode, NHTSA recalls (US) and Transport Canada (link-only),
    NHTSA complaints, NHTSA SafetyRatings, EPA fueleconomy.gov, the embedded OBD
    curated subset plus live anetesa (CC BY 4.0) and Wal33D (MIT) generic code
    datasets, and the 11 embedded symptom triage rules. Keyless public APIs only;
    no local cache. Verified live 2027-01-02. `mechanic_status` makes no network
    request.
    """
    return _tools.status(ctx.services)


@plugin.tool(toolset=TOOLSET, emoji="🚗", summary="Decode a 17-character VIN")
def mechanic_vin(ctx: ToolCall, args: VinParams) -> object:
    """Decode a 17-character VIN with NHTSA vPIC DecodeVinValuesExtended.

    `vin` is required: exactly 17 letters/digits, with no I, O or Q (case-insensitive,
    outer whitespace trimmed). Invalid VINs return ToolError `invalid_vin` without a
    network call.

    Returns {ok, vin, make, model, model_year, trim, body_class, vehicle_type,
    engine_cylinders, displacement_l, engine_hp, engine_model, engine_configuration,
    fuel_type_primary, transmission_style, transmission_speeds, drive_type,
    plant_country, plant_city, plant_state, manufacturer, gvwr, series, doors,
    missing_fields, warnings, note, source, retrieved_at}. Missing NHTSA fields are
    returned as null and listed in `missing_fields`; `warnings` includes vPIC's
    ErrorCode/ErrorText (for example a check-digit problem) and decode gaps. Empty
    values mean NHTSA has no data — not that a feature is absent.

    Errors (ToolError): invalid_vin, not_found, network, http, forbidden,
    rate_limited, bad_request, bad_upstream_response, too_large, error.
    """
    return _tools.vin(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📋", summary="Recalls by make, model and year")
def mechanic_recalls(ctx: ToolCall, args: RecallsParams) -> object:
    """Look up vehicle recalls by make, model and year (US NHTSA; Canada link-only).

    Required: `make`, `model`, `year` (integer). Optional `country`: 'us', 'canada'
    or 'both' (default 'both').

    US records come from NHTSA recallsByVehicle using the `modelYear` parameter and
    are normalized to {country, campaign_number, manufacturer, component, summary,
    consequence, remedy, notes, report_received_date (YYYY-MM-DD), park_it,
    park_outside, over_the_air_update, make, model, model_year}. NHTSA's
    recallsByVin endpoint returns HTTP 403 'Missing Authentication Token' and is
    deliberately not used.

    Canadian recalls are an honest link-only block (`canada.status = 'link_only'`)
    pointing at https://recalls-rappels.canada.ca/en and the open.canada.ca CKAN
    dataset: the Transport Canada CSV/API hosts timed out from this host and the
    files are large, so no HTML scraping or large file fetch is attempted.

    Returns {ok, query, country, status (ok|partial|link_only), complete, count,
    recalls, us, canada, warnings, links, notes, retrieved_at}. `count` and
    `recalls` cover records actually retrieved (US only for link-only Canada
    requests). Errors (ToolError): invalid_make, invalid_model, invalid_year,
    invalid_country, bad_request (NHTSA rejects unknown vehicles with HTTP 400),
    network, http, forbidden, rate_limited, bad_upstream_response, too_large.
    """
    return _tools.recalls(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="📣", summary="NHTSA complaints and component counts")
def mechanic_complaints(ctx: ToolCall, args: ComplaintsParams) -> object:
    """Get NHTSA owner complaints, component counts and recent complaint summaries.

    Required: `make`, `model`, `year`. Optional `limit`: 1-20 (default 10); larger
    values are capped at 20 with a warning.

    Fetches NHTSA complaintsByVehicle (2020 Honda Civic returns about 245 complaints,
    ~270 KB) and derives component counts across all returned complaints. Recent
    complaints are sorted by filing date and limited to `limit`. Each complaint:
    {odi_number, date_of_incident (YYYY-MM-DD or null), date_complaint_filed,
    components (list), components_raw, summary_short (<=300 chars), crash, fire,
    injuries, deaths, manufacturer}.

    Returns {ok, query, limit, limit_capped, count, matched, total_reported,
    complaints, component_counts, summary ({crash_complaints, fire_complaints,
    injuries, deaths}), warnings, note, source, retrieved_at}. `count` is the
    number returned; `matched` is all records fetched; `total_reported` is NHTSA's
    count. Complaints are self-reported and unverified — not a defect rate.

    Errors (ToolError): invalid_make, invalid_model, invalid_year, invalid_limit,
    bad_request, network, http, forbidden, rate_limited, bad_upstream_response,
    too_large.
    """
    return _tools.complaints(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⭐", summary="NHTSA 5-star safety ratings")
def mechanic_safety(ctx: ToolCall, args: SafetyParams) -> object:
    """Get NHTSA 5-star crash and rollover safety ratings for each vehicle variant.

    Required: `make`, `model`, `year`. First lists SafetyRatings variants for the
    year/make/model, then fetches each VehicleId detail (up to 12 variants).

    Each variant: {vehicle_id, description, detail_available, overall,
    front_crash_overall, front_crash_driver, front_crash_passenger,
    side_crash_overall, side_crash_driver, side_crash_passenger, side_pole,
    rollover, rollover_possibility, dynamic_tip_result, esc,
    forward_collision_warning, lane_departure_warning, complaints_count,
    recalls_count, investigation_count, not_rated_fields, notes, model_year, make,
    model}. Stars are 1-5 integers or null when NHTSA did not publish a rating
    ('Not Rated' is not zero stars).

    Returns {ok, query, count, variants, total_found, truncated, warnings, note,
    source, retrieved_at}. A year/model with no ratings returns count 0 and an
    explanatory note (not an error). Errors (ToolError): invalid_make,
    invalid_model, invalid_year, network, http, forbidden, rate_limited,
    bad_upstream_response, too_large.
    """
    return _tools.safety(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="⛽", summary="EPA fuel-economy options for year/make/model")
def mechanic_fuel(ctx: ToolCall, args: FuelParams) -> object:
    """Get EPA fueleconomy.gov fuel-economy variants for a year, make and model.

    Required: `year` (1984-2035; data verified live 1984-2027), `make`, `model`.
    `model` is matched case-insensitively against EPA menu names: 'civic' matches
    'Civic 2Dr', 'Civic 4Dr' and 'Civic 5Dr'; an exact match (or equivalent after
    removing punctuation, e.g. 'crv' → 'CR-V AWD') narrows to that model.

    Fetches the EPA model menu, options menu for each matched model (up to 4 models),
    then vehicle detail for each option (up to 24 by default, setting
    `fuel_max_variants`). Each variant: {vehicle_id, menu_model, option, year, make,
    model, base_model, city_mpg, highway_mpg, combined_mpg, mpg_unit (MPG or MPGe),
    fuel_type, fuel_type_secondary, annual_fuel_cost_usd, transmission, cylinders,
    displacement_l, drive, vehicle_class}. Optional values are null when EPA does
    not publish them.

    Returns {ok, query, matched_models, all_matched_model_count, option_count,
    count, limit, truncated, failed_details, variants, warnings, source, note,
    retrieved_at}. EPA figures are laboratory estimates, not real-world guarantees.

    Errors (ToolError): invalid_make, invalid_model, invalid_year, year_not_found,
    make_not_found, model_not_found, no_data, network, http, rate_limited,
    bad_upstream_response, too_large.
    """
    return _tools.fuel(ctx.services, args)


@plugin.tool(toolset=TOOLSET, emoji="🩺", summary="OBD-II code lookup and symptom triage")
def mechanic_diagnose(ctx: ToolCall, args: DiagnoseParams) -> object:
    """Look up an OBD-II trouble code and/or triage a common car symptom.

    Provide `code`, `symptom`, or both (at least one is required). `code` is
    validated as 5 characters: P/B/C/U, second digit 0-3, then three hex characters
    (e.g. P0301, B1234, C0035, U0100). `symptom` is matched against 11 canonical
    issues and their aliases: no_start_battery, overheating, brake_squeal_grinding,
    check_engine_light, misfire_rough_idle, oil_leak_burning_smell, coolant_leak,
    ac_not_cold, transmission_slipping, vibration, exhaust_smoke.

    Code lookup first uses the embedded curated common-code subset (fast, offline,
    limited coverage), then for uncurated valid codes fetches the live anetesa
    dataset (CC BY 4.0, 298 codes) and the Wal33D generic SAE family file (MIT,
    full generic P/B/C/U text lists), with honest fallback if datasets are
    unreachable. Curated code results: {ok, mode:'code', code, found, meaning,
    system, severity, likely_causes, checks, urgency, code_scope, links, source,
    coverage, warnings, caveats, disclaimer}. Valid codes that cannot be found
    (e.g. manufacturer-specific B1234) return found=false with an explanation —
    invalid syntax returns ToolError `invalid_code`.

    Symptom results: {ok, mode:'symptom', symptom, title, matched_query,
    likely_causes, checks, urgency, see_a_professional, stop_driving_now_if, links,
    caveats, disclaimer}. Urgency is one of 'stop driving now', 'soon',
    'ok to drive'. When both are supplied, the top-level result merges both and
    includes `code_result` and `symptom_result`; urgency is the more severe.

    General information only — not an in-person diagnosis. Safety first: stop
    driving for smoke, fire, a burning smell, overheating, a flashing check-engine
    light, brake/steering trouble or fluid loss.

    Errors (ToolError): missing_query, invalid_code, unknown_symptom, network,
    http, rate_limited, bad_upstream_response, too_large, error.
    """
    return _tools.diagnose(ctx.services, args)


__all__ = [
    "TOOLSET",
    "ComplaintsParams",
    "DiagnoseParams",
    "FuelParams",
    "RecallsParams",
    "SafetyParams",
    "VinParams",
    "plugin",
    "mechanic_complaints",
    "mechanic_diagnose",
    "mechanic_fuel",
    "mechanic_recalls",
    "mechanic_safety",
    "mechanic_status",
    "mechanic_vin",
]
