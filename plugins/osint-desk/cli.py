"""CLI for ``eva osint status|search|news|wiki|govdata|archive|github|deep``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    ALLOWED_ARCHIVE_MODES,
    ALLOWED_GITHUB_MODES,
    ALLOWED_GITHUB_SORTS,
    ALLOWED_NEWS_SOURCES,
    ALLOWED_SEARCH_PROVIDERS,
    ALLOWED_TIMESPANS,
    ALLOWED_GOV_PORTALS,
    DEFAULT_GITHUB_SORT,
    DEFAULT_LIMIT,
    DEFAULT_TIMESPAN,
    DEEP_DEFAULT_LIMIT,
    DEEP_MAX_LIMIT,
    MAX_DEPTH,
    MAX_LIMIT,
    WIKI_MAX_LIMIT,
    WIKI_DEFAULT_LIMIT,
    OsintError,
    OsintStore,
)

ROOT_HELP = (
    "Usage: eva osint status [--json]\n"
    "       eva osint search <query> [--provider auto|duckduckgo|brave|tavily]\n"
    "                          [--limit N] [--json]\n"
    "       eva osint news <query> [--source auto|gdelt|google]\n"
    "                        [--timespan 15min|1h|24h|7d] [--limit N] [--json]\n"
    "       eva osint wiki <query> [--limit N] [--depth 0|1|2] [--json]\n"
    "       eva osint govdata [query] [--portal auto|canada|us] [--id DATASET_ID]\n"
    "                         [--limit N] [--start N] [--json]\n"
    "       eva osint archive <query> [--mode cdx|availability|ia] [--limit N]\n"
    "                           [--from-year Y] [--to-year Y] [--timestamp TS] [--json]\n"
    "       eva osint github <query> [--mode repositories|code]\n"
    "                        [--sort best-match|stars|forks|updated] [--language LANG]\n"
    "                        [--limit N] [--json]\n"
    "       eva osint deep <query> [--limit N] [--depth 0|1|2] [--json]\n"
    "\n"
    "  status      Configured sources, key presence (never values), limits (no network)\n"
    "  search      Web search: DuckDuckGo Lite keyless, Brave/Tavily when configured\n"
    "  news        GDELT DOC 2.0 + Google News RSS, deduplicated by URL\n"
    "  wiki        Wikipedia search+summary and Wikidata relations (capped expansion)\n"
    "  govdata     Canada CKAN + catalog.data.gov datasets (search or --id detail)\n"
    "  archive     Wayback CDX/availability captures or Internet Archive search\n"
    "  github      GitHub repository or code search (code needs a token)\n"
    "  deep        Evidence dossier combining wiki + news + web + govdata\n"
    "\n"
    "Keys come from settings or BRAVE_API_KEY / TAVILY_API_KEY / GITHUB_TOKEN and\n"
    "are never shown. Queries leave this machine to the fixed provider hosts.\n"
    "OSINT results are leads from public indexes, not fact-checked evidence.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _int_arg(args: Mapping[str, Any], name: str, default: int, lo: int, hi: int) -> tuple[int | None, str | None]:
    raw = args.get(name)
    if raw is None:
        return default, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, f"{name} must be an integer between {lo} and {hi}."
    if value < lo or value > hi:
        return None, f"{name} must be between {lo} and {hi}."
    return value, None


def _query_arg(args: Mapping[str, Any]) -> str | None:
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        return None
    return query


def _snippet(value: Any, limit: int = 200) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _error_suffix(errors: Any) -> str:
    if not errors:
        return ""
    parts = []
    for item in errors:
        who = item.get("provider") or item.get("source") or item.get("portal") or item.get("section") or "?"
        parts.append(f"{who} ({item.get('reason')})")
    return " · failed: " + "; ".join(parts)


def register(plugin) -> None:
    @plugin.cli_command("osint", "OSINT Desk — multi-source open-source evidence lookup")
    def osint_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "osint status",
        "Configured OSINT sources, key presence and limits",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def osint_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = OsintStore(ctx.services).status()
        except OsintError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ status failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"OSINT Desk v{result['version']} · timeout {result['timeout_seconds']:.0f}s · "
            f"checked {result['checked_at']}"
        ]
        for name, source in result["sources"].items():
            if source.get("key_required"):
                state = f"configured ({source['key_source']})" if source["configured"] else "not configured"
            elif name == "github":
                state = f"token {'configured (' + str(source['key_source']) + ')' if source['configured'] else 'not set (optional)'}"
            else:
                state = "keyless"
            verified = "verified" if source.get("verified") else "see notes"
            lines.append(f"  {name}: {state} · {verified} · {source.get('endpoint')}")
        lines.append(f"  settings errors: {len(result['settings_errors'])}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "osint search",
        "Web search: DuckDuckGo Lite keyless, Brave/Tavily when configured",
        arguments=(
            CliArgument("query", "Web search query"),
            CliArgument("--provider", "Provider: auto, duckduckgo, brave or tavily", choices=ALLOWED_SEARCH_PROVIDERS, default="auto"),
            CliArgument("--limit", f"Maximum results (1-{MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def osint_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = _query_arg(args)
        if query is None:
            return CliResult("✗ query is required.", 1)
        limit, problem = _int_arg(args, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        try:
            result = OsintStore(ctx.services).search(
                query, provider=args.get("provider") or "auto", limit=limit
            )
        except OsintError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ search failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"✓ web search {query!r} · {result['count']} result(s) · "
            f"providers ok: {', '.join(result['providers_ok']) or '—'}"
            f"{_error_suffix(result.get('errors'))} · fetched {result['fetched_at']}"
        ]
        for index, row in enumerate(result.get("results") or [], start=1):
            extras = f" · {'/'.join(row.get('providers') or [])}"
            lines.append(f"{index}. {row.get('title') or '(untitled)'} — {row.get('url')}{extras}")
            snippet = _snippet(row.get("snippet"))
            if snippet:
                lines.append(f"   {snippet}")
        if not result.get("results"):
            lines.append("No results.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "osint news",
        "News search via GDELT DOC 2.0 and Google News RSS",
        arguments=(
            CliArgument("query", "News search query"),
            CliArgument("--source", "Source: auto, gdelt or google", choices=ALLOWED_NEWS_SOURCES, default="auto"),
            CliArgument("--timespan", "GDELT look-back: 15min, 1h, 24h or 7d", choices=ALLOWED_TIMESPANS, default=DEFAULT_TIMESPAN),
            CliArgument("--limit", f"Maximum articles (1-{MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def osint_news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = _query_arg(args)
        if query is None:
            return CliResult("✗ query is required.", 1)
        limit, problem = _int_arg(args, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        try:
            result = OsintStore(ctx.services).news(
                query,
                source=args.get("source") or "auto",
                limit=limit,
                timespan=args.get("timespan") or DEFAULT_TIMESPAN,
            )
        except OsintError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ news search failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"✓ news {query!r} · {result['count']} article(s) · sources ok: "
            f"{', '.join(result['sources_ok']) or '—'}{_error_suffix(result.get('errors'))} "
            f"· fetched {result['fetched_at']}"
        ]
        for article in result.get("articles") or []:
            when = article.get("published") or "—"
            lines.append(f"  [{when}] {article.get('title')}")
            details = article.get("domain") or "—"
            if article.get("sourcecountry"):
                details += f" · {article['sourcecountry']}"
            if article.get("outlet"):
                details += f" · {article['outlet']}"
            lines.append(f"      {details} — {article.get('url')}")
        if not result.get("articles"):
            lines.append("No matching articles.")
        lines.append("")
        lines.append("News indexes are not fact-checked; verify claims against the linked article.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "osint wiki",
        "Wikipedia search+summary and Wikidata relations with capped expansion",
        arguments=(
            CliArgument("query", "Wikipedia/Wikidata search term"),
            CliArgument("--limit", f"Maximum results (1-{WIKI_MAX_LIMIT})", kind=int),
            CliArgument("--depth", f"Wikidata expansion depth (0-{MAX_DEPTH})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def osint_wiki_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = _query_arg(args)
        if query is None:
            return CliResult("✗ query is required.", 1)
        limit, problem = _int_arg(args, "limit", WIKI_DEFAULT_LIMIT, 1, WIKI_MAX_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        depth, depth_problem = _int_arg(args, "depth", 1, 0, MAX_DEPTH)
        if depth_problem:
            return CliResult(f"✗ {depth_problem}", 1)
        try:
            result = OsintStore(ctx.services).wiki(query, limit=limit, depth=depth)
        except OsintError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ wiki lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"✓ wiki {query!r} · {result['count']} result(s) · depth {result['depth']} "
            f"· fetched {result['fetched_at']}"
        ]
        for row in result.get("results") or []:
            lines.append(f"  {row.get('title')} — {row.get('url')}")
            if row.get("summary"):
                lines.append(f"      {_snippet(row['summary'], 300)}")
            if row.get("wikidata_id"):
                lines.append(f"      wikidata: {row['wikidata_id']}")
        wikidata = result.get("wikidata")
        if wikidata and wikidata.get("entity"):
            entity = wikidata["entity"]
            lines.append(
                f"  Wikidata {entity['id']} ({entity.get('label') or '—'}): "
                f"{entity.get('description') or '—'}"
            )
            rels = entity.get("relations") or []
            if rels:
                lines.append(
                    "      relations: "
                    + ", ".join(f"{r['property']}->{r['value_id']}" for r in rels[:10])
                )
            for node in wikidata.get("expanded") or []:
                lines.append(
                    f"      + depth {node.get('depth')} {node['id']} "
                    f"({node.get('label') or '—'}) via {node.get('via', {}).get('property')}"
                )
        else:
            lines.append("  No Wikidata entity matched.")
        if result.get("warnings"):
            lines.append(f"  warnings: {len(result['warnings'])} (see --json)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "osint govdata",
        "Government datasets: Canada CKAN and catalog.data.gov",
        arguments=(
            CliArgument("query", "Dataset search query (omit with --id)", optional=True),
            CliArgument("--portal", "Portal: auto, canada or us", choices=ALLOWED_GOV_PORTALS, default="auto"),
            CliArgument("--id", "Dataset id/name or slug for detail mode"),
            CliArgument("--limit", f"Maximum datasets per portal (1-{MAX_LIMIT})", kind=int),
            CliArgument("--start", "Canada CKAN offset (ignored for us)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def osint_govdata_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        limit, problem = _int_arg(args, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        start, start_problem = _int_arg(args, "start", 0, 0, 100000)
        if start_problem:
            return CliResult(f"✗ {start_problem}", 1)
        try:
            result = OsintStore(ctx.services).govdata(
                args.get("query") or None,
                portal=args.get("portal") or "auto",
                limit=limit,
                dataset_id=args.get("id") or None,
                start=start,
            )
        except OsintError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ govdata lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        label = result.get("dataset_id") or result.get("query")
        lines = [
            f"✓ govdata {label!r} ({result['mode']} · {result['portal']}) · "
            f"{result['count']} dataset(s){_error_suffix(result.get('errors'))} "
            f"· fetched {result['fetched_at']}"
        ]
        for row in result.get("datasets") or []:
            lines.append(f"  [{row.get('portal')}] {row.get('title')} — {row.get('url')}")
            details = []
            if row.get("organization"):
                details.append(str(row["organization"]))
            if row.get("resources_count") is not None:
                details.append(f"{row['resources_count']} resource(s)")
            if row.get("modified"):
                details.append(f"modified {row['modified']}")
            if details:
                lines.append(f"      {' · '.join(details)}")
            if row.get("description"):
                lines.append(f"      {_snippet(row['description'], 240)}")
            for res in row.get("resources") or []:
                lines.append(f"      resource: {res.get('name') or res.get('format') or '—'} — {res.get('url') or '—'}")
        if not result.get("datasets"):
            lines.append("No datasets.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "osint archive",
        "Wayback CDX/availability captures or Internet Archive search",
        arguments=(
            CliArgument("query", "Host/URL (cdx, availability) or IA search query (ia)"),
            CliArgument("--mode", "Mode: cdx, availability or ia", choices=ALLOWED_ARCHIVE_MODES, default="cdx"),
            CliArgument("--limit", f"Maximum captures/documents (1-{MAX_LIMIT})", kind=int),
            CliArgument("--from-year", "CDX from-year (cdx mode)", kind=int),
            CliArgument("--to-year", "CDX to-year (cdx mode)", kind=int),
            CliArgument("--timestamp", "Wayback timestamp digits (availability mode)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def osint_archive_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = _query_arg(args)
        if query is None:
            return CliResult("✗ query is required.", 1)
        limit, problem = _int_arg(args, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        try:
            result = OsintStore(ctx.services).archive(
                query,
                mode=args.get("mode") or "cdx",
                limit=limit,
                from_year=args.get("from_year"),
                to_year=args.get("to_year"),
                timestamp=args.get("timestamp") or None,
            )
        except OsintError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ archive lookup failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"✓ archive ({result['mode']}) {result['query']!r} · {result['count']} item(s) "
            f"· fetched {result['fetched_at']}"
        ]
        for cap in result.get("captures") or []:
            lines.append(
                f"  [{cap.get('timestamp') or '—'}] {cap.get('original')} — {cap.get('url')}"
            )
        snapshot = result.get("snapshot")
        if result["mode"] == "availability":
            if snapshot:
                lines.append(
                    f"  nearest: {snapshot.get('timestamp')} · status {snapshot.get('status')} · {snapshot.get('url')}"
                )
            else:
                lines.append("  No archived snapshot found.")
        for doc in result.get("documents") or []:
            lines.append(f"  {doc.get('title')} ({doc.get('year') or '—'}) — {doc.get('url')}")
            if doc.get("description"):
                lines.append(f"      {_snippet(doc['description'], 240)}")
        if result.get("warnings"):
            lines.append(f"  warnings: {len(result['warnings'])} (see --json)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "osint github",
        "GitHub repository or code search (code needs a token)",
        arguments=(
            CliArgument("query", "GitHub search query"),
            CliArgument("--mode", "Mode: repositories or code", choices=ALLOWED_GITHUB_MODES, default="repositories"),
            CliArgument("--sort", "Repository sort: best-match, stars, forks or updated", choices=ALLOWED_GITHUB_SORTS, default=DEFAULT_GITHUB_SORT),
            CliArgument("--language", "Optional language filter"),
            CliArgument("--limit", f"Maximum results (1-{MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def osint_github_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = _query_arg(args)
        if query is None:
            return CliResult("✗ query is required.", 1)
        limit, problem = _int_arg(args, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        try:
            result = OsintStore(ctx.services).github(
                query,
                mode=args.get("mode") or "repositories",
                limit=limit,
                sort=args.get("sort") or DEFAULT_GITHUB_SORT,
                language=args.get("language") or None,
            )
        except OsintError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ github search failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"✓ github ({result['mode']}) {result['query']!r} · {result['count']} result(s) "
            f"· total {result['total_count']}{_error_suffix([])} · fetched {result['fetched_at']}"
        ]
        for row in result.get("results") or []:
            if result["mode"] == "repositories":
                lines.append(
                    f"  {row.get('full_name')} — {row.get('url')}"
                )
                details = []
                if row.get("stars") is not None:
                    details.append(f"★ {row['stars']} · forks {row['forks']}")
                if row.get("language"):
                    details.append(str(row["language"]))
                if details:
                    lines.append(f"      {' · '.join(details)}")
                if row.get("description"):
                    lines.append(f"      {_snippet(row['description'], 240)}")
            else:
                lines.append(
                    f"  {row.get('repository')} · {row.get('path')} — {row.get('url')}"
                )
                for frag in row.get("fragments") or []:
                    lines.append(f"      {_snippet(frag, 240)}")
        if not result.get("results"):
            lines.append("No results.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "osint deep",
        "Evidence dossier: wiki + news + web + govdata for one query",
        arguments=(
            CliArgument("query", "Entity/query for the dossier"),
            CliArgument("--limit", f"Maximum items per section (1-{DEEP_MAX_LIMIT})", kind=int, default=DEEP_DEFAULT_LIMIT),
            CliArgument("--depth", f"Wikidata expansion depth (0-{MAX_DEPTH})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def osint_deep_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = _query_arg(args)
        if query is None:
            return CliResult("✗ query is required.", 1)
        limit, problem = _int_arg(args, "limit", DEEP_DEFAULT_LIMIT, 1, DEEP_MAX_LIMIT)
        if problem:
            return CliResult(f"✗ {problem}", 1)
        depth, depth_problem = _int_arg(args, "depth", 1, 0, MAX_DEPTH)
        if depth_problem:
            return CliResult(f"✗ {depth_problem}", 1)
        try:
            result = OsintStore(ctx.services).deep(query, limit=limit, depth=depth)
        except OsintError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ deep dossier failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        counts = result.get("counts") or {}
        lines = [
            f"✓ OSINT deep dossier {query!r} · wiki {counts.get('wiki_results')} · "
            f"news {counts.get('news_articles')} · web {counts.get('web_results')} · "
            f"govdata {counts.get('gov_datasets')}"
            f"{' · PARTIAL' if result.get('partial') else ''} · fetched {result['fetched_at']}"
        ]
        sections = result.get("sections") or {}
        wiki = sections.get("wiki")
        if wiki:
            for row in (wiki.get("results") or [])[:5]:
                lines.append(f"  wiki: {row.get('title')} — {row.get('url')}")
            entity = (wiki.get("wikidata") or {}).get("entity")
            if entity:
                lines.append(f"  wikidata: {entity['id']} ({entity.get('label') or '—'})")
        news = sections.get("news")
        if news:
            for row in (news.get("articles") or [])[:5]:
                lines.append(f"  news: {row.get('title')} — {row.get('url')}")
        web = sections.get("web")
        if web:
            for row in (web.get("results") or [])[:5]:
                lines.append(f"  web: {row.get('title')} — {row.get('url')}")
        gov = sections.get("govdata")
        if gov:
            for row in (gov.get("datasets") or [])[:5]:
                lines.append(f"  govdata: {row.get('title')} — {row.get('url')}")
        for err in result.get("errors") or []:
            lines.append(f"  ✗ {err.get('section')} ({err.get('reason')}): {err.get('message')}")
        lines.append("")
        lines.append("Evidence bundle only — verify claims against the linked primary sources.")
        return CliResult("\n".join(lines))
