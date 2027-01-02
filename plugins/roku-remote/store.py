"""Registry-only Roku control over the Roku External Control Protocol (ECP).

Safety model
------------
* Tools address Roku devices by ``device_id`` only; no host, URL or path ever
  comes from tool arguments.
* A device host is accepted only if it is a private/local IPv4 literal
  (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 127.0.0.0/8, 169.254.0.0/16) or a
  ``.local`` / ``.localhost`` / ``localhost`` hostname. Public IPs, arbitrary
  hostnames, IPv6 literals and URL-shaped strings are rejected while parsing the
  registry. There is no override setting.
* ECP is plain HTTP on the local network only (default port 8060, no TLS, no
  authentication). HTTP redirects are refused, response bodies are capped at
  256 KiB, and every request uses the configured timeout (1-30 s, default 10).
* Standard library only (urllib + xml.etree.ElementTree + json); no telemetry,
  no subprocesses, no files.

ECP endpoints used (checked against public Roku documentation on 2027-01-02)
-----------------------------------------------------------------------------
Docs: https://developer.roku.com/docs/developer-program/dev-tools/external-control-api.md
(current canonical page: https://developer.roku.com/dev/docs/external-control-api)

* ``GET /query/device-info`` returns ``<device-info>`` XML (friendly-device-name,
  user-device-name, model-name, model-number, serial-number, software-version,
  software-build, power-mode, is-tv, network-type, vendor-name, ...). Older docs
  examples show ``user-device-name`` but newer firmware also reports
  ``friendly-device-name``; the friendly name is preferred with a fallback to the
  user device name.
* ``GET /query/apps`` returns ``<apps><app id="12" type="appl" version="1.0">
  Netflix</app>...</apps>``.
* ``POST /launch/{appId}`` (empty body) launches an installed app and answers
  HTTP 200 with an empty body.
* ``POST /keypress/{key}`` (empty body) sends a remote key press. As of Roku OS
  14.1 the device must have Settings > System > Advanced system settings >
  Control by mobile apps set to "Enabled", otherwise the command is rejected
  with an HTTP error.
* ``POST /search?title=<urlencoded>&type=<movie|tv-show|person|channel|game>``
  is the legacy ECP search command. The official docs state that as of Roku OS
  12.0 the "search" command is no longer available; it is implemented on a
  best-effort basis and 404/410 responses are reported as the sunset command.
"""
from __future__ import annotations

import difflib
import errno
import ipaddress
import json
import math
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Callable

USER_AGENT = "EvaRokuRemote/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 256 * 1024
MAX_DEVICES = 64
DEFAULT_ECP_PORT = 8060
DEFAULT_TIMEOUT_SECONDS = 10

PRIVATE_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
)

ALLOWED_KEYS: tuple[str, ...] = (
    "Home",
    "Rev",
    "Fwd",
    "Play",
    "Select",
    "Left",
    "Right",
    "Down",
    "Up",
    "Back",
    "InstantReplay",
    "Info",
    "Backspace",
    "Search",
    "Enter",
    "VolumeDown",
    "VolumeUp",
    "VolumeMute",
    "PowerOff",
    "ChannelUp",
    "ChannelDown",
)
SEARCH_TYPES: tuple[str, ...] = ("movie", "tv-show", "person", "channel", "game")

DEFAULTS: dict[str, Any] = {
    "devices": "[]",
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

_CONTROL_BY_MOBILE_NOTE = (
    "As of Roku OS 14.1, keypress requires Settings > System > Advanced system "
    "settings > Control by mobile apps to be Enabled; blocked commands are "
    "rejected with an HTTP error. Some Roku firmware also validates the Host "
    "header, so prefer the device's IPv4 address in the registry."
)
_SEARCH_SUNSET_NOTE = (
    "Roku OS 12.0 removed the ECP search command; newer devices may reject it."
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_HOST_RULE = (
    "device host must be a private/local IPv4 address (10.0.0.0/8, 172.16.0.0/12, "
    "192.168.0.0/16, 127.0.0.0/8, 169.254.0.0/16) or a .local/.localhost hostname."
)

Fetcher = Callable[[urllib.request.Request, float], Any]


class RokuError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError or CLI error."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        details: dict[str, str | int | float | bool | None] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details or {}


# -- settings -----------------------------------------------------------------


def _parse_timeout(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_TIMEOUT_SECONDS
    if not math.isfinite(num):
        return DEFAULT_TIMEOUT_SECONDS
    return max(1, min(30, int(round(num))))


def _one_line(value: Any, limit: int = 40) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


# -- host guard ---------------------------------------------------------------


def validate_host(host: Any) -> str:
    """Return the normalized host when it is private/local, else raise RokuError.

    Accepted: IPv4 literals in the private/link-local/loopback networks listed in
    ``PRIVATE_NETWORKS``, ``localhost``, ``*.localhost`` and ``*.local`` names with
    plain DNS labels. Everything else (public IPs, IPv6, URL-shaped strings,
    decimal/hex IP encodings, other hostnames) is refused.
    """
    if not isinstance(host, str):
        raise RokuError(_HOST_RULE, reason="unsafe_host")
    raw = host.strip()
    if not raw or len(raw) > 253:
        raise RokuError(_HOST_RULE, reason="unsafe_host")
    candidate = raw.rstrip(".").lower()
    if not candidate:
        raise RokuError(_HOST_RULE, reason="unsafe_host")
    if ":" in candidate:
        raise RokuError(
            "IPv6 and host:port forms are not accepted as a device host; enter a bare "
            "private IPv4 address or .local/.localhost hostname.",
            reason="unsafe_host",
        )
    if any(ch in candidate for ch in "/\\?#@%[] \t\r\n,"):
        raise RokuError(_HOST_RULE, reason="unsafe_host")
    try:
        ip = ipaddress.IPv4Address(candidate)
    except ValueError:
        ip = None
    if ip is not None:
        if any(ip in network for network in PRIVATE_NETWORKS):
            return str(ip)
        raise RokuError(
            f"device host {ip} is not in a private/local range. {_HOST_RULE}",
            reason="unsafe_host",
        )
    if candidate == "localhost":
        return candidate
    if candidate.endswith(".localhost") or candidate.endswith(".local"):
        labels = candidate.split(".")
        if len(labels) >= 2 and all(_LABEL_RE.fullmatch(label) for label in labels):
            return candidate
    raise RokuError(_HOST_RULE, reason="unsafe_host")


# -- registry -----------------------------------------------------------------


@dataclass(frozen=True)
class Device:
    id: str
    host: str
    port: int | None
    name: str


@dataclass
class Registry:
    devices: list[Device] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    config_error: str | None = None


def _parse_port(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise RokuError("device port must be an integer between 1 and 65535.", reason="config")
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and value.strip().isdigit():
        port = int(value.strip())
    else:
        raise RokuError("device port must be an integer between 1 and 65535.", reason="config")
    if not (1 <= port <= 65535):
        raise RokuError("device port must be an integer between 1 and 65535.", reason="config")
    return port


def _parse_device(item: Any) -> Device:
    if not isinstance(item, dict):
        raise RokuError("device entry must be a JSON object.", reason="config")
    raw_id = item.get("id")
    if not isinstance(raw_id, str) or not _ID_RE.fullmatch(raw_id.strip()):
        raise RokuError(
            "device id must be 1-64 characters of letters, digits, '_', '.', '-' "
            "and start with a letter or digit.",
            reason="config",
        )
    device_id = raw_id.strip()
    host = validate_host(item.get("host"))
    port = _parse_port(item.get("port"))
    raw_name = item.get("name")
    if raw_name is None or raw_name == "":
        name = device_id
    elif isinstance(raw_name, str):
        name = " ".join(raw_name.split())[:80] or device_id
    else:
        raise RokuError("device name must be a string.", reason="config")
    return Device(id=device_id, host=host, port=port, name=name)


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
                "devices setting is not valid JSON; expected a JSON array of Roku entries."
            )
            return registry
    if not isinstance(items, list):
        registry.config_error = "devices setting must be a JSON array of Roku entries."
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
        except RokuError as exc:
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


def _local_name(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _xml_text(root: ET.Element, tag: str, limit: int = 200) -> str | None:
    for child in list(root):
        if _local_name(child.tag) == tag:
            if child.text is None:
                return None
            text = " ".join(child.text.split())
            return text[:limit] or None
    return None


def _parse_bool_text(value: Any) -> bool | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text in ("true", "yes", "1"):
        return True
    if text in ("false", "no", "0"):
        return False
    return None


_KEY_LOOKUP = {key.lower(): key for key in ALLOWED_KEYS}


def normalize_key(value: Any) -> str:
    """Return the canonical allowlisted key for *value*, else raise RokuError."""
    if not isinstance(value, str):
        raise RokuError(
            f"key must be a string. Allowed keys: {', '.join(ALLOWED_KEYS)}.",
            reason="invalid_key",
        )
    compact = re.sub(r"[\s_-]+", "", value.strip()).lower()
    key = _KEY_LOOKUP.get(compact)
    if key is None:
        shown = _one_line(value)
        raise RokuError(
            f"Unsupported key '{shown}'. Allowed keys: {', '.join(ALLOWED_KEYS)}.",
            reason="invalid_key",
        )
    return key


def normalize_search_type(value: Any) -> str:
    """Return a documented ECP search type; blank/None defaults to 'movie'."""
    if value is None:
        return "movie"
    if not isinstance(value, str):
        raise RokuError(
            f"search_type must be one of: {', '.join(SEARCH_TYPES)}.", reason="invalid_args"
        )
    text = value.strip().lower().replace("_", "-")
    if not text:
        return "movie"
    if text in SEARCH_TYPES:
        return text
    raise RokuError(
        f"Unsupported search_type '{_one_line(value)}'. Allowed types: {', '.join(SEARCH_TYPES)}.",
        reason="invalid_args",
    )


def _valid_app_id(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and ".." not in value
        and bool(_APP_ID_RE.fullmatch(value))
    )


def normalize_app_id(value: Any) -> str:
    if not isinstance(value, str):
        raise RokuError("app_id must be a string.", reason="invalid_args")
    text = value.strip()
    if not _valid_app_id(text):
        raise RokuError(
            "app_id must be 1-64 characters of letters, digits, '_', '.', '-' "
            "and start with a letter or digit.",
            reason="invalid_args",
        )
    return text


def _suggest_apps(
    apps: list[dict[str, Any]], wanted: str, limit: int = 5
) -> list[dict[str, Any]]:
    if not apps:
        return []
    by_key: dict[str, dict[str, Any]] = {}
    for app in apps:
        by_key.setdefault(app["name"].casefold(), app)
    wanted_key = wanted.casefold()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key in difflib.get_close_matches(wanted_key, list(by_key), n=limit, cutoff=0.4):
        app = by_key[key]
        if app["id"] not in seen:
            seen.add(app["id"])
            out.append(app)
    for app in apps:
        name_key = app["name"].casefold()
        if wanted_key and (wanted_key in name_key or name_key in wanted_key):
            if app["id"] not in seen:
                seen.add(app["id"])
                out.append(app)
        if len(out) >= limit:
            break
    return out[:limit]


# -- transport ----------------------------------------------------------------


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so a LAN device cannot bounce a request elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise urllib.error.HTTPError(
            req.full_url, code, "redirects are refused", headers, fp
        )


def _build_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirectHandler())


def _default_fetch(request: urllib.request.Request, timeout: float) -> Any:
    opener = _build_opener()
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


class RokuStore:
    """Settings, registry and ECP client for the roku-remote plugin."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()
        self._timeout = float(self._settings["request_timeout_seconds"])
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
        out["request_timeout_seconds"] = _parse_timeout(
            out.get("request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        )
        return out

    def _require_registry_ok(self) -> None:
        if self._registry.config_error:
            raise RokuError(self._registry.config_error, reason="config")

    def _device(self, device_id: Any) -> Device:
        self._require_registry_ok()
        wanted = device_id.strip() if isinstance(device_id, str) else ""
        if not wanted:
            raise RokuError("device_id is required.", reason="invalid_args")
        for device in self._registry.devices:
            if device.id == wanted:
                return device
        known = ", ".join(device.id for device in self._registry.devices) or "none"
        raise RokuError(
            f"Unknown device '{_one_line(wanted)}'. Configured devices: {known}.",
            reason="unknown_device",
        )

    def _port(self, device: Device) -> int:
        return device.port if device.port is not None else DEFAULT_ECP_PORT

    def _base_url(self, device: Device) -> str:
        return f"http://{device.host}:{self._port(device)}"

    # -- public read-only views ----------------------------------------------

    def status(self) -> dict[str, Any]:
        devices = self._registry.devices
        out: dict[str, Any] = {
            "ok": True,
            "plugin": "roku-remote",
            "device_count": len(devices),
            "device_ids": [device.id for device in devices],
            "devices": [
                {"device_id": device.id, "name": device.name} for device in devices
            ],
            "invalid_count": len(self._registry.errors),
            "config_errors": list(self._registry.errors),
            "settings": {
                "request_timeout_seconds": self._settings["request_timeout_seconds"],
                "default_port": DEFAULT_ECP_PORT,
            },
            "policy": {
                "registry_only": True,
                "hosts_from_tools": False,
                "allowed_networks": [str(network) for network in PRIVATE_NETWORKS],
                "allowed_hostnames": [".local", ".localhost", "localhost"],
                "transport": "http on private/local LAN only (no TLS, no auth)",
                "redirects": "refused",
                "state_changes": (
                    "explicit roku_launch / roku_key / roku_search calls only; "
                    "no hooks, polling or automatic actions"
                ),
            },
            "ecp": {
                "default_port": DEFAULT_ECP_PORT,
                "control_by_mobile_apps": _CONTROL_BY_MOBILE_NOTE,
                "search_sunset": _SEARCH_SUNSET_NOTE,
                "power_off_note": "roku_key PowerOff is disruptive; confirm with the user first.",
                "allowed_keys": list(ALLOWED_KEYS),
                "search_types": list(SEARCH_TYPES),
            },
        }
        if self._registry.config_error:
            out["config_error"] = self._registry.config_error
        return out

    def devices(self, *, probe: bool = False) -> dict[str, Any]:
        self._require_registry_ok()
        rows: list[dict[str, Any]] = []
        for device in self._registry.devices:
            row: dict[str, Any] = {
                "device_id": device.id,
                "name": device.name,
                "host": device.host,
                "port": self._port(device),
                "url": self._base_url(device),
            }
            if probe:
                try:
                    row["info"] = self._device_info(device)
                except RokuError as exc:
                    row["info"] = {
                        "device_id": device.id,
                        "name": device.name,
                        "reachable": False,
                        "error": str(exc),
                    }
            rows.append(row)
        out: dict[str, Any] = {"ok": True, "count": len(rows), "devices": rows}
        if self._registry.errors:
            out["invalid"] = list(self._registry.errors)
        return out

    def device_info(self, device_id: str) -> dict[str, Any]:
        return self._device_info(self._device(device_id))

    def _device_info(self, device: Device) -> dict[str, Any]:
        root = self._xml(device, "/query/device-info", "device-info")
        friendly = _xml_text(root, "friendly-device-name", 120) or _xml_text(
            root, "user-device-name", 120
        )
        return {
            "device_id": device.id,
            "name": device.name,
            "reachable": True,
            "friendly_name": friendly,
            "model_name": _xml_text(root, "model-name", 80),
            "model_number": _xml_text(root, "model-number", 40),
            "serial_number": _xml_text(root, "serial-number", 64),
            "software_version": _xml_text(root, "software-version", 40),
            "software_build": _xml_text(root, "software-build", 40),
            "power_mode": _xml_text(root, "power-mode", 40),
            "is_tv": _parse_bool_text(_xml_text(root, "is-tv", 16)),
            "network_type": _xml_text(root, "network-type", 40),
            "vendor_name": _xml_text(root, "vendor-name", 40),
            "supports_tv_power_control": _parse_bool_text(
                _xml_text(root, "supports-tv-power-control", 16)
            ),
            "supports_audio_volume_control": _parse_bool_text(
                _xml_text(root, "supports-audio-volume-control", 16)
            ),
        }

    def apps(self, device_id: str) -> dict[str, Any]:
        device = self._device(device_id)
        apps, skipped = self._fetch_apps(device)
        return {
            "ok": True,
            "device_id": device.id,
            "name": device.name,
            "count": len(apps),
            "apps": apps,
            "skipped": skipped,
        }

    def _fetch_apps(self, device: Device) -> tuple[list[dict[str, str]], int]:
        root = self._xml(device, "/query/apps", "apps")
        apps: list[dict[str, str]] = []
        skipped = 0
        for element in root.iter():
            if _local_name(element.tag) != "app":
                continue
            raw_id = (element.get("id") or "").strip()
            name = " ".join((element.text or "").split())[:80]
            if not raw_id or not name or not _valid_app_id(raw_id):
                skipped += 1
                continue
            version = (element.get("version") or "").strip()[:40]
            app_type = (element.get("type") or "").strip()[:40]
            apps.append({
                "id": raw_id,
                "name": name,
                "version": version,
                "type": app_type,
            })
        return apps, skipped

    # -- state-changing actions ----------------------------------------------

    def launch(
        self,
        device_id: str,
        *,
        app_id: Any = None,
        app_name: Any = None,
    ) -> dict[str, Any]:
        device = self._device(device_id)
        if app_id is not None and not isinstance(app_id, str):
            raise RokuError("app_id must be a string.", reason="invalid_args")
        if app_name is not None and not isinstance(app_name, str):
            raise RokuError("app_name must be a string.", reason="invalid_args")
        id_text = app_id.strip() if isinstance(app_id, str) else ""
        name_text = " ".join(app_name.split()) if isinstance(app_name, str) else ""
        if id_text and name_text:
            raise RokuError("provide app_id or app_name, not both.", reason="invalid_args")
        if not id_text and not name_text:
            raise RokuError("app_id or app_name is required.", reason="invalid_args")

        resolved_name: str | None = None
        if id_text:
            target_id = normalize_app_id(id_text)
        else:
            if len(name_text) > 120:
                raise RokuError(
                    "app_name is too long (max 120 characters).", reason="invalid_args"
                )
            apps, _skipped = self._fetch_apps(device)
            if not apps:
                raise RokuError(
                    f"{device.id}: no installed app named '{_one_line(name_text, 80)}'; "
                    "the device reported no installed apps.",
                    reason="app_not_found",
                    details={"suggestions": ""},
                )
            match = next(
                (app for app in apps if app["name"].casefold() == name_text.casefold()),
                None,
            )
            if match is None:
                suggestions = _suggest_apps(apps, name_text)
                suggestion_text = ", ".join(
                    f"{app['name']} ({app['id']})" for app in suggestions
                )
                detail = (
                    f" Similar apps: {suggestion_text}."
                    if suggestions
                    else " Use roku_apps to list installed apps."
                )
                raise RokuError(
                    f"{device.id}: no installed app named '{_one_line(name_text, 80)}'."
                    f"{detail}",
                    reason="app_not_found",
                    details={"suggestions": suggestion_text},
                )
            target_id = match["id"]
            resolved_name = match["name"]

        path = f"/launch/{urllib.parse.quote(target_id, safe='')}"
        try:
            self._fetch_raw(device, "POST", path)
        except RokuError as exc:
            if exc.reason == "not_found":
                raise RokuError(
                    f"{device.id}: Roku rejected launch of app '{target_id}' (HTTP 404); "
                    "the app id may not be installed. Check roku_apps for installed ids.",
                    reason="not_found",
                ) from None
            raise
        return {
            "ok": True,
            "device_id": device.id,
            "name": device.name,
            "action": "launch",
            "sent": True,
            "state_changing": True,
            "app_id": target_id,
            "app_name": resolved_name,
        }

    def key(self, device_id: str, key: Any) -> dict[str, Any]:
        device = self._device(device_id)
        canonical = normalize_key(key)
        self._fetch_raw(device, "POST", f"/keypress/{urllib.parse.quote(canonical, safe='')}")
        out: dict[str, Any] = {
            "ok": True,
            "device_id": device.id,
            "name": device.name,
            "action": "keypress",
            "sent": True,
            "state_changing": True,
            "key": canonical,
        }
        if canonical == "PowerOff":
            out["note"] = "PowerOff is disruptive: it turns the TV/display off."
        return out

    def search(
        self, device_id: str, query: Any, search_type: Any = "movie"
    ) -> dict[str, Any]:
        device = self._device(device_id)
        if not isinstance(query, str):
            raise RokuError("query must be a string.", reason="invalid_args")
        text = " ".join(query.split())
        if not text:
            raise RokuError("query is required.", reason="invalid_args")
        if len(text) > 200:
            raise RokuError("query is too long (max 200 characters).", reason="invalid_args")
        kind = normalize_search_type(search_type)
        params = urllib.parse.urlencode(
            {"title": text, "type": kind}, quote_via=urllib.parse.quote, safe=""
        )
        try:
            self._fetch_raw(device, "POST", f"/search?{params}")
        except RokuError as exc:
            if exc.reason == "not_found":
                raise RokuError(
                    f"{device.id}: Roku rejected search (HTTP 404/410); the ECP search "
                    "command was removed in Roku OS 12.0 and is unavailable on newer devices.",
                    reason="unsupported",
                ) from None
            raise
        return {
            "ok": True,
            "device_id": device.id,
            "name": device.name,
            "action": "search",
            "sent": True,
            "state_changing": True,
            "query": text,
            "search_type": kind,
            "note": _SEARCH_SUNSET_NOTE,
        }

    # -- XML and HTTP ---------------------------------------------------------

    def _xml(self, device: Device, path: str, expected: str) -> ET.Element:
        raw = self._fetch_raw(device, "GET", path)
        return _parse_xml(device, raw, expected)

    def _http_error(self, device: Device, code: int) -> RokuError:
        if code in (301, 302, 303, 307, 308):
            return RokuError(
                f"{device.id}: Roku answered with an HTTP redirect; redirects are refused.",
                reason="redirect",
            )
        if code == 401:
            return RokuError(
                f"{device.id}: Roku rejected the request (HTTP 401); Roku ECP has no "
                "authentication.",
                reason="blocked",
            )
        if code == 403:
            return RokuError(
                f"{device.id}: Roku rejected the request (HTTP 403). Check Settings > "
                "System > Advanced system settings > Control by mobile apps is Enabled "
                "for key presses; some Roku firmware also rejects hostname Host headers, "
                "so prefer a registry IPv4 address.",
                reason="blocked",
            )
        if code == 404:
            return RokuError(
                f"{device.id}: Roku returned HTTP 404 (endpoint or command not supported).",
                reason="not_found",
            )
        if code == 410:
            return RokuError(
                f"{device.id}: Roku returned HTTP 410 (command no longer available).",
                reason="not_found",
            )
        if code == 405:
            return RokuError(
                f"{device.id}: Roku returned HTTP 405 (method not allowed).", reason="http"
            )
        return RokuError(f"{device.id}: Roku returned HTTP {code}.", reason="http")

    def _fetch_raw(self, device: Device, method: str, path: str) -> bytes:
        base_url = self._base_url(device)
        url = base_url + path
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/xml, application/xml;q=0.9, */*;q=0.1",
        }
        data = b"" if method == "POST" else None
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        timeout = self._timeout
        try:
            if self._fetcher is not None:
                response = self._fetcher(request, timeout)
            else:
                response = _default_fetch(request, timeout)
        except RokuError:
            raise
        except urllib.error.HTTPError as exc:
            raise self._http_error(device, int(exc.code)) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            detail = _net_detail(exc)
            reason = "timeout" if detail == "timed out" else "unreachable"
            raise RokuError(
                f"{device.id}: could not reach Roku ({detail}).", reason=reason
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
            raise RokuError(f"{device.id}: unexpected response body type.", reason="protocol")
        if len(raw) > MAX_BODY_BYTES:
            raise RokuError(
                f"{device.id}: Roku response exceeds {MAX_BODY_BYTES} bytes.",
                reason="protocol",
            )
        return bytes(raw)


def _parse_xml(device: Device, raw: Any, expected: str) -> ET.Element:
    if isinstance(raw, str):
        data = raw.encode("utf-8")
    elif isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    else:
        raise RokuError(f"{device.id}: unexpected response body type.", reason="protocol")
    data = data.strip()
    if not data:
        raise RokuError(f"{device.id}: Roku returned an empty response.", reason="protocol")
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise RokuError(
            f"{device.id}: Roku XML contained a DOCTYPE or ENTITY declaration; refused.",
            reason="protocol",
        )
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError):
        raise RokuError(f"{device.id}: Roku returned malformed XML.", reason="protocol") from None
    if _local_name(root.tag) != expected:
        raise RokuError(
            f"{device.id}: unexpected Roku XML response (expected <{expected}>).",
            reason="protocol",
        )
    return root
