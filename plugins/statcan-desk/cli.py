"""CLI for ``eva statcan status|cube|vectors|boc|boc-lists``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import StatcanStore, StoreError

ROOT_HELP = (
    "Usage: eva statcan status [--probe] [--json]\n"
    "       eva statcan cube <product_id> [--json]\n"
    "       eva statcan vectors <vector_ids> [--latest-n N] [--json]\n"
    "       eva statcan boc <series> [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--limit N] [--json]\n"
    "       eva statcan boc-lists [--kind series|groups] [--query TEXT] [--limit N] [--json]"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("statcan", "Statistics Canada WDS and Bank of Canada Valet data")
    def statcan_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "statcan status", "Sources, settings and optional reachability probe",
        arguments=(CliArgument("--probe", "Probe both sources live", flag=True),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def statcan_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = StatcanStore(ctx.services).status(probe=bool(args.get("probe")))
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = ["StatCan Desk: WDS (docs-verified) · Bank of Canada Valet (live-verified)"]
        for name, probe in (result.get("probe") or {}).items():
            state = "reachable" if probe.get("reachable") else f"unreachable ({probe.get('error', '?')})"
            lines.append(f"  probe {name}: {state}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "statcan cube", "Cube metadata by Statistics Canada product id",
        arguments=(CliArgument("product_id", "Statistics Canada product id (e.g. 14100287)"),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def statcan_cube_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            product_id = int(str(args.get("product_id") or "").strip())
        except ValueError:
            return CliResult("✗ product_id must be a numeric Statistics Canada product id", 1)
        try:
            result = StatcanStore(ctx.services).cube(product_id)
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"{result['product_id']} — {result.get('title_en')} ({result.get('start_date')} to "
            f"{result.get('end_date')}) · {result.get('series_count')} series · "
            f"{result.get('datapoint_count')} data points"
        )

    @plugin.cli_command(
        "statcan vectors", "Latest data points for Statistics Canada vector ids",
        arguments=(CliArgument("vector_ids", "Comma-separated vector ids"),
                   CliArgument("--latest-n", "Periods per vector (1-25)", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def statcan_vectors_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = StatcanStore(ctx.services).vectors(
                str(args.get("vector_ids") or ""),
                int(args["latest_n"]) if args.get("latest_n") is not None else None,
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['count']} vector(s), latest {result['latest_n']} period(s)"]
        for vec in result["vectors"]:
            latest = vec.get("latest") or {}
            lines.append(
                f"  {vec['vector_id']} (product {vec['product_id']}): "
                f"{latest.get('date') or '—'} = {latest.get('value_scaled', latest.get('value'))}"
            )
        for err in result.get("errors") or []:
            lines.append(f"  ! {err.get('vector_id') or '?'}: {err['error']}")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "statcan boc", "Bank of Canada Valet series observations",
        arguments=(CliArgument("series", "Series name(s), comma-separated (e.g. FXUSDCAD)"),
                   CliArgument("--start", "Start date YYYY-MM-DD"),
                   CliArgument("--end", "End date YYYY-MM-DD"),
                   CliArgument("--limit", "Max observations (1-500)", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def statcan_boc_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = StatcanStore(ctx.services).boc_series(
                str(args.get("series") or ""),
                args.get("start"),
                args.get("end"),
                int(args["limit"]) if args.get("limit") is not None else None,
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        meta = result["series"][0] if result["series"] else {}
        lines = [f"{meta.get('series') or ''} {('— ' + meta['label']) if meta.get('label') else ''}".strip(),
                 f"{result['count']} of {result['total']} observation(s), {result['start_date'] or 'start'} to "
                 f"{result['end_date'] or 'latest'}"]
        for row in result["observations"][-10:]:
            values = ", ".join(f"{k}={v}" for k, v in row["values"].items())
            lines.append(f"  {row['date']}: {values}")
        if result["truncated"]:
            lines.append("  (most recent observations shown)")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "statcan boc-lists", "Search Bank of Canada Valet series or groups",
        arguments=(CliArgument("--kind", "series or groups", choices=("series", "groups")),
                   CliArgument("--query", "Filter text"),
                   CliArgument("--limit", "Max entries (1-200)", kind=int),
                   CliArgument("--json", "Machine-readable output", flag=True)),
    )
    def statcan_boc_lists_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = StatcanStore(ctx.services).boc_lists(
                str(args.get("kind") or "series"),
                args.get("query"),
                int(args["limit"]) if args.get("limit") is not None else None,
            )
        except StoreError as exc:
            return _fail(exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [f"{result['count']} of {result['total']} {result['kind']} entr(ies)"
                 + (f" matching “{result['query']}”" if result.get("query") else "")]
        for item in result["items"]:
            lines.append(f"  {item['id']}: {item['label']}")
        return CliResult("\n".join(lines))
