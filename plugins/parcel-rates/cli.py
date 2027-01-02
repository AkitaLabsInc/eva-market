"""CLI for ``eva parcel-rates status|quote|verify``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ParcelError, ParcelStore

ROOT_HELP = (
    "Usage: eva parcel-rates status [--json]\n"
    "       eva parcel-rates quote --from 'street, city, state, zip[, country]'\n"
    "                               --to 'street, city, state, zip[, country]'\n"
    "                               --weight-oz OZ [--length-in IN --width-in IN --height-in IN]\n"
    "                               [--predefined-package NAME] [--carrier NAME] [--limit N] [--json]\n"
    "       eva parcel-rates verify 'street, city, state, zip[, country]' [--name NAME] [--json]\n"
    "\n"
    "  status    EasyPost key readiness, endpoints and limits (no network request)\n"
    "  quote     Compare EasyPost shipping rates, cheapest first (quotes only)\n"
    "  verify    Verify an address against EasyPost (US/CA addresses)\n"
    "\n"
    "Quotes only: no labels, postage or insurance are purchased.\n"
    "Key: EASYPOST_API_KEY in the profile .env or the easypost_api_key plugin setting.\n"
    "Test keys (EZTK...) return simulated rates; production keys (EZAK...) return live rates.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(message: object) -> CliResult:
    return CliResult(f"✗ {message}", 1)


def _parse_address_arg(raw: Any) -> dict[str, str] | None:
    """Parse ``street1, city, state, zip[, country]`` into an EasyPost address dict."""
    text = str(raw or "").strip()
    if not text:
        return None
    parts = [part.strip() for part in text.split(",")]
    if len(parts) == 4:
        street1, city, state, zip_code = parts
        country = "US"
    elif len(parts) == 5:
        street1, city, state, zip_code, country = parts
    else:
        return None
    if not all((street1, city, state, zip_code)):
        return None
    return {
        "street1": street1,
        "city": city,
        "state": state,
        "zip": zip_code,
        "country": country or "US",
    }


def _format_quote(result: Mapping[str, Any]) -> str:
    header = f"EasyPost shipment {result.get('shipment_id') or '—'}"
    if result.get("mode"):
        header += f" ({result['mode']} mode)"
    lines = [
        f"{header} — {result.get('rate_count', 0)} rate(s), cheapest first"
        + (
            f" (of {result.get('matched_rate_count')} matching)"
            if result.get("matched_rate_count", 0) != result.get("rate_count", 0)
            else ""
        )
    ]
    rates = list(result.get("rates") or [])
    if not rates:
        lines.append("  No rates returned.")
    for index, rate in enumerate(rates, 1):
        days = rate.get("est_delivery_days")
        eta = f" · {days} day(s) est." if days is not None else ""
        amount = rate.get("rate")
        amount_text = f"{amount:.2f}" if isinstance(amount, (int, float)) else str(amount)
        lines.append(
            f"  {index}. {rate.get('carrier')} {rate.get('service')} — "
            f"{amount_text} {rate.get('currency')}{eta}"
        )
    for message in result.get("messages") or []:
        parts = [message.get("carrier"), message.get("type"), message.get("message")]
        lines.append("  message: " + " — ".join(str(p) for p in parts if p))
    if result.get("hint"):
        lines.append(f"  {result['hint']}")
    lines.append(f"  {result.get('note', '')}")
    return "\n".join(lines)


def _format_verify(result: Mapping[str, Any]) -> str:
    address = result.get("address") or {}
    one_line = ", ".join(
        str(address[field])
        for field in ("street1", "street2", "city", "state", "zip", "country")
        if address.get(field)
    )
    deliverability = result.get("deliverability")
    if deliverability == "deliverable":
        lines = [f"✓ Deliverable — {one_line}"]
    elif deliverability == "undeliverable":
        lines = [f"Undeliverable — {one_line}"]
    else:
        lines = [f"Deliverability unknown — {one_line}"]
    if address.get("residential") is not None:
        lines.append(f"  residential: {'yes' if address['residential'] else 'no'}")
    if address.get("id"):
        lines.append(f"  address id: {address['id']}")
    checks = result.get("checks") or {}
    for label, key in (("delivery check", "delivery"), ("ZIP+4 check", "zip4")):
        check = checks.get(key)
        if isinstance(check, Mapping):
            state = "passed" if check.get("success") else "failed"
            lines.append(f"  {label}: {state}")
    if result.get("corrected_fields"):
        lines.append("  corrected fields: " + ", ".join(result["corrected_fields"]))
    for error in result.get("errors") or []:
        pieces = [
            f"[{error['check']}]" if error.get("check") else "",
            str(error.get("code") or ""),
            str(error.get("message") or ""),
        ]
        lines.append("  error: " + " ".join(p for p in pieces if p))
    for message in result.get("messages") or []:
        parts = [message.get("carrier"), message.get("type"), message.get("message")]
        lines.append("  message: " + " — ".join(str(p) for p in parts if p))
    lines.append(f"  {result.get('note', '')}")
    return "\n".join(lines)


def _format_status(result: Mapping[str, Any]) -> str:
    limits = result.get("limits") or {}
    endpoints = result.get("endpoints") or {}
    if result.get("configured"):
        key_line = f"configured (source: {result.get('key_source')})"
    else:
        key_line = "not configured — set EASYPOST_API_KEY or easypost_api_key"
    return "\n".join(
        [
            f"Parcel Rates {result.get('version')} — EasyPost ({result.get('api_base')})",
            f"  key: {key_line}",
            f"  endpoints: {endpoints.get('rate_quote')} · {endpoints.get('verify_address')}",
            f"  limits: {limits.get('max_weight_lb'):g} lb ({limits.get('max_weight_oz'):g} oz) max · "
            f"{limits.get('max_dimension_in'):g} in max dimension · "
            f"{limits.get('default_rate_limit')} default / {limits.get('max_rate_limit')} max rates · "
            f"timeout {limits.get('request_timeout_seconds'):g}s",
            f"  test mode: {result.get('test_mode_note')}",
            f"  notes: {result.get('notes', [''])[0]}",
        ]
    )


def register(plugin) -> None:
    @plugin.cli_command("parcel-rates", "Parcel Rates — EasyPost shipping quotes and address verification")
    def parcel_rates_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "parcel-rates status",
        "Show EasyPost key readiness, endpoints and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def parcel_rates_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParcelStore(ctx.services).status()
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"Status check failed ({type(exc).__name__}).")
        if args.get("json"):
            return CliResult(_json(result), 0)
        return CliResult(_format_status(result), 0)

    @plugin.cli_command(
        "parcel-rates quote",
        "Compare EasyPost shipping rates for a parcel (quotes only)",
        arguments=(
            CliArgument("--from", "Origin address: 'street1, city, state, zip[, country]'"),
            CliArgument("--to", "Destination address: 'street1, city, state, zip[, country]'"),
            CliArgument("--weight-oz", "Parcel weight in ounces (required, 0 < oz <= 8000)", kind=float),
            CliArgument("--length-in", "Length in inches (requires --width-in and --height-in)", kind=float),
            CliArgument("--width-in", "Width in inches (requires --length-in and --height-in)", kind=float),
            CliArgument("--height-in", "Height in inches (requires --length-in and --width-in)", kind=float),
            CliArgument("--predefined-package", "EasyPost predefined package (e.g. FlatRateEnvelope)"),
            CliArgument("--carrier", "Only show this carrier (comma-separated list allowed)"),
            CliArgument("--limit", "Maximum rates to show (1-50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parcel_rates_quote_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        from_address = _parse_address_arg(args.get("from"))
        if from_address is None:
            return _fail("--from must be 'street1, city, state, zip[, country]'.")
        to_address = _parse_address_arg(args.get("to"))
        if to_address is None:
            return _fail("--to must be 'street1, city, state, zip[, country]'.")
        weight = args.get("weight_oz")
        if weight is None:
            return _fail("--weight-oz is required.")
        parcel = {
            "weight_oz": weight,
            "length_in": args.get("length_in"),
            "width_in": args.get("width_in"),
            "height_in": args.get("height_in"),
            "predefined_package": args.get("predefined_package"),
        }
        try:
            result = ParcelStore(ctx.services).rate_quote(
                {
                    "from": from_address,
                    "to": to_address,
                    "parcel": parcel,
                    "carriers": args.get("carrier"),
                    "limit": args.get("limit"),
                }
            )
        except ParcelError as exc:
            return _fail(exc)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"Rate quote failed ({type(exc).__name__}).")
        if args.get("json"):
            return CliResult(_json(result), 0)
        return CliResult(_format_quote(result), 0)

    @plugin.cli_command(
        "parcel-rates verify",
        "Verify a shipping address with EasyPost",
        arguments=(
            CliArgument("address", "Address as 'street1, city, state, zip[, country]'"),
            CliArgument("--name", "Recipient or sender name (optional)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parcel_rates_verify_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        address = _parse_address_arg(args.get("address"))
        if address is None:
            return _fail("Address must be 'street1, city, state, zip[, country]'.")
        if args.get("name"):
            address["name"] = str(args["name"]).strip()
        try:
            result = ParcelStore(ctx.services).verify_address(address)
        except ParcelError as exc:
            return _fail(exc)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"Address verification failed ({type(exc).__name__}).")
        if args.get("json"):
            return CliResult(_json(result), 0)
        return CliResult(_format_verify(result), 0)
