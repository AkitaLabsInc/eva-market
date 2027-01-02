"""Parcel Rates for Eva — EasyPost shipping rate quotes and address verification (quotes only)."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .tools import RateQuoteParams, VerifyAddressParams

plugin = Plugin()
TOOLSET = "parcel-rates"


@plugin.tool(
    toolset=TOOLSET,
    emoji="📦",
    summary="EasyPost key readiness, endpoints and limits",
)
def parcel_status(ctx: ToolCall) -> object:
    """Show EasyPost configuration for this plugin without any network request.

    Returns {ok, plugin, version, toolset, tools, configured, key_source, api_base, auth,
    endpoints, limits, key_setting, test_mode_note, notes}. `configured` is true when an
    EasyPost API key is available from the `easypost_api_key` plugin setting or
    `EASYPOST_API_KEY` in the profile .env; `key_source` is "settings", "env" or null. The
    key itself is never returned. `test_mode_note` explains that EZTK test keys return
    simulated rates while EZAK production keys return live rates, and that this plugin never
    buys labels, postage or insurance.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🚚",
    summary="Compare EasyPost shipping rates (quotes only)",
)
def parcel_rate_quote(ctx: ToolCall, args: RateQuoteParams) -> object:
    """Compare shipping rate quotes for one parcel between two US/CA addresses via EasyPost.

    Validates the origin `from` and destination `to` addresses (required: street1, city,
    state, zip; optional: name, company, street2, phone; country "US" or "CA", default
    "US") and the parcel (weight_oz required, greater than 0 and at most 8000 oz / 500 lb;
    optional length_in, width_in, height_in in inches, all three or none, each at most 108;
    optional predefined_package). It then creates a rating shipment with
    POST https://api.easypost.com/v2/shipments (body {"shipment": {"to_address": ...,
    "from_address": ..., "parcel": ...}}) using the API key over HTTP Basic auth and reads
    the returned rates. Rates are sorted cheapest first and normalized to
    {carrier, service, rate, currency, est_delivery_days, shipment_id}; `est_delivery_days`
    may be null. `carriers` optionally filters by carrier name(s) case-insensitively and
    `limit` caps the number returned (1-50, default 25 from settings).

    Returns {ok, shipment_id, mode, rates, rate_count, matched_rate_count,
    total_rate_count, skipped_rate_count, limit, carrier_filter, parcel, messages, note}
    plus `hint` when no rates match. This tool never buys a label, postage or insurance and
    never charges the account. On failure returns ToolError with details.reason (for example
    missing_api_key, invalid_address, invalid_weight, invalid_parcel, invalid_carrier,
    auth_failed, rejected, rate_limited, upstream_unavailable, network_error,
    invalid_response).
    """
    return _tools.rate_quote(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🏠",
    summary="Verify a shipping address with EasyPost",
)
def parcel_verify_address(ctx: ToolCall, args: VerifyAddressParams) -> object:
    """Verify a US/CA shipping address with EasyPost (POST https://api.easypost.com/v2/addresses).

    Sends {"address": {...}, "verify": true} with the required street1, city, state, zip and
    optional name, company, street2, phone; country is "US" or "CA" (default "US"). Returns
    {ok, deliverability, deliverable, mode, address, corrected, corrected_fields, checks,
    errors, messages, note}. `deliverability` is "deliverable", "undeliverable" or
    "unknown" derived from verifications.delivery.success; `checks` carries the normalized
    delivery and zip4 verification objects ({success, errors, details}); `address` is the
    returned/corrected address with id, residential and standard fields; `corrected_fields`
    lists fields that differ from the submitted address (case-insensitive comparison).
    An undeliverable address is a successful result (ok true, deliverable false) with the
    verification errors, not a ToolError. This tool never purchases anything.
    """
    return _tools.verify_address(ctx.services, args)


_cli.register(plugin)


__all__ = [
    "TOOLSET",
    "RateQuoteParams",
    "VerifyAddressParams",
    "parcel_rate_quote",
    "parcel_status",
    "parcel_verify_address",
    "plugin",
]
