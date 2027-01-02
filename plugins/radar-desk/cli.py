"""CLI for ``eva radar status|frames|tile``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import RadarError, RadarStore

ROOT_HELP = (
    "Usage: eva radar status [--json]\n"
    "       eva radar frames [--kind past|nowcast|all] [--limit N] [--json]\n"
    "       eva radar tile LAT LON [--zoom Z] [--size 256|512] [--color 1-8]\n"
    "                        [--kind past|nowcast|all] [--no-smooth] [--no-snow] [--json]\n"
    "\n"
    "  status     RainViewer source, limits, attribution and caveats (no network)\n"
    "  frames     List radar frames (past ~2h, optional nowcast); latest kept\n"
    "  tile       Build a slippy-map tile URL for LAT LON and zoom (no download)\n"
    "\n"
    "RainViewer is a third-party service, not an official weather authority.\n"
    "Attribution \"Weather data by RainViewer\" with a link to rainviewer.com is\n"
    "mandatory. Not for aviation, marine navigation or life-safety decisions —\n"
    "official weather service warnings prevail.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    rv = result["sources"]["rainviewer"]
    lines = [
        f"Radar Desk {result['version']} · keyless · timeout {result['timeout_seconds']}s",
        f"  source:      {rv['name']} — {rv['metadata_url']}",
        f"  tile format: {rv['tile_url_format']}",
        f"  docs:        {rv['docs']}",
        f"  attribution: {result['attribution']}",
        "  limits:",
        f"    frames {result['limits']['frames_default_limit']} default / "
        f"{result['limits']['frames_limit_max']} max · zoom 1-"
        f"{result['limits']['zoom_max']} (docs max {result['limits']['documented_max_zoom']}) · "
        f"sizes {','.join(str(s) for s in result['limits']['tile_sizes'])} · "
        f"colors {result['limits']['color_schemes'][0]}-{result['limits']['color_schemes'][-1]}",
        "  caveats:",
    ]
    for caveat in result.get("caveats") or []:
        lines.append(f"    - {caveat}")
    lines.append(f"  safety: {result['safety']}")
    return "\n".join(lines)


def _format_frames(result: Mapping[str, Any]) -> str:
    available = result.get("available") or {}
    lines = [
        f"{result['count']} radar frame(s) ({result['kind']}) · matched "
        f"{result['matched']} · available past={available.get('past', 0)} "
        f"nowcast={available.get('nowcast', 0)} · generated "
        f"{_dash(result.get('generated_iso'))}"
    ]
    for frame in result.get("frames") or []:
        lines.append(
            f"  {_dash(frame.get('time_iso'))}  {frame.get('kind', 'past'):<7}  "
            f"{frame.get('path')}  {frame.get('tile_url_template')}"
        )
    if result.get("note"):
        lines.append(f"  note: {result['note']}")
    lines.append(f"  {result.get('attribution', '')}")
    return "\n".join(lines)


def _format_tile(result: Mapping[str, Any]) -> str:
    tile = result.get("tile") or {}
    frame = result.get("frame") or {}
    lines = [
        f"radar tile z={_dash(tile.get('z'))} x={_dash(tile.get('x'))} y={_dash(tile.get('y'))} "
        f"· frame {_dash(frame.get('time_iso'))} ({_dash(frame.get('kind'))})",
        f"  {result.get('url')}",
    ]
    if result.get("warning"):
        lines.append(f"  warning: {result['warning']}")
    if result.get("color_note"):
        lines.append(f"  color: {result['color_note']}")
    lines.append(f"  {result.get('note', '')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("radar", "Radar Desk — RainViewer weather-radar frames and tile URLs")
    def radar_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "radar status",
        "Radar Desk sources, limits, attribution and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def radar_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RadarStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "radar frames",
        "List RainViewer radar frames (past, nowcast or all)",
        arguments=(
            CliArgument("--kind", "Frame set", choices=("past", "nowcast", "all")),
            CliArgument("--limit", "Max frames (1-30, latest kept)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def radar_frames_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RadarStore(ctx.services).frames(args.get("kind"), args.get("limit"))
        except RadarError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_frames(result))

    @plugin.cli_command(
        "radar tile",
        "Build a RainViewer tile URL for a coordinate and zoom",
        arguments=(
            CliArgument("lat", "Latitude (-90 to 90)", kind=float),
            CliArgument("lon", "Longitude (-180 to 180)", kind=float),
            CliArgument("--zoom", "Slippy zoom 1-10 (default 7)", kind=int),
            CliArgument("--size", "Tile size 256 or 512", kind=int),
            CliArgument("--color", "Color scheme 1-8 (default 2)", kind=int),
            CliArgument("--kind", "Frame set", choices=("past", "nowcast", "all")),
            CliArgument("--smooth", "Smooth the image (default on)", flag=True, negatable=True),
            CliArgument("--snow", "Snow colouring (default on)", flag=True, negatable=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def radar_tile_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RadarStore(ctx.services).tile_url(
                args.get("lat"),
                args.get("lon"),
                args.get("zoom"),
                args.get("size"),
                args.get("color"),
                args.get("smooth"),
                args.get("snow"),
                args.get("kind"),
            )
        except RadarError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_tile(result))
