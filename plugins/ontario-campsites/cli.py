"""CLI for ``eva campsites status|parks|availability|rules``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import OntarioCampsitesStore, OntarioError

ROOT_HELP = (
    "Usage: eva campsites status [--json]\n"
    "       eva campsites parks [--region REGION] [--query TEXT] [--limit N] [--json]\n"
    "       eva campsites availability (--park NAME | --map-id ID) --start-date YYYY-MM-DD\n"
    "                               [--nights N] [--party-size N] [--include-sites] [--json]\n"
    "       eva campsites rules [--json]\n"
    "\n"
    "Read-only Ontario Parks campsite lookup. Never books, holds or pays for a site."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _store(ctx: CliContext) -> OntarioCampsitesStore:
    return OntarioCampsitesStore(ctx.services)


def _opt_int(args: Mapping[str, Any], name: str, default: int) -> int:
    value = args.get(name)
    return default if value is None else int(value)


def register(plugin) -> None:
    @plugin.cli_command("campsites", "Ontario Parks campsite lookup (read-only)")
    def campsites_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "campsites status",
        "API host, cache age, rules notes and safety",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def campsites_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _store(ctx).status()
        except OntarioError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        cache = result["cache"]
        age = "none" if cache["age_hours"] is None else f"{cache['age_hours']}h"
        state = "fresh" if cache["fresh"] else ("stale" if cache["valid"] else "missing")
        return CliResult(
            f"Ontario Campsites: host {result['host']} · cache {age} ({state}, "
            f"{cache['ttl_hours']}h TTL, {cache['park_count']} parks) · "
            f"API live-verified: {'yes' if result['api']['live_verified'] else 'no'} · "
            "read-only (no booking or payment)"
        )

    @plugin.cli_command(
        "campsites parks",
        "List Ontario Parks parks and campground maps",
        arguments=(
            CliArgument("--region", "Region filter (Algonquin, Northern, Near North, Southwest and Central, Southeast)"),
            CliArgument("--query", "Park/campground name search"),
            CliArgument("--limit", "Maximum parks to return", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def campsites_parks_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _store(ctx).parks(
                region=args.get("region"),
                query=args.get("query"),
                limit=_opt_int(args, "limit", 50),
            )
        except OntarioError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        parks = result["parks"]
        if not parks:
            return CliResult("No Ontario Parks parks matched.")
        lines = [
            f"  {park['region'] or '—'} · {park['name']} — map_id {park['map_id']}"
            + (f" · rl {park['resource_location_id']}" if park.get("resource_location_id") is not None else "")
            for park in parks
        ]
        if result["truncated"]:
            lines.append(f"  … {result['total_matched'] - result['count']} more (raise --limit up to 100)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "campsites availability",
        "Check Ontario Parks campsite availability for a park map",
        arguments=(
            CliArgument("--park", "Park/campground name from `eva campsites parks`"),
            CliArgument("--map-id", "Park map id (negative integer)", kind=int),
            CliArgument("--start-date", "First night, YYYY-MM-DD"),
            CliArgument("--nights", "Number of nights (default 1)", kind=int),
            CliArgument("--party-size", "Number of people 1-6 (default 2)", kind=int),
            CliArgument("--include-sites", "Include per-site results (capped at 200)", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def campsites_availability_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        if not args.get("park") and args.get("map_id") is None:
            return CliResult(
                "✗ provide --park NAME or --map-id ID; run `eva campsites parks` to find one", 1
            )
        if not args.get("start_date"):
            return CliResult("✗ --start-date YYYY-MM-DD is required", 1)
        try:
            result = _store(ctx).availability(
                park=args.get("park"),
                map_id=args.get("map_id"),
                start_date=args.get("start_date"),
                nights=_opt_int(args, "nights", 1),
                party_size=_opt_int(args, "party_size", 2),
                include_sites=bool(args.get("include_sites")),
            )
        except OntarioError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result.get("ambiguous"):
            lines = [f"Multiple maps match '{result['query']}' — pass --map-id:"]
            lines.extend(
                f"  {match['name']} ({match['region'] or '—'}) — map_id {match['map_id']}"
                for match in result["matches"]
            )
            return CliResult("\n".join(lines))
        stay = f"{result['nights']} night" + ("s" if result["nights"] != 1 else "")
        return CliResult(
            f"✓ {result['park']} ({result['map_id']}) · {result['start_date']} → "
            f"{result['end_date']} · {stay} · party {result['party_size']}: "
            f"{result['available_sites']} available · {result['partial_sites']} partial · "
            f"{result['unavailable_sites']} unavailable / {result['total_sites']} sites\n"
            f"  Book only on the official site: {result['booking_url']}"
        )

    @plugin.cli_command(
        "campsites rules",
        "Ontario Parks reservation rules (official page with stored fallback)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def campsites_rules_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = _store(ctx).rules()
        except OntarioError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Ontario Parks rules ({result['source']}) — {result['source_url']}"]
        for item in result["rules"]:
            mark = "✓" if item.get("verified") else ("?" if item.get("verified") is None else "!")
            lines.append(f"  {mark} {item['topic']}: {item['rule']}")
        if result["source"] != "live":
            lines.append(f"  Note: {result['note']}")
        return CliResult("\n".join(lines))
