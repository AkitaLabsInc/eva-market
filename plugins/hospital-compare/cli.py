"""CLI for ``eva hospital status|search|detail|waits``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import HospitalCompareStore, HospitalError

ROOT_HELP = (
    "Usage: eva hospital status [--json]\n"
    "       eva hospital search [QUERY] [--state XX] [--limit N] [--json]\n"
    "       eva hospital detail PROVIDER_ID [--json]\n"
    "       eva hospital waits [--specialty SLUG|NAME] [--trust TRUST]\n"
    "                           [--query TEXT] [--limit N] [--json]\n"
    "\n"
    "  status    Sources, dataset vintages, limits and disclaimers (no network)\n"
    "  search    Search US CMS hospitals by name/city and/or state\n"
    "  detail    One CMS hospital's rating and measure-group counts\n"
    "  waits     NHS England RTT waits via the third-party HospitalWaits API\n"
    "\n"
    "US data: CMS Provider Data API, Hospital General Information (xubh-q36u,\n"
    "keyless; historic, self-reported). NHS waits: HospitalWaits / Doctor Data\n"
    "Ltd, not affiliated with the NHS; monthly RTT statistics, not live waits.\n"
    "Not medical advice — call 911 (US) or 999 (UK); 111 for NHS urgent advice.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _dash(value: Any) -> str:
    return "—" if value in (None, "", []) else str(value)


def _rating(value: Any) -> str:
    return f"{value}/5" if value is not None else "—"


def _row_line(row: Mapping[str, Any]) -> str:
    name = row.get("name") or "Unknown hospital"
    place = ", ".join(part for part in (row.get("city"), row.get("state")) if part)
    bits = [
        f"{name} ({_dash(row.get('provider_id'))})",
        _dash(place),
        f"rating {_rating(row.get('rating'))}",
    ]
    if row.get("type"):
        bits.append(str(row["type"]))
    if row.get("phone"):
        bits.append(str(row["phone"]))
    line = " — ".join(bits[:2]) + " · " + " · ".join(bits[2:])
    if row.get("address"):
        line += f"\n    {row['address']}"
    return line


def _group_line(label: str, group: Mapping[str, Any]) -> str:
    parts = []
    if group.get("group_measure_count") is not None:
        parts.append(f"{group['group_measure_count']} measures")
    if group.get("facility_measure_count") is not None:
        parts.append(f"{group['facility_measure_count']} reported")
    if group.get("better") is not None:
        parts.append(
            f"better {group['better']} / no different {group.get('no_different')} "
            f"/ worse {group.get('worse')}"
        )
    return f"  {label}: " + (" · ".join(parts) if parts else "—")


def _detail_lines(row: Mapping[str, Any]) -> list[str]:
    lines = [
        f"{row.get('name')} — {_dash(row.get('city'))}, {_dash(row.get('state'))}",
        f"  provider_id: {row.get('provider_id')} · rating: {_rating(row.get('rating'))}"
        + (
            f" · emergency services: {'yes' if row.get('emergency_services') else 'no'}"
            if row.get("emergency_services") is not None
            else ""
        ),
        f"  {_dash(row.get('address'))} {_dash(row.get('city'))} "
        f"{_dash(row.get('state'))} {_dash(row.get('zip'))}",
        f"  phone: {_dash(row.get('phone'))} · type: {_dash(row.get('type'))}",
        f"  ownership: {_dash(row.get('ownership'))} · county: {_dash(row.get('county'))}",
    ]
    if row.get("birthing_friendly") is not None:
        lines.append(
            "  birthing friendly: "
            + ("yes" if row.get("birthing_friendly") else "no")
        )
    for key, label in (
        ("mortality", "mortality measures"),
        ("safety", "safety measures"),
        ("readmission", "readmission measures"),
        ("patient_experience", "patient experience"),
        ("timely_and_effective_care", "timely & effective care"),
    ):
        group = row.get(key)
        if isinstance(group, Mapping):
            lines.append(_group_line(label, group))
    if row.get("rating_footnote"):
        lines.append(f"  rating footnote: {row['rating_footnote']}")
    dataset = row.get("dataset") or {}
    lines.append(
        f"  dataset: CMS {_dash(dataset.get('name'))} "
        f"({_dash(dataset.get('id'))}), modified {_dash(dataset.get('modified'))}"
    )
    lines.append(f"  source: {_dash(row.get('source_url'))}")
    return lines


def register(plugin) -> None:
    @plugin.cli_command("hospital", "Hospital quality and waiting-time comparison")
    def hospital_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "hospital status",
        "Hospital comparison sources, vintages and disclaimers",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def hospital_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = HospitalCompareStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        sources = result["sources"]
        lines = [
            f"Hospital Compare {result['version']} · verified {result['verified_on']} · "
            f"keyless · timeout {result['timeout_seconds']:g}s · "
            f"cache {result['cache_ttl_seconds']}s",
            f"  CMS:    {sources['cms']['endpoint']}",
            f"          dataset {sources['cms']['dataset_id']} modified "
            f"{sources['cms']['dataset_modified']} "
            f"({sources['cms']['hospitals_observed']} hospitals observed)",
            f"  NHS:    {sources['nhs_waits']['endpoint']} (third-party; "
            f"enabled={sources['nhs_waits']['enabled']})",
            f"          data through {sources['nhs_waits']['last_updated_observed']} "
            "— historic medians, not live waits",
            f"  Ontario Health: {sources['ontario_health']['url']} (link only)",
            f"  Price transparency: {sources['price_transparency']['url']} (link only)",
            "  disclaimer: not medical advice — call 911 (US) or 999 (UK); "
            "111 for NHS urgent advice.",
        ]
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "hospital search",
        "Search CMS hospitals by name/city and/or state",
        arguments=(
            CliArgument("query", "Hospital name or city text (optional)", optional=True),
            CliArgument("--state", "Two-letter US state/territory code"),
            CliArgument("--limit", "Max results (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def hospital_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = HospitalCompareStore(ctx.services).search(
                args.get("query"),
                state=args.get("state"),
                limit=args.get("limit"),
            )
        except HospitalError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        header = (
            f"CMS hospitals: {result['count']} result(s)"
            + (f" for {result['query']!r}" if result.get("query") else "")
            + (f" in {result['state']}" if result.get("state") else "")
            + f" (limit {result['limit']})"
        )
        lines = [header]
        if not result["results"]:
            lines.append("  No hospitals matched.")
        for row in result["results"]:
            lines.append("  " + _row_line(row))
        if result.get("partial"):
            lines.append("⚠ partial results — a CMS query failed.")
        for error in result.get("errors") or []:
            lines.append(f"  ! {error}")
        dataset = result.get("dataset") or {}
        lines.append(
            f"  Data: CMS {dataset.get('name')} ({dataset.get('id')}), modified "
            f"{dataset.get('modified')} — historic, self-reported; not medical advice."
        )
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "hospital detail",
        "One CMS hospital's rating and measure-group counts",
        arguments=(
            CliArgument("provider_id", "6-digit CMS facility_id (keep leading zeros)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def hospital_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = HospitalCompareStore(ctx.services).detail(args.get("provider_id"))
        except HospitalError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = _detail_lines(result)
        lines.append("  Not medical advice — historic, self-reported CMS data.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "hospital waits",
        "NHS England RTT waits via the third-party HospitalWaits API",
        arguments=(
            CliArgument("--specialty", "NHS specialty slug, code or name"),
            CliArgument("--trust", "NHS trust name, slug or ODS code"),
            CliArgument("--query", "Trust search text (with --specialty for waits)"),
            CliArgument("--limit", "Max results (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def hospital_waits_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = HospitalCompareStore(ctx.services).waits(
                args.get("trust"),
                query=args.get("query"),
                specialty=args.get("specialty"),
                limit=args.get("limit"),
            )
        except HospitalError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        spec = result.get("specialty") or {}
        lines = [
            f"NHS waits ({result['mode']}): {result['count']} result(s)"
            + (f" · {spec.get('name')}" if spec.get("name") else "")
            + f" · limit {result['limit']}"
        ]
        if result.get("last_updated"):
            lines.append(f"  data last updated: {result['last_updated']}")
        if not result["results"]:
            lines.append("  No wait data returned.")
        for row in result["results"]:
            bits = [str(row.get("trust"))]
            if row.get("specialty"):
                bits.append(str(row["specialty"]))
            wait = row.get("wait_weeks")
            bits.append(
                f"median {wait} weeks" if wait is not None else "wait n/a"
            )
            if row.get("patients_waiting") is not None:
                bits.append(f"{row['patients_waiting']} waiting")
            if row.get("period"):
                bits.append(str(row["period"]))
            lines.append("  " + " · ".join(bits))
        if result.get("note"):
            lines.append(f"  note: {result['note']}")
        if result.get("partial"):
            lines.append("⚠ partial results — some trusts failed.")
        for error in result.get("errors") or []:
            lines.append(f"  ! {error}")
        if result.get("attribution"):
            lines.append(f"  {result['attribution']}")
        lines.append(
            "  Third-party monthly RTT statistics (not live waits); not medical "
            "advice — call 999 in an emergency (111 for urgent NHS advice)."
        )
        return CliResult("\n".join(lines))
