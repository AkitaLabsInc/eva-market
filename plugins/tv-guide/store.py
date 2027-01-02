"""Core TVmaze service for the tv-guide plugin.

Keyless public HTTPS endpoints (verified live on 2027-01-02):

- Web/streaming schedule: ``https://api.tvmaze.com/schedule/web?date=YYYY-MM-DD&country=US``
  Returns episodes from local and/or global web channels. With a country code only
  local web channels for that country are returned; the web schedule is not a full
  cable/network EPG.
- Network schedule (documented and live-verified, not used by tv_schedule):
  ``https://api.tvmaze.com/schedule?date=YYYY-MM-DD&country=US``. Returns episodes
  tied to a country through a network or local web channel.
- Show search: ``https://api.tvmaze.com/search/shows?q=...``
- Show details + episodes: ``https://api.tvmaze.com/shows/{id}?embed=episodes``

The module accepts an injected ``fetcher(url, headers)`` returning decoded JSON;
tests never touch the network. Production uses only the Python standard library
``urllib`` with a timeout, a response size cap, fixed HTTPS URLs, ``urlencode``
and a descriptive User-Agent. No API key, files, cache, subprocesses or
telemetry are used.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date as Date, datetime
from html.parser import HTMLParser
from typing import Any, Callable, Mapping

PLUGIN_NAME = "tv-guide"
VERSION = "0.1.0"
USER_AGENT = "EvaTvGuide/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"

API_BASE = "https://api.tvmaze.com"
WEB_SCHEDULE_URL = f"{API_BASE}/schedule/web"
SCHEDULE_URL = f"{API_BASE}/schedule"
SEARCH_URL = f"{API_BASE}/search/shows"
SHOW_URL_TEMPLATE = API_BASE + "/shows/{show_id}"

MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120

DEFAULT_COUNTRY = "US"
MAX_SCHEDULE_LIMIT = 50
DEFAULT_SCHEDULE_LIMIT = 50
MAX_SEARCH_LIMIT = 20
DEFAULT_SEARCH_LIMIT = 10
SUMMARY_CHARS = 240

COUNTRY_EXAMPLES = ["US", "CA", "GB", "AU", "NZ", "IE", "DE", "FR", "JP", "BR", "MX", "IN"]
COUNTRIES_NOTE = (
    "TVmaze schedule endpoints accept ISO 3166-1 alpha-2 country codes (US, CA, GB, "
    "etc.); the ISO code for the United Kingdom is GB, not UK. Coverage varies by "
    "country, channel and date, and an empty schedule is a normal response when "
    "TVmaze has no listings for that day."
)
WEB_SCHEDULE_NOTE = (
    "TVmaze's web schedule lists web-channel/streaming episodes for the selected "
    "country; it is not a full cable or broadcast network EPG, and coverage varies "
    "by country and date. TVmaze's /schedule endpoint carries country-tied network "
    "listings but is not used by this tool. Empty schedules are normal."
)
CACHE_NOTE = (
    "TVmaze responses are cached by TVmaze's load balancers for up to 60 minutes, "
    "so recent schedule changes may not appear immediately."
)

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_OBJECT = Date

Fetcher = Callable[[str, Mapping[str, str]], Any]


class TvGuideError(RuntimeError):
    """An expected tv-guide failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# Also make the all-caps spelling available to callers/tests.
TVGuideError = TvGuideError


# ── settings and value helpers ────────────────────────────────────────────────


def _setting(services: Any, key: str, default: Any = None) -> Any:
    settings = getattr(services, "settings", None)
    if settings is None:
        return default
    try:
        value = settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _timeout(services: Any) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    if isinstance(raw, bool):
        value = DEFAULT_TIMEOUT_SECONDS
    else:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        if not value.is_integer():
            return None
        return int(value)
    try:
        text = str(value).strip()
        if not text:
            return None
        number = float(text)
        if not number.is_integer():
            return None
        return int(number)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_z(value: Any) -> str | None:
    """Normalize an ISO-8601 timestamp to UTC ``YYYY-MM-DDTHH:MM:SSZ`` when possible."""
    text = _clean(value)
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock_value(clock: Any) -> Any:
    try:
        return clock() if callable(clock) else clock
    except Exception:
        return time.time()


def _clock_datetime(clock: Any) -> datetime:
    raw = _clock_value(clock)
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
    if isinstance(raw, Date):
        return datetime(raw.year, raw.month, raw.day, tzinfo=UTC)
    try:
        return datetime.fromtimestamp(float(raw), tz=UTC)
    except (TypeError, ValueError, OverflowError):
        return datetime.now(UTC)


def _clock_timestamp(clock: Any) -> float:
    raw = _clock_value(clock)
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
        return dt.timestamp()
    if isinstance(raw, Date):
        return datetime(raw.year, raw.month, raw.day, tzinfo=UTC).timestamp()
    try:
        return float(raw)
    except (TypeError, ValueError):
        return time.time()


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _summary_short(value: Any, limit: int = SUMMARY_CHARS) -> str | None:
    """Strip TVmaze summary HTML/entities and clip to a compact plain-text summary."""
    text = _clean(value)
    if not text:
        return None
    try:
        parser = _TextExtractor()
        parser.feed(str(value))
        parser.close()
        text = " ".join("".join(parser.parts).split())
    except Exception:
        text = re.sub(r"<[^>]+>", " ", str(value))
        text = " ".join(text.split())
    if not text:
        return None
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _clip_error(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


# ── validation ────────────────────────────────────────────────────────────────


def _validate_country(country: Any, *, default: str | None = DEFAULT_COUNTRY) -> str | None:
    if country is None or (isinstance(country, str) and not country.strip()):
        return default
    if not isinstance(country, str):
        raise TvGuideError(
            "country must be a two-letter ISO 3166-1 alpha-2 code (e.g. US, CA, GB).",
            reason="invalid_country",
        )
    code = country.strip().upper()
    if code == "UK":
        raise TvGuideError(
            "country must be an ISO 3166-1 alpha-2 code; use GB for the United Kingdom.",
            reason="invalid_country",
        )
    if not re.fullmatch(r"[A-Z]{2}", code):
        raise TvGuideError(
            "country must be a two-letter ISO 3166-1 alpha-2 code (e.g. US, CA, GB).",
            reason="invalid_country",
        )
    return code


def _validate_limit(limit: Any, *, maximum: int, default: int) -> int:
    if limit is None:
        return default
    if isinstance(limit, bool):
        raise TvGuideError(
            f"limit must be an integer between 1 and {maximum}.",
            reason="invalid_limit",
        )
    if isinstance(limit, float) and not limit.is_integer():
        raise TvGuideError(
            f"limit must be an integer between 1 and {maximum}.",
            reason="invalid_limit",
        )
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise TvGuideError(
            f"limit must be an integer between 1 and {maximum}.",
            reason="invalid_limit",
        ) from exc
    if value < 1 or value > maximum:
        raise TvGuideError(
            f"limit must be between 1 and {maximum}.",
            reason="invalid_limit",
        )
    return value


def _validate_date(value: Any, *, today: Date) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return today.isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, Date):
        return value.isoformat()
    if not isinstance(value, str):
        raise TvGuideError("date must be YYYY-MM-DD.", reason="invalid_date")
    text = value.strip()
    if not _DATE_RE.match(text):
        raise TvGuideError("date must be YYYY-MM-DD.", reason="invalid_date")
    try:
        parsed = Date.fromisoformat(text)
    except ValueError as exc:
        raise TvGuideError("date is not a valid calendar date.", reason="invalid_date") from exc
    return parsed.isoformat()


def _validate_query(query: Any) -> str:
    if not isinstance(query, str) or not query.strip():
        raise TvGuideError("query is required (a non-empty show name).", reason="invalid_query")
    text = " ".join(query.split())
    if len(text) > 200:
        raise TvGuideError("query must be 200 characters or fewer.", reason="invalid_query")
    return text


def _validate_genre(genre: Any) -> str | None:
    if genre is None:
        return None
    if not isinstance(genre, str):
        raise TvGuideError("genre must be a string.", reason="invalid_arguments")
    text = " ".join(genre.split())
    if not text:
        return None
    if len(text) > 80:
        raise TvGuideError("genre must be 80 characters or fewer.", reason="invalid_arguments")
    return text


def _validate_show_id(show_id: Any) -> int:
    if isinstance(show_id, bool) or show_id is None:
        raise TvGuideError("show_id must be a positive TVmaze show id.", reason="invalid_show_id")
    if isinstance(show_id, float) and not show_id.is_integer():
        raise TvGuideError("show_id must be a positive TVmaze show id.", reason="invalid_show_id")
    if isinstance(show_id, str):
        text = show_id.strip()
        if not text.isdigit():
            raise TvGuideError("show_id must be a positive TVmaze show id.", reason="invalid_show_id")
        value = int(text)
    else:
        try:
            value = int(show_id)
        except (TypeError, ValueError) as exc:
            raise TvGuideError(
                "show_id must be a positive TVmaze show id.", reason="invalid_show_id"
            ) from exc
    if value < 1:
        raise TvGuideError("show_id must be a positive TVmaze show id.", reason="invalid_show_id")
    return value


# ── HTTP ──────────────────────────────────────────────────────────────────────


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        return _clip_error(text)
    if isinstance(data, dict):
        for key in ("message", "error", "detail", "reason", "msg"):
            value = data.get(key)
            if isinstance(value, dict):
                value = value.get("message") or value.get("code")
            if value:
                return _clip_error(value)
    return _clip_error(text)


def fetch_json(
    url: str,
    headers: Mapping[str, str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Any:
    """Send one HTTPS GET to TVmaze and return parsed JSON, or raise TvGuideError."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise TvGuideError("Refusing a malformed TVmaze URL.", reason="invalid_url") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise TvGuideError("Refusing a request that is not HTTPS.", reason="invalid_url")

    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(url, headers=request_headers, method="GET")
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
        if status == 429:
            reason = "rate_limited"
        elif status in (401, 403):
            reason = "auth"
        elif status == 404:
            reason = "not_found"
        elif status == 400:
            reason = "bad_request"
        else:
            reason = "http_error"
        raise TvGuideError(
            f"TVmaze request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise TvGuideError(
            f"TVmaze request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise TvGuideError("TVmaze response exceeded the size cap.", reason="response_too_large")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TvGuideError("TVmaze returned invalid JSON.", reason="invalid_response") from exc


# ── normalization ─────────────────────────────────────────────────────────────


def _genres(value: Any) -> list[str]:
    if isinstance(value, list):
        return [text for item in value if (text := _clean(item))]
    if isinstance(value, str):
        return [text for part in value.split(",") if (text := _clean(part))]
    return []


def _outlet_name(show: Mapping[str, Any]) -> str | None:
    network = show.get("network") if isinstance(show.get("network"), dict) else {}
    web = show.get("webChannel") if isinstance(show.get("webChannel"), dict) else {}
    return _clean(network.get("name")) or _clean(web.get("name"))


def _outlet_country(show: Mapping[str, Any]) -> str | None:
    network = show.get("network") if isinstance(show.get("network"), dict) else {}
    web = show.get("webChannel") if isinstance(show.get("webChannel"), dict) else {}
    for outlet in (network, web):
        country = outlet.get("country") if isinstance(outlet.get("country"), dict) else {}
        code = _clean(country.get("code"))
        if code:
            return code.upper() if len(code) == 2 else code
    return None


def _show_id_and_name(show: Mapping[str, Any]) -> tuple[int | None, str | None]:
    return _as_int(show.get("id")), _clean(show.get("name"))


def _image_url(show: Mapping[str, Any]) -> str | None:
    image = show.get("image") if isinstance(show.get("image"), dict) else {}
    return _clean(image.get("medium")) or _clean(image.get("original"))


def _normalize_search_show(show: Mapping[str, Any]) -> dict[str, Any] | None:
    show_id, name = _show_id_and_name(show)
    if show_id is None or not name:
        return None
    return {
        "id": show_id,
        "name": name,
        "genres": _genres(show.get("genres")),
        "premiered": _clean(show.get("premiered")),
        "status": _clean(show.get("status")),
        "network": _outlet_name(show),
        "summary_short": _summary_short(show.get("summary")),
        "url": _clean(show.get("url")),
    }


def _normalize_show_details(show: Mapping[str, Any]) -> dict[str, Any] | None:
    show_id, name = _show_id_and_name(show)
    if show_id is None or not name:
        return None
    network = show.get("network") if isinstance(show.get("network"), dict) else {}
    web = show.get("webChannel") if isinstance(show.get("webChannel"), dict) else {}
    rating = show.get("rating") if isinstance(show.get("rating"), dict) else {}
    return {
        "id": show_id,
        "name": name,
        "url": _clean(show.get("url")),
        "type": _clean(show.get("type")),
        "language": _clean(show.get("language")),
        "genres": _genres(show.get("genres")),
        "status": _clean(show.get("status")),
        "premiered": _clean(show.get("premiered")),
        "ended": _clean(show.get("ended")),
        "runtime_min": _as_int(show.get("runtime")),
        "average_runtime_min": _as_int(show.get("averageRuntime")),
        "network": _outlet_name(show),
        "channel": _clean(web.get("name")) if web else None,
        "country": _outlet_country(show),
        "rating": _as_float(rating.get("average")),
        "official_site": _clean(show.get("officialSite")),
        "summary_short": _summary_short(show.get("summary")),
        "image": _image_url(show),
    }


def _normalize_schedule_episode(
    episode: Mapping[str, Any],
    show: Mapping[str, Any],
    *,
    requested_country: str,
) -> tuple[dict[str, Any], list[str]] | None:
    show_id, title = _show_id_and_name(show)
    if show_id is None or not title:
        return None
    network = show.get("network") if isinstance(show.get("network"), dict) else {}
    web = show.get("webChannel") if isinstance(show.get("webChannel"), dict) else {}
    country_code = _outlet_country(show) or requested_country
    # network is always populated when either a broadcast network or web
    # channel exists; channel preserves the web channel name separately.
    network_name = _clean(network.get("name")) or _clean(web.get("name"))
    item = {
        "show_id": show_id,
        "title": title,
        "episode_title": _clean(episode.get("name")),
        "season": _as_int(episode.get("season")),
        "number": _as_int(episode.get("number")),
        "airtime": _clean(episode.get("airtime")),
        "airstamp": _iso_z(episode.get("airstamp")),
        "runtime_min": _as_int(episode.get("runtime")),
        "network": network_name,
        "channel": _clean(web.get("name")),
        "country": country_code,
        "summary_short": _summary_short(episode.get("summary")),
        "url": _clean(episode.get("url")) or _clean(show.get("url")),
    }
    return item, _genres(show.get("genres"))


def _normalize_episode(episode: Mapping[str, Any]) -> dict[str, Any] | None:
    if not isinstance(episode, Mapping):
        return None
    return {
        "id": _as_int(episode.get("id")),
        "episode_title": _clean(episode.get("name")),
        "season": _as_int(episode.get("season")),
        "number": _as_int(episode.get("number")),
        "airdate": _clean(episode.get("airdate")),
        "airtime": _clean(episode.get("airtime")),
        "airstamp": _iso_z(episode.get("airstamp")),
        "runtime_min": _as_int(episode.get("runtime")),
        "summary_short": _summary_short(episode.get("summary")),
        "url": _clean(episode.get("url")),
    }


def _link_id(link: Any) -> int | None:
    if not isinstance(link, dict):
        return None
    href = _clean(link.get("href"))
    if not href:
        return None
    try:
        path = urllib.parse.urlsplit(href).path.rstrip("/")
        return int(path.rsplit("/", 1)[-1])
    except (TypeError, ValueError):
        return None


def _episode_timestamp(episode: Mapping[str, Any]) -> float | None:
    stamp = _iso_z(episode.get("airstamp"))
    if stamp:
        try:
            return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    airdate = _clean(episode.get("airdate"))
    if airdate and _DATE_RE.match(airdate):
        try:
            return datetime(
                *[int(part) for part in airdate.split("-")], tzinfo=UTC
            ).timestamp()
        except ValueError:
            return None
    return None


def _episode_from_link(link: Mapping[str, Any], episode_id: int) -> dict[str, Any] | None:
    href = _clean(link.get("href"))
    name = _clean(link.get("name"))
    if not href and not name:
        return None
    raw = {"id": episode_id, "name": name, "url": href}
    return _normalize_episode(raw)


def _next_last_episodes(raw_show: Mapping[str, Any], *, now_ts: float) -> tuple[dict | None, dict | None]:
    embedded = raw_show.get("_embedded")
    episodes = embedded.get("episodes") if isinstance(embedded, dict) else None
    episode_rows = [row for row in episodes if isinstance(row, dict)] if isinstance(episodes, list) else []
    by_id: dict[int, dict[str, Any]] = {}
    for row in episode_rows:
        ep_id = _as_int(row.get("id"))
        if ep_id is not None:
            by_id[ep_id] = row

    links = raw_show.get("_links") if isinstance(raw_show.get("_links"), dict) else {}
    next_link = links.get("nextepisode") or links.get("next_episode")
    prev_link = links.get("previousepisode") or links.get("previous_episode")
    next_id = _link_id(next_link)
    prev_id = _link_id(prev_link)

    next_episode: dict[str, Any] | None = None
    if next_id is not None:
        row = by_id.get(next_id)
        next_episode = _normalize_episode(row) if row else _episode_from_link(next_link, next_id)
    else:
        future: list[tuple[float, dict[str, Any]]] = []
        for row in episode_rows:
            ts = _episode_timestamp(row)
            if ts is not None and ts > now_ts:
                future.append((ts, row))
        if future:
            future.sort(key=lambda pair: pair[0])
            next_episode = _normalize_episode(future[0][1])

    last_episode: dict[str, Any] | None = None
    if prev_id is not None:
        row = by_id.get(prev_id)
        last_episode = _normalize_episode(row) if row else _episode_from_link(prev_link, prev_id)
    else:
        past: list[tuple[float, dict[str, Any]]] = []
        for row in episode_rows:
            ts = _episode_timestamp(row)
            if ts is not None and ts <= now_ts:
                past.append((ts, row))
        if past:
            past.sort(key=lambda pair: pair[0])
            last_episode = _normalize_episode(past[-1][1])
    return next_episode, last_episode


# ── service ───────────────────────────────────────────────────────────────────


class TvGuideStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Any = time.time,
    ) -> None:
        self.services = services
        self._fetcher = fetcher
        self._clock = clock

    def _fetch(self, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            return self._fetcher(url, headers)
        return fetch_json(url, headers, timeout=_timeout(self.services))

    def _today(self) -> Date:
        return _clock_datetime(self._clock).date()

    def _now_iso(self) -> str:
        return _iso_utc(_clock_timestamp(self._clock))

    def status(self) -> dict[str, Any]:
        timeout = _timeout(self.services)
        return {
            "ok": True,
            "configured": True,
            "plugin": PLUGIN_NAME,
            "version": VERSION,
            "key_required": False,
            "sources": {
                "web_schedule": WEB_SCHEDULE_URL,
                "schedule": SCHEDULE_URL,
                "search": SEARCH_URL,
                "show": SHOW_URL_TEMPLATE,
            },
            "supported_countries": list(COUNTRY_EXAMPLES),
            "supported_countries_note": COUNTRIES_NOTE,
            "countries_note": COUNTRIES_NOTE,
            "request_timeout_seconds": timeout,
            "timeouts": {
                "request_timeout_seconds": timeout,
                "connect_seconds": timeout,
            },
            "limits": {
                "max_schedule_limit": MAX_SCHEDULE_LIMIT,
                "default_schedule_limit": DEFAULT_SCHEDULE_LIMIT,
                "max_search_limit": MAX_SEARCH_LIMIT,
                "default_search_limit": DEFAULT_SEARCH_LIMIT,
            },
            "notes": [
                WEB_SCHEDULE_NOTE,
                CACHE_NOTE,
                "Keyless TVmaze public API; no telemetry, subprocesses, files or background work.",
            ],
            "note": WEB_SCHEDULE_NOTE,
        }

    def schedule(
        self,
        country: Any = DEFAULT_COUNTRY,
        date: Any = None,
        genre: Any = None,
        limit: Any = DEFAULT_SCHEDULE_LIMIT,
    ) -> dict[str, Any]:
        country_code = _validate_country(country, default=DEFAULT_COUNTRY)
        assert country_code is not None
        limit_value = _validate_limit(
            limit, maximum=MAX_SCHEDULE_LIMIT, default=DEFAULT_SCHEDULE_LIMIT
        )
        date_value = _validate_date(date, today=self._today())
        genre_value = _validate_genre(genre)
        params = {"date": date_value, "country": country_code}
        url = f"{WEB_SCHEDULE_URL}?{urllib.parse.urlencode(params)}"
        data = self._fetch(url)
        if not isinstance(data, list):
            raise TvGuideError(
                "TVmaze schedule returned an unexpected response format.",
                reason="bad_upstream_response",
            )
        matched: list[dict[str, Any]] = []
        skipped = 0
        for raw_entry in data:
            if not isinstance(raw_entry, dict):
                skipped += 1
                continue
            embedded = raw_entry.get("_embedded")
            show = embedded.get("show") if isinstance(embedded, dict) else None
            if not isinstance(show, dict):
                show = raw_entry.get("show")
            if not isinstance(show, dict):
                skipped += 1
                continue
            normalized = _normalize_schedule_episode(
                raw_entry, show, requested_country=country_code
            )
            if normalized is None:
                skipped += 1
                continue
            item, genres = normalized
            if genre_value is not None:
                wanted = genre_value.casefold()
                if not any(item_genre.casefold() == wanted for item_genre in genres):
                    continue
            matched.append(item)
        items = matched[:limit_value]
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "service": "TVmaze web schedule",
            "country": country_code,
            "date": date_value,
            "genre": genre_value,
            "limit": limit_value,
            "count": len(items),
            "matched": len(matched),
            "total": len(data),
            "skipped": skipped,
            "truncated": len(matched) > limit_value,
            "items": items,
            "episodes": items,
            "source": url,
            "fetched_at": self._now_iso(),
            "note": WEB_SCHEDULE_NOTE,
        }

    def search(self, query: Any, limit: Any = DEFAULT_SEARCH_LIMIT) -> dict[str, Any]:
        query_text = _validate_query(query)
        limit_value = _validate_limit(
            limit, maximum=MAX_SEARCH_LIMIT, default=DEFAULT_SEARCH_LIMIT
        )
        url = f"{SEARCH_URL}?{urllib.parse.urlencode({'q': query_text})}"
        data = self._fetch(url)
        if not isinstance(data, list):
            raise TvGuideError(
                "TVmaze search returned an unexpected response format.",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        skipped = 0
        for entry in data:
            if not isinstance(entry, dict):
                skipped += 1
                continue
            show = entry.get("show") if isinstance(entry.get("show"), dict) else entry
            if not isinstance(show, dict):
                skipped += 1
                continue
            normalized = _normalize_search_show(show)
            if normalized is None:
                skipped += 1
                continue
            results.append(normalized)
        results = results[:limit_value]
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "service": "TVmaze show search",
            "query": query_text,
            "limit": limit_value,
            "count": len(results),
            "results": results,
            "shows": results,
            "skipped": skipped,
            "source": url,
            "fetched_at": self._now_iso(),
            "note": "Results are ordered by TVmaze relevance; network is the broadcast network or web channel when no broadcast network is listed.",
        }

    def show(self, show_id: Any) -> dict[str, Any]:
        show_id_value = _validate_show_id(show_id)
        url = f"{SHOW_URL_TEMPLATE.format(show_id=show_id_value)}?embed=episodes"
        data = self._fetch(url)
        if not isinstance(data, dict):
            raise TvGuideError(
                "TVmaze show lookup returned an unexpected response format.",
                reason="bad_upstream_response",
            )
        if data.get("error") or _as_int(data.get("id")) is None:
            detail = _clean(data.get("error")) or _clean(data.get("message"))
            raise TvGuideError(
                detail or f"TVmaze show {show_id_value} was not found.",
                reason="not_found" if data.get("error") else "bad_upstream_response",
            )
        show = _normalize_show_details(data)
        if show is None:
            raise TvGuideError(
                "TVmaze show lookup returned an unexpected response format.",
                reason="bad_upstream_response",
            )
        next_episode, last_episode = _next_last_episodes(
            data, now_ts=_clock_timestamp(self._clock)
        )
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "service": "TVmaze show details",
            "show_id": show_id_value,
            "show": show,
            "next_episode": next_episode,
            "last_episode": last_episode,
            "source": url,
            "fetched_at": self._now_iso(),
            "note": "Show details include embedded episodes; next_episode and last_episode follow TVmaze's episode links when present, otherwise the nearest episodes by airstamp. Airstamps are normalized to UTC.",
        }


# ── module-level facade ───────────────────────────────────────────────────────


def status(services: Any) -> dict[str, Any]:
    return TvGuideStore(services).status()


def schedule(
    services: Any,
    country: Any = DEFAULT_COUNTRY,
    date: Any = None,
    genre: Any = None,
    limit: Any = DEFAULT_SCHEDULE_LIMIT,
) -> dict[str, Any]:
    return TvGuideStore(services).schedule(
        country=country, date=date, genre=genre, limit=limit
    )


def search(services: Any, query: Any, limit: Any = DEFAULT_SEARCH_LIMIT) -> dict[str, Any]:
    return TvGuideStore(services).search(query=query, limit=limit)


def show(services: Any, show_id: Any) -> dict[str, Any]:
    return TvGuideStore(services).show(show_id=show_id)


# Convenience aliases for callers that prefer the "TVGuide" capitalization.
TVGuideStore = TvGuideStore
TVMAZE_BASE = API_BASE
tv_status = status
tv_schedule = schedule
tv_search = search
tv_show = show
