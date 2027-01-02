"""CLI for ``eva avalanche status|regions|forecast|weather``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import AvalancheError, AvalancheStore

ROOT_HELP = (
    "Usage: eva avalanche status [--json]\n"
    "       eva avalanche regions [QUERY] [--json]\n"
    "       eva avalanche forecast REGION [--json]\n"
    "       eva avalanche weather LAT LON [--json]\n"
    "\n"
    "  status     Sources, limits, timeout and safety notes (no network)\n"
    "  regions    List Avalanche Canada forecast regions (optional filter)\n"
    "  forecast   Current forecast for a region (slug, id or name substring)\n"
    "  weather    3-day Open-Meteo mountain weather and freezing level\n"
    "\n"
    "Avalanche forecasts are guidance only: check the official forecast at\n"
    "avalanche.ca, carry a transceiver/probe/shovel and get avalanche training.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    ac = result["sources"]["avalanche_canada"]
    om = result["sources"]["open_meteo"]
    lines = [
        f"Avalanche Watch {result['version']} · timeout {result['timeout_seconds']}s · "
        f"{result['coverage']}",
        "  sources:",
        f"    avalanche-canada  {ac['base_url']} (keyless; /metadata, /products/{{slug}})",
        f"    open-meteo        {om['endpoint']} (keyless; CC BY 4.0)",
        f"  safety: {result['safety']}",
        "  disclaimers:",
    ]
    for line in result["disclaimers"]:
        lines.append(f"    - {line}")
    return "\n".join(lines)


def _format_regions(result: Mapping[str, Any]) -> str:
    head = f"{result['count']} Avalanche Canada forecast region(s)"
    if result.get("query"):
        head += f" matching {result['query']!r}"
    lines = [head]
    for row in result["regions"]:
        bits = [str(row.get("name") or "(unnamed)")]
        if row.get("agency"):
            bits.append(str(row["agency"]))
        if row.get("highest_danger"):
            danger = str(row["highest_danger"])
            display = row.get("highest_danger_display")
            bits.append(f"danger {danger}" + (f" ({display})" if display else ""))
        if row.get("slug"):
            bits.append(str(row["slug"]))
        lines.append("  " + " · ".join(bits))
    lines.append("  note: the API has no province field; `agency` and `name` give context.")
    return "\n".join(lines)


def _format_forecast(result: Mapping[str, Any]) -> str:
    if result.get("ambiguous"):
        lines = [
            f"{result['count']} regions match {result.get('query')!r} — pick an exact "
            "name, id or slug:"
        ]
        for choice in result.get("choices") or []:
            bits = [str(choice.get("name") or "(unnamed)")]
            if choice.get("agency"):
                bits.append(str(choice["agency"]))
            if choice.get("slug"):
                bits.append(str(choice["slug"]))
            lines.append("  " + " · ".join(bits))
        if result.get("note"):
            lines.append(f"  {result['note']}")
        return "\n".join(lines)

    region = result.get("region") or {}
    lines = [
        f"{_dash(region.get('name'))} — {_dash(region.get('agency'))}",
        f"  issued {_dash(result.get('issued'))} · valid until {_dash(result.get('valid_until'))}"
        + (f" · forecaster {result['forecaster']}" if result.get("forecaster") else ""),
        f"  danger: alpine {_dash((result.get('danger') or {}).get('alpine'))} · "
        f"treeline {_dash((result.get('danger') or {}).get('treeline'))} · "
        f"below treeline {_dash((result.get('danger') or {}).get('below_treeline'))}",
    ]
    for problem in result.get("problems") or []:
        bits = [str(problem.get("type") or "(problem)")]
        if problem.get("likelihood"):
            bits.append(f"likelihood {problem['likelihood']}")
        if problem.get("size"):
            bits.append(f"size {problem['size']}")
        if problem.get("elevation"):
            bits.append("elev " + "/".join(problem["elevation"]))
        if problem.get("aspects"):
            bits.append("aspects " + "/".join(problem["aspects"]))
        lines.append("  problem: " + " · ".join(bits))
        if problem.get("description"):
            text = str(problem["description"])
            if len(text) > 240:
                text = text[:239].rstrip() + "…"
            lines.append(f"    {text}")
    confidence = result.get("confidence") or {}
    if confidence.get("rating"):
        lines.append(f"  confidence: {confidence['rating']}")
    for statement in confidence.get("statements") or []:
        lines.append(f"    {statement}")
    if result.get("highlights"):
        lines.append(f"  highlights: {result['highlights']}")
    if result.get("url"):
        lines.append(f"  source: {result['url']}")
    lines.append(
        "  SAFETY: guidance only — check avalanche.ca, carry transceiver/probe/shovel, "
        "get training. Not a substitute for official advice."
    )
    return "\n".join(lines)


def _format_weather(result: Mapping[str, Any]) -> str:
    requested = result.get("requested") or {}
    lines = [
        f"Mountain weather at {requested.get('latitude')}, {requested.get('longitude')} "
        f"· elevation {_dash(result.get('elevation_m'))} m · {_dash(result.get('timezone'))}"
    ]
    for day in result.get("daily") or []:
        lines.append(
            f"  {day.get('date')}: max {_dash(day.get('tmax_c'))}°C · min "
            f"{_dash(day.get('tmin_c'))}°C · snow {_dash(day.get('snowfall_cm'))} cm · "
            f"wind {_dash(day.get('wind_max_kmh'))} km/h · freezing level "
            f"{_dash(day.get('freezing_level_max_m'))} m"
        )
    lines.append(f"  freezing level max: {_dash(result.get('freezing_level_max_m'))} m")
    lines.append(f"  {result.get('attribution', '')}")
    lines.append(f"  {result.get('note', '')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("avalanche", "Avalanche Watch — Avalanche Canada forecasts and mountain weather")
    def avalanche_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "avalanche status",
        "Avalanche Watch sources, limits and safety notes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def avalanche_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = AvalancheStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "avalanche regions",
        "List Avalanche Canada forecast regions",
        arguments=(
            CliArgument("query", "Optional name/agency filter", optional=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def avalanche_regions_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = AvalancheStore(ctx.services).regions(args.get("query"))
        except AvalancheError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_regions(result))

    @plugin.cli_command(
        "avalanche forecast",
        "Current Avalanche Canada forecast for a region",
        arguments=(
            CliArgument("region", "Region slug, id or name substring"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def avalanche_forecast_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = AvalancheStore(ctx.services).forecast(args.get("region"))
        except AvalancheError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_forecast(result))

    @plugin.cli_command(
        "avalanche weather",
        "3-day Open-Meteo mountain weather and freezing level",
        arguments=(
            CliArgument("lat", "Latitude (-90 to 90)", kind=float),
            CliArgument("lon", "Longitude (-180 to 180)", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def avalanche_weather_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = AvalancheStore(ctx.services).weather(
                args.get("lat"), args.get("lon")
            )
        except AvalancheError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_weather(result))
