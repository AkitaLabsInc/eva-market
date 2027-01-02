"""RainViewer weather-radar metadata and tile URLs for the radar-desk plugin.

Source (verified live on 2027-01-02):

- RainViewer public Weather Maps API, ``https://api.rainviewer.com/public/weather-maps.json``:
  HTTP 200, JSON 818 bytes, ``version`` "2.0", ``generated`` 1798910429 (Unix seconds),
  ``host`` "https://tilecache.rainviewer.com", ``radar.past`` = 13 frames at 10-minute
  steps (~2 hours), ``radar.nowcast`` = [] and ``satellite.infrared`` = []. Docs:
  https://www.rainviewer.com/api.html and
  https://www.rainviewer.com/api/weather-maps-api.html.
- Tile URL format: ``{host}{path}/{size}/{z}/{x}/{y}/{color}/{options}.png`` where size
  is 256 or 512, color is a scheme id and options is ``{smooth}_{snow}`` (e.g. ``1_1``).
  A GET of ``https://tilecache.rainviewer.com/v2/radar/<id>/256/7/37/48/2/1_1.png``
  (New York area) returned HTTP 200 image/png (~16 KB).
- The current docs state maximum zoom 7. Probes at zoom 8-12 returned HTTP 200 but tiny
  blank placeholder PNGs (1,370 bytes), so zoom > 7 is accepted with a warning. The
  current color-schemes docs list only scheme 2 (Universal Blue); probes of schemes 0-8
  on the same tile returned byte-identical PNGs, so alternates are accepted (1-8) with
  a note that they may not change the image.

Production transport is stdlib ``urllib`` only: HTTPS, a per-request timeout, a
descriptive User-Agent and a response size cap. Tests inject a
``fetcher(method, url, headers, data)`` returning :class:`HttpResult`, or monkeypatch
``urllib.request.urlopen``, so no test touches the network.

RainViewer is a third-party commercial service (MeteoLab Inc.) with a free,
best-effort public tier — not an official weather authority. Attribution
"Weather data by RainViewer" with a link to https://www.rainviewer.com/ is mandatory.
Radar imagery is for general situational awareness only: not for aviation, marine
navigation, severe-weather or life-safety decisions, and official weather service
warnings always prevail.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

VERSION = "0.1.0"
USER_AGENT = "Eva Radar Desk/0.1 (contact@example.invalid)"

MAPS_URL = "https://api.rainviewer.com/public/weather-maps.json"
SITE_URL = "https://www.rainviewer.com/"
DOCS_URL = "https://www.rainviewer.com/api.html"
WEATHER_MAPS_DOCS_URL = "https://www.rainviewer.com/api/weather-maps-api.html"
COLOR_SCHEMES_URL = "https://www.rainviewer.com/api/color-schemes.html"
DEFAULT_HOST = "https://tilecache.rainviewer.com"
ATTRIBUTION = "Weather data by RainViewer — https://www.rainviewer.com/"
TILE_URL_FORMAT = "{host}{path}/{size}/{z}/{x}/{y}/{color}/{options}.png"

DEFAULT_SIZE = 256
TILE_SIZES = (256, 512)
DEFAULT_COLOR = 2
COLOR_SCHEMES = (1, 2, 3, 4, 5, 6, 7, 8)
DEFAULT_OPTIONS = "1_1"
DEFAULT_ZOOM = 7
MAX_ZOOM = 10
DOCUMENTED_MAX_ZOOM = 7
DEFAULT_FRAMES_LIMIT = 10
MAX_FRAMES_LIMIT = 30
MAX_JSON_BYTES = 2 * 1024 * 1024

SAFETY_NOTE = (
    "RainViewer radar imagery is a third-party, best-effort composite for general "
    "situational awareness only — not for aviation, marine navigation, severe-weather "
    "or life-safety decisions. Official warnings from your national weather service "
    "always prevail."
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
}

Fetcher = Callable[[str, str, dict[str, str], bytes | None], "HttpResult"]
_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]+$")


class RadarError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class HttpResult:
    """Decoded transport result returned by an injected fetcher."""

    status: int
    headers: Mapping[str, str]
    body: bytes


# -- small normalizers ---------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_value(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _iso_utc(value: Any) -> str | None:
    seconds = _int_value(value)
    if seconds is None or seconds < 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except (OverflowError, OSError, ValueError):
        return None


def _coordinate(value: Any, name: str, low: float, high: float) -> float:
    number = _num(value)
    if number is None:
        raise RadarError(
            f"{name} must be a number in [{low}, {high}].", reason="invalid_coordinates"
        )
    result = float(number)
    if not math.isfinite(result) or not (low <= result <= high):
        raise RadarError(
            f"{name} must be between {low} and {high}.", reason="invalid_coordinates"
        )
    return result


def _kind(value: Any, *, default: str = "all") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise RadarError(
            "kind must be one of: past, nowcast, all.", reason="invalid_kind"
        )
    text = value.strip().casefold()
    if text not in ("past", "nowcast", "all"):
        raise RadarError(
            "kind must be one of: past, nowcast, all.", reason="invalid_kind"
        )
    return text


def _limit(value: Any, default: int, maximum: int) -> int:
    if value is None:
        return default
    number = _int_value(value)
    if number is None:
        raise RadarError("limit must be an integer.", reason="invalid_limit")
    return max(1, min(maximum, number))


def _flag(value: Any, *, default: bool = True, name: str = "option") -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise RadarError(f"{name} must be true or false.", reason="invalid_option")


def _safe_host(value: Any) -> str:
    """Accept only an HTTPS RainViewer host from the metadata payload."""
    text = _clean(value)
    if not text:
        return DEFAULT_HOST
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return DEFAULT_HOST
    hostname = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not hostname:
        return DEFAULT_HOST
    if not (hostname == "rainviewer.com" or hostname.endswith(".rainviewer.com")):
        return DEFAULT_HOST
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return DEFAULT_HOST
    return f"https://{hostname}"


def _valid_path(value: Any) -> str | None:
    text = _clean(value)
    if not text or not _PATH_RE.fullmatch(text) or ".." in text or "//" in text:
        return None
    return text


def _tile_template(host: str, path: str) -> str:
    return (
        f"{host}{path}/{DEFAULT_SIZE}/{{z}}/{{x}}/{{y}}/"
        f"{DEFAULT_COLOR}/{DEFAULT_OPTIONS}.png"
    )


def _decode_json(source: str, body: bytes) -> Any:
    if body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise RadarError(
                f"{source}: unreadable gzip response.", reason="bad_upstream_response"
            ) from exc
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise RadarError(
            f"{source}: response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


def normalize_frame(item: Any, kind: str, host: str) -> dict[str, Any] | None:
    """Normalize one RainViewer frame entry; return None when it is unusable."""
    if not isinstance(item, Mapping):
        return None
    seconds = _int_value(item.get("time"))
    path = _valid_path(item.get("path"))
    if seconds is None or seconds < 0 or path is None:
        return None
    return {
        "time_unix": seconds,
        "time_iso": _iso_utc(seconds),
        "path": path,
        "kind": kind,
        "tile_url_template": _tile_template(host, path),
    }


def _normalize_frames(raw: Any, kind: str, host: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for item in raw:
            frame = normalize_frame(item, kind, host)
            if frame is not None:
                frames.append(frame)
    frames.sort(key=lambda frame: (frame["time_unix"], frame["path"]))
    return frames


def slippy_tile(lat: float, lon: float, zoom: int) -> tuple[int, int]:
    """Return the Web-Mercator (EPSG:3857) slippy-map tile x/y for a coordinate."""
    n = 1 << zoom
    x = int(math.floor((lon + 180.0) / 360.0 * n))
    x = max(0, min(n - 1, x))
    # Web Mercator is undefined at the poles; clamp to the usual ±85.05112878°.
    clamped = max(-85.05112878, min(85.05112878, lat))
    y = int(
        math.floor(
            (1.0 - math.asinh(math.tan(math.radians(clamped))) / math.pi) / 2.0 * n
        )
    )
    y = max(0, min(n - 1, y))
    return x, y


class RadarStore:
    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    # -- HTTP -----------------------------------------------------------------

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        data: bytes | None = None,
        max_bytes: int = MAX_JSON_BYTES,
        source: str = "request",
    ) -> HttpResult:
        merged: dict[str, str] = {"User-Agent": USER_AGENT}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items() if v is not None})
        if self._fetcher is not None:
            try:
                result = self._fetcher(method, url, dict(merged), data)
            except RadarError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise RadarError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
            status = int(getattr(result, "status", 200) or 0)
            body = bytes(getattr(result, "body", b"") or b"")
            resp_headers = {
                str(k).lower(): str(v)
                for k, v in dict(getattr(result, "headers", {}) or {}).items()
            }
            if status >= 400:
                raise _http_error(source, status)
            if len(body) > max_bytes:
                raise RadarError(f"{source}: response too large", reason="too_large")
            return HttpResult(status=status, headers=resp_headers, body=body)

        request = urllib.request.Request(url, data=data, headers=merged, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise RadarError(
                        f"{source}: response too large", reason="too_large"
                    )
                status = int(getattr(response, "status", 200) or 200)
                resp_headers = {
                    str(k).lower(): str(v)
                    for k, v in dict(getattr(response, "headers", {}) or {}).items()
                }
                return HttpResult(status=status, headers=resp_headers, body=body)
        except RadarError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            try:
                exc.close()
            except Exception:  # noqa: BLE001 - best effort close
                pass
            raise _http_error(source, code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise RadarError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc

    def _get_json(self, source: str, url: str) -> Any:
        result = self._fetch(
            "GET",
            url,
            headers={"Accept": "application/json"},
            max_bytes=MAX_JSON_BYTES,
            source=source,
        )
        return _decode_json(source, result.body)

    # -- metadata -------------------------------------------------------------

    def _frames_payload(self) -> dict[str, Any]:
        payload = self._get_json("RainViewer", MAPS_URL)
        if not isinstance(payload, Mapping):
            raise RadarError(
                "RainViewer: unexpected weather-maps response format.",
                reason="bad_upstream_response",
            )
        radar = payload.get("radar")
        if not isinstance(radar, Mapping):
            raise RadarError(
                "RainViewer: response did not include a radar object.",
                reason="bad_upstream_response",
            )
        host = _safe_host(payload.get("host"))
        past = _normalize_frames(radar.get("past"), "past", host)
        nowcast = _normalize_frames(radar.get("nowcast"), "nowcast", host)
        satellite = payload.get("satellite")
        infrared_count = 0
        if isinstance(satellite, Mapping) and isinstance(
            satellite.get("infrared"), list
        ):
            infrared_count = len(satellite["infrared"])
        generated = _int_value(payload.get("generated"))
        if generated is not None and generated < 0:
            generated = None
        return {
            "host": host,
            "version": _clean(payload.get("version")),
            "generated": generated,
            "generated_iso": _iso_utc(generated),
            "past": past,
            "nowcast": nowcast,
            "satellite_infrared": infrared_count,
        }

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "radar-desk",
            "version": VERSION,
            "keyless": True,
            "coverage": (
                "Global composite weather radar from the RainViewer network: past "
                "~2 hours at 10-minute steps plus nowcast frames when RainViewer "
                "publishes them. Tile imagery covers RainViewer's radar composite; "
                "coverage and latency vary by region."
            ),
            "sources": {
                "rainviewer": {
                    "name": "RainViewer Weather Maps API",
                    "metadata_url": MAPS_URL,
                    "host": DEFAULT_HOST,
                    "tile_url_format": TILE_URL_FORMAT,
                    "tile_url_template_default": (
                        f"{DEFAULT_HOST}/{{path}}/{DEFAULT_SIZE}/{{z}}/{{x}}/{{y}}/"
                        f"{DEFAULT_COLOR}/{DEFAULT_OPTIONS}.png"
                    ),
                    "docs": DOCS_URL,
                    "weather_maps_docs": WEATHER_MAPS_DOCS_URL,
                    "color_schemes_docs": COLOR_SCHEMES_URL,
                    "site": SITE_URL,
                    "auth": "none (keyless public endpoint; verified 2027-01-02)",
                    "attribution": ATTRIBUTION,
                    "verified": (
                        "2027-01-02: GET weather-maps.json returned HTTP 200 (JSON, "
                        "818 bytes, version 2.0, 13 past radar frames, 0 nowcast, "
                        "satellite.infrared empty, host tilecache.rainviewer.com); "
                        "a tile GET .../256/7/37/48/2/1_1.png returned HTTP 200 "
                        "image/png (~16 KB); zoom 8-12 returned HTTP 200 tiny blank "
                        "placeholders; schemes 0-8 returned byte-identical PNGs and "
                        "current docs list only scheme 2."
                    ),
                },
            },
            "timeout_seconds": self._timeout(),
            "limits": {
                "frames_default_limit": DEFAULT_FRAMES_LIMIT,
                "frames_limit_max": MAX_FRAMES_LIMIT,
                "zoom_min": 1,
                "zoom_max": MAX_ZOOM,
                "documented_max_zoom": DOCUMENTED_MAX_ZOOM,
                "tile_sizes": list(TILE_SIZES),
                "color_schemes": list(COLOR_SCHEMES),
                "default_color": DEFAULT_COLOR,
                "default_options": DEFAULT_OPTIONS,
                "json_bytes_max": MAX_JSON_BYTES,
            },
            "attribution": ATTRIBUTION,
            "safety": SAFETY_NOTE,
            "disclaimers": [
                "Third-party service, not an official weather authority; RainViewer is a MeteoLab Inc. product.",
                "Attribution is mandatory: display \"Weather data by RainViewer\" with a link to https://www.rainviewer.com/.",
                "Radar is a timestamped composite with latency; an empty frame list or clear image is not proof of no weather.",
                "Not for aviation, marine navigation, severe-weather or life-safety decisions — official weather service warnings prevail.",
                "This plugin returns metadata and tile URLs only; it does not download, proxy, cache or store imagery.",
            ],
            "caveats": [
                "RainViewer's free public tier is best-effort for personal, educational and small community use; there is no SLA or posted rate limit — cache and avoid hammering. High-volume or commercial use requires arranging terms with RainViewer.",
                "RainViewer docs state the maximum zoom is 7. Tiles at zoom 8-10 answered HTTP 200 on 2027-01-02 but were tiny blank placeholder PNGs; radar_tile_url accepts 1-10 and adds a warning above 7.",
                "RainViewer's current color-schemes page lists only scheme 2 (Universal Blue). Probes of schemes 0-8 on the same tile returned byte-identical PNGs on 2027-01-02; color 1-8 is accepted but alternates may not change the image.",
                "Nowcast frames are optional: the live response on 2027-01-02 had radar.nowcast = [] and satellite.infrared = []; radar_frames(kind='nowcast') then returns zero frames with a note.",
                "Frame timestamps are Unix seconds (UTC); path ids rotate every frame and expire, so re-fetch metadata before embedding rather than hard-coding a path.",
                "RainViewer is a third-party commercial service. Do not describe it as NWS, ECCC or any official weather service.",
            ],
            "notes": [
                "Endpoints verified live on 2027-01-02: https://api.rainviewer.com/public/weather-maps.json and https://tilecache.rainviewer.com/v2/radar/<id>/256/... .",
                "No API key, telemetry, subprocesses, extra dependencies or local files; requests go only to api.rainviewer.com and tilecache.rainviewer.com over HTTPS.",
                "radar_status is offline (no network); call radar_frames for live frame counts and latest timestamps.",
            ],
        }

    # -- frames ---------------------------------------------------------------

    def frames(self, kind: Any = None, limit: Any = None) -> dict[str, Any]:
        kind_norm = _kind(kind, default="all")
        lim = _limit(limit, DEFAULT_FRAMES_LIMIT, MAX_FRAMES_LIMIT)
        data = self._frames_payload()
        past = data["past"]
        nowcast = data["nowcast"]
        if kind_norm == "past":
            selected = past
        elif kind_norm == "nowcast":
            selected = nowcast
        else:
            selected = sorted(
                past + nowcast,
                key=lambda frame: (frame["time_unix"], frame["path"]),
            )
        matched = len(selected)
        frames = selected[-lim:]
        latest = selected[-1] if selected else None
        if kind_norm == "nowcast" and not nowcast:
            note = (
                "RainViewer currently reports no nowcast frames (the nowcast array "
                "is empty); use kind='past' or 'all' for the available radar frames."
            )
        elif not selected:
            note = f"RainViewer returned no {kind_norm} radar frames at fetch time."
        else:
            note = (
                "Frames are ordered oldest to newest; when limit is smaller than "
                "matched, the most recent frames are returned."
            )
        return {
            "ok": True,
            "kind": kind_norm,
            "limit": lim,
            "count": len(frames),
            "matched": matched,
            "available": {
                "past": len(past),
                "nowcast": len(nowcast),
                "satellite_infrared": data["satellite_infrared"],
            },
            "version": data["version"],
            "generated": data["generated"],
            "generated_iso": data["generated_iso"],
            "latest": latest,
            "frames": frames,
            "host": data["host"],
            "source": "RainViewer",
            "url": MAPS_URL,
            "docs": DOCS_URL,
            "attribution": ATTRIBUTION,
            "note": note,
            "safety": SAFETY_NOTE,
        }

    # -- tile URL -------------------------------------------------------------

    def tile_url(
        self,
        lat: Any,
        lon: Any,
        zoom: Any = None,
        size: Any = None,
        color: Any = None,
        smooth: Any = None,
        snow: Any = None,
        kind: Any = None,
    ) -> dict[str, Any]:
        latitude = _coordinate(lat, "lat", -90.0, 90.0)
        longitude = _coordinate(lon, "lon", -180.0, 180.0)
        z = DEFAULT_ZOOM if zoom is None else _int_value(zoom)
        if z is None or not (1 <= z <= MAX_ZOOM):
            raise RadarError(
                f"zoom must be an integer between 1 and {MAX_ZOOM}.",
                reason="invalid_zoom",
            )
        s = DEFAULT_SIZE if size is None else _int_value(size)
        if s not in TILE_SIZES:
            raise RadarError("size must be 256 or 512.", reason="invalid_size")
        c = DEFAULT_COLOR if color is None else _int_value(color)
        if c not in COLOR_SCHEMES:
            raise RadarError(
                "color must be a RainViewer color scheme id between 1 and 8 "
                "(default 2, Universal Blue).",
                reason="invalid_color",
            )
        smooth_on = _flag(smooth, default=True, name="smooth")
        snow_on = _flag(snow, default=True, name="snow")
        kind_norm = _kind(kind, default="all")

        data = self._frames_payload()
        if kind_norm == "past":
            selected = data["past"]
        elif kind_norm == "nowcast":
            selected = data["nowcast"]
        else:
            selected = sorted(
                data["past"] + data["nowcast"],
                key=lambda frame: (frame["time_unix"], frame["path"]),
            )
        if not selected:
            raise RadarError(
                f"RainViewer returned no {kind_norm} radar frames to build a tile "
                "URL from.",
                reason="not_found",
            )
        frame = selected[-1]
        x, y = slippy_tile(latitude, longitude, z)
        options = f"{1 if smooth_on else 0}_{1 if snow_on else 0}"
        url = f"{data['host']}{frame['path']}/{s}/{z}/{x}/{y}/{c}/{options}.png"
        result: dict[str, Any] = {
            "ok": True,
            "requested": {
                "latitude": latitude,
                "longitude": longitude,
                "zoom": z,
                "size": s,
                "color": c,
                "smooth": smooth_on,
                "snow": snow_on,
                "kind": kind_norm,
            },
            "tile": {"x": x, "y": y, "z": z},
            "frame": {
                "time_unix": frame["time_unix"],
                "time_iso": frame["time_iso"],
                "path": frame["path"],
                "kind": frame["kind"],
            },
            "host": data["host"],
            "path": frame["path"],
            "timestamp": frame["time_unix"],
            "size": s,
            "color": c,
            "options": options,
            "url": url,
            "tile_url_template": frame["tile_url_template"],
            "source": "RainViewer",
            "attribution": ATTRIBUTION,
            "docs": DOCS_URL,
            "note": (
                "URL only: the plugin does not download, proxy or cache radar "
                "tiles. Display \"Weather data by RainViewer\" with a link to "
                "https://www.rainviewer.com/ when using the imagery."
            ),
            "safety": SAFETY_NOTE,
        }
        if z > DOCUMENTED_MAX_ZOOM:
            result["warning"] = (
                "RainViewer's documentation states the maximum zoom is 7; tiles at "
                "zoom 8-10 answered HTTP 200 in live probes but were tiny blank "
                "placeholder PNGs. Use zoom <= 7 for real radar imagery."
            )
        if c != DEFAULT_COLOR:
            result["color_note"] = (
                "RainViewer currently documents only color scheme 2 (Universal "
                "Blue); live probes of schemes 0-8 returned byte-identical PNGs on "
                "2027-01-02, so alternate color schemes may not change the image."
            )
        return result


def _http_error(source: str, status: int) -> RadarError:
    if status == 404:
        reason = "not_found"
    elif status in (401, 403):
        reason = "auth_failed"
    elif status == 429:
        reason = "rate_limited"
    elif status == 400:
        reason = "bad_request"
    else:
        reason = "http"
    return RadarError(f"{source}: HTTP {status}", reason=reason, status=status)
