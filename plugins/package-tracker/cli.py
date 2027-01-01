"""CLI handlers for ``eva package-tracker track|list|carriers``."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .errors import ParcelError
from .service import MAX_LIST_NUMBERS, ParcelService

ROOT_HELP = (
    "Usage: eva package-tracker track NUMBER [--carrier ID] [--refresh] [--json]\n"
    "       eva package-tracker list NUMBERS [--carrier ID] [--refresh] [--json]\n"
    "       eva package-tracker carriers [--json]\n"
    "\n"
    "  track      Track one parcel and print its status and scan history\n"
    "  list       Track up to 10 numbers (comma- or space-separated) in one call\n"
    "  carriers   Show supported carriers, credential readiness and aggregator state\n"
    "\n"
    "Carriers: canadapost, usps, ups, fedex, dhl, dragonfly (Intelcom). Without --carrier the\n"
    "format is auto-detected. Credentials live in the profile .env (CANADAPOST_CLIENT_ID/SECRET,\n"
    "USPS_CLIENT_ID/SECRET, UPS_CLIENT_ID/SECRET, FEDEX_CLIENT_ID/SECRET, DHL_API_KEY), plus\n"
    "optional TRACKING_API_KEY for the Shipment Tracking API aggregator (USPS/UPS/FedEx/DHL).\n"
    "Dragonfly/Intelcom is keyless through its public tracking endpoint."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value).strip()
    return text if text else "—"


def _fmt_address(value: Any) -> str:
    if isinstance(value, dict):
        parts = [
            str(value.get(key)).strip()
            for key in ("city", "state", "postal_code", "country")
            if value.get(key) not in (None, "")
        ]
        return ", ".join(parts) if parts else "—"
    return _fmt(value)


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def _split_numbers(raw: Any) -> list[str]:
    return [part for part in re.split(r"[\s,]+", str(raw or "").strip()) if part]


def _render_result(result: Mapping[str, Any]) -> str:
    lines = [
        f"{result.get('carrier_label') or result.get('carrier')} · "
        f"{result.get('tracking_number')}",
        f"  status: {result.get('status')} — {result.get('status_label')}",
    ]
    if result.get("status_code"):
        lines.append(f"  status code: {result['status_code']}")
    if result.get("service"):
        lines.append(f"  service: {result['service']}")
    if result.get("estimated_delivery"):
        lines.append(f"  estimated delivery: {result['estimated_delivery']}")
    window = result.get("estimated_delivery_window")
    if isinstance(window, dict) and (window.get("from") or window.get("to")):
        lines.append(
            f"  delivery window: {_fmt(window.get('from'))} → {_fmt(window.get('to'))}"
        )
    if result.get("delivered_at"):
        lines.append(f"  delivered: {result['delivered_at']}")
    if result.get("signed_by"):
        lines.append(f"  signed by: {result['signed_by']}")
    if result.get("last_update"):
        lines.append(f"  last update: {result['last_update']}")
    if result.get("origin") or result.get("destination"):
        lines.append(
            f"  origin: {_fmt_address(result.get('origin'))} · destination: "
            f"{_fmt_address(result.get('destination'))}"
        )
    source = f"{result.get('provider')} ({result.get('source')})"
    if result.get("cached"):
        source += f" · cached {result.get('cache_age_seconds', 0)} s ago"
    lines.append(f"  source: {source}")
    if result.get("tracking_url"):
        lines.append(f"  tracking page: {result['tracking_url']}")
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")

    events = list(result.get("events") or [])
    if events:
        shown = events[:10]
        suffix = (
            f" (showing latest {len(shown)} of {len(events)})"
            if len(events) > len(shown)
            else ""
        )
        lines.append(f"  events, newest first{suffix}:")
        for event in shown:
            description = event.get("description") or event.get("status")
            location = f" · {event['location']}" if event.get("location") else ""
            lines.append(
                f"    {_fmt(event.get('timestamp'))}  {description} "
                f"[{event.get('status')}]{location}"
            )
    else:
        lines.append("  no scan events yet.")
    if not result.get("found", True):
        lines.append(
            "  The carrier has no record of this number yet; check the number or try again "
            "after the parcel is scanned."
        )
    return "\n".join(lines)


def _availability(row: Mapping[str, Any]) -> str:
    if row.get("direct_configured") and not row.get("credentials_required"):
        return "ready (keyless)"
    if row.get("direct_configured"):
        return "direct"
    if row.get("via_aggregator"):
        return "aggregator"
    return "not configured"


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def track(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = ParcelService(ctx.services).track(
            str(args.get("number") or ""),
            carrier=args.get("carrier"),
            refresh=bool(args.get("refresh")),
        )
    except ParcelError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not track the parcel ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)
    return CliResult(_render_result(result), 0)


def list_numbers(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    numbers = _split_numbers(args.get("numbers"))
    if not numbers:
        return CliResult("Error: Provide at least one tracking number.", 1)
    if len(numbers) > MAX_LIST_NUMBERS:
        return CliResult(
            f"Error: At most {MAX_LIST_NUMBERS} tracking numbers are allowed.", 1
        )
    try:
        result = ParcelService(ctx.services).track_list(
            numbers,
            carrier=args.get("carrier"),
            refresh=bool(args.get("refresh")),
        )
    except ParcelError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not track the parcels ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    lines = [
        f"Tracked {result['count']} number(s): {result['succeeded']} succeeded, "
        f"{result['failed']} failed"
    ]
    for item in result["results"]:
        number = item.get("tracking_number") or "?"
        if item.get("ok"):
            line = (
                f"- {number} [{item.get('carrier')}]: {item.get('status')} — "
                f"{item.get('status_label')}"
            )
            if item.get("last_update"):
                line += f" · last update {item['last_update']}"
            if item.get("cached"):
                line += " · cached"
            lines.append(line)
        else:
            error = item.get("error") or {}
            lines.append(
                f"- {number}: error [{error.get('reason', 'error')}] "
                f"{error.get('message', 'lookup failed')}"
            )
    return CliResult("\n".join(lines), 0)


def carriers(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        result = ParcelService(ctx.services).carrier_list()
    except ParcelError as exc:
        return CliResult(f"Error: {exc}", 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not inspect carriers ({type(exc).__name__}).", 1)

    if args.get("json"):
        return CliResult(_json(result), 0)

    rows = [
        [
            row["id"],
            _availability(row),
            ", ".join(row.get("env") or []) or "—",
            ", ".join(row.get("missing_env") or []) or "—",
            row.get("notes") or "",
        ]
        for row in result["carriers"]
    ]
    body = _table(["CARRIER", "STATUS", "ENV", "MISSING", "NOTES"], rows)
    aggregator = result["aggregator"]
    agg_text = "configured" if aggregator["configured"] else "not configured"
    lines = [
        body,
        "",
        f"aggregator {aggregator['provider']} ({aggregator['env']}): {agg_text} — "
        f"covers {', '.join(aggregator['covers'])}",
        aggregator["free_tier"],
        "",
        result["disclosure"],
    ]
    return CliResult("\n".join(lines), 0)
