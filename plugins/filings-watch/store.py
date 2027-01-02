"""SEC EDGAR ticker lookup, recent filings and company facts.

All requests use stdlib urllib against fixed HTTPS hosts (www.sec.gov, data.sec.gov)
with a timeout and the configured SEC User-Agent. No tool argument is ever treated as
a URL. The company ticker map is cached in the plugin data directory.
"""
from __future__ import annotations

import difflib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

PLUGIN_NAME = "filings-watch"
DEFAULT_SEC_USER_AGENT = "Eva Research contact@example.invalid"
MAX_LIMIT = 100
MAX_BODY_BYTES = 32 * 1024 * 1024
DEFAULTS = {
    "sec_user_agent": DEFAULT_SEC_USER_AGENT,
    "request_timeout_seconds": 20,
    "ticker_cache_ttl_hours": 168,
}

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_PREFIX = "https://data.sec.gov/submissions/CIK"
SUBMISSIONS_URL = SUBMISSIONS_PREFIX + "{cik}.json"
FACTS_PREFIX = "https://data.sec.gov/api/xbrl/companyfacts/CIK"
FACTS_URL = FACTS_PREFIX + "{cik}.json"
ARCHIVES_PREFIX = "https://www.sec.gov/Archives/edgar/data/"

Fetcher = Callable[..., tuple[int, dict[str, str], bytes]]


class FilingsError(RuntimeError):
    """An expected filings-watch failure (bad input, unknown ticker, upstream error)."""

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
    timeout: float = 20.0,
) -> tuple[int, dict[str, str], bytes]:
    """Perform one HTTPS request and return ``(status, headers, body)``."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise FilingsError("Refusing to fetch a non-HTTPS URL", reason="blocked_url")
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise FilingsError("Upstream response is too large", reason="too_large")
            return (
                int(getattr(response, "status", 200) or 200),
                {str(k): str(v) for k, v in response.headers.items()},
                raw,
            )
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(1024 * 1024)
        except Exception:  # noqa: BLE001 - best effort error body
            raw = b""
        return int(exc.code), {str(k): str(v) for k, v in (exc.headers or {}).items()}, raw
    except FilingsError:
        raise
    except urllib.error.URLError as exc:
        reason = "timeout" if isinstance(getattr(exc, "reason", None), TimeoutError) else "network"
        raise FilingsError(f"Request failed: {type(exc).__name__}", reason=reason) from exc
    except (TimeoutError, OSError) as exc:
        raise FilingsError(f"Request failed: {type(exc).__name__}", reason="network") from exc


def _safe_url(url: str, prefix: str) -> str:
    if not url.startswith(prefix):
        raise FilingsError("Refusing to fetch an unexpected URL", reason="blocked_url")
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


def _iso_ts(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError):
        return None


def _cik10(cik: int) -> str:
    return f"{int(cik):010d}"


def _detail(data: Any) -> str:
    if isinstance(data, dict):
        for key in ("message", "error", "detail", "Message"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:240]
            if isinstance(value, dict):
                msg = value.get("message")
                if isinstance(msg, str) and msg.strip():
                    return msg.strip()[:240]
    return ""


def _upstream_error(source: str, status: int, data: Any) -> FilingsError:
    detail = _detail(data)
    if status == 429:
        reason = "rate_limited"
    elif status == 404:
        reason = "not_found"
    elif status in (401, 403):
        reason = "auth"
    else:
        reason = "http"
    message = f"{source}: HTTP {status}" + (f" — {detail}" if detail else "")
    return FilingsError(message, reason=reason, status=status)


def parse_forms(value: Any) -> list[str]:
    """Parse a CSV of SEC form types (e.g. '10-K,8-K'); empty means no filter."""
    raw = str(value or "").strip()
    if not raw:
        return []
    out: list[str] = []
    for token in raw.split(","):
        form = token.strip().upper()
        if not form:
            continue
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9/\-]{0,14}", form):
            raise FilingsError(
                f"invalid form filter '{token.strip()}' (use values like 10-K, 10-Q, 8-K)",
                reason="invalid_arguments",
            )
        if form not in out:
            out.append(form)
    return out


def _form_matches(form: Any, tokens: list[str]) -> bool:
    if not tokens:
        return True
    value = str(form or "").strip().upper()
    if not value:
        return False
    return any(value == token or value.startswith(token + "/") for token in tokens)


def _filing_row(row: dict[str, Any], cik: int) -> dict[str, Any]:
    accession = str(row.get("accessionNumber") or "").strip()
    primary = str(row.get("primaryDocument") or "").strip()
    url = ""
    if accession and primary:
        compact = accession.replace("-", "")
        if re.fullmatch(r"[0-9A-Za-z]+", compact):
            url = (
                f"{ARCHIVES_PREFIX}{cik}/{compact}/"
                f"{urllib.parse.quote(primary, safe='/')}"
            )
    is_xbrl = row.get("isXBRL")
    return {
        "accession_number": accession,
        "form": str(row.get("form") or "").strip(),
        "filing_date": _clean(row.get("filingDate")),
        "report_date": _clean(row.get("reportDate")),
        "acceptance_datetime": _clean(row.get("acceptanceDateTime")),
        "primary_document": primary or None,
        "primary_doc_description": _clean(row.get("primaryDocDescription")),
        "items": _clean(row.get("items")),
        "is_xbrl": bool(is_xbrl) if is_xbrl is not None else None,
        "url": url or None,
    }


class FilingsStore:
    """Settings, ticker cache and the three SEC EDGAR calls."""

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

    # -- settings / cache --------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001
                continue
            if value is not None:
                out[key] = value
        return out

    def _timeout(self) -> float:
        try:
            value = float(self._settings.get("request_timeout_seconds"))
        except (TypeError, ValueError):
            value = 20.0
        return max(1.0, min(value, 120.0))

    def _ttl_hours(self) -> int:
        value = _int_or_none(self._settings.get("ticker_cache_ttl_hours"))
        if value is None:
            value = 168
        return max(0, min(value, 24 * 365))

    def _user_agent(self) -> str:
        raw = " ".join(str(self._settings.get("sec_user_agent") or "").split())
        if not raw:
            raw = DEFAULT_SEC_USER_AGENT
        return raw[:200]

    def _limit(self, value: Any, default: int = 10) -> int:
        number = _int_or_none(value)
        if number is None:
            number = default
        return max(1, min(number, MAX_LIMIT))

    def _data_dir(self) -> Path:
        data_dir = getattr(self._services, "data_dir", None)
        if not data_dir:
            home = getattr(self._services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / PLUGIN_NAME
        path = Path(data_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _cache_path(self) -> Path:
        return self._data_dir() / "company_tickers.json"

    def _load_cache(self) -> dict[str, Any] | None:
        path = self._cache_path()
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("tickers"), dict):
            return None
        return data

    def _write_cache(self, payload: dict[str, Any]) -> None:
        path = self._cache_path()
        temp = path.with_name(path.name + ".tmp")
        try:
            temp.write_text(json.dumps(payload), encoding="utf-8")
            temp.replace(path)
        except OSError:
            try:
                temp.unlink()
            except OSError:
                pass

    # -- HTTP --------------------------------------------------------------

    def _sec_headers(self) -> dict[str, str]:
        return {"User-Agent": self._user_agent(), "Accept": "application/json"}

    def _fetch(self, method: str, url: str, *, source: str) -> tuple[int, Any]:
        try:
            status, _resp_headers, raw = self._fetcher(
                method, url, headers=self._sec_headers(), body=None, timeout=self._timeout()
            )
        except FilingsError:
            raise
        except Exception as exc:  # noqa: BLE001 - injected fetchers / transport failures
            raise FilingsError(f"{source}: request failed ({type(exc).__name__})", reason="network") from exc
        data: Any = None
        if raw:
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except (ValueError, TypeError):
                data = None
        return int(status), data

    # -- tickers -----------------------------------------------------------

    def _ticker_map(self) -> tuple[dict[str, dict[str, Any]], bool]:
        cached = self._load_cache()
        ttl_hours = self._ttl_hours()
        if cached is not None and ttl_hours > 0:
            try:
                age = float(self._clock()) - float(cached.get("fetched_at") or 0)
            except (TypeError, ValueError):
                age = -1.0
            if 0 <= age < ttl_hours * 3600 and cached.get("tickers"):
                return cached["tickers"], True
        url = _safe_url(TICKERS_URL, TICKERS_URL)
        source = "SEC company tickers"
        status, data = self._fetch("GET", url, source=source)
        if status != 200:
            raise _upstream_error(source, status, data)
        if not isinstance(data, dict):
            raise FilingsError(f"{source}: unexpected response shape", reason="parse")
        tickers: dict[str, dict[str, Any]] = {}
        for item in data.values():
            if not isinstance(item, dict):
                continue
            ticker = str(item.get("ticker") or "").strip().upper()
            cik = _int_or_none(item.get("cik_str"))
            if not ticker or cik is None or cik <= 0:
                continue
            tickers[ticker] = {"cik": cik, "title": str(item.get("title") or "").strip()}
        if not tickers:
            raise FilingsError(f"{source}: empty ticker map", reason="parse")
        self._write_cache({"fetched_at": float(self._clock()), "tickers": tickers})
        return tickers, False

    def _resolve_ticker(self, ticker: str) -> tuple[str, int, str, bool]:
        raw = str(ticker or "").strip().upper()
        if not raw or len(raw) > 12 or not re.fullmatch(r"[A-Z0-9.\-]+", raw):
            raise FilingsError(
                "ticker must be 1-12 letters, digits, '.' or '-' (e.g. AAPL)", reason="invalid_arguments"
            )
        tickers, from_cache = self._ticker_map()
        candidates = [raw]
        if "." in raw:
            candidates.append(raw.replace(".", "-"))
        if "-" in raw:
            candidates.append(raw.replace("-", "."))
        for candidate in candidates:
            entry = tickers.get(candidate)
            if entry:
                return candidate, int(entry["cik"]), str(entry.get("title") or ""), from_cache
        raise FilingsError(
            f"ticker '{raw}' was not found in SEC's company_tickers.json", reason="ticker_not_found"
        )

    # -- recent filings ----------------------------------------------------

    def recent(self, *, ticker: str, forms: str = "", limit: int = 10) -> dict[str, Any]:
        form_tokens = parse_forms(forms)
        sym, cik, title, from_cache = self._resolve_ticker(ticker)
        limit = self._limit(limit)
        cik10 = _cik10(cik)
        url = _safe_url(SUBMISSIONS_URL.format(cik=cik10), SUBMISSIONS_PREFIX)
        source = "SEC submissions"
        status, data = self._fetch("GET", url, source=source)
        if status != 200:
            raise _upstream_error(source, status, data)
        if not isinstance(data, dict):
            raise FilingsError(f"{source}: unexpected response shape", reason="parse")
        company = _clean(data.get("name")) or title
        filings_block = data.get("filings") if isinstance(data.get("filings"), dict) else {}
        recent_block = filings_block.get("recent") if isinstance(filings_block.get("recent"), dict) else {}
        keys = [key for key, value in recent_block.items() if isinstance(value, list)]
        rows: list[dict[str, Any]] = []
        if keys:
            for values in zip(*(recent_block[key] for key in keys)):
                rows.append(dict(zip(keys, values)))
        matched = [row for row in rows if _form_matches(row.get("form"), form_tokens)]
        filings = [_filing_row(row, cik) for row in matched[:limit]]
        return {
            "source": "sec_edgar",
            "ticker": sym,
            "cik": cik10,
            "company": company,
            "tickers": [str(item) for item in (data.get("tickers") or []) if item],
            "forms_filter": form_tokens,
            "limit": limit,
            "total_recent": len(rows),
            "matched": len(matched),
            "count": len(filings),
            "truncated": len(matched) > len(filings),
            "ticker_cache": "hit" if from_cache else "fetched",
            "filings": filings,
        }

    # -- company facts -----------------------------------------------------

    def facts(self, *, ticker: str, concept: str = "", limit: int = 12) -> dict[str, Any]:
        concept_raw = str(concept or "").strip()
        if len(concept_raw) > 120:
            raise FilingsError("concept is too long (max 120 characters)", reason="invalid_arguments")
        if concept_raw and not re.fullmatch(r"[A-Za-z0-9_\-:]+", concept_raw):
            raise FilingsError(
                "concept must be a single XBRL concept name (e.g. Revenues)", reason="invalid_arguments"
            )
        sym, cik, title, from_cache = self._resolve_ticker(ticker)
        limit = self._limit(limit, default=12)
        cik10 = _cik10(cik)
        url = _safe_url(FACTS_URL.format(cik=cik10), FACTS_PREFIX)
        source = "SEC companyfacts"
        status, data = self._fetch("GET", url, source=source)
        if status != 200:
            raise _upstream_error(source, status, data)
        if not isinstance(data, dict):
            raise FilingsError(f"{source}: unexpected response shape", reason="parse")
        company = _clean(data.get("name")) or _clean(data.get("entityName")) or title
        facts_block = data.get("facts") if isinstance(data.get("facts"), dict) else {}
        base = {
            "source": "sec_edgar",
            "ticker": sym,
            "cik": cik10,
            "company": company,
            "ticker_cache": "hit" if from_cache else "fetched",
        }
        taxonomy_order = ["us-gaap", "ifrs-full", "dei"] + sorted(
            key for key in facts_block if key not in ("us-gaap", "ifrs-full", "dei")
        )
        if not concept_raw:
            concepts: list[str] = []
            counts: dict[str, int] = {}
            for taxonomy in taxonomy_order:
                block = facts_block.get(taxonomy)
                if not isinstance(block, dict):
                    continue
                names = sorted(str(name) for name in block.keys())
                counts[taxonomy] = len(names)
                concepts.extend(names)
            shown = concepts[:200]
            return {
                **base,
                "found": None,
                "concept": None,
                "concept_count": len(concepts),
                "concepts_truncated": len(concepts) > len(shown),
                "taxonomies": counts,
                "concepts": shown,
                "note": "Pass concept to fetch facts; without concept the available XBRL concept names are listed (first 200, us-gaap first).",
            }
        lookup = concept_raw.lower()
        found: tuple[str, str, dict[str, Any]] | None = None
        for taxonomy in taxonomy_order:
            block = facts_block.get(taxonomy)
            if not isinstance(block, dict):
                continue
            for name, node in block.items():
                if str(name).lower() == lookup and isinstance(node, dict):
                    found = (taxonomy, str(name), node)
                    break
            if found:
                break
        if found is None:
            names = []
            for taxonomy in taxonomy_order:
                block = facts_block.get(taxonomy)
                if isinstance(block, dict):
                    names.extend(str(name) for name in block.keys())
            suggestions: list[str] = []
            for name in names:
                if lookup in name.lower() and name not in suggestions:
                    suggestions.append(name)
                if len(suggestions) >= 8:
                    break
            if len(suggestions) < 8:
                for name in difflib.get_close_matches(
                    concept_raw, names, n=8 - len(suggestions), cutoff=0.6
                ):
                    if name not in suggestions:
                        suggestions.append(name)
            return {
                **base,
                "found": False,
                "concept": concept_raw,
                "suggestions": suggestions[:10],
                "note": "Concept not found in this filer's companyfacts.",
            }
        taxonomy, name, node = found
        units_block = node.get("units") if isinstance(node.get("units"), dict) else {}
        rows: list[dict[str, Any]] = []
        total = 0
        for unit, values in units_block.items():
            if not isinstance(values, list):
                continue
            for fact in values:
                if not isinstance(fact, dict):
                    continue
                total += 1
                rows.append(
                    {
                        "unit": str(unit),
                        "start": _clean(fact.get("start")),
                        "end": _clean(fact.get("end")),
                        "val": fact.get("val"),
                        "accn": _clean(fact.get("accn")),
                        "fy": fact.get("fy"),
                        "fp": _clean(fact.get("fp")),
                        "form": _clean(fact.get("form")),
                        "filed": _clean(fact.get("filed")),
                        "frame": _clean(fact.get("frame")),
                    }
                )
        rows.sort(
            key=lambda row: (row.get("end") or "", row.get("filed") or "", row.get("accn") or ""),
            reverse=True,
        )
        shown_rows = rows[:limit]
        return {
            **base,
            "found": True,
            "concept": name,
            "taxonomy": taxonomy,
            "label": _clean(node.get("label")),
            "description": _clean(node.get("description")),
            "units": [str(unit) for unit in units_block.keys()],
            "limit": limit,
            "total": total,
            "count": len(shown_rows),
            "truncated": total > len(shown_rows),
            "facts": shown_rows,
        }

    # -- status ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        cached = self._load_cache()
        tickers = cached.get("tickers") if cached else None
        count = len(tickers) if isinstance(tickers, dict) else 0
        fetched_at = _iso_ts(cached.get("fetched_at")) if cached else None
        ua = self._user_agent()
        is_default = ua == DEFAULT_SEC_USER_AGENT
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "sources": {
                "company_tickers": {"url": TICKERS_URL, "api_key_required": False},
                "submissions": {"url_template": SUBMISSIONS_URL, "api_key_required": False},
                "companyfacts": {"url_template": FACTS_URL, "api_key_required": False},
            },
            "sec_user_agent": {
                "configured": bool(ua),
                "is_default": is_default,
                "note": "SEC requires a descriptive User-Agent with contact information; replace the default sec_user_agent setting before heavy use.",
            },
            "ticker_cache": {
                "cached": cached is not None,
                "count": count,
                "fetched_at": fetched_at,
                "ttl_hours": self._ttl_hours(),
            },
            "limits": {"max_limit": MAX_LIMIT, "request_timeout_seconds": self._timeout()},
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "ticker_cache_ttl_hours": self._ttl_hours(),
                "sec_user_agent_configured": True,
                "sec_user_agent_is_default": is_default,
            },
        }
