"""Flight service for the flightradar plugin.

Combines two free, keyless community ADS-B sources behind one normalized aircraft record:

* **adsb.lol v2** (api.adsb.lol): ``/v2/point/{lat}/{lon}/{radius_nm}``, ``/v2/hex``,
  ``/v2/callsign``, ``/v2/reg`` and ``/v2/mil``. Primary for point searches, lookups and
  military aircraft; a fallback for boxes that fit inside its 250 nm circle limit.
* **OpenSky** (opensky-network.org/api/states/all): bounding-box state vectors. Primary for
  boxes; fallback for point searches. Anonymous access uses credits; optional OAuth2
  client-credentials (``EVA_OPENSKY_CLIENT_ID`` / ``EVA_OPENSKY_CLIENT_SECRET``) raise the
  allowance.

Community feeds have uneven coverage; every result carries the disclosure string and the
source snapshot time so callers can judge freshness. Nothing here is for operational,
navigation, or safety use, and FlightRadar24's non-free API is not used.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from .airports import airport_count, lookup_airport, normalize_code
from .cache import SqliteCache
from .geo import (
    MAX_ADSB_RADIUS_NM,
    MAX_RADIUS_KM,
    bbox_around,
    box_center_radius_nm,
    haversine_km,
    initial_bearing_deg,
    radius_to_nm,
)
from .transport import FetchError, HttpTransport, _header

logger = logging.getLogger(__name__)

ADSB_PROVIDER = "adsb.lol"
OPENSKY_PROVIDER = "opensky"
ADSB_BASE = "https://api.adsb.lol"
OPENSKY_BASE = "https://opensky-network.org"
OPENSKY_TOKEN_URL = (
    "https://auth.opensky-network.org/auth/realms/opensky-network/"
    "protocol/openid-connect/token"
)

M_TO_FT = 3.280839895
MS_TO_KT = 1.943844492
MS_TO_FPM = 196.8503937

DISCLOSURE = (
    "Community ADS-B feeds (adsb.lol and OpenSky; not FlightRadar24). Coverage varies by "
    "region and time — aircraft may be missing, stale, or misattributed. Not for "
    "operational, navigation, or safety use."
)

_OPENSKY_POSITION_SOURCES = {0: "adsb", 1: "asterix", 2: "mlat", 3: "flarm"}

_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}


def clear_token_cache() -> None:
    """Forget cached OpenSky access tokens (in-memory only; used by tests)."""
    with _TOKEN_LOCK:
        _TOKEN_CACHE.clear()


class FlightError(RuntimeError):
    """A flight request that could not be completed."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "upstream_unavailable",
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.retry_after = retry_after


# ── settings & small helpers ────────────────────────────────────────────────────


def _raw_setting(services: Any, key: str, default: object) -> object:
    try:
        value = services.settings.get(key, default)
    except Exception:  # noqa: BLE001 - settings must never break a flight query
        return default
    return default if value is None else value


def _str_setting(services: Any, key: str, default: str = "") -> str:
    value = _raw_setting(services, key, default)
    return str(value).strip() if value is not None else default


def _int_setting(services: Any, key: str, default: int, low: int, high: int) -> int:
    value = _raw_setting(services, key, default)
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _iso(timestamp: Any) -> str | None:
    if timestamp is None:
        return None
    try:
        return (
            datetime.fromtimestamp(float(timestamp), UTC)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
    except (OverflowError, OSError, ValueError, TypeError):
        return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    return None


def _tidy(value: float | None, digits: int = 1) -> int | float | None:
    if value is None:
        return None
    number = round(float(value), digits)
    if number == 0:
        return 0
    return int(number) if number.is_integer() else number


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _provider_label(provider: str) -> str:
    return "OpenSky" if provider == OPENSKY_PROVIDER else provider


def _short_reason(exc: FetchError) -> str:
    if exc.kind == "rate_limit":
        suffix = (
            f"; retry after {max(0, int(round(exc.retry_after)))}s"
            if exc.retry_after is not None
            else ""
        )
        return f"rate limited (HTTP 429{suffix})"
    if exc.kind == "auth":
        return f"authentication failed (HTTP {exc.status})" if exc.status else "authentication failed"
    if exc.kind == "parse":
        return "invalid response"
    if exc.kind == "network":
        return "network error"
    if exc.kind == "refused":
        return "request refused by network policy"
    if exc.kind == "redirect":
        return "redirect refused"
    if exc.status is not None:
        return f"HTTP {exc.status}"
    return "request failed"


# ── argument checks ─────────────────────────────────────────────────────────────


def _check_lat(value: Any, name: str = "lat") -> float:
    number = _num(value)
    if number is None or not -90.0 <= number <= 90.0:
        raise ValueError(f"{name} must be a latitude between -90 and 90 degrees")
    return number


def _check_lon(value: Any, name: str = "lon") -> float:
    number = _num(value)
    if number is None or not -180.0 <= number <= 180.0:
        raise ValueError(f"{name} must be a longitude between -180 and 180 degrees")
    return number


def _check_radius(value: Any) -> float:
    number = _num(value)
    if number is None or number <= 0.0 or number > MAX_RADIUS_KM:
        raise ValueError(
            f"radius_km must be greater than 0 and at most {MAX_RADIUS_KM:g} km "
            f"(adsb.lol's {MAX_ADSB_RADIUS_NM} nm limit)"
        )
    return number


def _check_limit(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("limit must be an integer between 1 and 200")
    if isinstance(value, float) and not value.is_integer():
        raise ValueError("limit must be an integer between 1 and 200")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("limit must be an integer between 1 and 200") from None
    if not 1 <= number <= 200:
        raise ValueError("limit must be an integer between 1 and 200")
    return number


def _check_source(value: Any) -> str:
    source = str(value or "auto").strip().lower()
    if source not in ("auto", "adsb.lol", "opensky"):
        raise ValueError("source must be one of: auto, adsb.lol, opensky")
    return source


def _check_lookup_provider(value: Any, *, default: str = "adsb") -> str:
    """Normalise an OpenSky/adsb lookup policy to ``adsb``, ``opensky`` or ``auto``."""
    if value is None or not str(value).strip():
        return default
    policy = str(value).strip().lower()
    if policy in ("adsb", "adsb.lol"):
        return "adsb"
    if policy in ("opensky", "auto"):
        return policy
    raise ValueError("provider must be one of: adsb, opensky, auto")


def _requested_label(policy: str) -> str:
    return ADSB_PROVIDER if policy == "adsb" else policy


def _validate_lookup(kind: str, raw: str) -> str:
    text = str(raw or "").strip()
    if kind == "hex":
        value = text.lower()
        if value.startswith("0x"):
            value = value[2:]
        if not re.fullmatch(r"[0-9a-f]{6}", value):
            raise ValueError("hex must be exactly 6 hexadecimal characters (e.g. 406947)")
        return value
    if kind == "callsign":
        value = "".join(text.split()).upper()
        if not re.fullmatch(r"[A-Z0-9]{1,8}", value):
            raise ValueError("callsign must be 1-8 letters or digits (e.g. BAW15)")
        return value
    if kind == "registration":
        value = "".join(text.split()).upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,9}", value):
            raise ValueError(
                "registration must be 1-10 letters, digits or hyphens (e.g. G-STBG)"
            )
        return value
    raise ValueError("kind must be one of: hex, callsign, registration")


# ── record normalization ────────────────────────────────────────────────────────


def _with_position(record: dict, center: tuple[float, float] | None) -> dict:
    if center is not None and record["lat"] is not None and record["lon"] is not None:
        record["distance_km"] = round(
            haversine_km(center[0], center[1], record["lat"], record["lon"]), 2
        )
        bearing = initial_bearing_deg(center[0], center[1], record["lat"], record["lon"])
        record["bearing_deg"] = round(bearing, 1) if bearing is not None else None
    else:
        record["distance_km"] = None
        record["bearing_deg"] = None
    return record


def _normalize_adsb(
    raw: Any,
    *,
    center: tuple[float, float] | None = None,
    force_military: bool = False,
) -> dict | None:
    if not isinstance(raw, Mapping):
        return None
    hex_code = str(raw.get("hex") or "").strip().lower()
    if not hex_code:
        return None
    lat = _num(raw.get("lat"))
    lon = _num(raw.get("lon"))
    if lat is not None and not -90.0 <= lat <= 90.0:
        lat = None
    if lon is not None and not -180.0 <= lon <= 180.0:
        lon = None

    alt_geom = _tidy(_num(raw.get("alt_geom")), 1)
    alt_baro_raw = raw.get("alt_baro")
    if isinstance(alt_baro_raw, str) and alt_baro_raw.strip().lower() == "ground":
        alt_baro = None
        on_ground: bool | None = True
    else:
        alt_baro = _tidy(_num(alt_baro_raw), 1)
        if alt_baro is not None or alt_geom is not None:
            on_ground = False
        else:
            on_ground = None

    vertical_rate = _num(raw.get("baro_rate"))
    if vertical_rate is None:
        vertical_rate = _num(raw.get("geom_rate"))
    emergency = _clean_text(raw.get("emergency"))
    if emergency is not None and emergency.lower() == "none":
        emergency = None
    db_flags = _num(raw.get("dbFlags"))
    military = bool(int(db_flags) & 1) if db_flags is not None else False
    if force_military:
        military = True
    spi_raw = raw.get("spi")
    spi = bool(spi_raw) if isinstance(spi_raw, (bool, int, float)) else None

    record = {
        "hex": hex_code,
        "callsign": _clean_text(raw.get("flight")),
        "registration": _clean_text(raw.get("r")),
        "aircraft_type": _clean_text(raw.get("t")),
        "category": _clean_text(raw.get("category")),
        "lat": round(lat, 5) if lat is not None else None,
        "lon": round(lon, 5) if lon is not None else None,
        "alt_baro_ft": alt_baro,
        "alt_geom_ft": alt_geom,
        "on_ground": on_ground,
        "ground_speed_kt": _tidy(_num(raw.get("gs")), 1),
        "track_deg": _tidy(_num(raw.get("track")), 1),
        "vertical_rate_fpm": _tidy(vertical_rate, 0),
        "squawk": _clean_text(raw.get("squawk")),
        "emergency": emergency,
        "military": military,
        "spi": spi,
        "origin_country": None,
        "seen_pos_seconds": _tidy(_num(raw.get("seen_pos")), 2),
        "seen_seconds": _tidy(_num(raw.get("seen")), 2),
        "position_source": _clean_text(raw.get("type")),
        "source": ADSB_PROVIDER,
    }
    return _with_position(record, center)


def _normalize_opensky(
    state: Any,
    *,
    response_time: float | None = None,
    center: tuple[float, float] | None = None,
) -> dict | None:
    if not isinstance(state, (list, tuple)) or len(state) < 17:
        return None
    hex_code = str(state[0] or "").strip().lower()
    if not hex_code:
        return None
    lat = _num(state[6])
    lon = _num(state[5])
    if lat is not None and not -90.0 <= lat <= 90.0:
        lat = None
    if lon is not None and not -180.0 <= lon <= 180.0:
        lon = None

    alt_baro_m = _num(state[7])
    alt_geom_m = _num(state[13])
    alt_baro = _tidy(alt_baro_m * M_TO_FT, 1) if alt_baro_m is not None else None
    alt_geom = _tidy(alt_geom_m * M_TO_FT, 1) if alt_geom_m is not None else None
    on_ground = bool(state[8]) if isinstance(state[8], bool) else None
    velocity = _num(state[9])
    vertical_rate = _num(state[11])
    spi_raw = state[15]
    spi = bool(spi_raw) if isinstance(spi_raw, (bool, int, float)) else None

    position_source: str | None = None
    pos_raw = state[16] if len(state) > 16 else None
    pos_number = _num(pos_raw)
    if pos_number is not None and float(pos_number).is_integer():
        position_source = _OPENSKY_POSITION_SOURCES.get(int(pos_number), str(int(pos_number)))
    else:
        position_source = _clean_text(pos_raw)

    time_position = _num(state[3])
    last_contact = _num(state[4])
    seen_pos = (
        round(max(0.0, response_time - time_position), 2)
        if response_time is not None and time_position is not None
        else None
    )
    seen = (
        round(max(0.0, response_time - last_contact), 2)
        if response_time is not None and last_contact is not None
        else None
    )

    record = {
        "hex": hex_code,
        "callsign": _clean_text(state[1]),
        "registration": None,
        "aircraft_type": None,
        "category": None,
        "lat": round(lat, 5) if lat is not None else None,
        "lon": round(lon, 5) if lon is not None else None,
        "alt_baro_ft": alt_baro,
        "alt_geom_ft": alt_geom,
        "on_ground": on_ground,
        "ground_speed_kt": _tidy(velocity * MS_TO_KT, 1) if velocity is not None else None,
        "track_deg": _tidy(_num(state[10]), 1),
        "vertical_rate_fpm": (
            _tidy(vertical_rate * MS_TO_FPM, 0) if vertical_rate is not None else None
        ),
        "squawk": _clean_text(state[14]),
        "emergency": None,
        "military": False,
        "spi": spi,
        "origin_country": _clean_text(state[2]),
        "seen_pos_seconds": seen_pos,
        "seen_seconds": seen,
        "position_source": position_source,
        "source": OPENSKY_PROVIDER,
    }
    return _with_position(record, center)


def _sort_by_distance(records: list[dict]) -> list[dict]:
    return sorted(
        records,
        key=lambda r: (
            r["distance_km"] if r["distance_km"] is not None else float("inf"),
            r["hex"],
        ),
    )


# ── service ─────────────────────────────────────────────────────────────────────


class FlightService:
    def __init__(
        self,
        services: Any,
        *,
        transport: HttpTransport | None = None,
        clock=time.time,
        sleep=time.sleep,
        monotonic=time.monotonic,
    ) -> None:
        self.services = services
        self.clock = clock
        self.cache_ttl = _int_setting(services, "cache_ttl_seconds", 15, 0, 3600)
        self.min_interval = _int_setting(services, "min_request_interval_ms", 1000, 0, 60000) / 1000.0
        self.timeout = float(_int_setting(services, "request_timeout_seconds", 15, 5, 60))
        try:
            self.flight_provider = _check_lookup_provider(
                _raw_setting(services, "flight_provider", "adsb")
            )
        except ValueError:
            # An unknown configured value falls back to the existing adsb.lol lookup.
            self.flight_provider = "adsb"
        self.transport = transport or HttpTransport(
            services,
            timeout=self.timeout,
            sleep=sleep,
            monotonic=monotonic,
            wall_clock=clock,
            redact=self._redact,
        )
        try:
            data_dir = services.data_dir
        except Exception:  # pragma: no cover - defensive
            data_dir = None
        self.cache = SqliteCache(data_dir, clock=clock) if data_dir is not None else None

    # -- secrets & token cache -------------------------------------------------

    def _redact(self, text: str) -> str:
        redacted = str(text)
        redaction = getattr(self.services, "redaction", None)
        if redaction is not None:
            try:
                redacted = str(redaction.redact(redacted))
            except Exception:
                pass
        for value in (
            self._secret("EVA_OPENSKY_CLIENT_ID"),
            self._secret("EVA_OPENSKY_CLIENT_SECRET"),
            self._secret("EVA_ADSB_LOL_API_KEY"),
            _str_setting(self.services, "opensky_password"),
        ):
            if value and len(value) >= 4:
                redacted = redacted.replace(value, "***")
        return redacted

    def _secret(self, name: str) -> str:
        secrets = getattr(self.services, "secrets", None)
        if secrets is None:
            return ""
        try:
            value = secrets.get(name)
        except Exception:  # noqa: BLE001 - an undeclared name must not break a query
            return ""
        return str(value or "").strip()

    def _cached_token(self, client_id: str) -> str | None:
        now = float(self.clock())
        with _TOKEN_LOCK:
            hit = _TOKEN_CACHE.get(client_id)
            if hit is not None and hit[1] > now + 5.0:
                return hit[0]
            if hit is not None:
                _TOKEN_CACHE.pop(client_id, None)
        return None

    def _store_token(self, client_id: str, token: str, expires_at: float) -> None:
        with _TOKEN_LOCK:
            _TOKEN_CACHE[client_id] = (token, expires_at)

    def _forget_token(self, client_id: str) -> None:
        with _TOKEN_LOCK:
            _TOKEN_CACHE.pop(client_id, None)

    def _opensky_credentials(self) -> tuple[str, str]:
        return (
            self._secret("EVA_OPENSKY_CLIENT_ID"),
            self._secret("EVA_OPENSKY_CLIENT_SECRET"),
        )

    def _opensky_basic_auth(self) -> tuple[str | None, list[str]]:
        """Legacy HTTP Basic auth from the optional opensky_username/password settings.

        OpenSky's current REST documentation says basic auth is deprecated and only older
        accounts still accept it; OAuth2 client credentials are preferred when configured.
        """
        username = _str_setting(self.services, "opensky_username")
        password = _str_setting(self.services, "opensky_password")
        if not username and not password:
            return None, []
        if not username or not password:
            return None, [
                "OpenSky basic auth is only half configured (needs both opensky_username and "
                "opensky_password); using anonymous OpenSky access."
            ]
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        return f"Basic {token}", []

    def _opensky_token(self) -> tuple[str | None, list[str]]:
        """Return ``(access_token or None, notes)`` for OpenSky."""
        notes: list[str] = []
        client_id, client_secret = self._opensky_credentials()
        if not client_id and not client_secret:
            return None, notes
        if not client_id or not client_secret:
            notes.append(
                "OpenSky OAuth is only half configured (needs both EVA_OPENSKY_CLIENT_ID "
                "and EVA_OPENSKY_CLIENT_SECRET); using anonymous OpenSky access."
            )
            return None, notes
        cached = self._cached_token(client_id)
        if cached is not None:
            return cached, notes
        form = urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
            }
        ).encode("utf-8")
        try:
            _, _, raw = self.transport.request(
                "opensky-auth",
                "POST",
                OPENSKY_TOKEN_URL,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                content=form,
                min_interval=0.0,
                include_detail=False,
            )
        except FetchError as exc:
            notes.append(
                f"OpenSky OAuth token request failed ({_short_reason(exc)}); using anonymous "
                "OpenSky access."
            )
            return None, notes
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            payload = None
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token.strip():
            notes.append(
                "OpenSky OAuth token response had no access_token; using anonymous OpenSky access."
            )
            return None, notes
        expires_in = _num(payload.get("expires_in")) or 300.0
        lifetime = max(30.0, float(expires_in) - 30.0)
        self._store_token(client_id, token.strip(), float(self.clock()) + lifetime)
        return token.strip(), notes

    # -- upstream calls ---------------------------------------------------------

    def _adsb_get(self, path: str) -> dict:
        headers: dict[str, str] = {}
        api_key = self._secret("EVA_ADSB_LOL_API_KEY")
        if api_key:
            headers["x-api-key"] = api_key
        payload, _ = self.transport.get_json(
            ADSB_PROVIDER,
            ADSB_BASE + path,
            headers=headers or None,
            min_interval=self.min_interval,
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("ac"), list):
            raise FetchError(
                f"{ADSB_PROVIDER}: unexpected response shape",
                provider=ADSB_PROVIDER,
                kind="parse",
            )
        return payload

    def _adsb_aircraft(
        self,
        payload: Mapping[str, Any],
        *,
        center: tuple[float, float] | None = None,
        force_military: bool = False,
    ) -> list[dict]:
        records: list[dict] = []
        for raw in payload.get("ac") or []:
            record = _normalize_adsb(raw, center=center, force_military=force_military)
            if record is not None:
                records.append(record)
        return records

    @staticmethod
    def _adsb_total(payload: Mapping[str, Any]) -> int:
        total = _int_or_none(payload.get("total"))
        if total is not None:
            return total
        return len(payload.get("ac") or [])

    @staticmethod
    def _adsb_time(payload: Mapping[str, Any]) -> str | None:
        now = _num(payload.get("now"))
        return _iso(now / 1000.0) if now is not None else None

    def _opensky_states(
        self,
        lamin: float | None = None,
        lomin: float | None = None,
        lamax: float | None = None,
        lomax: float | None = None,
        *,
        icao24: str | None = None,
    ) -> dict:
        query_params: dict[str, str] = {}
        if any(value is not None for value in (lamin, lomin, lamax, lomax)):
            query_params.update(
                {
                    "lamin": f"{float(lamin):.6f}",
                    "lomin": f"{float(lomin):.6f}",
                    "lamax": f"{float(lamax):.6f}",
                    "lomax": f"{float(lomax):.6f}",
                }
            )
        if icao24 is not None:
            query_params["icao24"] = str(icao24)
        query = urlencode(query_params)
        url = f"{OPENSKY_BASE}/api/states/all" + (f"?{query}" if query else "")
        notes: list[str] = []
        client_id, _ = self._opensky_credentials()
        token, token_notes = self._opensky_token()
        notes.extend(token_notes)
        basic_header, basic_notes = self._opensky_basic_auth()
        notes.extend(basic_notes)
        auth_header = f"Bearer {token}" if token else basic_header
        payload: Any = None
        resp_headers: dict[str, str] = {}
        for attempt in range(2):
            headers = {"Authorization": auth_header} if auth_header else None
            try:
                payload, resp_headers = self.transport.get_json(
                    OPENSKY_PROVIDER,
                    url,
                    headers=headers,
                    min_interval=self.min_interval,
                )
                break
            except FetchError as exc:
                if exc.status == 401 and token and attempt == 0:
                    self._forget_token(client_id)
                    token, retry_notes = self._opensky_token()
                    notes.extend(retry_notes)
                    auth_header = f"Bearer {token}" if token else basic_header
                    continue
                raise
        if not isinstance(payload, dict) or "states" not in payload:
            raise FetchError(
                f"{OPENSKY_PROVIDER}: unexpected response shape",
                provider=OPENSKY_PROVIDER,
                kind="parse",
            )
        states = payload.get("states")
        if states is None:
            states = []
        if not isinstance(states, list):
            raise FetchError(
                f"{OPENSKY_PROVIDER}: states field is not a list",
                provider=OPENSKY_PROVIDER,
                kind="parse",
            )
        return {
            "states": states,
            "time": _num(payload.get("time")),
            "notes": notes,
            "rate_limit_remaining": _int_or_none(_header(resp_headers, "x-rate-limit-remaining")),
        }

    # -- errors -----------------------------------------------------------------

    @staticmethod
    def _flight_error(provider: str, exc: FetchError) -> FlightError:
        if exc.kind == "rate_limit":
            reason = "rate_limited"
        elif exc.kind == "auth":
            reason = "upstream_auth"
        else:
            reason = "upstream_unavailable"
        return FlightError(
            f"Could not fetch flight data from {_provider_label(provider)}: "
            f"{_short_reason(exc)}.",
            reason=reason,
            retry_after=exc.retry_after if exc.kind == "rate_limit" else None,
        )

    @staticmethod
    def _combined_error(
        first: tuple[str, FetchError | None], second: tuple[str, FetchError | None]
    ) -> FlightError:
        pairs = [(name, exc) for name, exc in (first, second) if exc is not None]
        parts = "; ".join(
            f"{_provider_label(name)}: {_short_reason(exc)}" for name, exc in pairs
        )
        kinds = {exc.kind for _, exc in pairs}
        if "rate_limit" in kinds:
            reason = "rate_limited"
        elif "auth" in kinds:
            reason = "upstream_auth"
        else:
            reason = "upstream_unavailable"
        retry_after = max(
            (exc.retry_after for _, exc in pairs if exc.retry_after is not None),
            default=None,
        )
        return FlightError(
            f"Flight data unavailable ({parts}).", reason=reason, retry_after=retry_after
        )

    # -- result envelope & cache ------------------------------------------------

    def _finalize(
        self,
        *,
        all_aircraft: list[dict],
        limit: int | None,
        query: dict,
        source: str,
        total_reported: int | None,
        source_time: str | None,
        notes: list[str] | None = None,
        rate_limit_remaining: int | None = None,
        extra: dict | None = None,
    ) -> dict:
        matched = len(all_aircraft)
        selected = all_aircraft[:limit] if limit is not None else list(all_aircraft)
        result: dict[str, Any] = {
            "query": query,
            "count": len(selected),
            "matched": matched,
            "total_reported": total_reported,
            "truncated": matched > len(selected),
            "aircraft": selected,
            "source": source,
            "source_time": source_time,
            "fetched_at": _iso(self.clock()),
            "cached": False,
            "rate_limit_remaining": rate_limit_remaining,
            "notes": list(notes or []),
            "disclosure": DISCLOSURE,
        }
        if limit is not None:
            result["limit"] = limit
        if extra:
            result.update(extra)
        return result

    def _cached(self, key: str | None, fetch) -> dict:
        ttl = self.cache_ttl
        if self.cache is not None and ttl > 0 and key:
            hit = self.cache.get(key, ttl)
            if hit is not None:
                value, fresh = hit
                if fresh and isinstance(value, dict):
                    result = dict(value)
                    result["cached"] = True
                    return result
        result = dict(fetch())
        result["cached"] = False
        if self.cache is not None and ttl > 0 and key:
            self.cache.set(key, {k: v for k, v in result.items() if k != "cached"}, ttl)
        return result

    # -- point/box gathering ----------------------------------------------------

    def _gather_near(
        self, lat: float, lon: float, radius_km: float, source: str
    ) -> dict:
        notes: list[str] = []
        adsb_error: FetchError | None = None
        if source in ("auto", ADSB_PROVIDER):
            try:
                radius_nm = radius_to_nm(radius_km)
                payload = self._adsb_get(f"/v2/point/{lat:.5f}/{lon:.5f}/{radius_nm}")
                records = self._adsb_aircraft(payload, center=(lat, lon))
                filtered = [
                    r
                    for r in records
                    if r["distance_km"] is not None and r["distance_km"] <= radius_km + 1e-9
                ]
                return {
                    "aircraft": _sort_by_distance(filtered),
                    "source": ADSB_PROVIDER,
                    "total_reported": self._adsb_total(payload),
                    "source_time": self._adsb_time(payload),
                    "notes": notes,
                    "rate_limit_remaining": None,
                }
            except FetchError as exc:
                if source == ADSB_PROVIDER:
                    raise self._flight_error(ADSB_PROVIDER, exc) from exc
                adsb_error = exc
                notes.append(
                    f"adsb.lol unavailable ({_short_reason(exc)}); fell back to OpenSky."
                )
        try:
            boxes = bbox_around(lat, lon, radius_km)
            merged: list[dict] = []
            seen: set[str] = set()
            raw_total = 0
            source_times: list[float] = []
            remaining: int | None = None
            for lamin, lomin, lamax, lomax in boxes:
                result = self._opensky_states(lamin, lomin, lamax, lomax)
                notes.extend(result["notes"])
                if result["time"] is not None:
                    source_times.append(result["time"])
                if result["rate_limit_remaining"] is not None:
                    remaining = result["rate_limit_remaining"]
                raw_total += len(result["states"])
                for state in result["states"]:
                    record = _normalize_opensky(
                        state, response_time=result["time"], center=(lat, lon)
                    )
                    if record is None or record["distance_km"] is None:
                        continue
                    if record["hex"] in seen:
                        continue
                    seen.add(record["hex"])
                    if record["distance_km"] <= radius_km + 1e-9:
                        merged.append(record)
            return {
                "aircraft": _sort_by_distance(merged),
                "source": OPENSKY_PROVIDER,
                "total_reported": raw_total,
                "source_time": _iso(max(source_times)) if source_times else None,
                "notes": notes,
                "rate_limit_remaining": remaining,
            }
        except FetchError as exc:
            if source == OPENSKY_PROVIDER:
                raise self._flight_error(OPENSKY_PROVIDER, exc) from exc
            raise self._combined_error(
                (ADSB_PROVIDER, adsb_error), (OPENSKY_PROVIDER, exc)
            ) from exc

    # -- public tools -----------------------------------------------------------

    def near(
        self,
        lat: Any,
        lon: Any,
        radius_km: Any = 50.0,
        limit: Any = 25,
        source: Any = "auto",
    ) -> dict:
        lat = _check_lat(lat)
        lon = _check_lon(lon)
        radius_km = _check_radius(radius_km)
        limit = _check_limit(limit)
        source = _check_source(source)
        cache_key = (
            f"fr:v1:near:{lat:.5f}:{lon:.5f}:{radius_km:.3f}:{limit}:{source}"
        )

        def fetch() -> dict:
            data = self._gather_near(lat, lon, radius_km, source)
            query = {
                "lat": lat,
                "lon": lon,
                "radius_km": radius_km,
                "radius_nm": radius_to_nm(radius_km),
                "limit": limit,
                "source_requested": source,
            }
            return self._finalize(
                all_aircraft=data["aircraft"],
                limit=limit,
                query=query,
                source=data["source"],
                total_reported=data["total_reported"],
                source_time=data["source_time"],
                notes=data["notes"],
                rate_limit_remaining=data["rate_limit_remaining"],
            )

        return self._cached(cache_key, fetch)

    def box(
        self,
        lamin: Any,
        lomin: Any,
        lamax: Any,
        lomax: Any,
        limit: Any = 50,
        source: Any = "auto",
    ) -> dict:
        lamin = _check_lat(lamin, "lamin")
        lamax = _check_lat(lamax, "lamax")
        lomin = _check_lon(lomin, "lomin")
        lomax = _check_lon(lomax, "lomax")
        if not lamin < lamax:
            raise ValueError("lamin must be less than lamax")
        if not lomin < lomax:
            raise ValueError("lomin must be less than lomax")
        limit = _check_limit(limit)
        source = _check_source(source)
        center_lat = (lamin + lamax) / 2.0
        center_lon = (lomin + lomax) / 2.0
        cache_key = (
            f"fr:v1:box:{lamin:.5f}:{lomin:.5f}:{lamax:.5f}:{lomax:.5f}:{limit}:{source}"
        )

        def gather_opensky() -> dict:
            result = self._opensky_states(lamin, lomin, lamax, lomax)
            records: list[dict] = []
            for state in result["states"]:
                record = _normalize_opensky(
                    state, response_time=result["time"], center=(center_lat, center_lon)
                )
                if record is None or record["lat"] is None or record["lon"] is None:
                    continue
                if lamin <= record["lat"] <= lamax and lomin <= record["lon"] <= lomax:
                    records.append(record)
            return {
                "aircraft": _sort_by_distance(records),
                "source": OPENSKY_PROVIDER,
                "total_reported": len(result["states"]),
                "source_time": _iso(result["time"]),
                "notes": result["notes"],
                "rate_limit_remaining": result["rate_limit_remaining"],
            }

        def gather_adsb() -> dict:
            clat, clon, radius_nm = box_center_radius_nm(lamin, lomin, lamax, lomax)
            if radius_nm > MAX_ADSB_RADIUS_NM:
                raise ValueError(
                    "box is too large for adsb.lol (its /v2/point query covers at most "
                    f"{MAX_ADSB_RADIUS_NM} nm / {MAX_RADIUS_KM:g} km); use source='opensky' "
                    "or a smaller box"
                )
            payload = self._adsb_get(f"/v2/point/{clat:.5f}/{clon:.5f}/{radius_nm}")
            records = self._adsb_aircraft(payload, center=(center_lat, center_lon))
            filtered = [
                r
                for r in records
                if r["lat"] is not None
                and r["lon"] is not None
                and lamin <= r["lat"] <= lamax
                and lomin <= r["lon"] <= lomax
            ]
            return {
                "aircraft": _sort_by_distance(filtered),
                "source": ADSB_PROVIDER,
                "total_reported": self._adsb_total(payload),
                "source_time": self._adsb_time(payload),
                "notes": [],
                "rate_limit_remaining": None,
            }

        def fetch() -> dict:
            notes: list[str] = []
            if source == OPENSKY_PROVIDER:
                try:
                    data = gather_opensky()
                except FetchError as exc:
                    raise self._flight_error(OPENSKY_PROVIDER, exc) from exc
            elif source == ADSB_PROVIDER:
                try:
                    data = gather_adsb()
                except FetchError as exc:
                    raise self._flight_error(ADSB_PROVIDER, exc) from exc
            else:
                try:
                    data = gather_opensky()
                except FetchError as opensky_exc:
                    _, _, radius_nm = box_center_radius_nm(lamin, lomin, lamax, lomax)
                    if radius_nm > MAX_ADSB_RADIUS_NM:
                        if opensky_exc.kind == "rate_limit":
                            reason = "rate_limited"
                        elif opensky_exc.kind == "auth":
                            reason = "upstream_auth"
                        else:
                            reason = "upstream_unavailable"
                        raise FlightError(
                            "Flight data unavailable: OpenSky "
                            f"{_short_reason(opensky_exc)}; this box is too large for the "
                            f"adsb.lol fallback (its circle query is limited to "
                            f"{MAX_ADSB_RADIUS_NM} nm / {MAX_RADIUS_KM:g} km).",
                            reason=reason,
                            retry_after=(
                                opensky_exc.retry_after
                                if opensky_exc.kind == "rate_limit"
                                else None
                            ),
                        ) from opensky_exc
                    try:
                        data = gather_adsb()
                        data["notes"] = [
                            f"OpenSky unavailable ({_short_reason(opensky_exc)}); "
                            "fell back to adsb.lol."
                        ] + data["notes"]
                    except FetchError as adsb_exc:
                        raise self._combined_error(
                            (OPENSKY_PROVIDER, opensky_exc), (ADSB_PROVIDER, adsb_exc)
                        ) from adsb_exc
            query = {
                "lamin": lamin,
                "lomin": lomin,
                "lamax": lamax,
                "lomax": lomax,
                "center": {"lat": round(center_lat, 5), "lon": round(center_lon, 5)},
                "limit": limit,
                "source_requested": source,
            }
            return self._finalize(
                all_aircraft=data["aircraft"],
                limit=limit,
                query=query,
                source=data["source"],
                total_reported=data["total_reported"],
                source_time=data["source_time"],
                notes=data["notes"],
                rate_limit_remaining=data["rate_limit_remaining"],
            )

        return self._cached(cache_key, fetch)

    def _adsb_lookup_data(self, kind: str, value: str) -> dict:
        paths = {
            "hex": "/v2/hex/",
            "callsign": "/v2/callsign/",
            "registration": "/v2/reg/",
        }
        payload = self._adsb_get(paths[kind] + quote(value, safe=""))
        records = self._adsb_aircraft(payload)
        records.sort(key=lambda r: r["hex"])
        return {
            "aircraft": records,
            "source": ADSB_PROVIDER,
            "total_reported": self._adsb_total(payload),
            "source_time": self._adsb_time(payload),
            "notes": [],
            "rate_limit_remaining": None,
        }

    def _opensky_lookup_data(self, kind: str, value: str) -> dict:
        if kind == "registration":
            raise FlightError(
                "OpenSky state vectors do not include aircraft registration; use hex or "
                "callsign with provider='opensky', or provider='adsb' for registration lookups.",
                reason="unsupported_lookup",
            )
        notes: list[str] = []
        if kind == "hex":
            result = self._opensky_states(icao24=value)
            states = result["states"]
            records = [
                record
                for state in states
                if (record := _normalize_opensky(state, response_time=result["time"])) is not None
                and record["hex"] == value
            ]
            notes.extend(result["notes"])
        else:
            # OpenSky has no callsign query parameter: fetch the current snapshot and filter.
            result = self._opensky_states()
            states = result["states"]
            wanted = "".join(value.split()).upper()
            records = []
            for state in states:
                record = _normalize_opensky(state, response_time=result["time"])
                if record is None:
                    continue
                callsign = "".join((record.get("callsign") or "").split()).upper()
                if callsign == wanted:
                    records.append(record)
            notes.extend(result["notes"])
            notes.append(
                "OpenSky has no callsign search parameter; searched all current state vectors "
                "(all states)."
            )
        records.sort(key=lambda r: r["hex"])
        return {
            "aircraft": records,
            "source": OPENSKY_PROVIDER,
            "total_reported": len(states),
            "source_time": _iso(result["time"]),
            "notes": notes,
            "rate_limit_remaining": result["rate_limit_remaining"],
        }

    def _registration_fallback_error(self, exc: FetchError) -> FlightError:
        reason = {
            "rate_limit": "rate_limited",
            "auth": "upstream_auth",
        }.get(exc.kind, "upstream_unavailable")
        return FlightError(
            f"Flight data unavailable: adsb.lol: {_short_reason(exc)}; OpenSky state vectors "
            "do not include aircraft registration, so it cannot be used as a fallback.",
            reason=reason,
            retry_after=exc.retry_after if exc.kind == "rate_limit" else None,
        )

    def lookup(
        self,
        icao_hex: Any = None,
        callsign: Any = None,
        registration: Any = None,
        provider: Any = None,
    ) -> dict:
        candidates = [
            ("hex", icao_hex),
            ("callsign", callsign),
            ("registration", registration),
        ]
        provided = [
            (kind, str(value).strip())
            for kind, value in candidates
            if value is not None and str(value).strip()
        ]
        if len(provided) != 1:
            raise ValueError("Provide exactly one of hex, callsign, or registration")
        kind, raw_value = provided[0]
        value = _validate_lookup(kind, raw_value)
        policy = _check_lookup_provider(provider, default=self.flight_provider)
        cache_key = (
            f"fr:v1:lookup:{kind}:{value}"
            if policy == "adsb"
            else f"fr:v1:lookup:{policy}:{kind}:{value}"
        )

        def fetch() -> dict:
            notes: list[str] = []
            if policy == "opensky":
                try:
                    data = self._opensky_lookup_data(kind, value)
                except FetchError as exc:
                    raise self._flight_error(OPENSKY_PROVIDER, exc) from exc
            elif policy == "adsb":
                try:
                    data = self._adsb_lookup_data(kind, value)
                except FetchError as exc:
                    raise self._flight_error(ADSB_PROVIDER, exc) from exc
            else:
                try:
                    data = self._adsb_lookup_data(kind, value)
                except FetchError as adsb_exc:
                    if kind == "registration":
                        raise self._registration_fallback_error(adsb_exc) from adsb_exc
                    try:
                        data = self._opensky_lookup_data(kind, value)
                    except FetchError as opensky_exc:
                        raise self._combined_error(
                            (ADSB_PROVIDER, adsb_exc), (OPENSKY_PROVIDER, opensky_exc)
                        ) from opensky_exc
                    notes.append(
                        f"adsb.lol unavailable ({_short_reason(adsb_exc)}); fell back to OpenSky."
                    )
            result = self._finalize(
                all_aircraft=data["aircraft"],
                limit=None,
                query={
                    "kind": kind,
                    "value": value,
                    "source_requested": _requested_label(policy),
                },
                source=data["source"],
                total_reported=data["total_reported"],
                source_time=data["source_time"],
                notes=notes + list(data.get("notes") or []),
                rate_limit_remaining=data.get("rate_limit_remaining"),
            )
            result["found"] = bool(data["aircraft"])
            return result

        return self._cached(cache_key, fetch)

    def military(
        self,
        lat: Any = None,
        lon: Any = None,
        radius_km: Any = None,
        limit: Any = 50,
    ) -> dict:
        if (lat is None) != (lon is None):
            raise ValueError("Provide both lat and lon, or neither")
        center: tuple[float, float] | None = None
        radius: float | None = None
        if lat is not None:
            lat = _check_lat(lat)
            lon = _check_lon(lon)
            radius = 100.0 if radius_km is None else _check_radius(radius_km)
            center = (lat, lon)
        elif radius_km is not None:
            raise ValueError("radius_km requires both lat and lon")
        limit = _check_limit(limit)
        filter_key = "" if center is None else f":{lat:.5f}:{lon:.5f}:{radius:.3f}"
        cache_key = f"fr:v1:mil{filter_key}:{limit}"

        def fetch() -> dict:
            try:
                payload = self._adsb_get("/v2/mil")
            except FetchError as exc:
                raise self._flight_error(ADSB_PROVIDER, exc) from exc
            records = self._adsb_aircraft(
                payload, center=center, force_military=True
            )
            if center is not None:
                records = [
                    r
                    for r in records
                    if r["distance_km"] is not None and r["distance_km"] <= radius + 1e-9
                ]
                records = _sort_by_distance(records)
            else:
                records.sort(key=lambda r: r["hex"])
            query = {
                "lat": lat,
                "lon": lon,
                "radius_km": radius,
                "limit": limit,
                "source_requested": ADSB_PROVIDER,
            }
            return self._finalize(
                all_aircraft=records,
                limit=limit,
                query=query,
                source=ADSB_PROVIDER,
                total_reported=self._adsb_total(payload),
                source_time=self._adsb_time(payload),
                notes=[
                    "Military aircraft are identified by adsb.lol's database flag "
                    "(dbFlags bit 1); markings are incomplete and some state or military "
                    "operators are not flagged. OpenSky state vectors carry no military flag."
                ],
            )

        return self._cached(cache_key, fetch)

    def airport(
        self,
        code: Any,
        radius_km: Any = 15.0,
        limit: Any = 25,
        source: Any = "auto",
    ) -> dict:
        text = normalize_code(code)
        if not re.fullmatch(r"[A-Z0-9]{3,4}", text):
            raise ValueError(
                "airport must be a 3-letter IATA or 4-letter ICAO code (e.g. LHR or EGLL)"
            )
        radius_km = _check_radius(radius_km)
        limit = _check_limit(limit)
        source = _check_source(source)
        cache_key = f"fr:v1:airport:{text}:{radius_km:.3f}:{limit}:{source}"

        def fetch() -> dict:
            airport = lookup_airport(text)
            if airport is None:
                raise FlightError(
                    f"No airport matches '{text}' in the bundled airport table "
                    f"({airport_count()} scheduled-service airports with IATA/ICAO codes). "
                    "Use flights_near with coordinates instead.",
                    reason="not_found",
                )
            data = self._gather_near(airport["lat"], airport["lon"], radius_km, source)
            query = {
                "airport": text,
                "radius_km": radius_km,
                "radius_nm": radius_to_nm(radius_km),
                "limit": limit,
                "source_requested": source,
            }
            return self._finalize(
                all_aircraft=data["aircraft"],
                limit=limit,
                query=query,
                source=data["source"],
                total_reported=data["total_reported"],
                source_time=data["source_time"],
                notes=data["notes"],
                rate_limit_remaining=data["rate_limit_remaining"],
                extra={"airport": airport},
            )

        return self._cached(cache_key, fetch)
