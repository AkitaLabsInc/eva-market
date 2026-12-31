"""SQLite storage for the Portfolio plugin (one database per profile).

The database lives at ``<services.data_dir>/portfolio.db``.  Decimal values are
stored as exact text so SQLite's binary floating point never touches money
maths.  All statements are parameterised.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .portfolio_math import Account, Tx, account_from_row, plain, tx_from_row

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    currency TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    closed_at TEXT
);
CREATE TABLE IF NOT EXISTS transactions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL,
    date TEXT NOT NULL,
    type TEXT NOT NULL,
    symbol TEXT,
    asset_class TEXT,
    quantity TEXT,
    price TEXT,
    amount TEXT,
    currency TEXT NOT NULL,
    fees TEXT NOT NULL DEFAULT '0',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_transactions_account_date
    ON transactions(account_id, date, seq);
CREATE TABLE IF NOT EXISTS manual_prices (
    symbol TEXT NOT NULL,
    currency TEXT NOT NULL,
    price TEXT NOT NULL,
    as_of TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (symbol, currency)
);
CREATE TABLE IF NOT EXISTS quote_cache (
    symbol TEXT NOT NULL,
    currency TEXT NOT NULL,
    price TEXT NOT NULL,
    source TEXT NOT NULL,
    quoted_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (symbol, currency)
);
CREATE TABLE IF NOT EXISTS fx_cache (
    base TEXT NOT NULL,
    quote TEXT NOT NULL,
    date TEXT NOT NULL,
    effective_date TEXT,
    rate TEXT NOT NULL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (base, quote, date)
);
CREATE TABLE IF NOT EXISTS snapshots (
    date TEXT NOT NULL,
    base_currency TEXT NOT NULL,
    total_value TEXT NOT NULL,
    positions_value TEXT NOT NULL,
    cash_value TEXT NOT NULL,
    cost_basis TEXT NOT NULL,
    unrealized_pnl TEXT NOT NULL,
    realized_pnl TEXT NOT NULL,
    dividend_income_ytd TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    PRIMARY KEY (date, base_currency)
);
"""


class PortfolioDB:
    """Thin SQLite wrapper; one instance per tool/CLI call."""

    def __init__(self, services: Any) -> None:
        self.services = services
        self.data_dir = Path(services.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "portfolio.db"
        self.conn = sqlite3.connect(str(self.path), timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 5000")
        self.conn.execute("PRAGMA foreign_keys = ON")
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            self.conn.executescript(SCHEMA)
            self.conn.execute("PRAGMA user_version = 1")
            self.conn.commit()
        try:
            self.conn.execute("PRAGMA journal_mode = WAL")
            self.conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.DatabaseError:
            pass

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def __enter__(self) -> "PortfolioDB":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    # ── accounts ────────────────────────────────────────────────────────────

    def list_accounts(self, *, include_closed: bool = True) -> list[Account]:
        sql = "SELECT * FROM accounts"
        if not include_closed:
            sql += " WHERE closed_at IS NULL"
        sql += " ORDER BY name COLLATE NOCASE, id"
        return [account_from_row(row) for row in self.conn.execute(sql)]

    def find_account(self, identifier: Any) -> Account | None:
        """Resolve an account by id or exact (case-insensitive) name."""
        if identifier is None:
            return None
        text = str(identifier).strip()
        if not text:
            return None
        row = self.conn.execute("SELECT * FROM accounts WHERE id = ?", (text,)).fetchone()
        if row is not None:
            return account_from_row(row)
        folded = text.casefold()
        for account in self.list_accounts(include_closed=True):
            if account.name.casefold() == folded:
                return account
        # last resort: loose match (spaces / punctuation ignored)
        loose = "".join(ch for ch in folded if ch.isalnum())
        if loose:
            matches = [
                a for a in self.list_accounts(include_closed=True)
                if "".join(ch for ch in a.name.casefold() if ch.isalnum()) == loose
            ]
            if len(matches) == 1:
                return matches[0]
        return None

    def insert_account(
        self,
        *,
        account_id: str,
        name: str,
        kind: str,
        currency: str,
        notes: str,
        created_at: str,
    ) -> None:
        self.conn.execute(
            "INSERT INTO accounts (id, name, kind, currency, notes, created_at, closed_at)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL)",
            (account_id, name, kind, currency, notes, created_at),
        )

    def rename_account(self, account_id: str, name: str) -> None:
        self.conn.execute("UPDATE accounts SET name = ? WHERE id = ?", (name, account_id))

    def close_account(self, account_id: str, closed_at: str) -> None:
        self.conn.execute("UPDATE accounts SET closed_at = ? WHERE id = ?", (closed_at, account_id))

    # ── transactions ────────────────────────────────────────────────────────

    def list_transactions(
        self,
        *,
        account_id: str | None = None,
        symbol: str | None = None,
        tx_type: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if account_id:
            clauses.append("t.account_id = ?")
            params.append(account_id)
        if symbol:
            clauses.append("t.symbol = ?")
            params.append(symbol.upper())
        if tx_type:
            clauses.append("t.type = ?")
            params.append(tx_type)
        if since:
            clauses.append("t.date >= ?")
            params.append(since)
        if until:
            clauses.append("t.date <= ?")
            params.append(until)
        sql = (
            "SELECT t.*, a.name AS account_name FROM transactions t"
            " JOIN accounts a ON a.id = t.account_id"
        )
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY t.date, t.seq, t.id"
        if limit is not None:
            # keep the newest `limit` rows, still returned oldest-first
            sql = f"SELECT * FROM ({sql.replace('ORDER BY t.date, t.seq, t.id', 'ORDER BY t.date DESC, t.seq DESC, t.id DESC')} LIMIT ?)"
            params.append(limit)
            rows = self.conn.execute(sql, params).fetchall()
            return [dict(row) for row in reversed(rows)]
        return [dict(row) for row in self.conn.execute(sql, params)]

    def account_transactions(self, account_id: str) -> list[dict[str, Any]]:
        return self.list_transactions(account_id=account_id)

    def get_transaction(self, tx_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT t.*, a.name AS account_name FROM transactions t"
            " JOIN accounts a ON a.id = t.account_id WHERE t.id = ?",
            (tx_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def insert_transaction(self, record: dict[str, Any]) -> int:
        cursor = self.conn.execute(
            "INSERT INTO transactions"
            " (id, account_id, date, type, symbol, asset_class, quantity, price, amount, currency, fees, note, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record["id"],
                record["account_id"],
                record["date"],
                record["type"],
                record.get("symbol"),
                record.get("asset_class"),
                record.get("quantity"),
                record.get("price"),
                record.get("amount"),
                record["currency"],
                record.get("fees", "0"),
                record.get("note", ""),
                record["created_at"],
            ),
        )
        return int(cursor.lastrowid)

    def delete_transaction(self, tx_id: str) -> bool:
        cursor = self.conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
        return cursor.rowcount > 0

    def next_seq(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM transactions").fetchone()
        return int(row["m"]) + 1

    def transaction_txs(self, account_id: str | None = None) -> list[Tx]:
        rows = self.list_transactions(account_id=account_id) if account_id else self.list_transactions()
        return [tx_from_row(row) for row in rows]

    # ── manual prices ───────────────────────────────────────────────────────

    def set_manual_price(
        self, *, symbol: str, currency: str, price: str, as_of: str, updated_at: str
    ) -> None:
        self.conn.execute(
            "INSERT INTO manual_prices (symbol, currency, price, as_of, updated_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(symbol, currency) DO UPDATE SET"
            " price = excluded.price, as_of = excluded.as_of, updated_at = excluded.updated_at",
            (symbol, currency, price, as_of, updated_at),
        )

    def get_manual_price(self, symbol: str, currency: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM manual_prices WHERE symbol = ? AND currency = ?",
            (symbol.upper(), currency.upper()),
        ).fetchone()
        return dict(row) if row is not None else None

    def clear_manual_price(self, symbol: str, currency: str) -> bool:
        cursor = self.conn.execute(
            "DELETE FROM manual_prices WHERE symbol = ? AND currency = ?",
            (symbol.upper(), currency.upper()),
        )
        return cursor.rowcount > 0

    def list_manual_prices(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM manual_prices ORDER BY symbol, currency").fetchall()
        return [dict(row) for row in rows]

    # ── quote cache ─────────────────────────────────────────────────────────

    def get_quote_cache(self, symbol: str, currency: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM quote_cache WHERE symbol = ? AND currency = ?",
            (symbol.upper(), currency.upper()),
        ).fetchone()
        return dict(row) if row is not None else None

    def put_quote_cache(
        self,
        *,
        symbol: str,
        currency: str,
        price: str,
        source: str,
        quoted_at: str,
        fetched_at: str,
    ) -> None:
        self.conn.execute(
            "INSERT INTO quote_cache (symbol, currency, price, source, quoted_at, fetched_at)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(symbol, currency) DO UPDATE SET"
            " price = excluded.price, source = excluded.source,"
            " quoted_at = excluded.quoted_at, fetched_at = excluded.fetched_at",
            (symbol.upper(), currency.upper(), price, source, quoted_at, fetched_at),
        )

    # ── FX cache ────────────────────────────────────────────────────────────

    def get_fx_cache(self, base: str, quote: str, date_key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM fx_cache WHERE base = ? AND quote = ? AND date = ?",
            (base.upper(), quote.upper(), date_key),
        ).fetchone()
        return dict(row) if row is not None else None

    def put_fx_cache(
        self,
        *,
        base: str,
        quote: str,
        date_key: str,
        effective_date: str | None,
        rate: str,
        source: str,
        fetched_at: str,
    ) -> None:
        self.conn.execute(
            "INSERT INTO fx_cache (base, quote, date, effective_date, rate, source, fetched_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(base, quote, date) DO UPDATE SET"
            " effective_date = excluded.effective_date, rate = excluded.rate,"
            " source = excluded.source, fetched_at = excluded.fetched_at",
            (base.upper(), quote.upper(), date_key, effective_date, rate, source, fetched_at),
        )

    # ── snapshots ───────────────────────────────────────────────────────────

    def upsert_snapshot(self, row: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO snapshots"
            " (date, base_currency, total_value, positions_value, cash_value, cost_basis,"
            "  unrealized_pnl, realized_pnl, dividend_income_ytd, payload, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(date, base_currency) DO UPDATE SET"
            " total_value = excluded.total_value, positions_value = excluded.positions_value,"
            " cash_value = excluded.cash_value, cost_basis = excluded.cost_basis,"
            " unrealized_pnl = excluded.unrealized_pnl, realized_pnl = excluded.realized_pnl,"
            " dividend_income_ytd = excluded.dividend_income_ytd,"
            " payload = excluded.payload, created_at = excluded.created_at",
            (
                row["date"],
                row["base_currency"],
                row["total_value"],
                row["positions_value"],
                row["cash_value"],
                row["cost_basis"],
                row["unrealized_pnl"],
                row["realized_pnl"],
                row["dividend_income_ytd"],
                json.dumps(row.get("payload", {}), sort_keys=True),
                row["created_at"],
            ),
        )

    def get_snapshot(self, snapshot_date: str, base_currency: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM snapshots WHERE date = ? AND base_currency = ?",
            (snapshot_date, base_currency),
        ).fetchone()
        return self._snapshot_dict(row) if row is not None else None

    def list_snapshots(self, base_currency: str, limit: int = 90) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM snapshots WHERE base_currency = ? ORDER BY date DESC LIMIT ?",
            (base_currency, limit),
        ).fetchall()
        return [self._snapshot_dict(row) for row in reversed(rows)]

    @staticmethod
    def _snapshot_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        payload_raw = data.pop("payload", "{}") or "{}"
        try:
            payload = json.loads(payload_raw)
        except (ValueError, TypeError):
            payload = {}
        if isinstance(payload, dict):
            for key, value in payload.items():
                data.setdefault(key, value)
        return data


__all__ = ["PortfolioDB", "SCHEMA", "plain"]
