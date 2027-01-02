"""CLI handlers for ``eva flightradar near|box|lookup|military|airport``."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .service import DISCLOSURE, FlightError, FlightService

ROOT_HELP = (
    "Usage: eva flightradar near LAT LON [--radius-km KM] [--limit N] [--source ...]\n"
    "       eva flightradar box LAMIN LOMIN LAMAX LOMAX [--limit N] [--source ...]\n"
    "       eva flightradar lookup VALUE [--kind auto|hex|callsign|registration]\n"
    "                                  [--provider adsb|opensky|auto]\n"
    "       eva flightradar military [--lat LAT --lon LON --radius-km KM] [--limit N]\n"
    "       eva flightradar airport CODE [--radius-km KM] [--limit N] [--source ...]\n"
    "  near       Aircraft within a radius (km) of a latitude/longitude (adsb.lol, OpenSky fallback)\n"
    "  box        Aircraft inside a lat/lon bounding box (OpenSky, adsb.lol fallback)\n"
    "  lookup     Live aircraft by ICAO hex, callsign or registration (adsb.lol or OpenSky)\n"
    "  military   Military-flagged aircraft worldwide or near a point (adsb.lol)\n"
    "  airport    Aircraft around an airport code (IATA or ICAO) from the bundled airport table\n"
    "  --json on any subcommand prints the machine-readable envelope instead of a table\n"
    "\n"
    "Data: Community ADS-B feeds — coverage varies; not for operational or safety use."
)


def _fmt_num(value: Any, places: int = 1) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number) and abs(number) < 1e15:
        return f"{int(number):,}"
    text = f"{number:,.{places}f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def _altitude(flight: Mapping[str, Any]) -> str:
    if flight.get("on_ground"):
        return "ground"
    value = flight.get("alt_baro_ft")
    if value is None:
        value = flight.get("alt_geom_ft")
    return _fmt_num(value, 0)


def _flight_rows(flights: list[Mapping[str, Any]]) -> list[list[str]]:
    rows: list[list[str]] = []
    for flight in flights:
        rows.append(
            [
                str(flight.get("hex") or "").upper(),
                str(flight.get("callsign") or "—"),
                str(flight.get("registration") or "—"),
                str(flight.get("aircraft_type") or "—"),
                _altitude(flight),
                _fmt_num(flight.get("ground_speed_kt"), 1),
                _fmt_num(flight.get("track_deg"), 1),
                _fmt_num(flight.get("distance_km"), 1),
                _fmt_num(flight.get("seen_pos_seconds"), 1),
                "yes" if flight.get("military") else "",
            ]
        )
    return rows


def _summary(result: Mapping[str, Any]) -> str:
    count = result.get("count", 0)
    matched = result.get("matched", count)
    total = result.get("total_reported")
    parts = [f"{count} aircraft shown"]
    if matched != count:
        parts.append(f"{matched} matched")
    if total is not None and total != matched:
        parts.append(f"{total} reported by source")
    parts.append(f"source {result.get('source')}")
    parts.append(f"data {result.get('source_time') or 'time unknown'}")
    parts.append(f"fetched {result.get('fetched_at')}")
    if result.get("cached"):
        parts.append("cached")
    return "; ".join(parts)


def _render(result: Mapping[str, Any], heading: str) -> str:
    parts = [heading]
    flights = list(result.get("aircraft") or [])
    if flights:
        parts.append(
            _table(
                [
                    "HEX",
                    "CALLSIGN",
                    "REG",
                    "TYPE",
                    "ALT ft",
                    "GS kt",
                    "TRACK",
                    "DIST km",
                    "SEEN s",
                    "MIL",
                ],
                _flight_rows(flights),
            )
        )
    else:
        parts.append("No aircraft currently match this query.")
    for note in result.get("notes") or []:
        parts.append(f"note: {note}")
    if result.get("rate_limit_remaining") is not None:
        parts.append(f"OpenSky credits remaining: {result['rate_limit_remaining']}")
    parts.append(str(result.get("disclosure") or DISCLOSURE))
    return "\n".join(parts)


def _error(ctx: CliContext, exc: BaseException) -> CliResult:
    text = str(exc) or type(exc).__name__
    redaction = getattr(ctx.services, "redaction", None)
    if redaction is not None:
        try:
            text = redaction.redact(text)
        except Exception:  # noqa: BLE001 - redaction must not mask the error
            pass
    return CliResult(text, 1)



def _json(payload: Mapping[str, Any]) -> CliResult:
    return CliResult(json.dumps(payload, indent=2, ensure_ascii=False, default=str), 0)


def _fail(ctx: CliContext, exc: BaseException, args: Mapping[str, Any]) -> CliResult:
    if args.get("json"):
        return CliResult(
            json.dumps({"ok": False, "error": str(exc) or type(exc).__name__}, ensure_ascii=False), 1
        )
    return _error(ctx, exc)


def _unexpected(action: str, exc: BaseException) -> CliResult:
    return CliResult(f"Flightradar {action} failed ({type(exc).__name__}).", 1)


def _detect_kind(value: str) -> str:
    text = "".join(str(value).split())
    if re.fullmatch(r"(?:0x)?[0-9a-fA-F]{6}", text):
        return "hex"
    if "-" in text:
        return "registration"
    return "callsign"


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def near(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    radius = args.get("radius_km")
    limit = args.get("limit")
    source = args.get("source") or "auto"
    try:
        result = FlightService(ctx.services).near(
            args.get("lat"),
            args.get("lon"),
            50.0 if radius is None else radius,
            25 if limit is None else limit,
            source,
        )
    except (ValueError, FlightError) as exc:
        return _fail(ctx, exc, args)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _unexpected("near", exc)
    query = result["query"]
    heading = (
        f"Aircraft within {query['radius_km']:g} km of {query['lat']:.4f}, "
        f"{query['lon']:.4f} — {_summary(result)}"
    )
    return _json(result) if args.get("json") else CliResult(_render(result, heading), 0)


def box(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    limit = args.get("limit")
    source = args.get("source") or "auto"
    try:
        result = FlightService(ctx.services).box(
            args.get("lamin"),
            args.get("lomin"),
            args.get("lamax"),
            args.get("lomax"),
            50 if limit is None else limit,
            source,
        )
    except (ValueError, FlightError) as exc:
        return _fail(ctx, exc, args)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _unexpected("box", exc)
    query = result["query"]
    heading = (
        f"Aircraft in box lat {query['lamin']:.4f}..{query['lamax']:.4f}, "
        f"lon {query['lomin']:.4f}..{query['lomax']:.4f} — {_summary(result)}"
    )
    return _json(result) if args.get("json") else CliResult(_render(result, heading), 0)


def lookup(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    value = args.get("value")
    if value is None or not str(value).strip():
        return CliResult(
            "Usage: eva flightradar lookup VALUE [--kind auto|hex|callsign|registration] "
            "[--provider adsb|opensky|auto]",
            1,
        )
    kind = str(args.get("kind") or "auto").strip().lower()
    if kind == "auto":
        kind = _detect_kind(str(value))
    provider = args.get("provider") or None
    try:
        result = FlightService(ctx.services).lookup(
            icao_hex=value if kind == "hex" else None,
            callsign=value if kind == "callsign" else None,
            registration=value if kind == "registration" else None,
            provider=provider,
        )
    except (ValueError, FlightError) as exc:
        return _fail(ctx, exc, args)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _unexpected("lookup", exc)
    query = result["query"]
    heading = (
        f"Lookup {query['kind']} {query['value']} — {_summary(result)}"
    )
    return _json(result) if args.get("json") else CliResult(_render(result, heading), 0)


def military(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    limit = args.get("limit")
    try:
        result = FlightService(ctx.services).military(
            lat=args.get("lat"),
            lon=args.get("lon"),
            radius_km=args.get("radius_km"),
            limit=50 if limit is None else limit,
        )
    except (ValueError, FlightError) as exc:
        return _fail(ctx, exc, args)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _unexpected("military", exc)
    query = result["query"]
    if query.get("lat") is not None:
        heading = (
            f"Military aircraft within {query['radius_km']:g} km of "
            f"{query['lat']:.4f}, {query['lon']:.4f} — {_summary(result)}"
        )
    else:
        heading = f"Military aircraft worldwide — {_summary(result)}"
    return _json(result) if args.get("json") else CliResult(_render(result, heading), 0)


def airport(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    radius = args.get("radius_km")
    limit = args.get("limit")
    source = args.get("source") or "auto"
    try:
        result = FlightService(ctx.services).airport(
            args.get("code"),
            15.0 if radius is None else radius,
            25 if limit is None else limit,
            source,
        )
    except (ValueError, FlightError) as exc:
        return _fail(ctx, exc, args)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _unexpected("airport", exc)
    info = result["airport"]
    query = result["query"]
    where = ", ".join(part for part in (info.get("city"), info.get("country")) if part)
    header = f"{info['icao']} ({info['iata']}) — {info['name']}"
    if where:
        header += f", {where}"
    coords = f"Airport position {info['lat']:.4f}, {info['lon']:.4f}"
    if info.get("elevation_ft") is not None:
        coords += f" (elevation {info['elevation_ft']} ft)"
    heading = (
        f"{header}\n{coords}\nAircraft within {query['radius_km']:g} km — {_summary(result)}"
    )
    return _json(result) if args.get("json") else CliResult(_render(result, heading), 0)
