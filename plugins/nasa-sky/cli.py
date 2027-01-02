"""CLI for ``eva nasa status|apod|neos|mars``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import NasaError, apod, mars, neos, status

ROOT_HELP = (
    "Usage: eva nasa status [--json]\n"
    "       eva nasa apod [--date YYYY-MM-DD] [--json]\n"
    "       eva nasa neos [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD] [--json]\n"
    "       eva nasa mars [--rover curiosity|opportunity|spirit|perseverance] "
    "[--sol N] [--limit N] [--json]\n"
    "\n"
    "NASA Open APIs (APOD, NeoWs, Mars Rover Photos). api_key defaults to DEMO_KEY "
    "(rate-limited); set api_key or NASA_API_KEY for regular use."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("nasa", "NASA APOD, near-Earth objects and Mars rover photos")
    def nasa_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "nasa status",
        "Show NASA API key source and available services",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nasa_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except NasaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        demo = " (demo key — rate limited)" if result["demo_key"] else ""
        return CliResult(
            f"NASA sky: key source {result['api_key_source']}{demo} · services "
            f"{','.join(sorted(result['services']))} · rovers {','.join(result['rovers'])}"
        )

    @plugin.cli_command(
        "nasa apod",
        "Astronomy Picture of the Day",
        arguments=(
            CliArgument("--date", help="Date YYYY-MM-DD (default today)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nasa_apod_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = apod(ctx.services, args.get("date"))
        except NasaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"APOD {result['date'] or ''}: {result['title'] or '—'}",
            f"{result['media_type'] or 'unknown'} · {result['url'] or 'no url'}",
        ]
        if result["explanation"]:
            lines.append(result["explanation"])
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nasa neos",
        "Near-Earth objects for a date range (max 7 days)",
        arguments=(
            CliArgument("--start-date", help="Start date YYYY-MM-DD"),
            CliArgument("--end-date", help="End date YYYY-MM-DD"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nasa_neos_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = neos(ctx.services, args.get("start_date"), args.get("end_date"))
        except NasaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"NEOs {result['start_date']}..{result['end_date']}: "
            f"{result['element_count']} object(s), showing {result['returned']}"
            + (" (truncated)" if result["truncated"] else "")
        ]
        for item in result["objects"]:
            flag = "HAZARDOUS " if item["hazardous"] else ""
            lines.append(
                f"  {item['close_approach_date'] or '—'} {flag}{item['name'] or item['id']}"
            )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "nasa mars",
        "Mars rover photos for one sol",
        arguments=(
            CliArgument(
                "--rover",
                help="curiosity, opportunity, spirit or perseverance",
                choices=("curiosity", "opportunity", "spirit", "perseverance"),
                default="curiosity",
            ),
            CliArgument("--sol", "Martian solar day (0-100000)", kind=int),
            CliArgument("--limit", "Maximum photos (1-25)", kind=int, default=10),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nasa_mars_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = mars(
                ctx.services,
                str(args.get("rover") or "curiosity"),
                args.get("sol"),
                int(args.get("limit", 10)),
            )
        except NasaError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        sol_text = f"sol {result['sol']}" if result["sol"] is not None else "no sol filter"
        lines = [f"Mars {result['rover']} ({sol_text}): {result['count']} photo(s)"]
        for photo in result["photos"]:
            lines.append(
                f"  #{photo['id']} {photo['earth_date'] or '—'} "
                f"{photo['camera'] or '—'} {photo['img_src'] or ''}".rstrip()
            )
        return CliResult("\n".join(lines))
