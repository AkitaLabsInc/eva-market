"""UniFi Network service layer: read-only client for the local Integration API.

API base: ``https://<console>/proxy/network/integration/v1`` (the official OpenAPI surface
shipped with UniFi Network).  Authentication is the ``X-API-KEY`` header carrying the
``UNIFI_API_KEY`` secret.  Only GET requests are made: the classic cookie/CSRF API
(``/api/login``, ``/api/s/<site>/...``) and every write, restart or client-action endpoint
are deliberately out of scope.

Two transport paths:

- ``verify_tls=True`` (default): through ``services.http.request`` when the SDK provides it,
  so Eva's network policy, redirect refusal and response-size limits apply.  A private LAN
  console needs ``security.allow_private_urls: true`` in the profile.
- ``verify_tls=False``: through a direct stdlib ``urllib`` HTTPS request with certificate and
  hostname verification disabled, after the same policy check.  Every result carries a
  warning.  Used only when the user explicitly opts in for a self-signed console.

List endpoints are paginated (``offset`` / ``limit`` / ``count`` / ``totalCount`` / ``data``);
every list is followed until the last page with a hard page cap and a repeated-page guard.
"""

from __future__ import annotations

import ipaddress
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from hermes_sdk import HttpError

API_PATH = "/proxy/network/integration/v1"
PAGE_LIMIT = 200
MAX_PAGES = 100
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT = 15.0
MAX_LOOKUP_DETAILS = 10
USER_AGENT = "EvaUnifiNetwork/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

PRIVATE_URL_HINT = (
    "A local UniFi console lives on your network; enable private addresses in Eva "
    "(`eva config set security.allow_private_urls true`) and set unifi_host to an address "
    "this machine can reach, e.g. 192.168.1.1 or https://unifi.example.com"
)
SELF_SIGNED_HINT = (
    "UniFi OS consoles commonly use a self-signed certificate. Trust the console's certificate "
    "on this host, or if you accept the risk disable verification for this plugin: "
    "`eva config set --force plugins.entries.unifi-network.settings.verify_tls false` "
    "(that skips certificate and hostname checks and adds a warning to every result)"
)
TLS_DISABLED_WARNING = (
    "TLS certificate verification is disabled (verify_tls=false): the console's certificate "
    "and hostname are not checked, so the connection is not authenticated and may be intercepted"
)

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_MAC_RE = re.compile(r"^[0-9a-fA-F]{2}(?:[:\-.\s]?[0-9a-fA-F]{2}){5}$")
_TLS_MARKERS = ("certificate", "cert verify", "self-signed", "self signed", "ssl", "tls")


class UnifiError(Exception):
    """A configuration, policy, transport or API problem with a user-facing message."""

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


@dataclass(frozen=True)
class UnifiConfig:
    base_url: str
    host_label: str
    api_key: str
    verify_tls: bool = True
    timeout: float = DEFAULT_TIMEOUT


# ── configuration ────────────────────────────────────────────────────────────


def _setting(services: Any, key: str, default: Any = None) -> Any:
    settings = getattr(services, "settings", None)
    if settings is None:
        return default
    try:
        value = settings.get(key, default)
    except Exception:  # health: allow BLE001 -- missing settings must act as unset
        return default
    return default if value is None else value


def _secret(services: Any, name: str) -> str:
    secrets = getattr(services, "secrets", None)
    if secrets is None:
        return ""
    try:
        return str(secrets.get(name) or "").strip()
    except Exception:  # health: allow BLE001 -- undeclared/missing secrets read as empty
        return ""


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    return default


def _api_base_for(host: str) -> tuple[str, str]:
    """Return ``(base_url, host_label)`` from the configured host or raise ``UnifiError``.

    Accepts ``192.168.1.1``, ``unifi.example.com:8443``, ``https://unifi.local`` and a URL
    pasted with the ``/proxy/network/integration[...]`` suffix.  Plain HTTP is refused so the
    API key is never sent in cleartext.
    """
    text = str(host or "").strip()
    if not text:
        raise UnifiError(
            "no UniFi console host set — run: eva config set --force "
            "plugins.entries.unifi-network.settings.unifi_host 192.168.1.1",
            reason="config",
        )
    if "://" not in text:
        text = "https://" + text
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise UnifiError(f"unifi_host is not a valid URL/host: {exc}", reason="config") from None
    scheme = parsed.scheme.lower()
    if scheme != "https":
        raise UnifiError(
            "unifi_host must use https:// — the Integration API key is sent in a header and "
            "plain HTTP would expose it (set it to https://<console> or just the host/IP)",
            reason="config",
        )
    if parsed.username or parsed.password:
        raise UnifiError(
            "unifi_host must not include credentials — the API key belongs in UNIFI_API_KEY",
            reason="config",
        )
    if not parsed.hostname:
        raise UnifiError("unifi_host has no hostname", reason="config")
    try:
        parsed_port = parsed.port  # property access validates the port range
    except ValueError as exc:
        raise UnifiError(f"unifi_host has an invalid port: {exc}", reason="config") from None
    del parsed_port
    if parsed.query or parsed.fragment:
        raise UnifiError(
            "unifi_host must be just the console address (no query string or fragment)",
            reason="config",
        )
    path = parsed.path.rstrip("/")
    for suffix in ("/proxy/network/integration/v1", "/proxy/network/integration", "/proxy/network"):
        if path.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    if path:
        raise UnifiError(
            f"unifi_host must not include a path ({path!r}); use the console's scheme, host and "
            "optional port only (the /proxy/network/integration/v1 base is added automatically)",
            reason="config",
        )
    netloc = parsed.netloc
    return f"https://{netloc}{API_PATH}", netloc


def read_config(services: Any) -> UnifiConfig:
    base_url, host_label = _api_base_for(_setting(services, "unifi_host", ""))
    api_key = _secret(services, "UNIFI_API_KEY")
    if not api_key:
        raise UnifiError(
            "no UniFi API key set — create a local API key in the UniFi console "
            "(Integrations > API Keys; on recent UniFi OS: Settings > Control Plane > "
            "Integrations) and add UNIFI_API_KEY=<key> to the profile's .env "
            "(path: eva config env-path)",
            reason="config",
        )
    verify_tls = _as_bool(_setting(services, "verify_tls", True), True)
    return UnifiConfig(
        base_url=base_url,
        host_label=host_label,
        api_key=api_key,
        verify_tls=verify_tls,
    )


def configured(services: Any) -> bool:
    """Whether both the console host and the API key are set (never raises)."""
    try:
        read_config(services)
        return True
    except Exception:  # health: allow BLE001 -- availability probe
        return False


def warnings_for(cfg: UnifiConfig) -> list[str]:
    """Warnings that belong beside every successful result."""
    return [] if cfg.verify_tls else [TLS_DISABLED_WARNING]


def _scrub(text: str, cfg: UnifiConfig) -> str:
    """Remove the API key from text that may be shown to a model or user."""
    if cfg.api_key:
        text = text.replace(cfg.api_key, "[REDACTED]")
    return text


def _headers(cfg: UnifiConfig) -> dict[str, str]:
    return {
        "X-API-KEY": cfg.api_key,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }


# ── transport ────────────────────────────────────────────────────────────────


def ssl_context(verify: bool) -> ssl.SSLContext:
    """Client TLS context: verified by default; ``verify=False`` disables chain and hostname."""
    if verify:
        context = ssl.create_default_context()
    else:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Return 3xx responses to the caller instead of following them inside urllib."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _header(headers: Any, name: str) -> str | None:
    if not headers:
        return None
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return None if value is None else str(value)
    return None


def _is_private_refusal(text: str) -> bool:
    lowered = text.lower()
    return any(
        marker in lowered
        for marker in ("private", "internal", "not public", "dns", "local address", "resolve")
    )


def _refused_error(text: str) -> UnifiError:
    message = f"request refused by Eva network policy: {text}"
    if _is_private_refusal(text):
        message += f". {PRIVATE_URL_HINT}"
    return UnifiError(message, reason="refused")


def _looks_like_tls(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _TLS_MARKERS)


def _api_error(cfg: UnifiConfig, status: int, headers: Any, raw_bytes: bytes) -> UnifiError:
    """Build a clear, secret-free error from an HTTP error answer (Integration API Error Message)."""
    payload: Any = None
    if raw_bytes:
        try:
            payload = json.loads(raw_bytes.decode("utf-8", "replace"))
        except ValueError:
            payload = None

    detail = ""
    request_id = ""
    if isinstance(payload, dict):
        name = str(payload.get("statusName") or "").strip()
        code = str(payload.get("code") or "").strip()
        summary = str(payload.get("message") or "").strip()
        head = name
        if code:
            head = f"{head} ({code})" if head else code
        detail = f"{head}: {summary}" if head and summary else (head or summary)
        request_id = str(payload.get("requestId") or "").strip()
    if not detail and raw_bytes:
        detail = " ".join(raw_bytes.decode("utf-8", "replace").split())[:200]

    if status == 401:
        reason = "auth"
        prefix = "UniFi rejected the API key (HTTP 401) — check UNIFI_API_KEY and that the key is enabled"
    elif status == 403:
        reason = "forbidden"
        prefix = "the UniFi console refused the request (HTTP 403) — the API key may lack permission"
    elif status == 404:
        reason = "not_found"
        prefix = "the UniFi console answered HTTP 404 — check unifi_host and that this console runs UniFi Network with the Integration API enabled"
    elif status == 429:
        reason = "rate_limited"
        prefix = "the UniFi console is rate limiting requests (HTTP 429)"
        retry = _header(headers, "Retry-After")
        if retry:
            prefix += f"; retry after {retry} seconds"
    elif status in (400, 422):
        reason = "bad_request"
        prefix = f"the UniFi console rejected the request (HTTP {status})"
    elif 500 <= status:
        reason = "server"
        prefix = f"the UniFi console reported a server error (HTTP {status})"
    else:
        reason = "http_error"
        prefix = f"the UniFi console answered HTTP {status}"

    message = f"{prefix}: {detail}" if detail else prefix
    if request_id and 500 <= status:
        message += f" (requestId {request_id})"
    return UnifiError(_scrub(message, cfg), reason=reason, status=status)


def _parse_response(cfg: UnifiConfig, status: int, headers: Any, body: Any) -> dict[str, Any]:
    """Turn one HTTP answer into a JSON object or an ``UnifiError``."""
    if isinstance(body, str):
        raw_bytes = body.encode("utf-8", "replace")
    else:
        raw_bytes = bytes(body or b"")
    if 300 <= status < 400:
        raise UnifiError(
            f"the console answered with a redirect (HTTP {status}) — point unifi_host at the "
            "console's https address directly",
            reason="http_error",
            status=status,
        )
    if status >= 400:
        raise _api_error(cfg, status, headers, raw_bytes)
    if not raw_bytes:
        raise UnifiError(
            f"the console returned an empty response (HTTP {status})",
            reason="bad_response",
            status=status,
        )
    try:
        payload = json.loads(raw_bytes.decode("utf-8", "replace"))
    except ValueError:
        raise UnifiError(
            f"the console returned invalid JSON (HTTP {status})",
            reason="bad_response",
            status=status,
        ) from None
    if not isinstance(payload, dict):
        raise UnifiError(
            f"the console returned an unexpected JSON payload (HTTP {status})",
            reason="bad_response",
            status=status,
        )
    return payload


def _sdk_request(services: Any, cfg: UnifiConfig, url: str) -> dict[str, Any]:
    http_client = getattr(services, "http", None)
    try:
        response = http_client.request(
            "GET", url, headers=_headers(cfg), timeout=cfg.timeout
        )
    except HttpError as exc:
        failure = getattr(exc, "reason", "failed")
        text = _scrub(str(exc), cfg)
        if failure == "refused":
            raise _refused_error(text) from None
        if _looks_like_tls(text):
            raise UnifiError(
                f"TLS certificate verification failed for {cfg.host_label}: {text}. "
                f"{SELF_SIGNED_HINT}",
                reason="tls",
            ) from None
        raise UnifiError(
            f"could not complete a verified HTTPS request to {cfg.host_label}: {text}. "
            "If the console uses a self-signed certificate (common on UniFi OS), trust its "
            "certificate on this host or set verify_tls false for this plugin (skips "
            "certificate checks; see the README)",
            reason="network",
        ) from None
    except Exception as exc:  # noqa: BLE001 - transport boundary
        raise UnifiError(
            f"request to {cfg.host_label} failed ({type(exc).__name__})", reason="network"
        ) from None
    status = int(getattr(response, "status", 0) or 0)
    headers = getattr(response, "headers", None) or {}
    body = getattr(response, "body", b"")
    return _parse_response(cfg, status, headers, body)


def _direct_request(services: Any, cfg: UnifiConfig, url: str) -> dict[str, Any]:
    """Stdlib HTTPS request used when TLS verification is off (or no http service exists)."""
    policy = getattr(services, "policy", None)
    if policy is not None:
        try:
            refusal = policy.check_fetch(url)
        except Exception:  # health: allow BLE001 -- unavailable policy must not crash the call
            refusal = None
        if refusal:
            raise _refused_error(_scrub(str(refusal), cfg))

    request = urllib.request.Request(url, headers=_headers(cfg), method="GET")
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl_context(cfg.verify_tls)),
        _NoRedirectHandler(),
    )
    status = 0
    headers: dict[str, str] = {}
    body = b""
    try:
        with opener.open(request, timeout=cfg.timeout) as response:
            status = int(getattr(response, "status", 200) or 200)
            headers = dict(response.headers.items()) if response.headers else {}
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        headers = dict(exc.headers.items()) if exc.headers else {}
        try:
            body = exc.read(MAX_RESPONSE_BYTES + 1)
        except Exception:  # health: allow BLE001 -- an unreadable error body must not hide the status
            body = b""
        finally:
            try:
                exc.close()
            except Exception:  # health: allow BLE001
                pass
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, ssl.SSLCertVerificationError) or "certificate" in str(reason).lower():
            raise UnifiError(
                f"TLS certificate verification failed for {cfg.host_label}: {reason}. "
                f"{SELF_SIGNED_HINT}",
                reason="tls",
            ) from None
        if isinstance(reason, ssl.SSLError) or _looks_like_tls(str(reason)):
            raise UnifiError(
                f"TLS error talking to {cfg.host_label}: {reason}", reason="tls"
            ) from None
        raise UnifiError(
            f"could not reach the UniFi console at {cfg.host_label}: {reason}",
            reason="network",
        ) from None
    except ssl.SSLError as exc:
        raise UnifiError(
            f"TLS error talking to {cfg.host_label}: {exc}", reason="tls"
        ) from None
    except (TimeoutError, OSError) as exc:
        raise UnifiError(
            f"request to {cfg.host_label} failed: {type(exc).__name__}: {exc}",
            reason="network",
        ) from None

    if len(body) > MAX_RESPONSE_BYTES:
        raise UnifiError(
            f"the console response exceeds {MAX_RESPONSE_BYTES} bytes", reason="bad_response"
        )
    return _parse_response(cfg, status, headers, body)


def _build_url(cfg: UnifiConfig, path: str, params: dict[str, Any] | None = None) -> str:
    url = f"{cfg.base_url}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return url


def _get_json(
    services: Any, cfg: UnifiConfig, path: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    url = _build_url(cfg, path, params)
    if cfg.verify_tls and getattr(services, "http", None) is not None:
        return _sdk_request(services, cfg, url)
    return _direct_request(services, cfg, url)


def _object_rows(raw: list[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise UnifiError(
                "the console returned a non-object item in the 'data' list",
                reason="bad_response",
            )
        rows.append(item)
    return rows


def _paginate(
    services: Any, cfg: UnifiConfig, path: str, params: dict[str, Any] | None = None
) -> tuple[list[dict[str, Any]], int]:
    """Follow offset pagination to the last page; return ``(items, totalCount)``."""
    items: list[dict[str, Any]] = []
    offset = 0
    total: int | None = None
    pages = 0
    previous: list[Any] | None = None
    while True:
        if pages >= MAX_PAGES:
            raise UnifiError(
                f"pagination stopped after {MAX_PAGES} pages ({len(items)} items) — the console "
                "returned more rows than this plugin follows",
                reason="bad_response",
            )
        query = dict(params or {})
        query["offset"] = offset
        query["limit"] = PAGE_LIMIT
        page = _get_json(services, cfg, path, query)
        data = page.get("data")
        if not isinstance(data, list):
            raise UnifiError(
                "the console response has no 'data' list", reason="bad_response"
            )
        if data and previous is not None and data == previous:
            raise UnifiError(
                "pagination did not advance: the console returned the same page again",
                reason="bad_response",
            )
        previous = data
        raw_total = page.get("totalCount")
        if isinstance(raw_total, int) and not isinstance(raw_total, bool):
            total = raw_total
        items.extend(_object_rows(data))
        pages += 1
        offset += len(data)
        if not data:
            break
        if total is not None and offset >= total:
            break
        if total is None and len(data) < PAGE_LIMIT:
            break
    return items, total if total is not None else len(items)


# ── normalization ────────────────────────────────────────────────────────────


def _site_row(raw: dict[str, Any]) -> dict[str, str]:
    return {
        "id": str(raw.get("id") or ""),
        "internalReference": str(raw.get("internalReference") or ""),
        "name": str(raw.get("name") or ""),
    }


def _string_list(value: Any) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _optional_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _device_row(raw: dict[str, Any], site: dict[str, str]) -> dict[str, Any]:
    state = str(raw.get("state") or "")
    return {
        "id": str(raw.get("id") or ""),
        "name": str(raw.get("name") or ""),
        "model": str(raw.get("model") or ""),
        "macAddress": str(raw.get("macAddress") or ""),
        "ipAddress": str(raw.get("ipAddress") or ""),
        "state": state,
        "online": state == "ONLINE",
        "supported": _optional_bool(raw.get("supported")),
        "firmwareVersion": str(raw.get("firmwareVersion") or ""),
        "firmwareUpdatable": _optional_bool(raw.get("firmwareUpdatable")),
        "features": _string_list(raw.get("features")),
        "interfaces": _string_list(raw.get("interfaces")),
        "siteId": site["id"],
        "siteName": site["name"],
    }


def _client_row(raw: dict[str, Any], site: dict[str, str]) -> dict[str, Any]:
    access = raw.get("access")
    return {
        "id": str(raw.get("id") or ""),
        "name": str(raw.get("name") or ""),
        "type": str(raw.get("type") or ""),
        "ipAddress": str(raw.get("ipAddress") or ""),
        "macAddress": str(raw.get("macAddress") or ""),
        "connectedAt": str(raw.get("connectedAt") or ""),
        "uplinkDeviceId": str(raw.get("uplinkDeviceId") or ""),
        "access": dict(access) if isinstance(access, dict) else {},
        "siteId": site["id"],
        "siteName": site["name"],
    }


def _network_row(raw: dict[str, Any], site: dict[str, str]) -> dict[str, Any]:
    metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    vlan = raw.get("vlanId")
    row: dict[str, Any] = {
        "id": str(raw.get("id") or ""),
        "name": str(raw.get("name") or ""),
        "enabled": _optional_bool(raw.get("enabled")),
        "management": str(raw.get("management") or ""),
        "vlanId": vlan if isinstance(vlan, int) and not isinstance(vlan, bool) else None,
        "metadata": dict(metadata),
        "origin": str(metadata.get("origin") or ""),
        "siteId": site["id"],
        "siteName": site["name"],
    }
    if raw.get("deviceId"):
        row["deviceId"] = str(raw["deviceId"])
    return row


def _quote_segment(value: Any) -> str:
    return urllib.parse.quote(str(value or ""), safe="")


# ── site resolution ──────────────────────────────────────────────────────────


def _fetch_sites(services: Any, cfg: UnifiConfig) -> tuple[list[dict[str, str]], int]:
    raw, total = _paginate(services, cfg, "/sites")
    return [_site_row(item) for item in raw], total


def _resolve_site(
    services: Any, cfg: UnifiConfig, site_ref: str | None
) -> dict[str, str]:
    sites, _ = _fetch_sites(services, cfg)
    if not sites:
        raise UnifiError("the console has no sites", reason="not_found")
    ref = str(site_ref or "").strip()
    if not ref:
        if len(sites) == 1:
            return sites[0]
        available = ", ".join(
            f"{s['name']!r} [{s['internalReference']}]" for s in sites[:10]
        )
        more = "" if len(sites) <= 10 else f" and {len(sites) - 10} more"
        raise UnifiError(
            f"the console has {len(sites)} sites ({available}{more}); pass site= with a site "
            "name, internalReference, or id",
            reason="invalid_arguments",
        )
    lowered = ref.lower()
    for candidate in sites:
        if lowered == candidate["id"].lower():
            return candidate
    for candidate in sites:
        if lowered == candidate["internalReference"].lower():
            return candidate
    for candidate in sites:
        if lowered == candidate["name"].lower():
            return candidate
    available = ", ".join(f"{s['name']!r} [{s['internalReference']}]" for s in sites[:10])
    raise UnifiError(
        f"site {ref!r} not found; available sites: {available or '(none)'}",
        reason="not_found",
    )


# ── public operations (read-only GETs) ───────────────────────────────────────


def sites(services: Any) -> dict[str, Any]:
    """List the sites configured on the console."""
    cfg = read_config(services)
    rows, total = _fetch_sites(services, cfg)
    return {
        "sites": rows,
        "count": len(rows),
        "totalCount": total,
        "warnings": warnings_for(cfg),
    }


def devices(services: Any, site: str | None = None) -> dict[str, Any]:
    """List adopted devices for a site (gateways, switches, access points)."""
    cfg = read_config(services)
    target = _resolve_site(services, cfg, site)
    raw, total = _paginate(
        services, cfg, f"/sites/{_quote_segment(target['id'])}/devices"
    )
    rows = [_device_row(item, target) for item in raw]
    return {
        "site": target,
        "devices": rows,
        "count": len(rows),
        "totalCount": total,
        "warnings": warnings_for(cfg),
    }


def clients(services: Any, site: str | None = None) -> dict[str, Any]:
    """List currently connected clients for a site."""
    cfg = read_config(services)
    target = _resolve_site(services, cfg, site)
    raw, total = _paginate(
        services, cfg, f"/sites/{_quote_segment(target['id'])}/clients"
    )
    rows = [_client_row(item, target) for item in raw]
    return {
        "site": target,
        "clients": rows,
        "count": len(rows),
        "totalCount": total,
        "warnings": warnings_for(cfg),
    }


def networks(services: Any, site: str | None = None) -> dict[str, Any]:
    """List the networks (VLANs) configured on a site, from the list overview endpoint."""
    cfg = read_config(services)
    target = _resolve_site(services, cfg, site)
    raw, total = _paginate(
        services, cfg, f"/sites/{_quote_segment(target['id'])}/networks"
    )
    rows = [_network_row(item, target) for item in raw]
    return {
        "site": target,
        "networks": rows,
        "count": len(rows),
        "totalCount": total,
        "warnings": warnings_for(cfg),
    }


def normalize_mac(value: str) -> str | None:
    """``"AA-BB-CC-DD-EE-01"`` / ``"aabbccddee01"`` -> ``"aa:bb:cc:dd:ee:01"``; else None."""
    text = str(value or "").strip()
    if not _MAC_RE.match(text):
        return None
    digits = re.sub(r"[^0-9a-fA-F]", "", text).lower()
    if len(digits) != 12:
        return None
    return ":".join(digits[index : index + 2] for index in range(0, 12, 2))


def normalize_ip(value: str) -> str | None:
    """Canonical IP string (IPv4/IPv6), or None when the text is not an IP address."""
    text = str(value or "").strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


def _matched_by(raw: dict[str, Any], query_lower: str, query_mac: str | None, query_ip: str | None) -> str | None:
    client_id = str(raw.get("id") or "")
    if client_id and client_id.lower() == query_lower:
        return "id"
    if query_mac and normalize_mac(str(raw.get("macAddress") or "")) == query_mac:
        return "macAddress"
    if query_ip and normalize_ip(str(raw.get("ipAddress") or "")) == query_ip:
        return "ipAddress"
    name = str(raw.get("name") or "")
    if name and query_lower in name.lower():
        return "name"
    return None


def client_lookup(
    services: Any, query: str, site: str | None = None
) -> dict[str, Any]:
    """Find connected client(s) by name substring, IP, MAC address, or client UUID.

    Searches every site when ``site`` is omitted, otherwise only that site.  Each match's
    detail is fetched from ``/clients/{clientId}``; a client that disconnects in between is
    returned from the list fields with ``detailUnavailable: true`` and a warning.
    """
    cfg = read_config(services)
    text = str(query or "").strip()
    if not text:
        raise UnifiError(
            "query must not be empty — pass a client name, IP address, MAC address, or client id",
            reason="invalid_arguments",
        )
    if str(site or "").strip():
        targets = [_resolve_site(services, cfg, site)]
    else:
        targets, _ = _fetch_sites(services, cfg)
        if not targets:
            raise UnifiError("the console has no sites", reason="not_found")

    query_lower = text.lower()
    query_mac = normalize_mac(text)
    query_ip = normalize_ip(text)
    found: list[tuple[dict[str, str], dict[str, Any], str]] = []
    for target in targets:
        raw, _ = _paginate(
            services, cfg, f"/sites/{_quote_segment(target['id'])}/clients"
        )
        for item in raw:
            matched_by = _matched_by(item, query_lower, query_mac, query_ip)
            if matched_by:
                found.append((target, item, matched_by))

    rank = {"id": 0, "macAddress": 1, "ipAddress": 2, "name": 3}
    found.sort(
        key=lambda entry: (
            rank[entry[2]],
            entry[0]["name"].lower(),
            str(entry[1].get("name") or "").lower(),
            str(entry[1].get("id") or ""),
        )
    )
    warnings = warnings_for(cfg)
    truncated = len(found) > MAX_LOOKUP_DETAILS
    if truncated:
        warnings.append(
            f"{len(found)} connected clients matched; showing the first "
            f"{MAX_LOOKUP_DETAILS}. Narrow the query or pass site="
        )
    matches: list[dict[str, Any]] = []
    for target, overview, matched_by in found[:MAX_LOOKUP_DETAILS]:
        detail_path = (
            f"/sites/{_quote_segment(target['id'])}/clients/"
            f"{_quote_segment(overview.get('id'))}"
        )
        detail: dict[str, Any] | None = None
        try:
            detail = _get_json(services, cfg, detail_path)
        except UnifiError as exc:
            if exc.reason != "not_found":
                raise
            warnings.append(
                f"client {overview.get('name') or overview.get('id')} disappeared before its "
                "details could be fetched; showing list fields only"
            )
        merged = {**overview, **detail} if isinstance(detail, dict) else dict(overview)
        row = _client_row(merged, target)
        row["matchedBy"] = matched_by
        if detail is None:
            row["detailUnavailable"] = True
        matches.append(row)
    return {
        "query": text,
        "matches": matches,
        "count": len(matches),
        "truncated": truncated,
        "warnings": warnings,
    }
