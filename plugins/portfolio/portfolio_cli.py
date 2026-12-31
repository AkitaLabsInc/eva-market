"""`eva portfolio` CLI (summary, holdings, accounts, snapshot, export)."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from . import portfolio_api as _api
from .portfolio_math import fmt_pct


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


def _table(headers: list[str], rows: list[list[str]], *, indent: str = "  ") -> list[str]:
    if not rows:
        return [f"{indent}(none)"]
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    lines = [indent + "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    for row in rows:
        lines.append(indent + "  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    return lines


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"Error: {exc}", 1)


def _run(fn: Any) -> CliResult:
    try:
        return fn()
    except (_api.PortfolioError,) as exc:
        return _fail(exc)
    except Exception as exc:  # pragma: no cover - defensive
        return _fail(ValueError(f"portfolio failed: {type(exc).__name__}: {exc}"))


def _summary_text(data: Mapping[str, Any]) -> str:
    lines = [
        f"Portfolio summary — {data['base_currency']} ({data['cost_basis_method']}), priced {data['priced_at']}",
        f"  Total value          {data['total_value']}",
        f"  Positions            {data['positions_value']}",
        f"  Cash                 {data['cash_value']}",
        f"  Cost basis           {data['cost_basis']}",
        f"  Unrealized P&L       {data['unrealized_pnl']} ({data['unrealized_pnl_pct']}%)",
        f"  Realized P&L         {data['realized_pnl']}",
        f"  Dividend income YTD  {data['dividend_income_ytd']}",
        f"  Interest income YTD  {data['interest_income_ytd']}",
        f"  FX source            {data['fx_source']}",
        "Allocation by asset class:",
    ]
    lines += _table(
        ["asset_class", "market_value", "pct"],
        [[r["asset_class"], r["market_value"], r["pct"] + "%"] for r in data.get("allocation", [])],
    )
    lines.append("Accounts:")
    lines += _table(
        ["name", "kind", "total_value", "cash_value", "realized_pnl"],
        [
            [r["name"], r["kind"], r["total_value"], r["cash_value"], r["realized_pnl"]]
            for r in data.get("accounts", [])
        ],
    )
    lines.append("Top symbols:")
    lines += _table(
        ["symbol", "currency", "quantity", "market_value", "pct"],
        [
            [r["symbol"], r["currency"], r["quantity"], r["market_value"], r["pct"] + "%"]
            for r in data.get("top_symbols", [])
        ],
    )
    if data.get("cash_balances"):
        lines.append("Cash balances:")
        lines += _table(
            ["account", "currency", "amount", "amount_base"],
            [[r["account"], r["currency"], r["amount"], r["amount_base"]] for r in data["cash_balances"]],
        )
    if data.get("warnings"):
        lines.append("Flags:")
        for warning in data["warnings"]:
            lines.append(f"  ! {warning}")
    return "\n".join(lines)


def _holdings_text(data: Mapping[str, Any]) -> str:
    lines = [
        f"Holdings — {data['base_currency']} ({data['cost_basis_method']}), priced {data['priced_at']}"
        + (f", account filter: {data['account']}" if data.get("account") else ""),
    ]
    rows = []
    for p in data.get("positions", []):
        flag = ""
        if p.get("stale"):
            flag = " [stale]" if p.get("priced_by") != "cost" else " [cost]"
        rows.append(
            [
                p["account"],
                p["symbol"],
                p["quantity"],
                p["avg_cost"],
                p["market_price"],
                p["market_value"],
                p["unrealized_pnl"],
                p["pct_of_portfolio"] + "%",
                p["priced_by"] + flag,
            ]
        )
    lines += _table(
        ["account", "symbol", "quantity", "avg_cost", "price", "market_value", "unrealized", "pct", "priced_by"],
        rows,
    )
    if data.get("cash"):
        lines.append("Cash:")
        lines += _table(
            ["account", "currency", "amount", "amount_base", "pct"],
            [
                [c["account"], c["currency"], c["amount"], c["amount_base"], c["pct_of_portfolio"] + "%"]
                for c in data["cash"]
            ],
        )
    totals = data.get("totals", {})
    lines.append(
        f"Totals: positions {totals.get('positions_value')}, cash {totals.get('cash_value')}, "
        f"total {totals.get('total_value')}, cost basis {totals.get('cost_basis')}, "
        f"unrealized {totals.get('unrealized_pnl')} ({totals.get('unrealized_pnl_pct')}%), "
        f"realized {totals.get('realized_pnl')}"
    )
    lines.append(f"FX: {data.get('fx_source')} — " + ", ".join(
        f"{cur} {info['rate']} ({info['source']})" for cur, info in data.get("fx_rates", {}).items()
    ))
    if data.get("warnings"):
        lines.append("Flags:")
        for warning in data["warnings"]:
            lines.append(f"  ! {warning}")
    return "\n".join(lines)


def _accounts_text(data: Mapping[str, Any]) -> str:
    rows = [
        [
            a["id"],
            a["name"],
            a["kind"],
            a["currency"],
            "closed" if a.get("closed") else "open",
            a.get("notes") or "",
        ]
        for a in data.get("accounts", [])
    ]
    lines = [f"Accounts ({data.get('count', len(rows))}):"]
    lines += _table(["id", "name", "kind", "currency", "status", "notes"], rows)
    return "\n".join(lines)


def _register_commands(plugin: Any) -> None:
    @plugin.cli_command("portfolio", "Local-first investment portfolio ledger")
    def portfolio_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(
            "Use: eva portfolio summary | holdings | accounts | snapshot | export <path>\n"
            "All data stays in the profile's plugin data directory (portfolio.db). "
            "Run `eva portfolio <command> --help` for options."
        )

    @plugin.cli_command(
        "portfolio summary",
        "Portfolio totals, P&L, allocation and income",
        arguments=(
            CliArgument("--base-currency", "Reporting currency (default: plugin setting, USD)"),
            CliArgument("--json", "Machine-readable JSON output", flag=True),
        ),
    )
    def portfolio_summary(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        def action() -> CliResult:
            payload: dict[str, Any] = {}
            if args.get("base_currency"):
                payload["base_currency"] = args.get("base_currency")
            data = _api.summary(ctx.services, payload)
            return CliResult(_json(data) if args.get("json") else _summary_text(data))

        return _run(action)

    @plugin.cli_command(
        "portfolio holdings",
        "Positions with cost basis, market value, lots and P&L",
        arguments=(
            CliArgument("--account", "Only this account (id or name)"),
            CliArgument("--base-currency", "Reporting currency (default: plugin setting, USD)"),
            CliArgument("--json", "Machine-readable JSON output", flag=True),
        ),
    )
    def portfolio_holdings(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        def action() -> CliResult:
            payload: dict[str, Any] = {}
            if args.get("account"):
                payload["account"] = args.get("account")
            if args.get("base_currency"):
                payload["base_currency"] = args.get("base_currency")
            data = _api.holdings(ctx.services, payload)
            return CliResult(_json(data) if args.get("json") else _holdings_text(data))

        return _run(action)

    @plugin.cli_command(
        "portfolio accounts",
        "List portfolio accounts",
        arguments=(
            CliArgument("--all", "Include closed accounts", flag=True),
            CliArgument("--json", "Machine-readable JSON output", flag=True),
        ),
    )
    def portfolio_accounts(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        def action() -> CliResult:
            data = _api.accounts(
                ctx.services,
                {"action": "list", "include_closed": bool(args.get("all"))},
            )
            return CliResult(_json(data) if args.get("json") else _accounts_text(data))

        return _run(action)

    @plugin.cli_command(
        "portfolio snapshot",
        "Record today's net-worth snapshot (re-running replaces today's row)",
        arguments=(
            CliArgument("--base-currency", "Reporting currency (default: plugin setting, USD)"),
            CliArgument("--json", "Machine-readable JSON output", flag=True),
        ),
    )
    def portfolio_snapshot(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        def action() -> CliResult:
            payload: dict[str, Any] = {"snapshot": True, "limit": 1}
            if args.get("base_currency"):
                payload["base_currency"] = args.get("base_currency")
            data = _api.history(ctx.services, payload)
            row = data["snapshots"][-1] if data.get("snapshots") else None
            if args.get("json"):
                return CliResult(_json({"base_currency": data["base_currency"], "snapshot": row}))
            if not row:
                return CliResult("No snapshot was recorded.", 1)
            return CliResult(
                f"Snapshot {row['date']} ({row['base_currency']}): total {row['total_value']}, "
                f"positions {row['positions_value']}, cash {row['cash_value']}, "
                f"unrealized {row['unrealized_pnl']}, realized {row['realized_pnl']}"
            )

        return _run(action)

    @plugin.cli_command(
        "portfolio export",
        "Export transactions to CSV (respects the host write policy)",
        arguments=(
            CliArgument("path", "CSV file to write"),
            CliArgument("--account", "Only this account (id or name)"),
            CliArgument("--json", "Machine-readable JSON output", flag=True),
        ),
    )
    def portfolio_export(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        def action() -> CliResult:
            payload: dict[str, Any] = {
                "action": "export_csv",
                "path": args.get("path"),
            }
            if args.get("account"):
                payload["account"] = args.get("account")
            data = _api.transactions(ctx.services, payload)
            if args.get("json"):
                return CliResult(_json(data))
            return CliResult(f"Exported {data['rows']} transaction(s) to {data['path']}")

        return _run(action)


__all__ = ["_register_commands"]
