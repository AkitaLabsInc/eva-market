"""Zoom Server-to-Server OAuth (account_credentials grant) helpers.

Credentials are the three declared secrets ``EVA_ZOOM_ACCOUNT_ID``,
``EVA_ZOOM_CLIENT_ID`` and ``EVA_ZOOM_CLIENT_SECRET`` read through
``services.secrets``. The plugin exchanges them at ``https://zoom.us/oauth/token``
through ``services.http.request`` (Basic auth header built here; the token
endpoint takes ``grant_type=account_credentials`` and ``account_id`` in the query
string). Tokens are kept in memory only, refreshed shortly before ``expires_in``
and on demand after a 401, and are never logged, returned or written to disk.
"""

from __future__ import annotations

import base64
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.parse import urlencode

from hermes_sdk import HttpError

from .errors import ZoomError

ACCOUNT_ID_ENV = "EVA_ZOOM_ACCOUNT_ID"
CLIENT_ID_ENV = "EVA_ZOOM_CLIENT_ID"
CLIENT_SECRET_ENV = "EVA_ZOOM_CLIENT_SECRET"
REQUIRED_ENV = (ACCOUNT_ID_ENV, CLIENT_ID_ENV, CLIENT_SECRET_ENV)

TOKEN_URL = "https://zoom.us/oauth/token"
DEFAULT_TOKEN_SKEW_SECONDS = 120

CONFIG_HINT = (
    "Create a Server-to-Server OAuth app in the Zoom App Marketplace "
    "(https://marketplace.zoom.us/), copy its Account ID, Client ID and Client Secret "
    "from the app build page, enable the meeting, recording and report scopes the app "
    "will use (for example meeting:read, meeting:write, recording:read, report:read, or "
    "their :admin variants), activate the app, then save the three values in the "
    "profile's .env (or the plugin's secret prompt)."
)


def missing_env(services: Any) -> list[str]:
    """Names among the three Zoom secrets that are currently empty (never returns values)."""
    secrets = getattr(services, "secrets", None)
    missing: list[str] = []
    for name in REQUIRED_ENV:
        value: Any = None
        if secrets is not None:
            try:
                value = secrets.get(name)
            except Exception:  # noqa: BLE001 - an unreadable secret counts as missing
                value = None
        text = value.strip() if isinstance(value, str) else ("" if value is None else str(value).strip())
        if not text:
            missing.append(name)
    return missing


def not_configured_message(missing: list[str]) -> str:
    names = ", ".join(missing) if missing else ", ".join(REQUIRED_ENV)
    return (
        f"Zoom is not configured: missing {names}. "
        f"All three credentials are required: {', '.join(REQUIRED_ENV)}. {CONFIG_HINT}"
    )


@dataclass(frozen=True)
class ZoomCredentials:
    """Normalized Zoom Server-to-Server OAuth app credentials."""

    account_id: str
    client_id: str
    client_secret: str

    @classmethod
    def from_services(cls, services: Any) -> "ZoomCredentials":
        """Read the declared ``EVA_ZOOM_*`` secrets of the serving profile."""
        secrets = getattr(services, "secrets", None)
        values: dict[str, str] = {}
        for name in REQUIRED_ENV:
            raw: Any = None
            if secrets is not None:
                try:
                    raw = secrets.get(name)
                except Exception as exc:  # noqa: BLE001 - map to a clear config error
                    raise ZoomError(
                        f"Zoom secrets could not be read ({type(exc).__name__}). "
                        f"{not_configured_message(list(REQUIRED_ENV))}",
                        reason="not_configured",
                    ) from exc
            values[name] = str(raw).strip() if raw is not None else ""
        missing = [name for name in REQUIRED_ENV if not values[name]]
        if missing:
            raise ZoomError(not_configured_message(missing), reason="not_configured")
        return cls(
            account_id=values[ACCOUNT_ID_ENV],
            client_id=values[CLIENT_ID_ENV],
            client_secret=values[CLIENT_SECRET_ENV],
        )


def _scrub_detail(text: str, limit: int = 300) -> str:
    """Trim an error detail to one safe line; never echoes credentials."""
    cleaned = " ".join(str(text or "").split())
    return cleaned[:limit] or "unknown error"


def oauth_error_detail(response: Any) -> str:
    """Best human-readable detail from a Zoom OAuth error response."""
    try:
        payload = response.json()
    except ValueError:
        return _scrub_detail(getattr(response, "text", "") or "")
    if isinstance(payload, dict):
        for key in ("reason", "error_description", "message", "error"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return _scrub_detail(value)
    if isinstance(payload, str):
        return _scrub_detail(payload)
    return _scrub_detail(getattr(response, "text", "") or "")


class ZoomTokenProvider:
    """Acquire and cache a Zoom Server-to-Server access token in memory.

    The token is reused until shortly before ``expires_in``; a 401 from an API
    call invalidates it (``invalidate``) so the next call fetches a new one with
    the same ``account_credentials`` grant. No refresh token exists for this grant.
    """

    def __init__(
        self,
        credentials: ZoomCredentials,
        *,
        http: Any,
        clock: Callable[[], float] | None = None,
        skew_seconds: int = DEFAULT_TOKEN_SKEW_SECONDS,
        timeout: float = 30.0,
    ) -> None:
        self.credentials = credentials
        self._http = http
        self._clock = clock or time.time
        self.skew_seconds = max(0, int(skew_seconds))
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._access_token: str | None = None
        self._refresh_at: float = 0.0
        self._expires_at: float = 0.0
        self._scope: str = ""

    # -- inspection (never exposes the token) ------------------------------------

    def cached_status(self) -> dict[str, Any]:
        """Non-secret view of the in-memory token cache."""
        with self._lock:
            has_token = self._access_token is not None
            remaining = max(0, int(self._expires_at - self._clock())) if has_token else None
            return {
                "configured": True,
                "token_cached": has_token,
                "expires_in_seconds": remaining,
                "scope": self._scope or None,
            }

    def invalidate(self) -> None:
        """Drop the cached token so the next call fetches a fresh one."""
        with self._lock:
            self._access_token = None
            self._refresh_at = 0.0
            self._expires_at = 0.0

    # -- token acquisition -------------------------------------------------------

    def _fresh_locked(self) -> bool:
        return self._access_token is not None and self._clock() < self._refresh_at

    def get_access_token(self, *, force_refresh: bool = False) -> str:
        """Return a usable access token, fetching one when needed."""
        with self._lock:
            if not force_refresh and self._fresh_locked():
                assert self._access_token is not None
                return self._access_token
            self._access_token = None
            token, expires_in, scope = self._fetch()
            now = self._clock()
            # Refresh shortly before expiry; short-lived tokens keep a small fraction.
            effective_skew = min(self.skew_seconds, max(0, int(expires_in * 0.1)))
            self._access_token = token
            self._refresh_at = now + max(1, expires_in - effective_skew)
            self._expires_at = now + expires_in
            self._scope = scope
            return token

    def _fetch(self) -> tuple[str, int, str]:
        creds = self.credentials
        query = urlencode(
            {"grant_type": "account_credentials", "account_id": creds.account_id}
        )
        url = f"{TOKEN_URL}?{query}"
        basic = base64.b64encode(
            f"{creds.client_id}:{creds.client_secret}".encode("utf-8")
        ).decode("ascii")
        headers = {
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "Eva-Zoom-Plugin/0.1.0",
        }
        try:
            response = self._http.request("POST", url, headers=headers, timeout=self.timeout)
        except HttpError as exc:
            reason = "policy_refused" if getattr(exc, "reason", None) == "refused" else "network_error"
            raise ZoomError(
                f"Zoom OAuth token request failed: {_scrub_detail(str(exc))}",
                reason=reason,
            ) from exc
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise ZoomError(
                f"Zoom OAuth token request failed ({type(exc).__name__}).",
                reason="network_error",
            ) from exc

        if not 200 <= response.status < 300:
            detail = oauth_error_detail(response)
            reason = "auth_failed" if response.status in (400, 401, 403) else "api_error"
            raise ZoomError(
                f"Zoom OAuth token request failed with HTTP {response.status}: {detail}. "
                "Check EVA_ZOOM_ACCOUNT_ID, EVA_ZOOM_CLIENT_ID, EVA_ZOOM_CLIENT_SECRET and "
                "that the Server-to-Server OAuth app is activated.",
                reason=reason,
                status=response.status,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ZoomError(
                "Zoom OAuth token response was not valid JSON.", reason="invalid_response"
            ) from exc
        if not isinstance(payload, dict):
            raise ZoomError(
                "Zoom OAuth token response was not a JSON object.", reason="invalid_response"
            )
        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise ZoomError(
                "Zoom OAuth token response did not include access_token.",
                reason="invalid_response",
            )
        try:
            expires_in = int(payload.get("expires_in"))
        except (TypeError, ValueError) as exc:
            raise ZoomError(
                "Zoom OAuth token response did not include a valid expires_in.",
                reason="invalid_response",
            ) from exc
        if expires_in <= 0:
            raise ZoomError(
                "Zoom OAuth token response had a non-positive expires_in.",
                reason="invalid_response",
            )
        scope = payload.get("scope")
        return access_token, expires_in, str(scope).strip() if isinstance(scope, str) else ""


def credentials_digest(credentials: ZoomCredentials) -> str:
    """Stable fingerprint of credentials for provider caching (does not expose them)."""
    import hashlib

    material = "\x00".join(
        (credentials.account_id, credentials.client_id, credentials.client_secret)
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:24]
