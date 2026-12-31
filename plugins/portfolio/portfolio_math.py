"""Pure ledger math for the Portfolio plugin.

Everything in this module is deterministic and side-effect free: Decimal money,
FIFO / ACB cost-basis lots, partial sells, fees, splits, transfers and the
trade-date FX conversion hooks.  No SQLite, no HTTP, no services.  I/O lives in
``portfolio_db``, ``portfolio_quotes`` and ``portfolio_api``.

Conventions
-----------
* All arithmetic uses :class:`decimal.Decimal`; values are rounded only when
  formatted for display (``fmt_money`` / ``fmt_qty`` / ``fmt_rate``).
* ``buy`` fees are added to the cost basis; ``sell`` fees reduce the proceeds.
* Dividends and interest are income, never a reduction of cost basis.
* ``split`` takes ``quantity`` as the ratio of new shares per old share
  (2 for a 2-for-1 split, 0.5 for a 1-for-2 reverse split).
* Transfers of securities (``transfer_in`` / ``transfer_out`` with a symbol)
  move lots at their existing cost basis and never realise a gain.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from typing import Any, Callable, Iterable, Mapping

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")

TX_TYPES = (
    "buy",
    "sell",
    "dividend",
    "interest",
    "deposit",
    "withdrawal",
    "fee",
    "transfer_in",
    "transfer_out",
    "split",
)

ACCOUNT_KINDS = ("brokerage", "retirement", "crypto", "cash", "other")
COST_BASIS_METHODS = ("fifo", "acb")

#: Quote currency suffixes that identify a crypto pair (``BTC-USD``).  A plain
#: equity class share such as ``BRK-B`` does not match, so it is still treated
#: as an equity.
CRYPTO_QUOTES = ("USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "USDT", "USDC", "BTC", "ETH")


class LedgerError(ValueError):
    """A transaction sequence that cannot be applied to the ledger."""


class InputError(ValueError):
    """Invalid user input (bad date, number, currency, symbol, ...)."""


# ── Decimal helpers ─────────────────────────────────────────────────────────


def to_decimal(value: Any, field: str = "value", *, allow_none: bool = False) -> Decimal | None:
    """Parse a JSON scalar or string into a finite Decimal."""
    if value is None:
        if allow_none:
            return None
        raise InputError(f"{field} is required")
    if isinstance(value, bool):
        raise InputError(f"{field} must be a number, not a boolean")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        result = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip().replace(",", "").replace(" ", "")
        if not text:
            if allow_none:
                return None
            raise InputError(f"{field} is required")
        try:
            result = Decimal(text)
        except InvalidOperation as exc:
            raise InputError(f"{field} is not a valid number: {value!r}") from exc
    else:
        raise InputError(f"{field} must be a number")
    if not result.is_finite():
        raise InputError(f"{field} must be a finite number")
    return result


def dot(value: Decimal) -> Decimal:
    """Round a value to display precision (cent)."""
    with localcontext() as ctx:
        ctx.prec = 60
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _quantize(value: Decimal, places: int) -> Decimal:
    exponent = Decimal(1).scaleb(-places)
    with localcontext() as ctx:
        ctx.prec = 60
        return value.quantize(exponent, rounding=ROUND_HALF_UP)


def fmt_money(value: Decimal | None) -> str:
    """Display a money amount: two decimals, half-up, plain decimal string."""
    if value is None:
        return "0.00"
    return f"{dot(value):.2f}"


def _fmt_trimmed(value: Decimal, places: int) -> str:
    rounded = _quantize(value, places)
    if rounded == 0:
        return "0"
    text = format(rounded.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def fmt_qty(value: Decimal | None) -> str:
    """Display a quantity: up to 10 decimals, trailing zeros trimmed."""
    if value is None:
        return "0"
    return _fmt_trimmed(value, 10)


def fmt_price(value: Decimal | None) -> str:
    """Display a price or FX rate: up to 10 decimals, trailing zeros trimmed."""
    if value is None:
        return "0"
    return _fmt_trimmed(value, 10)


def fmt_rate(value: Decimal | None) -> str:
    return fmt_price(value)


def fmt_pct(value: Decimal | None) -> str:
    """Display a percentage without the % sign."""
    if value is None:
        return "0.00"
    return f"{dot(value):.2f}"


def plain(value: Decimal | None) -> str:
    """Exact, unrounded decimal string for storage and export."""
    if value is None:
        return ""
    if value == 0:
        return "0"
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def iso_date(value: date) -> str:
    return value.isoformat()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return now_utc().replace(microsecond=0).isoformat()


def parse_iso_date(value: Any, field: str = "date") -> date:
    """Accept ``YYYY-MM-DD``, ISO datetimes, or a ``date``/``datetime``.

    Timezone-aware datetimes are converted to UTC before taking the date; naive
    datetimes are treated as UTC.
    """
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{field}: expected an ISO date such as 2026-12-31")
    text = value.strip()
    try:
        if len(text) == 10:
            return date.fromisoformat(text)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).date()
    except ValueError as exc:
        raise InputError(f"{field}: expected an ISO date such as 2026-12-31, got {value!r}") from exc


def parse_iso_datetime(value: Any, field: str = "as_of") -> datetime:
    """Accept an ISO date or datetime; date-only means midnight UTC."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{field}: expected an ISO date or datetime")
    text = value.strip()
    try:
        if len(text) == 10:
            d = date.fromisoformat(text)
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError as exc:
        raise InputError(f"{field}: expected an ISO date or datetime, got {value!r}") from exc


def normalize_currency(value: Any, field: str = "currency", *, required: bool = True) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise InputError(f"{field} is required (3-letter ISO code, e.g. USD)")
        return None
    if not isinstance(value, str):
        raise InputError(f"{field} must be a 3-letter currency code")
    code = value.strip().upper()
    if len(code) != 3 or not code.isalpha() or not code.isascii():
        raise InputError(f"{field} must be a 3-letter ISO code, got {value!r}")
    return code


def normalize_symbol(value: Any, *, required: bool = False) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise InputError("symbol is required for this transaction type")
        return None
    if not isinstance(value, str):
        raise InputError("symbol must be text")
    symbol = value.strip().upper()
    if not symbol:
        if required:
            raise InputError("symbol is required for this transaction type")
        return None
    if len(symbol) > 24 or any(ch.isspace() for ch in symbol):
        raise InputError(f"symbol is not valid: {value!r}")
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-^=_")
    if any(ch not in allowed for ch in symbol):
        raise InputError(f"symbol is not valid: {value!r} (use letters, digits, '.', '-', '^', '=')")
    return symbol


def is_crypto_symbol(symbol: str | None) -> bool:
    if not symbol or "-" not in symbol:
        return False
    quote = symbol.rsplit("-", 1)[1].upper()
    return quote in CRYPTO_QUOTES


def infer_asset_class(symbol: str | None, tx_type: str | None = None) -> str:
    if not symbol:
        return "cash" if tx_type in (None, "deposit", "withdrawal", "fee", "transfer_in", "transfer_out") else "cash"
    if is_crypto_symbol(symbol):
        return "crypto"
    return "equity"


# ── FX contract ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class FxRate:
    """A currency→base rate: one unit of ``currency`` is worth ``rate`` base units."""

    rate: Decimal
    source: str
    as_of: str | None = None
    fallback: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "rate": fmt_rate(self.rate),
            "source": self.source,
            "as_of": self.as_of,
            "fallback": self.fallback,
        }


FxProvider = Callable[[str, date | None], FxRate]


def same_currency_fx() -> FxRate:
    return FxRate(ONE, "same", None, False)


# ── Data model ──────────────────────────────────────────────────────────────


@dataclass
class Account:
    id: str
    name: str
    kind: str
    currency: str
    notes: str = ""
    created_at: str = ""
    closed_at: str | None = None


@dataclass
class Tx:
    id: str
    account_id: str
    date: date
    type: str
    symbol: str | None = None
    asset_class: str | None = None
    quantity: Decimal | None = None
    price: Decimal | None = None
    amount: Decimal | None = None
    currency: str = "USD"
    fees: Decimal = ZERO
    note: str = ""
    created_at: str = ""
    seq: int = 0


@dataclass
class Lot:
    lot_id: str
    date: str
    qty: Decimal
    cost_tx: Decimal
    cost_base: Decimal
    fx_rate: Decimal
    fx_source: str
    fx_fallback: bool = False

    @property
    def cost_per_share(self) -> Decimal:
        return self.cost_tx / self.qty if self.qty else ZERO


@dataclass
class Position:
    account_id: str
    symbol: str
    currency: str
    asset_class: str
    lots: list[Lot] = field(default_factory=list)

    def quantity(self) -> Decimal:
        total = ZERO
        for lot in self.lots:
            total += lot.qty
        return total

    def cost_tx(self) -> Decimal:
        total = ZERO
        for lot in self.lots:
            total += lot.cost_tx
        return total

    def cost_base(self) -> Decimal:
        total = ZERO
        for lot in self.lots:
            total += lot.cost_base
        return total


@dataclass
class IncomeEvent:
    account_id: str
    date: date
    type: str
    symbol: str | None
    currency: str
    amount: Decimal
    amount_base: Decimal
    fx_rate: Decimal
    fx_source: str
    fx_fallback: bool = False


@dataclass
class LedgerResult:
    positions: dict[tuple[str, str, str], Position] = field(default_factory=dict)
    realized: dict[tuple[str, str, str], tuple[Decimal, Decimal]] = field(default_factory=dict)
    cash: dict[str, dict[str, Decimal]] = field(default_factory=dict)
    income: list[IncomeEvent] = field(default_factory=list)
    fee_events: list[IncomeEvent] = field(default_factory=list)
    fees_total_base: Decimal = ZERO
    fx_fallbacks: list[dict[str, Any]] = field(default_factory=list)


def tx_from_row(row: Mapping[str, Any]) -> Tx:
    """Build a :class:`Tx` from a stored DB row (Decimals are stored as text)."""
    raw_date = row["date"]
    tx_date = raw_date if isinstance(raw_date, date) else date.fromisoformat(str(raw_date)[:10])
    return Tx(
        id=str(row["id"]),
        account_id=str(row["account_id"]),
        date=tx_date,
        type=str(row["type"]),
        symbol=row["symbol"] or None,
        asset_class=row["asset_class"] or None,
        quantity=to_decimal(row["quantity"], "quantity", allow_none=True),
        price=to_decimal(row["price"], "price", allow_none=True),
        amount=to_decimal(row["amount"], "amount", allow_none=True),
        currency=str(row["currency"]),
        fees=to_decimal(row["fees"] if row["fees"] not in (None, "") else "0", "fees") or ZERO,
        note=str(row["note"] or ""),
        created_at=str(row["created_at"] or ""),
        seq=int(row["seq"]) if "seq" in row.keys() and row["seq"] is not None else 0,
    )


def account_from_row(row: Mapping[str, Any]) -> Account:
    return Account(
        id=str(row["id"]),
        name=str(row["name"]),
        kind=str(row["kind"]),
        currency=str(row["currency"]),
        notes=str(row["notes"] or ""),
        created_at=str(row["created_at"] or ""),
        closed_at=row["closed_at"] or None,
    )


# ── Replay engine ───────────────────────────────────────────────────────────


def _default_fx(base: str) -> FxProvider:
    def rate(currency: str, on_date: date | None) -> FxRate:
        if currency == base:
            return same_currency_fx()
        return FxRate(ONE, "unavailable", None, True)

    return rate


def replay(
    transactions: Iterable[Tx],
    accounts: Iterable[Account] | None = None,
    *,
    method: str = "fifo",
    base: str = "USD",
    fx: FxProvider | None = None,
) -> LedgerResult:
    """Apply transactions chronologically (date, then insertion seq) to the ledger."""
    if method not in COST_BASIS_METHODS:
        raise LedgerError(f"unknown cost basis method: {method!r}")
    base = base.upper()
    fx = fx or _default_fx(base)
    result = LedgerResult()
    seen_fallbacks: set[tuple[str, str, str]] = set()

    def rate_for(currency: str, on_date: date | None) -> FxRate:
        if currency == base:
            return same_currency_fx()
        quote = fx(currency, on_date)
        if on_date is not None and quote.fallback:
            key = (currency, on_date.isoformat(), quote.source)
            if key not in seen_fallbacks:
                seen_fallbacks.add(key)
                result.fx_fallbacks.append(
                    {
                        "currency": currency,
                        "date": on_date.isoformat(),
                        "rate": fmt_rate(quote.rate),
                        "source": quote.source,
                    }
                )
        return quote

    def cash_delta(account_id: str, currency: str, delta: Decimal) -> None:
        bucket = result.cash.setdefault(account_id, {})
        bucket[currency] = bucket.get(currency, ZERO) + delta

    def ensure_position(tx: Tx) -> Position:
        assert tx.symbol
        key = (tx.account_id, tx.symbol, tx.currency)
        pos = result.positions.get(key)
        if pos is None:
            pos = Position(
                account_id=tx.account_id,
                symbol=tx.symbol,
                currency=tx.currency,
                asset_class=tx.asset_class or infer_asset_class(tx.symbol, tx.type),
            )
            result.positions[key] = pos
        elif tx.asset_class:
            pos.asset_class = tx.asset_class
        return pos

    def add_lot(pos: Position, tx: Tx, qty: Decimal, cost_tx: Decimal, cost_base: Decimal, fxr: FxRate, when: date) -> None:
        when_iso = when.isoformat()
        same = pos.currency == base
        if method == "acb":
            if pos.lots:
                pool = pos.lots[0]
                pool.qty += qty
                pool.cost_tx += cost_tx
                pool.cost_base += cost_base
                if when_iso < pool.date:
                    pool.date = when_iso
                pool.fx_rate = (pool.cost_base / pool.cost_tx) if pool.cost_tx != 0 else ZERO
                if same:
                    pool.fx_source = "same"
                    pool.fx_fallback = False
                else:
                    pool.fx_source = "acb-weighted"
                    pool.fx_fallback = pool.fx_fallback or fxr.fallback
            else:
                pos.lots.append(
                    Lot(
                        lot_id="acb-pool",
                        date=when_iso,
                        qty=qty,
                        cost_tx=cost_tx,
                        cost_base=cost_base,
                        fx_rate=ONE if same else fxr.rate,
                        fx_source="same" if same else fxr.source,
                        fx_fallback=False if same else fxr.fallback,
                    )
                )
        else:
            pos.lots.append(
                Lot(
                    lot_id=tx.id,
                    date=when_iso,
                    qty=qty,
                    cost_tx=cost_tx,
                    cost_base=cost_base,
                    fx_rate=ONE if same else fxr.rate,
                    fx_source="same" if same else fxr.source,
                    fx_fallback=False if same else fxr.fallback,
                )
            )

    def remove_lots(pos: Position, qty: Decimal, context: str) -> tuple[Decimal, Decimal]:
        available = pos.quantity()
        if qty > available:
            raise LedgerError(
                f"{context}: cannot remove {fmt_qty(qty)} {pos.symbol} — only {fmt_qty(available)} held"
            )
        if qty <= 0:
            raise LedgerError(f"{context}: quantity to remove must be positive")
        removed_tx = ZERO
        removed_base = ZERO
        if method == "acb":
            pool = pos.lots[0]
            if qty == pool.qty:
                removed_tx, removed_base = pool.cost_tx, pool.cost_base
                pool.qty = ZERO
                pool.cost_tx = ZERO
                pool.cost_base = ZERO
            else:
                removed_tx = pool.cost_tx * qty / pool.qty
                removed_base = pool.cost_base * qty / pool.qty
                pool.qty -= qty
                pool.cost_tx -= removed_tx
                pool.cost_base -= removed_base
            pos.lots = [lot for lot in pos.lots if lot.qty > 0]
            return removed_tx, removed_base
        remaining = qty
        while remaining > 0:
            lot = pos.lots[0]
            take = remaining if remaining <= lot.qty else lot.qty
            if take == lot.qty:
                chunk_tx, chunk_base = lot.cost_tx, lot.cost_base
                lot.qty = ZERO
                lot.cost_tx = ZERO
                lot.cost_base = ZERO
            else:
                chunk_tx = lot.cost_tx * take / lot.qty
                chunk_base = lot.cost_base * take / lot.qty
                lot.qty -= take
                lot.cost_tx -= chunk_tx
                lot.cost_base -= chunk_base
            removed_tx += chunk_tx
            removed_base += chunk_base
            remaining -= take
            if lot.qty <= 0:
                pos.lots.pop(0)
        return removed_tx, removed_base

    ordered = sorted(transactions, key=lambda t: (t.date, t.seq, t.id))
    for tx in ordered:
        context = f"{tx.type} on {tx.date.isoformat()} in account {tx.account_id}"
        fees = tx.fees or ZERO
        if fees < 0:
            raise LedgerError(f"{context}: fees cannot be negative")

        if tx.type in ("buy", "sell"):
            if not tx.symbol:
                raise LedgerError(f"{context}: symbol is required")
            if tx.quantity is None or tx.quantity <= 0:
                raise LedgerError(f"{context}: quantity must be positive")
            if tx.price is None or tx.price < 0:
                raise LedgerError(f"{context}: price must be zero or positive")
            gross = tx.quantity * tx.price
            if tx.type == "buy":
                fxr = rate_for(tx.currency, tx.date)
                cost_tx = gross + fees
                cost_base = cost_tx * fxr.rate
                pos = ensure_position(tx)
                add_lot(pos, tx, tx.quantity, cost_tx, cost_base, fxr, tx.date)
                cash_delta(tx.account_id, tx.currency, -cost_tx)
            else:
                key = (tx.account_id, tx.symbol, tx.currency)
                pos = result.positions.get(key)
                if pos is None:
                    raise LedgerError(
                        f"{context}: cannot sell {fmt_qty(tx.quantity)} {tx.symbol} — no position is held"
                    )
                removed_tx, removed_base = remove_lots(pos, tx.quantity, f"{context} ({tx.symbol})")
                fxr = rate_for(tx.currency, tx.date)
                proceeds_tx = gross - fees
                proceeds_base = proceeds_tx * fxr.rate
                realized_pair = result.realized.get(key, (ZERO, ZERO))
                result.realized[key] = (
                    realized_pair[0] + (proceeds_tx - removed_tx),
                    realized_pair[1] + (proceeds_base - removed_base),
                )
                cash_delta(tx.account_id, tx.currency, proceeds_tx)
                if not pos.lots:
                    del result.positions[key]
            continue

        if tx.type in ("dividend", "interest"):
            if tx.amount is None:
                raise LedgerError(f"{context}: amount is required")
            if tx.amount < 0:
                raise LedgerError(f"{context}: amount cannot be negative")
            fxr = rate_for(tx.currency, tx.date)
            amount_base = tx.amount * fxr.rate
            cash_delta(tx.account_id, tx.currency, tx.amount)
            result.income.append(
                IncomeEvent(
                    account_id=tx.account_id,
                    date=tx.date,
                    type=tx.type,
                    symbol=tx.symbol,
                    currency=tx.currency,
                    amount=tx.amount,
                    amount_base=amount_base,
                    fx_rate=fxr.rate,
                    fx_source=fxr.source,
                    fx_fallback=fxr.fallback,
                )
            )
            continue

        if tx.type == "fee":
            if tx.amount is None:
                raise LedgerError(f"{context}: amount is required")
            if tx.amount < 0:
                raise LedgerError(f"{context}: amount cannot be negative")
            fxr = rate_for(tx.currency, tx.date)
            amount_base = tx.amount * fxr.rate
            cash_delta(tx.account_id, tx.currency, -tx.amount)
            result.fee_events.append(
                IncomeEvent(
                    account_id=tx.account_id,
                    date=tx.date,
                    type="fee",
                    symbol=tx.symbol,
                    currency=tx.currency,
                    amount=tx.amount,
                    amount_base=amount_base,
                    fx_rate=fxr.rate,
                    fx_source=fxr.source,
                    fx_fallback=fxr.fallback,
                )
            )
            result.fees_total_base += amount_base
            continue

        if tx.type in ("deposit", "withdrawal"):
            if tx.amount is None:
                raise LedgerError(f"{context}: amount is required")
            if tx.amount < 0:
                raise LedgerError(f"{context}: amount cannot be negative")
            cash_delta(tx.account_id, tx.currency, tx.amount if tx.type == "deposit" else -tx.amount)
            continue

        if tx.type in ("transfer_in", "transfer_out"):
            if tx.symbol:
                if tx.quantity is None or tx.quantity <= 0:
                    raise LedgerError(f"{context}: quantity must be positive for a security transfer")
                price = tx.price if tx.price is not None else ZERO
                if price < 0:
                    raise LedgerError(f"{context}: price cannot be negative")
                gross = tx.quantity * price
                if tx.type == "transfer_in":
                    fxr = rate_for(tx.currency, tx.date)
                    cost_tx = gross + fees
                    cost_base = cost_tx * fxr.rate
                    pos = ensure_position(tx)
                    add_lot(pos, tx, tx.quantity, cost_tx, cost_base, fxr, tx.date)
                else:
                    key = (tx.account_id, tx.symbol, tx.currency)
                    pos = result.positions.get(key)
                    if pos is None:
                        raise LedgerError(
                            f"{context}: cannot transfer out {fmt_qty(tx.quantity)} {tx.symbol} — no position is held"
                        )
                    remove_lots(pos, tx.quantity, f"{context} ({tx.symbol})")
                    if not pos.lots:
                        del result.positions[key]
                continue
            if tx.amount is None:
                raise LedgerError(f"{context}: amount is required for a cash transfer")
            if tx.amount < 0:
                raise LedgerError(f"{context}: amount cannot be negative")
            cash_delta(tx.account_id, tx.currency, tx.amount if tx.type == "transfer_in" else -tx.amount)
            continue

        if tx.type == "split":
            if not tx.symbol:
                raise LedgerError(f"{context}: symbol is required for a split")
            if tx.quantity is None or tx.quantity <= 0:
                raise LedgerError(f"{context}: quantity is required for a split (the ratio, e.g. 2 for 2-for-1)")
            ratio = tx.quantity
            targets = [
                pos
                for pos in result.positions.values()
                if pos.account_id == tx.account_id and pos.symbol == tx.symbol
            ]
            if not targets:
                raise LedgerError(f"{context}: no open {tx.symbol} position to split")
            for pos in targets:
                if tx.asset_class:
                    pos.asset_class = tx.asset_class
                for lot in pos.lots:
                    lot.qty = lot.qty * ratio
            continue

        raise LedgerError(f"{context}: unsupported transaction type {tx.type!r}")

    return result


def account_cash_is_empty(result: LedgerResult, account_id: str) -> bool:
    bucket = result.cash.get(account_id, {})
    return all(amount == 0 for amount in bucket.values())


def account_has_positions(result: LedgerResult, account_id: str) -> bool:
    return any(pos.account_id == account_id and pos.quantity() > 0 for pos in result.positions.values())
