"""CLI for ``eva us-cities status|info|news|recreation|permits|opendata|three11|digest`` (three11 = the 311 lookup; the SDK rejects all-numeric subcommand words)."""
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
    UsCitiesStore,
    UsCitiesError,
)

ROOT_HELP = (
    "Usage: eva us-cities status [--json]\n"
    "       eva us-cities info <city> [--json]\n"
    "       eva us-cities news <city> [--limit N] [--json]\n"
    "       eva us-cities recreation <city> [--limit N] [--json]\n"
    "       eva us-cities permits <city> [--query TEXT] [--json]\n"
    "       eva us-cities opendata <city> [--query TEXT] [--limit N] [--json]\n"
    "       eva us-cities three11 <city> [--id ID|--query TEXT] [--json]  (311 lookup)\n"
    "       eva us-cities digest [--limit-per-city N] [--json]\n"
    "\n"
    "  status      Per-city reachability + portal-type matrix for all 30 cities\n"
    "  info        City hall address/phone/hours/email parsed live from the contact page\n"
    "  news        Latest news items from the city's news listing (or RSS feed)\n"
    "  recreation  Registration portal deep link + facility highlights (deep links only, never logged in)\n"
    "  permits     Permit search deep link + live open permit datasets/records\n"
    "  opendata    Per-city open-data datasets (Socrata/CKAN/ArcGIS Hub), normalized\n"
    "  three11     Read-only 311 request lookup by id or bounded address/service text (never submits)\n"
    "  digest      Combined latest news across all 30 cities (per-city errors tolerated)\n"
    "\n"
    f"  Cities: {', '.join(SUPPORTED_SLUGS)}\n"
    "  Aliases are forgiving (e.g. NYC, 'New York City', Philly, DC).\n"
    "Read-only: recreation/permit portals are deep links only and 311 is\n"
    "lookup-only — this tool never logs in, books, submits, or files a request.\n"
    "Every subcommand accepts --json.\n"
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
        return fn(UsCitiesStore(ctx.services)), None
    except UsCitiesError as exc:
        return None, _fail(exc)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return None, CliResult(f"✗ us-cities command failed ({type(exc).__name__})", 1)


def _missing_city() -> CliResult:
    return CliResult(
        f"✗ city is required. Supported cities: {', '.join(SUPPORTED_SLUGS)}.", 1
    )


def _cache_suffix(result: Mapping[str, Any]) -> list[str]:
    if result.get("stale"):
        return ["  (stale cache served — see --json for cache_error)"]
    if result.get("cached"):
        return ["  (cached reading — see --json for cache_age_seconds)"]
    return []


def register(plugin) -> None:
    @plugin.cli_command("us-cities", "US Cities Desk: 30 US cities, open data, news and 311 lookup")
    def us_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "us-cities status",
        "Per-city reachability + portal-type matrix for all 30 US cities",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def us_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        result, failure = _run(ctx, lambda store: store.status())
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        summary = result.get("summary") or {}
        by_type = summary.get("by_portal_type") or {}
        type_bits = " · ".join(f"{k} {v}" for k, v in sorted(by_type.items()))
        lines = [
            f"US Cities: {summary.get('reachable')}/{summary.get('total')} reachable · "
            f"{type_bits} · checked {result['checked_at']}"
        ]
        for row in result.get("cities") or []:
            state = "reachable" if row.get("reachable") else "UNREACHABLE"
            extra = f" · {row.get('portal_label') or row.get('portal_type')}"
            if row.get("ckan_dataset_count") is not None:
                extra += f" · CKAN {row['ckan_dataset_count']} datasets"
            if row.get("socrata_dataset_count") is not None:
                extra += f" · Socrata {row['socrata_dataset_count']} datasets"
            if row.get("311_mode"):
                extra += f" · 311:{row['311_mode']}"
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
        "us-cities info",
        "City hall address/phone/hours/email parsed live from the contact page",
        arguments=(
            CliArgument("city", "City slug or alias (e.g. new-york, NYC, philly)", optional=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def us_info_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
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
        ] + _cache_suffix(result)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-cities news",
        "Latest news items from a city's news listing (or RSS feed)",
        arguments=(
            CliArgument("city", "City slug or alias", optional=True),
            CliArgument("--limit", f"Maximum items (1-{MAX_NEWS_LIMIT})", kind=int, default=DEFAULT_NEWS_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def us_news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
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
        lines += _cache_suffix(result)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-cities recreation",
        "Registration portal deep link + facility highlights (deep links only, never logged in)",
        arguments=(
            CliArgument("city", "City slug or alias", optional=True),
            CliArgument("--limit", f"Maximum facility highlights (1-{MAX_FACILITY_LIMIT})", kind=int, default=DEFAULT_FACILITY_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def us_recreation_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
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
            lines.append("    (no public facility highlights for this city)")
        for name, error in (result.get("errors") or {}).items():
            lines.append(f"  {name} error: {error}")
        lines.append("  Registration happens on the city/portal site — this tool never logs in or books.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-cities permits",
        "Permit search deep link + live open permit datasets/records (deep link only)",
        arguments=(
            CliArgument("city", "City slug or alias", optional=True),
            CliArgument("--query", "Address/street text (Socrata $where filter; metadata terms elsewhere)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def us_permits_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = _city_arg(args)
        if city is None:
            return _missing_city()
        query = args.get("query") or ""
        result, failure = _run(ctx, lambda store: store.permits(city, query=str(query)))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name']} permits ({result.get('portal_label') or result.get('portal_type')}):",
            f"  permit search (deep link): {result.get('permit_search_url') or '— see city site —'}",
        ]
        if result.get("query"):
            lines.append(f"  query: {result['query']}")
        lines.append(f"  open permit datasets: {result['count']}"
                     + (f" (CKAN organization:{result['ckan_org']})" if result.get("ckan_org") else ""))
        for dataset in result.get("datasets") or []:
            lines.append(f"    {dataset['title']} — {dataset.get('url') or '—'}")
            if dataset.get("notes_excerpt"):
                lines.append(f"      {dataset['notes_excerpt']}")
        if not result.get("datasets"):
            lines.append("    (none found in open data for this city)")
        if result.get("permit_records"):
            lines.append(f"  live permit records: {result['permit_record_count']}")
            for record in result["permit_records"]:
                bits = " · ".join(
                    str(v) for v in (record.get("number"), record.get("address"),
                                     record.get("status"), record.get("date"),
                                     record.get("type")) if v
                )
                lines.append(f"    {bits}")
            if result.get("permits_api_url"):
                lines.append(f"    SODA: {result['permits_api_url']}")
        for name, error in (result.get("errors") or {}).items():
            lines.append(f"  {name} error: {error}")
        lines.append("  Searching/applying happens on the city site — this tool is read-only.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-cities opendata",
        "Per-city open-data datasets (Socrata/CKAN/ArcGIS Hub), normalized",
        arguments=(
            CliArgument("city", "City slug or alias", optional=True),
            CliArgument("--query", "Dataset search terms"),
            CliArgument("--limit", f"Maximum datasets/items per source (1-{MAX_OPENDATA_LIMIT})", kind=int, default=DEFAULT_OPENDATA_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def us_opendata_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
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
        portal = result.get("portal") or {}
        lines = [
            f"{result['name']} open data"
            + (f" for {result['query']!r}" if result.get("query") else "")
            + f": {result['dataset_count']} dataset(s) via {portal.get('label') or result.get('portal_type')}"
            + (f" (total {result.get('datasets_total')})" if result.get("datasets_total") is not None else "")
            + f" · {portal.get('search_url') or ''}"
        ]
        for dataset in result.get("datasets") or []:
            fmt = "/".join(dataset.get("formats") or []) or "—"
            lines.append(f"  [{dataset.get('organization') or dataset.get('source') or 'dataset'} · {fmt}] {dataset['title']} — {dataset.get('url') or '—'}")
            if dataset.get("notes_excerpt"):
                lines.append(f"      {dataset['notes_excerpt']}")
        if not result.get("datasets"):
            lines.append("  No datasets found for this query (explicit empty, never invented).")
            if portal.get("landing_url"):
                lines.append(f"  Portal landing (deep link): {portal['landing_url']}")
        for name, error in (result.get("errors") or {}).items():
            lines.append(f"  {name} error: {error}")
        return CliResult("\n".join(lines))

    # NOTE: the SDK rejects all-numeric CLI subcommand words ("311" is not an
    # identifier) and the validator forbids private-import/private-state
    # workarounds, so the 311 lookup subcommand is spelled "three11":
    # `eva us-cities three11 <city> --id ...|--query ...`. The tool itself
    # remains city_311.
    @plugin.cli_command(
        "us-cities three11",
        "Read-only 311 request lookup by id or bounded address/service text (never submits)",
        arguments=(
            CliArgument("city", "City slug or alias", optional=True),
            CliArgument("--id", "Service request id to look up"),
            CliArgument("--query", "Bounded address/service text (recent-window search)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def us_311_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        city = _city_arg(args)
        if city is None:
            return _missing_city()
        request_id = str(args.get("id") or "")
        query = str(args.get("query") or "")
        result, failure = _run(
            ctx, lambda store: store.city_311(city, service_request_id=request_id, query=query)
        )
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['name']} 311 [{result.get('mode')}]: {result['request_count']} request(s) · "
            f"{result.get('source_url') or result.get('deep_link_311_url')}"
        ]
        if result.get("service_request_id"):
            lines.append(f"  id: {result['service_request_id']}")
        if result.get("query"):
            lines.append(f"  query: {result['query']}")
        for req in result.get("requests") or []:
            bits = " · ".join(
                str(v) for v in (req.get("service_request_id"), req.get("status"),
                                 req.get("service_name"), req.get("address"),
                                 req.get("requested_datetime")) if v
            )
            lines.append(f"    {bits}")
        for dataset in result.get("datasets") or []:
            lines.append(f"    dataset: {dataset['title']} — {dataset.get('url') or '—'}")
        if not result.get("requests") and not result.get("datasets"):
            lines.append("    (no matching requests returned)")
        for name, error in (result.get("errors") or {}).items():
            lines.append(f"  {name} error: {error}")
        lines.append(f"  311 deep link: {result.get('deep_link_311_url')} — lookup only, never submits.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "us-cities digest",
        "Combined latest news across all 30 cities (per-city errors tolerated)",
        arguments=(
            CliArgument("--limit-per-city", f"Latest items per city (1-{MAX_DIGEST_LIMIT})", kind=int, default=DEFAULT_DIGEST_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def us_digest_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        limit, problem = _limit_arg(args, default=DEFAULT_DIGEST_LIMIT, maximum=MAX_DIGEST_LIMIT, key="limit_per_city")
        if problem:
            return CliResult(f"✗ {problem}", 1)
        result, failure = _run(ctx, lambda store: store.digest(limit_per_city=limit))
        if failure is not None:
            return failure
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"US cities digest: {result['total_items']} item(s) from "
            f"{result['cities_ok']}/{len(result.get('supported_cities') or [])} cities · fetched {result['fetched_at']}"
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
