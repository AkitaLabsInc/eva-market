"""CLI handlers for ``eva markets providers|quote|convert``."""

from __future__ import annotations

from typing import Any, Mapping

from hermes_sdk import CliContext, CliResult

from .markets_service import MarketError, MarketService

ROOT_HELP = (
    "Usage: eva markets providers | quote SYMBOL[,SYMBOL...] | convert AMOUNT [FROM] TO\n"
    "  providers  List providers, required key env names, configured state and delay labels\n"
    "  quote      Quote symbols (comma-separated; crypto BTC-USD and FX EUR/USD need no key)\n"
    "  convert    Convert between currencies at daily reference rates (no key)"
)


def _fmt_number(value: Any, places: int = 8) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number) and abs(number) < 1e15:
        return f"{int(number):,}"
    text = f"{number:,.{places}f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def _fmt_signed(value: Any, places: int = 4, suffix: str = "") -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:+.{places}f}{suffix}"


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


def root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    return CliResult(ROOT_HELP, 0)


def providers(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    try:
        rows = MarketService(ctx.services).providers()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Could not list market providers ({type(exc).__name__}).", 1)
    table_rows = [
        [
            str(row.get("id") or ""),
            ",".join(str(kind) for kind in row.get("kind") or []),
            str(row.get("delay") or ""),
            str(row.get("key_env") or "—"),
            "yes" if row.get("configured") else "no",
            str(row.get("free_limits_text") or ""),
        ]
        for row in rows
    ]
    body = _table(["PROVIDER", "KINDS", "DELAY", "KEY ENV", "CONFIGURED", "FREE LIMITS"], table_rows)
    keyless = "Keyless: crypto (Coinbase/Kraken) and FX (Frankfurter/ECB/Bank of Canada)."
    return CliResult(f"{body}\n\n{keyless}", 0)


def quote(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    symbols: list[str] = []
    raw = args.get("symbols")
    if raw:
        symbols.append(str(raw))
    repeated = args.get("symbol")
    if repeated:
        if isinstance(repeated, (tuple, list)):
            symbols.extend(str(item) for item in repeated)
        else:
            symbols.append(str(repeated))
    if not symbols:
        return CliResult("Usage: eva markets quote SYMBOL[,SYMBOL...] [--asset-class ...]", 1)
    asset_class = str(args.get("asset_class") or "auto")
    service = MarketService(ctx.services)
    try:
        quotes = service.quote(",".join(symbols), asset_class)
    except (ValueError, MarketError) as exc:
        redaction = getattr(ctx.services, "redaction", None)
        text = str(exc)
        if redaction is not None:
            try:
                text = redaction.redact(text)
            except Exception:
                pass
        return CliResult(text, 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Market quote request failed ({type(exc).__name__}).", 1)

    rows: list[list[str]] = []
    errors: list[str] = []
    for item in quotes:
        if "error" in item:
            errors.append(f"{item.get('symbol', '?')}: {item['error']}")
            continue
        rows.append([
            str(item.get("symbol") or ""),
            _fmt_number(item.get("price")),
            _fmt_signed(item.get("change")),
            _fmt_signed(item.get("pct_change"), 2, "%"),
            str(item.get("currency") or ""),
            str(item.get("delay") or ""),
            str(item.get("provider") or ""),
            str(item.get("as_of") or ""),
            "yes" if item.get("stale") else "no",
        ])
    parts: list[str] = []
    if rows:
        parts.append(_table(
            ["SYMBOL", "PRICE", "CHANGE", "PCT", "CURRENCY", "DELAY", "PROVIDER", "AS OF", "STALE"],
            rows,
        ))
    if errors:
        parts.append("Unavailable symbols:\n" + "\n".join(f"  {line}" for line in errors))
    return CliResult("\n\n".join(parts) if parts else "No quotes returned.", 0 if rows else 1)


def convert(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
    amount = args.get("amount")
    from_raw = args.get("from_currency")
    to_raw = args.get("to_currency")
    if amount is None:
        return CliResult("Usage: eva markets convert AMOUNT [FROM] TO", 1)
    if to_raw is None:
        if from_raw is None:
            return CliResult("Usage: eva markets convert AMOUNT [FROM] TO", 1)
        from_currency: str | None = None  # profile fiat_base
        to_currency = str(from_raw)
    else:
        from_currency = str(from_raw) if from_raw else None
        to_currency = str(to_raw)
    service = MarketService(ctx.services)
    try:
        result = service.convert(amount, from_currency, to_currency, None)
    except (ValueError, MarketError) as exc:
        redaction = getattr(ctx.services, "redaction", None)
        text = str(exc)
        if redaction is not None:
            try:
                text = redaction.redact(text)
            except Exception:
                pass
        return CliResult(text, 1)
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - CLI boundary
        return CliResult(f"Market conversion failed ({type(exc).__name__}).", 1)

    base = (from_currency or service.fiat_base).upper()
    target = to_currency.upper()
    amount_text = _fmt_number(result.get("amount"), 8)
    converted_text = _fmt_number(result.get("converted"), 6)
    rate_text = _fmt_number(result.get("rate"), 10)
    line = (
        f"{amount_text} {base} = {converted_text} {target}  "
        f"(rate {rate_text}, {result.get('date')}, {result.get('provider')}, "
        f"delay {result.get('delay')})"
    )
    return CliResult(line, 0)
