"""Core service for the open-data-explorer plugin.

Dataset discovery across public open-data portals with built-in platform
templates for CKAN, Socrata, ArcGIS Hub and the Data.gov Catalog API v4.
Portals are configured explicitly (built-in defaults or the ``portals`` JSON
setting); every request URL is constructed from an allow-listed portal base
(https, configured host) plus fixed API paths and encoded query parameters, so
arguments can never point the plugin at an arbitrary host. Uses the standard
library only with per-request timeouts and a body size cap.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Mapping

from hermes_sdk import Services

DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 8 * 1024 * 1024
USER_AGENT = "EvaOpenDataExplorer/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

DEFAULT_LIMIT = 10
MIN_LIMIT = 1
MAX_LIMIT = 50
MAX_QUERY_CHARS = 200
MAX_DATASET_ID_CHARS = 200
MAX_DESCRIPTION_CHARS = 400
MAX_DETAIL_DESCRIPTION_CHARS = 4000
MAX_RESOURCES = 100
MAX_TAGS = 12
MAX_FORMATS = 15

PLATFORMS = ("ckan", "socrata", "arcgis", "datagov")
DEFAULT_DATAGOV_API_KEY = "DEMO_KEY"

# Built-in portals. ``url`` is the public portal used for provenance links;
# ``api_base`` is the platform API base (https, allow-listed host).
DEFAULT_PORTALS: tuple[dict[str, Any], ...] = (
    {
        "id": "open-canada",
        "name": "Open Government Canada",
        "url": "https://open.canada.ca/data",
        "platform": "ckan",
    },
    {
        "id": "data-gov-uk",
        "name": "data.gov.uk",
        "url": "https://data.gov.uk",
        "platform": "ckan",
        "api_base": "https://ckan.publishing.service.gov.uk/api/3/action",
    },
    {
        "id": "data-gov",
        "name": "Data.gov (US)",
        "url": "https://catalog.data.gov",
        "platform": "datagov",
        "api_base": "https://api.gsa.gov/technology/datagov/v4",
    },
    {
        "id": "data-europa",
        "name": "data.europa.eu",
        "url": "https://data.europa.eu",
        "platform": "ckan",
        "api_base": "https://data.europa.eu/api/hub/search/ckan",
        "dataset_path": "/data/datasets/{id}",
    },
    {
        "id": "ontario",
        "name": "Ontario Open Data",
        "url": "https://data.ontario.ca",
        "platform": "ckan",
    },
    {
        "id": "toronto",
        "name": "City of Toronto Open Data",
        "url": "https://open.toronto.ca",
        "platform": "ckan",
        "api_base": "https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action",
    },
)

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
_FORMAT_BY_EXT = {
    ".csv": "CSV",
    ".json": "JSON",
    ".geojson": "GeoJSON",
    ".xlsx": "XLSX",
    ".xls": "XLS",
    ".xml": "XML",
    ".pdf": "PDF",
    ".zip": "ZIP",
    ".shp": "SHP",
    ".ods": "ODS",
    ".parquet": "PARQUET",
    ".txt": "TXT",
}


class OpenDataError(RuntimeError):
    """One open-data request or configuration problem."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class Portal:
    id: str
    name: str
    url: str
    platform: str
    api_base: str
    dataset_path: str | None
    hosts: frozenset[str]


# ── settings, validation and portal configuration ─────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _setting_str(services: Services, key: str, default: str = "") -> str:
    value = _setting(services, key, default)
    return str(value).strip() if value is not None else str(default).strip()


def _setting_int(services: Services, key: str, default: int, low: int, high: int) -> int:
    raw = _setting(services, key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(low, min(high, value))


def resolve_datagov_key(services: Services) -> tuple[str, str]:
    """Return ``(key, source)`` for the Data.gov Catalog API; settings else env/secrets."""
    setting = _setting_str(services, "datagov_api_key", DEFAULT_DATAGOV_API_KEY) or DEFAULT_DATAGOV_API_KEY
    if setting != DEFAULT_DATAGOV_API_KEY:
        return setting, "settings.datagov_api_key"
    env_value = os.environ.get("DATA_GOV_API_KEY", "").strip()
    if env_value:
        return env_value, "env:DATA_GOV_API_KEY"
    secrets = getattr(services, "secrets", None)
    if secrets is not None:
        try:
            value = str(secrets.get("DATA_GOV_API_KEY") or "").strip()
        except Exception:
            value = ""
        if value:
            return value, "secrets:DATA_GOV_API_KEY"
    return DEFAULT_DATAGOV_API_KEY, "default:DEMO_KEY"


def _validate_https_base(value: Any, label: str) -> str:
    text = str(value or "").strip().rstrip("/")
    if not text:
        raise OpenDataError(f"{label} must not be blank.", reason="invalid_portals_config")
    try:
        parsed = urllib.parse.urlsplit(text)
        port = parsed.port
    except ValueError as exc:
        raise OpenDataError(f"{label} is not a valid URL.", reason="invalid_portals_config") from exc
    if parsed.scheme != "https":
        raise OpenDataError(
            f"{label} must use https.", reason="invalid_portals_config"
        )
    if not parsed.hostname:
        raise OpenDataError(f"{label} must include a host.", reason="invalid_portals_config")
    if parsed.username or parsed.password:
        raise OpenDataError(
            f"{label} must not include credentials.", reason="invalid_portals_config"
        )
    if port not in (None, 443):
        raise OpenDataError(
            f"{label} must use the standard HTTPS port.", reason="invalid_portals_config"
        )
    if parsed.query or parsed.fragment:
        raise OpenDataError(
            f"{label} must not include a query or fragment.",
            reason="invalid_portals_config",
        )
    host = parsed.hostname.lower().rstrip(".")
    if not host:
        raise OpenDataError(f"{label} must include a host.", reason="invalid_portals_config")
    if host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        raise OpenDataError(
            f"{label} must not point at localhost or a private host.",
            reason="invalid_portals_config",
        )
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and not ip.is_global:
        raise OpenDataError(
            f"{label} must point at a public address.", reason="invalid_portals_config"
        )
    return text


def _derive_id(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "portal").lower()
    if host.startswith("www."):
        host = host[4:]
    slug = re.sub(r"[^a-z0-9]+", "-", host).strip("-")[:40] or "portal"
    return slug


def _unique_id(base: str, seen: set[str]) -> str:
    candidate = base
    suffix = 2
    while candidate in seen:
        tail = f"-{suffix}"
        candidate = base[: 40 - len(tail)] + tail
        suffix += 1
    seen.add(candidate)
    return candidate


def _default_api_base(platform: str, url: str) -> str:
    if platform == "ckan":
        return _validate_https_base(url + "/api/3/action", "api_base")
    if platform == "socrata":
        return _validate_https_base(url + "/api/catalog/v1", "api_base")
    if platform == "arcgis":
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host == "hub.arcgis.com":
            return "https://hub.arcgis.com/api/v3/datasets"
        return _validate_https_base(url + "/api/v3/datasets", "api_base")
    if platform == "datagov":
        return "https://api.gsa.gov/technology/datagov/v4"
    raise OpenDataError(
        f"Unsupported portal platform '{platform}'.", reason="invalid_portals_config"
    )


def _validate_dataset_path(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.startswith("/") or len(value) > 120:
        raise OpenDataError(
            "portal dataset_path must be a path starting with '/' (max 120 chars).",
            reason="invalid_portals_config",
        )
    if ".." in value or "?" in value or "#" in value:
        raise OpenDataError(
            "portal dataset_path is not valid.", reason="invalid_portals_config"
        )
    leftover = re.sub(r"\{(?:name|id)\}", "", value)
    if "{" in leftover or "}" in leftover:
        raise OpenDataError(
            "portal dataset_path may only use {name} and {id} placeholders.",
            reason="invalid_portals_config",
        )
    return value


def load_portals(services: Services) -> list[Portal]:
    """Build the validated portal list from the `portals` setting or defaults."""
    raw = _setting_str(services, "portals", "")
    if not raw:
        entries: list[Any] = [dict(entry) for entry in DEFAULT_PORTALS]
    else:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise OpenDataError(
                "portals setting must be a JSON list of portal URLs or objects.",
                reason="invalid_portals_config",
            ) from exc
        if not isinstance(parsed, list) or not parsed:
            raise OpenDataError(
                "portals setting must be a non-empty JSON list.",
                reason="invalid_portals_config",
            )
        entries = parsed
    portals: list[Portal] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(entries):
        label = f"portal[{index}]"
        if isinstance(entry, str):
            url = _validate_https_base(entry, label)
            platform = "ckan"
            portal_id = _unique_id(_derive_id(url), seen_ids)
            name = (urllib.parse.urlsplit(url).hostname or portal_id)[:120]
            api_base = _default_api_base(platform, url)
            dataset_path = None
        elif isinstance(entry, dict):
            url = _validate_https_base(entry.get("url"), f"{label}.url")
            platform = str(entry.get("platform") or "ckan").strip().lower()
            if platform not in PLATFORMS:
                raise OpenDataError(
                    f"{label}.platform must be one of: {', '.join(PLATFORMS)}.",
                    reason="invalid_portals_config",
                )
            raw_id = entry.get("id")
            if raw_id is None:
                portal_id = _unique_id(_derive_id(url), seen_ids)
            else:
                portal_id = str(raw_id).strip().lower()
                if not _ID_RE.match(portal_id):
                    raise OpenDataError(
                        f"{label}.id is not valid (lowercase letters, digits, _/-; max 41).",
                        reason="invalid_portals_config",
                    )
                if portal_id in seen_ids:
                    raise OpenDataError(
                        f"Duplicate portal id '{portal_id}'.", reason="invalid_portals_config"
                    )
                seen_ids.add(portal_id)
            name = str(entry.get("name") or portal_id).strip()[:120] or portal_id
            raw_api_base = entry.get("api_base")
            if raw_api_base:
                api_base = _validate_https_base(raw_api_base, f"{label}.api_base")
            else:
                api_base = _default_api_base(platform, url)
            dataset_path = _validate_dataset_path(entry.get("dataset_path"))
        else:
            raise OpenDataError(
                f"{label} must be a URL string or an object with a url.",
                reason="invalid_portals_config",
            )
        hosts = frozenset({
            (urllib.parse.urlsplit(url).hostname or "").lower(),
            (urllib.parse.urlsplit(api_base).hostname or "").lower(),
        }) - {""}
        portals.append(
            Portal(
                id=portal_id,
                name=name,
                url=url,
                platform=platform,
                api_base=api_base,
                dataset_path=dataset_path,
                hosts=hosts,
            )
        )
    if not portals:
        raise OpenDataError(
            "No portals are configured.", reason="invalid_portals_config"
        )
    return portals


def resolve_portal(portals: list[Portal], selector: Any) -> Portal:
    """Resolve one portal by id, base URL or configured host; never an arbitrary URL."""
    text = str(selector or "").strip()
    if not text:
        raise OpenDataError("portal must not be blank.", reason="invalid_portal")
    low = text.lower()
    for portal in portals:
        if portal.id == low or portal.name.lower() == low:
            return portal
    normalized = low.rstrip("/")
    for portal in portals:
        if portal.url.lower().rstrip("/") == normalized:
            return portal
    if low.startswith(("http://", "https://")):
        try:
            parsed = urllib.parse.urlsplit(text)
        except ValueError as exc:
            raise OpenDataError("portal URL is not valid.", reason="invalid_portal") from exc
        if parsed.scheme != "https" or parsed.username or parsed.password:
            raise OpenDataError(
                "portal must be an https URL matching a configured portal host.",
                reason="portal_not_allowed",
            )
        host = (parsed.hostname or "").lower().rstrip(".")
    else:
        host = low.split("/", 1)[0].rstrip(".")
        scheme_hint = low.split(":", 1)[0]
        if scheme_hint and "://" in low:
            raise OpenDataError(
                "portal must be an https URL matching a configured portal host.",
                reason="portal_not_allowed",
            )
    if host:
        matches = [portal for portal in portals if host in portal.hosts]
        if matches:
            return matches[0]
    allowed_ids = ", ".join(portal.id for portal in portals)
    allowed_hosts = ", ".join(sorted({h for portal in portals for h in portal.hosts}))
    raise OpenDataError(
        f"Portal '{_clip(text, 60)}' is not configured. Allowed ids: {allowed_ids}; "
        f"hosts: {allowed_hosts}.",
        reason="portal_not_allowed",
    )


# ── helpers ────────────────────────────────────────────────────────────────────


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _text_or_none(value: Any, limit: int = 300) -> str | None:
    cleaned = _clip(value, limit)
    return cleaned or None


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    out = str(text)
    for secret in secrets:
        if secret and secret != DEFAULT_DATAGOV_API_KEY and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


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


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _safe_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 600 or any(ch.isspace() for ch in text):
        return None
    if not text.lower().startswith(("http://", "https://")):
        return None
    return text


def _infer_format(url: Any) -> str | None:
    text = str(url or "").strip()
    if not text:
        return None
    try:
        path = urllib.parse.urlsplit(text).path.lower()
    except ValueError:
        path = text.lower()
    for extension, label in _FORMAT_BY_EXT.items():
        if path.endswith(extension):
            return label
    return None


def _normalize_formats(values: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        cleaned = " ".join(value.split()).upper()[:30]
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= MAX_FORMATS:
            break
    return out


def _normalize_tags(values: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        cleaned = " ".join(value.split())[:60]
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= MAX_TAGS:
            break
    return out


def _license_from_mapping(value: Any) -> str | None:
    if isinstance(value, str):
        return _text_or_none(value, 200)
    if isinstance(value, dict):
        for key in ("title", "name", "label", "id", "url"):
            if value.get(key):
                return _text_or_none(value.get(key), 200)
    return None


def _validate_query(query: Any) -> str:
    text = str(query or "").strip()
    if not text:
        raise OpenDataError("query must not be blank.", reason="invalid_query")
    if len(text) > MAX_QUERY_CHARS or any(ord(ch) < 32 and ch not in "\t" for ch in text):
        raise OpenDataError(
            f"query is invalid or too long (max {MAX_QUERY_CHARS} characters).",
            reason="invalid_query",
        )
    return " ".join(text.split())


def _validate_limit(limit: Any) -> int:
    if isinstance(limit, bool):
        raise OpenDataError(
            f"limit must be between {MIN_LIMIT} and {MAX_LIMIT}.", reason="invalid_limit"
        )
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise OpenDataError(
            f"limit must be between {MIN_LIMIT} and {MAX_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if value < MIN_LIMIT or value > MAX_LIMIT:
        raise OpenDataError(
            f"limit must be between {MIN_LIMIT} and {MAX_LIMIT}.", reason="invalid_limit"
        )
    return value


def _validate_dataset_id(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise OpenDataError("id must not be blank.", reason="invalid_dataset_id")
    if len(text) > MAX_DATASET_ID_CHARS or any(ord(ch) < 32 for ch in text):
        raise OpenDataError(
            f"id is invalid or too long (max {MAX_DATASET_ID_CHARS} characters).",
            reason="invalid_dataset_id",
        )
    return text


def _dataset_url(
    portal: Portal,
    *,
    name: str = "",
    dataset_id: str = "",
    fallback_url: str | None = None,
) -> str:
    safe_fallback = _safe_url(fallback_url)
    if safe_fallback:
        return safe_fallback
    name_quoted = urllib.parse.quote(name or dataset_id or "", safe="")
    id_quoted = urllib.parse.quote(dataset_id or name or "", safe="")
    template = portal.dataset_path or "/dataset/{name}"
    path = template.replace("{name}", name_quoted).replace("{id}", id_quoted)
    return portal.url.rstrip("/") + path


# ── HTTP ───────────────────────────────────────────────────────────────────────


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to https URLs on the configured portal hosts."""

    def __init__(self, allowed_hosts: frozenset[str]) -> None:
        self._allowed = set(allowed_hosts)

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        parsed = urllib.parse.urlsplit(newurl)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or host not in self._allowed
        ):
            raise OpenDataError(
                "Refusing a redirect outside the configured https portal hosts.",
                reason="refused",
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, dict):
        if data.get("message"):
            return _clip(data.get("message"), 300)
        err = data.get("error")
        if isinstance(err, dict):
            for key in ("message", "title", "detail", "code"):
                if err.get(key):
                    return _clip(str(err.get(key)), 300)
        if isinstance(err, str) and err.strip():
            return _clip(err, 300)
        for key in ("detail", "msg", "title"):
            if data.get(key):
                return _clip(str(data.get(key)), 300)
    return _clip(text, 300)


def fetch_json(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    allowed_hosts: frozenset[str] | set[str] | None = None,
    redact: tuple[str, ...] = (),
) -> Any:
    """Send one allow-listed HTTPS request and return parsed JSON."""
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise OpenDataError("Refusing a request that is not HTTPS", reason="refused")
    allowed = set(allowed_hosts) if allowed_hosts else {host}
    if host not in allowed:
        raise OpenDataError(
            "Refusing a request outside the configured portal host allowlist.",
            reason="refused",
        )
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method.upper()
    )
    opener = urllib.request.build_opener(_GuardedRedirectHandler(frozenset(allowed)))
    try:
        with opener.open(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except OpenDataError:
        raise
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = _error_message(error_raw) or str(
            getattr(exc, "reason", "") or "request failed"
        )
        detail = _redact(detail, redact)
        reason = (
            "rate_limited"
            if status == 429
            else (
                "auth"
                if status in (401, 403)
                else ("not_found" if status == 404 else "http_error")
            )
        )
        raise OpenDataError(
            f"Portal request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = _redact(
            str(getattr(exc, "reason", exc) or type(exc).__name__), redact
        )
        raise OpenDataError(
            f"Portal request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise OpenDataError(
            "Portal response exceeded the size cap", reason="response_too_large"
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OpenDataError(
            "Portal returned invalid JSON", reason="invalid_response"
        ) from exc


def _dict_error(data: dict[str, Any]) -> str | None:
    error = data.get("error")
    if isinstance(error, dict):
        for key in ("message", "title", "detail", "code"):
            if error.get(key):
                return _clip(error.get(key), 300)
    if isinstance(error, str) and error.strip():
        return _clip(error, 300)
    for key in ("message", "detail", "msg"):
        if data.get(key):
            return _clip(data.get(key), 300)
    return None


# ── normalization ──────────────────────────────────────────────────────────────


def _ckan_license(pkg: dict[str, Any]) -> tuple[str | None, str | None]:
    title = _text_or_none(pkg.get("license_title"), 200)
    license_id = _text_or_none(pkg.get("license_id"), 200)
    license_url = _safe_url(pkg.get("license_url"))
    ignored = {"notspecified", "not specified", "other (not open)", "other (open)"}
    if title and title.strip().lower() not in ignored:
        return title, license_url
    if license_id and license_id.strip().lower() not in ignored:
        return license_id, license_url
    return license_url, license_url


def _normalize_ckan(portal: Portal, pkg: dict[str, Any]) -> dict[str, Any]:
    resources = pkg.get("resources") if isinstance(pkg.get("resources"), list) else []
    formats: list[str] = []
    for resource in resources:
        if not isinstance(resource, dict):
            continue
        fmt = resource.get("format")
        if isinstance(fmt, str) and fmt.strip():
            formats.append(fmt)
        else:
            inferred = _infer_format(resource.get("url"))
            if inferred:
                formats.append(inferred)
    organization = pkg.get("organization") if isinstance(pkg.get("organization"), dict) else {}
    org = _text_or_none(organization.get("title") or organization.get("name"), 200)
    tags: list[str] = []
    raw_tags = pkg.get("tags") if isinstance(pkg.get("tags"), list) else []
    for tag in raw_tags[:MAX_TAGS]:
        if isinstance(tag, dict):
            name = tag.get("name")
        else:
            name = tag
        if isinstance(name, str) and name.strip():
            tags.append(name)
    license_text, license_url = _ckan_license(pkg)
    dataset_id = str(pkg.get("id") or pkg.get("name") or "").strip()
    name = str(pkg.get("name") or dataset_id).strip()
    title = _text_or_none(pkg.get("title") or name, 300) or name[:300]
    return {
        "id": dataset_id[:200],
        "name": name[:200],
        "title": title,
        "description": _clip(pkg.get("notes") or pkg.get("description"), MAX_DESCRIPTION_CHARS),
        "portal": portal.id,
        "portal_name": portal.name,
        "platform": portal.platform,
        "portal_url": portal.url,
        "url": _dataset_url(portal, name=name, dataset_id=dataset_id),
        "formats": _normalize_formats(formats),
        "license": license_text,
        "license_url": license_url,
        "organization": org,
        "metadata_modified": _text_or_none(pkg.get("metadata_modified"), 60),
        "tags": _normalize_tags(tags),
    }


def _normalize_socrata(portal: Portal, row: dict[str, Any]) -> dict[str, Any]:
    resource = row.get("resource") if isinstance(row.get("resource"), dict) else {}
    metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    rid = str(resource.get("id") or row.get("id") or "").strip()
    name = str(resource.get("name") or row.get("name") or rid).strip()
    domain = str(metadata.get("domain") or "").strip()
    permalink = _safe_url(row.get("permalink") or row.get("link"))
    fallback = f"https://{domain}/d/{urllib.parse.quote(rid, safe='')}" if domain and rid else None
    formats: list[str] = []
    for key in ("format", "formats"):
        value = resource.get(key) if key in resource else row.get(key)
        if isinstance(value, str):
            formats.append(value)
        elif isinstance(value, list):
            formats.extend(str(item) for item in value if item)
    if not formats:
        inferred = _infer_format(resource.get("url") or row.get("link"))
        if inferred:
            formats.append(inferred)
    owner = row.get("owner") if isinstance(row.get("owner"), dict) else {}
    org = _text_or_none(
        metadata.get("attribution") or owner.get("display_name") or domain, 200
    )
    license_text = _license_from_mapping(
        metadata.get("license") or metadata.get("license_id") or row.get("license")
    )
    return {
        "id": rid[:200],
        "name": name[:200],
        "title": _text_or_none(resource.get("name") or row.get("title") or name, 300) or name[:300],
        "description": _clip(resource.get("description") or row.get("description"), MAX_DESCRIPTION_CHARS),
        "portal": portal.id,
        "portal_name": portal.name,
        "platform": portal.platform,
        "portal_url": portal.url,
        "url": _dataset_url(portal, name=name, dataset_id=rid, fallback_url=permalink or fallback),
        "formats": _normalize_formats(formats),
        "license": license_text,
        "license_url": _safe_url(metadata.get("license_url") or row.get("license_url")),
        "organization": org,
        "metadata_modified": _text_or_none(resource.get("updatedAt") or row.get("updatedAt"), 60),
        "tags": [],
    }


def _normalize_datagov(portal: Portal, record: dict[str, Any]) -> dict[str, Any]:
    dcat = record.get("dcat") if isinstance(record.get("dcat"), dict) else {}
    rid = str(record.get("identifier") or record.get("id") or record.get("slug") or "").strip()
    slug = str(record.get("slug") or rid).strip()
    title = _text_or_none(record.get("title") or slug, 300) or slug[:300]
    description = record.get("description") or dcat.get("description")
    landing = _safe_url(record.get("landingPage") or dcat.get("landingPage"))
    formats: list[str] = []
    distributions = dcat.get("distribution")
    if isinstance(distributions, dict):
        distributions = [distributions]
    if isinstance(distributions, list):
        for dist in distributions:
            if not isinstance(dist, dict):
                continue
            for key in ("format", "mediaType", "title"):
                if dist.get(key):
                    formats.append(str(dist[key]))
                    break
    titles = record.get("distribution_titles")
    if isinstance(titles, list):
        for item in titles:
            if isinstance(item, str) and item.strip():
                formats.append(_infer_format(item) or item)
    raw_license = dcat.get("license") or record.get("license")
    license_text = _license_from_mapping(raw_license)
    license_url = _safe_url(raw_license) if isinstance(raw_license, str) else None
    if license_url is None and isinstance(raw_license, dict):
        license_url = _safe_url(raw_license.get("url"))
    org = _text_or_none(record.get("publisher"), 200)
    if not org and isinstance(record.get("organization"), dict):
        org = _text_or_none(
            record["organization"].get("title") or record["organization"].get("name"), 200
        )
    tags: list[str] = []
    for key in ("keyword", "theme"):
        value = record.get(key) or dcat.get(key)
        if isinstance(value, list):
            tags.extend(str(item) for item in value if isinstance(item, str))
    return {
        "id": (rid or slug)[:200],
        "name": slug[:200],
        "title": title,
        "description": _clip(description, MAX_DESCRIPTION_CHARS),
        "portal": portal.id,
        "portal_name": portal.name,
        "platform": portal.platform,
        "portal_url": portal.url,
        "url": _dataset_url(portal, name=slug, dataset_id=rid, fallback_url=landing),
        "formats": _normalize_formats(formats),
        "license": license_text,
        "license_url": license_url,
        "organization": org,
        "metadata_modified": _text_or_none(
            record.get("last_harvested_date") or dcat.get("modified"), 60
        ),
        "tags": _normalize_tags(tags),
    }


def _normalize_arcgis(portal: Portal, item: dict[str, Any]) -> dict[str, Any]:
    if isinstance(item.get("attributes"), dict):
        attrs = item["attributes"]
    elif isinstance(item.get("properties"), dict):
        attrs = item["properties"]
    else:
        attrs = item
    rid = str(item.get("id") or attrs.get("id") or attrs.get("slug") or "").strip()
    slug = str(attrs.get("slug") or attrs.get("name") or rid).strip()
    title = _text_or_none(attrs.get("title") or attrs.get("name") or slug, 300) or slug[:300]
    description = attrs.get("description") or attrs.get("snippet") or attrs.get("summary")
    landing = _safe_url(attrs.get("url") or attrs.get("landingPage"))
    formats: list[str] = []
    raw_formats = attrs.get("formats")
    if isinstance(raw_formats, list):
        formats.extend(str(item) for item in raw_formats if isinstance(item, str))
    if attrs.get("type"):
        formats.append(str(attrs["type"]))
    raw_license = attrs.get("licenseInfo") or attrs.get("license")
    license_text = _license_from_mapping(raw_license)
    org = _text_or_none(
        attrs.get("orgName") or attrs.get("source") or attrs.get("owner"), 200
    )
    tags = attrs.get("tags") if isinstance(attrs.get("tags"), list) else []
    return {
        "id": rid[:200],
        "name": slug[:200],
        "title": title,
        "description": _clip(description, MAX_DESCRIPTION_CHARS),
        "portal": portal.id,
        "portal_name": portal.name,
        "platform": portal.platform,
        "portal_url": portal.url,
        "url": _dataset_url(portal, name=slug, dataset_id=rid, fallback_url=landing),
        "formats": _normalize_formats(formats),
        "license": license_text,
        "license_url": _safe_url(raw_license.get("url")) if isinstance(raw_license, dict) else None,
        "organization": org,
        "metadata_modified": _text_or_none(attrs.get("modified") or attrs.get("updated"), 60),
        "tags": _normalize_tags(tags),
    }


# ── platform search ────────────────────────────────────────────────────────────


def _search_ckan(
    portal: Portal, query: str, limit: int, timeout: int
) -> tuple[list[dict[str, Any]], int | None]:
    url = portal.api_base.rstrip("/") + "/package_search?" + urllib.parse.urlencode(
        {"q": query, "rows": limit}
    )
    data = fetch_json("GET", url, timeout=timeout, allowed_hosts=portal.hosts)
    if not isinstance(data, dict):
        raise OpenDataError(
            f"{portal.id}: unexpected CKAN response", reason="invalid_response"
        )
    if data.get("success") is False:
        raise OpenDataError(
            f"{portal.id}: {_dict_error(data) or 'CKAN search failed'}",
            reason="provider_error",
        )
    result = data.get("result")
    if not isinstance(result, dict):
        raise OpenDataError(
            f"{portal.id}: CKAN response did not include result",
            reason="invalid_response",
        )
    rows = result.get("results")
    if not isinstance(rows, list):
        raise OpenDataError(
            f"{portal.id}: CKAN response did not include results",
            reason="invalid_response",
        )
    normalized = [
        _normalize_ckan(portal, row) for row in rows[:limit] if isinstance(row, dict)
    ]
    total = _as_int(result.get("count"))
    return normalized, total if total is not None else len(normalized)


def _search_socrata(
    portal: Portal, query: str, limit: int, timeout: int
) -> tuple[list[dict[str, Any]], int | None]:
    url = portal.api_base.rstrip("/") + "?" + urllib.parse.urlencode(
        {"q": query, "limit": limit}
    )
    data = fetch_json("GET", url, timeout=timeout, allowed_hosts=portal.hosts)
    if not isinstance(data, dict):
        raise OpenDataError(
            f"{portal.id}: unexpected Socrata response", reason="invalid_response"
        )
    rows = data.get("results")
    if not isinstance(rows, list):
        raise OpenDataError(
            f"{portal.id}: Socrata response did not include results",
            reason="invalid_response",
        )
    normalized = [
        _normalize_socrata(portal, row) for row in rows[:limit] if isinstance(row, dict)
    ]
    total = _as_int(data.get("resultSetSize"))
    return normalized, total if total is not None else len(normalized)


def _search_datagov(
    services: Services, portal: Portal, query: str, limit: int, timeout: int
) -> tuple[list[dict[str, Any]], int | None]:
    key, _source = resolve_datagov_key(services)
    url = portal.api_base.rstrip("/") + "/search?" + urllib.parse.urlencode(
        {"q": query, "per_page": limit}
    )
    redact = (key,) if key != DEFAULT_DATAGOV_API_KEY else ()
    data = fetch_json(
        "GET",
        url,
        headers={"X-Api-Key": key},
        timeout=timeout,
        allowed_hosts=portal.hosts,
        redact=redact,
    )
    if not isinstance(data, dict):
        raise OpenDataError(
            f"{portal.id}: unexpected Data.gov response", reason="invalid_response"
        )
    rows = data.get("results")
    if not isinstance(rows, list):
        raise OpenDataError(
            f"{portal.id}: Data.gov response did not include results",
            reason="invalid_response",
        )
    normalized = [
        _normalize_datagov(portal, row) for row in rows[:limit] if isinstance(row, dict)
    ]
    total = _as_int(data.get("count") or data.get("total"))
    return normalized, total if total is not None else len(normalized)


def _search_arcgis(
    portal: Portal, query: str, limit: int, timeout: int
) -> tuple[list[dict[str, Any]], int | None]:
    url = portal.api_base.rstrip("/") + "?" + urllib.parse.urlencode(
        {"q": query, "page[size]": limit}
    )
    try:
        data = fetch_json("GET", url, timeout=timeout, allowed_hosts=portal.hosts)
    except OpenDataError as exc:
        if exc.status != 410:
            raise
        parsed = urllib.parse.urlsplit(portal.api_base)
        fallback = (
            f"{parsed.scheme}://{parsed.netloc}/api/search/v1/collections/all/items?"
            + urllib.parse.urlencode({"q": query, "limit": limit})
        )
        data = fetch_json(
            "GET", fallback, timeout=timeout, allowed_hosts=portal.hosts
        )
    if not isinstance(data, dict):
        raise OpenDataError(
            f"{portal.id}: unexpected ArcGIS response", reason="invalid_response"
        )
    if isinstance(data.get("features"), list):
        rows = data["features"]
        normalized = [
            _normalize_arcgis(portal, row) for row in rows[:limit] if isinstance(row, dict)
        ]
        total = _as_int(data.get("numberMatched"))
        return normalized, total if total is not None else len(normalized)
    rows = data.get("data") if isinstance(data.get("data"), list) else data.get("results")
    if not isinstance(rows, list):
        raise OpenDataError(
            f"{portal.id}: ArcGIS response did not include datasets",
            reason="invalid_response",
        )
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    normalized = [
        _normalize_arcgis(portal, row) for row in rows[:limit] if isinstance(row, dict)
    ]
    total = _as_int(meta.get("total") or data.get("total"))
    return normalized, total if total is not None else len(normalized)


def _search_portal(
    services: Services, portal: Portal, query: str, limit: int, timeout: int
) -> tuple[list[dict[str, Any]], int | None]:
    if portal.platform == "ckan":
        return _search_ckan(portal, query, limit, timeout)
    if portal.platform == "socrata":
        return _search_socrata(portal, query, limit, timeout)
    if portal.platform == "arcgis":
        return _search_arcgis(portal, query, limit, timeout)
    if portal.platform == "datagov":
        return _search_datagov(services, portal, query, limit, timeout)
    raise OpenDataError(
        f"{portal.id}: unsupported platform '{portal.platform}'.",
        reason="unsupported_platform",
    )


# ── public operations ──────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """List configured portals, their platforms and the host allowlist."""
    portals = load_portals(services)
    datagov_key_source = None
    if any(portal.platform == "datagov" for portal in portals):
        _key, datagov_key_source = resolve_datagov_key(services)
    return {
        "ok": True,
        "count": len(portals),
        "portals": [
            {
                "id": portal.id,
                "name": portal.name,
                "platform": portal.platform,
                "url": portal.url,
                "api_base": portal.api_base,
                "hosts": sorted(portal.hosts),
            }
            for portal in portals
        ],
        "allowlist_hosts": sorted({host for portal in portals for host in portal.hosts}),
        "platforms_supported": list(PLATFORMS),
        "settings": {
            "portals_overridden": bool(_setting_str(services, "portals", "")),
            "request_timeout_seconds": _setting_int(
                services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
            ),
            "limit_default": DEFAULT_LIMIT,
            "limit_max": MAX_LIMIT,
            "datagov_key_source": datagov_key_source,
        },
    }


def search(
    services: Services,
    query: str,
    portal: str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Search one configured portal or all configured portals."""
    text = _validate_query(query)
    count = _validate_limit(limit)
    portals = load_portals(services)
    selector = str(portal).strip() if portal is not None else ""
    targets = [resolve_portal(portals, selector)] if selector else portals
    timeout = _setting_int(
        services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
    )
    per_portal: list[dict[str, Any]] = []
    for target in targets:
        try:
            rows, total = _search_portal(services, target, text, count, timeout)
            per_portal.append(
                {"portal": target, "rows": rows, "total": total, "error": None}
            )
        except OpenDataError as exc:
            if len(targets) == 1:
                raise
            per_portal.append(
                {"portal": target, "rows": [], "total": None, "error": _clip(exc, 300)}
            )
        except Exception as exc:  # noqa: BLE001 - record per-portal failure
            if len(targets) == 1:
                raise OpenDataError(
                    f"{target.id}: search failed ({type(exc).__name__}).",
                    reason="provider_error",
                ) from exc
            per_portal.append(
                {
                    "portal": target,
                    "rows": [],
                    "total": None,
                    "error": f"search failed ({type(exc).__name__})",
                }
            )
    if all(item["error"] is not None for item in per_portal):
        first = per_portal[0]["error"] or "unknown error"
        raise OpenDataError(
            f"All configured portals failed ({len(per_portal)}). First error: {first}",
            reason="all_sources_failed",
        )
    merged: list[dict[str, Any]] = []
    index = 0
    while len(merged) < count:
        added = False
        for item in per_portal:
            rows = item["rows"]
            if index < len(rows):
                merged.append(rows[index])
                added = True
                if len(merged) >= count:
                    break
        if not added:
            break
        index += 1
    contributed: dict[str, int] = {}
    for row in merged:
        contributed[row["portal"]] = contributed.get(row["portal"], 0) + 1
    sources = []
    truncated = False
    for item in per_portal:
        target = item["portal"]
        got = contributed.get(target.id, 0)
        fetched = len(item["rows"])
        total = item["total"]
        if (total is not None and total > got) or fetched > got:
            truncated = True
        sources.append(
            {
                "portal": target.id,
                "name": target.name,
                "platform": target.platform,
                "url": target.url,
                "contributed": got,
                "fetched": fetched,
                "total": total,
                "error": item["error"],
            }
        )
    return {
        "ok": True,
        "query": text,
        "limit": count,
        "count": len(merged),
        "truncated": truncated,
        "sources": sources,
        "results": merged,
        "provider": "Open data portal APIs",
    }


def dataset(services: Services, portal: str, dataset_id: str) -> dict[str, Any]:
    """Fetch full CKAN metadata for one dataset on a configured CKAN portal."""
    portals = load_portals(services)
    target = resolve_portal(portals, portal)
    pid = _validate_dataset_id(dataset_id)
    if target.platform != "ckan":
        raise OpenDataError(
            f"odx_dataset supports CKAN portals only; '{target.id}' uses "
            f"'{target.platform}'. Use odx_search for that portal.",
            reason="unsupported_platform",
        )
    timeout = _setting_int(
        services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS,
    )
    url = target.api_base.rstrip("/") + "/package_show?" + urllib.parse.urlencode(
        {"id": pid}
    )
    try:
        data = fetch_json("GET", url, timeout=timeout, allowed_hosts=target.hosts)
    except OpenDataError as exc:
        if exc.status == 404:
            raise OpenDataError(
                f"Dataset '{_clip(pid, 80)}' was not found on {target.id}.",
                reason="not_found",
                status=404,
            ) from exc
        raise
    if not isinstance(data, dict):
        raise OpenDataError(
            f"{target.id}: unexpected CKAN response", reason="invalid_response"
        )
    if data.get("success") is False:
        message = _dict_error(data) or "CKAN request failed"
        if "not found" in message.lower() or "does not exist" in message.lower():
            raise OpenDataError(
                f"Dataset '{_clip(pid, 80)}' was not found on {target.id}.",
                reason="not_found",
                status=404,
            )
        raise OpenDataError(
            f"{target.id}: {message}", reason="provider_error"
        )
    pkg = data.get("result")
    if not isinstance(pkg, dict):
        raise OpenDataError(
            f"{target.id}: CKAN response did not include result",
            reason="invalid_response",
        )
    base = _normalize_ckan(target, pkg)
    resources_raw = pkg.get("resources") if isinstance(pkg.get("resources"), list) else []
    resources: list[dict[str, Any]] = []
    for resource in resources_raw[:MAX_RESOURCES]:
        if not isinstance(resource, dict):
            continue
        res_url = _safe_url(resource.get("url"))
        fmt_raw = _text_or_none(resource.get("format"), 40) or _infer_format(res_url)
        fmt = _normalize_formats([fmt_raw])[0] if fmt_raw else None
        resources.append(
            {
                "name": _text_or_none(resource.get("name"), 200),
                "format": fmt,
                "url": res_url,
                "size": _as_int(resource.get("size")),
                "description": _clip(resource.get("description"), 300),
            }
        )
    raw_description = " ".join(str(pkg.get("notes") or "").split())
    return {
        "ok": True,
        "id": base["id"],
        "name": base["name"],
        "title": base["title"],
        "description": _clip(raw_description, MAX_DETAIL_DESCRIPTION_CHARS),
        "description_truncated": len(raw_description) > MAX_DETAIL_DESCRIPTION_CHARS,
        "portal": target.id,
        "portal_name": target.name,
        "platform": "ckan",
        "portal_url": target.url,
        "url": base["url"],
        "formats": base["formats"],
        "license": base["license"],
        "license_id": _text_or_none(pkg.get("license_id"), 100),
        "license_url": base["license_url"],
        "organization": base["organization"],
        "metadata_created": _text_or_none(pkg.get("metadata_created"), 60),
        "metadata_modified": base["metadata_modified"],
        "tags": base["tags"][:MAX_TAGS],
        "resource_count": len(resources_raw),
        "resources": resources,
        "resources_truncated": len(resources_raw) > MAX_RESOURCES,
        "provider": "CKAN",
    }
