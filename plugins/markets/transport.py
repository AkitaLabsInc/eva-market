"""HTTP transport for the markets plugin.

Primary path: ``services.http.request`` from the Eva SDK, which applies the profile's network
policy and checks every resolved address at connect time. When no ``Services`` object is
available (offline unit use, scripts), a stdlib urllib fallback applies the same public-address
guard (``ensure_public_http_url``) before opening a connection and on every redirect.

The transport adds:
- per-provider minimum interval pacing (a simple rate budget),
- bounded retries on 429/502/503/504, honouring ``Retry-After`` (delta-seconds or HTTP date),
- redirect following with no credential downgrade and an explicit host allow-list,
- error messages that name the provider and status but never include the request URL (API keys
  travel in query strings for several providers) or an unredacted response body.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping

from hermes_sdk import HttpError

from .util import parse_provider_message

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = "EvaMarkets/0.1 (+https://github.com/AkitaLabsInc/eva-market)"
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "application/json, application/xml, text/xml;q=0.9, */*;q=0.8",
}

DEFAULT_TIMEOUT = 15.0
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 3
MAX_ATTEMPTS = 3
BASE_BACKOFF_SECONDS = 0.5
MAX_RETRY_SLEEP_SECONDS = 20.0

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
RETRY_STATUSES = frozenset({429, 502, 503, 504})


class FetchError(RuntimeError):
    """One provider request that did not produce usable data."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        status: int | None = None,
        retry_after: float | None = None,
        kind: str = "error",
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status = status
        self.retry_after = retry_after
        self.kind = kind  # network | http | auth | rate_limit | refused | parse | redirect


# ── public-address guard (urllib fallback) ─────────────────────────────────────


def ensure_public_http_url(url: str) -> str:
    """Refuse non-HTTP(S), credentialed, non-standard-port, local or private destinations.

    Used only by the stdlib fallback path. The SDK path is checked by Eva's HttpService.
    """
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid URL") from exc
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("only http and https URLs are allowed")
    if parsed.username or parsed.password:
        raise ValueError("URLs with credentials are not allowed")
    if port is not None and port not in {80, 443}:
        raise ValueError("only standard HTTP/HTTPS ports are allowed")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or "." not in host and not _is_ip_literal(host):
        raise ValueError("host must be a public address")
    if host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("private hosts are blocked")
    if _is_ip_literal(host):
        if not ipaddress.ip_address(host).is_global:
            raise ValueError("private addresses are blocked")
        return url
    try:
        infos = socket.getaddrinfo(host, port or (443 if parsed.scheme == "https" else 80),
                                   type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("host could not be resolved") from exc
    addresses = {info[4][0] for info in infos}
    if not addresses or any(not ipaddress.ip_address(addr).is_global for addr in addresses):
        raise ValueError("host must resolve only to public addresses")
    return url


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _clip(text: str, limit: int = 200) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_retry_after(value: Any, *, now: float | None = None) -> float | None:
    """``Retry-After`` as seconds from now (delta-seconds or HTTP date), or None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    current = datetime.now(UTC).timestamp() if now is None else float(now)
    return max(0.0, when.timestamp() - current)


def _header(headers: Mapping[str, Any] | None, name: str) -> str | None:
    if not headers:
        return None
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return None if value is None else str(value)
    return None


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
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        max_attempts: int = MAX_ATTEMPTS,
        redact: Callable[[str], str] | None = None,
    ) -> None:
        self._services = services
        self._timeout = float(timeout)
        self._sleep = sleep
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._max_attempts = max(1, int(max_attempts))
        self._reattempt = self._max_attempts > 1
        self._redact = redact
        self._rate_lock = threading.Lock()
        self._last_request: dict[str, float] = {}
        self._opener = urllib.request.build_opener(_NoRedirect)

    @property
    def uses_sdk(self) -> bool:
        return self._services is not None and getattr(self._services, "http", None) is not None

    # -- public methods -------------------------------------------------------

    def request(
        self,
        provider: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        min_interval: float = 0.0,
        allowed_hosts: set[str] | frozenset[str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        """GET *url* and return ``(status, headers, body)`` for a 2xx answer."""
        attempts = self._max_attempts if self._reattempt else 1
        last_error: FetchError | None = None
        for attempt in range(attempts):
            status, resp_headers, body = self._perform(
                provider, url, headers, allowed_hosts, min_interval
            )
            if 200 <= status < 300:
                return status, resp_headers, body
            if status in RETRY_STATUSES:
                retry_after = parse_retry_after(_header(resp_headers, "retry-after"),
                                                now=self._wall_clock())
                if attempt < attempts - 1:
                    delay = retry_after if retry_after is not None else (
                        BASE_BACKOFF_SECONDS * (2 ** attempt)
                    )
                    self._sleep(min(max(0.0, delay), MAX_RETRY_SLEEP_SECONDS))
                    last_error = self._status_error(provider, status, resp_headers, body,
                                                    retry_after=retry_after)
                    continue
                raise self._status_error(provider, status, resp_headers, body,
                                         retry_after=retry_after)
            raise self._status_error(provider, status, resp_headers, body)
        # Unreachable: the loop either returns or raises.
        raise last_error or FetchError(f"{provider}: request failed")

    def get_json(
        self,
        provider: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        min_interval: float = 0.0,
        allowed_hosts: set[str] | frozenset[str] | None = None,
    ) -> Any:
        _, _, body = self.request(
            provider, url, headers=headers, min_interval=min_interval, allowed_hosts=allowed_hosts
        )
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise FetchError(f"{provider}: response was not valid JSON", provider=provider,
                             kind="parse") from exc

    def get_text(
        self,
        provider: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        min_interval: float = 0.0,
        allowed_hosts: set[str] | frozenset[str] | None = None,
    ) -> str:
        _, _, body = self.request(
            provider, url, headers=headers, min_interval=min_interval, allowed_hosts=allowed_hosts
        )
        return body.decode("utf-8", "replace")

    # -- internals ------------------------------------------------------------

    def _throttle(self, provider: str, min_interval: float) -> None:
        if not provider or min_interval <= 0:
            return
        with self._rate_lock:
            now = float(self._monotonic())
            last = self._last_request.get(provider)
            if last is not None:
                wait = last + float(min_interval) - now
                if wait > 0:
                    self._sleep(wait)
                    now = last + float(min_interval)
            self._last_request[provider] = now

    def _perform(
        self,
        provider: str,
        url: str,
        headers: Mapping[str, str] | None,
        allowed_hosts: set[str] | frozenset[str] | None,
        min_interval: float,
    ) -> tuple[int, dict[str, str], bytes]:
        current = url
        hops = 0
        while True:
            self._throttle(provider, min_interval)
            if self.uses_sdk:
                status, resp_headers, body = self._sdk_once(provider, current, headers)
            else:
                status, resp_headers, body = self._urllib_once(provider, current, headers)
            if status not in REDIRECT_STATUSES:
                return status, resp_headers, body
            location = _header(resp_headers, "location")
            if not location:
                return status, resp_headers, body
            if hops >= MAX_REDIRECTS:
                raise FetchError(f"{provider}: too many redirects", provider=provider,
                                 kind="redirect")
            try:
                target = urllib.parse.urljoin(current, location)
                parsed = urllib.parse.urlsplit(target)
            except ValueError as exc:
                raise FetchError(f"{provider}: invalid redirect target", provider=provider,
                                 kind="redirect") from exc
            if parsed.scheme != "https" or parsed.username or parsed.password:
                raise FetchError(f"{provider}: redirect target must be an https URL without credentials",
                                 provider=provider, kind="refused")
            allowed = set(allowed_hosts) if allowed_hosts else {host_of(current)}
            target_host = (parsed.hostname or "").lower()
            if target_host not in allowed:
                raise FetchError(f"{provider}: redirect target host is not allow-listed",
                                 provider=provider, kind="refused")
            current = target
            hops += 1

    def _merge_headers(self, headers: Mapping[str, str] | None) -> dict[str, str]:
        merged = dict(DEFAULT_HEADERS)
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        return merged

    def _sdk_once(self, provider: str, url: str,
                  headers: Mapping[str, str] | None) -> tuple[int, dict[str, str], bytes]:
        try:
            response = self._services.http.request(
                "GET", url, headers=self._merge_headers(headers), timeout=self._timeout
            )
        except HttpError as exc:
            reason = getattr(exc, "reason", "failed")
            kind = "refused" if reason == "refused" else "network"
            detail = self._safe_text(str(exc))
            raise FetchError(f"{provider}: {detail or 'request failed'}", provider=provider,
                             kind=kind) from exc
        except Exception as exc:  # pragma: no cover - defensive: host transport failure
            raise FetchError(f"{provider}: request failed ({type(exc).__name__})",
                             provider=provider, kind="network") from exc
        status = int(getattr(response, "status", 0) or 0)
        resp_headers = {str(k): str(v) for k, v in dict(getattr(response, "headers", {}) or {}).items()}
        body = bytes(getattr(response, "body", b"") or b"")
        if len(body) > MAX_BODY_BYTES:
            raise FetchError(f"{provider}: response exceeds {MAX_BODY_BYTES} bytes",
                             provider=provider, kind="http")
        return status, resp_headers, body

    def _urllib_once(self, provider: str, url: str,
                     headers: Mapping[str, str] | None) -> tuple[int, dict[str, str], bytes]:
        try:
            ensure_public_http_url(url)
        except ValueError as exc:
            raise FetchError(f"{provider}: {exc}", provider=provider, kind="refused") from exc
        request = urllib.request.Request(url, headers=self._merge_headers(headers), method="GET")
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                body = response.read(MAX_BODY_BYTES + 1)
                if len(body) > MAX_BODY_BYTES:
                    raise FetchError(f"{provider}: response exceeds {MAX_BODY_BYTES} bytes",
                                     provider=provider, kind="http")
                return int(response.status), dict(response.headers.items()), body
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(MAX_BODY_BYTES) or b""
            except Exception:
                body = b""
            return int(exc.code), dict(exc.headers.items()) if exc.headers else {}, body
        except FetchError:
            raise
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            raise FetchError(f"{provider}: network error ({type(exc).__name__})",
                             provider=provider, kind="network") from exc

    def _safe_text(self, text: str) -> str:
        redacted = text
        if self._redact is not None:
            try:
                redacted = self._redact(redacted)
            except Exception:
                pass
        return _clip(redacted, 200)

    def _status_error(
        self,
        provider: str,
        status: int,
        resp_headers: Mapping[str, str],
        body: bytes,
        *,
        retry_after: float | None = None,
    ) -> FetchError:
        detail = ""
        text = body.decode("utf-8", "replace") if body else ""
        if text:
            try:
                payload = json.loads(text)
            except (ValueError, TypeError):
                payload = None
            if payload is not None:
                detail = parse_provider_message(payload)
            if not detail:
                detail = _clip(text, 160)
        detail = self._safe_text(detail) if detail else ""
        if status in (401, 403):
            kind = "auth"
        elif status == 429:
            kind = "rate_limit"
        else:
            kind = "http"
        suffix = f": {detail}" if detail else ""
        message = f"{provider}: HTTP {status}{suffix}"
        return FetchError(message, provider=provider, status=status, retry_after=retry_after,
                          kind=kind)
