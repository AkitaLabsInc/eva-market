"""Core service for the art-desk plugin.

Museum collection discovery over three keyless open-access APIs:

- The Metropolitan Museum of Art Collection API (paginated v1.1 search + v1 objects)
- Art Institute of Chicago Artworks API (v1 search + detail, IIIF image URLs)
- Cleveland Museum of Art Open Access API (search + detail)

Production uses only the Python standard library (urllib) with HTTPS-only requests,
a descriptive User-Agent, a per-request timeout and a response size cap. Image URLs
are constructed or passed through as references; the plugin never downloads images.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Mapping

from hermes_sdk import Services

PLUGIN_NAME = "art-desk"
VERSION = "0.1.0"
TOOLSET = "art-desk"
VERIFIED_ON = "2027-01-02"

DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 60
MAX_BODY_BYTES = 4 * 1024 * 1024
USER_AGENT = (
    "Eva Art Desk/0.1 (+https://github.com/AkitaLabsInc/eva-market) "
    "(contact@example.invalid)"
)

DEFAULT_LIMIT = 10
MAX_LIMIT = 25
MET_DETAIL_FETCH_CAP = 8
MAX_QUERY_CHARS = 200

SOURCES = ("met", "aic", "cleveland")
SOURCE_LABELS = {
    "met": "The Metropolitan Museum of Art",
    "aic": "Art Institute of Chicago",
    "cleveland": "Cleveland Museum of Art",
}

# ── endpoints ──────────────────────────────────────────────────────────────────

MET_API_ROOT = "https://collectionapi.metmuseum.org/public/collection"
# The legacy /v1/search endpoint was retired on 2026-10-01 (HTTP 410); v1.1 is
# paginated via offset and limit (default 100, maximum 500) and returns IDs only.
MET_SEARCH_URL = f"{MET_API_ROOT}/v1.1/search"
MET_LEGACY_SEARCH_URL = f"{MET_API_ROOT}/v1/search"
MET_OBJECT_URL = f"{MET_API_ROOT}/v1/objects/{{object_id}}"

AIC_API_ROOT = "https://api.artic.edu/api/v1"
AIC_SEARCH_URL = f"{AIC_API_ROOT}/artworks/search"
AIC_ARTWORK_URL = f"{AIC_API_ROOT}/artworks/{{artwork_id}}"
AIC_DEFAULT_IIIF_URL = "https://www.artic.edu/iiif/2"
AIC_DEFAULT_SITE_URL = "https://www.artic.edu"
AIC_IMAGE_SUFFIX = "/full/400,/0/default.jpg"
AIC_SEARCH_FIELDS = (
    "id,title,image_id,artist_display,date_display,department_title,"
    "is_public_domain,medium_display"
)
AIC_DETAIL_FIELDS = (
    "id,title,image_id,artist_display,date_display,department_title,"
    "is_public_domain,medium_display,credit_line,dimensions,"
    "classification_title,main_reference_number,place_of_origin,"
    "artwork_type_title"
)

CLEVELAND_API_ROOT = "https://openaccess-api.clevelandart.org/api/artworks"
CLEVELAND_SEARCH_URL = f"{CLEVELAND_API_ROOT}/"
CLEVELAND_DETAIL_URL = f"{CLEVELAND_API_ROOT}/{{artwork_id}}"

ATTRIBUTION = (
    "Artwork metadata and image URLs come from the Met Collection API "
    "(collectionapi.metmuseum.org), the Art Institute of Chicago API "
    "(api.artic.edu) and the Cleveland Museum of Art Open Access API "
    "(openaccess-api.clevelandart.org). Always cite each object_url; image URLs "
    "are references only and are never downloaded by the plugin."
)

_ID_RE = re.compile(r"^[0-9]{1,12}$")


class ArtError(RuntimeError):
    """One artwork lookup or museum API request that could not be answered."""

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


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clip(value: Any, limit: int = 500) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _first_line(value: Any) -> str | None:
    for line in str(value or "").splitlines():
        cleaned = " ".join(line.split())
        if cleaned:
            return cleaned
    return None


def _safe_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 700:
        return None
    if not text.lower().startswith(("http://", "https://")):
        return None
    return text


def _first_url(*values: Any) -> str | None:
    for value in values:
        url = _safe_url(value)
        if url:
            return url
    return None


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
        for key in ("message", "detail", "error", "msg"):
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
    headers: Mapping[str, str] | None = None,
    api_name: str = "Art API",
) -> Any:
    """Send one HTTPS request and return parsed JSON, or raise :class:`ArtError`."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ArtError(
            f"Refusing a request that is not HTTPS ({api_name}).",
            reason="invalid_url",
        )
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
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
        reason = (
            "rate_limited"
            if status == 429
            else ("not_found" if status == 404 else "http_error")
        )
        raise ArtError(
            f"{api_name} request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise ArtError(
            f"{api_name} request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise ArtError(
            f"{api_name} response exceeded the size cap.",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ArtError(
            f"{api_name} returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── validation ─────────────────────────────────────────────────────────────────


def _clean_query(value: Any) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        raise ArtError("query must not be empty.", reason="invalid_query")
    if len(text) > MAX_QUERY_CHARS:
        raise ArtError(
            f"query must be {MAX_QUERY_CHARS} characters or fewer.",
            reason="invalid_query",
        )
    return text


def _clean_limit(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        raise ArtError(
            f"limit must be an integer between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        )
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ArtError(
            f"limit must be an integer between 1 and {MAX_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if number < 1 or number > MAX_LIMIT:
        raise ArtError(
            f"limit must be between 1 and {MAX_LIMIT}.", reason="invalid_limit"
        )
    return number


def _clean_source(value: Any, *, allow_all: bool) -> str:
    source = str(value or "").strip().lower()
    choices = SOURCES + (("all",) if allow_all else ())
    if source not in choices:
        wanted = "met|aic|cleveland|all" if allow_all else "met|aic|cleveland"
        raise ArtError(
            f"source must be one of {wanted}.", reason="invalid_source"
        )
    return source


def _clean_id(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    if not text or len(text) > 12 or not _ID_RE.match(text) or int(text) < 1:
        raise ArtError(
            "id must be a positive numeric artwork id (digits only).",
            reason="invalid_id",
        )
    return text


# ── status ─────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    timeout = timeout_seconds(services)
    return {
        "ok": True,
        "plugin": PLUGIN_NAME,
        "version": VERSION,
        "toolset": TOOLSET,
        "keyless": True,
        "verified_on": VERIFIED_ON,
        "sources": {
            "met": {
                "label": SOURCE_LABELS["met"],
                "api": "Met Collection API",
                "search_endpoint": MET_SEARCH_URL
                + "?q=&hasImages=true&offset=0&limit=",
                "detail_endpoint": MET_OBJECT_URL.format(object_id="{objectID}"),
                "coverage": (
                    "Met collection records with images (hasImages=true); "
                    "Open Access status is flagged per object by isPublicDomain."
                ),
                "limits": {
                    "api_search_limit_max": 500,
                    "plugin_detail_fetch_cap": MET_DETAIL_FETCH_CAP,
                },
                "licensing": (
                    "Images and data flagged isPublicDomain=true are Met Open "
                    "Access (CC0). Other records are not open access — check the "
                    "object page before reuse."
                ),
                "attribution": (
                    "The Metropolitan Museum of Art Collection API — cite the "
                    "object URL (objectURL)."
                ),
                "verification": (
                    "Live 2027-01-02: /v1.1/search?q=Monet&hasImages=true with "
                    "offset/limit returned HTTP 200 {total,objectIDs}; "
                    "/v1/objects/437980 returned HTTP 200; missing object "
                    "returned HTTP 404. Legacy /v1/search returned HTTP 410 "
                    "('retired on 2026-10-01'), so it is not used."
                ),
            },
            "aic": {
                "label": SOURCE_LABELS["aic"],
                "api": "Art Institute of Chicago Artworks API",
                "search_endpoint": AIC_SEARCH_URL + "?q=&limit=&page=&fields=",
                "detail_endpoint": AIC_ARTWORK_URL.format(artwork_id="{id}")
                + "?fields=",
                "image_pattern": "{iiif_url}/{image_id}" + AIC_IMAGE_SUFFIX,
                "coverage": (
                    "Art Institute of Chicago artworks searchable by free text; "
                    "public-domain status is flagged per object by "
                    "is_public_domain."
                ),
                "limits": {
                    "plugin_max_limit": MAX_LIMIT,
                    "image_width_px": 400,
                },
                "licensing": (
                    "Works flagged is_public_domain=true are public domain and "
                    "AIC publishes their images under CC0. Other works may be "
                    "under copyright — check the object page before reuse."
                ),
                "attribution": (
                    "Art Institute of Chicago API — cite the object URL "
                    "(https://www.artic.edu/artworks/{id})."
                ),
                "verification": (
                    "Live 2027-01-02: every request to api.artic.edu (search, "
                    "detail and the public website, including from a real "
                    "browser) returned HTTP 403 with a Cloudflare 'Just a "
                    "moment...' bot challenge from this host. Endpoint paths, "
                    "fields and config.iiif_url follow the documented AIC "
                    "API v1 schema but could not be live-confirmed; the plugin "
                    "reports HTTP 403 as a per-source error/partial result."
                ),
            },
            "cleveland": {
                "label": SOURCE_LABELS["cleveland"],
                "api": "Cleveland Museum of Art Open Access API",
                "search_endpoint": CLEVELAND_SEARCH_URL
                + "?q=&limit=&has_image=1",
                "detail_endpoint": CLEVELAND_DETAIL_URL.format(
                    artwork_id="{id}"
                ),
                "coverage": (
                    "Cleveland Museum of Art collection records with images "
                    "(has_image=1); share_license_status reports the licence "
                    "per object (CC0 for Open Access)."
                ),
                "limits": {"plugin_max_limit": MAX_LIMIT},
                "licensing": (
                    "share_license_status=CC0 marks Open Access works "
                    "dedicated to the public domain under CC0. Other values "
                    "(for example Copyrighted) mean check the object page "
                    "before reuse."
                ),
                "attribution": (
                    "Cleveland Museum of Art Open Access API — cite the "
                    "object URL (url)."
                ),
                "verification": (
                    "Live 2027-01-02: search?q=Monet&limit=2&has_image=1 "
                    "returned HTTP 200 {info:{total},data:[...]}; "
                    "/api/artworks/135382 returned HTTP 200 {data:{...}} with "
                    "share_license_status=CC0, images.web.url and url; missing "
                    "id returned HTTP 404."
                ),
            },
        },
        "limits": {
            "default_limit": DEFAULT_LIMIT,
            "max_limit": MAX_LIMIT,
            "met_detail_fetch_cap": MET_DETAIL_FETCH_CAP,
            "max_query_chars": MAX_QUERY_CHARS,
        },
        "timeout_seconds": timeout,
        "attribution": ATTRIBUTION,
        "licensing_notes": [
            "Open access varies per object: check the object page and the "
            "source's public-domain/licence flag before reusing an image or text.",
            "Met: isPublicDomain=true is Open Access (CC0); otherwise rights may "
            "be held by others.",
            "AIC: is_public_domain=true is public domain (CC0 images); "
            "otherwise check the object page.",
            "Cleveland: share_license_status=CC0 is Open Access; any other "
            "value (e.g. Copyrighted) is not.",
            "Always cite the object_url; the plugin returns image URLs only and "
            "never downloads images.",
        ],
        "notes": [
            "The Met legacy /v1/search endpoint was retired on 2026-10-01 "
            "(HTTP 410); art_search uses the paginated /v1.1/search with "
            "hasImages=true and offset/limit.",
            "The Met search API returns object IDs only, so art_search fetches "
            f"details for at most the top {MET_DETAIL_FETCH_CAP} hits per call "
            "(extra 404 ids are skipped with a note).",
            "AIC calls from this host on 2027-01-02 hit a Cloudflare bot "
            "challenge (HTTP 403); art_search keeps other sources' results and "
            "reports aic in errors/partial.",
            "No API keys are used; read-only HTTPS GET requests only, with a "
            "response size cap, no telemetry, no subprocesses, no disk writes.",
        ],
    }


# ── normalization ──────────────────────────────────────────────────────────────


def _met_license_note(public_domain: bool | None) -> str:
    if public_domain is True:
        return (
            "Met Open Access: isPublicDomain=true — image and metadata are "
            "released under CC0; credit The Metropolitan Museum of Art and cite "
            "the object page."
        )
    if public_domain is False:
        return (
            "Not flagged public domain (isPublicDomain=false) — rights may be "
            "held by others; check the object page before reuse."
        )
    return "No public-domain flag reported — check the object page before reuse."


def _aic_license_note(public_domain: bool | None) -> str:
    if public_domain is True:
        return (
            "AIC public domain: is_public_domain=true — image and metadata are "
            "published under CC0; cite the object page."
        )
    if public_domain is False:
        return (
            "Not flagged public domain (is_public_domain=false) — rights may be "
            "held by others; check the object page before reuse."
        )
    return "No public-domain flag reported — check the object page before reuse."


def _cleveland_license_note(license_status: str | None) -> str:
    if license_status is None:
        return "No license status reported — check the object page before reuse."
    if license_status.strip().upper() == "CC0":
        return (
            "Cleveland Museum of Art Open Access: share_license_status=CC0 — "
            "released under CC0; cite the object page."
        )
    return (
        f"License status {license_status!r} is not CC0 — check the object page "
        "before reuse."
    )


def _normalize_met(data: Mapping[str, Any], *, detail: bool = False) -> dict[str, Any]:
    object_id = data.get("objectID")
    public_domain = data.get("isPublicDomain")
    if not isinstance(public_domain, bool):
        public_domain = None
    item: dict[str, Any] = {
        "source": "met",
        "id": str(object_id) if object_id is not None else None,
        "title": _text(data.get("title")),
        "artist": _text(data.get("artistDisplayName")),
        "date": _text(data.get("objectDate")),
        "medium": _text(data.get("medium")),
        "department": _text(data.get("department")),
        "classification": _text(data.get("classification")),
        "public_domain": public_domain,
        "image_url": _first_url(
            data.get("primaryImageSmall"), data.get("primaryImage")
        ),
        "object_url": _safe_url(data.get("objectURL")),
    }
    if detail:
        item.update(
            {
                "artist_bio": _text(data.get("artistDisplayBio")),
                "credit_line": _text(data.get("creditLine")),
                "dimensions": _text(data.get("dimensions")),
                "accession_number": _text(data.get("accessionNumber")),
                "image_url_full": _safe_url(data.get("primaryImage")),
                "license_note": _met_license_note(public_domain),
            }
        )
    return item


def _aic_image_url(iiif_url: Any, image_id: Any) -> str | None:
    if not image_id:
        return None
    base = str(iiif_url or "").strip()
    if not base.lower().startswith("https://"):
        base = AIC_DEFAULT_IIIF_URL
    base = base.rstrip("/")
    return f"{base}/{urllib.parse.quote(str(image_id), safe='')}{AIC_IMAGE_SUFFIX}"


def _aic_object_url(website_url: Any, artwork_id: Any) -> str | None:
    if artwork_id is None:
        return None
    base = str(website_url or "").strip()
    if not base.lower().startswith("https://"):
        base = AIC_DEFAULT_SITE_URL
    return f"{base.rstrip('/')}/artworks/{artwork_id}"


def _normalize_aic(
    data: Mapping[str, Any],
    *,
    iiif_url: Any = None,
    website_url: Any = None,
    detail: bool = False,
) -> dict[str, Any]:
    raw_artist = data.get("artist_display")
    public_domain = data.get("is_public_domain")
    if not isinstance(public_domain, bool):
        public_domain = None
    artwork_id = data.get("id")
    item: dict[str, Any] = {
        "source": "aic",
        "id": str(artwork_id) if artwork_id is not None else None,
        "title": _text(data.get("title")),
        "artist": _first_line(raw_artist),
        "date": _text(data.get("date_display")),
        "medium": _text(data.get("medium_display")),
        "department": _text(data.get("department_title")),
        "classification": _text(
            data.get("classification_title") or data.get("artwork_type_title")
        ),
        "public_domain": public_domain,
        "image_url": _aic_image_url(iiif_url, data.get("image_id")),
        "object_url": _aic_object_url(website_url, artwork_id),
    }
    if detail:
        item.update(
            {
                "artist_display": _text(raw_artist),
                "credit_line": _text(data.get("credit_line")),
                "dimensions": _text(data.get("dimensions")),
                "main_reference_number": _text(
                    data.get("main_reference_number")
                ),
                "place_of_origin": _text(data.get("place_of_origin")),
                "license_note": _aic_license_note(public_domain),
            }
        )
    return item


def _normalize_cleveland(
    data: Mapping[str, Any], *, detail: bool = False
) -> dict[str, Any]:
    creators: list[str] = []
    for creator in data.get("creators") or []:
        if isinstance(creator, dict):
            description = _text(creator.get("description"))
            if description:
                creators.append(description)
    license_status = _text(data.get("share_license_status"))
    if license_status is None:
        public_domain: bool | None = None
    else:
        public_domain = license_status.strip().upper() == "CC0"
    images = data.get("images") if isinstance(data.get("images"), dict) else {}
    web = images.get("web") if isinstance(images.get("web"), dict) else {}
    artwork_id = data.get("id")
    item: dict[str, Any] = {
        "source": "cleveland",
        "id": str(artwork_id) if artwork_id is not None else None,
        "title": _text(data.get("title")),
        "artist": creators[0] if creators else None,
        "date": _text(data.get("creation_date")),
        "medium": _text(data.get("technique")),
        "department": _text(data.get("department")),
        "classification": _text(data.get("type")),
        "public_domain": public_domain,
        "image_url": _safe_url(web.get("url")),
        "object_url": _safe_url(data.get("url")),
    }
    if detail:
        item.update(
            {
                "creators": creators,
                "share_license_status": license_status,
                "credit_line": _text(data.get("creditline")),
                "dimensions": _text(data.get("measurements")),
                "accession_number": _text(data.get("accession_number")),
                "license_note": _cleveland_license_note(license_status),
            }
        )
    return item


# ── per-source searches ────────────────────────────────────────────────────────


def _search_met(
    query: str, limit: int, timeout: int
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], list[str]]:
    params = {
        "q": query,
        "hasImages": "true",
        "offset": 0,
        "limit": min(limit, MAX_LIMIT),
    }
    url = MET_SEARCH_URL + "?" + urllib.parse.urlencode(params)
    data = fetch_json("GET", url, timeout=timeout, api_name="Met Collection API")
    if not isinstance(data, dict):
        raise ArtError(
            "Met Collection API returned an unexpected search response.",
            reason="invalid_response",
        )
    raw_ids = data.get("objectIDs")
    if raw_ids is None:
        raw_ids = []
    if not isinstance(raw_ids, list):
        raise ArtError(
            "Met Collection API returned malformed objectIDs.",
            reason="invalid_response",
        )
    ids = [str(value) for value in raw_ids if str(value).isdigit()]
    ids = ids[: min(limit, MAX_LIMIT)]
    total = data.get("total")
    if not isinstance(total, int) or isinstance(total, bool):
        total = len(ids)

    fetch_ids = ids[: min(limit, MET_DETAIL_FETCH_CAP)]
    items: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    notes: list[str] = []
    skipped = 0
    for object_id in fetch_ids:
        detail_url = MET_OBJECT_URL.format(object_id=object_id)
        try:
            record = fetch_json(
                "GET", detail_url, timeout=timeout, api_name="Met Collection API"
            )
        except ArtError as exc:
            if exc.reason == "not_found":
                skipped += 1
                continue
            errors.append(
                {
                    "source": "met",
                    "id": object_id,
                    "error": str(exc),
                    "reason": exc.reason,
                    "status": exc.status,
                }
            )
            continue
        if not isinstance(record, dict) or record.get("objectID") is None:
            errors.append(
                {
                    "source": "met",
                    "id": object_id,
                    "error": "Met returned an unexpected object record.",
                    "reason": "invalid_response",
                    "status": None,
                }
            )
            continue
        items.append(_normalize_met(record))

    if skipped:
        notes.append(
            f"met: skipped {skipped} object detail(s) that returned HTTP 404 "
            "(not found in the collection API)."
        )
    capped = len(ids) > len(fetch_ids)
    if capped:
        notes.append(
            f"met: fetched details for the top {len(fetch_ids)} of {len(ids)} "
            f"returned IDs (per-call cap {MET_DETAIL_FETCH_CAP}); search "
            f"matched {total} object(s) in total."
        )
    meta = {
        "status": "ok",
        "total": total,
        "ids_returned": len(ids),
        "returned": len(items),
        "skipped": skipped,
        "capped": capped,
    }
    return items, meta, errors, notes


def _search_aic(
    query: str, limit: int, timeout: int
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], list[str]]:
    params = {
        "q": query,
        "limit": min(limit, MAX_LIMIT),
        "page": 1,
        "fields": AIC_SEARCH_FIELDS,
    }
    url = AIC_SEARCH_URL + "?" + urllib.parse.urlencode(params)
    data = fetch_json(
        "GET", url, timeout=timeout, api_name="Art Institute of Chicago API"
    )
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ArtError(
            "Art Institute of Chicago API returned an unexpected search response.",
            reason="invalid_response",
        )
    config = data.get("config") if isinstance(data.get("config"), dict) else {}
    iiif_url = config.get("iiif_url") if isinstance(config.get("iiif_url"), str) else None
    website_url = (
        config.get("website_url") if isinstance(config.get("website_url"), str) else None
    )
    rows = [row for row in data["data"] if isinstance(row, dict)][:limit]
    items = [
        _normalize_aic(row, iiif_url=iiif_url, website_url=website_url)
        for row in rows
    ]
    pagination = (
        data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
    )
    total = pagination.get("total")
    if not isinstance(total, int) or isinstance(total, bool):
        total = len(items)
    notes: list[str] = []
    if items and not iiif_url:
        notes.append(
            "aic: config.iiif_url missing from response; image URLs use the "
            f"default {AIC_DEFAULT_IIIF_URL}."
        )
    meta = {"status": "ok", "total": total, "returned": len(items)}
    return items, meta, [], notes


def _search_cleveland(
    query: str, limit: int, timeout: int
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], list[str]]:
    params = {"q": query, "limit": min(limit, MAX_LIMIT), "has_image": 1}
    url = CLEVELAND_SEARCH_URL + "?" + urllib.parse.urlencode(params)
    data = fetch_json(
        "GET", url, timeout=timeout, api_name="Cleveland Museum of Art API"
    )
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ArtError(
            "Cleveland Museum of Art API returned an unexpected search response.",
            reason="invalid_response",
        )
    rows = [row for row in data["data"] if isinstance(row, dict)][:limit]
    items = [_normalize_cleveland(row) for row in rows]
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    total = info.get("total")
    if not isinstance(total, int) or isinstance(total, bool):
        total = len(items)
    meta = {"status": "ok", "total": total, "returned": len(items)}
    return items, meta, [], []


_SOURCE_SEARCHERS = {
    "met": _search_met,
    "aic": _search_aic,
    "cleveland": _search_cleveland,
}


# ── public operations ──────────────────────────────────────────────────────────


def search(
    services: Services,
    query: Any,
    source: Any = "all",
    limit: Any = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Search one or all museum sources and return normalized results."""
    clean_query = _clean_query(query)
    clean_limit = _clean_limit(limit)
    clean_source = _clean_source(source, allow_all=True)
    timeout = timeout_seconds(services)
    selected = list(SOURCES) if clean_source == "all" else [clean_source]

    per_source_items: dict[str, list[dict[str, Any]]] = {}
    source_meta: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, Any]] = []
    notes: list[str] = []

    for name in selected:
        try:
            items, meta, source_errors, source_notes = _SOURCE_SEARCHERS[name](
                clean_query, clean_limit, timeout
            )
        except ArtError as exc:
            if len(selected) == 1:
                raise
            source_meta[name] = {
                "status": "error",
                "error": str(exc),
                "reason": exc.reason,
                "http_status": exc.status,
            }
            errors.append(
                {
                    "source": name,
                    "error": str(exc),
                    "reason": exc.reason,
                    "status": exc.status,
                }
            )
            notes.append(f"{name}: failed — {exc}")
            per_source_items[name] = []
            continue
        per_source_items[name] = items
        source_meta[name] = meta
        errors.extend(source_errors)
        notes.extend(source_notes)

    if all(source_meta[name].get("status") == "error" for name in selected):
        summary = "; ".join(
            f"{name}: {source_meta[name].get('error')}" for name in selected
        )
        raise ArtError(
            f"All requested art sources failed: {summary}",
            reason="all_sources_failed",
        )

    merged: list[dict[str, Any]] = []
    index = 0
    while len(merged) < clean_limit:
        added = False
        for name in selected:
            items = per_source_items.get(name) or []
            if index < len(items):
                merged.append(items[index])
                added = True
                if len(merged) >= clean_limit:
                    break
        if not added:
            break
        index += 1

    partial = bool(errors)
    for meta in source_meta.values():
        if meta.get("status") == "ok" and (
            meta.get("skipped") or meta.get("capped")
        ):
            partial = True

    return {
        "ok": True,
        "plugin": PLUGIN_NAME,
        "query": clean_query,
        "source": clean_source,
        "limit": clean_limit,
        "count": len(merged),
        "partial": partial,
        "results": merged,
        "sources": source_meta,
        "errors": errors,
        "notes": notes,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }


def detail(services: Services, source: Any, artwork_id: Any) -> dict[str, Any]:
    """Fetch one artwork's details from a single source."""
    clean_source = _clean_source(source, allow_all=False)
    clean_id = _clean_id(artwork_id)
    timeout = timeout_seconds(services)
    try:
        if clean_source == "met":
            url = MET_OBJECT_URL.format(object_id=clean_id)
            data = fetch_json(
                "GET", url, timeout=timeout, api_name="Met Collection API"
            )
            if not isinstance(data, dict) or data.get("objectID") is None:
                raise ArtError(
                    "Met Collection API returned an unexpected object record.",
                    reason="invalid_response",
                )
            item = _normalize_met(data, detail=True)
        elif clean_source == "aic":
            params = {"fields": AIC_DETAIL_FIELDS}
            url = (
                AIC_ARTWORK_URL.format(artwork_id=clean_id)
                + "?"
                + urllib.parse.urlencode(params)
            )
            data = fetch_json(
                "GET",
                url,
                timeout=timeout,
                api_name="Art Institute of Chicago API",
            )
            if not isinstance(data, dict) or not isinstance(
                data.get("data"), dict
            ):
                raise ArtError(
                    "Art Institute of Chicago API returned an unexpected "
                    "object record.",
                    reason="invalid_response",
                )
            config = (
                data.get("config") if isinstance(data.get("config"), dict) else {}
            )
            iiif_url = (
                config.get("iiif_url")
                if isinstance(config.get("iiif_url"), str)
                else None
            )
            website_url = (
                config.get("website_url")
                if isinstance(config.get("website_url"), str)
                else None
            )
            item = _normalize_aic(
                data["data"],
                iiif_url=iiif_url,
                website_url=website_url,
                detail=True,
            )
        else:
            url = CLEVELAND_DETAIL_URL.format(artwork_id=clean_id)
            data = fetch_json(
                "GET",
                url,
                timeout=timeout,
                api_name="Cleveland Museum of Art API",
            )
            if not isinstance(data, dict) or not isinstance(
                data.get("data"), dict
            ):
                raise ArtError(
                    "Cleveland Museum of Art API returned an unexpected "
                    "object record.",
                    reason="invalid_response",
                )
            item = _normalize_cleveland(data["data"], detail=True)
    except ArtError as exc:
        if exc.reason == "not_found":
            raise ArtError(
                f"{SOURCE_LABELS[clean_source]} has no artwork with id "
                f"{clean_id} (HTTP 404).",
                reason="not_found",
                status=404,
            ) from exc
        raise

    return {
        "ok": True,
        **item,
        "attribution": ATTRIBUTION,
        "fetched_at": _utc_now_iso(),
    }
