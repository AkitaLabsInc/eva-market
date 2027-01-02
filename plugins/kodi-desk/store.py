"""Registry-only control of local Kodi media centers over JSON-RPC 2.0 / HTTP.

Safety model
------------
* Tools address Kodi devices by ``device_id`` only; no host, URL or path ever
  comes from tool arguments.
* A device host is accepted only if it is a private/local IPv4 literal
  (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 127.0.0.0/8, 169.254.0.0/16) or a
  ``.local`` / ``.localhost`` / ``localhost`` hostname. Public IPs, arbitrary
  hostnames, IPv6 literals and URL-shaped strings are rejected while parsing the
  registry. There is no override setting.
* HTTP redirects are refused, response bodies are capped at 512 KiB, and every
  request uses the configured timeout (1-30 s, default 10). Credentials come
  from the registry only (optional HTTP Basic auth) and never appear in results
  or error messages.
* Standard library only (urllib + json); no telemetry, no subprocesses, no
  files. The urllib opener ignores environment proxies so LAN traffic goes
  directly to the registered host.

Kodi JSON-RPC API (checked against public documentation on 2027-01-02)
---------------------------------------------------------------------
Docs: https://kodi.wiki/view/JSON-RPC_API (v13.5/Omega pages fetched raw) and
the upstream schema (xbmc/xbmc: xbmc/interfaces/json-rpc/schema/methods.json
and types.json).

* HTTP transport: ``POST http://<host>:8080/jsonrpc`` with a JSON-RPC 2.0 body
  (``jsonrpc``, ``method``, ``params``, ``id``). Kodi's web server is disabled
  by default and must be enabled via Settings > Services > Control > "Allow
  remote control via HTTP" (default port 8080); optional username/password use
  HTTP Basic authentication.
* ``JSONRPC.Ping`` -> ``"pong"``.
* ``Application.GetProperties`` with properties ``volume``, ``muted``, ``name``,
  ``version``; ``Application.SetVolume`` takes an integer 0-100 (or
  increment/decrement) and returns the new integer volume; ``Application.SetMute``
  takes a boolean or ``"toggle"`` and returns the new mute state.
* ``Player.GetActivePlayers`` -> ``[{playerid, type, playertype}]`` (type is
  video/audio/picture); ``Player.GetItem`` -> ``{item: {...}}`` for the requested
  properties; ``Player.PlayPause`` takes ``play`` (bool or ``"toggle"``) and
  returns the player speed (0 paused, 1 playing); ``Player.Stop`` returns
  ``"OK"``.
* Next/previous use ``Player.GoTo`` with ``to: "next"|"previous"`` (returns
  ``"OK"``). The JSON-RPC API has no ``Player.GoNext`` / ``Player.GoPrevious``.
* ``Player.Open`` with ``item: {"movieid"|"episodeid"|"songid"|"albumid": id}``
  returns ``"OK"``.
* Library search uses ``VideoLibrary.GetMovies``, ``VideoLibrary.GetTVShows``,
  ``VideoLibrary.GetEpisodes``, ``AudioLibrary.GetSongs`` and
  ``AudioLibrary.GetAlbums`` with a ``List.Filter`` rule
  ``{"field": ..., "operator": "contains", "value": ...}`` (or an ``or`` group),
  ``properties`` and ``limits {start, end}`` (end is exclusive in Kodi's
  handler). Verified filter fields: movies ``title``; episodes ``tvshow`` and
  ``title``; songs ``title``/``artist``/``album``; albums ``album``/``artist``.
"""
from __future__ import annotations

import base64
import errno
import ipaddress
import json
import math
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

USER_AGENT = "EvaKodiDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 512 * 1024
MAX_DEVICES = 64
DEFAULT_PORT = 8080
DEFAULT_TIMEOUT_SECONDS = 10
JSONRPC_PATH = "/jsonrpc"
VOLUME_STEP = 5
MAX_SEARCH_LIMIT = 25
DEFAULT_SEARCH_LIMIT = 10
MAX_QUERY_CHARS = 200

PRIVATE_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
)

CONTROL_ACTIONS: tuple[str, ...] = (
    "play",
    "pause",
    "toggle",
    "stop",
    "next",
    "previous",
    "volume_up",
    "volume_down",
    "mute",
    "set_volume",
)
SEARCH_LIBRARIES: tuple[str, ...] = ("all", "movies", "tvshows", "music")
PLAY_MEDIA_TYPES: tuple[str, ...] = ("movie", "episode", "song", "album")
PLAY_ID_KEYS: dict[str, str] = {
    "movie": "movieid",
    "episode": "episodeid",
    "song": "songid",
    "album": "albumid",
}
PLAY_LIBRARY: dict[str, str] = {
    "movie": "movies",
    "episode": "tvshows",
    "song": "music",
    "album": "music",
}

PLAYER_ITEM_PROPERTIES: list[str] = [
    "title",
    "showtitle",
    "artist",
    "album",
    "duration",
    "thumbnail",
    "file",
]
MOVIE_PROPERTIES: list[str] = ["title", "year", "rating"]
EPISODE_PROPERTIES: list[str] = ["title", "showtitle", "season", "episode", "rating"]
SONG_PROPERTIES: list[str] = ["title", "artist", "album", "year", "rating"]
ALBUM_PROPERTIES: list[str] = ["title", "artist", "year", "rating"]

DEFAULTS: dict[str, Any] = {
    "devices": "[]",
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

_KODI_HTTP_NOTE = (
    "Kodi's web server is disabled by default. Enable Settings > Services > "
    "Control > Allow remote control via HTTP (default port 8080); optionally set "
    "Require authentication with a username and password. JSON-RPC is served at "
    "/jsonrpc. Never expose the Kodi web server port to the internet."
)
_PLAYBACK_NOTE = (
    "next/previous use Player.GoTo with to='next'|'previous'; Kodi's JSON-RPC "
    "API has no Player.GoNext or Player.GoPrevious methods."
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HOST_RULE = (
    "device host must be a private/local IPv4 address (10.0.0.0/8, 172.16.0.0/12, "
    "192.168.0.0/16, 127.0.0.0/8, 169.254.0.0/16) or a .local/.localhost hostname."
)
_REDIRECT_CODES = (301, 302, 303, 307, 308)

Fetcher = Callable[[urllib.request.Request, float], Any]


class KodiError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError or CLI error."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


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


def _text_or_none(value: Any, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:limit] or None


def _int_or_none(
    value: Any, *, minimum: int | None = None, maximum: int | None = None
) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        num = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        num = int(value)
    elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
        try:
            num = int(value.strip())
        except ValueError:
            return None
    else:
        return None
    if minimum is not None and num < minimum:
        return None
    if maximum is not None and num > maximum:
        return None
    return num


def _rating_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(num) or not 0 <= num <= 10:
        return None
    return round(num, 2)


def _artist_text(value: Any) -> str | None:
    if isinstance(value, str):
        return _text_or_none(value, 200)
    if isinstance(value, (list, tuple)):
        parts: list[str] = []
        for entry in value:
            text = _text_or_none(entry, 120) if isinstance(entry, str) else None
            if text:
                parts.append(text)
            if len(parts) >= 5:
                break
        if parts:
            return ", ".join(parts)[:200]
    return None


def _format_version(value: Any) -> str | None:
    if isinstance(value, str):
        return _text_or_none(value, 40)
    if not isinstance(value, dict):
        return None
    major = value.get("major")
    minor = value.get("minor")
    if isinstance(major, bool) or not isinstance(major, int):
        return None
    if isinstance(minor, bool) or not isinstance(minor, int):
        return None
    return f"{major}.{minor}"


# -- host guard ---------------------------------------------------------------


def validate_host(host: Any) -> str:
    """Return the normalized host when it is private/local, else raise KodiError.

    Accepted: IPv4 literals in the private/link-local/loopback networks listed in
    ``PRIVATE_NETWORKS``, ``localhost``, ``*.localhost`` and ``*.local`` names with
    plain DNS labels. Everything else (public IPs, IPv6, URL-shaped strings,
    decimal/hex IP encodings, other hostnames) is refused.
    """
    if not isinstance(host, str):
        raise KodiError(_HOST_RULE, reason="unsafe_host")
    raw = host.strip()
    if not raw or len(raw) > 253:
        raise KodiError(_HOST_RULE, reason="unsafe_host")
    candidate = raw.rstrip(".").lower()
    if not candidate:
        raise KodiError(_HOST_RULE, reason="unsafe_host")
    if ":" in candidate:
        raise KodiError(
            "IPv6 and host:port forms are not accepted as a device host; enter a bare "
            "private IPv4 address or .local/.localhost hostname.",
            reason="unsafe_host",
        )
    if any(ch in candidate for ch in "/\\?#@%[] \t\r\n,"):
        raise KodiError(_HOST_RULE, reason="unsafe_host")
    try:
        ip = ipaddress.IPv4Address(candidate)
    except ValueError:
        ip = None
    if ip is not None:
        if any(ip in network for network in PRIVATE_NETWORKS):
            return str(ip)
        raise KodiError(
            f"device host {ip} is not in a private/local range. {_HOST_RULE}",
            reason="unsafe_host",
        )
    if candidate == "localhost":
        return candidate
    if candidate.endswith(".localhost") or candidate.endswith(".local"):
        labels = candidate.split(".")
        if len(labels) >= 2 and all(_LABEL_RE.fullmatch(label) for label in labels):
            return candidate
    raise KodiError(_HOST_RULE, reason="unsafe_host")


# -- registry -----------------------------------------------------------------


@dataclass(frozen=True)
class Device:
    id: str
    host: str
    port: int | None
    name: str
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)

    @property
    def has_credentials(self) -> bool:
        return bool(self.username or self.password)


@dataclass
class Registry:
    devices: list[Device] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    config_error: str | None = None


def _parse_port(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise KodiError("device port must be an integer between 1 and 65535.", reason="config")
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and value.strip().isdigit():
        port = int(value.strip())
    else:
        raise KodiError("device port must be an integer between 1 and 65535.", reason="config")
    if not (1 <= port <= 65535):
        raise KodiError("device port must be an integer between 1 and 65535.", reason="config")
    return port


def _parse_credential(value: Any, field_name: str, *, strip: bool) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise KodiError(f"device {field_name} must be a string.", reason="config")
    if len(value) > 256:
        raise KodiError(f"device {field_name} is too long (max 256 characters).", reason="config")
    return value.strip() if strip else value


def _parse_device(item: Any) -> Device:
    if not isinstance(item, dict):
        raise KodiError("device entry must be a JSON object.", reason="config")
    raw_id = item.get("id")
    if not isinstance(raw_id, str) or not _ID_RE.fullmatch(raw_id.strip()):
        raise KodiError(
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
        raise KodiError("device name must be a string.", reason="config")
    username = _parse_credential(item.get("username"), "username", strip=True)
    password = _parse_credential(item.get("password"), "password", strip=False)
    return Device(
        id=device_id,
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
                "devices setting is not valid JSON; expected a JSON array of Kodi entries."
            )
            return registry
    if not isinstance(items, list):
        registry.config_error = "devices setting must be a JSON array of Kodi entries."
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
        except KodiError as exc:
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


def _normalize_search_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise KodiError("limit must be an integer between 1 and 25.", reason="invalid_args")
    if limit < 1:
        raise KodiError("limit must be between 1 and 25.", reason="invalid_args")
    return min(limit, MAX_SEARCH_LIMIT)


def _normalize_library(library: Any) -> str:
    if library is None:
        return "all"
    if not isinstance(library, str):
        raise KodiError(
            f"library must be one of: {', '.join(SEARCH_LIBRARIES)}.", reason="invalid_args"
        )
    text = library.strip().lower()
    if not text:
        return "all"
    if text in SEARCH_LIBRARIES:
        return text
    raise KodiError(
        f"Unsupported library '{_one_line(library, 40)}'. "
        f"Allowed libraries: {', '.join(SEARCH_LIBRARIES)}.",
        reason="invalid_args",
    )


def _require_query(query: Any) -> str:
    if not isinstance(query, str):
        raise KodiError("query must be a string.", reason="invalid_args")
    text = " ".join(query.split())
    if not text:
        raise KodiError("query is required.", reason="invalid_args")
    if len(text) > MAX_QUERY_CHARS:
        raise KodiError(
            f"query is too long (max {MAX_QUERY_CHARS} characters).", reason="invalid_args"
        )
    return text


def _require_volume(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise KodiError(
            "volume must be an integer from 0 to 100 for action set_volume.",
            reason="invalid_args",
        )
    return value


def _expect_ok(device: Device, result: Any, method: str) -> None:
    if not isinstance(result, str) or result.strip().upper() != "OK":
        raise KodiError(
            f"{device.id}: Kodi returned an unexpected {method} result.", reason="protocol"
        )


def _normalize_movie(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    kodi_id = item.get("movieid")
    if isinstance(kodi_id, bool) or not isinstance(kodi_id, int) or kodi_id < 1:
        return None
    title = _text_or_none(item.get("title"), 200) or _text_or_none(item.get("label"), 200)
    if not title:
        return None
    row: dict[str, Any] = {"media": "movie", "title": title}
    year = _int_or_none(item.get("year"), minimum=0, maximum=9999)
    if year is not None:
        row["year"] = year
    rating = _rating_or_none(item.get("rating"))
    if rating is not None:
        row["rating"] = rating
    row["kodi_id"] = kodi_id
    return row


def _normalize_episode(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    kodi_id = item.get("episodeid")
    if isinstance(kodi_id, bool) or not isinstance(kodi_id, int) or kodi_id < 1:
        return None
    title = _text_or_none(item.get("title"), 200) or _text_or_none(item.get("label"), 200)
    if not title:
        return None
    row: dict[str, Any] = {"media": "episode", "title": title}
    showtitle = _text_or_none(item.get("showtitle"), 200)
    if showtitle:
        row["showtitle"] = showtitle
    season = _int_or_none(item.get("season"), minimum=0, maximum=9999)
    if season is not None:
        row["season"] = season
    episode = _int_or_none(item.get("episode"), minimum=0, maximum=9999)
    if episode is not None:
        row["episode"] = episode
    rating = _rating_or_none(item.get("rating"))
    if rating is not None:
        row["rating"] = rating
    row["kodi_id"] = kodi_id
    return row


def _normalize_song(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    kodi_id = item.get("songid")
    if isinstance(kodi_id, bool) or not isinstance(kodi_id, int) or kodi_id < 1:
        return None
    title = _text_or_none(item.get("title"), 200) or _text_or_none(item.get("label"), 200)
    if not title:
        return None
    row: dict[str, Any] = {"media": "song", "title": title}
    artist = _artist_text(item.get("artist"))
    if artist:
        row["artist"] = artist
    album = _text_or_none(item.get("album"), 200)
    if album:
        row["album"] = album
    year = _int_or_none(item.get("year"), minimum=0, maximum=9999)
    if year is not None:
        row["year"] = year
    rating = _rating_or_none(item.get("rating"))
    if rating is not None:
        row["rating"] = rating
    row["kodi_id"] = kodi_id
    return row


def _normalize_album(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    kodi_id = item.get("albumid")
    if isinstance(kodi_id, bool) or not isinstance(kodi_id, int) or kodi_id < 1:
        return None
    title = _text_or_none(item.get("title"), 200) or _text_or_none(item.get("label"), 200)
    if not title:
        return None
    row: dict[str, Any] = {"media": "album", "title": title}
    artist = _artist_text(item.get("artist"))
    if artist:
        row["artist"] = artist
    year = _int_or_none(item.get("year"), minimum=0, maximum=9999)
    if year is not None:
        row["year"] = year
    rating = _rating_or_none(item.get("rating"))
    if rating is not None:
        row["rating"] = rating
    row["kodi_id"] = kodi_id
    return row


def _interleave(groups: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    index = 0
    while True:
        added = False
        for group in groups:
            if index < len(group):
                out.append(group[index])
                added = True
        if not added:
            break
        index += 1
    return out


# -- transport ----------------------------------------------------------------


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so a LAN device cannot bounce a request elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise urllib.error.HTTPError(
            req.full_url, code, "redirects are refused", headers, fp
        )


def _build_opener() -> urllib.request.OpenerDirector:
    # ProxyHandler({}) makes build_opener skip the default environment-proxy
    # handler, so LAN requests go directly to the registered host.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())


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


class KodiStore:
    """Settings, registry and JSON-RPC HTTP client for the kodi-desk plugin."""

    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()
        self._timeout = float(self._settings["request_timeout_seconds"])
        self._registry = parse_registry(self._settings.get("devices"))
        self._request_id = 0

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
            raise KodiError(self._registry.config_error, reason="config")

    def _device(self, device_id: Any) -> Device:
        self._require_registry_ok()
        wanted = device_id.strip() if isinstance(device_id, str) else ""
        if not wanted:
            raise KodiError("device_id is required.", reason="invalid_args")
        for device in self._registry.devices:
            if device.id == wanted:
                return device
        known = ", ".join(device.id for device in self._registry.devices) or "none"
        raise KodiError(
            f"Unknown device '{_one_line(wanted)}'. Configured devices: {known}.",
            reason="unknown_device",
        )

    def _port(self, device: Device) -> int:
        return device.port if device.port is not None else DEFAULT_PORT

    def _base_url(self, device: Device) -> str:
        return f"http://{device.host}:{self._port(device)}"

    def _endpoint(self, device: Device) -> str:
        return self._base_url(device) + JSONRPC_PATH

    # -- public read-only views ----------------------------------------------

    def status(self) -> dict[str, Any]:
        devices = self._registry.devices
        out: dict[str, Any] = {
            "ok": True,
            "plugin": "kodi-desk",
            "device_count": len(devices),
            "device_ids": [device.id for device in devices],
            "devices": [
                {"device_id": device.id, "name": device.name} for device in devices
            ],
            "invalid_count": len(self._registry.errors),
            "config_errors": list(self._registry.errors),
            "settings": {
                "request_timeout_seconds": self._settings["request_timeout_seconds"],
                "default_port": DEFAULT_PORT,
                "jsonrpc_path": JSONRPC_PATH,
            },
            "policy": {
                "registry_only": True,
                "hosts_from_tools": False,
                "allowed_networks": [str(network) for network in PRIVATE_NETWORKS],
                "allowed_hostnames": [".local", ".localhost", "localhost"],
                "transport": (
                    "http on private/local LAN only (Kodi web server; optional HTTP Basic auth)"
                ),
                "redirects": "refused",
                "response_cap_bytes": MAX_BODY_BYTES,
                "credentials": (
                    "registry only (optional HTTP Basic auth); never echoed in results or errors"
                ),
                "state_changes": (
                    "explicit kodi_control / kodi_play calls only; "
                    "no hooks, polling or automatic actions"
                ),
            },
            "kodi": {
                "default_port": DEFAULT_PORT,
                "jsonrpc_path": JSONRPC_PATH,
                "http_control": _KODI_HTTP_NOTE,
                "auth": (
                    "optional HTTP Basic auth from the registry username/password "
                    "(Kodi web server 'Require authentication')"
                ),
                "playback_note": _PLAYBACK_NOTE,
                "control_actions": list(CONTROL_ACTIONS),
                "search_libraries": list(SEARCH_LIBRARIES),
                "play_media_types": list(PLAY_MEDIA_TYPES),
                "volume_step": VOLUME_STEP,
                "max_search_limit": MAX_SEARCH_LIMIT,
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
                "url": self._endpoint(device),
                "has_credentials": device.has_credentials,
            }
            if probe:
                try:
                    pong = self._ping(device)
                    row["probe"] = {
                        "device_id": device.id,
                        "name": device.name,
                        "reachable": True,
                        "pong": pong,
                    }
                except KodiError as exc:
                    row["probe"] = {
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

    def now_playing(self, device_id: str) -> dict[str, Any]:
        device = self._device(device_id)
        return self._now_playing(device)

    def _now_playing(self, device: Device) -> dict[str, Any]:
        props = self._application_properties(device)
        players, skipped = self._active_players(device)
        rows: list[dict[str, Any]] = []
        for player in players:
            rows.append({
                "playerid": player["playerid"],
                "type": player["type"],
                "item": self._player_item(device, player["playerid"]),
            })
        return {
            "ok": True,
            "device_id": device.id,
            "name": device.name,
            "volume": props["volume"],
            "muted": props["muted"],
            "kodi_name": props["name"],
            "kodi_version": props["version"],
            "active": bool(rows),
            "player_count": len(rows),
            "players": rows,
            "skipped": skipped,
        }

    # -- JSON-RPC reads -------------------------------------------------------

    def _ping(self, device: Device) -> str:
        result = self._rpc(device, "JSONRPC.Ping")
        if not isinstance(result, str) or result.strip().lower() != "pong":
            raise KodiError(
                f"{device.id}: Kodi answered JSONRPC.Ping with an unexpected result.",
                reason="protocol",
            )
        return "pong"

    def _application_properties(self, device: Device) -> dict[str, Any]:
        raw = self._rpc(
            device,
            "Application.GetProperties",
            {"properties": ["volume", "muted", "name", "version"]},
        )
        if not isinstance(raw, dict):
            raise KodiError(
                f"{device.id}: Kodi returned an unexpected Application.GetProperties result.",
                reason="protocol",
            )
        volume = raw.get("volume")
        if isinstance(volume, bool) or not isinstance(volume, int) or not 0 <= volume <= 100:
            raise KodiError(
                f"{device.id}: Kodi Application.GetProperties did not include a valid volume.",
                reason="protocol",
            )
        muted = raw.get("muted")
        if not isinstance(muted, bool):
            raise KodiError(
                f"{device.id}: Kodi Application.GetProperties did not include a valid muted flag.",
                reason="protocol",
            )
        return {
            "volume": volume,
            "muted": muted,
            "name": _text_or_none(raw.get("name"), 80),
            "version": _format_version(raw.get("version")),
        }

    def _active_players(self, device: Device) -> tuple[list[dict[str, Any]], int]:
        raw = self._rpc(device, "Player.GetActivePlayers")
        if not isinstance(raw, list):
            raise KodiError(
                f"{device.id}: Kodi returned an unexpected Player.GetActivePlayers result.",
                reason="protocol",
            )
        players: list[dict[str, Any]] = []
        skipped = 0
        for entry in raw:
            if not isinstance(entry, dict):
                skipped += 1
                continue
            playerid = entry.get("playerid")
            player_type = entry.get("type")
            if (
                isinstance(playerid, bool)
                or not isinstance(playerid, int)
                or not isinstance(player_type, str)
                or not player_type.strip()
            ):
                skipped += 1
                continue
            players.append({"playerid": playerid, "type": _one_line(player_type, 20)})
        return players, skipped

    def _player_item(self, device: Device, playerid: int) -> dict[str, Any]:
        raw = self._rpc(
            device,
            "Player.GetItem",
            {"playerid": playerid, "properties": list(PLAYER_ITEM_PROPERTIES)},
        )
        if not isinstance(raw, dict) or not isinstance(raw.get("item"), dict):
            raise KodiError(
                f"{device.id}: Kodi returned an unexpected Player.GetItem result.",
                reason="protocol",
            )
        item = raw["item"]
        artists: list[str] = []
        raw_artist = item.get("artist")
        if isinstance(raw_artist, str):
            text = _text_or_none(raw_artist, 120)
            if text:
                artists.append(text)
        elif isinstance(raw_artist, list):
            for entry in raw_artist[:10]:
                text = _text_or_none(entry, 120) if isinstance(entry, str) else None
                if text:
                    artists.append(text)
        return {
            "title": _text_or_none(item.get("title"), 200)
            or _text_or_none(item.get("label"), 200),
            "showtitle": _text_or_none(item.get("showtitle"), 200),
            "artist": artists,
            "album": _text_or_none(item.get("album"), 200),
            "duration": _int_or_none(item.get("duration"), minimum=0),
            "thumbnail": _text_or_none(item.get("thumbnail"), 500),
            "file": _text_or_none(item.get("file"), 500),
        }

    # -- playback and volume control -----------------------------------------

    def _pick_player(self, device: Device, players: list[dict[str, Any]]) -> dict[str, Any]:
        if not players:
            raise KodiError(
                f"{device.id}: Kodi has no active player; start playback first "
                "(kodi_play or in Kodi itself).",
                reason="no_player",
            )
        for wanted in ("video", "audio", "picture"):
            for player in players:
                if player["type"] == wanted:
                    return player
        return players[0]

    def control(self, device_id: str, action: Any, volume: Any = None) -> dict[str, Any]:
        device = self._device(device_id)
        if not isinstance(action, str) or not action.strip():
            raise KodiError(
                f"action is required. Allowed actions: {', '.join(CONTROL_ACTIONS)}.",
                reason="invalid_args",
            )
        act = "_".join(action.strip().lower().replace("-", " ").split())
        if act not in CONTROL_ACTIONS:
            raise KodiError(
                f"Unsupported control action '{_one_line(action, 40)}'. "
                f"Allowed actions: {', '.join(CONTROL_ACTIONS)}.",
                reason="invalid_action",
            )
        value: int | None = None
        if act == "set_volume":
            value = _require_volume(volume)
        elif volume is not None:
            raise KodiError(
                "volume is only valid with action 'set_volume'.", reason="invalid_args"
            )

        requested: dict[str, Any]
        playing: bool | None = None
        result: Any
        if act in ("play", "pause", "toggle", "stop", "next", "previous"):
            players, _skipped = self._active_players(device)
            player = self._pick_player(device, players)
            playerid = player["playerid"]
            if act in ("play", "pause", "toggle"):
                play_value: bool | str = (
                    True if act == "play" else False if act == "pause" else "toggle"
                )
                raw = self._rpc(
                    device, "Player.PlayPause", {"playerid": playerid, "play": play_value}
                )
                if (
                    isinstance(raw, bool)
                    or not isinstance(raw, (int, float))
                    or not math.isfinite(float(raw))
                ):
                    raise KodiError(
                        f"{device.id}: Kodi returned an unexpected Player.PlayPause result.",
                        reason="protocol",
                    )
                requested = {"playerid": playerid, "play": play_value}
                result = raw
                playing = float(raw) > 0
            elif act == "stop":
                raw = self._rpc(device, "Player.Stop", {"playerid": playerid})
                _expect_ok(device, raw, "Player.Stop")
                requested = {"playerid": playerid}
                result = "OK"
            else:
                raw = self._rpc(device, "Player.GoTo", {"playerid": playerid, "to": act})
                _expect_ok(device, raw, "Player.GoTo")
                requested = {"playerid": playerid, "to": act}
                result = "OK"
        elif act in ("volume_up", "volume_down"):
            props = self._application_properties(device)
            delta = VOLUME_STEP if act == "volume_up" else -VOLUME_STEP
            target = max(0, min(100, props["volume"] + delta))
            raw = self._rpc(device, "Application.SetVolume", {"volume": target})
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise KodiError(
                    f"{device.id}: Kodi returned an unexpected Application.SetVolume result.",
                    reason="protocol",
                )
            requested = {"volume": target}
            result = raw
        elif act == "mute":
            raw = self._rpc(device, "Application.SetMute", {"mute": "toggle"})
            if not isinstance(raw, bool):
                raise KodiError(
                    f"{device.id}: Kodi returned an unexpected Application.SetMute result.",
                    reason="protocol",
                )
            requested = {"mute": "toggle"}
            result = raw
        else:  # set_volume
            raw = self._rpc(device, "Application.SetVolume", {"volume": value})
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise KodiError(
                    f"{device.id}: Kodi returned an unexpected Application.SetVolume result.",
                    reason="protocol",
                )
            requested = {"volume": value}
            result = raw

        out: dict[str, Any] = {
            "ok": True,
            "device_id": device.id,
            "name": device.name,
            "action": act,
            "requested": requested,
            "sent": True,
            "state_changing": True,
            "result": result,
        }
        if playing is not None:
            out["playing"] = playing
        state: dict[str, Any] | None = None
        warning: str | None = None
        try:
            state = self._now_playing(device)
        except KodiError as exc:
            warning = str(exc)
        out["state"] = state
        if warning:
            out["warning"] = warning
        return out

    # -- library search -------------------------------------------------------

    def _library_call(
        self, device: Device, method: str, result_key: str, params: dict[str, Any]
    ) -> tuple[list[Any], int]:
        result = self._rpc(device, method, params)
        if not isinstance(result, dict):
            raise KodiError(
                f"{device.id}: Kodi returned an unexpected {method} result.", reason="protocol"
            )
        items = result.get(result_key, [])
        if items is None:
            items = []
        if not isinstance(items, list):
            raise KodiError(
                f"{device.id}: Kodi returned an unexpected {method} result list.",
                reason="protocol",
            )
        total: int | None = None
        limits = result.get("limits")
        if isinstance(limits, dict):
            raw_total = limits.get("total")
            if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total >= 0:
                total = raw_total
        return items, (total if total is not None else len(items))

    def _search_movies(
        self, device: Device, query: str, limit: int
    ) -> tuple[list[dict[str, Any]], int, int]:
        items, total = self._library_call(
            device,
            "VideoLibrary.GetMovies",
            "movies",
            {
                "properties": list(MOVIE_PROPERTIES),
                "limits": {"start": 0, "end": limit},
                "filter": {"field": "title", "operator": "contains", "value": query},
            },
        )
        results: list[dict[str, Any]] = []
        skipped = 0
        for item in items:
            row = _normalize_movie(item)
            if row is None:
                skipped += 1
            else:
                results.append(row)
        return results[:limit], total, skipped

    def _search_episodes(
        self, device: Device, query: str, limit: int
    ) -> tuple[list[dict[str, Any]], int, int]:
        items, total = self._library_call(
            device,
            "VideoLibrary.GetEpisodes",
            "episodes",
            {
                "properties": list(EPISODE_PROPERTIES),
                "limits": {"start": 0, "end": limit},
                "filter": {
                    "or": [
                        {"field": "tvshow", "operator": "contains", "value": query},
                        {"field": "title", "operator": "contains", "value": query},
                    ]
                },
            },
        )
        results: list[dict[str, Any]] = []
        skipped = 0
        for item in items:
            row = _normalize_episode(item)
            if row is None:
                skipped += 1
            else:
                results.append(row)
        return results[:limit], total, skipped

    def _search_songs(
        self, device: Device, query: str, limit: int
    ) -> tuple[list[dict[str, Any]], int, int]:
        items, total = self._library_call(
            device,
            "AudioLibrary.GetSongs",
            "songs",
            {
                "properties": list(SONG_PROPERTIES),
                "limits": {"start": 0, "end": limit},
                "filter": {
                    "or": [
                        {"field": "title", "operator": "contains", "value": query},
                        {"field": "artist", "operator": "contains", "value": query},
                        {"field": "album", "operator": "contains", "value": query},
                    ]
                },
            },
        )
        results: list[dict[str, Any]] = []
        skipped = 0
        for item in items:
            row = _normalize_song(item)
            if row is None:
                skipped += 1
            else:
                results.append(row)
        return results[:limit], total, skipped

    def _search_albums(
        self, device: Device, query: str, limit: int
    ) -> tuple[list[dict[str, Any]], int, int]:
        items, total = self._library_call(
            device,
            "AudioLibrary.GetAlbums",
            "albums",
            {
                "properties": list(ALBUM_PROPERTIES),
                "limits": {"start": 0, "end": limit},
                "filter": {
                    "or": [
                        {"field": "album", "operator": "contains", "value": query},
                        {"field": "artist", "operator": "contains", "value": query},
                    ]
                },
            },
        )
        results: list[dict[str, Any]] = []
        skipped = 0
        for item in items:
            row = _normalize_album(item)
            if row is None:
                skipped += 1
            else:
                results.append(row)
        return results[:limit], total, skipped

    def search(
        self,
        device_id: str,
        query: Any,
        library: Any = "all",
        limit: Any = DEFAULT_SEARCH_LIMIT,
    ) -> dict[str, Any]:
        device = self._device(device_id)
        text = _require_query(query)
        lib = _normalize_library(library)
        cap = _normalize_search_limit(limit)

        groups: dict[str, list[dict[str, Any]]] = {}
        total = 0
        skipped = 0
        if lib in ("movies", "all"):
            rows, found_total, row_skipped = self._search_movies(device, text, cap)
            groups["movies"] = rows
            total += found_total
            skipped += row_skipped
        if lib in ("tvshows", "all"):
            rows, found_total, row_skipped = self._search_episodes(device, text, cap)
            groups["episodes"] = rows
            total += found_total
            skipped += row_skipped
        if lib in ("music", "all"):
            rows, found_total, row_skipped = self._search_songs(device, text, cap)
            groups["songs"] = rows
            total += found_total
            skipped += row_skipped
            rows, found_total, row_skipped = self._search_albums(device, text, cap)
            groups["albums"] = rows
            total += found_total
            skipped += row_skipped

        order = {
            "movies": ("movies",),
            "tvshows": ("episodes",),
            "music": ("songs", "albums"),
            "all": ("movies", "episodes", "songs", "albums"),
        }[lib]
        results = _interleave([groups[key] for key in order if key in groups])[:cap]
        return {
            "ok": True,
            "device_id": device.id,
            "name": device.name,
            "query": text,
            "library": lib,
            "limit": cap,
            "count": len(results),
            "total": total,
            "results": results,
            "skipped": skipped,
        }

    # -- playback start -------------------------------------------------------

    def play(
        self,
        device_id: str,
        media_type: Any,
        *,
        item_id: Any = None,
        query: Any = None,
    ) -> dict[str, Any]:
        device = self._device(device_id)
        if not isinstance(media_type, str) or not media_type.strip():
            raise KodiError(
                f"media_type is required. Allowed types: {', '.join(PLAY_MEDIA_TYPES)}.",
                reason="invalid_args",
            )
        kind = media_type.strip().lower()
        if kind not in PLAY_MEDIA_TYPES:
            raise KodiError(
                f"Unsupported media_type '{_one_line(media_type, 40)}'. "
                f"Allowed types: {', '.join(PLAY_MEDIA_TYPES)}.",
                reason="invalid_args",
            )
        has_id = item_id is not None
        has_query = query is not None
        if has_id and has_query:
            raise KodiError("provide item_id or query, not both.", reason="invalid_args")
        if not has_id and not has_query:
            raise KodiError("item_id or query is required.", reason="invalid_args")

        resolved_title: str | None = None
        text: str | None = None
        if has_query:
            if not isinstance(query, str):
                raise KodiError("query must be a string.", reason="invalid_args")
            text = _require_query(query)
            found = self.search(
                device_id, text, library=PLAY_LIBRARY[kind], limit=MAX_SEARCH_LIMIT
            )
            matches = [row for row in found["results"] if row.get("media") == kind]
            if not matches:
                suggestions = ", ".join(
                    f"{row['title']} ({row['media']})" for row in found["results"][:5]
                )
                extra = f" Other matches: {suggestions}." if suggestions else ""
                raise KodiError(
                    f"{device.id}: no {kind} matching '{_one_line(text, 80)}' in the Kodi "
                    f"library.{extra} Use kodi_search to inspect the library.",
                    reason="not_found",
                )
            exact = [row for row in matches if row["title"].casefold() == text.casefold()]
            if exact:
                chosen = exact[0]
            elif len(matches) == 1:
                chosen = matches[0]
            else:
                candidates = ", ".join(
                    f"{row['title']} (id {row['kodi_id']})" for row in matches[:5]
                )
                raise KodiError(
                    f"{device.id}: multiple {kind} titles match '{_one_line(text, 80)}': "
                    f"{candidates}. Pass item_id from kodi_search.",
                    reason="ambiguous",
                )
            target_id = chosen["kodi_id"]
            resolved_title = chosen["title"]
        else:
            if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id < 1:
                raise KodiError(
                    "item_id must be a positive integer library id from kodi_search.",
                    reason="invalid_args",
                )
            target_id = item_id

        id_key = PLAY_ID_KEYS[kind]
        raw = self._rpc(device, "Player.Open", {"item": {id_key: target_id}})
        _expect_ok(device, raw, "Player.Open")
        out: dict[str, Any] = {
            "ok": True,
            "device_id": device.id,
            "name": device.name,
            "media_type": kind,
            "item_id": target_id,
            "sent": True,
            "state_changing": True,
            "result": "OK",
        }
        if has_query:
            out["query"] = text
            out["title"] = resolved_title
        return out

    # -- JSON-RPC transport ---------------------------------------------------

    def _rpc(self, device: Device, method: str, params: dict[str, Any] | None = None) -> Any:
        self._request_id += 1
        request_id = self._request_id
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "id": request_id}
        if params is not None:
            payload["params"] = params
        response = self._post(device, payload)
        error = response.get("error")
        if error is not None:
            if not isinstance(error, dict):
                raise KodiError(
                    f"{device.id}: Kodi returned an invalid JSON-RPC error.", reason="protocol"
                )
            code = error.get("code")
            message = _one_line(error.get("message"), 200) or "unknown error"
            if code == -32601:
                raise KodiError(
                    f"{device.id}: Kodi does not support {method} "
                    f"(JSON-RPC error -32601: {message}).",
                    reason="unsupported",
                )
            if code == -32602:
                raise KodiError(
                    f"{device.id}: Kodi rejected the parameters for {method} "
                    f"(JSON-RPC error -32602: {message}).",
                    reason="invalid_params",
                )
            code_text = str(code) if isinstance(code, int) and not isinstance(code, bool) else "?"
            raise KodiError(
                f"{device.id}: Kodi JSON-RPC error {code_text} for {method}: {message}.",
                reason="kodi_error",
            )
        if "result" not in response:
            raise KodiError(
                f"{device.id}: Kodi JSON-RPC response is missing result.", reason="protocol"
            )
        if "id" in response and response.get("id") != request_id:
            raise KodiError(
                f"{device.id}: Kodi JSON-RPC response id did not match the request.",
                reason="protocol",
            )
        return response["result"]

    def _http_error(self, device: Device, code: int) -> KodiError:
        if code in _REDIRECT_CODES:
            return KodiError(
                f"{device.id}: Kodi answered with an HTTP redirect; redirects are refused.",
                reason="redirect",
            )
        if code == 401:
            return KodiError(
                f"{device.id}: Kodi rejected the request (HTTP 401); check username/password "
                "(web server Require authentication).",
                reason="auth",
            )
        if code == 403:
            return KodiError(
                f"{device.id}: Kodi rejected the request (HTTP 403); check username/password "
                "and JSON-RPC HTTP permissions.",
                reason="auth",
            )
        if code == 404:
            return KodiError(
                f"{device.id}: Kodi returned HTTP 404 (web server or /jsonrpc endpoint not "
                "found); check Settings > Services > Control > Allow remote control via HTTP "
                "and the port.",
                reason="not_found",
            )
        return KodiError(f"{device.id}: Kodi returned HTTP {code}.", reason="http")

    def _post(self, device: Device, payload: dict[str, Any]) -> dict[str, Any]:
        url = self._endpoint(device)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if device.username or device.password:
            token = base64.b64encode(
                f"{device.username}:{device.password}".encode("utf-8")
            ).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        timeout = self._timeout
        try:
            if self._fetcher is not None:
                response = self._fetcher(request, timeout)
            else:
                response = _default_fetch(request, timeout)
        except KodiError:
            raise
        except urllib.error.HTTPError as exc:
            raise self._http_error(device, int(exc.code)) from None
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            detail = _net_detail(exc)
            reason = "timeout" if detail == "timed out" else "unreachable"
            raise KodiError(
                f"{device.id}: could not reach Kodi ({detail}). Check the device is on and "
                "Settings > Services > Control > Allow remote control via HTTP is enabled.",
                reason=reason,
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
            if status in _REDIRECT_CODES or status >= 400:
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
            raise KodiError(f"{device.id}: unexpected response body type.", reason="protocol")
        if len(raw) > MAX_BODY_BYTES:
            raise KodiError(
                f"{device.id}: Kodi response exceeds {MAX_BODY_BYTES} bytes.",
                reason="protocol",
            )
        text = bytes(raw).decode("utf-8", "replace").strip()
        if not text:
            raise KodiError(f"{device.id}: Kodi returned an empty response.", reason="protocol")
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            raise KodiError(
                f"{device.id}: Kodi returned a non-JSON response.", reason="protocol"
            ) from None
        if not isinstance(parsed, dict):
            raise KodiError(
                f"{device.id}: Kodi returned an unexpected JSON-RPC response.",
                reason="protocol",
            )
        return parsed
