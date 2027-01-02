"""Core service for the music-desk plugin.

Music metadata and discovery via the MusicBrainz Web Service v2, with Cover Art
Archive image URLs constructed (never fetched) for release groups.

Production uses only the Python standard library (urllib) with HTTPS-only
requests, a meaningful User-Agent (MusicBrainz terms require one), requests
paced to at least ~1 per second, a 15-second default timeout, a response size
cap and bounded retries on transient HTTP 429/502/503/504 answers. No telemetry,
no subprocesses and nothing written to disk.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Mapping

from hermes_sdk import Services

PLUGIN_NAME = "music-desk"
VERSION = "0.1.0"
TOOLSET = "music-desk"
VERIFIED_ON = "2027-01-02"

DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 60
MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_USER_AGENT = "Eva Music Desk/0.1 (contact@example.invalid)"
MAX_USER_AGENT_CHARS = 200

DEFAULT_LIMIT = 10
MAX_LIMIT = 25
MAX_QUERY_CHARS = 200
MAX_RELEASE_GROUPS = 25
MAX_URL_RELS = 25

# MusicBrainz asks clients to average <= 1 request/second; keep a small margin.
MIN_REQUEST_INTERVAL_SECONDS = 1.1
MAX_ATTEMPTS = 4
RETRY_BASE_SECONDS = 1.2
RETRY_MAX_SECONDS = 6.0

MB_BASE_URL = "https://musicbrainz.org/ws/2"
MB_ARTIST_SEARCH_URL = f"{MB_BASE_URL}/artist/"
MB_RELEASE_GROUP_SEARCH_URL = f"{MB_BASE_URL}/release-group/"
MB_RELEASE_SEARCH_URL = f"{MB_BASE_URL}/release/"
MB_RECORDING_SEARCH_URL = f"{MB_BASE_URL}/recording/"
MB_ARTIST_LOOKUP_URL = f"{MB_BASE_URL}/artist/{{mbid}}"

CAA_BASE_URL = "https://coverartarchive.org"
CAA_RELEASE_GROUP_URL = f"{CAA_BASE_URL}/release-group/{{mbid}}"
CAA_FRONT_500_URL = f"{CAA_BASE_URL}/release-group/{{mbid}}/front-500"

ENTITIES = ("artist", "release", "recording")
_SEARCH_URLS = {
    "artist": MB_ARTIST_SEARCH_URL,
    "release": MB_RELEASE_SEARCH_URL,
    "recording": MB_RECORDING_SEARCH_URL,
}
_LIST_KEYS = {
    "artist": "artists",
    "release": "releases",
    "recording": "recordings",
}
_NORMALIZERS: dict[str, Any] = {}

ATTRIBUTION = (
    "Music metadata from MusicBrainz (https://musicbrainz.org): core data is "
    "CC0 (public domain dedication) and supplementary data is CC BY-NC-SA 3.0. "
    "Cover art URLs point to the Cover Art Archive "
    "(https://coverartarchive.org); its images are copyrighted by their "
    "respective owners. Credit MusicBrainz and cite the MBID."
)

_MBID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)

_last_request_at: float | None = None


class MusicError(RuntimeError):
    """One MusicBrainz/Cover Art Archive lookup that could not be answered."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings and small helpers ─────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def timeout_seconds(services: Services) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def user_agent(services: Services) -> str:
    raw = _setting(services, "user_agent", DEFAULT_USER_AGENT)
    text = " ".join(str(raw or "").split())
    if not text:
        text = DEFAULT_USER_AGENT
    return text[:MAX_USER_AGENT_CHARS]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clip(value: Any, limit: int = 500) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _pace(min_interval: float) -> None:
    """Space requests at least ``min_interval`` seconds apart (module state)."""
    global _last_request_at
    now = time.monotonic()
    if _last_request_at is not None:
        wait = min_interval - (now - _last_request_at)
        if wait > 0:
            _sleep(wait)
    _last_request_at = time.monotonic()


def _retry_after(value: Any) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if seconds != seconds or seconds < 0:
        return None
    return seconds


def _retry_wait(attempt: int, retry_after_seconds: float | None) -> float:
    wait = RETRY_BASE_SECONDS * attempt
    if retry_after_seconds is not None:
        wait = max(wait, retry_after_seconds)
    return min(RETRY_MAX_SECONDS, wait)


# ── HTTP ───────────────────────────────────────────────────────────────────────


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        data = None
    if isinstance(data, dict):
        for key in ("message", "error", "detail", "msg"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
            if isinstance(value, dict):
                nested = value.get("message") or value.get("detail")
                if nested:
                    return _clip(nested, 300)
    if text.startswith("<"):
        match = re.search(r"<title[^>]*>(.*?)</title>", text, flags=re.S | re.I)
        if match:
            title = " ".join(re.sub(r"<[^>]+>", " ", match.group(1)).split())
            if title:
                return _clip(title, 300)
        return _clip(re.sub(r"<[^>]+>", " ", text), 300)
    return _clip(text, 300)


def fetch_json(
    method: str,
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ua: str = DEFAULT_USER_AGENT,
    api_name: str = "MusicBrainz API",
) -> Any:
    """Send one paced HTTPS request with bounded retries, returning JSON.

    Retries HTTP 429 and 502/503/504 up to ``MAX_ATTEMPTS`` in total, waiting
    ``max(RETRY_BASE_SECONDS * attempt, Retry-After)`` capped at
    ``RETRY_MAX_SECONDS`` between attempts.
    """
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise MusicError(
            f"Refusing a request that is not HTTPS ({api_name}).",
            reason="invalid_url",
        )
    request_headers = {
        "User-Agent": ua or DEFAULT_USER_AGENT,
        "Accept": "application/json",
    }
    last_error: MusicError | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        _pace(MIN_REQUEST_INTERVAL_SECONDS)
        request = urllib.request.Request(
            url, headers=request_headers, method=method.upper()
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
            detail = _error_message(error_raw) or str(
                getattr(exc, "reason", "") or "request failed"
            )
            if status == 429:
                reason = "rate_limited"
            elif status in (502, 503, 504):
                reason = "service_busy"
            elif status == 404:
                reason = "not_found"
            else:
                reason = "http_error"
            last_error = MusicError(
                f"{api_name} request failed (HTTP {status}): {detail}",
                reason=reason,
                status=status,
            )
            if status in (429, 502, 503, 504) and attempt < MAX_ATTEMPTS:
                headers = getattr(exc, "headers", None)
                retry_after = (
                    _retry_after(headers.get("Retry-After"))
                    if headers is not None
                    else None
                )
                _sleep(_retry_wait(attempt, retry_after))
                continue
            raise last_error from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
            raise MusicError(
                f"{api_name} request failed (network error): {detail}",
                reason="network_error",
            ) from exc
        if len(raw) > MAX_BODY_BYTES:
            raise MusicError(
                f"{api_name} response exceeded the size cap.",
                reason="response_too_large",
            )
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MusicError(
                f"{api_name} returned invalid JSON.", reason="invalid_response"
            ) from exc
    raise last_error or MusicError(
        f"{api_name} request failed after {MAX_ATTEMPTS} attempts.",
        reason="service_busy",
    )


# ── validation ─────────────────────────────────────────────────────────────────


def _clean_query(value: Any) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        raise MusicError("query must not be empty.", reason="invalid_query")
    if len(text) > MAX_QUERY_CHARS:
        raise MusicError(
            f"query must be {MAX_QUERY_CHARS} characters or fewer.",
            reason="invalid_query",
        )
    return text


def _clean_limit(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        raise MusicError(
            f"limit must be an integer between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise MusicError(
            f"limit must be an integer between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if number < 1 or number > MAX_LIMIT:
        raise MusicError(
            f"limit must be between 1 and {MAX_LIMIT}.", reason="invalid_limit"
        )
    return number


def _clean_entity(value: Any) -> str:
    entity = str(value or "").strip().lower()
    if entity not in ENTITIES:
        raise MusicError(
            "entity must be one of artist, release or recording.",
            reason="invalid_entity",
        )
    return entity


def _clean_mbid(value: Any) -> str:
    text = str(value if value is not None else "").strip().lower()
    if not _MBID_RE.match(text):
        raise MusicError(
            "mbid must be a MusicBrainz UUID (8-4-4-4-12 lowercase hex).",
            reason="invalid_mbid",
        )
    return text


def _cover_url(mbid: Any) -> str | None:
    text = str(mbid or "").strip().lower()
    if not _MBID_RE.match(text):
        return None
    return CAA_FRONT_500_URL.format(mbid=text)


# ── status ─────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    timeout = timeout_seconds(services)
    ua = user_agent(services)
    return {
        "ok": True,
        "plugin": PLUGIN_NAME,
        "version": VERSION,
        "toolset": TOOLSET,
        "keyless": True,
        "verified_on": VERIFIED_ON,
        "sources": {
            "musicbrainz": {
                "label": "MusicBrainz Web Service v2",
                "base_url": MB_BASE_URL + "/",
                "endpoints": {
                    "artist_search": MB_ARTIST_SEARCH_URL
                    + "?query=&fmt=json&limit=",
                    "release_search": MB_RELEASE_SEARCH_URL
                    + "?query=&fmt=json&limit=&inc=artists",
                    "recording_search": MB_RECORDING_SEARCH_URL
                    + "?query=&fmt=json&limit=",
                    "release_group_search": MB_RELEASE_GROUP_SEARCH_URL
                    + "?query=&fmt=json&limit=",
                    "artist_lookup": MB_ARTIST_LOOKUP_URL.format(
                        mbid="{mbid}"
                    )
                    + "?inc=release-groups+url-rels&fmt=json",
                },
                "coverage": (
                    "Artists, releases, recordings and release groups, plus "
                    "artist lookups with release groups and URL relationships."
                ),
                "licensing": (
                    "Core MusicBrainz data is CC0 (effectively public domain); "
                    "supplementary data is CC BY-NC-SA 3.0. Attribute "
                    "MusicBrainz."
                ),
                "attribution": (
                    "Music data © MusicBrainz contributors — "
                    "https://musicbrainz.org (core data CC0)."
                ),
                "verification": (
                    "Live 2027-01-02: artist, release, recording and "
                    "release-group searches plus artist lookup "
                    "(inc=release-groups+url-rels) returned HTTP 200 JSON with "
                    "counts and lists. MusicBrainz intermittently answered "
                    "HTTP 503 'The MusicBrainz web server is currently busy. "
                    "Please try again later.' (Retry-After: 1, global rate "
                    "limiter); retries succeeded."
                ),
            },
            "cover_art_archive": {
                "label": "Cover Art Archive",
                "url_pattern": CAA_FRONT_500_URL.format(mbid="{mbid}"),
                "metadata_url_pattern": CAA_RELEASE_GROUP_URL.format(
                    mbid="{mbid}"
                ),
                "coverage": (
                    "Front cover image URL for a release group; not every "
                    "release group has cover art (the URL then returns 404). "
                    "The plugin only constructs URLs and never downloads images."
                ),
                "licensing": (
                    "Images are copyrighted by their respective copyright "
                    "owners; do not assume reuse rights. Metadata is served "
                    "by the Internet Archive-backed Cover Art Archive."
                ),
                "attribution": (
                    "Cover art via the Cover Art Archive — "
                    "https://coverartarchive.org."
                ),
                "verification": (
                    "Live 2027-01-02: release-group metadata JSON returned "
                    "HTTP 200 for a release group with cover art and HTTP 404 "
                    "for one without; /release-group/{mbid}/front-500 returned "
                    "HTTP 200 image/jpeg (50220 bytes) for Miles Davis 'Kind of "
                    "Blue' (8e8a594f-2175-38c7-a871-abb68ec363e7) and HTTP 404 "
                    "for a release group without art; a malformed MBID returned "
                    "HTTP 400."
                ),
            },
        },
        "limits": {
            "default_limit": DEFAULT_LIMIT,
            "max_limit": MAX_LIMIT,
            "max_release_groups": MAX_RELEASE_GROUPS,
            "max_query_chars": MAX_QUERY_CHARS,
        },
        "timeout_seconds": timeout,
        "user_agent": ua,
        "rate_limit": {
            "min_interval_seconds": MIN_REQUEST_INTERVAL_SECONDS,
            "max_attempts": MAX_ATTEMPTS,
            "retry_base_seconds": RETRY_BASE_SECONDS,
            "retry_max_seconds": RETRY_MAX_SECONDS,
            "note": (
                "MusicBrainz asks API clients to average at most one request "
                "per second and to send a meaningful User-Agent with contact "
                "details. Every request is paced at least "
                f"{MIN_REQUEST_INTERVAL_SECONDS:.1f}s apart; HTTP 429 and "
                "502/503/504 answers are retried up to "
                f"{MAX_ATTEMPTS - 1} times, honouring Retry-After up to "
                f"{RETRY_MAX_SECONDS:.1f}s."
            ),
        },
        "attribution": ATTRIBUTION,
        "notes": [
            "Set the user_agent setting to a real contact (URL or email) when "
            "deploying widely — MusicBrainz may block generic or missing "
            "User-Agents.",
            "MusicBrainz core data is CC0; supplementary data is CC BY-NC-SA "
            "3.0. Cover Art Archive images remain copyright their respective "
            "owners.",
            "Release-group cover_url is constructed as "
            "https://coverartarchive.org/release-group/{mbid}/front-500 and "
            "may return 404 when no cover art exists; it is never fetched.",
            "Artist lookups with inc=release-groups return at most 25 release "
            "groups from MusicBrainz; music_artist sorts and caps them at 25.",
            "No API keys are used; read-only HTTPS GET requests only, with a "
            "response size cap, no telemetry, no subprocesses, no disk writes.",
        ],
    }


# ── normalization ──────────────────────────────────────────────────────────────


def _artist_credit(credits: Any) -> str | None:
    if not isinstance(credits, list):
        return None
    parts: list[str] = []
    for entry in credits:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if name is None and isinstance(entry.get("artist"), dict):
            name = entry["artist"].get("name")
        if name:
            parts.append(str(name))
            joinphrase = entry.get("joinphrase")
            if joinphrase:
                parts.append(str(joinphrase))
    text = "".join(parts).strip()
    return text or None


def _life_span(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"begin": None, "end": None, "ended": None}
    return {
        "begin": value.get("begin") or None,
        "end": value.get("end") or None,
        "ended": value.get("ended") if isinstance(value.get("ended"), bool) else None,
    }


def _area_name(value: Any) -> str | None:
    if isinstance(value, dict):
        name = value.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return None


def _score(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str) and item.strip()]


def _normalize_artist(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "entity": "artist",
        "mbid": item.get("id"),
        "name": item.get("name"),
        "type": item.get("type") or None,
        "country": item.get("country") or None,
        "area": _area_name(item.get("area")),
        "life_span": _life_span(item.get("life-span")),
        "disambiguation": item.get("disambiguation") or None,
        "score": _score(item.get("score")),
    }


def _normalize_release(item: Mapping[str, Any]) -> dict[str, Any]:
    release_group = (
        item.get("release-group")
        if isinstance(item.get("release-group"), dict)
        else {}
    )
    track_count = item.get("track-count")
    return {
        "entity": "release",
        "mbid": item.get("id"),
        "title": item.get("title"),
        "artist": _artist_credit(item.get("artist-credit")),
        "type": release_group.get("primary-type") or None,
        "date": item.get("date") or None,
        "country": item.get("country") or None,
        "status": item.get("status") or None,
        "track_count": track_count
        if isinstance(track_count, int) and not isinstance(track_count, bool)
        else None,
        "disambiguation": item.get("disambiguation") or None,
        "score": _score(item.get("score")),
    }


def _normalize_recording(item: Mapping[str, Any]) -> dict[str, Any]:
    length = item.get("length")
    video = item.get("video")
    return {
        "entity": "recording",
        "mbid": item.get("id"),
        "title": item.get("title"),
        "artist": _artist_credit(item.get("artist-credit")),
        "type": None,
        "date": item.get("first-release-date") or None,
        "country": None,
        "length_ms": length
        if isinstance(length, int) and not isinstance(length, bool)
        else None,
        "video": video if isinstance(video, bool) else None,
        "disambiguation": item.get("disambiguation") or None,
        "score": _score(item.get("score")),
    }


_NORMALIZERS.update(
    {
        "artist": _normalize_artist,
        "release": _normalize_release,
        "recording": _normalize_recording,
    }
)


def _release_group_item(rg: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "mbid": rg.get("id"),
        "title": rg.get("title"),
        "type": rg.get("primary-type") or None,
        "secondary_types": _str_list(rg.get("secondary-types")),
        "date": rg.get("first-release-date") or None,
        "disambiguation": rg.get("disambiguation") or None,
        "cover_url": _cover_url(rg.get("id")),
    }


# ── public operations ──────────────────────────────────────────────────────────


def search(
    services: Services,
    query: Any,
    entity: Any = "artist",
    limit: Any = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Search MusicBrainz for artists, releases or recordings."""
    clean_query = _clean_query(query)
    clean_entity = _clean_entity(entity)
    clean_limit = _clean_limit(limit)
    timeout = timeout_seconds(services)
    ua = user_agent(services)

    params: dict[str, Any] = {
        "query": clean_query,
        "fmt": "json",
        "limit": clean_limit,
    }
    if clean_entity == "release":
        params["inc"] = "artists"
    url = _SEARCH_URLS[clean_entity] + "?" + urllib.parse.urlencode(params)
    data = fetch_json("GET", url, timeout=timeout, ua=ua)
    if not isinstance(data, dict):
        raise MusicError(
            "MusicBrainz returned an unexpected search response.",
            reason="invalid_response",
        )
    key = _LIST_KEYS[clean_entity]
    raw_items = data.get(key)
    if raw_items is None:
        total_hint = data.get("count")
        if isinstance(total_hint, int) and total_hint == 0:
            raw_items = []
        else:
            raise MusicError(
                f"MusicBrainz search response has no '{key}' list.",
                reason="invalid_response",
            )
    if not isinstance(raw_items, list):
        raise MusicError(
            f"MusicBrainz search response has a malformed '{key}' list.",
            reason="invalid_response",
        )
    normalizer = _NORMALIZERS[clean_entity]
    rows = [row for row in raw_items if isinstance(row, dict)][:clean_limit]
    items = [normalizer(row) for row in rows]
    total = data.get("count")
    if not isinstance(total, int) or isinstance(total, bool):
        total = len(items)
    notes: list[str] = []
    if clean_entity == "release":
        notes.append(
            "release search sends inc=artists so each result includes its "
            "artist credit."
        )
    return {
        "ok": True,
        "plugin": PLUGIN_NAME,
        "query": clean_query,
        "entity": clean_entity,
        "limit": clean_limit,
        "count": len(items),
        "total": total,
        "results": items,
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


def artist(services: Services, mbid: Any) -> dict[str, Any]:
    """Look up one MusicBrainz artist with release groups and URL relations."""
    clean_mbid = _clean_mbid(mbid)
    timeout = timeout_seconds(services)
    ua = user_agent(services)
    params = {"inc": "release-groups+url-rels", "fmt": "json"}
    url = MB_ARTIST_LOOKUP_URL.format(mbid=clean_mbid) + "?" + urllib.parse.urlencode(
        params
    )
    data = fetch_json("GET", url, timeout=timeout, ua=ua)
    if not isinstance(data, dict) or not data.get("id"):
        raise MusicError(
            "MusicBrainz returned an unexpected artist record.",
            reason="invalid_response",
        )

    url_rels: list[dict[str, Any]] = []
    relations = data.get("relations")
    if isinstance(relations, list):
        for relation in relations:
            if not isinstance(relation, dict):
                continue
            url_obj = relation.get("url")
            resource = url_obj.get("resource") if isinstance(url_obj, dict) else None
            if isinstance(resource, str) and resource.startswith(
                ("http://", "https://")
            ):
                url_rels.append({"type": relation.get("type"), "url": resource})
            if len(url_rels) >= MAX_URL_RELS:
                break

    raw_groups = data.get("release-groups")
    groups = [rg for rg in raw_groups if isinstance(rg, dict)] if isinstance(raw_groups, list) else []

    def _group_sort_key(rg: Mapping[str, Any]) -> tuple[int, str, str]:
        date = str(rg.get("first-release-date") or "").strip()
        return (
            0 if date else 1,
            date,
            str(rg.get("title") or "").lower(),
        )

    groups.sort(key=_group_sort_key)
    release_groups = [
        _release_group_item(rg) for rg in groups[:MAX_RELEASE_GROUPS]
    ]

    return {
        "ok": True,
        "plugin": PLUGIN_NAME,
        "mbid": clean_mbid,
        "name": data.get("name"),
        "sort_name": data.get("sort-name") or None,
        "type": data.get("type") or None,
        "country": data.get("country") or None,
        "area": _area_name(data.get("area")),
        "life_span": _life_span(data.get("life-span")),
        "disambiguation": data.get("disambiguation") or None,
        "url_rels": url_rels,
        "release_groups": release_groups,
        "release_groups_count": len(release_groups),
        "release_groups_note": (
            "release groups are sorted by first-release date and capped at "
            f"{MAX_RELEASE_GROUPS}; MusicBrainz's inc=release-groups lookup "
            "returns at most 25. Each cover_url is constructed as "
            "https://coverartarchive.org/release-group/{mbid}/front-500 and "
            "may return 404 when no cover art exists; it is never fetched."
        ),
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


def releases(
    services: Services, query: Any, limit: Any = DEFAULT_LIMIT
) -> dict[str, Any]:
    """Search MusicBrainz release groups with constructed Cover Art Archive URLs."""
    clean_query = _clean_query(query)
    clean_limit = _clean_limit(limit)
    timeout = timeout_seconds(services)
    ua = user_agent(services)
    params = {"query": clean_query, "fmt": "json", "limit": clean_limit}
    url = (
        MB_RELEASE_GROUP_SEARCH_URL + "?" + urllib.parse.urlencode(params)
    )
    data = fetch_json("GET", url, timeout=timeout, ua=ua)
    if not isinstance(data, dict):
        raise MusicError(
            "MusicBrainz returned an unexpected release-group response.",
            reason="invalid_response",
        )
    raw_groups = data.get("release-groups")
    if raw_groups is None:
        total_hint = data.get("count")
        if isinstance(total_hint, int) and total_hint == 0:
            raw_groups = []
        else:
            raise MusicError(
                "MusicBrainz release-group response has no 'release-groups' "
                "list.",
                reason="invalid_response",
            )
    if not isinstance(raw_groups, list):
        raise MusicError(
            "MusicBrainz release-group response has a malformed "
            "'release-groups' list.",
            reason="invalid_response",
        )
    rows = [rg for rg in raw_groups if isinstance(rg, dict)][:clean_limit]
    items = [
        {
            "mbid": rg.get("id"),
            "title": rg.get("title"),
            "artist": _artist_credit(rg.get("artist-credit")),
            "primary_type": rg.get("primary-type") or None,
            "secondary_types": _str_list(rg.get("secondary-types")),
            "first_release_date": rg.get("first-release-date") or None,
            "disambiguation": rg.get("disambiguation") or None,
            "score": _score(rg.get("score")),
            "cover_url": _cover_url(rg.get("id")),
        }
        for rg in rows
    ]
    total = data.get("count")
    if not isinstance(total, int) or isinstance(total, bool):
        total = len(items)
    return {
        "ok": True,
        "plugin": PLUGIN_NAME,
        "query": clean_query,
        "limit": clean_limit,
        "count": len(items),
        "total": total,
        "results": items,
        "notes": [
            "cover_url is constructed as "
            "https://coverartarchive.org/release-group/{mbid}/front-500 and "
            "may return 404 when no cover art exists; it is never fetched."
        ],
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }
