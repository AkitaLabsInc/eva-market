"""World Rally Championship calendar, standings and rally results (wrc-desk plugin).

Live-verified keyless JSON API on 2027-01-02 (stdlib ``urllib`` only):

- Base: ``https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api`` — the backend
  used by the official wrc.com results/standings widget
  (``https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/bundle.js``).
- ``GET /seasons.json`` — WRC seasons 2018-2027 (and ERC seasons). 2026 = seasonId 47,
  2027 = seasonId 50.
- ``GET /season-detail.json?seasonId=`` — seasonRounds (eventId, name, country,
  location, startDate, finishDate) and championships.
- ``GET /championship-detail.json?championshipId=&seasonId=`` — championshipEntries
  (fieldOne..fieldFive names) and championshipRounds.
- ``GET /championship-overall-results.json?championshipId=&seasonId=`` —
  entryResults with overallPosition/overallPoints.
- ``GET /events/{eventId}.json`` — event plus its rallies (main rallyId).
- ``GET /events/{eventId}/rallies/{rallyId}/entries.json`` — driver/codriver/car/team.
- ``GET /events/{eventId}/rallies/{rallyId}/results.json`` — overall classification
  rows {entryId, position, totalTimeMs, totalTime, diffFirstMs, diffFirst, ...}.
- ``GET /live-events.json`` — live event markers ([] when no rally is running).

The older ``api.wrc.com`` endpoints documented in 2021 (e.g.
``/contel-page/83388/calendar/active-season/`` and ``/results-api/...``) did not
resolve on 2027-01-02 (CNAME to a CloudFront host with no A record), and www.wrc.com
HTML/GraphQL returned HTTP 403 (Akamai) to non-browser clients, so wrc_news is
omitted. No API key, cache, telemetry, subprocesses or disk writes.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime
from typing import Any, Callable

from hermes_sdk import Services

PLUGIN = "wrc-desk"
VERSION = "0.1.0"
USER_AGENT = "EvaWrcDesk/0.1.0 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
VERIFIED_ON = "2027-01-02"
SOURCE_LABEL = "WRC Live Integration results API (p-p.redbull.com widget API)"
API_BASE = "https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api"
DEFAULT_TIMEOUT_SECONDS = 20
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 120
MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_STANDINGS_LIMIT = 20
MAX_STANDINGS_LIMIT = 100
DEFAULT_RALLY_LIMIT = 10
MAX_RALLY_RESULTS = 50
MIN_SEASON = 2018
MAX_SEASON_AHEAD = 2

KINDS = ("drivers", "co-drivers", "manufacturers")
KIND_LABELS = {
    "drivers": "drivers'",
    "co-drivers": "co-drivers'",
    "manufacturers": "manufacturers'",
}
KIND_ALIASES = {
    "drivers": "drivers",
    "driver": "drivers",
    "co-drivers": "co-drivers",
    "co-driver": "co-drivers",
    "codrivers": "co-drivers",
    "codriver": "co-drivers",
    "manufacturers": "manufacturers",
    "manufacturer": "manufacturers",
    "constructors": "manufacturers",
    "constructor": "manufacturers",
}

CAVEATS = [
    "Unofficial project endpoints: this plugin reads the WRC Live Integration widget API "
    "hosted at p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api — the same JSON the "
    "official wrc.com results/standings widget calls. It is undocumented, keyless and has "
    "no SLA; endpoints, ids and JSON shapes may change without notice.",
    "api.wrc.com is dead: the older WRC live timing API documented in 2021 guides "
    "(/contel-page/83388/calendar/active-season/, /results-api/rally-event/...) did not "
    "resolve on 2027-01-02 (api.wrc.com CNAMEs to d3lrxhn83kf8hm.cloudfront.net with no A "
    "record, DNS 'No address associated with hostname'). Do not rely on that host.",
    "www.wrc.com HTML and its GraphQL feed returned HTTP 403 (Akamai) to plain non-browser "
    "clients on 2027-01-02, so this plugin cannot read wrc.com pages and wrc_news is "
    "omitted (no clean official RSS/JSON feed was verified via urllib).",
    "Not live stage timing: results are post-stage/final classifications. No in-stage split "
    "times, live stage progress or live overall order while cars are on a stage (those are "
    "Rally.TV / subscription territory). During a rally the classification reflects the "
    "last completed stage and is provisional (results_provisional=true).",
    "Classifications can change after stewards' decisions, penalties, retirements and "
    "appeals. Driver/co-driver/car names are joined from the rally entry list; if that "
    "list is unavailable, rows keep entry_id and leave names null.",
    "Standings cover the main WRC1 championships only: drivers, co-drivers and "
    "manufacturers (Constructors/Manufacturers — the Teams championship is not used). "
    "WRC2/WRC3/Junior/Masters championships exist upstream but are not exposed as kinds; "
    "rally results do include a class field for other categories.",
    "Season default is the current calendar year. A not-yet-started season has an empty "
    "standings list upstream (2027 drivers returned entryResults: [] on 2027-01-02), so "
    "standings with no season argument fall back to the previous completed season with a "
    "note, while an explicit season returns the empty list with a note. The 2027 calendar "
    "had 15 rounds starting Rallye Monte-Carlo on 2027-01-21.",
    "Schedule dates are date-only event-local dates compared against the UTC date; start "
    "times, timezones and shakedown/stage schedules are not returned by these endpoints, "
    "and the calendar can change or rounds can be cancelled.",
    "No cache or background polling: every tool call is live and availability depends on "
    "the upstream widget API.",
]

VERIFIED_NOTES = [
    "2027-01-02: GET https://p-p.redbull.com/rb-wrccom-lintegration-yv-prod/api/seasons.json "
    "returned HTTP 200 with 16 entries (10 World Rally Championship seasons 2018-2027 plus "
    "ERC seasons); WRC 2026 seasonId=47, WRC 2027 seasonId=50.",
    "2027-01-02: GET /season-detail.json?seasonId=50 returned HTTP 200 with 15 rounds from "
    "Rallye Monte-Carlo (eventId 698, 2027-01-21 to 2027-01-24, Monaco) to Rally Saudi "
    "Arabia (eventId 712, 2027-11-25 to 2027-11-28); championships include Drivers 374, "
    "Co-Drivers 375, Constructors 376, Teams 388. seasonId=47 (2026) returned 13 completed "
    "rounds (eventId 635 Monte Carlo to eventId 647 Rally Italia Sardegna).",
    "2027-01-02: GET /championship-overall-results.json?championshipId=333&seasonId=47 "
    "returned HTTP 200 {championshipId, entryResults} with 36 drivers rows; "
    "/championship-detail.json?championshipId=333&seasonId=47 provides matching "
    "championshipEntries (fieldOne/fieldTwo names, fieldThree country, fieldFour "
    "manufacturer, fieldFive team). Top row: Elfyn EVANS 243 points, then Oliver SOLBERG "
    "238. Manufacturers championship 335: TOYOTA GAZOO RACING WRT 662 points.",
    "2027-01-02: GET /championship-overall-results.json?championshipId=374&seasonId=50 "
    "(2027 drivers) returned HTTP 200 {\"championshipId\":374,\"entryResults\":[]} — no "
    "2027 standings before the season starts.",
    "2027-01-02: GET /events/635.json returned HTTP 200 with main rallyId 703; "
    "/events/635/rallies/703/entries.json returned 66 entries (driver/codriver/manufacturer/"
    "entrant/vehicleModel/group); /events/635/rallies/703/results.json returned 48 "
    "classified rows with entryId, position, totalTimeMs, totalTime, diffFirstMs, "
    "diffFirst. Leader Oliver SOLBERG PT4H24M59S; 2nd Elfyn EVANS +51.8s (PT51.8S).",
    "2027-01-02: GET /events/698.json (2027 Monte-Carlo, main rallyId 781), "
    "/events/698/rallies/781/entries.json and /results.json all returned HTTP 200 with "
    "empty lists; /stages.json returned [] and /live-events.json returned [].",
    "2027-01-02: GET https://api.wrc.com/contel-page/83388/calendar/active-season/ failed "
    "with URLError 'No address associated with hostname'; dig showed api.wrc.com CNAME to "
    "d3lrxhn83kf8hm.cloudfront.net with no A/AAAA record. GET https://www.wrc.com/en/ and "
    "its /v3/api/graphql/... feed returned HTTP 403 (Akamai) to urllib.",
]

Fetcher = Callable[[str, dict[str, str]], Any]

_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>[\d.]+)S)?)?$"
)


class WrcError(RuntimeError):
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


def _parse_date(value: Any) -> date | None:
    text = _clean(value)
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _round_status(start: Any, end: Any, today: date) -> str:
    start_date = _parse_date(start)
    end_date = _parse_date(end) or start_date
    if start_date is None:
        return "unknown"
    if today < start_date:
        return "upcoming"
    if end_date is not None and today <= end_date:
        return "ongoing"
    return "completed"


def _http_error_detail(exc: BaseException) -> str:
    try:
        raw = exc.read(400)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - best-effort error detail
        return ""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    text = " ".join(str(raw).split())
    return text[:200]


def _is_missing(exc: WrcError) -> bool:
    return exc.reason == "http" and exc.status in (403, 404)


def _kind_value(value: Any) -> str:
    if value is None:
        return "drivers"
    text = _clean(value)
    if not text:
        return "drivers"
    key = text.lower().replace("_", "-").replace(" ", "-")
    canonical = KIND_ALIASES.get(key)
    if canonical is None:
        raise WrcError(
            f"Unknown standings kind {value!r}; use 'drivers', 'co-drivers' or 'manufacturers'.",
            reason="invalid_kind",
        )
    return canonical


def _limit_value(value: Any, *, default: int, maximum: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise WrcError(f"limit must be an integer between 1 and {maximum}.", reason="invalid_limit")
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise WrcError(
            f"limit must be an integer between 1 and {maximum}.", reason="invalid_limit"
        ) from exc
    if limit < 1 or limit > maximum:
        raise WrcError(f"limit must be between 1 and {maximum}.", reason="invalid_limit")
    return limit


def _positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise WrcError(f"{field} must be a positive integer.", reason=f"invalid_{field}")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise WrcError(f"{field} must be a positive integer.", reason=f"invalid_{field}") from exc
    if number <= 0:
        raise WrcError(f"{field} must be a positive integer.", reason=f"invalid_{field}")
    return number


def _season_value(value: Any, seasons: list[dict[str, Any]], current_year: int) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise WrcError("season must be a four-digit year.", reason="invalid_season")
    try:
        year = int(value)
    except (TypeError, ValueError) as exc:
        raise WrcError("season must be a four-digit year.", reason="invalid_season") from exc
    if year < MIN_SEASON or year > current_year + MAX_SEASON_AHEAD:
        raise WrcError(
            f"season must be between {MIN_SEASON} and {current_year + MAX_SEASON_AHEAD}.",
            reason="invalid_season",
        )
    for season in seasons:
        if season["year"] == year:
            return season
    years = sorted({s["year"] for s in seasons})
    span = f"{years[0]}-{years[-1]}" if years else "none"
    raise WrcError(f"Season {year} is not available; WRC seasons: {span}.", reason="invalid_season")


def _person_name(obj: Any) -> str | None:
    if not isinstance(obj, dict):
        return None
    full = _clean(obj.get("fullName"))
    if full:
        return full
    first = _clean(obj.get("firstName"))
    last = _clean(obj.get("lastName"))
    if first and last:
        return f"{first} {last}"
    return first or last


def _duration_ms(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = _clean(value)
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _iso_duration_ms(value: Any) -> int | None:
    text = _clean(value)
    if not text:
        return None
    match = _ISO_DURATION_RE.match(text)
    if not match:
        return None
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes") or 0)
    seconds = float(match.group("seconds") or 0)
    total = days * 86_400_000 + hours * 3_600_000 + minutes * 60_000 + seconds * 1000
    return int(round(total))


def _format_duration(ms: int) -> str:
    total = abs(int(ms))
    sign = "-" if ms < 0 else ""
    hours, rem = divmod(total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds = rem / 1000
    if hours:
        return f"{sign}{hours}:{minutes:02d}:{seconds:06.3f}"
    return f"{sign}{minutes}:{seconds:06.3f}"


def _format_gap(ms: int) -> str | None:
    if ms is None:
        return None
    ms = int(ms)
    if ms <= 0:
        return None
    if ms < 60_000:
        text = f"{ms / 1000:.3f}".rstrip("0").rstrip(".")
        return f"+{text}s"
    return "+" + _format_duration(ms)


def _norm_round(row: Any, today: date) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    ev = row.get("event") if isinstance(row.get("event"), dict) else {}
    event_id = _to_int(ev.get("eventId"))
    if event_id is None:
        event_id = _to_int(row.get("eventId"))
    if event_id is None:
        return None
    start = _clean(ev.get("startDate"))
    end = _clean(ev.get("finishDate"))
    item: dict[str, Any] = {
        "id": event_id,
        "name": _clean(ev.get("name")) or "Unknown rally",
        "date_start": start,
        "date_end": end,
        "status": _round_status(start, end, today),
    }
    order = _to_int(row.get("order"))
    if order is not None:
        item["round"] = order
    country_obj = ev.get("country") if isinstance(ev.get("country"), dict) else {}
    country = _clean(country_obj.get("name"))
    if country:
        item["country"] = country
    location = _clean(ev.get("location"))
    if location:
        item["location"] = location
    slug = _clean(ev.get("slug"))
    if slug:
        item["slug"] = slug
    return item


def _round_rows(detail: Any) -> list[dict[str, Any]]:
    if not isinstance(detail, dict):
        return []
    rows = detail.get("seasonRounds")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _find_championship(detail: Any, kind: str) -> dict[str, Any] | None:
    if not isinstance(detail, dict):
        return None
    champs = detail.get("championships")
    if not isinstance(champs, list):
        return None
    items = [c for c in champs if isinstance(c, dict)]
    if kind == "drivers":
        cands = [c for c in items if str(c.get("type") or "").lower() == "drivers"]
    elif kind == "co-drivers":
        cands = [c for c in items if str(c.get("type") or "").lower() == "codrivers"]
    else:
        manufacturers = [c for c in items if str(c.get("type") or "").lower() == "manufacturer"]
        cands = [
            c
            for c in manufacturers
            if any(
                word in str(c.get("name") or "").lower()
                for word in ("constructors", "manufacturers")
            )
        ]
        if not cands:
            cands = manufacturers
    return cands[0] if cands else None


def _normalize_standings_rows(
    entry_results: list[Any], entries: list[Any], kind: str
) -> list[dict[str, Any]]:
    name_map: dict[int, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        ceid = _to_int(entry.get("championshipEntryId"))
        if ceid is not None:
            name_map[ceid] = entry
    rows: list[dict[str, Any]] = []
    for item in entry_results:
        if not isinstance(item, dict):
            continue
        position = _to_int(item.get("overallPosition"))
        if position is None:
            continue
        ceid = _to_int(item.get("championshipEntryId"))
        entry = name_map.get(ceid, {}) if ceid is not None else {}
        field_one = _clean(entry.get("fieldOne"))
        field_two = _clean(entry.get("fieldTwo"))
        field_three = _clean(entry.get("fieldThree"))
        field_four = _clean(entry.get("fieldFour"))
        field_five = _clean(entry.get("fieldFive"))
        row: dict[str, Any] = {"position": position}
        if kind == "manufacturers":
            row["name"] = field_one or field_two or "Unknown entrant"
            if field_two:
                row["manufacturer"] = field_two
        else:
            row["name"] = " ".join(part for part in (field_one, field_two) if part) or "Unknown driver"
            if field_three and field_three.lower() != "none":
                row["country"] = field_three
            if field_four and field_four.lower() != "none":
                row["manufacturer"] = field_four
            if kind == "drivers" and field_five and field_five.lower() != "none":
                row["team"] = field_five
        points = _to_int(item.get("overallPoints"))
        if points is not None:
            row["points"] = points
        rows.append(row)
    rows.sort(key=lambda r: r["position"])
    return rows


def _normalize_rally_results(
    raw_results: list[Any], entry_map: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        position = _to_int(item.get("position"))
        if position is None:
            continue
        entry_id = _to_int(item.get("entryId"))
        entry = entry_map.get(entry_id, {}) if entry_id is not None else {}
        driver = _person_name(entry.get("driver"))
        co_driver = _person_name(entry.get("codriver"))
        manufacturer_obj = entry.get("manufacturer") if isinstance(entry.get("manufacturer"), dict) else {}
        entrant_obj = entry.get("entrant") if isinstance(entry.get("entrant"), dict) else {}
        group_obj = entry.get("group") if isinstance(entry.get("group"), dict) else {}
        manufacturer = _clean(manufacturer_obj.get("name"))
        vehicle_model = _clean(entry.get("vehicleModel"))
        car_bits = [bit for bit in (manufacturer, vehicle_model) if bit]
        car = " ".join(car_bits) or None
        team = _clean(entrant_obj.get("name"))
        car_class = _clean(group_obj.get("name"))

        total_ms = _duration_ms(item.get("totalTimeMs"))
        if total_ms is None:
            total_ms = _iso_duration_ms(item.get("totalTime"))
        diff_ms = _duration_ms(item.get("diffFirstMs"))
        if diff_ms is None:
            diff_ms = _iso_duration_ms(item.get("diffFirst"))

        row: dict[str, Any] = {
            "position": position,
            "driver": driver,
            "co_driver": co_driver,
        }
        if entry_id is not None:
            row["entry_id"] = entry_id
        if car:
            row["car"] = car
        if team:
            row["team"] = team
        if car_class:
            row["class"] = car_class
        if total_ms is not None:
            row["time"] = _format_duration(total_ms)
            row["time_ms"] = total_ms
        if position == 1 or diff_ms == 0:
            row["gap"] = None
            if diff_ms is not None:
                row["gap_ms"] = 0
        elif diff_ms is not None:
            row["gap"] = _format_gap(diff_ms)
            row["gap_ms"] = diff_ms
        rows.append(row)
    rows.sort(key=lambda r: r["position"])
    return rows


class WrcStore:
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
        self._seasons_cache: list[dict[str, Any]] | None = None
        self._season_detail_cache: dict[int, dict[str, Any]] = {}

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

    def _today(self) -> date:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).date()

    # -- HTTP -----------------------------------------------------------------

    def _decode_payload(self, source: str, payload: Any) -> Any:
        if payload is None:
            raise WrcError(f"{source}: empty response.", reason="bad_upstream_response")
        if isinstance(payload, (bytes, bytearray, str)):
            text = (
                payload.decode("utf-8", "replace")
                if isinstance(payload, (bytes, bytearray))
                else payload
            )
            if not text.strip():
                raise WrcError(f"{source}: empty response.", reason="bad_upstream_response")
            try:
                return json.loads(text)
            except (ValueError, TypeError) as exc:
                raise WrcError(
                    f"{source}: response was not valid JSON.", reason="bad_upstream_response"
                ) from exc
        return payload

    def _fetch_json(self, source: str, url: str) -> Any:
        if not isinstance(url, str) or not url.startswith("https://"):
            raise WrcError(f"{source}: refusing non-HTTPS URL.", reason="invalid_url")
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except WrcError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise WrcError(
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
            raise WrcError(message, reason="http", status=code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise WrcError(
                f"{source}: network error ({type(exc).__name__}).", reason="network"
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise WrcError(f"{source}: too large.", reason="too_large")
        return self._decode_payload(source, bytes(body))

    def _fetch_optional(self, source: str, url: str) -> Any:
        try:
            return self._fetch_json(source, url)
        except WrcError as exc:
            if _is_missing(exc):
                return None
            raise

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        timeout = self._timeout()
        return {
            "ok": True,
            "plugin": PLUGIN,
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "source": SOURCE_LABEL,
            "verified": True,
            "verified_at": VERIFIED_ON,
            "base_url": API_BASE,
            "endpoints": {
                "seasons": f"{API_BASE}/seasons.json",
                "season_detail": f"{API_BASE}/season-detail.json?seasonId={{seasonId}}",
                "championship_detail": (
                    f"{API_BASE}/championship-detail.json?championshipId={{championshipId}}&seasonId={{seasonId}}"
                ),
                "championship_overall_results": (
                    f"{API_BASE}/championship-overall-results.json?championshipId={{championshipId}}&seasonId={{seasonId}}"
                ),
                "event": f"{API_BASE}/events/{{eventId}}.json",
                "rally_entries": f"{API_BASE}/events/{{eventId}}/rallies/{{rallyId}}/entries.json",
                "rally_results": f"{API_BASE}/events/{{eventId}}/rallies/{{rallyId}}/results.json",
                "live_events": f"{API_BASE}/live-events.json",
            },
            "coverage": {
                "wrc_seasons_verified": "2018-2027",
                "seasons_listed": 10,
                "latest_verified_season": 2027,
                "latest_verified_season_id": 50,
                "latest_verified_rounds": 15,
                "current_year": self._year(),
            },
            "kinds": list(KINDS),
            "limits": {
                "standings_default": DEFAULT_STANDINGS_LIMIT,
                "standings_max": MAX_STANDINGS_LIMIT,
                "rally_results_default": DEFAULT_RALLY_LIMIT,
                "rally_results_max": MAX_RALLY_RESULTS,
            },
            "timeout_seconds": timeout,
            "settings": {"request_timeout_seconds": timeout},
            "caveats": CAVEATS,
            "verified_notes": VERIFIED_NOTES,
            "dead_endpoints": {
                "api_wrc_com": (
                    "Dead on 2027-01-02: api.wrc.com CNAMEs to d3lrxhn83kf8hm.cloudfront.net "
                    "with no A/AAAA record; /contel-page/83388/calendar/active-season/ and "
                    "/results-api/... do not resolve. Not used."
                ),
                "www_wrc_com": (
                    "HTTP 403 (Akamai) to urllib on 2027-01-02 for HTML pages and the "
                    "GraphQL feed; wrc_news is omitted rather than faked."
                ),
            },
            "omitted_tools": {
                "wrc_news": (
                    "Omitted: no clean official WRC RSS/JSON feed was reachable via stdlib "
                    "urllib on 2027-01-02 (www.wrc.com returned HTTP 403). Use web_search or "
                    "news-radar for WRC news."
                ),
                "live_stage_timing": (
                    "Omitted: no subscription-free live stage/split timing endpoint was "
                    "verified; results here are post-stage/final classifications."
                ),
            },
        }

    # -- seasons & schedule ---------------------------------------------------

    def _seasons(self) -> list[dict[str, Any]]:
        if self._seasons_cache is not None:
            return self._seasons_cache
        payload = self._fetch_json("WRC seasons", f"{API_BASE}/seasons.json")
        if not isinstance(payload, list):
            raise WrcError("WRC seasons: unexpected response shape.", reason="bad_upstream_response")
        seasons: list[dict[str, Any]] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            name = _clean(item.get("name")) or ""
            if "world rally championship" not in name.lower():
                continue
            season_id = _to_int(item.get("seasonId"))
            year = _to_int(item.get("year"))
            if season_id is None or year is None:
                continue
            seasons.append({"season_id": season_id, "year": year, "name": name})
        seasons.sort(key=lambda s: s["year"])
        if not seasons:
            raise WrcError("WRC seasons: no World Rally Championship seasons found.", reason="bad_upstream_response")
        self._seasons_cache = seasons
        return seasons

    def _season_detail(self, season_id: int) -> dict[str, Any]:
        if season_id in self._season_detail_cache:
            return self._season_detail_cache[season_id]
        query = urllib.parse.urlencode({"seasonId": season_id})
        url = f"{API_BASE}/season-detail.json?{query}"
        payload = self._fetch_json(f"WRC season {season_id}", url)
        if not isinstance(payload, dict):
            raise WrcError("WRC season detail: unexpected response shape.", reason="bad_upstream_response")
        self._season_detail_cache[season_id] = payload
        return payload

    def _resolve_season(self, season: Any = None) -> tuple[dict[str, Any], dict[str, Any]]:
        seasons = self._seasons()
        match = _season_value(season, seasons, self._year())
        if match is None:
            match = next((s for s in seasons if s["year"] == self._year()), None)
            if match is None:
                match = seasons[-1]
        detail = self._season_detail(match["season_id"])
        return match, detail

    def _season_started(self, detail: Any, today: date) -> bool:
        for row in _round_rows(detail):
            normalized = _norm_round(row, today)
            if normalized is not None and normalized["status"] in ("completed", "ongoing"):
                return True
        return False

    def schedule(self, season: Any = None) -> dict[str, Any]:
        match, detail = self._resolve_season(season)
        today = self._today()
        rallies: list[dict[str, Any]] = []
        for row in _round_rows(detail):
            normalized = _norm_round(row, today)
            if normalized is not None:
                rallies.append(normalized)
        rallies.sort(key=lambda r: (r.get("round") if r.get("round") is not None else 999, r.get("date_start") or ""))
        return {
            "ok": True,
            "season": match["year"],
            "season_id": match["season_id"],
            "name": match["name"],
            "count": len(rallies),
            "rallies": rallies,
            "source": SOURCE_LABEL,
            "source_url": f"{API_BASE}/season-detail.json?seasonId={match['season_id']}",
            "fetched_at": iso_utc(self._clock()),
        }

    # -- standings ------------------------------------------------------------

    def standings(
        self,
        season: Any = None,
        kind: Any = "drivers",
        limit: Any = DEFAULT_STANDINGS_LIMIT,
    ) -> dict[str, Any]:
        canonical = _kind_value(kind)
        lim = _limit_value(limit, default=DEFAULT_STANDINGS_LIMIT, maximum=MAX_STANDINGS_LIMIT)
        explicit = season is not None
        today = self._today()
        match, detail = self._resolve_season(season)
        note: str | None = None
        started = self._season_started(detail, today)

        if explicit and not started:
            first_round = next(
                (_clean((row.get("event") or {}).get("startDate")) for row in _round_rows(detail)
                 if isinstance(row.get("event"), dict) and _clean(row["event"].get("startDate"))),
                None,
            )
            note = (
                f"The {match['year']} WRC season has not started yet"
                + (f" (first round {first_round})" if first_round else "")
                + "."
            )
        if not explicit and not started:
            earlier = sorted(
                (s for s in self._seasons() if s["year"] < match["year"]),
                key=lambda s: s["year"],
                reverse=True,
            )
            fallback: tuple[dict[str, Any], dict[str, Any]] | None = None
            for candidate in earlier:
                cand_detail = self._season_detail(candidate["season_id"])
                if self._season_started(cand_detail, today):
                    fallback = (candidate, cand_detail)
                    break
            if fallback is not None:
                first_round = next(
                    (_clean((row.get("event") or {}).get("startDate")) for row in _round_rows(detail)
                     if isinstance(row.get("event"), dict) and _clean(row["event"].get("startDate"))),
                    None,
                )
                note = (
                    f"The {match['year']} WRC season has not started yet"
                    + (f" (first round {first_round})" if first_round else "")
                    + f"; showing {fallback[0]['year']} final {KIND_LABELS[canonical]} standings."
                )
                match, detail = fallback

        championship = _find_championship(detail, canonical)
        if championship is None:
            raise WrcError(
                f"No {canonical} championship is listed for the {match['year']} WRC season.",
                reason="not_found",
            )
        championship_id = _to_int(championship.get("championshipId"))
        if championship_id is None:
            raise WrcError(
                "WRC championship: unexpected response shape.", reason="bad_upstream_response"
            )
        query = urllib.parse.urlencode(
            {"championshipId": championship_id, "seasonId": match["season_id"]}
        )
        detail_url = f"{API_BASE}/championship-detail.json?{query}"
        overall_url = f"{API_BASE}/championship-overall-results.json?{query}"
        detail_payload = self._fetch_json("WRC championship detail", detail_url)
        overall_payload = self._fetch_json("WRC championship standings", overall_url)
        if not isinstance(detail_payload, dict) or not isinstance(overall_payload, dict):
            raise WrcError("WRC standings: unexpected response shape.", reason="bad_upstream_response")
        entry_results = overall_payload.get("entryResults")
        if not isinstance(entry_results, list):
            raise WrcError("WRC standings: unexpected response shape.", reason="bad_upstream_response")
        entries = detail_payload.get("championshipEntries")
        rows = _normalize_standings_rows(
            entry_results, entries if isinstance(entries, list) else [], canonical
        )
        total = len(rows)
        result: dict[str, Any] = {
            "ok": True,
            "season": match["year"],
            "season_id": match["season_id"],
            "kind": canonical,
            "championship": {
                "id": championship_id,
                "name": _clean(championship.get("name")),
                "type": _clean(championship.get("type")),
            },
            "count": min(total, lim),
            "total": total,
            "standings": rows[:lim],
            "source": SOURCE_LABEL,
            "source_url": overall_url,
            "fetched_at": iso_utc(self._clock()),
        }
        if total == 0:
            empty_note = (
                f"No {KIND_LABELS[canonical]} standings have been published for the "
                f"{match['year']} WRC season yet."
            )
            note = f"{note} {empty_note}" if note else empty_note
        if note:
            result["note"] = note
        return result

    # -- rally ----------------------------------------------------------------

    def rally(
        self,
        event_id: Any = None,
        name: Any = None,
        season: Any = None,
        limit: Any = DEFAULT_RALLY_LIMIT,
    ) -> dict[str, Any]:
        lim = _limit_value(limit, default=DEFAULT_RALLY_LIMIT, maximum=MAX_RALLY_RESULTS)
        if event_id is not None and name is not None:
            raise WrcError("Provide either event_id or name, not both.", reason="invalid_argument")
        eid = _positive_int(event_id, "event_id") if event_id is not None else None
        query: str | None = None
        if name is not None:
            query = _clean(name)
            if not query:
                raise WrcError("name must not be blank.", reason="invalid_name")
            if len(query) > 100:
                raise WrcError("name must be at most 100 characters.", reason="invalid_name")

        seasons = self._seasons()
        today = self._today()
        selected = _season_value(season, seasons, self._year())
        seasons_desc = sorted(seasons, key=lambda s: s["year"], reverse=True)
        round_row: dict[str, Any] | None = None
        note: str | None = None

        if eid is not None:
            if selected is not None:
                detail = self._season_detail(selected["season_id"])
                for row in _round_rows(detail):
                    ev = row.get("event") if isinstance(row.get("event"), dict) else {}
                    if _to_int(ev.get("eventId")) == eid:
                        round_row = row
                        break
                if round_row is None:
                    raise WrcError(
                        f"Event {eid} is not on the {selected['year']} WRC calendar.",
                        reason="not_found",
                    )
            else:
                for candidate in seasons_desc:
                    detail = self._season_detail(candidate["season_id"])
                    for row in _round_rows(detail):
                        ev = row.get("event") if isinstance(row.get("event"), dict) else {}
                        if _to_int(ev.get("eventId")) == eid:
                            round_row = row
                            selected = candidate
                            break
                    if round_row is not None:
                        break
                if round_row is None:
                    raise WrcError(
                        f"No WRC round with event_id {eid} was found in seasons "
                        f"{seasons[0]['year']}-{seasons[-1]['year']}.",
                        reason="not_found",
                    )
        elif query is not None:
            q = query.lower()
            candidates = [selected] if selected is not None else seasons_desc
            for candidate in candidates:
                if candidate is None:
                    continue
                detail = self._season_detail(candidate["season_id"])
                matches: list[dict[str, Any]] = []
                for row in _round_rows(detail):
                    ev = row.get("event") if isinstance(row.get("event"), dict) else {}
                    event_name = _clean(ev.get("name")) or ""
                    if q in event_name.lower():
                        matches.append(row)
                if matches:
                    matches.sort(
                        key=lambda r: (
                            _to_int(r.get("order")) or 999,
                            _clean((r.get("event") or {}).get("startDate")) or "",
                        )
                    )
                    exact = [
                        r
                        for r in matches
                        if (_clean((r.get("event") or {}).get("name")) or "").lower() == q
                    ]
                    round_row = (exact or matches)[0]
                    selected = candidate
                    break
            if round_row is None:
                scope = (
                    f"the {selected['year']} season"
                    if selected is not None
                    else f"seasons {seasons[0]['year']}-{seasons[-1]['year']}"
                )
                raise WrcError(
                    f"No WRC round matching {query!r} was found in {scope}.",
                    reason="not_found",
                )
        else:
            current, current_detail = self._resolve_season(None)
            candidates: list[tuple[dict[str, Any], dict[str, Any]]] = [(current, current_detail)]
            for candidate in seasons_desc:
                if candidate["year"] < current["year"]:
                    candidates.append((candidate, self._season_detail(candidate["season_id"])))
            for candidate, detail in candidates:
                completed: list[tuple[str, int, dict[str, Any]]] = []
                for row in _round_rows(detail):
                    normalized = _norm_round(row, today)
                    if normalized is not None and normalized["status"] == "completed":
                        completed.append(
                            (
                                normalized.get("date_end") or "",
                                normalized.get("round") or 0,
                                row,
                            )
                        )
                if completed:
                    completed.sort(key=lambda item: (item[0], item[1]))
                    round_row = completed[-1][2]
                    selected = candidate
                    if candidate["season_id"] != current["season_id"]:
                        normalized = _norm_round(round_row, today) or {}
                        note = (
                            f"No completed {current['year']} WRC rally yet; showing "
                            f"{candidate['year']} {normalized.get('name') or 'rally'}"
                            + (
                                f" (round {normalized['round']})"
                                if normalized.get("round") is not None
                                else ""
                            )
                            + "."
                        )
                    break
            if round_row is None:
                raise WrcError(
                    "No completed WRC rally was found in the available seasons.",
                    reason="not_found",
                )

        ev_raw = round_row.get("event") if isinstance(round_row.get("event"), dict) else {}
        event_id_used = _to_int(ev_raw.get("eventId")) or eid
        if event_id_used is None:
            raise WrcError("WRC round: unexpected response shape.", reason="bad_upstream_response")
        round_no = _to_int(round_row.get("order"))
        rally_name = _clean(ev_raw.get("name")) or "Unknown rally"
        date_start = _clean(ev_raw.get("startDate"))
        date_end = _clean(ev_raw.get("finishDate"))
        country_obj = ev_raw.get("country") if isinstance(ev_raw.get("country"), dict) else {}
        country = _clean(country_obj.get("name"))
        location = _clean(ev_raw.get("location"))
        slug = _clean(ev_raw.get("slug"))
        status = _round_status(date_start, date_end, today)

        event_url = f"{API_BASE}/events/{event_id_used}.json"
        event_payload = self._fetch_json("WRC event", event_url)
        if not isinstance(event_payload, dict):
            raise WrcError("WRC event: unexpected response shape.", reason="bad_upstream_response")
        rallies = [r for r in (event_payload.get("rallies") or []) if isinstance(r, dict)]
        main = next((r for r in rallies if r.get("isMain") is True), rallies[0] if rallies else None)
        rally_id = _to_int(main.get("rallyId")) if isinstance(main, dict) else None
        if rally_id is None:
            raise WrcError(f"Event {event_id_used} has no rally entries.", reason="not_found")

        entries_url = f"{API_BASE}/events/{event_id_used}/rallies/{rally_id}/entries.json"
        results_url = f"{API_BASE}/events/{event_id_used}/rallies/{rally_id}/results.json"
        entries_payload = self._fetch_optional("WRC rally entries", entries_url)
        results_payload = self._fetch_optional("WRC rally results", results_url)
        entries = (
            [e for e in entries_payload if isinstance(e, dict)]
            if isinstance(entries_payload, list)
            else []
        )
        raw_results = results_payload if isinstance(results_payload, list) else []
        entry_map: dict[int, dict[str, Any]] = {}
        for entry in entries:
            entry_id = _to_int(entry.get("entryId"))
            if entry_id is not None:
                entry_map[entry_id] = entry

        rows = _normalize_rally_results(raw_results, entry_map)
        total = len(rows)
        if status == "ongoing":
            extra = "Rally is in progress; results reflect the latest completed stages and may change."
            note = f"{note} {extra}" if note else extra
        elif status == "upcoming":
            extra = "Rally has not started; no results are published yet."
            note = f"{note} {extra}" if note else extra
        elif total == 0:
            extra = "No classification has been published for this rally."
            note = f"{note} {extra}" if note else extra
        if total and not entry_map:
            extra = "Entry list unavailable; driver, co-driver and car names could not be resolved."
            note = f"{note} {extra}" if note else extra

        result: dict[str, Any] = {
            "ok": True,
            "season": selected["year"],
            "season_id": selected["season_id"],
            "event_id": event_id_used,
            "rally_id": rally_id,
            "name": rally_name,
            "status": status,
            "results_provisional": status == "ongoing",
            "count": min(total, lim),
            "total": total,
            "results": rows[:lim],
            "source": SOURCE_LABEL,
            "source_url": results_url,
            "fetched_at": iso_utc(self._clock()),
        }
        if round_no is not None:
            result["round"] = round_no
        if country:
            result["country"] = country
        if location:
            result["location"] = location
        if date_start:
            result["date_start"] = date_start
        if date_end:
            result["date_end"] = date_end
        if slug:
            result["slug"] = slug
        if note:
            result["note"] = note
        return result
