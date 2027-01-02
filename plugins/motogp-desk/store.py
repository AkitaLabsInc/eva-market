"""Core service for the motogp-desk plugin.

MotoGP, Moto2 and Moto3 results from the public Pulselive JSON API used by
motogp.com (api.motogp.pulselive.com). Keyless, read-only HTTPS GETs using the
Python standard library only, with a descriptive User-Agent, per-request
timeout and response size cap.

The Pulselive API is an unofficial, publicly reachable endpoint: it is not a
documented, supported MotoGP/Dorna contract and may change without notice. It
exposes results, sessions, classifications, standings and the current rider
directory only — not live timing (which remains a paid MotoGP subscription).
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from hermes_sdk import Services

VERIFIED_ON = "2027-01-02"

BASE_URL = "https://api.motogp.pulselive.com"
RESULTS_BASE = BASE_URL + "/motogp/v1/results"
RIDERS_URL = BASE_URL + "/motogp/v1/riders"
WORLD_STANDINGS_URL = BASE_URL + "/motogp/v2/results/world-standings"
PULSELIVE_HOST = "api.motogp.pulselive.com"

USER_AGENT = "EvaMotoGpDesk/0.1 (contact@example.invalid)"

DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 4 * 1024 * 1024

MIN_SEASON = 1949
MAX_SEASON = 2100

CLASSES: dict[str, tuple[str, str]] = {
    "motogp": ("MotoGP", "e8c110ad-64aa-4e8e-8a86-f2f152f6a942"),
    "moto2": ("Moto2", "549640b8-fd9c-4245-acfd-60e4bc38b25c"),
    "moto3": ("Moto3", "954f7e65-2ef2-4423-b949-4961cc603e45"),
}

SESSION_ALIASES: dict[str, tuple[str, ...]] = {
    "race": ("RAC",),
    "rac": ("RAC",),
    "sprint": ("SPR",),
    "spr": ("SPR",),
    "qualifying": ("Q",),
    "quali": ("Q",),
    "q": ("Q",),
    "practice": ("FP", "PR"),
    "fp": ("FP",),
    "pr": ("PR",),
    "warmup": ("WUP",),
    "warm-up": ("WUP",),
    "wup": ("WUP",),
}

SESSION_LABELS = {
    "RAC": "Race",
    "SPR": "Sprint",
    "Q": "Qualifying",
    "FP": "Practice",
    "PR": "Practice (PR)",
    "WUP": "Warm-up",
}

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


class MotoGpError(RuntimeError):
    """One Pulselive MotoGP request that could not be answered."""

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


def _timeout(services: Services) -> int:
    raw = _setting(services, "request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _current_season() -> int:
    return _utc_now().year


# ── helpers ───────────────────────────────────────────────────────────────────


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
        for key in ("message", "details", "detail", "error", "error_type"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value)
        if data.get("error") and data.get("message"):
            return _clip(f"{data.get('error')}: {data.get('message')}")
    return _clip(text)


# ── HTTP ──────────────────────────────────────────────────────────────────────


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to api.motogp.pulselive.com and return parsed JSON.

    Refuses non-HTTPS URLs and any other host. Uses the plugin's descriptive
    User-Agent, enforces a response size cap and raises :class:`MotoGpError`
    for HTTP, network, size-cap and JSON failures.
    """
    parsed = urllib.parse.urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or host != PULSELIVE_HOST
    ):
        raise MotoGpError(
            "Refusing a request that is not HTTPS to api.motogp.pulselive.com.",
            reason="invalid_url",
        )
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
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
        if status == 404:
            reason = "not_found"
        elif status == 410:
            reason = "deprecated"
        elif status == 429:
            reason = "rate_limited"
        else:
            reason = "http_error"
        raise MotoGpError(
            f"MotoGP API request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise MotoGpError(
            f"MotoGP API request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise MotoGpError(
            f"MotoGP API response exceeded the size cap ({MAX_BODY_BYTES} bytes).",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MotoGpError(
            "MotoGP API returned invalid JSON.", reason="invalid_response"
        ) from exc


# ── validation and URL helpers ────────────────────────────────────────────────


def _url(path: str, params: Mapping[str, Any] | None = None) -> str:
    url = f"{BASE_URL}{path}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    return url


def _validate_season_year(season: Any) -> int:
    if season is None:
        return _current_season()
    if isinstance(season, bool):
        raise MotoGpError(
            f"season must be a year between {MIN_SEASON} and {MAX_SEASON}.",
            reason="invalid_season",
        )
    if isinstance(season, float) and not season.is_integer():
        raise MotoGpError(
            f"season must be a year between {MIN_SEASON} and {MAX_SEASON}.",
            reason="invalid_season",
        )
    try:
        value = int(season)
    except (TypeError, ValueError) as exc:
        raise MotoGpError(
            f"season must be a year between {MIN_SEASON} and {MAX_SEASON}.",
            reason="invalid_season",
        ) from exc
    if value < MIN_SEASON or value > MAX_SEASON:
        raise MotoGpError(
            f"season must be a year between {MIN_SEASON} and {MAX_SEASON}.",
            reason="invalid_season",
        )
    return value


def _resolve_class(raw: Any) -> tuple[str, str]:
    text = _clean_text(raw) or "MotoGP"
    key = text.replace("™", "").replace("®", "").strip().lower()
    if key in CLASSES:
        return CLASSES[key]
    raise MotoGpError("class must be MotoGP, Moto2 or Moto3.", reason="invalid_class")


def _seasons(services: Services, timeout: float) -> tuple[str, list[dict[str, Any]]]:
    url = _url("/motogp/v1/results/seasons")
    data = fetch_json(url, timeout)
    if not isinstance(data, list):
        raise MotoGpError(
            "MotoGP API returned an unexpected seasons payload.",
            reason="invalid_response",
        )
    rows: list[dict[str, Any]] = []
    for raw in data:
        if not isinstance(raw, Mapping):
            continue
        identifier = _clean_text(raw.get("id"))
        year = _as_int(raw.get("year"))
        if not identifier or year is None:
            continue
        rows.append(
            {
                "season_uuid": identifier,
                "year": year,
                "current": bool(raw.get("current")),
            }
        )
    return url, rows


def _resolve_season(
    services: Services, season: Any, timeout: float
) -> dict[str, Any]:
    year = _validate_season_year(season)
    url, rows = _seasons(services, timeout)
    for row in rows:
        if row["year"] == year:
            return {**row, "request_url": url}
    years = sorted(row["year"] for row in rows)
    span = f"{years[0]}-{years[-1]}" if years else "none"
    raise MotoGpError(
        f"Season {year} was not found in the MotoGP results API "
        f"(available years: {span}).",
        reason="not_found",
        status=404,
    )


# ── schedule ──────────────────────────────────────────────────────────────────


def _normalize_event(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    event_uuid = _clean_text(raw.get("id"))
    name = _clean_text(raw.get("name"))
    if not event_uuid or not name:
        return None
    circuit = raw.get("circuit") if isinstance(raw.get("circuit"), Mapping) else {}
    country = raw.get("country") if isinstance(raw.get("country"), Mapping) else {}
    return {
        "event_uuid": event_uuid,
        "name": name,
        "short_name": _clean_text(raw.get("short_name")) or None,
        "sponsored_name": _clean_text(raw.get("sponsored_name")) or None,
        "circuit": _clean_text(circuit.get("name")) or None,
        "location": _clean_text(circuit.get("place")) or None,
        "country": _clean_text(country.get("name")) or None,
        "country_iso": _clean_text(country.get("iso")) or None,
        "date_start": _clean_text(raw.get("date_start")) or None,
        "date_end": _clean_text(raw.get("date_end")) or None,
        "status": _clean_text(raw.get("status")) or None,
        "test": bool(raw.get("test")),
    }


def schedule(services: Services, season: Any = None) -> dict[str, Any]:
    """Fetch a season's events (Grands Prix and tests) from Pulselive."""
    timeout = _timeout(services)
    season_row = _resolve_season(services, season, timeout)
    url = _url(
        "/motogp/v1/results/events", {"seasonUuid": season_row["season_uuid"]}
    )
    data = fetch_json(url, timeout)
    if not isinstance(data, list):
        raise MotoGpError(
            "MotoGP API returned an unexpected events payload.",
            reason="invalid_response",
        )
    events = [
        normalized
        for normalized in (_normalize_event(item) for item in data)
        if normalized is not None
    ]
    events.sort(key=lambda event: (event.get("date_start") or "", event["name"]))
    grand_prix = [event for event in events if not event["test"]]
    tests = [event for event in events if event["test"]]
    result: dict[str, Any] = {
        "ok": True,
        "service": "schedule",
        "source": "motogp-pulselive",
        "season": season_row["year"],
        "season_uuid": season_row["season_uuid"],
        "count": len(events),
        "grand_prix_count": len(grand_prix),
        "test_count": len(tests),
        "events": events,
        "request_url": url,
    }
    if not events:
        result["note"] = f"No events are listed for {season_row['year']} yet."
    elif not grand_prix:
        result["note"] = (
            f"The {season_row['year']} calendar currently lists only "
            f"{len(tests)} test event(s); no Grands Prix have been published yet."
        )
    return result


# ── sessions and classifications ──────────────────────────────────────────────


def _session_label(type_code: str | None, number: int | None) -> str:
    if not type_code:
        return "Session"
    base = SESSION_LABELS.get(type_code.upper(), type_code)
    if number is not None and type_code.upper() in ("Q", "FP"):
        return f"{base} {number}"
    return base


def _normalize_session(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    identifier = _clean_text(raw.get("id"))
    if not identifier:
        return None
    type_code = _clean_text(raw.get("type")) or None
    number = _as_int(raw.get("number"))
    return {
        "session_uuid": identifier,
        "type": type_code,
        "label": _session_label(type_code, number),
        "number": number,
        "date": _clean_text(raw.get("date")) or None,
        "status": _clean_text(raw.get("status")) or None,
    }


def _session_types_summary(sessions: list[dict[str, Any]]) -> str:
    if not sessions:
        return "none"
    parts = []
    for session in sessions:
        code = session.get("type") or "?"
        number = session.get("number")
        parts.append(f"{code}{number}" if number is not None else str(code))
    return ", ".join(parts)


def _find_event(
    events: list[dict[str, Any]], query: Any, year: int
) -> dict[str, Any]:
    if query is None or (isinstance(query, str) and not query.strip()):
        non_test = [event for event in events if not event["test"]]
        if not non_test:
            raise MotoGpError(
                f"No Grands Prix are listed for {year} yet (the calendar "
                "currently lists only pre-season tests). Pass an event name or "
                "event_uuid to inspect a test event.",
                reason="not_found",
                status=404,
            )
        finished = [
            event
            for event in non_test
            if (event.get("status") or "").upper() == "FINISHED"
        ]
        if not finished:
            raise MotoGpError(
                f"No finished Grands Prix are available for {year} yet.",
                reason="not_found",
                status=404,
            )
        return finished[-1]

    if not isinstance(query, str):
        raise MotoGpError(
            "event must be an event name substring or an event_uuid.",
            reason="invalid_event",
        )
    text = _clean_text(query)
    if _UUID_RE.match(text):
        lowered = text.lower()
        for event in events:
            if event["event_uuid"].lower() == lowered:
                return event
        raise MotoGpError(
            f"Event {text} was not found in the {year} season.",
            reason="not_found",
            status=404,
        )

    needle = " ".join(text.lower().split())
    exact_names: list[dict[str, Any]] = []
    partial_names: list[dict[str, Any]] = []
    partial_places: list[dict[str, Any]] = []
    for event in events:
        names = [
            event.get("name") or "",
            event.get("short_name") or "",
            event.get("sponsored_name") or "",
        ]
        normalized = [" ".join(value.lower().split()) for value in names]
        if needle in normalized:
            exact_names.append(event)
            continue
        if needle in " ".join(value for value in names if value).lower():
            partial_names.append(event)
            continue
        place = " ".join(
            value
            for value in (
                event.get("circuit"),
                event.get("location"),
                event.get("country"),
            )
            if value
        ).lower()
        if needle in place:
            partial_places.append(event)
    # Prefer name matches over circuit/location/country matches so a query like
    # "thailand" picks GRAND PRIX OF THAILAND rather than a test at the same circuit.
    matches = next(
        (tier for tier in (exact_names, partial_names, partial_places) if tier), []
    )
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        names = "; ".join(
            f"{event['name']} ({event['event_uuid']})" for event in matches[:6]
        )
        raise MotoGpError(
            f"Event query {text!r} matches {len(matches)} events: {names}. "
            "Be more specific or pass the event_uuid.",
            reason="ambiguous_event",
            status=400,
        )
    available = "; ".join(event["name"] for event in events[:8]) or "none"
    raise MotoGpError(
        f"No event in the {year} season matches {text!r} "
        f"(available events: {available}).",
        reason="not_found",
        status=404,
    )


def _pick_session(
    sessions: list[dict[str, Any]], selector: Any
) -> dict[str, Any]:
    text = _clean_text(selector) if selector is not None else "race"
    if not text:
        text = "race"
    lowered = text.lower()
    for session in sessions:
        if session["session_uuid"].lower() == lowered:
            return session
    types = SESSION_ALIASES.get(lowered)
    if types is None:
        raise MotoGpError(
            "session must be one of race, sprint, qualifying, practice, warmup "
            "or a session_uuid.",
            reason="invalid_session",
        )
    matches = [
        session
        for session in sessions
        if str(session.get("type") or "").upper() in types
    ]
    if not matches:
        summary = _session_types_summary(sessions)
        raise MotoGpError(
            f"No {lowered} session is available for this event/class "
            f"(sessions: {summary}).",
            reason="not_found",
            status=404,
        )
    matches.sort(
        key=lambda session: (
            session.get("date") or "",
            session.get("number") if isinstance(session.get("number"), int) else 0,
        )
    )
    return matches[-1]


def _normalize_classification_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    rider = raw.get("rider") if isinstance(raw.get("rider"), Mapping) else {}
    name = _clean_text(rider.get("full_name"))
    if not name:
        given = _clean_text(rider.get("name"))
        surname = _clean_text(rider.get("surname"))
        name = f"{given} {surname}".strip() or _clean_text(rider.get("nickname"))
    if not name:
        return None
    country = rider.get("country") if isinstance(rider.get("country"), Mapping) else {}
    team = raw.get("team") if isinstance(raw.get("team"), Mapping) else {}
    constructor = (
        raw.get("constructor") if isinstance(raw.get("constructor"), Mapping) else {}
    )
    gap = raw.get("gap") if isinstance(raw.get("gap"), Mapping) else {}
    best_lap = raw.get("best_lap") if isinstance(raw.get("best_lap"), Mapping) else {}
    best_lap_time = _clean_text(best_lap.get("time")) or _clean_text(
        raw.get("fastest_lap")
    )
    laps = _as_int(raw.get("total_laps"))
    if laps is None:
        laps = _as_int(raw.get("laps"))
    return {
        "position": _as_int(raw.get("position")),
        "rider": name,
        "number": _as_int(rider.get("number")),
        "nationality": _clean_text(country.get("name")) or None,
        "country_iso": _clean_text(country.get("iso")) or None,
        "team": _clean_text(team.get("name")) or None,
        "manufacturer": _clean_text(constructor.get("name")) or None,
        "time": _clean_text(raw.get("time")) or best_lap_time or None,
        "gap": _clean_text(gap.get("first")) or None,
        "gap_prev": _clean_text(gap.get("prev")) or None,
        "best_lap": best_lap_time or None,
        "laps": laps,
        "points": _as_number(raw.get("points")),
        "status": _clean_text(raw.get("status")) or None,
        "top_speed": _as_float(raw.get("top_speed")),
        "average_speed": _as_float(raw.get("average_speed")),
    }


def results(
    services: Services,
    event: Any = None,
    season: Any = None,
    cls: Any = "MotoGP",
    session: Any = "race",
) -> dict[str, Any]:
    """Fetch one event's sessions and a chosen session classification."""
    timeout = _timeout(services)
    season_row = _resolve_season(services, season, timeout)
    year = season_row["year"]
    class_name, category_uuid = _resolve_class(cls)

    events_url = _url(
        "/motogp/v1/results/events", {"seasonUuid": season_row["season_uuid"]}
    )
    events_raw = fetch_json(events_url, timeout)
    if not isinstance(events_raw, list):
        raise MotoGpError(
            "MotoGP API returned an unexpected events payload.",
            reason="invalid_response",
        )
    events = [
        normalized
        for normalized in (_normalize_event(item) for item in events_raw)
        if normalized is not None
    ]
    events.sort(key=lambda item: (item.get("date_start") or "", item["name"]))
    chosen = _find_event(events, event, year)

    sessions_url = _url(
        "/motogp/v1/results/sessions",
        {"eventUuid": chosen["event_uuid"], "categoryUuid": category_uuid},
    )
    sessions_raw = fetch_json(sessions_url, timeout)
    if not isinstance(sessions_raw, list):
        raise MotoGpError(
            "MotoGP API returned an unexpected sessions payload.",
            reason="invalid_response",
        )
    sessions = [
        normalized
        for normalized in (_normalize_session(item) for item in sessions_raw)
        if normalized is not None
    ]
    sessions.sort(
        key=lambda item: (
            item.get("date") or "",
            item.get("number") if isinstance(item.get("number"), int) else 0,
        )
    )
    picked = _pick_session(sessions, session)

    classification_url = _url(
        f"/motogp/v1/results/session/{picked['session_uuid']}/classification",
        {"test": "true" if chosen["test"] else "false"},
    )
    classification: list[dict[str, Any]] = []
    classification_note: str | None = None
    file_url: str | None = None
    try:
        data = fetch_json(classification_url, timeout)
        if not isinstance(data, Mapping):
            raise MotoGpError(
                "MotoGP API returned an unexpected classification payload.",
                reason="invalid_response",
            )
        raw_rows = data.get("classification")
        if isinstance(raw_rows, list):
            classification = [
                normalized
                for normalized in (
                    _normalize_classification_row(item) for item in raw_rows
                )
                if normalized is not None
            ]
        file_url = _safe_https_url(data.get("file"))
    except MotoGpError as exc:
        if exc.status == 404:
            classification_note = (
                "No classification has been published for this session yet."
            )
        else:
            raise

    result: dict[str, Any] = {
        "ok": True,
        "service": "results",
        "source": "motogp-pulselive",
        "season": year,
        "season_uuid": season_row["season_uuid"],
        "class": class_name,
        "category_uuid": category_uuid,
        "event": chosen,
        "event_uuid": chosen["event_uuid"],
        "requested_session": session,
        "sessions": sessions,
        "session": picked,
        "session_uuid": picked["session_uuid"],
        "session_type": picked["type"],
        "session_label": picked["label"],
        "count": len(classification),
        "classification": classification,
        "file": file_url,
        "request_url": sessions_url,
        "classification_url": classification_url,
    }
    if classification_note:
        result["classification_note"] = classification_note
        result["note"] = classification_note
    elif not classification:
        result["note"] = "No classification rows were returned for this session."
    return result


# ── standings ─────────────────────────────────────────────────────────────────


def _normalize_standing_row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    rider = raw.get("rider") if isinstance(raw.get("rider"), Mapping) else {}
    name = _clean_text(rider.get("full_name"))
    if not name:
        given = _clean_text(rider.get("name"))
        surname = _clean_text(rider.get("surname"))
        name = f"{given} {surname}".strip() or _clean_text(rider.get("nickname"))
    if not name:
        return None
    country = rider.get("country") if isinstance(rider.get("country"), Mapping) else {}
    team_block = raw.get("team") if isinstance(raw.get("team"), Mapping) else {}
    constructor = (
        raw.get("constructor") if isinstance(raw.get("constructor"), Mapping) else {}
    )
    team_name = _clean_text(raw.get("team_name")) or _clean_text(team_block.get("name"))
    return {
        "position": _as_int(raw.get("position")),
        "rider": name,
        "rider_id": _clean_text(rider.get("id")) or None,
        "number": _as_int(rider.get("number")),
        "nationality": _clean_text(country.get("name")) or None,
        "country_iso": _clean_text(country.get("iso")) or None,
        "team": team_name or None,
        "manufacturer": _clean_text(constructor.get("name")) or None,
        "points": _as_number(raw.get("points")),
        "wins": _as_int(raw.get("race_wins")),
        "podiums": _as_int(raw.get("podiums")),
        "sprint_wins": _as_int(raw.get("sprint_wins")),
    }


def _fetch_standings(
    services: Services,
    season_row: dict[str, Any],
    class_name: str,
    category_uuid: str,
    timeout: float,
) -> dict[str, Any]:
    url = _url(
        "/motogp/v2/results/world-standings",
        {
            "season": season_row["season_uuid"],
            "category": category_uuid,
            "type": "rider",
        },
    )
    year = season_row["year"]
    try:
        data = fetch_json(url, timeout)
    except MotoGpError as exc:
        if exc.status == 404:
            return {
                "rows": [],
                "official": None,
                "request_url": url,
                "note": (
                    f"No world standings are published for {year} {class_name} "
                    "yet (the API returned session_not_found; the season has "
                    "not started or no results are available)."
                ),
            }
        raise
    if not isinstance(data, Mapping):
        raise MotoGpError(
            "MotoGP API returned an unexpected standings payload.",
            reason="invalid_response",
        )
    classification = data.get("classification")
    raw_rows = (
        classification.get("rider") if isinstance(classification, Mapping) else None
    )
    if raw_rows is not None and not isinstance(raw_rows, list):
        raise MotoGpError(
            "MotoGP API returned an unexpected standings payload.",
            reason="invalid_response",
        )
    rows = [
        normalized
        for normalized in (
            _normalize_standing_row(item) for item in (raw_rows or [])
        )
        if normalized is not None
    ]
    result: dict[str, Any] = {
        "rows": rows,
        "official": data.get("official"),
        "request_url": url,
    }
    if not rows:
        result["note"] = (
            f"No world standings are published for {year} {class_name} yet."
        )
    return result


def standings(
    services: Services, season: Any = None, cls: Any = "MotoGP"
) -> dict[str, Any]:
    """Fetch rider world standings for a season and class."""
    timeout = _timeout(services)
    season_row = _resolve_season(services, season, timeout)
    class_name, category_uuid = _resolve_class(cls)
    fetched = _fetch_standings(
        services, season_row, class_name, category_uuid, timeout
    )
    result: dict[str, Any] = {
        "ok": True,
        "service": "standings",
        "source": "motogp-pulselive",
        "season": season_row["year"],
        "season_uuid": season_row["season_uuid"],
        "class": class_name,
        "category_uuid": category_uuid,
        "official": fetched["official"],
        "count": len(fetched["rows"]),
        "standings": fetched["rows"],
        "request_url": fetched["request_url"],
    }
    if fetched.get("note"):
        result["note"] = fetched["note"]
    return result


# ── riders ────────────────────────────────────────────────────────────────────


def _class_label(raw: Any) -> str | None:
    text = _clean_text(raw).replace("™", "").replace("®", "").strip()
    return text or None


def _normalize_directory_rider(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    rider_id = _clean_text(raw.get("id"))
    given = _clean_text(raw.get("name"))
    surname = _clean_text(raw.get("surname"))
    full_name = f"{given} {surname}".strip() or _clean_text(raw.get("nickname"))
    if not full_name:
        return None
    country = raw.get("country") if isinstance(raw.get("country"), Mapping) else {}
    step = (
        raw.get("current_career_step")
        if isinstance(raw.get("current_career_step"), Mapping)
        else {}
    )
    team = step.get("team") if isinstance(step.get("team"), Mapping) else {}
    category = step.get("category") if isinstance(step.get("category"), Mapping) else {}
    constructor = (
        team.get("constructor") if isinstance(team.get("constructor"), Mapping) else {}
    )
    return {
        "rider_id": rider_id or None,
        "name": full_name,
        "first_name": given or None,
        "surname": surname or None,
        "nickname": _clean_text(raw.get("nickname")) or None,
        "number": _as_int(step.get("number")),
        "nationality": _clean_text(country.get("name")) or None,
        "country_iso": _clean_text(country.get("iso")) or None,
        "team": _clean_text(step.get("sponsored_team"))
        or _clean_text(team.get("name"))
        or None,
        "manufacturer": _clean_text(constructor.get("name")) or None,
        "class": _class_label(category.get("name")),
        "season": _as_int(step.get("season")),
        "in_grid": bool(step.get("in_grid")) if "in_grid" in step else None,
        "current": bool(step.get("current")) if "current" in step else None,
        "position": None,
        "points": None,
    }


def _standings_rider_row(row: dict[str, Any], class_name: str, year: int) -> dict[str, Any]:
    return {
        "rider_id": row.get("rider_id"),
        "name": row["rider"],
        "first_name": None,
        "surname": None,
        "nickname": None,
        "number": row.get("number"),
        "nationality": row.get("nationality"),
        "country_iso": row.get("country_iso"),
        "team": row.get("team"),
        "manufacturer": row.get("manufacturer"),
        "class": class_name,
        "season": year,
        "in_grid": None,
        "current": None,
        "position": row.get("position"),
        "points": row.get("points"),
    }


def riders(
    services: Services, season: Any = None, cls: Any = "MotoGP"
) -> dict[str, Any]:
    """Fetch the rider directory, or derive a historical season list from standings.

    The Pulselive /motogp/v1/riders directory only exposes each rider's current
    career step (verified: 2027 on 2027-01-02, regardless of seasonUuid). For a
    different season the plugin falls back to that season's rider standings.
    """
    timeout = _timeout(services)
    year = _validate_season_year(season)
    class_name, _ = _resolve_class(cls)
    directory_url = RIDERS_URL
    data = fetch_json(directory_url, timeout)
    if not isinstance(data, list):
        raise MotoGpError(
            "MotoGP API returned an unexpected riders payload.",
            reason="invalid_response",
        )
    directory = [
        normalized
        for normalized in (_normalize_directory_rider(item) for item in data)
        if normalized is not None
    ]
    available_classes = sorted(
        {row["class"] for row in directory if row.get("class")}
    )
    available_seasons = sorted(
        {row["season"] for row in directory if row.get("season") is not None}
    )
    matching = [
        row
        for row in directory
        if row.get("season") == year
        and (row.get("class") or "").lower() == class_name.lower()
    ]
    if matching:
        matching.sort(
            key=lambda row: (
                row.get("number") is None,
                row.get("number") or 0,
                row["name"],
            )
        )
        return {
            "ok": True,
            "service": "riders",
            "source": "riders-directory",
            "season": year,
            "class": class_name,
            "count": len(matching),
            "riders": matching,
            "available_classes": available_classes,
            "directory_seasons": available_seasons,
            "request_url": directory_url,
        }

    season_row = _resolve_season(services, year, timeout)
    _, category_uuid = _resolve_class(class_name)
    fetched = _fetch_standings(
        services, season_row, class_name, category_uuid, timeout
    )
    rows = [
        _standings_rider_row(row, class_name, year) for row in fetched["rows"]
    ]
    result: dict[str, Any] = {
        "ok": True,
        "service": "riders",
        "source": "world-standings",
        "season": year,
        "class": class_name,
        "count": len(rows),
        "riders": rows,
        "available_classes": available_classes,
        "directory_seasons": available_seasons,
        "request_url": fetched["request_url"],
        "directory_url": directory_url,
    }
    if rows:
        result["note"] = (
            f"The Pulselive riders directory only exposes each rider's current "
            f"career step ({', '.join(str(item) for item in available_seasons) or 'current'}); "
            f"this {year} {class_name} list was derived from that season's world standings."
        )
    else:
        result["note"] = (
            f"No {year} {class_name} riders are available: the riders directory "
            f"only exposes the current career step "
            f"({', '.join(str(item) for item in available_seasons) or 'unknown'}; "
            f"classes: {', '.join(available_classes) or 'none'}) and that season's "
            "standings returned no rows."
        )
    return result


# ── status ────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    """Report source, coverage, limits and timing caveats (no network)."""
    now = _utc_now()
    return {
        "ok": True,
        "plugin": "motogp-desk",
        "keyless": True,
        "current_season": now.year,
        "current_date": now.date().isoformat(),
        "timeout_seconds": _timeout(services),
        "sources": {
            "base": BASE_URL,
            "seasons": RESULTS_BASE + "/seasons",
            "events": RESULTS_BASE + "/events?seasonUuid={season_uuid}",
            "categories": RESULTS_BASE + "/categories?eventUuid={event_uuid}",
            "sessions": (
                RESULTS_BASE
                + "/sessions?eventUuid={event_uuid}&categoryUuid={category_uuid}"
            ),
            "classification": (
                RESULTS_BASE
                + "/session/{session_uuid}/classification?test=false|true"
            ),
            "world_standings": (
                WORLD_STANDINGS_URL
                + "?season={season_uuid}&category={category_uuid}&type=rider"
            ),
            "riders": RIDERS_URL,
        },
        "classes": {name: uuid for name, uuid in CLASSES.values()},
        "coverage": {
            "seasons": "1949-2027 (79 seasons listed on 2027-01-02; 2027 marked current)",
            "classes": ["MotoGP", "Moto2", "Moto3"],
            "riders_directory": (
                "Current career step only: /motogp/v1/riders ignores seasonUuid "
                "and returned 55 riders (25 MotoGP, 30 Moto2, 0 Moto3) all with "
                "current_career_step.season=2027 on 2027-01-02; older seasons "
                "fall back to world standings."
            ),
            "live_timing": (
                "Not available: live lap timing is a paid MotoGP subscription "
                "service and is not bypassed. The plugin returns published "
                "results, classifications and standings only."
            ),
        },
        "rate_limits": {
            "observed_headers": (
                "x-ratelimit-limit: 1000, 1000;w=60 (1000 requests per "
                "60-second window), x-ratelimit-remaining and x-ratelimit-reset "
                "observed on responses (remaining 999 on first calls)"
            ),
            "note": "No API key observed on public GETs; be polite and cache.",
        },
        "verified": VERIFIED_ON,
        "verified_notes": [
            "results/seasons returned 200 with 79 seasons, 1949-2027 (2027 current).",
            "results/events?seasonUuid=<2027> returned 5 events, all test=true (Valencia test finished 2026-12-01; four tests not started); no Grands Prix listed yet.",
            "results/events?seasonUuid=<2026> returned 29 events (all FINISHED); isFinished=true returned all 29 and isFinished=false returned [].",
            "results/categories?eventUuid=<2026 event> returned MotoGP, Moto2 and Moto3 with the stable UUIDs used by this plugin; categories?eventUuid for 2027 test events returned [].",
            "results/sessions requires eventUuid and categoryUuid (400 without either); 2026 MotoGP sessions were FP, PR, FP, Q, Q, SPR, WUP, RAC with Q1/Q2 numbered 1-2.",
            "results/session/{uuid}/classification?test=false works; test=true is required for test sessions (verified on the 2027 Valencia test). The plural /results/classifications endpoint does not exist (400).",
            "v1 /results/standings returns HTTP 410 Gone ('Use /motogp/v2/results/world-standings'); v2 requires season=<season_uuid>, category=<category_uuid>, type=rider and silently ignores seasonUuid (same output for every seasonUuid passed).",
            "v2 world-standings with season= returned 33 MotoGP riders for 2026 (Marc Marquez 459 pts), 35 Moto2 and 34 Moto3; 2027 returned HTTP 404 session_not_found (season not started).",
            "v1 /results/teams and /results/riders do not exist (400); /motogp/v1/riders returns 55 riders and ignores seasonUuid (identical 80,758-byte response for 2026, 2027 and no parameter).",
        ],
        "timing_caveats": [
            "This is an unofficial public Pulselive endpoint used by motogp.com; it is not a documented or supported API contract and may change or disappear without notice.",
            "The plugin never bypasses MotoGP's paid live timing subscription; it returns published results, classifications, standings and the rider directory only.",
            "Classifications and standings are provisional until official publication; race direction penalties and appeals can change results after a session.",
            "World standings can be empty before a season starts; the 2027 request returned HTTP 404 session_not_found on 2027-01-02 and is reported as count=0 with a note.",
            "Test events must be requested explicitly (name or event_uuid); the default event for motogp_results is the latest finished non-test Grand Prix.",
            "Moto2 can schedule two RAC sessions in one event; 'race' selects the last one by date/number. Qualifying selects Q2 when Q1 and Q2 both exist.",
        ],
        "notes": [
            "Read-only HTTPS GET requests to api.motogp.pulselive.com using the Python standard library only, with a descriptive User-Agent, per-request timeout (default 20 s, 5-120) and a 4 MiB response size cap.",
            "No API keys, telemetry, subprocesses, background jobs or disk writes.",
            "motogp_results makes four requests (seasons, events, sessions, classification); motogp_schedule makes two (seasons, events); motogp_standings makes two (seasons, world-standings); motogp_riders makes one for the current directory or up to three when falling back to standings for another season.",
        ],
    }
