"""NASCAR national series schedules, results and standings from cf.nascar.com.

Public "cacher" JSON endpoints live-verified on 2027-01-02 (keyless, HTTPS, stdlib
``urllib``):

- Schedule (all three national series):
  ``https://cf.nascar.com/cacher/{season}/{series_id}/race_list_basic.json``
  with series_id 1 = Cup, 2 = Xfinity / O'Reilly Auto Parts Series, 3 = Trucks.
  2027 Cup's first race was race_id 5697 "Wheatley Vodka Clash" at Daytona on
  2027-02-13; 2026 / 2025 schedule files were also verified.
- Race weekend feed (race info, results, stage results, schedule):
  ``https://cf.nascar.com/cacher/{season}/{series_id}/{race_id}/weekend-feed.json``
  Verified for completed 2026 races 5601 (Cup, 40 results), 5639 (Xfinity, 38) and
  5670 (Trucks, 35). 2027 race 5697 returned the race with an empty ``results`` list
  before the race had been run.
- Driver standings:
  ``https://cf.nascar.com/cacher/{season}/{series_id}/points-feed.json`` and
  ``https://cf.nascar.com/cacher/{season}/{series_id}/final/{series_id}-drivers-points.json``
  (identical for the completed 2026 and 2025 seasons). A not-yet-started season's path
  (e.g. ``2027/1``) served the previous season's final file on 2027-01-02, so this
  store checks the season schedule for a past/completed race before trusting standings.

Not available: ``race_results.json``, ``standings.json`` and ``driver_standings.json``
under season/race directories returned HTTP 403 AccessDenied, and
``https://www.nascar.com/feed/`` returned HTTP 403 (Cloudflare), so no news tool is
exposed. No live timing is implemented (``/cacher/live/series_{id}/{race_id}/live-feed.json``
exists but is out of scope).

Read-only HTTPS GETs with a descriptive User-Agent, per-request timeout and response
size cap; no API key, cache, telemetry, subprocesses or disk writes.
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

from hermes_sdk import Services

PLUGIN = "nascar-desk"
VERSION = "0.1.0"
USER_AGENT = "EvaNascarDesk/0.1.0 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
VERIFIED_ON = "2027-01-02"
SOURCE_LABEL = "NASCAR public cacher JSON (cf.nascar.com)"
BASE_URL = "https://cf.nascar.com/cacher"
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_STANDINGS_LIMIT = 20
MAX_LIMIT = 100
MIN_SEASON = 2010
MAX_SEASON_AHEAD = 2

SERIES: dict[str, dict[str, Any]] = {
    "cup": {"series_id": 1, "label": "NASCAR Cup Series"},
    "xfinity": {"series_id": 2, "label": "NASCAR O'Reilly Auto Parts Series (Xfinity)"},
    "trucks": {"series_id": 3, "label": "NASCAR Craftsman Truck Series"},
}

SERIES_ALIASES: dict[str, str] = {
    "cup": "cup",
    "1": "cup",
    "series_1": "cup",
    "xfinity": "xfinity",
    "2": "xfinity",
    "series_2": "xfinity",
    "oreilly": "xfinity",
    "o'reilly": "xfinity",
    "trucks": "trucks",
    "truck": "trucks",
    "3": "trucks",
    "series_3": "trucks",
}

CAVEATS = [
    "Unofficial public cacher endpoints: cf.nascar.com/cacher/... powers NASCAR.com but is "
    "undocumented and has no SLA; paths, availability and JSON shapes may change without "
    "notice. Missing keys return HTTP 403 AccessDenied from the CDN rather than 404; the "
    "plugin reports those as not_found (with status 403).",
    "Results come from weekend-feed.json and may be provisional until NASCAR certifies the "
    "race (inspection_complete). Post-race penalties, disqualifications and appeals can "
    "change classifications, points and standings after publication; treat results with "
    "results_provisional=true accordingly.",
    "No live timing or live leaderboard is implemented: only schedules, race weekend feeds "
    "and driver standings are read. A live feed exists at "
    "/cacher/live/series_{series_id}/{race_id}/live-feed.json but is outside this plugin.",
    "Standings caveat: for a season that has not started, the cacher path can still serve the "
    "previous season's final file (2027/1 points-feed.json returned the 2026 final with "
    "2,501 points for Kyle Larson on 2027-01-02). The plugin checks the schedule for a "
    "past/completed race first: an explicit not-yet-started season returns an empty "
    "standings list with a note instead of mislabelled data, and an omitted season falls "
    "back to the most recent completed season with a note.",
    "Schedule date fields have no timezone suffix and are treated as UTC for status "
    "comparison; early-season dates can be placeholders (2027 entries carried T00:00:00) "
    "and broadcasters/times, race distances and even rounds can change or be postponed.",
    "Series 2 is the O'Reilly Auto Parts Series (formerly Xfinity); the series key stays "
    "'xfinity' for continuity, matching the official schedule file under series_id 2.",
    "nascar_news is omitted: https://www.nascar.com/feed/ returned HTTP 403 (Cloudflare "
    "challenge) to non-browser clients on 2027-01-02 and no other clean official RSS feed "
    "was verified.",
]

VERIFIED_NOTES = [
    "2027-01-02: GET https://cf.nascar.com/cacher/2027/1/race_list_basic.json returned "
    "HTTP 200 with 40 races; first was race_id 5697, series_id 1, 'Wheatley Vodka Clash', "
    "track 'Daytona International Speedway', date_scheduled '2027-02-13T00:00:00', "
    "television_broadcaster 'FS1', radio_broadcaster 'MRN', scheduled_laps 70, "
    "scheduled_distance 175; last was race_id 5736 (2027-11-14).",
    "2027-01-02: GET /cacher/2027/2/race_list_basic.json and /cacher/2027/3/race_list_basic.json "
    "returned HTTP 200 with 33 and 25 races respectively; 2026 files returned 40 (Cup, "
    "race_ids 5593-5601), 33 (Xfinity, 5634-5639) and 25 (Trucks, 5667-5670); 2025 Cup "
    "returned 41 races.",
    "2027-01-02: GET /cacher/2026/1/5601/weekend-feed.json returned HTTP 200 with "
    "weekend_race[0].results of 40 rows (keys include finishing_position, starting_position, "
    "car_number, driver_fullname, team_name, car_make, car_model, laps_led, points_earned, "
    "finishing_status, inspection_complete=true); Xfinity 5639 returned 38 results and "
    "Trucks 5670 returned 35. 2027 race 5697 returned HTTP 200 with results=[] and "
    "inspection_complete=false (race not yet run).",
    "2027-01-02: GET /cacher/2026/1/points-feed.json and "
    "/cacher/2026/1/final/1-drivers-points.json both returned HTTP 200 with 57 rows "
    "(identical payload), led by Kyle Larson with 2,501 points; 2026 series 2 and 3 and "
    "2025 Cup final standings were also HTTP 200.",
    "2027-01-02: GET /cacher/2027/1/points-feed.json and "
    "/cacher/2027/1/final/1-drivers-points.json returned HTTP 200 but the payload was "
    "byte-identical to the 2026 final standings (Kyle Larson, 2,501 points, 36 starts) — "
    "the not-yet-started season path serves the previous season's final file.",
    "2027-01-02: GET /cacher/2026/1/5601/race_results.json, /stage_results.json, "
    "/lap_notes.json, /lap_times.json, /driver_points.json and season-level standings.json, "
    "driver_standings.json, points.json all returned HTTP 403 AccessDenied (S3 XML); the "
    "weekend feed and points files above are the verified paths.",
    "2027-01-02: GET https://www.nascar.com/feed/ returned HTTP 403 (Cloudflare challenge) "
    "to urllib and to a headless browser, so nascar_news was not implemented.",
]

Fetcher = Callable[[str, dict[str, str]], Any]


class NascarError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


# ── helpers ───────────────────────────────────────────────────────────────────


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_number(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _parse_dt(value: Any) -> datetime | None:
    text = _clean(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _http_error_detail(exc: BaseException) -> str:
    try:
        raw = exc.read(400)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - best-effort error detail
        return ""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    text = " ".join(str(raw).split())
    return text[:200]


def _is_missing(exc: NascarError) -> bool:
    return exc.reason == "http" and exc.status in (403, 404)


def _series_key(value: Any) -> str:
    if value is None:
        return "cup"
    text = _clean(value)
    if not text:
        return "cup"
    key = SERIES_ALIASES.get(text.lower())
    if key is None:
        raise NascarError(
            f"Unknown series {value!r}; use 'cup', 'xfinity' or 'trucks'.",
            reason="invalid_series",
        )
    return key


def _season_value(value: Any, current_year: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise NascarError("season must be a four-digit year.", reason="invalid_season")
    try:
        season = int(value)
    except (TypeError, ValueError) as exc:
        raise NascarError("season must be a four-digit year.", reason="invalid_season") from exc
    if season < MIN_SEASON or season > current_year + MAX_SEASON_AHEAD:
        raise NascarError(
            f"season must be between {MIN_SEASON} and {current_year + MAX_SEASON_AHEAD}.",
            reason="invalid_season",
        )
    return season


def _limit_value(value: Any, *, default: int | None, maximum: int) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool):
        raise NascarError(f"limit must be an integer between 1 and {maximum}.", reason="invalid_limit")
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise NascarError(
            f"limit must be an integer between 1 and {maximum}.", reason="invalid_limit"
        ) from exc
    if limit < 1 or limit > maximum:
        raise NascarError(f"limit must be between 1 and {maximum}.", reason="invalid_limit")
    return limit


def _race_id_value(value: Any) -> int:
    if isinstance(value, bool):
        raise NascarError("race_id must be a positive integer.", reason="invalid_race_id")
    try:
        race_id = int(value)
    except (TypeError, ValueError) as exc:
        raise NascarError("race_id must be a positive integer.", reason="invalid_race_id") from exc
    if race_id <= 0:
        raise NascarError("race_id must be a positive integer.", reason="invalid_race_id")
    return race_id


def _norm_schedule_row(row: Any, now_naive: datetime) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    race_id = _to_int(row.get("race_id"))
    if race_id is None:
        return None
    date_text = _clean(row.get("date_scheduled")) or _clean(row.get("race_date"))
    if row.get("inspection_complete") is True:
        status = "completed"
    else:
        race_dt = _parse_dt(date_text)
        status = "pending_results" if race_dt is not None and race_dt <= now_naive else "upcoming"
    item: dict[str, Any] = {
        "race_id": race_id,
        "name": _clean(row.get("race_name")) or "Unknown race",
        "status": status,
    }
    for key, src in (("track", "track_name"), ("date_scheduled", "date_scheduled")):
        value = _clean(row.get(src))
        if value:
            item[key] = value
    tv = _clean(row.get("television_broadcaster"))
    if tv:
        item["tv"] = tv
    radio = _clean(row.get("radio_broadcaster"))
    if radio:
        item["radio"] = radio
    laps = _to_int(row.get("scheduled_laps"))
    if laps is not None:
        item["laps"] = laps
    distance = _to_number(row.get("scheduled_distance"))
    if distance is not None:
        item["distance"] = distance
    return item


def _normalize_results(raw: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return rows
    for item in raw:
        if not isinstance(item, dict):
            continue
        finish = _to_int(item.get("finishing_position"))
        if finish is None:
            continue
        row: dict[str, Any] = {
            "finish": finish,
            "driver": _clean(item.get("driver_fullname")) or "Unknown driver",
        }
        number = _clean(item.get("car_number"))
        if number:
            row["number"] = number
        team = _clean(item.get("team_name"))
        if team:
            row["team"] = team
        manufacturer = _clean(item.get("car_make"))
        if manufacturer:
            row["manufacturer"] = manufacturer
        start = _to_int(item.get("starting_position"))
        if start is not None:
            row["start"] = start
        laps_led = _to_int(item.get("laps_led"))
        if laps_led is not None:
            row["laps_led"] = laps_led
        status = _clean(item.get("finishing_status"))
        if status:
            row["status"] = status
        points = _to_int(item.get("points_earned"))
        if points is not None:
            row["points"] = points
        rows.append(row)
    rows.sort(key=lambda r: r["finish"])
    return rows


def _normalize_standings(raw: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return rows
    for item in raw:
        if not isinstance(item, dict):
            continue
        position = _to_int(item.get("position"))
        if position is None:
            continue
        row: dict[str, Any] = {
            "position": position,
            "driver": _clean(item.get("driver_name")) or "Unknown driver",
        }
        driver_id = _to_int(item.get("driver_id"))
        if driver_id is not None:
            row["driver_id"] = driver_id
        points = _to_int(item.get("points"))
        if points is not None:
            row["points"] = points
        delta = _to_int(item.get("delta_leader"))
        if delta is not None:
            row["behind_leader"] = abs(delta)
        for key, src in (
            ("wins", "wins"),
            ("top_5", "top_5"),
            ("top_10", "top_10"),
            ("poles", "poles"),
            ("starts", "starts"),
            ("laps_led", "laps_led"),
            ("dnf", "dnf"),
            ("playoff_points", "playoff_points"),
            ("playoff_rank", "playoff_rank"),
        ):
            value = _to_int(item.get(src))
            if value is not None:
                row[key] = value
        rows.append(row)
    rows.sort(key=lambda r: r["position"])
    return rows


class NascarStore:
    def __init__(
        self,
        services: Services,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock

    # -- settings -------------------------------------------------------------

    def _timeout(self) -> float:
        value: Any = DEFAULT_TIMEOUT_SECONDS
        settings = getattr(self._services, "settings", None)
        if settings is not None:
            try:
                value = settings.get("request_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
            except Exception:  # noqa: BLE001 - defensive settings read
                value = DEFAULT_TIMEOUT_SECONDS
        try:
            if isinstance(value, bool):
                raise ValueError
            number = int(value)
        except (TypeError, ValueError):
            number = DEFAULT_TIMEOUT_SECONDS
        return float(max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, number)))

    def _year(self) -> int:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).year

    def _now_naive(self) -> datetime:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).replace(tzinfo=None)

    # -- HTTP -----------------------------------------------------------------

    def _decode_payload(self, source: str, payload: Any) -> Any:
        if payload is None:
            raise NascarError(f"{source}: empty response.", reason="bad_upstream_response")
        if isinstance(payload, (bytes, bytearray, str)):
            text = (
                payload.decode("utf-8", "replace")
                if isinstance(payload, (bytes, bytearray))
                else payload
            )
            if not text.strip():
                raise NascarError(f"{source}: empty response.", reason="bad_upstream_response")
            try:
                return json.loads(text)
            except (ValueError, TypeError) as exc:
                raise NascarError(
                    f"{source}: response was not valid JSON.", reason="bad_upstream_response"
                ) from exc
        return payload

    def _fetch_json(self, source: str, url: str) -> Any:
        if not isinstance(url, str) or not url.startswith("https://"):
            raise NascarError(f"{source}: refusing non-HTTPS URL.", reason="invalid_url")
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except NascarError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise NascarError(
                    f"{source}: request failed ({type(exc).__name__}).", reason="network"
                ) from exc
            return self._decode_payload(source, payload)
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except urllib.error.HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            detail = _http_error_detail(exc)
            message = f"{source}: HTTP {code}."
            if detail:
                message += f" {detail}"
            raise NascarError(message, reason="http", status=code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise NascarError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise NascarError(f"{source}: response too large.", reason="too_large")
        return self._decode_payload(source, bytes(body))

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        year = self._year()
        timeout = self._timeout()
        return {
            "ok": True,
            "plugin": PLUGIN,
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "source": SOURCE_LABEL,
            "verified": True,
            "verified_at": VERIFIED_ON,
            "base_url": BASE_URL,
            "series": [
                {
                    "key": key,
                    "series_id": info["series_id"],
                    "label": info["label"],
                }
                for key, info in SERIES.items()
            ],
            "endpoints": {
                "schedule": f"{BASE_URL}/{{season}}/{{series_id}}/race_list_basic.json",
                "race_results": f"{BASE_URL}/{{season}}/{{series_id}}/{{race_id}}/weekend-feed.json",
                "standings": f"{BASE_URL}/{{season}}/{{series_id}}/points-feed.json",
                "standings_final": f"{BASE_URL}/{{season}}/{{series_id}}/final/{{series_id}}-drivers-points.json",
            },
            "default_season": year,
            "limits": {
                "standings_default": DEFAULT_STANDINGS_LIMIT,
                "max_limit": MAX_LIMIT,
                "race_results_default": "all (capped at 100)",
            },
            "timeout_seconds": timeout,
            "settings": {"request_timeout_seconds": timeout},
            "caveats": CAVEATS,
            "verified_notes": VERIFIED_NOTES,
            "omitted_tools": {
                "nascar_news": (
                    "Omitted: https://www.nascar.com/feed/ returned HTTP 403 (Cloudflare) on "
                    "2027-01-02; no clean official RSS feed was verified. Use web_search or "
                    "news-radar for NASCAR news."
                ),
                "live_timing": (
                    "Omitted: no keyless live timing/leaderboard tool; this plugin reads "
                    "schedules, weekend feeds and driver standings only."
                ),
            },
        }

    # -- schedule -------------------------------------------------------------

    def _season_schedule(
        self, series_key: str, season: int, now_naive: datetime
    ) -> tuple[list[dict[str, Any]], str]:
        series_id = SERIES[series_key]["series_id"]
        url = f"{BASE_URL}/{season}/{series_id}/race_list_basic.json"
        try:
            payload = self._fetch_json(f"NASCAR {series_key} schedule", url)
        except NascarError as exc:
            if _is_missing(exc):
                raise NascarError(
                    f"NASCAR {series_key} schedule for {season} is not available "
                    f"(HTTP {exc.status}).",
                    reason="not_found",
                    status=exc.status,
                ) from exc
            raise
        if not isinstance(payload, list):
            raise NascarError(
                "NASCAR schedule: unexpected response shape.", reason="bad_upstream_response"
            )
        races: list[dict[str, Any]] = []
        for row in payload:
            item = _norm_schedule_row(row, now_naive)
            if item is not None:
                races.append(item)
        return races, url

    def schedule(self, series: Any = None, season: Any = None) -> dict[str, Any]:
        key = _series_key(series)
        year = self._year()
        now_naive = self._now_naive()
        requested = _season_value(season, year)
        note: str | None = None
        races: list[dict[str, Any]] | None = None
        url = ""
        season_used = requested if requested is not None else year
        if requested is not None:
            races, url = self._season_schedule(key, requested, now_naive)
        else:
            last_exc: NascarError | None = None
            for candidate in (year, year - 1, year - 2):
                if candidate < MIN_SEASON:
                    break
                try:
                    races, url = self._season_schedule(key, candidate, now_naive)
                except NascarError as exc:
                    if exc.reason == "not_found":
                        last_exc = exc
                        continue
                    raise
                season_used = candidate
                if candidate != year:
                    note = f"{year} {key} schedule is not published; showing {candidate}."
                break
            if races is None:
                raise last_exc or NascarError(
                    f"NASCAR {key} schedule is not available.", reason="not_found"
                )
        result: dict[str, Any] = {
            "ok": True,
            "series": key,
            "series_label": SERIES[key]["label"],
            "series_id": SERIES[key]["series_id"],
            "season": season_used,
            "count": len(races),
            "races": races,
            "source": SOURCE_LABEL,
            "source_url": url,
            "fetched_at": iso_utc(self._clock()),
        }
        if note:
            result["note"] = note
        if not races:
            result["note"] = (
                f"{result.get('note', '')} No races are listed for this season yet.".strip()
            )
        return result

    # -- race -----------------------------------------------------------------

    def _weekend_feed(
        self, series_key: str, season: int, race_id: int
    ) -> tuple[dict[str, Any], str]:
        series_id = SERIES[series_key]["series_id"]
        url = f"{BASE_URL}/{season}/{series_id}/{race_id}/weekend-feed.json"
        payload = self._fetch_json(f"NASCAR {series_key} race {race_id}", url)
        if not isinstance(payload, dict) or not isinstance(payload.get("weekend_race"), list):
            raise NascarError(
                "NASCAR weekend feed: unexpected response shape.",
                reason="bad_upstream_response",
            )
        races = [row for row in payload["weekend_race"] if isinstance(row, dict)]
        if not races:
            raise NascarError(
                f"NASCAR race {race_id} was not found in the {season} {series_key} weekend feed.",
                reason="not_found",
            )
        return races[0], url

    def _season_started(
        self, series_key: str, season: int, now_naive: datetime
    ) -> tuple[bool, str | None, bool]:
        """Return (started, first_race_date, schedule_available)."""
        try:
            races, _ = self._season_schedule(series_key, season, now_naive)
        except NascarError as exc:
            if exc.reason == "not_found":
                return False, None, False
            raise
        past = [r for r in races if r.get("status") in ("completed", "pending_results")]
        first_race = next(
            (r["date_scheduled"] for r in races if r.get("date_scheduled")), None
        )
        return bool(past), first_race, True

    def race(
        self,
        series: Any = None,
        race_id: Any = None,
        latest: bool = False,
        season: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        key = _series_key(series)
        series_id = SERIES[key]["series_id"]
        year = self._year()
        now_naive = self._now_naive()
        lim = _limit_value(limit, default=None, maximum=MAX_LIMIT)
        explicit_season = _season_value(season, year)
        rid = _race_id_value(race_id) if race_id is not None else None
        note: str | None = None
        season_used = explicit_season if explicit_season is not None else year
        data: dict[str, Any] | None = None
        url = ""

        if rid is not None:
            candidates = (
                [explicit_season]
                if explicit_season is not None
                else [year - i for i in range(0, 4)]
            )
            for candidate in candidates:
                if candidate is None or candidate < MIN_SEASON:
                    continue
                try:
                    data, url = self._weekend_feed(key, candidate, rid)
                except NascarError as exc:
                    if _is_missing(exc):
                        if explicit_season is not None:
                            raise NascarError(
                                f"NASCAR race {rid} was not found in the {explicit_season} "
                                f"{key} weekend feed (HTTP {exc.status}).",
                                reason="not_found",
                                status=exc.status,
                            ) from exc
                        continue
                    raise
                season_used = candidate
                break
            if data is None:
                scope = (
                    f"season {explicit_season}"
                    if explicit_season is not None
                    else f"seasons {max(MIN_SEASON, year - 3)}-{year}"
                )
                raise NascarError(
                    f"NASCAR race {rid} was not found in the {key} weekend feed for {scope}.",
                    reason="not_found",
                )
            if explicit_season is None and season_used != year:
                note = f"Race {rid} is from the {season_used} season."
        else:
            seasons_to_scan = (
                [explicit_season]
                if explicit_season is not None
                else [y for y in (year, year - 1, year - 2, year - 3) if y >= MIN_SEASON]
            )
            empty_candidate: tuple[int, dict[str, Any], str] | None = None
            for candidate in seasons_to_scan:
                if candidate is None:
                    continue
                try:
                    races, _ = self._season_schedule(key, candidate, now_naive)
                except NascarError as exc:
                    if exc.reason == "not_found" and explicit_season is None:
                        continue
                    raise
                past = [
                    r for r in races if r.get("status") in ("completed", "pending_results")
                ]
                past.sort(
                    key=lambda r: (r.get("date_scheduled") or "", r.get("race_id") or 0),
                    reverse=True,
                )
                for cand in past[:3]:
                    try:
                        cand_data, cand_url = self._weekend_feed(key, candidate, cand["race_id"])
                    except NascarError as exc:
                        if _is_missing(exc):
                            continue
                        raise
                    rows = _normalize_results(cand_data.get("results"))
                    if rows:
                        data, url, season_used = cand_data, cand_url, candidate
                        break
                    if empty_candidate is None:
                        empty_candidate = (candidate, cand_data, cand_url)
                if data is not None:
                    break
                if empty_candidate is not None:
                    season_used, data, url = empty_candidate
                    break
            if data is None:
                raise NascarError(
                    f"No completed NASCAR {key} race was found for the requested season(s).",
                    reason="not_found",
                )
            if explicit_season is None and season_used != year:
                note = (
                    f"No completed {year} {key} race yet; showing the latest completed race "
                    f"from {season_used} (#{_to_int(data.get('race_id')) or rid})."
                )

        raw_results = data.get("results") if isinstance(data.get("results"), list) else []
        all_results = _normalize_results(raw_results)
        total = len(all_results)
        shown = all_results[:lim] if lim is not None else all_results[:MAX_LIMIT]
        inspected = data.get("inspection_complete") is True
        date_text = _clean(data.get("date_scheduled")) or _clean(data.get("race_date"))
        if all_results:
            status = "completed" if inspected else "provisional"
        else:
            race_dt = _parse_dt(date_text)
            status = (
                "pending_results" if race_dt is not None and race_dt <= now_naive else "scheduled"
            )
        provisional = bool(all_results) and not inspected
        if provisional:
            extra = "Results are provisional: NASCAR has not marked race inspection complete."
            note = f"{note} {extra}" if note else extra
        elif not all_results:
            extra = "No results have been published for this race yet."
            note = f"{note} {extra}" if note else extra

        payload: dict[str, Any] = {
            "ok": True,
            "series": key,
            "series_label": SERIES[key]["label"],
            "series_id": series_id,
            "season": season_used,
            "race_id": _to_int(data.get("race_id")) or rid,
            "name": _clean(data.get("race_name")) or "Unknown race",
            "status": status,
            "results_provisional": provisional,
            "count": len(shown),
            "total": total,
            "results": shown,
            "source": SOURCE_LABEL,
            "source_url": url,
            "fetched_at": iso_utc(self._clock()),
        }
        for out_key, src_key in (
            ("track", "track_name"),
            ("date_scheduled", "date_scheduled"),
            ("tv", "television_broadcaster"),
            ("radio", "radio_broadcaster"),
        ):
            value = _clean(data.get(src_key))
            if value:
                payload[out_key] = value
        laps = _to_int(data.get("scheduled_laps"))
        if laps is not None:
            payload["laps"] = laps
        distance = _to_number(data.get("scheduled_distance"))
        if distance is not None:
            payload["distance"] = distance
        if all_results:
            payload["winner"] = all_results[0].get("driver")
        if note:
            payload["note"] = note
        return payload

    # -- standings ------------------------------------------------------------

    def standings(
        self,
        series: Any = None,
        season: Any = None,
        limit: Any = DEFAULT_STANDINGS_LIMIT,
    ) -> dict[str, Any]:
        key = _series_key(series)
        series_id = SERIES[key]["series_id"]
        year = self._year()
        now_naive = self._now_naive()
        lim = _limit_value(limit, default=DEFAULT_STANDINGS_LIMIT, maximum=MAX_LIMIT)
        assert lim is not None
        explicit = season is not None
        target = _season_value(season, year) if explicit else year
        assert target is not None
        note: str | None = None

        started, first_race, schedule_available = self._season_started(key, target, now_naive)
        if schedule_available and not started:
            first_hint = f" (first race {first_race})" if first_race else ""
            if explicit:
                return {
                    "ok": True,
                    "series": key,
                    "series_label": SERIES[key]["label"],
                    "series_id": series_id,
                    "season": target,
                    "kind": "drivers",
                    "count": 0,
                    "total": 0,
                    "standings": [],
                    "source": SOURCE_LABEL,
                    "source_url": f"{BASE_URL}/{target}/{series_id}/points-feed.json",
                    "fetched_at": iso_utc(self._clock()),
                    "note": (
                        f"The {target} {key} season has not started yet{first_hint}; no "
                        f"{target} driver standings are published. The cacher path currently "
                        "serves the prior season's final file, which is ignored — request "
                        f"season={target - 1} for those final standings."
                    ),
                }
            fallback: int | None = None
            for candidate in range(target - 1, max(MIN_SEASON, target - 4) - 1, -1):
                cand_started, _, cand_available = self._season_started(key, candidate, now_naive)
                if cand_available and cand_started:
                    fallback = candidate
                    break
            if fallback is None:
                return {
                    "ok": True,
                    "series": key,
                    "series_label": SERIES[key]["label"],
                    "series_id": series_id,
                    "season": target,
                    "kind": "drivers",
                    "count": 0,
                    "total": 0,
                    "standings": [],
                    "source": SOURCE_LABEL,
                    "source_url": f"{BASE_URL}/{target}/{series_id}/points-feed.json",
                    "fetched_at": iso_utc(self._clock()),
                    "note": (
                        f"The {target} {key} season has not started yet{first_hint}; no "
                        "completed prior season was available for fallback standings."
                    ),
                }
            note = (
                f"The {target} {key} season has not started yet{first_hint}; showing "
                f"{fallback} final driver standings."
            )
            target = fallback
        elif not schedule_available:
            note = (
                "Could not verify from the schedule whether this season has started; the "
                "cacher standings path can serve the prior season's final file."
            )

        primary_url = f"{BASE_URL}/{target}/{series_id}/points-feed.json"
        final_url = f"{BASE_URL}/{target}/{series_id}/final/{series_id}-drivers-points.json"
        url = primary_url
        try:
            payload = self._fetch_json(f"NASCAR {key} standings", primary_url)
        except NascarError as exc:
            if not _is_missing(exc):
                raise
            url = final_url
            try:
                payload = self._fetch_json(f"NASCAR {key} standings", final_url)
            except NascarError as exc2:
                if _is_missing(exc2):
                    raise NascarError(
                        f"NASCAR {key} driver standings for {target} are not available "
                        f"(HTTP {exc.status}).",
                        reason="not_found",
                        status=exc.status,
                    ) from exc2
                raise
        if not isinstance(payload, list):
            raise NascarError(
                "NASCAR standings: unexpected response shape.", reason="bad_upstream_response"
            )
        rows = _normalize_standings(payload)
        total = len(rows)
        result: dict[str, Any] = {
            "ok": True,
            "series": key,
            "series_label": SERIES[key]["label"],
            "series_id": series_id,
            "season": target,
            "kind": "drivers",
            "count": min(total, lim),
            "total": total,
            "standings": rows[:lim],
            "source": SOURCE_LABEL,
            "source_url": url,
            "fetched_at": iso_utc(self._clock()),
        }
        if total == 0:
            empty_note = f"No driver standings are published for the {target} {key} season yet."
            note = f"{note} {empty_note}" if note else empty_note
        if note:
            result["note"] = note
        return result
