"""Local-network control of Philips Hue lights through the legacy v1 bridge API.

Safety model
------------
* The bridge host comes only from the ``hue_bridge_ip`` setting and must be a
  private/local IPv4 literal (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16,
  127.0.0.0/8, 169.254.0.0/16) or ``localhost`` / ``*.localhost`` / ``*.local``.
  Public IPs, IPv6 literals, URL-shaped strings, ``host:port`` forms and other
  hostnames are rejected. There is no override setting.
* Cloud discovery (https://discovery.meethue.com/) is never called, trusted or
  used; the bridge IP is always configured explicitly.
* HTTP redirects are refused, response bodies are capped at 256 KiB and every
  request uses the configured timeout (1-30 s, default 10).
* The legacy v1 API username is a secret: it is read from the plugin setting or
  the profile ``.env`` (``HUE_LOCAL_HUE_USERNAME``), sent only in the request
  path, and redacted from every result, error message and CLI line.
* Standard library only (urllib + json); no telemetry, no subprocesses, no files.

Hue v1 API (checked against https://developers.meethue.com/ on 2027-01-02)
--------------------------------------------------------------------------
* ``GET  http://<bridge>/api/<username>/lights`` -> ``{id: {name, state: {on,
  bri 0-254, hue 0-65535, sat 0-254, ct, xy, reachable, ...}, type, modelid}}``.
* ``GET  http://<bridge>/api/<username>/groups`` -> ``{id: {name, lights, state:
  {all_on, any_on}, action: {...}}}``.
* ``PUT  http://<bridge>/api/<username>/lights/<id>/state`` with a JSON body
  such as ``{"on": true, "bri": 127, "xy": [0.64, 0.33], "ct": 370}`` ->
  ``[{"success": {...}}]`` or ``[{"error": {type, address, description}}]``.
* ``GET  http://<bridge>/api/<username>/lights/<id>`` returns one light object.

Verified live on 2027-01-02: ``https://discovery.meethue.com/`` answered HTTP
200 with ``[]`` and ``https://developers.meethue.com/`` answered HTTP 200. No
Hue bridge exists on this host, so bridge responses are covered by offline
tests only (no live bridge calls were made).
"""
from __future__ import annotations

import errno
import ipaddress
import json
import math
import os
import re
import socket
import urllib.error
import urllib.request
from typing import Any, Callable

USER_AGENT = "EvaHueLocal/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 256 * 1024
USERNAME_ENV = "HUE_LOCAL_HUE_USERNAME"
DISCOVERY_URL = "https://discovery.meethue.com/"
DISCOVERY_CHECKED_ON = "2027-01-02"
DISCOVERY_NOTE = (
    "Hue cloud discovery (https://discovery.meethue.com/) is never called, trusted or "
    "used by this plugin; hue_bridge_ip must be set explicitly. Checked 2027-01-02: "
    "discovery answered HTTP 200 with [] (no bridges) from this host."
)
DOCS_CHECKED_ON = "2027-01-02"
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 30
MIN_BRI = 0
MAX_BRI = 254
MIN_MIRED = 153
MAX_MIRED = 500
MIN_KELVIN = 2000
MAX_KELVIN = 6535

PRIVATE_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
)
DEFAULTS: dict[str, Any] = {
    "hue_bridge_ip": "",
    "hue_username": "",
    "request_timeout_seconds": 10,
    "dry_run": False,
}
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_LIGHT_ID_RE = re.compile(r"^[0-9]{1,6}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_HOST_RULE = (
    "hue_bridge_ip must be a private/local IPv4 address (10.0.0.0/8, 172.16.0.0/12, "
    "192.168.0.0/16, 127.0.0.0/8, 169.254.0.0/16) or a .local/.localhost hostname."
)

Fetcher = Callable[[urllib.request.Request, float], Any]


class HueError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError or CLI error."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# -- settings helpers ---------------------------------------------------------


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
    return default


# -- host guard ---------------------------------------------------------------


def validate_host(host: Any) -> str:
    """Return the normalized host when it is private/local, else raise HueError.

    Accepted: IPv4 literals in the private/link-local/loopback networks listed in
    ``PRIVATE_NETWORKS``, ``localhost``, ``*.localhost`` and ``*.local`` names with
    plain DNS labels. Everything else (public IPs, IPv6, URL-shaped strings,
    decimal/hex IP encodings, host:port forms, other hostnames) is refused.
    """
    if not isinstance(host, str):
        raise HueError(_HOST_RULE, reason="unsafe_host")
    raw = host.strip()
    if not raw or len(raw) > 253:
        raise HueError(_HOST_RULE, reason="unsafe_host")
    candidate = raw.rstrip(".").lower()
    if not candidate:
        raise HueError(_HOST_RULE, reason="unsafe_host")
    if ":" in candidate:
        raise HueError(
            "IPv6 and host:port forms are not accepted as a bridge host; enter a bare "
            "private IPv4 address or .local/.localhost hostname.",
            reason="unsafe_host",
        )
    if any(ch in candidate for ch in "/\\?#@%[] \t\r\n,"):
        raise HueError(_HOST_RULE, reason="unsafe_host")
    try:
        ip = ipaddress.IPv4Address(candidate)
    except ValueError:
        ip = None
    if ip is not None:
        if any(ip in network for network in PRIVATE_NETWORKS):
            return str(ip)
        raise HueError(
            f"bridge host {ip} is not in a private/local range. {_HOST_RULE}",
            reason="unsafe_host",
        )
    if candidate == "localhost":
        return candidate
    if candidate.endswith(".localhost") or candidate.endswith(".local"):
        labels = candidate.split(".")
        if len(labels) >= 2 and all(_LABEL_RE.fullmatch(label) for label in labels):
            return candidate
    raise HueError(_HOST_RULE, reason="unsafe_host")


# -- value conversions --------------------------------------------------------


def pct_to_bri(pct: Any) -> int:
    """Convert brightness percentage 0-100 to Hue bri 0-254."""
    if isinstance(pct, bool) or not isinstance(pct, (int, float)):
        raise HueError("brightness must be an integer from 0 to 100.", reason="invalid_args")
    number = float(pct)
    if not math.isfinite(number) or not (0 <= number <= 100):
        raise HueError("brightness must be an integer from 0 to 100.", reason="invalid_args")
    return max(MIN_BRI, min(MAX_BRI, int(round(number * MAX_BRI / 100.0))))


def bri_to_pct(bri: Any) -> int | None:
    """Convert Hue bri 0-254 to brightness percentage 0-100, or None when absent."""
    if isinstance(bri, bool) or not isinstance(bri, (int, float)):
        return None
    number = float(bri)
    if not math.isfinite(number):
        return None
    return max(0, min(100, int(round(number * 100.0 / MAX_BRI))))


def _linearize(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def rgb_to_xy(rgb: tuple[int, int, int] | list[int]) -> tuple[float, float]:
    """Convert sRGB [r, g, b] (0-255) to CIE 1931 xy under D65.

    Uses the IEC 61966-2-1 sRGB transfer function, the standard sRGB -> XYZ
    (D65) matrix, and normalizes X+Y+Z. Black falls back to D65 white
    (0.3127, 0.3290) because a zero vector has no chromaticity.
    """
    red, green, blue = (max(0.0, min(255.0, float(c))) / 255.0 for c in rgb)
    r_lin, g_lin, b_lin = _linearize(red), _linearize(green), _linearize(blue)
    x_bar = 0.4124564 * r_lin + 0.3575761 * g_lin + 0.1804375 * b_lin
    y_bar = 0.2126729 * r_lin + 0.7151522 * g_lin + 0.0721750 * b_lin
    z_bar = 0.0193339 * r_lin + 0.1191920 * g_lin + 0.9503041 * b_lin
    total = x_bar + y_bar + z_bar
    if total <= 1e-12:
        return (0.3127, 0.3290)
    x = max(0.0, min(1.0, x_bar / total))
    y = max(0.0, min(1.0, y_bar / total))
    return (round(x, 4), round(y, 4))


def kelvin_to_mired(kelvin: Any) -> int:
    """Convert a colour temperature in Kelvin (2000-6535) to Hue ct mireds (153-500)."""
    if isinstance(kelvin, bool) or not isinstance(kelvin, (int, float)):
        raise HueError(
            "color_temp_kelvin must be an integer between 2000 and 6535 K.", reason="invalid_args"
        )
    number = float(kelvin)
    if not math.isfinite(number) or not (MIN_KELVIN <= number <= MAX_KELVIN):
        raise HueError(
            f"color_temp_kelvin must be between {MIN_KELVIN} and {MAX_KELVIN} K "
            f"(Hue ct mired range {MIN_MIRED}-{MAX_MIRED}).",
            reason="invalid_args",
        )
    mired = int(round(1_000_000.0 / number))
    return max(MIN_MIRED, min(MAX_MIRED, mired))


def _require_brightness(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (0 <= value <= 100):
        raise HueError("brightness must be an integer from 0 to 100.", reason="invalid_args")
    return value


def _require_rgb(rgb: Any) -> tuple[int, int, int]:
    if not isinstance(rgb, (list, tuple)) or len(rgb) != 3:
        raise HueError(
            "rgb must be a list of three integers [r, g, b] from 0 to 255.",
            reason="invalid_args",
        )
    values: list[int] = []
    for item in rgb:
        if isinstance(item, bool) or not isinstance(item, int) or not (0 <= item <= 255):
            raise HueError("rgb values must be integers from 0 to 255.", reason="invalid_args")
        values.append(item)
    return values[0], values[1], values[2]


def _require_light_id(light_id: Any) -> str:
    if isinstance(light_id, bool):
        raise HueError("light_id must be a numeric Hue light id (e.g. '1').", reason="invalid_args")
    text = str(light_id).strip() if isinstance(light_id, (str, int)) else ""
    if not text or not _LIGHT_ID_RE.fullmatch(text):
        raise HueError("light_id must be a numeric Hue light id (e.g. '1').", reason="invalid_args")
    number = int(text)
    if not (1 <= number <= 65535):
        raise HueError("light_id must be between 1 and 65535.", reason="invalid_args")
    return str(number)


def _require_username_token(value: Any) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return ""
    if not _USERNAME_RE.fullmatch(text):
        raise HueError(
            "hue_username is not a valid Hue v1 API username token; re-pair with the "
            "bridge link button to obtain a fresh username.",
            reason="config",
        )
    return text


# -- normalization ------------------------------------------------------------


def normalize_light(light_id: Any, raw: Any) -> dict[str, Any]:
    """Normalize one v1 light object to the plugin's stable shape."""
    if not isinstance(raw, dict):
        raise HueError("bridge returned an unexpected light object.", reason="protocol")
    state = raw.get("state") if isinstance(raw.get("state"), dict) else {}
    row: dict[str, Any] = {
        "id": str(light_id),
        "name": raw.get("name") if isinstance(raw.get("name"), str) else None,
        "on": state.get("on") if isinstance(state.get("on"), bool) else None,
        "reachable": state.get("reachable") if isinstance(state.get("reachable"), bool) else None,
    }
    brightness = bri_to_pct(state.get("bri"))
    if brightness is not None:
        row["brightness_pct"] = brightness
    if isinstance(raw.get("type"), str):
        row["type"] = raw["type"]
    if isinstance(raw.get("modelid"), str):
        row["model"] = raw["modelid"]
    return row


def normalize_group(group_id: Any, raw: Any) -> dict[str, Any]:
    """Normalize one v1 group object to the plugin's stable shape."""
    if not isinstance(raw, dict):
        raise HueError("bridge returned an unexpected group object.", reason="protocol")
    state = raw.get("state") if isinstance(raw.get("state"), dict) else {}
    action = raw.get("action") if isinstance(raw.get("action"), dict) else {}
    row: dict[str, Any] = {
        "id": str(group_id),
        "name": raw.get("name") if isinstance(raw.get("name"), str) else None,
    }
    lights = raw.get("lights")
    if isinstance(lights, list):
        row["lights"] = [str(item) for item in lights]
    on = state.get("any_on") if isinstance(state.get("any_on"), bool) else None
    if on is None and isinstance(action.get("on"), bool):
        on = action["on"]
    if on is not None:
        row["on"] = on
    bri = state.get("bri") if state.get("bri") is not None else action.get("bri")
    brightness = bri_to_pct(bri)
    if brightness is not None:
        row["brightness_pct"] = brightness
    return row


# -- transport ----------------------------------------------------------------


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so a LAN bridge cannot bounce a request elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        url = getattr(req, "full_url", None) or newurl or ""
        raise urllib.error.HTTPError(url, code, "redirects are refused", headers, fp)


def _build_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirectHandler())


def _default_fetch(request: urllib.request.Request, timeout: float) -> Any:
    return _build_opener().open(request, timeout=timeout)


def _net_detail(exc: BaseException) -> str:
    reason: Any = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timed out"
    if isinstance(reason, socket.gaierror):
        return "name could not be resolved"
    if isinstance(reason, ConnectionRefusedError):
        return "connection refused"
    if isinstance(reason, ConnectionResetError):
        return "connection reset"
    if isinstance(reason, OSError):
        code = getattr(reason, "errno", None)
        if code == errno.ECONNREFUSED:
            return "connection refused"
        if code in (errno.EHOSTUNREACH, errno.ENETUNREACH):
            return "host unreachable"
        if code == errno.ETIMEDOUT:
            return "timed out"
        return "network error"
    return "network error"


class HueStore:
    """Settings, private-network guard and v1 API client for hue-local."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()
        self._timeout = float(self._settings["request_timeout_seconds"])
        self._dry_run = bool(self._settings["dry_run"])

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is not None:
            for key, default in DEFAULTS.items():
                try:
                    value = settings.get(key, default)
                except Exception:
                    continue
                if value is not None:
                    out[key] = value
        try:
            timeout = int(out.get("request_timeout_seconds", 10))
        except (TypeError, ValueError):
            timeout = 10
        out["request_timeout_seconds"] = max(
            MIN_TIMEOUT_SECONDS, min(timeout, MAX_TIMEOUT_SECONDS)
        )
        out["dry_run"] = _as_bool(out.get("dry_run"), False)
        return out

    def _username_info(self) -> tuple[str, str]:
        """Return ``(username, source)`` without ever echoing the username."""
        setting = str(self._settings.get("hue_username") or "").strip()
        if setting:
            return _require_username_token(setting), "settings"
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            try:
                secret = str(secrets.get(USERNAME_ENV) or "").strip()
            except Exception:
                secret = ""
            if secret:
                return _require_username_token(secret), "env"
        try:
            env = str(os.environ.get(USERNAME_ENV) or "").strip()
        except Exception:
            env = ""
        if env:
            return _require_username_token(env), "env"
        return "", "none"

    def _redact(self, text: Any) -> str:
        """Remove any occurrence of the API username from text."""
        out = str(text)
        username, _source = self._username_info_safe()
        if username:
            out = out.replace(username, "[redacted]")
        return out

    def _username_info_safe(self) -> tuple[str, str]:
        try:
            return self._username_info()
        except HueError:
            return "", "none"

    def _config(self) -> tuple[str, str]:
        """Return ``(host, username)`` or raise a configured-state HueError."""
        host_raw = self._settings.get("hue_bridge_ip")
        if not isinstance(host_raw, str) or not host_raw.strip():
            raise HueError(
                "hue_bridge_ip is not configured. Set a private/local IPv4 address or a "
                ".local/.localhost hostname in plugins.entries.hue-local.settings.",
                reason="not_configured",
            )
        host = validate_host(host_raw)
        username, _source = self._username_info()
        if not username:
            raise HueError(
                "hue_username is not configured. Press the bridge link button, then POST "
                "{\"devicetype\":\"eva#<host>\"} to http://<bridge>/api to pair and save "
                "the returned username as hue_username (or HUE_LOCAL_HUE_USERNAME).",
                reason="not_configured",
            )
        return host, username

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        host_raw = self._settings.get("hue_bridge_ip")
        errors: list[str] = []
        bridge_ip: str | None = None
        if isinstance(host_raw, str) and host_raw.strip():
            try:
                bridge_ip = validate_host(host_raw)
            except HueError as exc:
                errors.append(str(exc))
        username = ""
        username_source = "none"
        try:
            username, username_source = self._username_info()
        except HueError as exc:
            errors.append(str(exc))
        configured = bool(bridge_ip and username)
        note: str | None = None
        if not configured and not errors:
            if not bridge_ip:
                note = (
                    "Set hue_bridge_ip to the bridge's private/local IPv4 address or "
                    ".local hostname, then pair with the link button to obtain hue_username."
                )
            elif not username:
                note = (
                    "The bridge host is set but hue_username is missing; pair with the "
                    "link button and save the returned username."
                )
        return {
            "bridge_configured": configured,
            "host_configured": bridge_ip is not None,
            "bridge_ip": bridge_ip,
            "username_configured": bool(username),
            "username_source": username_source if username else "none",
            "request_timeout_seconds": self._settings["request_timeout_seconds"],
            "dry_run": self._dry_run,
            "guard": {
                "policy": "private-network-only",
                "accepted_hosts": [
                    "10.0.0.0/8",
                    "172.16.0.0/12",
                    "192.168.0.0/16",
                    "127.0.0.0/8",
                    "169.254.0.0/16",
                    "localhost",
                    "*.localhost",
                    "*.local",
                ],
                "rejected": [
                    "public IPv4",
                    "IPv6",
                    "URLs",
                    "host:port forms",
                    "other hostnames",
                ],
                "scheme": "http",
                "redirects": "refused",
                "max_body_bytes": MAX_BODY_BYTES,
                "override_setting": None,
            },
            "api": {
                "version": "v1 (legacy LAN API)",
                "paths": [
                    "/api/<username>/lights",
                    "/api/<username>/groups",
                    "/api/<username>/lights/<id>/state",
                ],
                "docs_url": "https://developers.meethue.com/",
                "docs_checked_on": DOCS_CHECKED_ON,
            },
            "discovery": {
                "url": DISCOVERY_URL,
                "auto_trusted": False,
                "used": False,
                "checked_on": DISCOVERY_CHECKED_ON,
                "note": DISCOVERY_NOTE,
            },
            "config_error": "; ".join(errors) if errors else None,
            "note": note,
        }

    # -- HTTP -----------------------------------------------------------------

    def _http_error(self, code: int) -> HueError:
        if code in (301, 302, 303, 307, 308):
            return HueError(
                "Hue bridge answered with an HTTP redirect; redirects are refused.",
                reason="redirect",
            )
        if code in (401, 403):
            return HueError(
                f"Hue bridge rejected the request (HTTP {code}); re-pair with the link "
                "button and check hue_username.",
                reason="auth",
            )
        if code == 404:
            return HueError(
                "Hue bridge returned HTTP 404 (endpoint or light not found).",
                reason="not_found",
            )
        return HueError(f"Hue bridge returned HTTP {code}.", reason="http")

    def _check_api_errors(self, body: Any) -> None:
        """Raise on v1 error envelopes and redact the username from descriptions."""
        items = body if isinstance(body, list) else [body]
        descriptions: list[str] = []
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("error"), dict):
                desc = str(item["error"].get("description") or "unknown bridge error")
                descriptions.append(desc)
        if not descriptions:
            return
        text = self._redact("; ".join(descriptions))
        lowered = text.lower()
        reason = "auth" if ("unauthorized" in lowered or "not authorized" in lowered) else "bridge_error"
        if re.search(r"not available|resource, /lights", lowered):
            reason = "not_found"
        raise HueError(f"Hue bridge error: {text}", reason=reason)

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
    ) -> Any:
        host, username = self._config()
        url = f"http://{host}/api/{username}{path}"
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        data: bytes | None = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        timeout = self._timeout
        try:
            if self._fetcher is not None:
                response = self._fetcher(request, timeout)
            else:
                response = _default_fetch(request, timeout)
        except HueError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code in (301, 302, 303, 307, 308):
                raise self._http_error(code) from None
            raise self._http_error(code) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            detail = _net_detail(exc)
            reason = "timeout" if detail == "timed out" else "unreachable"
            raise HueError(
                f"could not reach Hue bridge at {host} ({detail}).", reason=reason
            ) from None
        try:
            status = int(
                getattr(response, "status", None)
                or getattr(response, "code", None)
                or 200
            )
        except (TypeError, ValueError):
            status = 200
        try:
            if status in (301, 302, 303, 307, 308) or status >= 400:
                raise self._http_error(status)
            raw = response.read(MAX_BODY_BYTES + 1)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            raise HueError("Hue bridge returned an unexpected response body type.", reason="protocol")
        if len(raw) > MAX_BODY_BYTES:
            raise HueError(
                f"Hue bridge response exceeds {MAX_BODY_BYTES} bytes.", reason="protocol"
            )
        text = bytes(raw).decode("utf-8", "replace").strip()
        if not text:
            raise HueError("Hue bridge returned an empty response.", reason="protocol")
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            raise HueError(
                "Hue bridge returned a non-JSON response.", reason="protocol"
            ) from None
        self._check_api_errors(parsed)
        return parsed

    # -- read-only tools ------------------------------------------------------

    def lights(self) -> dict[str, Any]:
        host, _username = self._config()
        body = self._request("GET", "/lights")
        if not isinstance(body, dict):
            raise HueError("Hue bridge returned an unexpected lights response.", reason="protocol")
        rows = [normalize_light(light_id, raw) for light_id, raw in body.items()]
        rows.sort(key=lambda row: (int(row["id"]) if row["id"].isdigit() else 0, row["id"]))
        return {"bridge": host, "count": len(rows), "lights": rows}

    def light(self, light_id: Any) -> dict[str, Any]:
        host, _username = self._config()
        lid = _require_light_id(light_id)
        body = self._request("GET", f"/lights/{lid}")
        if not isinstance(body, dict):
            raise HueError("Hue bridge returned an unexpected light response.", reason="protocol")
        return {"bridge": host, "light": normalize_light(lid, body)}

    def groups(self) -> dict[str, Any]:
        host, _username = self._config()
        body = self._request("GET", "/groups")
        if not isinstance(body, dict):
            raise HueError("Hue bridge returned an unexpected groups response.", reason="protocol")
        rows = [normalize_group(group_id, raw) for group_id, raw in body.items()]
        rows.sort(key=lambda row: (int(row["id"]) if row["id"].isdigit() else 0, row["id"]))
        return {"bridge": host, "count": len(rows), "groups": rows}

    # -- control --------------------------------------------------------------

    def control(
        self,
        light_id: Any,
        *,
        on: Any = None,
        brightness: Any = None,
        rgb: Any = None,
        color_temp_kelvin: Any = None,
        dry_run: Any = None,
    ) -> dict[str, Any]:
        host, _username = self._config()
        lid = _require_light_id(light_id)
        payload: dict[str, Any] = {}
        requested: dict[str, Any] = {}
        if on is not None:
            if not isinstance(on, bool):
                raise HueError("on must be true or false.", reason="invalid_args")
            payload["on"] = on
            requested["on"] = on
        if brightness is not None:
            value = _require_brightness(brightness)
            payload["bri"] = pct_to_bri(value)
            requested["brightness"] = value
            requested["bri"] = payload["bri"]
        if rgb is not None and color_temp_kelvin is not None:
            raise HueError(
                "rgb and color_temp_kelvin cannot be combined; choose a colour or a "
                "colour temperature.",
                reason="invalid_args",
            )
        if rgb is not None:
            red, green, blue = _require_rgb(rgb)
            xy = rgb_to_xy((red, green, blue))
            payload["xy"] = [xy[0], xy[1]]
            requested["rgb"] = [red, green, blue]
            requested["xy"] = [xy[0], xy[1]]
        if color_temp_kelvin is not None:
            mired = kelvin_to_mired(color_temp_kelvin)
            payload["ct"] = mired
            requested["color_temp_kelvin"] = color_temp_kelvin
            requested["ct"] = mired
        if not payload:
            raise HueError(
                "At least one of on, brightness, rgb or color_temp_kelvin is required.",
                reason="invalid_args",
            )
        effective_dry = self._dry_run if dry_run is None else _as_bool(dry_run, False)
        if effective_dry:
            return {
                "ok": True,
                "dry_run": True,
                "sent": False,
                "bridge": host,
                "light_id": lid,
                "requested": requested,
                "payload": payload,
                "note": "dry_run is enabled; no request was sent to the bridge.",
            }
        body = self._request("PUT", f"/lights/{lid}/state", body=payload)
        self._check_put_response(body)
        out: dict[str, Any] = {
            "ok": True,
            "dry_run": False,
            "sent": True,
            "bridge": host,
            "light_id": lid,
            "requested": requested,
            "applied": payload,
        }
        try:
            after = self._request("GET", f"/lights/{lid}")
            if not isinstance(after, dict):
                raise HueError(
                    "Hue bridge returned an unexpected light response.", reason="protocol"
                )
            out["light"] = normalize_light(lid, after)
        except HueError as exc:
            out["light"] = None
            out["warning"] = f"state change was accepted but the re-read failed: {self._redact(exc)}"
        return out

    def _check_put_response(self, body: Any) -> None:
        if not isinstance(body, list) or not body:
            raise HueError(
                "Hue bridge returned an unexpected state-change response.", reason="protocol"
            )
        success = False
        malformed = False
        for item in body:
            if isinstance(item, dict) and "success" in item:
                success = True
            elif not isinstance(item, dict) or "error" not in item:
                malformed = True
        if success:
            return
        if malformed:
            raise HueError(
                "Hue bridge returned an unexpected state-change response.", reason="protocol"
            )
        raise HueError(
            "Hue bridge did not confirm the state change.", reason="bridge_error"
        )
