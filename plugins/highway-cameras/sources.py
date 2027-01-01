"""Feed constants, payload normalisation, text matching and geo helpers.

The Ontario 511 public camera feed is a paged JSON list
(``POST https://511on.ca/List/GetData/Cameras``) whose records carry a WKT point,
camera-site metadata and a list of view images (``/map/Cctv/<image id>``). The documented
developer API (``GET https://511on.ca/api/v2/get/cameras?key=...``) serves the same
cameras under different field names (``Id``, ``Latitude``, ``Views`` ...). Both shapes are
normalised to one internal camera record here:

    {id, source_id, source, type, roadway, direction, location, county, region, state,
     country, last_updated, latitude, longitude,
     views: [{image_id, description, image_url, disabled, blocked, sort_order}]}

Nothing in this module performs I/O.
"""

from __future__ import annotations

import math
import re
import unicodedata
import urllib.parse
from typing import Any, Iterable, Mapping

ONTARIO_511_HOST = "511on.ca"
ONTARIO_511_BASE = "https://511on.ca"
CAMERA_LIST_URL = "https://511on.ca/List/GetData/Cameras"
CAMERA_API_V2_URL = "https://511on.ca/api/v2/get/cameras"
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"

# One page of the public List feed. The API serves 100 rows per request; a refresh is
# normally ~10 requests for the ~980 Ontario camera sites.
PAGE_SIZE = 100
MAX_PAGES = 100

USER_AGENT = "EvaHighwayCameras/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
ATTRIBUTION = "Ontario 511 (https://511on.ca) — Open Government Licence - Ontario"
OSM_ATTRIBUTION = "© OpenStreetMap contributors (Nominatim, ODbL)"

EARTH_RADIUS_KM = 6371.0088

_WKT_POINT = re.compile(
    r"^\s*POINT\s*\(\s*(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s*\)\s*$", re.IGNORECASE
)
_CCTV_PATH = re.compile(r"^/map/Cctv/(\d+)/?$")


# ── small value coercions ──────────────────────────────────────────────────────


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_int(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("boolean is not an integer")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"not an integer: {value!r}") from exc


def _int_or(value: Any, default: int) -> int:
    try:
        return _as_int(value)
    except ValueError:
        return default


def _float_or_none(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _coord(value: Any, low: float, high: float) -> float | None:
    number = _float_or_none(value)
    if number is None or number < low or number > high:
        return None
    return number


# ── WKT and snapshot URLs ──────────────────────────────────────────────────────


def parse_wkt_point(wkt: Any) -> tuple[float, float] | None:
    """Parse ``POINT (lon lat)`` into ``(lat, lon)``; anything else is ``None``."""
    if not isinstance(wkt, str):
        return None
    match = _WKT_POINT.match(wkt)
    if match is None:
        return None
    lon = float(match.group(1))
    lat = float(match.group(2))
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        return None
    return lat, lon


def normalize_image_url(raw: Any) -> str:
    """Return the canonical snapshot URL for a view, or ``""`` when it is not a CCTV view.

    Feed records and developer-API views may carry a relative path (``/map/Cctv/815``) or
    an absolute URL on any host. Only the ``/map/Cctv/<digits>`` path is meaningful, so the
    host is discarded and the URL is rebuilt on 511on.ca — an arbitrary feed URL can never
    send this plugin to another host.
    """
    text = _clean(raw)
    if not text:
        return ""
    parsed = urllib.parse.urlsplit(text)
    path = parsed.path if parsed.scheme or parsed.netloc else text.split("?", 1)[0]
    path = path.split("#", 1)[0]
    if not path.startswith("/"):
        path = "/" + path
    match = _CCTV_PATH.match(path)
    if match is None:
        return ""
    return f"{ONTARIO_511_BASE}/map/Cctv/{match.group(1)}"


# ── payload normalisation ──────────────────────────────────────────────────────


def _normalize_view(
    image_id: int, description: Any, url: Any, *, disabled: Any = False, blocked: Any = False,
    sort_order: int = 0,
) -> dict[str, Any]:
    image_url = normalize_image_url(url)
    return {
        "image_id": image_id,
        "description": _clean(description) or "",
        "image_url": image_url,
        "disabled": bool(disabled) or not image_url,
        "blocked": bool(blocked),
        "sort_order": sort_order,
    }


def normalize_list_record(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one record from the public ``List/GetData/Cameras`` feed."""
    if not isinstance(row, Mapping):
        raise ValueError("camera record is not an object")
    cam_id = _as_int(row.get("id"))
    if cam_id <= 0:
        raise ValueError("camera record has a non-positive id")

    latitude = longitude = None
    lat_lng = row.get("latLng")
    if isinstance(lat_lng, Mapping):
        geography = lat_lng.get("geography")
        if isinstance(geography, Mapping):
            point = parse_wkt_point(geography.get("wellKnownText"))
            if point is not None:
                latitude, longitude = point

    views: list[dict[str, Any]] = []
    raw_images = row.get("images")
    if isinstance(raw_images, list):
        for position, image in enumerate(raw_images):
            if not isinstance(image, Mapping):
                continue
            try:
                image_id = _as_int(image.get("id"))
            except ValueError:
                continue
            if image_id <= 0:
                continue
            views.append(
                _normalize_view(
                    image_id,
                    image.get("description"),
                    image.get("imageUrl"),
                    disabled=image.get("disabled"),
                    blocked=image.get("blocked"),
                    sort_order=_int_or(image.get("sortOrder"), position),
                )
            )
    views.sort(key=lambda view: (view["sort_order"], view["image_id"]))

    return {
        "id": cam_id,
        "source_id": _clean(row.get("sourceId")),
        "source": _clean(row.get("source")),
        "type": _clean(row.get("type")),
        "roadway": _clean(row.get("roadway")),
        "direction": _clean(row.get("direction")),
        "location": _clean(row.get("location")),
        "county": _clean(row.get("county")),
        "region": _clean(row.get("region")),
        "state": _clean(row.get("state")),
        "country": _clean(row.get("country")),
        "last_updated": _clean(row.get("lastUpdated")),
        "latitude": latitude,
        "longitude": longitude,
        "views": views,
    }


def normalize_api_v2_record(row: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one camera from the keyed ``/api/v2/get/cameras`` response."""
    if not isinstance(row, Mapping):
        raise ValueError("camera record is not an object")
    cam_id = _as_int(row.get("Id"))
    if cam_id <= 0:
        raise ValueError("camera record has a non-positive id")

    views: list[dict[str, Any]] = []
    raw_views = row.get("Views")
    if isinstance(raw_views, list):
        for position, view in enumerate(raw_views):
            if not isinstance(view, Mapping):
                continue
            try:
                image_id = _as_int(view.get("Id"))
            except ValueError:
                continue
            if image_id <= 0:
                continue
            status = _clean(view.get("Status"))
            disabled = bool(status) and status.lower() not in ("enabled", "active")
            views.append(
                _normalize_view(
                    image_id,
                    view.get("Description"),
                    view.get("Url"),
                    disabled=disabled,
                    blocked=False,
                    sort_order=position,
                )
            )
    views.sort(key=lambda view: (view["sort_order"], view["image_id"]))

    return {
        "id": cam_id,
        "source_id": _clean(row.get("SourceId")),
        "source": _clean(row.get("Source")),
        "type": None,
        "roadway": _clean(row.get("Roadway")),
        "direction": _clean(row.get("Direction")),
        "location": _clean(row.get("Location")),
        "county": None,
        "region": None,
        "state": "Ontario",
        "country": "Canada",
        "last_updated": None,
        "latitude": _coord(row.get("Latitude"), -90.0, 90.0),
        "longitude": _coord(row.get("Longitude"), -180.0, 180.0),
        "views": views,
    }


def parse_list_page(payload: Any) -> tuple[int | None, list[Any]]:
    """Validate one ``List/GetData/Cameras`` page and return ``(records_total, data)``."""
    if not isinstance(payload, Mapping):
        raise ValueError("camera list response was not an object")
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("camera list response has no data array")
    total_raw = payload.get("recordsTotal")
    records_total: int | None = None
    if isinstance(total_raw, bool):
        records_total = None
    elif isinstance(total_raw, int) and total_raw >= 0:
        records_total = total_raw
    elif isinstance(total_raw, str) and total_raw.strip().isdigit():
        records_total = int(total_raw.strip())
    return records_total, data


def parse_api_v2_payload(payload: Any) -> list[Any]:
    if not isinstance(payload, list):
        raise ValueError("developer API response was not a list of cameras")
    return payload


def parse_nominatim_results(payload: Any) -> list[dict[str, Any]]:
    """Extract ``[{display_name, latitude, longitude}]`` from a Nominatim search response."""
    if not isinstance(payload, list):
        raise ValueError("geocoder response was not a list")
    results: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, Mapping):
            continue
        latitude = _coord(item.get("lat"), -90.0, 90.0)
        longitude = _coord(item.get("lon"), -180.0, 180.0)
        if latitude is None or longitude is None:
            continue
        results.append(
            {
                "display_name": _clean(item.get("display_name")) or _clean(item.get("name")) or "",
                "latitude": latitude,
                "longitude": longitude,
            }
        )
    return results


# ── text matching ──────────────────────────────────────────────────────────────


def normalize_text(value: Any) -> str:
    """Lower-case, accent-fold, drop apostrophes and reduce punctuation to single spaces."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("&", " and ").replace("'", "").replace("’", "")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def tokenize(value: Any) -> list[str]:
    """Normalised tokens with highway-name aliases expanded (``Hwy 401`` → ``highway 401``)."""
    text = normalize_text(value)
    text = re.sub(r"(?<=[a-z])(?=\d)", " ", text)
    return ["highway" if token == "hwy" else token for token in text.split()]


def _token_covers(token: str, candidate: str) -> bool:
    if token == candidate:
        return True
    # A numeric fragment must match exactly ("4" never matches "401"); a word fragment of
    # three or more letters may abbreviate a longer word ("gardiner" / "lakeshore" below).
    return not token.isdigit() and len(token) >= 3 and candidate.startswith(token)


def filter_matches(filter_value: Any, target_value: Any) -> bool:
    """True when every token of *filter_value* appears in *target_value*.

    Used for the ``roadway`` / ``location`` / ``county`` filters. An empty filter matches
    everything; an empty target matches nothing.
    """
    wanted = tokenize(filter_value)
    if not wanted:
        return True
    have = tokenize(target_value)
    if not have:
        return False
    available = list(have)
    for token in wanted:
        for index, candidate in enumerate(available):
            if _token_covers(token, candidate):
                del available[index]
                break
        else:
            # Closed compound spelling: one alphabetic token of 5+ letters may match the
            # compacted target ("lakeshore" against "Lake Shore Boulevard").
            if len(wanted) == 1 and len(wanted[0]) >= 5 and wanted[0].isalpha():
                if wanted[0] in "".join(have):
                    return True
            return False
    return True


def _match_penalty(q: str, q_compact: str, q_tokens: frozenset[str], text: str) -> int | None:
    """Penalty subtracted from a variant's base score, or ``None`` when nothing matches."""
    if not text or not q:
        return None
    if q == text:
        return 0
    t_compact = text.replace(" ", "")
    if len(q_compact) >= 5 and q_compact == t_compact:
        return 4
    if len(q) >= 4 and len(text) >= 4 and text.startswith(q):
        return 8
    if len(q) >= 4 and len(text) >= 4 and q.startswith(text):
        return 24
    t_tokens = text.split()
    t_set = frozenset(t_tokens)
    if q_tokens <= t_set:
        return 14 + 2 * (len(t_set) - len(q_tokens))
    if t_set <= q_tokens:
        return 26
    if len(q_compact) >= 5 and (q_compact in t_compact or t_compact in q_compact):
        return 30
    if len(q) >= 4 and (q in text or text in q):
        return 34
    shared = q_tokens & t_set
    if shared:
        return 42 + int(round(14 * (1 - len(shared) / max(len(q_tokens), len(t_set)))))
    return None


def _best_variant_score(query: str, variants: Iterable[tuple[str, int]]) -> int:
    q = normalize_text(query)
    if not q:
        return 0
    q_compact = q.replace(" ", "")
    q_tokens = frozenset(q.split())
    best = 0
    for text, base in variants:
        normalized = normalize_text(text)
        if not normalized:
            continue
        penalty = _match_penalty(q, q_compact, q_tokens, normalized)
        if penalty is None:
            continue
        best = max(best, base - penalty)
    return max(0, best)


def score_camera_query(query: Any, camera: Mapping[str, Any]) -> int:
    """How well *query* matches a camera for free-text search (0 = no match, max 100)."""
    variants: list[tuple[str, int]] = [
        (camera.get("location") or "", 100),
        (f"{camera.get('roadway') or ''} {camera.get('location') or ''}".strip(), 94),
        (camera.get("source_id") or "", 92),
        (camera.get("roadway") or "", 82),
        (camera.get("county") or "", 74),
        (camera.get("region") or "", 70),
        (camera.get("source") or "", 66),
    ]
    for view in camera.get("views") or ():
        if isinstance(view, Mapping) and view.get("description"):
            variants.append((str(view["description"]), 56))
    return _best_variant_score(str(query or ""), variants)


def score_camera_reference(reference: Any, camera: Mapping[str, Any]) -> int:
    """How well *reference* names a camera for id-or-name lookup (0 = no match, max 100).

    Location dominates; source id, joined roadway+location, roadway alone, county and region
    are progressively weaker fallbacks so a short name like "QEW" ties across every camera on
    that highway (and the caller reports it as ambiguous rather than guessing).
    """
    variants: list[tuple[str, int]] = [
        (camera.get("location") or "", 100),
        (camera.get("source_id") or "", 97),
        (f"{camera.get('roadway') or ''} {camera.get('location') or ''}".strip(), 94),
        (camera.get("roadway") or "", 80),
        (camera.get("county") or "", 68),
        (camera.get("region") or "", 64),
    ]
    return _best_variant_score(str(reference or ""), variants)


# ── geography ──────────────────────────────────────────────────────────────────


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres between two WGS84 points."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    hav = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(hav)))
