"""CLI for ``eva spending status|search|by-agency|detail``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_AGENCY_LIMIT,
    DEFAULT_LIMIT,
    VERIFIED_ON,
    SpendingError,
    by_agency,
    detail,
    search,
    status,
)

ROOT_HELP = (
    "Usage: eva spending status [--json]\n"
    "       eva spending search [--query TEXT] [--recipient TEXT]\n"
    "                           [--agency NAME]\n"
    "                           [--award-type contracts|grants|both]\n"
    "                           [--state XX] [--start-date YYYY-MM-DD]\n"
    "                           [--end-date YYYY-MM-DD] [--limit N] [--json]\n"
    "       eva spending by-agency [--award-type contracts|grants|both]\n"
    "                               [--start-date YYYY-MM-DD]\n"
    "                               [--end-date YYYY-MM-DD] [--limit N] [--json]\n"
    "       eva spending detail <award_id> [--json]\n"
    "\n"
    "US federal spending transparency via the keyless USAspending API v2.\n"
    "Amounts are federal obligations for prime awards, not outlays; data lags\n"
    "real-world activity and excludes subawards. Dates default to the last\n"
    "90 days; the earliest search start date is 2007-10-01.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(
        f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1
    )


def _money(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"${value:,.2f}"
    return "—"


def _place_text(place: Any) -> str:
    if not isinstance(place, Mapping):
        return "—"
    parts = [
        str(place.get("city") or "").strip(),
        str(place.get("state_code") or place.get("state") or "").strip(),
        str(place.get("country") or "").strip(),
    ]
    text = ", ".join(part for part in parts if part)
    return text or "—"


def register(plugin) -> None:
    @plugin.cli_command(
        "spending",
        "US federal spending transparency via USAspending (keyless)",
    )
    def spending_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "spending status",
        "Show spending desk endpoints, limits, caveats and verification notes",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def spending_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except SpendingError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"Spending desk: keyless · source USAspending API v2 · timeout "
            f"{result['timeout_seconds']}s · limits "
            f"{result['limits']['default_limit']}/{result['limits']['max_limit']} "
            f"· verified {VERIFIED_ON} · amounts are obligations (not outlays) "
            "for prime awards"
        )

    @plugin.cli_command(
        "spending search",
        "Search US federal awards (contracts, grants or both)",
        arguments=(
            CliArgument("--query", "Optional keywords (e.g. 'lockheed missile')"),
            CliArgument("--recipient", "Optional recipient name text"),
            CliArgument(
                "--agency",
                "Optional toptier awarding agency name (e.g. 'Department of Defense')",
            ),
            CliArgument(
                "--award-type", "contracts|grants|both (default contracts)"
            ),
            CliArgument("--state", "Optional 2-letter place-of-performance state"),
            CliArgument("--start-date", "Start date YYYY-MM-DD (earliest 2007-10-01)"),
            CliArgument("--end-date", "End date YYYY-MM-DD (default today UTC)"),
            CliArgument(
                "--limit", "Maximum awards (1-25, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def spending_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = search(
                ctx.services,
                query=args.get("query"),
                recipient=args.get("recipient"),
                agency=args.get("agency"),
                award_type=args.get("award_type") or "contracts",
                state=args.get("state"),
                start_date=args.get("start_date"),
                end_date=args.get("end_date"),
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_LIMIT,
            )
        except SpendingError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("search", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = (
            f"Spending search [{result['award_type']}] "
            f"{result['start_date']}..{result['end_date']}: "
            f"{result['count']} award(s)"
        )
        lines = [header]
        for item in result["results"]:
            sub = f" / {item['sub_agency']}" if item.get("sub_agency") else ""
            line = (
                f"  {item['award_id'] or item['detail_id'] or '(no id)'} — "
                f"{item['recipient'] or 'unknown recipient'} · "
                f"{_money(item['amount'])} · "
                f"{item['agency'] or '—'}{sub} · "
                f"{item['start_date'] or '—'}..{item['end_date'] or '—'}"
            )
            lines.append(line)
            if item.get("description_short"):
                lines.append(f"     {item['description_short']}")
            if item.get("url"):
                lines.append(f"     {item['url']}")
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if not result["results"]:
            lines.append("No awards matched.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "spending by-agency",
        "Federal obligations by awarding agency for a date range",
        arguments=(
            CliArgument(
                "--award-type", "contracts|grants|both (default contracts)"
            ),
            CliArgument("--start-date", "Start date YYYY-MM-DD (earliest 2007-10-01)"),
            CliArgument("--end-date", "End date YYYY-MM-DD (default today UTC)"),
            CliArgument(
                "--limit", "Maximum agencies (1-15, default 10)", kind=int
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def spending_by_agency_cmd(
        ctx: CliContext, args: Mapping[str, Any]
    ) -> CliResult:
        try:
            result = by_agency(
                ctx.services,
                award_type=args.get("award_type") or "contracts",
                start_date=args.get("start_date"),
                end_date=args.get("end_date"),
                limit=int(args["limit"])
                if args.get("limit") is not None
                else DEFAULT_AGENCY_LIMIT,
            )
        except SpendingError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("by-agency", exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = (
            f"Spending by agency [{result['award_type']}] "
            f"{result['start_date']}..{result['end_date']}: "
            f"{result['count']} agency(ies) — obligations, not outlays"
        )
        lines = [header]
        for row in result["results"]:
            lines.append(
                f"  {row['agency'] or '—'} ({row['code'] or '—'}) — "
                f"{_money(row['amount'])}"
            )
        for note in result.get("notes") or []:
            lines.append(f"Note: {note}")
        if not result["results"]:
            lines.append("No agency spending matched.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "spending detail",
        "Show one award's normalized details",
        arguments=(
            CliArgument(
                "award_id",
                "Award ID or generated detail_id from spending search",
            ),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def spending_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = detail(ctx.services, args.get("award_id") or "")
        except SpendingError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Award {result['award_id'] or result['detail_id']} "
            f"({result['category'] or 'award'}) — "
            f"{result['recipient'] or 'unknown recipient'}",
            f"  amount: {_money(result['amount'])} (total obligations, not outlays)",
            f"  agency: {result['agency'] or '—'}"
            + (f" / {result['sub_agency']}" if result.get("sub_agency") else ""),
            f"  dates: {result['dates']['start_date'] or '—'}.."
            f"{result['dates']['end_date'] or '—'}",
            f"  place: {_place_text(result.get('place'))}",
        ]
        if result.get("naics"):
            naics = result["naics"]
            lines.append(
                f"  naics: {naics.get('code') or '—'} — "
                f"{naics.get('description') or '—'}"
            )
        if result.get("psc"):
            psc = result["psc"]
            lines.append(
                f"  psc: {psc.get('code') or '—'} — "
                f"{psc.get('description') or '—'}"
            )
        if result.get("cfda"):
            cfda = result["cfda"]
            lines.append(
                f"  cfda: {cfda.get('number') or '—'} — "
                f"{cfda.get('title') or '—'}"
            )
        if result.get("detail_id"):
            lines.append(f"  detail id: {result['detail_id']}")
        if result.get("url"):
            lines.append(f"  url: {result['url']}")
        if result.get("description"):
            lines.append(f"  description: {result['description']}")
        lines.append(f"  source: {result.get('attribution') or 'USAspending.gov'}")
        return CliResult("\n".join(lines))
