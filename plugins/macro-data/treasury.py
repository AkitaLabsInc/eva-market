"""US Treasury daily par yield curve: endpoint URLs, XML/CSV parsing and curve building.

Source: U.S. Department of the Treasury, Daily Treasury Par Yield Curve Rates
(https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve).
Both endpoints are keyless:

- XML Atom feed for one calendar month (``field_tdr_date_value_month=YYYYMM``), the
  primary path because it is small and answers for any month.
- CSV download for one calendar year (``daily-treasury-rates.csv/YYYY/all?...``), the
  fallback when the XML feed is unavailable.

Values are par yields in percent; Treasury publishes them once per business day
(afternoon ET), so they are end-of-day data. Dates with no published curve (weekends and
holidays) are never interpolated: callers fall back to the most recent prior business day
and the result says so via ``as_of`` / ``exact_match``.
"""

from __future__ import annotations

import csv
import io
import math
import xml.etree.ElementTree as ET
from datetime import date
from typing import Any

TREASURY_SOURCE = "us_treasury"
TREASURY_SOURCE_NAME = "U.S. Department of the Treasury — Daily Treasury Par Yield Curve Rates"
TREASURY_BASE = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates"
TREASURY_XML_URL = (
    TREASURY_BASE
    + "/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month={month}"
)
TREASURY_CSV_URL = (
    TREASURY_BASE
    + "/daily-treasury-rates.csv/{year}/all"
    "?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)

# (public maturity key, Treasury XML field, Treasury CSV header)
MATURITIES: tuple[tuple[str, str, str], ...] = (
    ("1m", "BC_1MONTH", "1 Mo"),
    ("1.5m", "BC_1_5MONTH", "1.5 Month"),
    ("2m", "BC_2MONTH", "2 Mo"),
    ("3m", "BC_3MONTH", "3 Mo"),
    ("4m", "BC_4MONTH", "4 Mo"),
    ("6m", "BC_6MONTH", "6 Mo"),
    ("1y", "BC_1YEAR", "1 Yr"),
    ("2y", "BC_2YEAR", "2 Yr"),
    ("3y", "BC_3YEAR", "3 Yr"),
    ("5y", "BC_5YEAR", "5 Yr"),
    ("7y", "BC_7YEAR", "7 Yr"),
    ("10y", "BC_10YEAR", "10 Yr"),
    ("20y", "BC_20YEAR", "20 Yr"),
    ("30y", "BC_30YEAR", "30 Yr"),
)
MATURITY_KEYS: tuple[str, ...] = tuple(key for key, _, _ in MATURITIES)
_XML_TO_KEY = {field: key for key, field, _ in MATURITIES}
_CSV_TO_KEY = {label.lower(): key for key, _, label in MATURITIES}

# Spreads quoted in percentage points: long maturity minus short maturity.
SPREADS: tuple[tuple[str, str, str], ...] = (
    ("10y_2y", "10y", "2y"),
    ("10y_3m", "10y", "3m"),
)


def _local(tag: str) -> str:
    """Local name of a namespaced XML tag."""
    return str(tag).rsplit("}", 1)[-1]


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"n/a", "na", "nan", "null", "."}:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_treasury_xml(text: str) -> list[dict[str, Any]]:
    """Parse the Treasury XML Atom feed into ascending ``[{date, maturities}]`` rows.

    Raises ``xml.etree.ElementTree.ParseError`` (or ``ValueError`` for a non-XML body)
    when the payload is not a usable feed.
    """
    if not str(text).lstrip().startswith("<"):
        raise ValueError("Treasury XML response did not start with markup")
    root = ET.fromstring(text)
    rows: list[dict[str, Any]] = []
    for element in root.iter():
        if _local(element.tag) != "properties":
            continue
        fields = {_local(child.tag): (child.text or "").strip() for child in list(element)}
        raw_date = fields.get("NEW_DATE", "")[:10]
        try:
            day = date.fromisoformat(raw_date)
        except ValueError:
            continue
        maturities = {key: _to_float(fields.get(field)) for field, key in _XML_TO_KEY.items()}
        rows.append({"date": day.isoformat(), "maturities": maturities})
    rows.sort(key=lambda row: row["date"])
    return rows


def parse_treasury_csv(text: str) -> list[dict[str, Any]]:
    """Parse the Treasury yearly CSV download into ascending ``[{date, maturities}]`` rows."""
    cleaned = str(text or "").lstrip("\ufeff")
    reader = csv.reader(io.StringIO(cleaned))
    try:
        header = next(reader)
    except StopIteration:
        return []
    lowered = [cell.strip().lower() for cell in header]
    if "date" not in lowered:
        raise ValueError("Treasury CSV response had no Date column")
    date_index = lowered.index("date")
    columns = {_CSV_TO_KEY[cell]: index for index, cell in enumerate(lowered) if cell in _CSV_TO_KEY}
    rows: list[dict[str, Any]] = []
    for cells in reader:
        if not cells or date_index >= len(cells):
            continue
        raw_date = cells[date_index].strip()
        day: date | None = None
        if len(raw_date) == 10 and raw_date[2] == "/" and raw_date[5] == "/":
            try:
                day = date(int(raw_date[6:10]), int(raw_date[0:2]), int(raw_date[3:5]))
            except ValueError:
                day = None
        if day is None:
            try:
                day = date.fromisoformat(raw_date[:10])
            except ValueError:
                continue
        maturities: dict[str, float | None] = {}
        for key in MATURITY_KEYS:
            index = columns.get(key)
            maturities[key] = _to_float(cells[index]) if index is not None and index < len(cells) else None
        rows.append({"date": day.isoformat(), "maturities": maturities})
    rows.sort(key=lambda row: row["date"])
    return rows


def _spread(long_yield: Any, short_yield: Any) -> float | None:
    if long_yield is None or short_yield is None:
        return None
    try:
        return round(float(long_yield) - float(short_yield), 2)
    except (TypeError, ValueError):
        return None


def build_curve(
    row: dict[str, Any],
    *,
    requested_date: str | None = None,
    fetched_at: str | None = None,
) -> dict[str, Any]:
    """Turn one parsed Treasury row into the public yield-curve result object."""
    maturities: dict[str, Any] = row.get("maturities") or {}
    values = {key: maturities.get(key) for key in MATURITY_KEYS}
    spreads: dict[str, dict[str, Any]] = {}
    for label, long_key, short_key in SPREADS:
        value = _spread(values.get(long_key), values.get(short_key))
        spreads[label] = {
            "value": value,
            "inverted": (value < 0) if value is not None else None,
        }
    flags = [item["inverted"] for item in spreads.values() if item["inverted"] is not None]
    notes: list[str] = [
        "Par yields in percent, published once per business day by the U.S. Treasury (end-of-day data).",
        "Spreads are percentage points (long minus short); a negative spread means that segment is inverted.",
    ]
    exact: bool | None = None
    if requested_date is not None:
        exact = requested_date == row.get("date")
        if not exact:
            notes.append(
                f"No curve was published for {requested_date} (weekend or holiday); "
                f"showing the most recent prior business day, {row.get('date')}."
            )
    return {
        "status": "ok",
        "as_of": row.get("date"),
        "requested_date": requested_date,
        "exact_match": exact,
        "source": TREASURY_SOURCE,
        "source_name": TREASURY_SOURCE_NAME,
        "delay": "eod",
        "units": "percent",
        "maturities": values,
        "spreads": spreads,
        "inversion_flag": any(flags) if flags else None,
        "fetched_at": fetched_at,
        "notes": notes,
    }
