"""CLI for ``eva permits status|search|detail|recent``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    CITIES,
    MAX_LIMIT,
    MAX_QUERY_CHARS,
    MAX_SINCE_DAYS,
    NYC_BOROUGHS,
    PermitsError,
    PermitsStore,
)

ROOT_HELP = (
    "Usage: eva permits status [--json]\n"
    "       eva permits search CITY [QUERY] [--borough NAME] [--since-days N] [--limit N] [--json]\n"
    "       eva permits detail CITY ID [--json]\n"
    "       eva permits recent CITY [--limit N] [--json]\n"
    "\n"
    "  status    Datasets, verified columns, coverage, lag notes and caveats (no network)\n"
    "  search    Search NYC DOB job filings or Chicago building permits (look-back window)\n"
    "  detail    One NYC job filing or Chicago permit (fuller normalized fields)\n"
    "  recent    Latest NYC job filings or Chicago building permits\n"
    "\n"
    "  cities: nyc, chicago · boroughs (NYC): BRONX, BROOKLYN, MANHATTAN, QUEENS,\n"
    "  STATEN ISLAND\n"
    "Keyless. Public records, not zoning or legal advice; statuses and dates may lag.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    sources = result["sources"]
    nyc = sources["nyc"]
    chi = sources["chicago"]
    limits = result["limits"]
    return (
        f"Permits Desk (NYC + Chicago, Socrata, keyless) · timeout {result['timeout_seconds']}s "
        f"· search limit ≤{limits['search_limit_max']} (default {limits['default_search_limit']}) "
        f"· since_days 1-{limits['since_days_max']} (default {limits['default_since_days']})\n"
        f"  NYC:     {nyc['dataset_id']} — {nyc['endpoint']}\n"
        f"           {nyc['name']} · latest observed {nyc['latest_filing_date_observed']}\n"
        f"  Chicago: {chi['dataset_id']} — {chi['endpoint']}\n"
        f"           {chi['name']} · latest observed {chi['latest_issue_date_observed']}\n"
        f"  caveats: public records, not zoning/legal advice; statuses may lag; NYC excludes "
        f"DOB NOW and pre__filing_date is text"
    )


def _format_row(row: Mapping[str, Any], index: int) -> str:
    title = row.get("address") or "(no address)"
    bits = [
        f"{index}. {title}",
        _dash(row.get("city")),
        f"id {_dash(row.get('id'))}",
        f"type {_dash(row.get('type'))}",
        f"status {_dash(row.get('status'))}",
    ]
    if row.get("filed_date"):
        bits.append(f"filed {row['filed_date']}")
    if row.get("issue_date"):
        bits.append(f"issued {row['issue_date']}")
    if row.get("cost") is not None:
        bits.append(f"cost ${row['cost']}")
    lines = ["  " + " · ".join(str(part) for part in bits)]
    details = []
    if row.get("applicant"):
        details.append(f"applicant: {row['applicant']}")
    if row.get("contractor"):
        details.append(f"contractor: {row['contractor']}")
    if row.get("description_short"):
        details.append(f"desc: {row['description_short']}")
    if row.get("lat") is not None and row.get("lon") is not None:
        details.append(f"at {row['lat']},{row['lon']}")
    if details:
        lines.append("      " + " · ".join(details))
    if row.get("url"):
        lines.append(f"      url: {row['url']}")
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    scope = f"since {result.get('since_date')} ({result.get('since_days')} days)"
    header = (
        f"Permits {result.get('city')}: {result.get('matched')} match(es), showing "
        f"{result.get('returned')} (limit {result.get('limit')}, {scope})"
    )
    if result.get("query"):
        header += f" · query {result['query']!r}"
    if result.get("borough"):
        header += f" · borough {result['borough']}"
    lines = [header]
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")
    if not result["results"]:
        lines.append("  No permits found.")
    for index, row in enumerate(result["results"], start=1):
        lines.append(_format_row(row, index))
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    lines = [f"Permit {result.get('id')} — {result.get('address') or '(no address)'}"]
    bits = [
        f"city: {_dash(result.get('city'))}",
        f"type: {_dash(result.get('type'))}",
        f"status: {_dash(result.get('status'))}",
    ]
    if result.get("city") == "nyc":
        bits.append(f"doc: {_dash(result.get('doc'))}")
        bits.append(f"job_s1_no: {_dash(result.get('job_s1_no'))}")
        if result.get("borough"):
            bits.append(f"borough: {result['borough']}")
    elif result.get("permit_number"):
        bits.append(f"permit_number: {result['permit_number']}")
    lines.append("  " + " · ".join(bits))
    dates = []
    for key in ("filed_date", "issue_date", "latest_action_date", "signoff_date"):
        if result.get(key):
            dates.append(f"{key}: {result[key]}")
    if dates:
        lines.append("  " + " · ".join(dates))
    if result.get("cost") is not None:
        lines.append(f"  cost: ${result['cost']}")
    if result.get("applicant"):
        lines.append(f"  applicant: {result['applicant']}")
    if result.get("owner"):
        lines.append(f"  owner: {result['owner']}")
    if result.get("contractor"):
        lines.append(f"  contractor: {result['contractor']}")
    if result.get("description"):
        lines.append(f"  description: {result['description']}")
    if result.get("lat") is not None and result.get("lon") is not None:
        lines.append(f"  coordinates: {result['lat']}, {result['lon']}")
    if result.get("records_matched") is not None:
        lines.append(
            f"  records matched: {result['records_matched']} · duplicate rows collapsed: "
            f"{result.get('duplicate_rows', 0)}"
        )
    if result.get("url"):
        lines.append(f"  url: {result['url']}")
    return "\n".join(lines)


def _format_recent(result: Mapping[str, Any]) -> str:
    lines = [
        f"Latest permits {result.get('city')}: showing {result.get('returned')} "
        f"(limit {result.get('limit')})"
    ]
    for note in result.get("notes") or []:
        lines.append(f"  note: {note}")
    if not result["results"]:
        lines.append("  No permits found.")
    for index, row in enumerate(result["results"], start=1):
        lines.append(_format_row(row, index))
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("permits", "Permits Desk — NYC and Chicago building permits (Socrata)")
    def permits_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "permits status",
        "Permit datasets, verified columns, coverage and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def permits_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PermitsStore(ctx.services).status()
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "permits search",
        "Search NYC job filings or Chicago building permits",
        arguments=(
            CliArgument("city", f"City: {', '.join(CITIES)}", choices=CITIES),
            CliArgument(
                "query",
                f"Optional address/street or applicant/description text (max {MAX_QUERY_CHARS})",
                optional=True,
            ),
            CliArgument("--borough", "NYC borough: " + ", ".join(NYC_BOROUGHS)),
            CliArgument("--since-days", f"Look-back days (1-{MAX_SINCE_DAYS})", kind=int),
            CliArgument("--limit", f"Maximum results (1-{MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def permits_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PermitsStore(ctx.services).search(
                args.get("city"),
                args.get("query"),
                borough=args.get("borough"),
                since_days=args.get("since_days"),
                limit=args.get("limit"),
            )
        except (PermitsError, Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "permits detail",
        "One NYC job filing or Chicago permit",
        arguments=(
            CliArgument("city", f"City: {', '.join(CITIES)}", choices=CITIES),
            CliArgument("id", "NYC job number/job_s1_no or Chicago record id/permit number"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def permits_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PermitsStore(ctx.services).detail(args.get("city"), args.get("id"))
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))

    @plugin.cli_command(
        "permits recent",
        "Latest NYC job filings or Chicago building permits",
        arguments=(
            CliArgument("city", f"City: {', '.join(CITIES)}", choices=CITIES),
            CliArgument("--limit", f"Maximum results (1-{MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def permits_recent_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = PermitsStore(ctx.services).recent(args.get("city"), args.get("limit"))
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_recent(result))


__all__ = ["ROOT_HELP", "register"]
