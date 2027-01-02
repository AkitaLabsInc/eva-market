"""CLI for ``eva sky status|sun|moon|iss``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    MAX_TZ_HOURS,
    MAX_YEAR,
    MIN_TZ_HOURS,
    MIN_YEAR,
    SkyDeskError,
    SkyDeskStore,
)

ROOT_HELP = (
    "Usage: eva sky status [--json]\n"
    "       eva sky sun LAT LON [--date YYYY-MM-DD] [--timezone HOURS] [--json]\n"
    "       eva sky moon [--date YYYY-MM-DD] [--json]\n"
    "       eva sky iss [--json]\n"
    "\n"
    "  status  Sources, fallbacks, timeout and caveats (no network)\n"
    "  sun     Sunrise/sunset, solar noon, civil twilight and day length (USNO;\n"
    "          fallback sunrise-sunset.org). Times default to UTC; --timezone is a\n"
    "          fixed offset in hours, east-positive, no DST.\n"
    "  moon    Moon phase for a date at 12:00 UTC plus next full/new moon (USNO\n"
    "          primary phases; local approximation fallback)\n"
    "  iss     Current ISS position (Open Notify over its explicit HTTP allowlist;\n"
    "          HTTPS fallback wheretheiss.at)\n"
    "\n"
    f"Dates: YYYY-MM-DD, {MIN_YEAR}-01-01 to {MAX_YEAR}-12-31 (default today UTC).\n"
    f"Timezone: {MIN_TZ_HOURS:g} to {MAX_TZ_HOURS:g} hours from UTC, east-positive.\n"
    "Rise/set times are approximate (upper limb, average refraction, sea level).\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ Sky Desk {what} failed ({type(exc).__name__}).", 1)


def _value_text(value: Any) -> str:
    if value is None:
        return "—"
    return str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    sources = result.get("sources") or {}
    sun = sources.get("sun") or {}
    moon = sources.get("moon") or {}
    iss = sources.get("iss") or {}
    lines = [
        f"Sky Desk {result.get('version', '0.1.0')} — timeout "
        f"{result.get('timeout_seconds', '—')}s · "
        f"allow_http_iss={result.get('settings', {}).get('allow_http_iss', '—')} "
        f"(verified {result.get('verified_on', '—')})",
        f"  sun:  {(sun.get('primary') or {}).get('name', '—')} "
        f"[{(sun.get('primary') or {}).get('protocol', '—')}] → fallback "
        f"{(sun.get('fallback') or {}).get('name', '—')} "
        f"[{(sun.get('fallback') or {}).get('protocol', '—')}]",
        f"  moon: {(moon.get('primary') or {}).get('name', '—')} "
        f"→ fallback {(moon.get('fallback') or {}).get('name', '—')}",
        f"  iss:  {(iss.get('primary') or {}).get('name', '—')} "
        f"[{(iss.get('primary') or {}).get('protocol', '—')}, HTTP allowlisted] → "
        f"fallback {(iss.get('fallback') or {}).get('name', '—')} "
        f"[{(iss.get('fallback') or {}).get('protocol', '—')}]",
    ]
    for note in result.get("notes") or []:
        lines.append(f"  · {note}")
    for caveat in result.get("caveats") or []:
        lines.append(f"  ! {caveat}")
    return "\n".join(lines)


def _format_sun(result: Mapping[str, Any]) -> str:
    tz = result.get("timezone_offset_hours", 0)
    lines = [
        f"Sun {result.get('date')} at ({result.get('lat')}, {result.get('lon')}) · "
        f"UTC{tz:+g}h · source {result.get('source')} "
        f"({result.get('precision', '—')} precision)",
        f"  sunrise: {_value_text(result.get('sunrise_utc'))} UTC"
        + (
            f" · {result.get('sunrise_local')} local"
            if result.get("sunrise_local") and tz
            else ""
        ),
        f"  sunset:  {_value_text(result.get('sunset_utc'))} UTC"
        + (
            f" · {result.get('sunset_local')} local"
            if result.get("sunset_local") and tz
            else ""
        ),
        f"  solar noon: {_value_text(result.get('solar_noon_utc'))} UTC",
        f"  day length: {_value_text(result.get('day_length_minutes'))} min",
        f"  civil twilight: {_value_text(result.get('civil_twilight_begin'))} → "
        f"{_value_text(result.get('civil_twilight_end'))} UTC",
    ]
    if result.get("polar_day"):
        lines.append("  polar day: sun stays above the horizon all day")
    if result.get("polar_night"):
        lines.append("  polar night: sun stays below the horizon all day")
    if result.get("fallback_from"):
        lines.append(f"  fallback: {result['fallback_from']}")
    if result.get("note"):
        lines.append(f"  {result['note']}")
    return "\n".join(lines)


def _format_moon(result: Mapping[str, Any]) -> str:
    lines = [
        f"Moon {result.get('date')} (12:00 UTC) · {result.get('phase_name')} · "
        f"{result.get('illumination_percent')}% illuminated · age "
        f"{result.get('age_days')} days · source {result.get('source')}",
        f"  next new moon:  {_value_text(result.get('next_new'))}",
        f"  next full moon: {_value_text(result.get('next_full'))}",
    ]
    if result.get("fallback_from"):
        lines.append(f"  fallback: {result['fallback_from']}")
    if result.get("note"):
        lines.append(f"  {result['note']}")
    return "\n".join(lines)


def _format_iss(result: Mapping[str, Any]) -> str:
    lines = [
        f"ISS at ({result.get('lat')}, {result.get('lon')}) · "
        f"time {_value_text(result.get('timestamp'))} · source {result.get('source')}",
    ]
    if result.get("altitude_km") is not None:
        lines.append(f"  altitude: {result['altitude_km']} km")
    if result.get("velocity_kmh") is not None:
        lines.append(f"  velocity: {result['velocity_kmh']} km/h")
    if result.get("visibility"):
        lines.append(f"  visibility: {result['visibility']} (sunlit state)")
    lines.append(f"  {result.get('note', '')}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("sky", "Sky Desk — sun, moon and ISS sky data")
    def sky_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "sky status",
        "Sources, fallbacks, timeout and caveats (no network)",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def sky_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SkyDeskStore(ctx.services).status()
        except SkyDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "sky sun",
        "Sunrise/sunset, solar noon, twilight and day length",
        arguments=(
            CliArgument("lat", "Latitude (-90 to 90)"),
            CliArgument("lon", "Longitude (-180 to 180, east-positive)"),
            CliArgument("--date", "Date YYYY-MM-DD (UTC; default today UTC)"),
            CliArgument(
                "--timezone",
                f"Fixed UTC offset hours ({MIN_TZ_HOURS:g} to {MAX_TZ_HOURS:g})",
                kind=float,
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def sky_sun_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        raw_lat, raw_lon = args.get("lat"), args.get("lon")
        if raw_lat is None or raw_lon is None:
            return CliResult("✗ lat and lon are required.", 1)
        try:
            lat = float(raw_lat)
            lon = float(raw_lon)
        except (TypeError, ValueError):
            return CliResult("✗ lat and lon must be numbers in decimal degrees.", 1)
        timezone_arg = args.get("timezone")
        try:
            result = SkyDeskStore(ctx.services).sun(
                lat=lat,
                lon=lon,
                date=args.get("date"),
                timezone=timezone_arg if timezone_arg is not None else 0.0,
            )
        except SkyDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("sun", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_sun(result))

    @plugin.cli_command(
        "sky moon",
        "Moon phase for a date plus next new/full moon",
        arguments=(
            CliArgument("--date", "Date YYYY-MM-DD (UTC; default today UTC)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def sky_moon_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SkyDeskStore(ctx.services).moon(date=args.get("date"))
        except SkyDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("moon", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_moon(result))

    @plugin.cli_command(
        "sky iss",
        "Current ISS position",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def sky_iss_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = SkyDeskStore(ctx.services).iss()
        except SkyDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("iss", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_iss(result))
