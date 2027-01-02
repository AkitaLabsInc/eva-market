"""Core service for the f1-desk plugin.

Formula 1 data from two keyless public sources, read-only over HTTPS with the
Python standard library only:

- Jolpica F1 (Ergast-compatible API): schedule, race results, qualifying,
  driver/constructor standings and season driver lists.
- OpenF1: session listings and session data (drivers, latest positions, last
  laps, race control messages, latest weather).

Both sources are third-party and unofficial. Jolpica requires a descriptive
User-Agent and is rate-limited (4 req/s burst, 500 req/hour unauthenticated).
OpenF1 historical data (2023 onwards) is free without authentication at 3 req/s
and 30 req/min; real-time data (a session in progress or ended less than 30
minutes ago) requires a paid OpenF1 subscription.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from hermes_sdk import Services

VERIFIED_ON = "2027-01-02"

JOLPICA_BASE = "https://api.jolpi.ca/ergast/f1/"
OPENF1_BASE = "https://api.openf1.org/v1/"
JOLPICA_HOST = "api.jolpi.ca"
OPENF1_HOST = "api.openf1.org"

JOLPICA_USER_AGENT = "EvaF1Desk/0.1 (contact@example.invalid)"
OPENF1_USER_AGENT = "EvaF1Desk/0.1 (contact@example.invalid)"

DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 8 * 1024 * 1024

MIN_SEASON = 1950
MAX_SEASON = 2100
MIN_OPENF1_YEAR = 2023
MIN_ROUND = 1
MAX_ROUND = 30

DEFAULT_SESSION_LIMIT = 10
MIN_SESSION_LIMIT = 1
MAX_SESSION_LIMIT = 20

DEFAULT_OPENF1_MIN_INTERVAL = 0.35
MIN_OPENF1_MIN_INTERVAL = 0.0
MAX_OPENF1_MIN_INTERVAL = 5.0

MAX_DRIVERS = 24
RACE_CONTROL_LIMIT = 15

JOLPICA_LICENSE = "CC BY-NC-SA 4.0"
JOLPICA_LICENSE_URL = "https://creativecommons.org/licenses/by-nc-sa/4.0/"
JOLPICA_ATTRIBUTION_NOTE = (
    "Jolpica F1 data is licensed CC BY-NC-SA 4.0 for non-commercial use; it is "
    "volunteer-run with no uptime or accuracy guarantee."
)
OPENF1_NOTE = (
    "OpenF1 is third-party, unofficial Formula 1 data. Historical data (2023 "
    "onwards) is free without authentication; real-time data (a session in "
    "progress or ended less than 30 minutes ago) requires a paid OpenF1 "
    "subscription. It is not official FIA timing or classification."
)

_LAST_OPENF1_CALL = 0.0


class F1Error(RuntimeError):
    """One Jolpica or OpenF1 request that could not be answered."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings and time ─────────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _setting_float(services: Services, key: str, default: float) -> float:
    raw = _setting(services, key, default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _timeout(services: Services) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def openf1_min_interval(services: Services) -> float:
    raw = _setting_float(
        services, "openf1_min_interval_seconds", DEFAULT_OPENF1_MIN_INTERVAL
    )
    return max(MIN_OPENF1_MIN_INTERVAL, min(MAX_OPENF1_MIN_INTERVAL, raw))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _current_season() -> int:
    return _utc_now().year


def _parse_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


# ── generic helpers ───────────────────────────────────────────────────────────


def _clean_text(value: Any) -> str:
    return " ".join(str(value if value is not None else "").split())


def _clip(value: Any, limit: int = 300) -> str:
    text = _clean_text(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if number.is_integer():
        return int(number)
    return number


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_https_url(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or len(text) > 1200:
        return None
    if not text.lower().startswith("https://"):
        return None
    return text


def _driver_name(driver: Any) -> str:
    if not isinstance(driver, Mapping):
        return ""
    given = _clean_text(driver.get("givenName"))
    family = _clean_text(driver.get("familyName"))
    full = f"{given} {family}".strip()
    return full or _clean_text(driver.get("driverId"))


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text)
    if isinstance(data, Mapping):
        for key in ("message", "detail", "details", "info", "error", "error_type"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value)
    return _clip(text)


# ── HTTP ──────────────────────────────────────────────────────────────────────


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to Jolpica F1 or OpenF1 and return parsed JSON.

    Refuses non-HTTPS URLs and hosts other than api.jolpi.ca and
    api.openf1.org. Uses a source-specific descriptive User-Agent, enforces a
    response size cap and raises :class:`F1Error` for HTTP, network, size-cap
    and JSON failures.
    """
    parsed = urllib.parse.urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or host not in (JOLPICA_HOST, OPENF1_HOST)
    ):
        raise F1Error(
            "Refusing a request that is not HTTPS to Jolpica F1 or OpenF1.",
            reason="invalid_url",
        )
    user_agent = JOLPICA_USER_AGENT if host == JOLPICA_HOST else OPENF1_USER_AGENT
    source = "Jolpica F1" if host == JOLPICA_HOST else "OpenF1"
    request = urllib.request.Request(
        url,
        headers={"User-Agent": user_agent, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            error_raw = exc.read(4096)
        except Exception:
            error_raw = b""
        status = int(exc.code)
        detail = _error_message(error_raw) or str(
            getattr(exc, "reason", "") or "request failed"
        )
        if status in (401, 403) and host == OPENF1_HOST:
            reason = "live_restricted"
            message = (
                f"OpenF1 request was refused (HTTP {status}): {detail}. Real-time "
                "data (a session in progress or ended under 30 minutes ago) "
                "requires a paid OpenF1 subscription; historical sessions are free."
            )
        elif status == 404:
            reason = "not_found"
            message = f"{source} request failed (HTTP 404): {detail}"
        elif status == 429:
            reason = "rate_limited"
            message = f"{source} request failed (HTTP 429): {detail}"
        else:
            reason = "http_error"
            message = f"{source} request failed (HTTP {status}): {detail}"
        raise F1Error(message, reason=reason, status=status) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise F1Error(
            f"{source} request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise F1Error(
            f"{source} response exceeded the size cap ({MAX_BODY_BYTES} bytes).",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise F1Error(
            f"{source} returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── validation ────────────────────────────────────────────────────────────────


def _resolve_season(season: Any) -> int:
    if season is None:
        return _current_season()
    if isinstance(season, bool):
        raise F1Error("season must be a year between 1950 and 2100.", reason="invalid_season")
    if isinstance(season, float) and not season.is_integer():
        raise F1Error("season must be a year between 1950 and 2100.", reason="invalid_season")
    try:
        value = int(season)
    except (TypeError, ValueError) as exc:
        raise F1Error(
            "season must be a year between 1950 and 2100.", reason="invalid_season"
        ) from exc
    if value < MIN_SEASON or value > MAX_SEASON:
        raise F1Error(
            "season must be a year between 1950 and 2100.", reason="invalid_season"
        )
    return value


def _resolve_openf1_year(year: Any) -> int:
    if year is None:
        return _current_season()
    if isinstance(year, bool):
        raise F1Error(
            "year must be a year between 2023 and 2100 (OpenF1 coverage starts in 2023).",
            reason="invalid_year",
        )
    if isinstance(year, float) and not year.is_integer():
        raise F1Error(
            "year must be a year between 2023 and 2100 (OpenF1 coverage starts in 2023).",
            reason="invalid_year",
        )
    try:
        value = int(year)
    except (TypeError, ValueError) as exc:
        raise F1Error(
            "year must be a year between 2023 and 2100 (OpenF1 coverage starts in 2023).",
            reason="invalid_year",
        ) from exc
    if value < MIN_OPENF1_YEAR or value > MAX_SEASON:
        raise F1Error(
            "year must be a year between 2023 and 2100 (OpenF1 coverage starts in 2023).",
            reason="invalid_year",
        )
    return value


def _validate_round(round_no: Any) -> int:
    if isinstance(round_no, bool) or (
        isinstance(round_no, float) and not round_no.is_integer()
    ):
        raise F1Error("round must be between 1 and 30.", reason="invalid_round")
    try:
        value = int(round_no)
    except (TypeError, ValueError) as exc:
        raise F1Error("round must be between 1 and 30.", reason="invalid_round") from exc
    if value < MIN_ROUND or value > MAX_ROUND:
        raise F1Error("round must be between 1 and 30.", reason="invalid_round")
    return value


def _validate_kind(kind: Any) -> str:
    text = _clean_text(kind).lower() if kind is not None else "drivers"
    if not text:
        text = "drivers"
    if text in ("drivers", "driver", "d"):
        return "drivers"
    if text in ("constructors", "constructor", "c"):
        return "constructors"
    raise F1Error("kind must be 'drivers' or 'constructors'.", reason="invalid_kind")


def _validate_session_limit(limit: Any) -> int:
    if limit is None:
        return DEFAULT_SESSION_LIMIT
    if isinstance(limit, bool) or (isinstance(limit, float) and not limit.is_integer()):
        raise F1Error(
            f"limit must be between {MIN_SESSION_LIMIT} and {MAX_SESSION_LIMIT}.",
            reason="invalid_limit",
        )
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise F1Error(
            f"limit must be between {MIN_SESSION_LIMIT} and {MAX_SESSION_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if value < MIN_SESSION_LIMIT or value > MAX_SESSION_LIMIT:
        raise F1Error(
            f"limit must be between {MIN_SESSION_LIMIT} and {MAX_SESSION_LIMIT}.",
            reason="invalid_limit",
        )
    return value


def _validate_meeting_key(value: Any) -> int | str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise F1Error(
            "meeting_key must be a positive integer or 'latest'.",
            reason="invalid_meeting_key",
        )
    if isinstance(value, str):
        text = value.strip()
        if text.lower() == "latest":
            return "latest"
        try:
            number = int(text)
        except ValueError as exc:
            raise F1Error(
                "meeting_key must be a positive integer or 'latest'.",
                reason="invalid_meeting_key",
            ) from exc
    else:
        if isinstance(value, float) and not value.is_integer():
            raise F1Error(
                "meeting_key must be a positive integer or 'latest'.",
                reason="invalid_meeting_key",
            )
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise F1Error(
                "meeting_key must be a positive integer or 'latest'.",
                reason="invalid_meeting_key",
            ) from exc
    if number <= 0:
        raise F1Error(
            "meeting_key must be a positive integer or 'latest'.",
            reason="invalid_meeting_key",
        )
    return number


def _validate_session_key(value: Any) -> int | str:
    if isinstance(value, bool):
        raise F1Error(
            "session_key must be a positive integer or 'latest'.",
            reason="invalid_session_key",
        )
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise F1Error(
                "session_key must be a positive integer or 'latest'.",
                reason="invalid_session_key",
            )
        if text.lower() == "latest":
            return "latest"
        try:
            number = int(text)
        except ValueError as exc:
            raise F1Error(
                "session_key must be a positive integer or 'latest'.",
                reason="invalid_session_key",
            ) from exc
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, int):
        number = value
    else:
        raise F1Error(
            "session_key must be a positive integer or 'latest'.",
            reason="invalid_session_key",
        )
    if number <= 0:
        raise F1Error(
            "session_key must be a positive integer or 'latest'.",
            reason="invalid_session_key",
        )
    return number


# ── Jolpica: schedule, standings, race, drivers ───────────────────────────────


def _jolpica_url(path: str, params: Mapping[str, Any] | None = None) -> str:
    url = f"{JOLPICA_BASE}{path.lstrip('/')}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    return url


def _mrdata(data: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(data, Mapping) or not isinstance(data.get("MRData"), Mapping):
        raise F1Error(
            f"Jolpica returned an unexpected {what} payload.",
            reason="invalid_response",
        )
    return data["MRData"]


def _normalize_race(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    name = _clean_text(raw.get("raceName"))
    if not name:
        return None
    circuit = raw.get("Circuit") if isinstance(raw.get("Circuit"), Mapping) else {}
    location = (
        circuit.get("Location") if isinstance(circuit.get("Location"), Mapping) else {}
    )
    sprint = raw.get("Sprint") if isinstance(raw.get("Sprint"), Mapping) else None
    return {
        "season": _as_int(raw.get("season")),
        "round": _as_int(raw.get("round")),
        "name": name,
        "date": _clean_text(raw.get("date")) or None,
        "time": _clean_text(raw.get("time")) or None,
        "circuit": _clean_text(circuit.get("circuitName")) or None,
        "circuit_id": _clean_text(circuit.get("circuitId")) or None,
        "locality": _clean_text(location.get("locality")) or None,
        "country": _clean_text(location.get("country")) or None,
        "url": _safe_https_url(raw.get("url")),
        "has_sprint": sprint is not None,
        "sprint_date": _clean_text(sprint.get("date")) if sprint else None,
        "sprint_time": _clean_text(sprint.get("time")) if sprint else None,
    }


def schedule(services: Services, season: Any = None) -> dict[str, Any]:
    """Fetch a season's race calendar from Jolpica F1."""
    year = _resolve_season(season)
    timeout = _timeout(services)
    url = _jolpica_url(f"{year}/races.json", {"limit": 100})
    data = fetch_json(url, timeout)
    mr = _mrdata(data, "schedule")
    table = mr.get("RaceTable")
    if not isinstance(table, Mapping) or not isinstance(table.get("Races"), list):
        raise F1Error(
            "Jolpica returned an unexpected schedule payload.",
            reason="invalid_response",
        )
    races = [
        normalized
        for normalized in (_normalize_race(item) for item in table["Races"])
        if normalized is not None
    ]
    races.sort(key=lambda race: (race.get("round") is None, race.get("round") or 0))
    result: dict[str, Any] = {
        "ok": True,
        "service": "schedule",
        "source": "jolpica-f1",
        "season": year,
        "count": len(races),
        "races": races,
        "request_url": url,
    }
    if not races:
        result["note"] = f"No races are listed for {year} yet."
    return result


def _normalize_standing_row(
    raw: Any, kind: str
) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    if kind == "drivers":
        driver = raw.get("Driver") if isinstance(raw.get("Driver"), Mapping) else {}
        name = _driver_name(driver)
        if not name:
            return None
        constructors = (
            raw.get("Constructors") if isinstance(raw.get("Constructors"), list) else []
        )
        teams = [
            _clean_text(item.get("name"))
            for item in constructors
            if isinstance(item, Mapping) and _clean_text(item.get("name"))
        ]
        return {
            "position": _as_int(raw.get("position")),
            "name": name,
            "code": _clean_text(driver.get("code")) or None,
            "number": _as_int(driver.get("permanentNumber")),
            "nationality": _clean_text(driver.get("nationality")) or None,
            "team": ", ".join(teams) or None,
            "constructors": teams,
            "points": _as_number(raw.get("points")),
            "wins": _as_int(raw.get("wins")),
            "driver_id": _clean_text(driver.get("driverId")) or None,
        }
    constructor_block = (
        raw.get("Constructor") if isinstance(raw.get("Constructor"), Mapping) else {}
    )
    name = _clean_text(constructor_block.get("name"))
    if not name:
        return None
    return {
        "position": _as_int(raw.get("position")),
        "name": name,
        "nationality": _clean_text(constructor_block.get("nationality")) or None,
        "points": _as_number(raw.get("points")),
        "wins": _as_int(raw.get("wins")),
        "constructor_id": _clean_text(constructor_block.get("constructorId")) or None,
    }


def standings(
    services: Services, season: Any = None, kind: Any = "drivers"
) -> dict[str, Any]:
    """Fetch driver or constructor standings for a season from Jolpica F1."""
    year = _resolve_season(season)
    kind_name = _validate_kind(kind)
    timeout = _timeout(services)
    path = (
        f"{year}/driverStandings.json"
        if kind_name == "drivers"
        else f"{year}/constructorStandings.json"
    )
    url = _jolpica_url(path, {"limit": 100})
    data = fetch_json(url, timeout)
    mr = _mrdata(data, "standings")
    table = mr.get("StandingsTable")
    lists = table.get("StandingsLists") if isinstance(table, Mapping) else None
    if not isinstance(lists, list):
        raise F1Error(
            "Jolpica returned an unexpected standings payload.",
            reason="invalid_response",
        )
    rows: list[dict[str, Any]] = []
    round_no: int | None = None
    if lists and isinstance(lists[0], Mapping):
        first = lists[0]
        round_no = _as_int(first.get("round"))
        key = "DriverStandings" if kind_name == "drivers" else "ConstructorStandings"
        raw_rows = first.get(key)
        if isinstance(raw_rows, list):
            rows = [
                normalized
                for normalized in (
                    _normalize_standing_row(item, kind_name) for item in raw_rows
                )
                if normalized is not None
            ]
    result: dict[str, Any] = {
        "ok": True,
        "service": "standings",
        "source": "jolpica-f1",
        "season": year,
        "kind": kind_name,
        "round": round_no,
        "count": len(rows),
        "standings": rows,
        "request_url": url,
    }
    if not rows:
        result["note"] = (
            f"No {kind_name} standings are published for {year} yet "
            "(the season may not have started)."
        )
    return result


def _normalize_result_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    driver = raw.get("Driver") if isinstance(raw.get("Driver"), Mapping) else {}
    constructor = (
        raw.get("Constructor") if isinstance(raw.get("Constructor"), Mapping) else {}
    )
    time_block = raw.get("Time") if isinstance(raw.get("Time"), Mapping) else {}
    fastest_block = (
        raw.get("FastestLap") if isinstance(raw.get("FastestLap"), Mapping) else {}
    )
    fastest_time = (
        fastest_block.get("Time")
        if isinstance(fastest_block.get("Time"), Mapping)
        else {}
    )
    name = _driver_name(driver)
    if not name:
        return None
    number = _as_int(raw.get("number"))
    if number is None:
        number = _as_int(driver.get("permanentNumber"))
    return {
        "position": _as_int(raw.get("position")),
        "position_text": _clean_text(raw.get("positionText")) or None,
        "driver": name,
        "code": _clean_text(driver.get("code")) or None,
        "number": number,
        "nationality": _clean_text(driver.get("nationality")) or None,
        "team": _clean_text(constructor.get("name")) or None,
        "constructor_id": _clean_text(constructor.get("constructorId")) or None,
        "laps": _as_int(raw.get("laps")),
        "grid": _as_int(raw.get("grid")),
        "time": _clean_text(time_block.get("time")) or None,
        "status": _clean_text(raw.get("status")) or None,
        "points": _as_number(raw.get("points")),
        "fastest_lap": _clean_text(fastest_time.get("time")) or None,
    }


def _normalize_qualifying_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    driver = raw.get("Driver") if isinstance(raw.get("Driver"), Mapping) else {}
    constructor = (
        raw.get("Constructor") if isinstance(raw.get("Constructor"), Mapping) else {}
    )
    name = _driver_name(driver)
    if not name:
        return None
    number = _as_int(raw.get("number"))
    if number is None:
        number = _as_int(driver.get("permanentNumber"))
    return {
        "position": _as_int(raw.get("position")),
        "driver": name,
        "code": _clean_text(driver.get("code")) or None,
        "number": number,
        "team": _clean_text(constructor.get("name")) or None,
        "q1": _clean_text(raw.get("Q1")) or None,
        "q2": _clean_text(raw.get("Q2")) or None,
        "q3": _clean_text(raw.get("Q3")) or None,
    }


def race(
    services: Services, season: Any = None, round_no: Any = None
) -> dict[str, Any]:
    """Fetch one race's results plus qualifying from Jolpica F1."""
    year = _resolve_season(season)
    round_value = _validate_round(round_no)
    timeout = _timeout(services)
    url = _jolpica_url(f"{year}/{round_value}/results.json", {"limit": 100})
    data = fetch_json(url, timeout)
    mr = _mrdata(data, "race results")
    table = mr.get("RaceTable")
    races = table.get("Races") if isinstance(table, Mapping) else None
    if not isinstance(races, list):
        raise F1Error(
            "Jolpica returned an unexpected race results payload.",
            reason="invalid_response",
        )
    if not races or not isinstance(races[0], Mapping):
        raise F1Error(
            f"No results are published yet for {year} round {round_value} "
            "(the race may not have taken place).",
            reason="not_found",
            status=404,
        )
    raw_race = races[0]
    race_meta = _normalize_race(raw_race) or {
        "season": year,
        "round": round_value,
        "name": None,
    }
    raw_results = raw_race.get("Results")
    results = (
        [
            normalized
            for normalized in (
                _normalize_result_row(item) for item in raw_results
            )
            if normalized is not None
        ]
        if isinstance(raw_results, list)
        else []
    )
    qualifying: list[dict[str, Any]] = []
    qualifying_url = _jolpica_url(f"{year}/{round_value}/qualifying.json", {"limit": 100})
    qualifying_note: str | None = None
    try:
        qdata = fetch_json(qualifying_url, timeout)
        qmr = _mrdata(qdata, "qualifying")
        qtable = qmr.get("RaceTable")
        qraces = qtable.get("Races") if isinstance(qtable, Mapping) else None
        if not isinstance(qraces, list):
            raise F1Error(
                "Jolpica returned an unexpected qualifying payload.",
                reason="invalid_response",
            )
        if qraces and isinstance(qraces[0], Mapping):
            qraw = qraces[0].get("QualifyingResults")
            if isinstance(qraw, list):
                qualifying = [
                    normalized
                    for normalized in (
                        _normalize_qualifying_row(item) for item in qraw
                    )
                    if normalized is not None
                ]
        if not qualifying:
            qualifying_note = (
                f"No qualifying results are published for {year} round {round_value}."
            )
    except F1Error as exc:
        qualifying_note = f"Qualifying unavailable: {exc}"
    result: dict[str, Any] = {
        "ok": True,
        "service": "race",
        "source": "jolpica-f1",
        "season": year,
        "round": round_value,
        "race": race_meta,
        "count": len(results),
        "results": results,
        "qualifying": qualifying,
        "qualifying_count": len(qualifying),
        "request_url": url,
        "qualifying_request_url": qualifying_url,
    }
    if not results:
        result["note"] = (
            f"No race results are published yet for {year} round {round_value}."
        )
    if qualifying_note:
        result["qualifying_note"] = qualifying_note
    return result


def _normalize_driver(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    name = _driver_name(raw)
    if not name:
        return None
    return {
        "driver_id": _clean_text(raw.get("driverId")) or None,
        "name": name,
        "given_name": _clean_text(raw.get("givenName")) or None,
        "family_name": _clean_text(raw.get("familyName")) or None,
        "code": _clean_text(raw.get("code")) or None,
        "number": _as_int(raw.get("permanentNumber")),
        "nationality": _clean_text(raw.get("nationality")) or None,
        "date_of_birth": _clean_text(raw.get("dateOfBirth")) or None,
        "url": _safe_https_url(raw.get("url")),
        "team": None,
    }


def drivers(services: Services, season: Any = None) -> dict[str, Any]:
    """Fetch a season's driver list from Jolpica F1, enriched with teams if standings exist."""
    year = _resolve_season(season)
    timeout = _timeout(services)
    url = _jolpica_url(f"{year}/drivers.json", {"limit": 100})
    data = fetch_json(url, timeout)
    mr = _mrdata(data, "drivers")
    table = mr.get("DriverTable")
    raw_drivers = table.get("Drivers") if isinstance(table, Mapping) else None
    if not isinstance(raw_drivers, list):
        raise F1Error(
            "Jolpica returned an unexpected drivers payload.",
            reason="invalid_response",
        )
    rows = [
        normalized
        for normalized in (_normalize_driver(item) for item in raw_drivers)
        if normalized is not None
    ]
    team_by_driver: dict[str, str] = {}
    if rows:
        try:
            standings_result = standings(services, year, "drivers")
        except F1Error:
            standings_result = {}
        for item in standings_result.get("standings") or []:
            driver_id = item.get("driver_id")
            team = item.get("team")
            if driver_id and team:
                team_by_driver[str(driver_id)] = str(team)
    for row in rows:
        driver_id = row.get("driver_id")
        row["team"] = team_by_driver.get(str(driver_id)) if driver_id else None
    total = _as_int(mr.get("total"))
    result: dict[str, Any] = {
        "ok": True,
        "service": "drivers",
        "source": "jolpica-f1",
        "season": year,
        "count": len(rows),
        "total": total if total is not None else len(rows),
        "truncated": bool(total is not None and total > len(rows)),
        "drivers": rows,
        "request_url": url,
    }
    if not rows:
        result["note"] = (
            f"No drivers are listed for {year} yet "
            "(entries usually appear closer to the first race)."
        )
    return result


# ── OpenF1: sessions and live/session data ────────────────────────────────────


def _pace_openf1(services: Services) -> None:
    global _LAST_OPENF1_CALL
    interval = openf1_min_interval(services)
    if interval <= 0:
        _LAST_OPENF1_CALL = time.monotonic()
        return
    now = time.monotonic()
    wait = interval - (now - _LAST_OPENF1_CALL)
    if wait > 0:
        time.sleep(wait)
    _LAST_OPENF1_CALL = time.monotonic()


def _openf1_get(
    services: Services,
    path: str,
    params: Mapping[str, Any] | None,
    timeout: float,
) -> tuple[str, Any]:
    query = {
        key: value for key, value in (params or {}).items() if value is not None
    }
    url = f"{OPENF1_BASE}{path.lstrip('/')}"
    if query:
        url = f"{url}?{urllib.parse.urlencode(query)}"
    _pace_openf1(services)
    return url, fetch_json(url, timeout)


def _normalize_openf1_session(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    key = _as_int(raw.get("session_key"))
    if key is None:
        return None
    return {
        "session_key": key,
        "session_type": _clean_text(raw.get("session_type")) or None,
        "session_name": _clean_text(raw.get("session_name")) or None,
        "date_start": _clean_text(raw.get("date_start")) or None,
        "date_end": _clean_text(raw.get("date_end")) or None,
        "meeting_key": _as_int(raw.get("meeting_key")),
        "year": _as_int(raw.get("year")),
        "circuit_short_name": _clean_text(raw.get("circuit_short_name")) or None,
        "location": _clean_text(raw.get("location")) or None,
        "country_name": _clean_text(raw.get("country_name")) or None,
        "is_cancelled": bool(raw.get("is_cancelled")),
    }


def _session_ends_after(row: Mapping[str, Any], now: datetime) -> bool:
    end = _parse_dt(row.get("date_end")) or _parse_dt(row.get("date_start"))
    return bool(end is not None and end >= now)


def _session_is_live(row: Mapping[str, Any], now: datetime) -> bool:
    start = _parse_dt(row.get("date_start"))
    end = _parse_dt(row.get("date_end"))
    return bool(start is not None and end is not None and start <= now <= end)


def sessions(
    services: Services,
    year: Any = None,
    limit: Any = DEFAULT_SESSION_LIMIT,
    meeting_key: Any = None,
) -> dict[str, Any]:
    """List OpenF1 sessions for a year (or one meeting), nearest to now first."""
    target_year = _resolve_openf1_year(year)
    cap = _validate_session_limit(limit)
    meeting = _validate_meeting_key(meeting_key)
    timeout = _timeout(services)
    params: dict[str, Any] = {"meeting_key": meeting} if meeting else {"year": target_year}
    url, data = _openf1_get(services, "sessions", params, timeout)
    if not isinstance(data, list):
        raise F1Error(
            "OpenF1 returned an unexpected sessions payload.",
            reason="invalid_response",
        )
    rows = [
        normalized
        for normalized in (_normalize_openf1_session(item) for item in data)
        if normalized is not None
    ]
    rows.sort(key=lambda row: (row.get("date_start") or "", row["session_key"]))
    now = _utc_now()
    if meeting:
        selection = "meeting"
        chosen = rows[:cap]
    else:
        upcoming = [row for row in rows if _session_ends_after(row, now)]
        if upcoming:
            selection = "upcoming"
            chosen = upcoming[:cap]
        else:
            selection = "recent"
            chosen = rows[-cap:] if rows else []
    result: dict[str, Any] = {
        "ok": True,
        "service": "sessions",
        "source": "openf1",
        "year": target_year if not meeting else None,
        "meeting_key": meeting,
        "selection": selection,
        "now": now.isoformat(),
        "total": len(rows),
        "count": len(chosen),
        "limit": cap,
        "sessions": chosen,
        "request_url": url,
    }
    if not rows:
        if meeting:
            result["note"] = f"No OpenF1 sessions are listed for meeting_key {meeting}."
        else:
            result["note"] = f"No OpenF1 sessions are listed for {target_year}."
    return result


def _normalize_openf1_driver(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    number = _as_int(raw.get("driver_number"))
    if number is None:
        return None
    name = (
        _clean_text(raw.get("full_name"))
        or _clean_text(raw.get("broadcast_name"))
        or f"#{number}"
    )
    return {
        "driver_number": number,
        "code": _clean_text(raw.get("name_acronym")) or None,
        "name": name,
        "team": _clean_text(raw.get("team_name")) or None,
        "colour": _clean_text(raw.get("team_colour")) or None,
        "position": None,
        "last_lap": None,
    }


def _normalize_race_control_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    message = _clean_text(raw.get("message"))
    if not message:
        return None
    return {
        "date": _clean_text(raw.get("date")) or None,
        "lap_number": _as_int(raw.get("lap_number")),
        "category": _clean_text(raw.get("category")) or None,
        "flag": _clean_text(raw.get("flag")) or None,
        "scope": _clean_text(raw.get("scope")) or None,
        "sector": _as_int(raw.get("sector")),
        "driver_number": _as_int(raw.get("driver_number")),
        "message": message,
    }


def _normalize_weather_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    return {
        "date": _clean_text(raw.get("date")) or None,
        "air_temperature": _as_float(raw.get("air_temperature")),
        "track_temperature": _as_float(raw.get("track_temperature")),
        "humidity": _as_float(raw.get("humidity")),
        "rainfall": _as_float(raw.get("rainfall")),
        "wind_speed": _as_float(raw.get("wind_speed")),
        "wind_direction": _as_float(raw.get("wind_direction")),
        "pressure": _as_float(raw.get("pressure")),
    }


def session_data(
    services: Services,
    session_key: Any = None,
    meeting_key: Any = None,
) -> dict[str, Any]:
    """Fetch OpenF1 session details, drivers, latest positions/laps, race control and weather."""
    timeout = _timeout(services)
    request_urls: dict[str, str] = {}
    requested: Any = None
    session: dict[str, Any] | None = None

    has_session_key = not (
        session_key is None
        or (isinstance(session_key, str) and not session_key.strip())
    )
    if has_session_key:
        key = _validate_session_key(session_key)
        requested = key
        url, data = _openf1_get(services, "sessions", {"session_key": key}, timeout)
        request_urls["session"] = url
        if not isinstance(data, list):
            raise F1Error(
                "OpenF1 returned an unexpected session payload.",
                reason="invalid_response",
            )
        if not data or not isinstance(data[0], Mapping):
            raise F1Error(
                f"OpenF1 session not found: {key!r}.",
                reason="not_found",
                status=404,
            )
        session = _normalize_openf1_session(data[0])
    elif meeting_key is not None and not (
        isinstance(meeting_key, str) and not meeting_key.strip()
    ):
        meeting = _validate_meeting_key(meeting_key)
        requested = f"meeting:{meeting}"
        url, data = _openf1_get(
            services, "sessions", {"meeting_key": meeting}, timeout
        )
        request_urls["meeting_sessions"] = url
        if not isinstance(data, list):
            raise F1Error(
                "OpenF1 returned an unexpected sessions payload.",
                reason="invalid_response",
            )
        rows = [
            normalized
            for normalized in (_normalize_openf1_session(item) for item in data)
            if normalized is not None
        ]
        if not rows:
            raise F1Error(
                f"No OpenF1 sessions found for meeting_key {meeting}.",
                reason="not_found",
                status=404,
            )
        now = _utc_now()
        live_rows = [row for row in rows if _session_is_live(row, now)]
        rows.sort(key=lambda row: (row.get("date_start") or "", row["session_key"]))
        session = live_rows[-1] if live_rows else rows[-1]
    else:
        requested = "latest"
        url, data = _openf1_get(
            services, "sessions", {"session_key": "latest"}, timeout
        )
        request_urls["session"] = url
        if not isinstance(data, list):
            raise F1Error(
                "OpenF1 returned an unexpected session payload.",
                reason="invalid_response",
            )
        if not data or not isinstance(data[0], Mapping):
            raise F1Error(
                "OpenF1 has no latest session available.",
                reason="not_found",
                status=404,
            )
        session = _normalize_openf1_session(data[0])

    if session is None:
        raise F1Error(
            "OpenF1 returned an unexpected session payload.",
            reason="invalid_response",
        )
    session_key_value = session["session_key"]

    drivers_url, drivers_raw = _openf1_get(
        services, "drivers", {"session_key": session_key_value}, timeout
    )
    position_url, position_raw = _openf1_get(
        services, "position", {"session_key": session_key_value}, timeout
    )
    laps_url, laps_raw = _openf1_get(
        services, "laps", {"session_key": session_key_value}, timeout
    )
    rc_url, rc_raw = _openf1_get(
        services, "race_control", {"session_key": session_key_value}, timeout
    )
    weather_url, weather_raw = _openf1_get(
        services, "weather", {"session_key": session_key_value}, timeout
    )
    request_urls.update(
        {
            "drivers": drivers_url,
            "position": position_url,
            "laps": laps_url,
            "race_control": rc_url,
            "weather": weather_url,
        }
    )
    for label, payload in (
        ("drivers", drivers_raw),
        ("position", position_raw),
        ("laps", laps_raw),
        ("race_control", rc_raw),
        ("weather", weather_raw),
    ):
        if not isinstance(payload, list):
            raise F1Error(
                f"OpenF1 returned an unexpected {label} payload.",
                reason="invalid_response",
            )

    driver_rows = [
        normalized
        for normalized in (_normalize_openf1_driver(item) for item in drivers_raw)
        if normalized is not None
    ]
    driver_rows.sort(key=lambda row: row["driver_number"])
    by_number = {row["driver_number"]: row for row in driver_rows}

    latest_positions: dict[int, dict[str, Any]] = {}
    for raw in position_raw:
        if not isinstance(raw, Mapping):
            continue
        number = _as_int(raw.get("driver_number"))
        position = _as_int(raw.get("position"))
        date = _clean_text(raw.get("date"))
        if number is None or position is None:
            continue
        previous = latest_positions.get(number)
        if previous is None or date >= previous["date"]:
            latest_positions[number] = {"position": position, "date": date}

    latest_laps: dict[int, dict[str, Any]] = {}
    for raw in laps_raw:
        if not isinstance(raw, Mapping):
            continue
        number = _as_int(raw.get("driver_number"))
        lap_number = _as_int(raw.get("lap_number"))
        if number is None or lap_number is None:
            continue
        date_start = _clean_text(raw.get("date_start"))
        previous = latest_laps.get(number)
        if previous is None or (lap_number, date_start) >= (
            previous["lap_number"],
            previous["date_start"],
        ):
            latest_laps[number] = {
                "lap_number": lap_number,
                "lap_duration": _as_float(raw.get("lap_duration")),
                "date_start": date_start or None,
                "is_pit_out_lap": bool(raw.get("is_pit_out_lap")),
            }

    position_order = sorted(
        latest_positions.items(), key=lambda item: (item[1]["position"], item[0])
    )
    positions = []
    for number, info in position_order[:MAX_DRIVERS]:
        driver = by_number.get(number, {})
        positions.append(
            {
                "position": info["position"],
                "driver_number": number,
                "code": driver.get("code"),
                "name": driver.get("name"),
                "date": info["date"] or None,
            }
        )

    ordered_numbers = [number for number, _ in position_order]
    ordered_numbers.extend(number for number in by_number if number not in latest_positions)
    last_laps = []
    for number in ordered_numbers[:MAX_DRIVERS]:
        if number not in latest_laps:
            continue
        driver = by_number.get(number, {})
        position_info = latest_positions.get(number)
        last_laps.append(
            {
                "driver_number": number,
                "code": driver.get("code"),
                "name": driver.get("name"),
                "position": position_info["position"] if position_info else None,
                **latest_laps[number],
            }
        )

    for row in driver_rows:
        number = row["driver_number"]
        position_info = latest_positions.get(number)
        row["position"] = position_info["position"] if position_info else None
        row["last_lap"] = latest_laps.get(number)

    race_control_rows = [
        normalized
        for normalized in (_normalize_race_control_row(item) for item in rc_raw)
        if normalized is not None
    ]
    race_control_rows.sort(key=lambda row: row.get("date") or "")
    race_control_total = len(race_control_rows)
    race_control = race_control_rows[-RACE_CONTROL_LIMIT:]

    weather_rows = [
        normalized
        for normalized in (_normalize_weather_row(item) for item in weather_raw)
        if normalized is not None
    ]
    weather = None
    if weather_rows:
        weather = max(weather_rows, key=lambda row: row.get("date") or "")

    now = _utc_now()
    is_live = _session_is_live(session, now)
    start = _parse_dt(session.get("date_start"))
    is_upcoming = bool(start is not None and now < start)
    notes: list[str] = []
    label = session.get("session_name") or session.get("session_type") or "session"
    if not is_live:
        if is_upcoming:
            notes.append(
                f"Session {session_key_value} ({label}) has not started yet "
                f"(starts {session.get('date_start')}); samples may be partial or empty."
            )
        elif requested == "latest":
            notes.append(
                f"No OpenF1 session is live right now ({now.isoformat()}); showing "
                f"the latest session ({session_key_value}, {label}, "
                f"{session.get('date_start')})."
            )
        else:
            notes.append(
                f"Session {session_key_value} ({label}) is not live right now "
                f"({now.isoformat()}); showing its recorded data "
                f"({session.get('date_start')} to {session.get('date_end')})."
            )
    notes.append(
        "Positions and laps are the latest samples OpenF1 returned; race control "
        "is capped to the last 15 messages. OpenF1 is third-party data, not "
        "official FIA timing."
    )
    return {
        "ok": True,
        "service": "live",
        "source": "openf1",
        "requested_session_key": requested,
        "session_key": session_key_value,
        "meeting_key": session.get("meeting_key"),
        "session": session,
        "is_live": is_live,
        "is_upcoming": is_upcoming,
        "is_cancelled": bool(session.get("is_cancelled")),
        "now": now.isoformat(),
        "count": len(driver_rows),
        "drivers": driver_rows,
        "positions": positions,
        "last_laps": last_laps,
        "race_control": race_control,
        "race_control_total": race_control_total,
        "weather": weather,
        "limits": {"drivers": MAX_DRIVERS, "race_control": RACE_CONTROL_LIMIT},
        "notes": notes,
        "request_urls": request_urls,
        "timing_caveat": OPENF1_NOTE,
    }


# ── status ────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """Report sources, current season, rate limits and timing caveats (no network)."""
    now = _utc_now()
    return {
        "ok": True,
        "plugin": "f1-desk",
        "keyless": True,
        "current_season": now.year,
        "current_date": now.date().isoformat(),
        "timeout_seconds": _timeout(services),
        "openf1_min_interval_seconds": openf1_min_interval(services),
        "sources": {
            "jolpica_base": JOLPICA_BASE,
            "schedule": JOLPICA_BASE + "{season}/races.json",
            "race_results": JOLPICA_BASE + "{season}/{round}/results.json",
            "qualifying": JOLPICA_BASE + "{season}/{round}/qualifying.json",
            "sprint": JOLPICA_BASE + "{season}/{round}/sprint.json",
            "driver_standings": JOLPICA_BASE + "{season}/driverStandings.json",
            "constructor_standings": JOLPICA_BASE + "{season}/constructorStandings.json",
            "drivers": JOLPICA_BASE + "{season}/drivers.json",
            "constructors": JOLPICA_BASE + "{season}/constructors.json",
            "openf1_base": OPENF1_BASE,
            "openf1_sessions": OPENF1_BASE + "sessions?year={year}",
            "openf1_meeting_sessions": OPENF1_BASE + "sessions?meeting_key={meeting_key}",
            "openf1_session": OPENF1_BASE + "sessions?session_key={session_key}",
            "openf1_drivers": OPENF1_BASE + "drivers?session_key={session_key}",
            "openf1_position": OPENF1_BASE + "position?session_key={session_key}",
            "openf1_laps": OPENF1_BASE + "laps?session_key={session_key}",
            "openf1_race_control": OPENF1_BASE + "race_control?session_key={session_key}",
            "openf1_weather": OPENF1_BASE + "weather?session_key={session_key}",
            "openf1_car_data": (
                OPENF1_BASE
                + "car_data?session_key={session_key}&driver_number={driver_number}"
            ),
        },
        "rate_limits": {
            "jolpica": (
                "Unauthenticated: 4 requests/second burst and 500 requests/hour "
                "sustained; custom User-Agent required; HTTP 429 when throttled. "
                "Query parameters limit (max 100, default 30) and offset paginate."
            ),
            "openf1": (
                "Free tier: 3 requests/second and 30 requests/minute; no "
                "authentication needed for historical data (2023 onwards). "
                "Real-time data (session in progress or ended <30 minutes ago) "
                "requires a paid OpenF1 subscription."
            ),
        },
        "licensing": {
            "jolpica": {
                "license": JOLPICA_LICENSE,
                "license_url": JOLPICA_LICENSE_URL,
                "note": JOLPICA_ATTRIBUTION_NOTE,
            },
            "openf1": {
                "note": OPENF1_NOTE,
                "attribution": "Not required by OpenF1; cite OpenF1 (openf1.org) when reusing data.",
            },
        },
        "verified": VERIFIED_ON,
        "verified_notes": [
            "Jolpica: /2027/races.json answered 200 with 24 races; /2027 driverStandings, constructorStandings, drivers and constructors returned 200 with empty tables (the 2027 season has not started).",
            "Jolpica: 2026 /1/results.json, /1/qualifying.json, /2/sprint.json (SprintResults), /driverStandings.json (round 23), /constructorStandings.json, /drivers.json?limit=100 (37 drivers) and /constructors.json all answered 200.",
            "Jolpica: /2027/1/results.json and /2027/1/qualifying.json return 200 with an empty RaceTable (Races: []), not HTTP 404; /sprint.json returns SprintResults only for sprint rounds.",
            "Jolpica: the all-time /drivers.json?limit=100 page reports total=886; season-scoped driver calls return the full season list within the limit=100 max page.",
            "OpenF1: /meetings?year=2027 (25 meetings) and /sessions?year=2027 (124 sessions) answered 200 without a key; /sessions?session_key=latest resolved to the 2026 Abu Dhabi race (session_key 11436) off-season.",
            "OpenF1: for session_key=11436, /drivers returned 22 rows, /position 605 rows, /laps 1,157 rows (555,492 bytes), /race_control 163 rows and /weather 151 rows, all 200 without a key.",
            "OpenF1: /car_data?session_key=11436&driver_number=1 returned 33,424 samples (5,651,186 bytes at ~3.7 Hz) for a full race; date>= filters work but car_data is not fetched by f1_session to keep payloads bounded.",
            "OpenF1 docs: historical data from 2023 is free and keyless; real-time data requires a paid subscription; free tier is 3 req/s and 30 req/min.",
        ],
        "timing_caveats": [
            "Jolpica and OpenF1 are independent third-party sources, not official FIA/F1 timing or classification. Verify consequential results against formula1.com or the FIA.",
            "Jolpica is volunteer-run with no uptime or accuracy guarantee and data is CC BY-NC-SA 4.0 (non-commercial).",
            "OpenF1 live session endpoints may return HTTP 401/403 on the free tier during a live session (in progress or ended <30 minutes ago); historical sessions remain free.",
            "OpenF1 'latest' off-season resolves to the last completed session, which may be months old; always check the returned session date and is_live flag.",
            "Jolpica standings/drivers may be empty before a season starts (the 2027 tables were empty on 2027-01-02); this is reported with a note, not an error.",
            "Timing data is provisional until official classification is published; penalties and appeals can change results after a session.",
        ],
        "notes": [
            "Read-only HTTPS GET requests to api.jolpi.ca and api.openf1.org using the Python standard library only, with descriptive User-Agents, per-request timeout (default 20 s, 5-120), and an 8 MiB response size cap.",
            "No API keys, telemetry, subprocesses, background jobs or disk writes.",
            "Jolpica requests send a custom User-Agent as required; OpenF1 requests are paced to at least openf1_min_interval_seconds apart inside one tool call to respect the 3 req/s free tier.",
            "f1_race makes up to two Jolpica requests (results and qualifying); f1_drivers makes up to two (drivers and standings for team names); f1_session data mode makes six OpenF1 requests (session, drivers, position, laps, race_control, weather).",
            "car_data telemetry is intentionally not fetched: a single driver's full race exceeded 5 MB.",
        ],
    }
