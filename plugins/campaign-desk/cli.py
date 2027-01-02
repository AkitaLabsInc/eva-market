"""CLI for ``eva campaign status|candidates|committees|contributions``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_CANDIDATE_LIMIT,
    DEFAULT_COMMITTEE_LIMIT,
    DEFAULT_CONTRIBUTION_LIMIT,
    DEFAULT_CONTRIBUTION_CYCLE,
    MAX_CANDIDATE_LIMIT,
    MAX_COMMITTEE_LIMIT,
    MAX_CONTRIBUTION_LIMIT,
    MAX_CYCLE,
    MIN_CYCLE,
    CampaignError,
    CampaignStore,
)

ROOT_HELP = (
    "Usage: eva campaign status [--json]\n"
    "       eva campaign candidates [--query TEXT] [--state NY] [--office house|senate|president]\n"
    "                              [--cycle 2026] [--limit N] [--json]\n"
    "       eva campaign committees (--candidate-id ID | --committee-id ID) [--cycle 2026]\n"
    "                              [--limit N] [--no-totals] [--json]\n"
    "       eva campaign contributions --committee-id ID [--cycle 2026] [--limit N] [--json]\n"
    "\n"
    "  status         OpenFEC endpoint, key readiness, limits and caveats (no network)\n"
    "  candidates     Search US federal candidates (/v1/candidates/)\n"
    "  committees     Committees for a candidate, or committee detail with totals\n"
    "  contributions  Itemized Schedule A receipts for a committee\n"
    "\n"
    "FEC filings are self-reported and can be amended; results are capped slices, not\n"
    "rankings. This is civic data, not voting advice. DEMO_KEY fallback is shared and\n"
    "low-limited (HTTP 429 is reported as a rate-limit error).\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _money(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def register(plugin) -> None:
    @plugin.cli_command("campaign", "US campaign finance data via the OpenFEC API")
    def campaign_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "campaign status",
        "OpenFEC endpoint, key readiness, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def campaign_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CampaignStore(ctx.services).status()
        except CampaignError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"campaign status failed ({type(exc).__name__})")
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
            f"Campaign Desk: {result['source']} · {'verified' if result['verified'] else 'unverified'} "
            f"{result['verified_at']} · timeout {result['timeout_seconds']:.0f}s",
            f"  auth: {key_line} · setting {auth['setting']} · env {', '.join(auth['env_names'])}",
            f"  rate limit: {result['rate_limit']['demo_key']}",
            f"  limits: candidates {limits['candidate_limit']['default']}/{limits['candidate_limit']['max']} · "
            f"committees {limits['committee_limit']['default']}/{limits['committee_limit']['max']} · "
            f"contributions {limits['contribution_limit']['default']}/{limits['contribution_limit']['max']} · "
            f"cycle {limits['cycle']['min']}-{limits['cycle']['max']}",
            f"  endpoints: {result['endpoints']['candidates']} · {result['endpoints']['committee']} · "
            f"{result['endpoints']['schedule_a']}",
        ]
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "campaign candidates",
        "Search US federal candidates via OpenFEC",
        arguments=(
            CliArgument("--query", "Candidate name search text (e.g. Biden)"),
            CliArgument("--state", "2-letter state code (e.g. NY; US for president)"),
            CliArgument("--office", "Federal office: house, senate or president",
                        choices=("house", "senate", "president")),
            CliArgument("--cycle", f"Even election cycle ({MIN_CYCLE}-{MAX_CYCLE}, e.g. 2026)", kind=int),
            CliArgument("--limit", f"Maximum candidates (1-{MAX_CANDIDATE_LIMIT})", kind=int,
                        default=DEFAULT_CANDIDATE_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def campaign_candidates_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = CampaignStore(ctx.services).candidates(
                args.get("query"),
                state=args.get("state"),
                office=args.get("office"),
                cycle=args.get("cycle"),
                limit=int(args["limit"]) if args.get("limit") is not None else DEFAULT_CANDIDATE_LIMIT,
            )
        except CampaignError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"campaign candidates failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Campaign candidates: {result['count']} result(s) for "
            f"q={result['query'] or '—'} state={result['state'] or '—'} "
            f"office={result['office'] or '—'} cycle={result['cycle'] or '—'} — fetched {result['fetched_at']}"
        ]
        for item in result.get("candidates") or []:
            where = " ".join(p for p in (item.get("state"), item.get("district")) if p) or "—"
            lines.append(
                f"  [{item.get('office') or '?'}] {item.get('name') or '(unknown)'} "
                f"({item.get('party') or '—'}) {item.get('candidate_id')} · {where} · "
                f"cycles {item.get('cycles') or '—'}"
            )
            lines.append(f"      {item['url']}")
        if not result.get("candidates"):
            lines.append("  No matching candidates; try a broader name, fewer filters or another cycle.")
        lines.append("")
        lines.append(
            "FEC filings are self-reported and can be amended; results are a capped slice, "
            "not a ranked list. Civic data, not voting advice."
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "campaign committees",
        "Committees for a candidate, or committee detail with totals",
        arguments=(
            CliArgument("--candidate-id", "FEC candidate id (e.g. P80000722)"),
            CliArgument("--committee-id", "FEC committee id (e.g. C00703975)"),
            CliArgument("--cycle", "Even cycle for committee totals (e.g. 2024)", kind=int),
            CliArgument("--limit", f"Maximum committees by candidate (1-{MAX_COMMITTEE_LIMIT})",
                        kind=int, default=DEFAULT_COMMITTEE_LIMIT),
            CliArgument("--no-totals", "Skip the totals lookup for committee detail", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def campaign_committees_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        include_totals = not bool(args.get("no_totals"))
        try:
            result = CampaignStore(ctx.services).committee(
                candidate_id=args.get("candidate_id"),
                committee_id=args.get("committee_id"),
                cycle=args.get("cycle"),
                limit=int(args["limit"]) if args.get("limit") is not None else DEFAULT_COMMITTEE_LIMIT,
                include_totals=include_totals,
            )
        except CampaignError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"campaign committees failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines: list[str] = []
        if result["mode"] == "committee":
            detail = result["committee"]
            lines.append(
                f"FEC committee {detail['committee_id']}: {detail['name']} — "
                f"{detail.get('type') or '—'} / {detail.get('designation') or '—'} · "
                f"cycle {result.get('cycle') or '—'}"
            )
            lines.append(f"  candidate ids: {', '.join(detail.get('candidate_ids') or []) or '—'} · "
                         f"treasurer: {detail.get('treasurer_name') or '—'}")
            lines.append(f"  {detail['url']}")
            totals = result.get("totals")
            if totals:
                lines.append(
                    f"  totals (cycle {totals.get('cycle') or '—'}): receipts {_money(totals.get('receipts'))} · "
                    f"disbursements {_money(totals.get('disbursements'))} · "
                    f"cash on hand {_money(totals.get('cash_on_hand'))}"
                )
            elif result.get("totals_note"):
                lines.append(f"  totals: {result['totals_note']}")
        else:
            lines.append(
                f"FEC committees for candidate {result['candidate_id']}: {result['count']} result(s) — "
                f"fetched {result['fetched_at']}"
            )
            for item in result.get("committees") or []:
                lines.append(
                    f"  {item['committee_id']} — {item.get('name') or '(unknown)'} "
                    f"({item.get('type') or '—'} / {item.get('designation') or '—'}) · "
                    f"candidate ids {', '.join(item.get('candidate_ids') or []) or '—'}"
                )
                lines.append(f"      {item['url']}")
            if not result.get("committees"):
                lines.append("  No committees returned for this candidate id.")
        lines.append("")
        lines.append("Figures are as filed for the requested cycle and can be amended later. "
                     "Civic data, not voting advice.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "campaign contributions",
        "Itemized FEC Schedule A receipts for a committee",
        arguments=(
            CliArgument("--committee-id", "FEC committee id (e.g. C00703975)"),
            CliArgument("--cycle", f"Even two-year cycle (default {DEFAULT_CONTRIBUTION_CYCLE})", kind=int),
            CliArgument("--limit", f"Maximum contributions (1-{MAX_CONTRIBUTION_LIMIT})", kind=int,
                        default=DEFAULT_CONTRIBUTION_LIMIT),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def campaign_contributions_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        committee_id = args.get("committee_id")
        if not committee_id:
            return CliResult("✗ --committee-id is required.", 1)
        try:
            result = CampaignStore(ctx.services).contributions(
                str(committee_id),
                cycle=args.get("cycle"),
                limit=int(args["limit"]) if args.get("limit") is not None else DEFAULT_CONTRIBUTION_LIMIT,
            )
        except CampaignError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(f"campaign contributions failed ({type(exc).__name__})")
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"FEC Schedule A receipts for {result['committee_id']} · cycle {result['cycle']} — "
            f"{result['count']} receipt(s) — fetched {result['fetched_at']}"
        ]
        for item in result.get("contributions") or []:
            who = item.get("contributor_name") or "(name not reported)"
            details = []
            if item.get("employer"):
                details.append(item["employer"])
            if item.get("occupation"):
                details.append(item["occupation"])
            where = ", ".join(p for p in (item.get("city"), item.get("state")) if p)
            if where:
                details.append(where)
            suffix = f" — {' · '.join(details)}" if details else ""
            lines.append(
                f"  {item.get('date') or '—'}  {_money(item.get('amount'))}  {who}{suffix} "
                f"[{item.get('receipt_type') or '—'}]"
            )
        if not result.get("contributions"):
            lines.append("  No itemized Schedule A receipts returned for this committee and cycle.")
        lines.append("")
        lines.append(
            "Itemized receipts only; unitemized contributions appear in committee totals. "
            "Self-reported filings, amendable; a capped slice in default order, not a total. "
            "Civic data, not voting advice."
        )
        return CliResult("\n".join(lines))
