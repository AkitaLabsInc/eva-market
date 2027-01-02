"""CLI for ``eva trial status|search|detail``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    ALLOWED_STATUSES,
    DEFAULT_STATUS,
    MAX_LIMIT,
    STATUS_ALL,
    TrialError,
    TrialStore,
)

ROOT_HELP = (
    "Usage: eva trial status [--json]\n"
    "       eva trial search [CONDITION] [--term TEXT] [--location TEXT] "
    "[--status STATUS] [--limit N] [--json]\n"
    "       eva trial detail NCT_ID [--json]\n"
    "\n"
    "  status    ClinicalTrials.gov endpoints, limits, timeout and disclaimer (no network)\n"
    "  search    Search ClinicalTrials.gov studies (condition and/or term, max 25)\n"
    "  detail    Full registry record for one study (NCT + 8 digits)\n"
    "\n"
    "Keyless. ClinicalTrials.gov is a registry of self-reported study information:\n"
    "status can lag and eligibility must be confirmed with the study team.\n"
    "Not medical advice — consult a qualified clinician.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _format_status(result: Mapping[str, Any]) -> str:
    limits = result["limits"]
    statuses = ", ".join(limits["status_filter"])
    return (
        f"Trial Scout (ClinicalTrials.gov API v2, keyless) · timeout "
        f"{result['timeout_seconds']}s · search limit ≤{limits['search_limit_max']} "
        f"(default {limits['default_search_limit']})\n"
        f"  search: {result['sources']['search']['endpoint']} "
        f"(query.cond, query.locn, query.term, filter.overallStatus, pageSize, fields)\n"
        f"  detail: {result['sources']['detail']['endpoint']}\n"
        f"  statuses: {statuses} (default {limits['default_status']})\n"
        f"  disclaimer: {result['disclaimer']}"
    )


def _format_search_row(row: Mapping[str, Any]) -> str:
    title = row.get("title") or f"Study {row.get('nct_id') or '(no id)'}"
    meta = [str(row.get("nct_id") or "—"), str(row.get("status") or "—")]
    if row.get("phase"):
        meta.append(str(row["phase"]))
    lines = [f"  {' · '.join(meta)} — {title}"]
    extra: list[str] = []
    if row.get("sponsor"):
        extra.append(str(row["sponsor"]))
    if row.get("enrollment") is not None:
        extra.append(f"n={row['enrollment']}")
    if row.get("start_date"):
        extra.append(f"start {row['start_date']}")
    if row.get("conditions"):
        extra.append("conditions: " + ", ".join(row["conditions"][:3]))
    locations = row.get("locations_top") or []
    if locations:
        first = locations[0]
        place = ", ".join(
            str(part) for part in (first.get("city"), first.get("state"), first.get("country")) if part
        )
        if place:
            total = row.get("locations_count") or len(locations)
            extra.append(f"{place} (+{max(0, total - 1)} more site(s))")
    if extra:
        lines.append("      " + " · ".join(extra))
    return "\n".join(lines)


def _format_search(result: Mapping[str, Any]) -> str:
    filters: list[str] = []
    if result.get("condition"):
        filters.append(f"condition={result['condition']!r}")
    if result.get("term"):
        filters.append(f"term={result['term']!r}")
    if result.get("location"):
        filters.append(f"location={result['location']!r}")
    filters.append(f"status={result['status']}")
    filter_text = " · ".join(filters)
    if not result["results"]:
        return (
            f"No trials found for {filter_text}.\n"
            f"  Count: {result['count']} · returned 0 · limit {result['limit']}\n"
            f"  {result['disclaimer']}"
        )
    lines = [
        f"Trials for {filter_text}: {result['count']} match(es), "
        f"showing {result['returned']} (limit {result['limit']})"
    ]
    lines.extend(_format_search_row(row) for row in result["results"])
    lines.append(f"  Source: {result['attribution']} · {result['disclaimer']}")
    return "\n".join(lines)


def _format_detail(result: Mapping[str, Any]) -> str:
    lines = [f"{result.get('title') or '(untitled study)'} — {result.get('status') or '—'}"]
    if result.get("official_title") and result.get("official_title") != result.get("title"):
        lines.append(f"  official title: {result['official_title']}")
    meta = [f"NCT {result.get('nct_id') or '—'}"]
    if result.get("phase"):
        meta.append(str(result["phase"]))
    if result.get("study_type"):
        meta.append(str(result["study_type"]))
    if result.get("sponsor"):
        meta.append(str(result["sponsor"]))
    lines.append("  " + " · ".join(meta))

    if result.get("conditions"):
        lines.append("  conditions: " + ", ".join(result["conditions"]))
    interventions = result.get("interventions") or []
    if interventions:
        names = [
            f"{item.get('name')}" + (f" ({item['type']})" if item.get("type") else "")
            for item in interventions
        ]
        lines.append("  interventions: " + ", ".join(names))
    dates: list[str] = []
    if result.get("start_date"):
        dates.append(f"start {result['start_date']}")
    if result.get("primary_completion_date"):
        dates.append(f"primary completion {result['primary_completion_date']}")
    if result.get("completion_date"):
        dates.append(f"completion {result['completion_date']}")
    if dates:
        lines.append("  dates: " + " · ".join(dates))
    if result.get("enrollment") is not None:
        etype = f" ({result['enrollment_type']})" if result.get("enrollment_type") else ""
        lines.append(f"  enrollment: {result['enrollment']}{etype}")

    eligibility = result.get("eligibility") or {}
    elig_bits: list[str] = []
    if eligibility.get("sex"):
        elig_bits.append(f"sex {eligibility['sex']}")
    if eligibility.get("minimum_age"):
        elig_bits.append(f"min age {eligibility['minimum_age']}")
    if eligibility.get("maximum_age"):
        elig_bits.append(f"max age {eligibility['maximum_age']}")
    if eligibility.get("healthy_volunteers") is not None:
        elig_bits.append(
            "healthy volunteers " + ("accepted" if eligibility["healthy_volunteers"] else "not accepted")
        )
    if elig_bits:
        lines.append("  eligibility: " + " · ".join(elig_bits))
    if eligibility.get("criteria"):
        cut = " (truncated)" if eligibility.get("criteria_truncated") else ""
        lines.append(f"  criteria{cut}: {eligibility['criteria']}")

    outcomes = result.get("primary_outcomes") or []
    if outcomes:
        lines.append("  primary outcomes:")
        for outcome in outcomes:
            bit = f"    - {outcome.get('measure')}"
            if outcome.get("timeframe"):
                bit += f" [{outcome['timeframe']}]"
            lines.append(bit)
        if result.get("primary_outcomes_truncated"):
            lines.append(
                f"    … {result['primary_outcomes_total']} primary outcomes in total"
            )

    locations = result.get("locations_top") or []
    if locations:
        total = result.get("locations_count") or len(locations)
        lines.append(f"  locations ({len(locations)} of {total}):")
        for loc in locations:
            place = ", ".join(
                str(part)
                for part in (loc.get("facility"), loc.get("city"), loc.get("state"), loc.get("country"))
                if part
            )
            lines.append(f"    - {place}")

    if result.get("brief_summary"):
        cut = " (truncated)" if result.get("brief_summary_truncated") else ""
        lines.append(f"  summary{cut}: {result['brief_summary']}")

    contacts = result.get("contacts_top") or []
    if contacts:
        lines.append("  contacts:")
        for contact in contacts:
            bits = [contact.get("name"), contact.get("role"), contact.get("phone"), contact.get("email")]
            lines.append("    - " + " · ".join(str(b) for b in bits if b))

    lines.append(f"  source: {result.get('source_url') or '—'}")
    lines.append(f"  {result.get('disclaimer') or ''}".rstrip())
    return "\n".join(lines)


def register(plugin) -> None:
    @plugin.cli_command("trial", "Trial Scout — ClinicalTrials.gov study search")
    def trial_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "trial status",
        "ClinicalTrials.gov endpoints, limits, timeout and disclaimer",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def trial_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TrialStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_status(result))

    @plugin.cli_command(
        "trial search",
        "Search ClinicalTrials.gov studies",
        arguments=(
            CliArgument("condition", "Condition or disease (optional when --term is given)", optional=True),
            CliArgument("--term", "Free-text search term (query.term)"),
            CliArgument("--location", "Location filter (query.locn), e.g. 'Toronto'"),
            CliArgument(
                "--status",
                f"Status filter (default {DEFAULT_STATUS}; comma-separated list or {STATUS_ALL})",
            ),
            CliArgument("--limit", f"Maximum studies (1-{MAX_LIMIT})", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def trial_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TrialStore(ctx.services).search(
                args.get("condition"),
                location=args.get("location"),
                term=args.get("term"),
                status=args.get("status"),
                limit=args.get("limit"),
            )
        except TrialError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_search(result))

    @plugin.cli_command(
        "trial detail",
        "Full ClinicalTrials.gov record for one study",
        arguments=(
            CliArgument("nct_id", "ClinicalTrials.gov id (NCT########)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def trial_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = TrialStore(ctx.services).detail(args.get("nct_id"))
        except TrialError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(_format_detail(result))


__all__ = ["ALLOWED_STATUSES", "ROOT_HELP", "register"]
