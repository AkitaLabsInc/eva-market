"""Generic CSV import/export for the Portfolio plugin.

Import auto-detects a header row (preamble lines are skipped) and maps common
broker column names onto the canonical fields::

    date        date, trade date, transaction date, settled, posted, ...
    account     account, account name, portfolio, broker
    type        type, action, transaction type, activity, side
    symbol      symbol, ticker, security, instrument, asset
    quantity    quantity, qty, shares, units
    price       price, unit price, trade price, price per share
    amount      amount, total, value, proceeds, gross amount
    fee         fee, fees, commission, charges
    currency    currency, ccy, cur
    note        description, note, memo, narration, details
    asset_class asset class, asset type, category, class

Numbers may carry currency symbols, thousands separators or parentheses for
negatives.  Slash dates default to US ``MM/DD/YYYY`` when the day/month order
is ambiguous; ISO ``YYYY-MM-DD`` is always preferred.  A ``mapping`` argument
(``{"date": "Trade Date", ...}``) overrides or adds individual columns.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from .portfolio_math import InputError, ZERO, normalize_symbol, plain

CSV_FIELDS = (
    "date",
    "account",
    "type",
    "symbol",
    "quantity",
    "price",
    "amount",
    "fee",
    "currency",
    "note",
    "asset_class",
)

FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "date": (
        "date", "trade date", "traded date", "transaction date", "trans date",
        "settlement date", "settle date", "settled", "posted", "posting date",
        "book date", "trade dt", "process date", "activity date",
    ),
    "account": (
        "account", "account name", "account nickname", "portfolio", "broker",
        "broker name", "account label",
    ),
    "type": (
        "type", "action", "transaction type", "activity", "activity type",
        "trade type", "side", "transaction code", "trans type",
    ),
    "symbol": (
        "symbol", "ticker", "ticker symbol", "security", "security symbol",
        "instrument", "asset", "stock", "security name",
    ),
    "quantity": (
        "quantity", "qty", "shares", "units", "share count", "no of shares",
        "number of shares", "quantity of shares",
    ),
    "price": (
        "price", "unit price", "trade price", "price per share", "share price",
        "avg price", "average price", "execution price", "trade price per share",
    ),
    "amount": (
        "amount", "total", "total amount", "value", "proceeds", "gross amount",
        "net amount", "transaction amount", "total value", "cash amount",
        "gross proceeds", "net proceeds",
    ),
    "fee": (
        "fee", "fees", "commission", "commissions", "charges", "brokerage fee",
        "transaction fee", "regulatory fee", "tax", "taxes",
    ),
    "currency": ("currency", "ccy", "cur", "currency code", "trade currency"),
    "note": (
        "description", "note", "notes", "memo", "narration", "details",
        "comment", "comments", "remarks",
    ),
    "asset_class": (
        "asset class", "asset type", "asset category", "category", "class",
        "security type",
    ),
}

_TYPE_ALIASES: dict[str, str] = {
    "buy": "buy",
    "bought": "buy",
    "purchase": "buy",
    "purchased": "buy",
    "buy to open": "buy",
    "buy to cover": "buy",
    "sweep buy": "buy",
    "sell": "sell",
    "sold": "sell",
    "sale": "sell",
    "sell to close": "sell",
    "sell to open": "sell",
    "dividend": "dividend",
    "dividends": "dividend",
    "div": "dividend",
    "cash dividend": "dividend",
    "qualified dividend": "dividend",
    "ordinary dividend": "dividend",
    "interest": "interest",
    "interest income": "interest",
    "credit interest": "interest",
    "deposit": "deposit",
    "cash deposit": "deposit",
    "wire in": "deposit",
    "ach in": "deposit",
    "transfer in cash": "deposit",
    "withdrawal": "withdrawal",
    "withdraw": "withdrawal",
    "withdrawl": "withdrawal",
    "cash withdrawal": "withdrawal",
    "wire out": "withdrawal",
    "ach out": "withdrawal",
    "transfer out cash": "withdrawal",
    "fee": "fee",
    "fees": "fee",
    "commission": "fee",
    "service fee": "fee",
    "management fee": "fee",
    "account fee": "fee",
    "expense": "fee",
    "transfer in": "transfer_in",
    "transfer_in": "transfer_in",
    "transferin": "transfer_in",
    "incoming transfer": "transfer_in",
    "journal in": "transfer_in",
    "transfer out": "transfer_out",
    "transfer_out": "transfer_out",
    "transferout": "transfer_out",
    "outgoing transfer": "transfer_out",
    "journal out": "transfer_out",
    "split": "split",
    "stock split": "split",
    "forward split": "split",
    "reverse split": "split",
    "split ratio": "split",
    "share split": "split",
}


class CsvError(ValueError):
    """The CSV could not be read or has no usable header row."""


@dataclass
class CsvRow:
    line: int
    values: dict[str, Any]


@dataclass
class CsvParse:
    columns: dict[str, str]
    header_row: int
    total_rows: int
    rows: list[CsvRow] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)


def normalize_text(value: str) -> str:
    text = value.strip().lower().replace("\ufeff", "")
    text = re.sub(r"[_/\-]+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


_ALIAS_INDEX: dict[str, str] = {}
for _field, _aliases in FIELD_ALIASES.items():
    _ALIAS_INDEX[normalize_text(_field)] = _field
    for _alias in _aliases:
        _ALIAS_INDEX[normalize_text(_alias)] = _field


def _type_for(value: str) -> str | None:
    return _TYPE_ALIASES.get(normalize_text(value))


def parse_csv_number(text: Any) -> Decimal | None:
    """Parse a broker-style number: $1,234.56, (12.34), 1 234,56 (no EU decimals)."""
    if text is None:
        return None
    raw = str(text).strip()
    if not raw or raw.lower() in {"-", "—", "n/a", "na", "nan", "none", "null"}:
        return None
    negative = raw.startswith("(") and raw.endswith(")")
    if negative:
        raw = raw[1:-1].strip()
    if raw.endswith("-"):
        negative = True
        raw = raw[:-1].strip()
    cleaned = raw.replace(",", "").replace(" ", "").replace("\u00a0", "")
    cleaned = cleaned.lstrip("$€£¥")
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"not a number: {text!r}") from exc
    if not value.is_finite():
        raise ValueError(f"not a finite number: {text!r}")
    return -value if negative else value


_DATE_FORMATS = (
    "%d-%b-%Y",
    "%d %b %Y",
    "%b %d, %Y",
    "%b %d %Y",
    "%d-%b-%y",
    "%B %d, %Y",
)


def parse_csv_date(text: Any) -> date:
    if text is None:
        raise ValueError("date is empty")
    raw = str(text).strip().replace("\ufeff", "")
    if not raw:
        raise ValueError("date is empty")
    # ISO date or datetime first
    if re.match(r"^\d{4}-\d{2}-\d{2}", raw):
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            pass
    iso_candidate = raw.replace("Z", "+00:00")
    try:
        return date.fromisoformat(iso_candidate[:10])
    except ValueError:
        pass
    # Drop a trailing time part ("01/02/2026 09:30:00")
    head = raw.split("T")[0].split(" ")[0]
    if head == raw and " " in raw:
        head = raw.split(" ")[0]
    for candidate in (raw, head):
        m = re.fullmatch(r"(\d{4})[/.](\d{1,2})[/.](\d{1,2})", candidate)
        if m:
            try:
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError as exc:
                raise ValueError(f"invalid date: {text!r}") from exc
        m = re.fullmatch(r"(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})", candidate)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            y = int(m.group(3))
            if y < 100:
                y += 2000 if y < 70 else 1900
            if a > 12 and b <= 12:
                day, month = a, b
            elif b > 12 and a <= 12:
                month, day = a, b
            else:
                month, day = a, b  # US default
            try:
                return date(y, month, day)
            except ValueError as exc:
                raise ValueError(f"invalid date: {text!r}") from exc
        if re.fullmatch(r"\d{8}", candidate):
            try:
                return date(int(candidate[0:4]), int(candidate[4:6]), int(candidate[6:8]))
            except ValueError:
                pass
        for fmt in _DATE_FORMATS:
            try:
                from datetime import datetime

                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    raise ValueError(f"unrecognised date format: {text!r}")


def _row_cells(row: Sequence[str]) -> bool:
    return any(str(cell).strip() for cell in row)


def _detect_columns(header: Sequence[str]) -> tuple[dict[str, int], dict[str, str]]:
    index: dict[str, int] = {}
    columns: dict[str, str] = {}
    for idx, raw in enumerate(header):
        field_name = _ALIAS_INDEX.get(normalize_text(str(raw)))
        if field_name and field_name not in index:
            index[field_name] = idx
            columns[field_name] = str(raw).strip()
    return index, columns


def _usable_header(index: Mapping[str, int]) -> bool:
    if "date" not in index:
        return False
    if len(index) < 2:
        return False
    return any(name in index for name in ("type", "symbol", "amount", "quantity"))


def _apply_mapping(
    header: Sequence[str],
    index: dict[str, int],
    columns: dict[str, str],
    mapping: Mapping[str, Any] | None,
) -> None:
    if not mapping:
        return
    if not isinstance(mapping, Mapping):
        raise CsvError("mapping must be an object of canonical field → column name")
    normalized_header = {normalize_text(str(cell)): i for i, cell in enumerate(header)}
    for raw_field, raw_column in mapping.items():
        field_name = _ALIAS_INDEX.get(normalize_text(str(raw_field)))
        if field_name is None:
            raise CsvError(
                f"mapping key {raw_field!r} is not a known field "
                f"(use {', '.join(CSV_FIELDS)})"
            )
        wanted = normalize_text(str(raw_column))
        found = normalized_header.get(wanted)
        if found is None:
            raise CsvError(
                f"mapping for {field_name!r}: column {raw_column!r} was not found in the header row"
            )
        index[field_name] = found
        columns[field_name] = str(header[found]).strip()


def _sniff_dialect(text: str) -> csv.Dialect:
    sample = text[:8192]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        return csv.excel


def parse_csv_text(text: str, mapping: Mapping[str, Any] | None = None) -> CsvParse:
    """Parse CSV text into canonical rows; structural problems raise ``CsvError``."""
    if text is None:
        raise CsvError("empty CSV")
    text = text.lstrip("\ufeff")
    if not text.strip():
        raise CsvError("empty CSV")
    dialect = _sniff_dialect(text)
    reader = csv.reader(io.StringIO(text, newline=""), dialect)
    rows: list[tuple[int, list[str]]] = []
    try:
        for row in reader:
            rows.append((reader.line_num, row))
    except csv.Error as exc:
        raise CsvError(f"could not parse CSV: {exc}") from exc

    header_pos: int | None = None
    index: dict[str, int] = {}
    columns: dict[str, str] = {}
    for pos, (_line, row) in enumerate(rows[:25]):
        if not _row_cells(row):
            continue
        candidate_index, candidate_columns = _detect_columns(row)
        if _usable_header(candidate_index):
            header_pos = pos
            index = candidate_index
            columns = candidate_columns
            break
        if mapping:
            # headerless-with-mapping fallback: at least two mapped columns in this row
            normalized_header = {normalize_text(str(cell)) for cell in row}
            wanted = {normalize_text(str(v)) for v in mapping.values()}
            if len(wanted & normalized_header) >= 2:
                header_pos = pos
                index = {}
                columns = {}
                break

    if header_pos is None:
        raise CsvError(
            "could not find a header row — expected columns such as date, account, type/action, "
            "symbol/ticker, quantity/shares, price, amount, fee/commission, currency, description/note"
        )

    header_line, header_row = rows[header_pos]
    _apply_mapping(header_row, index, columns, mapping)
    if "date" not in index:
        raise CsvError("the header row must include a date column (date / trade date / transaction date)")

    def cell(row: Sequence[str], field_name: str) -> str:
        idx = index.get(field_name)
        if idx is None or idx >= len(row):
            return ""
        return str(row[idx]).strip()

    parsed = CsvParse(columns=columns, header_row=header_line, total_rows=0)
    data_rows = rows[header_pos + 1:]
    for line, row in data_rows:
        if not _row_cells(row):
            continue
        parsed.total_rows += 1
        problems: list[str] = []
        values: dict[str, Any] = {}

        raw_date = cell(row, "date")
        try:
            values["date"] = parse_csv_date(raw_date).isoformat()
        except ValueError as exc:
            problems.append(str(exc))
            values["date"] = raw_date

        raw_type = cell(row, "type")
        tx_type = _type_for(raw_type) if raw_type else None
        if not raw_type:
            problems.append("type/action is empty")
        elif tx_type is None:
            problems.append(f"unknown transaction type: {raw_type!r}")
        values["type"] = tx_type or raw_type.strip().lower()

        raw_symbol = cell(row, "symbol")
        if raw_symbol:
            try:
                values["symbol"] = normalize_symbol(raw_symbol)
            except (InputError, ValueError) as exc:
                problems.append(str(exc))
                values["symbol"] = raw_symbol.upper()
        else:
            values["symbol"] = None

        raw_asset_class = cell(row, "asset_class")
        values["asset_class"] = raw_asset_class.strip().lower() or None

        for field_name in ("quantity", "price", "amount", "fee"):
            raw_value = cell(row, field_name)
            try:
                values[field_name] = parse_csv_number(raw_value)
            except ValueError as exc:
                problems.append(f"{field_name}: {exc}")
                values[field_name] = None

        raw_currency = cell(row, "currency").upper()
        if raw_currency and (len(raw_currency) != 3 or not raw_currency.isalpha()):
            problems.append(f"currency: expected a 3-letter code, got {raw_currency!r}")
        values["currency"] = raw_currency or None

        values["account"] = cell(row, "account") or None
        values["note"] = cell(row, "note")
        values["fees"] = values.pop("fee") if values.get("fee") is not None else ZERO

        if problems:
            parsed.errors.append({"line": line, "error": "; ".join(problems)})
        else:
            parsed.rows.append(CsvRow(line=line, values=values))
    return parsed


EXPORT_COLUMNS = (
    "id",
    "account",
    "date",
    "type",
    "symbol",
    "asset_class",
    "quantity",
    "price",
    "amount",
    "currency",
    "fees",
    "note",
)


def export_csv_text(rows: Sequence[Mapping[str, Any]], columns: Sequence[str] = EXPORT_COLUMNS) -> str:
    """Render transaction rows as a generic CSV that ``import_csv`` can read back."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(list(columns))
    for row in rows:
        writer.writerow([plain(row.get(col)) if isinstance(row.get(col), Decimal) else ("" if row.get(col) is None else row.get(col)) for col in columns])
    return buffer.getvalue()


__all__ = [
    "CsvError",
    "CsvParse",
    "CsvRow",
    "parse_csv_text",
    "parse_csv_date",
    "parse_csv_number",
    "export_csv_text",
    "EXPORT_COLUMNS",
]
