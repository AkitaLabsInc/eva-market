"""Core service for the crypto-desk plugin.

Keyless crypto market data from the CoinGecko public API v3
(https://api.coingecko.com/api/v3) using only the Python standard library
(urllib). An optional free Demo API key can be configured; it is sent only as
the ``x-cg-demo-api-key`` header to api.coingecko.com.

Keyless requests share an IP-based pool of roughly 5 calls/min (dynamic) and
return HTTP 429 with ``Retry-After`` when exhausted. Data is aggregated from
third-party venues, may lag, and can differ slightly between endpoints. All
responses carry CoinGecko attribution and a "not financial advice" disclaimer.
Read-only HTTPS GETs with a descriptive User-Agent, per-request timeout and
response size cap; no telemetry, subprocesses or disk writes.
"""

from __future__ import annotations

import html
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

from hermes_sdk import Services

PLUGIN = "crypto-desk"
USER_AGENT = "EvaCryptoDesk/0.1 (contact@example.invalid)"
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 6 * 1024 * 1024
VERIFIED_ON = "2027-01-02"

API_BASE = "https://api.coingecko.com/api/v3"
DOCS_URL = "https://docs.coingecko.com/"
ATTRIBUTION_URL = "https://www.coingecko.com/"
SOURCE_LABEL = "CoinGecko public API v3"
ATTRIBUTION = "Data provided by CoinGecko (https://www.coingecko.com/)."
DISCLAIMER = (
    "Informational only — not financial advice. Crypto prices are volatile, may lag, "
    "and can differ across exchanges and between CoinGecko endpoints."
)

KEY_SETTING = "coingecko_api_key"
KEY_ENV = "COINGECKO_API_KEY"
KEY_HEADER = "x-cg-demo-api-key"

DEFAULT_VS_CURRENCY = "cad"
VS_CURRENCIES = ("cad", "usd", "eur", "gbp")
MAX_COINS = 10
DEFAULT_MARKETS_LIMIT = 10
MAX_MARKETS_LIMIT = 25
MAX_MARKET_PAGE = 10
DESCRIPTION_LIMIT = 400
MAX_CATEGORIES = 20
MAX_COIN_TOKEN_CHARS = 80

_COIN_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._'\-]{0,79}$")
_COIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._\-]{0,99}$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_TAG_RE = re.compile(
    r"</?(?:p|br|div|li|ul|ol|h[1-6]|blockquote|tr|td|th)[^>]*>", re.IGNORECASE
)

CAVEATS = [
    "Not financial advice: this data is informational only. Crypto assets are highly "
    "volatile, prices differ across exchanges, and CoinGecko aggregates third-party "
    "sources that may be delayed or incomplete. Do not make trading, investment, tax or "
    "accounting decisions on this data alone.",
    "Indicative snapshots only: on 2027-01-02 the same BTC spot check returned 47329 USD / "
    "63196 CAD from /simple/price, 63196 CAD from /coins/markets, but 47246 USD / 63085 "
    "CAD from /coins/bitcoin — endpoints can disagree slightly because of caching and "
    "aggregation. /simple/price does not return a last_updated timestamp; check "
    "crypto_detail or crypto_markets for CoinGecko's last_updated stamp.",
    "Keyless access is rate-limited to roughly 5 calls/min per IP in a shared, dynamic "
    "pool and is not recommended by CoinGecko for production or scheduled polling. A 429 "
    "includes Retry-After (60 s observed on 2027-01-02); back off before retrying. The "
    "optional free Demo key raises the limit to the plan quota; configure "
    "coingecko_api_key (header x-cg-demo-api-key) if you need steadier access.",
    "CoinGecko attribution is required when displaying its data (see "
    "https://brand.coingecko.com/resources/attribution-guide); every network response "
    "includes an attribution field. CoinGecko API Terms of Service apply; there is no SLA.",
    "Coin symbols and names are not unique. crypto_price resolves non-id tokens via "
    "/search only on an exact case-insensitive match for id, symbol or name, choosing "
    "the lowest market_cap_rank among exact matches; ambiguous or misspelled terms return "
    "not_found instead of guessing. Prefer CoinGecko ids (e.g. 'bitcoin') for "
    "unambiguous, single-request lookups.",
]

VERIFIED_NOTES = [
    "2027-01-02: GET https://api.coingecko.com/api/v3/ping returned HTTP 200 "
    "{\"gecko_says\":\"(V3) To the Moon!\"}.",
    "2027-01-02: GET /api/v3/simple/price?ids=bitcoin,ethereum&vs_currencies=usd,cad"
    "&include_24hr_change=true&include_market_cap=true returned HTTP 200 with per-coin "
    "keys such as {bitcoin: {usd, usd_market_cap, usd_24h_change, cad, cad_market_cap, "
    "cad_24h_change}} (BTC 47329 USD / 63196 CAD at check time).",
    "2027-01-02: GET /api/v3/coins/markets?vs_currency=cad&order=market_cap_desc"
    "&per_page=3&page=1&price_change_percentage=24h returned HTTP 200 with 3 rows; row "
    "keys include id, symbol, name, image, current_price, market_cap, market_cap_rank, "
    "price_change_percentage_24h, total_volume, last_updated.",
    "2027-01-02: GET /api/v3/search?query=bitcoin returned HTTP 200 {coins, rwas, "
    "exchanges, icos, categories, nfts}; coins[] entries carry id, name, api_symbol, "
    "symbol, market_cap_rank, thumb, large. GET /api/v3/search?query=zzzznotacoinxyz "
    "returned HTTP 200 with {coins: [], ...}.",
    "2027-01-02: GET /api/v3/coins/bitcoin?localization=false&tickers=false"
    "&market_data=true&community_data=false&developer_data=false returned HTTP 200 with "
    "description.en (HTML), categories[], market_data.current_price / market_cap / ath / "
    "atl maps keyed by currency, market_cap_rank, links.homepage[], links.whitepaper and "
    "market_data.last_updated.",
    "2027-01-02: an unknown coin id returned HTTP 404 {\"error\":\"coin not found\"} from "
    "/coins/not-a-real-coin-xyz and /simple/price?ids=not-a-real-coin-xyz returned HTTP "
    "200 {} (unknown ids are silently omitted by /simple/price).",
    "2027-01-02: keyless rate limiting observed live: after about four rapid requests, "
    "calls returned HTTP 429 with header retry-after: 60 and body {\"status\":{\"error_code"
    "\":429,\"error_message\":\"You've exceeded the Rate Limit. Please visit "
    "https://www.coingecko.com/en/api/pricing to subscribe to our API plans for higher "
    "rate limits.\"}}. Once the window cleared, the endpoints above answered normally.",
    "2027-01-02: docs at https://docs.coingecko.com/docs/keyless-public-api state keyless "
    "requests share an IP-based pool of about 5 calls/min (dynamic), 429s should be "
    "backed off exponentially, attribution is required, and keyless access is not "
    "recommended for production. https://docs.coingecko.com/demo/reference/authentication "
    "documents the free Demo key as header x-cg-demo-api-key (recommended) or query "
    "x_cg_demo_api_key against the same api.coingecko.com/api/v3 base.",
]


class CryptoError(RuntimeError):
    """One CoinGecko request or input that could not be answered."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
        retry_after: int | None = None,
        context: Mapping[str, str | int | float | bool | None] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.retry_after = retry_after
        self.context = dict(context) if context else {}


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


def _api_key(services: Services) -> tuple[str | None, str | None]:
    """Return (key, source) where source is 'settings', 'env' or None. Never exposes the key."""
    raw = _setting(services, KEY_SETTING, "")
    if isinstance(raw, str) and raw.strip():
        return raw.strip(), "settings"
    env_value = os.environ.get(KEY_ENV, "")
    if isinstance(env_value, str) and env_value.strip():
        return env_value.strip(), "env"
    return None, None


# ── helpers ───────────────────────────────────────────────────────────────────


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _clip(value: Any, limit: int) -> str:
    text = _clean(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _plain_text(value: Any) -> str:
    text = _BLOCK_TAG_RE.sub(" ", str(value or ""))
    text = _HTML_TAG_RE.sub("", text)
    return _clean(html.unescape(text))


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _opt_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _str_list(value: Any, limit: int | None = None) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _clean(item)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
            if limit is not None and len(out) >= limit:
                break
    return out


def _currency_value(value: Any, currency: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(currency)
    return None


# ── validation ────────────────────────────────────────────────────────────────


def _resolve_currency(services: Services, value: Any = None) -> str:
    raw = value if value is not None else _setting(services, "default_vs_currency", DEFAULT_VS_CURRENCY)
    if not isinstance(raw, str):
        raise CryptoError(
            f"vs_currency must be one of: {', '.join(VS_CURRENCIES)}.",
            reason="invalid_currency",
        )
    text = raw.strip().lower()
    if text not in VS_CURRENCIES:
        raise CryptoError(
            f"Unsupported vs_currency {raw!r}; choose one of: {', '.join(VS_CURRENCIES)}.",
            reason="invalid_currency",
        )
    return text


def _validate_int(
    raw: Any, default: int, low: int, high: int, *, reason: str, field: str
) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise CryptoError(
            f"{field} must be an integer between {low} and {high}.",
            reason=reason,
        )
    if raw < low or raw > high:
        raise CryptoError(
            f"{field} must be between {low} and {high} (got {raw}).",
            reason=reason,
        )
    return raw


def _parse_coins(raw: Any) -> list[str]:
    if isinstance(raw, str):
        parts = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        parts = []
        for entry in raw:
            if not isinstance(entry, str):
                raise CryptoError(
                    "coins must be a comma-separated string or a list of coin ids, "
                    "symbols or names.",
                    reason="invalid_coins",
                )
            parts.extend(entry.split(","))
    else:
        raise CryptoError(
            "coins must be a comma-separated string or a list of coin ids, symbols or names.",
            reason="invalid_coins",
        )
    tokens: list[str] = []
    seen: set[str] = set()
    for part in parts:
        text = part.strip()
        if not text:
            continue
        if not _COIN_TOKEN_RE.fullmatch(text) or not any(ch.isalnum() for ch in text):
            raise CryptoError(
                f"Invalid coin token {text!r}; use CoinGecko ids (e.g. bitcoin), symbols "
                "(btc) or names (Bitcoin), separated by commas.",
                reason="invalid_coins",
            )
        key = text.lower()
        if key not in seen:
            seen.add(key)
            tokens.append(key)
    if not tokens:
        raise CryptoError(
            "coins must list at least one coin id, symbol or name (e.g. 'bitcoin,btc').",
            reason="invalid_coins",
        )
    if len(tokens) > MAX_COINS:
        raise CryptoError(
            f"coins may list at most {MAX_COINS} entries per call (got {len(tokens)}).",
            reason="invalid_coins",
        )
    return tokens


def _validate_coin_id(raw: Any) -> str:
    if not isinstance(raw, str):
        raise CryptoError(
            "coin must be a CoinGecko coin id string (e.g. 'bitcoin').",
            reason="invalid_coin_id",
        )
    text = raw.strip().lower()
    if not text or not _COIN_ID_RE.fullmatch(text):
        raise CryptoError(
            f"Invalid CoinGecko coin id {raw!r}; use a lowercase id such as 'bitcoin' or "
            "'ethereum' (no spaces or slashes).",
            reason="invalid_coin_id",
        )
    return text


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
        or host != "api.coingecko.com"
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or parsed.fragment
    ):
        return False
    return parsed.path.startswith("/api/v3/")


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
        status_obj = data.get("status")
        if isinstance(status_obj, Mapping):
            msg = status_obj.get("error_message")
            if isinstance(msg, str) and msg.strip():
                return _clip(msg, 300)
        for key in ("error_message", "message", "error", "detail"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
            if isinstance(value, Mapping):
                nested = value.get("message") or value.get("error_message")
                if isinstance(nested, str) and nested.strip():
                    return _clip(nested, 300)
    return _clip(text, 300)


def _retry_after(value: Any) -> int | None:
    if value is None:
        return None
    match = re.match(r"^\s*(\d+)", str(value))
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS, api_key: str | None = None) -> Any:
    """Send one HTTPS GET to api.coingecko.com/api/v3 and parse JSON."""
    if not _allowed_url(url):
        raise CryptoError(
            "Refusing a request that is not HTTPS to api.coingecko.com/api/v3.",
            reason="invalid_url",
        )
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    key = api_key.strip() if isinstance(api_key, str) else ""
    if key:
        headers[KEY_HEADER] = key
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        retry_after = _retry_after(exc.headers.get("Retry-After") if exc.headers else None)
        detail = _error_message(error_raw) or str(getattr(exc, "reason", "") or "request failed")
        suffix = f"; retry after {retry_after}s" if retry_after is not None else ""
        if status == 429:
            if key:
                message = (
                    f"CoinGecko rate limit reached (HTTP 429{suffix}): {detail}. The configured "
                    "Demo API key's quota is exhausted or throttled; wait and retry, or reduce "
                    "call frequency."
                )
            else:
                message = (
                    f"CoinGecko keyless rate limit reached (HTTP 429{suffix}): {detail}. Keyless "
                    "requests share an IP-based pool of about 5 calls/min; wait and retry, reduce "
                    "call frequency, or configure a free Demo API key in coingecko_api_key."
                )
            raise CryptoError(message, reason="rate_limited", status=status, retry_after=retry_after) from exc
        if status in (401, 403):
            if key:
                message = (
                    f"CoinGecko rejected the Demo API key (HTTP {status}): {detail}. Check the "
                    "coingecko_api_key setting, or clear it to use keyless mode."
                )
            else:
                message = f"CoinGecko denied the request (HTTP {status}): {detail}."
            raise CryptoError(message, reason="unauthorized", status=status) from exc
        if status in (400, 422):
            reason = "invalid_request"
        elif status == 404:
            reason = "not_found"
        else:
            reason = "http_error"
        raise CryptoError(
            f"CoinGecko request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
            retry_after=retry_after,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise CryptoError(
            f"CoinGecko request failed (network error): {detail}", reason="network_error"
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise CryptoError("CoinGecko response exceeded the size cap.", reason="response_too_large")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CryptoError("CoinGecko returned invalid JSON.", reason="invalid_response") from exc


def _url(path: str, params: Mapping[str, Any]) -> str:
    query = {key: value for key, value in params.items() if value is not None}
    return f"{API_BASE}/{path}?{urllib.parse.urlencode(query)}" if query else f"{API_BASE}/{path}"


# ── search resolution ─────────────────────────────────────────────────────────


def _search_coin(term: str, timeout: float, api_key: str | None) -> dict[str, Any]:
    """Resolve a symbol or name to a CoinGecko coin via /search (exact match only)."""
    url = _url("search", {"query": term})
    data = fetch_json(url, timeout, api_key=api_key)
    if not isinstance(data, Mapping) or not isinstance(data.get("coins"), list):
        raise CryptoError("CoinGecko returned an unexpected search payload.", reason="invalid_response")
    raw_coins = [coin for coin in data["coins"] if isinstance(coin, Mapping)]
    candidates: list[tuple[int, int, int, dict[str, Any]]] = []
    for index, coin in enumerate(raw_coins):
        cid = _clean(coin.get("id"))
        if not cid:
            continue
        symbol = _clean(coin.get("symbol"))
        name = _clean(coin.get("name"))
        priority: int | None = None
        if cid.lower() == term:
            priority = 0
        elif symbol.lower() == term:
            priority = 1
        elif name.lower() == term:
            priority = 2
        if priority is None:
            continue
        rank = coin.get("market_cap_rank")
        if isinstance(rank, bool) or not isinstance(rank, int) or rank <= 0:
            rank_key = 10**9
        else:
            rank_key = rank
        candidates.append((priority, rank_key, index, {"id": cid, "symbol": symbol.upper(), "name": name}))
    if not candidates:
        sample: list[str] = []
        for coin in raw_coins[:5]:
            cid = _clean(coin.get("id"))
            if not cid:
                continue
            symbol = _clean(coin.get("symbol")).upper()
            sample.append(f"{cid} ({symbol})" if symbol else cid)
        hint = f" Closest matches: {', '.join(sample)}." if sample else ""
        context: dict[str, str] = {"term": term}
        if sample:
            context["candidates"] = ", ".join(sample)
        raise CryptoError(
            f"No CoinGecko coin matched {term!r} exactly.{hint} Try a coin id such as 'bitcoin' "
            "or a clearer symbol/name.",
            reason="not_found",
            context=context,
        )
    return min(candidates, key=lambda item: (item[0], item[1], item[2]))[3]


def _parse_price_map(data: Any) -> dict[str, Mapping[str, Any]]:
    if not isinstance(data, Mapping):
        raise CryptoError("CoinGecko returned an unexpected price payload.", reason="invalid_response")
    out: dict[str, Mapping[str, Any]] = {}
    for cid, row in data.items():
        if not isinstance(cid, str) or not cid.strip() or not isinstance(row, Mapping):
            raise CryptoError(
                "CoinGecko returned an unexpected price payload.", reason="invalid_response"
            )
        out[cid] = row
    return out


def _price_url(ids: list[str], currency: str) -> str:
    return _url(
        "simple/price",
        {
            "ids": ",".join(ids),
            "vs_currencies": currency,
            "include_24hr_change": "true",
            "include_market_cap": "true",
        },
    )


# ── price ─────────────────────────────────────────────────────────────────────


def price(services: Services, coins: Any, vs_currency: Any = None) -> dict[str, Any]:
    """Quote up to 10 coins by CoinGecko id, symbol or name."""
    currency = _resolve_currency(services, vs_currency)
    tokens = _parse_coins(coins)
    timeout = _timeout(services)
    api_key, _source = _api_key(services)

    request_urls: list[str] = []
    first_url = _price_url(tokens, currency)
    request_urls.append(first_url)
    first = _parse_price_map(fetch_json(first_url, timeout, api_key=api_key))

    search_meta: dict[str, dict[str, Any]] = {}
    unresolved: list[str] = []
    hints: list[str] = []
    for token in tokens:
        if token in first:
            continue
        try:
            search_meta[token] = _search_coin(token, timeout, api_key)
        except CryptoError as exc:
            if exc.reason == "not_found":
                unresolved.append(token)
                candidates = exc.context.get("candidates")
                if candidates:
                    hints.append(f"{token}: {candidates}")
                continue
            raise

    price_map = dict(first)
    needed: list[str] = []
    for meta in search_meta.values():
        cid = meta["id"]
        if cid not in price_map and cid not in needed:
            needed.append(cid)
    if needed:
        second_url = _price_url(needed, currency)
        request_urls.append(second_url)
        price_map.update(_parse_price_map(fetch_json(second_url, timeout, api_key=api_key)))

    entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for token in tokens:
        if token in first:
            cid = token
            meta: Mapping[str, Any] = {}
        elif token in search_meta:
            meta = search_meta[token]
            cid = meta["id"]
        else:
            continue
        if cid in seen_ids:
            continue
        row = price_map.get(cid)
        if not isinstance(row, Mapping):
            if token not in unresolved:
                unresolved.append(token)
            continue
        price_value = _number(row.get(currency))
        if price_value is None:
            raise CryptoError(
                f"CoinGecko returned no {currency.upper()} price for {cid!r}.",
                reason="invalid_response",
            )
        entry: dict[str, Any] = {"id": cid}
        if meta.get("symbol"):
            entry["symbol"] = meta["symbol"]
        if meta.get("name"):
            entry["name"] = meta["name"]
        entry["price"] = price_value
        entry["currency"] = currency
        change = _number(row.get(f"{currency}_24h_change"))
        if change is not None:
            entry["change_24h_pct"] = change
        market_cap = _number(row.get(f"{currency}_market_cap"))
        if market_cap is not None:
            entry["market_cap"] = market_cap
        entries.append(entry)
        seen_ids.add(cid)

    if not entries:
        joined = ", ".join(unresolved) or "requested coins"
        context: dict[str, str] = {}
        if unresolved:
            context["unresolved"] = ", ".join(unresolved)
        if hints:
            context["candidates"] = "; ".join(hints)
        raise CryptoError(
            f"No CoinGecko coin could be matched and priced: {joined}."
            + (f" Closest matches — {'; '.join(hints)}." if hints else ""),
            reason="not_found",
            context=context or None,
        )

    result: dict[str, Any] = {
        "ok": True,
        "service": "price",
        "currency": currency,
        "count": len(entries),
        "prices": entries,
        "source": SOURCE_LABEL,
        "attribution": ATTRIBUTION,
        "disclaimer": DISCLAIMER,
        "request_urls": request_urls,
    }
    if unresolved:
        result["unresolved"] = unresolved
        result["note"] = (
            "No exact CoinGecko match for: "
            + ", ".join(unresolved)
            + "; these were omitted from prices. Prefer CoinGecko ids (e.g. 'bitcoin') or check spelling."
        )
    return result


# ── markets ───────────────────────────────────────────────────────────────────


def markets(
    services: Services,
    vs_currency: Any = None,
    limit: Any = DEFAULT_MARKETS_LIMIT,
    page: Any = 1,
) -> dict[str, Any]:
    """List top coins by market cap (limit 1-25, page 1-10)."""
    currency = _resolve_currency(services, vs_currency)
    limit_value = _validate_int(
        limit, DEFAULT_MARKETS_LIMIT, 1, MAX_MARKETS_LIMIT, reason="invalid_limit", field="limit"
    )
    page_value = _validate_int(page, 1, 1, MAX_MARKET_PAGE, reason="invalid_page", field="page")
    timeout = _timeout(services)
    api_key, _source = _api_key(services)
    url = _url(
        "coins/markets",
        {
            "vs_currency": currency,
            "order": "market_cap_desc",
            "per_page": limit_value,
            "page": page_value,
            "price_change_percentage": "24h",
        },
    )
    data = fetch_json(url, timeout, api_key=api_key)
    if not isinstance(data, list):
        raise CryptoError("CoinGecko returned an unexpected markets payload.", reason="invalid_response")
    entries: list[dict[str, Any]] = []
    for row in data[:limit_value]:
        if not isinstance(row, Mapping):
            raise CryptoError(
                "CoinGecko returned an unexpected markets payload.", reason="invalid_response"
            )
        cid = _clean(row.get("id"))
        if not cid:
            raise CryptoError(
                "CoinGecko returned a markets row without an id.", reason="invalid_response"
            )
        price_value = _number(row.get("current_price"))
        if price_value is None:
            raise CryptoError(
                f"CoinGecko returned a markets row without a numeric price for {cid!r}.",
                reason="invalid_response",
            )
        entry: dict[str, Any] = {
            "id": cid,
            "symbol": _clean(row.get("symbol")).upper(),
            "name": _clean(row.get("name")),
            "price": price_value,
        }
        market_cap = _number(row.get("market_cap"))
        if market_cap is not None:
            entry["market_cap"] = market_cap
        rank = _opt_int(row.get("market_cap_rank"))
        if rank is not None:
            entry["rank"] = rank
        change = _number(row.get("price_change_percentage_24h"))
        if change is not None:
            entry["change_24h_pct"] = change
        volume = _number(row.get("total_volume"))
        if volume is not None:
            entry["volume_24h"] = volume
        image = _clean(row.get("image"))
        if image:
            entry["image"] = image
        entries.append(entry)
    return {
        "ok": True,
        "service": "markets",
        "currency": currency,
        "count": len(entries),
        "markets": entries,
        "source": SOURCE_LABEL,
        "attribution": ATTRIBUTION,
        "disclaimer": DISCLAIMER,
        "request_url": url,
    }


# ── detail ────────────────────────────────────────────────────────────────────


def detail(services: Services, coin: Any, vs_currency: Any = None) -> dict[str, Any]:
    """Return a normalized coin profile for one CoinGecko coin id."""
    cid = _validate_coin_id(coin)
    currency = _resolve_currency(services, vs_currency)
    timeout = _timeout(services)
    api_key, _source = _api_key(services)
    url = _url(
        f"coins/{urllib.parse.quote(cid, safe='')}",
        {
            "localization": "false",
            "tickers": "false",
            "market_data": "true",
            "community_data": "false",
            "developer_data": "false",
        },
    )
    data = fetch_json(url, timeout, api_key=api_key)
    if not isinstance(data, Mapping):
        raise CryptoError("CoinGecko returned an unexpected coin payload.", reason="invalid_response")
    rid = _clean(data.get("id"))
    if not rid:
        raise CryptoError("CoinGecko returned a coin payload without an id.", reason="invalid_response")

    result: dict[str, Any] = {
        "ok": True,
        "service": "detail",
        "id": rid,
        "symbol": _clean(data.get("symbol")).upper(),
        "name": _clean(data.get("name")),
    }

    description = data.get("description")
    description_text = ""
    if isinstance(description, Mapping):
        description_text = _plain_text(description.get("en"))
    if description_text:
        result["description_short"] = _clip(description_text, DESCRIPTION_LIMIT)

    categories = _str_list(data.get("categories"), MAX_CATEGORIES)
    if categories:
        result["categories"] = categories

    market_data = data.get("market_data")
    market_data = market_data if isinstance(market_data, Mapping) else {}
    current_price = _number(_currency_value(market_data.get("current_price"), currency))
    if current_price is not None:
        result["current_price"] = current_price
    result["currency"] = currency

    market_cap = _number(_currency_value(market_data.get("market_cap"), currency))
    if market_cap is not None:
        result["market_cap"] = market_cap

    rank = _opt_int(data.get("market_cap_rank"))
    if rank is None:
        rank = _opt_int(market_data.get("market_cap_rank"))
    if rank is not None:
        result["rank"] = rank

    circulating = _number(market_data.get("circulating_supply"))
    if circulating is not None:
        result["circulating_supply"] = circulating

    ath = _number(_currency_value(market_data.get("ath"), currency))
    if ath is not None:
        result["ath"] = ath
    atl = _number(_currency_value(market_data.get("atl"), currency))
    if atl is not None:
        result["atl"] = atl

    links = data.get("links")
    if isinstance(links, Mapping):
        homepage = links.get("homepage")
        if isinstance(homepage, list):
            for item in homepage:
                text = _clean(item)
                if text:
                    result["homepage"] = text
                    break
        elif isinstance(homepage, str) and _clean(homepage):
            result["homepage"] = _clean(homepage)
        whitepaper = _clean(links.get("whitepaper"))
        if whitepaper:
            result["whitepaper"] = whitepaper

    last_updated = _clean(market_data.get("last_updated")) or _clean(data.get("last_updated"))
    if last_updated:
        result["last_updated"] = last_updated

    result.update(
        {
            "source": SOURCE_LABEL,
            "attribution": ATTRIBUTION,
            "disclaimer": DISCLAIMER,
            "request_url": url,
        }
    )
    return result


# ── status ────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """Report source, auth mode, limits, rate-limit caveats and attribution (no network)."""
    currency = _resolve_currency(services, None)
    timeout = _timeout(services)
    key, source = _api_key(services)
    return {
        "ok": True,
        "plugin": PLUGIN,
        "keyless": True,
        "keyless_supported": True,
        "api_key_configured": bool(key),
        "api_key_source": source,
        "mode": "demo_key" if key else "keyless",
        "source": SOURCE_LABEL,
        "api_base": API_BASE,
        "docs_url": DOCS_URL,
        "attribution": ATTRIBUTION,
        "attribution_url": ATTRIBUTION_URL,
        "disclaimer": DISCLAIMER,
        "default_vs_currency": currency,
        "supported_vs_currencies": list(VS_CURRENCIES),
        "timeout_seconds": timeout,
        "rate_limits": {
            "keyless": (
                "About 5 calls/min per IP from a shared, dynamic pool (CoinGecko keyless docs); "
                "not for production or scheduled polling. Observed HTTP 429 with Retry-After: 60 "
                "after ~4 rapid calls on 2027-01-02."
            ),
            "demo_key": (
                "Optional free Demo key sent as x-cg-demo-api-key; raises limits to the Demo plan "
                "quota (see https://www.coingecko.com/en/api/pricing). Keyless docs warn not to "
                "send the demo header against the keyless pool, so the header is only sent when a "
                "key is configured."
            ),
            "on_429": "Back off exponentially or wait Retry-After seconds before retrying; reduce call frequency.",
        },
        "limits": {
            "max_coins_per_price": MAX_COINS,
            "default_markets_limit": DEFAULT_MARKETS_LIMIT,
            "max_markets_limit": MAX_MARKETS_LIMIT,
            "max_market_page": MAX_MARKET_PAGE,
            "description_short_chars": DESCRIPTION_LIMIT,
            "max_categories": MAX_CATEGORIES,
            "timeout_seconds": timeout,
            "max_body_bytes": MAX_BODY_BYTES,
        },
        "endpoints": {
            "ping": f"{API_BASE}/ping",
            "simple_price": f"{API_BASE}/simple/price",
            "markets": f"{API_BASE}/coins/markets",
            "search": f"{API_BASE}/search",
            "coin_detail": f"{API_BASE}/coins/{{id}}",
        },
        "caveats": list(CAVEATS),
        "verified": VERIFIED_ON,
        "verified_notes": list(VERIFIED_NOTES),
        "notes": [
            "keyless=True means CoinGecko's public API works without any key; api_key_configured "
            "reports whether the optional Demo API key setting (coingecko_api_key) or "
            "COINGECKO_API_KEY env var is populated. The key is never echoed or logged.",
            "prices are quoted in one currency per call (cad, usd, eur or gbp; default "
            "default_vs_currency, usually cad); change_24h_pct is a percentage (e.g. -3.7 means "
            "-3.7%), market_cap is in the quote currency.",
            "crypto_price calls /simple/price once with all tokens as ids, then resolves only the "
            "tokens CoinGecko did not recognize via /search exact matches and quotes those with a "
            "second /simple/price call. Prefer ids to minimize calls under the keyless rate limit; "
            "symbol/name fields are present when a token was resolved via /search.",
            "All production requests use Python stdlib urllib: read-only HTTPS GETs to "
            f"api.coingecko.com/api/v3 with User-Agent {USER_AGENT!r}, per-request timeout and a "
            "6 MiB response cap; no telemetry, subprocesses or disk writes.",
        ],
    }
