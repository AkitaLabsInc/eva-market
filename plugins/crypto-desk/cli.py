"""CLI for ``eva crypto status|price|markets|detail``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import (
    DEFAULT_MARKETS_LIMIT,
    MAX_COINS,
    MAX_MARKETS_LIMIT,
    CryptoError,
    detail,
    markets,
    price,
    status,
)

ROOT_HELP = (
    "Usage: eva crypto status [--json]\n"
    "       eva crypto price <coins> [--currency cad|usd|eur|gbp] [--json]\n"
    "       eva crypto markets [--currency cad|usd|eur|gbp] [--limit N] [--page N] [--json]\n"
    "       eva crypto detail <coin_id> [--currency cad|usd|eur|gbp] [--json]\n"
    "\n"
    "Keyless crypto market data from the CoinGecko public API v3 "
    f"(up to {MAX_COINS} coins per price; markets limit 1-{MAX_MARKETS_LIMIT}).\n"
    "Optional free Demo API key via the coingecko_api_key setting.\n"
    "Data provided by CoinGecko (https://www.coingecko.com/). "
    "Informational only — not financial advice; prices are volatile and may lag.\n"
)

FOOTER = "Data provided by CoinGecko (https://www.coingecko.com/). Not financial advice."


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: Exception) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def _unexpected(what: str, exc: Exception) -> CliResult:
    return CliResult(f"✗ unexpected {what} error ({type(exc).__name__}): {exc}", 1)


def _num(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if value == 0:
        return "0"
    if abs(value) >= 1:
        return f"{value:,.2f}"
    text = f"{value:.10f}".rstrip("0").rstrip(".")
    return text or "0"


def _pct(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    return f"{value:+.2f}%"


def _price_label(row: Mapping[str, Any]) -> str:
    label = str(row.get("id") or "")
    symbol = row.get("symbol")
    name = row.get("name")
    if symbol and name:
        label += f" ({symbol} / {name})"
    elif symbol:
        label += f" ({symbol})"
    elif name:
        label += f" ({name})"
    return label


def register(plugin) -> None:
    @plugin.cli_command("crypto", "Crypto prices and markets (CoinGecko public API v3)")
    def crypto_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "crypto status",
        "Show crypto desk source, auth mode, limits and caveats",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def crypto_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = status(ctx.services)
        except CryptoError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("status", exc)
        if args.get("json"):
            return CliResult(_json(result))
        mode = "Demo key configured" if result["api_key_configured"] else "keyless (no key)"
        return CliResult(
            f"Crypto Desk 0.1.0 — {result['source']}\n"
            f"Auth: {mode} · default currency {result['default_vs_currency'].upper()} · "
            f"timeout {result['timeout_seconds']}s\n"
            f"Keyless limit: {result['rate_limits']['keyless']}\n"
            f"Supported: {', '.join(result['supported_vs_currencies'])} · max "
            f"{result['limits']['max_coins_per_price']} coins/price · markets limit 1-"
            f"{result['limits']['max_markets_limit']}\n"
            f"{FOOTER}"
        )

    @plugin.cli_command(
        "crypto price",
        "Quote crypto prices by id, symbol or name",
        arguments=(
            CliArgument("coins", "Comma-separated coin ids, symbols or names (e.g. bitcoin,btc)"),
            CliArgument("--currency", "Quote currency: cad|usd|eur|gbp (default cad)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def crypto_price_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = price(
                ctx.services,
                coins=args.get("coins"),
                vs_currency=args.get("currency"),
            )
        except CryptoError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("price", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = []
        for row in result["prices"]:
            line = f"{_price_label(row)}: {_num(row['price'])} {row['currency'].upper()}"
            if "change_24h_pct" in row:
                line += f" · 24h {_pct(row['change_24h_pct'])}"
            if "market_cap" in row:
                line += f" · mcap {_num(row['market_cap'])}"
            lines.append(line)
        if result.get("note"):
            lines.append(str(result["note"]))
        lines.append(FOOTER)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "crypto markets",
        "List top crypto markets by market cap",
        arguments=(
            CliArgument("--currency", "Quote currency: cad|usd|eur|gbp (default cad)"),
            CliArgument(
                "--limit",
                f"Number of coins, 1-{MAX_MARKETS_LIMIT} (default {DEFAULT_MARKETS_LIMIT})",
                kind=int,
            ),
            CliArgument("--page", "Page of results, 1-10 (default 1)", kind=int),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def crypto_markets_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = markets(
                ctx.services,
                vs_currency=args.get("currency"),
                limit=args["limit"] if args.get("limit") is not None else DEFAULT_MARKETS_LIMIT,
                page=args["page"] if args.get("page") is not None else 1,
            )
        except CryptoError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("markets", exc)
        if args.get("json"):
            return CliResult(_json(result))
        lines = [
            f"Top markets in {result['currency'].upper()} "
            f"({result['count']} shown · page {args.get('page') if args.get('page') is not None else 1}):"
        ]
        for row in result["markets"]:
            line = f"  {('#' + str(row['rank'])) if 'rank' in row else '—':>4} "
            line += f"{row['id']} ({row['symbol']}) — {_num(row['price'])} {result['currency'].upper()}"
            bits = []
            if "change_24h_pct" in row:
                bits.append(f"24h {_pct(row['change_24h_pct'])}")
            if "market_cap" in row:
                bits.append(f"mcap {_num(row['market_cap'])}")
            if "volume_24h" in row:
                bits.append(f"vol {_num(row['volume_24h'])}")
            if bits:
                line += " · " + " · ".join(bits)
            lines.append(line)
        lines.append(FOOTER)
        return CliResult("\n".join(lines))

    @plugin.cli_command(
        "crypto detail",
        "Show a CoinGecko coin profile",
        arguments=(
            CliArgument("coin", "CoinGecko coin id (e.g. bitcoin)"),
            CliArgument("--currency", "Quote currency: cad|usd|eur|gbp (default cad)"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def crypto_detail_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = detail(
                ctx.services,
                coin=args.get("coin"),
                vs_currency=args.get("currency"),
            )
        except CryptoError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return _unexpected("detail", exc)
        if args.get("json"):
            return CliResult(_json(result))
        currency = result["currency"].upper()
        title = result["name"] or result["id"]
        if result.get("symbol"):
            title += f" ({result['symbol']})"
        lines = [f"{title} — id {result['id']}"]
        if "current_price" in result:
            line = f"Price: {_num(result['current_price'])} {currency}"
            if "rank" in result:
                line += f" · rank #{result['rank']}"
            if "market_cap" in result:
                line += f" · market cap {_num(result['market_cap'])} {currency}"
            lines.append(line)
        elif "rank" in result or "market_cap" in result:
            bits = []
            if "rank" in result:
                bits.append(f"rank #{result['rank']}")
            if "market_cap" in result:
                bits.append(f"market cap {_num(result['market_cap'])} {currency}")
            lines.append(" · ".join(bits))
        if "circulating_supply" in result:
            lines.append(f"Circulating supply: {_num(result['circulating_supply'])}")
        if "ath" in result or "atl" in result:
            bits = []
            if "ath" in result:
                bits.append(f"ATH {_num(result['ath'])} {currency}")
            if "atl" in result:
                bits.append(f"ATL {_num(result['atl'])} {currency}")
            lines.append(" · ".join(bits))
        if result.get("categories"):
            lines.append("Categories: " + ", ".join(result["categories"]))
        if result.get("homepage"):
            lines.append(f"Homepage: {result['homepage']}")
        if result.get("whitepaper"):
            lines.append(f"Whitepaper: {result['whitepaper']}")
        if result.get("description_short"):
            lines.append(f"Description: {result['description_short']}")
        if result.get("last_updated"):
            lines.append(f"Last updated: {result['last_updated']}")
        lines.append(FOOTER)
        return CliResult("\n".join(lines))
