"""CLI for ``eva fx status|rates|convert|history``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    FxError,
    convert,
    history,
    rates,
    status,
)

ROOT_HELP = (
    "Usage: eva fx status [--json]\n"
    "       eva fx rates [--base CODE] [--symbols LIST] [--json]\n"
    "       eva fx convert <amount> <from> <to> [--json]\n"
    "       eva fx history <from> <to> <start_date> <end_date> [--json]\n"
    "\n"
    "Keyless reference exchange rates via Frankfurter v2 (ECB reference rates by default).\n"
    "Reference rates are not transaction rates; verify material payments with your bank.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("fx", "Currency exchange rates and conversion (Frankfurter v2)")
    def fx_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "fx status",
        "Show FX source, provider, coverage, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def fx_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except FxError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"FX desk: keyless · {result['source']} · default base {result['default_base']} · "
            f"{result['coverage']['ecb_currency_count']} ECB currencies / "
            f"{result['coverage']['blended_currencies']} blended · "
            f"timeout {result['timeout_seconds']}s · reference rates, not transaction rates"
        )

    @plugin.cli_command(
        "fx rates",
        "Fetch latest reference exchange rates",
        arguments=(
            CliArgument("--base", "Base currency code, 3 letters (default USD)"),
            CliArgument("--symbols", "Comma-separated target currency codes (e.g. CAD,EUR)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fx_rates_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = rates(
                ctx.services,
                base=args.get("base"),
                symbols=args.get("symbols"),
            )
        except FxError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("rates", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['base']} reference rates ({result['provider']} · {result['date']}): "
            f"{result['count']} rate(s)"
        ]
        for code, rate in result["rates"].items():
            lines.append(f"  {code}  {rate}")
        lines.append(f"Source: {result['source']} — reference rates, not transaction rates.")
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "fx convert",
        "Convert an amount using the latest reference rate",
        arguments=(
            CliArgument("amount", "Amount to convert (greater than 0)", kind=float),
            CliArgument("from_currency", "Source currency code (e.g. USD)"),
            CliArgument("to_currency", "Target currency code (e.g. CAD)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fx_convert_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = convert(
                ctx.services,
                args.get("amount"),
                args.get("from_currency") or "",
                args.get("to_currency") or "",
            )
        except FxError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("convert", exc)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"{result['amount']:.2f} {result['from']} = {result['result']:.2f} {result['to']} · "
            f"rate {result['rate']} · {result['date']} · {result['source']}\n"
            "Reference rate only — banks and card issuers add spreads and fees."
        )

    @plugin.cli_command(
        "fx history",
        "Fetch daily reference rates for a currency pair over a date range",
        arguments=(
            CliArgument("from_currency", "Base currency code (e.g. USD)"),
            CliArgument("to_currency", "Target currency code (e.g. CAD)"),
            CliArgument("start_date", "Start date YYYY-MM-DD (inclusive)"),
            CliArgument("end_date", "End date YYYY-MM-DD (inclusive; range max 90 days)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def fx_history_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = history(
                ctx.services,
                args.get("from_currency") or "",
                args.get("to_currency") or "",
                args.get("start_date") or "",
                args.get("end_date") or "",
            )
        except FxError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("history", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"{result['base']}/{result['target']} {result['start']}..{result['end']}: "
            f"{result['count']} point(s) · {result['source']}"
        ]
        for point in result["points"]:
            lines.append(f"  {point['date']}  {point['rate']}")
        if result.get("note"):
            lines.append(str(result["note"]))
        lines.append(f"Source: {result['request_url']}")
        return CliResult("\n".join(lines))
