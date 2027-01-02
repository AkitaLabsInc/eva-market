"""CLI for ``eva ipsc status|news|pages|results|calendar``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_CALENDAR_LIMIT,
    DEFAULT_NEWS_LIMIT,
    DEFAULT_PAGE_LIMIT,
    DEFAULT_RESULTS_LIMIT,
    IpscDeskError,
    IpscDeskStore,
)

ROOT_HELP = (
    "Usage: eva ipsc status [--json]\n"
    "       eva ipsc news [--limit N] [--json]\n"
    "       eva ipsc pages <query> [--limit N] [--json]\n"
    "       eva ipsc results [--year N] [--limit N] [--json]\n"
    "       eva ipsc calendar [query] [--country CC] [--limit N] [--json]\n"
    "\n"
    "  status    IPSC Desk sources, coverage, limits and caveats (no network)\n"
    "  news      Official ipsc.org news via WordPress REST (limit 1-15, default 10)\n"
    "  pages     Search official ipsc.org pages (rules, divisions, FAQs; limit 1-10)\n"
    "  results   Official Level III+ match result links (limit 1-15; year optional)\n"
    "  calendar  Upcoming matches from ipsc-calendar.com (limit 1-25; independent)\n"
    "\n"
    "IPSC results are published by match organizers via legacy.ipscadmin.org\n"
    "(embedded on ipsc.org/ipsc-match-results). PractiScore has no documented\n"
    "public API and is not scraped; scoring.services is not official and not used.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(f"✗ IPSC Desk {what} failed ({type(exc).__name__}).", 1)


def register(plugin) -> None:
    @plugin.cli_command("ipsc", "IPSC practical shooting news, pages, results and calendar (ipsc-desk)")
    def ipsc_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "ipsc status",
        "Show IPSC Desk sources, coverage, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def ipsc_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = IpscDeskStore(ctx.services).status()
        except IpscDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        limits = result["limits"]
        return CliResult(
            f"IPSC Desk: ipsc.org WP REST + official results listing (legacy.ipscadmin.org) + "
            f"ipsc-calendar.com (independent), keyless, verified {result['verified_on']} · "
            f"news ≤{limits['news_limit_max']} · pages ≤{limits['page_limit_max']} · "
            f"results ≤{limits['results_limit_max']} · calendar ≤{limits['calendar_limit_max']} · "
            "PractiScore/scoring.services not used"
        )

    @plugin.cli_command(
        "ipsc news",
        "Latest official IPSC news posts",
        arguments=(
            CliArgument("--limit", "Max posts (1-15, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def ipsc_news_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = IpscDeskStore(ctx.services).news(
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_NEWS_LIMIT
            )
        except IpscDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("news", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"IPSC news: {result['count']} post(s) from {result['url']}"]
        for index, item in enumerate(result["results"], 1):
            date_text = (item.get("date") or "")[:10] or "date n/a"
            lines.append(f"  {index}. {date_text}  {item['title']}\n     {item['url']}")
            if item.get("excerpt_short"):
                lines.append(f"     {item['excerpt_short']}")
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "ipsc pages",
        "Search official ipsc.org pages (rules, divisions, FAQs)",
        arguments=(
            CliArgument("query", "Search text (required)"),
            CliArgument("--limit", "Max pages (1-10, default 5)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def ipsc_pages_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = IpscDeskStore(ctx.services).page(
                query=args.get("query") or "",
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_PAGE_LIMIT,
            )
        except IpscDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("pages", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"IPSC pages matching '{result['query']}': {result['count']} of {result['returned_by_api']} returned"
        ]
        for index, item in enumerate(result["results"], 1):
            lines.append(f"  {index}. {item['title']}\n     {item['url']}")
            if item.get("excerpt_short"):
                lines.append(f"     {item['excerpt_short']}")
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "ipsc results",
        "Official IPSC match result links",
        arguments=(
            CliArgument("--year", "Results year (default current year, falls back one year if empty)", kind=int),
            CliArgument("--limit", "Max result links (1-15, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def ipsc_results_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = IpscDeskStore(ctx.services).results(
                year=args.get("year"),
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_RESULTS_LIMIT,
            )
        except IpscDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("results", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"IPSC results {result['year']}: {result['count']} shown of "
            f"{result['total_rows']} posted"
            + (f" (requested {result['requested_year']})" if result.get("fallback") else "")
        ]
        for index, item in enumerate(result["results"], 1):
            level = f" [Level {item['level']}]" if item.get("level") else ""
            lines.append(f"  {index}. {item['date']}  {item['title']}{level}\n     {item['url']}")
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "ipsc calendar",
        "Upcoming IPSC matches from ipsc-calendar.com",
        arguments=(
            CliArgument("query", "Optional search text (name, city, venue)", optional=True),
            CliArgument("--country", "ISO alpha-2 country code (e.g. CA) or 'all'; default all"),
            CliArgument("--limit", "Max matches (1-25, default 10)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def ipsc_calendar_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = IpscDeskStore(ctx.services).calendar(
                query=args.get("query"),
                country=args.get("country"),
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_CALENDAR_LIMIT,
            )
        except IpscDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("calendar", exc)
        if args.get("json"):
            return CliResult(_json(result))
        total = f" of {result['total_matches']}" if result.get("total_matches") is not None else ""
        lines = [
            f"IPSC calendar ({result['country']}): {result['count']} shown{total} — {result['source']}"
        ]
        for index, item in enumerate(result["results"], 1):
            when = item.get("date_text") or item.get("date") or "date n/a"
            where = f" — {item['location']}" if item.get("location") else ""
            level = f" [{item['level']}]" if item.get("level") else ""
            lines.append(f"  {index}. {when}  {item['name']}{level}{where}\n     {item['url']}")
        if result.get("note"):
            lines.append(str(result["note"]))
        return CliResult("\n".join(lines))
