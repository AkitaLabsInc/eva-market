"""openFDA enforcement search, NHTSA VIN decode/recalls and a local watchlist.

All requests use stdlib urllib against fixed HTTPS hosts with a short timeout and a
plugin User-Agent. No tool argument is ever treated as a URL.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

PLUGIN_NAME = "recall-watch"
USER_AGENT = "Eva Recall Watch/0.1 (+https://github.com/AkitaLabsInc/eva-market)"
MAX_LIMIT = 100
MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULTS = {
    "request_timeout_seconds": 15,
    "fda_api_key": "",
    "max_watch_items": 50,
}

FDA_BASE = "https://api.fda.gov"
VPIC_BASE = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/"
NHTSA_RECALLS_BASE = "https://api.nhtsa.gov/recalls/recallsByVehicle"
VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")

Fetcher = Callable[..., tuple[int, dict[str, str], bytes]]


class RecallError(RuntimeError):
    """An expected recall-watch failure (bad input, upstream error, missing item)."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def urllib_fetch(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 15.0,
) -> tuple[int, dict[str, str], bytes]:
    """Perform one HTTPS request and return ``(status, headers, body)``."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise RecallError("Refusing to fetch a non-HTTPS URL", reason="blocked_url")
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise RecallError("Upstream response is too large", reason="too_large")
            return (
                int(getattr(response, "status", 200) or 200),
                {str(k): str(v) for k, v in response.headers.items()},
                raw,
            )
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(MAX_BODY_BYTES)
        except Exception:  # noqa: BLE001 - best effort error body
            raw = b""
        return int(exc.code), {str(k): str(v) for k, v in (exc.headers or {}).items()}, raw
    except RecallError:
        raise
    except urllib.error.URLError as exc:
        reason = "timeout" if isinstance(getattr(exc, "reason", None), TimeoutError) else "network"
        raise RecallError(f"Request failed: {type(exc).__name__}", reason=reason) from exc
    except (TimeoutError, OSError) as exc:
        raise RecallError(f"Request failed: {type(exc).__name__}", reason="network") from exc


def _safe_url(url: str, prefix: str) -> str:
    if not url.startswith(prefix):
        raise RecallError("Refusing to fetch an unexpected URL", reason="blocked_url")
    return url


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _iso_date(value: Any) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text


def _us_date(value: Any) -> str:
    text = str(value or "").strip()
    match = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", text)
    if match:
        return f"{match.group(3)}-{match.group(1)}-{match.group(2)}"
    return text


def _iso_ts(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError):
        return None


def _detail(data: Any) -> str:
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            for key in ("message", "code"):
                value = error.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()[:200]
        if isinstance(error, str) and error.strip():
            return error.strip()[:200]
        for key in ("message", "detail", "Message"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200]
    return ""


def _upstream_error(source: str, status: int, data: Any) -> RecallError:
    detail = _detail(data)
    if status == 429:
        reason = "rate_limited"
    elif status == 400:
        reason = "invalid_query"
    elif status in (401, 403):
        reason = "auth"
    else:
        reason = "http"
    message = f"{source}: HTTP {status}" + (f" — {detail}" if detail else "")
    return RecallError(message, reason=reason, status=status)


def _fda_row(row: dict[str, Any]) -> dict[str, Any]:
    openfda = row.get("openfda") if isinstance(row.get("openfda"), dict) else {}
    return {
        "recall_number": _clean(row.get("recall_number")) or "",
        "status": _clean(row.get("status")) or "",
        "classification": _clean(row.get("classification")) or "",
        "product_type": _clean(row.get("product_type")) or "",
        "product_description": _clean(row.get("product_description")) or "",
        "reason_for_recall": _clean(row.get("reason_for_recall")) or "",
        "recalling_firm": _clean(row.get("recalling_firm")) or "",
        "report_date": _iso_date(row.get("report_date")),
        "recall_initiation_date": _iso_date(row.get("recall_initiation_date")),
        "center_classification_date": _iso_date(row.get("center_classification_date")),
        "voluntary_mandated": _clean(row.get("voluntary_mandated")) or "",
        "distribution_pattern": _clean(row.get("distribution_pattern")) or "",
        "state": _clean(row.get("state")) or "",
        "country": _clean(row.get("country")) or "",
        "event_id": _clean(row.get("event_id")) or "",
        "brands": [str(item) for item in (openfda.get("brand_name") or []) if item],
        "generic_names": [str(item) for item in (openfda.get("generic_name") or []) if item],
    }


def _nhtsa_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "campaign_number": _clean(row.get("NHTSACampaignNumber")) or "",
        "component": _clean(row.get("Component")) or "",
        "summary": _clean(row.get("Summary")) or "",
        "consequence": _clean(row.get("Consequence")) or "",
        "remedy": _clean(row.get("Remedy")) or "",
        "notes": _clean(row.get("Notes")) or "",
        "report_received_date": _us_date(row.get("ReportReceivedDate")),
        "make": _clean(row.get("Make")) or "",
        "model": _clean(row.get("Model")) or "",
        "model_year": _int_or_none(row.get("ModelYear")),
        "manufacturer": _clean(row.get("Manufacturer")) or "",
        "park_it": bool(row.get("parkIt")),
        "park_outside": bool(row.get("parkOutSide")),
        "over_the_air_update": bool(row.get("overTheAirUpdate")),
    }


class RecallStore:
    """Settings, HTTP calls and the local SQLite watchlist."""

    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher or urllib_fetch
        self._clock = clock
        self._settings = self._read_settings()
        self._watch_ready = False

    # -- settings / storage ------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001 - tolerate odd settings implementations
                continue
            if value is not None:
                out[key] = value
        return out

    def _timeout(self) -> float:
        value = _float_or_none(self._settings.get("request_timeout_seconds"))
        if value is None:
            value = 15.0
        return max(1.0, min(value, 120.0))

    def _api_key(self) -> str:
        return str(self._settings.get("fda_api_key") or "").strip()

    def _limit(self, value: Any, default: int = 10) -> int:
        number = _int_or_none(value)
        if number is None:
            number = default
        return max(1, min(number, MAX_LIMIT))

    def _max_watch_items(self) -> int:
        number = _int_or_none(self._settings.get("max_watch_items"))
        if number is None:
            number = 50
        return max(1, min(number, 500))

    def _data_dir(self) -> Path:
        data_dir = getattr(self._services, "data_dir", None)
        if not data_dir:
            home = getattr(self._services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / PLUGIN_NAME
        path = Path(data_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path

    @contextmanager
    def _watch_db(self):
        con = sqlite3.connect(str(self._data_dir() / "recall.db"), timeout=5)
        con.row_factory = sqlite3.Row
        try:
            if not self._watch_ready:
                con.execute(
                    "CREATE TABLE IF NOT EXISTS watchlist ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "kind TEXT NOT NULL, "
                    "category TEXT NOT NULL DEFAULT '', "
                    "search TEXT NOT NULL DEFAULT '', "
                    "make TEXT NOT NULL DEFAULT '', "
                    "model TEXT NOT NULL DEFAULT '', "
                    "year INTEGER, "
                    "label TEXT NOT NULL DEFAULT '', "
                    "created_at INTEGER NOT NULL)"
                )
                con.commit()
                self._watch_ready = True
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    # -- HTTP --------------------------------------------------------------

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        source: str,
        headers: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, Any]:
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            merged.update(headers)
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            merged["Content-Type"] = "application/json"
        try:
            status, _resp_headers, raw = self._fetcher(
                method, url, headers=merged, body=body, timeout=self._timeout()
            )
        except RecallError:
            raise
        except Exception as exc:  # noqa: BLE001 - injected fetchers / transport failures
            raise RecallError(f"{source}: request failed ({type(exc).__name__})", reason="network") from exc
        data: Any = None
        if raw:
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except (ValueError, TypeError):
                data = None
        return int(status), data

    # -- openFDA -----------------------------------------------------------

    def fda(self, *, category: str = "food", search: str = "", limit: int = 10) -> dict[str, Any]:
        category = str(category or "").strip().lower()
        if category not in ("food", "drug"):
            raise RecallError("category must be 'food' or 'drug'", reason="invalid_arguments")
        search = str(search or "").strip()
        if len(search) > 1000:
            raise RecallError("search expression is too long (max 1000 characters)", reason="invalid_arguments")
        limit = self._limit(limit)
        params: dict[str, Any] = {"limit": limit}
        if search:
            params["search"] = search
        if self._api_key():
            params["api_key"] = self._api_key()
        prefix = f"{FDA_BASE}/{category}/enforcement.json?"
        url = _safe_url(f"{prefix}{urllib.parse.urlencode(params)}", prefix)
        source = f"openFDA {category} enforcement"
        status, data = self._fetch("GET", url, source=source)
        if (
            status == 404
            and isinstance(data, dict)
            and isinstance(data.get("error"), dict)
            and data["error"].get("code") == "NOT_FOUND"
        ):
            return {
                "source": f"openfda_{category}",
                "category": category,
                "search": search,
                "limit": limit,
                "total": 0,
                "count": 0,
                "recalls": [],
            }
        if status != 200:
            raise _upstream_error(source, status, data)
        if not isinstance(data, dict):
            raise RecallError(f"{source}: unexpected response shape", reason="parse")
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        meta_results = meta.get("results") if isinstance(meta.get("results"), dict) else {}
        total = _int_or_none(meta_results.get("total")) or 0
        rows = data.get("results") if isinstance(data.get("results"), list) else []
        recalls = [_fda_row(row) for row in rows if isinstance(row, dict)]
        return {
            "source": f"openfda_{category}",
            "category": category,
            "search": search,
            "limit": limit,
            "total": total,
            "count": len(recalls),
            "recalls": recalls,
        }

    # -- NHTSA -------------------------------------------------------------

    def vin(self, vin: str) -> dict[str, Any]:
        value = str(vin or "").strip().upper()
        if not VIN_RE.match(value):
            raise RecallError(
                "VIN must be 17 characters using letters and digits (I, O and Q are not used)",
                reason="invalid_vin",
            )
        url = _safe_url(f"{VPIC_BASE}{value}?format=json", VPIC_BASE)
        source = "NHTSA vPIC VIN decode"
        status, data = self._fetch("GET", url, source=source)
        if status != 200:
            raise _upstream_error(source, status, data)
        if not isinstance(data, dict):
            raise RecallError(f"{source}: unexpected response shape", reason="parse")
        results = data.get("Results") if isinstance(data.get("Results"), list) else []
        if not results or not isinstance(results[0], dict):
            raise RecallError(f"{source}: no decode result for VIN {value}", reason="not_found")
        row = results[0]
        vehicle = {
            "vin": _clean(row.get("VIN")) or value,
            "make": _clean(row.get("Make")),
            "model": _clean(row.get("Model")),
            "model_year": _int_or_none(row.get("ModelYear")),
            "series": _clean(row.get("Series")),
            "trim": _clean(row.get("Trim")),
            "body_class": _clean(row.get("BodyClass")),
            "vehicle_type": _clean(row.get("VehicleType")),
            "fuel_type_primary": _clean(row.get("FuelTypePrimary")),
            "engine_hp": _float_or_none(row.get("EngineHP")),
            "displacement_l": _float_or_none(row.get("DisplacementL")),
            "plant_country": _clean(row.get("PlantCountry")),
            "manufacturer": _clean(row.get("Manufacturer")),
        }
        error_code = _clean(row.get("ErrorCode")) or ""
        return {
            "source": "nhtsa_vpic",
            "vin": value,
            "vehicle": vehicle,
            "clean_decode": error_code in ("", "0"),
            "error_code": error_code,
            "error_text": _clean(row.get("ErrorText")),
            "additional_error_text": _clean(row.get("AdditionalErrorText")),
        }

    def vehicle(self, *, make: str, model: str, year: int, limit: int = 20) -> dict[str, Any]:
        make = str(make or "").strip()
        model = str(model or "").strip()
        if not make or len(make) > 60:
            raise RecallError("make is required (max 60 characters)", reason="invalid_arguments")
        if not model or len(model) > 60:
            raise RecallError("model is required (max 60 characters)", reason="invalid_arguments")
        year_num = _int_or_none(year)
        if year_num is None or year_num < 1900 or year_num > 2100:
            raise RecallError("year must be an integer model year between 1900 and 2100", reason="invalid_arguments")
        limit = self._limit(limit, default=20)
        params = urllib.parse.urlencode({"make": make, "model": model, "modelYear": year_num})
        prefix = f"{NHTSA_RECALLS_BASE}?"
        url = _safe_url(f"{prefix}{params}", prefix)
        source = "NHTSA recalls"
        status, data = self._fetch("GET", url, source=source)
        if status != 200:
            raise _upstream_error(source, status, data)
        if not isinstance(data, dict):
            raise RecallError(f"{source}: unexpected response shape", reason="parse")
        rows = data.get("results") if isinstance(data.get("results"), list) else []
        all_recalls = [_nhtsa_row(row) for row in rows if isinstance(row, dict)]
        recalls = all_recalls[:limit]
        total = _int_or_none(data.get("Count"))
        if total is None:
            total = len(all_recalls)
        return {
            "source": "nhtsa_recalls",
            "query": {"make": make, "model": model, "year": year_num},
            "limit": limit,
            "total": total,
            "count": len(recalls),
            "recalls": recalls,
        }

    # -- watchlist ---------------------------------------------------------

    def _watch_row(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["created_iso"] = _iso_ts(item.get("created_at"))
        return item

    def _watch_items(self) -> list[dict[str, Any]]:
        with self._watch_db() as con:
            rows = con.execute("SELECT * FROM watchlist ORDER BY id").fetchall()
        return [self._watch_row(row) for row in rows]

    def _watch_count(self) -> int:
        with self._watch_db() as con:
            return int(con.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0])

    def _watch_add(
        self,
        *,
        kind: str | None,
        category: str,
        search: str,
        make: str,
        model: str,
        year: int | None,
        label: str,
    ) -> dict[str, Any]:
        kind_value = str(kind or "").strip().lower()
        if kind_value not in ("fda", "vehicle"):
            raise RecallError("kind must be 'fda' or 'vehicle' when adding a watch item", reason="invalid_arguments")
        category_value = str(category or "food").strip().lower()
        search_value = str(search or "").strip()
        make_value = str(make or "").strip()
        model_value = str(model or "").strip()
        label_value = str(label or "").strip()[:80]
        year_value: int | None = None
        if kind_value == "fda":
            if category_value not in ("food", "drug"):
                raise RecallError("category must be 'food' or 'drug'", reason="invalid_arguments")
            if not search_value or len(search_value) > 1000:
                raise RecallError("search is required for an fda watch item (max 1000 characters)", reason="invalid_arguments")
            label_value = label_value or f"fda {category_value}: {search_value[:60]}"
            make_value = model_value = ""
        else:
            category_value = ""
            search_value = ""
            if not make_value or not model_value or len(make_value) > 60 or len(model_value) > 60:
                raise RecallError("make and model are required for a vehicle watch item (max 60 characters each)", reason="invalid_arguments")
            year_value = _int_or_none(year)
            if year_value is None or year_value < 1900 or year_value > 2100:
                raise RecallError("year must be an integer model year between 1900 and 2100", reason="invalid_arguments")
            label_value = label_value or f"{make_value} {model_value} {year_value}"

        with self._watch_db() as con:
            rows = con.execute(
                "SELECT * FROM watchlist WHERE kind = ? AND category = ? AND lower(search) = ? "
                "AND lower(make) = ? AND lower(model) = ? AND COALESCE(year, 0) = ? ORDER BY id",
                (kind_value, category_value, search_value.lower(), make_value.lower(), model_value.lower(),
                 year_value or 0),
            ).fetchall()
            if rows:
                item = self._watch_row(rows[0])
                item["created"] = False
                return item
            existing = int(con.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0])
            if existing >= self._max_watch_items():
                raise RecallError(
                    f"watchlist is full ({self._max_watch_items()} items); remove an item first",
                    reason="watchlist_full",
                )
            now = int(self._clock())
            cursor = con.execute(
                "INSERT INTO watchlist (kind, category, search, make, model, year, label, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (kind_value, category_value, search_value, make_value, model_value, year_value,
                 label_value, now),
            )
            new_id = int(cursor.lastrowid)
        item = {
            "id": new_id,
            "kind": kind_value,
            "category": category_value,
            "search": search_value,
            "make": make_value,
            "model": model_value,
            "year": year_value,
            "label": label_value,
            "created_at": now,
            "created_iso": _iso_ts(now),
            "created": True,
        }
        return item

    def watchlist(
        self,
        *,
        action: str = "list",
        kind: str | None = None,
        category: str = "food",
        search: str = "",
        make: str = "",
        model: str = "",
        year: int | None = None,
        label: str = "",
        item_id: int | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        action_value = str(action or "list").strip().lower()
        if action_value == "list":
            items = self._watch_items()
            return {"action": "list", "count": len(items), "items": items}
        if action_value == "add":
            item = self._watch_add(kind=kind, category=category, search=search,
                                   make=make, model=model, year=year, label=label)
            created = bool(item.pop("created"))
            return {"action": "add", "created": created, "item": item, "count": self._watch_count()}
        if action_value == "remove":
            remove_id = _int_or_none(item_id)
            if remove_id is None:
                raise RecallError("id is required to remove a watch item", reason="invalid_arguments")
            with self._watch_db() as con:
                cursor = con.execute("DELETE FROM watchlist WHERE id = ?", (remove_id,))
            if cursor.rowcount == 0:
                raise RecallError(f"watch item {remove_id} was not found", reason="not_found")
            return {"action": "remove", "removed": remove_id, "count": self._watch_count()}
        if action_value == "check":
            items = self._watch_items()
            per_limit = max(1, min(_int_or_none(limit) or 5, 25))
            reports: list[dict[str, Any]] = []
            total = 0
            for item in items:
                try:
                    if item["kind"] == "fda":
                        result = self.fda(category=item["category"], search=item["search"], limit=per_limit)
                    else:
                        result = self.vehicle(make=item["make"], model=item["model"],
                                              year=item.get("year") or 0, limit=per_limit)
                    matches = result["recalls"]
                    total += len(matches)
                    reports.append({"item": item, "count": len(matches),
                                    "total": result["total"], "matches": matches})
                except RecallError as exc:
                    reports.append({"item": item, "count": 0, "error": str(exc),
                                    "reason": exc.reason, "matches": []})
            return {"action": "check", "checked": len(reports), "matches": total, "items": reports}
        raise RecallError("action must be list, add, remove or check", reason="invalid_arguments")

    # -- status ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        key = bool(self._api_key())
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "sources": {
                "openfda": {
                    "base_url": FDA_BASE,
                    "categories": ["food", "drug"],
                    "endpoints": [f"{FDA_BASE}/food/enforcement.json", f"{FDA_BASE}/drug/enforcement.json"],
                    "api_key_required": False,
                    "api_key_configured": key,
                },
                "nhtsa_vpic": {
                    "base_url": "https://vpic.nhtsa.dot.gov/api/vehicles",
                    "api_key_required": False,
                },
                "nhtsa_recalls": {
                    "base_url": "https://api.nhtsa.gov/recalls",
                    "api_key_required": False,
                },
            },
            "limits": {"max_limit": MAX_LIMIT, "request_timeout_seconds": self._timeout()},
            "watchlist": {"items": self._watch_count(), "max_items": self._max_watch_items()},
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "fda_api_key_configured": key,
            },
        }
