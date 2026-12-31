"""SEC EDGAR transport for the sec-edgar plugin.

Everything here is stdlib + ``hermes_sdk.HttpError``. The client:

* resolves the SEC User-Agent from ``EVA_SEC_USER_AGENT`` (environment or declared secret) or the
  plugin's ``user_agent`` setting,
* serialises requests through one process-wide limiter (one in-flight request, ≥220 ms between
  starts by default — comfortably under the SEC's 10 requests/second fair-access limit),
* retries 403/408/429/5xx with ``Retry-After`` or exponential backoff,
* caches JSON (and cleaned document text) as JSON envelopes under ``services.data_dir/cache``,
* only ever sends requests to data.sec.gov, www.sec.gov and efts.sec.gov.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit, urlunsplit

from hermes_sdk import HttpError

DEFAULT_USER_AGENT = "Eva Agent sec-edgar plugin (set user_agent to your name and email)"
ENV_USER_AGENT = "EVA_SEC_USER_AGENT"

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
COMPANYCONCEPT_URL = (
    "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/{taxonomy}/{tag}.json"
)
EFTS_SEARCH_URL = "https://efts.sec.gov/LATEST/search-index"
ARCHIVES_BASE = "https://www.sec.gov/Archives/edgar/data"

DATA_HOSTS = frozenset({"data.sec.gov"})
WWW_HOSTS = frozenset({"www.sec.gov"})
SEARCH_HOSTS = frozenset({"efts.sec.gov"})
DOCUMENT_HOSTS = frozenset({"www.sec.gov", "data.sec.gov"})
API_HOSTS = frozenset({"data.sec.gov", "www.sec.gov"})

DEFAULT_TTL_MINUTES: dict[str, float] = {
    "submissions": 10,
    "companyfacts": 720,
    "tickers": 1440,
    "search": 5,
    "documents": 60,
}
DEFAULT_MIN_INTERVAL_MS = 220.0
MAX_RETRIES = 2
RETRY_STATUSES = frozenset({403, 408, 425, 429, 500, 502, 503, 504})
REQUEST_TIMEOUT = 60.0
MAX_RETRY_AFTER = 60.0


# ── errors ────────────────────────────────────────────────────────────────────


class EdgarError(Exception):
    """A user-presentable SEC EDGAR failure."""

    reason = "failed"

    def __init__(self, message: str, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason or type(self).reason


class EdgarInputError(EdgarError):
    """The caller supplied something the plugin cannot use."""

    reason = "invalid_input"


class EdgarNotFound(EdgarError):
    """The SEC endpoint had no such record."""

    reason = "not_found"


class EdgarHTTPError(EdgarError):
    """The SEC endpoint answered with a non-retryable (or exhausted) HTTP error."""

    def __init__(
        self,
        message: str,
        *,
        status: int,
        url: str,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, reason="http_error")
        self.status = status
        self.url = url
        self.retry_after = retry_after


# ── settings / user agent ─────────────────────────────────────────────────────


def _setting(services: Any, key: str, default: Any) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:  # noqa: BLE001 - a settings failure must not break a read
        return default
    return default if value is None else value


def _number_setting(services: Any, key: str, default: float, *, minimum: float = 0.0,
                    maximum: float = 1e9) -> float:
    raw = _setting(services, key, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value != value:  # NaN
        return default
    return max(minimum, min(maximum, value))


def _clean_user_agent(value: str) -> str:
    text = " ".join(str(value or "").split())
    return text[:256]


def resolve_user_agent(services: Any) -> str:
    """User-Agent for SEC requests: declared env/process env, then setting, then default.

    The SEC requires a descriptive User-Agent naming an organisation and a contact email and may
    answer HTTP 403 otherwise. ``EVA_SEC_USER_AGENT`` overrides the ``user_agent`` setting.
    """
    env_value = ""
    try:
        env_value = str(services.secrets.get(ENV_USER_AGENT) or "").strip()
    except Exception:  # noqa: BLE001 - undeclared/unavailable secrets are simply absent
        env_value = ""
    if not env_value:
        env_value = os.environ.get(ENV_USER_AGENT, "").strip()
    if env_value:
        return _clean_user_agent(env_value)
    setting = str(_setting(services, "user_agent", "") or "").strip()
    return _clean_user_agent(setting) or DEFAULT_USER_AGENT


# ── rate limiting ─────────────────────────────────────────────────────────────


class RateLimiter:
    """One in-flight request at a time, with a minimum gap between request starts."""

    def __init__(self, min_interval: float = DEFAULT_MIN_INTERVAL_MS / 1000.0, *,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.min_interval = max(0.0, float(min_interval))
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last_start: float | None = None

    @contextmanager
    def slot(self):
        # The lock is held for the whole request: only one request is in flight, and the next
        # request cannot start until min_interval has elapsed since the previous start.
        with self._lock:
            if self._last_start is not None and self.min_interval > 0:
                wait = self.min_interval - (self._clock() - self._last_start)
                if wait > 0:
                    self._sleep(wait)
            self._last_start = self._clock()
            yield


_LIMITERS: dict[float, RateLimiter] = {}
_LIMITERS_LOCK = threading.Lock()


def limiter_for(min_interval: float, *, clock: Callable[[], float] | None = None,
                sleep: Callable[[float], None] | None = None) -> RateLimiter:
    """Share one limiter per interval in normal use; tests may inject clock/sleep."""
    if clock is not None or sleep is not None:
        return RateLimiter(min_interval, clock=clock or time.monotonic,
                           sleep=sleep or time.sleep)
    key = round(float(min_interval), 4)
    with _LIMITERS_LOCK:
        limiter = _LIMITERS.get(key)
        if limiter is None:
            limiter = RateLimiter(min_interval)
            _LIMITERS[key] = limiter
        return limiter


# ── URL and header helpers ────────────────────────────────────────────────────


def validate_url(url: str, hosts: frozenset[str]) -> str:
    """Return a normalised https URL for one of ``hosts`` or raise ``EdgarInputError``."""
    raw = str(url or "").strip()
    if not raw:
        raise EdgarInputError("No URL was given.")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise EdgarInputError(f"Invalid URL: {raw!r}.") from exc
    if parts.scheme.lower() != "https":
        raise EdgarInputError("Only https:// URLs are allowed for SEC EDGAR requests.")
    if parts.username is not None or parts.password is not None:
        raise EdgarInputError("SEC EDGAR URLs must not contain credentials.")
    host = (parts.hostname or "").lower()
    if host not in hosts:
        allowed = ", ".join(sorted(hosts))
        raise EdgarInputError(
            f"Host {host or '(none)'!r} is not allowed; sec-edgar only contacts {allowed}."
        )
    if port not in (None, 443):
        raise EdgarInputError(f"Unexpected port {port} for SEC EDGAR host {host}.")
    return urlunsplit(("https", host, parts.path or "/", parts.query, ""))


def _header(headers: Mapping[str, Any] | None, name: str) -> str | None:
    if not headers:
        return None
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return None if value is None else str(value)
    return None


def parse_retry_after_seconds(headers: Mapping[str, Any] | None) -> float | None:
    """``Retry-After`` as seconds (delta-seconds or HTTP date), clamped to 0..60, or None."""
    raw = _header(headers, "retry-after")
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - datetime.now(UTC)).total_seconds()
    return max(0.0, min(MAX_RETRY_AFTER, seconds))


def archives_url(cik: int | str, accession: str, document: str = "") -> str:
    """EDGAR Archives URL for a filing or one of its documents."""
    cik_int = int(str(cik).lstrip("0") or "0")
    acc = str(accession).replace("-", "")
    base = f"{ARCHIVES_BASE}/{cik_int}/{acc}/"
    if not document:
        return base + "index.json"
    name = str(document).lstrip("/")
    return base + name


# ── HTML / XML to text ────────────────────────────────────────────────────────

_SKIP_TAGS = frozenset({"script", "style", "noscript", "head", "title", "template", "svg"})
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
    "source", "track", "wbr",
})
_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "body", "br", "dd", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hr", "html", "li", "main", "nav", "ol", "p", "pre", "section", "table",
    "tbody", "tfoot", "thead", "tr", "ul",
})
_CELL_TAGS = frozenset({"td", "th"})
_INLINE_TAGS = frozenset({
    "a", "abbr", "b", "bdi", "bdo", "cite", "code", "data", "dfn", "em", "font", "i",
    "ix:continuation", "ix:exclude", "ix:fraction", "ix:nonfraction", "ix:nonnumeric", "kbd",
    "mark", "q", "s", "samp", "small", "span", "strong", "sub", "sup", "time", "u", "var",
    "wbr",
})
_DISPLAY_NONE = re.compile(r"display\s*:\s*none", re.IGNORECASE)
_WHITESPACE = re.compile(r"[ \t\f\v\u00a0]+")


class _TextExtractor(HTMLParser):
    """Readable text from HTML/XHTML: skips scripts, styles and hidden inline-XBRL headers."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    @staticmethod
    def _hidden(tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if tag in _SKIP_TAGS or tag == "ix:header":
            return True
        for key, value in attrs:
            name = (key or "").lower()
            if name == "hidden":
                return True
            if name == "aria-hidden" and str(value or "").strip().lower() == "true":
                return True
            if name == "style" and value and _DISPLAY_NONE.search(value):
                return True
        return False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if self._skip_depth:
            if name not in _VOID_TAGS:
                self._skip_depth += 1
            return
        if self._hidden(name, attrs):
            if name not in _VOID_TAGS:
                self._skip_depth = 1
            return
        if name in _BLOCK_TAGS:
            self.parts.append("\n")
        elif name in _CELL_TAGS:
            self.parts.append(" ")
        elif name not in _INLINE_TAGS:
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if self._skip_depth:
            return
        if self._hidden(name, attrs):
            return
        if name in _BLOCK_TAGS:
            self.parts.append("\n")
        elif name in _CELL_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if self._skip_depth:
            self._skip_depth -= 1
            return
        if name in _BLOCK_TAGS:
            self.parts.append("\n")
        elif name in _CELL_TAGS:
            self.parts.append(" ")
        elif name not in _INLINE_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth or not data:
            return
        self.parts.append(data)


def html_to_text(markup: str) -> str:
    """Strip HTML/XML tags, scripts, styles and hidden XBRL headers into readable lines."""
    parser = _TextExtractor()
    try:
        parser.feed(str(markup or ""))
        parser.close()
    except Exception:  # noqa: BLE001 - malformed markup: use what was extracted
        pass
    raw = "".join(parser.parts).replace("\r\n", "\n").replace("\r", "\n").replace("\u200b", "")
    lines: list[str] = []
    for line in raw.split("\n"):
        cleaned = _WHITESPACE.sub(" ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines)


# ── cache + HTTP client ───────────────────────────────────────────────────────


class EdgarClient:
    """Cached, rate-limited client over ``services.http``."""

    def __init__(self, services: Any, *, http: Any = None,
                 sleep: Callable[[float], None] | None = None,
                 clock: Callable[[], float] | None = None,
                 monotonic: Callable[[], float] | None = None,
                 max_retries: int = MAX_RETRIES) -> None:
        self.services = services
        self.data_dir = Path(services.data_dir)
        self._http = http if http is not None else services.http
        if self._http is None:
            raise EdgarError(
                "SEC EDGAR requires the host HTTP service; this profile has no network access.",
                reason="network",
            )
        self.user_agent = resolve_user_agent(services)
        self._sleep = sleep or time.sleep
        self._now = clock or time.time
        self._monotonic = monotonic or time.monotonic
        self.max_retries = max(0, int(max_retries))
        self.timeout = REQUEST_TIMEOUT
        interval_ms = _number_setting(
            services, "min_request_interval_ms", DEFAULT_MIN_INTERVAL_MS,
            minimum=0.0, maximum=5000.0,
        )
        self._limiter = limiter_for(interval_ms / 1000.0, clock=monotonic, sleep=sleep)
        self._ticker_cache: dict[str, Any] | None = None

    # -- cache -----------------------------------------------------------------

    def ttl_seconds(self, kind: str) -> float:
        base = kind[:-4] if kind.endswith("_raw") else kind
        setting_key = f"{base}_ttl_minutes"
        default = DEFAULT_TTL_MINUTES.get(base, 10)
        minutes = _number_setting(self.services, setting_key, default, minimum=0.0, maximum=525600.0)
        return minutes * 60.0

    def _cache_file(self, kind: str, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]
        return self.data_dir / "cache" / kind / f"{digest}.json"

    def _cache_read(self, kind: str, key: str, ttl: float) -> Any:
        if ttl <= 0:
            return None
        path = self._cache_file(kind, key)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        if not isinstance(payload, dict) or payload.get("key") != key:
            return None
        try:
            fetched_at = float(payload.get("fetched_at"))
        except (TypeError, ValueError):
            return None
        age = self._now() - fetched_at
        if age < -300 or age >= ttl:
            return None
        return payload.get("value")

    def _cache_write(self, kind: str, key: str, value: Any) -> None:
        path = self._cache_file(kind, key)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            envelope = {"key": key, "fetched_at": self._now(), "value": value}
            tmp.write_text(json.dumps(envelope, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    # -- HTTP ------------------------------------------------------------------

    @staticmethod
    def _backoff(attempt: int) -> float:
        return min(8.0, 0.5 * (2 ** attempt))

    def _http_error(self, status: int, url: str, detail: str, retry_after: float | None) -> EdgarError:
        if status == 403:
            message = (
                "SEC EDGAR returned HTTP 403 (forbidden). SEC requires a descriptive User-Agent "
                "naming your organisation and a contact email — set the sec-edgar `user_agent` "
                "setting (for example 'Shaun K. ada@example.com') or EVA_SEC_USER_AGENT."
            )
        elif status == 429:
            message = "SEC EDGAR rate limit hit (HTTP 429); wait a moment and try again."
        else:
            message = f"SEC EDGAR returned HTTP {status} for {url}."
        if detail:
            message = f"{message} Server said: {detail[:200]}"
        return EdgarHTTPError(message, status=status, url=url, retry_after=retry_after)

    def request(self, url: str, *, hosts: frozenset[str], accept: str = "application/json") -> Any:
        """GET ``url`` with retries. Returns the host ``HttpResponse``."""
        target = validate_url(url, hosts)
        headers = {"User-Agent": self.user_agent, "Accept": accept}
        attempts = self.max_retries + 1
        for attempt in range(attempts):
            response = None
            try:
                with self._limiter.slot():
                    response = self._http.request("GET", target, headers=headers, timeout=self.timeout)
            except HttpError as exc:
                reason = getattr(exc, "reason", "failed")
                if reason == "refused":
                    raise EdgarError(
                        f"The host network policy refused the SEC request: {exc}",
                        reason="refused",
                    ) from exc
                if attempt >= attempts - 1:
                    raise EdgarError(
                        f"Could not reach SEC EDGAR ({target}): {exc}", reason="network"
                    ) from exc
                self._sleep(self._backoff(attempt))
                continue
            status = int(getattr(response, "status", 0) or 0)
            if 200 <= status < 300:
                return response
            body_text = str(getattr(response, "text", "") or "")
            detail = " ".join(body_text.split())[:200]
            retry_after = parse_retry_after_seconds(getattr(response, "headers", None))
            if status in RETRY_STATUSES:
                if attempt >= attempts - 1:
                    raise self._http_error(status, target, detail, retry_after)
                self._sleep(retry_after if retry_after is not None else self._backoff(attempt))
                continue
            if status == 404:
                raise EdgarNotFound(f"SEC EDGAR has no record at {target} (HTTP 404).")
            if 300 <= status < 400:
                raise EdgarError(
                    f"SEC EDGAR answered with a redirect (HTTP {status}) for {target}; "
                    "redirects are not followed.",
                    reason="http_error",
                )
            raise self._http_error(status, target, detail, retry_after)
        raise EdgarError(f"SEC EDGAR request failed for {target}.", reason="network")

    def get_json(self, url: str, *, kind: str, key: str, hosts: frozenset[str] = API_HOSTS) -> Any:
        ttl = self.ttl_seconds(kind)
        cached = self._cache_read(kind, key, ttl)
        if cached is not None:
            return cached
        response = self.request(url, hosts=hosts, accept="application/json")
        try:
            value = json.loads(response.text)
        except ValueError as exc:
            raise EdgarError(
                f"SEC EDGAR returned a non-JSON response for {url} (the endpoint may be "
                "temporarily unavailable).",
                reason="bad_response",
            ) from exc
        self._cache_write(kind, key, value)
        return value

    def get_document(self, url: str) -> dict[str, Any]:
        """Fetch a document and return ``{"text", "content_type", "url"}`` (cached 1 h)."""
        target = validate_url(url, DOCUMENT_HOSTS)
        ttl = self.ttl_seconds("documents")
        cached = self._cache_read("documents", target, ttl)
        if isinstance(cached, dict) and "text" in cached:
            return cached
        response = self.request(
            target, hosts=DOCUMENT_HOSTS,
            accept="text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        )
        content_type = _header(getattr(response, "headers", None), "content-type") or ""
        raw = response.text
        looks_markup = raw.lstrip()[:1] == "<"
        if "html" in content_type.lower() or "xml" in content_type.lower() or looks_markup:
            text = html_to_text(raw)
        else:
            text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
        value = {"url": target, "content_type": content_type, "text": text}
        self._cache_write("documents", target, value)
        return value

    def get_raw_document(self, url: str) -> str:
        """Fetch a raw XML/HTML body as text, cached under the documents TTL."""
        target = validate_url(url, DOCUMENT_HOSTS)
        ttl = self.ttl_seconds("documents")
        cached = self._cache_read("documents_raw", target, ttl)
        if isinstance(cached, dict) and isinstance(cached.get("text"), str):
            return cached["text"]
        response = self.request(
            target, hosts=DOCUMENT_HOSTS,
            accept="application/xml,text/xml,text/html;q=0.9,*/*;q=0.8",
        )
        text = response.text
        self._cache_write("documents_raw", target, {"text": text})
        return text

    # -- ticker → CIK ----------------------------------------------------------

    def ticker_index(self) -> dict[str, Any]:
        if self._ticker_cache is not None:
            return self._ticker_cache
        data = self.get_json(
            TICKERS_URL, kind="tickers", key="company_tickers", hosts=WWW_HOSTS
        )
        entries: list[dict[str, Any]] = []
        if isinstance(data, dict):
            values = data.values()
        elif isinstance(data, list):
            values = data
        else:
            values = []
        for item in values:
            if not isinstance(item, dict):
                continue
            ticker = str(item.get("ticker") or "").strip().upper()
            title = str(item.get("title") or "").strip()
            try:
                cik = int(item.get("cik_str"))
            except (TypeError, ValueError):
                continue
            if not ticker or cik <= 0:
                continue
            entries.append({"ticker": ticker, "cik": cik, "title": title})
        by_ticker: dict[str, dict[str, Any]] = {}
        for entry in entries:
            by_ticker.setdefault(entry["ticker"], entry)
            normalized = entry["ticker"].replace(".", "-")
            if normalized != entry["ticker"]:
                by_ticker.setdefault(normalized, entry)
        self._ticker_cache = {"entries": entries, "by_ticker": by_ticker}
        return self._ticker_cache

    def resolve_cik(self, value: str) -> int:
        """Resolve a ticker, CIK ("0000320193", "CIK320193") or company name to a numeric CIK."""
        text = str(value or "").strip()
        if not text:
            raise EdgarInputError("Give a ticker symbol, a CIK, or a company name.")
        numeric = re.fullmatch(r"(?:CIK)?\s*(\d{1,10})", text, re.IGNORECASE)
        if numeric:
            cik = int(numeric.group(1))
            if cik <= 0:
                raise EdgarInputError(f"CIK {text!r} is not a valid SEC CIK.")
            return cik
        index = self.ticker_index()
        ticker = text.upper()
        entry = index["by_ticker"].get(ticker) or index["by_ticker"].get(ticker.replace(".", "-"))
        if entry is not None:
            return int(entry["cik"])
        # Company-name resolution: exact title, then token-prefix, then substring. Ticker rows
        # sharing one CIK (BRK-A / BRK-B) are one company, not an ambiguity.
        lowered = text.lower()
        query_tokens = [t for t in re.split(r"[^a-z0-9]+", lowered) if t]
        ranked: dict[int, tuple[int, dict[str, Any]]] = {}
        for candidate in index["entries"]:
            title = candidate["title"].lower()
            if not title:
                continue
            tokens = [t for t in re.split(r"[^a-z0-9]+", title) if t]
            if title == lowered:
                rank = 0
            elif query_tokens and all(any(token.startswith(q) for token in tokens) for q in query_tokens):
                rank = 1
            elif lowered in title:
                rank = 2
            else:
                continue
            cik = candidate["cik"]
            previous = ranked.get(cik)
            if previous is None or rank < previous[0]:
                ranked[cik] = (rank, candidate)
            elif rank == previous[0] and candidate["ticker"] == ticker:
                ranked[cik] = (rank, candidate)
        if ranked:
            best_rank = min(rank for rank, _ in ranked.values())
            matches = [(cik, entry) for cik, (rank, entry) in ranked.items() if rank == best_rank]
            if len(matches) == 1:
                return matches[0][0]
            shown = ", ".join(
                f"{entry['ticker']} ({entry['title']})" for _, entry in matches[:6]
            )
            raise EdgarInputError(
                f"Company name {value!r} matches more than one SEC registrant: {shown}. "
                "Use a ticker symbol or CIK."
            )
        raise EdgarNotFound(
            f"No SEC-registered company matched {value!r}. Use a ticker symbol (for example "
            "AAPL), a 10-digit CIK, or more of the company name."
        )

    # -- SEC record endpoints --------------------------------------------------

    def submissions(self, cik: int) -> dict[str, Any]:
        padded = f"{cik:010d}"
        return self.get_json(
            SUBMISSIONS_URL.format(cik=padded),
            kind="submissions",
            key=f"CIK{padded}",
            hosts=DATA_HOSTS,
        )

    def companyfacts(self, cik: int) -> dict[str, Any]:
        padded = f"{cik:010d}"
        return self.get_json(
            COMPANYFACTS_URL.format(cik=padded),
            kind="companyfacts",
            key=f"CIK{padded}",
            hosts=DATA_HOSTS,
        )

    def concept(self, cik: int, taxonomy: str, tag: str) -> dict[str, Any]:
        padded = f"{cik:010d}"
        url = COMPANYCONCEPT_URL.format(cik=padded, taxonomy=taxonomy, tag=tag)
        return self.get_json(
            url, kind="concept", key=f"CIK{padded}/{taxonomy}/{tag}", hosts=DATA_HOSTS
        )

    def search_json(self, params: dict[str, Any]) -> dict[str, Any]:
        from urllib.parse import urlencode

        query = urlencode({k: v for k, v in params.items() if v is not None and v != ""})
        url = f"{EFTS_SEARCH_URL}?{query}"
        return self.get_json(url, kind="search", key=url, hosts=SEARCH_HOSTS)


__all__ = [
    "DEFAULT_USER_AGENT",
    "ENV_USER_AGENT",
    "EdgarClient",
    "EdgarError",
    "EdgarHTTPError",
    "EdgarInputError",
    "EdgarNotFound",
    "RateLimiter",
    "archives_url",
    "html_to_text",
    "limiter_for",
    "parse_retry_after_seconds",
    "resolve_user_agent",
    "validate_url",
]
