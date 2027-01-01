"""Package Tracker for Eva — parcel tracking across carriers and an optional aggregator.

Tools (toolset ``parcels``):
- ``track_parcel``   track one number (optional carrier, format auto-detection)
- ``track_list``     track up to 10 numbers, returning a per-number result
- ``carrier_list``   list supported carriers, credential readiness and aggregator state

CLI: ``eva package-tracker track|list|carriers``.

Direct carrier APIs:
- Canada Post: OAuth 2.0 client credentials -> ``.../tracking/v1/pins/{pin}/details``
- USPS: OAuth 2.0 client credentials -> Tracking v3 JSON (not the retired Web Tools XML API)
- UPS: OAuth 2.0 client credentials -> Track v1 ``/api/track/v1/details/{inquiryNumber}``
- FedEx: OAuth 2.0 client credentials -> Track v1 ``/track/v1/trackingnumbers``
- DHL: API key -> Shipment Tracking - Unified ``/track/shipments``
- Dragonfly Shipping Canada (Intelcom): keyless public JSON endpoint behind
  dragonflyshipping.ca (intelcom.ca fallback; undocumented and may change)

Optional aggregator: ``TRACKING_API_KEY`` for ``api.shipmenttrackingapi.com`` (free 1,000
lookups/month; USPS, UPS, FedEx and DHL only) is tried first for those carriers, with direct
credentials as fallback. Successful results are cached briefly in profile plugin state.
"""

from __future__ import annotations

from hermes_sdk import CliArgument, CliContext, CliResult, Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .service import MAX_LIST_NUMBERS
from .tools import CarrierListParams, TrackListParams, TrackParams

plugin = Plugin()

TOOLSET = "parcels"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📦",
    summary="Track one parcel across carriers",
)
def track_parcel(ctx: ToolCall, args: TrackParams) -> object:
    """Track one parcel by its tracking number.

    `number` is required. `carrier` is optional: leave it unset (or 'auto') to detect from
    the number's format — UPS 1Z + 16 chars; USPS 20-22 digits with a USPS service prefix
    (91-95/70) or 13 chars ending US; Canada Post 16 digits or 13 chars ending CA; FedEx 12
    or 15 digits; DHL 10 digits (Express) or 20 digits starting 0034/0037; Dragonfly/Intelcom
    INTLCM…, DELCF…, DLV… and DRNFLY… barcodes. If detection cannot identify a carrier, pass
    `carrier` explicitly as canadapost, usps, ups, fedex, dhl or dragonfly (aliases such as
    intelcom, canada-post and dhl-express are accepted). Ambiguous 20-22 digit numbers should
    be given an explicit carrier.

    Provider selection: for USPS, UPS, FedEx and DHL, an optional Shipment Tracking API key
    (TRACKING_API_KEY, covering those four carriers, free tier 1,000 lookups/month) is tried
    first; if it fails, direct carrier credentials are used as fallback when configured.
    Canada Post and Dragonfly always use their direct endpoints. Each carrier's credentials
    are declared in plugin.yaml optional_env and read from the profile .env. Missing
    credentials return an error with reason `not_configured` that names the exact environment
    variables; they are never guessed or invented.

    Returns a normalized parcel record: {ok, tracking_number, carrier, carrier_label, found,
    status, status_label, status_code, service, origin, destination, estimated_delivery,
    estimated_delivery_window, delivered_at, signed_by, last_update, events, event_count,
    provider, source, tracking_url, fetched_at, cached, cache_age_seconds, notes,
    detected_by}. `status` is one of pending, in_transit, out_for_delivery, delivered,
    available_for_pickup, exception, failed, returned, cancelled, lost, not_found or
    unknown; `status_label` keeps the carrier's own wording. `events` is ordered newest
    first; each is {timestamp, status, description, location, code} with `time_unknown: true`
    only when the aggregator says the carrier supplied a date without a time. `provider` is
    the API that answered (canadapost, usps, ups, fedex, dhl, dragonfly or shipmenttrackingapi)
    and `source` is 'direct' or 'aggregator'. A `found: false` / status `not_found` result is
    normal (the carrier may not have scanned the parcel yet), not an error.

    Timestamps are ISO 8601 as published; UTC is normalized only where the carrier supplies a
    zone or epoch. `origin`/`destination` are {city, state, postal_code, country} with null
    fields where the carrier does not publish that part. Successful results are cached in
    profile plugin state for `cache_ttl_seconds` (default 300 s); pass `refresh=true` to force
    a live lookup. Tracking data can lag or be incomplete; Dragonfly's endpoint is an
    unofficial public JSON endpoint and may change.
    """
    return _tools.handle_track(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📦",
    summary="Track up to 10 parcels with per-number results",
)
def track_list(ctx: ToolCall, args: TrackListParams) -> object:
    """Track several parcels in one call and report each independently.

    `numbers` is a list of 1-10 tracking numbers, looked up in order. `carrier` is optional
    and, when supplied, applies to every number; leave it unset (or 'auto') to auto-detect
    each number by format. Use this for a mixed batch (for example one UPS and one Canada
    Post parcel); use `track_parcel` for a single lookup.

    Returns {ok, count, succeeded, failed, results, fetched_at}. Each entry in `results` is
    either a full normalized parcel record (the same shape as `track_parcel`, with ok=true)
    or an error entry {ok: false, tracking_number, carrier, found: false, status: 'error',
    error: {reason, message}}. One number failing (missing credentials, unknown carrier,
    carrier error) never hides the other numbers' results; top-level `ok` is true only when
    every number succeeded. `not_found` from a carrier is still a successful item and appears
    as a normal parcel record with status 'not_found' and found=false.

    To conserve aggregator quota (1,000 lookups/month), repeated numbers and recent results
    are served from the short-lived cache unless `refresh=true`. Every item carries its own
    `provider`, `source`, `cached` and cache metadata.
    """
    return _tools.handle_track_list(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚚",
    summary="List parcel carriers, credential readiness and aggregator state",
)
def carrier_list(ctx: ToolCall, args: CarrierListParams) -> object:
    """List the carriers this plugin tracks and whether each can answer right now.

    Returns {count, carriers, aggregator, disclosure}. Each carrier entry is {id, label,
    aliases, auth_type, env, credentials_required, direct_configured, missing_env,
    via_aggregator, available, aggregator_carrier, auto_detect, tracking_url_template,
    notes}. `env` lists the profile .env variables that credential uses; `missing_env` lists
    the ones still unset (names only, never values); `available` is true when the carrier has
    direct credentials, is covered by a configured aggregator key, or is keyless (Dragonfly).
    `auth_type` is oauth2_client_credentials, api_key or none. `aggregator` reports
    {name, provider, env, configured, covers, free_tier, note} for the optional Shipment
    Tracking API (TRACKING_API_KEY, shipmenttrackingapi.com, USPS/UPS/FedEx/DHL only, free
    1,000 lookups/month). Nothing here makes a network request and no secret value is ever
    returned.
    """
    return _tools.handle_carriers(ctx.services, args)


# ── CLI: eva package-tracker track | list | carriers ──────────────────────────


@plugin.cli_command("package-tracker", "Track parcels across carriers")
def package_tracker(ctx: CliContext, args) -> CliResult:
    return _cli.root(ctx, args)


@plugin.cli_command(
    "package-tracker track",
    "Track one parcel by tracking number",
    arguments=(
        CliArgument("number", help="Tracking number (spaces and hyphens are ignored)"),
        CliArgument(
            "--carrier",
            help="Carrier id or alias: canadapost, usps, ups, fedex, dhl, dragonfly (default: auto-detect)",
        ),
        CliArgument("--refresh", flag=True, help="Bypass the result cache and fetch live"),
        CliArgument("--json", flag=True, help="Print JSON instead of text"),
    ),
)
def package_tracker_track(ctx: CliContext, args) -> CliResult:
    return _cli.track(ctx, args)


@plugin.cli_command(
    "package-tracker list",
    f"Track up to {MAX_LIST_NUMBERS} parcels (comma- or space-separated numbers)",
    arguments=(
        CliArgument(
            "numbers",
            help=f"Tracking numbers separated by commas or spaces (max {MAX_LIST_NUMBERS})",
        ),
        CliArgument(
            "--carrier",
            help="Carrier id or alias applied to every number (default: auto-detect each)",
        ),
        CliArgument("--refresh", flag=True, help="Bypass the result cache and fetch live"),
        CliArgument("--json", flag=True, help="Print JSON instead of text"),
    ),
)
def package_tracker_list(ctx: CliContext, args) -> CliResult:
    return _cli.list_numbers(ctx, args)


@plugin.cli_command(
    "package-tracker carriers",
    "List supported carriers and credential readiness",
    arguments=(
        CliArgument("--json", flag=True, help="Print JSON instead of a table"),
    ),
)
def package_tracker_carriers(ctx: CliContext, args) -> CliResult:
    return _cli.carriers(ctx, args)


__all__ = [
    "CarrierListParams",
    "TOOLSET",
    "TrackListParams",
    "TrackParams",
    "carrier_list",
    "package_tracker",
    "package_tracker_carriers",
    "package_tracker_list",
    "package_tracker_track",
    "plugin",
    "track_list",
    "track_parcel",
]
