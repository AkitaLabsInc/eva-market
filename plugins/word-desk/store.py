"""Core service for the word-desk plugin.

Keyless dictionary, thesaurus, rhymes and autocomplete from two free public
APIs using only the Python standard library (urllib):

- Free Dictionary API (https://api.dictionaryapi.dev/api/v2/entries/en/{word})
  for definitions, phonetics, examples and entry source URLs.
- Datamuse (https://api.datamuse.com/words and /sug) for synonyms, antonyms,
  rhymes, "means like" and prefix suggestions.

Both sources are free community/public services and are not authoritative.
Datamuse's API page says an API key will be required for all requests starting
2027-02-01; this plugin does not send a Datamuse key because the key mechanism
has not been published. No offensive-content filtering is performed or claimed.
Read-only HTTPS GETs with a descriptive User-Agent, per-request timeout and
response size cap; no telemetry, subprocesses or disk writes.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

from hermes_sdk import Services

PLUGIN = "word-desk"
USER_AGENT = "EvaWordDesk/0.1 (contact@example.invalid)"
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 2 * 1024 * 1024
VERIFIED_ON = "2027-01-02"

DICTIONARY_API_ROOT = "https://api.dictionaryapi.dev"
DICTIONARY_ENTRIES_BASE = f"{DICTIONARY_API_ROOT}/api/v2/entries/en"
DICTIONARY_DOCS_URL = "https://dictionaryapi.dev/"
DATAMUSE_BASE = "https://api.datamuse.com"
DATAMUSE_DOCS_URL = "https://www.datamuse.com/api/"

DEFAULT_DEFINE_LIMIT = 3
MAX_DEFINE_LIMIT = 10
DEFAULT_RELATED_LIMIT = 10
MAX_RELATED_LIMIT = 20
DEFAULT_SUGGEST_LIMIT = 5
MAX_SUGGEST_LIMIT = 10
MAX_WORD_CHARS = 64
DATAMUSE_KEY_REQUIRED_FROM = "2027-02-01"

RELATIONS = {
    "synonyms": "rel_syn",
    "antonyms": "rel_ant",
    "rhymes": "rel_rhy",
    "means_like": "ml",
}

ATTRIBUTION = (
    "Definitions via Free Dictionary API (https://dictionaryapi.dev/); related words and "
    "suggestions via Datamuse (https://www.datamuse.com/api/)."
)
DISCLAIMER = (
    "Not authoritative: word reference from free community/public sources; verify important "
    "definitions, usage or rhymes with a recognised dictionary."
)

_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z'\-]{0,63}$")

CAVEATS = [
    "Not authoritative: definitions, synonyms, antonyms, rhymes and suggestions come from "
    "free community/public sources and can be incomplete, dated, regional or wrong. Use a "
    "recognised dictionary and style guide for legal, medical, technical, academic or "
    "publishing decisions.",
    "Free Dictionary API is a free community/open-source service (https://dictionaryapi.dev/) "
    "whose entries are largely drawn from Wiktionary. Each response carries license and "
    "sourceUrls fields (often CC BY-SA 4.0); the plugin returns source_urls but does not "
    "verify or enforce licence terms — check attribution and share-alike obligations before "
    "republishing content.",
    "Datamuse keyless access ends 2027-02-01: Datamuse's API page (checked 2027-01-02) says "
    "that from 2027-02-01 an API key is required in all requests, limited to 100,000 "
    "requests/day per key; until then keyless use is allowed up to 100,000 requests/day and "
    "may be throttled beyond that. Datamuse has not published how clients should send a key "
    "and this plugin sends none, so word_related and word_suggest will likely stop working "
    "after that date until the plugin and configuration are updated.",
    "No offensive-content filtering: definitions, examples, synonyms and suggestions are "
    "returned verbatim from upstream and may include offensive, vulgar, slang or sensitive "
    "language. The plugin does not filter, rate or censor results and makes no filtering "
    "claim; callers are responsible for their own display handling.",
    "Datamuse scores only rank results (Datamuse's docs say score has no interpretable "
    "meaning beyond ordering). Some items, such as some rhymes, omit score; the plugin treats "
    "score as optional. Rhymes and means_like can return multi-word phrases, and WordNet-based "
    "synonyms/antonyms may not fit every register or dialect.",
    "No SLA: both upstreams are free third-party services; HTTP 429/5xx, latency and coverage "
    "vary. Audio URLs point to dictionaryapi.dev and source URLs to external sites; they are "
    "returned as-is without verification or download.",
    "Input is ASCII English-oriented: words and prefixes must be 1-64 characters of letters, "
    "hyphens or apostrophes starting with a letter; multi-word phrases are rejected.",
]

VERIFIED_NOTES = [
    "2027-01-02: GET https://api.dictionaryapi.dev/api/v2/entries/en/serendipity returned "
    "HTTP 200 with a JSON array of one entry carrying word, phonetic, phonetics[] "
    "(text/audio/tags), meanings[{partOfSpeech, definitions[{definition, synonyms[], "
    "antonyms[]}], synonyms[], antonyms[]}], license and sourceUrls.",
    "2027-01-02: GET https://api.dictionaryapi.dev/api/v2/entries/en/happy returned HTTP 200 "
    "with one entry (phonetic '/ˈhæpi/') and 3 meanings (adjective with 8 definitions, noun 1, "
    "verb 2); license {name: 'CC BY-SA 4.0', url: ...}, sourceUrls "
    "['https://en.wiktionary.org/wiki/happy#English'].",
    "2027-01-02: GET https://api.dictionaryapi.dev/api/v2/entries/en/zzzznotawordxyz returned "
    "HTTP 404 {\"title\":\"No Definitions Found\",\"message\":\"Sorry pal, we couldn't find "
    "definitions for the word you were looking for.\",\"resolution\":\"...\"}.",
    "2027-01-02: GET https://api.datamuse.com/words?rel_syn=happy&max=5 returned HTTP 200 "
    "[{word:'blessed',score:1001}, ...] (5 rows); rel_ant=happy&max=3 returned [{word:'sad',"
    "score:32055}, ...]; rel_rhy=orange&max=3 returned [{word:'door hinge',score:6,"
    "numSyllables:2}] (multi-word result); ml=serendipity&max=3 returned luck/godsend/"
    "trouvaille with score and tags; sp=seren*&max=3 returned serenity/serene/serendipity.",
    "2027-01-02: GET https://api.datamuse.com/words?rel_syn=zzzznotawordxyz&max=3 returned "
    "HTTP 200 []; GET /words?max=3 (no relation parameter) returned HTTP 200 []. GET "
    "https://api.datamuse.com/sug?s=seren&max=5 returned HTTP 200 [{word:'serenity',"
    "score:224065}, ...].",
    "2027-01-02: https://www.datamuse.com/api/ states the API is free and keyless for up to "
    "100,000 requests/day until 2027-02-01, and that starting February 1, 2027 an API key "
    "will be required in all requests with access limited to 100,000 requests/day per API "
    "key. The same page says score has no interpretable meaning other than as a way to rank "
    "results, /words max cannot exceed 1000 (default 100), /sug max cannot exceed 1000 "
    "(default 10), missing matches return [], and results may include multiword expressions.",
    "2027-01-02: dictionaryapi.dev answered without any auth header; https://dictionaryapi.dev/ "
    "describes a free Dictionary API and publishes no numeric rate limit.",
]

class WordError(RuntimeError):
    """One dictionary/Datamuse request or input that could not be answered."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.retry_after = retry_after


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


# ── helpers ───────────────────────────────────────────────────────────────────


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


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


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


# ── validation ────────────────────────────────────────────────────────────────


def _validate_word(raw: Any, *, field: str = "word", reason: str = "invalid_word") -> str:
    if not isinstance(raw, str):
        raise WordError(
            f"{field} must be a string of letters, hyphens or apostrophes.", reason=reason
        )
    text = raw.strip()
    if not text:
        raise WordError(f"{field} must not be empty.", reason=reason)
    if len(text) > MAX_WORD_CHARS or not _WORD_RE.fullmatch(text):
        raise WordError(
            f"Invalid {field} {raw!r}; use 1-{MAX_WORD_CHARS} ASCII letters, hyphens or "
            "apostrophes starting with a letter (e.g. serendipity, well-known, can't). "
            "Multi-word phrases are not accepted.",
            reason=reason,
        )
    return text.lower()


def _validate_limit(raw: Any, default: int, low: int, high: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise WordError(f"limit must be an integer between {low} and {high}.", reason="invalid_limit")
    if raw < low or raw > high:
        raise WordError(f"limit must be between {low} and {high} (got {raw}).", reason="invalid_limit")
    return raw


def _validate_kind(raw: Any) -> str:
    if raw is None:
        return "synonyms"
    if not isinstance(raw, str):
        raise WordError(
            f"kind must be one of: {', '.join(RELATIONS)}.", reason="invalid_kind"
        )
    text = raw.strip().lower()
    if text not in RELATIONS:
        raise WordError(
            f"Invalid kind {raw!r}; choose one of: {', '.join(RELATIONS)}.",
            reason="invalid_kind",
        )
    return text


# ── HTTP ──────────────────────────────────────────────────────────────────────


def _allowed_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or parsed.fragment
    ):
        return False
    host = (parsed.hostname or "").lower()
    if host == "api.dictionaryapi.dev":
        prefix = "/api/v2/entries/en/"
        return parsed.path.startswith(prefix) and bool(parsed.path[len(prefix):])
    if host == "api.datamuse.com":
        return parsed.path in ("/words", "/sug")
    return False


def _service_for_url(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host == "api.dictionaryapi.dev":
        return "Free Dictionary API"
    if host == "api.datamuse.com":
        return "Datamuse"
    return "Upstream"


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return text[:299].rstrip() + "…" if len(text) > 300 else text
    if isinstance(data, Mapping):
        title = _clean(data.get("title"))
        message = _clean(data.get("message"))
        if title and message and title.lower() not in message.lower():
            combined = f"{title}: {message}"
            return combined[:299].rstrip() + "…" if len(combined) > 300 else combined
        for key in ("message", "title", "error", "detail"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                clipped = _clean(value)
                return clipped[:299].rstrip() + "…" if len(clipped) > 300 else clipped
    clipped = " ".join(text.split())
    return clipped[:299].rstrip() + "…" if len(clipped) > 300 else clipped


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


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to the Free Dictionary API or Datamuse and parse JSON."""
    if not _allowed_url(url):
        raise WordError(
            "Refusing a request that is not an allowed HTTPS Free Dictionary API or Datamuse URL.",
            reason="invalid_url",
        )
    service = _service_for_url(url)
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
        retry_after = _retry_after(exc.headers.get("Retry-After") if exc.headers else None)
        detail = _error_message(error_raw) or str(getattr(exc, "reason", "") or "request failed")
        suffix = f"; retry after {retry_after}s" if retry_after is not None else ""
        if status == 404:
            reason = "not_found"
        elif status == 429:
            reason = "rate_limited"
        elif status in (400, 422):
            reason = "invalid_request"
        else:
            reason = "http_error"
        if status == 429:
            message = (
                f"{service} rate limit reached (HTTP 429{suffix}): {detail}. Wait and retry; "
                "this is a free public service with no SLA."
            )
        else:
            message = f"{service} request failed (HTTP {status}): {detail}"
        raise WordError(message, reason=reason, status=status, retry_after=retry_after) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise WordError(
            f"{service} request failed (network error): {detail}", reason="network_error"
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise WordError(
            f"{service} response exceeded the size cap.", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WordError(f"{service} returned invalid JSON.", reason="invalid_response") from exc


# ── define ────────────────────────────────────────────────────────────────────


def define(services: Services, word: Any, limit: Any = DEFAULT_DEFINE_LIMIT) -> dict[str, Any]:
    """Fetch definitions for one word and normalize them by part of speech."""
    term = _validate_word(word)
    per_pos = _validate_limit(limit, DEFAULT_DEFINE_LIMIT, 1, MAX_DEFINE_LIMIT)
    timeout = _timeout(services)
    url = f"{DICTIONARY_ENTRIES_BASE}/{urllib.parse.quote(term, safe='')}"
    try:
        data = fetch_json(url, timeout)
    except WordError as exc:
        if exc.reason == "not_found":
            raise WordError(
                f"No definitions found for {term!r} in the Free Dictionary API (HTTP 404). "
                "Check the spelling or try the base form of the word.",
                reason="not_found",
                status=404,
            ) from exc
        raise
    if isinstance(data, list) and not data:
        raise WordError(
            f"No definitions found for {term!r} in the Free Dictionary API (empty result). "
            "Check the spelling or try the base form of the word.",
            reason="not_found",
        )
    if not isinstance(data, list):
        raise WordError(
            "Free Dictionary API returned an unexpected definitions payload.",
            reason="invalid_response",
        )

    word_out = term
    word_set = False
    phonetic: str | None = None
    audio: str | None = None
    meanings: list[dict[str, Any]] = []
    by_pos: dict[str, dict[str, Any]] = {}
    source_urls: list[str] = []

    for entry in data:
        if not isinstance(entry, Mapping):
            raise WordError(
                "Free Dictionary API returned an unexpected definitions payload.",
                reason="invalid_response",
            )
        entry_word = _clean(entry.get("word"))
        if entry_word and not word_set:
            word_out = entry_word
            word_set = True
        if phonetic is None:
            candidate = _clean(entry.get("phonetic"))
            if candidate:
                phonetic = candidate
        phonetics = entry.get("phonetics")
        if isinstance(phonetics, list):
            for item in phonetics:
                if not isinstance(item, Mapping):
                    continue
                if phonetic is None:
                    candidate = _clean(item.get("text"))
                    if candidate:
                        phonetic = candidate
                if audio is None:
                    candidate = _clean(item.get("audio"))
                    if candidate:
                        audio = candidate
        for source in _str_list(entry.get("sourceUrls")):
            if source not in source_urls:
                source_urls.append(source)
        raw_meanings = entry.get("meanings")
        if not isinstance(raw_meanings, list):
            continue
        for meaning in raw_meanings:
            if not isinstance(meaning, Mapping):
                continue
            pos = _clean(meaning.get("partOfSpeech")) or "unknown"
            definitions = meaning.get("definitions")
            if not isinstance(definitions, list):
                continue
            group = by_pos.get(pos)
            if group is None:
                group = {"part_of_speech": pos, "definitions": []}
                by_pos[pos] = group
                meanings.append(group)
            for item in definitions:
                if len(group["definitions"]) >= per_pos:
                    break
                if not isinstance(item, Mapping):
                    continue
                definition = _clean(item.get("definition"))
                if not definition:
                    continue
                row: dict[str, Any] = {"definition": definition}
                example = _clean(item.get("example"))
                if example:
                    row["example"] = example
                synonyms = _str_list(item.get("synonyms"))
                if synonyms:
                    row["synonyms"] = synonyms
                group["definitions"].append(row)

    meanings = [group for group in meanings if group["definitions"]]
    if not meanings:
        raise WordError(
            "Free Dictionary API returned no usable definitions.", reason="invalid_response"
        )

    result: dict[str, Any] = {"ok": True, "service": "define", "word": word_out}
    if phonetic:
        result["phonetic"] = phonetic
    if audio:
        result["audio"] = audio
    result["meanings"] = meanings
    if source_urls:
        result["source_urls"] = source_urls
    result.update(
        {
            "source": "Free Dictionary API",
            "attribution": ATTRIBUTION,
            "disclaimer": DISCLAIMER,
            "request_url": url,
        }
    )
    return result


# ── datamuse normalization ────────────────────────────────────────────────────


def _datamuse_results(data: Any, limit: int) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise WordError("Datamuse returned an unexpected results payload.", reason="invalid_response")
    results: list[dict[str, Any]] = []
    for item in data[:limit]:
        if not isinstance(item, Mapping):
            raise WordError(
                "Datamuse returned an unexpected results payload.", reason="invalid_response"
            )
        text = _clean(item.get("word"))
        if not text:
            raise WordError("Datamuse returned a result without a word.", reason="invalid_response")
        row: dict[str, Any] = {"word": text}
        score = _number(item.get("score"))
        if score is not None:
            row["score"] = score
        results.append(row)
    return results


# ── related ───────────────────────────────────────────────────────────────────


def related(
    services: Services,
    word: Any,
    kind: Any = "synonyms",
    limit: Any = DEFAULT_RELATED_LIMIT,
) -> dict[str, Any]:
    """Fetch synonyms, antonyms, rhymes or means-like words from Datamuse."""
    term = _validate_word(word)
    relation = _validate_kind(kind)
    count = _validate_limit(limit, DEFAULT_RELATED_LIMIT, 1, MAX_RELATED_LIMIT)
    timeout = _timeout(services)
    param = RELATIONS[relation]
    url = f"{DATAMUSE_BASE}/words?{urllib.parse.urlencode({param: term, 'max': count})}"
    data = fetch_json(url, timeout)
    results = _datamuse_results(data, count)
    result: dict[str, Any] = {
        "ok": True,
        "service": "related",
        "word": term,
        "kind": relation,
        "count": len(results),
        "results": results,
        "source": "Datamuse",
        "attribution": ATTRIBUTION,
        "disclaimer": DISCLAIMER,
        "request_url": url,
    }
    if not results:
        result["note"] = (
            f"No {relation.replace('_', ' ')} results returned by Datamuse for {term!r}."
        )
    return result


# ── suggest ───────────────────────────────────────────────────────────────────


def suggest(services: Services, prefix: Any, limit: Any = DEFAULT_SUGGEST_LIMIT) -> dict[str, Any]:
    """Fetch prefix autocomplete suggestions from Datamuse /sug."""
    term = _validate_word(prefix, field="prefix", reason="invalid_prefix")
    count = _validate_limit(limit, DEFAULT_SUGGEST_LIMIT, 1, MAX_SUGGEST_LIMIT)
    timeout = _timeout(services)
    url = f"{DATAMUSE_BASE}/sug?{urllib.parse.urlencode({'s': term, 'max': count})}"
    data = fetch_json(url, timeout)
    results = _datamuse_results(data, count)
    result: dict[str, Any] = {
        "ok": True,
        "service": "suggest",
        "prefix": term,
        "count": len(results),
        "results": results,
        "source": "Datamuse",
        "attribution": ATTRIBUTION,
        "disclaimer": DISCLAIMER,
        "request_url": url,
    }
    if not results:
        result["note"] = f"No suggestions returned by Datamuse for prefix {term!r}."
    return result


# ── status ────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """Report sources, limits, key deadlines, attribution and caveats (no network)."""
    timeout = _timeout(services)
    return {
        "ok": True,
        "plugin": PLUGIN,
        "keyless": True,
        "sources": {
            "dictionary": {
                "name": "Free Dictionary API",
                "api_base": f"{DICTIONARY_ENTRIES_BASE}/{{word}}",
                "docs_url": DICTIONARY_DOCS_URL,
                "keyless": True,
                "content": (
                    "Free open-source community API (dictionaryapi.dev); entries largely draw "
                    "on Wiktionary and carry per-entry license and sourceUrls fields."
                ),
                "rate_limits": (
                    "No published numeric quota or SLA; free public/community service — be "
                    "polite, avoid hammering, expect occasional HTTP 429/5xx."
                ),
            },
            "datamuse": {
                "name": "Datamuse API",
                "api_base": DATAMUSE_BASE,
                "docs_url": DATAMUSE_DOCS_URL,
                "keyless": True,
                "key_required_from": DATAMUSE_KEY_REQUIRED_FROM,
                "rate_limits": (
                    "Keyless through 2027-01-31 up to 100,000 requests/day (may be throttled "
                    "beyond that). Datamuse's API page says that from 2027-02-01 an API key is "
                    "required for all requests, limited to 100,000 requests/day per key. The "
                    "key-sending mechanism has not been published; this plugin sends no key."
                ),
            },
        },
        "attribution": ATTRIBUTION,
        "disclaimer": DISCLAIMER,
        "timeout_seconds": timeout,
        "limits": {
            "max_word_chars": MAX_WORD_CHARS,
            "define_default_limit": DEFAULT_DEFINE_LIMIT,
            "define_max_limit": MAX_DEFINE_LIMIT,
            "related_default_limit": DEFAULT_RELATED_LIMIT,
            "related_max_limit": MAX_RELATED_LIMIT,
            "suggest_default_limit": DEFAULT_SUGGEST_LIMIT,
            "suggest_max_limit": MAX_SUGGEST_LIMIT,
            "relations": list(RELATIONS),
            "timeout_seconds": timeout,
            "max_body_bytes": MAX_BODY_BYTES,
        },
        "endpoints": {
            "define": f"{DICTIONARY_ENTRIES_BASE}/{{word}}",
            "related_words": f"{DATAMUSE_BASE}/words",
            "suggest": f"{DATAMUSE_BASE}/sug",
        },
        "caveats": list(CAVEATS),
        "verified": VERIFIED_ON,
        "verified_notes": list(VERIFIED_NOTES),
        "notes": [
            "keyless=True means both sources answered without an API key on 2027-01-02. "
            f"Datamuse has announced a key requirement from {DATAMUSE_KEY_REQUIRED_FROM} and "
            "this plugin does not implement it because Datamuse has not documented how to send "
            "a key.",
            "word_define limit is the maximum definitions returned per part of speech (1-10, "
            "default 3); duplicate partOfSpeech groups across response entries are merged and "
            "source_urls deduped. Empty example/synonyms fields are omitted.",
            "word_related maps synonyms->rel_syn, antonyms->rel_ant, rhymes->rel_rhy and "
            "means_like->ml on Datamuse /words. word_suggest calls /sug?s=. Both trim results "
            "to limit and keep score only when Datamuse returns a finite number.",
            "No offensive-content filtering is performed or claimed: upstream definitions, "
            "examples, synonyms and suggestions are passed through verbatim.",
            f"Read-only HTTPS GETs via Python stdlib urllib with User-Agent {USER_AGENT!r}, "
            "per-request timeout and a 2 MiB response cap; no telemetry, subprocesses or disk "
            "writes.",
        ],
    }
