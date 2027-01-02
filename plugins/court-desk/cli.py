"""CLI for ``eva court status|search|detail|courts``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_COURTS_LIMIT,
    DEFAULT_LIMIT,
    DEFAULT_PAGE,
    KEY_ENV,
    KEY_SETTING,
    TOKEN_URL,
    VERIFIED_ON,
    CourtDeskError,
    courts,
    detail,
    search,
    status,
)

ROOT_HELP = (
    "Usage: eva court status [--json]\n"
    "       eva court search <query> [--type opinions|dockets] [--court ID]\n"
    "                              [--filed-after YYYY-MM-DD] [--filed-before YYYY-MM-DD]\n"
    "                              [--order-by newest|oldest|relevance] [--limit N] [--json]\n"
    "       eva court detail <id> [--kind opinion|docket] [--json]\n"
    "       eva court courts [query] [--jurisdiction CODE] [--limit N] [--page N] [--json]\n"
    "\n"
    "U.S. court records via the CourtListener REST API v4 (Free Law Project).\n"
    "A CourtListener API token is required for search and detail: set the\n"
    f"courtlistener_api_key plugin setting or {KEY_ENV} (create a free token\n"
    f"at {TOKEN_URL}). The court registry (`eva court courts`) and status work\n"
    "without a token. CourtListener is not legal advice: opinions may be\n"
    "unpublished or missing, PACER/RECAP dockets are incomplete, and every\n"
    "citation and docket should be verified against official court records.\n"
    "Default rate limit is 5 requests/minute, 50/hour, 125/day.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(
        f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1
    )


def _token_line(result: Mapping[str, Any]) -> str:
    if result.get("auth_configured"):
        return f"token configured ({result.get('auth_source')})"
    return (
        f"token NOT configured — set {KEY_SETTING} or {KEY_ENV} "
        f"(search/detail need one; courts is keyless)"
    )


def register(plugin) -> None:
    @plugin.cli_command(
        "court",
        "U.S. court records via CourtListener REST API v4 (search/detail need a token)",
    )
    def court_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "court status",
        "Show court desk source, token status, limits and legal-research caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def court_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except CourtDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Court desk: {_token_line(result)} · source CourtListener REST API v4 · "
            f"timeout {result['timeout_seconds']}s · search limit "
            f"{result['limits']['default_search_limit']}/"
            f"{result['limits']['max_search_limit']} · courts limit "
            f"{result['limits']['default_courts_limit']}/"
            f"{result['limits']['max_courts_limit']} · verified {VERIFIED_ON} · "
            "not legal advice; verify official court records · rate limit 5/min, "
            "125/day"
        )

    @plugin.cli_command(
        "court search",
        "Search U.S. court opinions or dockets (CourtListener v4; needs a token)",
        arguments=(
            CliArgument("query", "Search text (e.g. 'copyright' or 'Miranda')"),
            CliArgument(
                "--type",
                "What to search: opinions (default) or dockets",
                choices=("opinions", "dockets"),
            ),
            CliArgument("--court", "Court id filter (e.g. scotus, ca9, nysd)"),
            CliArgument("--filed-after", "Earliest filing date (YYYY-MM-DD)"),
            CliArgument("--filed-before", "Latest filing date (YYYY-MM-DD)"),
            CliArgument(
                "--order-by",
                "Ordering: newest (default), oldest or relevance",
                choices=("newest", "oldest", "relevance"),
            ),
            CliArgument(
                "--limit", "Maximum results (1-20, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def court_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                query=args.get("query") or "",
                type=args.get("type") or "opinions",
                court=args.get("court"),
                filed_after=args.get("filed_after"),
                filed_before=args.get("filed_before"),
                order_by=args.get("order_by"),
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_LIMIT,
            )
        except CourtDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = f"Court search '{result['query']}' [{result['type']}]"
        if result.get("court"):
            header += f" court={result['court']}"
        if result.get("filed_after") or result.get("filed_before"):
            header += (
                f" filed {result.get('filed_after') or '…'}.."
                f"{result.get('filed_before') or '…'}"
            )
        header += (
            f": {result['count']} shown of {result['total_results']} total "
            f"(limit {result['limit']}, order {result['order_by']})"
        )
        lines = [header]
        for item in result["results"]:
            bits = [item["case_name"] or "(unnamed case)"]
            if item.get("court"):
                bits.append(item["court"])
            if item.get("date_filed"):
                bits.append(item["date_filed"])
            if item.get("citation"):
                bits.append(item["citation"])
            if item.get("docket_number"):
                bits.append(f"No. {item['docket_number']}")
            lines.append(f"  {item['id'] or '—'} — " + " · ".join(bits))
            if item.get("summary_short"):
                lines.append(f"     {item['summary_short']}")
            if item.get("url"):
                lines.append(f"     {item['url']}")
        if result.get("has_more"):
            lines.append("Note: more results are available from CourtListener; "
                         "narrow the query or dates to see different cases.")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if not result["results"] and not result.get("notes"):
            lines.append("No cases matched.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "court detail",
        "Fetch one opinion cluster (metadata + text excerpt) or a docket",
        arguments=(
            CliArgument(
                "id",
                "Cluster id (kind=opinion) or docket id (kind=docket)",
                kind=int,
            ),
            CliArgument(
                "--kind",
                "opinion (default; cluster id) or docket (docket id)",
                choices=("opinion", "docket"),
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def court_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = detail(
                ctx.services,
                id=args.get("id"),
                kind=args.get("kind") or "opinion",
            )
        except CourtDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result["kind"] == "docket":
            lines = [
                f"{result['case_name'] or '(unnamed docket)'} — docket {result['id']}"
                + (f" · {result['court']}" if result.get("court") else "")
                + (
                    f" ({result['court_id']})"
                    if result.get("court_id")
                    else ""
                )
            ]
            meta = []
            if result.get("docket_number"):
                meta.append(f"No. {result['docket_number']}")
            if result.get("date_filed"):
                meta.append(f"filed {result['date_filed']}")
            if result.get("date_terminated"):
                meta.append(f"terminated {result['date_terminated']}")
            if result.get("judges"):
                meta.append(f"judge {result['judges']}")
            if meta:
                lines.append("  " + " · ".join(meta))
            if result.get("cluster_ids"):
                lines.append(
                    "  opinion clusters: "
                    + ", ".join(str(cid) for cid in result["cluster_ids"])
                )
            for note in result.get("notes") or []:
                lines.append(f"Note: {note}")
            if result.get("url"):
                lines.append(f"  page: {result['url']}")
            lines.append(f"  source: {result.get('attribution')}")
            return CliResult("\n".join(lines))

        lines = [
            f"{result['case_name'] or '(unnamed case)'} — opinion cluster "
            f"{result['id']}"
            + (f" · {result['court']}" if result.get("court") else "")
            + (f" ({result['court_id']})" if result.get("court_id") else "")
        ]
        meta = []
        if result.get("date_filed"):
            meta.append(f"filed {result['date_filed']}")
        if result.get("citation"):
            meta.append(result["citation"])
        if result.get("judges"):
            meta.append(f"judges {result['judges']}")
        if meta:
            lines.append("  " + " · ".join(meta))
        stats = []
        if result.get("precedential_status"):
            stats.append(result["precedential_status"])
        if result.get("citation_count") is not None:
            stats.append(f"cited {result['citation_count']} times")
        if result.get("docket_number"):
            stats.append(f"No. {result['docket_number']}")
        if stats:
            lines.append("  " + " · ".join(stats))
        if result.get("syllabus"):
            lines.append(f"  syllabus: {result['syllabus'][:600]}")
        if result.get("text_excerpt"):
            label = result.get("text_source") or "text"
            extra = (
                f", truncated from {result['text_chars']} chars"
                if result.get("text_truncated")
                else ""
            )
            lines.append(
                f"  text excerpt ({label}, opinion {result.get('opinion_id')}"
                f"{extra}):"
            )
            lines.append(result["text_excerpt"])
        else:
            lines.append("  no opinion text excerpt available.")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if result.get("url"):
            lines.append(f"  page: {result['url']}")
        lines.append(f"  source: {result.get('attribution')}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "court courts",
        "List or prefix-search CourtListener courts (keyless)",
        arguments=(
            CliArgument(
                "query",
                "Optional court name prefix (e.g. Supreme)",
                optional=True,
            ),
            CliArgument(
                "--jurisdiction",
                "Jurisdiction code (F, FD, FB, S, SA, ST, ...)",
            ),
            CliArgument(
                "--limit", "Maximum courts (1-20, default 10)", kind=int
            ),
            CliArgument("--page", "Page number (default 1; 20 per page)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def court_courts_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = courts(
                ctx.services,
                query=args.get("query"),
                jurisdiction=args.get("jurisdiction"),
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_COURTS_LIMIT,
                page=int(args["page"]) if args.get("page") is not None else DEFAULT_PAGE,
            )
        except CourtDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("courts", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = "Court registry"
        if result.get("query"):
            header += f" prefix '{result['query']}'"
        if result.get("jurisdiction"):
            header += f" jurisdiction {result['jurisdiction']}"
        header += (
            f" — page {result['page']}: {result['count']} shown"
            + (
                f" of {result['total_results']} total"
                if result.get("total_results") is not None
                else ""
            )
        )
        lines = [header]
        for item in result["results"]:
            label = item.get("short_name") or item.get("full_name") or "(unnamed court)"
            tail = []
            if item.get("jurisdiction"):
                tail.append(
                    f"{item['jurisdiction']} ({item.get('jurisdiction_label') or '—'})"
                )
            if item.get("full_name") and item.get("short_name"):
                tail.append(item["full_name"])
            lines.append(
                f"  {item['id'] or '—'} — {label}"
                + (" · " + " · ".join(tail) if tail else "")
            )
            if item.get("homepage"):
                lines.append(f"     {item['homepage']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if not result["results"] and not result.get("notes"):
            lines.append("No courts matched.")
        return CliResult("\n".join(lines))
