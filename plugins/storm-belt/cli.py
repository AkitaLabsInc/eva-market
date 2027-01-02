"""CLI for ``eva storm status|active|track|outlook|alerts``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import BASINS, StormError, StormStore

ROOT_HELP = (
    "Usage: eva storm status [--json]\n"
    "       eva storm active [--basin atlantic|east_pacific|central_pacific] [--json]\n"
    "       eva storm track --storm ID_OR_NAME [--json]\n"
    "       eva storm outlook [--basin atlantic|east_pacific|central_pacific] [--json]\n"
    "       eva storm alerts (--state XX | --lat LAT --lon LON) [--json]\n"
    "\n"
    "  status   NHC feed status, active count, data freshness and season note\n"
    "  active   Active tropical cyclones from NHC CurrentStorms.json\n"
    "  track    Forecast track points from NHC's forecast-track KMZ\n"
    "  outlook  NHC Tropical Weather Outlook text for a basin\n"
    "  alerts   US NWS tropical watches/warnings by state or point\n"
    "\n"
    "Keyless NOAA/NHC public feeds; informational only, not official safety advice.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _coord_label(lat: float, lon: float) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"{abs(lat):.1f}{ns}, {abs(lon):.1f}{ew}"


def _format_status(result: Mapping[str, Any]) -> str:
    counts = result.get("active_by_basin") or {}
    lines = [
        f"Storm Belt: {result.get('active_count', 0)} active tropical cyclone(s) — "
        f"Atlantic {counts.get('atlantic', 0)}, East Pacific {counts.get('east_pacific', 0)}, "
        f"Central Pacific {counts.get('central_pacific', 0)}"
    ]
    freshness = result.get("data_freshness") or {}
    lines.append(
        f"  fetched {result.get('fetched_at', '—')} · latest storm update "
        f"{freshness.get('latest_storm_update') or '—'} · GIS feed "
        f"{freshness.get('gis_feed_published') or '—'}"
    )
    for storm in result.get("active_storms") or []:
        intensity = storm.get("intensity_kt")
        suffix = f" · {intensity} kt" if intensity is not None else ""
        lines.append(
            f"  - {storm.get('name')} ({storm.get('id')}) "
            f"[{storm.get('classification') or '?'}]{suffix}"
        )
    if result.get("season_note"):
        lines.append("")
        lines.append(str(result["season_note"]))
    for err in result.get("errors") or []:
        lines.append(f"  ! {err.get('source', 'feed')}: {err.get('error', 'failed')}")
    return "\n".join(lines)


def _format_active(result: Mapping[str, Any]) -> str:
    lines = [
        f"Active tropical cyclones: {result.get('count', 0)} "
        f"(fetched {result.get('fetched_at', '—')})"
    ]
    storms = result.get("storms") or []
    if not storms:
        lines.append("  None listed by NHC CurrentStorms.json for this filter.")
    for storm in storms:
        label = storm.get("classification_name") or storm.get("classification") or "Storm"
        line = f"  {label} {storm.get('name')} ({storm.get('id')}, {storm.get('basin')})"
        if storm.get("intensity_kt") is not None:
            line += f" · {storm['intensity_kt']} kt"
        if storm.get("pressure_mb") is not None:
            line += f" · {storm['pressure_mb']} mb"
        position = storm.get("position")
        if position and position.get("label"):
            line += f" · {position['label']}"
        movement = storm.get("movement")
        if movement and movement.get("text"):
            line += f" · moving {movement['text']}"
        if storm.get("advisory_time"):
            line += f" · advisory {storm['advisory_time']}"
        lines.append(line)
        if storm.get("public_advisory_url"):
            lines.append(f"      {storm['public_advisory_url']}")
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def _format_track(result: Mapping[str, Any]) -> str:
    storm = result.get("storm") or {}
    lines = [f"Forecast track: {storm.get('name')} ({storm.get('id')})"]
    advisory = result.get("advisory") or {}
    detail = []
    if advisory.get("adv_num"):
        detail.append(f"advisory {advisory['adv_num']}")
    if advisory.get("issuance"):
        detail.append(f"issued {advisory['issuance']}")
    if detail:
        lines.append("  " + " · ".join(detail))
    points = result.get("forecast_points") or []
    if result.get("track_available") and points:
        for point in points:
            line = (
                f"  +{point.get('hour')}h {_coord_label(float(point['lat']), float(point['lon']))}"
            )
            if point.get("max_wind_kt") is not None:
                line += f" · {point['max_wind_kt']} kt"
            if point.get("valid_at"):
                line += f" · valid {point['valid_at']}"
            lines.append(line)
    else:
        lines.append(f"  {result.get('message') or 'Forecast track is not available.'}")
    links = result.get("links") or {}
    for key in (
        "public_advisory_url",
        "forecast_advisory_url",
        "discussion_url",
        "graphics_url",
    ):
        if links.get(key):
            lines.append(f"  {key}: {links[key]}")
    if result.get("kmz_url"):
        lines.append(f"  kmz_url: {result['kmz_url']}")
    if result.get("disclosure"):
        lines.append("")
        lines.append(str(result["disclosure"]))
    return "\n".join(lines)


def _format_outlook(result: Mapping[str, Any]) -> str:
    lines = [f"{result.get('headline', 'Tropical Weather Outlook')} — {result.get('basin')}"]
    meta = []
    if result.get("issued_text"):
        meta.append(str(result["issued_text"]))
    if result.get("source_url"):
        meta.append(str(result["source_url"]))
    if meta:
        lines.append("  " + " · ".join(meta))
    lines.append("")
    lines.append(str(result.get("text") or ""))
    if result.get("off_season"):
        lines.append("")
        lines.append(
            "Off-season product: NHC pages may show the last scheduled outlook or a "
            "Special Tropical Weather Outlook; check the issuance line above."
        )
    lines.append("")
    lines.append("Source: NHC Tropical Weather Outlook text, reproduced as published.")
    return "\n".join(lines)


def _format_alerts(result: Mapping[str, Any]) -> str:
    lines = [
        f"NWS tropical alerts: {result.get('count', 0)} "
        f"(fetched {result.get('fetched_at', '—')})"
    ]
    alerts = result.get("alerts") or []
    if not alerts:
        lines.append("  No matching NWS tropical watches or warnings.")
    for alert in alerts:
        line = f"  [{alert.get('severity', 'unknown')}] {alert.get('event', 'Alert')}"
        if alert.get("area"):
            line += f" — {alert['area']}"
        if alert.get("expires"):
            line += f" (expires {alert['expires']})"
        lines.append(line)
        if alert.get("headline"):
            lines.append(f"      {alert['headline']}")
        if alert.get("url"):
            lines.append(f"      {alert['url']}")
    for err in result.get("errors") or []:
        lines.append(f"  ! {err.get('source', 'nws')}: {err.get('error', 'failed')}")
    if result.get("note"):
        lines.append("")
        lines.append(str(result["note"]))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("storm", "Storm Belt — NOAA/NHC tropical cyclone monitoring")
    def storm_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "storm status",
        "NHC feed status, active count, data freshness and season",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def storm_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = StormStore(ctx.services).status()
        except StormError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"storm status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "storm active",
        "Active tropical cyclones from NHC CurrentStorms.json",
        arguments=(
            CliArgument(
                "--basin",
                "Basin: atlantic, east_pacific or central_pacific",
                choices=BASINS,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def storm_active_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = StormStore(ctx.services).active(basin=args.get("basin") or None)
        except StormError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"storm active failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_active(result))

    @plugin.cli_command(
        "storm track",
        "Forecast track points for an active storm",
        arguments=(
            CliArgument("--storm", "Active storm id or name (e.g. ep222026 or Vance)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def storm_track_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        storm = args.get("storm")
        if not storm:
            return CliResult("✗ --storm is required (active storm id or name).", 1)
        try:
            result = StormStore(ctx.services).track(storm=str(storm))
        except StormError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"storm track failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_track(result))

    @plugin.cli_command(
        "storm outlook",
        "NHC Tropical Weather Outlook text for a basin",
        arguments=(
            CliArgument(
                "--basin",
                "Basin: atlantic, east_pacific or central_pacific",
                choices=BASINS,
                default="atlantic",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def storm_outlook_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = StormStore(ctx.services).outlook(
                basin=args.get("basin") or "atlantic"
            )
        except StormError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"storm outlook failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_outlook(result))

    @plugin.cli_command(
        "storm alerts",
        "US NWS tropical watches/warnings by state or point",
        arguments=(
            CliArgument("--state", "Two-letter US state/territory code (e.g. FL)"),
            CliArgument("--lat", "Latitude in decimal degrees", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees", kind=float),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def storm_alerts_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        state = args.get("state") or None
        lat = args.get("lat")
        lon = args.get("lon")
        if state is None and lat is None and lon is None:
            return CliResult("✗ provide --state XX or both --lat and --lon.", 1)
        try:
            result = StormStore(ctx.services).alerts(state=state, lat=lat, lon=lon)
        except StormError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"storm alerts failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_alerts(result))
