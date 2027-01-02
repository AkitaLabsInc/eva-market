"""CLI for ``eva er status|hospitals|now|closures``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import ERWaitError, ERWaitStore

ROOT_HELP = (
    "Usage: eva er status [--json]\n"
    "       eva er hospitals [--province XX] [--lat LAT --lon LON]\n"
    "                        [--radius KM] [--limit N] [--json]\n"
    "       eva er now --lat LAT --lon LON [--radius KM] [--province XX]\n"
    "                  [--limit N] [--json]\n"
    "       eva er closures [--province XX] [--limit N] [--json]\n"
    "\n"
    "  status     Sources, coverage, key state and disclaimers (no network)\n"
    "  hospitals  ER facilities and wait times (AHS official; ERstat with key)\n"
    "  now        Open ERs near a latitude/longitude, closures listed separately\n"
    "  closures   Current ER closures/disruptions (ERstat key required)\n"
    "\n"
    "Alberta Health Services is keyless and covers Alberta only. ERstat is a\n"
    "third-party API: free key for closures/coverage, research or commercial key\n"
    "for waits (erstat_api_key setting or ERSTAT_API_KEY). Not medical advice —\n"
    "call 911 in an emergency (811 for health advice in Canada).\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _wait_label(row: Mapping[str, Any]) -> str:
    wait = row.get("wait_minutes")
    if wait is None:
        return "wait unavailable"
    return f"{wait} min"


def _row_line(row: Mapping[str, Any]) -> str:
    name = row.get("facility_name") or "Unknown facility"
    place = ", ".join(
        part for part in (row.get("city"), row.get("province")) if part
    )
    bits = [f"{name} — {_dash(place)}", _wait_label(row)]
    if row.get("category"):
        bits.append(str(row["category"]))
    if row.get("basis") and row.get("basis") != "published":
        bits.append(f"basis {row['basis']}")
    if row.get("distance_km") is not None:
        bits.append(f"{row['distance_km']} km")
    bits.append(_dash(row.get("status")))
    bits.append(_dash(row.get("source")))
    line = " · ".join(bits)
    if row.get("notes"):
        line += f"\n    {row['notes']}"
    return line


def _warnings(result: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    if result.get("partial"):
        lines.append("⚠ partial results — one or more sources were unavailable.")
    for error in result.get("errors") or []:
        lines.append(f"  ! {error}")
    return lines


def register(plugin) -> None:
    @plugin.cli_command("er", "Canadian ER wait times and closures")
    def er_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "er status",
        "ER wait sources, coverage, key state and disclaimers",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def er_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ERWaitStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        sources = result["sources"]
        key_note = (
            "configured"
            if sources["erstat"].get("key_configured")
            else "not configured (closures/waits unavailable)"
        )
        lines = [
            f"ER Wait {result['version']} · verified {result['verified_on']} · "
            f"timeout {result['timeout_seconds']:g}s · cache {result['cache_ttl_seconds']}s",
            f"  AHS:    {sources['ahs']['endpoint']} (keyless, Alberta only)",
            f"  ERstat: {sources['erstat']['base_url']} (third-party; key {key_note})",
            f"  Ontario Health: {sources['ontario_health']['url']} (link only, not scraped)",
            f"  coverage: {', '.join(result['coverage']['province_codes'])} "
            "(live without a key: AB)",
            "  disclaimer: not medical advice — call 911 in an emergency "
            "(811 for health advice in Canada).",
        ]
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "er hospitals",
        "List ER facilities and wait times",
        arguments=(
            CliArgument("--province", "Two-letter province/territory code"),
            CliArgument("--lat", "Latitude (decimal degrees)", kind=float),
            CliArgument("--lon", "Longitude (decimal degrees)", kind=float),
            CliArgument("--radius", "Radius in km with --lat/--lon (1-100)", kind=float),
            CliArgument("--limit", "Max results (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def er_hospitals_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ERWaitStore(ctx.services).hospitals(
                args.get("province"),
                lat=args.get("lat"),
                lon=args.get("lon"),
                radius_km=args.get("radius"),
                limit=args.get("limit"),
            )
        except ERWaitError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = (
            f"ER hospitals: {result['count']} of {result['total']} "
            f"(province {_dash(result.get('province') or 'all')}, limit {result['limit']})"
        )
        lines = [header]
        if result.get("location"):
            lines.append(
                f"  near {result['location']['lat']}, {result['location']['lon']}"
                + (
                    f" within {result['radius_km']:g} km"
                    if result.get("radius_km") is not None
                    else ""
                )
            )
        if not result["results"]:
            lines.append("  No ER facilities returned.")
        for row in result["results"]:
            lines.append("  " + _row_line(row))
        lines.extend(_warnings(result))
        if result.get("attribution"):
            lines.append(f"  data: {result['attribution']}")
        lines.append(
            "  Not medical advice — call 911 in an emergency (811 for health advice in Canada)."
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "er now",
        "Open ERs near a latitude/longitude",
        arguments=(
            CliArgument("--lat", "Latitude (decimal degrees)", kind=float),
            CliArgument("--lon", "Longitude (decimal degrees)", kind=float),
            CliArgument("--radius", "Radius in km (1-100, default 50)", kind=float),
            CliArgument("--province", "Two-letter province/territory code"),
            CliArgument("--limit", "Max results per list (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def er_now_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ERWaitStore(ctx.services).now(
                args.get("lat"),
                args.get("lon"),
                radius_km=args.get("radius"),
                province=args.get("province"),
                limit=args.get("limit"),
            )
        except ERWaitError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        loc = result["location"]
        lines = [
            f"Open ERs near {loc['lat']}, {loc['lon']} within "
            f"{result['radius_km']:g} km: {result['count']} of {result['total']} "
            f"(closures: {result['closure_count']} of {result['closure_total']})"
        ]
        if not result["results"]:
            lines.append("  No open ERs found.")
        for row in result["results"]:
            lines.append("  " + _row_line(row))
        if result["closures"]:
            lines.append("  Closures / disruptions:")
            for row in result["closures"]:
                lines.append("    " + _row_line(row))
        lines.extend(_warnings(result))
        if result.get("attribution"):
            lines.append(f"  data: {result['attribution']}")
        lines.append(
            "  Not medical advice — call 911 in an emergency (811 for health advice in Canada)."
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "er closures",
        "Current ER closures and disruptions (ERstat)",
        arguments=(
            CliArgument("--province", "Two-letter province/territory code"),
            CliArgument("--limit", "Max closures (1-50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def er_closures_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = ERWaitStore(ctx.services).closures(
                args.get("province"), limit=args.get("limit")
            )
        except ERWaitError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"ER closures/disruptions: {result['count']} of {result['total']} "
            f"(province {_dash(result.get('province') or 'all')})"
        ]
        if not result["results"]:
            lines.append("  No closures or disruptions reported.")
        for row in result["results"]:
            name = row.get("facility_name") or "Unknown facility"
            place = ", ".join(
                part for part in (row.get("city"), row.get("province")) if part
            )
            lines.append(
                f"  {name} — {_dash(place)} · {_dash(row.get('status'))} · "
                f"updated {_dash(row.get('updated'))}"
            )
            if row.get("details"):
                lines.append(f"    {row['details']}")
            if row.get("expected_reopen"):
                lines.append(f"    expected reopen: {row['expected_reopen']}")
        if result.get("attribution"):
            lines.append(f"  data: {result['attribution']}")
        lines.append(
            "  ERstat is third-party and may lag — call the facility or 911 in an emergency."
        )
        return CliResult("\n".join(lines))
