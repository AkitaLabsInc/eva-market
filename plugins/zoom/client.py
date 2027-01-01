"""Zoom REST API v2 client over ``services.http.request``.

Every request goes through the plugin's ``HttpService`` so the profile's network
policy applies and the host enforces its host allowlist / private-address rules.
The bearer token comes from :class:`~zoom.auth.ZoomTokenProvider` and is attached
only to Zoom hosts (``zoom.us`` and ``*.zoom.us``); a 401 invalidates the cached
token and retries once with a fresh one. HTTP 429 honours ``Retry-After`` (capped
at 8 seconds per wait); 5xx and transport errors back off exponentially up to the
configured retry count. Redirects are returned unfollowed by the host, so
:meth:`ZoomClient.download` follows up to five hops itself, re-checking each URL
against ``services.policy.check_fetch`` and dropping the Authorization header
once a hop leaves Zoom's hosts.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping
from urllib.parse import quote, urlencode, urljoin, urlsplit

from hermes_sdk import HttpError

from .auth import ZoomTokenProvider
from .errors import ZoomError

API_BASE_URL = "https://api.zoom.us/v2"
USER_AGENT = "Eva-Zoom-Plugin/0.1.0"
MAX_REDIRECTS = 5
MAX_RETRY_DELAY_SECONDS = 8.0
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


def header_value(headers: Mapping[str, Any] | None, name: str) -> str | None:
    """Case-insensitive header lookup; None when absent."""
    if not headers:
        return None
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return None if value is None else str(value)
    return None


def parse_retry_after(headers: Mapping[str, Any] | None) -> float | None:
    """``Retry-After`` as seconds (delta-seconds or an HTTP date), or None."""
    raw = header_value(headers, "retry-after")
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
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
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def is_zoom_host(url_or_host: str) -> bool:
    """Whether a URL's host is ``zoom.us`` or a subdomain of it."""
    text = str(url_or_host or "").strip()
    if "://" in text:
        host = (urlsplit(text).hostname or "").lower()
    else:
        host = text.split("/")[0].split(":")[0].lower()
    return host == "zoom.us" or host.endswith(".zoom.us")


def zoom_error_detail(response: Any) -> tuple[str, int | None]:
    """Best human-readable detail from a Zoom API error body, plus its numeric code."""
    try:
        payload = response.json()
    except ValueError:
        text = " ".join(str(getattr(response, "text", "") or "").split())
        return (text[:300] or "unknown error"), None
    if isinstance(payload, dict):
        message = None
        for key in ("message", "reason", "error_description", "error"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                message = value.strip()
                break
        code = payload.get("code")
        numeric_code = code if isinstance(code, int) and not isinstance(code, bool) else None
        if message is not None:
            suffix = f" (code {numeric_code})" if numeric_code is not None else ""
            return " ".join(message.split())[:300] + suffix, numeric_code
        if numeric_code is not None:
            return f"Zoom error code {numeric_code}", numeric_code
    return "unknown error", None


def encode_meeting_id(meeting_id: int | str) -> str:
    """Path-safe Zoom meeting identifier.

    Numeric meeting IDs pass through unchanged. Meeting UUIDs may contain ``/``,
    ``+`` and ``==``; Zoom's docs require UUIDs with special characters (and
    others ending in ``==``) to be double URL-encoded, so every non-numeric
    identifier is percent-encoded twice.
    """
    raw = str(meeting_id).strip()
    if raw.isdigit():
        return raw
    return quote(quote(raw, safe=""), safe="")


def _backoff(attempt: int, retry_after: float | None = None) -> float:
    if retry_after is not None:
        return max(0.0, min(MAX_RETRY_DELAY_SECONDS, float(retry_after)))
    return min(MAX_RETRY_DELAY_SECONDS, 0.5 * (2 ** attempt))


class ZoomClient:
    """Minimal Zoom API client with token refresh, retries and redirect-aware downloads."""

    def __init__(
        self,
        token_provider: ZoomTokenProvider,
        *,
        http: Any,
        policy: Any = None,
        base_url: str = API_BASE_URL,
        timeout: float = 30.0,
        max_retries: int = 2,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.token_provider = token_provider
        self.http = http
        self.policy = policy
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.max_retries = max(0, int(max_retries))
        self._sleep = sleep or time.sleep

    # -- helpers -----------------------------------------------------------------

    def _url(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        if path.startswith(("http://", "https://")):
            url = path
        else:
            url = f"{self.base_url}{path if path.startswith('/') else '/' + path}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                query = urlencode(clean, doseq=True, quote_via=quote, safe="")
                url = f"{url}{'&' if '?' in url else '?'}{query}"
        return url

    def _check_fetch(self, url: str) -> None:
        if self.policy is None:
            return
        try:
            refusal = self.policy.check_fetch(url)
        except Exception as exc:  # noqa: BLE001 - policy failure blocks by default
            raise ZoomError(
                f"Zoom request was blocked by host policy ({type(exc).__name__}).",
                reason="policy_denied",
            ) from exc
        if refusal:
            raise ZoomError(f"Zoom request blocked by host policy: {refusal}", reason="policy_denied")

    @staticmethod
    def _transport_reason(exc: HttpError) -> str:
        return "policy_refused" if getattr(exc, "reason", None) == "refused" else "network_error"

    # -- JSON requests -----------------------------------------------------------

    def request_json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Any | None = None,
    ) -> Any:
        """Send one API request and decode its JSON body (None for 204/empty)."""
        url = self._url(path, params)
        self._check_fetch(url)
        transient_attempt = 0
        auth_retried = False
        force_refresh = False
        while True:
            token = self.token_provider.get_access_token(force_refresh=force_refresh)
            force_refresh = False
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            }
            if json_body is not None:
                headers["Content-Type"] = "application/json"
            try:
                response = self.http.request(
                    method, url, headers=headers, json=json_body, timeout=self.timeout
                )
            except HttpError as exc:
                if getattr(exc, "reason", None) == "refused":
                    raise ZoomError(
                        f"Zoom {method} request was refused by host policy: {str(exc).strip()[:300]}",
                        reason="policy_refused",
                    ) from exc
                if transient_attempt < self.max_retries:
                    self._sleep(_backoff(transient_attempt))
                    transient_attempt += 1
                    continue
                raise ZoomError(
                    f"Zoom {method} request failed: {str(exc).strip()[:300]}",
                    reason=self._transport_reason(exc),
                ) from exc
            except Exception as exc:  # noqa: BLE001 - transport boundary
                raise ZoomError(
                    f"Zoom {method} request failed ({type(exc).__name__}).",
                    reason="network_error",
                ) from exc

            status = response.status
            if 200 <= status < 300:
                if status == 204 or not response.body:
                    return None
                try:
                    return response.json()
                except ValueError as exc:
                    raise ZoomError(
                        f"Zoom returned invalid JSON for {method} {path}.",
                        reason="invalid_response",
                    ) from exc

            if status == 401:
                self.token_provider.invalidate()
                if not auth_retried:
                    auth_retried = True
                    force_refresh = True
                    continue
                detail, _ = zoom_error_detail(response)
                raise ZoomError(
                    f"Zoom rejected the access token (HTTP 401): {detail}. Check that the "
                    "Server-to-Server OAuth app is activated and has the required scopes.",
                    reason="auth_failed",
                    status=401,
                )

            if status == 429:
                retry_after = parse_retry_after(response.headers)
                if transient_attempt < self.max_retries:
                    self._sleep(_backoff(transient_attempt, retry_after))
                    transient_attempt += 1
                    continue
                detail, _ = zoom_error_detail(response)
                wait = f"{int(retry_after)}s" if retry_after is not None else "a short wait"
                raise ZoomError(
                    f"Zoom rate limit reached (HTTP 429): {detail}. Retry after {wait}.",
                    reason="rate_limited",
                    status=429,
                    retry_after_seconds=retry_after,
                )

            if 500 <= status < 600:
                if transient_attempt < self.max_retries:
                    self._sleep(_backoff(transient_attempt, parse_retry_after(response.headers)))
                    transient_attempt += 1
                    continue
                detail, _ = zoom_error_detail(response)
                raise ZoomError(
                    f"Zoom server error (HTTP {status}): {detail}",
                    reason="api_error",
                    status=status,
                )

            detail, _ = zoom_error_detail(response)
            reason = {
                400: "bad_request",
                403: "forbidden",
                404: "not_found",
            }.get(status, "api_error")
            raise ZoomError(
                f"Zoom API error (HTTP {status}): {detail}", reason=reason, status=status
            )

    # -- downloads ---------------------------------------------------------------

    def download(
        self,
        url: str,
        *,
        accept: str = "text/vtt, text/plain;q=0.9, */*;q=0.1",
    ) -> dict[str, Any]:
        """GET a Zoom download URL, following redirects with policy checks per hop."""
        current = str(url).strip()
        if not current:
            raise ZoomError("Zoom download URL is empty.", reason="download_failed")
        redirects = 0
        transient_attempt = 0
        auth_retried = False
        force_refresh = False
        while True:
            self._check_fetch(current)
            token = self.token_provider.get_access_token(force_refresh=force_refresh)
            force_refresh = False
            headers = {"Accept": accept, "User-Agent": USER_AGENT}
            if is_zoom_host(current):
                headers["Authorization"] = f"Bearer {token}"
            try:
                response = self.http.request("GET", current, headers=headers, timeout=self.timeout)
            except HttpError as exc:
                if getattr(exc, "reason", None) == "refused":
                    raise ZoomError(
                        f"Zoom download was refused by host policy: {str(exc).strip()[:300]}",
                        reason="policy_refused",
                    ) from exc
                if transient_attempt < self.max_retries:
                    self._sleep(_backoff(transient_attempt))
                    transient_attempt += 1
                    continue
                raise ZoomError(
                    f"Zoom download failed: {str(exc).strip()[:300]}",
                    reason=self._transport_reason(exc),
                ) from exc
            except Exception as exc:  # noqa: BLE001 - transport boundary
                raise ZoomError(
                    f"Zoom download failed ({type(exc).__name__}).", reason="download_failed"
                ) from exc

            status = response.status
            if status in _REDIRECT_STATUSES:
                location = header_value(response.headers, "location")
                if not location or not location.strip():
                    raise ZoomError(
                        "Zoom download redirect did not include a Location header.",
                        reason="download_failed",
                        status=status,
                    )
                if redirects >= MAX_REDIRECTS:
                    raise ZoomError(
                        f"Zoom download exceeded {MAX_REDIRECTS} redirects.",
                        reason="download_failed",
                        status=status,
                    )
                next_url = urljoin(current, location.strip())
                parts = urlsplit(next_url)
                if (
                    parts.scheme != "https"
                    or not parts.hostname
                    or parts.username is not None
                    or parts.password is not None
                ):
                    raise ZoomError(
                        "Refusing Zoom download redirect to an unsupported URL.",
                        reason="download_failed",
                    )
                current = next_url
                redirects += 1
                continue

            if status == 401 and not auth_retried and is_zoom_host(current):
                auth_retried = True
                self.token_provider.invalidate()
                force_refresh = True
                continue

            if 200 <= status < 300:
                body = response.body if isinstance(response.body, (bytes, bytearray)) else bytes(response.body or b"")
                return {
                    "body": bytes(body),
                    "content_type": header_value(response.headers, "content-type") or "",
                    "url": current,
                    "redirects": redirects,
                    "status": status,
                }

            retry_after = parse_retry_after(response.headers)
            if (status == 429 or 500 <= status < 600) and transient_attempt < self.max_retries:
                self._sleep(_backoff(transient_attempt, retry_after))
                transient_attempt += 1
                continue

            detail, _ = zoom_error_detail(response)
            if status == 429:
                reason = "rate_limited"
            elif status == 404:
                reason = "not_found"
            elif status == 403:
                reason = "forbidden"
            else:
                reason = "download_failed"
            raise ZoomError(
                f"Zoom download failed (HTTP {status}): {detail}",
                reason=reason,
                status=status,
                retry_after_seconds=retry_after,
            )
