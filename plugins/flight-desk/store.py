"""Flight data sources for the flight-desk plugin.

FlightAware AeroAPI v4 (https://aeroapi.flightaware.com/aeroapi, ``x-apikey``
header) is the primary provider. Aviationstack
(https://api.aviationstack.com/v1, ``access_key`` query parameter) is an optional
fallback when its key is configured. Tests inject a ``fetcher(url, headers)``
returning decoded JSON so nothing touches the network. Keys are read from plugin
settings or profile secrets (``FLIGHTAWARE_API_KEY`` / ``AVIATIONSTACK_API_KEY``),
are never echoed and are redacted from error messages. URLs are never included in
errors because Aviationstack carries its key in the query string.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

USER_AGENT = "EvaFlightDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
AEROAPI_BASE = "https://aeroapi.flightaware.com/aeroapi"
AVIATIONSTACK_BASE = "https://api.aviationstack.com/v1"
MAX_BODY_BYTES = 4 * 1024 * 1024
ERROR_DETAIL_LIMIT = 180

BOARD_PAST_HOURS = 6
BOARD_FUTURE_HOURS = 18
BOARD_MAX_LIMIT = 50
ALLOWED_PROVIDERS = ("flightaware", "aviationstack")

DEFAULTS: dict[str, Any] = {
    "flightaware_api_key": "",
    "aviationstack_api_key": "",
    "request_timeout_seconds": 20,
}

_IDENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_AIRPORT = re.compile(r"^[A-Za-z0-9]{3,4}$")
_AV_ICAO_FLIGHT = re.compile(r"^[A-Z]{3}\d{1,4}[A-Z]?$")

Fetcher = Callable[[str, dict[str, str]], Any]


class FlightError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_or_float(value: Any) -> int | float | None:
    number = _num(value)
    if number is None:
        return None
    return int(number) if float(number).is_integer() else number


def redact(text: Any, *keys: str) -> str:
    """Remove credential values from text destined for an error message."""
    out = str(text or "")
    for key in keys:
        if key:
            out = out.replace(key, "[REDACTED]")
    return out


def _short(text: Any) -> str:
    value = " ".join(str(text or "").split())
    if len(value) > ERROR_DETAIL_LIMIT:
        return value[: ERROR_DETAIL_LIMIT - 1] + "…"
    return value


def error_detail(raw: Any, *keys: str) -> str:
    """Short, key-redacted detail from an upstream JSON error body."""
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = json.loads(bytes(raw).decode("utf-8", "replace"))
        except (ValueError, TypeError):
            return ""
    if not isinstance(raw, dict):
        return ""
    parts: list[str] = []
    err = raw.get("error")
    if isinstance(err, dict):
        code = _clean(err.get("code"))
        message = _clean(err.get("message"))
        parts = [part for part in (code, message) if part]
    elif isinstance(err, str):
        parts = [_clean(err) or ""]
    elif any(key in raw for key in ("title", "reason", "detail", "status")):
        parts = [
            part
            for part in (
                _clean(raw.get("title")),
                _clean(raw.get("reason")),
                _clean(raw.get("detail")),
            )
            if part
        ]
    else:
        message = _clean(raw.get("message")) or _clean(raw.get("detail"))
        if message:
            parts = [message]
    return _short(redact(": ".join(parts), *keys))


def _ts(value: Any) -> float | None:
    text = _clean(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _first_ts(*values: Any) -> float:
    for value in values:
        stamp = _ts(value)
        if stamp is not None:
            return stamp
    return float("inf")


def _minutes_from_seconds(value: Any) -> int | None:
    seconds = _num(value)
    if seconds is None:
        return None
    return int(round(float(seconds) / 60.0))


def _minutes(value: Any) -> int | None:
    number = _num(value)
    if number is None:
        return None
    return int(round(float(number)))


def _clean_ident(ident: Any) -> str:
    raw = str(ident or "").strip()
    if not raw or not _IDENT.fullmatch(raw):
        raise FlightError(
            "ident must be a flight ident, registration or fa_flight_id "
            "(1-64 letters, digits, '-' or '_').",
            reason="invalid_arguments",
        )
    return raw


def _clean_airport(airport: Any) -> str:
    raw = str(airport or "").strip().upper()
    if not _AIRPORT.fullmatch(raw):
        raise FlightError("airport must be a 3-4 character IATA or ICAO code.", reason="invalid_arguments")
    return raw


def _clean_direction(direction: Any) -> str:
    raw = str(direction or "").strip().lower()
    aliases = {"arrival": "arrivals", "departure": "departures"}
    raw = aliases.get(raw, raw)
    if raw not in ("arrivals", "departures"):
        raise FlightError("direction must be 'arrivals' or 'departures'.", reason="invalid_arguments")
    return raw


def _pick_best(rows: list[dict[str, Any]], now: float) -> dict[str, Any]:
    """Prefer an in-progress flight, otherwise the one scheduled nearest to now."""

    def score(row: dict[str, Any]) -> tuple[int, float]:
        status = str(row.get("status") or "").lower()
        start = _ts(
            row.get("actual_departure")
            or row.get("estimated_departure")
            or row.get("scheduled_departure")
        )
        end = _ts(
            row.get("actual_arrival")
            or row.get("estimated_arrival")
            or row.get("scheduled_arrival")
        )
        active = (
            "en route" in status
            or "in flight" in status
            or "departed" in status
            or (start is not None and end is not None and start <= now <= end)
        )
        reference = (
            _ts(row.get("scheduled_departure"))
            or start
            or _ts(row.get("scheduled_arrival"))
            or now
        )
        return (0 if active else 1, abs(reference - now))

    return min(rows, key=score)


def _fa_airport(ref: Any) -> dict[str, str | None]:
    ref = ref if isinstance(ref, dict) else {}
    iata = _clean(ref.get("code_iata"))
    icao = _clean(ref.get("code_icao"))
    return {
        "code": iata or icao or _clean(ref.get("code")),
        "iata": iata,
        "icao": icao,
        "name": _clean(ref.get("name")),
        "city": _clean(ref.get("city")),
    }


def normalize_flightaware_flight(raw: dict[str, Any]) -> dict[str, Any]:
    origin = _fa_airport(raw.get("origin"))
    destination = _fa_airport(raw.get("destination"))
    departure_delay = _num(raw.get("departure_delay"))
    arrival_delay = _num(raw.get("arrival_delay"))
    delay_seconds = departure_delay if departure_delay is not None else arrival_delay
    return {
        "ident": _clean(raw.get("ident")),
        "ident_icao": _clean(raw.get("ident_icao")),
        "ident_iata": _clean(raw.get("ident_iata")),
        "airline": _clean(
            raw.get("operator")
            or raw.get("operator_icao")
            or raw.get("operator_iata")
            or raw.get("registration")
        ),
        "operator": _clean(raw.get("operator")),
        "operator_icao": _clean(raw.get("operator_icao")),
        "operator_iata": _clean(raw.get("operator_iata")),
        "flight_number": _clean(raw.get("flight_number")),
        "registration": _clean(raw.get("registration")),
        "origin": origin["code"],
        "origin_icao": origin["icao"],
        "origin_iata": origin["iata"],
        "origin_name": origin["name"],
        "destination": destination["code"],
        "destination_icao": destination["icao"],
        "destination_iata": destination["iata"],
        "destination_name": destination["name"],
        "status": _clean(raw.get("status")),
        "scheduled_departure": _clean(raw.get("scheduled_out")) or _clean(raw.get("scheduled_off")),
        "scheduled_arrival": _clean(raw.get("scheduled_in")) or _clean(raw.get("scheduled_on")),
        "estimated_departure": _clean(raw.get("estimated_out")) or _clean(raw.get("estimated_off")),
        "estimated_arrival": _clean(raw.get("estimated_in")) or _clean(raw.get("estimated_on")),
        "actual_departure": _clean(raw.get("actual_out")) or _clean(raw.get("actual_off")),
        "actual_arrival": _clean(raw.get("actual_in")) or _clean(raw.get("actual_on")),
        "gate": _clean(raw.get("gate_origin")) or _clean(raw.get("gate_destination")),
        "gate_origin": _clean(raw.get("gate_origin")),
        "gate_destination": _clean(raw.get("gate_destination")),
        "terminal": _clean(raw.get("terminal_origin")) or _clean(raw.get("terminal_destination")),
        "terminal_origin": _clean(raw.get("terminal_origin")),
        "terminal_destination": _clean(raw.get("terminal_destination")),
        "delay_minutes": _minutes_from_seconds(delay_seconds),
        "departure_delay_minutes": _minutes_from_seconds(departure_delay),
        "arrival_delay_minutes": _minutes_from_seconds(arrival_delay),
        "cancelled": None if raw.get("cancelled") is None else bool(raw.get("cancelled")),
        "diverted": None if raw.get("diverted") is None else bool(raw.get("diverted")),
        "fa_flight_id": _clean(raw.get("fa_flight_id")),
        "aircraft_type": _clean(raw.get("aircraft_type")),
        "provider": "flightaware",
    }


def _av_section(section: Any) -> dict[str, Any]:
    section = section if isinstance(section, dict) else {}
    return {
        "iata": _clean(section.get("iata")),
        "icao": _clean(section.get("icao")),
        "name": _clean(section.get("airport")),
        "timezone": _clean(section.get("timezone")),
        "terminal": _clean(section.get("terminal")),
        "gate": _clean(section.get("gate")),
        "scheduled": _clean(section.get("scheduled")),
        "estimated": _clean(section.get("estimated")),
        "actual": _clean(section.get("actual")),
        "delay_minutes": _minutes(section.get("delay")),
    }


def normalize_aviationstack_flight(raw: dict[str, Any]) -> dict[str, Any]:
    departure = _av_section(raw.get("departure"))
    arrival = _av_section(raw.get("arrival"))
    airline = raw.get("airline") if isinstance(raw.get("airline"), dict) else {}
    flight = raw.get("flight") if isinstance(raw.get("flight"), dict) else {}
    ident = _clean(flight.get("iata")) or _clean(flight.get("icao")) or _clean(flight.get("number"))
    departure_delay = departure["delay_minutes"]
    arrival_delay = arrival["delay_minutes"]
    delay = departure_delay if departure_delay is not None else arrival_delay
    return {
        "ident": ident,
        "ident_icao": _clean(flight.get("icao")),
        "ident_iata": _clean(flight.get("iata")),
        "airline": _clean(airline.get("name"))
        or _clean(airline.get("iata"))
        or _clean(airline.get("icao")),
        "airline_iata": _clean(airline.get("iata")),
        "airline_icao": _clean(airline.get("icao")),
        "flight_number": _clean(flight.get("number")),
        "registration": None,
        "origin": departure["iata"] or departure["icao"] or departure["name"],
        "origin_icao": departure["icao"],
        "origin_iata": departure["iata"],
        "origin_name": departure["name"],
        "destination": arrival["iata"] or arrival["icao"] or arrival["name"],
        "destination_icao": arrival["icao"],
        "destination_iata": arrival["iata"],
        "destination_name": arrival["name"],
        "status": _clean(raw.get("flight_status")),
        "scheduled_departure": departure["scheduled"],
        "scheduled_arrival": arrival["scheduled"],
        "estimated_departure": departure["estimated"],
        "estimated_arrival": arrival["estimated"],
        "actual_departure": departure["actual"],
        "actual_arrival": arrival["actual"],
        "gate": departure["gate"] or arrival["gate"],
        "gate_origin": departure["gate"],
        "gate_destination": arrival["gate"],
        "terminal": departure["terminal"] or arrival["terminal"],
        "terminal_origin": departure["terminal"],
        "terminal_destination": arrival["terminal"],
        "delay_minutes": delay,
        "departure_delay_minutes": departure_delay,
        "arrival_delay_minutes": arrival_delay,
        "cancelled": None,
        "diverted": None,
        "flight_date": _clean(raw.get("flight_date")),
        "provider": "aviationstack",
    }


class FlightStore:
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

    # -- settings and keys -------------------------------------------------

    def _setting(self, key: str) -> Any:
        default = DEFAULTS[key]
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key, default)
        except Exception:  # noqa: BLE001 - settings must never break status
            return default
        return default if value is None else value

    def _timeout(self) -> float:
        raw = _num(self._setting("request_timeout_seconds"))
        value = int(raw) if raw is not None and float(raw).is_integer() else 20
        return float(max(5, min(60, value)))

    def _secret_for(self, provider: str) -> tuple[str, str | None]:
        if provider == "flightaware":
            setting_key, env_name = "flightaware_api_key", "FLIGHTAWARE_API_KEY"
        else:
            setting_key, env_name = "aviationstack_api_key", "AVIATIONSTACK_API_KEY"
        value = str(self._setting(setting_key) or "").strip()
        if value:
            return value, "settings"
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            try:
                env_value = secrets.get(env_name)
            except Exception:  # noqa: BLE001 - unavailable scopes simply mean no key
                env_value = None
            if isinstance(env_value, str) and env_value.strip():
                return env_value.strip(), "environment"
        return "", None

    def _require_key(self, provider: str) -> tuple[str, str | None]:
        key, source = self._secret_for(provider)
        if key:
            return key, source
        if provider == "flightaware":
            raise FlightError(
                "FlightAware AeroAPI key not configured (set flightaware_api_key or FLIGHTAWARE_API_KEY).",
                reason="missing_key",
            )
        raise FlightError(
            "Aviationstack API key not configured (set aviationstack_api_key or AVIATIONSTACK_API_KEY).",
            reason="missing_key",
        )

    def _normalize_provider(self, provider: str | None) -> str | None:
        if provider is None:
            return None
        key = str(provider).strip().lower()
        if not key:
            return None
        if key not in ALLOWED_PROVIDERS:
            raise FlightError(
                "provider must be 'flightaware' or 'aviationstack'.", reason="invalid_arguments"
            )
        return key

    def _call_provider(
        self,
        requested: str | None,
        ops: dict[str, Callable[[str], dict[str, Any]]],
        *,
        auto_order: tuple[str, ...] = ALLOWED_PROVIDERS,
    ) -> dict[str, Any]:
        normalized = self._normalize_provider(requested)
        if normalized is not None:
            if normalized not in ops:
                if normalized == "aviationstack":
                    raise FlightError(
                        "airport delays are only available from FlightAware AeroAPI; "
                        "Aviationstack has no airport-delay endpoint.",
                        reason="unsupported_provider",
                    )
                raise FlightError(
                    f"{normalized} does not support this operation.", reason="unsupported_provider"
                )
            key, _ = self._require_key(normalized)
            return ops[normalized](key)
        available: list[tuple[str, str]] = []
        for name in auto_order:
            if name in ops:
                key, _ = self._secret_for(name)
                if key:
                    available.append((name, key))
        if not available:
            if "flightaware" in ops and "aviationstack" not in ops:
                raise FlightError(
                    "Airport delays require a FlightAware AeroAPI key "
                    "(set flightaware_api_key or FLIGHTAWARE_API_KEY).",
                    reason="missing_key",
                )
            raise FlightError(
                "No flight data provider key configured (set flightaware_api_key or "
                "FLIGHTAWARE_API_KEY; optional fallback aviationstack_api_key or "
                "AVIATIONSTACK_API_KEY).",
                reason="missing_key",
            )
        first_name, first_key = available[0]
        try:
            return ops[first_name](first_key)
        except FlightError as exc:
            if exc.reason in ("invalid_arguments", "missing_key") or len(available) == 1:
                raise
            second_name, second_key = available[1]
            try:
                result = ops[second_name](second_key)
            except FlightError as exc2:
                raise FlightError(
                    f"{first_name} failed ({exc}); {second_name} fallback failed ({exc2})",
                    reason=exc2.reason,
                ) from None
            result["fallback_from"] = first_name
            result["fallback_error"] = str(exc)
            return result

    # -- HTTP --------------------------------------------------------------

    def _raise_embedded_error(self, payload: Any, key: str, label: str) -> None:
        if not isinstance(payload, dict):
            return
        error = payload.get("error")
        if error is not None and "data" not in payload:
            detail = error_detail(payload, key) or "upstream error"
            raise FlightError(f"{label}: {detail}", reason="http")
        if (
            all(field in payload for field in ("title", "reason", "detail", "status"))
            and not any(
                field in payload
                for field in (
                    "flights",
                    "arrivals",
                    "departures",
                    "scheduled_arrivals",
                    "scheduled_departures",
                )
            )
            and "airport" not in payload
        ):
            detail = error_detail(payload, key) or "upstream error"
            raise FlightError(f"{label}: {detail}", reason="http")

    def _get_json(
        self,
        label: str,
        url: str,
        headers: dict[str, str],
        *,
        key: str,
    ) -> Any:
        merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        merged.update({str(k): str(v) for k, v in headers.items()})
        if self._fetcher is not None:
            try:
                raw = self._fetcher(url, merged)
            except FlightError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                detail = _short(redact(str(exc), key))
                suffix = f": {detail}" if detail else ""
                raise FlightError(
                    f"{label}: request failed ({type(exc).__name__}{suffix})",
                    reason="network",
                ) from None
            if isinstance(raw, (dict, list)):
                payload = raw
            elif isinstance(raw, (bytes, bytearray)):
                try:
                    payload = json.loads(bytes(raw).decode("utf-8", "replace"))
                except (ValueError, TypeError):
                    detail = error_detail(raw, key)
                    suffix = f" — {detail}" if detail else ""
                    raise FlightError(
                        f"{label}: response was not valid JSON{suffix}",
                        reason="bad_upstream_response",
                    ) from None
            else:
                raise FlightError(
                    f"{label}: unexpected response type", reason="bad_upstream_response"
                )
            self._raise_embedded_error(payload, key, label)
            return payload
        request = urllib.request.Request(url, headers=merged, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                raw = response.read(MAX_BODY_BYTES + 1)
                if len(raw) > MAX_BODY_BYTES:
                    raise FlightError(f"{label}: response too large", reason="too_large")
        except FlightError:
            raise
        except urllib.error.HTTPError as exc:
            body = b""
            try:
                body = exc.read(2048)
            except Exception:  # noqa: BLE001 - error body is best-effort
                body = b""
            detail = error_detail(body, key)
            code = int(exc.code)
            reason = (
                "auth"
                if code in (401, 403)
                else (
                    "not_found"
                    if code == 404
                    else ("rate_limited" if code == 429 else ("invalid_arguments" if code == 400 else "http"))
                )
            )
            suffix = f" — {detail}" if detail else ""
            raise FlightError(f"{label}: HTTP {code}{suffix}", reason=reason) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            detail = _short(redact(getattr(exc, "reason", None) or exc, key))
            suffix = f" — {detail}" if detail else ""
            raise FlightError(
                f"{label}: network error ({type(exc).__name__}{suffix})", reason="network"
            ) from None
        except (ValueError, TypeError) as exc:
            detail = _short(redact(exc, key))
            suffix = f" — {detail}" if detail else ""
            raise FlightError(
                f"{label}: request error ({type(exc).__name__}{suffix})", reason="network"
            ) from None
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            detail = error_detail(raw, key)
            suffix = f" — {detail}" if detail else ""
            raise FlightError(
                f"{label}: response was not valid JSON{suffix}",
                reason="bad_upstream_response",
            ) from None
        self._raise_embedded_error(payload, key, label)
        return payload

    # -- FlightAware AeroAPI ----------------------------------------------

    def _flightaware_get(
        self,
        path: str,
        key: str,
        *,
        params: list[tuple[str, str]] | None = None,
        label: str = "flightaware",
    ) -> Any:
        query = f"?{urllib.parse.urlencode(params)}" if params else ""
        url = f"{AEROAPI_BASE}{path}{query}"
        return self._get_json(label, url, {"x-apikey": key}, key=key)

    def _lookup_flightaware(self, ident: str, key: str) -> dict[str, Any]:
        path = f"/flights/{urllib.parse.quote(ident, safe='')}"
        payload = self._flightaware_get(path, key)
        if not isinstance(payload, dict) or not isinstance(payload.get("flights"), list):
            raise FlightError(
                "flightaware: unexpected response format", reason="bad_upstream_response"
            )
        rows = [
            normalize_flightaware_flight(row)
            for row in payload["flights"]
            if isinstance(row, dict)
        ]
        if not rows:
            raise FlightError(
                f"flightaware: no flights found for {ident!r}", reason="not_found"
            )
        best = _pick_best(rows, self._clock())
        return {
            "ok": True,
            "provider": "flightaware",
            "query": {"ident": ident},
            "count": len(rows),
            **best,
        }

    def _board_flightaware(
        self, airport: str, direction: str, limit: int, key: str
    ) -> dict[str, Any]:
        now = self._clock()
        start = iso_utc(now - BOARD_PAST_HOURS * 3600)
        end = iso_utc(now + BOARD_FUTURE_HOURS * 3600)
        window = {
            "start": start,
            "end": end,
            "past_hours": BOARD_PAST_HOURS,
            "future_hours": BOARD_FUTURE_HOURS,
        }
        path = f"/airports/{urllib.parse.quote(airport, safe='')}/flights"
        payload = self._flightaware_get(
            path,
            key,
            params=[("start", start), ("end", end), ("max_pages", "1")],
        )
        if not isinstance(payload, dict):
            raise FlightError(
                "flightaware: unexpected response format", reason="bad_upstream_response"
            )
        expected_arrays = (
            "arrivals",
            "scheduled_arrivals",
            "departures",
            "scheduled_departures",
        )
        if not any(isinstance(payload.get(name), list) for name in expected_arrays):
            raise FlightError(
                "flightaware: response had no airport flight arrays",
                reason="bad_upstream_response",
            )
        if direction == "arrivals":
            sections = (("arrivals", "arrived"), ("scheduled_arrivals", "scheduled"))
            time_field = "arrival"
        else:
            sections = (("departures", "departed"), ("scheduled_departures", "scheduled"))
            time_field = "departure"
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for array_name, section in sections:
            raw_rows = payload.get(array_name)
            if not isinstance(raw_rows, list):
                continue
            for raw in raw_rows:
                if not isinstance(raw, dict):
                    continue
                row = normalize_flightaware_flight(raw)
                row["board_section"] = section
                flight_id = row.get("fa_flight_id")
                if flight_id:
                    if flight_id in seen:
                        continue
                    seen.add(flight_id)
                rows.append(row)
        rows.sort(
            key=lambda row: _first_ts(
                row.get(f"actual_{time_field}"),
                row.get(f"estimated_{time_field}"),
                row.get(f"scheduled_{time_field}"),
            )
        )
        matched = len(rows)
        rows = rows[:limit]
        return {
            "ok": True,
            "provider": "flightaware",
            "airport": airport,
            "direction": direction,
            "limit": limit,
            "count": len(rows),
            "matched": matched,
            "window": window,
            "flights": rows,
        }

    def _delays_flightaware(self, airport: str, key: str) -> dict[str, Any]:
        path = f"/airports/{urllib.parse.quote(airport, safe='')}/delays"
        payload = self._flightaware_get(path, key)
        if not isinstance(payload, dict):
            raise FlightError(
                "flightaware: unexpected response format", reason="bad_upstream_response"
            )
        seconds = _num(payload.get("delay_secs"))
        reasons: list[dict[str, Any]] = []
        raw_reasons = payload.get("reasons")
        if isinstance(raw_reasons, list):
            for item in raw_reasons:
                if not isinstance(item, dict):
                    continue
                item_seconds = _num(item.get("delay_secs"))
                reasons.append(
                    {
                        "category": _clean(item.get("category")),
                        "color": _clean(item.get("color")),
                        "delay_seconds": _int_or_float(item_seconds),
                        "delay_minutes": _minutes_from_seconds(item_seconds),
                        "reason": _clean(item.get("reason")),
                    }
                )
        return {
            "ok": True,
            "provider": "flightaware",
            "airport": _clean(payload.get("airport")) or airport,
            "category": _clean(payload.get("category")),
            "color": _clean(payload.get("color")),
            "delay_seconds": _int_or_float(seconds),
            "delay_minutes": _minutes_from_seconds(seconds),
            "reasons": reasons,
            "note": (
                "Airport-level delay reasons from FlightAware AeroAPI; individual flights "
                "may be delayed without an airport-level delay being reported."
            ),
        }

    # -- Aviationstack -----------------------------------------------------

    def _aviationstack_get(
        self, path: str, key: str, params: list[tuple[str, str]]
    ) -> Any:
        query = urllib.parse.urlencode([("access_key", key), *params])
        url = f"{AVIATIONSTACK_BASE}{path}?{query}"
        return self._get_json("aviationstack", url, {}, key=key)

    def _lookup_aviationstack(self, ident: str, key: str) -> dict[str, Any]:
        upper = ident.upper()
        param = "flight_icao" if _AV_ICAO_FLIGHT.fullmatch(upper) else "flight_iata"
        payload = self._aviationstack_get(
            "/flights", key, [(param, upper), ("limit", "5")]
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise FlightError(
                "aviationstack: unexpected response format", reason="bad_upstream_response"
            )
        rows = [
            normalize_aviationstack_flight(row)
            for row in payload["data"]
            if isinstance(row, dict)
        ]
        if not rows:
            raise FlightError(
                f"aviationstack: no flights found for {ident!r}", reason="not_found"
            )
        best = _pick_best(rows, self._clock())
        return {
            "ok": True,
            "provider": "aviationstack",
            "query": {"ident": ident, "param": param},
            "count": len(rows),
            **best,
        }

    def _board_aviationstack(
        self, airport: str, direction: str, limit: int, key: str
    ) -> dict[str, Any]:
        if len(airport) == 4:
            param = "arr_icao" if direction == "arrivals" else "dep_icao"
        else:
            param = "arr_iata" if direction == "arrivals" else "dep_iata"
        payload = self._aviationstack_get(
            "/flights", key, [(param, airport), ("limit", str(limit))]
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise FlightError(
                "aviationstack: unexpected response format", reason="bad_upstream_response"
            )
        rows: list[dict[str, Any]] = []
        for raw in payload["data"]:
            if not isinstance(raw, dict):
                continue
            row = normalize_aviationstack_flight(raw)
            row["board_section"] = "live"
            rows.append(row)
        field = "arrival" if direction == "arrivals" else "departure"
        rows.sort(
            key=lambda row: _first_ts(
                row.get(f"scheduled_{field}"),
                row.get(f"estimated_{field}"),
                row.get(f"actual_{field}"),
            )
        )
        matched = len(rows)
        rows = rows[:limit]
        return {
            "ok": True,
            "provider": "aviationstack",
            "airport": airport,
            "direction": direction,
            "limit": limit,
            "count": len(rows),
            "matched": matched,
            "window": None,
            "flights": rows,
            "note": (
                "Aviationstack fallback returns live flight rows; the free plan is limited "
                "to real-time flights and about 100 requests/month, with no recent/upcoming split."
            ),
        }

    # -- public operations -------------------------------------------------

    def lookup(self, ident: Any, *, provider: str | None = None) -> dict[str, Any]:
        clean = _clean_ident(ident)
        ops = {
            "flightaware": lambda key: self._lookup_flightaware(clean, key),
            "aviationstack": lambda key: self._lookup_aviationstack(clean, key),
        }
        return self._call_provider(provider, ops)

    def board(
        self,
        airport: Any,
        direction: Any,
        *,
        limit: int = 20,
        provider: str | None = None,
    ) -> dict[str, Any]:
        code = _clean_airport(airport)
        side = _clean_direction(direction)
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = 20
        count = max(1, min(count, BOARD_MAX_LIMIT))
        ops = {
            "flightaware": lambda key: self._board_flightaware(code, side, count, key),
            "aviationstack": lambda key: self._board_aviationstack(code, side, count, key),
        }
        return self._call_provider(provider, ops)

    def delays(self, airport: Any, *, provider: str | None = None) -> dict[str, Any]:
        code = _clean_airport(airport)
        ops = {"flightaware": lambda key: self._delays_flightaware(code, key)}
        return self._call_provider(provider, ops)

    def status(self) -> dict[str, Any]:
        fa_key, fa_source = self._secret_for("flightaware")
        av_key, av_source = self._secret_for("aviationstack")
        default = "flightaware" if fa_key else ("aviationstack" if av_key else None)
        return {
            "ok": True,
            "plugin": "flight-desk",
            "version": "0.1.0",
            "providers": {
                "flightaware": {
                    "role": "primary",
                    "configured": bool(fa_key),
                    "key_source": fa_source,
                    "setting": "flightaware_api_key",
                    "env_var": "FLIGHTAWARE_API_KEY",
                    "base_url": AEROAPI_BASE,
                    "auth": "x-apikey header",
                    "endpoints": {
                        "lookup": "/flights/{ident}",
                        "board": "/airports/{id}/flights (start, end; direction arrays)",
                        "delays": "/airports/{id}/delays",
                    },
                },
                "aviationstack": {
                    "role": "fallback",
                    "configured": bool(av_key),
                    "key_source": av_source,
                    "setting": "aviationstack_api_key",
                    "env_var": "AVIATIONSTACK_API_KEY",
                    "base_url": AVIATIONSTACK_BASE,
                    "auth": "access_key query parameter (never printed or logged)",
                    "endpoints": {
                        "lookup": "/flights (flight_iata or flight_icao)",
                        "board": "/flights (dep_iata/dep_icao or arr_iata/arr_icao)",
                        "delays": None,
                    },
                    "limits": "Free plan: real-time flights, about 100 requests/month; no airport-delay endpoint.",
                },
            },
            "default_provider": default,
            "fallback_enabled": bool(fa_key and av_key),
            "settings": {
                "request_timeout_seconds": int(self._timeout()),
                "board_limit_max": BOARD_MAX_LIMIT,
                "board_past_hours": BOARD_PAST_HOURS,
                "board_future_hours": BOARD_FUTURE_HOURS,
            },
            "notes": [
                "FlightAware AeroAPI is primary; Aviationstack is used when requested or as a fallback when configured and AeroAPI fails.",
                "Keys are read from plugin settings or FLIGHTAWARE_API_KEY / AVIATIONSTACK_API_KEY and are never shown.",
                "No telemetry, no subprocesses, no background work; each call fetches live over HTTPS.",
                "Flight data can lag, be incomplete or be wrong; not for operational, navigation, emergency or safety use.",
            ],
        }
