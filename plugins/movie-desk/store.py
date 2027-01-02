"""TMDB v3 movie/TV metadata and optional OMDb ratings for the movie-desk plugin.

Sources
-------
- TMDB API v3 (``https://api.themoviedb.org/3/``), key from the ``tmdb_api_key``
  setting or the ``TMDB_API_KEY`` environment variable, sent only as the
  ``api_key`` query parameter.
- OMDb API (``https://www.omdbapi.com/``), optional, key from the ``omdb_api_key``
  setting or the ``OMDB_API_KEY`` environment variable, sent only as the
  ``apikey`` query parameter.

Verified live 2027-01-02
------------------------
- ``GET https://api.themoviedb.org/3/search/movie?query=Inception`` without a key
  returned HTTP 401: ``{"status_code":7,"status_message":"Invalid API key: You
  must be granted a valid key.","success":false}``. An invalid ``api_key`` and an
  empty ``api_key=`` returned the same 401. ``/search/tv``, ``/movie/550`` (with
  ``append_to_response=credits,external_ids,recommendations``), ``/tv/123``,
  ``/trending/movie/week`` and ``/trending/all/day`` likewise returned HTTP 401
  without a key. ``GET /3`` itself answered HTTP 204.
- ``GET https://www.omdbapi.com/?t=Inception&plot=short`` without a key (and with
  an empty or invalid ``apikey``) returned HTTP 401:
  ``{"Response":"False","Error":"No API key provided."}``.
- Documentation fetched 2027-01-02 from developer.themoviedb.org confirmed
  ``/search/movie`` (``query``, ``year``, ``include_adult``, ``page``),
  ``/search/tv`` (``query``, ``first_air_date_year``, ``year``,
  ``include_adult``, ``page``), ``/movie/{id}`` and ``/tv/{id}`` with
  ``append_to_response``, and ``/trending/{media}/{window}`` for movie, tv and
  all. https://www.omdbapi.com/ documented ``t``, ``i``, ``y``, ``plot=short`` and
  ``r=json``. TMDB's FAQ gives the required attribution notice: "This product
  uses the TMDB API but is not endorsed or certified by TMDB."

Authenticated HTTP 200 responses were not live-probed without keys. Field
normalization follows the published schemas and handles missing fields
defensively.

Transport
---------
Production uses only the Python standard library (``urllib`` over fixed HTTPS
base URLs, ``urlencode``, timeouts, a descriptive User-Agent). The store accepts
an injected ``fetcher(url, headers)`` returning decoded JSON so offline tests
never touch the network. Keys are never logged or echoed, and are redacted from
every error message. No files, cache, telemetry, subprocesses or personal data.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

PLUGIN_NAME = "movie-desk"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "movie-desk"
USER_AGENT = "EvaMovieDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"

TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_API_ROOT = f"{TMDB_API_BASE}/"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"
TMDB_KEY_SETTING = "tmdb_api_key"
TMDB_KEY_ENV = "TMDB_API_KEY"
TMDB_KEY_SIGNUP_URL = "https://www.themoviedb.org/settings/api"
TMDB_DOCS_URL = "https://developer.themoviedb.org/docs"
TMDB_TERMS_URL = "https://www.themoviedb.org/documentation/api/terms-of-use"

OMDB_API_BASE = "https://www.omdbapi.com/"
OMDB_KEY_SETTING = "omdb_api_key"
OMDB_KEY_ENV = "OMDB_API_KEY"
OMDB_DOCS_URL = "https://www.omdbapi.com/"

MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120
DEFAULT_LIMIT = 10
MAX_LIMIT = 20
MAX_QUERY_LENGTH = 200
MIN_YEAR = 1870
MAX_YEAR = 2100
MAX_TMDB_ID = 2_147_483_647
MAX_CAST_TOP = 5
SHORT_OVERVIEW_CHARS = 240

DEFAULTS: dict[str, Any] = {
    "tmdb_api_key": "",
    "omdb_api_key": "",
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

TMDB_ATTRIBUTION = (
    "This product uses the TMDB API but is not endorsed or certified by TMDB."
)
TMDB_NOTE = (
    "Movie and TV metadata comes from TMDB and is community-maintained; titles, "
    "dates, ratings and artwork can be incomplete or change. Show the TMDB "
    "attribution notice when presenting results."
)
TMDB_DETAIL_NOTE = (
    "Details come from TMDB and can be incomplete or change. Artwork URLs point to "
    "image.tmdb.org and are not downloaded by this plugin. This product uses the "
    "TMDB API but is not endorsed or certified by TMDB."
)
OMDB_ATTRIBUTION = (
    "Ratings data provided by the OMDb API (https://www.omdbapi.com/); OMDb "
    "content is contributed and maintained by its users."
)
OMDB_NOTE = (
    "OMDb ratings are third-party values (IMDb, Rotten Tomatoes, Metacritic) and "
    "can be stale; confirm current ratings on the source sites."
)

_TMDB_KEY_QUERY_RE = re.compile(r"([?&]api_key=)[^&\s'\"<>]+", re.IGNORECASE)
_OMDB_KEY_QUERY_RE = re.compile(r"([?&]apikey=)[^&\s'\"<>]+", re.IGNORECASE)
_IMDB_ID_RE = re.compile(r"^tt\d{7,8}$", re.IGNORECASE)
_TMDB_IMAGE_PATH_RE = re.compile(r"^/[A-Za-z0-9._-]+$")

Fetcher = Callable[[str, dict[str, str]], Any]


class MovieDeskError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact(text: Any, *keys: str) -> str:
    """Strip API keys and api_key=/apikey= query values from user-visible text."""
    out = str(text)
    for key in keys:
        if not key:
            continue
        out = out.replace(key, "[redacted]")
        encoded = urllib.parse.quote(key, safe="")
        if encoded and encoded != key:
            out = out.replace(encoded, "[redacted]")
    out = _TMDB_KEY_QUERY_RE.sub(r"\1[redacted]", out)
    return _OMDB_KEY_QUERY_RE.sub(r"\1[redacted]", out)


# -- small value helpers ------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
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
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _float(value: Any) -> float | None:
    number = _num(value)
    if number is None:
        return None
    return float(number)


def _int(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    lowered = text.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return None
    if any(ord(ch) < 32 for ch in text):
        return None
    return text


def _year_from_date(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) >= 4 and text[:4].isdigit():
        return int(text[:4])
    return None


def _short_overview(value: Any, limit: int = SHORT_OVERVIEW_CHARS) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    if len(text) <= limit:
        return text
    cut = text[:limit].rstrip()
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,.;:") + "…"


def _tmdb_image(value: Any, size: str) -> str | None:
    if not isinstance(value, str):
        return None
    path = value.strip()
    if not path.startswith("/") or len(path) < 2 or len(path) > 200:
        return None
    if not _TMDB_IMAGE_PATH_RE.fullmatch(path):
        return None
    return f"{TMDB_IMAGE_BASE}/{size}{path}"


def _omdb_text(value: Any) -> str | None:
    text = _clean(value)
    if text is None or text.upper() == "N/A":
        return None
    return text


def _omdb_list(value: Any) -> list[str]:
    text = _omdb_text(value)
    if not text:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def _omdb_year(value: Any) -> int | str | None:
    text = _omdb_text(value)
    if text is None:
        return None
    if re.fullmatch(r"\d{4}", text):
        return int(text)
    return text


def _commas_int(value: Any) -> int | None:
    text = _omdb_text(value)
    if text is None:
        return None
    digits = text.replace(",", "").strip()
    if digits.isdigit():
        return int(digits)
    return None


def _percent_int(value: Any) -> int | None:
    text = _omdb_text(value)
    if text is None:
        return None
    match = re.fullmatch(r"(\d{1,3})\s*%", text)
    if not match:
        return None
    number = int(match.group(1))
    return number if 0 <= number <= 100 else None


def _score_int(value: Any) -> int | None:
    text = _omdb_text(value)
    if text is None:
        return None
    head = text.split("/", 1)[0].strip()
    if not head.isdigit():
        return None
    number = int(head)
    return number if 0 <= number <= 100 else None


def _fraction_float(value: Any) -> float | None:
    text = _omdb_text(value)
    if text is None:
        return None
    head = text.split("/", 1)[0].strip()
    return _float(head)


# -- TMDB normalization -------------------------------------------------------


def normalize_tmdb_item(raw: Any, media_type_hint: str | None = None) -> dict[str, Any] | None:
    """Normalize one TMDB search/trending result. Returns None when unusable."""
    if not isinstance(raw, dict):
        return None
    tmdb_id = _int(raw.get("id"))
    if tmdb_id is None or tmdb_id < 1:
        return None
    title = _clean(raw.get("title")) or _clean(raw.get("name"))
    if title is None:
        return None
    raw_media = raw.get("media_type")
    if isinstance(raw_media, str):
        raw_media = raw_media.strip().lower()
    if raw_media not in ("movie", "tv"):
        raw_media = media_type_hint
    if raw_media not in ("movie", "tv"):
        return None
    original_title = _clean(raw.get("original_title")) or _clean(raw.get("original_name"))
    date_value = raw.get("release_date") or raw.get("first_air_date")
    vote_average = _float(raw.get("vote_average"))
    popularity = _float(raw.get("popularity"))
    return {
        "tmdb_id": tmdb_id,
        "media_type": raw_media,
        "title": title,
        "original_title": original_title,
        "year": _year_from_date(date_value),
        "overview_short": _short_overview(raw.get("overview")),
        "poster_url": _tmdb_image(raw.get("poster_path"), "w500"),
        "vote_average": vote_average,
        "popularity": popularity,
    }


def _genre_names(raw: Any) -> list[str]:
    names: list[str] = []
    if isinstance(raw, list):
        for entry in raw:
            name = entry.get("name") if isinstance(entry, dict) else entry
            cleaned = _clean(name)
            if cleaned and cleaned not in names:
                names.append(cleaned)
    return names


def _cast_top(credits: dict[str, Any], limit: int = MAX_CAST_TOP) -> list[dict[str, Any]]:
    cast: list[dict[str, Any]] = []
    raw_cast = credits.get("cast")
    if isinstance(raw_cast, list):
        for member in raw_cast:
            if not isinstance(member, dict):
                continue
            name = _clean(member.get("name"))
            if not name:
                continue
            cast.append({"name": name, "character": _clean(member.get("character"))})
            if len(cast) >= limit:
                break
    return cast


def _directors(credits: dict[str, Any]) -> list[str]:
    names: list[str] = []
    crew = credits.get("crew")
    if isinstance(crew, list):
        for member in crew:
            if not isinstance(member, dict):
                continue
            job = _clean(member.get("job"))
            if not job or job.lower() != "director":
                continue
            name = _clean(member.get("name"))
            if name and name not in names:
                names.append(name)
    return names


def _creators(raw: dict[str, Any]) -> list[str]:
    names: list[str] = []
    created_by = raw.get("created_by")
    if isinstance(created_by, list):
        for entry in created_by:
            if not isinstance(entry, dict):
                continue
            name = _clean(entry.get("name"))
            if name and name not in names:
                names.append(name)
    return names


def _seasons(raw: dict[str, Any]) -> list[dict[str, Any]]:
    seasons: list[dict[str, Any]] = []
    raw_seasons = raw.get("seasons")
    if isinstance(raw_seasons, list):
        for entry in raw_seasons:
            if not isinstance(entry, dict):
                continue
            seasons.append(
                {
                    "season_number": _int(entry.get("season_number")),
                    "name": _clean(entry.get("name")),
                    "episode_count": _int(entry.get("episode_count")),
                    "air_date": _clean(entry.get("air_date")),
                    "poster_url": _tmdb_image(entry.get("poster_path"), "w342"),
                }
            )
    return seasons


def normalize_tmdb_detail(
    raw: Any, media_type: str, tmdb_id: int
) -> dict[str, Any]:
    """Normalize a TMDB movie or TV detail payload (with appended credits)."""
    if not isinstance(raw, dict):
        raise MovieDeskError(
            "TMDB: unexpected response format (expected a JSON object)",
            reason="bad_upstream_response",
        )
    if media_type == "movie":
        title = _clean(raw.get("title")) or _clean(raw.get("original_title"))
        original_title = _clean(raw.get("original_title")) or _clean(raw.get("title"))
    else:
        title = _clean(raw.get("name")) or _clean(raw.get("original_name"))
        original_title = _clean(raw.get("original_name")) or _clean(raw.get("name"))
    if title is None:
        raise MovieDeskError(
            f"TMDB: {media_type} detail response did not include a title",
            reason="bad_upstream_response",
        )

    external = raw.get("external_ids") if isinstance(raw.get("external_ids"), dict) else {}
    imdb_candidates = [raw.get("imdb_id"), external.get("imdb_id")]
    imdb_id: str | None = None
    for candidate in imdb_candidates:
        if isinstance(candidate, str):
            text = candidate.strip()
            if _IMDB_ID_RE.fullmatch(text):
                imdb_id = text.lower()
                break

    runtime: int | None = None
    if media_type == "movie":
        minutes = _int(raw.get("runtime"))
        if minutes is not None and minutes > 0:
            runtime = minutes
        date_key = "release_date"
        date_value = _clean(raw.get("release_date"))
    else:
        run_times = raw.get("episode_run_time")
        if isinstance(run_times, list):
            for value in run_times:
                minutes = _int(value)
                if minutes is not None and minutes > 0:
                    runtime = minutes
                    break
        if runtime is None:
            minutes = _int(raw.get("runtime"))
            if minutes is not None and minutes > 0:
                runtime = minutes
        date_key = "first_air_date"
        date_value = _clean(raw.get("first_air_date"))

    credits = raw.get("credits") if isinstance(raw.get("credits"), dict) else {}
    vote_average = _float(raw.get("vote_average"))
    if vote_average is None:
        vote_average = 0.0
    vote_count = _int(raw.get("vote_count"))
    if vote_count is None:
        vote_count = 0

    result: dict[str, Any] = {
        "tmdb_id": tmdb_id,
        "media_type": media_type,
        "title": title,
        "original_title": original_title,
        "tagline": _clean(raw.get("tagline")),
        "overview": _clean(raw.get("overview")) or "",
        "genres": _genre_names(raw.get("genres")),
        "runtime": runtime,
        date_key: date_value,
        "status": _clean(raw.get("status")),
        "vote_average": vote_average,
        "vote_count": vote_count,
        "poster_url": _tmdb_image(raw.get("poster_path"), "w500"),
        "backdrop_url": _tmdb_image(raw.get("backdrop_path"), "w780"),
        "homepage": _url(raw.get("homepage")),
        "imdb_id": imdb_id,
        "cast_top": _cast_top(credits),
    }
    if media_type == "movie":
        result["directors"] = _directors(credits)
    else:
        result["creators"] = _creators(raw)
        result["seasons"] = _seasons(raw)
    return result


# -- OMDb normalization -------------------------------------------------------


def _omdb_rating_values(raw: dict[str, Any]) -> tuple[float | None, int | None, int | None]:
    imdb_rating: float | None = None
    rotten_tomatoes: int | None = None
    metacritic: int | None = None
    ratings = raw.get("Ratings")
    if isinstance(ratings, list):
        for entry in ratings:
            if not isinstance(entry, dict):
                continue
            source = (_clean(entry.get("Source")) or "").lower()
            value = entry.get("Value")
            if source == "internet movie database" and imdb_rating is None:
                imdb_rating = _fraction_float(value)
            elif source == "rotten tomatoes" and rotten_tomatoes is None:
                rotten_tomatoes = _percent_int(value)
            elif source == "metacritic" and metacritic is None:
                metacritic = _score_int(value)
    if imdb_rating is None:
        imdb_rating = _float(raw.get("imdbRating"))
    if metacritic is None:
        metacritic = _score_int(raw.get("Metascore"))
    return imdb_rating, rotten_tomatoes, metacritic


def normalize_omdb_ratings(
    raw: Any,
    *,
    lookup_by: str,
    query_title: str | None,
    query_imdb_id: str | None,
    query_year: int | None,
) -> dict[str, Any]:
    """Normalize an OMDb lookup response; raise MovieDeskError on API errors."""
    if not isinstance(raw, dict):
        raise MovieDeskError(
            "OMDb: unexpected response format (expected a JSON object)",
            reason="bad_upstream_response",
        )
    if str(raw.get("Response")).strip().lower() != "true":
        error = _clean(raw.get("Error")) or "missing Response flag"
        lowered = error.lower()
        target = query_imdb_id or repr(query_title)
        if "not found" in lowered or "incorrect imdb" in lowered:
            raise MovieDeskError(
                f"OMDb has no rating record for {target} ({error}).",
                reason="not_found",
            )
        if "api key" in lowered:
            raise MovieDeskError(
                f"OMDb rejected the API key: {error} (set {OMDB_KEY_SETTING} or "
                f"{OMDB_KEY_ENV}).",
                reason="http",
            )
        if "limit" in lowered:
            raise MovieDeskError(
                f"OMDb request limit reached: {error}",
                reason="http",
            )
        raise MovieDeskError(
            f"OMDb lookup failed: {error}",
            reason="bad_upstream_response",
        )

    title = _clean(raw.get("Title"))
    if title is None:
        raise MovieDeskError(
            "OMDb: response did not include a title",
            reason="bad_upstream_response",
        )
    imdb_raw = _clean(raw.get("imdbID"))
    imdb_id: str | None = None
    if imdb_raw and _IMDB_ID_RE.fullmatch(imdb_raw):
        imdb_id = imdb_raw.lower()
    imdb_rating, rotten_tomatoes, metacritic = _omdb_rating_values(raw)
    return {
        "title": title,
        "year": _omdb_year(raw.get("Year")),
        "rated": _omdb_text(raw.get("Rated")),
        "runtime": _omdb_text(raw.get("Runtime")),
        "genres": _omdb_list(raw.get("Genre")),
        "director": _omdb_text(raw.get("Director")),
        "actors": _omdb_list(raw.get("Actors")),
        "imdb_rating": imdb_rating,
        "imdb_votes": _commas_int(raw.get("imdbVotes")),
        "rotten_tomatoes": rotten_tomatoes,
        "metacritic": metacritic,
        "plot": _omdb_text(raw.get("Plot")),
        "awards": _omdb_text(raw.get("Awards")),
        "imdb_id": imdb_id,
    }


class MovieDeskStore:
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

    # -- settings ------------------------------------------------------------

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

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw_value = self._setting(key)
        raw = _num(raw_value)
        if raw is None or isinstance(raw_value, bool) or not float(raw).is_integer():
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _timeout_seconds(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds",
                DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS,
                MAX_TIMEOUT_SECONDS,
            )
        )

    def _key_info(self, setting_key: str, env_key: str) -> tuple[str, str]:
        """Return ``(key, source)``; the key is never returned in status output."""
        setting = str(self._setting(setting_key) or "").strip()
        if setting:
            return setting, "settings"
        try:
            env = str(os.environ.get(env_key) or "").strip()
        except Exception:
            env = ""
        if env:
            return env, "env"
        return "", "none"

    def _tmdb_key_info(self) -> tuple[str, str]:
        return self._key_info(TMDB_KEY_SETTING, TMDB_KEY_ENV)

    def _omdb_key_info(self) -> tuple[str, str]:
        return self._key_info(OMDB_KEY_SETTING, OMDB_KEY_ENV)

    def _require_tmdb_key(self) -> str:
        key, _source = self._tmdb_key_info()
        if not key:
            raise MovieDeskError(
                "TMDB API key not configured (set "
                f"{TMDB_KEY_SETTING} in plugin settings or {TMDB_KEY_ENV}; free key: "
                f"{TMDB_KEY_SIGNUP_URL}).",
                reason="missing_api_key",
            )
        return key

    def _require_omdb_key(self) -> str:
        key, _source = self._omdb_key_info()
        if not key:
            raise MovieDeskError(
                "OMDb API key not configured (set "
                f"{OMDB_KEY_SETTING} in plugin settings or {OMDB_KEY_ENV}; key: "
                f"{OMDB_DOCS_URL}).",
                reason="missing_api_key",
            )
        return key

    # -- HTTP ----------------------------------------------------------------

    def _http_error_message(self, provider: str, code: int) -> str:
        if provider == "tmdb":
            if code in (401, 403):
                return (
                    f"TMDB: HTTP {code} (API key missing or rejected; set "
                    f"{TMDB_KEY_SETTING} or {TMDB_KEY_ENV})"
                )
            if code == 404:
                return "TMDB: HTTP 404 (not found; check the tmdb_id and media_type)"
            if code == 429:
                return "TMDB: HTTP 429 (rate limited; slow down requests)"
            if code == 400:
                return "TMDB: HTTP 400 (request rejected; check the search filters)"
            if code >= 500:
                return f"TMDB: HTTP {code} (upstream server error)"
            return f"TMDB: HTTP {code}"
        if code in (401, 403):
            return (
                f"OMDb: HTTP {code} (API key missing or rejected; set "
                f"{OMDB_KEY_SETTING} or {OMDB_KEY_ENV})"
            )
        if code == 404:
            return "OMDb: HTTP 404 (not found)"
        if code == 429:
            return "OMDb: HTTP 429 (rate limited; slow down requests)"
        if code == 400:
            return "OMDb: HTTP 400 (request rejected; check the lookup parameters)"
        if code >= 500:
            return f"OMDb: HTTP {code} (upstream server error)"
        return f"OMDb: HTTP {code}"

    def _fetch_json(
        self,
        source: str,
        url: str,
        *,
        provider: str,
        keys: tuple[str, ...] = (),
    ) -> Any:
        allowed = (
            url.startswith(f"{TMDB_API_BASE}/")
            if provider == "tmdb"
            else url.startswith(f"{OMDB_API_BASE}?")
        )
        if not allowed:
            raise MovieDeskError(
                f"{source}: refusing request to an unexpected URL",
                reason="invalid_arguments",
            )
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, headers)
            except MovieDeskError as exc:
                raise MovieDeskError(
                    redact(str(exc), *keys), reason=exc.reason, status=exc.status
                ) from exc
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise MovieDeskError(
                    redact(f"{source}: request failed ({type(exc).__name__})", *keys),
                    reason="network",
                ) from exc

        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(
                request, timeout=self._timeout_seconds()
            ) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except MovieDeskError:
            raise
        except urllib.error.HTTPError as exc:
            # Never include the request URL or upstream body: the key is a query param.
            raise MovieDeskError(
                redact(self._http_error_message(provider, int(exc.code)), *keys),
                reason="http",
                status=int(exc.code),
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise MovieDeskError(
                redact(f"{source}: network error ({type(exc).__name__})", *keys),
                reason="network",
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise MovieDeskError(
                redact(f"{source}: response too large", *keys),
                reason="too_large",
            )
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise MovieDeskError(
                redact(f"{source}: response was not valid JSON", *keys),
                reason="bad_upstream_response",
            ) from exc

    def _tmdb_get(
        self, source: str, path: str, params: dict[str, Any], key: str
    ) -> dict[str, Any]:
        query = dict(params)
        query["api_key"] = key
        url = f"{TMDB_API_BASE}{path}?{urllib.parse.urlencode(query)}"
        payload = self._fetch_json(source, url, provider="tmdb", keys=(key,))
        if not isinstance(payload, dict):
            raise MovieDeskError(
                f"{source}: unexpected TMDB response shape",
                reason="bad_upstream_response",
            )
        return payload

    def _omdb_get(
        self, source: str, params: dict[str, Any], key: str
    ) -> dict[str, Any]:
        query = dict(params)
        query["apikey"] = key
        query.setdefault("plot", "short")
        query.setdefault("r", "json")
        url = f"{OMDB_API_BASE}?{urllib.parse.urlencode(query)}"
        payload = self._fetch_json(source, url, provider="omdb", keys=(key,))
        if not isinstance(payload, dict):
            raise MovieDeskError(
                f"{source}: unexpected OMDb response shape",
                reason="bad_upstream_response",
            )
        return payload

    # -- validation ----------------------------------------------------------

    def _text(
        self, value: Any, name: str, *, max_length: int, required: bool = False
    ) -> str | None:
        if value is None:
            if required:
                raise MovieDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if not isinstance(value, str):
            raise MovieDeskError(f"{name} must be text", reason="invalid_arguments")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise MovieDeskError(
                f"{name} must not contain control characters",
                reason="invalid_arguments",
            )
        text = " ".join(value.split())
        if not text:
            if required:
                raise MovieDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if len(text) > max_length:
            raise MovieDeskError(
                f"{name} must be {max_length} characters or fewer",
                reason="invalid_arguments",
            )
        return text

    def _choice(
        self, value: Any, name: str, choices: tuple[str, ...], default: str
    ) -> str:
        if value is None:
            return default
        if not isinstance(value, str):
            raise MovieDeskError(
                f"{name} must be one of: {', '.join(choices)}",
                reason="invalid_arguments",
            )
        text = value.strip().lower()
        if not text:
            return default
        if text not in choices:
            raise MovieDeskError(
                f"{name} must be one of: {', '.join(choices)}",
                reason="invalid_arguments",
            )
        return text

    def _limit(self, value: Any) -> int:
        if value is None:
            return DEFAULT_LIMIT
        if isinstance(value, bool):
            raise MovieDeskError(
                f"limit must be between 1 and {MAX_LIMIT}",
                reason="invalid_arguments",
            )
        raw = value.strip() if isinstance(value, str) else value
        try:
            number = int(raw)
        except (TypeError, ValueError):
            raise MovieDeskError(
                f"limit must be between 1 and {MAX_LIMIT}",
                reason="invalid_arguments",
            ) from None
        if isinstance(raw, float) and not raw.is_integer():
            raise MovieDeskError(
                f"limit must be between 1 and {MAX_LIMIT}",
                reason="invalid_arguments",
            )
        if number < 1 or number > MAX_LIMIT:
            raise MovieDeskError(
                f"limit must be between 1 and {MAX_LIMIT}",
                reason="invalid_arguments",
            )
        return number

    def _optional_year(self, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise MovieDeskError(
                f"year must be between {MIN_YEAR} and {MAX_YEAR}",
                reason="invalid_arguments",
            )
        raw = value.strip() if isinstance(value, str) else value
        if raw == "":
            return None
        try:
            year = int(raw)
        except (TypeError, ValueError):
            raise MovieDeskError(
                f"year must be between {MIN_YEAR} and {MAX_YEAR}",
                reason="invalid_arguments",
            ) from None
        if isinstance(raw, float) and not raw.is_integer():
            raise MovieDeskError(
                f"year must be between {MIN_YEAR} and {MAX_YEAR}",
                reason="invalid_arguments",
            )
        if year < MIN_YEAR or year > MAX_YEAR:
            raise MovieDeskError(
                f"year must be between {MIN_YEAR} and {MAX_YEAR}",
                reason="invalid_arguments",
            )
        return year

    def _tmdb_id(self, value: Any) -> int:
        if isinstance(value, bool) or value is None:
            raise MovieDeskError(
                "tmdb_id must be a positive integer", reason="invalid_arguments"
            )
        raw = value.strip() if isinstance(value, str) else value
        try:
            number = int(raw)
        except (TypeError, ValueError):
            raise MovieDeskError(
                "tmdb_id must be a positive integer", reason="invalid_arguments"
            ) from None
        if isinstance(raw, float) and not raw.is_integer():
            raise MovieDeskError(
                "tmdb_id must be a positive integer", reason="invalid_arguments"
            )
        if number < 1 or number > MAX_TMDB_ID:
            raise MovieDeskError(
                "tmdb_id must be a positive integer", reason="invalid_arguments"
            )
        return number

    def _optional_imdb_id(self, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise MovieDeskError(
                "imdb_id must look like tt1234567 (7 or 8 digits)",
                reason="invalid_arguments",
            )
        text = value.strip()
        if not text:
            return None
        if not _IMDB_ID_RE.fullmatch(text):
            raise MovieDeskError(
                "imdb_id must look like tt1234567 (7 or 8 digits)",
                reason="invalid_arguments",
            )
        return text.lower()

    # -- public operations ---------------------------------------------------

    def search(
        self,
        *,
        query: Any = None,
        year: Any = None,
        media: Any = "movie",
        limit: Any = None,
    ) -> dict[str, Any]:
        query_text = self._text(
            query, "query", max_length=MAX_QUERY_LENGTH, required=True
        )
        media_type = self._choice(media, "media", ("movie", "tv"), "movie")
        year_value = self._optional_year(year)
        count = self._limit(limit)
        key = self._require_tmdb_key()

        params: dict[str, Any] = {
            "query": query_text,
            "include_adult": "false",
            "page": 1,
        }
        if year_value is not None:
            if media_type == "movie":
                params["year"] = str(year_value)
            else:
                params["first_air_date_year"] = str(year_value)
        payload = self._tmdb_get(
            "TMDB search", f"/search/{media_type}", params, key
        )
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise MovieDeskError(
                "TMDB search: unexpected response format (missing results list)",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        skipped = 0
        for raw in raw_results:
            if len(results) >= count:
                break
            item = normalize_tmdb_item(raw, media_type)
            if item is None:
                skipped += 1
                continue
            results.append(item)
        total_results = _int(payload.get("total_results"))
        if total_results is not None and total_results < 0:
            total_results = None
        return {
            "ok": True,
            "source": "tmdb",
            "media_type": media_type,
            "query": {
                "query": query_text,
                "year": year_value,
                "media": media_type,
                "limit": count,
            },
            "count": len(results),
            "returned_by_api": len(raw_results),
            "total_results": total_results,
            "skipped": skipped,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": TMDB_ATTRIBUTION,
            "terms_url": TMDB_TERMS_URL,
            "note": TMDB_NOTE,
        }

    def detail(
        self,
        *,
        tmdb_id: Any = None,
        media_type: Any = "movie",
        query: Any = None,
    ) -> dict[str, Any]:
        chosen_media = self._choice(media_type, "media_type", ("movie", "tv"), "movie")
        ident: int | None = None
        if tmdb_id is not None:
            ident = self._tmdb_id(tmdb_id)
        query_text = self._text(query, "query", max_length=MAX_QUERY_LENGTH)
        if ident is None and query_text is None:
            raise MovieDeskError(
                "tmdb_id or query is required", reason="invalid_arguments"
            )
        key = self._require_tmdb_key()

        resolved_from_query: str | None = None
        if ident is None:
            payload = self._tmdb_get(
                "TMDB search",
                f"/search/{chosen_media}",
                {"query": query_text, "include_adult": "false", "page": 1},
                key,
            )
            raw_results = payload.get("results")
            if not isinstance(raw_results, list):
                raise MovieDeskError(
                    "TMDB search: unexpected response format (missing results list)",
                    reason="bad_upstream_response",
                )
            match = None
            for raw in raw_results:
                match = normalize_tmdb_item(raw, chosen_media)
                if match is not None:
                    break
            if match is None:
                raise MovieDeskError(
                    f"TMDB has no {chosen_media} matching query {query_text!r}.",
                    reason="not_found",
                )
            ident = match["tmdb_id"]
            resolved_from_query = query_text

        try:
            payload = self._tmdb_get(
                "TMDB detail",
                f"/{chosen_media}/{ident}",
                {"append_to_response": "credits,external_ids,recommendations"},
                key,
            )
        except MovieDeskError as exc:
            if exc.status == 404:
                raise MovieDeskError(
                    f"TMDB has no {chosen_media} with id {ident}.",
                    reason="not_found",
                ) from exc
            raise
        detail = normalize_tmdb_detail(payload, chosen_media, ident)
        return {
            "ok": True,
            "source": "tmdb",
            "media_type": chosen_media,
            "tmdb_id": ident,
            "resolved_from_query": resolved_from_query,
            "result": detail,
            "fetched_at": iso_utc(self._clock()),
            "attribution": TMDB_ATTRIBUTION,
            "terms_url": TMDB_TERMS_URL,
            "note": TMDB_DETAIL_NOTE,
        }

    def trending(
        self,
        *,
        media: Any = "movie",
        window: Any = "week",
        limit: Any = None,
    ) -> dict[str, Any]:
        media_type = self._choice(media, "media", ("movie", "tv", "all"), "movie")
        time_window = self._choice(window, "window", ("day", "week"), "week")
        count = self._limit(limit)
        key = self._require_tmdb_key()
        payload = self._tmdb_get(
            "TMDB trending", f"/trending/{media_type}/{time_window}", {}, key
        )
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise MovieDeskError(
                "TMDB trending: unexpected response format (missing results list)",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        skipped = 0
        hint = None if media_type == "all" else media_type
        for raw in raw_results:
            if len(results) >= count:
                break
            item = normalize_tmdb_item(raw, hint)
            if item is None:
                skipped += 1
                continue
            results.append(item)
        total_results = _int(payload.get("total_results"))
        if total_results is not None and total_results < 0:
            total_results = None
        return {
            "ok": True,
            "source": "tmdb",
            "media_type": media_type,
            "query": {"media": media_type, "window": time_window, "limit": count},
            "count": len(results),
            "returned_by_api": len(raw_results),
            "total_results": total_results,
            "skipped": skipped,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": TMDB_ATTRIBUTION,
            "terms_url": TMDB_TERMS_URL,
            "note": TMDB_NOTE,
        }

    def ratings(
        self,
        *,
        title: Any = None,
        imdb_id: Any = None,
        year: Any = None,
    ) -> dict[str, Any]:
        key = self._require_omdb_key()
        imdb = self._optional_imdb_id(imdb_id)
        title_text = self._text(title, "title", max_length=MAX_QUERY_LENGTH)
        if imdb is None and title_text is None:
            raise MovieDeskError(
                "provide title or imdb_id for movie_ratings",
                reason="invalid_arguments",
            )
        year_value = self._optional_year(year)
        params: dict[str, Any] = {"plot": "short"}
        if imdb is not None:
            params["i"] = imdb
            lookup_by = "imdb_id"
        else:
            params["t"] = title_text
            lookup_by = "title"
            if year_value is not None:
                params["y"] = str(year_value)
        payload = self._omdb_get("OMDb ratings", params, key)
        result = normalize_omdb_ratings(
            payload,
            lookup_by=lookup_by,
            query_title=title_text,
            query_imdb_id=imdb,
            query_year=year_value,
        )
        return {
            "ok": True,
            "source": "omdb",
            "lookup_by": lookup_by,
            "query": {
                "title": title_text,
                "imdb_id": imdb,
                "year": year_value,
            },
            "ratings": result,
            "fetched_at": iso_utc(self._clock()),
            "attribution": OMDB_ATTRIBUTION,
            "terms_url": OMDB_DOCS_URL,
            "note": OMDB_NOTE,
        }

    def status(self) -> dict[str, Any]:
        tmdb_key, tmdb_source = self._tmdb_key_info()
        omdb_key, omdb_source = self._omdb_key_info()
        timeout = self._int_setting(
            "request_timeout_seconds",
            DEFAULT_TIMEOUT_SECONDS,
            MIN_TIMEOUT_SECONDS,
            MAX_TIMEOUT_SECONDS,
        )
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": [
                "movie_status",
                "movie_search",
                "movie_detail",
                "movie_trending",
                "movie_ratings",
            ],
            "tmdb_configured": bool(tmdb_key),
            "tmdb_key_source": tmdb_source,
            "omdb_configured": bool(omdb_key),
            "omdb_key_source": omdb_source,
            "providers": {
                "tmdb": {
                    "configured": bool(tmdb_key),
                    "key_source": tmdb_source,
                    "requires_key": True,
                    "key_setting": TMDB_KEY_SETTING,
                    "key_env_var": TMDB_KEY_ENV,
                    "key_signup_url": TMDB_KEY_SIGNUP_URL,
                    "api_name": "The Movie Database (TMDB) API",
                    "api_version": "v3",
                    "base_url": TMDB_API_ROOT,
                    "docs_url": TMDB_DOCS_URL,
                    "terms_url": TMDB_TERMS_URL,
                },
                "omdb": {
                    "configured": bool(omdb_key),
                    "key_source": omdb_source,
                    "requires_key": True,
                    "optional": True,
                    "key_setting": OMDB_KEY_SETTING,
                    "key_env_var": OMDB_KEY_ENV,
                    "key_signup_url": OMDB_DOCS_URL,
                    "api_name": "OMDb API (The Open Movie Database)",
                    "base_url": OMDB_API_BASE,
                    "docs_url": OMDB_DOCS_URL,
                    "terms_url": OMDB_DOCS_URL,
                },
            },
            "endpoints": {
                "tmdb_search_movie": f"{TMDB_API_BASE}/search/movie",
                "tmdb_search_tv": f"{TMDB_API_BASE}/search/tv",
                "tmdb_movie_detail": (
                    f"{TMDB_API_BASE}/movie/{{tmdb_id}}"
                    "?append_to_response=credits,external_ids,recommendations"
                ),
                "tmdb_tv_detail": (
                    f"{TMDB_API_BASE}/tv/{{tmdb_id}}"
                    "?append_to_response=credits,external_ids,recommendations"
                ),
                "tmdb_trending": f"{TMDB_API_BASE}/trending/{{media}}/{{window}}",
                "tmdb_image": f"{TMDB_IMAGE_BASE}/{{size}}{{file_path}}",
                "omdb_lookup": (
                    f"{OMDB_API_BASE}?apikey=<redacted>"
                    "&t=<title>|i=<imdb_id>&plot=short"
                ),
            },
            "settings": {"request_timeout_seconds": timeout},
            "timeout_seconds": timeout,
            "limits": {
                "search_limit_default": DEFAULT_LIMIT,
                "search_limit_max": MAX_LIMIT,
                "trending_limit_default": DEFAULT_LIMIT,
                "trending_limit_max": MAX_LIMIT,
                "tmdb_page_size": 20,
                "query_max_chars": MAX_QUERY_LENGTH,
                "year_min": MIN_YEAR,
                "year_max": MAX_YEAR,
                "cast_top_max": MAX_CAST_TOP,
                "overview_short_max_chars": SHORT_OVERVIEW_CHARS,
                "request_timeout_seconds_min": MIN_TIMEOUT_SECONDS,
                "request_timeout_seconds_max": MAX_TIMEOUT_SECONDS,
            },
            "attribution": TMDB_ATTRIBUTION,
            "omdb_attribution": OMDB_ATTRIBUTION,
            "terms_urls": {"tmdb": TMDB_TERMS_URL, "omdb": OMDB_DOCS_URL},
            "notes": [
                "TMDB API v3 key is required for movie_search, movie_detail and "
                "movie_trending; OMDb key is required only for movie_ratings. Keys are "
                f"read from the {TMDB_KEY_SETTING} / {OMDB_KEY_SETTING} settings or the "
                f"{TMDB_KEY_ENV} / {OMDB_KEY_ENV} environment variables (the setting "
                "wins), sent only to api.themoviedb.org / www.omdbapi.com, and never "
                "echoed in status, results or errors.",
                "Verified live 2027-01-02: TMDB requests without a key or with an "
                "invalid key return HTTP 401 (status_code 7, Invalid API key); OMDb "
                "requests without a key return HTTP 401 ('No API key provided.'). "
                "Authenticated HTTP 200 responses were not live-probed without keys; "
                "normalization follows the published API schemas.",
                "TMDB attribution requirement: 'This product uses the TMDB API but is "
                "not endorsed or certified by TMDB.' TMDB API terms "
                f"({TMDB_TERMS_URL}) require that notice (and the TMDB logo in an "
                "About/Credits section), and limit caching of TMDB content to six "
                "months; this plugin stores no cache.",
                "OMDb data is contributed and maintained by its users; ratings are "
                "third-party values (IMDb, Rotten Tomatoes, Metacritic) and may be "
                f"stale or incomplete. OMDb docs/terms: {OMDB_DOCS_URL}.",
                "TMDB search results are one page of 20; limit is applied to the first "
                "page (1-20, default 10). movie_search sends year as 'year' for movies "
                "and 'first_air_date_year' for TV (both documented on /search/tv). "
                "movie_trending media=all skips TMDB person entries and returns only "
                "movie/tv items.",
                "Artwork is returned as image.tmdb.org URLs only (poster w500, "
                "backdrop w780, season poster w342); this plugin never downloads "
                "images. TMDB defaults language to en-US; no language parameter is "
                "sent. No personal data is stored, and there is no cache, telemetry, "
                "subprocess or extra dependency beyond the Python standard library.",
            ],
        }
