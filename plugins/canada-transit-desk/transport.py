"""HTTP transport for the canada-transit-desk plugin.

Primary path: ``services.http.request`` from the Eva SDK, which applies the
profile's network policy and checks every resolved address at connect time.
When no SDK HTTP service is available (offline use), a stdlib urllib fallback
applies the same public-address guard before opening a connection.

Differences from a plain allow-listed transport, both forced by verified
agency behaviour on 2027-01-02:

- Plain ``http`` is allowed for exactly ``gtfs.ltconline.ca`` (London Transit
  realtime only answers over HTTP; its HTTPS port resets the connection).
  Every other agency is HTTPS.
- Redirects are followed (max 5 hops) only when the target host is in the
  caller's allow-list or matches a per-agency redirect suffix (Calgary's
  Socrata download 302s to a presigned ``*.amazonaws.com`` URL; STM's static
  zip 302s within ``www.stm.info``). Any other redirect target is refused.

The transport adds a descriptive User-Agent, a response body size cap and
bounded retries on 429/502/503/504. API keys are redacted from error text.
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

DEFAULT_USER_AGENT = "EvaCanadaTransitDesk/0.1.0 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "application/json, text/plain, */*;q=0.5",
}
DEFAULT_TIMEOUT = 30.0
MAX_BODY_BYTES = 12 * 1024 * 1024
MAX_ATTEMPTS = 2
BASE_BACKOFF_SECONDS = 0.5
RETRY_STATUSES = frozenset({429, 502, 503, 504})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5
HTTP_HOSTS = frozenset({"gtfs.ltconline.ca"})


class FetchError(RuntimeError):
    """One upstream request that did not produce usable data."""

    def __init__(self, message: str, *, provider: str = "", status: int | None = None, kind: str = "error") -> None:
        super().__init__(message)
        self.provider = provider
        self.status = status
        # network | http | rate_limit | not_found | refused | parse | too_large


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def ensure_public_http_url(url: str, *, allow_http_hosts: frozenset[str] = HTTP_HOSTS) -> str:
    """Refuse credentialed, non-standard-port, local or private destinations.

    Used only by the stdlib fallback path. HTTPS everywhere; HTTP only for
    hosts in ``allow_http_hosts`` (London Transit realtime).
    """
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid URL") from exc
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.username or parsed.password:
        raise ValueError("URLs with credentials are not allowed")
    if parsed.scheme == "https":
        if port is not None and port != 443:
            raise ValueError("only the standard HTTPS port is allowed")
    elif parsed.scheme == "http":
        if host not in allow_http_hosts:
            raise ValueError("plain http is only allowed for the London Transit realtime host")
        if port is not None and port != 80:
            raise ValueError("only the standard HTTP port is allowed")
    else:
        raise ValueError("only http(s) URLs are allowed")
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
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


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
        # FakeServices binds an offline guard for http when none was supplied; calling
        # it raises, which _sdk_once converts to a network FetchError. Real Eva binds
        # the profile-policy HttpService here.
        return self._services is not None and getattr(self._services, "http", None) is not None

    def get_json(self, provider: str, url: str, *, headers=None, allowed_hosts=None, redirect_suffixes=(), max_bytes: int = MAX_BODY_BYTES) -> Any:
        _, _, body = self.request(provider, "GET", url, headers=headers, allowed_hosts=allowed_hosts, redirect_suffixes=redirect_suffixes, max_bytes=max_bytes)
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise FetchError(f"{provider}: response was not valid JSON", provider=provider, kind="parse") from exc

    def get_bytes(self, provider: str, url: str, *, headers=None, allowed_hosts=None, redirect_suffixes=(), max_bytes: int = MAX_BODY_BYTES) -> tuple[int, dict[str, str], bytes]:
        return self.request(provider, "GET", url, headers=headers, allowed_hosts=allowed_hosts, redirect_suffixes=redirect_suffixes, max_bytes=max_bytes)

    def request(self, provider: str, method: str, url: str, *, headers=None, json_body: Any = None, allowed_hosts=None, redirect_suffixes=(), max_bytes: int = MAX_BODY_BYTES) -> tuple[int, dict[str, str], bytes]:
        self._check_url(provider, url, allowed_hosts)
        last_error: FetchError | None = None
        for attempt in range(self._max_attempts):
            status, resp_headers, body = self._perform_with_redirects(provider, method, url, headers, json_body, max_bytes, allowed_hosts, redirect_suffixes)
            if 200 <= status < 300:
                return status, resp_headers, body
            last_error = self._status_error(provider, status, body)
            if status in RETRY_STATUSES and attempt < self._max_attempts - 1:
                self._sleep(BASE_BACKOFF_SECONDS * (attempt + 1))
                continue
            raise last_error
        raise last_error or FetchError(f"{provider}: request failed", provider=provider)

    def _perform_with_redirects(self, provider, method, url, headers, json_body, max_bytes, allowed_hosts, redirect_suffixes):
        current_url = url
        for _hop in range(MAX_REDIRECTS + 1):
            status, resp_headers, body = self._perform(provider, method, current_url, headers, json_body, max_bytes)
            if status not in REDIRECT_STATUSES:
                return status, resp_headers, body
            location = _header_value(resp_headers, "location")
            if not location:
                return status, resp_headers, body
            next_url = urllib.parse.urljoin(current_url, location)
            self._check_redirect_url(provider, next_url, allowed_hosts, redirect_suffixes)
            current_url = next_url
        raise FetchError(f"{provider}: too many redirects", provider=provider, kind="http")

    def _check_url(self, provider: str, url: str, allowed_hosts) -> None:
        try:
            parsed = urllib.parse.urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise FetchError(f"{provider}: invalid URL", provider=provider, kind="refused") from exc
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.username or parsed.password or not host:
            raise FetchError(f"{provider}: only credential-free URLs are requested", provider=provider, kind="refused")
        if parsed.scheme == "https":
            if port is not None and port != 443:
                raise FetchError(f"{provider}: only the standard HTTPS port is requested", provider=provider, kind="refused")
        elif parsed.scheme == "http":
            if host not in HTTP_HOSTS or (port is not None and port != 80):
                raise FetchError(f"{provider}: plain http is refused for this host", provider=provider, kind="refused")
        else:
            raise FetchError(f"{provider}: only http(s) URLs are requested", provider=provider, kind="refused")
        allowed = {str(h).lower() for h in (allowed_hosts or ())}
        if not allowed or host not in allowed:
            raise FetchError(f"{provider}: host is not in the request allow-list", provider=provider, kind="refused")

    def _check_redirect_url(self, provider: str, url: str, allowed_hosts, redirect_suffixes) -> None:
        try:
            parsed = urllib.parse.urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise FetchError(f"{provider}: invalid redirect URL", provider=provider, kind="refused") from exc
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.username or parsed.password or not host:
            raise FetchError(f"{provider}: redirect to credentialed URL refused", provider=provider, kind="refused")
        allowed = {str(h).lower() for h in (allowed_hosts or ())}
        suffixes = tuple(str(s).lower() for s in (redirect_suffixes or ()) if str(s).startswith("."))
        if host not in allowed and not any(host.endswith(suffix) and host != suffix[1:] for suffix in suffixes):
            raise FetchError(f"{provider}: redirect host is not allow-listed", provider=provider, kind="refused")
        if parsed.scheme == "https":
            if port is not None and port != 443:
                raise FetchError(f"{provider}: redirect to non-standard HTTPS port refused", provider=provider, kind="refused")
        elif parsed.scheme == "http":
            if host not in HTTP_HOSTS or (port is not None and port != 80):
                raise FetchError(f"{provider}: redirect to plain http refused for this host", provider=provider, kind="refused")
        else:
            raise FetchError(f"{provider}: redirect to non-http(s) URL refused", provider=provider, kind="refused")

    def _merge_headers(self, headers) -> dict[str, str]:
        merged = dict(DEFAULT_HEADERS)
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        return merged

    def _perform(self, provider, method, url, headers, json_body, max_bytes):
        if self.uses_sdk:
            return self._sdk_once(provider, method, url, headers, json_body, max_bytes)
        return self._urllib_once(provider, method, url, headers, json_body, max_bytes)

    def _sdk_once(self, provider, method, url, headers, json_body, max_bytes):
        try:
            kwargs: dict[str, Any] = {"headers": self._merge_headers(headers), "timeout": self._timeout}
            if json_body is not None:
                kwargs["json"] = json_body
            response = self._services.http.request(method, url, **kwargs)
        except HttpError as exc:
            reason = getattr(exc, "reason", "failed")
            kind = "refused" if reason == "refused" else "network"
            detail = self._safe_text(str(exc))
            raise FetchError(f"{provider}: {detail or 'request failed'}", provider=provider, kind=kind) from exc
        except Exception as exc:  # defensive: host transport failure (incl. offline fakes)
            raise FetchError(f"{provider}: request failed ({type(exc).__name__})", provider=provider, kind="network") from exc
        status = int(getattr(response, "status", 0) or 0)
        resp_headers = {str(k): str(v) for k, v in dict(getattr(response, "headers", {}) or {}).items()}
        body = bytes(getattr(response, "body", b"") or b"")
        if len(body) > max_bytes:
            raise FetchError(f"{provider}: response exceeds {max_bytes} bytes", provider=provider, kind="too_large")
        return status, resp_headers, body

    def _urllib_once(self, provider, method, url, headers, json_body, max_bytes):
        try:
            ensure_public_http_url(url)
        except ValueError as exc:
            raise FetchError(f"{provider}: {exc}", provider=provider, kind="refused") from exc
        data = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=self._merge_headers(headers), method=method)
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise FetchError(f"{provider}: response exceeds {max_bytes} bytes", provider=provider, kind="too_large")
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
            raise FetchError(f"{provider}: network error ({type(exc).__name__})", provider=provider, kind="network") from exc

    def _safe_text(self, text: str) -> str:
        redacted = text
        if self._redact is not None:
            try:
                redacted = str(self._redact(redacted))
            except Exception:
                pass
        return _clip(redacted, 200)

    def _status_error(self, provider: str, status: int, body: bytes) -> FetchError:
        detail = self._safe_text(_error_detail(body)) if body else ""
        kind = "not_found" if status == 404 else "refused" if status in (401, 403) else "rate_limit" if status == 429 else "http"
        suffix = f": {detail}" if detail else ""
        return FetchError(f"{provider}: HTTP {status}{suffix}", provider=provider, status=status, kind=kind)


def _header_value(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in (headers or {}).items():
        if str(key).lower() == wanted and str(value).strip():
            return str(value).strip()
    return None
