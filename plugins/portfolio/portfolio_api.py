"""Tool handler logic for the Portfolio plugin.

The ``@plugin.tool`` wrappers in ``__init__`` validate model arguments and call
these functions with ``ctx.services``.  Each function opens the profile's
SQLite ledger, does its work and returns a JSON-serialisable dict (or raises a
:class:`PortfolioError`, which the wrapper turns into ``ToolError``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path
from typing import Any, Mapping

from . import portfolio_csv as _csv
from .portfolio_db import PortfolioDB
from .portfolio_math import (
    ACCOUNT_KINDS,
    COST_BASIS_METHODS,
    TX_TYPES,
    ZERO,
    Account,
    InputError,
    LedgerError,
    Tx,
    account_cash_is_empty,
    account_has_positions,
    fmt_money,
    fmt_price,
    fmt_qty,
    infer_asset_class,
    iso_now,
    normalize_currency,
    normalize_symbol,
    now_utc,
    parse_iso_date,
    parse_iso_datetime,
    plain,
    replay,
    same_currency_fx,
    to_decimal,
    tx_from_row,
)
from .portfolio_quotes import FxService, QuoteResolver
from .portfolio_view import (
    Valuation,
    build_valuation,
    holdings_dict,
    snapshot_row,
    summary_dict,
)

DEFAULT_QUOTE_TTL = 900
MAX_CSV_BYTES = 10 * 1024 * 1024
MAX_TX_LIST = 500


class PortfolioError(ValueError):
    """A user-facing error from a portfolio operation."""


@dataclass(frozen=True)
class Config:
    base_currency: str
    cost_basis_method: str
    quote_cache_ttl_seconds: int
    auto_snapshot: bool


def _get_setting(services: Any, key: str, default: Any) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def load_config(services: Any) -> Config:
    base_raw = _get_setting(services, "base_currency", "USD")
    try:
        base = normalize_currency(str(base_raw or "USD")) or "USD"
    except InputError:
        base = "USD"
    method_raw = str(_get_setting(services, "cost_basis_method", "fifo") or "fifo").strip().lower()
    method = method_raw if method_raw in COST_BASIS_METHODS else "fifo"
    ttl_raw = _get_setting(services, "quote_cache_ttl_seconds", DEFAULT_QUOTE_TTL)
    try:
        ttl = max(0, int(ttl_raw))
    except (TypeError, ValueError):
        ttl = DEFAULT_QUOTE_TTL
    auto = _as_bool(_get_setting(services, "auto_snapshot", True), True)
    return Config(base, method, ttl, auto)


def _base_for(args: Mapping[str, Any], cfg: Config) -> str:
    value = args.get("base_currency")
    if value is None or (isinstance(value, str) and not value.strip()):
        return cfg.base_currency
    try:
        return normalize_currency(value, "base_currency") or cfg.base_currency
    except InputError as exc:
        raise PortfolioError(str(exc)) from exc


def _new_id(prefix: str, exists: Any) -> str:
    for _ in range(20):
        candidate = f"{prefix}_{uuid.uuid4().hex[:10]}"
        if not exists(candidate):
            return candidate
    raise PortfolioError("could not allocate a unique id")


def _clean_text(value: Any, field: str, *, max_len: int = 2000) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PortfolioError(f"{field} must be text")
    text = value.strip()
    if len(text) > max_len:
        raise PortfolioError(f"{field} is too long (max {max_len} characters)")
    return text


def _round10(value: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 60
        return value.quantize(Decimal("0.0000000001"), rounding=ROUND_HALF_UP)


def _account_dict(account: Account) -> dict[str, Any]:
    return {
        "id": account.id,
        "name": account.name,
        "kind": account.kind,
        "currency": account.currency,
        "notes": account.notes,
        "closed": bool(account.closed_at),
        "created_at": account.created_at,
        "closed_at": account.closed_at,
    }


def _dec_out(value: Any, kind: str = "money") -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        number = Decimal(str(value))
    except Exception:
        return str(value)
    if kind == "qty":
        return fmt_qty(number)
    if kind == "price":
        return fmt_price(number)
    return fmt_money(number)


def _tx_out(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "account": row.get("account_name") or row.get("account") or "",
        "account_id": row.get("account_id") or "",
        "date": row["date"],
        "type": row["type"],
        "symbol": row.get("symbol") or None,
        "asset_class": row.get("asset_class") or None,
        "quantity": _dec_out(row.get("quantity"), "qty"),
        "price": _dec_out(row.get("price"), "price"),
        "amount": _dec_out(row.get("amount"), "money"),
        "currency": row["currency"],
        "fees": fmt_money(Decimal(str(row.get("fees") or "0"))),
        "note": row.get("note") or "",
        "created_at": row.get("created_at") or "",
    }


def _tx_export_row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "account": row.get("account_name") or "",
        "date": row["date"],
        "type": row["type"],
        "symbol": row.get("symbol") or "",
        "asset_class": row.get("asset_class") or "",
        "quantity": row.get("quantity") or "",
        "price": row.get("price") or "",
        "amount": row.get("amount") or "",
        "currency": row["currency"],
        "fees": row.get("fees") or "0",
        "note": row.get("note") or "",
    }


# ── accounts ────────────────────────────────────────────────────────────────


def accounts(services: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    action = args.get("action")
    cfg = load_config(services)
    with PortfolioDB(services) as db:
        if action == "list":
            rows = db.list_accounts(include_closed=bool(args.get("include_closed")))
            return {"accounts": [_account_dict(a) for a in rows], "count": len(rows)}

        if action == "add":
            name = _clean_text(args.get("name"), "name", max_len=80)
            if not name:
                raise PortfolioError("name is required to add an account")
            kind = str(args.get("kind") or "").strip().lower()
            if kind not in ACCOUNT_KINDS:
                raise PortfolioError(f"kind must be one of: {', '.join(ACCOUNT_KINDS)}")
            try:
                currency = normalize_currency(args.get("currency") or cfg.base_currency, "currency") or cfg.base_currency
            except InputError as exc:
                raise PortfolioError(str(exc)) from exc
            notes = _clean_text(args.get("notes"), "notes")
            existing = db.list_accounts(include_closed=True)
            if any(a.closed_at is None and a.name.casefold() == name.casefold() for a in existing):
                raise PortfolioError(f"an open account named {name!r} already exists")
            account_id = _new_id("acc", lambda c: any(a.id == c for a in existing))
            created = iso_now()
            db.insert_account(
                account_id=account_id,
                name=name,
                kind=kind,
                currency=currency,
                notes=notes,
                created_at=created,
            )
            db.commit()
            return {
                "account": _account_dict(
                    Account(account_id, name, kind, currency, notes, created, None)
                )
            }

        if action == "rename":
            identifier = args.get("id") or args.get("name")
            if not identifier:
                raise PortfolioError("id or name is required to rename an account")
            account = db.find_account(identifier)
            if account is None:
                raise PortfolioError(f"account not found: {identifier!r}")
            new_name = _clean_text(args.get("new_name"), "new_name", max_len=80)
            if not new_name:
                raise PortfolioError("new_name is required")
            others = db.list_accounts(include_closed=True)
            if any(
                a.id != account.id and a.closed_at is None and a.name.casefold() == new_name.casefold()
                for a in others
            ):
                raise PortfolioError(f"an open account named {new_name!r} already exists")
            db.rename_account(account.id, new_name)
            db.commit()
            account.name = new_name
            return {"account": _account_dict(account), "renamed": True}

        if action == "close":
            identifier = args.get("id") or args.get("name")
            if not identifier:
                raise PortfolioError("id or name is required to close an account")
            account = db.find_account(identifier)
            if account is None:
                raise PortfolioError(f"account not found: {identifier!r}")
            if account.closed_at:
                return {"account": _account_dict(account), "already_closed": True}
            force = bool(args.get("force"))
            if not force:
                txs = db.transaction_txs(account.id)
                result = replay(
                    txs,
                    [account],
                    method=cfg.cost_basis_method,
                    base=cfg.base_currency,
                    fx=lambda currency, when: same_currency_fx(),
                )
                problems = []
                if account_has_positions(result, account.id):
                    problems.append("open positions")
                if not account_cash_is_empty(result, account.id):
                    problems.append("a non-zero cash balance")
                if problems:
                    raise PortfolioError(
                        f"account {account.name!r} still has {' and '.join(problems)}; "
                        "move or record them out first, or pass force=true to close anyway"
                    )
            closed_at = iso_now()
            db.close_account(account.id, closed_at)
            db.commit()
            account.closed_at = closed_at
            return {"account": _account_dict(account), "closed": True}

    raise PortfolioError(f"unknown accounts action: {action!r} (use list|add|rename|close)")


# ── transaction normalisation ───────────────────────────────────────────────


def prepare_transaction(account: Account, values: Mapping[str, Any], cfg: Config) -> dict[str, Any]:
    """Validate and normalise transaction fields into a storable record."""
    tx_type = str(values.get("type") or "").strip().lower()
    if tx_type not in TX_TYPES:
        raise PortfolioError(f"type must be one of: {', '.join(TX_TYPES)}")
    try:
        tx_date = parse_iso_date(values.get("date"), "date")
        currency = normalize_currency(values.get("currency") or account.currency, "currency") or account.currency
        symbol = normalize_symbol(values.get("symbol"), required=tx_type in ("buy", "sell", "split"))
        raw_class = values.get("asset_class")
        asset_class = str(raw_class).strip().lower() if raw_class not in (None, "") else None
        qty = to_decimal(values.get("quantity"), "quantity", allow_none=True)
        price = to_decimal(values.get("price"), "price", allow_none=True)
        amount = to_decimal(values.get("amount"), "amount", allow_none=True)
        fees = to_decimal(values.get("fees"), "fees", allow_none=True) or ZERO
    except InputError as exc:
        raise PortfolioError(str(exc)) from exc

    for label, number in (("quantity", qty), ("price", price), ("amount", amount), ("fees", fees)):
        if number is not None and number < 0:
            raise PortfolioError(f"{label} cannot be negative")

    if asset_class is None and tx_type != "split":
        asset_class = infer_asset_class(symbol, tx_type)

    if tx_type in ("buy", "sell"):
        if symbol is None:
            raise PortfolioError(f"{tx_type} requires a symbol")
        if qty is None or qty <= 0:
            raise PortfolioError(f"{tx_type} requires a positive quantity")
        if price is None and amount is None:
            raise PortfolioError(f"{tx_type} requires a price or an amount")
        if price is None:
            assert amount is not None
            price = _round10(amount / qty)
        amount = qty * price
    elif tx_type in ("dividend", "interest"):
        if amount is None and qty is not None and price is not None:
            amount = qty * price
        if amount is None:
            raise PortfolioError(f"{tx_type} requires an amount (or quantity and price)")
    elif tx_type == "fee":
        if amount is None:
            raise PortfolioError("fee requires an amount")
        qty = None
        price = None
    elif tx_type in ("deposit", "withdrawal"):
        if amount is None:
            raise PortfolioError(f"{tx_type} requires an amount")
        qty = None
        price = None
    elif tx_type in ("transfer_in", "transfer_out"):
        if symbol is not None:
            if qty is None or qty <= 0:
                raise PortfolioError(f"{tx_type} with a symbol requires a positive quantity")
            if price is None:
                if amount is not None:
                    price = _round10(amount / qty)
                else:
                    price = ZERO
            amount = qty * price
            if tx_type == "transfer_out":
                fees = ZERO
        else:
            if amount is None:
                raise PortfolioError(f"{tx_type} without a symbol requires a cash amount")
            qty = None
            price = None
            fees = ZERO
    elif tx_type == "split":
        if symbol is None:
            raise PortfolioError("split requires a symbol")
        if qty is None or qty <= 0:
            raise PortfolioError("split requires quantity = the split ratio (e.g. 2 for a 2-for-1 split)")
        price = None
        amount = None
        fees = ZERO

    if tx_type in ("buy", "sell") and price is not None and price < 0:
        raise PortfolioError("price cannot be negative")

    record = {
        "id": _new_id("tx", lambda c: False),
        "account_id": account.id,
        "date": tx_date.isoformat(),
        "type": tx_type,
        "symbol": symbol,
        "asset_class": asset_class,
        "quantity": plain(qty),
        "price": plain(price),
        "amount": plain(amount),
        "currency": currency,
        "fees": plain(fees or ZERO),
        "note": _clean_text(values.get("note"), "note"),
        "created_at": iso_now(),
    }
    if record["quantity"] == "":
        record["quantity"] = None
    if record["price"] == "":
        record["price"] = None
    if record["amount"] == "":
        record["amount"] = None
    if record["fees"] == "":
        record["fees"] = "0"
    return record


def _validate_records(db: PortfolioDB, records: list[dict[str, Any]], cfg: Config) -> list[dict[str, Any]]:
    """Replay each candidate against its account history; return row errors (with 'line' if present)."""
    errors: list[dict[str, Any]] = []
    work: dict[str, list[Tx]] = {}
    next_seq = db.next_seq()
    accounts = {a.id: a for a in db.list_accounts(include_closed=True)}
    for record in records:
        account_id = record["account_id"]
        if account_id not in work:
            work[account_id] = db.transaction_txs(account_id)
        seq = next_seq
        next_seq += 1
        record["seq"] = seq
        candidate = tx_from_row(record)
        account = accounts.get(account_id)
        trial = work[account_id] + [candidate]
        try:
            replay(
                trial,
                [account] if account else [],
                method=cfg.cost_basis_method,
                base=cfg.base_currency,
                fx=lambda currency, when: same_currency_fx(),
            )
        except LedgerError as exc:
            entry: dict[str, Any] = {"error": str(exc)}
            if "_line" in record:
                entry["line"] = record["_line"]
            errors.append(entry)
            continue
        work[account_id].append(candidate)
    return errors


def _tx_params_from_values(values: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "date": values.get("date"),
        "type": values.get("type"),
        "symbol": values.get("symbol"),
        "asset_class": values.get("asset_class"),
        "quantity": values.get("quantity"),
        "price": values.get("price"),
        "amount": values.get("amount"),
        "currency": values.get("currency"),
        "fees": values.get("fees"),
        "note": values.get("note"),
    }


# ── holdings / summary / valuation ──────────────────────────────────────────


def _compute_valuation(
    db: PortfolioDB,
    services: Any,
    cfg: Config,
    base: str,
    method: str,
    account_filter: Any = None,
) -> tuple[Valuation, Account | None]:
    accounts = db.list_accounts(include_closed=True)
    selected = accounts
    chosen: Account | None = None
    if account_filter not in (None, ""):
        chosen = db.find_account(account_filter)
        if chosen is None:
            raise PortfolioError(f"account not found: {account_filter!r}")
        selected = [chosen]
    txs: list[Tx] = []
    for account in selected:
        txs.extend(db.transaction_txs(account.id))
    fx_service = FxService(services, db, base, cfg.quote_cache_ttl_seconds)
    ledger = replay(
        txs,
        selected,
        method=method,
        base=base,
        fx=fx_service.rate,
    )
    resolver = QuoteResolver(services, db, base, cfg.quote_cache_ttl_seconds)
    valuation = build_valuation(
        ledger,
        selected,
        base_currency=base,
        method=method,
        price_for=resolver.resolve,
        fx_now=lambda currency: fx_service.rate(currency, None),
    )
    return valuation, chosen


def _record_snapshot(db: PortfolioDB, valuation: Valuation) -> str:
    today = now_utc().date()
    row = snapshot_row(valuation, today)
    db.upsert_snapshot(row)
    db.commit()
    return today.isoformat()


def holdings(services: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    cfg = load_config(services)
    base = _base_for(args, cfg)
    method = cfg.cost_basis_method
    with PortfolioDB(services) as db:
        valuation, chosen = _compute_valuation(
            db, services, cfg, base, method, args.get("account")
        )
        out = holdings_dict(valuation, account_label=chosen.name if chosen else None)
        auto = args.get("auto_snapshot")
        if auto is None:
            auto = cfg.auto_snapshot
        # A filtered holdings view must never overwrite the whole-portfolio snapshot.
        if bool(auto) and chosen is None:
            out["snapshot_recorded"] = _record_snapshot(db, valuation)
        else:
            out["snapshot_recorded"] = None
    return out


def summary(services: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    cfg = load_config(services)
    base = _base_for(args, cfg)
    with PortfolioDB(services) as db:
        valuation, _ = _compute_valuation(db, services, cfg, base, cfg.cost_basis_method)
        return summary_dict(valuation, now_utc().date())


def history(services: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    cfg = load_config(services)
    base = _base_for(args, cfg)
    raw_limit = args.get("limit")
    try:
        limit = int(raw_limit) if raw_limit is not None else 90
    except (TypeError, ValueError):
        raise PortfolioError("limit must be an integer") from None
    limit = max(1, min(limit, 1000))
    with PortfolioDB(services) as db:
        if bool(args.get("snapshot")):
            valuation, _ = _compute_valuation(db, services, cfg, base, cfg.cost_basis_method)
            _record_snapshot(db, valuation)
        rows = db.list_snapshots(base, limit)
    return {"base_currency": base, "count": len(rows), "snapshots": rows}


def price(services: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    cfg = load_config(services)
    try:
        symbol = normalize_symbol(args.get("symbol"), required=True)
        currency = normalize_currency(args.get("currency") or cfg.base_currency, "currency") or cfg.base_currency
    except InputError as exc:
        raise PortfolioError(str(exc)) from exc
    assert symbol is not None and currency is not None
    with PortfolioDB(services) as db:
        if args.get("clear"):
            deleted = db.clear_manual_price(symbol, currency)
            db.commit()
            return {
                "symbol": symbol,
                "currency": currency,
                "cleared": deleted,
                "manual": False,
            }
        if args.get("price") is None:
            raise PortfolioError("price is required (or pass clear=true to remove a manual price)")
        try:
            value = to_decimal(args.get("price"), "price")
        except InputError as exc:
            raise PortfolioError(str(exc)) from exc
        assert value is not None
        if value < 0:
            raise PortfolioError("price cannot be negative")
        if args.get("as_of") is not None:
            try:
                as_of_dt = parse_iso_datetime(args.get("as_of"), "as_of")
            except InputError as exc:
                raise PortfolioError(str(exc)) from exc
        else:
            as_of_dt = now_utc()
        as_of = as_of_dt.replace(microsecond=0).isoformat()
        updated_at = iso_now()
        db.set_manual_price(
            symbol=symbol,
            currency=currency,
            price=plain(value),
            as_of=as_of,
            updated_at=updated_at,
        )
        db.commit()
        return {
            "symbol": symbol,
            "currency": currency,
            "price": fmt_price(value),
            "as_of": as_of,
            "updated_at": updated_at,
            "manual": True,
            "note": "manual prices override provider quotes for this symbol/currency; pass clear=true to resume provider pricing",
        }


# ── transactions ────────────────────────────────────────────────────────────


def transactions(services: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    action = args.get("action")
    cfg = load_config(services)
    with PortfolioDB(services) as db:
        if action == "list":
            account_id = None
            if args.get("account") not in (None, ""):
                acct = db.find_account(args.get("account"))
                if acct is None:
                    raise PortfolioError(f"account not found: {args.get('account')!r}")
                account_id = acct.id
            tx_type = args.get("type")
            if tx_type not in (None, ""):
                tx_type = str(tx_type).strip().lower()
                if tx_type not in TX_TYPES:
                    raise PortfolioError(f"type must be one of: {', '.join(TX_TYPES)}")
            else:
                tx_type = None
            try:
                symbol = normalize_symbol(args.get("symbol"))
                since = parse_iso_date(args.get("since"), "since").isoformat() if args.get("since") else None
                until = parse_iso_date(args.get("until"), "until").isoformat() if args.get("until") else None
            except InputError as exc:
                raise PortfolioError(str(exc)) from exc
            raw_limit = args.get("limit")
            try:
                limit = int(raw_limit) if raw_limit is not None else 500
            except (TypeError, ValueError):
                raise PortfolioError("limit must be an integer") from None
            limit = max(1, min(limit, 5000))
            rows = db.list_transactions(
                account_id=account_id,
                symbol=symbol,
                tx_type=tx_type,
                since=since,
                until=until,
                limit=limit,
            )
            return {"transactions": [_tx_out(row) for row in rows], "count": len(rows)}

        if action == "add":
            identifier = args.get("account")
            if identifier in (None, ""):
                raise PortfolioError("account is required to add a transaction")
            account = db.find_account(identifier)
            if account is None:
                raise PortfolioError(f"account not found: {identifier!r}")
            if account.closed_at:
                raise PortfolioError(f"account {account.name!r} is closed; reopen is not supported — use another account")
            record = prepare_transaction(account, _tx_params_from_values(args), cfg)
            existing_ids = {row["id"] for row in db.list_transactions(account_id=account.id)}
            record["id"] = _new_id("tx", lambda c: c in existing_ids or db.get_transaction(c) is not None)
            errors = _validate_records(db, [record], cfg)
            if errors:
                raise PortfolioError(errors[0]["error"])
            db.insert_transaction(record)
            db.commit()
            row = dict(record)
            row["account_name"] = account.name
            return {"transaction": _tx_out(row), "id": record["id"]}

        if action == "delete":
            tx_id = args.get("id")
            if not tx_id:
                raise PortfolioError("id is required to delete a transaction")
            row = db.get_transaction(str(tx_id))
            if row is None:
                raise PortfolioError(f"transaction not found: {tx_id!r}")
            db.delete_transaction(str(tx_id))
            db.commit()
            return {"deleted": _tx_out(row), "id": row["id"]}

        if action == "import_csv":
            return _import_csv(services, db, args, cfg)

        if action == "export_csv":
            return _export_csv(services, db, args)

    raise PortfolioError(
        f"unknown transactions action: {action!r} (use list|add|delete|import_csv|export_csv)"
    )


def _read_text_file(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _import_csv(services: Any, db: PortfolioDB, args: Mapping[str, Any], cfg: Config) -> dict[str, Any]:
    raw_path = args.get("path")
    if not raw_path or not str(raw_path).strip():
        raise PortfolioError("path is required (CSV file to import)")
    target = Path(str(raw_path)).expanduser()
    try:
        abs_path = target.resolve()
    except OSError:
        abs_path = target.absolute()
    refusal = services.policy.check_read(abs_path)
    if refusal:
        raise PortfolioError(f"reading {abs_path} is not allowed: {refusal}")
    if not abs_path.exists() or not abs_path.is_file():
        raise PortfolioError(f"CSV file not found: {abs_path}")
    try:
        size = abs_path.stat().st_size
    except OSError as exc:
        raise PortfolioError(f"cannot stat CSV file: {exc}") from exc
    if size > MAX_CSV_BYTES:
        raise PortfolioError(f"CSV file is too large ({size} bytes; max {MAX_CSV_BYTES})")
    try:
        text = _read_text_file(abs_path)
    except OSError as exc:
        raise PortfolioError(f"cannot read CSV file: {exc}") from exc
    try:
        parsed = _csv.parse_csv_text(text, mapping=args.get("mapping"))
    except _csv.CsvError as exc:
        raise PortfolioError(str(exc)) from exc

    default_account_name = str(args.get("account") or "").strip() or None
    create_accounts = bool(args.get("create_accounts", True))
    existing_accounts = db.list_accounts(include_closed=True)
    by_id = {a.id: a for a in existing_accounts}
    by_name = {a.name.casefold(): a for a in existing_accounts}
    known_ids = {a.id for a in existing_accounts}

    errors: list[dict[str, Any]] = list(parsed.errors)
    pending_accounts: dict[str, dict[str, Any]] = {}
    records: list[dict[str, Any]] = []
    preview: list[dict[str, Any]] = []

    for csv_row in parsed.rows:
        values = dict(csv_row.values)
        raw_account = values.get("account") or default_account_name
        if not raw_account:
            errors.append({
                "line": csv_row.line,
                "error": "no account column value and no default account given (pass account=\"...\")",
            })
            continue
        account_name = str(raw_account).strip()
        account = by_id.get(account_name) or by_name.get(account_name.casefold())
        if account is not None and account.closed_at:
            errors.append({"line": csv_row.line, "error": f"account {account.name!r} is closed"})
            continue
        if account is None:
            if not create_accounts:
                errors.append({
                    "line": csv_row.line,
                    "error": f"unknown account {account_name!r} (add it first or pass create_accounts=true)",
                })
                continue
            key = account_name.casefold()
            if key not in pending_accounts:
                if len(account_name) > 80:
                    errors.append({"line": csv_row.line, "error": f"account name is too long: {account_name!r}"})
                    continue
                new_currency = values.get("currency") or cfg.base_currency
                pending_accounts[key] = {
                    "id": _new_id("acc", lambda c: c in known_ids),
                    "name": account_name,
                    "kind": "brokerage",
                    "currency": new_currency,
                    "notes": "",
                    "created_at": iso_now(),
                    "closed_at": None,
                }
                known_ids.add(pending_accounts[key]["id"])
            info = pending_accounts[key]
            account = Account(
                info["id"], info["name"], info["kind"], info["currency"], info["notes"], info["created_at"], None
            )
        try:
            record = prepare_transaction(account, values, cfg)
        except PortfolioError as exc:
            errors.append({"line": csv_row.line, "error": str(exc)})
            continue
        record["_line"] = csv_row.line
        records.append(record)
        preview.append(
            {
                "line": csv_row.line,
                "account": account.name,
                "date": record["date"],
                "type": record["type"],
                "symbol": record["symbol"],
                "asset_class": record["asset_class"],
                "quantity": record["quantity"],
                "price": record["price"],
                "amount": record["amount"],
                "currency": record["currency"],
                "fees": record["fees"],
                "note": record["note"],
            }
        )

    validation_errors = _validate_records(db, records, cfg)
    errors.extend(validation_errors)
    errors.sort(key=lambda e: (e.get("line", 0), e.get("error", "")))
    ok = not errors

    if bool(args.get("dry_run", True)):
        return {
            "dry_run": True,
            "ok": ok,
            "path": str(abs_path),
            "header_row": parsed.header_row,
            "columns": parsed.columns,
            "total_rows": parsed.total_rows,
            "valid_rows": len(records) if ok else max(0, len(records) - len(validation_errors)),
            "errors": errors,
            "would_create_accounts": [info["name"] for info in pending_accounts.values()],
            "rows": preview,
        }

    if errors:
        shown = "; ".join(f"line {e.get('line', '?')}: {e['error']}" for e in errors[:3])
        more = f" (+{len(errors) - 3} more)" if len(errors) > 3 else ""
        raise PortfolioError(f"CSV import aborted — {len(errors)} problem(s): {shown}{more}")

    created_names: list[str] = []
    ids: list[str] = []
    try:
        for info in pending_accounts.values():
            db.insert_account(
                account_id=info["id"],
                name=info["name"],
                kind=info["kind"],
                currency=info["currency"],
                notes=info["notes"],
                created_at=info["created_at"],
            )
            created_names.append(info["name"])
        for record in records:
            clean = {k: v for k, v in record.items() if k != "_line"}
            db.insert_transaction(clean)
            ids.append(clean["id"])
        db.commit()
    except Exception as exc:
        db.rollback()
        raise PortfolioError(f"CSV import failed and was rolled back: {type(exc).__name__}: {exc}") from exc

    return {
        "dry_run": False,
        "ok": True,
        "path": str(abs_path),
        "header_row": parsed.header_row,
        "columns": parsed.columns,
        "imported": len(ids),
        "ids": ids,
        "created_accounts": created_names,
    }


def _export_csv(services: Any, db: PortfolioDB, args: Mapping[str, Any]) -> dict[str, Any]:
    raw_path = args.get("path")
    if not raw_path or not str(raw_path).strip():
        raise PortfolioError("path is required (CSV file to write)")
    target = Path(str(raw_path)).expanduser()
    try:
        abs_path = target.resolve()
    except OSError:
        abs_path = target.absolute()
    refusal = services.policy.check_write(abs_path)
    if refusal:
        raise PortfolioError(f"writing {abs_path} is not allowed: {refusal}")
    account_id = None
    if args.get("account") not in (None, ""):
        acct = db.find_account(args.get("account"))
        if acct is None:
            raise PortfolioError(f"account not found: {args.get('account')!r}")
        account_id = acct.id
    try:
        since = parse_iso_date(args.get("since"), "since").isoformat() if args.get("since") else None
        until = parse_iso_date(args.get("until"), "until").isoformat() if args.get("until") else None
    except InputError as exc:
        raise PortfolioError(str(exc)) from exc
    rows = db.list_transactions(account_id=account_id, since=since, until=until)
    export_rows = [_tx_export_row(row) for row in rows]
    text = _csv.export_csv_text(export_rows)
    try:
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text(text, encoding="utf-8", newline="")
    except OSError as exc:
        raise PortfolioError(f"cannot write CSV file: {exc}") from exc
    return {
        "path": str(abs_path),
        "rows": len(export_rows),
        "columns": list(_csv.EXPORT_COLUMNS),
    }


__all__ = [
    "PortfolioError",
    "Config",
    "load_config",
    "accounts",
    "transactions",
    "holdings",
    "summary",
    "history",
    "price",
    "prepare_transaction",
]
