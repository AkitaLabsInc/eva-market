"""Core service for the sports-desk plugin.

Keyless sports scores, schedules, standings and teams for major leagues.

Primary source: ESPN's public site API (unofficial, no key). The plugin tries
``https://site.api.espn.com`` first and falls back to the equivalent
``https://site.web.api.espn.com`` host when the primary host is blocked.
Live-verified fallbacks: MLB StatsAPI for MLB and the NHL API for NHL.
Production uses the standard library only.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from typing import Any

from hermes_sdk import Services

DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 12 * 1024 * 1024
USER_AGENT = "EvaSportsDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market)"

ESPN_API_HOSTS = ("https://site.api.espn.com", "https://site.web.api.espn.com")
ESPN_SITE_PREFIX = "/apis/site/v2/sports"
ESPN_STANDINGS_PREFIX = "/apis/v2/sports"

MLB_BASE_URL = "https://statsapi.mlb.com"
MLB_SCHEDULE_URL = f"{MLB_BASE_URL}/api/v1/schedule"
MLB_TEAMS_URL = f"{MLB_BASE_URL}/api/v1/teams"
MLB_STANDINGS_URL = f"{MLB_BASE_URL}/api/v1/standings"

NHL_BASE_URL = "https://api-web.nhle.com"
NHL_SCOREBOARD_URL = f"{NHL_BASE_URL}/v1/scoreboard"
NHL_STANDINGS_URL = f"{NHL_BASE_URL}/v1/standings"

ALLOWED_HOSTS = frozenset({
    "site.api.espn.com",
    "site.web.api.espn.com",
    "statsapi.mlb.com",
    "api-web.nhle.com",
})

VERIFIED_ON = "2027-01-02"

DEFAULT_STANDINGS_LIMIT = 100
MAX_STANDINGS_LIMIT = 400

# Friendly league key -> ESPN sport/league path and shape.
LEAGUES: dict[str, dict[str, str]] = {
    "nfl": {"label": "NFL", "sport": "football", "espn_league": "nfl", "kind": "team"},
    "nba": {"label": "NBA", "sport": "basketball", "espn_league": "nba", "kind": "team"},
    "wnba": {"label": "WNBA", "sport": "basketball", "espn_league": "wnba", "kind": "team"},
    "mlb": {"label": "MLB", "sport": "baseball", "espn_league": "mlb", "kind": "team"},
    "nhl": {"label": "NHL", "sport": "hockey", "espn_league": "nhl", "kind": "team"},
    "mls": {"label": "MLS", "sport": "soccer", "espn_league": "usa.1", "kind": "team"},
    "epl": {"label": "Premier League", "sport": "soccer", "espn_league": "eng.1", "kind": "team"},
    "laliga": {"label": "La Liga", "sport": "soccer", "espn_league": "esp.1", "kind": "team"},
    "champions": {
        "label": "UEFA Champions League",
        "sport": "soccer",
        "espn_league": "uefa.champions",
        "kind": "team",
    },
    "ncaaf": {
        "label": "NCAA Football",
        "sport": "football",
        "espn_league": "college-football",
        "kind": "team",
    },
    "ncaab": {
        "label": "NCAA Men's Basketball",
        "sport": "basketball",
        "espn_league": "mens-college-basketball",
        "kind": "team",
    },
    "ufc": {"label": "UFC", "sport": "mma", "espn_league": "ufc", "kind": "individual"},
    "f1": {"label": "Formula 1", "sport": "racing", "espn_league": "f1", "kind": "individual"},
    "golf": {"label": "PGA Tour", "sport": "golf", "espn_league": "pga", "kind": "individual"},
}

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MIN_DATE = date(1900, 1, 1)
MAX_DATE = date(2100, 12, 31)


class SportsError(RuntimeError):
    """One sports data request that could not be answered."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── settings ───────────────────────────────────────────────────────────────────


def _setting(services: Services, key: str, default: Any = None) -> Any:
    try:
        value = services.settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _setting_int(services: Services, key: str, default: int, low: int, high: int) -> int:
    raw = _setting(services, key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(low, min(high, value))


def timeout_seconds(services: Services) -> int:
    return _setting_int(
        services,
        "request_timeout_seconds",
        DEFAULT_TIMEOUT_SECONDS,
        MIN_TIMEOUT_SECONDS,
        MAX_TIMEOUT_SECONDS,
    )


# ── helpers ────────────────────────────────────────────────────────────────────


def _clip(value: Any, limit: int) -> str:
    if value is None:
        return ""
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return None
        return int(number) if number.is_integer() else None


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _parse_date(value: Any, field: str = "date") -> date:
    text = str(value or "").strip()
    if not DATE_RE.match(text):
        raise SportsError(f"{field} must be YYYY-MM-DD.", reason="invalid_date")
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise SportsError(f"{field} is not a valid calendar date.", reason="invalid_date") from exc
    if parsed < MIN_DATE or parsed > MAX_DATE:
        raise SportsError(
            f"{field} must be between {MIN_DATE.isoformat()} and {MAX_DATE.isoformat()}.",
            reason="invalid_date",
        )
    return parsed


def _league(value: Any) -> tuple[str, dict[str, str]]:
    key = str(value or "").strip().lower()
    if not key:
        raise SportsError(
            f"league is required. Supported leagues: {', '.join(LEAGUES)}.",
            reason="invalid_league",
        )
    meta = LEAGUES.get(key)
    if meta is None:
        raise SportsError(
            f"Unknown league '{key}'. Supported leagues: {', '.join(LEAGUES)}.",
            reason="invalid_league",
        )
    return key, meta


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text, 300)
    if isinstance(data, dict):
        for key in ("message", "error", "msg", "detail", "reason"):
            value = data.get(key)
            if isinstance(value, dict):
                msg = value.get("message") or value.get("code")
                if msg:
                    return _clip(msg, 300)
            if isinstance(value, str) and value.strip():
                return _clip(value, 300)
    return _clip(text, 300)


# ── HTTP ───────────────────────────────────────────────────────────────────────


def fetch_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> Any:
    """Send one HTTPS request to an allowlisted host and return parsed JSON."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise SportsError("Refusing a request that is not HTTPS.", reason="invalid_url")
    if parsed.hostname not in ALLOWED_HOSTS:
        raise SportsError(
            f"Refusing a request to an unlisted host: {parsed.hostname}.",
            reason="invalid_url",
        )
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method.upper()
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
        reason = (
            "rate_limited"
            if status == 429
            else ("auth" if status == 401 else "http_error")
        )
        raise SportsError(
            f"Sports request failed (HTTP {status}): {detail}",
            reason=reason,
            status=status,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise SportsError(
            f"Sports request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise SportsError("Sports response exceeded the size cap.", reason="response_too_large")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SportsError("Sports endpoint returned invalid JSON.", reason="invalid_response") from exc


# ── ESPN host fallback ─────────────────────────────────────────────────────────


def _retryable(exc: SportsError) -> bool:
    if exc.reason in ("network_error", "rate_limited", "invalid_response"):
        return True
    return exc.reason == "http_error" and (
        exc.status == 403 or (exc.status is not None and exc.status >= 500)
    )


def _fetch_first(urls: list[str], timeout: float) -> tuple[Any, str, list[tuple[str, SportsError]]]:
    """Try each URL in order; retry the next on transient failures."""
    failures: list[tuple[str, SportsError]] = []
    for url in urls:
        host = urllib.parse.urlsplit(url).netloc
        try:
            return fetch_json("GET", url, timeout=timeout), host, failures
        except SportsError as exc:
            failures.append((host, exc))
            if not _retryable(exc):
                raise
    if failures:
        detail = "; ".join(f"{host}: {exc}" for host, exc in failures)
        last = failures[-1][1]
        raise SportsError(
            f"ESPN request failed on all hosts ({detail})",
            reason=last.reason,
            status=last.status,
        )
    raise SportsError("No ESPN host was available.", reason="invalid_url")


def _host_note(host: str, failures: list[tuple[str, SportsError]]) -> str:
    if not failures or host == "site.api.espn.com":
        return ""
    detail = "; ".join(f"{h}: {exc}" for h, exc in failures)
    return f"Primary host site.api.espn.com failed ({detail}); answered by {host}."


def _espn_urls(meta: dict[str, str], suffix: str, params: dict[str, Any] | None = None) -> list[str]:
    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    return [f"{host}{suffix}{query}" for host in ESPN_API_HOSTS]


# ── status ─────────────────────────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    return {
        "ok": True,
        "plugin": "sports-desk",
        "keyless": True,
        "timeout_seconds": timeout_seconds(services),
        "supported_leagues": list(LEAGUES),
        "leagues": {
            key: {
                "label": meta["label"],
                "sport": meta["sport"],
                "league": meta["espn_league"],
                "kind": meta["kind"],
            }
            for key, meta in LEAGUES.items()
        },
        "sources": {
            "espn": {
                "role": "primary",
                "keyless": True,
                "hosts": list(ESPN_API_HOSTS),
                "scoreboard_url": (
                    f"{ESPN_API_HOSTS[0]}{ESPN_SITE_PREFIX}/{{sport}}/{{league}}"
                    "/scoreboard?dates=YYYYMMDD"
                ),
                "standings_url": (
                    f"{ESPN_API_HOSTS[0]}{ESPN_STANDINGS_PREFIX}/{{sport}}/{{league}}/standings"
                ),
                "teams_url": f"{ESPN_API_HOSTS[0]}{ESPN_SITE_PREFIX}/{{sport}}/{{league}}/teams",
                "unofficial": True,
            },
            "mlb_statsapi": {
                "role": "fallback",
                "keyless": True,
                "leagues": ["mlb"],
                "base_url": MLB_BASE_URL,
            },
            "nhl_api": {
                "role": "fallback",
                "keyless": True,
                "leagues": ["nhl"],
                "base_url": NHL_BASE_URL,
            },
        },
        "standings_limit": {
            "default": DEFAULT_STANDINGS_LIMIT,
            "max": MAX_STANDINGS_LIMIT,
        },
        "verified_notes": [
            f"Endpoints last checked {VERIFIED_ON} (UTC).",
            "ESPN site.api.espn.com returned HTTP 403 from the build host; "
            "site.web.api.espn.com answered 200 for scoreboard, teams and /apis/v2 "
            "standings, so the plugin falls back to that host.",
            "ESPN /apis/site/v2/.../standings returns 404; live standings use "
            "/apis/v2/.../standings.",
            "MLB StatsAPI (statsapi.mlb.com) and the NHL API (api-web.nhle.com) "
            "answered 200 and are used only as MLB/NHL fallbacks.",
            "Tennis ATP/WTA scoreboards answered 200 with tournament-grouped events; "
            "tennis is not exposed in v0.1.",
        ],
        "notes": (
            "Keyless public endpoints. ESPN's site API is unofficial and may change; "
            "scores may lag. Standings rows are capped by limit."
        ),
    }


# ── ESPN scoreboard ─────────────────────────────────────────────────────────────


def _espn_side(competitor: Any) -> dict[str, Any] | None:
    if not isinstance(competitor, dict):
        return None
    team = competitor.get("team") if isinstance(competitor.get("team"), dict) else {}
    athlete = competitor.get("athlete") if isinstance(competitor.get("athlete"), dict) else {}
    name = (
        team.get("displayName")
        or team.get("name")
        or athlete.get("displayName")
        or athlete.get("fullName")
        or competitor.get("displayName")
        or competitor.get("name")
    )
    abbr = (
        team.get("abbreviation")
        or athlete.get("abbreviation")
        or competitor.get("abbreviation")
    )
    score = _as_int(competitor.get("score"))
    if name is None and abbr is None and score is None:
        return None
    return {
        "name": _clip(name, 120) or "TBD",
        "abbr": _clip(abbr, 16) or None,
        "score": score,
    }


def _espn_status(status_obj: Any) -> tuple[str, str]:
    if not isinstance(status_obj, dict):
        return "other", "Status unavailable"
    stype = status_obj.get("type") if isinstance(status_obj.get("type"), dict) else {}
    state = str(stype.get("state") or "").strip().lower()
    name = str(stype.get("name") or "").upper()
    desc = str(stype.get("description") or "").strip()
    detail = str(stype.get("detail") or "").strip()
    short = str(stype.get("shortDetail") or "").strip()
    completed = bool(stype.get("completed"))
    status_detail = detail or short or desc or name or state or "Status unavailable"
    lowered = f"{name} {desc} {detail} {short}".lower()
    if "postpon" in lowered:
        return "postponed", status_detail
    if "cancel" in lowered:
        return "canceled", status_detail
    if "delay" in lowered:
        return "delayed", status_detail
    if "suspend" in lowered:
        return "suspended", status_detail
    if state == "pre":
        return "upcoming", status_detail
    if state == "in":
        return "live", status_detail
    if state == "post":
        return ("final" if completed or "final" in lowered else "other"), status_detail
    return "other", status_detail


def _competitor_order(competitor: dict[str, Any]) -> tuple[int, Any]:
    order = competitor.get("order")
    number = _as_int(order)
    if number is None:
        return (1, 0)
    return (0, number)


def _normalize_espn_game(event: Any, key: str) -> dict[str, Any]:
    event = event if isinstance(event, dict) else {}
    comp: dict[str, Any] = {}
    comps = event.get("competitions")
    if isinstance(comps, list) and comps and isinstance(comps[0], dict):
        comp = comps[0]
    status_src = (comp.get("status") if comp else None) or event.get("status")
    game_status, status_detail = _espn_status(status_src)
    raw_competitors = comp.get("competitors")
    competitors = [c for c in raw_competitors if isinstance(c, dict)] if isinstance(raw_competitors, list) else []
    home_c: dict[str, Any] | None = None
    away_c: dict[str, Any] | None = None
    for c in competitors:
        side = str(c.get("homeAway") or "").strip().lower()
        if side == "home":
            home_c = c
        elif side == "away":
            away_c = c
    if home_c is None and away_c is None and competitors:
        ordered = sorted(competitors, key=_competitor_order)
        if len(ordered) >= 2:
            home_c, away_c = ordered[0], ordered[1]
        elif len(ordered) == 1:
            home_c = ordered[0]
    elif home_c is None:
        others = [c for c in competitors if c is not away_c]
        home_c = others[0] if others else None
    elif away_c is None:
        others = [c for c in competitors if c is not home_c]
        away_c = others[0] if others else None
    venue: str | None = None
    for holder in (comp, event):
        if not isinstance(holder, dict):
            continue
        raw_venue = holder.get("venue")
        if isinstance(raw_venue, dict):
            venue = _clip(
                raw_venue.get("fullName") or raw_venue.get("name"), 200
            ) or venue
    game: dict[str, Any] = {
        "league": key,
        "id": _clip(event.get("id"), 80) or None,
        "date": _clip(event.get("date") or (comp.get("date") if comp else None), 40) or None,
        "status": game_status,
        "status_detail": status_detail,
        "name": _clip(event.get("name") or event.get("shortName"), 200) or None,
        "home": _espn_side(home_c),
        "away": _espn_side(away_c),
    }
    if venue is not None:
        game["venue"] = venue
    return game


def _espn_scoreboard(key: str, meta: dict[str, str], day: date, timeout: float) -> dict[str, Any]:
    urls = _espn_urls(
        meta,
        ESPN_SITE_PREFIX + f"/{meta['sport']}/{meta['espn_league']}/scoreboard",
        {"dates": day.strftime("%Y%m%d")},
    )
    data, host, failures = _fetch_first(urls, timeout)
    if not isinstance(data, dict):
        raise SportsError("ESPN scoreboard returned an unexpected response.", reason="invalid_response")
    events = data.get("events")
    if not isinstance(events, list):
        raise SportsError("ESPN scoreboard response did not include events.", reason="invalid_response")
    games = [
        _normalize_espn_game(event, key)
        for event in events
        if isinstance(event, dict)
    ]
    games.sort(key=lambda g: (str(g.get("date") or ""), str(g.get("id") or "")))
    note = _host_note(host, failures)
    if not games:
        empty = (
            f"No {meta['label']} games or events were returned for {day.isoformat()} "
            "(off-season, off-day or no event scheduled)."
        )
        note = f"{note} {empty}".strip()
    return {
        "ok": True,
        "league": key,
        "label": meta["label"],
        "date": day.isoformat(),
        "source": "ESPN",
        "count": len(games),
        "games": games,
        "note": note,
    }


# ── ESPN standings ──────────────────────────────────────────────────────────────


def _espn_season(data: Any) -> str | None:
    season = data.get("season") if isinstance(data, dict) else None
    if isinstance(season, dict):
        for field in ("displayName", "year"):
            value = season.get(field)
            if value not in (None, ""):
                return str(value)
    return None


def _normalize_espn_row(entry: Any) -> dict[str, Any] | None:
    entry = entry if isinstance(entry, dict) else {}
    team = entry.get("team") if isinstance(entry.get("team"), dict) else {}
    athlete = entry.get("athlete") if isinstance(entry.get("athlete"), dict) else {}
    name = (
        team.get("displayName")
        or team.get("name")
        or athlete.get("displayName")
        or athlete.get("fullName")
    )
    abbr = team.get("abbreviation") or athlete.get("abbreviation")
    ident = team.get("id") if team.get("id") is not None else athlete.get("id")
    stats: dict[str, str] = {}
    raw_stats = entry.get("stats")
    if isinstance(raw_stats, list):
        for stat in raw_stats:
            if not isinstance(stat, dict):
                continue
            stat_name = str(
                stat.get("name") or stat.get("type") or stat.get("abbreviation") or ""
            ).strip()
            if not stat_name:
                continue
            value = stat.get("displayValue")
            if value is None:
                value = stat.get("summary")
            if value is None:
                value = stat.get("value")
            stats[stat_name[:64]] = "" if value is None else _clip(value, 120)
    return {
        "team": _clip(name, 160) or None,
        "abbr": _clip(abbr, 24) or None,
        "id": str(ident) if ident not in (None, "") else None,
        "stats": stats,
    }


def _collect_espn_groups(
    node: Any, trail: list[str], out: list[tuple[str, str | None, list[Any]]]
) -> None:
    if not isinstance(node, dict):
        return
    name = _clip(node.get("name"), 160)
    abbr = _clip(node.get("abbreviation"), 40) or None
    standings = node.get("standings") if isinstance(node.get("standings"), dict) else {}
    entries = standings.get("entries") if isinstance(standings.get("entries"), list) else None
    if entries:
        group_name = name or " > ".join(t for t in trail if t) or "Standings"
        out.append((group_name, abbr, entries))
    children = node.get("children")
    if isinstance(children, list):
        for child in children:
            _collect_espn_groups(child, trail + ([name] if name else []), out)


def _espn_standings(key: str, meta: dict[str, str], limit: int, timeout: float) -> dict[str, Any]:
    urls = _espn_urls(
        meta, ESPN_STANDINGS_PREFIX + f"/{meta['sport']}/{meta['espn_league']}/standings"
    )
    data, host, failures = _fetch_first(urls, timeout)
    if not isinstance(data, dict):
        raise SportsError("ESPN standings returned an unexpected response.", reason="invalid_response")
    raw_groups: list[tuple[str, str | None, list[Any]]] = []
    _collect_espn_groups(data, [], raw_groups)
    groups: list[dict[str, Any]] = []
    returned = 0
    total_rows = 0
    for name, abbr, entries in raw_groups:
        rows: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            total_rows += 1
            if returned < limit:
                row = _normalize_espn_row(entry)
                if row is not None:
                    rows.append(row)
                    returned += 1
        if rows:
            groups.append({"name": name, "abbr": abbr, "rows": rows})
    notes: list[str] = []
    host_note = _host_note(host, failures)
    if host_note:
        notes.append(host_note)
    if total_rows > returned:
        notes.append(
            f"Showing {returned} of {total_rows} rows "
            f"(limit {limit}; raise limit up to {MAX_STANDINGS_LIMIT} for more)."
        )
    if not groups:
        notes.append(
            f"No standings were returned for {meta['label']} "
            "(ESPN may not publish standings for this league)."
        )
    return {
        "ok": True,
        "league": key,
        "label": meta["label"],
        "source": "ESPN",
        "season": _espn_season(data),
        "groups": groups,
        "count": returned,
        "total_rows": total_rows,
        "truncated": total_rows > returned,
        "limit": limit,
        "note": " ".join(notes),
    }


# ── ESPN teams ─────────────────────────────────────────────────────────────────


def _normalize_espn_team(team: Any) -> dict[str, Any] | None:
    if not isinstance(team, dict):
        return None
    ident = team.get("id")
    name = team.get("displayName") or team.get("name")
    abbr = team.get("abbreviation")
    if name is None and abbr is None:
        return None
    return {
        "id": str(ident) if ident not in (None, "") else None,
        "name": _clip(name, 160) or None,
        "abbr": _clip(abbr, 24) or None,
        "location": _clip(team.get("location"), 120) or None,
        "nickname": _clip(team.get("nickname") or team.get("name"), 120) or None,
        "slug": _clip(team.get("slug"), 120) or None,
    }


def _espn_teams(key: str, meta: dict[str, str], timeout: float) -> dict[str, Any]:
    urls = _espn_urls(meta, ESPN_SITE_PREFIX + f"/{meta['sport']}/{meta['espn_league']}/teams")
    data, host, failures = _fetch_first(urls, timeout)
    if not isinstance(data, dict):
        raise SportsError("ESPN teams returned an unexpected response.", reason="invalid_response")
    sports = data.get("sports")
    if not isinstance(sports, list):
        raise SportsError("ESPN teams response did not include sports.", reason="invalid_response")
    teams: list[dict[str, Any]] = []
    for sport in sports:
        if not isinstance(sport, dict):
            continue
        leagues = sport.get("leagues")
        if not isinstance(leagues, list):
            continue
        for league in leagues:
            if not isinstance(league, dict):
                continue
            raw_teams = league.get("teams")
            if not isinstance(raw_teams, list):
                continue
            for item in raw_teams:
                team = item.get("team") if isinstance(item.get("team"), dict) else item
                normalized = _normalize_espn_team(team)
                if normalized is not None:
                    teams.append(normalized)
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for team in teams:
        ident = team.get("id")
        if ident is not None:
            if ident in seen:
                continue
            seen.add(ident)
        deduped.append(team)
    deduped.sort(key=lambda t: (str(t.get("name") or "").casefold(), str(t.get("abbr") or "")))
    note = _host_note(host, failures)
    if not deduped:
        empty = (
            f"ESPN returned no team list for {meta['label']} "
            "(individual sport or not published)."
        )
        note = f"{note} {empty}".strip()
    return {
        "ok": True,
        "league": key,
        "label": meta["label"],
        "source": "ESPN",
        "count": len(deduped),
        "teams": deduped,
        "note": note,
    }


# ── MLB StatsAPI fallback ───────────────────────────────────────────────────────


def _normalize_mlb_team(team: Any) -> dict[str, Any] | None:
    if not isinstance(team, dict):
        return None
    return {
        "id": str(team.get("id")) if team.get("id") is not None else None,
        "name": _clip(team.get("name"), 160) or None,
        "abbr": _clip(team.get("abbreviation"), 24) or None,
        "location": _clip(team.get("locationName"), 120) or None,
        "nickname": _clip(team.get("teamName"), 120) or None,
        "league": _clip((team.get("league") or {}).get("name"), 120) or None,
        "division": _clip((team.get("division") or {}).get("name"), 120) or None,
    }


def _mlb_teams(timeout: float) -> tuple[list[dict[str, Any]], str]:
    params = urllib.parse.urlencode({"sportId": "1"})
    url = f"{MLB_TEAMS_URL}?{params}"
    data = fetch_json("GET", url, timeout=timeout)
    if not isinstance(data, dict):
        raise SportsError("MLB StatsAPI teams returned an unexpected response.", reason="invalid_response")
    raw_teams = data.get("teams")
    if not isinstance(raw_teams, list):
        raise SportsError("MLB StatsAPI teams response did not include teams.", reason="invalid_response")
    teams: list[dict[str, Any]] = []
    for team in raw_teams:
        normalized = _normalize_mlb_team(team)
        if normalized is not None and team.get("active") is not False:
            teams.append(normalized)
    teams.sort(key=lambda t: (str(t.get("name") or "").casefold(), str(t.get("abbr") or "")))
    note = ""
    if not teams:
        note = f"No MLB teams were returned (active teams only)."
    return teams, note


def _mlb_standings(today: date, timeout: float) -> tuple[list[dict[str, Any]], str | None, str]:
    season = today.year
    params = urllib.parse.urlencode(
        {
            "leagueId": "103,104",
            "season": str(season),
            "standingsTypes": "regularSeason",
            "hydrate": "division",
        }
    )
    url = f"{MLB_STANDINGS_URL}?{params}"
    data = fetch_json("GET", url, timeout=timeout)
    if not isinstance(data, dict):
        raise SportsError("MLB StatsAPI standings returned an unexpected response.", reason="invalid_response")
    records = data.get("records")
    if not isinstance(records, list):
        raise SportsError("MLB StatsAPI standings did not include records.", reason="invalid_response")
    used_season = season
    if not records and season > MIN_DATE.year:
        # Off-season: retry once with the previous season (final standings).
        used_season = season - 1
        params_prev = urllib.parse.urlencode(
            {
                "leagueId": "103,104",
                "season": str(used_season),
                "standingsTypes": "regularSeason",
                "hydrate": "division",
            }
        )
        data = fetch_json("GET", f"{MLB_STANDINGS_URL}?{params_prev}", timeout=timeout)
        if not isinstance(data, dict):
            raise SportsError("MLB StatsAPI standings returned an unexpected response.", reason="invalid_response")
        records = data.get("records")
        if not isinstance(records, list):
            raise SportsError("MLB StatsAPI standings did not include records.", reason="invalid_response")
    groups: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        division = record.get("division") if isinstance(record.get("division"), dict) else {}
        team_records = record.get("teamRecords")
        if not isinstance(team_records, list):
            continue
        rows: list[dict[str, Any]] = []
        for team_record in team_records:
            if not isinstance(team_record, dict):
                continue
            team = team_record.get("team") if isinstance(team_record.get("team"), dict) else {}
            streak = team_record.get("streak") if isinstance(team_record.get("streak"), dict) else {}
            stats = {
                "wins": team_record.get("wins"),
                "losses": team_record.get("losses"),
                "winPercent": team_record.get("winningPercentage"),
                "gamesBack": team_record.get("gamesBack"),
                "divisionRank": team_record.get("divisionRank"),
                "leagueRank": team_record.get("leagueRank"),
                "sportRank": team_record.get("sportRank"),
                "streak": streak.get("streakCode"),
                "runsScored": team_record.get("runsScored"),
                "runsAllowed": team_record.get("runsAllowed"),
                "runDifferential": team_record.get("runDifferential"),
            }
            rows.append(
                {
                    "team": _clip(team.get("name"), 160) or None,
                    "abbr": _clip(team.get("abbreviation"), 24) or None,
                    "id": str(team.get("id")) if team.get("id") is not None else None,
                    "stats": {
                        key: "" if value is None else str(value)
                        for key, value in stats.items()
                    },
                }
            )
        groups.append(
            {
                "name": _clip(division.get("name"), 120) or f"Division {division.get('id') or '?'}",
                "abbr": _clip(division.get("abbreviation"), 24) or None,
                "rows": rows,
            }
        )
    note = ""
    if used_season != season:
        note = (
            f"No {season} regular-season standings yet; "
            f"showing {used_season} standings."
        )
    if not groups:
        note = f"No MLB standings were returned for season {used_season}."
    return groups, str(used_season), note


# ── NHL API fallback ────────────────────────────────────────────────────────────


def _nhl_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if not isinstance(value, dict):
        return None
    for key in ("default", "fr"):
        text = value.get(key)
        if text not in (None, ""):
            return str(text).strip()
    return None


def _normalize_nhl_side(team: Any) -> dict[str, Any] | None:
    if not isinstance(team, dict):
        return None
    return {
        "name": _nhl_text(team.get("name")),
        "abbr": _nhl_text(team.get("abbrev")),
        "score": _as_int(team.get("score")),
    }


def _normalize_nhl_game(game: Any) -> dict[str, Any] | None:
    if not isinstance(game, dict):
        return None
    state = str(game.get("gameState") or "").strip().upper()
    sched = str(game.get("gameScheduleState") or "OK").strip().upper()
    status = "other"
    status_detail = "Status unavailable"
    if sched in ("PPD", "POSTPONED"):
        status = "postponed"
        status_detail = "Postponed"
    elif sched in ("CNCL", "CANCELLED", "CANCELED"):
        status = "canceled"
        status_detail = "Canceled"
    elif state in ("FUT", "PRE"):
        status = "upcoming"
        status_detail = "Scheduled"
    elif state in ("LIVE", "CRIT"):
        status = "live"
        status_detail = "Live"
    elif state in ("FINAL", "OFF"):
        status = "final"
        status_detail = "Final"
    home = game.get("homeTeam") if isinstance(game.get("homeTeam"), dict) else {}
    away = game.get("awayTeam") if isinstance(game.get("awayTeam"), dict) else {}
    venue = game.get("venue") if isinstance(game.get("venue"), dict) else {}
    away_name = _nhl_text(away.get("name"))
    home_name = _nhl_text(home.get("name"))
    venue_name = _nhl_text(venue.get("default"))
    game_out: dict[str, Any] = {
        "league": "nhl",
        "id": str(game.get("id")) if game.get("id") is not None else None,
        "date": game.get("startTimeUTC") or game.get("gameDate"),
        "status": status,
        "status_detail": status_detail,
        "name": f"{away_name} at {home_name}" if away_name and home_name else None,
        "home": _normalize_nhl_side(home),
        "away": _normalize_nhl_side(away),
    }
    if venue_name:
        game_out["venue"] = venue_name
    return game_out


def _nhl_scoreboard(day: date, timeout: float) -> tuple[list[dict[str, Any]], str]:
    url = f"{NHL_SCOREBOARD_URL}/{day.isoformat()}"
    data = fetch_json("GET", url, timeout=timeout)
    if not isinstance(data, dict):
        raise SportsError("NHL API scoreboard returned an unexpected response.", reason="invalid_response")
    by_date = data.get("gamesByDate")
    if not isinstance(by_date, list):
        raise SportsError("NHL API scoreboard response did not include gamesByDate.", reason="invalid_response")
    target = day.isoformat()
    games: list[dict[str, Any]] = []
    for entry in by_date:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("date") or "").strip() != target:
            continue
        raw_games = entry.get("games")
        if not isinstance(raw_games, list):
            continue
        for game in raw_games:
            normalized = _normalize_nhl_game(game)
            if normalized is not None:
                games.append(normalized)
    games.sort(key=lambda g: (str(g.get("date") or ""), str(g.get("id") or "")))
    note = ""
    if not games:
        note = (
            f"No NHL games were returned for {target} "
            "(off-season or no games scheduled)."
        )
    return games, note


def _nhl_standings(day: date, timeout: float) -> tuple[list[dict[str, Any]], str]:
    url = f"{NHL_STANDINGS_URL}/{day.isoformat()}"
    data = fetch_json("GET", url, timeout=timeout)
    if not isinstance(data, dict):
        raise SportsError("NHL API standings returned an unexpected response.", reason="invalid_response")
    raw_standings = data.get("standings")
    if not isinstance(raw_standings, list):
        raise SportsError("NHL API standings response did not include standings.", reason="invalid_response")
    groups: dict[str, dict[str, Any]] = {}
    for row in raw_standings:
        if not isinstance(row, dict):
            continue
        division_name = _nhl_text(row.get("divisionName"))
        division_abbr = _nhl_text(row.get("divisionAbbrev"))
        key_name = division_name or "League"
        group = groups.setdefault(
            key_name,
            {"name": key_name, "abbr": division_abbr, "rows": []},
        )
        stats = {
            "points": row.get("points"),
            "wins": row.get("wins"),
            "losses": row.get("losses"),
            "otLosses": row.get("otLosses"),
            "gamesPlayed": row.get("gamesPlayed"),
            "goalFor": row.get("goalFor"),
            "goalAgainst": row.get("goalAgainst"),
            "goalDifferential": row.get("goalDifferential"),
            "divisionSequence": row.get("divisionSequence"),
            "conferenceSequence": row.get("conferenceSequence"),
            "leagueSequence": row.get("leagueSequence"),
            "wildcardSequence": row.get("wildcardSequence"),
            "streak": row.get("streakCode"),
            "l10Wins": row.get("l10Wins"),
            "l10Losses": row.get("l10Losses"),
            "l10OtLosses": row.get("l10OtLosses"),
        }
        group["rows"].append(
            {
                "team": _nhl_text(row.get("teamName")),
                "abbr": _nhl_text(row.get("teamAbbrev")),
                "id": str(row.get("id")) if row.get("id") is not None else None,
                "stats": {
                    key: "" if value is None else str(value)
                    for key, value in stats.items()
                },
            }
        )
    groups_out = sorted(groups.values(), key=lambda g: str(g.get("name") or "").casefold())
    season = None
    raw_season = data.get("seasonId")
    if raw_season is not None:
        season = str(raw_season)
    return groups_out, season


def _nhl_teams(day: date, timeout: float) -> tuple[list[dict[str, Any]], str]:
    groups, _season = _nhl_standings(day, timeout)
    teams: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in groups:
        for row in group.get("rows") or []:
            abbr = str(row.get("abbr") or "").strip()
            if not abbr or abbr in seen:
                continue
            seen.add(abbr)
            teams.append(
                {
                    "id": row.get("id"),
                    "name": row.get("team"),
                    "abbr": abbr,
                    "location": None,
                    "nickname": None,
                    "slug": None,
                }
            )
    teams.sort(key=lambda t: (str(t.get("name") or "").casefold(), str(t.get("abbr") or "")))
    note = ""
    if not teams:
        note = f"No NHL teams were returned (active teams only)."
    return teams, note


# ── MLB StatsAPI scoreboard fallback ───────────────────────────────────────────


def _normalize_mlb_side(side: Any) -> dict[str, Any] | None:
    if not isinstance(side, dict):
        return None
    team = side.get("team") if isinstance(side.get("team"), dict) else {}
    name = team.get("name") or side.get("name")
    abbr = team.get("abbreviation") or side.get("abbreviation")
    return {
        "name": _clip(name, 120) or None,
        "abbr": _clip(abbr, 16) or None,
        "score": _as_int(side.get("score")),
    }


def _normalize_mlb_game(game: Any) -> dict[str, Any] | None:
    if not isinstance(game, dict):
        return None
    status = game.get("status") if isinstance(game.get("status"), dict) else {}
    detail = str(status.get("detailedState") or "").strip()
    abstract = str(status.get("abstractGameState") or "").strip()
    lowered = detail.lower()
    if "postpon" in lowered:
        state = "postponed"
    elif "cancel" in lowered:
        state = "canceled"
    elif "delay" in lowered:
        state = "delayed"
    elif "suspend" in lowered:
        state = "suspended"
    elif abstract == "Final":
        state = "final"
    elif abstract == "Live":
        state = "live"
    elif abstract == "Preview":
        state = "upcoming"
    else:
        state = "other"
    teams = game.get("teams") if isinstance(game.get("teams"), dict) else {}
    home = teams.get("home") if isinstance(teams.get("home"), dict) else {}
    away = teams.get("away") if isinstance(teams.get("away"), dict) else {}
    home_team = home.get("team") if isinstance(home.get("team"), dict) else {}
    away_team = away.get("team") if isinstance(away.get("team"), dict) else {}
    away_name = _clip(away_team.get("name") or away.get("name"), 120)
    home_name = _clip(home_team.get("name") or home.get("name"), 120)
    venue = game.get("venue") if isinstance(game.get("venue"), dict) else {}
    venue_name = _clip(venue.get("name"), 200)
    game_out: dict[str, Any] = {
        "league": "mlb",
        "id": _clip(game.get("gamePk"), 80) or None,
        "date": _clip(game.get("gameDate") or game.get("officialDate"), 40) or None,
        "status": state,
        "status_detail": detail or abstract or state or "Status unavailable",
        "name": f"{away_name} at {home_name}" if away_name and home_name else None,
        "home": _normalize_mlb_side(home),
        "away": _normalize_mlb_side(away),
    }
    if venue_name:
        game_out["venue"] = venue_name
    return game_out


def _mlb_scoreboard(day: date, timeout: float) -> tuple[list[dict[str, Any]], str]:
    params = urllib.parse.urlencode(
        {"sportId": "1", "date": day.isoformat(), "hydrate": "team,linescore"}
    )
    url = f"{MLB_SCHEDULE_URL}?{params}"
    data = fetch_json("GET", url, timeout=timeout)
    if not isinstance(data, dict):
        raise SportsError("MLB StatsAPI returned an unexpected response.", reason="invalid_response")
    dates = data.get("dates")
    if not isinstance(dates, list):
        raise SportsError("MLB StatsAPI schedule did not include dates.", reason="invalid_response")
    games: list[dict[str, Any]] = []
    for day_row in dates:
        if not isinstance(day_row, dict):
            continue
        games_raw = day_row.get("games")
        if not isinstance(games_raw, list):
            continue
        for game in games_raw:
            normalized = _normalize_mlb_game(game)
            if normalized is not None:
                games.append(normalized)
    games.sort(key=lambda g: (str(g.get("date") or ""), str(g.get("id") or "")))
    note = ""
    if not games:
        note = (
            f"No MLB games were returned for {day.isoformat()} "
            "(off-season or no games scheduled)."
        )
    return games, note


# ── public operations ──────────────────────────────────────────────────────────


def _validate_limit(value: Any) -> int:
    message = f"limit must be an integer between 1 and {MAX_STANDINGS_LIMIT}."
    if isinstance(value, bool):
        raise SportsError(message, reason="invalid_limit")
    if isinstance(value, float) and not value.is_integer():
        raise SportsError(message, reason="invalid_limit")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise SportsError(message, reason="invalid_limit") from exc
    if number < 1 or number > MAX_STANDINGS_LIMIT:
        raise SportsError(message, reason="invalid_limit")
    return number


def _combined_error(fallback_label: str, espn_exc: SportsError, fb_exc: SportsError) -> SportsError:
    return SportsError(
        f"ESPN failed ({espn_exc}) and the {fallback_label} fallback also failed ({fb_exc}).",
        reason="upstream_error",
    )


def scoreboard(services: Services, league_key: Any, day_text: Any = None) -> dict[str, Any]:
    """Return normalized games for one league and date (default today, UTC)."""
    key, meta = _league(league_key)
    if day_text is None or not str(day_text).strip():
        day = _utc_today()
    else:
        day = _parse_date(day_text, "date")
    timeout = timeout_seconds(services)
    try:
        return _espn_scoreboard(key, meta, day, timeout)
    except SportsError as espn_exc:
        if key == "mlb":
            try:
                games, fb_note = _mlb_scoreboard(day, timeout)
            except SportsError as fb_exc:
                raise _combined_error("MLB StatsAPI", espn_exc, fb_exc) from fb_exc
            return _fallback_scoreboard(key, meta, day, "MLB StatsAPI", games, fb_note, espn_exc)
        if key == "nhl":
            try:
                games, fb_note = _nhl_scoreboard(day, timeout)
            except SportsError as fb_exc:
                raise _combined_error("NHL API", espn_exc, fb_exc) from fb_exc
            return _fallback_scoreboard(key, meta, day, "NHL API", games, fb_note, espn_exc)
        raise


def _fallback_scoreboard(
    key: str,
    meta: dict[str, str],
    day: date,
    source: str,
    games: list[dict[str, Any]],
    fb_note: str,
    espn_exc: SportsError,
) -> dict[str, Any]:
    notes = [f"ESPN unavailable ({espn_exc}); used {source} fallback."]
    if fb_note:
        notes.append(fb_note)
    return {
        "ok": True,
        "league": key,
        "label": meta["label"],
        "date": day.isoformat(),
        "source": source,
        "count": len(games),
        "games": games,
        "note": " ".join(notes),
    }


def standings(
    services: Services,
    league_key: Any,
    limit: Any = DEFAULT_STANDINGS_LIMIT,
) -> dict[str, Any]:
    """Return normalized standings groups/rows for one league."""
    key, meta = _league(league_key)
    limit_value = _validate_limit(limit)
    timeout = timeout_seconds(services)
    try:
        return _espn_standings(key, meta, limit_value, timeout)
    except SportsError as espn_exc:
        if key == "mlb":
            try:
                groups, season, fb_note = _mlb_standings(_utc_today(), timeout)
            except SportsError as fb_exc:
                raise _combined_error("MLB StatsAPI", espn_exc, fb_exc) from fb_exc
            return _fallback_standings(
                key, meta, "MLB StatsAPI", groups, season, fb_note, espn_exc, limit_value
            )
        if key == "nhl":
            try:
                groups, season = _nhl_standings(_utc_today(), timeout)
                fb_note = ""
            except SportsError as fb_exc:
                raise _combined_error("NHL API", espn_exc, fb_exc) from fb_exc
            return _fallback_standings(
                key, meta, "NHL API", groups, season, fb_note, espn_exc, limit_value
            )
        raise


def _fallback_standings(
    key: str,
    meta: dict[str, str],
    source: str,
    groups: list[dict[str, Any]],
    season: str | None,
    fb_note: str,
    espn_exc: SportsError,
    limit: int,
) -> dict[str, Any]:
    out_groups: list[dict[str, Any]] = []
    returned = 0
    total_rows = 0
    for group in groups:
        rows: list[dict[str, Any]] = []
        for row in group.get("rows") or []:
            total_rows += 1
            if returned < limit:
                rows.append(row)
                returned += 1
        if rows:
            out_groups.append({"name": group.get("name"), "abbr": group.get("abbr"), "rows": rows})
    notes = [f"ESPN unavailable ({espn_exc}); used {source} fallback."]
    if fb_note:
        notes.append(fb_note)
    if total_rows > returned:
        notes.append(
            f"Showing {returned} of {total_rows} rows "
            f"(limit {limit}; raise limit up to {MAX_STANDINGS_LIMIT} for more)."
        )
    if not out_groups:
        notes.append(f"No standings were returned for {meta['label']}.")
    return {
        "ok": True,
        "league": key,
        "label": meta["label"],
        "source": source,
        "season": season,
        "groups": out_groups,
        "count": returned,
        "total_rows": total_rows,
        "truncated": total_rows > returned,
        "limit": limit,
        "note": " ".join(notes),
    }


def teams(services: Services, league_key: Any) -> dict[str, Any]:
    """Return normalized teams for one league."""
    key, meta = _league(league_key)
    timeout = timeout_seconds(services)
    try:
        return _espn_teams(key, meta, timeout)
    except SportsError as espn_exc:
        if key == "mlb":
            try:
                teams_list, fb_note = _mlb_teams(timeout)
            except SportsError as fb_exc:
                raise _combined_error("MLB StatsAPI", espn_exc, fb_exc) from fb_exc
            return _fallback_teams(key, meta, "MLB StatsAPI", teams_list, fb_note, espn_exc)
        if key == "nhl":
            try:
                teams_list, fb_note = _nhl_teams(_utc_today(), timeout)
            except SportsError as fb_exc:
                raise _combined_error("NHL API", espn_exc, fb_exc) from fb_exc
            return _fallback_teams(key, meta, "NHL API", teams_list, fb_note, espn_exc)
        raise


def _fallback_teams(
    key: str,
    meta: dict[str, str],
    source: str,
    teams_list: list[dict[str, Any]],
    fb_note: str,
    espn_exc: SportsError,
) -> dict[str, Any]:
    notes = [f"ESPN unavailable ({espn_exc}); used {source} fallback."]
    if fb_note:
        notes.append(fb_note)
    return {
        "ok": True,
        "league": key,
        "label": meta["label"],
        "source": source,
        "count": len(teams_list),
        "teams": teams_list,
        "note": " ".join(notes),
    }
