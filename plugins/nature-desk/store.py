"""iNaturalist observations for the nature-desk plugin.

Keyless biodiversity lookups against the iNaturalist public API v1
(``https://api.inaturalist.org/v1``):

- Observation search by coordinates and radius (radius is in kilometres).
- Observation detail by id.
- Taxon search by name or numeric id.

Production transport is stdlib ``urllib`` only: HTTPS, a descriptive
User-Agent, a per-request timeout and a response size cap. Tests inject a
``fetcher(url, headers)`` returning decoded JSON or monkeypatch
``urllib.request.urlopen`` so no test touches the network.

iNaturalist is citizen science: identifications are community consensus and can
be tentative or wrong, and observation/photo licences are chosen per observer
and may be absent (all rights reserved). Never assume a record is openly
licensed.
"""
from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Callable

VERSION = "0.1.0"
USER_AGENT = "Eva Nature Desk/0.1 (contact@example.invalid)"
API_BASE = "https://api.inaturalist.org/v1"
SITE_BASE = "https://www.inaturalist.org"
VERIFIED_ON = "2027-01-02"

MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_NEARBY_LIMIT = 25
DEFAULT_NEARBY_LIMIT = 15
MAX_TAXON_LIMIT = 20
DEFAULT_TAXON_LIMIT = 10
MAX_RADIUS_KM = 50.0
MIN_RADIUS_KM = 0.1
DEFAULT_RADIUS_KM = 5.0
MAX_QUERY_CHARS = 256
MAX_DESCRIPTION_CHARS = 1000
DEFAULT_QUALITY = "research"
QUALITY_GRADES = ("research", "casual", "needs_id", "all")

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "default_nearby_limit": DEFAULT_NEARBY_LIMIT,
    "default_taxon_limit": DEFAULT_TAXON_LIMIT,
}

Fetcher = Callable[[str, dict[str, str]], Any]

_PHOTO_SIZE_RE = re.compile(
    r"/(square|small|medium|large|original|thumb)\.(jpe?g|png|gif|webp)(?=$|\?)",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"<[^>]+>")


class NatureError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    """Parse a number defensively; reject booleans, NaN and infinities."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _https_url(value: Any) -> str | None:
    text = _clean(value)
    if not text:
        return None
    if text.startswith("//"):
        text = "https:" + text
    if text.lower().startswith("https://"):
        return text
    return None


class _TextExtractor(HTMLParser):
    """Collect visible text from an iNaturalist HTML description."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"br", "p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4"}:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4"}:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _strip_html(value: Any, limit: int = MAX_DESCRIPTION_CHARS) -> tuple[str | None, bool]:
    text = _clean(value)
    if not text:
        return None, False
    try:
        parser = _TextExtractor()
        parser.feed(text)
        parser.close()
        plain = " ".join(" ".join(parser.parts).split())
    except Exception:  # noqa: BLE001 - malformed HTML falls back to tag stripping
        plain = " ".join(_TAG_RE.sub(" ", text).split())
    if not plain:
        return None, False
    if len(plain) > limit:
        return plain[:limit].rstrip(), True
    return plain, False


def _photo_url(photo: Any, *, size: str = "medium") -> str | None:
    """Return an HTTPS photo URL with the size qualifier switched to ``size``."""
    if isinstance(photo, dict):
        url = _https_url(photo.get("url"))
    else:
        url = _https_url(photo)
    if not url:
        return None
    if size in {"square", "small", "medium", "large", "original", "thumb"}:
        url = _PHOTO_SIZE_RE.sub(rf"/{size}.\2", url, count=1)
    return url


def _photo_entry(photo: dict[str, Any]) -> dict[str, Any] | None:
    url = _photo_url(photo, size="medium")
    if not url:
        return None
    return {
        "url": url,
        "licence": _clean(photo.get("license_code")),
        "attribution": _clean(photo.get("attribution")),
    }


def _parse_location(raw: dict[str, Any]) -> tuple[float | None, float | None]:
    """Read lat/lon from iNaturalist's ``location`` string or Point GeoJSON."""
    location = _clean(raw.get("location"))
    if location and "," in location:
        parts = location.split(",")
        if len(parts) >= 2:
            lat = _num(parts[0])
            lon = _num(parts[1])
            if (
                lat is not None
                and lon is not None
                and -90.0 <= float(lat) <= 90.0
                and -180.0 <= float(lon) <= 180.0
            ):
                return float(lat), float(lon)
    geojson = raw.get("geojson")
    if isinstance(geojson, dict):
        coords = geojson.get("coordinates")
        if isinstance(coords, (list, tuple)) and len(coords) >= 2:
            lon = _num(coords[0])
            lat = _num(coords[1])
            if (
                lat is not None
                and lon is not None
                and -90.0 <= float(lat) <= 90.0
                and -180.0 <= float(lon) <= 180.0
            ):
                return float(lat), float(lon)
    return None, None


def _taxon_fields(taxon: Any) -> dict[str, Any] | None:
    if not isinstance(taxon, dict):
        return None
    taxon_id = _int_or_none(taxon.get("id"))
    name = _clean(taxon.get("name"))
    if taxon_id is None and not name:
        return None
    return {
        "id": taxon_id,
        "name": name,
        "common_name": _clean(taxon.get("preferred_common_name")),
        "rank": _clean(taxon.get("rank")),
        "iconic_taxon": _clean(taxon.get("iconic_taxon_name")),
    }


def normalize_observation(raw: Any) -> dict[str, Any] | None:
    """Normalize one observation-search result into the nearby shape."""
    if not isinstance(raw, dict):
        return None
    obs_id = _int_or_none(raw.get("id"))
    if obs_id is None or obs_id <= 0:
        return None
    taxon = raw.get("taxon") if isinstance(raw.get("taxon"), dict) else {}
    user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    lat, lon = _parse_location(raw)
    photo_url = None
    photos = raw.get("photos")
    if isinstance(photos, list):
        for photo in photos:
            if isinstance(photo, dict):
                photo_url = _photo_url(photo, size="medium")
                if photo_url:
                    break
    return {
        "id": obs_id,
        "observed_on": _clean(raw.get("observed_on")),
        "common_name": _clean(taxon.get("preferred_common_name")),
        "scientific_name": _clean(taxon.get("name")),
        "iconic_taxon": _clean(taxon.get("iconic_taxon_name")),
        "place_guess": _clean(raw.get("place_guess")),
        "lat": lat,
        "lon": lon,
        "user": _clean(user.get("login")),
        "url": f"{SITE_BASE}/observations/{obs_id}",
        "photo_url": photo_url,
        "quality_grade": _clean(raw.get("quality_grade")),
        "licence": _clean(raw.get("license_code")),
        "obscured": bool(raw.get("obscured")),
    }


def normalize_observation_detail(raw: Any) -> dict[str, Any] | None:
    """Normalize one observation-detail result."""
    if not isinstance(raw, dict):
        return None
    obs_id = _int_or_none(raw.get("id"))
    if obs_id is None or obs_id <= 0:
        return None
    user = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    lat, lon = _parse_location(raw)
    description_short, description_truncated = _strip_html(
        raw.get("description"), MAX_DESCRIPTION_CHARS
    )
    photos: list[dict[str, Any]] = []
    raw_photos = raw.get("photos")
    if isinstance(raw_photos, list):
        for photo in raw_photos:
            if isinstance(photo, dict):
                entry = _photo_entry(photo)
                if entry is not None:
                    photos.append(entry)
    return {
        "id": obs_id,
        "species_guess": _clean(raw.get("species_guess")),
        "taxon": _taxon_fields(raw.get("taxon")),
        "observed_on": _clean(raw.get("observed_on")),
        "place_guess": _clean(raw.get("place_guess")),
        "description_short": description_short,
        "description_truncated": description_truncated,
        "photos": photos,
        "url": f"{SITE_BASE}/observations/{obs_id}",
        "licence": _clean(raw.get("license_code")),
        "quality_grade": _clean(raw.get("quality_grade")),
        "lat": lat,
        "lon": lon,
        "user": _clean(user.get("login")),
        "obscured": bool(raw.get("obscured")),
        "source": "iNaturalist",
        "verified_on": VERIFIED_ON,
    }


def normalize_taxon(raw: Any) -> dict[str, Any] | None:
    """Normalize one taxon search result into the plugin's stable shape."""
    if not isinstance(raw, dict):
        return None
    taxon_id = _int_or_none(raw.get("id"))
    name = _clean(raw.get("name"))
    if taxon_id is None or taxon_id <= 0 or not name:
        return None
    return {
        "id": taxon_id,
        "name": name,
        "common_name": _clean(raw.get("preferred_common_name")),
        "rank": _clean(raw.get("rank")),
        "observations_count": _int_or_none(raw.get("observations_count")),
        "iconic_taxon": _clean(raw.get("iconic_taxon_name")),
        "url": f"{SITE_BASE}/taxa/{taxon_id}",
    }


def _decode_json(body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise NatureError(
                "Upstream sent an unreadable gzip response.",
                reason="bad_upstream_response",
            ) from exc
    if len(body) > MAX_BODY_BYTES:
        raise NatureError("Response too large.", reason="too_large")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise NatureError(
            "Upstream response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


class NatureStore:
    def __init__(self, services: Any = None, *, fetcher: Fetcher | None = None) -> None:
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
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _default_nearby_limit(self) -> int:
        return self._int_setting(
            "default_nearby_limit", DEFAULT_NEARBY_LIMIT, 1, MAX_NEARBY_LIMIT
        )

    def _default_taxon_limit(self) -> int:
        return self._int_setting(
            "default_taxon_limit", DEFAULT_TAXON_LIMIT, 1, MAX_TAXON_LIMIT
        )

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(self, source: str, url: str) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, dict(headers))
            except NatureError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise NatureError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise NatureError(f"{source}: response too large", reason="too_large")
                return _decode_json(body)
        except NatureError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            if code == 429:
                raise NatureError(
                    f"{source}: rate limit exceeded (HTTP 429); retry later",
                    reason="rate_limit",
                ) from exc
            if code == 404:
                raise NatureError(f"{source}: not found (HTTP 404)", reason="not_found") from exc
            raise NatureError(f"{source}: HTTP {code}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise NatureError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise NatureError(
                f"{source}: response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- validation -----------------------------------------------------------

    @staticmethod
    def _coordinate(value: Any, name: str, low: float, high: float) -> float:
        number = _num(value)
        if number is None or not low <= float(number) <= high:
            raise NatureError(
                f"{name} must be a number between {low:g} and {high:g}.",
                reason="invalid_coordinate",
            )
        return float(number)

    @staticmethod
    def _radius(value: Any) -> float:
        if value is None:
            return DEFAULT_RADIUS_KM
        number = _num(value)
        if number is None or not MIN_RADIUS_KM <= float(number) <= MAX_RADIUS_KM:
            raise NatureError(
                f"radius_km must be between {MIN_RADIUS_KM:g} and {MAX_RADIUS_KM:g} km.",
                reason="invalid_radius",
            )
        return float(number)

    @staticmethod
    def _quality(value: Any) -> str:
        text = _clean(value) if value is not None else DEFAULT_QUALITY
        quality = (text or "").lower()
        if quality not in QUALITY_GRADES:
            raise NatureError(
                "quality must be one of: research, casual, needs_id, all.",
                reason="invalid_quality",
            )
        return quality

    @staticmethod
    def _limit(value: Any, default: int, high: int) -> int:
        if value is None:
            return default
        number = _int_or_none(value)
        if number is None:
            raise NatureError("limit must be a positive integer.", reason="invalid_limit")
        return max(1, min(high, number))

    @staticmethod
    def _observation_id(value: Any) -> int:
        if isinstance(value, bool) or value is None:
            raise NatureError(
                "Observation id must be a positive integer.", reason="invalid_id"
            )
        if isinstance(value, str):
            text = value.strip()
            if not text.isascii() or not text.isdigit():
                raise NatureError(
                    "Observation id must be a positive integer.", reason="invalid_id"
                )
            number = int(text)
        elif isinstance(value, int):
            number = value
        else:
            raise NatureError(
                "Observation id must be a positive integer.", reason="invalid_id"
            )
        if number <= 0:
            raise NatureError(
                "Observation id must be a positive integer.", reason="invalid_id"
            )
        return number

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "nature-desk",
            "version": VERSION,
            "keyless": True,
            "verified_on": VERIFIED_ON,
            "sources": {
                "observations": {
                    "name": "iNaturalist Observation Search",
                    "endpoint": f"{API_BASE}/observations",
                    "method": "GET",
                    "params": [
                        "lat",
                        "lng",
                        "radius",
                        "per_page",
                        "order_by",
                        "taxon_name",
                        "quality_grade",
                    ],
                    "radius_unit": "km",
                },
                "observation_detail": {
                    "name": "iNaturalist Observation Details",
                    "endpoint": f"{API_BASE}/observations/{{id}}",
                    "method": "GET",
                },
                "taxa": {
                    "name": "iNaturalist Taxon Search",
                    "endpoint": f"{API_BASE}/taxa",
                    "method": "GET",
                    "params": ["q", "per_page"],
                },
                "taxon_detail": {
                    "name": "iNaturalist Taxon Details",
                    "endpoint": f"{API_BASE}/taxa/{{id}}",
                    "method": "GET",
                },
                "places_autocomplete": {
                    "name": "iNaturalist Place Autocomplete",
                    "endpoint": f"{API_BASE}/places/autocomplete",
                    "method": "GET",
                    "params": ["q"],
                    "note": (
                        "/v1/places?q= returned HTTP 404 on 2027-01-02; "
                        "/v1/places/autocomplete?q= works keyless (not exposed as a tool)."
                    ),
                },
            },
            "coverage": (
                "Global citizen-science observations; observation density and "
                "taxon coverage vary widely by place and season."
            ),
            "limits": {
                "radius_km_min": MIN_RADIUS_KM,
                "radius_km_max": MAX_RADIUS_KM,
                "radius_km_default": DEFAULT_RADIUS_KM,
                "nearby_limit_max": MAX_NEARBY_LIMIT,
                "default_nearby_limit": self._default_nearby_limit(),
                "taxon_limit_max": MAX_TAXON_LIMIT,
                "default_taxon_limit": self._default_taxon_limit(),
                "query_max_chars": MAX_QUERY_CHARS,
                "description_max_chars": MAX_DESCRIPTION_CHARS,
                "response_bytes_max": MAX_BODY_BYTES,
                "api_throttle": (
                    "iNaturalist throttles at 100 requests/minute; it asks callers to "
                    "stay at or below 60/minute and under 10,000/day."
                ),
            },
            "settings": {
                "request_timeout_seconds": self._timeout(),
                "default_nearby_limit": self._default_nearby_limit(),
                "default_taxon_limit": self._default_taxon_limit(),
            },
            "timeout_seconds": self._timeout(),
            "user_agent": USER_AGENT,
            "attribution": (
                "iNaturalist — https://www.inaturalist.org (observations and photos "
                "belong to their contributors; licences vary per record)"
            ),
            "licence": {
                "observations": (
                    "Mixed: each observer chooses a licence (e.g. CC0, CC BY, CC BY-NC) "
                    "or none; null license_code means no open licence (all rights reserved)."
                ),
                "photos": (
                    "Each photo carries its own licence_code and attribution; photos on "
                    "inaturalist-open-data are open-licensed, photos on "
                    "static.inaturalist.org are not."
                ),
                "data": (
                    "Check each observation's and photo's licence before reuse; do not "
                    "assume open licensing for all iNaturalist data."
                ),
                "code": "MIT",
            },
            "caveats": [
                "Citizen science: observations are community-contributed and identifications are community consensus; IDs can be wrong or tentative, especially needs_id records and species-level guesses.",
                "Research grade is a community quality signal, not a guarantee of correct identification.",
                "Observation and photo licences vary per observer; null licence means no open licence. Check the record's licence before reuse.",
                "Coordinates may be obscured for sensitive taxa (obscured=true); place_guess is a free-text locality, not an administrative boundary.",
                "Common names depend on locale and place preference; use the scientific name for clarity.",
                "Not for emergency, navigation, legal, medical or biosecurity decisions; consult local experts or official authorities.",
            ],
            "notes": [
                "Verified live 2027-01-02: /v1/observations accepts lat, lng, radius (kilometres), per_page, order_by=observed_on, taxon_name and quality_grade=research|casual|needs_id (omitting quality_grade returns all grades; quality_grade=all is not a valid upstream value and returned zero results).",
                "Verified live 2027-01-02: /v1/taxa?q=&per_page=, /v1/taxa/{id} and /v1/observations/{id} return {total_results, page, per_page, results}; an unknown observation id returns HTTP 200 with an empty results list, mapped to not_found.",
                "/v1/places?q= is not a route (HTTP 404); /v1/places/autocomplete?q= works (verified) but places are not needed by these four tools.",
                "Photo URLs are upgraded from square to medium (max 500 px) by replacing the size qualifier; the hosting domain signals whether the photo is openly licensed.",
                "No API key, telemetry, subprocesses or local files; calls contact only api.inaturalist.org over HTTPS.",
            ],
        }

    # -- nearby ---------------------------------------------------------------

    def nearby(
        self,
        lat: Any,
        lon: Any,
        *,
        radius_km: Any = None,
        taxon_name: Any = None,
        quality: Any = DEFAULT_QUALITY,
        limit: Any = None,
    ) -> dict[str, Any]:
        lat_f = self._coordinate(lat, "lat", -90.0, 90.0)
        lon_f = self._coordinate(lon, "lon", -180.0, 180.0)
        radius_f = self._radius(radius_km)
        quality_text = self._quality(quality)
        limit_n = self._limit(limit, self._default_nearby_limit(), MAX_NEARBY_LIMIT)

        taxon_text: str | None = None
        if taxon_name is not None:
            taxon_text = _clean(taxon_name)
            if not taxon_text:
                raise NatureError(
                    "taxon_name must not be empty when provided.", reason="invalid_taxon"
                )
            if len(taxon_text) > MAX_QUERY_CHARS:
                raise NatureError(
                    f"taxon_name is too long (max {MAX_QUERY_CHARS} characters).",
                    reason="invalid_taxon",
                )

        query: dict[str, Any] = {
            "lat": lat_f,
            "lng": lon_f,
            "radius": radius_f,
            "per_page": limit_n,
            "order_by": "observed_on",
        }
        if quality_text != "all":
            query["quality_grade"] = quality_text
        if taxon_text:
            query["taxon_name"] = taxon_text
        url = f"{API_BASE}/observations?{urllib.parse.urlencode(query)}"

        payload = self._fetch_json("observations", url)
        if not isinstance(payload, dict):
            raise NatureError(
                "observations: unexpected response format", reason="bad_upstream_response"
            )
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise NatureError(
                "observations: response did not include a results list",
                reason="bad_upstream_response",
            )
        items: list[dict[str, Any]] = []
        for raw in raw_results:
            normalized = normalize_observation(raw)
            if normalized is not None:
                items.append(normalized)
            if len(items) >= limit_n:
                break
        total = _int_or_none(payload.get("total_results"))
        return {
            "ok": True,
            "plugin": "nature-desk",
            "lat": lat_f,
            "lon": lon_f,
            "radius_km": radius_f,
            "taxon_name": taxon_text,
            "quality": quality_text,
            "limit": limit_n,
            "count": len(items),
            "total_results": total,
            "results": items,
            "source": "iNaturalist",
            "verified_on": VERIFIED_ON,
            "attribution": (
                "iNaturalist — https://www.inaturalist.org "
                "(licences vary per observation and photo)"
            ),
            "caveats": [
                "Citizen-science observations: community identifications may be tentative or wrong.",
                "Observation and photo licences vary per observer; null licence means no open licence.",
            ],
        }

    # -- taxon search ---------------------------------------------------------

    def taxon(self, query: Any, *, limit: Any = None) -> dict[str, Any]:
        text = _clean(query)
        if not text:
            raise NatureError("Taxon query must not be empty.", reason="invalid_query")
        if len(text) > MAX_QUERY_CHARS:
            raise NatureError(
                f"Taxon query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        limit_n = self._limit(limit, self._default_taxon_limit(), MAX_TAXON_LIMIT)
        params = urllib.parse.urlencode({"q": text, "per_page": limit_n})
        url = f"{API_BASE}/taxa?{params}"
        payload = self._fetch_json("taxa", url)
        if not isinstance(payload, dict):
            raise NatureError(
                "taxa: unexpected response format", reason="bad_upstream_response"
            )
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise NatureError(
                "taxa: response did not include a results list",
                reason="bad_upstream_response",
            )
        items: list[dict[str, Any]] = []
        for raw in raw_results:
            normalized = normalize_taxon(raw)
            if normalized is not None:
                items.append(normalized)
            if len(items) >= limit_n:
                break
        total = _int_or_none(payload.get("total_results"))
        return {
            "ok": True,
            "plugin": "nature-desk",
            "query": text,
            "limit": limit_n,
            "count": len(items),
            "total_results": total,
            "results": items,
            "source": "iNaturalist",
            "verified_on": VERIFIED_ON,
            "attribution": "iNaturalist — https://www.inaturalist.org",
            "notes": [
                "iNaturalist taxon search matches names starting with the query (or an exact numeric taxon id), ranked by observations_count.",
                "Common names depend on locale/place preference; scientific names are the taxon name.",
            ],
        }

    # -- observation detail ---------------------------------------------------

    def observation(self, obs_id: Any) -> dict[str, Any]:
        number = self._observation_id(obs_id)
        url = f"{API_BASE}/observations/{number}"
        payload = self._fetch_json("observation", url)
        if not isinstance(payload, dict):
            raise NatureError(
                "observation: unexpected response format",
                reason="bad_upstream_response",
            )
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise NatureError(
                "observation: response did not include a results list",
                reason="bad_upstream_response",
            )
        if not raw_results:
            raise NatureError(
                f"Observation {number} was not found on iNaturalist.",
                reason="not_found",
            )
        detail = normalize_observation_detail(raw_results[0])
        if detail is None:
            raise NatureError(
                "observation: response was missing observation data",
                reason="bad_upstream_response",
            )
        return detail
