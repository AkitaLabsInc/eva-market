"""CLI for ``eva open-data status|search|dataset``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import OpenDataError, dataset, search, status

ROOT_HELP = (
    "Usage: eva open-data status [--json]\n"
    "       eva open-data search QUERY [--portal PORTAL] [--limit N] [--json]\n"
    "       eva open-data dataset PORTAL ID [--json]\n"
    "\n"
    "Searches configured public open-data portals (CKAN, Socrata, ArcGIS Hub, "
    "Data.gov Catalog API). Portal selectors are validated against the configured "
    "allowlist; arbitrary URLs are refused."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("open-data", "Search public open-data portals")
    def open_data_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "open-data status",
        "List configured open-data portals and allowlisted hosts",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def open_data_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except OpenDataError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Open data explorer: {result['count']} portal(s)"]
        for portal in result["portals"]:
            lines.append(f"  {portal['id']} ({portal['platform']}) {portal['url']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "open-data search",
        "Search datasets across configured portals",
        arguments=(
            CliArgument("query", help="Dataset keywords"),
            CliArgument("--portal", help="Configured portal id, base URL or host"),
            CliArgument("--limit", "Maximum results (1-50)", kind=int, default=10),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def open_data_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                str(args.get("query") or ""),
                args.get("portal"),
                int(args.get("limit", 10)),
            )
        except OpenDataError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['count']} result(s) for '{result['query']}'"]
        for item in result["results"]:
            formats = ",".join(item["formats"]) or "—"
            license_text = item["license"] or "licence unknown"
            lines.append(
                f"  [{item['portal']}] {item['title']} · {formats} · {license_text}\n"
                f"    {item['url']}"
            )
        for source in result["sources"]:
            if source["error"]:
                lines.append(f"  ! {source['portal']}: {source['error']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "open-data dataset",
        "Fetch CKAN metadata for one dataset",
        arguments=(
            CliArgument("portal", help="Configured CKAN portal id, base URL or host"),
            CliArgument("id", help="CKAN dataset id or name"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def open_data_dataset_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = dataset(
                ctx.services,
                str(args.get("portal") or ""),
                str(args.get("id") or ""),
            )
        except OpenDataError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['title']} ({result['portal']})",
            f"URL: {result['url']}",
            f"Formats: {', '.join(result['formats']) or '—'}",
            f"Licence: {result['license'] or 'unknown'}",
            f"Resources: {result['resource_count']}",
        ]
        for resource in result["resources"][:20]:
            lines.append(
                f"  {resource['name'] or 'resource'} [{resource['format'] or '—'}] "
                f"{resource['url'] or ''}".rstrip()
            )
        return CliResult("\n".join(lines))
