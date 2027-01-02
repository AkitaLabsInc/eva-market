"""CLI for ``eva nature status|nearby|taxon|observation``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import NatureError, NatureStore

ROOT_HELP = (
    "Usage: eva nature status [--json]\n"
    "       eva nature nearby LAT LON [--radius-km N] [--taxon NAME]\n"
    "              [--quality research|casual|needs_id|all] [--limit N] [--json]\n"
    "       eva nature taxon QUERY [--limit N] [--json]\n"
    "       eva nature observation ID [--json]\n"
    "\n"
    "  status       iNaturalist endpoints, limits, licence notes and caveats (no network)\n"
    "  nearby       Recent observations within a radius (km) of a point\n"
    "  taxon        Search iNaturalist taxa by name or numeric id\n"
    "  observation  One observation's detail, description and photos\n"
    "\n"
    "Keyless. Citizen science: community IDs may be wrong or tentative; coordinates\n"
    "may be obscured for sensitive taxa; observation and photo licences vary per\n"
    "observer (null licence = all rights reserved). Check licences before reuse.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    limits = result["limits"]
    return (
        f"Nature Desk (iNaturalist, keyless) · timeout {result['timeout_seconds']}s · "
        f"radius ≤{limits['radius_km_max']:g} km · nearby limit ≤{limits['nearby_limit_max']} "
        f"(default {limits['default_nearby_limit']}) · taxon limit ≤{limits['taxon_limit_max']}\n"
        f"  observations: {result['sources']['observations']['endpoint']}\n"
        f"  observation:  {result['sources']['observation_detail']['endpoint']}\n"
        f"  taxa:         {result['sources']['taxa']['endpoint']}\n"
        f"  coverage:     {result['coverage']}\n"
        f"  licence:      mixed — each observer/photo chooses (null = all rights reserved); "
        f"check before reuse\n"
        f"  caveat:       citizen science — IDs may be wrong or tentative; coordinates may be "
        f"obscured for sensitive taxa."
    )


def _format_nearby(result: Mapping[str, Any]) -> str:
    header = (
        f"Nearby observations ({result['radius_km']:g} km around {result['lat']}, "
        f"{result['lon']}) · quality {result['quality']}"
    )
    if result.get("taxon_name"):
        header += f" · taxon {result['taxon_name']!r}"
    total = result.get("total_results")
    header += f": showing {result['count']}" + (f" of {total}" if total is not None else "")
    lines = [header]
    if not result["results"]:
        lines.append("  No observations found.")
        return "\n".join(lines)
    for row in result["results"]:
        name = row.get("common_name") or row.get("scientific_name") or "(unknown taxon)"
        bits = [
            f"#{row['id']}",
            _dash(row.get("observed_on")),
            name,
            _dash(row.get("scientific_name")),
            _dash(row.get("iconic_taxon")),
            _dash(row.get("place_guess")),
        ]
        if row.get("user"):
            bits.append(f"@{row['user']}")
        if row.get("obscured"):
            bits.append("obscured")
        if row.get("licence"):
            bits.append(f"licence {row['licence']}")
        lines.append("  " + " · ".join(bits))
        lines.append(f"      {row['url']}")
        if row.get("photo_url"):
            lines.append(f"      photo: {row['photo_url']}")
    lines.append("  Citizen science: IDs may be wrong; check observation/photo licences before reuse.")
    return "\n".join(lines)


def _format_taxon(result: Mapping[str, Any]) -> str:
    total = result.get("total_results")
    header = f"Taxa matching {result['query']!r}: {result['count']}"
    if total is not None:
        header += f" of {total}"
    lines = [header]
    if not result["results"]:
        lines.append("  No taxa found.")
        return "\n".join(lines)
    for row in result["results"]:
        bits = [
            f"#{row['id']}",
            _dash(row.get("name")),
            _dash(row.get("common_name")),
            _dash(row.get("rank")),
            _dash(row.get("iconic_taxon")),
        ]
        if row.get("observations_count") is not None:
            bits.append(f"{row['observations_count']} obs")
        lines.append("  " + " · ".join(bits))
        lines.append(f"      {row['url']}")
    lines.append("  Common names depend on locale; scientific names are authoritative for the taxon.")
    return "\n".join(lines)


def _format_observation(result: Mapping[str, Any]) -> str:
    taxon = result.get("taxon") or {}
    name = taxon.get("common_name") or taxon.get("name") or result.get("species_guess") or "(unknown taxon)"
    lines = [f"Observation #{result['id']} — {name}"]
    bits = [
        f"observed {_dash(result.get('observed_on'))}",
        f"quality {_dash(result.get('quality_grade'))}",
        f"taxon {_dash(taxon.get('name'))}",
        f"rank {_dash(taxon.get('rank'))}",
        f"group {_dash(taxon.get('iconic_taxon'))}",
    ]
    if result.get("user"):
        bits.append(f"@{result['user']}")
    if result.get("obscured"):
        bits.append("obscured")
    lines.append("  " + " · ".join(bits))
    if result.get("place_guess"):
        lines.append(f"  place: {result['place_guess']}")
    if result.get("lat") is not None and result.get("lon") is not None:
        lines.append(f"  coords: {result['lat']}, {result['lon']}")
    if result.get("description_short"):
        suffix = " …" if result.get("description_truncated") else ""
        lines.append(f"  description: {result['description_short']}{suffix}")
    lines.append(f"  licence: {_dash(result.get('licence'))}")
    lines.append(f"  url: {result['url']}")
    photos = result.get("photos") or []
    lines.append(f"  photos: {len(photos)}")
    for photo in photos:
        extra = f" · {photo['licence']}" if photo.get("licence") else ""
        if photo.get("attribution"):
            extra += f" · {photo['attribution']}"
        lines.append(f"    {photo['url']}{extra}")
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("nature", "iNaturalist biodiversity observations (keyless)")
    def nature_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "nature status",
        "Nature Desk endpoints, limits, licence notes and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nature_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NatureStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "nature nearby",
        "Recent observations near a latitude/longitude",
        arguments=(
            CliArgument("lat", "Latitude (-90 to 90)", kind=float),
            CliArgument("lon", "Longitude (-180 to 180)", kind=float),
            CliArgument("--radius-km", "Search radius in km (0.1-50, default 5)", kind=float),
            CliArgument("--taxon", "Optional scientific or common name filter"),
            CliArgument("--quality", "research|casual|needs_id|all"),
            CliArgument("--limit", "Max results (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nature_nearby_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NatureStore(ctx.services).nearby(
                args.get("lat"),
                args.get("lon"),
                radius_km=args.get("radius_km"),
                taxon_name=args.get("taxon"),
                quality=args.get("quality"),
                limit=args.get("limit"),
            )
        except NatureError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_nearby(result))

    @plugin.cli_command(
        "nature taxon",
        "Search iNaturalist taxa by name or numeric id",
        arguments=(
            CliArgument("query", "Taxon name or numeric id"),
            CliArgument("--limit", "Max taxa (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nature_taxon_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NatureStore(ctx.services).taxon(
                args.get("query"), limit=args.get("limit")
            )
        except NatureError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_taxon(result))

    @plugin.cli_command(
        "nature observation",
        "One iNaturalist observation detail",
        arguments=(
            CliArgument("id", "Observation id (positive integer)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nature_observation_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NatureStore(ctx.services).observation(args.get("id"))
        except NatureError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_observation(result))
