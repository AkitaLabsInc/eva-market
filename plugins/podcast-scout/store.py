"""Podcast discovery for the podcast-scout plugin.

The primary source is the keyless Apple iTunes Search API
(``https://itunes.apple.com/search?media=podcast&entity=podcast&term=&limit=``).
Episodes are read from each show's public RSS feed (``feedUrl``) with the
standard library XML parser. An optional Podcast Index provider
(``https://api.podcastindex.org/api/1.0``) is merged into search results and
powers ``podcast_trending`` when both an API key and secret are configured.

Live verification on 2027-01-02 confirmed:

* ``GET /search?media=podcast&entity=podcast`` returns podcast rows with
  ``feedUrl``, artwork, genres and ``trackCount``.
* ``GET /search?...&entity=podcastEpisode`` also returned HTTP 200 with episode
  rows on that date, but Apple has not always supported episode search; episode
  lists therefore come from RSS, not from episode search.
* ``GET /lookup?id={id}&entity=podcastEpisode`` returned the podcast row plus
  recent episodes; ``/lookup?id={id}&entity=podcast`` returns the podcast row.
* RSS feeds can be several MiB and use ``itunes`` namespaced duration and
  summary tags; durations appear as seconds or ``HH:MM:SS``.
* Podcast Index docs (OpenAPI 1.12.1) require ``User-Agent``, ``X-Auth-Key``,
  ``X-Auth-Date`` and ``Authorization = sha1(api_key + api_secret + date)``.

Production transport is stdlib ``urllib`` only: HTTPS, a per-request timeout,
a descriptive User-Agent, urlencode and a 4 MiB response cap. Tests inject a
``fetcher(url, headers)`` (returning decoded JSON or raw bytes/text) or
monkeypatch ``urllib.request.urlopen`` so no test touches the network.
"""
from __future__ import annotations

import gzip
import hashlib
import html as _html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "EvaPodcastScout/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

ITUNES_BASE = "https://itunes.apple.com"
ITUNES_SEARCH_URL = f"{ITUNES_BASE}/search"
ITUNES_LOOKUP_URL = f"{ITUNES_BASE}/lookup"
PODCAST_INDEX_BASE = "https://api.podcastindex.org/api/1.0"

APPLE_TERMS_URL = "https://performance-partners.apple.com/search-api"
PODCAST_INDEX_TOS_URL = "https://api.podcastindex.org/tos_v2.0.html"
PODCAST_INDEX_SIGNUP_URL = "https://api.podcastindex.org/"

MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_FEED_BYTES = 4 * 1024 * 1024
MAX_LIMIT = 25
DEFAULT_LIMIT = 10
ITUNES_API_MAX_LIMIT = 50
MAX_QUERY_CHARS = 256
MAX_FEED_URL_CHARS = 2048
DESCRIPTION_MAX_CHARS = 240

KEY_SETTING = "podcast_index_api_key"
SECRET_SETTING = "podcast_index_api_secret"
KEY_ENV = "PODCASTINDEX_API_KEY"
SECRET_ENV = "PODCASTINDEX_API_SECRET"

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "default_search_limit": DEFAULT_LIMIT,
    "default_episodes_limit": DEFAULT_LIMIT,
    "default_trending_limit": DEFAULT_LIMIT,
    KEY_SETTING: "",
    SECRET_SETTING: "",
}

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
DC_NS = "http://purl.org/dc/elements/1.1/"

Fetcher = Callable[[str, dict[str, str]], Any]

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"(?is)<(script|style)\b[^>]*>.*?</\1\s*>")


class PodcastError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _int_or_none(value: Any) -> int | None:
    """Parse an integer defensively; accept integral numeric strings."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if not number.is_integer():
        return None
    return int(number)


def _http_url(value: Any) -> str | None:
    """Return the URL only when it is an absolute http/https URL."""
    text = _clean(value)
    if not text:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in text) or "\x00" in text:
        return None
    try:
        parts = urllib.parse.urlsplit(text)
        host = parts.hostname
        _ = parts.port  # raises ValueError for malformed ports
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host:
        return None
    return text


def validate_feed_url(raw: Any) -> str:
    """Validate a feed URL before any request is made.

    Feed URLs normally come from Apple or Podcast Index results, but callers can
    also pass one directly, so only absolute http/https URLs without embedded
    credentials are accepted. This plugin never fetches enclosure/audio URLs.
    """
    text = _clean(raw)
    if not text:
        raise PodcastError("feed_url is required.", reason="invalid_url")
    if len(text) > MAX_FEED_URL_CHARS:
        raise PodcastError(
            f"feed_url is too long (max {MAX_FEED_URL_CHARS} characters).",
            reason="invalid_url",
        )
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise PodcastError(
            "feed_url must not contain whitespace or control characters.",
            reason="invalid_url",
        )
    try:
        parts = urllib.parse.urlsplit(text)
        host = parts.hostname
        _ = parts.port
    except ValueError as exc:
        raise PodcastError("feed_url is not a valid URL.", reason="invalid_url") from exc
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise PodcastError(
            "feed_url must be an http:// or https:// URL.", reason="invalid_url"
        )
    if parts.username is not None or parts.password is not None:
        raise PodcastError(
            "feed_url must not contain embedded credentials (user:pass@).",
            reason="invalid_url",
        )
    return text


def _feed_key(url: str | None) -> str | None:
    """Canonical key for deduping feeds across providers."""
    if not url:
        return None
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return url
    if not host:
        return url
    netloc = host.lower()
    if port:
        netloc += f":{port}"
    path = parts.path.rstrip("/")
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}://{netloc}{path}{query}"


def _named_list(value: Any) -> list[str]:
    """Normalize Apple genre lists and Podcast Index category maps/lists."""
    if isinstance(value, dict):
        items: list[Any] = list(value.values())
    elif isinstance(value, (list, tuple)):
        items = list(value)
    elif isinstance(value, str):
        items = value.split(",")
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, dict):
            item = item.get("name") or item.get("title")
        text = _clean(item)
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def normalize_itunes_podcast(row: Any) -> dict[str, Any] | None:
    """Normalize one Apple iTunes Search/Lookup podcast row."""
    if not isinstance(row, dict):
        return None
    title = _clean(row.get("collectionName")) or _clean(row.get("trackName"))
    if not title:
        return None
    pid = row.get("collectionId")
    if pid is None:
        pid = row.get("trackId")
    artwork = None
    for key in ("artworkUrl600", "artworkUrl100", "artworkUrl60", "artworkUrl30"):
        artwork = _http_url(row.get(key))
        if artwork:
            break
    return {
        "id": _clean(pid),
        "title": title,
        "artist": _clean(row.get("artistName")),
        "feed_url": _http_url(row.get("feedUrl")),
        "artwork": artwork,
        "genres": _named_list(row.get("genres")),
        "episode_count": _int_or_none(row.get("trackCount")),
        "source": "apple",
    }


def normalize_podcast_index_feed(
    row: Any, *, include_trend: bool = False
) -> dict[str, Any] | None:
    """Normalize one Podcast Index feed row."""
    if not isinstance(row, dict):
        return None
    title = _clean(row.get("title"))
    if not title:
        return None
    item: dict[str, Any] = {
        "id": _clean(row.get("id")),
        "title": title,
        "artist": _clean(row.get("author")) or _clean(row.get("ownerName")),
        "feed_url": _http_url(row.get("url")) or _http_url(row.get("originalUrl")),
        "artwork": _http_url(row.get("artwork")) or _http_url(row.get("image")),
        "genres": _named_list(row.get("categories")),
        "episode_count": _int_or_none(row.get("episodeCount")),
        "source": "podcastindex",
    }
    if include_trend:
        item["trend_score"] = _int_or_none(row.get("trendScore"))
    return item


def merge_search_results(
    apple_rows: list[dict[str, Any]],
    podcast_index_rows: list[dict[str, Any]],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """Merge providers, dedupe by canonical feed URL, keep Apple primary."""
    merged: list[dict[str, Any]] = []
    index: dict[str, int] = {}
    for item in [*apple_rows, *podcast_index_rows]:
        if not isinstance(item, dict):
            continue
        key = _feed_key(item.get("feed_url"))
        if key is None and item.get("id"):
            key = f"{item.get('source')}:{item.get('id')}"
        if key is not None and key in index:
            existing = merged[index[key]]
            # Apple stays the primary identity; enrich missing metadata from
            # Podcast Index and mark that both providers matched this feed.
            if existing.get("source") == "apple" and item.get("source") == "podcastindex":
                for field in ("artist", "artwork"):
                    if not existing.get(field) and item.get(field):
                        existing[field] = item[field]
                if not existing.get("genres") and item.get("genres"):
                    existing["genres"] = item["genres"]
                if (
                    existing.get("episode_count") is None
                    and item.get("episode_count") is not None
                ):
                    existing["episode_count"] = item["episode_count"]
                existing["source"] = "apple+podcastindex"
            continue
        if key is not None:
            index[key] = len(merged)
        merged.append(item)
    return merged[:limit]


def parse_duration(raw: Any) -> int | None:
    """Parse itunes:duration seconds, MM:SS or HH:MM:SS into whole seconds."""
    text = _clean(raw)
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return _round_seconds(float(text))
    if ":" not in text:
        return None
    parts = [part.strip() for part in text.split(":")]
    if len(parts) not in (2, 3):
        return None
    if any(not re.fullmatch(r"\d+(?:\.\d+)?", part) for part in parts):
        return None
    numbers = [float(part) for part in parts]
    if len(numbers) == 2:
        seconds = numbers[0] * 60 + numbers[1]
    else:
        seconds = numbers[0] * 3600 + numbers[1] * 60 + numbers[2]
    return _round_seconds(seconds)


def _round_seconds(value: float) -> int | None:
    if value != value or value in (float("inf"), float("-inf")) or value < 0:
        return None
    try:
        return int(value + 0.5)
    except (OverflowError, ValueError):
        return None


def normalize_published(raw: Any) -> str | None:
    """Normalize RFC 2822 or ISO timestamps to UTC ISO 8601 (seconds precision)."""
    text = _clean(raw)
    if not text:
        return None
    dt: datetime | None = None
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        dt = None
    if dt is None:
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    else:
        dt = dt.astimezone(UTC)
    try:
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError):
        return None


def _published_epoch(published: str | None) -> float | None:
    if not published:
        return None
    try:
        dt = datetime.strptime(published, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        return dt.timestamp()
    except (ValueError, OverflowError):
        return None


def _text_from_markup(raw: Any) -> str | None:
    """Strip tags/scripts, unescape entities, collapse whitespace and shorten."""
    if raw is None:
        return None
    text = str(raw)
    text = _SCRIPT_RE.sub(" ", text)
    text = _TAG_RE.sub(" ", text)
    text = _html.unescape(text)
    text = " ".join(text.split())
    if not text:
        return None
    if len(text) > DESCRIPTION_MAX_CHARS:
        return text[:DESCRIPTION_MAX_CHARS].rstrip() + "…"
    return text


def _local_name(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _item_link(item: ET.Element) -> str | None:
    child = item.find("link")
    if child is None:
        return None
    raw = child.text or child.attrib.get("href")
    return _http_url(raw)


def _item_audio(item: ET.Element) -> str | None:
    enclosure = item.find("enclosure")
    if enclosure is None:
        return None
    return _http_url(enclosure.attrib.get("url"))


def parse_rss_feed(body: bytes, feed_url: str, limit: int) -> dict[str, Any]:
    """Parse an RSS 2.0 podcast feed defensively into normalized episodes."""
    if re.search(rb"<!\s*ENTITY\b", body, re.IGNORECASE):
        raise PodcastError(
            "Feed XML entity declarations are not supported.",
            reason="bad_upstream_response",
        )
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise PodcastError(
            "feed_url did not return valid RSS/XML (the feed may be private, "
            "HTML, truncated or broken).",
            reason="bad_upstream_response",
        ) from exc
    root_name = _local_name(root.tag).lower()
    if root_name == "feed":
        raise PodcastError(
            "feed_url is an Atom feed; podcast-scout expects an RSS feed with "
            "a <channel>.",
            reason="unsupported_feed",
        )
    if root_name != "rss":
        raise PodcastError(
            "feed_url is not an RSS feed (expected <rss><channel>).",
            reason="bad_upstream_response",
        )
    channel = root.find("channel")
    if channel is None:
        raise PodcastError(
            "feed_url RSS document has no <channel>.",
            reason="bad_upstream_response",
        )
    podcast_title = _clean(channel.findtext("title")) or _clean(
        channel.findtext(f"{{{ITUNES_NS}}}title")
    )
    raw_items = channel.findall("item")
    parsed: list[tuple[dict[str, Any], str | None, float | None]] = []
    skipped = 0
    for item in raw_items:
        title = _clean(item.findtext("title")) or _clean(
            item.findtext(f"{{{ITUNES_NS}}}title")
        )
        if not title:
            skipped += 1
            continue
        duration_raw = item.findtext(f"{{{ITUNES_NS}}}duration")
        duration = parse_duration(duration_raw)
        pub_raw = item.findtext("pubDate") or item.findtext(f"{{{DC_NS}}}date")
        published = normalize_published(pub_raw)
        desc_raw = item.findtext("description")
        if not desc_raw:
            desc_raw = item.findtext(f"{{{ITUNES_NS}}}summary")
        if not desc_raw:
            desc_raw = item.findtext(f"{{{CONTENT_NS}}}encoded")
        entry = {
            "title": title,
            "published": published,
            "duration_seconds": duration,
            "episode_url": _item_link(item),
            "audio_url": _item_audio(item),
            "description_short": None,
        }
        parsed.append((entry, desc_raw, _published_epoch(published)))
    dated = [row for row in parsed if row[2] is not None]
    undated = [row for row in parsed if row[2] is None]
    # Python's sort is stable: equal timestamps keep the feed's original order.
    dated.sort(key=lambda row: row[2], reverse=True)
    ordered = dated + undated
    episodes: list[dict[str, Any]] = []
    for entry, desc_raw, _timestamp in ordered[:limit]:
        entry["description_short"] = _text_from_markup(desc_raw)
        episodes.append(entry)
    return {
        "podcast_title": podcast_title,
        "total_items": len(raw_items),
        "skipped_items": skipped,
        "count": len(episodes),
        "episodes": episodes,
    }


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise PodcastError(
                "Upstream sent an unreadable gzip response.",
                reason="bad_upstream_response",
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise PodcastError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise PodcastError(
            "Upstream response was not valid JSON.",
            reason="bad_upstream_response",
        ) from exc


class PodcastStore:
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
        number = _int_or_none(self._settings.get(key))
        if number is None:
            return default
        return max(low, min(high, number))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _default_limit(self, key: str) -> int:
        default = int(DEFAULTS.get(key, DEFAULT_LIMIT))
        return self._int_setting(key, default, 1, MAX_LIMIT)

    @staticmethod
    def _resolve_limit(value: Any, default: int) -> int:
        number = _int_or_none(value)
        if number is None:
            number = default
        return max(1, min(MAX_LIMIT, number))

    def _credentials(self) -> tuple[str, str, str]:
        """Return (key, secret, source); values are never placed in output."""
        key_setting = str(self._settings.get(KEY_SETTING) or "").strip()
        secret_setting = str(self._settings.get(SECRET_SETTING) or "").strip()
        key_env = str(os.environ.get(KEY_ENV) or "").strip()
        secret_env = str(os.environ.get(SECRET_ENV) or "").strip()
        key = key_setting or key_env
        secret = secret_setting or secret_env
        key_source = "settings" if key_setting else ("env" if key_env else None)
        secret_source = (
            "settings" if secret_setting else ("env" if secret_env else None)
        )
        if key and secret:
            source = key_source if key_source == secret_source else "mixed"
        elif key or secret:
            source = "partial"
        else:
            source = "none"
        return key, secret, source

    # -- HTTP -----------------------------------------------------------------

    def _fetch_raw(
        self,
        source: str,
        url: str,
        headers: dict[str, str],
        *,
        max_bytes: int,
    ) -> bytes:
        request_headers = {"User-Agent": USER_AGENT}
        request_headers.update(headers)
        if self._fetcher is not None:
            try:
                result = self._fetcher(url, dict(request_headers))
            except PodcastError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise PodcastError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
            if isinstance(result, str):
                body = result.encode("utf-8")
            elif isinstance(result, (bytes, bytearray)):
                body = bytes(result)
            else:
                raise PodcastError(
                    f"{source}: unexpected response format",
                    reason="bad_upstream_response",
                )
            if len(body) > max_bytes:
                raise PodcastError(
                    f"{source}: response too large (limit {max_bytes} bytes)",
                    reason="too_large",
                )
            return body
        request = urllib.request.Request(url, headers=request_headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(max_bytes + 1)
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            raise PodcastError(
                f"{source}: HTTP {code}", reason="http", status=code
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise PodcastError(
                f"{source}: network error ({type(exc).__name__})",
                reason="network",
            ) from exc
        except ValueError as exc:
            raise PodcastError(
                f"{source}: invalid URL ({type(exc).__name__})",
                reason="invalid_url",
            ) from exc
        if len(body) > max_bytes:
            raise PodcastError(
                f"{source}: response too large (limit {max_bytes} bytes)",
                reason="too_large",
            )
        return body

    def _fetch_json(
        self, source: str, url: str, *, headers: dict[str, str] | None = None
    ) -> Any:
        request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if headers:
            request_headers.update(headers)
        if self._fetcher is not None:
            try:
                result = self._fetcher(url, dict(request_headers))
            except PodcastError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise PodcastError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
            if isinstance(result, (dict, list)):
                return result
            if isinstance(result, (bytes, bytearray)):
                return _decode_json(bytes(result))
            if isinstance(result, str):
                return _decode_json(result.encode("utf-8"))
            raise PodcastError(
                f"{source}: unexpected response format",
                reason="bad_upstream_response",
            )
        body = self._fetch_raw(
            source, url, request_headers, max_bytes=MAX_BODY_BYTES
        )
        return _decode_json(body)

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        key, secret, credential_source = self._credentials()
        configured = bool(key and secret)
        return {
            "ok": True,
            "plugin": "podcast-scout",
            "version": VERSION,
            "keyless": True,
            "itunes_keyless": True,
            "podcast_index_configured": configured,
            "providers": {
                "apple_itunes": {
                    "name": "Apple Podcasts Search API (iTunes Search API)",
                    "configured": True,
                    "keyless": True,
                    "base_url": ITUNES_BASE,
                    "endpoints": {
                        "search": (
                            f"{ITUNES_SEARCH_URL}?media=podcast&entity=podcast"
                            "&term={query}&limit={limit}"
                        ),
                        "lookup": f"{ITUNES_LOOKUP_URL}?id={{id}}&entity=podcast",
                    },
                    "note": (
                        "Keyless primary source for podcast discovery; episode "
                        "lists come from each podcast's RSS feedUrl."
                    ),
                },
                "podcast_index": {
                    "name": "Podcast Index",
                    "configured": configured,
                    "credential_source": credential_source,
                    "key_set": bool(key),
                    "secret_set": bool(secret),
                    "base_url": PODCAST_INDEX_BASE,
                    "auth": (
                        "X-Auth-Key, X-Auth-Date (epoch seconds) and "
                        "Authorization = sha1(api_key + api_secret + date)"
                    ),
                    "endpoints": {
                        "search": (
                            f"{PODCAST_INDEX_BASE}/search/byterm?q={{query}}"
                            "&max={limit}"
                        ),
                        "trending": (
                            f"{PODCAST_INDEX_BASE}/podcasts/trending?max={{limit}}"
                        ),
                        "episodes_by_podcast_guid": (
                            f"{PODCAST_INDEX_BASE}/episodes/bypodcastguid"
                            "?guid={guid}&max={limit}"
                        ),
                        "episodes_by_id": (
                            f"{PODCAST_INDEX_BASE}/episodes/byid?id={{id}}"
                        ),
                    },
                    "required_settings": [KEY_SETTING, SECRET_SETTING],
                    "required_env": [KEY_ENV, SECRET_ENV],
                    "note": (
                        "Configured: Podcast Index results are merged into "
                        "podcast_search and power podcast_trending."
                        if configured
                        else "Not configured (optional): set both "
                        f"{KEY_SETTING} and {SECRET_SETTING}, or {KEY_ENV} and "
                        f"{SECRET_ENV}. podcast_search and podcast_episodes "
                        "still work keylessly; podcast_trending needs Podcast "
                        "Index."
                    ),
                },
            },
            "limits": {
                "search_limit_max": MAX_LIMIT,
                "episodes_limit_max": MAX_LIMIT,
                "trending_limit_max": MAX_LIMIT,
                "itunes_api_limit_max": ITUNES_API_MAX_LIMIT,
                "query_max_chars": MAX_QUERY_CHARS,
                "response_bytes_max": MAX_BODY_BYTES,
                "feed_bytes_max": MAX_FEED_BYTES,
                "description_max_chars": DESCRIPTION_MAX_CHARS,
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "default_search_limit": self._default_limit(
                    "default_search_limit"
                ),
                "default_episodes_limit": self._default_limit(
                    "default_episodes_limit"
                ),
                "default_trending_limit": self._default_limit(
                    "default_trending_limit"
                ),
            },
            "timeout_seconds": self._timeout(),
            "terms_urls": {
                "apple_itunes_search_api": APPLE_TERMS_URL,
                "podcast_index_tos": PODCAST_INDEX_TOS_URL,
            },
            "attribution": {
                "apple_itunes": (
                    "Apple Podcasts Search API (iTunes Search API) — "
                    f"{APPLE_TERMS_URL}"
                ),
                "podcast_index": (
                    "Podcast Index — https://podcastindex.org"
                ),
            },
            "caveats": [
                "Directory metadata (titles, feed URLs, artwork, episode counts) can be stale or incomplete.",
                "Podcast RSS feeds may be private, restricted or removed; HTTP 401/403/404 responses are reported as honest errors.",
                "RSS durations are publisher-supplied and may be missing or inconsistent; published timestamps are normalized to UTC when parseable.",
                "Artwork, audio and episode URLs are metadata only; this plugin never downloads audio or images.",
            ],
            "notes": [
                "Apple iTunes Search API is keyless. Live checks on 2027-01-02 confirmed entity=podcast search and entity=podcastEpisode search/lookup responded HTTP 200; episodes are still parsed from RSS because Apple episode search has not always been supported.",
                "Podcast Index is optional: providing both key and secret merges its feeds into podcast_search (deduped by feed URL) and enables podcast_trending.",
                "Production transport is stdlib urllib only with a descriptive User-Agent, per-request timeout and 4 MiB caps; no telemetry, subprocesses, cache or local database.",
            ],
        }

    # -- Apple iTunes ---------------------------------------------------------

    def _itunes_search(self, query: str, limit: int) -> list[dict[str, Any]]:
        params = urllib.parse.urlencode(
            {
                "media": "podcast",
                "entity": "podcast",
                "term": query,
                "limit": limit,
            }
        )
        payload = self._fetch_json(
            "apple search", f"{ITUNES_SEARCH_URL}?{params}"
        )
        if not isinstance(payload, dict):
            raise PodcastError(
                "apple search: unexpected response format",
                reason="bad_upstream_response",
            )
        rows = payload.get("results")
        if not isinstance(rows, list):
            raise PodcastError(
                "apple search: response did not include a results list",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        for row in rows:
            item = normalize_itunes_podcast(row)
            if item is not None:
                results.append(item)
        return results

    def _itunes_lookup_feed(self, podcast_id: str) -> str:
        params = urllib.parse.urlencode({"id": podcast_id, "entity": "podcast"})
        payload = self._fetch_json(
            "apple lookup", f"{ITUNES_LOOKUP_URL}?{params}"
        )
        if not isinstance(payload, dict):
            raise PodcastError(
                "apple lookup: unexpected response format",
                reason="bad_upstream_response",
            )
        rows = payload.get("results")
        if not isinstance(rows, list):
            raise PodcastError(
                "apple lookup: response did not include a results list",
                reason="bad_upstream_response",
            )
        dict_rows = [row for row in rows if isinstance(row, dict)]
        if not dict_rows:
            raise PodcastError(
                f"Podcast {podcast_id} was not found in the Apple Podcasts directory.",
                reason="not_found",
            )
        for row in dict_rows:
            feed = _http_url(row.get("feedUrl"))
            if feed:
                return feed
        raise PodcastError(
            f"Apple Podcasts entry {podcast_id} has no public feed_url (it may "
            "be exclusive, removed or unavailable).",
            reason="no_feed",
        )

    # -- Podcast Index --------------------------------------------------------

    def _pi_headers(self, key: str, secret: str) -> dict[str, str]:
        date = str(int(self._clock()))
        digest = hashlib.sha1((key + secret + date).encode("utf-8")).hexdigest()
        return {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "X-Auth-Key": key,
            "X-Auth-Date": date,
            "Authorization": digest,
        }

    def _pi_get(
        self,
        source: str,
        endpoint: str,
        params: dict[str, Any],
        key: str,
        secret: str,
    ) -> dict[str, Any]:
        url = f"{PODCAST_INDEX_BASE}{endpoint}?{urllib.parse.urlencode(params)}"
        try:
            payload = self._fetch_json(
                source, url, headers=self._pi_headers(key, secret)
            )
        except PodcastError as exc:
            if exc.status in (401, 403):
                raise PodcastError(
                    f"{source}: Podcast Index rejected the credentials "
                    f"(HTTP {exc.status}); check {KEY_SETTING} and "
                    f"{SECRET_SETTING}.",
                    reason="auth",
                    status=exc.status,
                ) from exc
            raise
        if not isinstance(payload, dict):
            raise PodcastError(
                f"{source}: unexpected response format",
                reason="bad_upstream_response",
            )
        if payload.get("status") in (False, "false", 0, "0"):
            detail = _clean(payload.get("description")) or "unknown error"
            raise PodcastError(
                f"{source}: Podcast Index returned failure status: {detail[:200]}",
                reason="bad_upstream_response",
            )
        return payload

    def _podcastindex_search(
        self, query: str, limit: int, key: str, secret: str
    ) -> list[dict[str, Any]]:
        payload = self._pi_get(
            "podcast index search",
            "/search/byterm",
            {"q": query, "max": limit},
            key,
            secret,
        )
        feeds = payload.get("feeds")
        if not isinstance(feeds, list):
            raise PodcastError(
                "podcast index search: response did not include a feeds list",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        for row in feeds:
            item = normalize_podcast_index_feed(row)
            if item is not None:
                results.append(item)
        return results

    # -- search ---------------------------------------------------------------

    def search(self, query: Any, limit: Any = None) -> dict[str, Any]:
        text = _clean(query)
        if not text:
            raise PodcastError("Search query must not be empty.", reason="invalid_query")
        if len(text) > MAX_QUERY_CHARS:
            raise PodcastError(
                f"Search query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        count = self._resolve_limit(
            limit, self._default_limit("default_search_limit")
        )
        key, secret, _source = self._credentials()
        pi_configured = bool(key and secret)
        apple_results: list[dict[str, Any]] = []
        pi_results: list[dict[str, Any]] = []
        notes: list[str] = []
        apple_error: PodcastError | None = None
        pi_error: PodcastError | None = None
        apple_ok = False
        pi_used = False
        try:
            apple_results = self._itunes_search(text, count)
            apple_ok = True
        except PodcastError as exc:
            apple_error = exc
        if pi_configured:
            try:
                pi_results = self._podcastindex_search(text, count, key, secret)
                pi_used = True
            except PodcastError as exc:
                pi_error = exc
                notes.append(f"Podcast Index search skipped: {exc}")
        else:
            notes.append(
                "Podcast Index is not configured; searching Apple only. Set "
                f"{KEY_SETTING} and {SECRET_SETTING} (or {KEY_ENV} and "
                f"{SECRET_ENV}) to merge Podcast Index results."
            )
        if not apple_ok and not pi_used:
            assert apple_error is not None
            raise apple_error
        if not apple_ok and pi_used:
            notes.append(
                f"Apple iTunes search failed ({apple_error}); showing Podcast "
                "Index results only."
            )
        results = merge_search_results(apple_results, pi_results, limit=count)
        providers: dict[str, Any] = {
            "apple": {
                "used": apple_ok,
                "count": len(apple_results) if apple_ok else 0,
            },
            "podcast_index": {
                "configured": pi_configured,
                "used": pi_used,
                "count": len(pi_results) if pi_used else 0,
            },
        }
        if apple_error is not None:
            providers["apple"]["error"] = str(apple_error)
        if pi_error is not None:
            providers["podcast_index"]["error"] = str(pi_error)
        attribution_parts: list[str] = []
        if apple_ok:
            attribution_parts.append(
                "Apple Podcasts Search API (iTunes Search API) — "
                f"{APPLE_TERMS_URL}"
            )
        if pi_used:
            attribution_parts.append("Podcast Index — https://podcastindex.org")
        return {
            "ok": True,
            "query": text,
            "limit": count,
            "count": len(results),
            "results": results,
            "providers": providers,
            "attribution": "; ".join(attribution_parts),
            "terms_urls": {
                "apple_itunes_search_api": APPLE_TERMS_URL,
                "podcast_index_tos": PODCAST_INDEX_TOS_URL,
            },
            "notes": notes,
        }

    # -- episodes -------------------------------------------------------------

    def _fetch_feed(self, url: str) -> bytes:
        try:
            return self._fetch_raw(
                "feed",
                url,
                {
                    "Accept": (
                        "application/rss+xml, application/xml;q=0.9, "
                        "text/xml;q=0.8, */*;q=0.1"
                    )
                },
                max_bytes=MAX_FEED_BYTES,
            )
        except PodcastError as exc:
            if exc.status == 404:
                raise PodcastError(
                    "Feed was not found (HTTP 404); the URL may be stale or removed.",
                    reason="not_found",
                    status=404,
                ) from exc
            if exc.status in (401, 403):
                raise PodcastError(
                    f"Feed is not public (HTTP {exc.status}); it may be private, "
                    "restricted or require authentication.",
                    reason="http",
                    status=exc.status,
                ) from exc
            if exc.reason == "too_large":
                raise PodcastError(
                    f"Feed is too large (limit {MAX_FEED_BYTES} bytes).",
                    reason="too_large",
                ) from exc
            raise

    def episodes(
        self, feed_url: Any = None, podcast_id: Any = None, limit: Any = None
    ) -> dict[str, Any]:
        count = self._resolve_limit(
            limit, self._default_limit("default_episodes_limit")
        )
        feed = _clean(feed_url)
        pid = _clean(podcast_id)
        if feed and pid:
            raise PodcastError(
                "Provide either feed_url or podcast_id, not both.",
                reason="invalid_arguments",
            )
        if not feed and not pid:
            raise PodcastError(
                "Provide feed_url (from podcast_search) or a numeric Apple "
                "podcast_id.",
                reason="invalid_arguments",
            )
        if pid:
            if not re.fullmatch(r"[0-9]{1,20}", pid):
                raise PodcastError(
                    "podcast_id must be a numeric Apple Podcasts collection id.",
                    reason="invalid_id",
                )
            feed = self._itunes_lookup_feed(pid)
            resolved_via = "apple_lookup"
        else:
            resolved_via = "feed_url"
        url = validate_feed_url(feed)
        body = self._fetch_feed(url)
        parsed = parse_rss_feed(body, url, count)
        return {
            "ok": True,
            "feed_url": url,
            "podcast_title": parsed["podcast_title"],
            "count": parsed["count"],
            "limit": count,
            "total_items": parsed["total_items"],
            "skipped_items": parsed["skipped_items"],
            "episodes": parsed["episodes"],
            "resolved_via": resolved_via,
            "attribution": (
                "Episode data from the publisher's RSS feed; discovery metadata "
                "from Apple Podcasts Search API and/or Podcast Index."
            ),
            "notes": [
                "Audio and episode links are metadata only; nothing is downloaded or played.",
                "Feeds may be private, rate-limited or removed; HTTP 401/403/404 responses are returned as errors.",
            ],
        }

    # -- trending -------------------------------------------------------------

    def trending(self, limit: Any = None) -> dict[str, Any]:
        count = self._resolve_limit(
            limit, self._default_limit("default_trending_limit")
        )
        key, secret, source = self._credentials()
        if not (key and secret):
            if source == "partial":
                detail = (
                    "Podcast Index credentials are incomplete — both "
                    f"{KEY_SETTING} and {SECRET_SETTING} are required."
                )
            else:
                detail = (
                    "Podcast Index is not configured. podcast_trending requires "
                    "both a free API key and secret."
                )
            raise PodcastError(
                f"{detail} Set {KEY_SETTING} and {SECRET_SETTING} in plugin "
                f"settings, or {KEY_ENV} and {SECRET_ENV} in the environment "
                f"(register at {PODCAST_INDEX_SIGNUP_URL}). podcast_search and "
                "podcast_episodes still work keylessly via Apple.",
                reason="missing_key",
            )
        payload = self._pi_get(
            "podcast index trending",
            "/podcasts/trending",
            {"max": count},
            key,
            secret,
        )
        feeds = payload.get("feeds")
        if not isinstance(feeds, list):
            raise PodcastError(
                "podcast index trending: response did not include a feeds list",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        for row in feeds:
            item = normalize_podcast_index_feed(row, include_trend=True)
            if item is not None:
                results.append(item)
        results = results[:count]
        return {
            "ok": True,
            "source": "podcastindex",
            "limit": count,
            "count": len(results),
            "results": results,
            "attribution": "Podcast Index — https://podcastindex.org",
            "terms_url": PODCAST_INDEX_TOS_URL,
            "notes": [
                "Trending feeds come from Podcast Index and require configured API credentials.",
                "Trend scores and rankings can change between requests.",
            ],
        }
