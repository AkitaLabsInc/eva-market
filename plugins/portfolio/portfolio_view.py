"""Valuation, allocation and output shaping for the Portfolio plugin.

``build_valuation`` turns a :class:`~portfolio_math.LedgerResult` plus a price
resolver and current FX rates into per-position values in the base currency.
``holdings_dict`` and ``summary_dict`` are the JSON shapes the tools return.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Callable

from .portfolio_math import (
    HUNDRED,
    ZERO,
    Account,
    FxRate,
    LedgerResult,
    fmt_money,
    fmt_pct,
    fmt_price,
    fmt_qty,
    fmt_rate,
    iso_now,
)

PriceFor = Callable[[str, str, str, Decimal], Any]
FxNow = Callable[[str], FxRate]


@dataclass
class PositionValue:
    account_id: str
    account_name: str
    account_kind: str
    symbol: str
    asset_class: str
    currency: str
    quantity: Decimal
    avg_cost: Decimal
    avg_cost_base: Decimal
    cost_basis_local: Decimal
    cost_basis: Decimal
    price: Decimal
    price_base: Decimal
    market_value_local: Decimal
    market_value: Decimal
    unrealized: Decimal
    unrealized_pct: Decimal | None
    realized: Decimal
    realized_local: Decimal
    pct_of_portfolio: Decimal = ZERO
    priced_by: str = ""
    priced_at: str = ""
    stale: bool = False
    stale_reason: str = ""
    fx_rate: Decimal = Decimal("1")
    fx_source: str = "same"
    fx_as_of: str | None = None
    fx_fallback: bool = False
    lots: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CashValue:
    account_id: str
    account_name: str
    currency: str
    amount: Decimal
    amount_base: Decimal
    fx_rate: Decimal
    fx_source: str
    fx_as_of: str | None
    fx_fallback: bool
    pct_of_portfolio: Decimal = ZERO


@dataclass
class Valuation:
    base_currency: str
    method: str
    priced_at: str
    positions: list[PositionValue]
    cash: list[CashValue]
    fx_rates: dict[str, dict[str, Any]]
    fx_source: str
    fx_fallbacks: list[dict[str, Any]]
    warnings: list[str]
    accounts: list[Account]
    ledger: LedgerResult
    positions_value: Decimal
    cash_value: Decimal
    total_value: Decimal
    cost_basis_total: Decimal
    unrealized_total: Decimal
    realized_total: Decimal
    stale: bool = False
    stale_positions: int = 0
    cost_priced: int = 0


def _fx_warning(currency: str, base: str, quote: FxRate, when: str) -> str:
    if when == "current":
        return (
            f"{currency}→{base} current FX unavailable ({quote.source}); "
            f"amounts converted at rate {fmt_rate(quote.rate)}"
        )
    return (
        f"{currency}→{base} FX for {when} unavailable ({quote.source}); "
        f"used rate {fmt_rate(quote.rate)}"
    )


def build_valuation(
    ledger: LedgerResult,
    accounts: list[Account],
    *,
    base_currency: str,
    method: str,
    price_for: PriceFor,
    fx_now: FxNow,
    priced_at: str | None = None,
) -> Valuation:
    base = base_currency.upper()
    acct_map = {account.id: account for account in accounts}
    fx_rates: dict[str, dict[str, Any]] = {
        base: {"rate": "1", "source": "same", "as_of": None, "fallback": False}
    }
    fx_fallbacks: list[dict[str, Any]] = list(ledger.fx_fallbacks)
    warnings: list[str] = []
    seen_warnings: set[str] = set()

    def note(message: str) -> None:
        if message not in seen_warnings:
            seen_warnings.add(message)
            warnings.append(message)

    def current_fx(currency: str) -> FxRate:
        quote = fx_now(currency)
        entry = quote.as_dict()
        fx_rates[currency] = entry
        if quote.fallback and currency != base:
            fb = {
                "currency": currency,
                "date": "current",
                "rate": fmt_rate(quote.rate),
                "source": quote.source,
            }
            if fb not in fx_fallbacks:
                fx_fallbacks.append(fb)
            note(_fx_warning(currency, base, quote, "current"))
        return quote

    for fb in ledger.fx_fallbacks:
        note(_fx_warning(str(fb["currency"]), base, FxRate(Decimal(fb["rate"]), str(fb["source"])), str(fb["date"])))

    positions: list[PositionValue] = []
    for key in sorted(
        ledger.positions.keys(),
        key=lambda k: (
            (acct_map[k[0]].name.casefold() if k[0] in acct_map else k[0]),
            k[1],
            k[2],
        ),
    ):
        pos = ledger.positions[key]
        qty = pos.quantity()
        if qty <= 0:
            continue
        account = acct_map.get(pos.account_id)
        account_name = account.name if account else pos.account_id
        account_kind = account.kind if account else "other"
        cost_local = pos.cost_tx()
        cost_base = pos.cost_base()
        avg_cost = cost_local / qty if qty else ZERO
        avg_cost_base = cost_base / qty if qty else ZERO
        quote = price_for(pos.symbol, pos.currency, pos.asset_class, avg_cost)
        fxr = current_fx(pos.currency)
        price = quote.price
        price_base = price * fxr.rate
        market_local = qty * price
        market_value = market_local * fxr.rate
        unrealized = market_value - cost_base
        unrealized_pct = (unrealized / cost_base * HUNDRED) if cost_base > 0 else None
        realized_pair = ledger.realized.get(key, (ZERO, ZERO))
        lots = []
        for lot in pos.lots:
            lots.append(
                {
                    "lot_id": lot.lot_id,
                    "date": lot.date,
                    "quantity": fmt_qty(lot.qty),
                    "cost_per_share": fmt_price(lot.cost_per_share),
                    "cost_per_share_base": fmt_price((lot.cost_base / lot.qty) if lot.qty else ZERO),
                    "cost_basis": fmt_money(lot.cost_tx),
                    "cost_basis_base": fmt_money(lot.cost_base),
                    "fx_rate": fmt_rate(lot.fx_rate),
                    "fx_source": lot.fx_source,
                    "fx_fallback": lot.fx_fallback,
                }
            )
        positions.append(
            PositionValue(
                account_id=pos.account_id,
                account_name=account_name,
                account_kind=account_kind,
                symbol=pos.symbol,
                asset_class=pos.asset_class or "other",
                currency=pos.currency,
                quantity=qty,
                avg_cost=avg_cost,
                avg_cost_base=avg_cost_base,
                cost_basis_local=cost_local,
                cost_basis=cost_base,
                price=price,
                price_base=price_base,
                market_value_local=market_local,
                market_value=market_value,
                unrealized=unrealized,
                unrealized_pct=unrealized_pct,
                realized=realized_pair[1],
                realized_local=realized_pair[0],
                priced_by=quote.priced_by,
                priced_at=quote.priced_at,
                stale=bool(quote.stale),
                stale_reason=str(getattr(quote, "stale_reason", "") or ""),
                fx_rate=fxr.rate,
                fx_source=fxr.source,
                fx_as_of=fxr.as_of,
                fx_fallback=fxr.fallback,
                lots=lots,
            )
        )

    cash: list[CashValue] = []
    for account in sorted(accounts, key=lambda a: a.name.casefold()):
        bucket = ledger.cash.get(account.id, {})
        for currency in sorted(bucket.keys()):
            amount = bucket[currency]
            if amount == 0:
                continue
            fxr = current_fx(currency)
            amount_base = amount * fxr.rate
            cash.append(
                CashValue(
                    account_id=account.id,
                    account_name=account.name,
                    currency=currency,
                    amount=amount,
                    amount_base=amount_base,
                    fx_rate=fxr.rate,
                    fx_source=fxr.source,
                    fx_as_of=fxr.as_of,
                    fx_fallback=fxr.fallback,
                )
            )

    positions_value = sum((p.market_value for p in positions), ZERO)
    cash_value = sum((c.amount_base for c in cash), ZERO)
    total_value = positions_value + cash_value
    cost_basis_total = sum((p.cost_basis for p in positions), ZERO)
    unrealized_total = sum((p.unrealized for p in positions), ZERO)
    realized_total = sum((pair[1] for pair in ledger.realized.values()), ZERO)

    for p in positions:
        p.pct_of_portfolio = (p.market_value / total_value * HUNDRED) if total_value > 0 else ZERO
    for c in cash:
        c.pct_of_portfolio = (c.amount_base / total_value * HUNDRED) if total_value > 0 else ZERO

    stale_positions = sum(1 for p in positions if p.stale)
    cost_priced = sum(1 for p in positions if p.priced_by == "cost")
    if cost_priced:
        note(f"{cost_priced} position(s) priced at cost basis (no market quote or manual price)")
    if stale_positions:
        note(f"{stale_positions} position(s) use stale or estimated prices — see each row's priced_by/stale_reason")

    foreign_sources = sorted(
        {fx_rates[cur]["source"] for cur in fx_rates if cur != base and fx_rates[cur]["source"] not in ("same",)}
    )
    fx_source = "+".join(foreign_sources) if foreign_sources else "same"

    stamp = priced_at or iso_now()
    return Valuation(
        base_currency=base,
        method=method,
        priced_at=stamp,
        positions=positions,
        cash=cash,
        fx_rates=fx_rates,
        fx_source=fx_source,
        fx_fallbacks=fx_fallbacks,
        warnings=warnings,
        accounts=list(accounts),
        ledger=ledger,
        positions_value=positions_value,
        cash_value=cash_value,
        total_value=total_value,
        cost_basis_total=cost_basis_total,
        unrealized_total=unrealized_total,
        realized_total=realized_total,
        stale=stale_positions > 0,
        stale_positions=stale_positions,
        cost_priced=cost_priced,
    )


def _valuation_header(v: Valuation) -> dict[str, Any]:
    return {
        "base_currency": v.base_currency,
        "cost_basis_method": v.method,
        "priced_at": v.priced_at,
        "fx_rates": v.fx_rates,
        "fx_source": v.fx_source,
        "fx_fallbacks": v.fx_fallbacks,
        "stale": v.stale,
        "stale_positions": v.stale_positions,
        "priced_by_cost": v.cost_priced,
        "warnings": v.warnings,
    }


def holdings_dict(v: Valuation, *, account_label: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = _valuation_header(v)
    out["account"] = account_label
    out["totals"] = {
        "positions_value": fmt_money(v.positions_value),
        "cash_value": fmt_money(v.cash_value),
        "total_value": fmt_money(v.total_value),
        "cost_basis": fmt_money(v.cost_basis_total),
        "unrealized_pnl": fmt_money(v.unrealized_total),
        "unrealized_pnl_pct": fmt_pct(
            (v.unrealized_total / v.cost_basis_total * HUNDRED) if v.cost_basis_total > 0 else None
        ),
        "realized_pnl": fmt_money(v.realized_total),
    }
    rows = []
    for p in v.positions:
        rows.append(
            {
                "account": p.account_name,
                "account_id": p.account_id,
                "symbol": p.symbol,
                "asset_class": p.asset_class,
                "currency": p.currency,
                "quantity": fmt_qty(p.quantity),
                "avg_cost": fmt_price(p.avg_cost),
                "avg_cost_base": fmt_price(p.avg_cost_base),
                "cost_basis": fmt_money(p.cost_basis),
                "cost_basis_local": fmt_money(p.cost_basis_local),
                "market_price": fmt_price(p.price),
                "market_price_base": fmt_price(p.price_base),
                "market_value": fmt_money(p.market_value),
                "market_value_local": fmt_money(p.market_value_local),
                "unrealized_pnl": fmt_money(p.unrealized),
                "unrealized_pnl_pct": fmt_pct(p.unrealized_pct),
                "realized_pnl": fmt_money(p.realized),
                "realized_pnl_local": fmt_money(p.realized_local),
                "pct_of_portfolio": fmt_pct(p.pct_of_portfolio),
                "priced_by": p.priced_by,
                "priced_at": p.priced_at,
                "stale": p.stale,
                "stale_reason": p.stale_reason,
                "fx_rate": fmt_rate(p.fx_rate),
                "fx_source": p.fx_source,
                "fx_as_of": p.fx_as_of,
                "fx_fallback": p.fx_fallback,
                "lots": p.lots,
            }
        )
    out["positions"] = rows
    out["cash"] = [
        {
            "account": c.account_name,
            "account_id": c.account_id,
            "currency": c.currency,
            "amount": fmt_money(c.amount),
            "amount_base": fmt_money(c.amount_base),
            "pct_of_portfolio": fmt_pct(c.pct_of_portfolio),
            "fx_rate": fmt_rate(c.fx_rate),
            "fx_source": c.fx_source,
            "fx_as_of": c.fx_as_of,
            "fx_fallback": c.fx_fallback,
        }
        for c in v.cash
    ]
    return out


def _ytd_income(v: Valuation, today: date) -> tuple[Decimal, Decimal]:
    dividends = ZERO
    interest = ZERO
    for event in v.ledger.income:
        if event.date.year != today.year:
            continue
        if event.type == "dividend":
            dividends += event.amount_base
        elif event.type == "interest":
            interest += event.amount_base
    return dividends, interest


def summary_dict(v: Valuation, today: date) -> dict[str, Any]:
    out: dict[str, Any] = _valuation_header(v)
    dividends_ytd, interest_ytd = _ytd_income(v, today)
    out.update(
        {
            "total_value": fmt_money(v.total_value),
            "positions_value": fmt_money(v.positions_value),
            "cash_value": fmt_money(v.cash_value),
            "cost_basis": fmt_money(v.cost_basis_total),
            "unrealized_pnl": fmt_money(v.unrealized_total),
            "unrealized_pnl_pct": fmt_pct(
                (v.unrealized_total / v.cost_basis_total * HUNDRED) if v.cost_basis_total > 0 else None
            ),
            "realized_pnl": fmt_money(v.realized_total),
            "dividend_income_ytd": fmt_money(dividends_ytd),
            "interest_income_ytd": fmt_money(interest_ytd),
            "income_ytd": fmt_money(dividends_ytd + interest_ytd),
            "fees_total": fmt_money(v.ledger.fees_total_base),
            "positions_count": len(v.positions),
        }
    )

    account_rows = []
    for account in sorted(v.accounts, key=lambda a: a.name.casefold()):
        pos_value = sum((p.market_value for p in v.positions if p.account_id == account.id), ZERO)
        cash_amount = sum((c.amount_base for c in v.cash if c.account_id == account.id), ZERO)
        realized = sum(
            (pair[1] for key, pair in v.ledger.realized.items() if key[0] == account.id),
            ZERO,
        )
        div_ytd = sum(
            (
                event.amount_base
                for event in v.ledger.income
                if event.account_id == account.id
                and event.type == "dividend"
                and event.date.year == today.year
            ),
            ZERO,
        )
        account_rows.append(
            {
                "id": account.id,
                "name": account.name,
                "kind": account.kind,
                "currency": account.currency,
                "closed": bool(account.closed_at),
                "positions_value": fmt_money(pos_value),
                "cash_value": fmt_money(cash_amount),
                "total_value": fmt_money(pos_value + cash_amount),
                "realized_pnl": fmt_money(realized),
                "dividend_income_ytd": fmt_money(div_ytd),
            }
        )
    out["accounts"] = account_rows

    # allocation by asset class, with cash as its own bucket
    buckets: dict[str, dict[str, Decimal]] = {}
    for p in v.positions:
        bucket = buckets.setdefault(p.asset_class, {"value": ZERO, "cost": ZERO, "unrealized": ZERO})
        bucket["value"] += p.market_value
        bucket["cost"] += p.cost_basis
        bucket["unrealized"] += p.unrealized
    if v.cash_value != 0 or not buckets:
        bucket = buckets.setdefault("cash", {"value": ZERO, "cost": ZERO, "unrealized": ZERO})
        bucket["value"] += v.cash_value
        bucket["cost"] += v.cash_value
    allocation = []
    for name in sorted(buckets.keys(), key=lambda k: (-buckets[k]["value"], k)):
        bucket = buckets[name]
        allocation.append(
            {
                "asset_class": name,
                "market_value": fmt_money(bucket["value"]),
                "cost_basis": fmt_money(bucket["cost"]),
                "unrealized_pnl": fmt_money(bucket["unrealized"]),
                "pct": fmt_pct((bucket["value"] / v.total_value * HUNDRED) if v.total_value > 0 else ZERO),
            }
        )
    out["allocation"] = allocation

    # totals by currency (positions converted to base + cash)
    currencies: dict[str, dict[str, Decimal]] = {}
    for p in v.positions:
        row = currencies.setdefault(p.currency, {"positions": ZERO, "cash": ZERO})
        row["positions"] += p.market_value
    for c in v.cash:
        row = currencies.setdefault(c.currency, {"positions": ZERO, "cash": ZERO})
        row["cash"] += c.amount_base
    by_currency = []
    for cur in sorted(currencies.keys(), key=lambda k: (-(currencies[k]["positions"] + currencies[k]["cash"]), k)):
        row = currencies[cur]
        total = row["positions"] + row["cash"]
        by_currency.append(
            {
                "currency": cur,
                "positions_value": fmt_money(row["positions"]),
                "cash_value": fmt_money(row["cash"]),
                "total_value": fmt_money(total),
                "pct": fmt_pct((total / v.total_value * HUNDRED) if v.total_value > 0 else ZERO),
            }
        )
    out["by_currency"] = by_currency

    symbols: dict[tuple[str, str], dict[str, Any]] = {}
    for p in v.positions:
        key = (p.symbol, p.currency)
        row = symbols.get(key)
        if row is None:
            symbols[key] = {
                "symbol": p.symbol,
                "currency": p.currency,
                "asset_class": p.asset_class,
                "quantity": p.quantity,
                "market_value": p.market_value,
            }
        else:
            row["quantity"] += p.quantity
            row["market_value"] += p.market_value
    ranked = sorted(symbols.values(), key=lambda r: (-r["market_value"], r["symbol"], r["currency"]))
    out["top_symbols"] = [
        {
            "symbol": row["symbol"],
            "currency": row["currency"],
            "asset_class": row["asset_class"],
            "quantity": fmt_qty(row["quantity"]),
            "market_value": fmt_money(row["market_value"]),
            "pct": fmt_pct((row["market_value"] / v.total_value * HUNDRED) if v.total_value > 0 else ZERO),
        }
        for row in ranked[:10]
    ]

    out["cash_balances"] = [
        {
            "account": c.account_name,
            "account_id": c.account_id,
            "currency": c.currency,
            "amount": fmt_money(c.amount),
            "amount_base": fmt_money(c.amount_base),
        }
        for c in v.cash
    ]
    out["income"] = {
        "dividend_ytd": fmt_money(dividends_ytd),
        "interest_ytd": fmt_money(interest_ytd),
        "total_ytd": fmt_money(dividends_ytd + interest_ytd),
    }
    return out


def snapshot_row(v: Valuation, today: date, *, created_at: str | None = None) -> dict[str, Any]:
    dividends_ytd, _ = _ytd_income(v, today)
    return {
        "date": today.isoformat(),
        "base_currency": v.base_currency,
        "total_value": fmt_money(v.total_value),
        "positions_value": fmt_money(v.positions_value),
        "cash_value": fmt_money(v.cash_value),
        "cost_basis": fmt_money(v.cost_basis_total),
        "unrealized_pnl": fmt_money(v.unrealized_total),
        "realized_pnl": fmt_money(v.realized_total),
        "dividend_income_ytd": fmt_money(dividends_ytd),
        "payload": {
            "positions_count": len(v.positions),
            "stale": v.stale,
            "stale_positions": v.stale_positions,
            "priced_by_cost": v.cost_priced,
            "fx_source": v.fx_source,
            "cost_basis_method": v.method,
            "priced_at": v.priced_at,
        },
        "created_at": created_at or iso_now(),
    }


__all__ = [
    "PositionValue",
    "CashValue",
    "Valuation",
    "build_valuation",
    "holdings_dict",
    "summary_dict",
    "snapshot_row",
]
