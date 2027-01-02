"""CLI for ``eva parks status|search|detail|alerts|campgrounds``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import DEFAULT_LIMIT, ParksStore, StoreError

ROOT_HELP = (
    "Usage: eva parks status [--json]\n"
    "       eva parks search [--query TEXT] [--state ST] [--country us|ca]\n"
    "                         [--source all|nps|ridb] [--limit N] [--json]\n"
    "       eva parks detail <nps|ridb> <id> [--json]\n"
    "       eva parks alerts [--country us|ca] [--state ST] [--park-code CODE]\n"
    "                        [--limit N] [--json]\n"
    "       eva parks campgrounds [--query TEXT] [--state ST] [--country us|ca]\n"
    "                             [--source all|nps|ridb] [--limit N] [--json]\n"
    "\n"
    "Public-lands planner: NPS API v1 and Recreation.gov RIDB (free keys needed) plus a\n"
    "link-only Parks Canada registry. Keys are read from settings or environment.\n"
)

_COUNTRIES = ("us", "ca")
_SOURCES = ("all", "nps", "ridb")
_DETAIL_SOURCES = ("nps", "ridb")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _limit(args: Mapping[str, Any]) -> int | None:
    return int(args["limit"]) if args.get("limit") is not None else None


def register(plugin) -> None:
    @plugin.cli_command("parks", "Parks Desk — US and Canadian public-lands planner")
    def parks_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "parks status",
        "Providers, key configuration, limits and attribution",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def parks_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParksStore(ctx.services).status()
        except StoreError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        providers = result["providers"]
        return CliResult(
            "Parks Desk: "
            f"NPS {'configured' if providers['nps']['configured'] else 'not configured'} · "
            f"RIDB {'configured' if providers['ridb']['configured'] else 'not configured'} · "
            "Parks Canada link-only · "
            f"timeout {result['timeout_seconds']:g}s"
        )

    @plugin.cli_command(
        "parks search",
        "Search NPS/RIDB parks or Parks Canada links",
        arguments=(
            CliArgument("--query", "Search text"),
            CliArgument("--state", "2-letter US state code (e.g. CA)"),
            CliArgument("--country", "us (default) or ca", choices=_COUNTRIES),
            CliArgument("--source", "all (default), nps or ridb", choices=_SOURCES),
            CliArgument("--limit", "Max results (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parks_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParksStore(ctx.services).search(
                args.get("query"),
                state=args.get("state"),
                country=str(args.get("country") or "us"),
                source=str(args.get("source") or "all"),
                limit=_limit(args) if args.get("limit") is not None else DEFAULT_LIMIT,
            )
        except StoreError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result.get("link_only"):
            lines = ["Parks Canada — link-only registry:"]
            for row in result.get("results") or []:
                lines.append(f"  {row['name']} — {row['url']}")
            for note in result.get("notes") or []:
                lines.append(f"Note: {note}")
            return CliResult("\n".join(lines))
        lines = [f"Parks — {result['country']} ({result['count']} result(s)):"]
        for row in result["results"]:
            state = f" [{row['state']}]" if row.get("state") else ""
            lines.append(f"  [{row['source']}] {row['name']} ({row['id']}){state}")
            if row.get("description_short"):
                lines.append(f"      {row['description_short']}")
            if row.get("url"):
                lines.append(f"      {row['url']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "parks detail",
        "NPS park or RIDB recreation area/facility detail",
        arguments=(
            CliArgument("source", "nps or ridb", choices=_DETAIL_SOURCES),
            CliArgument("id", "NPS parkCode (e.g. yose) or RIDB numeric id"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parks_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParksStore(ctx.services).detail(
                str(args.get("source") or ""), args.get("id") or ""
            )
        except StoreError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name']} [{result['source']}/{result['type']}]"
            + (f" — {result['state']}" if result.get("state") else "")
        ]
        if result.get("facility_type"):
            lines.append(f"Facility type: {result['facility_type']}")
        if result.get("description"):
            lines.append(str(result["description"]))
        for hour in result.get("hours") or []:
            label = f"{hour['name']}: " if hour.get("name") else ""
            if hour.get("description"):
                lines.append(f"Hours: {label}{hour['description']}")
        for fee in result.get("fees") or []:
            bits = [str(fee.get(key)) for key in ("title", "cost", "description") if fee.get(key)]
            lines.append(f"Fee: {' — '.join(bits)}")
        contact = result.get("contact")
        if contact:
            lines.append(
                "Contact: "
                + " · ".join(
                    str(contact[key]) for key in ("phone", "email") if contact.get(key)
                )
            )
        activities = result.get("activities") or []
        if activities:
            lines.append(f"Activities: {', '.join(activities)}")
        if result.get("url"):
            lines.append(str(result["url"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "parks alerts",
        "NPS alerts by state or park code (or Parks Canada link-only note)",
        arguments=(
            CliArgument("--country", "us (default) or ca", choices=_COUNTRIES),
            CliArgument("--state", "2-letter US state code (e.g. CA)"),
            CliArgument("--park-code", "NPS park code (e.g. yose)"),
            CliArgument("--limit", "Max alerts (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parks_alerts_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParksStore(ctx.services).alerts(
                country=str(args.get("country") or "us"),
                state=args.get("state"),
                park_code=args.get("park_code"),
                limit=_limit(args) if args.get("limit") is not None else DEFAULT_LIMIT,
            )
        except StoreError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("alerts", exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result.get("link_only"):
            lines = ["Parks Canada — no machine-readable alerts feed (link-only):"]
            for link in result.get("links") or []:
                lines.append(f"  {link['name']} — {link['url']}")
            for note in result.get("notes") or []:
                lines.append(f"Note: {note}")
            return CliResult("\n".join(lines))
        lines = [f"NPS alerts — {result['count']} of {result.get('total') or result['count']}:"]
        for alert in result["alerts"]:
            category = f" [{alert['category']}]" if alert.get("category") else ""
            lines.append(
                f"  {alert.get('park_code') or '—'}{category} {alert['title']}"
            )
            if alert.get("description_short"):
                lines.append(f"      {alert['description_short']}")
            if alert.get("url"):
                lines.append(f"      {alert['url']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "parks campgrounds",
        "NPS and RIDB campgrounds (or Parks Canada links)",
        arguments=(
            CliArgument("--query", "Search text"),
            CliArgument("--state", "2-letter US state code (e.g. CA)"),
            CliArgument("--country", "us (default) or ca", choices=_COUNTRIES),
            CliArgument("--source", "all (default), nps or ridb", choices=_SOURCES),
            CliArgument("--limit", "Max campgrounds (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def parks_campgrounds_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ParksStore(ctx.services).campgrounds(
                args.get("query"),
                state=args.get("state"),
                country=str(args.get("country") or "us"),
                source=str(args.get("source") or "all"),
                limit=_limit(args) if args.get("limit") is not None else DEFAULT_LIMIT,
            )
        except StoreError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("campgrounds", exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result.get("link_only"):
            lines = ["Parks Canada — campgrounds are link-only:"]
            for link in result.get("links") or []:
                lines.append(f"  {link['name']} — {link['url']}")
            for note in result.get("notes") or []:
                lines.append(f"Note: {note}")
            return CliResult("\n".join(lines))
        lines = [f"Campgrounds — {result['country']} ({result['count']} result(s)):"]
        for row in result["campgrounds"]:
            bits = [f"[{row['source']}] {row['name']}"]
            if row.get("park"):
                bits.append(f"park {row['park']}")
            if row.get("state"):
                bits.append(str(row["state"]))
            if row.get("sites") is not None:
                bits.append(f"{row['sites']} sites")
            lines.append("  " + " · ".join(bits))
            if row.get("amenities_short"):
                lines.append(f"      {row['amenities_short']}")
            if row.get("reservation_url"):
                lines.append(f"      Reserve: {row['reservation_url']}")
            elif row.get("url"):
                lines.append(f"      {row['url']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        return CliResult("\n".join(lines))
