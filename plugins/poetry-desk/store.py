"""PoetryDB poetry discovery for the poetry-desk plugin.

PoetryDB (https://poetrydb.org) is a keyless public JSON API over a curated
corpus of mostly public-domain, English-language classic poetry.

Endpoints used (all HTTPS GET):

* ``/author`` -> ``{"authors": [...]}``
* ``/author,poemcount/<author>;<limit>/title,author,lines,linecount`` -> poems
* ``/title,poemcount/<title>;<limit>/title,author,lines,linecount`` -> poems
* ``/lines,poemcount/<word>:word;<limit>/title,author,lines,linecount`` -> poems
* ``/author,title,poemcount/<author>;<title>;<limit>/title,author,lines,linecount``
* ``/random/<count>`` -> list of poems

Live probes on 2027-01-02 confirmed the shapes used here:

* ``/author`` returned 129 authors in ``{"authors": [...]}``.
* Full poem objects carry ``{title, author, lines, linecount}``; ``linecount``
  is sometimes a JSON string (e.g. ``"14"``) and is normalized to int here.
* A missing match answers HTTP 200 with ``{"status": "404", "reason": "Not found"}``.
* Plain ``/lines/<term>`` substring queries answered HTTP 503 for the probes
  ``moon`` and ``starting``, while ``/lines/<term>:word`` answered 200; text
  search therefore uses PoetryDB's whole-word ``:word`` mode and accepts a
  single word only.
* ``/random/1``, ``/random/10`` and ``/random/20`` answered 200; ``/random/50``
  answered 503; this plugin caps count at 10.

Production transport is stdlib ``urllib`` only: HTTPS, per-request timeout, a
descriptive User-Agent and a response size cap. Tests inject a
``fetcher(url, headers)`` returning decoded JSON or monkeypatch
``urllib.request.urlopen`` so no test touches the network.

Licence: poem texts are public domain; the curated PoetryDB edition and
database are CC BY 4.0 (https://poetrydb.org). Attribution: "Poetry data from
PoetryDB (https://poetrydb.org), licensed under CC BY 4.0."
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Poetry Desk/0.1 (contact@example.invalid)"

BASE_URL = "https://poetrydb.org"
DOCS_URL = "https://poetrydb.org/index.html"
REFERENCE_URL = "https://github.com/thundercomb/poetrydb/blob/main/README.md"

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_QUERY_CHARS = 200

SEARCH_DEFAULT_LIMIT = 20
SEARCH_MAX_LIMIT = 50
AUTHORS_DEFAULT_LIMIT = 200
AUTHORS_MAX_LIMIT = 200
RANDOM_MIN_COUNT = 1
RANDOM_MAX_COUNT = 10

OUTPUT_FIELDS = "title,author,lines,linecount"
ATTRIBUTION = (
    "Poetry data from PoetryDB (https://poetrydb.org), licensed under CC BY 4.0."
)
LICENSE = (
    "PoetryDB data is CC BY 4.0 "
    "(https://github.com/thundercomb/poetrydb/blob/main/DATA_LICENSE.md); "
    "poem texts are public domain (Project Gutenberg and similar archives)."
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 20,
    "default_search_limit": SEARCH_DEFAULT_LIMIT,
}

Fetcher = Callable[[str, dict[str, str]], Any]


class PoetryError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if not number.is_integer():
        return None
    return int(number)


def normalize_poem(raw: Any) -> dict[str, Any]:
    """Normalize one PoetryDB poem to {title, author, lines[], linecount}."""
    if not isinstance(raw, dict):
        raise PoetryError(
            "Unexpected poem shape from PoetryDB (expected an object).",
            reason="bad_upstream_response",
        )
    title = _clean(raw.get("title")) or ""
    author = _clean(raw.get("author")) or ""
    raw_lines = raw.get("lines")
    lines = (
        ["" if item is None else str(item) for item in raw_lines]
        if isinstance(raw_lines, list)
        else []
    )
    linecount = _int_or_none(raw.get("linecount"))
    if linecount is None:
        # PoetryDB excludes empty lines (stanza breaks) from linecount.
        linecount = sum(1 for line in lines if line.strip())
    return {
        "title": title,
        "author": author,
        "lines": lines,
        "linecount": linecount,
    }


def _payload_error(data: Any) -> PoetryError | None:
    """Translate PoetryDB's HTTP-200 error envelope into a PoetryError."""
    if not isinstance(data, dict):
        return None
    status = data.get("status")
    if status is None and "error" not in data:
        return None
    code = "" if status is None else str(status).strip()
    detail = _clean(data.get("reason")) or "Upstream error"
    if code == "404":
        return PoetryError(f"PoetryDB: {detail}.", reason="not_found")
    if code in ("400", "405"):
        return PoetryError(
            f"PoetryDB rejected the query: {detail}.", reason="unsupported_query"
        )
    return PoetryError(
        f"PoetryDB error ({code or 'error'}): {detail}.", reason="upstream_error"
    )


class PoetryStore:
    """Keyless PoetryDB client with injectable transport."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _int_or_none(self._settings.get(key))
        if raw is None:
            return default
        return max(low, min(high, raw))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 20, 5, 120))

    def _default_search_limit(self) -> int:
        return self._int_setting(
            "default_search_limit", SEARCH_DEFAULT_LIMIT, 1, SEARCH_MAX_LIMIT
        )

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except PoetryError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise PoetryError(
                    f"{source}: request failed ({type(exc).__name__}).",
                    reason="network_error",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise PoetryError(
                        f"{source}: response too large (over {MAX_BODY_BYTES} bytes).",
                        reason="response_too_large",
                    )
                return self._decode(body)
        except PoetryError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            if code == 404:
                raise PoetryError(
                    f"{source}: HTTP 404 (not found).", reason="not_found"
                ) from exc
            if code == 429:
                raise PoetryError(
                    f"{source}: HTTP 429 (rate limited by PoetryDB).",
                    reason="rate_limited",
                ) from exc
            if code >= 500:
                raise PoetryError(
                    f"{source}: PoetryDB is unavailable (HTTP {code}).",
                    reason="upstream_unavailable",
                ) from exc
            raise PoetryError(f"{source}: HTTP {code}.", reason="http_error") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise PoetryError(
                f"{source}: network error ({type(exc).__name__}).",
                reason="network_error",
            ) from exc

    @staticmethod
    def _decode(body: bytes) -> Any:
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise PoetryError(
                "PoetryDB returned a response that was not valid JSON.",
                reason="bad_upstream_response",
            ) from exc

    # -- validation helpers ---------------------------------------------------

    @staticmethod
    def _query_arg(label: str, value: Any) -> str | None:
        if value is None:
            return None
        text = _clean(value)
        if text is None:
            return None
        if len(text) > MAX_QUERY_CHARS:
            raise PoetryError(
                f"{label} is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_argument",
            )
        return text

    @staticmethod
    def _resolve_limit(
        value: Any, *, default: int, low: int, high: int, label: str
    ) -> int:
        if value is None:
            return default
        number = _int_or_none(value)
        if number is None:
            raise PoetryError(
                f"{label} must be an integer between {low} and {high}.",
                reason="invalid_limit",
            )
        if not low <= number <= high:
            raise PoetryError(
                f"{label} must be between {low} and {high} (got {number}).",
                reason="invalid_limit",
            )
        return number

    @staticmethod
    def _build_search_url(
        author: str | None, title: str | None, text: str | None, limit: int
    ) -> str:
        fields: list[str] = []
        terms: list[str] = []
        if author is not None:
            fields.append("author")
            terms.append(urllib.parse.quote(author, safe=""))
        if title is not None:
            fields.append("title")
            terms.append(urllib.parse.quote(title, safe=""))
        if text is not None:
            fields.append("lines")
            # ":word" is PoetryDB query syntax appended to the encoded term.
            terms.append(urllib.parse.quote(text, safe="") + ":word")
        fields.append("poemcount")
        terms.append(str(limit))
        return (
            f"{BASE_URL}/{','.join(fields)}/{';'.join(terms)}/{OUTPUT_FIELDS}"
        )

    # -- public operations ----------------------------------------------------

    def status(self) -> dict[str, Any]:
        timeout = self._timeout()
        default_limit = self._default_search_limit()
        return {
            "ok": True,
            "plugin": "poetry-desk",
            "version": VERSION,
            "keyless": True,
            "provider": "PoetryDB",
            "source": BASE_URL,
            "docs": DOCS_URL,
            "reference": REFERENCE_URL,
            "endpoints": {
                "authors": f"{BASE_URL}/author",
                "author_poems": f"{BASE_URL}/author/{{author}}",
                "title_poems": f"{BASE_URL}/title/{{title}}",
                "line_search": f"{BASE_URL}/lines/{{word}}:word",
                "random": f"{BASE_URL}/random/{{count}}",
                "search": (
                    f"{BASE_URL}/author,title,lines,poemcount/"
                    "{author};{title};{word}:word;{limit}/"
                    "title,author,lines,linecount"
                ),
            },
            "limits": {
                "authors_default_limit": AUTHORS_DEFAULT_LIMIT,
                "authors_max_limit": AUTHORS_MAX_LIMIT,
                "search_default_limit": default_limit,
                "search_max_limit": SEARCH_MAX_LIMIT,
                "random_min_count": RANDOM_MIN_COUNT,
                "random_max_count": RANDOM_MAX_COUNT,
                "query_max_chars": MAX_QUERY_CHARS,
                "authors_snapshot": {
                    "count": 129,
                    "verified": "2027-01-02",
                    "note": (
                        "Snapshot of GET /author on 2027-01-02; call "
                        "poetry_authors for the live list."
                    ),
                },
                "random_api_probe": (
                    "/random/20 answered HTTP 200 and /random/50 answered HTTP 503 "
                    "on 2027-01-02; poetry-desk caps count at 10."
                ),
            },
            "settings": {
                "request_timeout_seconds": timeout,
                "default_search_limit": default_limit,
            },
            "timeout_seconds": timeout,
            "response_bytes_max": MAX_BODY_BYTES,
            "license": LICENSE,
            "attribution": ATTRIBUTION,
            "corpus": {
                "scope": (
                    "Public-domain / classic mostly English-language poetry "
                    "(Project Gutenberg and similar archives) curated by PoetryDB; "
                    "coverage is uneven and far from a complete anthology."
                ),
                "lines": (
                    "lines[] is plain text; empty strings mark stanza/section "
                    "breaks. linecount excludes empty lines and may arrive as a "
                    "JSON string or int (normalized to int)."
                ),
                "matching": (
                    "author and title filters are case-insensitive substring "
                    "matches; text search is a single-word whole-word match "
                    "(PoetryDB :word mode)."
                ),
            },
            "caveats": [
                "PoetryDB is a small curated corpus (129 authors on 2027-01-02); many poets and poems are absent and editions/titles are standardized by PoetryDB.",
                "Texts are plain text without scholarly apparatus, punctuation guarantees or line-break fidelity for every edition; verify quotations against a print or scholarly source.",
                "Plain /lines/<term> substring search answered HTTP 503 in live probes on 2027-01-02, so poetry_search text uses :word single-word matching and rejects multi-word text.",
                "PoetryDB answers missing matches with HTTP 200 and a {status: 404} envelope; poetry-desk treats that as an empty search result (or a not_found error for random).",
                "The plugin is read-only: one HTTPS GET to poetrydb.org per call, no API key, no telemetry, no subprocesses, nothing written to disk.",
            ],
            "live_verified": "2027-01-02",
            "notes": [
                "Call poetry_authors for the live author list; call poetry_search with a single word in text for line search.",
                "Attribution is required when sharing PoetryDB data: Poetry data from PoetryDB (https://poetrydb.org), licensed under CC BY 4.0.",
            ],
        }

    def authors(self, query: Any = None, limit: Any = None) -> dict[str, Any]:
        needle = self._query_arg("query", query)
        resolved = self._resolve_limit(
            limit,
            default=AUTHORS_DEFAULT_LIMIT,
            low=1,
            high=AUTHORS_MAX_LIMIT,
            label="limit",
        )
        data = self._fetch_json("authors", f"{BASE_URL}/author")
        error = _payload_error(data)
        if error is not None:
            raise error
        if not isinstance(data, dict) or not isinstance(data.get("authors"), list):
            raise PoetryError(
                "Unexpected author list shape from PoetryDB.",
                reason="bad_upstream_response",
            )
        names: list[str] = []
        for item in data["authors"]:
            name = _clean(item)
            if name is not None:
                names.append(name)
        names.sort(key=str.casefold)
        if needle is not None:
            folded = needle.casefold()
            names = [name for name in names if folded in name.casefold()]
        total = len(names)
        selected = names[:resolved]
        return {
            "ok": True,
            "provider": "PoetryDB",
            "query": needle,
            "limit": resolved,
            "count": len(selected),
            "total": total,
            "authors": selected,
            "attribution": ATTRIBUTION,
        }

    def search(
        self,
        author: Any = None,
        title: Any = None,
        text: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        author_value = self._query_arg("author", author)
        title_value = self._query_arg("title", title)
        text_value = self._query_arg("text", text)
        if author_value is None and title_value is None and text_value is None:
            raise PoetryError(
                "Provide at least one of author, title or text.",
                reason="invalid_query",
            )
        if text_value is not None and any(ch.isspace() for ch in text_value):
            raise PoetryError(
                "text must be a single word: PoetryDB's :word line search does not "
                "match multi-word phrases (plain /lines substring search returned "
                "HTTP 503 on 2027-01-02).",
                reason="unsupported_text_query",
            )
        resolved = self._resolve_limit(
            limit,
            default=self._default_search_limit(),
            low=1,
            high=SEARCH_MAX_LIMIT,
            label="limit",
        )
        url = self._build_search_url(author_value, title_value, text_value, resolved)
        data = self._fetch_json("search", url)
        error = _payload_error(data)
        if error is not None:
            if error.reason == "not_found":
                poems: list[dict[str, Any]] = []
            else:
                raise error
        elif isinstance(data, list):
            poems = [normalize_poem(item) for item in data[:resolved]]
        else:
            raise PoetryError(
                "Unexpected search response shape from PoetryDB.",
                reason="bad_upstream_response",
            )
        return {
            "ok": True,
            "provider": "PoetryDB",
            "query": {
                "author": author_value,
                "title": title_value,
                "text": text_value,
            },
            "text_mode": "word" if text_value is not None else None,
            "limit": resolved,
            "count": len(poems),
            "limit_reached": len(poems) >= resolved,
            "poems": poems,
            "source_url": url,
            "attribution": ATTRIBUTION,
        }

    def random_poems(self, count: Any = None) -> dict[str, Any]:
        resolved = self._resolve_limit(
            count,
            default=1,
            low=RANDOM_MIN_COUNT,
            high=RANDOM_MAX_COUNT,
            label="count",
        )
        url = f"{BASE_URL}/random/{resolved}"
        data = self._fetch_json("random", url)
        error = _payload_error(data)
        if error is not None:
            raise error
        if not isinstance(data, list):
            raise PoetryError(
                "Unexpected random response shape from PoetryDB.",
                reason="bad_upstream_response",
            )
        poems = [normalize_poem(item) for item in data[:resolved]]
        return {
            "ok": True,
            "provider": "PoetryDB",
            "requested": resolved,
            "count": len(poems),
            "poems": poems,
            "source_url": url,
            "attribution": ATTRIBUTION,
        }
