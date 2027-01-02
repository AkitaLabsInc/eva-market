"""CLI for ``eva lobby status|search|detail|registrants``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_LIMIT,
    DEFAULT_PAGE,
    KEY_ENV,
    KEY_SETTING,
    MATCH_VALUES,
    MIN_YEAR,
    VERIFIED_ON,
    LobbyDeskError,
    detail,
    registrants,
    search,
    status,
)

ROOT_HELP = (
    "Usage: eva lobby status [--json]\n"
    "       eva lobby search [query] [--match any|client|registrant|lobbyist]\n"
    "                         [--year YYYY] [--filing-type CODE]\n"
    "                         [--limit N] [--page N] [--json]\n"
    "       eva lobby detail <filing_uuid> [--json]\n"
    "       eva lobby registrants [query] [--limit N] [--page N] [--json]\n"
    "\n"
    "U.S. federal lobbying disclosures via the Senate Office of Public Records\n"
    "Lobbying Disclosure Act (LDA) REST API v1 at https://lda.gov/api/v1/.\n"
    "Keyless access works (15 requests/minute); an optional free API key\n"
    f"({KEY_SETTING} setting or {KEY_ENV}) raises the limit to 120/minute.\n"
    "Filings are self-reported and often amended; null income/expenses means\n"
    "not reported, never zero. U.S. federal LDA only (not state/local, FARA or\n"
    "campaign finance). Not legal advice — verify the official filing document.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: BaseException) -> CliResult:
    return CliResult(
        f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1
    )


def _money(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if float(value).is_integer():
            return f"${value:,.0f}"
        return f"${value:,.2f}"
    return "—"


def _auth_line(result: Mapping[str, Any]) -> str:
    if result.get("auth_configured"):
        return f"API key configured ({result.get('auth_source')})"
    return (
        f"keyless (optional {KEY_SETTING} / {KEY_ENV} not set; "
        "15 requests/minute)"
    )


def register(plugin) -> None:
    @plugin.cli_command(
        "lobby",
        "U.S. federal lobbying disclosures via the Senate LDA API (lda.gov)",
    )
    def lobby_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "lobby status",
        "Show lobby desk source, auth status, limits and money-in-politics caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def lobby_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except LobbyDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Lobby desk: {_auth_line(result)} · source Senate LDA API v1 "
            f"(lda.gov) · timeout {result['timeout_seconds']}s · filings limit "
            f"{result['limits']['default_search_limit']}/"
            f"{result['limits']['max_search_limit']} · years "
            f"{result['limits']['min_year']}-{result['limits']['max_year_current']} · "
            f"verified {VERIFIED_ON} · self-reported, verify official filing; "
            "not legal advice"
        )

    @plugin.cli_command(
        "lobby search",
        "Search U.S. federal lobbying disclosure filings (Senate LDA)",
        arguments=(
            CliArgument(
                "query",
                "Optional name text (client, registrant or lobbyist per --match)",
                optional=True,
            ),
            CliArgument(
                "--match",
                "Name field to match: any (default), client, registrant, lobbyist",
                choices=MATCH_VALUES,
            ),
            CliArgument("--year", "Filing year (2019 through current year)", kind=int),
            CliArgument("--filing-type", "LDA filing type code (RR, RA, Q1..Q4, MM, YY)"),
            CliArgument("--limit", "Maximum filings (1-25, default 10)", kind=int),
            CliArgument("--page", "Page number (default 1; needs a filter above 1)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def lobby_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                query=args.get("query"),
                match=args.get("match") or "any",
                year=args.get("year"),
                filing_type=args.get("filing_type"),
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_LIMIT,
                page=int(args["page"]) if args.get("page") is not None else DEFAULT_PAGE,
            )
        except LobbyDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        if result["query"] is None:
            header = "Lobby search (all filings)"
        else:
            header = f"Lobby search '{result['query']}' [match={result['match']}]"
        if result.get("year") is not None:
            header += f" year={result['year']}"
        if result.get("filing_type"):
            header += f" type={result['filing_type']}"
        header += f": {result['count']} shown"
        if result.get("total_results") is not None:
            header += f" of {result['total_results']} total"
        elif result.get("api_counts"):
            counts = result["api_counts"]
            header += (
                " (total n/a; API counts: client="
                f"{counts.get('client')}, registrant={counts.get('registrant')}, "
                f"lobbyist={counts.get('lobbyist')})"
            )
        header += f" (limit {result['limit']}, page {result['page']})"
        lines = [header]
        for item in result["results"]:
            bits = [item["client_name"] or "(unknown client)"]
            if item.get("registrant_name"):
                bits.append(f"← {item['registrant_name']}")
            if item.get("filing_year") is not None:
                period = item.get("filing_period") or ""
                bits.append(f"{item['filing_year']} {period}".strip())
            if item.get("filing_type"):
                label = item.get("filing_type_label")
                bits.append(
                    f"{item['filing_type']}" + (f" ({label})" if label else "")
                )
            amounts = []
            if item.get("income") is not None:
                amounts.append(f"income {_money(item['income'])}")
            if item.get("expenses") is not None:
                amounts.append(f"expenses {_money(item['expenses'])}")
            if amounts:
                bits.append(" · ".join(amounts))
            lines.append(f"  {item['id'] or '—'} — " + " · ".join(bits))
            if item.get("url"):
                lines.append(f"     {item['url']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if not result["results"] and not result.get("notes"):
            lines.append("No filings matched.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "lobby detail",
        "Show one lobbying disclosure filing (client, registrant, lobbyists, issues, amounts)",
        arguments=(
            CliArgument("id", "Filing UUID from lobby_search"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def lobby_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = detail(ctx.services, id=args.get("id") or "")
        except LobbyDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['client'] or '(unknown client)'} ← "
            f"{result['registrant'] or '(unknown registrant)'} "
            f"(filing {result['id']})"
        ]
        meta = []
        if result.get("year") is not None:
            period = result.get("period") or ""
            meta.append(f"{result['year']} {period}".strip())
        if result.get("type"):
            meta.append(
                f"{result['type']}"
                + (f" ({result['type_label']})" if result.get("type_label") else "")
            )
        if meta:
            lines.append("  " + " · ".join(meta))
        amounts = f"  income {_money(result.get('income'))} · expenses {_money(result.get('expenses'))}"
        if result.get("expenses_method") or result.get("expenses_method_label"):
            amounts += (
                f" · method {result.get('expenses_method_label') or result.get('expenses_method')}"
            )
        lines.append(amounts)
        if result.get("lobbyists"):
            lines.append(
                f"  lobbyists ({result['lobbyist_count']}): "
                + "; ".join(result["lobbyists"])
            )
        else:
            lines.append("  lobbyists: none listed")
        if result.get("issues"):
            lines.append(f"  issues ({result['issue_count']}):")
            for issue in result["issues"]:
                label = " ".join(
                    part
                    for part in (issue.get("code"), issue.get("name"))
                    if part
                )
                line = f"    - {label or '(issue)'}"
                if issue.get("description"):
                    line += f": {issue['description']}"
                lines.append(line)
        extras = []
        if result.get("posted_by"):
            extras.append(f"posted by {result['posted_by']}")
        if result.get("dt_posted"):
            extras.append(result["dt_posted"])
        if extras:
            lines.append("  " + " · ".join(extras))
        counts = []
        for key, label in (
            ("foreign_entities", "foreign entities"),
            ("affiliated_organizations", "affiliated organizations"),
            ("conviction_disclosures", "conviction disclosures"),
        ):
            if result.get(key):
                counts.append(f"{len(result[key])} {label}")
        if counts:
            lines.append("  " + " · ".join(counts))
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if result.get("url"):
            lines.append(f"  document: {result['url']}")
        lines.append(f"  source: {result.get('attribution')}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "lobby registrants",
        "Look up LDA registrants (lobbying firms)",
        arguments=(
            CliArgument("query", "Optional registrant name filter", optional=True),
            CliArgument("--limit", "Maximum registrants (1-25, default 10)", kind=int),
            CliArgument("--page", "Page number (default 1)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def lobby_registrants_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = registrants(
                ctx.services,
                query=args.get("query"),
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_LIMIT,
                page=int(args["page"]) if args.get("page") is not None else DEFAULT_PAGE,
            )
        except LobbyDeskError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("registrants", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = "LDA registrants"
        if result.get("query"):
            header += f" '{result['query']}'"
        header += (
            f": {result['count']} shown of {result['total_results']} total "
            f"(limit {result['limit']}, page {result['page']})"
        )
        lines = [header]
        for item in result["results"]:
            bits = [item["name"] or "(unnamed registrant)"]
            place = ", ".join(
                part for part in (item.get("city"), item.get("state")) if part
            )
            if place:
                bits.append(place)
            if item.get("country") and item["country"] != "US":
                bits.append(item["country"])
            if item.get("house_registrant_id") is not None:
                bits.append(f"House ID {item['house_registrant_id']}")
            lines.append(f"  {item['id'] or '—'} — " + " · ".join(bits))
            if item.get("url"):
                lines.append(f"     {item['url']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if not result["results"] and not result.get("notes"):
            lines.append("No registrants matched.")
        return CliResult("\n".join(lines))
