"""CLI for ``eva college status|search|detail``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_LIMIT,
    DEFAULT_PAGE,
    MAX_LIMIT,
    MAX_PAGE,
    MAX_SCHOOL_ID,
    MIN_SCHOOL_ID,
    OWNERSHIP_CODES,
    CollegeError,
    CollegeStore,
)

ROOT_HELP = (
    "Usage: eva college status [--json]\n"
    "       eva college search [--query TEXT] [--state MA]\n"
    "                           [--ownership public|private_nonprofit|private_forprofit]\n"
    "                           [--limit N] [--page N] [--json]\n"
    "       eva college detail --id ID [--json]\n"
    "\n"
    "  status   College Scorecard endpoint, key readiness, limits and caveats (no network)\n"
    "  search   Search US colleges by name, state or ownership via the Scorecard API\n"
    "  detail   One college's cost, admissions, earnings and debt data by Scorecard id\n"
    "\n"
    "Scorecard outcomes describe historical cohorts and are not rankings; missing values\n"
    "are null, not zero. Verify decisions with the school and College Navigator. The\n"
    "DEMO_KEY fallback is shared and low-limited (HTTP 429 is a rate-limit error).\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _pct(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return str(value)


def _num(value: Any, *, money: bool = False) -> str:
    if value is None:
        return "—"
    try:
        return f"${float(value):,.0f}" if money else f"{float(value):,.0f}"
    except (TypeError, ValueError):
        return str(value)


def register(plugin) -> None:
    @plugin.cli_command("college", "US college data via the College Scorecard API")
    def college_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "college status",
        "College Scorecard endpoint, key readiness, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def college_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CollegeStore(ctx.services).status()
        except CollegeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"college status failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        auth = result["auth"]
        if auth["configured"]:
            key_line = f"key configured ({auth['source']})"
        elif auth["demo_key_in_use"]:
            key_line = "no personal key — DEMO_KEY fallback in use (shared, low limits)"
        else:
            key_line = "no key configured (missing_api_key)"
        limits = result["limits"]
        lines = [
            f"College Desk: {result['source']} · {'verified' if result['verified'] else 'unverified'} "
            f"{result['verified_at']} · timeout {result['timeout_seconds']:.0f}s",
            f"  auth: {key_line} · setting {auth['setting']} · env {', '.join(auth['env_names'])}",
            f"  endpoint: {result['endpoint']}",
            f"  detail: {result['detail_filter']} (path-style /schools/{{id}} returned {result['path_style_endpoint']['available'] and 'available' or '404'})",
            f"  rate limit: {result['rate_limits']['personal_key']} · DEMO_KEY: {result['rate_limits']['demo_key']}",
            f"  limits: search {limits['search_limit']['default']}/{limits['search_limit']['max']} · "
            f"page {limits['page']['default']}-{limits['page']['max']} (zero-indexed) · "
            f"ownership {', '.join(limits['ownership'])}",
        ]
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "college search",
        "Search US colleges via the College Scorecard API",
        arguments=(
            CliArgument("--query", "School name search text (e.g. Harvard)"),
            CliArgument("--state", "2-letter state code (e.g. MA)"),
            CliArgument("--ownership", "Ownership type", choices=tuple(OWNERSHIP_CODES)),
            CliArgument("--limit", f"Maximum schools (1-{MAX_LIMIT})", kind=int, default=DEFAULT_LIMIT),
            CliArgument("--page", f"Zero-indexed page (0-{MAX_PAGE})", kind=int, default=DEFAULT_PAGE),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def college_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CollegeStore(ctx.services).search(
                args.get("query"),
                state=args.get("state"),
                ownership=args.get("ownership"),
                limit=int(args["limit"]) if args.get("limit") is not None else DEFAULT_LIMIT,
                page=int(args["page"]) if args.get("page") is not None else DEFAULT_PAGE,
            )
        except CollegeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"college search failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"College search: {result['count']} result(s) (total {result.get('total') if result.get('total') is not None else '—'}) "
            f"for name={result['query'] or '—'} state={result['state'] or '—'} "
            f"ownership={result['ownership'] or '—'} page={result.get('page')} — fetched {result['fetched_at']}"
        ]
        for school in result.get("schools") or []:
            lines.append(
                f"  [{school['id']}] {school.get('name') or '(unknown)'} — "
                f"{school.get('city') or '—'}, {school.get('state') or '—'} · "
                f"{school.get('ownership') or '—'} · size {_num(school.get('size'))} · "
                f"admit {_pct(school.get('admission_rate'))} · "
                f"tuition in/out {_num(school.get('tuition_in_state'), money=True)}/"
                f"{_num(school.get('tuition_out_state'), money=True)} · "
                f"earnings {_num(school.get('median_earnings'), money=True)} · "
                f"completion {_pct(school.get('completion_rate'))}"
            )
            if school.get("url"):
                lines.append(f"      {school['url']}")
        if not result.get("schools"):
            lines.append("  No schools matched; try a shorter name or drop filters.")
        lines.append("")
        lines.append(
            "Historical cohort outcomes, institution-reported and not a ranking; missing "
            "values are null, not zero. Verify with the school and College Navigator."
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "college detail",
        "One US college's cost, admissions, earnings and debt data",
        arguments=(
            CliArgument("--id", f"College Scorecard school id ({MIN_SCHOOL_ID}-{MAX_SCHOOL_ID})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def college_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        school_id = args.get("id")
        if school_id is None:
            return CliResult("✗ --id is required.", 1)
        try:
            result = CollegeStore(ctx.services).detail(int(school_id))
        except CollegeError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"college detail failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        school = result["school"]
        lines = [
            f"{school.get('name') or '(unknown)'} [{school['id']}] — "
            f"{school.get('city') or '—'}, {school.get('state') or '—'} {school.get('zip') or ''}".rstrip(),
            f"  ownership: {school.get('ownership') or '—'} · size: {_num(school.get('size'))} · "
            f"admission rate: {_pct(school.get('admission_rate'))} · SAT avg: {_num(school.get('sat_average'))}",
            f"  tuition in-state: {_num(school.get('tuition_in_state'), money=True)} · "
            f"out-of-state: {_num(school.get('tuition_out_state'), money=True)} · "
            f"attendance cost: {_num(school.get('attendance_cost'), money=True)}",
            f"  median earnings (10 yrs after entry): {_num(school.get('median_earnings'), money=True)} · "
            f"completion rate: {_pct(school.get('completion_rate'))} · "
            f"retention rate: {_pct(school.get('retention_rate'))}",
            f"  median federal debt (completers): {_num(school.get('median_debt_completers'), money=True)} · "
            f"Pell grant rate: {_pct(school.get('pell_grant_rate'))}",
        ]
        if school.get("url"):
            lines.append(f"  {school['url']}")
        lines.append("")
        lines.append(
            "Historical cohort outcomes, institution-reported and not a ranking; missing "
            "values are null, not zero. Verify with the school and College Navigator."
        )
        return CliResult("\n".join(lines))
