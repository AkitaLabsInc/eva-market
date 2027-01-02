"""CLI for ``eva safety status|sources|incidents``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import DISCLAIMER, SafetyError, SafetyStore

ROOT_HELP = (
    "Usage: eva safety status [--json]\n"
    "       eva safety sources [--json]\n"
    "       eva safety incidents --city seattle|sf [--since-hours N] [--type TEXT]\n"
    "                             [--limit N] [--json]\n"
    "\n"
    "  status     Verified public-safety feeds, update/lag notes, ethics (no network)\n"
    "  sources    Supported city datasets, endpoints and field mappings (no network)\n"
    "  incidents  Recent incidents from a verified open city feed (live Socrata query)\n"
    "\n"
    "Only Seattle Fire 911 dispatch (seattle) and SFPD incident reports (sf) are supported.\n"
    "Public open data — delayed/redacted, not live dispatch. Not for emergencies: call 911.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("safety", "Public-safety incident feeds from open city data")
    def safety_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "safety status",
        "Verified safety feeds, coverage, lag notes and ethics",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def safety_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SafetyStore(ctx.services).status()
        except SafetyError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"safety status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Safety Feed: {len(result['verified_cities'])} verified feed(s) "
            f"({', '.join(result['verified_cities'])}) · timeout {result['timeout_seconds']:.0f}s",
        ]
        for source in result.get("sources") or []:
            lines.append(
                f"  {source['city']} — {source['name']} ({source['dataset_id']}) · "
                f"{'verified' if source['verified'] else 'unverified'} {source['verified_at'] or ''}"
            )
            lines.append(f"      {source['update_cadence']}")
            lines.append(f"      lag: {source['lag_note']}")
        lines.append("  Not for emergencies — call 911.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "safety sources",
        "Supported city datasets, endpoints and field mappings",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def safety_sources_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SafetyStore(ctx.services).sources()
        except SafetyError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"safety sources failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Safety sources ({result['count']} verified dataset(s)):"]
        for source in result.get("sources") or []:
            lines.append(
                f"  {source['city']} — {source['name']} ({source['dataset_id']})"
            )
            lines.append(f"      API: {source['api_endpoint']}")
            lines.append(f"      Portal: {source['portal_url']}")
            lines.append(f"      Fields: {json.dumps(source['fields'], ensure_ascii=False)}")
        lines.append(DISCLAIMER)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "safety incidents",
        "Recent incidents from a verified open city safety feed",
        arguments=(
            CliArgument("--city", "Verified city feed: seattle or sf"),
            CliArgument("--since-hours", "Look-back window in hours (1-48, default 6)", kind=int, default=6),
            CliArgument("--type", "Optional case-insensitive type/category substring filter"),
            CliArgument("--limit", "Maximum incidents (1-25, default 20)", kind=int, default=20),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def safety_incidents_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = args.get("city")
        if not city:
            return CliResult("✗ --city is required (seattle or sf).", 1)
        try:
            result = SafetyStore(ctx.services).incidents(
                str(city),
                since_hours=int(args["since_hours"]) if args.get("since_hours") is not None else 6,
                type=args.get("type"),
                limit=int(args["limit"]) if args.get("limit") is not None else 20,
            )
        except SafetyError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"safety incidents failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Safety incidents ({result['city']}): {result['count']} item(s) in last "
            f"{result['since_hours']}h — fetched {result['fetched_at']} ({result['source']})"
        ]
        for item in result.get("incidents") or []:
            line = f"  [{item['type']}] {item['datetime']}"
            if item.get("address"):
                line += f" · {item['address']}"
            if item.get("id"):
                line += f" (id {item['id']})"
            if item.get("status"):
                line += f" · {item['status']}"
            lines.append(line)
        if not result.get("incidents"):
            lines.append("  No matching incidents in the queried window.")
            if result.get("feed_latest_incident_at"):
                lines.append(
                    f"  Newest matching item in the feed overall: {result['feed_latest_incident_at']} "
                    "(feed may lag)."
                )
        if result.get("feed_data_as_of"):
            lines.append(f"  Feed data_as_of: {result['feed_data_as_of']}")
        lines.append("")
        lines.append(result.get("disclaimer") or DISCLAIMER)
        return CliResult("\n".join(lines))
