"""CLI for ``eva rail status|alerts|arrivals|trains``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_ALERTS_LIMIT,
    DEFAULT_ARRIVALS_LIMIT,
    DEFAULT_TRAINS_LIMIT,
    RailStore,
    StoreError,
)

ROOT_HELP = (
    "Usage: eva rail status [--json]\n"
    "       eva rail alerts [--network tfl|london|mta] [--line ID]\n"
    "                        [--include-good-service] [--limit N] [--json]\n"
    "       eva rail arrivals <stop_id> [--line ID] [--limit N] [--json]\n"
    "       eva rail trains [amtraker] [--train-num NUM] [--limit N] [--json]\n"
    "       eva rail trains --lat LAT --lon LON [--radius-km KM] [--limit N] [--json]\n"
    "\n"
    "Rail/transit alerts and boards: TfL Unified API (keyless, optional app_key),\n"
    "MTA service alerts JSON (keyless), Amtraker community train tracker (keyless).\n"
    "VIA Rail and 511 SF Bay are link-only / not implemented.\n"
)

_NETWORKS = ("tfl", "london", "mta")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _limit(args: Mapping[str, Any]) -> int | None:
    return int(args["limit"]) if args.get("limit") is not None else None


def register(plugin) -> None:
    @plugin.cli_command("rail", "Rail Desk — rail/transit alerts, arrivals and trains")
    def rail_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "rail status",
        "Rail sources, coverage, optional key and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def rail_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RailStore(ctx.services).status()
        except StoreError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        tfl = result["sources"]["tfl"]
        return CliResult(
            "Rail Desk: TfL keyless"
            f" ({'app_key configured' if tfl['configured'] else 'no app_key'}) · "
            "MTA alerts JSON keyless · Amtraker community (attribution required) · "
            "VIA link-only · 511 skipped"
        )

    @plugin.cli_command(
        "rail alerts",
        "TfL line alerts or MTA service alerts",
        arguments=(
            CliArgument("--network", "tfl (default), london alias, or mta", choices=_NETWORKS),
            CliArgument("--line", "TfL line id or MTA route id"),
            CliArgument("--include-good-service", "TfL: include Good Service rows", flag=True),
            CliArgument("--limit", "Max rows (1-50)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rail_alerts_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RailStore(ctx.services).alerts(
                network=str(args.get("network") or "tfl"),
                line=args.get("line"),
                include_good_service=bool(args.get("include_good_service")),
                limit=_limit(args) if args.get("limit") is not None else DEFAULT_ALERTS_LIMIT,
            )
        except StoreError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("alerts", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['network'].upper()} alerts — {result['count']} row(s)"
            + (f" · line {result['line']}" if result.get("line") else "")
            + ":"
        ]
        for alert in result["alerts"]:
            label = alert.get("line_name") or alert.get("line_id") or "—"
            severity = alert.get("status_severity") or alert.get("description") or "Alert"
            lines.append(f"  [{label}] {severity}")
            if alert.get("reason"):
                lines.append(f"      {alert['reason']}")
            if alert.get("valid_to"):
                lines.append(f"      until {alert['valid_to']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "rail arrivals",
        "TfL stop arrivals board (NaPTAN stop id)",
        arguments=(
            CliArgument("stop_id", "TfL NaPTAN stop id, e.g. 940GZZLUVIC"),
            CliArgument("--line", "Optional line id or name filter"),
            CliArgument("--limit", "Max arrivals (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rail_arrivals_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RailStore(ctx.services).arrivals(
                args.get("stop_id") or "",
                line=args.get("line"),
                limit=_limit(args) if args.get("limit") is not None else DEFAULT_ARRIVALS_LIMIT,
            )
        except StoreError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("arrivals", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"Arrivals at {result['stop_id']} — {result['count']} row(s):"]
        for row in result["arrivals"]:
            minutes = row.get("time_to_station_min")
            eta = f"~{minutes:g} min" if minutes is not None else "due"
            parts = [f"{row.get('line') or '—'} → {row.get('towards') or row.get('destination_name') or '—'}"]
            parts.append(eta)
            if row.get("platform"):
                parts.append(str(row["platform"]))
            lines.append("  " + " · ".join(parts))
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "rail trains",
        "Active train positions via Amtraker",
        arguments=(
            CliArgument("provider", "amtraker (default)", choices=("amtraker",), optional=True),
            CliArgument("--train-num", "Optional train number/id filter"),
            CliArgument("--lat", "Centre latitude for a near search (needs --lon)", kind=float),
            CliArgument("--lon", "Centre longitude for a near search (needs --lat)", kind=float),
            CliArgument("--radius-km", "Near radius in km (default 80 with --lat/--lon)", kind=float),
            CliArgument("--limit", "Max trains (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def rail_trains_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = RailStore(ctx.services).trains(
                provider=str(args.get("provider") or "amtraker"),
                train_num=args.get("train_num"),
                limit=_limit(args) if args.get("limit") is not None else DEFAULT_TRAINS_LIMIT,
                lat=args.get("lat"),
                lon=args.get("lon"),
                radius_km=args.get("radius_km"),
            )
        except StoreError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("trains", exc)
        if args.get("json"):
            return CliResult(_json(result))
        near = result.get("near") or {}
        if near:
            lines = [
                f"Amtraker trains near {near['lat']:g},{near['lon']:g} within {near['radius_km']:g} km"
                f" — {result['count']} shown of {result.get('matched', result['count'])} matched"
                f" ({result['scanned']} scanned):"
            ]
        else:
            lines = [f"Amtraker trains — {result['count']} of {result['scanned']} scanned:"]
        for row in result["trains"]:
            bits = [f"#{row['train_num']} {row.get('route_name') or ''}".strip()]
            if row.get("status"):
                bits.append(str(row["status"]))
            bits.append(f"{row['lat']:.4f},{row['lon']:.4f}")
            if row.get("speed") is not None:
                bits.append(f"speed {row['speed']:g}")
            if row.get("distance_km") is not None:
                bits.append(f"{row['distance_km']:g} km away")
            lines.append("  " + " · ".join(bits))
        lines.append("Source: Amtraker.com (third-party community tracker; attribution required).")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        return CliResult("\n".join(lines))
