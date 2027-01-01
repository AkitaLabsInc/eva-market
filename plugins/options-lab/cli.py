"""CLI handlers for ``eva options summary|chain|greeks|screener|unusual``."""

from __future__ import annotations

from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .service import OptionsError, OptionsService

ROOT_HELP = (
    "Usage: eva options summary SYMBOL | chain SYMBOL | greeks --strike N (...) | "
    "screener SYMBOL | unusual SYMBOL\n"
    "  summary   Underlying price, expiry stats, put/call ratios, max pain, ATM IV and IV rank\n"
    "  chain     Option chain rows with bid/ask/IV and delta/gamma/theta/vega/rho\n"
    "  greeks    Black-Scholes price, greeks and implied-volatility solve (standalone or chain lookup)\n"
    "  screener  Covered-call and cash-secured-put candidates ranked by annualised static return\n"
    "  unusual   Contracts with unusual volume relative to open interest\n"
    "US chains: Cboe delayed quotes (keyless, 15-minute delayed) with optional marketdata.app "
    "fallback. Crypto: Deribit public API (keyless, realtime). No orders are placed; not investment advice."
)


def _redacted(ctx: CliContext, text: str) -> str:
    redaction = getattr(ctx.services, "redaction", None)
    if redaction is not None:
        try:
            return redaction.redact(str(text))
        except Exception:  # noqa: BLE001
            return str(text)
    return str(text)


def _fail(ctx: CliContext, exc: BaseException, label: str) -> CliResult:
    if isinstance(exc, (ValueError, OptionsError)):
        return CliResult(_redacted(ctx, str(exc)), 1)
    return CliResult(f"{label} ({type(exc).__name__}).", 1)


def _fmt_number(value: Any, places: int = 2) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number) and abs(number) < 1e15:
        return f"{int(number):,}"
    return f"{number:,.{places}f}".rstrip("0").rstrip(".")


def _fmt_signed(value: Any, places: int = 3) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):+.{places}f}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_pct(value: Any, places: int = 2, signed: bool = False) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if signed:
        return f"{number:+.{places}f}%"
    return f"{number:.{places}f}%"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[i]) for i, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(lines)


def _header(data: Mapping[str, Any]) -> str:
    delay = data.get("delay")
    delay_text = f"{delay}" + (
        f" ~{data.get('delay_minutes')}m" if data.get("delay_minutes") not in (None, 0) else ""
    )
    return (
        f"{data.get('symbol')} option chain — underlying {_fmt_number(data.get('underlying_price'), 4)} "
        f"{data.get('premium_currency') or 'USD'} · {data.get('source')} ({delay_text}) · "
        f"as of {data.get('as_of')}"
    )


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def summary(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    symbol = args.get("symbol")
    if not symbol:
        return CliResult("Usage: eva options summary SYMBOL [--provider ...] [--expiry YYYY-MM-DD]", 1)
    try:
        data = OptionsService(ctx.services).summary(
            str(symbol),
            provider=str(args.get("provider") or "auto"),
            expiry=args.get("expiry"),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Option summary request failed")

    totals = data.get("totals") or {}
    lines = [_header(data)]
    lines.append(
        f"Contracts: {data.get('contracts_total')} in {data.get('expiry_count')} expiries · "
        f"volume {_fmt_number(totals.get('volume'))} · OI {_fmt_number(totals.get('open_interest'))} · "
        f"put/call vol {_fmt_number(totals.get('put_call_volume_ratio'), 3)} · "
        f"put/call OI {_fmt_number(totals.get('put_call_oi_ratio'), 3)}"
    )
    atm = data.get("atm_iv")
    if atm:
        lines.append(
            f"ATM IV (front expiry {atm.get('expiry')}, {atm.get('dte')} DTE, strike "
            f"{_fmt_number(atm.get('strike'), 2)}): {_fmt_pct(atm.get('iv_percent'))} "
            f"({atm.get('source')})"
        )
    else:
        lines.append("ATM IV: unavailable (no valid at-the-money IV in this chain)")
    rank = data.get("iv_rank") or {}
    if rank.get("status") == "ok":
        lines.append(
            f"IV rank: {_fmt_pct(rank.get('value'))} · percentile {_fmt_pct(rank.get('percentile'))} "
            f"· {rank.get('samples')} daily snapshots ({rank.get('history_start')} → {rank.get('history_end')})"
        )
    elif rank.get("status") == "insufficient_history":
        lines.append(
            f"IV rank: insufficient history — {rank.get('samples')}/{rank.get('min_samples')} daily "
            f"snapshots in the trailing {rank.get('window_days')} days "
            f"({rank.get('needed')} more needed; this is the plugin's own accumulated record)"
        )
    else:
        lines.append(f"IV rank: unavailable ({rank.get('reason') or 'no ATM IV'})")
    lines.append("")
    rows = []
    for entry in data.get("expiries") or []:
        atm_entry = entry.get("atm_iv") or {}
        rows.append(
            [
                str(entry.get("expiry") or ""),
                str(entry.get("dte")),
                _fmt_number(entry.get("volume")),
                _fmt_number(entry.get("open_interest")),
                _fmt_number(entry.get("put_call_volume_ratio"), 3),
                _fmt_number(entry.get("put_call_oi_ratio"), 2),
                _fmt_number(entry.get("max_pain"), 2),
                _fmt_pct(atm_entry.get("iv_percent")) if atm_entry else "—",
                _fmt_number(atm_entry.get("strike"), 2) if atm_entry else "—",
            ]
        )
    if rows:
        lines.append(
            _table(
                ["EXPIRY", "DTE", "VOLUME", "OPEN INT", "P/C VOL", "P/C OI", "MAX PAIN", "ATM IV", "ATM STRIKE"],
                rows,
            )
        )
    notes = data.get("notes") or []
    if notes:
        lines.append("")
        lines.extend(f"· {note}" for note in notes)
    return CliResult("\n".join(lines), 0)


def chain(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    symbol = args.get("symbol")
    if not symbol:
        return CliResult("Usage: eva options chain SYMBOL [--expiry DATE] [--type call|put|both] [--limit N]", 1)
    try:
        data = OptionsService(ctx.services).chain(
            str(symbol),
            provider=str(args.get("provider") or "auto"),
            expiry=args.get("expiry"),
            option_type=str(args.get("type") or "both"),
            min_strike=args.get("min_strike"),
            max_strike=args.get("max_strike"),
            min_dte=args.get("min_dte"),
            max_dte=args.get("max_dte"),
            min_open_interest=args.get("min_oi"),
            min_volume=args.get("min_volume"),
            limit=args.get("limit") if args.get("limit") is not None else 50,
            offset=args.get("offset") if args.get("offset") is not None else 0,
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Option chain request failed")

    lines = [_header(data)]
    lines.append(
        f"Contracts: {data.get('contracts_total')} live · filters matched {data.get('count')} · "
        f"showing {data.get('offset') + 1 if data.get('returned') else 0}-"
        f"{(data.get('offset') or 0) + (data.get('returned') or 0)}"
        + (f" · next_offset {data.get('next_offset')}" if data.get("has_more") else "")
    )
    lines.append("")
    rows = []
    for row in data.get("rows") or []:
        rows.append(
            [
                str(row.get("expiry") or ""),
                str(row.get("dte")),
                str(row.get("type") or "")[:1].upper(),
                _fmt_number(row.get("strike"), 2),
                _fmt_number(row.get("bid"), 3),
                _fmt_number(row.get("ask"), 3),
                _fmt_number(row.get("last"), 3),
                _fmt_number(row.get("volume")),
                _fmt_number(row.get("open_interest")),
                _fmt_pct(row.get("iv_percent")),
                _fmt_number(row.get("delta"), 4),
                _fmt_number(row.get("gamma"), 4),
                _fmt_number(row.get("theta"), 4),
                _fmt_number(row.get("vega"), 4),
                str(row.get("greeks_source") or ""),
            ]
        )
    if rows:
        lines.append(
            _table(
                ["EXPIRY", "DTE", "T", "STRIKE", "BID", "ASK", "LAST", "VOL", "OI", "IV", "DELTA", "GAMMA", "THETA", "VEGA", "GREEKS"],
                rows,
            )
        )
    else:
        lines.append("No contracts matched.")
    notes = data.get("notes") or []
    if notes:
        lines.append("")
        lines.extend(f"· {note}" for note in notes)
    return CliResult("\n".join(lines), 0)


def greeks(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    strike = args.get("strike")
    if strike is None:
        return CliResult(
            "Usage: eva options greeks [SYMBOL] --strike N --expiry YYYY-MM-DD | --dte N "
            "[--type call|put] [--spot P] [--price Q | --vol V] [--rate R] [--dividend-yield Q]",
            1,
        )
    if args.get("expiry") is None and args.get("dte") is None:
        return CliResult("Provide --expiry YYYY-MM-DD or --dte N.", 1)
    try:
        data = OptionsService(ctx.services).greeks(
            symbol=args.get("symbol"),
            strike=float(strike),
            option_type=str(args.get("type") or "call"),
            expiry=args.get("expiry"),
            dte=args.get("dte"),
            underlying_price=args.get("spot"),
            market_price=args.get("price"),
            volatility=args.get("vol"),
            risk_free_rate=args.get("rate"),
            dividend_yield=args.get("dividend_yield"),
            provider=str(args.get("provider") or "auto"),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Option greeks calculation failed")

    label = f"{data.get('symbol') or 'standalone'} {data.get('option_type')} {_fmt_number(data.get('strike'), 2)}"
    lines = [
        f"{label} expiring {data.get('expiry')} ({data.get('days_to_expiry')} DTE, "
        f"{_fmt_number(data.get('time_to_expiry_years'), 5)}y) · spot {_fmt_number(data.get('spot'), 4)} · "
        f"r {_fmt_pct((data.get('risk_free_rate') or 0) * 100)} · q {_fmt_pct((data.get('dividend_yield') or 0) * 100)}"
    ]
    if data.get("contract_symbol"):
        lines.append(f"Listed contract: {data.get('contract_symbol')} ({data.get('source')}, {data.get('delay')})")
    if data.get("quoted_price") is not None:
        lines.append(
            f"Quoted: {_fmt_number(data.get('quoted_price'), 4)} ({data.get('quoted_source')}) · "
            f"fair {_fmt_number(data.get('fair_value'), 4)} ({data.get('quoted_vs_fair', {}).get('fair_value_basis')}) · "
            f"diff {_fmt_signed(data.get('quoted_vs_fair', {}).get('difference'), 4)} "
            f"({_fmt_signed(data.get('quoted_vs_fair', {}).get('difference_percent'), 2)}%)"
        )
    else:
        lines.append(f"Fair value: {_fmt_number(data.get('fair_value'), 4)} (no quoted price supplied)")
    iv = data.get("implied_volatility")
    if iv is not None:
        lines.append(f"Implied volatility (solved): {_fmt_pct((iv or 0) * 100)}")  # iv decimal
    else:
        solution = data.get("iv_solution") or {}
        lines.append(
            f"Implied volatility: not solved ({solution.get('reason') or solution.get('status')})"
        )
    lines.append(
        f"Volatility used: {_fmt_pct((data.get('volatility_used') or 0) * 100)} "
        f"({data.get('volatility_source')})"
    )
    lines.append(
        f"Intrinsic {_fmt_number(data.get('intrinsic_value'), 4)} · time value "
        f"{_fmt_number(data.get('time_value'), 4)} ({data.get('time_value_basis')})"
    )
    lines.append("")
    lines.append(
        _table(
            ["PRICE", "DELTA", "GAMMA", "THETA/DAY", "VEGA/1%", "RHO/1%"],
            [[
                _fmt_number(data.get("price"), 4),
                _fmt_number(data.get("delta"), 4),
                _fmt_number(data.get("gamma"), 4),
                _fmt_number(data.get("theta"), 4),
                _fmt_number(data.get("vega"), 4),
                _fmt_number(data.get("rho"), 4),
            ]],
        )
    )
    notes = data.get("notes") or []
    if notes:
        lines.append("")
        lines.extend(f"· {note}" for note in notes)
    return CliResult("\n".join(lines), 0)


def screener(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    symbol = args.get("symbol")
    if not symbol:
        return CliResult("Usage: eva options screener SYMBOL [--strategy covered_call|cash_secured_put]", 1)
    try:
        data = OptionsService(ctx.services).screener(
            str(symbol),
            provider=str(args.get("provider") or "auto"),
            strategy=str(args.get("strategy") or "covered_call"),
            expiry=args.get("expiry"),
            min_dte=args.get("min_dte"),
            max_dte=args.get("max_dte"),
            target_delta=args.get("target_delta"),
            delta_tolerance=args.get("delta_tolerance"),
            min_open_interest=args.get("min_oi"),
            min_volume=args.get("min_volume"),
            limit=args.get("limit"),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Option screener request failed")

    filters = data.get("filters") or {}
    lines = [_header(data)]
    lines.append(
        f"Strategy: {data.get('strategy')} · target delta {filters.get('signed_target_delta')} ± "
        f"{filters.get('delta_tolerance')} · DTE {filters.get('min_dte')}-{filters.get('max_dte')} · "
        f"min OI {filters.get('min_open_interest')} · min volume {filters.get('min_volume')} · "
        f"{data.get('candidate_count')} candidates ({data.get('returned')} shown)"
    )
    lines.append("")
    rows = []
    for item in data.get("candidates") or []:
        rows.append(
            [
                str(item.get("rank")),
                str(item.get("contract_symbol") or ""),
                str(item.get("expiry") or ""),
                str(item.get("dte")),
                _fmt_number(item.get("strike"), 2),
                _fmt_number(item.get("delta"), 3),
                _fmt_number(item.get("bid"), 3),
                _fmt_pct(item.get("annualized_static_return_percent"), 2),
                _fmt_pct(item.get("downside_protection_percent"), 2),
                _fmt_number(item.get("breakeven"), 2),
                _fmt_number(item.get("open_interest")),
                _fmt_number(item.get("volume")),
                _fmt_pct(item.get("iv_percent"), 1),
            ]
        )
    if rows:
        lines.append(
            _table(
                ["#", "CONTRACT", "EXPIRY", "DTE", "STRIKE", "DELTA", "BID", "ANN STATIC", "DOWNSIDE", "BREAKEVEN", "OI", "VOL", "IV"],
                rows,
            )
        )
    else:
        lines.append("No candidates matched the filters.")
    notes = data.get("notes") or []
    if notes:
        lines.append("")
        lines.extend(f"· {note}" for note in notes)
    return CliResult("\n".join(lines), 0)


def unusual(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    symbol = args.get("symbol")
    if not symbol:
        return CliResult("Usage: eva options unusual SYMBOL [--min-volume N] [--min-ratio X] [--limit N]", 1)
    try:
        data = OptionsService(ctx.services).unusual(
            str(symbol),
            provider=str(args.get("provider") or "auto"),
            expiry=args.get("expiry"),
            option_type=str(args.get("type") or "both"),
            min_volume=args.get("min_volume"),
            min_volume_oi_ratio=args.get("min_ratio"),
            limit=args.get("limit"),
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return _fail(ctx, exc, "Option unusual-volume request failed")

    filters = data.get("filters") or {}
    lines = [_header(data)]
    lines.append(
        f"Unusual volume: min volume {filters.get('min_volume')} · min vol/OI {filters.get('min_volume_oi_ratio')} · "
        f"{data.get('candidate_count')} candidates ({data.get('returned')} shown)"
    )
    lines.append("")
    rows = []
    for item in data.get("rows") or []:
        rows.append(
            [
                str(item.get("unusual_rank")),
                str(item.get("contract_symbol") or ""),
                str(item.get("expiry") or ""),
                str(item.get("dte")),
                str(item.get("type") or "")[:1].upper(),
                _fmt_number(item.get("strike"), 2),
                _fmt_number(item.get("volume")),
                _fmt_number(item.get("open_interest")),
                _fmt_number(item.get("volume_oi_ratio"), 2) + ("*" if item.get("open_interest_zero") else ""),
                _fmt_pct(item.get("iv_percent"), 1),
                _fmt_number(item.get("delta"), 3),
                _fmt_number(item.get("mid"), 4),
            ]
        )
    if rows:
        lines.append(
            _table(
                ["#", "CONTRACT", "EXPIRY", "DTE", "T", "STRIKE", "VOL", "OI", "VOL/OI", "IV", "DELTA", "MID"],
                rows,
            )
        )
    else:
        lines.append("No contracts matched the filters.")
    notes = data.get("notes") or []
    if notes:
        lines.append("")
        lines.extend(f"· {note}" for note in notes)
    return CliResult("\n".join(lines), 0)
