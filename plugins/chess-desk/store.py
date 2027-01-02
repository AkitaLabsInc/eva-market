"""Core service for the chess-desk plugin.

Chess data from the Lichess public API, read-only over HTTPS with the Python
standard library only:

- Public user profiles, Glicko-2 ratings per perf, and game counts.
- Real-time online status for a single user.
- Leaderboards for a speed or variant.
- Daily puzzle and puzzle-by-id, with the game they came from.

Lichess asks every client to send a descriptive ``User-Agent`` and to make one
request at a time. Rate limits are applied dynamically; HTTP 429 means the client
was throttled and should wait about a minute before retrying. The plugin paces
requests inside one call (``min_interval_seconds``, default 1.0) and never
retries automatically. No API key, no account actions, no engine analysis.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from hermes_sdk import Services

VERIFIED_ON = "2027-01-02"

LICHESS_BASE = "https://lichess.org/api"
LICHESS_HOST = "lichess.org"
LICHESS_SITE = "https://lichess.org"

USER_AGENT = "EvaChessDesk/0.1 (contact@example.invalid)"

DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 2 * 1024 * 1024

DEFAULT_MIN_INTERVAL = 1.0
MIN_MIN_INTERVAL = 0.0
MAX_MIN_INTERVAL = 10.0

DEFAULT_TOP_LIMIT = 10
MIN_TOP_LIMIT = 1
MAX_TOP_LIMIT = 20

USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{2,30}$")
PUZZLE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")

# Verified against https://lichess.org/api (OpenAPI 2.0.190) on 2027-01-02.
# There is no "standard" or "correspondence" leaderboard; "standard" is not a
# Lichess perf type (classical is the closest full-game speed).
LEADERBOARD_PERFS = (
    "ultraBullet",
    "bullet",
    "blitz",
    "rapid",
    "classical",
    "chess960",
    "crazyhouse",
    "antichess",
    "atomic",
    "horde",
    "kingOfTheHill",
    "racingKings",
    "threeCheck",
)
_PERF_LOOKUP = {perf.lower(): perf for perf in LEADERBOARD_PERFS}

# The compact perfs block returned on a user profile for the well-known speeds.
PROFILE_PERFS = ("bullet", "blitz", "rapid", "classical", "puzzle", "correspondence")

_LAST_REQUEST = 0.0


class ChessError(RuntimeError):
    """One Lichess request or input that could not be answered."""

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


def min_interval(services: Services) -> float:
    raw = _setting_float(services, "min_interval_seconds", DEFAULT_MIN_INTERVAL)
    return max(MIN_MIN_INTERVAL, min(MAX_MIN_INTERVAL, raw))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def _ms_to_iso(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        millis = int(value)
        return datetime.fromtimestamp(millis / 1000.0, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return None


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


def _safe_lichess_url(value: Any, fallback: str) -> str:
    text = str(value or "").strip()
    if text.startswith(f"{LICHESS_SITE}/@") or text.startswith(f"{LICHESS_SITE}/"):
        parsed = urllib.parse.urlsplit(text)
        if parsed.scheme == "https" and (parsed.hostname or "").lower() == LICHESS_HOST:
            return text
    return fallback


def _error_message(raw: bytes) -> str:
    if not raw:
        return ""
    text = raw[:4096].decode("utf-8", "replace").strip()
    if not text:
        return ""
    if text.startswith("<"):
        return "Lichess returned an HTML page instead of JSON"
    try:
        data = json.loads(text)
    except Exception:
        return _clip(text)
    if isinstance(data, Mapping):
        for key in ("error", "message", "detail", "details", "info"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value)
    return _clip(text)


# ── HTTP ──────────────────────────────────────────────────────────────────────


def fetch_json(url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Any:
    """Send one HTTPS GET to lichess.org and return parsed JSON.

    Refuses non-HTTPS URLs, hosts other than lichess.org, credentials in the URL
    and paths outside ``/api/``. Sends a descriptive User-Agent, accepts JSON,
    enforces a response size cap and maps HTTP, network, size and JSON failures
    to :class:`ChessError`.
    """
    parsed = urllib.parse.urlsplit(str(url or ""))
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or host != LICHESS_HOST
        or not parsed.path.startswith("/api/")
    ):
        raise ChessError(
            "Refusing a request that is not HTTPS to lichess.org/api/.",
            reason="invalid_url",
        )
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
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
            message = f"Lichess request failed (HTTP 404): {detail}"
        elif status == 429:
            reason = "rate_limited"
            message = (
                "Lichess rate limit hit (HTTP 429). Wait about a minute before "
                "retrying and reduce request frequency; Lichess asks clients to "
                "make one request at a time."
            )
        elif status == 400:
            reason = "bad_request"
            message = f"Lichess rejected the request (HTTP 400): {detail}"
        else:
            reason = "http_error"
            message = f"Lichess request failed (HTTP {status}): {detail}"
        raise ChessError(message, reason=reason, status=status) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        detail = str(getattr(exc, "reason", exc) or type(exc).__name__)
        raise ChessError(
            f"Lichess request failed (network error): {detail}",
            reason="network_error",
        ) from exc
    if len(raw) > MAX_BODY_BYTES:
        raise ChessError(
            f"Lichess response exceeded the size cap ({MAX_BODY_BYTES} bytes).",
            reason="response_too_large",
        )
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ChessError(
            "Lichess returned invalid JSON.", reason="invalid_response"
        ) from exc


def _pace(services: Services) -> None:
    """Space Lichess requests inside one call; never sleeps when set to 0."""
    global _LAST_REQUEST
    interval = min_interval(services)
    if interval <= 0:
        _LAST_REQUEST = time.monotonic()
        return
    now = time.monotonic()
    if _LAST_REQUEST:
        wait = interval - (now - _LAST_REQUEST)
        if wait > 0:
            time.sleep(min(wait, interval))
    _LAST_REQUEST = time.monotonic()


def _get_json(services: Services, url: str) -> Any:
    _pace(services)
    return fetch_json(url, timeout=_timeout(services))


# ── validation ────────────────────────────────────────────────────────────────


def _validate_username(username: Any) -> str:
    text = str(username or "").strip()
    if not USERNAME_RE.match(text):
        raise ChessError(
            "username must be 2-30 characters: letters, digits, underscore or hyphen.",
            reason="invalid_username",
        )
    return text


def _validate_top_limit(limit: Any) -> int:
    if limit is None:
        return DEFAULT_TOP_LIMIT
    if isinstance(limit, bool) or (isinstance(limit, float) and not limit.is_integer()):
        raise ChessError(
            f"limit must be between {MIN_TOP_LIMIT} and {MAX_TOP_LIMIT}.",
            reason="invalid_limit",
        )
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise ChessError(
            f"limit must be between {MIN_TOP_LIMIT} and {MAX_TOP_LIMIT}.",
            reason="invalid_limit",
        ) from exc
    if value < MIN_TOP_LIMIT or value > MAX_TOP_LIMIT:
        raise ChessError(
            f"limit must be between {MIN_TOP_LIMIT} and {MAX_TOP_LIMIT}.",
            reason="invalid_limit",
        )
    return value


def _validate_perf(perf: Any) -> str:
    raw = _clean_text(perf) if perf is not None else ""
    if not raw:
        return "blitz"
    canonical = _PERF_LOOKUP.get(raw.lower())
    if canonical is None:
        allowed = ", ".join(LEADERBOARD_PERFS)
        hint = ""
        if raw.lower() in ("standard", "classical_standard"):
            hint = " 'standard' is not a Lichess perf; use classical, rapid or blitz."
        elif raw.lower() in ("correspondence", "puzzle"):
            hint = f" There is no {raw.lower()} leaderboard on Lichess."
        raise ChessError(
            f"perf must be one of: {allowed}.{hint}", reason="invalid_perf"
        )
    return canonical


def _validate_puzzle_id(puzzle_id: Any) -> str:
    text = str(puzzle_id or "").strip()
    if not PUZZLE_ID_RE.match(text):
        raise ChessError(
            "puzzle id must be 3-32 letters, digits, underscore or hyphen.",
            reason="invalid_puzzle_id",
        )
    return text


# ── normalization ─────────────────────────────────────────────────────────────


def _normalize_perf(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, Mapping):
        return None
    out: dict[str, Any] = {}
    rating = _as_int(entry.get("rating"))
    if rating is not None:
        out["rating"] = rating
    rd = _as_int(entry.get("rd"))
    if rd is not None:
        out["rd"] = rd
    progress_raw = entry.get("prog") if "prog" in entry else entry.get("progress")
    progress = _as_int(progress_raw)
    if progress is not None:
        out["progress"] = progress
    games = _as_int(entry.get("games"))
    if games is not None:
        out["games"] = games
    if entry.get("prov") is True or entry.get("provisional") is True:
        out["provisional"] = True
    return out or None


def _normalize_user(data: Mapping[str, Any]) -> dict[str, Any]:
    username = _clean_text(data.get("username") or data.get("id"))
    if not username:
        raise ChessError("Lichess returned a user without a username.", reason="invalid_response")
    fallback_url = f"{LICHESS_SITE}/@{username}"
    profile = data.get("profile") if isinstance(data.get("profile"), Mapping) else {}

    perfs_raw = data.get("perfs") if isinstance(data.get("perfs"), Mapping) else {}
    perfs: dict[str, Any] = {}
    for key in PROFILE_PERFS:
        normalized = _normalize_perf(perfs_raw.get(key))
        if normalized is not None:
            perfs[key] = normalized

    count_raw = data.get("count")
    if not isinstance(count_raw, Mapping):
        count_raw = data.get("counts") if isinstance(data.get("counts"), Mapping) else {}
    counts: dict[str, Any] = {}
    mapping = (
        ("games", "all"),
        ("rated", "rated"),
        ("wins", "win"),
        ("losses", "loss"),
        ("draws", "draw"),
        ("playing", "playing"),
    )
    for out_key, raw_key in mapping:
        value = _as_int(count_raw.get(raw_key))
        if value is not None:
            counts[out_key] = value
    puzzle_games = _as_int(
        (perfs_raw.get("puzzle") or {}).get("games")
        if isinstance(perfs_raw.get("puzzle"), Mapping)
        else None
    )
    if puzzle_games is not None:
        counts["puzzle"] = puzzle_games

    result: dict[str, Any] = {
        "username": username,
        "perfs": perfs,
        "counts": counts,
        "url": _safe_lichess_url(data.get("url"), fallback_url),
    }
    title = _clean_text(data.get("title"))
    if title:
        result["title"] = title
    real_name = _clean_text(profile.get("realName"))
    if real_name:
        result["name"] = real_name
    country = _clean_text(profile.get("flag")).upper()
    if country:
        result["country"] = country
    created_at = _ms_to_iso(data.get("createdAt"))
    if created_at:
        result["created_at"] = created_at
    last_seen = _ms_to_iso(data.get("seenAt"))
    if last_seen:
        result["last_seen"] = last_seen
    if data.get("disabled") is True:
        result["disabled"] = True
    return result


def _normalize_leaderboard(data: Any, perf: str, limit: int) -> list[dict[str, Any]]:
    if not isinstance(data, Mapping) or not isinstance(data.get("users"), list):
        raise ChessError(
            "Lichess leaderboard response was missing the users list.",
            reason="invalid_response",
        )
    rows: list[dict[str, Any]] = []
    for raw in data["users"]:
        if not isinstance(raw, Mapping):
            continue
        username = _clean_text(raw.get("username") or raw.get("id"))
        if not username:
            continue
        perfs_map = raw.get("perfs") if isinstance(raw.get("perfs"), Mapping) else {}
        perf_entry = perfs_map.get(perf)
        rating = _as_int(perf_entry.get("rating")) if isinstance(perf_entry, Mapping) else None
        progress = (
            _as_int(perf_entry.get("progress"))
            if isinstance(perf_entry, Mapping)
            else None
        )
        row: dict[str, Any] = {"rank": len(rows) + 1, "username": username}
        title = _clean_text(raw.get("title"))
        if title:
            row["title"] = title
        if rating is not None:
            row["rating"] = rating
        if progress is not None:
            row["progress"] = progress
        if raw.get("online") is True:
            row["online"] = True
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


def _normalize_puzzle(data: Any, *, source: str) -> dict[str, Any]:
    if not isinstance(data, Mapping):
        raise ChessError("Lichess puzzle response was not an object.", reason="invalid_response")
    puzzle = data.get("puzzle")
    if not isinstance(puzzle, Mapping):
        raise ChessError("Lichess puzzle response was missing puzzle data.", reason="invalid_response")
    puzzle_id = _clean_text(puzzle.get("id"))
    if not puzzle_id:
        raise ChessError("Lichess puzzle response was missing an id.", reason="invalid_response")

    themes: list[str] = []
    if isinstance(puzzle.get("themes"), list):
        themes = [str(t) for t in puzzle["themes"] if str(t).strip()]
    solution: list[str] = []
    if isinstance(puzzle.get("solution"), list):
        solution = [str(move) for move in puzzle["solution"] if str(move).strip()]

    result: dict[str, Any] = {
        "source": source,
        "id": puzzle_id,
        "themes": themes,
        "solution": solution,
        "moves": solution,
        "solution_first": solution[0] if solution else None,
        "solution_length": len(solution),
        "url": f"{LICHESS_SITE}/training/{puzzle_id}",
        "fetched_at": _iso_now(),
    }
    rating = _as_int(puzzle.get("rating"))
    if rating is not None:
        result["rating"] = rating
    plays = _as_int(puzzle.get("plays"))
    if plays is not None:
        result["plays"] = plays
    fen = _clean_text(puzzle.get("fen"))
    if fen:
        result["initial_fen"] = fen
    initial_ply = _as_int(puzzle.get("initialPly"))
    if initial_ply is not None:
        result["initial_ply"] = initial_ply
    last_move = _clean_text(puzzle.get("lastMove"))
    if last_move:
        result["last_move"] = last_move

    game = data.get("game")
    if isinstance(game, Mapping):
        game_id = _clean_text(game.get("id"))
        game_out: dict[str, Any] = {}
        if game_id:
            game_out["id"] = game_id
            game_out["url"] = f"{LICHESS_SITE}/{game_id}"
            result["game_url"] = f"{LICHESS_SITE}/{game_id}"
        perf = game.get("perf") if isinstance(game.get("perf"), Mapping) else {}
        perf_key = _clean_text(perf.get("key"))
        if perf_key:
            game_out["perf"] = perf_key
        perf_name = _clean_text(perf.get("name"))
        if perf_name:
            game_out["perf_name"] = perf_name
        if isinstance(game.get("rated"), bool):
            game_out["rated"] = game["rated"]
        clock = _clean_text(game.get("clock"))
        if clock:
            game_out["clock"] = clock
        players: list[dict[str, Any]] = []
        if isinstance(game.get("players"), list):
            for raw in game["players"]:
                if not isinstance(raw, Mapping):
                    continue
                player: dict[str, Any] = {}
                pname = _clean_text(raw.get("name"))
                if pname:
                    player["name"] = pname
                pid = _clean_text(raw.get("id"))
                if pid:
                    player["id"] = pid
                ptitle = _clean_text(raw.get("title"))
                if ptitle:
                    player["title"] = ptitle
                prating = _as_int(raw.get("rating"))
                if prating is not None:
                    player["rating"] = prating
                color = _clean_text(raw.get("color"))
                if color:
                    player["color"] = color
                if player:
                    players.append(player)
        if players:
            game_out["players"] = players
        pgn = _clean_text(game.get("pgn"))
        if pgn:
            game_out["pgn"] = pgn[:4000]
        if game_out:
            result["game"] = game_out
    result["spoiler_note"] = (
        "spoiler warning: solution holds the full line in UCI notation; reveal solution "
        "(or solution_first) only when the user asks for the answer."
    )
    return result


# ── public service functions ──────────────────────────────────────────────────


def status(services: Services) -> dict[str, Any]:
    return {
        "ok": True,
        "plugin": "chess-desk",
        "source": "Lichess public API",
        "base_url": LICHESS_BASE,
        "keyless": True,
        "coverage": (
            "Lichess online chess only: public profiles, Lichess Glicko-2 ratings, "
            "leaderboards and puzzles. Not FIDE, USCF or over-the-board ratings; no "
            "game analysis engine and no account actions."
        ),
        "verified_on": VERIFIED_ON,
        "timeout_seconds": _timeout(services),
        "min_interval_seconds": min_interval(services),
        "tools": ["chess_status", "chess_profile", "chess_top", "chess_puzzle"],
        "endpoints": {
            "profile": "GET https://lichess.org/api/user/{username}",
            "status": "GET https://lichess.org/api/users/status?ids={username}",
            "user_perf": "GET https://lichess.org/api/user/{username}/perf/{perf}",
            "leaderboard": "GET https://lichess.org/api/player/top/{nb}/{perfType}",
            "daily_puzzle": "GET https://lichess.org/api/puzzle/daily",
            "puzzle": "GET https://lichess.org/api/puzzle/{id}",
        },
        "leaderboard_perfs": list(LEADERBOARD_PERFS),
        "rate_limits": (
            "Lichess requires a descriptive User-Agent and asks clients to make one "
            "request at a time. Limits are applied dynamically; HTTP 429 means "
            "throttled — wait about a minute, reduce request frequency, and do not "
            "retry in a loop. This plugin paces requests inside one call by "
            "min_interval_seconds (default 1.0) and never retries automatically."
        ),
        "rate_limit_notes": [
            "Shared or cloud IPs may hit HTTP 429 sooner; the plugin returns a "
            "rate_limited tool error with the wait-a-minute guidance.",
            "chess_profile makes up to two requests (user profile + online status); "
            "chess_top and chess_puzzle make one. The status lookup for /api/users/status "
            "is cheap and can be called about every 5 seconds upstream.",
            "The API reference does not publish a numeric request rate; treat one "
            "request at a time as the baseline.",
        ],
        "caveats": [
            "Ratings and counts are as published by Lichess at request time; Lichess "
            "ratings are Glicko-2 with rd/provisional flags, not official FIDE Elo.",
            "Perfs with zero games still carry provisional default ratings; check "
            "games or provisional on a perf before treating it as meaningful.",
            "counts come from the user's count object (all/win/loss/draw); puzzle "
            "count comes from perfs.puzzle.games when Lichess publishes it.",
            "Leaderboard rows from /api/player/top do not include country/federation.",
            "online comes from /api/users/status: only online users carry online=true; "
            "offline users (or users absent from the response) are reported online=false.",
            "Puzzle solutions are in UCI notation and included in full; do not spoil "
            "them unless asked.",
            "chess_profile requires the username; there is no user search endpoint here.",
        ],
        "verified_notes": [
            "GET /api/user/DrNykterstein returned 200 with username, title, perfs, "
            "count, createdAt, seenAt and url; profile was empty for that account.",
            "GET /api/user/DrNykterstein/perf/blitz returned 200 with glicko, nb, "
            "progress, rank, percentile and stat.",
            "GET /api/player/top/5/blitz returned 200 with users[] carrying username, "
            "perfs.blitz.rating, title and online; /api/top/blitz returned 404.",
            "GET /api/puzzle/daily returned 200 with game and puzzle; "
            "GET /api/puzzle/{id} returned 200 for the daily id; an unknown id "
            "returned HTTP 404 HTML.",
            "GET /api/users/status?ids=... returned 200; offline users had only id/name "
            "while online flags appear only when true.",
            "Training URLs https://lichess.org/training/{id} returned 200; game page "
            "URLs https://lichess.org/{game_id} are constructed and may be challenged "
            "(HTTP 403 to a bare curl).",
        ],
        "no_account_actions": True,
        "no_engine_analysis": True,
    }


def profile(services: Services, username: Any) -> dict[str, Any]:
    name = _validate_username(username)
    quoted = urllib.parse.quote(name, safe="")
    data = _get_json(services, f"{LICHESS_BASE}/user/{quoted}")
    if not isinstance(data, Mapping) or not (data.get("username") or data.get("id")):
        raise ChessError(
            f"Lichess returned no profile for '{name}'.", reason="invalid_response"
        )
    result = _normalize_user(data)
    result["source"] = "lichess"
    result["fetched_at"] = _iso_now()

    notes: list[str] = []
    status_url = f"{LICHESS_BASE}/users/status?" + urllib.parse.urlencode(
        {"ids": result["username"]}
    )
    try:
        rows = _get_json(services, status_url)
    except ChessError as exc:
        notes.append(
            "Online status lookup failed "
            f"({exc.reason}); online was omitted. Profile data is unaffected."
        )
    else:
        if isinstance(rows, list):
            online = False
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                row_id = _clean_text(row.get("id") or row.get("name")).lower()
                if row_id == result["username"].lower():
                    online = row.get("online") is True
                    break
            result["online"] = online
        else:
            notes.append(
                "Online status response was not a list; online was omitted."
            )
    if notes:
        result["notes"] = notes
    return result


def top(services: Services, *, perf: Any = None, limit: Any = None) -> dict[str, Any]:
    canonical_perf = _validate_perf(perf)
    count_limit = _validate_top_limit(limit)
    url = (
        f"{LICHESS_BASE}/player/top/{count_limit}/"
        f"{urllib.parse.quote(canonical_perf, safe='')}"
    )
    data = _get_json(services, url)
    players = _normalize_leaderboard(data, canonical_perf, count_limit)
    return {
        "source": "lichess",
        "perf": canonical_perf,
        "limit": count_limit,
        "count": len(players),
        "players": players,
        "fetched_at": _iso_now(),
        "note": (
            "Lichess leaderboard rows do not include country or federation; rows "
            "are in Lichess rank order."
        ),
    }


def puzzle(services: Services, puzzle_id: Any = None) -> dict[str, Any]:
    if puzzle_id is None or (isinstance(puzzle_id, str) and not puzzle_id.strip()):
        data = _get_json(services, f"{LICHESS_BASE}/puzzle/daily")
        return _normalize_puzzle(data, source="daily")
    pid = _validate_puzzle_id(puzzle_id)
    data = _get_json(services, f"{LICHESS_BASE}/puzzle/{urllib.parse.quote(pid, safe='')}")
    result = _normalize_puzzle(data, source="id")
    if result.get("source") == "id" and result.get("id") != pid:
        # Lichess answers with the canonical puzzle; keep its id and note mismatch.
        result["requested_id"] = pid
    return result
