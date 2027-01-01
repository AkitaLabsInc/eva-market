"""Door-controller and voice-gateway drivers.

``simulated`` is the default: commands are recorded and always succeed. ``webhook`` POSTs a
small JSON command to the configured controller webhook through ``services.http.request``,
optionally with a bearer token from the profile secrets. The same transport carries the
voice-gateway call *request* — a human places the actual call; this plugin never dials.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from hermes_sdk import HttpError

from .util import OfficeError, iso

SIMULATED = "simulated"
WEBHOOK = "webhook"
VALID_DRIVERS = (SIMULATED, WEBHOOK)

DEVICE_TOKEN_SECRET = "EVA_OFFICE_DEVICE_TOKEN"
VOICE_TOKEN_SECRET = "EVA_OFFICE_VOICE_TOKEN"


@dataclass
class DriverResult:
    ok: bool
    driver: str
    status: int | None = None
    detail: str = ""
    sensor_online: bool | None = None
    response: dict[str, Any] | None = None


def setting(services: Any, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def secret(services: Any, name: str) -> str | None:
    try:
        value = services.secrets.get(name)
    except Exception:
        return None
    return str(value) if value else None


def driver_name(services: Any) -> str:
    return str(setting(services, "device_driver", SIMULATED) or SIMULATED).strip().lower()


def device_webhook_url(services: Any) -> str:
    return str(setting(services, "device_webhook_url", "") or "").strip()


def voice_gateway_url(services: Any) -> str:
    return str(setting(services, "voice_gateway_webhook_url", "") or "").strip()


def int_setting(services: Any, key: str, default: int, *, minimum: int = 1, maximum: int = 86400) -> int:
    try:
        value = int(setting(services, key, default))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(value, maximum))


def resolve(services: Any) -> tuple[str, str | None]:
    """Return (driver name, webhook URL for webhook mode) or raise a user-facing error."""
    name = driver_name(services)
    if name not in VALID_DRIVERS:
        raise OfficeError(
            f"Unknown device_driver '{name}'. Use 'simulated' or 'webhook'.", "invalid_driver"
        )
    if name == WEBHOOK:
        url = device_webhook_url(services)
        if not url:
            raise OfficeError(
                "device_driver is 'webhook' but no device_webhook_url is configured "
                "(eva config set --force plugins.entries.office-security.settings.device_webhook_url URL).",
                "device_not_configured",
            )
        return name, url
    return SIMULATED, None


def _headers(services: Any, secret_name: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = secret(services, secret_name)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def command(
    services: Any,
    door: dict,
    action: str,
    *,
    now: Any,
    config: dict | None = None,
    hold_seconds: int | None = None,
    note: str | None = None,
) -> DriverResult:
    """Send one lock/unlock/ping command through the configured driver."""
    name, url = resolve(services)
    if name == SIMULATED:
        sensor = True if action == "ping" else None
        return DriverResult(True, SIMULATED, None, "simulated", sensor_online=sensor)

    payload: dict[str, Any] = {
        "door": door["id"],
        "controller": door.get("controller"),
        "reader": door.get("reader"),
        "command": action,
        "at": iso(now),
        "site": (config or {}).get("site", {}).get("name"),
        "hold_seconds": hold_seconds,
        "note": note,
    }
    try:
        response = services.http.request(
            "POST", url, json=payload, headers=_headers(services, DEVICE_TOKEN_SECRET), timeout=15.0
        )
    except HttpError as exc:
        return DriverResult(False, WEBHOOK, None, str(exc))
    except Exception as exc:  # network-layer failure must not crash the decision path
        return DriverResult(False, WEBHOOK, None, f"{type(exc).__name__}: {exc}")

    body_text = getattr(response, "text", "") or ""
    parsed: dict[str, Any] | None = None
    try:
        decoded = response.json()
        if isinstance(decoded, dict):
            parsed = decoded
    except Exception:
        parsed = None
    ok = 200 <= int(response.status) < 300
    if parsed is not None and parsed.get("ok") is False:
        ok = False
    sensor = None
    if parsed is not None and "sensor_online" in parsed:
        sensor = bool(parsed.get("sensor_online"))
    detail = ""
    if parsed is not None:
        detail = str(parsed.get("message") or parsed.get("detail") or "ok" if ok else parsed.get("message") or parsed.get("detail") or body_text)
    else:
        detail = body_text[:200].strip()
    return DriverResult(ok, WEBHOOK, int(response.status), detail or ("ok" if ok else f"HTTP {response.status}"),
                        sensor_online=sensor, response=parsed)


def request_voice_call(services: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Ask a configured voice gateway to place a human-confirmed call.

    Returns a plain dict; a missing gateway is reported as ``configured: false`` and a
    transport failure as ``ok: false`` — this function never raises for network errors and
    never dials anything itself.
    """
    url = voice_gateway_url(services)
    if not url:
        return {"configured": False, "requested": False, "ok": None, "status": None,
                "detail": "No voice_gateway_webhook_url configured; a human must place the call."}
    try:
        response = services.http.request(
            "POST", url, json=payload, headers=_headers(services, VOICE_TOKEN_SECRET), timeout=20.0
        )
    except HttpError as exc:
        return {"configured": True, "requested": True, "ok": False, "status": None, "detail": str(exc)}
    except Exception as exc:
        return {"configured": True, "requested": True, "ok": False, "status": None,
                "detail": f"{type(exc).__name__}: {exc}"}
    ok = 200 <= int(response.status) < 300
    detail = ""
    try:
        decoded = response.json()
        if isinstance(decoded, dict):
            if decoded.get("ok") is False:
                ok = False
            detail = str(decoded.get("message") or decoded.get("detail") or "")
    except Exception:
        detail = (getattr(response, "text", "") or "")[:200]
    return {"configured": True, "requested": True, "ok": ok, "status": int(response.status),
            "detail": detail or ("ok" if ok else f"HTTP {response.status}")}