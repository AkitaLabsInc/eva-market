"""Auto Parts Desk for Eva — parts lookup and retailer search links.

Verified live 2027-01-02:

* ``https://www.amazon.ca/s?k=brake+pads`` returned HTTP 200 HTML (~2.0 MB,
  161 ``data-asin`` nodes, 60 ``s-search-result`` blocks) with a browser-like
  User-Agent; ``https://www.amazon.com/s?k=brake+pads`` returned ~1.1 MB with
  the same markup. Amazon may serve a ``bm-verify`` interstitial, a captcha,
  HTTP 403/429/503, or change markup at any time — fetches and parsing are
  defensive and failures are reported honestly.
* Retailer search URL patterns verified live: AutoZone
  (``/searchresult?searchText=``), Canadian Tire
  (``/search-results.html?q=``), PartSource (``/search?q=``), RockAuto
  (``/partsearch/?partnum=`` and ``/catalog/{make},{year},{model}``).
  eBay.ca/com, NAPA Canada and O'Reilly were bot-blocked from the verification
  host; their patterns are confirmed from site links / indexed pages and are
  link-only. PartsAvatar.ca resolves on-site search to category slugs, so no
  stable keyword query URL was verified and it is not included.

Production transport is stdlib ``urllib`` only: HTTPS GET, browser-like
User-Agent for Amazon, per-request timeout, gzip/deflate decoding and a 4 MiB
response cap. No purchases, logins, credentials, telemetry or subprocesses.
"""
from __future__ import annotations

import gzip
import html
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import UTC, datetime
from typing import Any, Callable

VERSION = "0.1.0"
PLUGIN_NAME = "auto-parts-desk"
VERIFIED_ON = "2027-01-02"

# Browser-like UA validated against Amazon.ca / Amazon.com on 2027-01-02.
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_QUERY_CHARS = 200
DEFAULT_TIMEOUT_SECONDS = 20
DEFAULT_CACHE_TTL_SECONDS = 120
POLITE_DELAY_SECONDS = 0.6
MAX_LIMIT = 10
DEFAULT_LIMIT = 10
MIN_YEAR = 1900
MAX_YEAR = 2100

MARKETS: dict[str, dict[str, str]] = {
    "ca": {
        "retailer": "Amazon.ca",
        "domain": "www.amazon.ca",
        "currency": "CAD",
        "language": "en-CA,en;q=0.9",
        "country": "Canada",
    },
    "com": {
        "retailer": "Amazon.com",
        "domain": "www.amazon.com",
        "currency": "USD",
        "language": "en-US,en;q=0.9",
        "country": "United States",
    },
}
MARKET_CODES = ("ca", "com")

# Verification status values: "live", "pattern", "blocked".
RETAILERS: list[dict[str, str]] = [
    {
        "retailer": "Amazon.ca",
        "market": "Canada",
        "url_pattern": "https://www.amazon.ca/s?k={query}",
        "verification": "live",
        "notes": (
            "Search HTML fetched live 2027-01-02 (~2.0 MB, 161 data-asin nodes) "
            "with a browser-like User-Agent. May serve bm-verify/captcha, HTTP "
            "403/429/503 or change markup; parts_search handles failures honestly."
        ),
    },
    {
        "retailer": "Amazon.com",
        "market": "United States",
        "url_pattern": "https://www.amazon.com/s?k={query}",
        "verification": "live",
        "notes": (
            "Search HTML fetched live 2027-01-02 (~1.1 MB, same markup). Currency "
            "is read per item (the verification host received CAD-localized prices)."
        ),
    },
    {
        "retailer": "eBay.ca",
        "market": "Canada",
        "url_pattern": "https://www.ebay.ca/sch/i.html?_nkw={query}",
        "verification": "pattern",
        "notes": (
            "Canonical eBay search pattern confirmed from indexed eBay.ca search "
            "links; the verification host received an eBay error page (bot block). "
            "Link-only — never scraped."
        ),
    },
    {
        "retailer": "eBay.com",
        "market": "United States",
        "url_pattern": "https://www.ebay.com/sch/i.html?_nkw={query}",
        "verification": "pattern",
        "notes": (
            "Canonical eBay search pattern; verification host was blocked with an "
            "error page. Link-only — never scraped."
        ),
    },
    {
        "retailer": "RockAuto",
        "market": "US / Canada shipping",
        "url_pattern": (
            "https://www.rockauto.com/en/partsearch/?partnum={part_number} or "
            "https://www.rockauto.com/en/catalog/{make},{year},{model}"
        ),
        "verification": "live",
        "notes": (
            "Part-number search, catalog root and catalog/{make},{year},{model} "
            "paths returned HTTP 200 live 2027-01-02. No general keyword search "
            "endpoint was verified; keyword-only links open the catalog."
        ),
    },
    {
        "retailer": "AutoZone",
        "market": "United States",
        "url_pattern": "https://www.autozone.com/searchresult?searchText={query}",
        "verification": "live",
        "notes": "Search URL returned live results 2027-01-02 (US pricing).",
    },
    {
        "retailer": "NAPA Canada",
        "market": "Canada",
        "url_pattern": "https://www.napacanada.com/en/search?text={query}",
        "verification": "blocked",
        "notes": (
            "URL pattern confirmed from napacanada.com's own search links; a "
            "Cloudflare challenge blocked automated result verification. Link-only."
        ),
    },
    {
        "retailer": "O'Reilly Auto Parts",
        "market": "United States",
        "url_pattern": "https://www.oreillyauto.com/search?q={query}",
        "verification": "blocked",
        "notes": (
            "URL pattern confirmed from indexed oreillyauto.com search links; the "
            "site returns Access Denied to automated probes. Link-only."
        ),
    },
    {
        "retailer": "Canadian Tire",
        "market": "Canada",
        "url_pattern": "https://www.canadiantire.ca/en/search-results.html?q={query}",
        "verification": "live",
        "notes": "Search URL returned live results 2027-01-02 (79 for brake pads).",
    },
    {
        "retailer": "PartSource",
        "market": "Canada",
        "url_pattern": "https://www.partsource.ca/search?q={query}",
        "verification": "live",
        "notes": "Search URL returned live results 2027-01-02 (3,454 for brake pads).",
    },
]

NO_FREE_OEM_API = (
    "No free, keyless OEM part-catalog API was verified. OEM catalogs are "
    "make-specific and typically gated or licensed, so this plugin does not "
    "claim OEM catalog lookup: use parts_links (with year/make/model) to open "
    "retailer searches and verify fitment against the OEM part number, VIN or "
    "a dealer."
)

SEARCH_CAVEATS = [
    "Public Amazon search pages can change markup, block automated requests with 403/429/503 or serve a captcha/interstitial.",
    "Prices, currency, sellers and availability vary by marketplace, location and time; results include sponsored placements.",
    "Fitment must be verified against the OEM/part number, VIN or dealer before buying — listing titles can be wrong or universal-fit.",
    "Amazon search pages are read only for user-requested parts research; this plugin is not affiliated with Amazon, uses no affiliate links, and never buys, logs in or stores credentials.",
    "Amazon's Conditions of Use apply; keep requests occasional (short in-process cache, one request per market per search).",
]

SEARCH_NOTES = [
    "Prices, currency and availability can change at any time; currency is reported per item.",
    "Results include sponsored placements; verify the part number and fitment before buying.",
    "No purchases, logins or credentials: only a public search page is read and /dp/ links are built.",
]

LINK_NOTES = [
    "Links open retailer search pages in a browser; parts_links fetches no pages and places no orders.",
    "RockAuto uses part-number search when part_number is supplied, otherwise its catalog path for the supplied make/year/model.",
    "Verify fitment against the OEM part number or VIN before buying — titles and search matches can be wrong.",
    "PartsAvatar.ca is not included because its site search resolves to category slugs and no stable keyword-search URL was verified; browse https://partsavatar.ca/ directly.",
]

LINK_CAVEATS = [
    "Retailer search pages may be localized, bot-protected or unavailable in your region.",
    "Prices and stock are not fetched by parts_links.",
]

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
    "cache_ttl_seconds": DEFAULT_CACHE_TTL_SECONDS,
}

Fetcher = Callable[[str, dict[str, str]], Any]
_MISSING = object()
_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CACHE_LOCK = threading.Lock()

_RESULT_START_RE = re.compile(
    r'<div[^>]*data-component-type="s-search-result"[^>]*>', re.IGNORECASE
)
_ASIN_RE = re.compile(r'data-asin="([A-Z0-9]{10})"')
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_H2_RE = re.compile(r"<h2[^>]*>(.*?)</h2>", re.S | re.I)
_H2_ARIA_RE = re.compile(r'<h2[^>]*aria-label="([^"]+)"', re.I)
_SPONSORED_PREFIX_RE = re.compile(r"^(?:Sponsored Ad|Sponsored)\s*[-\u2013\u2014]\s*", re.I)
_OFFSCREEN_RE = re.compile(r'class="a-offscreen">([^<]+)<')
_WHOLE_FRACTION_RE = re.compile(
    r'class="a-price-whole">(.*?)<span class="a-price-fraction">(\d{1,2})</span>',
    re.S,
)
_RATING_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*out of 5 stars")
_REVIEWS_RE = re.compile(r'aria-label="([\d,]+)\s+(?:ratings?|reviews?)"', re.I)
_REVIEWS_TEXT_RE = re.compile(r">([\d,]+)\s+(?:ratings?|reviews?)<", re.I)
_PRICE_NUMBER_RE = re.compile(r"\d[\d\u00a0\u202f.,]*\d|\d")
_PRICE_TAG_RE = re.compile(r'<span class="([^"]*a-price[^"]*)"[^>]*>')

_BLOCK_MARKERS = (
    "enter the characters you see below",
    "type the characters you see",
    "/errors/validatecaptcha",
    "validatecaptcha",
    "bm-verify",
    "robot check",
    "api-services-support@amazon.com",
)


class PartsError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details or {}


def clear_cache() -> None:
    """Drop every in-process cached search result (tests / manual refresh)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = _SPACE_RE.sub(" ", str(value)).strip()
    return text or None


def _strip_tags(fragment: str) -> str:
    return _clean(html.unescape(_TAG_RE.sub(" ", fragment))) or ""


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", "")
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def amazon_search_url(market: str, query: str) -> str:
    info = MARKETS[market]
    return f"https://{info['domain']}/s?" + urllib.parse.urlencode({"k": query})


def _looks_blocked(page: str) -> bool:
    lowered = page.lower()
    if any(marker in lowered for marker in _BLOCK_MARKERS):
        return True
    return len(page) < 100_000 and "captcha" in lowered


def _decode_body(raw: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").lower()
    if "gzip" in encoding:
        return gzip.decompress(raw)
    if "deflate" in encoding:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


def _parse_title(block: str) -> str | None:
    match = _H2_RE.search(block)
    title = _strip_tags(match.group(1)) if match else ""
    if not title:
        match = _H2_ARIA_RE.search(block)
        if match:
            title = html.unescape(match.group(1)).strip()
    if not title:
        return None
    title = _SPONSORED_PREFIX_RE.sub("", title)
    return _clean(title)


def _parse_price(block: str) -> tuple[float | None, str | None]:
    for match in _PRICE_TAG_RE.finditer(block):
        classes = match.group(1)
        if "a-text-price" in classes:
            continue
        window = block[match.start() : match.start() + 1400]
        raw: str | None = None
        offscreen = _OFFSCREEN_RE.search(window)
        if offscreen:
            raw = html.unescape(offscreen.group(1)).strip()
        else:
            combined = _WHOLE_FRACTION_RE.search(window)
            if combined:
                whole = re.sub(
                    r"[^\d]", "", _TAG_RE.sub("", combined.group(1))
                )
                if whole:
                    raw = f"{whole}.{combined.group(2)}"
        if not raw:
            continue
        upper = raw.upper()
        currency: str | None = None
        if "CAD" in upper or "CDN" in upper or "C$" in upper:
            currency = "CAD"
        elif "USD" in upper or "US$" in upper:
            currency = "USD"
        number = _PRICE_NUMBER_RE.search(raw)
        if not number:
            continue
        try:
            price = _parse_price_number(number.group(0))
        except ValueError:
            continue
        if not math.isfinite(price) or price < 0:
            continue
        return price, currency
    return None, None


def _parse_price_number(text: str) -> float:
    """Parse a localized price number ("1,234.56", "1.234,56", "48,90")."""
    cleaned = text.replace("\u00a0", "").replace("\u202f", "").strip()
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and 1 <= len(parts[1]) <= 2:
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif cleaned.count(".") > 1:
        cleaned = cleaned.replace(".", "")
    return float(cleaned)


def _parse_rating(block: str) -> float | None:
    match = _RATING_RE.search(block)
    if not match:
        return None
    try:
        rating = float(match.group(1))
    except ValueError:
        return None
    return rating if 0.0 <= rating <= 5.0 else None


def _parse_review_count(block: str) -> int | None:
    match = _REVIEWS_RE.search(block) or _REVIEWS_TEXT_RE.search(block)
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_amazon_results(page: str, market: str) -> list[dict[str, Any]]:
    """Parse ``s-search-result`` blocks into normalized dicts.

    Returns ``{market, asin, title, price?, currency?, rating?,
    review_count?, url}`` (nullable fields are ``None`` when absent). URL is
    always ``https://<amazon domain>/dp/<ASIN>``. Sponsored results are kept;
    duplicate ASINs are dropped, first occurrence wins.
    """
    if market not in MARKETS:
        raise PartsError(f"Unknown market: {market}", reason="invalid_market")
    info = MARKETS[market]
    default_currency = info["currency"]
    starts = [match.start() for match in _RESULT_START_RE.finditer(page)]
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(page)
        block = page[start:end]
        asin_match = _ASIN_RE.search(block[:700])
        if not asin_match:
            continue
        asin = asin_match.group(1)
        if asin in seen:
            continue
        title = _parse_title(block)
        if not title:
            continue
        price, currency = _parse_price(block)
        seen.add(asin)
        results.append(
            {
                "market": market,
                "asin": asin,
                "title": title,
                "price": price,
                "currency": (currency or default_currency) if price is not None else None,
                "rating": _parse_rating(block),
                "review_count": _parse_review_count(block),
                "url": f"https://{info['domain']}/dp/{asin}",
            }
        )
    return results


def _rockauto_url(
    part_number: str | None,
    make: str | None,
    year: int | None,
    model: str | None,
) -> str:
    if part_number:
        return "https://www.rockauto.com/en/partsearch/?" + urllib.parse.urlencode(
            {"partnum": part_number}
        )
    if make and year and model:
        tokens = [make, str(year), model]
        slug = ",".join(urllib.parse.quote(token.lower(), safe="") for token in tokens)
        return f"https://www.rockauto.com/en/catalog/{slug}"
    if make and year:
        slug = ",".join(
            urllib.parse.quote(token, safe="")
            for token in (make.lower(), str(year))
        )
        return f"https://www.rockauto.com/en/catalog/{slug}"
    if make:
        return (
            "https://www.rockauto.com/en/catalog/"
            + urllib.parse.quote(make.lower(), safe="")
        )
    return "https://www.rockauto.com/en/catalog/"


class PartsDesk:
    """Parts lookup: Amazon search parsing and retailer link building."""

    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock
        self._settings = self._read_settings()

    # -- settings ---------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001 - settings boundary
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _timeout(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS, 5, 120
            )
        )

    def _cache_ttl(self) -> int:
        return self._int_setting(
            "cache_ttl_seconds", DEFAULT_CACHE_TTL_SECONDS, 0, 3600
        )

    def _cache_get(self, key: str) -> Any:
        if self._cache_ttl() <= 0:
            return _MISSING
        with _CACHE_LOCK:
            entry = _CACHE.get(key)
            if entry is None:
                return _MISSING
            expires, value = entry
            if expires <= self._clock():
                _CACHE.pop(key, None)
                return _MISSING
            return value

    def _cache_put(self, key: str, value: list[dict[str, Any]]) -> None:
        if self._cache_ttl() <= 0:
            return
        with _CACHE_LOCK:
            _CACHE[key] = (self._clock() + self._cache_ttl(), value)

    # -- HTTP -------------------------------------------------------------

    def _http_error(self, market: str, url: str, code: int) -> PartsError:
        name = MARKETS[market]["retailer"]
        if code == 403:
            return PartsError(
                f"{name} search returned HTTP 403 (blocked automated request); "
                f"open {url} in a browser instead.",
                reason="blocked",
                details={"search_url": url, "status": code},
            )
        if code == 429:
            return PartsError(
                f"{name} rate-limited the request (HTTP 429); wait and retry, or "
                f"open {url} in a browser.",
                reason="rate_limited",
                details={"search_url": url, "status": code},
            )
        if code == 503:
            return PartsError(
                f"{name} returned HTTP 503 (service unavailable); try again later "
                f"or open {url} in a browser.",
                reason="unavailable",
                details={"search_url": url, "status": code},
            )
        return PartsError(
            f"{name} returned HTTP {code}; open {url} in a browser instead.",
            reason="http",
            details={"search_url": url, "status": code},
        )

    def _headers(self, market: str) -> dict[str, str]:
        return {
            "User-Agent": BROWSER_USER_AGENT,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": MARKETS[market]["language"],
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
        }

    def _fetch_html(self, market: str, url: str) -> str:
        headers = self._headers(market)
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, dict(headers))
            except PartsError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._http_error(market, url, int(exc.code)) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise PartsError(
                    f"{MARKETS[market]['retailer']} fetch failed "
                    f"({type(exc).__name__}); open {url} in a browser.",
                    reason="network",
                    details={"search_url": url},
                ) from exc
        else:
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                    raw = response.read(MAX_BODY_BYTES + 1)
                    if len(raw) > MAX_BODY_BYTES:
                        raise PartsError(
                            f"{MARKETS[market]['retailer']} response exceeded "
                            f"{MAX_BODY_BYTES // (1024 * 1024)} MiB; open {url} in a browser.",
                            reason="too_large",
                            details={"search_url": url},
                        )
                    response_headers = getattr(response, "headers", None)
                    encoding = ""
                    if response_headers is not None:
                        try:
                            encoding = response_headers.get("Content-Encoding", "") or ""
                        except Exception:  # noqa: BLE001 - header boundary
                            encoding = ""
                    if "gzip" in encoding.lower() or "deflate" in encoding.lower():
                        try:
                            raw = _decode_body(raw, encoding)
                        except (OSError, EOFError, zlib.error) as exc:
                            raise PartsError(
                                f"{MARKETS[market]['retailer']} response could not be decompressed "
                                f"({type(exc).__name__}); open {url} in a browser.",
                                reason="bad_response",
                                details={"search_url": url},
                            ) from exc
            except PartsError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._http_error(market, url, int(exc.code)) from exc
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                raise PartsError(
                    f"{MARKETS[market]['retailer']} network error "
                    f"({type(exc).__name__}); open {url} in a browser.",
                    reason="network",
                    details={"search_url": url},
                ) from exc
            payload = raw
        if isinstance(payload, bytes):
            try:
                page = payload.decode("utf-8", errors="replace")
            except Exception as exc:  # noqa: BLE001 - decode boundary
                raise PartsError(
                    f"{MARKETS[market]['retailer']} response could not be decoded.",
                    reason="bad_response",
                    details={"search_url": url},
                ) from exc
        else:
            page = str(payload)
        if _looks_blocked(page):
            raise PartsError(
                f"{MARKETS[market]['retailer']} returned a challenge/captcha page "
                f"instead of results; open {url} in a browser.",
                reason="blocked",
                details={"search_url": url},
            )
        return page

    # -- tools ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": VERSION,
            "toolset": "parts",
            "verified_on": VERIFIED_ON,
            "markets": [
                {
                    "market": code,
                    "retailer": info["retailer"],
                    "domain": info["domain"],
                    "currency_default": info["currency"],
                    "country": info["country"],
                    "search_url_template": f"https://{info['domain']}/s?k={{query}}",
                }
                for code, info in MARKETS.items()
            ],
            "retailers": [dict(item) for item in RETAILERS],
            "capabilities": {
                "search_markets": list(MARKET_CODES),
                "default_market": "both",
                "max_results_per_market": MAX_LIMIT,
                "price_filters": "client-side min_price/max_price on displayed price (no FX conversion)",
                "link_builders": [item["retailer"] for item in RETAILERS],
            },
            "no_free_oem_api": NO_FREE_OEM_API,
            "caveats": list(SEARCH_CAVEATS),
            "amazon_tos": (
                "Amazon search pages are fetched only when the user requests a parts "
                "search. This plugin is not affiliated with Amazon, uses no affiliate "
                "links, never places orders, never logs in and never stores credentials. "
                "Amazon's Conditions of Use apply; verify prices on Amazon before buying."
            ),
            "limits": {
                "max_results_per_market": MAX_LIMIT,
                "default_results_per_market": DEFAULT_LIMIT,
                "timeout_seconds": self._timeout(),
                "cache_ttl_seconds": self._cache_ttl(),
            },
            "notes": [
                "Auto Parts Desk builds retailer links and reads Amazon search pages only; no other retailer site is scraped.",
                "Run parts_links for eBay, RockAuto, AutoZone, NAPA Canada, O'Reilly, Canadian Tire and PartSource search URLs.",
            ],
        }

    def search(
        self,
        query: Any,
        *,
        market: str = "both",
        limit: Any = DEFAULT_LIMIT,
        min_price: Any = None,
        max_price: Any = None,
    ) -> dict[str, Any]:
        cleaned = _clean(query)
        if not cleaned:
            raise PartsError(
                "query is required: a part number or keywords (e.g. 'brake pads' or 'MKD658').",
                reason="invalid_query",
            )
        if len(cleaned) > MAX_QUERY_CHARS:
            raise PartsError(
                f"query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        if market not in ("ca", "com", "both"):
            raise PartsError(
                "market must be 'ca', 'com' or 'both'.", reason="invalid_market"
            )
        raw_limit = _num(limit)
        if raw_limit is None:
            limit_value = DEFAULT_LIMIT
        else:
            limit_value = max(1, min(MAX_LIMIT, int(raw_limit)))

        min_value: float | None = None
        max_value: float | None = None
        for label, raw in (("min_price", min_price), ("max_price", max_price)):
            if raw is None or raw == "":
                continue
            value = _num(raw)
            if value is None or value < 0:
                raise PartsError(
                    f"{label} must be a non-negative number.", reason="invalid_price"
                )
            if label == "min_price":
                min_value = value
            else:
                max_value = value
        if min_value is not None and max_value is not None and min_value > max_value:
            raise PartsError(
                "min_price cannot be greater than max_price.", reason="invalid_price_range"
            )

        markets = list(MARKET_CODES) if market == "both" else [market]
        search_urls = {code: amazon_search_url(code, cleaned) for code in markets}
        results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        counts: dict[str, int] = {}

        for index, code in enumerate(markets):
            url = search_urls[code]
            cache_key = f"amazon:{code}:{cleaned.casefold()}"
            cached = self._cache_get(cache_key)
            if cached is not _MISSING:
                items = [dict(item) for item in cached]
                fetched_live = False
            else:
                try:
                    page = self._fetch_html(code, url)
                    items = parse_amazon_results(page, code)
                except PartsError as exc:
                    errors.append(
                        {
                            "market": code,
                            "reason": exc.reason,
                            "message": str(exc),
                            "search_url": url,
                        }
                    )
                    continue
                self._cache_put(cache_key, items)
                fetched_live = True
            if (
                fetched_live
                and self._fetcher is None
                and index + 1 < len(markets)
            ):
                time.sleep(POLITE_DELAY_SECONDS)

            filtered: list[dict[str, Any]] = []
            for item in items:
                price = item.get("price")
                if min_value is not None or max_value is not None:
                    if price is None:
                        continue
                    if min_value is not None and price < min_value:
                        continue
                    if max_value is not None and price > max_value:
                        continue
                filtered.append(item)
            selected = filtered[:limit_value]
            counts[code] = len(selected)
            results.extend(selected)

        if errors and len(errors) == len(markets) and not results:
            raise PartsError(
                "Amazon search was blocked or unavailable for every requested "
                "market. Open the search URL(s) directly in a browser: "
                + "; ".join(f"{code}: {url}" for code, url in search_urls.items()),
                reason="amazon_unavailable",
                details={"errors": errors, "search_urls": search_urls},
            )

        notes = list(SEARCH_NOTES)
        if errors:
            notes.append(
                "Some markets failed; see errors. Results shown are from the markets that succeeded."
            )
        if min_value is not None or max_value is not None:
            notes.append(
                "Price filters compare each item's displayed price in its own currency; no currency conversion is performed."
            )
        if not results and not errors:
            notes.append(
                "No listings were parsed; the query may have no matches or Amazon may have changed its markup."
            )
        if any(
            item.get("market") == "com" and item.get("currency") == "CAD"
            for item in results
        ):
            notes.append(
                "Amazon.com returned CAD-localized prices for this request; currency is reported per item."
            )

        return {
            "ok": True,
            "query": cleaned,
            "market": market,
            "markets": markets,
            "limit": limit_value,
            "filters": {"min_price": min_value, "max_price": max_value},
            "count": len(results),
            "counts": counts,
            "results": results,
            "search_urls": search_urls,
            "errors": errors,
            "partial": bool(errors),
            "notes": notes,
            "retrieved_at": iso_utc(self._clock()),
        }

    def links(
        self,
        *,
        part_number: Any = None,
        query: Any = None,
        year: Any = None,
        make: Any = None,
        model: Any = None,
    ) -> dict[str, Any]:
        pn = _clean(part_number)
        q = _clean(query)
        if not pn and not q:
            raise PartsError(
                "Provide part_number or query (one is required) to build retailer links.",
                reason="missing_query",
            )
        year_value: int | None = None
        if year is not None and year != "":
            raw_year = _num(year)
            if raw_year is None or not float(raw_year).is_integer():
                raise PartsError("year must be a whole number (1900-2100).", reason="invalid_year")
            year_value = int(raw_year)
            if year_value < MIN_YEAR or year_value > MAX_YEAR:
                raise PartsError(
                    f"year must be between {MIN_YEAR} and {MAX_YEAR}.",
                    reason="invalid_year",
                )
        make_value = _clean(make)
        model_value = _clean(model)

        terms = [term for term in (pn, q, str(year_value) if year_value else None, make_value, model_value) if term]
        keyword = " ".join(terms)
        encoded = urllib.parse.quote_plus(keyword)
        rockauto = _rockauto_url(pn, make_value, year_value, model_value)

        links = [
            {"retailer": "Amazon.ca", "url": f"https://www.amazon.ca/s?k={encoded}"},
            {"retailer": "Amazon.com", "url": f"https://www.amazon.com/s?k={encoded}"},
            {"retailer": "eBay.ca", "url": f"https://www.ebay.ca/sch/i.html?_nkw={encoded}"},
            {"retailer": "eBay.com", "url": f"https://www.ebay.com/sch/i.html?_nkw={encoded}"},
            {"retailer": "RockAuto", "url": rockauto},
            {"retailer": "AutoZone", "url": f"https://www.autozone.com/searchresult?searchText={encoded}"},
            {"retailer": "NAPA Canada", "url": f"https://www.napacanada.com/en/search?text={encoded}"},
            {"retailer": "O'Reilly Auto Parts", "url": f"https://www.oreillyauto.com/search?q={encoded}"},
            {"retailer": "Canadian Tire", "url": f"https://www.canadiantire.ca/en/search-results.html?q={encoded}"},
            {"retailer": "PartSource", "url": f"https://www.partsource.ca/search?q={encoded}"},
        ]
        return {
            "ok": True,
            "part_number": pn,
            "query": q,
            "keyword": keyword,
            "vehicle": {"year": year_value, "make": make_value, "model": model_value},
            "count": len(links),
            "links": links,
            "notes": list(LINK_NOTES),
            "caveats": list(LINK_CAVEATS),
            "retrieved_at": iso_utc(self._clock()),
        }
