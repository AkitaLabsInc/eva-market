"""CLI for ``eva niagara-cities status|info|news|recreation|permits|opendata|digest``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_DIGEST_LIMIT,
    DEFAULT_FACILITY_LIMIT,
    DEFAULT_NEWS_LIMIT,
    DEFAULT_OPENDATA_LIMIT,
    MAX_DIGEST_LIMIT,
    MAX_FACILITY_LIMIT,
    MAX_NEWS_LIMIT,
    MAX_OPENDATA_LIMIT,
    SUPPORTED_SLUGS,
    NiagaraCitiesStore,
    NiagaraError,
)

ROOT_HELP = (
    "Usage: eva niagara-cities status [--json]\n"
    "       eva niagara-cities info <city> [--json]\n"
    "       eva niagara-cities news <city> [--limit N] [--json]\n"
    "       eva niagara-cities recreation <city> [--limit N] [--json]\n"
    "       eva niagara-cities permits <city> [--json]\n"
    "       eva niagara-cities opendata <city> [--query TEXT] [--limit N] [--json]\n"
    "       eva niagara-cities digest [--limit-per-city N] [--json]\n"
    "\n"
    "  status      Per-city reachability matrix for all 12 Niagara municipalities\n"
    "  info        City hall address/phone/hours/email parsed live from the contact page\n"
    "  news        Latest news items from the city's news listing (or RSS feed)\n"
    "  recreation  Registration portal deep link + facility highlights (Welland ArcGIS)\n"
    "  permits     Permit search deep link + open permit datasets (CKAN)\n"
    "  opendata    Niagara Open Data (CKAN) datasets + ArcGIS Hub items for a city\n"
    "  digest      Combined latest news across all 12 cities (per-city errors tolerated)\n"
    "\n"
    f"  Cities: {', '.join(SUPPORTED_SLUGS)}\n"
    "  Aliases are forgiving (e.g. 'St. Catharines', NOTL, 'city of welland').\n"
    "Read-only: recreation/permit/service-request portals are deep links only —\n"
    "this tool never logs in, books, or submits a form. Every subcommand accepts --json.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _limit_arg(args: Mapping[str, Any], *, default: int, maximum: int, key: str = "limit") -> tuple[int | None, str | None]:
    raw = args.get(key)
    if raw is None:
        return default, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, f"{key} must be an integer between 1 and {maximum}."
    if value < 1 or value > maximum:
        return None, f"{key} must be between 1 and {maximum}."
    return value, None


def _city_arg(args: Mapping[str, Any]) -> str | None:
    raw = args.get("city")
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw.strip()


def _run(ctx: CliContext, fn) -> tuple[Any, CliResult | None]:
    try:
        return fn(NiagaraCitiesStore(ctx.services)), None
    except NiagaraError as exc:
        return None, _fail(exc)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return None, CliResult(f"✗ niagara-cities command failed ({type(exc).__name__})", 1)


def _missing_city() -> CliResult:
    return CliResult(
        f"✗ city is required. Supported cities: {', '.join(SUPPORTED_SLUGS)}.", 1
    )


def register(plugin) -> None:
    @plugin.cli_command("niagara-cities", "Niagara Cities Desk: 12 Niagara municipalities, open data and news")
    def niagara_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "niagara-cities status",
        "Per-city reachability matrix for all 12 Niagara municipalities",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def niagara_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result, failure = _run(ctx, lambda store: store.status())
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        summary = result.get("summary") or {}
        lines = [
            f"Niagara Cities: {summary.get('reachable')}/{summary.get('total')} reachable · "
            f"CKAN orgs {summary.get('with_ckan_org')} · ArcGIS hubs {summary.get('with_arcgis_hub')} · "
            f"checked {result['checked_at']}"
        ]
        for row in result.get("cities") or []:
            state = "reachable" if row.get("reachable") else "UNREACHABLE"
            extra = f" · CKAN {row.get('ckan_dataset_count') if row.get('ckan_dataset_count') is not None else '—'} datasets"
            if row.get("hub_url"):
                extra += " · Hub"
            if row.get("error"):
                extra += f" · error: {row['error']}"
            lines.append(f"  {row['slug']}: {state}{extra} · {row.get('page_title') or row['base_url']}")
        settings = result.get("settings") or {}
        lines.append(
            f"  cache_ttl {settings.get('cache_ttl_seconds')}s · "
            f"timeout {settings.get('request_timeout_seconds')}s · city + open-data hosts only"
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-cities info",
        "City hall address/phone/hours/email parsed live from the contact page",
        arguments=(
            CliArgument("city", "City slug or alias (e.g. welland, 'St. Catharines', notl)", optional=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def niagara_info_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = _city_arg(args)
        if city is None:
            return _missing_city()
        result, failure = _run(ctx, lambda store: store.info(city))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name']} ({result['city']}) — parsed live ({result['source_url']}, fetched {result['fetched_at']}):",
            f"  address: {result.get('address') or '—'}",
            f"  phone: {result.get('phone') or '—'}",
            f"  fax: {result.get('fax') or '—'}",
            f"  email: {result.get('email') or '—'}",
            f"  hours: {result.get('hours') or '—'}",
        ]
        if result.get("stale"):
            lines.append("  (stale cache served — see --json for cache_error)")
        elif result.get("cached"):
            lines.append("  (cached reading — see --json for cache_age_seconds)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-cities news",
        "Latest news items from a city's news listing (or RSS feed)",
        arguments=(
            CliArgument("city", "City slug or alias", optional=True),
            CliArgument("--limit", f"Maximum items (1-{MAX_NEWS_LIMIT})", kind=int, default=DEFAULT_NEWS_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def niagara_news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = _city_arg(args)
        if city is None:
            return _missing_city()
        limit, problem = _limit_arg(args, default=DEFAULT_NEWS_LIMIT, maximum=MAX_NEWS_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        result, failure = _run(ctx, lambda store: store.news(city, limit=limit))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name']} news: {result['count']} item(s) · fetched {result['fetched_at']} · {result['source_url']}"
        ]
        for item in result.get("news") or []:
            when = item.get("date") or item.get("date_label") or "—"
            lines.append(f"  [{when}] {item['title']}")
            if item.get("excerpt"):
                lines.append(f"      {item['excerpt']}")
            lines.append(f"      {item['url']}")
        if not result.get("news"):
            lines.append("  No news items could be parsed right now.")
        if result.get("stale"):
            lines.append("  (stale cache served — see --json for cache_error)")
        elif result.get("cached"):
            lines.append("  (cached reading — see --json for cache_age_seconds)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-cities recreation",
        "Registration portal deep link + facility highlights (deep links only, never logged in)",
        arguments=(
            CliArgument("city", "City slug or alias", optional=True),
            CliArgument("--limit", f"Maximum facility highlights (1-{MAX_FACILITY_LIMIT})", kind=int, default=DEFAULT_FACILITY_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def niagara_recreation_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = _city_arg(args)
        if city is None:
            return _missing_city()
        limit, problem = _limit_arg(args, default=DEFAULT_FACILITY_LIMIT, maximum=MAX_FACILITY_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        result, failure = _run(ctx, lambda store: store.recreation(city, limit=limit))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name']} recreation (fetched {result['fetched_at']}):",
            f"  landing: {result['registration_landing_url']}",
            f"  registration portal: {result.get('registration_portal_url') or '— none found —'}",
            f"  account: {result['account_note']}",
            f"  facility highlights: {result['facility_count']}",
        ]
        for facility in result.get("facility_highlights") or []:
            kind = facility.get("subtype") or facility.get("type") or facility.get("layer") or "—"
            lines.append(f"    {facility['name']} ({kind}) — {facility.get('address') or '—'}")
            if facility.get("amenities"):
                lines.append(f"      amenities: {', '.join(facility['amenities'])}")
        if not result.get("facility_highlights"):
            lines.append("    (no public FeatureServer highlights for this city)")
        for name, error in (result.get("errors") or {}).items():
            lines.append(f"  {name} error: {error}")
        lines.append("  Registration happens on the city/portal site — this tool never logs in or books.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-cities permits",
        "Permit search deep link + open permit datasets (deep link only)",
        arguments=(
            CliArgument("city", "City slug or alias", optional=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def niagara_permits_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = _city_arg(args)
        if city is None:
            return _missing_city()
        result, failure = _run(ctx, lambda store: store.permits(city))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name']} permits:",
            f"  permit search (deep link): {result.get('permit_search_url') or '— see city site —'}",
        ]
        if result.get("service_request_portal_url"):
            lines.append(f"  service request portal: {result['service_request_portal_url']}")
        lines.append(f"  open permit datasets: {result['count']}"
                     + (f" (CKAN organization:{result['ckan_org']})" if result.get("ckan_org") else ""))
        for dataset in result.get("datasets") or []:
            lines.append(f"    {dataset['title']} — {dataset['url']}")
            if dataset.get("notes_excerpt"):
                lines.append(f"      {dataset['notes_excerpt']}")
        if not result.get("datasets"):
            lines.append("    (none found in open data for this city)")
        for name, error in (result.get("errors") or {}).items():
            lines.append(f"  {name} error: {error}")
        lines.append("  Searching/applying happens on the city site — this tool is read-only.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-cities opendata",
        "Niagara Open Data (CKAN) datasets + ArcGIS Hub items for a city",
        arguments=(
            CliArgument("city", "City slug or alias", optional=True),
            CliArgument("--query", "Dataset search terms (combined with the city CKAN organization)"),
            CliArgument("--limit", f"Maximum datasets/items per source (1-{MAX_OPENDATA_LIMIT})", kind=int, default=DEFAULT_OPENDATA_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def niagara_opendata_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = _city_arg(args)
        if city is None:
            return _missing_city()
        limit, problem = _limit_arg(args, default=DEFAULT_OPENDATA_LIMIT, maximum=MAX_OPENDATA_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        query = args.get("query") or ""
        result, failure = _run(ctx, lambda store: store.opendata(city, query=str(query), limit=limit))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        ckan = result.get("ckan") or {}
        hub = result.get("arcgis_hub") or {}
        lines = [
            f"{result['name']} open data"
            + (f" for {result['query']!r}" if result.get("query") else "")
            + f": CKAN {result['dataset_count']} dataset(s)"
            + (f" (organization:{ckan.get('organization')}, total {ckan.get('count')})" if ckan.get("configured") else " (no CKAN org)")
            + f" · ArcGIS Hub {result['hub_count']} item(s)"
            + (f" ({hub.get('base_url')})" if hub.get("base_url") else "")
        ]
        for dataset in ckan.get("datasets") or []:
            lines.append(f"  [{dataset.get('organization') or 'dataset'}] {dataset['title']} — {dataset['url']}")
            if dataset.get("notes_excerpt"):
                lines.append(f"      {dataset['notes_excerpt']}")
        for item in hub.get("items") or []:
            kind = item.get("type") or "—"
            lines.append(f"  [hub · {kind}] {item['title']} — {item.get('url') or '—'}")
            if item.get("snippet"):
                lines.append(f"      {item['snippet']}")
        if not (ckan.get("datasets") or hub.get("items")):
            lines.append("  No datasets/items found for this query.")
        for name, error in (result.get("errors") or {}).items():
            lines.append(f"  {name} error: {error}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "niagara-cities digest",
        "Combined latest news across all 12 cities (per-city errors tolerated)",
        arguments=(
            CliArgument("--limit-per-city", f"Latest items per city (1-{MAX_DIGEST_LIMIT})", kind=int, default=DEFAULT_DIGEST_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def niagara_digest_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        limit, problem = _limit_arg(args, default=DEFAULT_DIGEST_LIMIT, maximum=MAX_DIGEST_LIMIT, key="limit_per_city")
        if problem:
            return CliResult(f"✗ {problem}", 1)
        result, failure = _run(ctx, lambda store: store.digest(limit_per_city=limit))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Niagara cities digest: {result['total_items']} item(s) from "
            f"{result['cities_ok']}/12 cities · fetched {result['fetched_at']}"
        ]
        for section in result.get("cities") or []:
            if not section.get("ok"):
                lines.append(f"  {section['city']}: FAILED — {section.get('error') or 'unknown error'}")
                continue
            lines.append(f"  {section['city']} ({section['count']}):")
            for item in section.get("news") or []:
                when = item.get("date") or item.get("date_label") or "—"
                lines.append(f"    [{when}] {item['title']} — {item['url']}")
            if not section.get("news"):
                lines.append("    (no items parsed)")
        return CliResult("\n".join(lines))
