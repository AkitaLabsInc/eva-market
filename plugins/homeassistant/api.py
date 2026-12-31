"""Home Assistant REST plumbing shared by the smart-home tools and the platform adapter.

Every request goes through ``services.http.request`` so the profile's network policy, redirect
refusal and size limits apply. ``HASS_URL`` defaults to ``http://homeassistant.local:8123`` and
``HASS_TOKEN`` is a Long-Lived Access Token; ``platforms.homeassistant.*`` values win when set.
"""

from __future__ import annotations

from typing import Any

from hermes_sdk import Services

DEFAULT_HA_URL = "http://homeassistant.local:8123"

# A LAN Home Assistant is refused by Eva's SSRF guard until the user opts in; the guard's own
# message says "private or internal address", which does not tell the user what to change.
PRIVATE_URL_HINT = (
    "A Home Assistant on your local network needs private addresses enabled in Eva "
    "(`eva config set security.allow_private_urls true`) and a HASS_URL this machine can "
    "resolve, such as http://192.168.1.10:8123 or a DNS name"
)


class HaApiError(Exception):
    """An error answer from the Home Assistant REST API, with the text of its body."""

    def __init__(self, status: int, message: str = "") -> None:
        self.status = status
        self.message = message
        super().__init__(f"HTTP {status}: {message}" if message else f"HTTP {status}")


def url_scheme_problem(url: str) -> str | None:
    """Why ``url`` cannot be the Home Assistant base URL, or None when it can.

    Without a scheme every request URL becomes ``host/api/...``, which HTTP clients reject with
    only that string as the reason, so the misconfiguration would surface as an endless series of
    opaque errors.
    """
    if url.startswith(("http://", "https://")):
        return None
    return (
        f"Home Assistant URL {url!r} has no http:// or https:// scheme. Set HASS_URL (or "
        "platforms.homeassistant.extra.url) to the full URL, e.g. https://ha.example.com or "
        "http://homeassistant.local:8123"
    )


def refusal_message(refusal: str) -> str:
    """A policy refusal with the local-network hint when private addresses are what blocked it."""
    lowered = refusal.lower()
    if "private" in lowered or "dns" in lowered or "internal" in lowered:
        return f"{refusal}. {PRIVATE_URL_HINT}"
    return refusal


def auth_headers(token: str) -> dict[str, str]:
    """Authorization headers for the Home Assistant REST API."""
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def trust_env(services: Services) -> bool:
    """Whether Eva honours proxy / SSL_CERT_FILE variables for this profile (``gateway.trust_env``).

    The WebSocket clients (the event listener and the area registry) honour the same setting the
    REST service applies, so a proxied profile connects the same way for both.
    """
    try:
        return bool(services.host_settings.get("gateway.trust_env"))
    except Exception:  # health: allow BLE001 -- an unavailable host setting means "off"
        return False


def connection(services: Services, *, url: str | None = None, token: str | None = None) -> tuple[str, str]:
    """``(base URL, token)`` for the profile: explicit platform values win over the environment.

    Raises ``ValueError`` for a URL without an http(s) scheme.
    """
    base = (url or services.secrets.get("HASS_URL") or DEFAULT_HA_URL).strip().rstrip("/")
    if problem := url_scheme_problem(base):
        raise ValueError(problem)
    secret = (token or services.secrets.get("HASS_TOKEN") or "").strip()
    return base, secret


def api_request(
    services: Services,
    method: str,
    path: str,
    *,
    url: str,
    token: str,
    timeout: float,
    payload: Any = None,
) -> Any:
    """One Home Assistant REST call; raise ``HaApiError`` on an HTTP error, else return the JSON body.

    A body that is not JSON (an empty 200, say) comes back as ``None``.
    """
    response = services.http.request(
        method,
        f"{url}{path}",
        headers=auth_headers(token),
        json=payload,
        timeout=timeout,
    )
    if response.status >= 400:
        try:
            text = response.text[:500]
        except Exception:  # health: allow BLE001 -- an undecodable error body must not hide the status
            text = ""
        raise HaApiError(response.status, text.strip())
    try:
        return response.json()
    except Exception:  # health: allow BLE001 -- HA answers some accepted calls with an empty body
        return None
