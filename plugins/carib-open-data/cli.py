"""CLI for ``eva carib status|portals|search|dataset``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import CaribStore, StoreError

ROOT_HELP = (
    "Usage: eva carib status [--json]\n"
    "       eva carib portals [--include-disabled] [--json]\n"
    "       eva carib search <query> [--portal ID] [--limit N] [--json]\n"
    "       eva carib dataset <portal> <id> [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("carib", "Caribbean open-data search across regional portals")
    def carib_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "carib status", "Portal registry, adapters and settings",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def carib_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CaribStore(ctx.services).status()
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        portals = ", ".join(f"{p['id']}={p['adapter']}" for p in result["portals"]) or "—"
        return CliResult(
            f"Carib open data: portals {len(result['portals'])} ({portals}) · "
            f"searchable {','.join(result['searchable_portals']) or '—'}"
        )

    @plugin.cli_command(
        "carib portals", "List Caribbean open-data portals",
        arguments=(
            CliArgument("--include-disabled", "Include disabled portals", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def carib_portals_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CaribStore(ctx.services).portals(bool(args.get("include_disabled")))
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"  {p['id']:<8} {p['adapter']:<15} {'verified' if p['verified'] else p['availability']:<10} {p['name']}"
            for p in result["portals"]
        ]
        return CliResult("\n".join(lines) or "No portals configured.")

    @plugin.cli_command(
        "carib search", "Search Caribbean open-data portals",
        arguments=(
            CliArgument("query", "Keywords to search"),
            CliArgument("--portal", "Portal id (tt, jm, bb, bs, caricom)"),
            CliArgument("--limit", "Max results per portal (1-50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def carib_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CaribStore(ctx.services).search(
                str(args.get("query") or ""),
                args.get("portal"),
                int(args["limit"]) if args.get("limit") is not None else 10,
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['count']} result(s) for “{result['query']}”"]
        for row in result["results"]:
            formats = ",".join(row.get("formats") or []) or "—"
            lines.append(f"  [{row['portal']}] {row['title']} — {row['url']} ({formats})")
        for link in result.get("portal_links") or []:
            lines.append(f"  [{link['portal']}] link-only — {link['url']}")
        for err in result.get("errors") or []:
            lines.append(f"  ! {err['portal']}: {err['error']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "carib dataset", "Dataset detail from one portal",
        arguments=(
            CliArgument("portal", "Portal id (tt, jm, bb, bs, caricom)"),
            CliArgument("id", "Dataset identifier from carib search"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def carib_dataset_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CaribStore(ctx.services).dataset(str(args.get("portal") or ""), str(args.get("id") or ""))
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['title']} [{result['portal']}]",
            result.get("url") or "",
            result.get("description") or "",
            f"formats: {', '.join(result.get('formats') or []) or '—'} · updated: {result.get('updated') or '—'}",
            f"licence: {result.get('licence') or '—'}",
        ]
        for res in result.get("resources") or []:
            lines.append(f"  - {res.get('title') or 'resource'} ({res.get('format') or '—'}): {res.get('url') or ''}")
        return CliResult("\n".join(line for line in lines if line is not None))
