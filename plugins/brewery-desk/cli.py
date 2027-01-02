"""CLI for ``eva brewery status|search|detail|types``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import BreweryError, detail, search, status, types

ROOT_HELP = (
    "Usage: eva brewery status [--json]\n"
    "       eva brewery search [query] [--city CITY] [--state STATE]\n"
    "                           [--country COUNTRY] [--type TYPE] [--postal CODE]\n"
    "                           [--limit N] [--json]\n"
    "       eva brewery detail <id> [--json]\n"
    "       eva brewery types [--json]\n"
    "\n"
    "Brewery data: Open Brewery DB (keyless, community-maintained). US coverage is\n"
    "strongest and international coverage is uneven; by_state needs the full state\n"
    "name (no abbreviations). No hours, menus or bar/cafe inventory — verify before\n"
    "visiting. Discovery aid only; drink responsibly."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("brewery", "Brewery Desk — Open Brewery DB finder")
    def brewery_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "brewery status",
        "Show brewery desk source, coverage and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def brewery_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except BreweryError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            "Brewery desk: Open Brewery DB · keyless · 12,875 entries (US 65.8%) · "
            "community-maintained, verify before visiting · no bar/cafe inventory · "
            "drink responsibly"
        )

    @plugin.cli_command(
        "brewery search",
        "Search Open Brewery DB for breweries",
        arguments=(
            CliArgument("query", "Brewery name search term (optional)", optional=True),
            CliArgument("--city", "City filter"),
            CliArgument("--state", "Full state/province name (no abbreviations)"),
            CliArgument("--country", "Country filter"),
            CliArgument("--type", "Brewery type value (see `eva brewery types`)"),
            CliArgument("--postal", "Postal or ZIP code"),
            CliArgument("--limit", "Max results 1-25 (default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def brewery_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                query=args.get("query"),
                city=args.get("city"),
                state=args.get("state"),
                country=args.get("country"),
                brewery_type=args.get("type"),
                postal=args.get("postal"),
                limit=args.get("limit") if args.get("limit") is not None else None,
            )
        except BreweryError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        filters = ", ".join(f"{key}={value}" for key, value in result["filters"].items())
        lines = [f"Open Brewery DB — {result['count']} result(s) [{filters}]"]
        for row in result["results"]:
            head = f"  • {row['name']}"
            if row.get("type"):
                head += f" ({row['type']})"
            place = ", ".join(
                part
                for part in (
                    row.get("address"),
                    row.get("city"),
                    row.get("state"),
                    row.get("postal"),
                    row.get("country"),
                )
                if part
            )
            line = head + (f" — {place}" if place else "")
            if row.get("website"):
                line += f" · {row['website']}"
            lines.append(line)
        for note in result.get("notes") or []:
            lines.append(f"  Note: {note}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "brewery detail",
        "Fetch one Open Brewery DB brewery",
        arguments=(
            CliArgument("id", "Open Brewery DB brewery id"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def brewery_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = detail(ctx.services, args.get("id"))
        except BreweryError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        head = result["name"]
        if result.get("type"):
            head += f" ({result['type']})"
        lines = [f"Brewery: {head}"]
        if result.get("address"):
            address = result["address"]
            for key in ("address_2", "address_3"):
                if result.get(key):
                    address += f", {result[key]}"
            lines.append(f"  Address: {address}")
        place = ", ".join(
            part
            for part in (
                result.get("city"),
                result.get("state"),
                result.get("postal"),
                result.get("country"),
            )
            if part
        )
        if place:
            lines.append(f"  Place: {place}")
        if result.get("lat") is not None and result.get("lon") is not None:
            lines.append(f"  Coordinates: {result['lat']}, {result['lon']}")
        if result.get("phone"):
            lines.append(f"  Phone: {result['phone']}")
        if result.get("website"):
            lines.append(f"  Website: {result['website']}")
        lines.append(f"  ID: {result['id']}")
        for note in result.get("notes") or []:
            lines.append(f"  Note: {note}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "brewery types",
        "List Open Brewery DB brewery types",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def brewery_types_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = types(ctx.services)
        except BreweryError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("types", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Open Brewery DB types ({result['count']}):"]
        for item in result["types"]:
            flags = []
            if item.get("deprecated"):
                flags.append("deprecated")
            if not item.get("documented"):
                flags.append("dataset-only")
            suffix = f" [{', '.join(flags)}]" if flags else ""
            lines.append(f"  {item['value']}{suffix} — {item['description']}")
        return CliResult("\n".join(lines))
