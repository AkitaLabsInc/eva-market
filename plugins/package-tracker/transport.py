"""HTTP transport, OAuth token caching and response/error helpers.

All upstream calls go through Eva's ``services.http`` (which applies the profile's network
policy). No direct network fallback exists here, no credentials or raw request URLs are
included in error messages, and response bodies are only parsed as small JSON values.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import urllib.parse
from typing import Any, Callable, Mapping

from hermes_sdk import HttpError

from .errors import ParcelError

USER_AGENT = "EvaPackageTracker/0.1 (+https://github.com/AkitaLabsInc/eva-market)"
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json",
}
DEFAULT_TIMEOUT = 20.0
MAX_ERROR_DETAIL = 180

# In-memory OAuth token cache: (provider, token_url, client+secret fingerprint) -> (token, expiry).
_TOKEN_CACHE: dict[tuple[str, str, str], tuple[str, float]] = {}
_TOKEN_LOCK = threading.Lock()
MAX_TOKEN_CACHE = 64


def clear_token_cache() -> None:
    """Forget every cached OAuth token (used between tests / on credential changes)."""
    with _TOKEN_LOCK:
        _TOKEN_CACHE.clear()


def _fingerprint(client_id: str, client_secret: str) -> str:
    digest = hashlib.sha256(f"{client_id}\0{client_secret}".encode("utf-8")).hexdigest()
    return digest[:24]


def as_form(data: Mapping[str, object]) -> bytes:
    return urllib.parse.urlencode({str(k): str(v) for k, v in data.items()}).encode("ascii")


def basic_auth(client_id: str, client_secret: str) -> str:
    raw = f"{client_id}:{client_secret}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def header_value(headers: Mapping[str, Any] | None, name: str) -> str:
    if not headers:
        return ""
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return str(value)
    return ""


def _response_json(response: Any) -> Any | None:
    body = bytes(getattr(response, "body", b"") or b"")
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _clip(text: object) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) > MAX_ERROR_DETAIL:
        return clean[: MAX_ERROR_DETAIL - 1] + "…"
    return clean


def error_detail(response: Any) -> str:
    """Extract a short, human-readable upstream message without dumping raw bodies."""
    payload = _response_json(response)
    if isinstance(payload, dict):
        candidates: list[object] = [
            payload.get("message"),
            payload.get("error_description"),
            payload.get("detail"),
            payload.get("title"),
        ]
        error = payload.get("error")
        if isinstance(error, dict):
            candidates.extend([error.get("message"), error.get("code")])
        elif isinstance(error, str):
            candidates.append(error)
        for key in ("errors", "messages"):
            entries = payload.get(key)
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict):
                        candidates.extend([entry.get("message"), entry.get("detail")])
                    else:
                        candidates.append(entry)
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                return _clip(candidate)
    body = bytes(getattr(response, "body", b"") or b"")
    text = body.decode("utf-8", "replace").strip()
    if text and text.startswith("<"):
        return ""
    return _clip(text)


def parse_json(response: Any, *, provider: str, carrier: str | None = None) -> Any:
    """Decode a JSON response body or raise a clean invalid_response error."""
    payload = _response_json(response)
    if payload is None:
        status = int(getattr(response, "status", 0) or 0)
        raise ParcelError(
            f"{provider}: upstream returned an unreadable or non-JSON response "
            f"(HTTP {status}).",
            reason="invalid_response",
            carrier=carrier,
            provider=provider,
        )
    return payload


def _error_for_status(
    status: int,
    *,
    provider: str,
    carrier: str | None,
    label: str,
    action: str,
    detail: str,
    auth_hint: str,
) -> ParcelError:
    suffix = f" — {detail}" if detail else ""
    if status in (401, 403):
        message = f"{label} {action} was rejected (HTTP {status}){suffix}."
        if auth_hint:
            message += f" {auth_hint}"
        return ParcelError(
            message, reason="auth_failed", carrier=carrier, provider=provider
        )
    if status == 429:
        return ParcelError(
            f"{label} {action} was rate-limited (HTTP 429){suffix}.",
            reason="rate_limited",
            carrier=carrier,
            provider=provider,
        )
    if 500 <= status <= 599:
        return ParcelError(
            f"{label} {action} is temporarily unavailable (HTTP {status}){suffix}.",
            reason="upstream_unavailable",
            carrier=carrier,
            provider=provider,
        )
    if 300 <= status < 400:
        return ParcelError(
            f"{label} {action} returned a redirect (HTTP {status}) that was not followed; "
            f"check the API endpoint configuration.",
            reason="http_error",
            carrier=carrier,
            provider=provider,
        )
    return ParcelError(
        f"{label} {action} failed (HTTP {status}){suffix}.",
        reason="http_error",
        carrier=carrier,
        provider=provider,
    )


def check_response(
    response: Any,
    *,
    provider: str,
    carrier: str | None = None,
    label: str,
    action: str,
    auth_hint: str = "",
    not_found_ok: bool = False,
    invalid_on_400: bool = False,
) -> bool:
    """Validate an HTTP status.

    Returns True for 2xx, False for a 404 when ``not_found_ok``, and raises ParcelError
    otherwise. Error messages never contain the request URL or credentials.
    """
    try:
        status = int(getattr(response, "status", 0) or 0)
    except (TypeError, ValueError):
        status = 0
    if 200 <= status < 300:
        return True
    if status == 404 and not_found_ok:
        return False
    detail = error_detail(response)
    if status == 400 and invalid_on_400:
        suffix = f" — {detail}" if detail else ""
        raise ParcelError(
            f"{label} {action} rejected the tracking number (HTTP 400){suffix}.",
            reason="invalid_number",
            carrier=carrier,
            provider=provider,
        )
    raise _error_for_status(
        status,
        provider=provider,
        carrier=carrier,
        label=label,
        action=action,
        detail=detail,
        auth_hint=auth_hint,
    )


class HttpClient:
    """Thin wrapper over ``services.http`` with consistent headers and error mapping."""

    def __init__(
        self,
        services: Any,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.services = services
        self.http = getattr(services, "http", None)
        self.timeout = float(timeout)
        self.clock = clock

    def request(
        self,
        method: str,
        url: str,
        *,
        provider: str,
        carrier: str | None = None,
        label: str | None = None,
        action: str = "request",
        headers: Mapping[str, str] | None = None,
        json_body: object = None,
        content: bytes | None = None,
        timeout: float | None = None,
    ) -> Any:
        if self.http is None:
            raise ParcelError(
                f"{label or provider}: Eva's HTTP service is unavailable, so no request "
                f"could be sent.",
                reason="network_error",
                carrier=carrier,
                provider=provider,
            )
        merged = dict(DEFAULT_HEADERS)
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items()})
        kwargs: dict[str, Any] = {
            "headers": merged,
            "timeout": float(self.timeout if timeout is None else timeout),
        }
        if json_body is not None:
            kwargs["json"] = json_body
        if content is not None:
            kwargs["content"] = content
        try:
            return self.http.request(method, url, **kwargs)
        except HttpError as exc:
            reason = getattr(exc, "reason", "failed") or "failed"
            mapped = "refused" if reason == "refused" else "network_error"
            message = str(exc) or "request failed"
            if mapped == "refused":
                text = f"{label or provider}: the request was refused by Eva's network policy ({_clip(message)})."
            else:
                text = f"{label or provider}: the request could not be completed ({_clip(message)})."
            raise ParcelError(
                text, reason=mapped, carrier=carrier, provider=provider
            ) from exc
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - transport boundary
            raise ParcelError(
                f"{label or provider}: the request failed ({type(exc).__name__}).",
                reason="network_error",
                carrier=carrier,
                provider=provider,
            ) from exc


def fetch_token(
    client: HttpClient,
    *,
    provider: str,
    label: str,
    token_url: str,
    client_id: str,
    client_secret: str,
    headers: Mapping[str, str],
    json_body: object = None,
    content: bytes | None = None,
    timeout: float | None = None,
    auth_hint: str = "",
) -> str:
    """Fetch and cache an OAuth 2.0 Bearer access token.

    Tokens live only in this process's memory, keyed by a one-way fingerprint of the
    credentials, and are refreshed shortly before ``expires_in`` elapses.
    """
    key = (provider, token_url, _fingerprint(client_id, client_secret))
    now = float(client.clock())
    with _TOKEN_LOCK:
        hit = _TOKEN_CACHE.get(key)
        if hit is not None and hit[1] > now + 5.0:
            return hit[0]
        if hit is not None:
            _TOKEN_CACHE.pop(key, None)

    response = client.request(
        "POST",
        token_url,
        provider=provider,
        label=label,
        action="OAuth token request",
        headers=headers,
        json_body=json_body,
        content=content,
        timeout=timeout,
    )
    # Token failures are handled explicitly rather than with check_response because they
    # deserve an auth-specific reason and never contain the response body.
    try:
        status = int(getattr(response, "status", 0) or 0)
    except (TypeError, ValueError):
        status = 0
    if not 200 <= status < 300:
        detail = error_detail(response)
        suffix = f" — {detail}" if detail else ""
        if status in (400, 401, 403):
            message = (
                f"{label} OAuth token request was rejected (HTTP {status}){suffix}."
            )
            if auth_hint:
                message += f" {auth_hint}"
            raise ParcelError(
                message, reason="auth_failed", provider=provider
            )
        if status == 429:
            raise ParcelError(
                f"{label} OAuth token request was rate-limited (HTTP 429){suffix}.",
                reason="rate_limited",
                provider=provider,
            )
        if 500 <= status <= 599:
            raise ParcelError(
                f"{label} OAuth token service is unavailable (HTTP {status}){suffix}.",
                reason="upstream_unavailable",
                provider=provider,
            )
        raise ParcelError(
            f"{label} OAuth token request failed (HTTP {status}){suffix}.",
            reason="http_error",
            provider=provider,
        )

    payload = parse_json(response, provider=provider)
    if not isinstance(payload, dict):
        raise ParcelError(
            f"{label} OAuth token response had an unexpected shape.",
            reason="invalid_response",
            provider=provider,
        )
    token = payload.get("access_token")
    if not isinstance(token, str) or not token.strip():
        raise ParcelError(
            f"{label} OAuth token response contained no access_token.",
            reason="invalid_response",
            provider=provider,
        )
    token = token.strip()
    try:
        expires_in = float(payload.get("expires_in") or 0)
    except (TypeError, ValueError):
        expires_in = 0.0
    # Default to a short 5-minute cache when the provider omits a lifetime.
    lifetime = expires_in if expires_in > 0 else 300.0
    expires_at = now + max(0.0, lifetime - 60.0)
    if expires_at > now + 5.0:
        with _TOKEN_LOCK:
            if len(_TOKEN_CACHE) >= MAX_TOKEN_CACHE:
                _TOKEN_CACHE.clear()
            _TOKEN_CACHE[key] = (token, expires_at)
    return token
