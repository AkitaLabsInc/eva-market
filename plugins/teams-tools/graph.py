"""Microsoft Graph client for teams-tools — app-only client-credentials auth over services.http.

Uses the same app registration env names as the teams-pipeline plugin:
MSGRAPH_TENANT_ID, MSGRAPH_CLIENT_ID, MSGRAPH_CLIENT_SECRET (Entra application permissions
with admin consent). The access token lives only in this process and is never logged.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any
from urllib.parse import urlencode

ENV_NAMES = ("MSGRAPH_TENANT_ID", "MSGRAPH_CLIENT_ID", "MSGRAPH_CLIENT_SECRET")
GRAPH = "https://graph.microsoft.com/v1.0"
AUTHORITY = "https://login.microsoftonline.com"
SCOPE = "https://graph.microsoft.com/.default"


class GraphError(Exception):
    """A Microsoft Graph failure with a stable reason."""

    def __init__(self, message: str, *, reason: str = "failed", status: int | None = None,
                 retry_after: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.retry_after = retry_after


def _secret(services: Any, name: str) -> str:
    value = ""
    try:
        value = str(services.secrets.get(name) or "").strip()
    except Exception:
        value = ""
    return value or os.environ.get(name, "").strip()


def credentials(services: Any) -> dict[str, str]:
    values = {name: _secret(services, name) for name in ENV_NAMES}
    missing = [name for name in ENV_NAMES if not values[name]]
    if missing:
        raise GraphError(
            "Microsoft Graph credentials missing: set MSGRAPH_TENANT_ID, MSGRAPH_CLIENT_ID and "
            "MSGRAPH_CLIENT_SECRET (Entra app with application permissions and admin consent).",
            reason="not_configured",
        )
    return values


class GraphClient:
    def __init__(self, services: Any) -> None:
        self.services = services
        self.creds = credentials(services)
        self._token: str | None = None
        self._expires = 0.0

    def _access_token(self) -> str:
        if self._token and time.time() < self._expires - 60:
            return self._token
        url = f"{AUTHORITY}/{self.creds['MSGRAPH_TENANT_ID']}/oauth2/v2.0/token"
        body = urlencode({
            "grant_type": "client_credentials",
            "client_id": self.creds["MSGRAPH_CLIENT_ID"],
            "client_secret": self.creds["MSGRAPH_CLIENT_SECRET"],
            "scope": SCOPE,
        }).encode()
        try:
            response = self.services.http.request(
                "POST", url, content=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30.0,
            )
        except Exception as exc:  # noqa: BLE001
            raise GraphError(f"Microsoft token request failed: {type(exc).__name__}", reason="network") from exc
        try:
            payload = json.loads(response.text)
        except ValueError:
            payload = None
        if response.status != 200 or not isinstance(payload, dict) or not payload.get("access_token"):
            detail = ""
            if isinstance(payload, dict):
                detail = str(payload.get("error_description") or payload.get("error") or "")
            raise GraphError(f"Microsoft token request failed ({response.status}): {detail or 'no access_token'}",
                             reason="auth_failed", status=response.status)
        self._token = str(payload["access_token"])
        self._expires = time.time() + float(payload.get("expires_in", 3600))
        return self._token

    def _request(self, method: str, url: str, *, body: Any = None) -> Any:
        headers = {"Authorization": f"Bearer {self._access_token()}", "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = self.services.http.request(method, url, headers=headers, json=body, timeout=60.0)
        except Exception as exc:  # noqa: BLE001
            raise GraphError(f"Microsoft Graph request failed: {type(exc).__name__}", reason="network") from exc
        if response.status == 429:
            retry = None
            try:
                retry = int((response.headers or {}).get("Retry-After") or 0) or None
            except Exception:
                retry = None
            raise GraphError("Microsoft Graph throttled the request (HTTP 429); retry shortly.",
                             reason="rate_limited", status=429, retry_after=retry)
        if response.status >= 400:
            detail = ""
            try:
                payload = json.loads(response.text)
                err = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(err, dict):
                    detail = str(err.get("message") or err.get("code") or "")
                elif err:
                    detail = str(err)
            except ValueError:
                detail = response.text[:200]
            reason = {401: "unauthorized", 403: "forbidden", 404: "not_found"}.get(response.status, "api_error")
            raise GraphError(f"Microsoft Graph error {response.status}: {detail or 'request failed'}",
                             reason=reason, status=response.status)
        if response.status == 204 or not response.text.strip():
            return {}
        try:
            return json.loads(response.text)
        except ValueError as exc:
            raise GraphError("Microsoft Graph returned a non-JSON response.", reason="bad_response") from exc

    def get(self, path_or_url: str, params: dict[str, Any] | None = None) -> Any:
        url = path_or_url if path_or_url.startswith("https://") else GRAPH + path_or_url
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        return self._request("GET", url)

    def post(self, path: str, body: Any) -> Any:
        url = path if path.startswith("https://") else GRAPH + path
        return self._request("POST", url, body=body)
