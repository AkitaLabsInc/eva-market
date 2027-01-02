"""Registry-only control of local-network Tasmota, Shelly and WLED devices.

Safety model
------------
* Tools address devices by ``device_id`` only; no host, URL or path ever comes from
  tool arguments.
* A device host is accepted only if it is a private/local IPv4 literal
  (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 127.0.0.0/8, 169.254.0.0/16) or a
  ``.local`` / ``.localhost`` / ``localhost`` hostname. Public IPs, arbitrary
  hostnames, IPv6 literals and URL-shaped strings are rejected while parsing the
  registry. There is no override setting.
* HTTP redirects are refused, response bodies are capped, and every request uses
  the configured timeout. Credentials come from the registry only and never appear
  in results or error messages.
* Standard library only (urllib + json); no telemetry, no subprocesses, no files.

Device APIs (checked against public documentation on 2027-01-02)
----------------------------------------------------------------
* Tasmota HTTP API (https://tasmota.github.io/docs/Commands/):
  ``GET /cm?cmnd=Power%20On|Off``, ``/cm?cmnd=Status%200`` (all status incl.
  StatusSTS / StatusSNS), ``/cm?cmnd=State`` (flat teleperiod state),
  ``/cm?cmnd=Dimmer%200..100``. The docs define ``Status 10`` as sensor data, not
  power state, so full state uses ``Status 0`` with ``State`` and ``Power``
  fallbacks. A same-host ``Referer`` header is sent because Tasmota v15.5.0+
  checks it (SetOption128).
* Shelly Gen2+ RPC over HTTP (https://shelly-api-docs.shelly.cloud/gen2/):
  ``/rpc/Shelly.GetStatus``, ``/rpc/Shelly.GetDeviceInfo``,
  ``/rpc/Switch.Set?id=..&on=..``, ``/rpc/Light.Set?id=..&on=..`` /
  ``?id=..&brightness=..``. ``Light.Set`` has no colour parameter. Gen1 devices
  fall back to ``/status``, ``/relay/<id>?turn=on|off`` and
  ``/light/<id>?brightness=..``.
* WLED JSON API (https://kno.wled.ge/interfaces/json-api/): ``GET /json`` returns
  state, info, effect names and palettes; ``POST /json/state`` accepts partial
  state (``on``, ``bri`` 0-255, ``seg`` entries with ``id`` / ``col`` / ``fx``).
"""
from __future__ import annotations

import colorsys
import errno
import ipaddress
import json
import math
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

USER_AGENT = "EvaLocalIoT/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 256 * 1024
MAX_DEVICES = 64

PRIVATE_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
)
KINDS = ("tasmota", "shelly", "wled")
DEFAULTS: dict[str, Any] = {
    "devices": "[]",
    "request_timeout_seconds": 5,
    "use_https": False,
    "dry_run": False,
}

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HOST_RULE = (
    "device host must be a private/local IPv4 address (10.0.0.0/8, 172.16.0.0/12, "
    "192.168.0.0/16, 127.0.0.0/8, 169.254.0.0/16) or a .local/.localhost hostname."
)

Fetcher = Callable[[urllib.request.Request, float], Any]


class IoTError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError or CLI error."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


# -- settings -----------------------------------------------------------------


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


def _clamp_int(value: Any, low: int, high: int) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(num):
        return None
    return max(low, min(high, int(round(num))))


def _num(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(num):
        return None
    return int(num) if num.is_integer() else num


def _clean_str(value: Any, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:limit] or None


# -- host guard ---------------------------------------------------------------


def validate_host(host: Any) -> str:
    """Return the normalized host when it is private/local, else raise IoTError.

    Accepted: IPv4 literals in the private/link-local/loopback networks listed in
    ``PRIVATE_NETWORKS``, ``localhost``, ``*.localhost`` and ``*.local`` names with
    plain DNS labels. Everything else (public IPs, IPv6, URL-shaped strings,
    decimal/hex IP encodings, other hostnames) is refused.
    """
    if not isinstance(host, str):
        raise IoTError(_HOST_RULE, reason="unsafe_host")
    raw = host.strip()
    if not raw or len(raw) > 253:
        raise IoTError(_HOST_RULE, reason="unsafe_host")
    candidate = raw.rstrip(".").lower()
    if not candidate:
        raise IoTError(_HOST_RULE, reason="unsafe_host")
    if ":" in candidate:
        raise IoTError(
            "IPv6 and host:port forms are not accepted as a device host; enter a bare "
            "private IPv4 address or .local/.localhost hostname.",
            reason="unsafe_host",
        )
    if any(ch in candidate for ch in "/\\?#@%[] \t\r\n,"):
        raise IoTError(_HOST_RULE, reason="unsafe_host")
    try:
        ip = ipaddress.IPv4Address(candidate)
    except ValueError:
        ip = None
    if ip is not None:
        if any(ip in network for network in PRIVATE_NETWORKS):
            return str(ip)
        raise IoTError(
            f"device host {ip} is not in a private/local range. {_HOST_RULE}",
            reason="unsafe_host",
        )
    if candidate == "localhost":
        return candidate
    if candidate.endswith(".localhost") or candidate.endswith(".local"):
        labels = candidate.split(".")
        if len(labels) >= 2 and all(_LABEL_RE.fullmatch(label) for label in labels):
            return candidate
    raise IoTError(_HOST_RULE, reason="unsafe_host")


# -- registry -----------------------------------------------------------------


@dataclass(frozen=True)
class Device:
    id: str
    kind: str
    host: str
    port: int | None
    name: str
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)


@dataclass
class Registry:
    devices: list[Device] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    config_error: str | None = None


def _parse_port(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise IoTError("device port must be an integer between 1 and 65535.", reason="config")
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and value.strip().isdigit():
        port = int(value.strip())
    else:
        raise IoTError("device port must be an integer between 1 and 65535.", reason="config")
    if not (1 <= port <= 65535):
        raise IoTError("device port must be an integer between 1 and 65535.", reason="config")
    return port


def _parse_credential(value: Any, field_name: str, *, strip: bool, secret: bool) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise IoTError(f"device {field_name} must be a string.", reason="config")
    if len(value) > 256:
        raise IoTError(f"device {field_name} is too long (max 256 characters).", reason="config")
    return value.strip() if strip else value


def _parse_device(item: Any) -> Device:
    if not isinstance(item, dict):
        raise IoTError("device entry must be a JSON object.", reason="config")
    raw_id = item.get("id")
    if not isinstance(raw_id, str) or not _ID_RE.fullmatch(raw_id.strip()):
        raise IoTError(
            "device id must be 1-64 characters of letters, digits, '_', '.', '-' "
            "and start with a letter or digit.",
            reason="config",
        )
    device_id = raw_id.strip()
    raw_kind = item.get("kind")
    kind = raw_kind.strip().lower() if isinstance(raw_kind, str) else ""
    if kind not in KINDS:
        raise IoTError("device kind must be one of: tasmota, shelly, wled.", reason="config")
    host = validate_host(item.get("host"))
    port = _parse_port(item.get("port"))
    raw_name = item.get("name")
    if raw_name is None or raw_name == "":
        name = device_id
    elif isinstance(raw_name, str):
        name = " ".join(raw_name.split())[:80] or device_id
    else:
        raise IoTError("device name must be a string.", reason="config")
    username = _parse_credential(item.get("username"), "username", strip=True, secret=False)
    password = _parse_credential(item.get("password"), "password", strip=False, secret=True)
    return Device(
        id=device_id,
        kind=kind,
        host=host,
        port=port,
        name=name,
        username=username,
        password=password,
    )


def parse_registry(raw: Any) -> Registry:
    """Parse the ``devices`` setting (JSON string or list) into a Registry."""
    registry = Registry()
    items: Any = raw
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        items = []
    elif isinstance(raw, str):
        try:
            items = json.loads(raw)
        except (ValueError, TypeError):
            registry.config_error = (
                "devices setting is not valid JSON; expected a JSON array of device objects."
            )
            return registry
    if not isinstance(items, list):
        registry.config_error = "devices setting must be a JSON array of device objects."
        return registry
    if len(items) > MAX_DEVICES:
        registry.config_error = (
            f"devices setting has {len(items)} entries; at most {MAX_DEVICES} are supported."
        )
        return registry
    seen: set[str] = set()
    for index, item in enumerate(items):
        try:
            device = _parse_device(item)
        except IoTError as exc:
            entry: dict[str, Any] = {"index": index, "error": str(exc)}
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                entry["id"] = item["id"].strip()[:64]
            registry.errors.append(entry)
            continue
        if device.id in seen:
            registry.errors.append({
                "index": index,
                "id": device.id,
                "error": f"duplicate device id '{device.id}' ignored.",
            })
            continue
        seen.add(device.id)
        registry.devices.append(device)
    return registry


# -- value normalization ------------------------------------------------------


def _as_bool_state(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().upper()
        if text in ("ON", "1", "TRUE", "YES"):
            return True
        if text in ("OFF", "0", "FALSE", "NO"):
            return False
    return None


def _parse_color_value(value: Any) -> list[int] | None:
    """Normalize an RGB value from [r,g,b], "r,g,b" or hex ("RRGGBB...", "#RRGGBB")."""
    if isinstance(value, (list, tuple)):
        if len(value) < 3:
            return None
        out: list[int] = []
        for item in value[:3]:
            num = _clamp_int(item, 0, 255)
            if num is None:
                return None
            out.append(num)
        return out
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if "," in text:
            parts = [part.strip() for part in text.split(",")]
            if len(parts) < 3:
                return None
            out = []
            for part in parts[:3]:
                num = _clamp_int(part, 0, 255)
                if num is None:
                    return None
                out.append(num)
            return out
        hex_text = text.lstrip("#")
        if len(hex_text) in (6, 8, 10, 12) and all(
            ch in "0123456789abcdefABCDEF" for ch in hex_text
        ):
            return [
                int(hex_text[0:2], 16),
                int(hex_text[2:4], 16),
                int(hex_text[4:6], 16),
            ]
    return None


# -- Tasmota ------------------------------------------------------------------


def _tasmota_power(container: dict[str, Any]) -> tuple[bool | None, dict[str, bool] | None]:
    channels: dict[str, bool] = {}
    for key, value in container.items():
        if isinstance(key, str) and re.fullmatch(r"POWER\d*", key, re.IGNORECASE):
            flag = _as_bool_state(value)
            if flag is not None:
                channels[key.upper()] = flag
    if not channels:
        return None, None
    if "POWER" in channels:
        primary = channels["POWER"]
    else:
        ordered = sorted(channels, key=lambda name: int(name[5:] or "1"))
        primary = channels[ordered[0]]
    return primary, channels


def _parse_tasmota_color(color: Any, hsb: Any = None) -> list[int] | None:
    rgb = _parse_color_value(color)
    if rgb is not None:
        return rgb
    if isinstance(hsb, str):
        parts = [part.strip() for part in hsb.split(",")]
        if len(parts) == 3:
            try:
                hue, sat, val = (float(part) for part in parts)
            except ValueError:
                return None
            if not all(math.isfinite(x) for x in (hue, sat, val)):
                return None
            r, g, b = colorsys.hsv_to_rgb(
                (hue % 360.0) / 360.0,
                max(0.0, min(sat, 100.0)) / 100.0,
                max(0.0, min(val, 100.0)) / 100.0,
            )
            return [int(round(r * 255)), int(round(g * 255)), int(round(b * 255))]
    return None


def _parse_tasmota(body: Any) -> dict[str, Any]:
    parsed: dict[str, Any] = {
        "power": None,
        "brightness": None,
        "color": None,
        "channels": None,
        "has_state": False,
        "unknown": False,
    }
    if not isinstance(body, dict):
        return parsed
    command = body.get("Command")
    if isinstance(command, str) and command.strip().lower() == "unknown":
        parsed["unknown"] = True
        return parsed
    sts = body.get("StatusSTS")
    if isinstance(sts, dict):
        container: dict[str, Any] | None = sts
    else:
        has_flat = any(
            isinstance(key, str)
            and (key.upper().startswith("POWER") or key in ("Dimmer", "Color", "HSBColor"))
            for key in body
        )
        container = body if has_flat else None
    if container is None:
        return parsed
    power, channels = _tasmota_power(container)
    parsed["power"] = power
    if channels and (len(channels) > 1 or "POWER" not in channels):
        parsed["channels"] = channels
    if "Dimmer" in container:
        parsed["brightness"] = _clamp_int(container.get("Dimmer"), 0, 100)
    parsed["color"] = _parse_tasmota_color(container.get("Color"), container.get("HSBColor"))
    parsed["has_state"] = (
        power is not None or parsed["brightness"] is not None or parsed["color"] is not None
    )
    return parsed


def _merge_tasmota(best: dict[str, Any], parsed: dict[str, Any]) -> None:
    for key in ("power", "brightness", "color", "channels"):
        if best.get(key) is None and parsed.get(key) is not None:
            best[key] = parsed[key]


def _collect_tasmota_summary(
    summary: dict[str, Any], body: Any, *, flat: bool = False
) -> None:
    if not isinstance(body, dict):
        return
    sts: dict[str, Any] = (
        body["StatusSTS"]
        if isinstance(body.get("StatusSTS"), dict)
        else (body if flat else {})
    )
    status = body["Status"] if isinstance(body.get("Status"), dict) else {}
    fwr = body["StatusFWR"] if isinstance(body.get("StatusFWR"), dict) else {}
    sns = body["StatusSNS"] if isinstance(body.get("StatusSNS"), dict) else {}
    if status:
        name = status.get("DeviceName")
        if not _clean_str(name):
            friendly = status.get("FriendlyName")
            if isinstance(friendly, list) and friendly:
                name = friendly[0]
            elif isinstance(friendly, str):
                name = friendly
        cleaned = _clean_str(name)
        if cleaned:
            summary.setdefault("device", cleaned)
    if fwr:
        version = _clean_str(fwr.get("Version"))
        if version:
            summary.setdefault("firmware", version)
        hardware = _clean_str(fwr.get("Hardware"))
        if hardware:
            summary.setdefault("hardware", hardware)
    wifi = sts.get("Wifi") if isinstance(sts.get("Wifi"), dict) else {}
    rssi = _clamp_int(wifi.get("RSSI"), 0, 100)
    if rssi is not None:
        summary.setdefault("wifi_rssi", rssi)
    signal = _clamp_int(wifi.get("Signal"), -200, 0)
    if signal is not None:
        summary.setdefault("wifi_signal_dbm", signal)
    uptime = sts.get("Uptime")
    if isinstance(uptime, str) and uptime.strip():
        summary.setdefault("uptime", uptime.strip()[:40])
    energy = sns.get("ENERGY")
    if isinstance(energy, dict):
        block: dict[str, Any] = {}
        for source, target in (
            ("Power", "power_w"),
            ("Voltage", "voltage_v"),
            ("Current", "current_a"),
            ("Total", "total_kwh"),
        ):
            number = _num(energy.get(source))
            if number is not None:
                block[target] = number
        if block:
            summary["energy"] = block


def _tasmota_path(device: Device, cmnd: str) -> str:
    params: list[tuple[str, str]] = [("cmnd", cmnd)]
    if device.password:
        params.append(("user", device.username or "admin"))
        params.append(("password", device.password))
    elif device.username:
        params.append(("user", device.username))
    query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote, safe="")
    return f"/cm?{query}"


# -- Shelly -------------------------------------------------------------------


def _shelly_components(status: dict[str, Any], prefix: str) -> list[tuple[int, dict[str, Any]]]:
    found: list[tuple[int, dict[str, Any]]] = []
    marker = f"{prefix}:"
    for key, value in status.items():
        if not isinstance(key, str) or not key.startswith(marker) or not isinstance(value, dict):
            continue
        suffix = key[len(marker):]
        if suffix.isdigit():
            found.append((int(suffix), value))
    found.sort(key=lambda item: item[0])
    return found


def _shelly_check_result(device: Device, body: Any) -> None:
    if isinstance(body, dict):
        if "code" in body and "message" in body:
            raise IoTError(
                f"{device.id}: Shelly RPC error {body.get('code')}: {str(body.get('message'))[:200]}",
                reason="device_error",
            )
        error = body.get("error")
        if error not in (None, False, 0, ""):
            raise IoTError(
                f"{device.id}: Shelly RPC error: {str(error)[:200]}",
                reason="device_error",
            )


# -- WLED ---------------------------------------------------------------------


def _wled_segments(state: dict[str, Any]) -> list[dict[str, Any]]:
    seg = state.get("seg")
    if isinstance(seg, dict):
        return [seg]
    if isinstance(seg, list):
        return [item for item in seg if isinstance(item, dict)]
    return []


def _parse_wled(state: dict[str, Any], effects: list[Any]) -> dict[str, Any]:
    parsed: dict[str, Any] = {
        "power": _as_bool_state(state.get("on")),
        "brightness": None,
        "color": None,
        "effect": None,
        "segments": 0,
    }
    bri = _clamp_int(state.get("bri"), 0, 255)
    if bri is not None:
        parsed["brightness"] = int(round(bri * 100 / 255))
    segments = _wled_segments(state)
    parsed["segments"] = len(segments)
    if segments:
        segment = segments[0]
        for candidate in segments:
            if candidate.get("id") == 0:
                segment = candidate
                break
        colors = segment.get("col")
        if isinstance(colors, list) and colors:
            parsed["color"] = _parse_color_value(colors[0])
        fx = segment.get("fx")
        if isinstance(fx, int) and not isinstance(fx, bool):
            name: str | None = None
            if isinstance(effects, list) and 0 <= fx < len(effects):
                if isinstance(effects[fx], str):
                    name = effects[fx]
            parsed["effect"] = {"id": fx, "name": name}
    return parsed


def _wled_summary(info: Any, effects: Any, segments: int) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    if isinstance(info, dict):
        name = _clean_str(info.get("name"))
        if name:
            summary["device"] = name
        version = _clean_str(info.get("ver"))
        if version:
            summary["firmware"] = version
        leds = info.get("leds")
        if isinstance(leds, dict):
            count = _clamp_int(leds.get("count"), 0, 1_000_000)
            if count is not None:
                summary["leds"] = count
        wifi = info.get("wifi")
        if isinstance(wifi, dict):
            signal = _clamp_int(wifi.get("signal"), 0, 100)
            if signal is not None:
                summary["wifi_signal"] = signal
        uptime = _clamp_int(info.get("uptime"), 0, 10**9)
        if uptime is not None:
            summary["uptime_seconds"] = uptime
    if isinstance(effects, list):
        summary["effect_count"] = len(effects)
    if segments:
        summary["segments"] = segments
    return summary


# -- transport ----------------------------------------------------------------


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so a LAN device cannot bounce a request elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise urllib.error.HTTPError(
            req.full_url, code, "redirects are refused", headers, fp
        )


def _build_opener(
    *, username: str = "", password: str = "", base_url: str = ""
) -> urllib.request.OpenerDirector:
    handlers: list[Any] = [_NoRedirectHandler()]
    if username or password:
        manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        manager.add_password(None, base_url, username, password)
        handlers.append(urllib.request.HTTPDigestAuthHandler(manager))
        handlers.append(urllib.request.HTTPBasicAuthHandler(manager))
    return urllib.request.build_opener(*handlers)


def _default_fetch(
    request: urllib.request.Request,
    timeout: float,
    *,
    username: str = "",
    password: str = "",
    base_url: str = "",
) -> Any:
    opener = _build_opener(username=username, password=password, base_url=base_url)
    return opener.open(request, timeout=timeout)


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


def _base_state(device: Device) -> dict[str, Any]:
    return {
        "device_id": device.id,
        "kind": device.kind,
        "name": device.name,
        "reachable": True,
        "power": None,
    }


def _failure_state(device: Device, error: str) -> dict[str, Any]:
    return {
        "device_id": device.id,
        "kind": device.kind,
        "name": device.name,
        "reachable": False,
        "power": None,
        "error": error,
    }


class IoTStore:
    """Settings, registry and device clients for the local-iot plugin."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()
        self._timeout = float(self._settings["request_timeout_seconds"])
        self._https = bool(self._settings["use_https"])
        self._dry_run = bool(self._settings["dry_run"])
        self._registry = parse_registry(self._settings.get("devices"))

    # -- settings and registry ------------------------------------------------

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
            timeout = int(out.get("request_timeout_seconds", 5))
        except (TypeError, ValueError):
            timeout = 5
        out["request_timeout_seconds"] = max(1, min(timeout, 30))
        out["use_https"] = _as_bool(out.get("use_https"), False)
        out["dry_run"] = _as_bool(out.get("dry_run"), False)
        return out

    def _require_registry_ok(self) -> None:
        if self._registry.config_error:
            raise IoTError(self._registry.config_error, reason="config")

    def _device(self, device_id: Any) -> Device:
        self._require_registry_ok()
        wanted = device_id.strip() if isinstance(device_id, str) else ""
        if not wanted:
            raise IoTError("device_id is required.", reason="invalid_args")
        for device in self._registry.devices:
            if device.id == wanted:
                return device
        known = ", ".join(device.id for device in self._registry.devices) or "none"
        raise IoTError(
            f"Unknown device '{wanted[:40]}'. Configured devices: {known}.",
            reason="unknown_device",
        )

    # -- public read-only views ----------------------------------------------

    def status(self) -> dict[str, Any]:
        devices = self._registry.devices
        kinds: dict[str, int] = {}
        for device in devices:
            kinds[device.kind] = kinds.get(device.kind, 0) + 1
        out: dict[str, Any] = {
            "ok": True,
            "plugin": "local-iot",
            "device_count": len(devices),
            "device_ids": [device.id for device in devices],
            "devices": [
                {"device_id": device.id, "kind": device.kind, "name": device.name}
                for device in devices
            ],
            "kinds": kinds,
            "invalid_count": len(self._registry.errors),
            "config_errors": list(self._registry.errors),
            "settings": {
                "request_timeout_seconds": self._settings["request_timeout_seconds"],
                "use_https": self._https,
                "dry_run": self._dry_run,
            },
            "policy": {
                "registry_only": True,
                "allowed_networks": [str(network) for network in PRIVATE_NETWORKS],
                "allowed_hostnames": [".local", ".localhost", "localhost"],
                "redirects": "refused",
                "credentials": "registry only (optional); never echoed in results or errors",
                "state_changes": (
                    "explicit iot_power / iot_brightness / iot_color calls only; "
                    "no automatic actions"
                ),
            },
        }
        if self._registry.config_error:
            out["config_error"] = self._registry.config_error
        return out

    def devices(self, *, probe: bool = False) -> dict[str, Any]:
        self._require_registry_ok()
        rows: list[dict[str, Any]] = []
        for device in self._registry.devices:
            scheme, port = self._scheme_port(device)
            row: dict[str, Any] = {
                "device_id": device.id,
                "kind": device.kind,
                "name": device.name,
                "host": device.host,
                "port": port,
                "scheme": scheme,
                "has_credentials": bool(device.username or device.password),
            }
            if probe:
                row["state"] = self._state_result(device)
            rows.append(row)
        out: dict[str, Any] = {"ok": True, "count": len(rows), "devices": rows}
        if self._registry.errors:
            out["invalid"] = list(self._registry.errors)
        return out

    # -- state ----------------------------------------------------------------

    def state(self, device_id: str) -> dict[str, Any]:
        device = self._device(device_id)
        return self._state_result(device)

    def _state_result(self, device: Device) -> dict[str, Any]:
        try:
            return self._fetch_state(device)
        except IoTError as exc:
            return _failure_state(device, str(exc))

    def _fetch_state(self, device: Device, *, with_info: bool = True) -> dict[str, Any]:
        if device.kind == "tasmota":
            return self._tasmota_state(device, with_info=with_info)
        if device.kind == "shelly":
            return self._shelly_state(device, with_info=with_info)
        if device.kind == "wled":
            return self._wled_state(device)
        raise IoTError(f"{device.id}: unsupported device kind '{device.kind}'.", reason="unsupported")

    # -- control actions ------------------------------------------------------

    def power(self, device_id: str, on: bool) -> dict[str, Any]:
        device = self._device(device_id)
        if not isinstance(on, bool):
            raise IoTError("on must be true or false.", reason="invalid_args")
        if self._dry_run:
            return self._dry_run_result(device, "power", {"on": on})
        if device.kind == "tasmota":
            self._tasmota_check(device, "Power On" if on else "Power Off")
        elif device.kind == "shelly":
            self._shelly_power(device, on)
        elif device.kind == "wled":
            self._wled_post(device, {"on": on})
        else:
            raise IoTError(
                f"{device.id}: unsupported device kind '{device.kind}'.", reason="unsupported"
            )
        return self._action_result(device, "power", {"on": on})

    def brightness(self, device_id: str, brightness: int) -> dict[str, Any]:
        device = self._device(device_id)
        value = _require_brightness(brightness)
        if self._dry_run:
            return self._dry_run_result(device, "brightness", {"brightness": value})
        if device.kind == "tasmota":
            self._tasmota_check(device, f"Dimmer {value}")
        elif device.kind == "shelly":
            self._shelly_brightness(device, value)
        elif device.kind == "wled":
            self._wled_post(device, {"bri": round(value * 255 / 100)})
        else:
            raise IoTError(
                f"{device.id}: unsupported device kind '{device.kind}'.", reason="unsupported"
            )
        return self._action_result(device, "brightness", {"brightness": value})

    def color(
        self, device_id: str, rgb: Any, effect: int | None = None
    ) -> dict[str, Any]:
        device = self._device(device_id)
        if device.kind != "wled":
            raise IoTError(
                f"{device.id}: iot_color is supported for WLED devices only "
                f"(device kind is {device.kind}).",
                reason="unsupported",
            )
        red, green, blue = _require_rgb(rgb)
        if effect is not None:
            if (
                isinstance(effect, bool)
                or not isinstance(effect, int)
                or not (0 <= effect <= 255)
            ):
                raise IoTError("effect must be an integer from 0 to 255.", reason="invalid_args")
        requested: dict[str, Any] = {"rgb": [red, green, blue]}
        if effect is not None:
            requested["effect"] = effect
        if self._dry_run:
            return self._dry_run_result(device, "color", requested)
        segment: dict[str, Any] = {"id": 0, "col": [[red, green, blue]]}
        if effect is not None:
            segment["fx"] = effect
        self._wled_post(device, {"seg": [segment]})
        return self._action_result(device, "color", requested)

    def _dry_run_result(
        self, device: Device, action: str, requested: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "dry_run": True,
            "sent": False,
            "device_id": device.id,
            "kind": device.kind,
            "action": action,
            "requested": requested,
            "note": "dry_run is enabled; no request was sent to the device.",
        }

    def _action_result(
        self, device: Device, action: str, requested: dict[str, Any]
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": True,
            "dry_run": False,
            "device_id": device.id,
            "kind": device.kind,
            "action": action,
            "requested": requested,
        }
        try:
            out["state"] = self._fetch_state(device, with_info=False)
        except IoTError as exc:
            out["state"] = None
            out["warning"] = f"device call succeeded but the state re-read failed: {exc}"
        return out

    # -- Tasmota client -------------------------------------------------------

    def _tasmota_check(self, device: Device, cmnd: str) -> Any:
        body = self._json(device, "GET", _tasmota_path(device, cmnd))
        if not isinstance(body, dict):
            raise IoTError(f"{device.id}: unexpected Tasmota response.", reason="protocol")
        command = body.get("Command")
        if isinstance(command, str) and command.strip().lower() == "unknown":
            name = cmnd.split(" ", 1)[0]
            raise IoTError(
                f"{device.id}: device rejected the '{name}' command (Command: Unknown); "
                "it may not support this control.",
                reason="unsupported",
            )
        return body

    def _tasmota_state(self, device: Device, *, with_info: bool = True) -> dict[str, Any]:
        summary: dict[str, Any] = {}
        best: dict[str, Any] = {
            "power": None,
            "brightness": None,
            "color": None,
            "channels": None,
        }
        order = ["Status 0", "State", "Power"] if with_info else ["State", "Status 0", "Power"]
        saw_state = False
        saw_unknown = False
        got_power_only = False
        for cmnd in order:
            body = self._json(device, "GET", _tasmota_path(device, cmnd))
            if not isinstance(body, dict):
                raise IoTError(f"{device.id}: unexpected Tasmota response.", reason="protocol")
            _collect_tasmota_summary(summary, body, flat=cmnd != "Status 0")
            parsed = _parse_tasmota(body)
            saw_unknown = saw_unknown or bool(parsed["unknown"])
            _merge_tasmota(best, parsed)
            if parsed["has_state"]:
                saw_state = True
                got_power_only = cmnd == "Power" and parsed["brightness"] is None
                break
        if not saw_state:
            if saw_unknown:
                message = (
                    f"{device.id}: device did not recognize the Tasmota Status/State/Power "
                    "commands (is it a Tasmota device?)."
                )
            else:
                message = (
                    f"{device.id}: could not read Tasmota state (no POWER field in Status 0, "
                    "State or Power responses)."
                )
            raise IoTError(message, reason="protocol")
        if got_power_only and best["brightness"] is None:
            try:
                body = self._json(device, "GET", _tasmota_path(device, "Dimmer"))
            except IoTError:
                body = None
            if isinstance(body, dict):
                parsed = _parse_tasmota(body)
                _collect_tasmota_summary(summary, body, flat=True)
                _merge_tasmota(best, parsed)
        result = _base_state(device)
        result["power"] = best["power"]
        if best["brightness"] is not None:
            result["brightness"] = best["brightness"]
        if best["color"] is not None:
            result["color"] = best["color"]
        if best["channels"]:
            summary["power_channels"] = {
                key: ("ON" if flag else "OFF") for key, flag in best["channels"].items()
            }
        if summary:
            result["raw_summary"] = summary
        return result

    # -- Shelly client --------------------------------------------------------

    def _shelly_inspect(self, device: Device) -> tuple[int, str, int, dict[str, Any]]:
        try:
            status = self._json(device, "GET", "/rpc/Shelly.GetStatus")
        except IoTError as exc:
            if exc.reason == "not_found":
                return self._shelly_inspect_gen1(device)
            raise
        if not isinstance(status, dict):
            raise IoTError(f"{device.id}: unexpected Shelly.GetStatus response.", reason="protocol")
        lights = _shelly_components(status, "light")
        switches = _shelly_components(status, "switch")
        if "code" in status and "message" in status and not lights and not switches:
            raise IoTError(
                f"{device.id}: Shelly RPC error {status.get('code')}: "
                f"{str(status.get('message'))[:200]}",
                reason="device_error",
            )
        if lights:
            return 2, "light", lights[0][0], status
        if switches:
            return 2, "switch", switches[0][0], status
        if any(isinstance(key, str) and key.startswith("rgbw:") for key in status):
            raise IoTError(
                f"{device.id}: Shelly RGBW components are not supported by this plugin "
                "(switch and light outputs only; use WLED for colour control).",
                reason="unsupported",
            )
        raise IoTError(
            f"{device.id}: no Shelly switch or light component found in Shelly.GetStatus.",
            reason="unsupported",
        )

    def _shelly_inspect_gen1(self, device: Device) -> tuple[int, str, int, dict[str, Any]]:
        status = self._json(device, "GET", "/status")
        if not isinstance(status, dict):
            raise IoTError(f"{device.id}: unexpected Shelly Gen1 /status response.", reason="protocol")
        lights = status.get("lights")
        relays = status.get("relays")
        if isinstance(lights, list) and lights and isinstance(lights[0], dict):
            return 1, "light", 0, status
        if isinstance(relays, list) and relays and isinstance(relays[0], dict):
            return 1, "relay", 0, status
        raise IoTError(
            f"{device.id}: no Shelly Gen1 lights or relays found in /status.", reason="unsupported"
        )

    def _shelly_summary(
        self,
        summary: dict[str, Any],
        device: Device,
        status: dict[str, Any],
        component: dict[str, Any],
        *,
        with_info: bool,
    ) -> None:
        if with_info:
            try:
                info = self._json(device, "GET", "/rpc/Shelly.GetDeviceInfo")
            except IoTError:
                info = None
            if isinstance(info, dict):
                for source, target in (
                    ("model", "model"),
                    ("app", "app"),
                    ("ver", "firmware"),
                    ("fw_id", "firmware_id"),
                    ("id", "shelly_id"),
                ):
                    value = _clean_str(info.get(source))
                    if value:
                        summary[target] = value
                gen = _clamp_int(info.get("gen"), 1, 10)
                if gen is not None:
                    summary["generation"] = gen
        wifi = status.get("wifi") if isinstance(status.get("wifi"), dict) else {}
        rssi = _clamp_int(wifi.get("rssi"), -200, 0)
        if rssi is None:
            rssi = _clamp_int(wifi.get("sta_rssi"), -200, 0)
        if rssi is not None:
            summary["wifi_rssi_dbm"] = rssi
        sysinfo = status.get("sys") if isinstance(status.get("sys"), dict) else {}
        uptime = _clamp_int(sysinfo.get("uptime"), 0, 10**9)
        if uptime is not None:
            summary["uptime_seconds"] = uptime
        for source, target in (
            ("apower", "power_w"),
            ("voltage", "voltage_v"),
            ("current", "current_a"),
        ):
            number = _num(component.get(source))
            if number is not None:
                summary[target] = number
        aenergy = component.get("aenergy")
        if isinstance(aenergy, dict):
            total = _num(aenergy.get("total"))
            if total is not None:
                summary["energy_wh"] = total
        temperature = component.get("temperature")
        if isinstance(temperature, dict):
            tc = _num(temperature.get("tC"))
            if tc is not None:
                summary["temperature_c"] = tc

    def _shelly_state(self, device: Device, *, with_info: bool = True) -> dict[str, Any]:
        generation, target, cid, status = self._shelly_inspect(device)
        if generation == 2:
            component = status.get(f"{target}:{cid}")
            if not isinstance(component, dict):
                raise IoTError(
                    f"{device.id}: Shelly status is missing the {target}:{cid} component.",
                    reason="protocol",
                )
            power = _as_bool_state(component.get("output"))
            if power is None:
                raise IoTError(
                    f"{device.id}: Shelly {target}:{cid} has no readable output state.",
                    reason="protocol",
                )
            result = _base_state(device)
            result["power"] = power
            if target == "light":
                brightness = _clamp_int(component.get("brightness"), 0, 100)
                if brightness is not None:
                    result["brightness"] = brightness
            summary: dict[str, Any] = {"generation": 2, "component": f"{target}:{cid}"}
            self._shelly_summary(summary, device, status, component, with_info=with_info)
            result["raw_summary"] = summary
            return result
        key = "lights" if target == "light" else "relays"
        items = status.get(key)
        component = None
        if isinstance(items, list) and len(items) > cid and isinstance(items[cid], dict):
            component = items[cid]
        if component is None:
            raise IoTError(
                f"{device.id}: Shelly Gen1 status is missing {key}[{cid}].", reason="protocol"
            )
        power = _as_bool_state(component.get("ison"))
        if power is None:
            raise IoTError(
                f"{device.id}: Shelly Gen1 {key}[{cid}] has no readable ison state.",
                reason="protocol",
            )
        result = _base_state(device)
        result["power"] = power
        if target == "light":
            brightness = _clamp_int(component.get("brightness"), 0, 100)
            if brightness is not None:
                result["brightness"] = brightness
        summary = {"generation": 1, "component": f"{'light' if target == 'light' else 'relay'}:{cid}"}
        info = status.get("device") if isinstance(status.get("device"), dict) else {}
        model = _clean_str(info.get("type"))
        if model:
            summary["model"] = model
        firmware = _clean_str(status.get("fw"))
        if firmware:
            summary["firmware"] = firmware
        wifi = status.get("wifi_sta") if isinstance(status.get("wifi_sta"), dict) else {}
        rssi = _clamp_int(wifi.get("rssi"), -200, 0)
        if rssi is not None:
            summary["wifi_rssi_dbm"] = rssi
        uptime = _clamp_int(status.get("uptime"), 0, 10**9)
        if uptime is not None:
            summary["uptime_seconds"] = uptime
        result["raw_summary"] = summary
        return result

    def _shelly_power(self, device: Device, on: bool) -> Any:
        generation, target, cid, _status = self._shelly_inspect(device)
        if generation == 2:
            method = "Switch.Set" if target == "switch" else "Light.Set"
            path = f"/rpc/{method}?id={cid}&on={'true' if on else 'false'}"
        else:
            path = f"/{target}/{cid}?turn={'on' if on else 'off'}"
        body = self._json(device, "GET", path)
        _shelly_check_result(device, body)
        return body

    def _shelly_brightness(self, device: Device, value: int) -> Any:
        generation, target, cid, _status = self._shelly_inspect(device)
        if target in ("switch", "relay"):
            raise IoTError(
                f"{device.id}: brightness is not supported on this Shelly relay/switch "
                "output (only dimmable Light outputs).",
                reason="unsupported",
            )
        if generation == 2:
            path = f"/rpc/Light.Set?id={cid}&brightness={value}"
        else:
            path = f"/light/{cid}?brightness={value}"
        body = self._json(device, "GET", path)
        _shelly_check_result(device, body)
        return body

    # -- WLED client ----------------------------------------------------------

    def _wled_state(self, device: Device) -> dict[str, Any]:
        body: Any = None
        try:
            body = self._json(device, "GET", "/json")
        except IoTError as exc:
            if exc.reason != "not_found":
                raise
        state: dict[str, Any] | None = None
        info: dict[str, Any] = {}
        effects: list[Any] = []
        if isinstance(body, dict) and isinstance(body.get("state"), dict):
            state = body["state"]
            info = body["info"] if isinstance(body.get("info"), dict) else {}
            effects = body["effects"] if isinstance(body.get("effects"), list) else []
        elif isinstance(body, dict) and any(key in body for key in ("on", "bri", "seg")):
            state = body
        if state is None:
            state = self._json(device, "GET", "/json/state")
            if isinstance(body, dict) and isinstance(body.get("info"), dict):
                info = body["info"]
        if not isinstance(state, dict):
            raise IoTError(f"{device.id}: unexpected WLED state response.", reason="protocol")
        parsed = _parse_wled(state, effects)
        if parsed["power"] is None:
            raise IoTError(f"{device.id}: WLED state has no readable 'on' field.", reason="protocol")
        result = _base_state(device)
        result["power"] = parsed["power"]
        if parsed["brightness"] is not None:
            result["brightness"] = parsed["brightness"]
        if parsed["color"] is not None:
            result["color"] = parsed["color"]
        if parsed["effect"] is not None:
            result["effect"] = parsed["effect"]
        summary = _wled_summary(info, effects, parsed["segments"])
        if summary:
            result["raw_summary"] = summary
        return result

    def _wled_post(self, device: Device, payload: dict[str, Any]) -> Any:
        body = self._json(device, "POST", "/json/state", body=payload, allow_null=True)
        if isinstance(body, dict):
            error = body.get("error")
            if error not in (None, False, 0, ""):
                raise IoTError(
                    f"{device.id}: WLED rejected the request: {str(error)[:200]}",
                    reason="device_error",
                )
            if body.get("success") is False:
                raise IoTError(
                    f"{device.id}: WLED rejected the request (success=false).",
                    reason="device_error",
                )
        return body

    # -- HTTP -----------------------------------------------------------------

    def _scheme_port(self, device: Device) -> tuple[str, int]:
        scheme = "https" if self._https else "http"
        port = device.port if device.port is not None else (443 if self._https else 80)
        return scheme, port

    def _base_url(self, device: Device) -> str:
        scheme, port = self._scheme_port(device)
        default = 443 if scheme == "https" else 80
        authority = device.host if port == default else f"{device.host}:{port}"
        return f"{scheme}://{authority}"

    def _http_error(self, device: Device, code: int) -> IoTError:
        if code in (301, 302, 303, 307, 308):
            return IoTError(
                f"{device.id}: device answered with an HTTP redirect; redirects are refused.",
                reason="redirect",
            )
        if code in (401, 403):
            return IoTError(
                f"{device.id}: device rejected the request (HTTP {code}); "
                "check username/password.",
                reason="auth",
            )
        if code == 404:
            return IoTError(
                f"{device.id}: device returned HTTP 404 (endpoint not supported).",
                reason="not_found",
            )
        return IoTError(f"{device.id}: device returned HTTP {code}.", reason="http")

    def _json(
        self,
        device: Device,
        method: str,
        path: str,
        *,
        body: Any = None,
        allow_null: bool = False,
    ) -> Any:
        return self._request(device, method, path, body=body, allow_null=allow_null)

    def _request(
        self,
        device: Device,
        method: str,
        path: str,
        *,
        body: Any = None,
        allow_null: bool = False,
    ) -> Any:
        base_url = self._base_url(device)
        url = base_url + path
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if device.kind == "tasmota":
            # Tasmota v15.5.0+ rejects HTTP API calls without a matching same-host Referer.
            headers["Referer"] = base_url + "/"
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
                username = device.username if device.kind == "shelly" else ""
                password = device.password if device.kind == "shelly" else ""
                response = _default_fetch(
                    request,
                    timeout,
                    username=username,
                    password=password,
                    base_url=base_url + "/",
                )
        except IoTError:
            raise
        except urllib.error.HTTPError as exc:
            raise self._http_error(device, int(exc.code)) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            detail = _net_detail(exc)
            reason = "timeout" if detail == "timed out" else "unreachable"
            raise IoTError(
                f"{device.id}: could not reach device ({detail}).", reason=reason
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
            if status in (301, 302, 303, 307, 308):
                raise self._http_error(device, status)
            if status >= 400:
                raise self._http_error(device, status)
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
            raise IoTError(f"{device.id}: unexpected response body type.", reason="protocol")
        if len(raw) > MAX_BODY_BYTES:
            raise IoTError(
                f"{device.id}: device response exceeds {MAX_BODY_BYTES} bytes.", reason="protocol"
            )
        text = bytes(raw).decode("utf-8", "replace").strip()
        if not text:
            if allow_null:
                return None
            raise IoTError(f"{device.id}: device returned an empty response.", reason="protocol")
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            raise IoTError(
                f"{device.id}: device returned a non-JSON response.", reason="protocol"
            ) from None


# -- request validation -------------------------------------------------------


def _require_brightness(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (0 <= value <= 100):
        raise IoTError("brightness must be an integer from 0 to 100.", reason="invalid_args")
    return value


def _require_rgb(rgb: Any) -> tuple[int, int, int]:
    if not isinstance(rgb, (list, tuple)) or len(rgb) != 3:
        raise IoTError(
            "rgb must be a list of three integers [r, g, b] from 0 to 255.",
            reason="invalid_args",
        )
    values: list[int] = []
    for item in rgb:
        if isinstance(item, bool) or not isinstance(item, int) or not (0 <= item <= 255):
            raise IoTError(
                "rgb values must be integers from 0 to 255.", reason="invalid_args"
            )
        values.append(item)
    return values[0], values[1], values[2]
