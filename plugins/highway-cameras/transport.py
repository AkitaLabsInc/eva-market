"""HTTP transport for the highway-cameras plugin.

Primary path: ``services.http.request`` from the Eva SDK, which applies the profile's
network policy and checks every resolved address at connect time. When no SDK HTTP
service is available (offline unit use), a stdlib urllib fallback applies the same
public-address guard before opening a connection.

The transport adds:
- a descriptive ``User-Agent`` and JSON Accept header,
- an HTTPS + allowlisted-host check before any request,
- no redirect following (a 3xx is reported as an error),
- a response body size cap (JSON and image caps differ),
- bounded retries on 429/502/503/504 with a short backoff,
- error messages that name the source and HTTP status without echoing the full URL
  (which may carry the developer key) or an unredacted response body.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping

from hermes_sdk import HttpError

DEFAULT_USER_AGENT = (
    "EvaHighwayCameras/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
)
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "application/json, */*;q=0.5",
}

DEFAULT_TIMEOUT = 15.0
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BYTES = 12 * 1024 * 1024
MAX_ATTEMPTS = 2
BASE_BACKOFF_SECONDS = 0.5
RETRY_STATUSES = frozenset({429, 502, 503, 504})


class FetchError(RuntimeError):
    """One upstream request that did not produce usable data."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        status: int | None = None,
        kind: str = "error",
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status = status
        # network | http | rate_limit | not_found | refused | parse | too_large
        self.kind = kind


# ── public-address guard (urllib fallback) ─────────────────────────────────────


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def ensure_public_http_url(url: str) -> str:
    """Refuse non-HTTPS, credentialed, non-standard-port, local or private destinations.

    Used only by the stdlib fallback path. The SDK path is checked by Eva's HttpService.
    """
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid URL") from exc
    if parsed.scheme != "https":
        raise ValueError("only https URLs are allowed")
    if parsed.username or parsed.password:
        raise ValueError("URLs with credentials are not allowed")
    if port is not None and port != 443:
        raise ValueError("only the standard HTTPS port is allowed")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or ("." not in host and not _is_ip_literal(host)):
        raise ValueError("host must be a public address")
    if host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("private hosts are blocked")
    if _is_ip_literal(host):
        if not ipaddress.ip_address(host).is_global:
            raise ValueError("private addresses are blocked")
        return url
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("host could not be resolved") from exc
    addresses = {info[4][0] for info in infos}
    if not addresses or any(not ipaddress.ip_address(addr).is_global for addr in addresses):
        raise ValueError("host must resolve only to public addresses")
    return url


def _clip(text: str, limit: int = 200) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _error_detail(body: bytes) -> str:
    """Best human-readable detail from an error response body (JSON, XML or plain text)."""
    if not body:
        return ""
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        payload = None
    if isinstance(payload, dict):
        for key in ("detail", "description", "message", "title", "Message", "error"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if "<" in text and ">" in text:
        stripped = " ".join(text.replace("<", " ").replace(">", " ").split())
        if stripped:
            return stripped
    return text


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Return 3xx responses to the caller instead of following them inside urllib."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


# ── transport ──────────────────────────────────────────────────────────────────


class HttpTransport:
    def __init__(
        self,
        services: Any = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        sleep: Callable[[float], Any] = time.sleep,
        max_attempts: int = MAX_ATTEMPTS,
        redact: Callable[[str], str] | None = None,
    ) -> None:
        self._services = services
        self._timeout = float(timeout)
        self._sleep = sleep
        self._max_attempts = max(1, int(max_attempts))
        self._redact = redact
        self._opener = urllib.request.build_opener(_NoRedirect)

    @property
    def uses_sdk(self) -> bool:
        return self._services is not None and getattr(self._services, "http", None) is not None

    # -- public methods -------------------------------------------------------

    def get_json(
        self,
        provider: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        allowed_hosts: set[str] | frozenset[str] | None = None,
    ) -> Any:
        """GET *url* and decode the response body as JSON."""
        _, _, body = self.request(
            provider, "GET", url, headers=headers, allowed_hosts=allowed_hosts
        )
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise FetchError(
                f"{provider}: response was not valid JSON", provider=provider, kind="parse"
            ) from exc

    def post_json(
        self,
        provider: str,
        url: str,
        payload: Any,
        *,
        headers: Mapping[str, str] | None = None,
        allowed_hosts: set[str] | frozenset[str] | None = None,
    ) -> Any:
        """POST *payload* as JSON to *url* and decode the response body as JSON."""
        merged = {"Content-Type": "application/json"}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        _, _, body = self.request(
            provider,
            "POST",
            url,
            headers=merged,
            json_body=payload,
            allowed_hosts=allowed_hosts,
        )
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise FetchError(
                f"{provider}: response was not valid JSON", provider=provider, kind="parse"
            ) from exc

    def get_bytes(
        self,
        provider: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        allowed_hosts: set[str] | frozenset[str] | None = None,
        max_bytes: int = MAX_IMAGE_BYTES,
    ) -> tuple[int, dict[str, str], bytes]:
        """GET *url* and return ``(status, headers, body)`` with an image-sized cap."""
        return self.request(
            provider, "GET", url, headers=headers, allowed_hosts=allowed_hosts, max_bytes=max_bytes
        )

    def request(
        self,
        provider: str,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        allowed_hosts: set[str] | frozenset[str] | None = None,
        max_bytes: int = MAX_BODY_BYTES,
    ) -> tuple[int, dict[str, str], bytes]:
        """Perform *method* on *url* and return ``(status, headers, body)`` for a 2xx answer."""
        self._check_url(provider, url, allowed_hosts)
        attempts = self._max_attempts
        last_error: FetchError | None = None
        for attempt in range(attempts):
            status, resp_headers, body = self._perform(
                provider, method, url, headers, json_body, max_bytes
            )
            if 200 <= status < 300:
                return status, resp_headers, body
            last_error = self._status_error(provider, status, body)
            if status in RETRY_STATUSES and attempt < attempts - 1:
                self._sleep(BASE_BACKOFF_SECONDS * (attempt + 1))
                continue
            raise last_error
        raise last_error or FetchError(f"{provider}: request failed", provider=provider)

    # -- internals ------------------------------------------------------------

    def _check_url(
        self,
        provider: str,
        url: str,
        allowed_hosts: set[str] | frozenset[str] | None,
    ) -> None:
        try:
            parsed = urllib.parse.urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise FetchError(f"{provider}: invalid URL", provider=provider, kind="refused") from exc
        if parsed.scheme != "https" or parsed.username or parsed.password:
            raise FetchError(
                f"{provider}: only credential-free https URLs are requested",
                provider=provider,
                kind="refused",
            )
        if port is not None and port != 443:
            raise FetchError(
                f"{provider}: only the standard HTTPS port is requested",
                provider=provider,
                kind="refused",
            )
        host = (parsed.hostname or "").lower().rstrip(".")
        allowed = {str(h).lower() for h in (allowed_hosts or ())}
        if not host or (allowed and host not in allowed):
            raise FetchError(
                f"{provider}: host is not in the request allow-list",
                provider=provider,
                kind="refused",
            )

    def _merge_headers(self, headers: Mapping[str, str] | None) -> dict[str, str]:
        merged = dict(DEFAULT_HEADERS)
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        return merged

    def _perform(
        self,
        provider: str,
        method: str,
        url: str,
        headers: Mapping[str, str] | None,
        json_body: Any,
        max_bytes: int,
    ) -> tuple[int, dict[str, str], bytes]:
        if self.uses_sdk:
            return self._sdk_once(provider, method, url, headers, json_body, max_bytes)
        return self._urllib_once(provider, method, url, headers, json_body, max_bytes)

    def _sdk_once(
        self,
        provider: str,
        method: str,
        url: str,
        headers: Mapping[str, str] | None,
        json_body: Any,
        max_bytes: int,
    ) -> tuple[int, dict[str, str], bytes]:
        try:
            kwargs: dict[str, Any] = {
                "headers": self._merge_headers(headers),
                "timeout": self._timeout,
            }
            if json_body is not None:
                kwargs["json"] = json_body
            response = self._services.http.request(method, url, **kwargs)
        except HttpError as exc:
            reason = getattr(exc, "reason", "failed")
            kind = "refused" if reason == "refused" else "network"
            detail = self._safe_text(str(exc))
            raise FetchError(
                f"{provider}: {detail or 'request failed'}", provider=provider, kind=kind
            ) from exc
        except Exception as exc:  # pragma: no cover - defensive: host transport failure
            raise FetchError(
                f"{provider}: request failed ({type(exc).__name__})", provider=provider, kind="network"
            ) from exc
        status = int(getattr(response, "status", 0) or 0)
        resp_headers = {
            str(k): str(v) for k, v in dict(getattr(response, "headers", {}) or {}).items()
        }
        body = bytes(getattr(response, "body", b"") or b"")
        if len(body) > max_bytes:
            raise FetchError(
                f"{provider}: response exceeds {max_bytes} bytes",
                provider=provider,
                kind="too_large",
            )
        return status, resp_headers, body

    def _urllib_once(
        self,
        provider: str,
        method: str,
        url: str,
        headers: Mapping[str, str] | None,
        json_body: Any,
        max_bytes: int,
    ) -> tuple[int, dict[str, str], bytes]:
        try:
            ensure_public_http_url(url)
        except ValueError as exc:
            raise FetchError(f"{provider}: {exc}", provider=provider, kind="refused") from exc
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
        request = urllib.request.Request(
            url, data=data, headers=self._merge_headers(headers), method=method
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise FetchError(
                        f"{provider}: response exceeds {max_bytes} bytes",
                        provider=provider,
                        kind="too_large",
                    )
                return int(response.status), dict(response.headers.items()), body
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(max_bytes) or b""
            except Exception:
                body = b""
            return int(exc.code), dict(exc.headers.items()) if exc.headers else {}, body
        except FetchError:
            raise
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            raise FetchError(
                f"{provider}: network error ({type(exc).__name__})", provider=provider, kind="network"
            ) from exc

    def _safe_text(self, text: str) -> str:
        redacted = text
        if self._redact is not None:
            try:
                redacted = self._redact(redacted)
            except Exception:
                pass
        return _clip(redacted, 200)

    def _status_error(self, provider: str, status: int, body: bytes) -> FetchError:
        detail = self._safe_text(_error_detail(body)) if body else ""
        if status == 404:
            kind = "not_found"
        elif status in (401, 403):
            kind = "refused"
        elif status == 429:
            kind = "rate_limit"
        else:
            kind = "http"
        suffix = f": {detail}" if detail else ""
        message = f"{provider}: HTTP {status}{suffix}"
        return FetchError(message, provider=provider, status=status, kind=kind)
