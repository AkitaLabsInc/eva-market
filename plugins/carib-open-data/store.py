"""Portal registry, adapters and normalization for the carib-open-data plugin.

All production HTTP goes through ``urllib_fetch`` using only fixed base URLs from the
portal registry (HTTPS only, timeout, size cap, no redirects, no credentials). Tests
inject a fake fetcher into ``CaribStore`` or monkeypatch ``urllib_fetch``; no network is
used in tests.

Adapters:
- ``ckan``            CKAN action API (``/api/3/action/package_search``, ``package_show``)
- ``dkan``            DKAN 2 search + metastore API (verified for data.gov.jm)
- ``drupal_jsonapi``  Drupal JSON:API node resource (best-effort, bundle configurable)
- ``arcgis``          ArcGIS Hub Search API v1 (verified for the Barbados Geoportal)
- ``link_only``       no confirmed public API: returns a portal link instead of results
"""

from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable, Mapping

USER_AGENT = "EvaCaribOpenData/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
DEFAULT_TIMEOUT = 20.0
MAX_BODY_BYTES = 6 * 1024 * 1024
MAX_DESCRIPTION = 400
MAX_DETAIL_DESCRIPTION = 2000
MAX_RESOURCES = 50
MAX_TAGS = 25
ADAPTERS = ("ckan", "dkan", "drupal_jsonapi", "arcgis", "link_only")
PORTAL_PATCH_KEYS = frozenset({
    "name", "adapter", "api_base", "homepage", "link_search_url",
    "collection", "bundle", "enabled", "notes",
})


class StoreError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "unavailable", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── built-in portal registry (verified 2027-01-02 unless noted) ────────────────

BUILTIN_PORTALS: tuple[dict[str, Any], ...] = (
    {
        "id": "tt",
        "name": "Data.gov.tt — Trinidad and Tobago Open Data Portal",
        "country": "Trinidad and Tobago",
        "adapter": "link_only",
        "homepage": "https://data.gov.tt/",
        "api_base": "https://data.gov.tt",
        "link_search_url": "https://data.gov.tt/datasets?q={q}",
        "verified": False,
        "availability": "unverified",
        "notes": (
            "data.gov.tt is a Next.js frontend over a CKAN backend. The standard CKAN API "
            "path (/api/3/action/package_search) returned HTTP 404 on 2027-01-02 and the "
            "site was intermittently slow. Link-only by default; override adapter to 'ckan' "
            "with an api_base if a public API endpoint is confirmed."
        ),
    },
    {
        "id": "jm",
        "name": "Jamaica Open Data Portal",
        "country": "Jamaica",
        "adapter": "dkan",
        "homepage": "https://data.gov.jm/",
        "api_base": "https://data.gov.jm",
        "link_search_url": "https://data.gov.jm/dataset",
        "verified": True,
        "availability": "verified",
        "notes": (
            "Verified 2027-01-02: DKAN search API (/api/1/search?fulltext=...) and the "
            "metastore dataset items/detail endpoints returned HTTP 200. Drupal JSON:API "
            "also exists at /jsonapi (node--data bundle); DKAN is the canonical dataset API."
        ),
    },
    {
        "id": "bb",
        "name": "Barbados Geoportal (Lands and Surveys Department)",
        "country": "Barbados",
        "adapter": "arcgis",
        "homepage": "https://geoportal-bds-lsdept.hub.arcgis.com/",
        "api_base": "https://geoportal-bds-lsdept.hub.arcgis.com",
        "collection": "dataset",
        "link_search_url": "https://geoportal-bds-lsdept.hub.arcgis.com/search?q={q}",
        "verified": True,
        "availability": "verified",
        "notes": (
            "Verified 2027-01-02: ArcGIS Hub Search API "
            "(/api/search/v1/collections/dataset/items?q=...) and the DCAT-US feed "
            "(/api/feed/dcat-us/1.1.json) returned HTTP 200; catalogue had 10 datasets. "
            "hub.arcgis.com/api/v3/datasets is retired (HTTP 410)."
        ),
    },
    {
        "id": "bs",
        "name": "Bahamas Open Data",
        "country": "The Bahamas",
        "adapter": "link_only",
        "homepage": "https://www.bahamasopendata.com/",
        "api_base": "https://www.bahamasopendata.com",
        "link_search_url": "https://www.bahamasopendata.com/",
        "verified": False,
        "availability": "link_only",
        "notes": (
            "Independent Next.js civic data platform. /export 301-redirects to the homepage "
            "and no CKAN, Socrata, ArcGIS or JSON API was found on 2027-01-02. Link-only."
        ),
    },
    {
        "id": "caricom",
        "name": "CARICOM Statistics",
        "country": "CARICOM (regional)",
        "adapter": "link_only",
        "homepage": "https://statistics.caricom.org/available-datasets/",
        "api_base": "https://statistics.caricom.org",
        "link_search_url": "https://statistics.caricom.org/available-datasets/",
        "verified": False,
        "availability": "link_only",
        "notes": (
            "Directory page of available datasets; no confirmed public API. Link-only."
        ),
    },
)

_BUILTIN_BY_ID = {portal["id"]: portal for portal in BUILTIN_PORTALS}


def _host(url: Any) -> str:
    try:
        return (urllib.parse.urlsplit(str(url)).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _builtin_hosts(portal_id: str) -> set[str]:
    portal = _BUILTIN_BY_ID.get(portal_id) or {}
    hosts = {_host(portal.get("homepage")), _host(portal.get("api_base"))}
    hosts.discard("")
    return hosts


# ── HTTP (stdlib urllib; fixed HTTPS bases; no redirects) ──────────────────────


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Return 3xx responses to the caller instead of following them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def urllib_fetch(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int, dict[str, str], bytes]:
    """Fetch one fixed HTTPS URL. Raises StoreError on any network/HTTP failure."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError:
        raise StoreError("invalid request URL", reason="invalid_url") from None
    if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443):
        raise StoreError("refused a non-HTTPS or credentialed URL", reason="invalid_url")
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json, */*;q=0.5"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=float(timeout)) as response:
            data = response.read(MAX_BODY_BYTES + 1)
            if len(data) > MAX_BODY_BYTES:
                raise StoreError("upstream response exceeded the size limit", reason="too_large")
            resp_headers = {str(k).lower(): str(v) for k, v in response.headers.items()}
            return int(response.status), resp_headers, data
    except urllib.error.HTTPError as exc:
        reason = {
            400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
            422: "bad_request", 429: "rate_limit",
        }.get(exc.code, "upstream")
        raise StoreError(f"upstream returned HTTP {exc.code}", reason=reason, status=exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StoreError(f"network request failed: {type(exc).__name__}", reason="network") from None


# ── normalization helpers ──────────────────────────────────────────────────────

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _clean(value: Any) -> str:
    if value is None:
        return ""
    text = html.unescape(str(value))
    text = _TAG_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def _clip(value: Any, limit: int = MAX_DESCRIPTION) -> str:
    text = _clean(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _formats(values: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not value:
            continue
        text = str(value).strip()
        key = text.lower()
        if key and key not in seen:
            seen.add(key)
            out.append(text)
    return out[:12]


def _tags_from(*sources: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for source in sources:
        if source is None:
            continue
        items = [source] if isinstance(source, str) else source
        if not isinstance(items, (list, tuple, set)):
            continue
        for item in items:
            text = _clean(item.get("name") if isinstance(item, dict) else item)
            key = text.lower()
            if text and key not in seen:
                seen.add(key)
                out.append(text)
                if len(out) >= MAX_TAGS:
                    return out
    return out


def _iso_ms(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value) / 1000.0, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError):
            return None
    return str(value)


def _dataset_page(portal: Mapping[str, Any], ident: str) -> str:
    base = str(portal.get("homepage") or "").rstrip("/")
    if not ident:
        return base + "/"
    return f"{base}/dataset/{urllib.parse.quote(str(ident), safe='')}"


def _dkan_distributions(dataset: Mapping[str, Any]) -> list[dict[str, str]]:
    raw = dataset.get("distribution") or []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        data = entry.get("data") if isinstance(entry.get("data"), dict) else entry
        url = data.get("downloadURL") or data.get("accessURL") or entry.get("downloadURL") or ""
        title = data.get("title") or entry.get("title") or ""
        fmt = data.get("format") or data.get("mediaType") or entry.get("format") or ""
        item = {"title": _clean(title), "format": str(fmt).strip(), "url": str(url).strip()}
        key = (item["url"], item["title"], item["format"].lower())
        if (item["url"] or item["title"]) and key not in seen:
            seen.add(key)
            out.append(item)
            if len(out) >= MAX_RESOURCES:
                break
    return out


def _norm_ckan(portal: Mapping[str, Any], data: Mapping[str, Any]) -> dict[str, Any]:
    resources = data.get("resources") if isinstance(data.get("resources"), list) else []
    name = str(data.get("name") or data.get("id") or "")
    organization = data.get("organization")
    publisher = organization.get("title") if isinstance(organization, dict) else ""
    return {
        "portal": portal["id"],
        "portal_name": portal["name"],
        "id": name,
        "title": _clean(data.get("title") or name),
        "url": _dataset_page(portal, name),
        "formats": _formats(r.get("format") for r in resources if isinstance(r, dict)),
        "updated": data.get("metadata_modified") or data.get("metadata_created"),
        "licence": data.get("license_title") or data.get("license_id") or None,
        "description": _clip(data.get("notes") or "", MAX_DESCRIPTION),
        "publisher": _clean(publisher),
        "tags": _tags_from(data.get("tags")),
    }


def _norm_dkan(portal: Mapping[str, Any], data: Mapping[str, Any], fallback_id: str = "") -> dict[str, Any]:
    ident = str(data.get("identifier") or fallback_id or "")
    dists = _dkan_distributions(data)
    publisher = data.get("publisher")
    publisher_name = publisher.get("name") if isinstance(publisher, dict) else publisher
    return {
        "portal": portal["id"],
        "portal_name": portal["name"],
        "id": ident,
        "title": _clean(data.get("title") or data.get("name") or ident),
        "url": _dataset_page(portal, ident),
        "formats": _formats(d.get("format") for d in dists),
        "updated": data.get("modified") or data.get("issued"),
        "licence": data.get("license") or data.get("license_title") or None,
        "description": _clip(data.get("description") or data.get("notes") or "", MAX_DESCRIPTION),
        "publisher": _clean(publisher_name),
        "tags": _tags_from(data.get("keyword"), data.get("theme")),
    }


def _norm_drupal(portal: Mapping[str, Any], resource: Mapping[str, Any]) -> dict[str, Any]:
    attrs = resource.get("attributes") if isinstance(resource.get("attributes"), dict) else {}
    rid = str(resource.get("id") or attrs.get("drupal_internal__nid") or "")
    body = attrs.get("body")
    description = ""
    if isinstance(body, dict):
        description = body.get("processed") or body.get("value") or ""
    description = description or attrs.get("field_description") or attrs.get("description") or ""
    nid = attrs.get("drupal_internal__nid") or rid
    base = str(portal.get("homepage") or "").rstrip("/")
    return {
        "portal": portal["id"],
        "portal_name": portal["name"],
        "id": rid,
        "title": _clean(attrs.get("title") or rid),
        "url": f"{base}/node/{urllib.parse.quote(str(nid), safe='')}",
        "formats": [],
        "updated": attrs.get("changed") or attrs.get("created"),
        "licence": attrs.get("field_license") or attrs.get("license") or None,
        "description": _clip(description, MAX_DESCRIPTION),
        "publisher": "",
        "tags": [],
    }


def _norm_arcgis(portal: Mapping[str, Any], props: Mapping[str, Any]) -> dict[str, Any]:
    ident = str(props.get("id") or "")
    licence = props.get("license") or None
    info = props.get("licenseInfo")
    if isinstance(info, str) and info.strip() and str(licence or "").lower() in ("", "custom"):
        licence = info
    base = str(portal.get("homepage") or "").rstrip("/")
    return {
        "portal": portal["id"],
        "portal_name": portal["name"],
        "id": ident,
        "title": _clean(props.get("title") or props.get("name") or ident),
        "url": f"{base}/datasets/{urllib.parse.quote(ident, safe='')}",
        "formats": _formats([props.get("type")] if props.get("type") else []),
        "updated": _iso_ms(props.get("modified") or props.get("created")),
        "licence": _clip(licence, 500) if licence else None,
        "description": _clip(props.get("description") or props.get("snippet") or "", MAX_DESCRIPTION),
        "publisher": _clean(props.get("owner") or ""),
        "tags": _tags_from(props.get("tags")),
    }


# ── store ──────────────────────────────────────────────────────────────────────


class CaribStore:
    """Federated search over the configured Caribbean open-data portals."""

    def __init__(
        self,
        services: Any = None,
        *,
        fetcher: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock or time.time
        self._timeout = self._read_timeout()
        self._extra_hosts = self._read_extra_hosts()
        self._portals = self._load_portals()

    # ── settings / config ──────────────────────────────────────────────────────

    def _setting(self, key: str, default: Any = None) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key)
        except Exception:  # noqa: BLE001 - unknown settings are treated as unset
            return default
        return default if value is None else value

    def _read_timeout(self) -> float:
        raw = self._setting("timeout_seconds", DEFAULT_TIMEOUT)
        if isinstance(raw, bool):
            return DEFAULT_TIMEOUT
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT
        if value != value:  # NaN
            return DEFAULT_TIMEOUT
        return max(1.0, min(value, 60.0))

    def _read_extra_hosts(self) -> set[str]:
        raw = self._setting("allowed_hosts", "")
        hosts: set[str] = set()
        if isinstance(raw, str):
            text = raw.strip()
            if not text:
                return hosts
            if text.startswith("["):
                try:
                    items = json.loads(text)
                except ValueError:
                    raise StoreError("allowed_hosts setting is not valid JSON", reason="invalid_setting") from None
            else:
                items = re.split(r"[,\s]+", text)
        elif isinstance(raw, list):
            items = raw
        else:
            raise StoreError("allowed_hosts must be a comma-separated string or JSON list", reason="invalid_setting")
        if not isinstance(items, list):
            raise StoreError("allowed_hosts must be a list of hostnames", reason="invalid_setting")
        for item in items:
            host = str(item).strip().lower().rstrip(".")
            if host:
                hosts.add(host)
        return hosts

    def _load_portals(self) -> list[dict[str, Any]]:
        portals: list[dict[str, Any]] = []
        for base in BUILTIN_PORTALS:
            portal = dict(base)
            portal["builtin"] = True
            portal["enabled"] = True
            portals.append(portal)
        raw = self._setting("portals_json", "")
        if raw in (None, "", {}, []):
            return portals
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raise StoreError("portals_json setting is not valid JSON", reason="invalid_setting") from None
        if not isinstance(raw, dict):
            raise StoreError("portals_json must be a JSON object keyed by portal id", reason="invalid_setting")
        by_id = {p["id"]: p for p in portals}
        for pid, patch in raw.items():
            portal = by_id.get(str(pid))
            if portal is None:
                known = ", ".join(p["id"] for p in portals)
                raise StoreError(
                    f"portals_json references unknown portal id {pid!r} (known: {known})",
                    reason="invalid_setting",
                )
            if not isinstance(patch, dict):
                raise StoreError(f"portals_json[{pid}] must be an object", reason="invalid_setting")
            bad = sorted(set(patch) - PORTAL_PATCH_KEYS)
            if bad:
                raise StoreError(
                    f"portals_json[{pid}] has unsupported key(s): {', '.join(bad)}",
                    reason="invalid_setting",
                )
            if "adapter" in patch and patch["adapter"] not in ADAPTERS:
                raise StoreError(
                    f"portals_json[{pid}].adapter must be one of: {', '.join(ADAPTERS)}",
                    reason="invalid_setting",
                )
            portal.update(patch)
        return portals

    def _portal_base(self, portal: Mapping[str, Any]) -> str:
        base = str(portal.get("api_base") or "")
        try:
            parsed = urllib.parse.urlsplit(base)
            port = parsed.port
        except ValueError:
            raise StoreError(f"{portal['id']}: api_base is not a valid URL", reason="invalid_setting") from None
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443) or not host:
            raise StoreError(f"{portal['id']}: api_base must be a plain HTTPS URL", reason="invalid_setting")
        if host not in _builtin_hosts(portal["id"]) and host not in self._extra_hosts:
            raise StoreError(
                f"{portal['id']}: host {host} is not allowlisted for this portal; add it to allowed_hosts",
                reason="invalid_setting",
            )
        return base.rstrip("/")

    def _url(self, portal: Mapping[str, Any], path: str, params: Mapping[str, Any] | None = None) -> str:
        url = self._portal_base(portal) + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return url

    # ── transport ──────────────────────────────────────────────────────────────

    def _request(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        fetch = self._fetcher or urllib_fetch
        try:
            result = fetch(url, method=method, headers=headers, body=body, timeout=self._timeout)
        except StoreError:
            raise
        except Exception as exc:  # noqa: BLE001 - injected fetchers / urllib surprises
            raise StoreError(f"network request failed: {type(exc).__name__}", reason="network") from None
        try:
            status, resp_headers, raw = result
        except (TypeError, ValueError):
            raise StoreError("fetcher returned an invalid response", reason="bad_response") from None
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            raise StoreError("fetcher returned an invalid body", reason="bad_response")
        return int(status), dict(resp_headers or {}), bytes(raw)

    def _get_json(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        status, _headers, raw = self._request(url, method=method, body=body, headers=headers)
        if status >= 300:
            reason = {
                400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                422: "bad_request", 429: "rate_limit",
            }.get(status, "upstream")
            raise StoreError(f"portal API returned HTTP {status}", reason=reason, status=status)
        if len(raw) > MAX_BODY_BYTES:
            raise StoreError("portal API response exceeded the size limit", reason="too_large")
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise StoreError("portal API returned invalid JSON", reason="bad_response") from None

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    # ── search adapters ────────────────────────────────────────────────────────

    def _search_ckan(self, portal: Mapping[str, Any], query: str, limit: int) -> list[dict[str, Any]]:
        data = self._get_json(self._url(portal, "/api/3/action/package_search", {"q": query, "rows": limit}))
        if not isinstance(data, dict) or not data.get("success"):
            raise StoreError("CKAN returned success=false", reason="upstream")
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        rows = result.get("results") if isinstance(result.get("results"), list) else []
        return [_norm_ckan(portal, row) for row in rows[:limit] if isinstance(row, dict)]

    def _search_dkan(self, portal: Mapping[str, Any], query: str, limit: int) -> list[dict[str, Any]]:
        data = self._get_json(self._url(portal, "/api/1/search", {"fulltext": query, "page-size": limit}))
        if not isinstance(data, dict):
            raise StoreError("DKAN returned an unexpected response", reason="bad_response")
        raw = data.get("results")
        rows: list[dict[str, Any]] = []
        if isinstance(raw, dict):
            for key, value in raw.items():
                if isinstance(value, dict):
                    rows.append(_norm_dkan(portal, value, str(key).split("/")[-1]))
        elif isinstance(raw, list):
            for value in raw:
                if isinstance(value, dict):
                    rows.append(_norm_dkan(portal, value))
        return rows[:limit]

    def _search_drupal(self, portal: Mapping[str, Any], query: str, limit: int) -> list[dict[str, Any]]:
        bundle = urllib.parse.quote(str(portal.get("bundle") or "dataset"), safe="")
        data = self._get_json(self._url(portal, f"/jsonapi/node/{bundle}", {
            "filter[title][operator]": "CONTAINS",
            "filter[title][value]": query,
            "page[limit]": limit,
        }))
        rows = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), list) else []
        return [_norm_drupal(portal, row) for row in rows[:limit] if isinstance(row, dict)]

    def _search_arcgis(self, portal: Mapping[str, Any], query: str, limit: int) -> list[dict[str, Any]]:
        collection = urllib.parse.quote(str(portal.get("collection") or "dataset"), safe="")
        data = self._get_json(self._url(
            portal, f"/api/search/v1/collections/{collection}/items", {"q": query, "limit": limit}
        ))
        features = data.get("features") if isinstance(data, dict) and isinstance(data.get("features"), list) else []
        rows: list[dict[str, Any]] = []
        for feature in features[:limit]:
            if not isinstance(feature, dict):
                continue
            props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
            if not props.get("id") and feature.get("id"):
                props = {**props, "id": feature["id"]}
            rows.append(_norm_arcgis(portal, props))
        return rows

    def _search_adapter(self, portal: Mapping[str, Any], query: str, limit: int) -> list[dict[str, Any]]:
        adapter = portal.get("adapter")
        if adapter == "ckan":
            return self._search_ckan(portal, query, limit)
        if adapter == "dkan":
            return self._search_dkan(portal, query, limit)
        if adapter == "drupal_jsonapi":
            return self._search_drupal(portal, query, limit)
        if adapter == "arcgis":
            return self._search_arcgis(portal, query, limit)
        raise StoreError(f"portal {portal['id']} has unsupported adapter {adapter!r}", reason="invalid_setting")

    def _find_portal(self, portal_id: Any) -> dict[str, Any]:
        key = str(portal_id or "").strip().lower()
        for portal in self._portals:
            if portal["id"] == key or str(portal.get("name", "")).lower() == key:
                return portal
        known = ", ".join(p["id"] for p in self._portals)
        raise StoreError(f"unknown portal {portal_id!r} (known: {known})", reason="invalid_portal")

    def _portal_link(self, portal: Mapping[str, Any], query: str) -> dict[str, Any]:
        template = str(portal.get("link_search_url") or portal.get("homepage") or "")
        url = template.replace("{q}", urllib.parse.quote_plus(query)) if "{q}" in template else template
        return {
            "portal": portal["id"],
            "name": portal["name"],
            "url": url,
            "note": "Link-only portal (no confirmed public search API); open the link to search.",
        }

    # ── public API ─────────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        portals = self._portals
        return {
            "ok": True,
            "plugin": "carib-open-data",
            "version": "0.1.0",
            "adapter_types": list(ADAPTERS),
            "portals": [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "country": p.get("country"),
                    "adapter": p.get("adapter"),
                    "verified": bool(p.get("verified")),
                    "availability": p.get("availability"),
                    "enabled": bool(p.get("enabled", True)),
                    "homepage": p.get("homepage"),
                }
                for p in portals
            ],
            "searchable_portals": [
                p["id"] for p in portals if p.get("enabled", True) and p.get("adapter") != "link_only"
            ],
            "settings": {
                "timeout_seconds": self._timeout,
                "allowed_hosts": sorted(self._extra_hosts),
                "portals_override": bool(self._setting("portals_json", "")),
            },
            "notes": [
                "carib_search fans out to every enabled searchable portal; link-only portals are returned in portal_links.",
                "Every result carries its portal id; check the portal's licence before reuse.",
            ],
        }

    def portals(self, include_disabled: bool = False) -> dict[str, Any]:
        rows = []
        for p in self._portals:
            if not include_disabled and not p.get("enabled", True):
                continue
            rows.append({
                "id": p["id"],
                "name": p["name"],
                "country": p.get("country"),
                "adapter": p.get("adapter"),
                "homepage": p.get("homepage"),
                "api_base": p.get("api_base"),
                "link_search_url": p.get("link_search_url"),
                "collection": p.get("collection"),
                "bundle": p.get("bundle"),
                "verified": bool(p.get("verified")),
                "availability": p.get("availability"),
                "enabled": bool(p.get("enabled", True)),
                "builtin": bool(p.get("builtin", True)),
                "notes": p.get("notes", ""),
            })
        return {"count": len(rows), "portals": rows}

    def search(self, query: str, portal_id: str | None = None, limit: int = 10) -> dict[str, Any]:
        text = " ".join(str(query or "").split())
        if not text:
            raise StoreError("query must not be empty", reason="invalid_arguments")
        if len(text) > 200:
            raise StoreError("query is too long (max 200 characters)", reason="invalid_arguments")
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = 10
        count = max(1, min(count, 50))

        if portal_id:
            portal = self._find_portal(portal_id)
            if not portal.get("enabled", True):
                raise StoreError(f"portal {portal['id']} is disabled", reason="invalid_portal")
            selected = [portal]
        else:
            selected = [p for p in self._portals if p.get("enabled", True)]

        results: list[dict[str, Any]] = []
        portal_links: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        searched: list[str] = []
        for portal in selected:
            if portal.get("adapter") == "link_only":
                portal_links.append(self._portal_link(portal, text))
                continue
            searched.append(portal["id"])
            try:
                rows = self._search_adapter(portal, text, count)
            except StoreError as exc:
                if portal_id:
                    raise
                errors.append({"portal": portal["id"], "error": str(exc), "reason": exc.reason})
                continue
            results.extend(rows)

        if portal_id and not searched and not portal_links:
            raise StoreError(f"portal {portal_id!r} is not searchable", reason="invalid_portal")
        if not results and errors and searched and len(errors) >= len(searched):
            summary = "; ".join(f"{e['portal']}: {e['error']}" for e in errors[:4])
            raise StoreError(f"all searched portals failed: {summary}", reason="upstream")

        return {
            "query": text,
            "portals_searched": searched,
            "count": len(results),
            "results": results,
            "portal_links": portal_links,
            "errors": errors,
            "fetched_at": self._now_iso(),
            "notes": [
                "Each result is a normalized summary (portal, id, title, url, formats, updated, licence, description).",
                "Link-only portals cannot be searched through an API; portal_links gives the page to open.",
            ],
        }

    # ── dataset detail adapters ────────────────────────────────────────────────

    def _detail_ckan(self, portal: Mapping[str, Any], ident: str) -> dict[str, Any]:
        data = self._get_json(self._url(portal, "/api/3/action/package_show", {"id": ident}))
        if not isinstance(data, dict) or not data.get("success"):
            raise StoreError("CKAN returned success=false", reason="upstream")
        result = data.get("result")
        if not isinstance(result, dict) or not (result.get("title") or result.get("name")):
            raise StoreError("dataset not found in CKAN", reason="not_found")
        base = _norm_ckan(portal, result)
        resources = []
        for row in (result.get("resources") or [])[:MAX_RESOURCES]:
            if not isinstance(row, dict) or not row.get("url"):
                continue
            resources.append({
                "title": _clean(row.get("name") or row.get("title") or ""),
                "format": str(row.get("format") or "").strip(),
                "url": str(row.get("url")),
                "size": row.get("size"),
                "last_modified": row.get("last_modified"),
            })
        base.update({
            "description": _clip(result.get("notes") or "", MAX_DETAIL_DESCRIPTION),
            "resources": resources,
            "tags": _tags_from([t.get("name") if isinstance(t, dict) else t for t in (result.get("tags") or [])]),
            "notes": ["Detail from the CKAN package_show API."],
        })
        return base

    def _detail_dkan(self, portal: Mapping[str, Any], ident: str) -> dict[str, Any]:
        path = f"/api/1/metastore/schemas/dataset/items/{urllib.parse.quote(ident, safe='')}"
        data = self._get_json(self._url(portal, path, {"show-reference-ids": "false"}))
        if not isinstance(data, dict) or not (data.get("title") or data.get("identifier")):
            raise StoreError("dataset not found in DKAN metastore", reason="not_found")
        base = _norm_dkan(portal, data, ident)
        dists = _dkan_distributions(data)
        publisher = data.get("publisher")
        base.update({
            "description": _clip(data.get("description") or "", MAX_DETAIL_DESCRIPTION),
            "resources": [{"title": d["title"], "format": d["format"], "url": d["url"]} for d in dists],
            "publisher": _clean(publisher.get("name") if isinstance(publisher, dict) else publisher),
            "tags": _tags_from(data.get("keyword"), data.get("theme")),
            "notes": ["Detail from the DKAN metastore API."],
        })
        return base

    def _detail_drupal(self, portal: Mapping[str, Any], ident: str) -> dict[str, Any]:
        bundle = urllib.parse.quote(str(portal.get("bundle") or "dataset"), safe="")
        if re.fullmatch(r"[0-9a-fA-F-]{36}", ident):
            data = self._get_json(self._url(portal, f"/jsonapi/node/{bundle}/{urllib.parse.quote(ident, safe='')}"))
        else:
            data = self._get_json(self._url(portal, f"/jsonapi/node/{bundle}", {
                "filter[drupal_internal__nid][value]": ident, "page[limit]": 1,
            }))
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            data = data["data"][0] if data["data"] else None
        if not isinstance(data, dict) or not data.get("attributes"):
            raise StoreError("dataset not found in Drupal JSON:API", reason="not_found")
        base = _norm_drupal(portal, data)
        attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
        body = attrs.get("body")
        description = ""
        if isinstance(body, dict):
            description = body.get("processed") or body.get("value") or ""
        description = description or attrs.get("field_description") or attrs.get("description") or ""
        base.update({
            "description": _clip(description, MAX_DETAIL_DESCRIPTION),
            "resources": [],
            "notes": ["Detail from the Drupal JSON:API adapter (best-effort)."],
        })
        return base

    def _detail_arcgis(self, portal: Mapping[str, Any], ident: str) -> dict[str, Any]:
        collection = urllib.parse.quote(str(portal.get("collection") or "dataset"), safe="")
        data = self._get_json(self._url(
            portal,
            f"/api/search/v1/collections/{collection}/items/{urllib.parse.quote(ident, safe='')}",
        ))
        props = data.get("properties") if isinstance(data, dict) and isinstance(data.get("properties"), dict) else data
        if not isinstance(props, dict) or not (props.get("title") or props.get("name")):
            raise StoreError("dataset not found in ArcGIS Hub", reason="not_found")
        base = _norm_arcgis(portal, props)
        info = props.get("licenseInfo")
        licence = props.get("license") or None
        if isinstance(info, str) and info.strip() and str(licence or "").lower() in ("", "custom"):
            licence = info
        resources = []
        if props.get("url"):
            resources.append({
                "title": base["title"],
                "format": str(props.get("type") or ""),
                "url": str(props.get("url")),
            })
        base.update({
            "description": _clip(props.get("description") or props.get("snippet") or "", MAX_DETAIL_DESCRIPTION),
            "licence": _clip(licence, 800) if licence else None,
            "resources": resources,
            "tags": _tags_from(props.get("tags")),
            "notes": ["Detail from the ArcGIS Hub Search API."],
        })
        return base

    def dataset(self, portal_id: str, dataset_id: str) -> dict[str, Any]:
        portal = self._find_portal(portal_id)
        if not portal.get("enabled", True):
            raise StoreError(f"portal {portal['id']} is disabled", reason="invalid_portal")
        ident = str(dataset_id or "").strip()
        if not ident:
            raise StoreError("id must not be empty", reason="invalid_arguments")
        if len(ident) > 300 or any(ord(ch) < 32 for ch in ident):
            raise StoreError("id is not valid", reason="invalid_arguments")
        adapter = portal.get("adapter")
        if adapter == "link_only":
            raise StoreError(
                f"portal {portal['id']} is link-only and has no dataset API; open {portal.get('homepage')}",
                reason="link_only",
            )
        if adapter == "ckan":
            detail = self._detail_ckan(portal, ident)
        elif adapter == "dkan":
            detail = self._detail_dkan(portal, ident)
        elif adapter == "drupal_jsonapi":
            detail = self._detail_drupal(portal, ident)
        elif adapter == "arcgis":
            detail = self._detail_arcgis(portal, ident)
        else:
            raise StoreError(f"portal {portal['id']} has unsupported adapter {adapter!r}", reason="invalid_setting")
        detail["fetched_at"] = self._now_iso()
        detail["source"] = portal["name"]
        return detail
