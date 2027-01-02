"""CLI for ``eva nearby status|categories|search``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import CATEGORIES, NearbyError, NearbyStore

ROOT_HELP = (
    "Usage: eva nearby status [--json]\n"
    "       eva nearby categories [--json]\n"
    "       eva nearby search --lat LAT --lon LON --category NAME\n"
    "                          [--radius-m M] [--limit N] [--json]\n"
    "\n"
    "  status      Overpass endpoints, usage policy, timeout and categories (no network)\n"
    "  categories  Supported categories, OSM tags and notes (no network)\n"
    "  search      Nearby places around a latitude/longitude (OSM Overpass, keyless)\n"
    "\n"
    "  categories: " + ", ".join(CATEGORIES) + "\n"
    "\n"
    "  radius_m 100-5000 (default 700); limit 1-50 (default 20). Data is © OpenStreetMap\n"
    "  contributors (ODbL 1.0). Not an emergency service — call local emergency numbers.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    policy = result.get("policy") or {}
    radius = policy.get("radius_m") or {}
    limit = policy.get("limit") or {}
    sources = result.get("sources") or {}
    primary = sources.get("primary") or {}
    fallback = sources.get("fallback") or {}
    attribution = result.get("attribution") or {}
    return (
        f"Nearby Essentials (OpenStreetMap Overpass, keyless) · query timeout {policy.get('query_timeout_seconds')}s"
        f" (HTTP {policy.get('request_timeout_seconds')}s) · radius {radius.get('min')}-{radius.get('max')} m"
        f" (default {radius.get('default')}) · limit ≤{limit.get('max')} (default {limit.get('default')})\n"
        f"  primary:  {primary.get('endpoint')} ({primary.get('method')} {primary.get('form_field')}=...)\n"
        f"  fallback: {fallback.get('endpoint')} ({'enabled' if fallback.get('enabled') else 'disabled'}; best-effort)\n"
        f"  categories: {result.get('category_count')} — {', '.join(result.get('categories') or [])}\n"
        f"  attribution: {attribution.get('text')} · {attribution.get('licence')} · {attribution.get('url')}\n"
        f"  caveat: crowd-sourced data varies; not an emergency service — call local emergency numbers."
    )


def _format_categories(result: Mapping[str, Any]) -> str:
    lines = [f"Nearby Essentials categories ({result.get('count')}):"]
    for cat in result.get("categories") or []:
        tags = ", ".join(cat.get("osm_tags") or [])
        lines.append(f"  {cat.get('id'):<18} {cat.get('label')} [{tags}]")
    attribution = result.get("attribution") or {}
    lines.append(
        f"  {attribution.get('text')} · {attribution.get('licence')} · {attribution.get('url')}"
    )
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    query = result.get("query") or {}
    header = (
        f"Nearby search: {result.get('count', 0)} {query.get('category')} result(s) within "
        f"{query.get('radius_m')} m of {query.get('lat')}, {query.get('lon')} "
        f"({result.get('endpoint')})"
    )
    rows = result.get("results") or []
    if not rows:
        return (
            f"{header}\n  No matching places returned. OpenStreetMap coverage varies; "
            "try a larger radius (up to 5000 m).\n  " + str(result.get("attribution") or "")
        )
    lines = [header]
    for row in rows:
        bits = [str(row.get("name") or f"Unnamed {row.get('osm_type')} {row.get('osm_id')}")]
        bits.append(f"{row.get('distance_m')} m")
        if row.get("address_short"):
            bits.append(str(row["address_short"]))
        line = "  - " + " — ".join(bits)
        extras = []
        if row.get("phone"):
            extras.append(f"phone {row['phone']}")
        if row.get("opening_hours"):
            extras.append(f"hours {row['opening_hours']}")
        if row.get("wheelchair"):
            extras.append(f"wheelchair {row['wheelchair']}")
        if extras:
            line += "\n      " + " · ".join(extras)
        line += f"\n      {row.get('osm_url')}"
        lines.append(line)
    lines.append("  " + str(result.get("attribution") or ""))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("nearby", "Nearby Essentials — OpenStreetMap Overpass public infrastructure lookup")
    def nearby_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "nearby status",
        "Overpass endpoints, usage policy, timeout and categories",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nearby_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NearbyStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "nearby categories",
        "Supported nearby categories, OSM tags and notes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def nearby_categories_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = NearbyStore(ctx.services).categories()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_categories(result))

    @plugin.cli_command(
        "nearby search",
        "Find nearby public infrastructure around a latitude/longitude",
        arguments=(
            CliArgument("--lat", "Latitude in decimal degrees (-90 to 90)", kind=float),
            CliArgument("--lon", "Longitude in decimal degrees (-180 to 180)", kind=float),
            CliArgument("--category", "Category name (see eva nearby categories)"),
            CliArgument("--radius-m", "Search radius in metres (100-5000, default 700)", kind=int),
            CliArgument("--limit", "Max results (1-50, default 20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def nearby_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        lat = args.get("lat")
        lon = args.get("lon")
        if lat is None or lon is None:
            return CliResult("✗ --lat and --lon are required.", 1)
        category = args.get("category")
        if not category:
            return CliResult("✗ --category is required (see eva nearby categories).", 1)
        try:
            result = NearbyStore(ctx.services).search(
                lat,
                lon,
                category,
                radius_m=args.get("radius_m") if args.get("radius_m") is not None else None,
                limit=args.get("limit") if args.get("limit") is not None else None,
            )
        except NearbyError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ Nearby search failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))
