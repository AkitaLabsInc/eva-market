"""Portfolio for Eva — a local-first investment portfolio ledger.

Everything is stored in one SQLite database under this plugin's data directory
(``portfolio.db``): accounts, transactions, manual prices, quote/FX caches and
daily net-worth snapshots.  Six tools (toolset ``portfolio``) and the
``eva portfolio`` CLI cover accounts, transactions, holdings with FIFO or ACB
cost-basis lots, valuation, P&L, allocation, income, CSV import/export and
net-worth history.

Market quotes are optional: a manual price always wins, then keyed providers
(Finnhub, Twelve Data, FMP, Alpha Vantage), the keyless Coinbase Exchange
ticker for crypto and Frankfurter/ECB for FX, then the SQLite quote cache, the
last manual price, or the cost basis — every row states which one was used.
"""

from __future__ import annotations

from typing import Literal

from hermes_sdk import Plugin, ToolCall, ToolError, ToolParams
from pydantic import Field

from . import portfolio_api as _api
from . import portfolio_csv as _csv
from .portfolio_cli import _register_commands
from .portfolio_math import InputError, LedgerError

plugin = Plugin()
_register_commands(plugin)

TOOLSET = "portfolio"

TX_TYPE_LITERAL = Literal[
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
]
ACCOUNT_KIND_LITERAL = Literal["brokerage", "retirement", "crypto", "cash", "other"]
NUMBER = str | float | int | None


class AccountsParams(ToolParams, extra="ignore"):
    action: Literal["list", "add", "rename", "close"] = Field(
        description="list accounts; add a new account; rename an account; close an account"
    )
    id: str | None = Field(default=None, description="Account id (for rename/close; alternative to name)")
    name: str | None = Field(default=None, description="Account name (for add/rename/close, matched case-insensitively)")
    new_name: str | None = Field(default=None, description="For rename: the new account name")
    kind: ACCOUNT_KIND_LITERAL | None = Field(default=None, description="For add: brokerage|retirement|crypto|cash|other")
    currency: str | None = Field(default=None, description="For add: 3-letter currency code (default: base_currency setting)")
    notes: str | None = Field(default=None, description="For add: free-text notes")
    include_closed: bool = Field(default=False, description="For list: also show closed accounts")
    force: bool = Field(default=False, description="For close: close even if positions or cash remain")


class TransactionsParams(ToolParams, extra="ignore"):
    action: Literal["list", "add", "delete", "import_csv", "export_csv"] = Field(
        description="list transactions; add one; delete by id (edit = delete + add); import_csv; export_csv"
    )
    id: str | None = Field(default=None, description="For delete: transaction id")
    account: str | None = Field(
        default=None,
        description="Account id or name (required for add; optional filter for list/export_csv; fallback account for CSV rows without an account column)",
    )
    date: str | None = Field(default=None, description="For add: ISO date YYYY-MM-DD (or ISO datetime, converted to UTC date)")
    type: TX_TYPE_LITERAL | None = Field(
        default=None,
        description="For add: buy|sell|dividend|interest|deposit|withdrawal|fee|transfer_in|transfer_out|split",
    )
    symbol: str | None = Field(default=None, description="Ticker, e.g. AAPL or BTC-USD (required for buy/sell/split; optional for income)")
    asset_class: str | None = Field(default=None, description="Asset class label, e.g. equity, etf, bond, crypto, real_estate (inferred when omitted)")
    quantity: NUMBER = Field(
        default=None,
        description="For buy/sell/transfer with symbol: number of shares/units. For split: the ratio (2 = 2-for-1, 0.5 = 1-for-2 reverse).",
    )
    price: NUMBER = Field(default=None, description="For buy/sell: unit price in the transaction currency (or derive it from amount ÷ quantity)")
    amount: NUMBER = Field(default=None, description="Cash amount (gross trade value, dividend/interest/fee/deposit/withdrawal amount); for buy/sell with no price, price = amount ÷ quantity")
    currency: str | None = Field(default=None, description="3-letter transaction currency (default: the account's currency)")
    fees: NUMBER = Field(default=None, description="Commission/fees: added to buy cost basis, subtracted from sell proceeds (default 0)")
    note: str | None = Field(default=None, description="Free-text note/description")
    since: str | None = Field(default=None, description="For list/export_csv: earliest date (inclusive, ISO)")
    until: str | None = Field(default=None, description="For list/export_csv: latest date (inclusive, ISO)")
    limit: int | None = Field(default=None, description="For list: maximum newest transactions to return (default 500, max 5000)")
    path: str | None = Field(default=None, description="For import_csv/export_csv: filesystem path to the CSV file")
    dry_run: bool = Field(
        default=True,
        description="For import_csv: true (default) returns the parsed preview without writing; pass false to commit.",
    )
    mapping: dict[str, str] | None = Field(
        default=None,
        description="For import_csv: optional canonical field → CSV column name overrides, e.g. {\"date\": \"Trade Date\", \"fee\": \"Commission\"}",
    )
    create_accounts: bool = Field(
        default=True,
        description="For import_csv: create unknown accounts named in the CSV (kind brokerage, currency from the row or base setting); false aborts on unknown accounts",
    )


class HoldingsParams(ToolParams, extra="ignore"):
    account: str | None = Field(default=None, description="Limit to one account (id or name)")
    base_currency: str | None = Field(default=None, description="Reporting currency (default: base_currency setting)")
    auto_snapshot: bool | None = Field(
        default=None,
        description="Record today's net-worth snapshot once per day after a full-portfolio holdings call (default: auto_snapshot setting)",
    )


class SummaryParams(ToolParams, extra="ignore"):
    base_currency: str | None = Field(default=None, description="Reporting currency (default: base_currency setting)")


class HistoryParams(ToolParams, extra="ignore"):
    limit: int = Field(default=90, description="How many most-recent daily snapshots to return (1-1000)")
    base_currency: str | None = Field(default=None, description="Reporting currency (default: base_currency setting)")
    snapshot: bool = Field(default=False, description="Record today's snapshot first, then return the history")


class PriceParams(ToolParams, extra="ignore"):
    symbol: str = Field(description="Ticker symbol, e.g. AAPL or BTC-USD")
    price: NUMBER = Field(default=None, description="Manual unit price in the position currency (omit only with clear=true)")
    as_of: str | None = Field(default=None, description="Price date/time (ISO); default now")
    currency: str | None = Field(default=None, description="Currency of the price (default: base_currency setting; must match the position's currency)")
    clear: bool = Field(default=False, description="Remove the manual price and resume provider/cost pricing")


def _guard(fn, services, args):
    try:
        return fn(services, args)
    except (_api.PortfolioError, InputError, LedgerError, _csv.CsvError) as exc:
        return ToolError(str(exc))
    except Exception as exc:  # pragma: no cover - defensive
        return ToolError(f"portfolio failed: {type(exc).__name__}: {exc}")


# ── tools ───────────────────────────────────────────────────────────────────


@plugin.tool(toolset=TOOLSET, emoji="🏦", summary="Manage portfolio accounts")
def portfolio_accounts(ctx: ToolCall, args: AccountsParams) -> object:
    """List, add, rename or close investment accounts in the local portfolio ledger.

    Accounts have an id, name, kind (brokerage|retirement|crypto|cash|other), currency and
    notes.  Actions: list (add include_closed=true to see closed accounts), add (name, kind,
    currency optional defaulting to base_currency, notes), rename (id or name + new_name),
    close (id or name; refuses while positions or cash remain unless force=true).  Use the
    returned account id or name in portfolio_transactions.  All data stays in the local
    SQLite database under the plugin data directory.
    """
    return _guard(_api.accounts, ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="🧾", summary="Add, list, delete or import/export portfolio transactions")
def portfolio_transactions(ctx: ToolCall, args: TransactionsParams) -> object:
    """Record and query transactions in the local portfolio ledger.

    Actions:
    - list: filter by account, symbol, type, since, until; returns newest `limit` (default 500).
    - add: requires account, date (ISO), type and the type's fields:
      buy/sell need symbol, quantity > 0, and price (or amount). `fees` are added to the buy
      cost basis and subtracted from sell proceeds. dividend/interest need amount (income, never
      a cost-basis reduction). deposit/withdrawal/fee need amount. transfer_in/transfer_out move
      securities when symbol+quantity are given (at price, default 0; no realised gain) or cash
      when only amount is given. split uses quantity as the ratio (2 = 2-for-1, 0.5 = 1-for-2)
      and scales every open lot's quantity and per-share cost proportionally. `currency`
      defaults to the account currency; `asset_class` is inferred when omitted.
    - delete: by id. Edit a transaction by deleting it and adding the corrected one.
    - import_csv: path + cols auto-detected from a header row with common aliases (date,
      account, type/action, symbol/ticker, quantity/shares, price, amount, fee/commission,
      currency, description/note, asset class). dry_run=true (default) parses, validates and
      returns a preview without writing; pass dry_run=false to commit. mapping overrides
      columns; account is used for rows without an account column; create_accounts (default
      true) creates unknown accounts named in the CSV. The file is read only after the host
      read policy allows it.
    - export_csv: path + optional account/since/until; writes a generic CSV after the host
      write policy allows it.

    Amounts are stored as exact decimals; every type accepts note. Invalid rows report the
    CSV line and reason.
    """
    return _guard(_api.transactions, ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="📈", summary="Portfolio positions, lots, valuation and P&L")
def portfolio_holdings(ctx: ToolCall, args: HoldingsParams) -> object:
    """Value open positions with cost-basis lots, market prices and unrealized/realized P&L.

    Optionally filter to one account and choose the reporting base_currency (default: plugin
    setting).  Each position row carries quantity, avg_cost (position currency), cost_basis
    (base currency), market_price, market_value, unrealized_pnl + %, realized_pnl to date,
    pct_of_portfolio, priced_by (manual | provider | cache fallback | cost) with priced_at and
    stale flags, the FX rate/source used, and lots detail: FIFO lots by default, or a single
    ACB pool when cost_basis_method=acb.  Cash balances are listed separately.  Top-level
    fields state base_currency, fx_rates with sources, priced_at, stale/stale_positions,
    priced_by_cost and warnings.  Prices come from a manual override (portfolio_price), then
    optional provider keys / keyless Coinbase crypto / SQLite cache, then cost basis — a
    missing quote never breaks valuation.  A full-portfolio call also records today's
    net-worth snapshot once per day when auto_snapshot is on (default).
    """
    return _guard(_api.holdings, ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="📊", summary="Portfolio totals, allocation and income summary")
def portfolio_summary(ctx: ToolCall, args: SummaryParams) -> object:
    """Summarise the whole portfolio in base_currency (default: plugin setting).

    Returns total/positions/cash values, cost basis, unrealized and realized P&L, dividend and
    interest income year-to-date (UTC), fees, totals by account, allocation by asset class
    (cash is a bucket) with percentages, totals by currency, the top 10 symbols by market
    value, and every cash balance.  The same valuation metadata as portfolio_holdings is
    included: base_currency, fx_rates with source and fallback flags, priced_at, stale flags
    and warnings.
    """
    return _guard(_api.summary, ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="🗓️", summary="Daily net-worth history and snapshots")
def portfolio_history(ctx: ToolCall, args: HistoryParams) -> object:
    """Return daily net-worth snapshots, oldest first, limited to the most recent `limit` days.

    Snapshots are recorded once per day per base currency by portfolio_holdings (when
    auto_snapshot is on), by `eva portfolio snapshot`, or here with snapshot=true, which
    records today's value before listing.  Each snapshot has date, base_currency, total_value,
    positions_value, cash_value, cost_basis, unrealized_pnl, realized_pnl, dividend_income_ytd
    and flags (stale, priced_by_cost, positions_count, priced_at, fx_source).
    """
    return _guard(_api.history, ctx.services, args.model_dump(exclude_none=True))


@plugin.tool(toolset=TOOLSET, emoji="🏷️", summary="Set or clear a manual portfolio price")
def portfolio_price(ctx: ToolCall, args: PriceParams) -> object:
    """Set a manual unit price for a symbol (overrides provider quotes) or clear it.

    price is in the position's currency (optional currency defaults to the plugin
    base_currency; pass the position currency when it differs).  as_of is an optional ISO date
    or datetime (default now) recorded as priced_at.  Pass clear=true to remove the manual
    price and resume provider/cost pricing.  Manual prices are stored locally in SQLite; use
    this when no provider key covers an asset.
    """
    return _guard(_api.price, ctx.services, args.model_dump(exclude_none=True))


__all__ = ["plugin"]
