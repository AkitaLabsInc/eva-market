"""CLI for ``eva dining status|search|detail|recent``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import DiningStore, StoreError

ROOT_HELP = (
    "Usage: eva dining status [--probe] [--json]\n"
    "       eva dining search <city> <query> [--limit N] [--json]\n"
    "       eva dining detail <city> <id> [--limit N] [--json]\n"
    "       eva dining recent <city> [--limit N] [--json]\n"
    "Cities: nyc, chicago. Limits: search/recent 1-25 (default 10); detail 1-20 (default 5)."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _int_or_none(value: Any) -> int | None:
    return int(value) if value is not None else None


def _item_line(item: Mapping[str, Any]) -> str:
    outcome = item.get("grade") or item.get("result") or "—"
    bits = [str(item.get("inspection_date") or "—"), str(item.get("name") or "—"),
            f"[{item.get('id') or '—'}]", str(outcome)]
    if item.get("score") is not None:
        bits.append(f"score={item['score']}")
    if item.get("critical") is True:
        bits.append("critical")
    if item.get("partial"):
        bits.append("partial")
    line = "  " + " · ".join(bits)
    if item.get("address"):
        line += f" — {item['address']}"
    return line


def _search_lines(result: Mapping[str, Any]) -> list[str]:
    head = (f"Dining inspections — {result['city']} · query “{result.get('query', '')}” · "
            f"{result['count']} of {result['matched']} matched")
    if result.get("truncated"):
        head += " (truncated)"
    lines = [head]
    for item in result["results"]:
        lines.append(_item_line(item))
    if not result["results"]:
        lines.append("  No matching establishments found.")
    return lines


def _detail_lines(result: Mapping[str, Any]) -> list[str]:
    lines = [
        f"{result.get('name') or '—'} ({result['city']} {result['id']}) — {result.get('address') or 'address unknown'}",
        f"{result['count']} of {result.get('matched', result['count'])} inspection(s)"
        + (" (truncated)" if result.get("truncated") else ""),
    ]
    for inspection in result["inspections"]:
        bits = [str(inspection.get("date") or "—"), str(inspection.get("type") or "—")]
        if inspection.get("grade"):
            bits.append(f"grade {inspection['grade']}")
        if inspection.get("score") is not None:
            bits.append(f"score {inspection['score']}")
        if inspection.get("result"):
            bits.append(str(inspection["result"]))
        if inspection.get("partial"):
            bits.append("partial")
        lines.append("  " + " · ".join(bits))
        violations = inspection.get("violations") or []
        for violation in violations[:8]:
            code = f"{violation['code']} " if violation.get("code") else ""
            flag = " [critical]" if violation.get("critical") is True else ""
            lines.append(f"    - {code}{violation.get('description') or '—'}{flag}")
        hidden = len(violations) - 8
        if hidden > 0:
            lines.append(f"    … {hidden} more violation(s) in --json output")
        if inspection.get("violations_truncated"):
            lines.append(
                f"    … violation list capped at {len(violations)} entries; see --json output"
            )
    return lines


def register(plugin) -> None:
    @plugin.cli_command("dining", "Restaurant health inspections from NYC and Chicago open data")
    def dining_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "dining status", "Sources, verification notes, update lag and caveats",
        arguments=(
            CliArgument("--probe", "Query the latest inspection row from each city", flag=True),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def dining_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DiningStore(ctx.services).status(probe=bool(args.get("probe")))
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            "Dining Inspections: NYC DOHMH 43nn-pn8j (live-verified) · Chicago Food Inspections 4ijn-s7e5 (live-verified)",
            "Inspection results are historical snapshots, not a current food-safety guarantee.",
        ]
        for city, info in result["sources"].items():
            lines.append(
                f"  {city}: {info['dataset']} · latest observed {info['latest_inspection_date_observed']} · "
                f"verified {info['verified_on']}"
            )
        for city, probe in (result.get("probe") or {}).items():
            if probe.get("reachable"):
                lines.append(f"  probe {city}: reachable (latest inspection {probe.get('latest_inspection_date') or '—'})")
            else:
                lines.append(f"  probe {city}: unreachable ({probe.get('error', '?')})")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "dining search", "Search restaurants by name or address",
        arguments=(
            CliArgument("city", "City: nyc or chicago"),
            CliArgument("query", "Restaurant name or address substring"),
            CliArgument("--limit", "Max establishments (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def dining_search_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DiningStore(ctx.services).search(
                str(args.get("city") or ""),
                str(args.get("query") or ""),
                _int_or_none(args.get("limit")),
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult("\n".join(_search_lines(result)))

    @plugin.cli_command(
        "dining detail", "Recent inspections and violations for one establishment",
        arguments=(
            CliArgument("city", "City: nyc or chicago"),
            CliArgument("id", "NYC CAMIS number or Chicago license number"),
            CliArgument("--limit", "Max inspections (1-20)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def dining_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DiningStore(ctx.services).detail(
                str(args.get("city") or ""),
                str(args.get("id") or ""),
                _int_or_none(args.get("limit")),
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult("\n".join(_detail_lines(result)))

    @plugin.cli_command(
        "dining recent", "Latest inspections per establishment for a city",
        arguments=(
            CliArgument("city", "City: nyc or chicago"),
            CliArgument("--limit", "Max establishments (1-25)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def dining_recent_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = DiningStore(ctx.services).recent(
                str(args.get("city") or ""),
                _int_or_none(args.get("limit")),
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        head = f"Latest {result['city']} inspections · {result['count']} of {result['matched']} matched"
        if result.get("truncated"):
            head += " (truncated)"
        lines = [head] + [_item_line(item) for item in result["results"]]
        if not result["results"]:
            lines.append("  No inspections found.")
        return CliResult("\n".join(lines))
