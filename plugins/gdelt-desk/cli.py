"""CLI for ``eva gdelt status|search``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    ALLOWED_SORTS,
    ALLOWED_TIMESPANS,
    DEFAULT_MAXRECORDS,
    DEFAULT_SORT,
    DEFAULT_TIMESPAN,
    MAX_MAXRECORDS,
    GdeltError,
    GdeltStore,
)

ROOT_HELP = (
    "Usage: eva gdelt status [--json]\n"
    "       eva gdelt search --query QUERY [--timespan 15min|1h|24h|7d]\n"
    "                         [--max-records N] [--sort hybridrel|datedesc]\n"
    "                         [--country CAN] [--json]\n"
    "\n"
    "  status   GDELT DOC 2.0 endpoint, query syntax, limits and caveats (no network)\n"
    "  search   Global news search via the keyless GDELT DOC 2.0 artlist API\n"
    "\n"
    "GDELT is a public news index, not fact-checked; duplicates, paywalls and\n"
    "sensational coverage are possible. GDELT asks for at most one request every\n"
    "5 seconds; HTTP 429 is reported as a rate-limit error (wait and retry).\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("gdelt", "GDELT global news discovery (DOC 2.0 API)")
    def gdelt_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "gdelt status",
        "GDELT DOC 2.0 endpoint, query syntax, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def gdelt_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = GdeltStore(ctx.services).status()
        except GdeltError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"gdelt status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"GDELT Desk: DOC 2.0 API {result['endpoint']} · "
            f"{'verified' if result['verified'] else 'unverified'} {result['verified_at']} · "
            f"timeout {result['timeout_seconds']:.0f}s",
            f"  timespans: {', '.join(result['timespans'])} (default {result['default_timespan']}) · "
            f"sort: {', '.join(result['sorts'])} (default {result['default_sort']})",
            f"  maxrecords: default {result['maxrecords']['default']}, max {result['maxrecords']['max']}",
            f"  rate limit: {result['rate_limit']}",
            f"  GEO 2.0: omitted — {result['geo_api']['note']}",
            "  query syntax:",
        ]
        for key in ("phrase", "or_block", "country", "theme", "language", "domain", "example"):
            value = result["query_syntax"].get(key)
            if value:
                lines.append(f"    {key}: {value}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "gdelt search",
        "Search global news via the GDELT DOC 2.0 artlist API",
        arguments=(
            CliArgument("--query", "GDELT query (phrases, OR blocks, sourcecountry:/theme:/sourcelang:/domain: operators)"),
            CliArgument("--timespan", "Look-back window: 15min, 1h, 24h or 7d", choices=ALLOWED_TIMESPANS, default=DEFAULT_TIMESPAN),
            CliArgument("--max-records", f"Maximum articles (1-{MAX_MAXRECORDS})", kind=int, default=DEFAULT_MAXRECORDS),
            CliArgument("--sort", "Result order: hybridrel or datedesc", choices=ALLOWED_SORTS, default=DEFAULT_SORT),
            CliArgument("--country", "Optional 3-letter sourcecountry code (e.g. CAN)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def gdelt_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        query = args.get("query")
        if not query:
            return CliResult("✗ --query is required.", 1)
        try:
            result = GdeltStore(ctx.services).search(
                str(query),
                timespan=args.get("timespan") or DEFAULT_TIMESPAN,
                maxrecords=int(args["max_records"]) if args.get("max_records") is not None else DEFAULT_MAXRECORDS,
                sort=args.get("sort") or DEFAULT_SORT,
                country=args.get("country"),
            )
        except GdeltError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"gdelt search failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"GDELT search: {result['effective_query']!r} — {result['count']} article(s) "
            f"in {result['timespan']} · sort {result['sort']} — fetched {result['fetched_at']}"
        ]
        for article in result.get("articles") or []:
            when = article.get("seendate") or "—"
            lines.append(f"  [{when}] {article['title']}")
            details = article.get("domain") or "—"
            if article.get("sourcecountry"):
                details += f" · {article['sourcecountry']}"
            if article.get("language"):
                details += f" · {article['language']}"
            lines.append(f"      {details} — {article['url']}")
        if not result.get("articles"):
            lines.append("  No matching articles in the queried window.")
        lines.append("")
        lines.append(
            "GDELT is a public news index, not fact-checked; duplicates, paywalls and "
            "sensational coverage are possible. Verify claims against the linked article."
        )
        return CliResult("\n".join(lines))
