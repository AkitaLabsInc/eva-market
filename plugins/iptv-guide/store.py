"""IPTV-org live TV directory store for the iptv-guide plugin.

Sources (keyless public data, verified 2027-01-02):
- https://iptv-org.github.io/api/countries.json   (~19 KB, 250 countries)
- https://iptv-org.github.io/api/categories.json  (~2.9 KB, 31 categories)
- https://iptv-org.github.io/iptv/index.m3u       (~2.5 MB, 11,137 entries)
- https://iptv-org.github.io/iptv/countries/{cc}.m3u (per-country playlists;
  us ~347 KB, ca ~63 KB, uk ~76 KB; IPTV-org uses UK, not ISO GB)

The much larger channels.json (~7.9 MB) and streams.json (~3.8 MB) API dumps are
deliberately not downloaded: the M3U playlists already carry channel id, name,
logo, categories, quality, labels and stream URL per entry.

Parsed metadata and playlists are cached as JSON under the plugin data directory:
meta.json, global.json, playlists/<CC>.json and manifest.json. Cache entries are
reused while younger than cache_ttl_hours (default 24). If a refresh fails, a
stale cached copy is used with a warning when one exists.

Production HTTP uses stdlib urllib only: fixed HTTPS URLs, explicit timeout,
bounded response size and a descriptive User-Agent. Stream URLs are validated as
http/https and returned as links only; the plugin never fetches or proxies video.
No telemetry, no subprocesses, no extra dependencies.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

PLUGIN = "iptv-guide"
VERSION = "0.1.0"

USER_AGENT = "EvaIptvGuide/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
ALLOWED_HOST = "iptv-org.github.io"
API_BASE = f"https://{ALLOWED_HOST}/api"
PLAYLIST_BASE = f"https://{ALLOWED_HOST}/iptv"
COUNTRIES_URL = f"{API_BASE}/countries.json"
CATEGORIES_URL = f"{API_BASE}/categories.json"
GLOBAL_PLAYLIST_URL = f"{PLAYLIST_BASE}/index.m3u"
COUNTRY_PLAYLIST_URL = f"{PLAYLIST_BASE}/countries/{{code}}.m3u"

MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_URL_LENGTH = 8192
MAX_LOGO_LENGTH = 4096
MAX_QUERY_LENGTH = 120
MAX_NAME_LENGTH = 200
MAX_CHANNEL_ID_LENGTH = 220
MAX_HEADER_LENGTH = 500

DEFAULT_SEARCH_LIMIT = 20
MAX_SEARCH_LIMIT = 50
DEFAULT_COUNTRIES_LIMIT = 100
MAX_COUNTRIES_LIMIT = 250

DEFAULTS: dict[str, Any] = {
    "cache_ttl_hours": 24,
    "request_timeout_seconds": 20,
    "max_results": 50,
    "include_adult": False,
}
COUNTRY_ALIASES = {"GB": "UK"}

DISCLAIMER = (
    "IPTV-org only indexes publicly available stream links contributed by the "
    "community. The plugin never fetches, proxies, validates or plays video streams; "
    "links may be unofficial, geo-restricted, offline, low quality or change without "
    "notice. Respect broadcaster rights, terms of service and local law; do not "
    "redistribute or rebroadcast content."
)

STATUS_NOTES = [
    "No network request is made by iptv_status; cache state is read from the plugin data directory.",
    "Metadata (countries.json + categories.json, ~22 KB) is cached in meta.json; the global "
    "index.m3u (~2.5 MB) is cached in global.json only when a search without a country needs it; "
    "per-country playlists are cached in playlists/<CC>.json.",
    "Cache entries older than cache_ttl_hours are refreshed on the next call; if a refresh fails, "
    "a stale cached copy is returned with a warning.",
    "Stream URLs are returned as links only; the plugin never fetches, proxies or plays video.",
    "IPTV-org only indexes publicly available streams; many are unofficial, geo-restricted, offline "
    "or low quality. Respect broadcaster rights, terms of service and local law; do not redistribute content.",
    "Adult (xxx) entries are filtered from results unless include_adult is true or category=xxx is requested.",
]

_ATTR_RE = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*"([^"]*)"')
_FLAG_RE = re.compile(r"\s*\[([^\]]*)\]\s*$")
_QUALITY_RE = re.compile(r"\s*\((\d{3,4}[pi]|4K|8K)\)\s*$", re.IGNORECASE)
_CHANNEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
_CATEGORY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

Fetcher = Callable[[str, float], Any]


class GuideError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def iso_utc(ts: Any) -> str | None:
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _valid_http_url(value: Any, *, max_length: int = MAX_URL_LENGTH) -> str | None:
    """Return a trimmed http/https URL, or None when unusable (never fetch it)."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url or len(url) > max_length:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc or not hostname:
        return None
    return url


def _country_from_id(channel_id: str | None) -> str | None:
    if not channel_id or "." not in channel_id:
        return None
    suffix = channel_id.rsplit(".", 1)[1].upper()
    if len(suffix) == 2 and suffix.isalpha():
        return suffix
    return None


def _strip_suffixes(raw_name: str) -> tuple[str, str | None, list[str]]:
    """Split trailing [labels] and (quality) from an M3U display name."""
    name = raw_name.strip()
    labels: list[str] = []
    quality: str | None = None
    changed = True
    while changed and name:
        changed = False
        flag = _FLAG_RE.search(name)
        if flag:
            group_labels: list[str] = []
            for part in flag.group(1).split(";"):
                label = " ".join(part.split())
                if label and label not in group_labels and label not in labels:
                    group_labels.append(label)
            labels = group_labels + labels
            name = name[: flag.start()].rstrip()
            changed = True
            continue
        match = _QUALITY_RE.search(name)
        if match and quality is None:
            quality = match.group(1)
            name = name[: match.start()].rstrip()
            changed = True
    return (name or raw_name.strip()), quality, labels


def _parse_extinf(line: str) -> tuple[dict[str, str], str]:
    attrs: dict[str, str] = {}
    last_end: int | None = None
    for match in _ATTR_RE.finditer(line):
        attrs[match.group(1).lower()] = match.group(2).strip()
        last_end = match.end()
    if last_end is not None:
        comma = line.find(",", last_end)
        display = line[comma + 1 :].strip() if comma != -1 else ""
    else:
        comma = line.find(",")
        display = line[comma + 1 :].strip() if comma != -1 else ""
    return attrs, display


def parse_m3u(text: str, *, default_country: str | None = None) -> tuple[list[dict[str, Any]], int]:
    """Parse an IPTV-org M3U playlist into normalized stream entries.

    Handles quoted attributes in any order, ``#EXTVLCOPT`` user-agent/referrer
    lines, trailing ``[Geo-blocked]``/``[Not 24/7]`` labels, ``(720p)`` quality
    suffixes, semicolon group titles and BOM/CRLF. Only http/https stream URLs and
    logos are kept; other schemes (rtmp, srt, ...) and entries without a usable
    URL are skipped and counted.
    """
    if not isinstance(text, str):
        raise GuideError("Playlist payload is not text.", reason="invalid_response")
    entries: list[dict[str, Any]] = []
    skipped = 0
    pending: dict[str, Any] | None = None
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            if pending is not None:
                skipped += 1
            attrs, display = _parse_extinf(line)
            name, quality, labels = _strip_suffixes(display)
            pending = {"attrs": attrs, "name": name, "quality": quality, "labels": labels}
            continue
        if line.startswith("#"):
            if pending is not None and line.upper().startswith("#EXTVLCOPT:"):
                option = line.split(":", 1)[1].strip()
                if "=" in option:
                    key, value = option.split("=", 1)
                    key = key.strip().lower()
                    value = value.strip()
                    if key == "http-user-agent" and value:
                        pending["attrs"]["http-user-agent"] = value[:MAX_HEADER_LENGTH]
                    elif key == "http-referrer" and value:
                        pending["attrs"]["http-referrer"] = value[:MAX_HEADER_LENGTH]
            continue
        if pending is None:
            continue
        url = _valid_http_url(line)
        if not url:
            skipped += 1
            pending = None
            continue
        attrs = pending["attrs"]
        tvg_id: str | None = (attrs.get("tvg-id") or "").strip() or None
        channel_id: str | None = None
        feed: str | None = None
        if tvg_id:
            if "@" in tvg_id:
                base, feed_value = tvg_id.split("@", 1)
                base = base.strip()
                feed = feed_value.strip() or None
            else:
                base = tvg_id.strip()
            if base and _CHANNEL_ID_RE.fullmatch(base):
                channel_id = base
            else:
                tvg_id = None
        name = pending["name"] or channel_id or "Unnamed channel"
        categories: list[str] = []
        for part in (attrs.get("group-title") or "").split(";"):
            category = part.strip().lower()
            if category and category != "undefined" and category not in categories:
                categories.append(category)
        entry: dict[str, Any] = {
            "channel_id": channel_id,
            "tvg_id": tvg_id,
            "name": name,
            "feed": feed,
            "country": default_country or _country_from_id(channel_id),
            "categories": categories,
            "stream_url": url,
            "quality": pending["quality"],
            "labels": pending["labels"],
        }
        logo = _valid_http_url(attrs.get("tvg-logo"), max_length=MAX_LOGO_LENGTH)
        if logo:
            entry["logo"] = logo
        user_agent = (attrs.get("http-user-agent") or "").strip()[:MAX_HEADER_LENGTH]
        referrer = (attrs.get("http-referrer") or "").strip()[:MAX_HEADER_LENGTH]
        if user_agent:
            entry["http_user_agent"] = user_agent
        if referrer:
            entry["http_referrer"] = referrer
        entries.append(entry)
        pending = None
    if pending is not None:
        skipped += 1
    return entries, skipped


def fetch_url(url: str, timeout: float = 20.0, *, max_bytes: int = MAX_BODY_BYTES) -> bytes:
    """Fetch a fixed IPTV-org HTTPS URL with a timeout, size cap and User-Agent."""
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise GuideError("Invalid IPTV-org URL.", reason="blocked_url") from exc
    if parts.scheme != "https" or parts.hostname != ALLOWED_HOST:
        raise GuideError(
            "Refusing to fetch a URL outside https://iptv-org.github.io/.", reason="blocked_url"
        )
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json, application/vnd.apple.mpegurl, text/plain, */*",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            status = getattr(response, "status", None) or getattr(response, "code", None)
            if status is not None and int(status) != 200:
                raise GuideError(
                    f"IPTV-org returned HTTP {status} for {url}.",
                    reason="http_error",
                    status=int(status),
                )
            body = response.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        raise GuideError(
            f"IPTV-org returned HTTP {exc.code} for {url}.",
            reason="http_error",
            status=int(exc.code),
        ) from exc
    except GuideError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
        raise GuideError(f"Could not reach IPTV-org: {exc}", reason="network_error") from exc
    if len(body) > max_bytes:
        raise GuideError(
            f"IPTV-org response exceeded {max_bytes} bytes.", reason="response_too_large"
        )
    return body


def _normalise_countries(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip().upper()
        name = _clean_text(item.get("name"))
        if len(code) != 2 or not code.isalpha() or not name or code in seen:
            continue
        seen.add(code)
        languages_raw = item.get("languages")
        languages = (
            [str(lang).strip() for lang in languages_raw if isinstance(lang, str) and lang.strip()]
            if isinstance(languages_raw, list)
            else []
        )
        flag = item.get("flag")
        out.append(
            {
                "code": code,
                "name": name,
                "flag": flag.strip() if isinstance(flag, str) and flag.strip() else None,
                "languages": languages,
            }
        )
    return out


def _normalise_categories(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip().lower()
        if not cid or cid in seen:
            continue
        seen.add(cid)
        out.append(
            {
                "id": cid,
                "name": _clean_text(item.get("name")) or cid,
                "description": _clean_text(item.get("description")),
            }
        )
    return out


def _country_index(meta: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("code")).upper(): item
        for item in meta.get("countries", [])
        if isinstance(item, dict) and item.get("code")
    }


def _category_ids(meta: dict[str, Any]) -> set[str]:
    return {
        str(item.get("id")).lower()
        for item in meta.get("categories", [])
        if isinstance(item, dict) and item.get("id")
    }


def _entry_matches(entry: dict[str, Any], query_lower: str) -> bool:
    haystack = f"{entry.get('name') or ''} {entry.get('channel_id') or ''}".lower()
    return all(token in haystack for token in query_lower.split())


def _group_key(entry: dict[str, Any]) -> tuple[str, ...]:
    channel_id = entry.get("channel_id")
    if channel_id:
        return ("id", str(channel_id))
    return ("name", str(entry.get("name") or "").lower(), str(entry.get("country") or ""))


def _relevance_key(row: dict[str, Any], query: str | None) -> tuple[Any, ...]:
    name = str(row.get("name") or "").lower()
    channel_id = str(row.get("channel_id") or "").lower()
    score = 0
    if query:
        q = query.lower()
        if name == q:
            score = 0
        elif name.startswith(q):
            score = 1
        elif q in name:
            score = 2
        elif q in channel_id:
            score = 3
        else:
            score = 4
    return (score, name, channel_id, str(row.get("country") or ""), str(row.get("stream_url") or ""))


def _entry_relevance_key(entry: dict[str, Any], query: str | None) -> tuple[Any, ...]:
    name = str(entry.get("name") or "").lower()
    channel_id = str(entry.get("channel_id") or "").lower()
    score = 0
    if query:
        q = query.lower()
        if name == q:
            score = 0
        elif name.startswith(q):
            score = 1
        elif q in name:
            score = 2
        elif q in channel_id:
            score = 3
        else:
            score = 4
    return (
        score,
        name,
        channel_id,
        str(entry.get("feed") or "").lower(),
        str(entry.get("stream_url") or ""),
    )


def _entry_notes(entry: dict[str, Any], *, detailed: bool = False) -> list[str]:
    notes = list(entry.get("labels") or [])
    if entry.get("http_user_agent") or entry.get("http_referrer"):
        if detailed:
            notes.append("this entry lists custom HTTP headers (see http_user_agent / http_referrer)")
        else:
            notes.append("custom HTTP headers may be needed (see iptv_channel or iptv_streams)")
    return notes


def _row(entry: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    categories = list(entry.get("categories") or [])
    country = entry.get("country")
    return {
        "channel_id": entry.get("channel_id"),
        "name": entry.get("name"),
        "country": country,
        "country_name": names.get(str(country)) if country else None,
        "category": categories[0] if categories else None,
        "categories": categories,
        "language": None,
        "logo": entry.get("logo"),
        "stream_url": entry.get("stream_url"),
        "quality": entry.get("quality"),
        "feed": entry.get("feed"),
        "source": "IPTV-org",
        "source_notes": _entry_notes(entry),
    }


def _stream_row(entry: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    categories = list(entry.get("categories") or [])
    country = entry.get("country")
    row: dict[str, Any] = {
        "channel_id": entry.get("channel_id"),
        "tvg_id": entry.get("tvg_id"),
        "name": entry.get("name"),
        "country": country,
        "country_name": names.get(str(country)) if country else None,
        "category": categories[0] if categories else None,
        "categories": categories,
        "language": None,
        "logo": entry.get("logo"),
        "stream_url": entry.get("stream_url"),
        "quality": entry.get("quality"),
        "feed": entry.get("feed"),
        "source": "IPTV-org",
        "source_notes": _entry_notes(entry),
    }
    if entry.get("http_user_agent"):
        row["http_user_agent"] = entry["http_user_agent"]
    if entry.get("http_referrer"):
        row["http_referrer"] = entry["http_referrer"]
    return row


def _detail_stream_row(entry: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {
        "tvg_id": entry.get("tvg_id"),
        "feed": entry.get("feed"),
        "quality": entry.get("quality"),
        "stream_url": entry.get("stream_url"),
        "source_notes": _entry_notes(entry, detailed=True),
    }
    if entry.get("http_user_agent"):
        row["http_user_agent"] = entry["http_user_agent"]
    if entry.get("http_referrer"):
        row["http_referrer"] = entry["http_referrer"]
    return row


def _match_channel_entries(
    entries: list[dict[str, Any]], base: str, feed_hint: str | None
) -> list[dict[str, Any]]:
    base_lower = base.lower()
    feed_lower = feed_hint.lower() if feed_hint else None
    out: list[dict[str, Any]] = []
    for entry in entries:
        cid = str(entry.get("channel_id") or "").lower()
        if cid != base_lower:
            continue
        if feed_lower is not None and str(entry.get("feed") or "").lower() != feed_lower:
            continue
        out.append(entry)
    return out


class GuideStore:
    """IPTV-org directory access with a JSON file cache under the plugin data dir."""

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
        data_dir = getattr(services, "data_dir", None)
        if not data_dir:
            home = getattr(services, "profile_home", None) or (Path.home() / ".hermes")
            data_dir = Path(home) / "plugin-data" / PLUGIN
        self.data_dir = Path(data_dir)
        self.playlists_dir = self.data_dir / "playlists"
        self.manifest_path = self.data_dir / "manifest.json"
        for directory in (self.data_dir, self.playlists_dir):
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError:
                # A read-only data dir should still allow fresh reads from the network.
                pass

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

    def _int_setting(self, key: str, low: int, high: int, default: int) -> int:
        value = self._settings.get(key, default)
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = default
        return max(low, min(number, high))

    def _bool_setting(self, key: str, default: bool = False) -> bool:
        value = self._settings.get(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        if value is None:
            return default
        return bool(value)

    def ttl_hours(self) -> int:
        return self._int_setting("cache_ttl_hours", 1, 720, 24)

    def _ttl_seconds(self) -> int:
        return self.ttl_hours() * 3600

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 1, 120, 20))

    def _max_results(self) -> int:
        return self._int_setting("max_results", 1, MAX_SEARCH_LIMIT, 50)

    def _include_adult(self) -> bool:
        return self._bool_setting("include_adult", False)

    # -- clock and cache primitives ------------------------------------------

    def _now(self) -> float:
        return float(self._clock())

    def _age(self, fetched_at: Any) -> float | None:
        if not isinstance(fetched_at, (int, float)) or isinstance(fetched_at, bool):
            return None
        return max(0.0, self._now() - float(fetched_at))

    def _fresh(self, fetched_at: Any) -> bool:
        age = self._age(fetched_at)
        if age is None:
            return False
        return age < self._ttl_seconds()

    def _meta_path(self) -> Path:
        return self.data_dir / "meta.json"

    def _global_path(self) -> Path:
        return self.data_dir / "global.json"

    def _playlist_path(self, scope: str) -> Path:
        if scope == "GLOBAL":
            return self._global_path()
        return self.playlists_dir / f"{scope}.json"

    def _read_json_file(self, path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _atomic_write(self, path: Path, payload: dict[str, Any]) -> bool:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
            )
            os.replace(tmp, path)
            return True
        except (OSError, TypeError, ValueError):
            try:
                tmp.unlink()
            except OSError:
                pass
            return False

    def _read_manifest(self) -> dict[str, Any]:
        return self._read_json_file(self.manifest_path) or {}

    def _remember(self, kind: str, key: str | None, info: dict[str, Any]) -> bool:
        manifest = self._read_manifest()
        if key is None:
            manifest[kind] = info
        else:
            bucket = manifest.get(kind)
            if not isinstance(bucket, dict):
                bucket = {}
            bucket[key] = info
            manifest[kind] = bucket
        return self._atomic_write(self.manifest_path, manifest)

    def _cache_state(
        self, payload: dict[str, Any], state: str, warning: str | None = None
    ) -> dict[str, Any]:
        fetched_at = payload.get("fetched_at")
        age = self._age(fetched_at)
        info: dict[str, Any] = {
            "state": state,
            "fetched_at": iso_utc(fetched_at),
            "age_seconds": int(age) if age is not None else None,
            "age_hours": round(age / 3600.0, 2) if age is not None else None,
            "fresh": self._fresh(fetched_at),
            "stale_fallback": state == "stale_fallback",
            "scope": payload.get("scope"),
            "source_url": payload.get("source_url"),
        }
        if warning:
            info["warning"] = warning
        return info

    # -- fetching -------------------------------------------------------------

    def _fetch_bytes(self, url: str) -> bytes:
        fetcher = self._fetcher or fetch_url
        try:
            data = fetcher(url, self._timeout())
        except GuideError:
            raise
        except urllib.error.HTTPError as exc:
            raise GuideError(
                f"IPTV-org returned HTTP {exc.code} for {url}.",
                reason="http_error",
                status=int(exc.code),
            ) from exc
        except Exception as exc:  # noqa: BLE001 - fetcher boundary
            raise GuideError(
                f"Could not fetch {url}: {type(exc).__name__}: {exc}", reason="network_error"
            ) from exc
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not isinstance(data, (bytes, bytearray)):
            raise GuideError(f"Fetcher returned unexpected data for {url}.", reason="invalid_response")
        body = bytes(data)
        if len(body) > MAX_BODY_BYTES:
            raise GuideError(
                f"IPTV-org response exceeded {MAX_BODY_BYTES} bytes.", reason="response_too_large"
            )
        return body

    def _fetch_text(self, url: str) -> str:
        return self._fetch_bytes(url).decode("utf-8", errors="replace")

    def _fetch_json(self, url: str) -> Any:
        raw = self._fetch_bytes(url)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise GuideError(
                f"IPTV-org returned invalid JSON for {url}.", reason="invalid_response"
            ) from exc
        if not isinstance(data, (list, dict)):
            raise GuideError(
                f"IPTV-org returned unexpected JSON for {url}.", reason="invalid_response"
            )
        return data

    # -- metadata and playlist cache -----------------------------------------

    def _load_meta(self, *, refresh: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
        path = self._meta_path()
        cached = self._read_json_file(path)
        if cached is not None:
            valid = (
                cached.get("kind") == "meta"
                and isinstance(cached.get("countries"), list)
                and bool(cached.get("countries"))
                and isinstance(cached.get("categories"), list)
                and bool(cached.get("categories"))
                and self._age(cached.get("fetched_at")) is not None
            )
            if not valid:
                cached = None
            elif not refresh and self._fresh(cached.get("fetched_at")):
                return cached, self._cache_state(cached, "hit")
        try:
            countries = _normalise_countries(self._fetch_json(COUNTRIES_URL))
            categories = _normalise_categories(self._fetch_json(CATEGORIES_URL))
            if not countries or not categories:
                raise GuideError(
                    "IPTV-org metadata (countries/categories) was empty or malformed.",
                    reason="invalid_response",
                )
        except GuideError as exc:
            if cached is not None:
                return cached, self._cache_state(cached, "stale_fallback", warning=str(exc))
            raise
        payload: dict[str, Any] = {
            "kind": "meta",
            "fetched_at": self._now(),
            "source_urls": [COUNTRIES_URL, CATEGORIES_URL],
            "countries": countries,
            "categories": categories,
        }
        written = self._atomic_write(path, payload)
        if written:
            self._remember(
                "meta",
                None,
                {
                    "fetched_at": payload["fetched_at"],
                    "countries": len(countries),
                    "categories": len(categories),
                    "source_urls": payload["source_urls"],
                },
            )
        info = self._cache_state(payload, "refetched")
        if not written:
            info["warning"] = "Cache file could not be written; results are not cached."
        return payload, info

    def _valid_playlist_cache(self, cached: dict[str, Any] | None, scope: str) -> bool:
        return (
            isinstance(cached, dict)
            and cached.get("kind") == "playlist"
            and cached.get("scope") == scope
            and isinstance(cached.get("entries"), list)
            and self._age(cached.get("fetched_at")) is not None
        )

    def _load_playlist(
        self, scope: str, *, refresh: bool = False
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        path = self._playlist_path(scope)
        cached = self._read_json_file(path)
        if not self._valid_playlist_cache(cached, scope):
            cached = None
        elif not refresh and self._fresh(cached.get("fetched_at")):
            return cached, self._cache_state(cached, "hit")
        url = (
            GLOBAL_PLAYLIST_URL
            if scope == "GLOBAL"
            else COUNTRY_PLAYLIST_URL.format(code=scope.lower())
        )
        try:
            text = self._fetch_text(url)
            entries, skipped = parse_m3u(
                text, default_country=None if scope == "GLOBAL" else scope
            )
            stripped = text.lstrip("\ufeff \t\r\n")
            if not entries and "#EXTM3U" not in stripped and "#EXTINF" not in stripped:
                raise GuideError(
                    f"IPTV-org returned an unexpected playlist payload for {url}.",
                    reason="invalid_response",
                )
        except GuideError as exc:
            if (
                scope != "GLOBAL"
                and exc.reason == "http_error"
                and exc.status == 404
                and not (cached is not None and cached.get("entries") and not cached.get("not_found"))
            ):
                payload: dict[str, Any] = {
                    "kind": "playlist",
                    "scope": scope,
                    "country": scope,
                    "fetched_at": self._now(),
                    "source_url": url,
                    "not_found": True,
                    "entries": [],
                    "entry_count": 0,
                    "skipped": 0,
                }
                written = self._atomic_write(path, payload)
                if written:
                    self._remember(
                        "playlists",
                        scope,
                        {
                            "fetched_at": payload["fetched_at"],
                            "entries": 0,
                            "skipped": 0,
                            "not_found": True,
                            "source_url": url,
                            "scope": scope,
                        },
                    )
                info = self._cache_state(payload, "not_found")
                info["http_status"] = 404
                if not written:
                    info["warning"] = "Cache file could not be written; results are not cached."
                return payload, info
            if cached is not None:
                return cached, self._cache_state(cached, "stale_fallback", warning=str(exc))
            raise
        payload = {
            "kind": "playlist",
            "scope": scope,
            "country": None if scope == "GLOBAL" else scope,
            "fetched_at": self._now(),
            "source_url": url,
            "not_found": False,
            "entries": entries,
            "entry_count": len(entries),
            "skipped": skipped,
        }
        written = self._atomic_write(path, payload)
        summary = {
            "fetched_at": payload["fetched_at"],
            "entries": len(entries),
            "skipped": skipped,
            "not_found": False,
            "source_url": url,
            "scope": scope,
        }
        if written:
            if scope == "GLOBAL":
                self._remember("global", None, summary)
            else:
                self._remember("playlists", scope, summary)
        info = self._cache_state(payload, "refetched")
        info["entries"] = len(entries)
        info["skipped"] = skipped
        info["not_found"] = False
        if not written:
            info["warning"] = "Cache file could not be written; results are not cached."
        return payload, info

    # -- validation helpers ---------------------------------------------------

    def _normalise_query(self, raw: Any) -> str | None:
        text = _clean_text(raw)
        if not text:
            return None
        if len(text) > MAX_QUERY_LENGTH:
            raise GuideError(
                f"query is too long (max {MAX_QUERY_LENGTH} characters).", reason="invalid_query"
            )
        return text

    def _limit(self, value: Any, default: int, maximum: int) -> int:
        try:
            number = int(value) if value is not None else default
        except (TypeError, ValueError):
            number = default
        return max(1, min(number, maximum))

    def _country_code(self, raw: Any, meta: dict[str, Any]) -> str | None:
        text = _clean_text(raw)
        if not text:
            return None
        code = text.upper()
        code = COUNTRY_ALIASES.get(code, code)
        if len(code) != 2 or not code.isalpha():
            raise GuideError(
                f"Invalid country code '{text}'. Use a two-letter code such as US, CA or UK "
                "(GB is accepted for the UK); see iptv_countries.",
                reason="invalid_country",
            )
        if code not in _country_index(meta):
            raise GuideError(
                f"Unknown country code '{text}'. See iptv_countries for available codes.",
                reason="invalid_country",
            )
        return code

    def _category(self, raw: Any, meta: dict[str, Any]) -> str | None:
        text = _clean_text(raw)
        if not text:
            return None
        category = text.lower()
        known = _category_ids(meta)
        if not _CATEGORY_RE.fullmatch(category) or category not in known:
            valid = ", ".join(sorted(known))
            raise GuideError(
                f"Unknown category '{text}'. Valid categories: {valid}.", reason="invalid_category"
            )
        return category

    def _split_channel_ref(self, raw: Any) -> tuple[str | None, str | None]:
        text = _clean_text(raw)
        if not text:
            return None, None
        if len(text) > MAX_CHANNEL_ID_LENGTH:
            raise GuideError("channel_id is too long.", reason="invalid_query")
        if "@" in text:
            base, feed = text.split("@", 1)
            base = base.strip()
            feed = feed.strip() or None
        else:
            base, feed = text.strip(), None
        if not base or not _CHANNEL_ID_RE.fullmatch(base):
            raise GuideError(
                f"Invalid channel_id '{text}'. Use an IPTV-org id such as Fox.us or CBCNews.ca "
                "(find one with iptv_search).",
                reason="invalid_query",
            )
        return base, feed

    def _normalise_name(self, raw: Any) -> str | None:
        text = _clean_text(raw)
        if not text:
            return None
        if len(text) > MAX_NAME_LENGTH:
            raise GuideError(
                f"name is too long (max {MAX_NAME_LENGTH} characters).", reason="invalid_query"
            )
        return text

    # -- response notes -------------------------------------------------------

    def _response_notes(self, playlist: dict[str, Any], cache_info: dict[str, Any]) -> list[str]:
        notes: list[str] = []
        if playlist.get("not_found"):
            notes.append(
                f"IPTV-org publishes no M3U playlist for country {playlist.get('scope')} "
                "(HTTP 404); no channels are listed for it."
            )
        elif playlist.get("source_url"):
            notes.append(
                f"Source: {playlist.get('source_url')} — {playlist.get('entry_count', 0)} listed "
                f"stream entries parsed; {playlist.get('skipped', 0)} skipped (non-http(s) or malformed)."
            )
        if cache_info.get("stale_fallback"):
            notes.append(
                f"Refresh failed; showing cached data from {cache_info.get('fetched_at') or 'earlier'}. "
                f"{cache_info.get('warning') or ''}".strip()
            )
        notes.append("Language is not included in IPTV-org M3U playlists; language is null.")
        notes.append(
            "Stream links are returned only — the plugin never fetches or proxies video. IPTV-org "
            "indexes publicly available streams; many are unofficial, geo-restricted, offline or low quality."
        )
        notes.append(
            "Adult (xxx) entries are filtered unless include_adult is true or category=xxx is requested."
        )
        return notes

    # -- public tools ---------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Report sources, cache state/age, dataset counts and notes (no network)."""
        manifest = self._read_manifest()
        now = self._now()

        def state_for(info: Any, path: Path) -> dict[str, Any] | None:
            if not isinstance(info, dict):
                return None
            fetched_at = info.get("fetched_at")
            if not isinstance(fetched_at, (int, float)) or isinstance(fetched_at, bool):
                return None
            exists = path.exists()
            age = max(0.0, now - float(fetched_at))
            fresh = age < self._ttl_seconds()
            return {
                "present": exists,
                "fresh": fresh and exists,
                "state": ("fresh" if fresh else "stale") if exists else "missing",
                "fetched_at": iso_utc(fetched_at),
                "age_seconds": int(age),
                "age_hours": round(age / 3600.0, 2),
            }

        meta_info = manifest.get("meta") if isinstance(manifest.get("meta"), dict) else None
        if meta_info is None:
            meta_payload = self._read_json_file(self._meta_path())
            if meta_payload is not None:
                meta_info = {
                    "fetched_at": meta_payload.get("fetched_at"),
                    "countries": len(meta_payload.get("countries") or []),
                    "categories": len(meta_payload.get("categories") or []),
                }
        meta_state = state_for(meta_info, self._meta_path())
        if meta_state is not None:
            meta_state["countries"] = meta_info.get("countries")
            meta_state["categories"] = meta_info.get("categories")
        else:
            meta_state = {
                "present": False,
                "fresh": False,
                "state": "missing",
                "fetched_at": None,
                "age_seconds": None,
                "age_hours": None,
                "countries": None,
                "categories": None,
            }

        global_info = manifest.get("global") if isinstance(manifest.get("global"), dict) else None
        global_state = state_for(global_info, self._global_path())
        if global_state is not None:
            global_state["entries"] = global_info.get("entries")
            global_state["skipped"] = global_info.get("skipped")
        else:
            global_state = {
                "present": False,
                "fresh": False,
                "state": "missing",
                "fetched_at": None,
                "age_seconds": None,
                "age_hours": None,
                "entries": None,
                "skipped": None,
            }

        playlists_info = (
            manifest.get("playlists") if isinstance(manifest.get("playlists"), dict) else {}
        )
        items: list[dict[str, Any]] = []
        for code in sorted(playlists_info):
            info = playlists_info.get(code)
            if not isinstance(info, dict) or not self._playlist_path(code).exists():
                continue
            state = state_for(info, self._playlist_path(code))
            if state is None:
                continue
            item: dict[str, Any] = {
                "code": code,
                "entries": info.get("entries"),
                "skipped": info.get("skipped"),
                "not_found": bool(info.get("not_found")),
                "source_url": info.get("source_url"),
            }
            item.update(state)
            items.append(item)
        cached_count = len(items)
        fresh_count = sum(1 for item in items if item["fresh"])
        not_found_count = sum(1 for item in items if item.get("not_found"))
        cached_entries = sum(
            int(item.get("entries") or 0) for item in items if not item.get("not_found")
        )
        return {
            "ok": True,
            "plugin": PLUGIN,
            "version": VERSION,
            "directory": "IPTV-org",
            "homepage": "https://iptv-org.github.io/",
            "sources": {
                "countries": COUNTRIES_URL,
                "categories": CATEGORIES_URL,
                "global_playlist": GLOBAL_PLAYLIST_URL,
                "country_playlist": COUNTRY_PLAYLIST_URL,
                "not_downloaded": {
                    "channels_api": f"{API_BASE}/channels.json (~7.9 MB)",
                    "streams_api": f"{API_BASE}/streams.json (~3.8 MB)",
                },
            },
            "settings": {
                "cache_ttl_hours": self.ttl_hours(),
                "request_timeout_seconds": int(self._timeout()),
                "max_results": self._max_results(),
                "include_adult": self._include_adult(),
            },
            "cache": {
                "dir": str(self.data_dir),
                "ttl_hours": self.ttl_hours(),
                "metadata": meta_state,
                "global_playlist": global_state,
                "country_playlists": {
                    "cached": cached_count,
                    "fresh": fresh_count,
                    "not_found": not_found_count,
                    "total_entries": cached_entries,
                    "items": items,
                },
            },
            "dataset": {
                "countries": meta_state.get("countries"),
                "categories": meta_state.get("categories"),
                "global_entries": global_state.get("entries"),
                "cached_country_entries": cached_entries,
            },
            "notes": list(STATUS_NOTES),
            "disclaimer": DISCLAIMER,
        }

    def search(
        self,
        *,
        query: Any = None,
        country: Any = None,
        category: Any = None,
        limit: Any = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        max_results = self._max_results()
        limit_n = self._limit(limit, min(DEFAULT_SEARCH_LIMIT, max_results), max_results)
        query_norm = self._normalise_query(query)
        if not query_norm and not _clean_text(country) and not _clean_text(category):
            raise GuideError(
                "Provide at least one of query, country or category.", reason="invalid_query"
            )
        meta, _meta_info = self._load_meta(refresh=bool(refresh))
        country_code = self._country_code(country, meta)
        cat = self._category(category, meta)
        scope = country_code or "GLOBAL"
        playlist, cache_info = self._load_playlist(scope, refresh=bool(refresh))
        names = {c["code"]: c["name"] for c in meta.get("countries", [])}
        entries = playlist.get("entries") or []
        matched_entries: list[dict[str, Any]] = []
        if not playlist.get("not_found"):
            adult_allowed = self._include_adult() or cat == "xxx"
            query_lower = query_norm.lower() if query_norm else None
            for entry in entries:
                categories = entry.get("categories") or []
                if not adult_allowed and "xxx" in categories:
                    continue
                if cat and cat not in categories:
                    continue
                if query_lower and not _entry_matches(entry, query_lower):
                    continue
                matched_entries.append(entry)
        groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        order: list[tuple[str, ...]] = []
        for entry in matched_entries:
            key = _group_key(entry)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(entry)
        rows: list[dict[str, Any]] = []
        for key in order:
            members = groups[key]
            row = _row(members[0], names)
            row["stream_count"] = len(members)
            rows.append(row)
        rows.sort(key=lambda item: _relevance_key(item, query_norm))
        total = len(rows)
        page = rows[:limit_n]
        return {
            "ok": True,
            "source": "IPTV-org",
            "source_url": playlist.get("source_url"),
            "scope": "country" if country_code else "global",
            "query": query_norm,
            "country": country_code,
            "category": cat,
            "limit": limit_n,
            "matched": total,
            "streams_matched": len(matched_entries),
            "returned": len(page),
            "truncated": total > len(page),
            "results": page,
            "cache": cache_info,
            "notes": self._response_notes(playlist, cache_info),
            "disclaimer": DISCLAIMER,
        }

    def countries(self, *, limit: Any = None, refresh: bool = False) -> dict[str, Any]:
        limit_n = self._limit(limit, DEFAULT_COUNTRIES_LIMIT, MAX_COUNTRIES_LIMIT)
        meta, meta_info = self._load_meta(refresh=bool(refresh))
        manifest = self._read_manifest()
        cached_playlists = (
            manifest.get("playlists") if isinstance(manifest.get("playlists"), dict) else {}
        )
        rows: list[dict[str, Any]] = []
        for country in meta.get("countries", []):
            code = country["code"]
            info = cached_playlists.get(code)
            row: dict[str, Any] = {
                "code": code,
                "name": country.get("name"),
                "flag": country.get("flag"),
                "languages": list(country.get("languages") or []),
                "playlist_url": COUNTRY_PLAYLIST_URL.format(code=code.lower()),
                "cached": False,
                "channel_count": None,
                "playlist_not_found": False,
                "cache_age_hours": None,
            }
            if isinstance(info, dict) and self._playlist_path(code).exists():
                age = self._age(info.get("fetched_at"))
                row["cached"] = True
                row["channel_count"] = info.get("entries") if isinstance(info.get("entries"), int) else 0
                row["playlist_not_found"] = bool(info.get("not_found"))
                row["cache_age_hours"] = round(age / 3600.0, 2) if age is not None else None
            rows.append(row)
        rows.sort(key=lambda item: (str(item.get("name") or "").casefold(), str(item.get("code") or "")))
        total = len(rows)
        page = rows[:limit_n]
        return {
            "ok": True,
            "source": "IPTV-org",
            "total": total,
            "limit": limit_n,
            "returned": len(page),
            "truncated": total > len(page),
            "countries": page,
            "cache": meta_info,
            "notes": [
                "Countries and language codes come from IPTV-org's countries.json; language codes are IPTV-org codes (e.g. eng, fra, spa).",
                "IPTV-org publishes a country M3U playlist for countries with listed channels; a valid code with no playlist is reported as playlist_not_found after the first search.",
                "channel_count is shown for country playlists already cached on this host; other countries show null until searched.",
                "United Kingdom uses code UK in IPTV-org data; GB is accepted as an alias by search, channel and streams.",
                "The plugin never fetches or proxies video streams; links are returned as-is from IPTV-org.",
            ],
            "disclaimer": DISCLAIMER,
        }

    def _resolve_channel(
        self,
        base: str,
        feed_hint: str | None,
        country_code: str | None,
        meta: dict[str, Any],
        *,
        refresh: bool,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        scopes: list[str] = []
        if country_code:
            scopes.append(country_code)
        else:
            derived = _country_from_id(base)
            if derived and derived in _country_index(meta):
                scopes.append(derived)
        last_playlist: dict[str, Any] = {}
        last_cache: dict[str, Any] = {}
        saw_not_found = False
        feeds_seen: set[str] = set()

        def check(entries: list[dict[str, Any]], base_id: str) -> list[dict[str, Any]] | None:
            found = _match_channel_entries(entries, base_id, feed_hint)
            if found:
                return found
            if feed_hint is not None:
                for entry in _match_channel_entries(entries, base_id, None):
                    if entry.get("feed"):
                        feeds_seen.add(str(entry["feed"]))
            return None

        for scope in scopes:
            playlist, cache_info = self._load_playlist(scope, refresh=refresh)
            last_playlist, last_cache = playlist, cache_info
            if playlist.get("not_found"):
                saw_not_found = True
                continue
            entries = playlist.get("entries") or []
            found = check(entries, base)
            if found:
                return found, playlist, cache_info
        if not country_code:
            playlist, cache_info = self._load_playlist("GLOBAL", refresh=refresh)
            last_playlist, last_cache = playlist, cache_info
            entries = playlist.get("entries") or []
            found = check(entries, base)
            if found:
                return found, playlist, cache_info
        if feed_hint is not None and feeds_seen:
            raise GuideError(
                f"Channel '{base}' has no feed '{feed_hint}'. Available feeds: "
                f"{', '.join(sorted(feeds_seen))}.",
                reason="not_found",
            )
        country_note = f" in country {country_code}" if country_code else ""
        if saw_not_found:
            country_note += " (IPTV-org publishes no playlist for the checked country)"
        raise GuideError(
            f"No IPTV-org channel matches id '{base}'{country_note}. Use iptv_search to find channel ids.",
            reason="not_found",
        )

    def channel(
        self,
        *,
        channel_id: Any = None,
        name: Any = None,
        country: Any = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        base, feed_hint = self._split_channel_ref(channel_id)
        name_norm = self._normalise_name(name)
        if not base and not name_norm:
            raise GuideError("Provide channel_id or name.", reason="invalid_query")
        meta, _meta_info = self._load_meta(refresh=bool(refresh))
        country_code = self._country_code(country, meta)
        names = {c["code"]: c["name"] for c in meta.get("countries", [])}
        other_matches: list[str] = []
        if base:
            entries, playlist, cache_info = self._resolve_channel(
                base, feed_hint, country_code, meta, refresh=bool(refresh)
            )
            if not self._include_adult() and any(
                "xxx" in (entry.get("categories") or []) for entry in entries
            ):
                raise GuideError(
                    f"Channel '{base}' is tagged xxx (adult). Set include_adult=true to include "
                    "adult entries.",
                    reason="adult_filtered",
                )
        else:
            scope = country_code or "GLOBAL"
            playlist, cache_info = self._load_playlist(scope, refresh=bool(refresh))
            entries_all = playlist.get("entries") or []
            name_lower = name_norm.lower()
            matches = [
                entry
                for entry in entries_all
                if str(entry.get("name") or "").strip().lower() == name_lower
            ]
            if not matches:
                if playlist.get("not_found"):
                    raise GuideError(
                        f"No IPTV-org channel named '{name_norm}' was found: IPTV-org publishes "
                        f"no playlist for country {scope} (HTTP 404).",
                        reason="not_found",
                    )
                raise GuideError(
                    f"No IPTV-org channel named exactly '{name_norm}' was found. Use iptv_search "
                    "to find the channel or its id.",
                    reason="not_found",
                )
            groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
            order: list[tuple[str, ...]] = []
            for entry in matches:
                key = _group_key(entry)
                if key not in groups:
                    groups[key] = []
                    order.append(key)
                groups[key].append(entry)
            allowed: list[tuple[str, ...]] = []
            for key in order:
                members = groups[key]
                if not self._include_adult() and any(
                    "xxx" in (item.get("categories") or []) for item in members
                ):
                    continue
                allowed.append(key)
            if not allowed:
                raise GuideError(
                    f"Channel '{name_norm}' is tagged xxx (adult). Set include_adult=true to "
                    "include adult entries.",
                    reason="adult_filtered",
                )
            chosen = allowed[0]
            entries = groups[chosen]
            chosen_id = entries[0].get("channel_id")
            if chosen_id:
                expanded = [
                    entry
                    for entry in entries_all
                    if entry.get("channel_id") == chosen_id
                    and (
                        self._include_adult()
                        or "xxx" not in (entry.get("categories") or [])
                    )
                ]
                if expanded:
                    entries = expanded
            for key in allowed[1:]:
                other_id = groups[key][0].get("channel_id")
                if other_id and other_id not in other_matches:
                    other_matches.append(other_id)
            base = entries[0].get("channel_id")
        first = entries[0]
        categories: list[str] = []
        for entry in entries:
            for category in entry.get("categories") or []:
                if category not in categories:
                    categories.append(category)
        logo = next((entry.get("logo") for entry in entries if entry.get("logo")), None)
        resolved_country = first.get("country") or country_code
        streams = [_detail_stream_row(entry) for entry in entries]
        result: dict[str, Any] = {
            "ok": True,
            "source": "IPTV-org",
            "source_url": playlist.get("source_url"),
            "channel_id": base or first.get("channel_id"),
            "name": first.get("name"),
            "country": resolved_country,
            "country_name": names.get(str(resolved_country)) if resolved_country else None,
            "category": categories[0] if categories else None,
            "categories": categories,
            "language": None,
            "logo": logo,
            "is_nsfw": "xxx" in categories,
            "stream_count": len(streams),
            "streams": streams,
            "cache": cache_info,
            "notes": self._response_notes(playlist, cache_info),
            "disclaimer": DISCLAIMER,
        }
        if other_matches:
            result["other_matches"] = other_matches
        return result

    def streams(
        self,
        *,
        channel_id: Any = None,
        query: Any = None,
        country: Any = None,
        category: Any = None,
        limit: Any = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        max_results = self._max_results()
        limit_n = self._limit(limit, min(DEFAULT_SEARCH_LIMIT, max_results), max_results)
        base, feed_hint = self._split_channel_ref(channel_id)
        query_norm = self._normalise_query(query)
        if not base and not query_norm:
            raise GuideError("Provide channel_id or query.", reason="invalid_query")
        meta, _meta_info = self._load_meta(refresh=bool(refresh))
        country_code = self._country_code(country, meta)
        cat = self._category(category, meta)
        names = {c["code"]: c["name"] for c in meta.get("countries", [])}
        if base:
            entries, playlist, cache_info = self._resolve_channel(
                base, feed_hint, country_code, meta, refresh=bool(refresh)
            )
            if not self._include_adult() and any(
                "xxx" in (entry.get("categories") or []) for entry in entries
            ):
                raise GuideError(
                    f"Channel '{base}' is tagged xxx (adult). Set include_adult=true to include "
                    "adult entries.",
                    reason="adult_filtered",
                )
            ordered = list(entries)
            resolved_channel_id = ordered[0].get("channel_id") or base
        else:
            scope = country_code or "GLOBAL"
            playlist, cache_info = self._load_playlist(scope, refresh=bool(refresh))
            entries_all = playlist.get("entries") or []
            query_lower = query_norm.lower()
            adult_allowed = self._include_adult() or cat == "xxx"
            ordered = []
            if not playlist.get("not_found"):
                for entry in entries_all:
                    categories = entry.get("categories") or []
                    if not adult_allowed and "xxx" in categories:
                        continue
                    if cat and cat not in categories:
                        continue
                    if not _entry_matches(entry, query_lower):
                        continue
                    ordered.append(entry)
            ordered.sort(key=lambda entry: _entry_relevance_key(entry, query_norm))
            resolved_channel_id = None
        total = len(ordered)
        page = ordered[:limit_n]
        rows = [_stream_row(entry, names) for entry in page]
        channel_ids: list[str] = []
        for entry in ordered:
            cid = entry.get("channel_id")
            if cid and cid not in channel_ids:
                channel_ids.append(cid)
        resolved_country = country_code
        if not resolved_country and playlist.get("scope") not in (None, "GLOBAL"):
            resolved_country = playlist.get("scope")
        return {
            "ok": True,
            "source": "IPTV-org",
            "source_url": playlist.get("source_url"),
            "scope": "channel" if base else ("country" if country_code else "global"),
            "channel_id": resolved_channel_id,
            "query": query_norm,
            "country": resolved_country,
            "category": None if base else cat,
            "limit": limit_n,
            "matched": total,
            "matched_channels": len(channel_ids),
            "returned": len(rows),
            "truncated": total > len(rows),
            "streams": rows,
            "cache": cache_info,
            "notes": self._response_notes(playlist, cache_info),
            "disclaimer": DISCLAIMER,
        }
