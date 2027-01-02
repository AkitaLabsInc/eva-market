"""Rocket launch schedules from The Space Devs Launch Library 2 (LL2).

Sources
-------
- Production: ``https://ll.thespacedevs.com/2.3.0`` (anonymous limit about 15
  requests per hour; ``/api-throttle/`` reports ``your_request_limit`` and
  ``limit_frequency_secs``).
- Development: ``https://lldev.thespacedevs.com/2.3.0`` (no strict rate limit;
  data can lag production).

Endpoints
---------
- ``GET {base}/launches/upcoming/?limit=<n>&format=json``
- ``GET {base}/launches/{id}/?format=json``
- ``GET {base}/launches/previous/?limit=<n>&format=json``
- ``GET {base}/api-throttle/`` (status reference only; not called by tools)

Verified live 2027-01-02
-------------------------
- ``GET https://ll.thespacedevs.com/2.3.0/launches/upcoming/?limit=3&mode=list&format=json``
  returned HTTP 200 with ``{"count": 495, "next": ..., "previous": null,
  "results": [...]}``. ``mode=list`` results carried only minimal fields (id,
  name, net, status, net_precision, window_start/end, image, url, slug) — no
  provider, rocket, pad or mission — so the plugin uses the default response
  mode instead, which returned ``launch_service_provider``, ``rocket``,
  ``pad``, ``mission``, ``window_start``/``window_end``, ``webcast_live``,
  ``last_updated`` and ``url`` for the same launch.
- ``GET https://ll.thespacedevs.com/2.3.0/launches/{id}/?format=json`` returned
  HTTP 200 with the fuller object including ``vid_urls`` (livestream entries
  with priority/source/url), ``info_urls``, ``mission.orbit``,
  ``rocket.configuration`` (full_name, families, manufacturer), ``pad``
  (name, latitude, longitude, country, location.name), ``program`` and
  ``failreason``/``probability``/``weather_concerns``. An unknown id returned
  HTTP 404 ``{"detail": "No Launch matches the given query."}``.
- ``GET https://ll.thespacedevs.com/2.3.0/launches/previous/?limit=2&format=json``
  returned HTTP 200 with ``{"count": 7722, "results": [...]}`` (most recent
  first: 2026-12-28, 2026-12-27 at check time).
- ``GET https://ll.thespacedevs.com/2.3.0/api-throttle/`` returned HTTP 200
  ``{"your_request_limit": 15, "limit_frequency_secs": 3600, "current_use": 7,
  "next_use_secs": 0, ...}``. No ``X-RateLimit-*`` headers were present on the
  launch responses.
- ``GET https://lldev.thespacedevs.com/2.3.0/launches/upcoming/?limit=1&mode=list&format=json``
  returned HTTP 200 with ``count: 85`` (development data differs from
  production).

Transport
---------
Production uses only the Python standard library (``urllib`` over HTTPS,
``urlencode``, timeouts, a descriptive User-Agent). The store accepts an
injected ``fetcher(url, headers)`` returning decoded JSON so offline tests never
touch the network. ``ll2_base_url`` may override the base only with an HTTPS
URL on ``ll.thespacedevs.com`` or ``lldev.thespacedevs.com``. No files, cache,
telemetry, subprocesses or extra dependencies.
"""
from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

PLUGIN_NAME = "launch-desk"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "launch-desk"
USER_AGENT = (
    "EvaLaunchDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
)

LL2_PRODUCTION_BASE = "https://ll.thespacedevs.com/2.3.0"
LL2_DEV_BASE = "https://lldev.thespacedevs.com/2.3.0"
LL2_DEV_HOST = "lldev.thespacedevs.com"
LL2_ALLOWED_HOSTS = ("ll.thespacedevs.com", "lldev.thespacedevs.com")
LL2_DOCS_URL = "https://thespacedevs.com/llapi"
LL2_TUTORIALS_URL = "https://github.com/TheSpaceDevs/Tutorials"
LL2_ATTRIBUTION = (
    "Launch data provided by The Space Devs Launch Library 2 "
    "(https://thespacedevs.com/llapi)."
)

MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 15
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120
DEFAULT_UPCOMING_LIMIT = 10
MAX_UPCOMING_LIMIT = 15
DEFAULT_PREVIOUS_LIMIT = 10
MAX_PREVIOUS_LIMIT = 10
FILTER_FETCH_WINDOW = 50
MAX_FILTER_CHARS = 80
SHORT_DESCRIPTION_CHARS = 240
RATE_LIMIT_PER_HOUR = 15
RATE_LIMIT_WINDOW_SECONDS = 3600

DEFAULTS: dict[str, Any] = {
    "ll2_base_url": "",
    "request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
}

UPCOMING_NOTE = (
    "Times are UTC ISO-8601 (net_utc) with net_timestamp Unix seconds for "
    "countdowns. Launch NET times slip frequently: treat them as provisional, "
    "check status and last_updated, and re-query before relying on a countdown. "
    "A coarse net_precision (e.g. DAY or MONTH) means the time is approximate; "
    "window_start_utc/window_end_utc give the launch window when published."
)
PREVIOUS_NOTE = (
    "Recent past launches, most recent first as returned by Launch Library 2. "
    "Times are UTC ISO-8601; statuses and times can be revised after launch."
)
DETAIL_NOTE = (
    "Launch details from Launch Library 2. NET times slip frequently and status, "
    "mission or stream links can change; re-query before a countdown. Times are "
    "UTC ISO-8601; net_timestamp is Unix seconds."
)
RATE_LIMIT_NOTE = (
    "Production Launch Library 2 allows about 15 requests per hour anonymously "
    "(verified 2027-01-02 via /api-throttle/: your_request_limit=15, "
    "limit_frequency_secs=3600). The development API "
    f"({LL2_DEV_BASE}) has no strict rate limit but its data can lag production; "
    "set ll2_base_url to use it."
)

_LAUNCH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_BASE_VERSION_RE = re.compile(r"^/\d+\.\d+(?:\.\d+)?$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_WS_RE = re.compile(r"\s+")
_TOKEN_RE = re.compile(r"[^a-z0-9]+")

Fetcher = Callable[[str, dict[str, str]], Any]


class LaunchDeskError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "error",
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# -- small value helpers ------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _int(value: Any) -> int | None:
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _float(value: Any) -> float | None:
    number = _num(value)
    if number is None:
        return None
    return float(number)


def _url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    lowered = text.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return None
    if any(ord(ch) < 32 for ch in text):
        return None
    return text


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _iso_text(value: Any) -> str | None:
    parsed = _parse_datetime(value)
    if parsed is None:
        return None
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def _instant(value: Any) -> tuple[str | None, int | None]:
    parsed = _parse_datetime(value)
    if parsed is None:
        return None, None
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ"), int(parsed.timestamp())


def _short_text(value: Any, limit: int = SHORT_DESCRIPTION_CHARS) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    if len(text) <= limit:
        return text
    cut = text[:limit].rstrip()
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,.;:") + "…"


def _type_name(value: Any) -> str | None:
    if isinstance(value, dict):
        return _clean(value.get("name"))
    return _clean(value)


def _first_url(entries: Any) -> str | None:
    """Pick the highest-priority valid URL from an LL2 url list or strings."""
    best: tuple[int, str] | None = None
    for entry in _as_list(entries):
        if isinstance(entry, dict):
            raw_url = _url(entry.get("url"))
            priority = _int(entry.get("priority"))
        else:
            raw_url = _url(entry)
            priority = None
        if raw_url is None:
            continue
        rank = priority if priority is not None else 1000
        if best is None or rank < best[0]:
            best = (rank, raw_url)
    return best[1] if best else None


def _all_urls(entries: Any) -> list[str]:
    ordered: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(_as_list(entries)):
        if isinstance(entry, dict):
            raw_url = _url(entry.get("url"))
            priority = _int(entry.get("priority"))
        else:
            raw_url = _url(entry)
            priority = None
        if raw_url is None or raw_url in seen:
            continue
        seen.add(raw_url)
        ordered.append((priority if priority is not None else 1000, index, raw_url))
    ordered.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in ordered]


def _program_names(raw: Any) -> list[str]:
    names: list[str] = []
    for entry in _as_list(raw):
        if isinstance(entry, dict):
            name = _clean(entry.get("name"))
            if name and name not in names:
                names.append(name)
    return names


def _country_entry(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        for entry in value:
            if isinstance(entry, dict):
                return entry
    return {}


def _rocket_family(config: dict[str, Any]) -> str | None:
    families = _as_list(config.get("families"))
    names = [
        _clean(entry.get("name"))
        for entry in families
        if isinstance(entry, dict)
    ]
    names = [name for name in names if name]
    if names:
        return names[-1]
    parent = _as_dict(config.get("parent"))
    return _clean(parent.get("name"))


def _manufacturer_name(config: dict[str, Any]) -> str | None:
    manufacturer = config.get("manufacturer")
    if isinstance(manufacturer, dict):
        return _clean(manufacturer.get("name"))
    if isinstance(manufacturer, list):
        for entry in manufacturer:
            if isinstance(entry, dict):
                name = _clean(entry.get("name"))
                if name:
                    return name
    return None


# -- normalization ------------------------------------------------------------


def normalize_launch(
    raw: Any, *, base_url: str, detail: bool = False
) -> dict[str, Any] | None:
    """Normalize one LL2 launch object. Returns None when unusable."""
    if not isinstance(raw, dict):
        return None
    ident = _clean(raw.get("id"))
    name = _clean(raw.get("name"))
    if ident is None or name is None:
        return None

    net_raw = _clean(raw.get("net"))
    net_utc, net_ts = _instant(net_raw)
    window_start, window_start_ts = _instant(raw.get("window_start"))
    window_end, _window_end_ts = _instant(raw.get("window_end"))

    status_obj = _as_dict(raw.get("status"))
    provider_obj = _as_dict(raw.get("launch_service_provider"))
    rocket_obj = _as_dict(raw.get("rocket"))
    config = _as_dict(rocket_obj.get("configuration"))
    pad_obj = _as_dict(raw.get("pad"))
    pad_loc = _as_dict(pad_obj.get("location"))
    pad_country = _as_dict(pad_obj.get("country"))
    mission = _as_dict(raw.get("mission"))
    orbit = _as_dict(mission.get("orbit"))
    image = _as_dict(raw.get("image"))
    infographic = _as_dict(raw.get("infographic"))
    provider_country = _country_entry(provider_obj.get("country"))

    streams_source: list[Any] = []
    streams_source.extend(_as_list(raw.get("vid_urls")))
    if not streams_source:
        streams_source.extend(_as_list(mission.get("vid_urls")))
    stream_url = _first_url(streams_source)

    rocket_name = (
        _clean(config.get("full_name"))
        or _clean(config.get("name"))
        or _clean(rocket_obj.get("name"))
    )
    pad_country_code = _clean(pad_country.get("alpha_2_code")) or _clean(
        pad_country.get("alpha_3_code")
    )
    provider_country_code = _clean(provider_country.get("alpha_2_code")) or _clean(
        provider_country.get("alpha_3_code")
    )
    mission_type = _type_name(mission.get("type"))
    mission_description = _clean(mission.get("description"))

    result: dict[str, Any] = {
        "id": ident,
        "name": name,
        "net_utc": net_utc,
        "net_timestamp": net_ts,
        "window_start_utc": window_start,
        "window_end_utc": window_end,
        "status": _clean(status_obj.get("name")),
        "status_abbrev": _clean(status_obj.get("abbrev")),
        "provider": _clean(provider_obj.get("name")),
        "provider_abbrev": _clean(provider_obj.get("abbrev")),
        "rocket": rocket_name,
        "pad": _clean(pad_obj.get("name")),
        "location": _clean(pad_loc.get("name")),
        "country": pad_country_code or provider_country_code,
        "provider_country": _clean(provider_country.get("name")),
        "mission_name": _clean(mission.get("name")),
        "mission_type": mission_type,
        "mission_description_short": _short_text(mission_description),
        "orbit": _clean(orbit.get("name")),
        "livestream_url": stream_url,
        "image_url": _url(image.get("image_url")) or _url(image.get("thumbnail_url")),
        "webcast_live": raw.get("webcast_live")
        if isinstance(raw.get("webcast_live"), bool)
        else None,
        "last_updated": _iso_text(raw.get("last_updated")),
        "url": f"{base_url}/launches/{urllib.parse.quote(ident, safe='')}/",
        "slug": _clean(raw.get("slug")),
    }
    if not detail:
        return result

    precision_obj = _as_dict(raw.get("net_precision"))
    result.update(
        {
            "net_precision": _clean(precision_obj.get("abbrev"))
            or _clean(precision_obj.get("name")),
            "status_description": _clean(status_obj.get("description")),
            "provider_type": _type_name(provider_obj.get("type")),
            "provider_country_code": provider_country_code,
            "rocket_family": _rocket_family(config),
            "rocket_variant": _clean(config.get("variant")),
            "rocket_manufacturer": _manufacturer_name(config),
            "pad_country": _clean(pad_country.get("name")),
            "pad_country_code": pad_country_code,
            "pad_latitude": _float(pad_obj.get("latitude")),
            "pad_longitude": _float(pad_obj.get("longitude")),
            "mission_description": mission_description,
            "program": _program_names(raw.get("program")),
            "livestream_urls": _all_urls(streams_source),
            "info_urls": _all_urls(raw.get("info_urls")),
            "infographic_url": _url(infographic.get("image_url")),
            "failreason": _clean(raw.get("failreason")),
            "probability": _float(raw.get("probability")),
            "weather_concerns": _clean(raw.get("weather_concerns")),
            "launch_designator": _clean(raw.get("launch_designator")),
        }
    )
    return result


def _launch_provider_strings(raw: dict[str, Any]) -> list[str]:
    provider = _as_dict(raw.get("launch_service_provider"))
    values = [_clean(provider.get("name")), _clean(provider.get("abbrev"))]
    return [value for value in values if value]


def _launch_country_strings(raw: dict[str, Any]) -> tuple[list[str], set[str]]:
    strings: list[str] = []
    codes: set[str] = set()
    pad = _as_dict(raw.get("pad"))
    for country in (_as_dict(pad.get("country")),):
        for key in ("name", "alpha_2_code", "alpha_3_code"):
            value = _clean(country.get(key))
            if value:
                strings.append(value)
                if key != "name":
                    codes.add(value.casefold())
    location = _as_dict(pad.get("location"))
    for key in ("name", "country_code"):
        value = _clean(location.get(key))
        if value:
            strings.append(value)
    provider = _as_dict(raw.get("launch_service_provider"))
    for entry in _as_list(provider.get("country")):
        if not isinstance(entry, dict):
            continue
        for key in ("name", "alpha_2_code", "alpha_3_code"):
            value = _clean(entry.get(key))
            if value:
                strings.append(value)
                if key != "name":
                    codes.add(value.casefold())
    return strings, codes


def _matches_provider(raw: dict[str, Any], provider: str) -> bool:
    needle = provider.casefold()
    return any(needle in value.casefold() for value in _launch_provider_strings(raw))


def _matches_country(raw: dict[str, Any], country: str) -> bool:
    needle = country.casefold()
    strings, codes = _launch_country_strings(raw)
    if needle in codes:
        return True
    tokens = {token for token in _TOKEN_RE.split(" ".join(strings).casefold()) if token}
    if needle in tokens:
        return True
    if len(needle) > 3:
        return needle in " ".join(strings).casefold()
    return False


def launch_matches_filters(
    raw: dict[str, Any], *, provider: str | None = None, country: str | None = None
) -> bool:
    if provider is not None and not _matches_provider(raw, provider):
        return False
    if country is not None and not _matches_country(raw, country):
        return False
    return True


# -- store --------------------------------------------------------------------


class LaunchDeskStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock
        self._settings = self._read_settings()

    # -- settings ------------------------------------------------------------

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

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULTS[key])

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw_value = self._setting(key)
        raw = _num(raw_value)
        if raw is None or isinstance(raw_value, bool) or not float(raw).is_integer():
            value = default
        else:
            value = int(raw)
        return max(low, min(high, value))

    def _timeout_seconds(self) -> float:
        return float(
            self._int_setting(
                "request_timeout_seconds",
                DEFAULT_TIMEOUT_SECONDS,
                MIN_TIMEOUT_SECONDS,
                MAX_TIMEOUT_SECONDS,
            )
        )

    def _base_info(self) -> tuple[str, str, bool, str | None]:
        """Return ``(base_url, source, is_dev, warning)``.

        Only HTTPS URLs on the two Launch Library hosts with a numeric API
        version path are accepted; anything else falls back to production.
        """
        raw = self._setting("ll2_base_url")
        warning = (
            "Invalid ll2_base_url setting ignored; using the production Launch "
            f"Library 2 base ({LL2_PRODUCTION_BASE})."
        )
        if raw is None:
            return LL2_PRODUCTION_BASE, "production", False, None
        if not isinstance(raw, str):
            return LL2_PRODUCTION_BASE, "production", False, warning
        text = raw.strip()
        if not text:
            return LL2_PRODUCTION_BASE, "production", False, None
        text = text.rstrip("/")
        try:
            parsed = urllib.parse.urlsplit(text)
            port = parsed.port
        except ValueError:
            return LL2_PRODUCTION_BASE, "production", False, warning
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.hostname.lower() not in LL2_ALLOWED_HOSTS
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or port not in (None, 443)
            or not _BASE_VERSION_RE.fullmatch(parsed.path or "")
        ):
            return LL2_PRODUCTION_BASE, "production", False, warning
        host = parsed.hostname.lower()
        base = f"https://{host}{parsed.path}"
        return base, "ll2_base_url", host == LL2_DEV_HOST, None

    # -- HTTP ----------------------------------------------------------------

    def _http_error_message(self, code: int, base: str) -> str:
        if code == 429:
            return (
                "Launch Library 2 rate limit reached (HTTP 429). Anonymous production "
                f"access allows about {RATE_LIMIT_PER_HOUR} requests per hour; wait "
                "before retrying or set ll2_base_url to the development API "
                f"({LL2_DEV_BASE})."
            )
        if code in (401, 403):
            return f"Launch Library 2: HTTP {code} (access denied)"
        if code == 404:
            return "Launch Library 2: HTTP 404 (not found; check the launch id)"
        if code == 400:
            return "Launch Library 2: HTTP 400 (request rejected; check the parameters)"
        if code >= 500:
            return f"Launch Library 2: HTTP {code} (upstream server error)"
        return f"Launch Library 2: HTTP {code}"

    def _fetch_json(self, source: str, url: str, *, base: str) -> Any:
        parsed = urllib.parse.urlsplit(url)
        base_path = urllib.parse.urlsplit(base).path
        allowed_path = parsed.path.startswith(f"{base_path}/launches/") or (
            parsed.path == f"{base_path}/api-throttle/"
        )
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.hostname.lower() not in LL2_ALLOWED_HOSTS
            or not url.startswith(f"{base}/")
            or not allowed_path
        ):
            raise LaunchDeskError(
                f"{source}: refusing request to an unexpected URL",
                reason="invalid_arguments",
            )
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                return self._fetcher(url, headers)
            except LaunchDeskError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise LaunchDeskError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc

        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(
                request, timeout=self._timeout_seconds()
            ) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except LaunchDeskError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            raise LaunchDeskError(
                self._http_error_message(code, base),
                reason="rate_limited" if code == 429 else "http",
                status=code,
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise LaunchDeskError(
                f"{source}: network error ({type(exc).__name__})",
                reason="network",
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise LaunchDeskError(
                f"{source}: response too large", reason="too_large"
            )
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise LaunchDeskError(
                f"{source}: response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- validation ----------------------------------------------------------

    def _text(
        self, value: Any, name: str, *, max_length: int, required: bool = False
    ) -> str | None:
        if value is None:
            if required:
                raise LaunchDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if not isinstance(value, str):
            raise LaunchDeskError(f"{name} must be text", reason="invalid_arguments")
        if _CONTROL_RE.search(value):
            raise LaunchDeskError(
                f"{name} must not contain control characters",
                reason="invalid_arguments",
            )
        text = " ".join(value.split())
        if not text:
            if required:
                raise LaunchDeskError(f"{name} is required", reason="invalid_arguments")
            return None
        if len(text) > max_length:
            raise LaunchDeskError(
                f"{name} must be {max_length} characters or fewer",
                reason="invalid_arguments",
            )
        return text

    def _limit(self, value: Any, *, default: int, maximum: int) -> int:
        if value is None:
            return default
        if isinstance(value, bool):
            raise LaunchDeskError(
                f"limit must be between 1 and {maximum}", reason="invalid_arguments"
            )
        raw = value.strip() if isinstance(value, str) else value
        try:
            number = int(raw)
        except (TypeError, ValueError):
            raise LaunchDeskError(
                f"limit must be between 1 and {maximum}", reason="invalid_arguments"
            ) from None
        if isinstance(raw, float) and not raw.is_integer():
            raise LaunchDeskError(
                f"limit must be between 1 and {maximum}", reason="invalid_arguments"
            )
        if number < 1 or number > maximum:
            raise LaunchDeskError(
                f"limit must be between 1 and {maximum}", reason="invalid_arguments"
            )
        return number

    def _launch_id(self, value: Any) -> str:
        if isinstance(value, bool) or value is None:
            raise LaunchDeskError(
                "id must be a Launch Library 2 launch id (UUID or alphanumeric id)",
                reason="invalid_arguments",
            )
        raw = str(value).strip() if isinstance(value, (str, int)) else ""
        if not raw or not _LAUNCH_ID_RE.fullmatch(raw):
            raise LaunchDeskError(
                "id must be a Launch Library 2 launch id (UUID or alphanumeric id)",
                reason="invalid_arguments",
            )
        return raw

    # -- public operations ---------------------------------------------------

    def upcoming(
        self,
        *,
        limit: Any = None,
        provider: Any = None,
        country: Any = None,
    ) -> dict[str, Any]:
        count = self._limit(
            limit, default=DEFAULT_UPCOMING_LIMIT, maximum=MAX_UPCOMING_LIMIT
        )
        provider_text = self._text(provider, "provider", max_length=MAX_FILTER_CHARS)
        country_text = self._text(country, "country", max_length=MAX_FILTER_CHARS)
        base, base_source, is_dev, base_warning = self._base_info()
        filtering = provider_text is not None or country_text is not None
        api_limit = FILTER_FETCH_WINDOW if filtering else count
        url = (
            f"{base}/launches/upcoming/?"
            f"{urllib.parse.urlencode({'limit': api_limit, 'format': 'json'})}"
        )
        payload = self._fetch_json("LL2 upcoming launches", url, base=base)
        if not isinstance(payload, dict):
            raise LaunchDeskError(
                "LL2 upcoming launches: unexpected response format",
                reason="bad_upstream_response",
            )
        raw_items = payload.get("results")
        if not isinstance(raw_items, list):
            raise LaunchDeskError(
                "LL2 upcoming launches: unexpected response format (missing results list)",
                reason="bad_upstream_response",
            )
        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        skipped = 0
        for raw in raw_items:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            item = normalize_launch(raw, base_url=base)
            if item is None:
                skipped += 1
                continue
            pairs.append((raw, item))
        if filtering:
            matched_pairs = [
                (raw, item)
                for raw, item in pairs
                if launch_matches_filters(
                    raw, provider=provider_text, country=country_text
                )
            ]
            filtered_out = len(pairs) - len(matched_pairs)
        else:
            matched_pairs = pairs
            filtered_out = 0

        matched_before_limit = len(matched_pairs)
        results = [item for _raw, item in matched_pairs][:count]
        total_upcoming = _int(payload.get("count"))
        if total_upcoming is not None and total_upcoming < 0:
            total_upcoming = None

        notes = [UPCOMING_NOTE, RATE_LIMIT_NOTE]
        if base_warning:
            notes.append(base_warning)
        if is_dev:
            notes.append(
                "Using the Launch Library 2 development API (lldev): no strict rate "
                "limit, but schedules can lag production."
            )
        return {
            "ok": True,
            "source": "ll2",
            "base_url": base,
            "base_source": base_source,
            "is_dev": is_dev,
            "query": {
                "limit": count,
                "provider": provider_text,
                "country": country_text,
            },
            "count": len(results),
            "returned_by_api": len(raw_items),
            "api_limit": api_limit,
            "matched": matched_before_limit if filtering else len(results),
            "filtered_out": filtered_out if filtering else 0,
            "skipped": skipped,
            "total_upcoming": total_upcoming,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": LL2_ATTRIBUTION,
            "docs_url": LL2_DOCS_URL,
            "note": " ".join(UPCOMING_NOTE.split()),
            "notes": notes,
        }

    def detail(self, *, id: Any = None) -> dict[str, Any]:
        ident = self._launch_id(id)
        base, base_source, is_dev, base_warning = self._base_info()
        url = (
            f"{base}/launches/{urllib.parse.quote(ident, safe='')}/?"
            f"{urllib.parse.urlencode({'format': 'json'})}"
        )
        try:
            payload = self._fetch_json("LL2 launch detail", url, base=base)
        except LaunchDeskError as exc:
            if exc.status == 404:
                raise LaunchDeskError(
                    f"Launch Library 2 has no launch with id {ident}.",
                    reason="not_found",
                ) from exc
            raise
        if not isinstance(payload, dict):
            raise LaunchDeskError(
                "LL2 launch detail: unexpected response format",
                reason="bad_upstream_response",
            )
        if isinstance(payload.get("detail"), str) and "id" not in payload:
            raise LaunchDeskError(
                f"Launch Library 2 has no launch with id {ident}.",
                reason="not_found",
            )
        result = normalize_launch(payload, base_url=base, detail=True)
        if result is None:
            raise LaunchDeskError(
                "LL2 launch detail: response did not include an id and name",
                reason="bad_upstream_response",
            )
        notes = [DETAIL_NOTE, RATE_LIMIT_NOTE]
        if base_warning:
            notes.append(base_warning)
        return {
            "ok": True,
            "source": "ll2",
            "base_url": base,
            "base_source": base_source,
            "is_dev": is_dev,
            "id": ident,
            "result": result,
            "fetched_at": iso_utc(self._clock()),
            "attribution": LL2_ATTRIBUTION,
            "docs_url": LL2_DOCS_URL,
            "note": " ".join(DETAIL_NOTE.split()),
            "notes": notes,
        }

    def previous(self, *, limit: Any = None) -> dict[str, Any]:
        count = self._limit(
            limit, default=DEFAULT_PREVIOUS_LIMIT, maximum=MAX_PREVIOUS_LIMIT
        )
        base, base_source, is_dev, base_warning = self._base_info()
        url = (
            f"{base}/launches/previous/?"
            f"{urllib.parse.urlencode({'limit': count, 'format': 'json'})}"
        )
        payload = self._fetch_json("LL2 previous launches", url, base=base)
        if not isinstance(payload, dict):
            raise LaunchDeskError(
                "LL2 previous launches: unexpected response format",
                reason="bad_upstream_response",
            )
        raw_items = payload.get("results")
        if not isinstance(raw_items, list):
            raise LaunchDeskError(
                "LL2 previous launches: unexpected response format (missing results list)",
                reason="bad_upstream_response",
            )
        results: list[dict[str, Any]] = []
        skipped = 0
        for raw in raw_items:
            if len(results) >= count:
                break
            item = normalize_launch(raw, base_url=base)
            if item is None:
                skipped += 1
                continue
            results.append(item)
        total_previous = _int(payload.get("count"))
        if total_previous is not None and total_previous < 0:
            total_previous = None
        notes = [PREVIOUS_NOTE, RATE_LIMIT_NOTE]
        if base_warning:
            notes.append(base_warning)
        return {
            "ok": True,
            "source": "ll2",
            "base_url": base,
            "base_source": base_source,
            "is_dev": is_dev,
            "query": {"limit": count},
            "count": len(results),
            "returned_by_api": len(raw_items),
            "skipped": skipped,
            "total_previous": total_previous,
            "results": results,
            "fetched_at": iso_utc(self._clock()),
            "attribution": LL2_ATTRIBUTION,
            "docs_url": LL2_DOCS_URL,
            "note": " ".join(PREVIOUS_NOTE.split()),
            "notes": notes,
        }

    def status(self) -> dict[str, Any]:
        base, base_source, is_dev, base_warning = self._base_info()
        timeout = self._int_setting(
            "request_timeout_seconds",
            DEFAULT_TIMEOUT_SECONDS,
            MIN_TIMEOUT_SECONDS,
            MAX_TIMEOUT_SECONDS,
        )
        raw_setting = self._setting("ll2_base_url")
        notes = [
            f"Production base is {LL2_PRODUCTION_BASE} (default); the development API "
            f"is {LL2_DEV_BASE}. Set ll2_base_url to switch (HTTPS only, on "
            "ll.thespacedevs.com or lldev.thespacedevs.com, numeric version path).",
            RATE_LIMIT_NOTE,
            "Verified live 2027-01-02: /launches/upcoming/?limit=3&mode=list&format=json "
            "returned HTTP 200 (count=495); mode=list omits provider/rocket/pad/mission, "
            "so the tools use the default response mode. /launches/{id}/?format=json "
            "returned HTTP 200 and unknown ids returned HTTP 404. /api-throttle/ "
            "reported your_request_limit=15 and limit_frequency_secs=3600; no "
            "X-RateLimit headers were present.",
            "NET times are UTC ISO-8601 with Unix timestamps; schedules slip "
            "frequently and LL2 status/last_updated can change at any time. "
            "net_precision indicates how accurate a time is.",
            "LL2 data is community-maintained by The Space Devs; show the attribution "
            f"({LL2_ATTRIBUTION}) when presenting launches. Official launch operators' "
            "webcasts/schedules prevail.",
            "No API key, telemetry, subprocesses, cache or extra dependencies; "
            "production uses only the Python standard library.",
        ]
        if base_warning:
            notes.insert(0, base_warning)
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "toolset": TOOLSET,
            "tools": [
                "launch_status",
                "launch_upcoming",
                "launch_detail",
                "launch_previous",
            ],
            "base_url": base,
            "base_source": base_source,
            "is_dev": is_dev,
            "production_base_url": LL2_PRODUCTION_BASE,
            "development_base_url": LL2_DEV_BASE,
            "timeout_seconds": timeout,
            "rate_limit": {
                "production": {
                    "anonymous_requests_per_hour": RATE_LIMIT_PER_HOUR,
                    "window_seconds": RATE_LIMIT_WINDOW_SECONDS,
                    "verified": True,
                    "verified_on": "2027-01-02",
                    "api_throttle_url": f"{base}/api-throttle/",
                    "note": (
                        "Anonymous production limit is about 15 requests per hour; "
                        "HTTP 429 responses are returned as ToolError reason "
                        "'rate_limited'."
                    ),
                },
                "development": {
                    "base_url": LL2_DEV_BASE,
                    "note": (
                        "No strict rate limit, but data can lag production; configure "
                        "ll2_base_url to use it."
                    ),
                },
            },
            "endpoints": {
                "upcoming": f"{base}/launches/upcoming/?limit={{limit}}&format=json",
                "detail": f"{base}/launches/{{id}}/?format=json",
                "previous": f"{base}/launches/previous/?limit={{limit}}&format=json",
                "api_throttle": f"{base}/api-throttle/",
            },
            "settings": {
                "ll2_base_url": raw_setting if isinstance(raw_setting, str) else "",
                "request_timeout_seconds": timeout,
            },
            "limits": {
                "upcoming_limit_default": DEFAULT_UPCOMING_LIMIT,
                "upcoming_limit_max": MAX_UPCOMING_LIMIT,
                "previous_limit_default": DEFAULT_PREVIOUS_LIMIT,
                "previous_limit_max": MAX_PREVIOUS_LIMIT,
                "filter_fetch_window": FILTER_FETCH_WINDOW,
                "filter_max_chars": MAX_FILTER_CHARS,
                "short_description_max_chars": SHORT_DESCRIPTION_CHARS,
                "request_timeout_seconds_min": MIN_TIMEOUT_SECONDS,
                "request_timeout_seconds_max": MAX_TIMEOUT_SECONDS,
            },
            "attribution": LL2_ATTRIBUTION,
            "docs_url": LL2_DOCS_URL,
            "tutorials_url": LL2_TUTORIALS_URL,
            "notes": notes,
        }
