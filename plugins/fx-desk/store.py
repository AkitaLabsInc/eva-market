"""Core service for the fx-desk plugin.

Keyless currency conversion and exchange-rate history from the Frankfurter API
v2 (https://api.frankfurter.dev/v2) using only the Python standard library
(urllib). The plugin pins ``providers=ecb`` by default so results are ECB
reference rates; ``provider=blend`` opts into Frankfurter's blended rates
across all providers.

Reference rates only: not transaction rates, no weekend/holiday updates for
ECB, and history points are sparse (ECB working days). Read-only HTTPS GETs
with a descriptive User-Agent, per-request timeout and response size cap; no
API keys, telemetry, subprocesses or disk writes.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import date
from typing import Any

from hermes_sdk import Services

PLUGIN = "fx-desk"
USER_AGENT = "EvaFxDesk/0.1 (contact@example.invalid)"
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 4 * 1024 * 1024
VERIFIED_ON = "2027-01-02"

API_BASE = "https://api.frankfurter.dev/v2"
V1_LEGACY_BASE = "https://api.frankfurter.app/v1"
V1_BASE = "https://api.frankfurter.dev/v1"
DOCS_URL = "https://frankfurter.dev/"

DEFAULT_BASE = "USD"
DEFAULT_PROVIDER = "ecb"
PROVIDERS = ("ecb", "blend")
MAX_HISTORY_DAYS = 90
MAX_SYMBOLS = 30

_CURRENCY_RE = re.compile(r"^[A-Za-z]{3}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ECB currencies returned in the latest USD-based v2 feed on 2027-01-02
# (30 codes; includes EUR and the USD identity row; BGN is no longer quoted).
ECB_CURRENCIES = (
    "AUD",
    "BRL",
    "CAD",
    "CHF",
    "CNY",
    "CZK",
    "DKK",
    "EUR",
    "GBP",
    "HKD",
    "HUF",
    "IDR",
    "ILS",
    "INR",
    "ISK",
    "JPY",
    "KRW",
    "MXN",
    "MYR",
    "NOK",
    "NZD",
    "PHP",
    "PLN",
    "RON",
    "SEK",
    "SGD",
    "THB",
    "TRY",
    "USD",
    "ZAR",
)

CAVEATS = [
    "These are reference rates (ECB daily reference rates by default; Frankfurter's blended "
    "mid rates when provider=blend), not transaction rates. Banks, card networks and currency "
    "bureaux add spreads and fees; verify material payments with your bank or card issuer.",
    "ECB reference rates are published once per working day around 16:00 CET and are not "
    "updated on weekends or TARGET holidays. The latest rate can be several days old (on "
    "2027-01-02 the latest ECB rate was dated 2026-12-31), and history skips non-publication "
    "days rather than interpolating them.",
    "Frankfurter v2 blends 138 central-bank and official providers (219 currencies + 39 other "
    "assets) by default; the plugin pins providers=ecb unless config provider=blend. Blended "
    "rates are Frankfurter's own calculation, can shift as new data arrives, and may carry a "
    "rate forward onto non-publication days.",
    "Frankfurter v1 is deprecated in favour of v2 but remains available indefinitely; "
    "api.frankfurter.app/v1/* now answers HTTP 301 to api.frankfurter.dev/v1/*. The v1 surface "
    "is /v1/latest, /v1/currencies, /v1/{date} and /v1/{start}..{end}; /v1/rates and "
    "/v1/convert return 404, and conversion is done client-side.",
    "No API key and no monthly quota, but public requests are rate-limited and there is no SLA; "
    "cache results for high-volume use. Source rates can be revised; not suitable for trading, "
    "tax or accounting without checking the official provider rate.",
]


def _verified_notes() -> list[str]:
    return [
        "2027-01-02: https://frankfurter.dev/ documents v2 at https://api.frankfurter.dev/v2 as "
        "current and v1 as deprecated but indefinitely available; api.frankfurter.app/* "
        "returned HTTP 301 to api.frankfurter.dev/v1/* (with Deprecation and Link successor "
        "headers on v1/latest).",
        "2027-01-02: /v1/latest?base=USD&symbols=CAD returned {amount:1.0, base:'USD', "
        "date:'2026-12-31', rates:{CAD:1.4434}} and /v1/currencies returned 30 codes; "
        "/v1/rates?base=USD&quotes=CAD&from=...&to=... and /v1/convert?from=USD&to=CAD&amount=100 "
        "both returned HTTP 404, matching the v1 docs (time series are /v1/{start}..{end}).",
        "2027-01-02: /v2/rates?base=USD&quotes=CAD&providers=ecb returned 200 with "
        "[{date:'2026-12-31', base:'USD', quote:'CAD', rate:1.4434}] and "
        "/v2/rate/USD/CAD?providers=ecb returned the same single object; without providers=ecb "
        "the blended latest was dated 2027-01-02 with rate 1.4419.",
        "2027-01-02: ECB history /v2/rates?base=USD&quotes=CAD&from=2026-12-20&to=2027-01-02"
        "&providers=ecb returned working days only (2026-12-18 anchor before start, then "
        "2026-12-21..24 and 2026-12-28..31; Christmas and weekends skipped); the plugin filters "
        "points to the requested start..end range.",
        "2027-01-02: invalid currency returned HTTP 422 {'status':422,'message':'invalid "
        "currency: ZZZ'}; an ECB-uncovered quote returned HTTP 200 [] (USD->AED), an unquoted "
        "base returned HTTP 422 \"ECB doesn't quote AED; try base=EUR\", and /v2/rate/USD/USD?providers=ecb "
        "returned identity rate 1.0 dated 2026-12-31.",
        "2027-01-02: /v2/currencies listed 219 currencies + 39 other assets, /v2/providers listed "
        "138 providers, and /v2/providers/ecb listed 45 codes including legacy currencies; the "
        "latest USD-based ECB feed quoted 30 codes (ECB_CURRENCIES).",
    ]


class FxError(RuntimeError):
    """One Frankfurter request that could not be answered."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings ──────────────────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _timeout(services: Services) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def _provider(services: Services) -> str:
    raw = _setting(services, "provider", DEFAULT_PROVIDER)
    text = str(raw).strip().lower() if raw is not None else DEFAULT_PROVIDER
    if text == "ecb":
        return "ecb"
    if text in ("blend", "blended"):
        return "blend"
    raise FxError(
        f"Invalid provider setting {raw!r}; use 'ecb' (ECB reference rates) or "
        "'blend' (Frankfurter blended rates).",
        reason="invalid_provider",
    )


def _source_label(provider: str) -> str:
    if provider == "ecb":
        return "Frankfurter v2 (ECB reference rates)"
    return "Frankfurter v2 (blended reference rates)"


# ── helpers ───────────────────────────────────────────────────────────────────


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _clip(value: Any, limit: int) -> str:
    text = _clean(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _as_positive_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return parsed


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, Mapping):
        for key in ("message", "detail", "error"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
        status = data.get("status")
        if isinstance(status, int):
            return f"HTTP {status}"
    return _clip(text, 300)


# ── validation ────────────────────────────────────────────────────────────────


def _validate_currency(raw: Any, field: str = "currency") -> str:
    if not isinstance(raw, str):
        raise FxError(
            f"{field} must be a 3-letter currency code (e.g. USD, CAD, EUR).",
            reason="invalid_currency",
        )
    text = raw.strip()
    if not _CURRENCY_RE.fullmatch(text):
        raise FxError(
            f"Invalid currency code {text!r} for {field}; use exactly three letters "
            "(ISO 4217 style, e.g. USD, CAD, EUR).",
            reason="invalid_currency",
        )
    return text.upper()


def _resolve_base(services: Services, base: Any) -> str:
    raw = base if base is not None else _setting(services, "default_base", DEFAULT_BASE)
    return _validate_currency(raw, "base")


def _parse_symbols(symbols: Any) -> list[str] | None:
    if symbols is None:
        return None
    items: list[str] = []
    if isinstance(symbols, str):
        for part in symbols.split(","):
            if part.strip():
                items.append(part.strip())
        if not items:
            raise FxError(
                "symbols must list at least one 3-letter currency code (or be omitted).",
                reason="invalid_symbols",
            )
    elif isinstance(symbols, (list, tuple)):
        for entry in symbols:
            if not isinstance(entry, str):
                raise FxError(
                    "symbols must be a comma-separated string or list of 3-letter currency codes.",
                    reason="invalid_symbols",
                )
            for part in entry.split(","):
                if part.strip():
                    items.append(part.strip())
        if not items:
            raise FxError(
                "symbols must list at least one 3-letter currency code (or be omitted).",
                reason="invalid_symbols",
            )
    else:
        raise FxError(
            "symbols must be a comma-separated string or list of 3-letter currency codes.",
            reason="invalid_symbols",
        )
    parsed: list[str] = []
    seen: set[str] = set()
    for item in items:
        code = _validate_currency(item, "symbols")
        if code not in seen:
            seen.add(code)
            parsed.append(code)
    if len(parsed) > MAX_SYMBOLS:
        raise FxError(
            f"symbols may list at most {MAX_SYMBOLS} currencies per call.",
            reason="invalid_symbols",
        )
    return parsed


def _validate_amount(raw: Any) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise FxError("amount must be a number greater than 0.", reason="invalid_amount")
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise FxError("amount must be a finite number greater than 0.", reason="invalid_amount")
    return value


def _validate_date(raw: Any, field: str) -> tuple[date, str]:
    if not isinstance(raw, str):
        raise FxError(f"{field} must be a date string in YYYY-MM-DD format.", reason="invalid_date")
    text = raw.strip()
    if not _DATE_RE.fullmatch(text):
        raise FxError(
            f"{field} must be a date in YYYY-MM-DD format (e.g. 2027-01-02).",
            reason="invalid_date",
        )
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise FxError(
            f"{field} is not a valid calendar date: {text!r}.", reason="invalid_date"
        ) from exc
    return parsed, text


def _validate_range(start_date: Any, end_date: Any) -> tuple[str, str]:
    start, start_text = _validate_date(start_date, "start_date")
    end, end_text = _validate_date(end_date, "end_date")
    if end < start:
        raise FxError("end_date must not be earlier than start_date.", reason="invalid_date_range")
    span = (end - start).days + 1
    if span > MAX_HISTORY_DAYS:
        raise FxError(
            f"Date range must cover at most {MAX_HISTORY_DAYS} calendar days "
            f"(requested {span}).",
            reason="invalid_date_range",
        )
    return start_text, end_text


# ── HTTP ──────────────────────────────────────────────────────────────────────


def _allowed_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or host != "api.frankfurter.dev"
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or parsed.fragment
    ):
        return False
    return parsed.path.startswith("/v2/")


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to Frankfurter v2 and parse JSON."""
    if not _allowed_url(url):
        raise FxError(
            "Refusing a request that is not HTTPS to api.frankfurter.dev/v2.", reason="invalid_url"
        )
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = _error_message(error_raw) or str(getattr(exc, "reason", "") or "request failed")
        if status in (404, 422):
            reason = "not_found"
        elif status == 429:
            reason = "rate_limited"
        elif status == 400:
            reason = "invalid_request"
        else:
            reason = "http_error"
        raise FxError(
            f"Frankfurter request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise FxError(
            f"Frankfurter request failed (network error): {detail}", reason="network_error"
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise FxError("Frankfurter response exceeded the size cap.", reason="response_too_large")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FxError("Frankfurter returned invalid JSON.", reason="invalid_response") from exc


def _provider_params(provider: str) -> dict[str, str]:
    return {"providers": "ecb"} if provider == "ecb" else {}


def _url(path: str, params: Mapping[str, Any], provider: str) -> str:
    query = {key: value for key, value in params.items() if value is not None}
    query.update(_provider_params(provider))
    return f"{API_BASE}/{path}?{urllib.parse.urlencode(query)}" if query else f"{API_BASE}/{path}"


# ── rates ─────────────────────────────────────────────────────────────────────


def rates(services: Services, base: Any = None, symbols: Any = None) -> dict[str, Any]:
    """Fetch the latest reference rates for a base currency (default USD)."""
    provider = _provider(services)
    base_code = _resolve_base(services, base)
    wanted = _parse_symbols(symbols)
    params: dict[str, Any] = {"base": base_code}
    if wanted:
        params["quotes"] = ",".join(wanted)
    url = _url("rates", params, provider)
    data = fetch_json(url, _timeout(services))
    if not isinstance(data, list):
        raise FxError("Frankfurter returned an unexpected rates payload.", reason="invalid_response")
    rates_map: dict[str, float] = {}
    dates: list[str] = []
    for row in data:
        if not isinstance(row, Mapping):
            raise FxError(
                "Frankfurter returned an unexpected rates payload.", reason="invalid_response"
            )
        quote = _clean(row.get("quote")).upper()
        row_base = _clean(row.get("base")).upper()
        row_date = _clean(row.get("date"))
        rate = _as_positive_float(row.get("rate"))
        if not quote or not row_date or rate is None or (row_base and row_base != base_code):
            raise FxError(
                "Frankfurter returned an unexpected rates payload.", reason="invalid_response"
            )
        rates_map[quote] = rate
        dates.append(row_date)
    if not rates_map:
        hint = (
            " ECB does not quote this pair; try base=EUR or set provider=blend."
            if provider == "ecb"
            else ""
        )
        raise FxError(
            f"No exchange rate returned for base {base_code} from {_source_label(provider)}.{hint}",
            reason="not_found",
        )
    if wanted:
        missing = [code for code in wanted if code not in rates_map]
        if missing:
            hint = (
                " ECB quotes 30 active currencies; use base=EUR or set provider=blend for wider coverage."
                if provider == "ecb"
                else ""
            )
            raise FxError(
                f"No rate for {', '.join(missing)} with base {base_code} from "
                f"{_source_label(provider)}.{hint}",
                reason="not_found",
            )
    ordered = {code: rates_map[code] for code in sorted(rates_map)}
    return {
        "ok": True,
        "service": "rates",
        "base": base_code,
        "date": max(dates),
        "rates": ordered,
        "count": len(ordered),
        "provider": provider,
        "source": _source_label(provider),
        "request_url": url,
    }


# ── convert ───────────────────────────────────────────────────────────────────


def convert(services: Services, amount: Any, from_code: Any, to_code: Any) -> dict[str, Any]:
    """Convert an amount using the latest reference rate; result rounded to 2 decimals."""
    provider = _provider(services)
    value = _validate_amount(amount)
    source_code = _validate_currency(from_code, "from")
    target_code = _validate_currency(to_code, "to")
    url = _url(f"rate/{source_code}/{target_code}", {}, provider)
    data = fetch_json(url, _timeout(services))
    if not isinstance(data, Mapping):
        raise FxError(
            "Frankfurter returned an unexpected rate payload.", reason="invalid_response"
        )
    rate = _as_positive_float(data.get("rate"))
    rate_date = _clean(data.get("date"))
    row_base = _clean(data.get("base")).upper()
    row_quote = _clean(data.get("quote")).upper()
    if (
        rate is None
        or not rate_date
        or (row_base and row_base != source_code)
        or (row_quote and row_quote != target_code)
    ):
        raise FxError(
            "Frankfurter returned an unexpected rate payload.", reason="invalid_response"
        )
    return {
        "ok": True,
        "service": "convert",
        "amount": value,
        "from": source_code,
        "to": target_code,
        "result": round(value * rate, 2),
        "rate": rate,
        "date": rate_date,
        "provider": provider,
        "source": _source_label(provider),
        "request_url": url,
        "note": "result rounded to 2 decimals",
    }


# ── history ───────────────────────────────────────────────────────────────────


def history(
    services: Services,
    from_code: Any,
    to_code: Any,
    start_date: Any,
    end_date: Any,
) -> dict[str, Any]:
    """Fetch daily reference-rate points for one currency pair over a range (max 90 days)."""
    provider = _provider(services)
    base_code = _validate_currency(from_code, "from")
    target_code = _validate_currency(to_code, "to")
    if base_code == target_code:
        raise FxError(
            "from and to must be different currencies for fx_history.", reason="invalid_pair"
        )
    start_text, end_text = _validate_range(start_date, end_date)
    url = _url(
        "rates",
        {"base": base_code, "quotes": target_code, "from": start_text, "to": end_text},
        provider,
    )
    data = fetch_json(url, _timeout(services))
    if not isinstance(data, list):
        raise FxError(
            "Frankfurter returned an unexpected history payload.", reason="invalid_response"
        )
    points: dict[str, float] = {}
    for row in data:
        if not isinstance(row, Mapping):
            raise FxError(
                "Frankfurter returned an unexpected history payload.", reason="invalid_response"
            )
        quote = _clean(row.get("quote")).upper()
        if quote != target_code:
            continue
        row_date = _clean(row.get("date"))
        rate = _as_positive_float(row.get("rate"))
        if not _DATE_RE.fullmatch(row_date) or rate is None:
            raise FxError(
                "Frankfurter returned an unexpected history payload.", reason="invalid_response"
            )
        row_base = _clean(row.get("base")).upper()
        if row_base and row_base != base_code:
            raise FxError(
                "Frankfurter returned an unexpected history payload.", reason="invalid_response"
            )
        if start_text <= row_date <= end_text:
            points[row_date] = rate
    ordered = [{"date": day, "rate": points[day]} for day in sorted(points)]
    result: dict[str, Any] = {
        "ok": True,
        "service": "history",
        "base": base_code,
        "target": target_code,
        "start": start_text,
        "end": end_text,
        "count": len(ordered),
        "points": ordered,
        "provider": provider,
        "source": _source_label(provider),
        "request_url": url,
    }
    if not ordered:
        result["note"] = (
            "No rates returned in this range. ECB publishes on working days only (weekends and "
            "holidays are skipped), and the pair may not be covered by the selected provider."
        )
    return result


# ── status ────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """Report source, providers, coverage, limits and caveats (no network)."""
    provider = _provider(services)
    base_code = _resolve_base(services, None)
    timeout = _timeout(services)
    return {
        "ok": True,
        "plugin": PLUGIN,
        "keyless": True,
        "provider": provider,
        "source": _source_label(provider),
        "api_base": API_BASE,
        "docs_url": DOCS_URL,
        "default_base": base_code,
        "timeout_seconds": timeout,
        "coverage": {
            "provider": provider,
            "ecb_currencies": list(ECB_CURRENCIES),
            "ecb_currency_count": len(ECB_CURRENCIES),
            "ecb_provider_codes_including_legacy": 45,
            "blended_currencies": 219,
            "blended_other_assets": 39,
            "blended_providers": 138,
        },
        "limits": {
            "max_history_days": MAX_HISTORY_DAYS,
            "max_symbols": MAX_SYMBOLS,
            "timeout_seconds": timeout,
            "max_body_bytes": MAX_BODY_BYTES,
        },
        "sources": {
            "rates": f"{API_BASE}/rates",
            "rate_pair": f"{API_BASE}/rate/{{base}}/{{quote}}",
            "currencies": f"{API_BASE}/currencies",
            "providers": f"{API_BASE}/providers",
            "ecb_provider": f"{API_BASE}/providers/ecb",
            "legacy_v1": f"{V1_LEGACY_BASE} (301 -> {V1_BASE}; deprecated, still available)",
            "docs": DOCS_URL,
        },
        "caveats": list(CAVEATS),
        "verified": VERIFIED_ON,
        "verified_notes": _verified_notes(),
        "notes": [
            "Read-only HTTPS GET requests using Python stdlib urllib to api.frankfurter.dev/v2 "
            f"with a descriptive User-Agent ({USER_AGENT}), per-request timeout and 4 MiB "
            "response cap; no API keys, telemetry, subprocesses or disk writes.",
            "Currency codes are validated against ^[A-Za-z]{3}$ and upper-cased. Malformed "
            "codes return reason=invalid_currency; unknown or unquoted codes return "
            "reason=not_found (upstream 404/422 or an empty result).",
            "provider=ecb (default) adds providers=ecb to every request so rates are ECB "
            "reference rates; provider=blend omits it and uses Frankfurter's blended feed.",
            "fx_convert uses GET /v2/rate/{from}/{to} and multiplies by the reference rate, "
            "rounding the result to 2 decimals (same-currency conversions return the identity "
            "rate 1). fx_history uses GET /v2/rates?base=&quotes=&from=&to= and filters points "
            "to start_date..end_date inclusive (max 90 calendar days).",
        ],
    }
