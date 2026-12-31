"""SEC EDGAR domain operations over :class:`~client.EdgarClient`.

Company profiles, filings, full-text search (EFTS), document text/index handling, XBRL
financial statements, raw concepts, Form 4 insider trades and filing-change watches.
"""

from __future__ import annotations

import json
import os
import re
import threading
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlsplit

from .client import (
    DEFAULT_USER_AGENT,
    DOCUMENT_HOSTS,
    WWW_HOSTS,
    EdgarClient,
    EdgarError,
    EdgarHTTPError,
    EdgarInputError,
    EdgarNotFound,
    archives_url,
    validate_url,
)

DEFAULT_FORMS = ("10-K", "10-Q", "8-K")
ACCESSION_RE = re.compile(r"^\d{10}-\d{2}-\d{6}$")
ACCESSION_NODASH_RE = re.compile(r"^\d{18}$")
CIK_ACCESSION_RE = re.compile(
    r"^(?:CIK)?\s*(\d{1,10})\s*[:\s/]+\s*(\d{10}-\d{2}-\d{6}|\d{18})$", re.IGNORECASE
)
FILING_DIR_RE = re.compile(r"^/Archives/edgar/data/(\d{1,10})/(\d{18})/?$")
INDEX_URL_RE = re.compile(r"^/Archives/edgar/data/(\d{1,10})/(\d{18})/(?:\d{10}-\d{2}-\d{6}-)?index\.json$")
MAX_DOCUMENT_CHARS = 200000
ACCESSION_INDEX_LIMIT = 4000
ACCESSION_INDEX_NAME = "accession_index.json"


# ── small helpers ─────────────────────────────────────────────────────────────


def _today() -> date:
    return datetime.now(UTC).date()


def _padded(cik: int) -> str:
    return f"{int(cik):010d}"


def _entity_name(submissions: dict[str, Any]) -> str:
    return str(submissions.get("entityName") or submissions.get("name") or "").strip()


def _recent_rows(submissions: dict[str, Any]) -> list[dict[str, Any]]:
    recent = (submissions.get("filings") or {}).get("recent") or {}
    if not isinstance(recent, dict):
        return []
    forms = recent.get("form")
    if not isinstance(forms, list):
        return []
    length = len(forms)
    arrays = {key: value for key, value in recent.items() if isinstance(value, list)}
    rows: list[dict[str, Any]] = []
    for index in range(length):
        row: dict[str, Any] = {}
        for key, values in arrays.items():
            row[key] = values[index] if index < len(values) else None
        rows.append(row)
    return rows


def _parse_date(value: str, label: str) -> str:
    text = str(value or "").strip()
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise EdgarInputError(f"{label} must be an ISO date YYYY-MM-DD (got {value!r}).") from exc
    return text


def normalize_forms(forms: Any, *, default: tuple[str, ...] | None = None) -> list[str] | None:
    """Normalise a form filter. None uses ``default``; empty list/string or ``all`` means no filter."""
    if forms is None:
        items: list[Any] = list(default) if default else []
    elif isinstance(forms, str):
        items = [forms]
    elif isinstance(forms, (list, tuple, set, frozenset)):
        items = list(forms)
    else:
        raise EdgarInputError("forms must be a form name, a comma-separated string, or a list.")
    cleaned: list[str] = []
    for item in items:
        for part in str(item).split(","):
            value = part.strip().upper()
            if value and value not in cleaned:
                cleaned.append(value)
    if not cleaned:
        return None
    if any(value in {"ALL", "*"} for value in cleaned):
        return None
    return cleaned


def _number(value: Any) -> int | float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip().replace(",", "").replace("$", "")
    if not text or text in {"-", "--", "—", "N/A", "n/a"}:
        return None
    try:
        if re.fullmatch(r"[+-]?\d+", text):
            return int(text)
        return float(text)
    except ValueError:
        return None


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in {"true", "1", "yes", "y"}


# ── accession memory (for bare-accession document lookups) ────────────────────


def _accession_index_path(client: EdgarClient):
    return client.data_dir / ACCESSION_INDEX_NAME


def _load_accession_index(client: EdgarClient) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(_accession_index_path(client).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def _remember_accessions(client: EdgarClient, cik: int, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    index = _load_accession_index(client)
    changed = False
    for row in rows:
        accession = str(row.get("accessionNumber") or "").strip()
        if not ACCESSION_RE.fullmatch(accession):
            continue
        entry = {
            "cik": int(cik),
            "form": str(row.get("form") or ""),
            "filed": str(row.get("filingDate") or ""),
        }
        primary = str(row.get("primaryDocument") or "").strip()
        if primary:
            entry["primary_document"] = primary
        index[accession] = entry
        changed = True
    if not changed:
        return
    if len(index) > ACCESSION_INDEX_LIMIT:
        ordered = sorted(index.items(), key=lambda kv: str(kv[1].get("filed") or ""), reverse=True)
        index = dict(ordered[:ACCESSION_INDEX_LIMIT])
    path = _accession_index_path(client)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _lookup_accession(client: EdgarClient, accession: str) -> dict[str, Any] | None:
    entry = _load_accession_index(client).get(accession)
    if isinstance(entry, dict) and entry.get("cik"):
        return entry
    return None


# ── company ───────────────────────────────────────────────────────────────────


def get_company(client: EdgarClient, target: str, *, today: date | None = None) -> dict[str, Any]:
    cik = client.resolve_cik(target)
    submissions = client.submissions(cik)
    rows = _recent_rows(submissions)
    _remember_accessions(client, cik, rows[:100])
    now = today or _today()
    cutoff = (now - timedelta(days=365)).isoformat()
    dates = [str(row.get("filingDate") or "") for row in rows if row.get("filingDate")]
    count_12m = sum(1 for value in dates if value >= cutoff)
    complete = not (len(rows) >= 1000 and dates and min(dates) >= cutoff)
    latest = max(dates) if dates else None

    addresses = submissions.get("addresses") or {}
    business = addresses.get("business") if isinstance(addresses.get("business"), dict) else None
    mailing = addresses.get("mailing") if isinstance(addresses.get("mailing"), dict) else None
    address = business or mailing
    former = []
    for item in submissions.get("formerNames") or []:
        if isinstance(item, dict):
            former.append({"name": item.get("name"), "from": item.get("from"), "to": item.get("to")})
    result: dict[str, Any] = {
        "name": _entity_name(submissions),
        "cik": _padded(cik),
        "tickers": list(submissions.get("tickers") or []),
        "exchanges": list(submissions.get("exchanges") or []),
        "sic": submissions.get("sic"),
        "sic_description": submissions.get("sicDescription"),
        "category": submissions.get("category"),
        "fiscal_year_end": submissions.get("fiscalYearEnd"),
        "state_of_incorporation": submissions.get("stateOfIncorporation"),
        "state_of_incorporation_description": submissions.get("stateOfIncorporationDescription"),
        "former_names": former,
        "entity_type": submissions.get("entityType"),
        "phone": submissions.get("phone"),
        "website": submissions.get("website"),
        "investor_website": submissions.get("investorWebsite"),
        "business_address": address,
        "filings_last_12_months": count_12m,
        "filings_last_12_months_complete": complete,
        "latest_filing_date": latest,
        "recent_filings_indexed": len(rows),
        "source_url": f"https://data.sec.gov/submissions/CIK{_padded(cik)}.json",
    }
    return result


# ── filings ───────────────────────────────────────────────────────────────────


def _filing_row(cik: int, row: dict[str, Any]) -> dict[str, Any]:
    accession = str(row.get("accessionNumber") or "").strip()
    primary = str(row.get("primaryDocument") or "").strip()
    if accession and primary:
        url = archives_url(cik, accession, quote(primary.lstrip("/"), safe="/"))
    elif accession:
        url = archives_url(cik, accession)
    else:
        url = None
    result: dict[str, Any] = {
        "form": str(row.get("form") or ""),
        "filed": str(row.get("filingDate") or ""),
        "report_date": (str(row.get("reportDate") or "").strip() or None),
        "accession": accession,
        "primary_document_url": url,
    }
    items = row.get("items")
    if isinstance(items, (list, tuple)):
        items = ",".join(str(i) for i in items if i)
    items_text = str(items or "").strip()
    if items_text:
        result["items"] = items_text
    description = str(row.get("primaryDocDescription") or "").strip()
    if description:
        result["description"] = description
    return result


def get_filings(client: EdgarClient, target: str, forms: Any = None, limit: int = 25,
                *, today: date | None = None) -> dict[str, Any]:
    cik = client.resolve_cik(target)
    submissions = client.submissions(cik)
    rows = _recent_rows(submissions)
    wanted = normalize_forms(forms, default=DEFAULT_FORMS)
    try:
        limit_i = int(limit)
    except (TypeError, ValueError) as exc:
        raise EdgarInputError("limit must be a whole number between 1 and 200.") from exc
    if limit_i < 1:
        raise EdgarInputError("limit must be at least 1.")
    limit_i = min(limit_i, 200)

    _remember_accessions(client, cik, rows[:100])
    if wanted is None:
        matched = list(rows)
    else:
        wanted_set = set(wanted)
        matched = [row for row in rows if str(row.get("form") or "").strip().upper() in wanted_set]
    selected = matched[:limit_i]
    _remember_accessions(client, cik, selected)

    now = today or _today()
    cutoff = (now - timedelta(days=365)).isoformat()
    count_12m = sum(
        1 for row in rows if str(row.get("filingDate") or "") >= cutoff
    )
    return {
        "company": _entity_name(submissions),
        "cik": _padded(cik),
        "forms": wanted if wanted is not None else "all",
        "limit": limit_i,
        "matching_filings": len(matched),
        "returned": len(selected),
        "company_filings_count_last_12_months": count_12m,
        "filings": [_filing_row(cik, row) for row in selected],
    }


# ── full-text search (EFTS) ───────────────────────────────────────────────────


_DISPLAY_CIK_SUFFIX = re.compile(r"\s*\(CIK\s+\d+\)\s*$", re.IGNORECASE)
_HTML_TAG = re.compile(r"<[^>]+>")


def _display_company(value: Any) -> str:
    return _DISPLAY_CIK_SUFFIX.sub("", str(value or "").strip()).strip()


def _hit_highlights(value: Any) -> str:
    fragments: list[str] = []
    if isinstance(value, dict):
        for item in value.values():
            if isinstance(item, (list, tuple)):
                fragments.extend(str(x) for x in item)
            elif isinstance(item, str):
                fragments.append(item)
    elif isinstance(value, (list, tuple)):
        fragments.extend(str(x) for x in value)
    elif isinstance(value, str):
        fragments.append(value)
    if not fragments:
        return ""
    text = " … ".join(fragments)
    text = _HTML_TAG.sub("", text)
    text = " ".join(text.split())
    return text[:200]


def search(client: EdgarClient, query: str, forms: Any = None, ticker_or_cik: str | None = None,
           date_from: str | None = None, date_to: str | None = None, limit: int = 20) -> dict[str, Any]:
    q = str(query or "").strip()
    if not q:
        raise EdgarInputError("Give a full-text search query (words, a quoted phrase, or Boolean).")
    wanted = normalize_forms(forms)
    try:
        limit_i = int(limit)
    except (TypeError, ValueError) as exc:
        raise EdgarInputError("limit must be a whole number between 1 and 100.") from exc
    if limit_i < 1:
        raise EdgarInputError("limit must be at least 1.")
    limit_i = min(limit_i, 100)
    start = _parse_date(date_from, "date_from") if date_from else None
    end = _parse_date(date_to, "date_to") if date_to else None
    if start and end and start > end:
        raise EdgarInputError("date_from must not be after date_to.")

    params: dict[str, Any] = {"q": q, "from": 0}
    if wanted:
        params["forms"] = ",".join(wanted)
    if ticker_or_cik:
        cik = client.resolve_cik(str(ticker_or_cik))
        params["ciks"] = _padded(cik)
    if start:
        params["startdt"] = start
    if end:
        params["enddt"] = end

    try:
        data = client.search_json(params)
    except EdgarHTTPError as exc:
        if exc.status >= 500:
            raise EdgarError(
                f"SEC EDGAR full-text search (EFTS) returned HTTP {exc.status}. EFTS is an "
                "undocumented endpoint; retry shortly or simplify the filters (for example drop "
                "a date range or form filter).",
                reason="http_error",
            ) from exc
        raise
    if not isinstance(data, dict) or not isinstance(data.get("hits"), dict):
        raise EdgarError(
            "SEC EDGAR full-text search returned an unexpected response shape; EFTS is "
            "undocumented and may have changed.",
            reason="bad_response",
        )
    hits_block = data["hits"]
    total_block = hits_block.get("total")
    total: int | None
    if isinstance(total_block, dict):
        try:
            total = int(total_block.get("value"))
        except (TypeError, ValueError):
            total = None
    elif isinstance(total_block, int):
        total = total_block
    else:
        total = None
    raw_hits = hits_block.get("hits")
    if not isinstance(raw_hits, list):
        raw_hits = []

    rows: list[dict[str, Any]] = []
    for raw in raw_hits[:limit_i]:
        if not isinstance(raw, dict):
            continue
        source = raw.get("_source") if isinstance(raw.get("_source"), dict) else {}
        identifier = str(raw.get("_id") or "")
        accession = ""
        file_name = ""
        if ":" in identifier:
            accession, file_name = identifier.split(":", 1)
        if not accession:
            accession = str(source.get("adsh") or "")
        if not file_name:
            file_name = str(source.get("file_name") or source.get("file") or "")
        ciks = source.get("ciks") if isinstance(source.get("ciks"), list) else []
        cik_text = str(ciks[0]) if ciks else ""
        try:
            cik_int = int(cik_text.lstrip("0") or "0")
        except ValueError:
            cik_int = 0
        names = source.get("display_names") if isinstance(source.get("display_names"), list) else []
        company = _display_company(names[0] if names else "")
        form = str(source.get("form") or "")
        if not form:
            root_forms = source.get("root_forms") if isinstance(source.get("root_forms"), list) else []
            form = str(root_forms[0]) if root_forms else ""
        filed = str(source.get("file_date") or "")
        url = (
            archives_url(cik_int, accession, quote(file_name, safe="/"))
            if cik_int and accession and file_name
            else None
        )
        row: dict[str, Any] = {
            "company": company,
            "cik": _padded(cik_int) if cik_int else "",
            "form": form,
            "filed": filed,
            "accession": accession,
            "file": file_name,
            "url": url,
            "highlights": _hit_highlights(raw.get("highlight")),
        }
        try:
            score = float(raw.get("_score"))
        except (TypeError, ValueError):
            score = None
        if score is not None:
            row["score"] = round(score, 4)
        file_type = str(source.get("file_type") or "").strip()
        if file_type:
            row["file_type"] = file_type
        items = source.get("items")
        if isinstance(items, list) and items:
            row["items"] = ",".join(str(i) for i in items)
        elif isinstance(items, str) and items.strip():
            row["items"] = items.strip()
        rows.append(row)

    return {
        "query": q,
        "forms": wanted if wanted is not None else "all",
        "cik": params.get("ciks"),
        "date_from": start,
        "date_to": end,
        "limit": limit_i,
        "total": total,
        "returned": len(rows),
        "hits": rows,
        "caveat": (
            "SEC EDGAR full-text search (EFTS) is an undocumented public endpoint and may "
            "change or rate-limit; highlight snippets are empty when EFTS does not supply them."
        ),
    }


# ── XBRL financial statements ─────────────────────────────────────────────────

# (canonical key, unit kind, us-gaap tags in priority order)
STATEMENT_METRICS: dict[str, list[tuple[str, str, tuple[str, ...]]]] = {
    "income": [
        ("revenue", "money", (
            "RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
            "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet",
            "SalesRevenueServicesNet",
        )),
        ("cost_of_revenue", "money", (
            "CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices",
        )),
        ("gross_profit", "money", ("GrossProfit",)),
        ("operating_income", "money", ("OperatingIncomeLoss",)),
        ("net_income", "money", ("NetIncomeLoss", "ProfitLoss")),
        ("eps_basic", "per_share", ("EarningsPerShareBasic",)),
        ("eps_diluted", "per_share", ("EarningsPerShareDiluted",)),
        ("weighted_shares_basic", "shares", ("WeightedAverageNumberOfSharesOutstandingBasic",)),
        ("weighted_shares_diluted", "shares", ("WeightedAverageNumberOfDilutedSharesOutstanding",)),
    ],
    "balance": [
        ("assets", "money", ("Assets",)),
        ("liabilities", "money", ("Liabilities",)),
        ("stockholders_equity", "money", (
            "StockholdersEquity",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        )),
        ("cash_and_equivalents", "money", (
            "CashAndCashEquivalentsAtCarryingValue",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        )),
        ("long_term_debt", "money", (
            "LongTermDebt", "LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations",
            "LongTermDebtAndFinanceLeaseObligations",
        )),
        ("inventory", "money", (
            "InventoryNet", "InventoryFinishedGoodsNetOfReserves",
            "InventoryNetOfAllowancesCustomerAdvancesAndProgressBillings",
        )),
        ("receivables", "money", (
            "AccountsReceivableNetCurrent", "ReceivablesNetCurrent", "AccountsReceivableNet",
            "AccountsNotesAndLoansReceivableNetCurrent",
        )),
    ],
    "cashflow": [
        ("operating_cash_flow", "money", (
            "NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
        )),
        ("investing_cash_flow", "money", (
            "NetCashProvidedByUsedInInvestingActivities",
            "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations",
        )),
        ("financing_cash_flow", "money", (
            "NetCashProvidedByUsedInFinancingActivities",
            "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations",
        )),
        ("capex", "money", (
            "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
        )),
        ("depreciation_amortization", "money", (
            "DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
            "DepreciationAndAmortization",
        )),
        ("stock_based_compensation", "money", ("ShareBasedCompensation",)),
    ],
}
STATEMENT_KINDS = {"income": "duration", "balance": "instant", "cashflow": "duration"}


def _pick_unit(units: dict[str, Any], unit_kind: str) -> str | None:
    keys = [str(key) for key in units.keys() if isinstance(units.get(key), list)]
    if not keys:
        return None
    if unit_kind == "money":
        for preferred in ("USD", "iso4217:USD", "EUR", "GBP", "CAD", "JPY", "CNY"):
            if preferred in keys:
                return preferred
        for key in keys:
            if "share" not in key.lower():
                return key
        return keys[0]
    if unit_kind in {"per_share", "shares"}:
        for key in keys:
            if "share" in key.lower():
                return key
        for key in keys:
            if key.lower() == "shares":
                return key
        return None
    return keys[0]


def _duration_days(fact: dict[str, Any]) -> int | None:
    start = fact.get("start")
    end = fact.get("end")
    if not start or not end:
        return None
    try:
        return (date.fromisoformat(str(end)) - date.fromisoformat(str(start))).days
    except ValueError:
        return None


def _fact_matches(fact: dict[str, Any], periodic: str, statement_kind: str, *, cashflow_ytd: bool) -> bool:
    form = str(fact.get("form") or "").strip().upper()
    fp = str(fact.get("fp") or "").strip().upper()
    if periodic == "annual":
        if not form.startswith("10-K"):
            return False
        if fp and fp != "FY":
            return False
        if statement_kind == "duration":
            days = _duration_days(fact)
            if days is None or not (330 <= days <= 400):
                return False
        return True
    # quarterly
    if not form.startswith("10-Q"):
        return False
    if fp and fp not in {"Q1", "Q2", "Q3"}:
        return False
    if statement_kind == "duration":
        days = _duration_days(fact)
        if days is None:
            return False
        if cashflow_ytd:
            # 10-Q cash-flow statements are cumulative year-to-date as filed.
            if fp == "Q1" and not (70 <= days <= 115):
                return False
            if fp == "Q2" and not (150 <= days <= 205):
                return False
            if fp == "Q3" and not (235 <= days <= 300):
                return False
            if not fp and not (60 <= days <= 310):
                return False
        elif not (70 <= days <= 110):
            return False
    return True


def _select_metric(us_gaap: dict[str, Any], tags: tuple[str, ...], unit_kind: str,
                   periodic: str, statement_kind: str, *, cashflow_ytd: bool) -> dict[str, dict[str, Any]]:
    """Per period end: the highest-priority tag with data, using the original filing's fact.

    Within one tag, several later filings repeat comparative periods. The earliest-filed fact for
    an end date is the filing that originally reported that period, so its ``fy``/``fp`` label the
    period correctly (a 2019 10-K's FY2017 comparative is not FY2019 data).
    """
    chosen: dict[str, dict[str, Any]] = {}
    for tag in tags:
        entry = us_gaap.get(tag)
        if not isinstance(entry, dict):
            continue
        units = entry.get("units")
        if not isinstance(units, dict):
            continue
        unit_key = _pick_unit(units, unit_kind)
        if unit_key is None:
            continue
        best: dict[str, dict[str, Any]] = {}
        for fact in units.get(unit_key) or []:
            if not isinstance(fact, dict):
                continue
            end = str(fact.get("end") or "").strip()
            if not end or not _fact_matches(fact, periodic, statement_kind, cashflow_ytd=cashflow_ytd):
                continue
            if fact.get("val") is None:
                continue
            previous = best.get(end)
            if previous is None or (
                str(fact.get("filed") or ""), str(fact.get("accn") or "")
            ) < (str(previous.get("filed") or ""), str(previous.get("accn") or "")):
                best[end] = fact
        for end, fact in best.items():
            if end not in chosen:
                chosen[end] = {"tag": tag, "unit": unit_key, "fact": fact}
    return chosen


def _fiscal_year(fact: dict[str, Any], end: str) -> int | None:
    try:
        end_year = int(end[:4])
    except ValueError:
        return None
    try:
        fy = int(fact.get("fy"))
    except (TypeError, ValueError):
        return end_year
    return fy if abs(fy - end_year) <= 1 else end_year


def get_financials(client: EdgarClient, target: str, statement: str = "income",
                   periodic: str = "annual", limit: int = 8) -> dict[str, Any]:
    statement_key = str(statement or "").strip().lower()
    periodic_key = str(periodic or "").strip().lower()
    if statement_key not in STATEMENT_METRICS:
        raise EdgarInputError("statement must be one of: income, balance, cashflow.")
    if periodic_key not in {"annual", "quarterly"}:
        raise EdgarInputError("periodic must be annual or quarterly.")
    try:
        limit_i = int(limit)
    except (TypeError, ValueError) as exc:
        raise EdgarInputError("limit must be a whole number between 1 and 20.") from exc
    limit_i = max(1, min(20, limit_i))

    cik = client.resolve_cik(target)
    facts_payload = client.companyfacts(cik)
    us_gaap = ((facts_payload.get("facts") or {}).get("us-gaap")) if isinstance(
        facts_payload.get("facts"), dict
    ) else None
    if not isinstance(us_gaap, dict) or not us_gaap:
        raise EdgarNotFound(
            f"SEC XBRL companyfacts has no us-gaap facts for CIK {_padded(cik)}."
        )
    kind = STATEMENT_KINDS[statement_key]
    cashflow_ytd = statement_key == "cashflow" and periodic_key == "quarterly"

    metric_specs = STATEMENT_METRICS[statement_key]
    selected: dict[str, dict[str, dict[str, Any]]] = {}
    missing_metrics: dict[str, list[str]] = {}
    for key, unit_kind, tags in metric_specs:
        chosen = _select_metric(us_gaap, tags, unit_kind, periodic_key, kind, cashflow_ytd=cashflow_ytd)
        selected[key] = chosen
        if not chosen:
            missing_metrics[key] = list(tags)

    all_ends: set[str] = set()
    for chosen in selected.values():
        all_ends.update(chosen.keys())
    ends = sorted(all_ends, reverse=True)[:limit_i]

    periods: list[dict[str, Any]] = []
    for end in ends:
        values: dict[str, Any] = {}
        missing: list[str] = []
        anchor_fact: dict[str, Any] | None = None
        anchor_key: str | None = None
        for key, _unit_kind, _tags in metric_specs:
            picked = selected[key].get(end)
            if picked is None:
                missing.append(key)
                continue
            fact = picked["fact"]
            row: dict[str, Any] = {
                "value": fact.get("val"),
                "unit": picked["unit"],
                "tag": picked["tag"],
                "end": end,
            }
            if kind == "duration" and fact.get("start"):
                row["start"] = fact.get("start")
            for field in ("form", "fy", "fp", "filed", "accn", "frame"):
                value = fact.get(field)
                if value is not None and value != "":
                    row[field] = value
            values[key] = row
            if anchor_fact is None:
                anchor_fact = fact
                anchor_key = key
            else:
                # Prefer the period's authentic original filing as the period metadata anchor.
                anchor_fy = _fiscal_year(anchor_fact, end)
                this_fy = _fiscal_year(fact, end)
                try:
                    end_year = int(end[:4])
                except ValueError:
                    end_year = 0
                if abs((this_fy or 0) - end_year) < abs((anchor_fy or 0) - end_year):
                    anchor_fact = fact
                    anchor_key = key
        period: dict[str, Any] = {
            "end": end,
            "fiscal_year": _fiscal_year(anchor_fact or {}, end),
            "fiscal_period": (
                str((anchor_fact or {}).get("fp") or "").strip()
                or ("FY" if periodic_key == "annual" else None)
            ),
            "form": (anchor_fact or {}).get("form"),
            "filed": (anchor_fact or {}).get("filed"),
            "values": values,
            "missing": missing,
        }
        if kind == "duration" and (anchor_fact or {}).get("start"):
            period["start"] = anchor_fact.get("start")
        periods.append(period)

    notes: list[str] = []
    if periodic_key == "quarterly":
        notes.append(
            "Quarterly periods come from 10-Q filings (Q1-Q3); Q4 is not derived because no 10-Q "
            "reports it."
        )
    if cashflow_ytd:
        notes.append(
            "Quarterly cash-flow values are cumulative year-to-date as reported in each 10-Q "
            "(Q1 three months, Q2 six months, Q3 nine months)."
        )
    if missing_metrics:
        notes.append(
            "Some line items had no matching us-gaap tag in companyfacts; they are listed in "
            "missing_metrics and were not estimated or invented."
        )
    if not periods:
        notes.append(
            f"No {periodic_key} {statement_key} facts matched the selected 10-K/10-Q periods."
        )
    return {
        "company": facts_payload.get("entityName"),
        "cik": _padded(cik),
        "statement": statement_key,
        "periodic": periodic_key,
        "limit": limit_i,
        "line_items": [key for key, _unit, _tags in metric_specs],
        "periods": periods,
        "missing_metrics": missing_metrics,
        "notes": notes,
    }


# ── raw concept ───────────────────────────────────────────────────────────────


_TAXONOMY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,32}$")
_TAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}$")


def get_concept(client: EdgarClient, target: str, tag: str, taxonomy: str = "us-gaap") -> dict[str, Any]:
    tax = str(taxonomy or "us-gaap").strip()
    name = str(tag or "").strip()
    if not _TAXONOMY_RE.fullmatch(tax):
        raise EdgarInputError(f"Invalid taxonomy name {tax!r}.")
    if not _TAG_RE.fullmatch(name):
        raise EdgarInputError(f"Invalid XBRL tag name {name!r}.")
    cik = client.resolve_cik(target)
    try:
        data = client.concept(cik, tax, name)
    except EdgarNotFound as exc:
        raise EdgarNotFound(
            f"SEC XBRL companyconcept has no {tax}:{name} for CIK {_padded(cik)}."
        ) from exc
    if not isinstance(data, dict):
        raise EdgarError("SEC XBRL companyconcept returned an unexpected response.", reason="bad_response")
    units = data.get("units") if isinstance(data.get("units"), dict) else {}
    rows: list[dict[str, Any]] = []
    for unit, facts in units.items():
        for fact in facts or []:
            if not isinstance(fact, dict):
                continue
            row: dict[str, Any] = {"unit": unit}
            for field in ("end", "start", "val", "accn", "fy", "fp", "form", "filed", "frame"):
                value = fact.get(field)
                if value is not None and value != "":
                    row[field] = value
            rows.append(row)
    rows.sort(key=lambda r: (str(r.get("end") or ""), str(r.get("filed") or "")), reverse=True)
    truncated = len(rows) > 1000
    rows = rows[:1000]
    return {
        "company": data.get("entityName"),
        "cik": _padded(cik),
        "taxonomy": tax,
        "tag": data.get("tag") or name,
        "label": data.get("label"),
        "description": data.get("description"),
        "units": list(units.keys()),
        "count": len(rows),
        "truncated": truncated,
        "facts": rows,
    }


# ── documents and filing indexes ──────────────────────────────────────────────

_ACCESSION_IN_TEXT = re.compile(r"(\d{10}-\d{2}-\d{6})")
_ACCESSION_DASHED_IN_TEXT = re.compile(r"^(\d{10}-\d{2}-\d{6})$")


def _dash_accession(value: str) -> str:
    raw = str(value or "").strip()
    if ACCESSION_RE.fullmatch(raw):
        return raw
    if ACCESSION_NODASH_RE.fullmatch(raw):
        return f"{raw[:10]}-{raw[10:12]}-{raw[12:]}"
    raise EdgarInputError(f"Not an SEC accession number: {value!r}.")


def _is_index_artifact(name: str) -> bool:
    lower = name.lower()
    if lower.endswith((".zip", ".css", ".js", ".xsd")):
        return True
    if lower == "index.json":
        return True
    if re.fullmatch(r"r\d+\.htm", lower):
        return True
    if re.fullmatch(r"\d{10}-\d{2}-\d{6}\.txt", lower):
        return True
    if re.fullmatch(r"\d{10}-\d{2}-\d{6}-index(?:-headers)?\.html", lower):
        return True
    if re.fullmatch(r"\d{10}-\d{2}-\d{6}-index\.json", lower):
        return True
    if lower in {"filingsummary.xml", "metalinks.json", "report.css", "show.js"}:
        return True
    if re.search(r"_(cal|def|lab|pre|htm)\.xml$", lower):
        return True
    if re.fullmatch(r"image_\d+\.(jpg|jpeg|png|gif)", lower):
        return True
    return False


def _choose_primary(documents: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not documents:
        return None

    def score(document: dict[str, Any]) -> tuple[int, int]:
        lower = str(document.get("name") or "").lower()
        value = 0
        if lower.endswith((".htm", ".html")):
            value += 30
        elif lower.endswith(".xml"):
            value += 10
        elif lower.endswith(".pdf"):
            value += 5
        elif lower.endswith(".txt"):
            value -= 5
        if "exhibit" in lower or lower.startswith(("ex-", "ex99", "ex10", "ex21", "ex31", "ex32")):
            value -= 20
        if re.search(r"a10-kexhibit|exhibit\d", lower):
            value -= 20
        # Shorter, older-style primary names usually win ties.
        return value, -len(lower)

    return max(documents, key=score)


def fetch_filing_index(client: EdgarClient, cik: int, accession: str) -> dict[str, Any]:
    acc = _dash_accession(accession)
    index_url = archives_url(cik, acc)
    data = client.get_json(index_url, kind="documents", key=index_url, hosts=WWW_HOSTS)
    directory = data.get("directory") if isinstance(data, dict) else None
    items = directory.get("item") if isinstance(directory, dict) else None
    if not isinstance(items, list):
        raise EdgarError(
            f"SEC filing index at {index_url} did not contain a document list.",
            reason="bad_response",
        )
    documents: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or _is_index_artifact(name):
            continue
        size_text = str(item.get("size") or "").strip()
        size: int | None = None
        if size_text.isdigit():
            size = int(size_text)
        documents.append(
            {
                "name": name,
                "url": archives_url(cik, acc, quote(name, safe="/")),
                "size_bytes": size,
                "is_primary": False,
            }
        )
    return {"index_url": index_url, "documents": documents, "items_total": len(items), "cik": int(cik), "accession": acc}


def _find_submission_row(client: EdgarClient, cik: int, accession: str) -> dict[str, Any] | None:
    try:
        submissions = client.submissions(cik)
    except EdgarError:
        return None
    for row in _recent_rows(submissions):
        if str(row.get("accessionNumber") or "") == accession:
            return row
    return None


def _page_text(text: str, offset: int, max_chars: int) -> dict[str, Any]:
    total = len(text)
    part = text[offset:offset + max_chars] if offset < total else ""
    end = offset + len(part)
    next_offset = end if end < total else None
    return {
        "total_chars": total,
        "offset": offset,
        "max_chars": max_chars,
        "returned_chars": len(part),
        "truncated": next_offset is not None,
        "next_offset": next_offset,
        "text": part,
    }


def _validate_page(max_chars: Any, offset: Any) -> tuple[int, int]:
    try:
        max_i = int(max_chars)
    except (TypeError, ValueError) as exc:
        raise EdgarInputError("max_chars must be a whole number between 1 and 200000.") from exc
    if max_i < 1 or max_i > MAX_DOCUMENT_CHARS:
        raise EdgarInputError(f"max_chars must be between 1 and {MAX_DOCUMENT_CHARS}.")
    try:
        offset_i = int(offset)
    except (TypeError, ValueError) as exc:
        raise EdgarInputError("offset must be a non-negative whole number.") from exc
    if offset_i < 0:
        raise EdgarInputError("offset must be a non-negative whole number.")
    return max_i, offset_i


def _document_index_response(client: EdgarClient, cik: int, accession: str, index_url: str) -> dict[str, Any]:
    index = fetch_filing_index(client, cik, accession)
    documents = index["documents"]
    return {
        "url": index_url,
        "index_url": index["index_url"],
        "filing": {"cik": _padded(cik), "accession": index["accession"]},
        "documents": documents,
        "document_count": len(documents),
        "note": (
            "Filing document index only (index.json). Pass a document URL, or the filing "
            "accession/CIK:ACCESSION, to read the primary document text."
        ),
    }


def _filing_document_response(client: EdgarClient, cik: int, accession: str,
                              max_chars: int, offset: int) -> dict[str, Any]:
    index = fetch_filing_index(client, cik, accession)
    documents = index["documents"]
    row = _find_submission_row(client, cik, index["accession"])
    primary_url: str | None = None
    primary_name: str | None = None
    if row is not None:
        primary_name = str(row.get("primaryDocument") or "").strip() or None
        if primary_name:
            primary_url = archives_url(cik, index["accession"], quote(primary_name.lstrip("/"), safe="/"))
    if primary_url is None:
        chosen = _choose_primary(documents)
        if chosen is None:
            raise EdgarNotFound(
                f"SEC filing {index['accession']} has no readable documents in its index."
            )
        primary_name = chosen["name"]
        primary_url = chosen["url"]
    # Mark the primary document in the index list where it matches a listed file.
    base_name = (primary_name or "").rsplit("/", 1)[-1]
    for document in documents:
        document["is_primary"] = document["name"] == base_name or document["name"] == primary_name
    try:
        document_text = client.get_document(primary_url)
    except EdgarNotFound:
        # The submissions row may name an XSL-rendered path that is not a physical file; fall
        # back to the best document listed in index.json.
        chosen = _choose_primary(documents)
        if chosen is None or chosen["url"] == primary_url:
            raise
        primary_name, primary_url = chosen["name"], chosen["url"]
        for document in documents:
            document["is_primary"] = document["name"] == primary_name
        document_text = client.get_document(primary_url)
    filing: dict[str, Any] = {
        "cik": _padded(cik),
        "accession": index["accession"],
        "primary_document": primary_name,
        "primary_document_url": primary_url,
    }
    if row is not None:
        filing["form"] = row.get("form")
        filing["filed"] = row.get("filingDate")
    result: dict[str, Any] = {
        "url": primary_url,
        "index_url": index["index_url"],
        "filing": filing,
        "documents": documents,
        "document_count": len(documents),
        "content_type": document_text.get("content_type"),
    }
    result.update(_page_text(str(document_text.get("text") or ""), offset, max_chars))
    return result


def get_document(client: EdgarClient, url_or_accession: str, max_chars: int = 12000,
                 offset: int = 0) -> dict[str, Any]:
    max_i, offset_i = _validate_page(max_chars, offset)
    reference = str(url_or_accession or "").strip()
    if not reference:
        raise EdgarInputError("Give an SEC document URL, filing URL, accession number, or CIK:ACCESSION.")

    if reference.lower().startswith(("http://", "https://")):
        url = validate_url(reference, DOCUMENT_HOSTS)
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host == "www.sec.gov":
            index_match = INDEX_URL_RE.fullmatch(parts.path)
            if index_match:
                cik = int(index_match.group(1))
                accession = _dash_accession(index_match.group(2))
                return _document_index_response(client, cik, accession, url)
            dir_match = FILING_DIR_RE.fullmatch(parts.path)
            if dir_match:
                cik = int(dir_match.group(1))
                accession = _dash_accession(dir_match.group(2))
                return _filing_document_response(client, cik, accession, max_i, offset_i)
        document = client.get_document(url)
        result: dict[str, Any] = {"url": url, "content_type": document.get("content_type")}
        result.update(_page_text(str(document.get("text") or ""), offset_i, max_i))
        return result

    combined = CIK_ACCESSION_RE.fullmatch(reference)
    if combined:
        cik = int(combined.group(1))
        accession = _dash_accession(combined.group(2))
        return _filing_document_response(client, cik, accession, max_i, offset_i)

    if ACCESSION_RE.fullmatch(reference) or ACCESSION_NODASH_RE.fullmatch(reference):
        accession = _dash_accession(reference)
        remembered = _lookup_accession(client, accession)
        if remembered is not None:
            cik = int(remembered["cik"])
            return _filing_document_response(client, cik, accession, max_i, offset_i)
        # Accession numbers for company-filed documents start with the filer's CIK; try that
        # path before asking for an explicit URL.
        prefix = int(accession[:10])
        try:
            return _filing_document_response(client, prefix, accession, max_i, offset_i)
        except EdgarNotFound as exc:
            raise EdgarInputError(
                f"Could not resolve bare accession {accession} to a filing. Pass the filing's "
                "document URL, its index.json URL, or CIK:ACCESSION (for example "
                f"320193:{accession})."
            ) from exc

    raise EdgarInputError(
        "Unrecognised SEC document reference. Use an https://www.sec.gov/Archives/... URL, an "
        "index.json URL, an accession number, or CIK:ACCESSION."
    )


# ── Form 4 insider trades ─────────────────────────────────────────────────────


def _local_name(tag: Any) -> str:
    text = str(tag)
    return text.rsplit("}", 1)[-1] if "}" in text else text


def _child(element: ET.Element, name: str) -> ET.Element | None:
    for child in list(element):
        if _local_name(child.tag) == name:
            return child
    return None


def _descend(element: ET.Element, *names: str) -> ET.Element | None:
    current: ET.Element | None = element
    for name in names:
        if current is None:
            return None
        current = _child(current, name)
    return current


def _node_text(element: ET.Element | None) -> str | None:
    if element is None:
        return None
    text = "".join(element.itertext()).strip()
    return " ".join(text.split()) or None


def _value(element: ET.Element | None, *path: str) -> str | None:
    if element is None:
        return None
    node = _descend(element, *path) if path else element
    return _node_text(node)


def _relationship(root: ET.Element) -> tuple[str | None, str | None]:
    relationship = None
    for element in root.iter():
        if _local_name(element.tag) == "reportingOwnerRelationship":
            relationship = element
            break
    if relationship is None:
        return None, None
    title = _value(relationship, "officerTitle")
    parts: list[str] = []
    if _truthy(_value(relationship, "isDirector")):
        parts.append("Director")
    if _truthy(_value(relationship, "isOfficer")):
        parts.append(f"Officer ({title})" if title else "Officer")
    if _truthy(_value(relationship, "isTenPercentOwner")):
        parts.append("10% Owner")
    if _truthy(_value(relationship, "isOther")):
        parts.append(_value(relationship, "otherText") or "Other")
    return (", ".join(parts) or None), title


def parse_form4(xml_text: str) -> dict[str, Any]:
    """Parse one Form 4 ownershipDocument XML into an issuer/owner header + transaction rows."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid XML: {exc}") from exc
    if _local_name(root.tag) != "ownershipDocument":
        raise ValueError("not an ownershipDocument XML document")
    period = _value(root, "periodOfReport")
    issuer = _value(root, "issuer", "issuerName")
    issuer_ticker = _value(root, "issuer", "issuerTradingSymbol")
    owner_name = None
    owner_cik = None
    for element in root.iter():
        if _local_name(element.tag) == "reportingOwner":
            owner_name = _value(element, "reportingOwnerId", "rptOwnerName")
            owner_cik = _value(element, "reportingOwnerId", "rptOwnerCik")
            break
    relationship, officer_title = _relationship(root)

    transactions: list[dict[str, Any]] = []
    for element in root.iter():
        name = _local_name(element.tag)
        if name not in {"nonDerivativeTransaction", "derivativeTransaction"}:
            continue
        transactions.append(
            {
                "kind": "transaction",
                "transaction_date": _value(element, "transactionDate", "value") or period,
                "code": _value(element, "transactionCoding", "transactionCode"),
                "security": _value(element, "securityTitle", "value"),
                "shares": _number(_value(element, "transactionAmounts", "transactionShares", "value")),
                "price": _number(
                    _value(element, "transactionAmounts", "transactionPricePerShare", "value")
                ),
                "acquired_or_disposed": _value(
                    element, "transactionAmounts", "transactionAcquiredDisposedCode", "value"
                ),
                "ownership_after": _number(
                    _value(element, "postTransactionAmounts", "sharesOwnedFollowingTransaction", "value")
                ),
                "direct_or_indirect": _value(element, "ownershipNature", "directOrIndirectOwnership", "value"),
                "derivative": name == "derivativeTransaction",
            }
        )
    for element in root.iter():
        name = _local_name(element.tag)
        if name not in {"nonDerivativeHolding", "derivativeHolding"}:
            continue
        transactions.append(
            {
                "kind": "holding",
                "transaction_date": period,
                "code": None,
                "security": _value(element, "securityTitle", "value"),
                "shares": None,
                "price": None,
                "acquired_or_disposed": None,
                "ownership_after": _number(
                    _value(element, "postTransactionAmounts", "sharesOwnedFollowingTransaction", "value")
                ),
                "direct_or_indirect": _value(element, "ownershipNature", "directOrIndirectOwnership", "value"),
                "derivative": name == "derivativeHolding",
                "note": "holding reported without a transaction",
            }
        )
    return {
        "issuer": issuer,
        "issuer_ticker": issuer_ticker,
        "reporting_owner": owner_name,
        "owner_cik": owner_cik,
        "relationship": relationship,
        "officer_title": officer_title,
        "period": period,
        "transactions": transactions,
    }


def _form4_candidates(cik: int, row: dict[str, Any]) -> list[str]:
    accession = str(row.get("accessionNumber") or "").strip()
    doc = str(row.get("primaryDocument") or "").strip()
    if not accession or not doc:
        return []
    parts = doc.split("/")
    if len(parts) > 1 and parts[0].lower().startswith("xsl"):
        raw = "/".join(parts[1:])
    else:
        raw = doc
    if raw.lower().endswith(".xml"):
        return [archives_url(cik, accession, quote(raw, safe="/"))]
    return []


def _load_form4(client: EdgarClient, cik: int, row: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Best-effort fetch + parse of one Form 4. Returns (parsed, xml_url, error)."""
    accession = str(row.get("accessionNumber") or "").strip()
    candidates = _form4_candidates(cik, row)
    last_error: str | None = None

    def attempt(url: str) -> dict[str, Any] | None:
        nonlocal last_error
        try:
            text = client.get_raw_document(url)
        except EdgarNotFound:
            last_error = "ownership XML not found"
            return None
        try:
            return parse_form4(text)
        except ValueError as exc:
            last_error = str(exc)
            return None

    tried: set[str] = set()
    for url in candidates:
        tried.add(url)
        parsed = attempt(url)
        if parsed is not None:
            return parsed, url, None
    # Fallback: ask the filing's index.json for its XML files (form4.xml, primary_doc.xml, ...).
    try:
        index = fetch_filing_index(client, cik, accession)
    except EdgarError as exc:
        return None, None, last_error or str(exc)
    xml_docs = [
        document for document in index["documents"]
        if str(document["name"]).lower().endswith(".xml")
        and document["url"] not in tried
        and not str(document["name"]).lower().endswith("-index.xml")
    ]
    # Prefer names that look like the ownership document.
    xml_docs.sort(key=lambda d: (
        0 if "form4" in d["name"].lower() or "ownership" in d["name"].lower() else 1,
        len(d["name"]),
    ))
    for document in xml_docs[:3]:
        parsed = attempt(document["url"])
        if parsed is not None:
            return parsed, document["url"], None
    return None, None, last_error or "no Form 4 XML ownership document found"


def get_insider_trades(client: EdgarClient, target: str, limit: int = 25) -> dict[str, Any]:
    cik = client.resolve_cik(target)
    submissions = client.submissions(cik)
    rows = _recent_rows(submissions)
    _remember_accessions(client, cik, rows[:100])
    form4_rows = [
        row for row in rows
        if str(row.get("form") or "").strip().upper() in {"4", "4/A"}
    ]
    try:
        limit_i = int(limit)
    except (TypeError, ValueError) as exc:
        raise EdgarInputError("limit must be a whole number between 1 and 100.") from exc
    if limit_i < 1:
        raise EdgarInputError("limit must be at least 1.")
    limit_i = min(limit_i, 100)
    selected = form4_rows[:limit_i]
    _remember_accessions(client, cik, selected)

    trades: list[dict[str, Any]] = []
    parsed_count = 0
    failed_count = 0
    company = _entity_name(submissions)
    for row in selected:
        accession = str(row.get("accessionNumber") or "").strip()
        form = str(row.get("form") or "").strip()
        filed = str(row.get("filingDate") or "").strip()
        primary = str(row.get("primaryDocument") or "").strip()
        rendered_url = (
            archives_url(cik, accession, quote(primary.lstrip("/"), safe="/"))
            if primary
            else archives_url(cik, accession)
        )
        base: dict[str, Any] = {
            "form": form,
            "filed": filed,
            "accession": accession,
            "url": rendered_url,
        }
        parsed, xml_url, error = _load_form4(client, cik, row)
        if parsed is None:
            failed_count += 1
            trades.append(
                {
                    **base,
                    "filer": None,
                    "reporting_owner": None,
                    "filer_cik": None,
                    "relationship": None,
                    "officer_title": None,
                    "issuer": company,
                    "issuer_ticker": None,
                    "transaction_date": None,
                    "code": None,
                    "security": None,
                    "shares": None,
                    "price": None,
                    "acquired_or_disposed": None,
                    "ownership_after": None,
                    "direct_or_indirect": None,
                    "derivative": None,
                    "parse_error": error or "Form 4 XML could not be parsed",
                }
            )
            continue
        parsed_count += 1
        owner = parsed.get("reporting_owner")
        relationship = parsed.get("relationship")
        officer_title = parsed.get("officer_title")
        issuer = parsed.get("issuer") or company
        issuer_ticker = parsed.get("issuer_ticker")
        transactions = parsed.get("transactions") or []
        if not transactions:
            trades.append(
                {
                    **base,
                    "filer": owner,
                    "reporting_owner": owner,
                    "filer_cik": parsed.get("owner_cik"),
                    "relationship": relationship,
                    "officer_title": officer_title,
                    "issuer": issuer,
                    "issuer_ticker": issuer_ticker,
                    "transaction_date": parsed.get("period"),
                    "code": None,
                    "security": None,
                    "shares": None,
                    "price": None,
                    "acquired_or_disposed": None,
                    "ownership_after": None,
                    "direct_or_indirect": None,
                    "derivative": None,
                    "xml_url": xml_url,
                    "note": "No transactions or holdings were parsed from this ownership document.",
                }
            )
            continue
        for transaction in transactions:
            row_out: dict[str, Any] = {
                **base,
                "filer": owner,
                "reporting_owner": owner,
                "filer_cik": parsed.get("owner_cik"),
                "relationship": relationship,
                "officer_title": officer_title,
                "issuer": issuer,
                "issuer_ticker": issuer_ticker,
                "transaction_date": transaction.get("transaction_date"),
                "code": transaction.get("code"),
                "security": transaction.get("security"),
                "shares": transaction.get("shares"),
                "price": transaction.get("price"),
                "acquired_or_disposed": transaction.get("acquired_or_disposed"),
                "ownership_after": transaction.get("ownership_after"),
                "direct_or_indirect": transaction.get("direct_or_indirect"),
                "derivative": transaction.get("derivative"),
                "xml_url": xml_url,
            }
            if transaction.get("note"):
                row_out["note"] = transaction["note"]
            trades.append(row_out)

    return {
        "company": company,
        "cik": _padded(cik),
        "form_types": ["4", "4/A"],
        "checked_filings": len(selected),
        "parsed_filings": parsed_count,
        "failed_filings": failed_count,
        "count": len(trades),
        "trades": trades,
        "note": (
            "Form 4 rows are parsed best-effort from each filing's ownership XML; prices for "
            "non-sale codes (gifts, awards) are often absent. Filings that cannot be parsed are "
            "listed with null fields, their URLs and parse_error."
        ),
    }


# ── filing changes ────────────────────────────────────────────────────────────


def get_filing_changes(client: EdgarClient, target: str, since_days: int = 7,
                       *, today: date | None = None) -> dict[str, Any]:
    try:
        days = int(since_days)
    except (TypeError, ValueError) as exc:
        raise EdgarInputError("since_days must be a whole number between 1 and 365.") from exc
    if days < 1 or days > 365:
        raise EdgarInputError("since_days must be between 1 and 365.")
    cik = client.resolve_cik(target)
    submissions = client.submissions(cik)
    rows = _recent_rows(submissions)
    _remember_accessions(client, cik, rows[:100])
    now = today or _today()
    cutoff = now - timedelta(days=days)
    cutoff_text = cutoff.isoformat()
    changed = [row for row in rows if str(row.get("filingDate") or "") >= cutoff_text]
    filings = [_filing_row(cik, row) for row in changed]
    _remember_accessions(client, cik, changed)
    groups: dict[str, list[dict[str, Any]]] = {}
    for filing in filings:
        form = str(filing.get("form") or "").strip() or "(unknown)"
        groups.setdefault(form, []).append(filing)
    by_form = {form: len(items) for form, items in groups.items()}
    ordered_groups = {
        form: groups[form]
        for form in sorted(groups.keys(), key=lambda f: (-by_form[f], f))
    }
    return {
        "company": _entity_name(submissions),
        "cik": _padded(cik),
        "since_days": days,
        "since_date": cutoff_text,
        "today": now.isoformat(),
        "total": len(filings),
        "by_form": by_form,
        "groups": ordered_groups,
        "filings": filings,
    }


__all__ = [
    "STATEMENT_METRICS",
    "fetch_filing_index",
    "get_company",
    "get_concept",
    "get_document",
    "get_filing_changes",
    "get_filings",
    "get_financials",
    "get_insider_trades",
    "normalize_forms",
    "parse_form4",
    "search",
]
