"""Combat sports (UFC + pro wrestling) events, cards, news and profiles (fight-desk).

Live-verified on 2027-01-02:

ESPN UFC (keyless):
- ``GET https://site.web.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard?dates=20270101-20271231&limit=1000``
  returned HTTP 200 with ``{leagues, events: [{id, date, name, shortName, season, status,
  venues: [{fullName, address: {city, state, country}}], links, competitions: [{type:
  {abbreviation}, status: {type: {state, description, completed}, featured}, competitors:
  [{order, winner, athlete: {fullName}, records: [{summary}]}], broadcast}]}]}``.
- ``GET .../scoreboard`` (default) -> HTTP 200; ``?dates=20270110`` -> HTTP 200 with 0 events.
- ``GET .../news?limit=10`` -> HTTP 200 with ``articles: [{headline, description, published,
  links: {web: {href}}}]``.
- NOTE: on 2027-01-02 the documented ``site.api.espn.com`` host returned HTTP 403 (Akamai
  "Access Denied") from this host, while the identical path on ``site.web.api.espn.com``
  returned HTTP 200; the plugin therefore targets ``site.web.api.espn.com``. The
  site.api.espn.com JSON was also confirmed through an independent network fetch.

smackdownonyou.com public wrestling API (keyless, unofficial third-party):
- ``GET https://smackdownonyou.com/api/openapi.json`` -> OpenAPI 3.1.0.
- ``GET /api/v1/events?promotion=wwe&from=2027-01-01&to=2027-12-31&per_page=100`` -> HTTP
  200, 32 WWE events; aew -> 2; tna -> 2. Rows: ``{id, slug, promotion, title, event_date,
  time_label, time_context, venue, city, status, source_url, ticket_url, last_verified_at,
  updated_at, stale, url}``. ``/api/v1/events/{slug}`` returns the same fields and no
  match-card field.
- ``GET /api/v1/wrestlers?promotion=WWE&q=roman&per_page=10`` -> HTTP 200, 3 profiles
  (the promotion filter also matches historic promotions); ``/api/v1/wrestlers/roman-reigns``
  -> HTTP 200 with ``facts``, ``stats`` (``{scope: "indexed_matches", total, wins, losses,
  draws, other}``), ``matches`` (``{match_date, event, promotion, opponents, result,
  source_url}``) and ``matches_meta``.
- ``GET /api/v1/posts?category=aew&per_page=2`` -> HTTP 200 with ``{title, dek, published_at,
  category, url, ...}``; ``GET /api/v1/schedule`` -> 7 recurring broadcast entries.

Only HTTPS GETs with stdlib ``urllib``, timeouts, ``urlencode`` and a descriptive User-Agent
to site.web.api.espn.com and smackdownonyou.com. No keys, cache, database, telemetry,
subprocesses, retries or background polling. Boxing is covered by the separate boxing-desk
plugin.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, date, datetime, timedelta
from typing import Any, Callable

VERSION = "0.1.0"
VERIFIED_AT = "2027-01-02"
ESPN_BASE = "https://site.web.api.espn.com/apis/site/v2/sports/mma/ufc"
ESPN_DOCUMENTED_HOST = "https://site.api.espn.com/apis/site/v2/sports/mma/ufc"
ESPN_HOST = "site.web.api.espn.com"
SMACK_BASE = "https://smackdownonyou.com/api/v1"
SMACK_HOST = "smackdownonyou.com"
SMACK_OPENAPI = "https://smackdownonyou.com/api/openapi.json"
USER_AGENT = "EvaFightDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_ERROR_CHARS = 240
DEFAULT_TIMEOUT = 20
MIN_TIMEOUT = 1
MAX_TIMEOUT = 120
DEFAULT_DAYS = 30
MAX_DAYS = 90
MAX_WINDOW_DAYS = 366
DEFAULT_LIMIT = 10
MAX_LIMIT = 25
NEWS_DEFAULT_LIMIT = 8
NEWS_MAX_LIMIT = 15
WRESTLER_DEFAULT_LIMIT = 10
WRESTLER_MAX_LIMIT = 25
MAX_EVENT_QUERY_CHARS = 160
MAX_WRESTLER_QUERY_CHARS = 100
MAX_SLUG_CHARS = 120
SEARCH_RESULTS = 10
MAX_CANDIDATES = 10

PROMOTIONS = ("ufc", "wwe", "aew", "tna")
WRESTLING_PROMOTIONS = ("wwe", "aew", "tna")
PROMOTION_LABELS = {"ufc": "UFC", "wwe": "WWE", "aew": "AEW", "tna": "TNA"}

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,119}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SQL_UTC_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})$")

DEFAULT_SETTINGS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT}

PROMOTION_INFO: tuple[dict[str, Any], ...] = (
    {
        "slug": "ufc",
        "name": "UFC",
        "full_name": "Ultimate Fighting Championship",
        "type": "mma",
        "source": "ESPN UFC (site.web.api.espn.com, keyless)",
        "official_url": "https://www.ufc.com",
        "events_url": "https://www.ufc.com/events",
    },
    {
        "slug": "wwe",
        "name": "WWE",
        "full_name": "World Wrestling Entertainment",
        "type": "pro_wrestling",
        "source": "smackdownonyou.com API (keyless, unofficial third-party)",
        "official_url": "https://www.wwe.com",
        "events_url": "https://www.wwe.com/events",
    },
    {
        "slug": "aew",
        "name": "AEW",
        "full_name": "All Elite Wrestling",
        "type": "pro_wrestling",
        "source": "smackdownonyou.com API (keyless, unofficial third-party)",
        "official_url": "https://www.allelitewrestling.com",
        "events_url": "https://www.allelitewrestling.com/aew-events",
    },
    {
        "slug": "tna",
        "name": "TNA",
        "full_name": "Total Nonstop Action Wrestling",
        "type": "pro_wrestling",
        "source": "smackdownonyou.com API (keyless, unofficial third-party)",
        "official_url": "https://tnawrestling.com",
        "events_url": "https://tnawrestling.com/events",
    },
)

CAVEATS = [
    "Cards change: main events, opponents, venues and broadcast details are frequently adjusted; these sources show what was listed at fetch time. Check the promotion's official channel before buying tickets or travelling.",
    "Results may be provisional: ESPN winner/status fields reflect the feed at fetch time and commissions can overturn results; treat a 'Final' as provisional until confirmed by the official promotion or commission.",
    "smackdownonyou.com is an unofficial third-party wrestling API (no official WWE, AEW or TNA public API was verified). It may change, lag or rate-limit without notice. Event dates are organizer calendar dates and time_label is the local time as listed — not a confirmed broadcast time or UTC instant; the stale flag reflects its last verification state.",
    "Wrestling event detail (/api/v1/events/{slug}) had no match-card field on 2027-01-02: fight_card returns the dated listing with an empty bouts list and matches_available=false rather than inventing matches.",
    "Wrestler promotion matching is broad: smackdownonyou's promotion filter matches the legacy profile label or any recorded historic promotion. current_promotions is the sourced current affiliation with its own freshness caveat, and stats cover only the indexed match sample (scope indexed_matches), not a career total.",
    "UFC bout order follows ESPN's competitions order; main_event uses ESPN's status.featured flag. Fields can be missing for TBD opponents or debut fighters without a record; missing values are null, never invented.",
    "No telemetry, cache, database, subprocesses, retries or background polling. Not affiliated with ESPN, UFC, WWE, AEW, TNA or smackdownonyou.com.",
]

VERIFICATION = [
    "2027-01-02: GET https://site.web.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard?dates=20270101-20271231&limit=1000 -> HTTP 200, 10 events (e.g. UFC Fight Night: Rodriguez vs. Garcia, 2027-01-16, competitions with weight class, athletes, records, winner flags and status.featured main event).",
    "2027-01-02: GET .../scoreboard (default) -> HTTP 200; .../scoreboard?dates=20270110 -> HTTP 200 with 0 events.",
    "2027-01-02: GET .../news?limit=10 -> HTTP 200, 10 articles with headline, description, published and links.web.href.",
    "2027-01-02: documented host https://site.api.espn.com/... returned HTTP 403 (Akamai 'Access Denied') from this host; the identical path on https://site.web.api.espn.com returned HTTP 200. The site.api.espn.com JSON was confirmed separately via an independent fetch.",
    "2027-01-02: GET https://smackdownonyou.com/api/openapi.json -> HTTP 200, OpenAPI 3.1.0 (events, events/{slug}, promotions, wrestlers, wrestlers/{slug}, posts, categories, schedule).",
    "2027-01-02: GET /api/v1/events?promotion=wwe&from=2027-01-01&to=2027-12-31&per_page=100 -> HTTP 200, 32 events; promotion=aew -> 2; promotion=tna -> 2; past from/to windows also return past events.",
    "2027-01-02: GET /api/v1/events/wwe-monday-night-raw-2027-01-04-e8085598c73bd1b1 -> HTTP 200 event detail (verification fields, no match card).",
    "2027-01-02: GET /api/v1/wrestlers?promotion=WWE&q=roman&per_page=10 -> HTTP 200, 3 profiles; /api/v1/wrestlers/roman-reigns -> HTTP 200 with facts, stats (scope indexed_matches) and 13 indexed matches.",
    "2027-01-02: GET /api/v1/posts?per_page=10 -> HTTP 200, total 5399; /api/v1/posts?category=aew&per_page=2 -> HTTP 200 AEW posts.",
    "2027-01-02: GET /api/v1/schedule?per_page=50 -> HTTP 200, 7 recurring broadcast entries.",
]

UNVERIFIED = [
    "Official WWE/AEW/TNA APIs: none verified; wwe.com events calendar HTML was not scraped. official_url fields are link-only.",
    "smackdownonyou match-card content for wrestling events: /events/{slug} had no matches field on 2027-01-02.",
    "ESPN fight cards beyond weight class, fighters, records, status, winner/result and featured main-event flag; TBD bouts may omit athletes.",
    "smackdownonyou HTTP 401/403/5xx and rate-limit behavior was not live-probed.",
]


class FightError(RuntimeError):
    def __init__(self, message: str, *, reason: str = "error", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _short(value: Any, max_length: int = MAX_ERROR_CHARS) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    text = re.sub(r"\s+", " ", text)
    if len(text) <= max_length:
        return text
    return text[: max_length - 1].rstrip() + "…"


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    return default


def _date_only(value: Any) -> str | None:
    text = _clean(value)
    if not text or len(text) < 10:
        return None
    head = text[:10]
    return head if DATE_RE.fullmatch(head) else None


def _sql_utc_to_iso(value: Any) -> str | None:
    text = _clean(value)
    if text is None:
        return None
    match = SQL_UTC_RE.fullmatch(text)
    if match:
        return f"{match.group(1)}T{match.group(2)}Z"
    return text


def _list_of_clean(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for item in values:
        text = _clean(item)
        if text:
            out.append(text)
    return out


def _with_params(url: str, params: dict[str, Any] | None) -> str:
    if not params:
        return url
    clean = {key: str(value) for key, value in params.items() if value is not None and str(value) != ""}
    if not clean:
        return url
    return f"{url}?{urllib.parse.urlencode(clean)}"


def _decode_problem(raw: Any) -> tuple[str, str, str]:
    """Return ``(title, detail, limit)`` from an error body (JSON or text)."""
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", "replace")
    elif isinstance(raw, str):
        text = raw
    else:
        return "", "", ""
    stripped = text.strip()
    if not stripped:
        return "", "", ""
    try:
        data = json.loads(stripped)
    except ValueError:
        data = None
    if isinstance(data, dict):
        title = _clean(data.get("title")) or ""
        detail = _clean(data.get("detail")) or _clean(data.get("message")) or _clean(data.get("error")) or ""
        if not detail and isinstance(data.get("error"), dict):
            detail = _clean(data["error"].get("message")) or ""
        limit = _clean(data.get("limit")) or ""
        return _short(title, 120) or "", _short(detail, MAX_ERROR_CHARS) or "", limit
    plain = _short(re.sub(r"<[^>]+>", " ", stripped), MAX_ERROR_CHARS)
    return "", plain or "", ""


def _http_error_detail(exc: BaseException) -> tuple[str, str, str]:
    reader = getattr(exc, "read", None)
    raw: Any = b""
    if callable(reader):
        try:
            raw = reader()
        except Exception:  # noqa: BLE001 - best-effort error body
            raw = b""
    return _decode_problem(raw)


def _retry_after(exc: BaseException) -> int | None:
    headers = getattr(exc, "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get("Retry-After")
    except Exception:  # noqa: BLE001 - header shapes vary
        return None
    return _int_or_none(value) if value is not None else None


def _parse_iso_date(value: Any, field_name: str, *, default: date | None = None) -> date:
    text = _clean(value)
    if text is None:
        if default is not None:
            return default
        raise FightError(f"{field_name} is required (YYYY-MM-DD).", reason=f"invalid_{field_name}")
    if not DATE_RE.fullmatch(text):
        raise FightError(f"{field_name} must be a calendar date in YYYY-MM-DD form.", reason=f"invalid_{field_name}")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise FightError(f"{field_name} is not a valid calendar date.", reason=f"invalid_{field_name}")


def _normalize_ufc_event(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = _clean(raw.get("name")) or _clean(raw.get("shortName"))
    if not name:
        return None
    date_raw = _clean(raw.get("date"))
    venue_obj: dict[str, Any] | None = None
    venues = raw.get("venues")
    if isinstance(venues, list) and venues and isinstance(venues[0], dict):
        venue_obj = venues[0]
    if venue_obj is None:
        comps = raw.get("competitions")
        if isinstance(comps, list) and comps and isinstance(comps[0], dict):
            candidate = comps[0].get("venue")
            if isinstance(candidate, dict):
                venue_obj = candidate
    address = venue_obj.get("address") if isinstance(venue_obj, dict) and isinstance(venue_obj.get("address"), dict) else {}
    url = None
    links = raw.get("links")
    if isinstance(links, list):
        for link in links:
            if isinstance(link, dict) and isinstance(link.get("href"), str) and "espn.com" in link["href"]:
                url = link["href"]
                break
    status = None
    st = raw.get("status")
    if isinstance(st, dict) and isinstance(st.get("type"), dict):
        status = _clean(st["type"].get("description") or st["type"].get("name"))
    event_id = _clean(raw.get("id"))
    return {
        "promotion": "ufc",
        "id": event_id,
        "name": name,
        "date": _date_only(date_raw),
        "start_utc": date_raw,
        "venue": _clean(venue_obj.get("fullName")) if isinstance(venue_obj, dict) else None,
        "city": _clean(address.get("city")),
        "region": _clean(address.get("state")),
        "country": _clean(address.get("country")),
        "url": url,
        "status": status,
        "source": "espn",
    }


def _normalize_ufc_bout(comp: Any, index: int) -> dict[str, Any] | None:
    if not isinstance(comp, dict):
        return None
    competitors = comp.get("competitors") if isinstance(comp.get("competitors"), list) else []

    def _order(item: Any) -> int:
        if isinstance(item, dict):
            value = _int_or_none(item.get("order"))
            if value is not None:
                return value
        return 99

    fighters: list[dict[str, Any]] = []
    for competitor in sorted(competitors, key=_order):
        if not isinstance(competitor, dict):
            continue
        athlete = competitor.get("athlete") if isinstance(competitor.get("athlete"), dict) else {}
        name = _clean(athlete.get("fullName") or athlete.get("displayName") or athlete.get("shortName"))
        if not name:
            continue
        record = None
        records = competitor.get("records")
        if isinstance(records, list):
            for item in records:
                if isinstance(item, dict) and _clean(item.get("summary")):
                    record = _clean(item.get("summary"))
                    break
        flag = athlete.get("flag") if isinstance(athlete.get("flag"), dict) else {}
        fighters.append(
            {
                "name": name,
                "record": record,
                "country": _clean(flag.get("alt")),
                "winner": bool(competitor.get("winner")),
            }
        )
    weight_class = None
    ctype = comp.get("type")
    if isinstance(ctype, dict):
        weight_class = _clean(ctype.get("abbreviation") or ctype.get("description"))
    status_obj = comp.get("status") if isinstance(comp.get("status"), dict) else {}
    st_type = status_obj.get("type") if isinstance(status_obj.get("type"), dict) else {}
    winners = [item["name"] for item in fighters if item.get("winner")]
    return {
        "order": index + 1,
        "main_event": bool(status_obj.get("featured")),
        "weight_class": weight_class,
        "fighters": fighters,
        "status": _clean(st_type.get("description") or st_type.get("name")),
        "state": _clean(st_type.get("state")),
        "completed": bool(st_type.get("completed")),
        "result": winners[0] if winners else None,
        "broadcast": _clean(comp.get("broadcast")),
    }


def _normalize_wrestling_event(raw: Any, promotion: str | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = _clean(raw.get("title")) or _clean(raw.get("name"))
    slug = _clean(raw.get("slug"))
    if not name and not slug:
        return None
    promo = (_clean(promotion) or _clean(raw.get("promotion")) or "").lower() or None
    return {
        "promotion": promo,
        "id": raw.get("id"),
        "slug": slug,
        "name": name,
        "date": _date_only(raw.get("event_date")),
        "time_label": _clean(raw.get("time_label")),
        "time_context": _clean(raw.get("time_context")),
        "venue": _clean(raw.get("venue")),
        "city": _clean(raw.get("city")),
        "country": None,
        "url": _clean(raw.get("url")),
        "official_url": _clean(raw.get("source_url")),
        "ticket_url": _clean(raw.get("ticket_url")),
        "status": _clean(raw.get("status")),
        "stale": raw.get("stale") if isinstance(raw.get("stale"), bool) else None,
        "last_verified_at": _clean(raw.get("last_verified_at")),
        "source": "smackdownonyou",
    }


def _normalize_espn_article(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = _clean(raw.get("headline"))
    if not title:
        return None
    link = None
    links = raw.get("links")
    if isinstance(links, dict):
        web = links.get("web")
        if isinstance(web, dict):
            link = _clean(web.get("href"))
    return {
        "promotion": "ufc",
        "title": title,
        "date": _clean(raw.get("published")),
        "summary_short": _short(raw.get("description"), 240),
        "url": link,
        "source": "espn",
    }


def _normalize_smack_post(raw: Any, promotion: str | None) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    title = _clean(raw.get("title"))
    if not title:
        return None
    category = raw.get("category") if isinstance(raw.get("category"), dict) else {}
    cat_slug = _clean(category.get("slug"))
    return {
        "promotion": promotion or cat_slug,
        "title": title,
        "date": _sql_utc_to_iso(raw.get("published_at")),
        "summary_short": _short(raw.get("dek"), 240),
        "url": _clean(raw.get("url")),
        "source": "smackdownonyou",
        "category": cat_slug,
    }


def _normalize_wrestler_candidate(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = _clean(raw.get("name"))
    slug = _clean(raw.get("slug"))
    if not name or not slug:
        return None
    return {
        "name": name,
        "slug": slug,
        "promotion": _clean(raw.get("promotion")),
        "current_promotions": _list_of_clean(raw.get("current_promotions")),
        "profile_url": _clean(raw.get("url")),
    }


def _normalize_match(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    opponents = _clean(raw.get("opponents"))
    event = _clean(raw.get("event"))
    if not opponents and not event:
        return None
    return {
        "date": _date_only(raw.get("match_date")),
        "event": event,
        "promotion": _clean(raw.get("promotion")),
        "opponents": opponents,
        "result": _clean(raw.get("result")) or _clean(raw.get("outcome")),
        "url": _clean(raw.get("source_url")),
    }


def _normalize_wrestler_profile(raw: Any, promotion: str, limit: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise FightError("smackdownonyou wrestler detail: unexpected response shape.", reason="bad_upstream_response")
    name = _clean(raw.get("name"))
    if not name:
        raise FightError("smackdownonyou wrestler detail: response has no name.", reason="bad_upstream_response")
    matches_raw = raw.get("matches") if isinstance(raw.get("matches"), list) else []
    matches_meta = raw.get("matches_meta") if isinstance(raw.get("matches_meta"), dict) else {}
    recent: list[dict[str, Any]] = []
    for item in matches_raw:
        normalized = _normalize_match(item)
        if normalized:
            recent.append(normalized)
        if len(recent) >= limit:
            break
    stats_raw = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    stats = None
    if stats_raw:
        stats = {key: stats_raw.get(key) for key in ("scope", "total", "wins", "losses", "draws", "other") if key in stats_raw}
        if not stats:
            stats = None
    facts_raw = raw.get("facts") if isinstance(raw.get("facts"), dict) else {}
    facts = {str(key): _clean(value) for key, value in facts_raw.items() if _clean(value)}
    total = _int_or_none(matches_meta.get("total"))
    if total is None:
        total = len(matches_raw)
    return {
        "name": name,
        "promotion": promotion,
        "legacy_promotion": _clean(raw.get("promotion")),
        "nickname": _clean(raw.get("nickname")),
        "slug": _clean(raw.get("slug")) or "",
        "profile_url": _clean(raw.get("url")),
        "image_url": _clean(raw.get("image_url")),
        "bio": _short(raw.get("bio"), 600),
        "facts": facts,
        "current_promotions": _list_of_clean(raw.get("current_promotions")),
        "promotions": _list_of_clean(raw.get("promotions")),
        "aliases": _list_of_clean(raw.get("aliases")),
        "stats": stats,
        "matches_total": total,
        "recent_matches": recent,
        "official_url": _clean(raw.get("source_url")),
        "updated_at": _clean(raw.get("updated_at")),
        "source_checked_at": _clean(raw.get("source_checked_at")),
    }


class FightStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Callable[[str, dict[str, str]], Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock
        self._settings = self._read_settings()
        self._cache: dict[tuple[Any, ...], Any] = {}

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULT_SETTINGS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULT_SETTINGS.items():
            try:
                value = settings.get(key, default)
            except Exception:  # noqa: BLE001 - settings read must not break status
                continue
            if value is not None:
                out[key] = value
        return out

    def _setting(self, key: str) -> Any:
        return self._settings.get(key, DEFAULT_SETTINGS[key])

    def _timeout(self) -> float:
        value = self._setting("request_timeout_seconds")
        if isinstance(value, bool):
            number = DEFAULT_TIMEOUT
        else:
            try:
                number = int(value)
            except (TypeError, ValueError):
                number = DEFAULT_TIMEOUT
        return float(max(MIN_TIMEOUT, min(number, MAX_TIMEOUT)))

    def _now_date(self) -> date:
        return datetime.fromtimestamp(self._clock(), UTC).date()

    # -- HTTP -----------------------------------------------------------------

    def _map_http_error(self, exc: BaseException, *, context: str) -> FightError:
        code = _int_or_none(getattr(exc, "code", 0)) or 0
        title, detail, _limit = _http_error_detail(exc)
        if code == 404:
            reason = "not_found"
            message = f"{context}: not found (HTTP 404)."
        elif code == 429:
            reason = "rate_limited"
            message = f"{context}: rate limited (HTTP 429)."
            retry = _retry_after(exc)
            if retry is not None:
                message += f" Retry-After: {retry} seconds."
        elif code in (401, 403):
            reason = "auth_failed" if code == 401 else "forbidden"
            message = f"{context}: request rejected (HTTP {code})."
        elif code == 400:
            reason = "bad_request"
            message = f"{context}: bad request (HTTP 400)."
        elif code >= 500:
            reason = "upstream_error"
            message = f"{context}: upstream error (HTTP {code})."
        elif code:
            reason = "http"
            message = f"{context}: HTTP {code}."
        else:
            reason = "network"
            message = f"{context}: network error."
        extra = detail or title
        if extra:
            message += f" {extra}"
        return FightError(message, reason=reason, status=code or None)

    def _fetch_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        *,
        context: str,
    ) -> tuple[Any, str]:
        full_url = _with_params(url, params)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(full_url, headers)
            except FightError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._map_http_error(exc, context=context) from None
            except Exception as exc:  # noqa: BLE001 - normalize transport failures
                raise FightError(
                    f"{context}: network error ({type(exc).__name__}).", reason="network"
                ) from None
            return payload, full_url
        request = urllib.request.Request(full_url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                raw = response.read(MAX_BODY_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise self._map_http_error(exc, context=context) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason_text = getattr(exc, "reason", None) or exc
            raise FightError(
                f"{context}: network error ({type(exc).__name__}: {_short(str(reason_text), 120)}).",
                reason="network",
            ) from None
        if len(raw) > MAX_BODY_BYTES:
            raise FightError(f"{context}: response exceeded {MAX_BODY_BYTES} bytes.", reason="too_large")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise FightError(f"{context}: upstream returned invalid JSON.", reason="bad_upstream_response") from None
        return payload, full_url

    # -- validation -----------------------------------------------------------

    def _validate_promotion(self, value: Any, *, allow_all: bool = False, wrestling_only: bool = False) -> str:
        text = str(value or "").strip().lower()
        if allow_all:
            if text in PROMOTIONS + ("all",):
                return text
            raise FightError(
                f"promotion must be one of: {', '.join(PROMOTIONS)}, all.", reason="invalid_promotion"
            )
        if wrestling_only:
            if text in WRESTLING_PROMOTIONS:
                return text
            if text == "ufc":
                raise FightError(
                    "This tool covers WWE, AEW or TNA only; UFC fighter profiles are not available from the ESPN scoreboard feed.",
                    reason="invalid_promotion",
                )
            raise FightError(
                f"promotion must be one of: {', '.join(WRESTLING_PROMOTIONS)}.", reason="invalid_promotion"
            )
        if text in PROMOTIONS:
            return text
        raise FightError(f"promotion must be one of: {', '.join(PROMOTIONS)}.", reason="invalid_promotion")

    def _validate_limit(self, value: Any, default: int, maximum: int, field: str = "limit") -> int:
        if value is None:
            return default
        if isinstance(value, bool):
            raise FightError(f"{field} must be an integer between 1 and {maximum}.", reason=f"invalid_{field}")
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise FightError(f"{field} must be an integer between 1 and {maximum}.", reason=f"invalid_{field}")
        if number < 1 or number > maximum:
            raise FightError(f"{field} must be between 1 and {maximum}.", reason=f"invalid_{field}")
        return number

    # -- ESPN UFC -------------------------------------------------------------

    def _espn_scoreboard(self, start: date, end: date) -> tuple[list[dict[str, Any]], str]:
        cache_key = ("espn_scoreboard", start.isoformat(), end.isoformat())
        if cache_key in self._cache:
            return self._cache[cache_key]
        dates = f"{start.strftime('%Y%m%d')}-{end.strftime('%Y%m%d')}"
        payload, url = self._fetch_json(
            f"{ESPN_BASE}/scoreboard",
            {"dates": dates, "limit": 1000},
            context="ESPN UFC scoreboard",
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise FightError(
                "ESPN UFC scoreboard: unexpected response shape (expected an events list).",
                reason="bad_upstream_response",
            )
        events = [item for item in payload["events"] if isinstance(item, dict)]
        result = (events, url)
        self._cache[cache_key] = result
        return result

    def _ufc_events_for_year(self, year: int) -> tuple[list[dict[str, Any]], str]:
        return self._espn_scoreboard(date(year, 1, 1), date(year, 12, 31))

    def _espn_news(self, limit: int) -> tuple[list[dict[str, Any]], str]:
        payload, url = self._fetch_json(
            f"{ESPN_BASE}/news", {"limit": limit}, context="ESPN UFC news"
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("articles"), list):
            raise FightError(
                "ESPN UFC news: unexpected response shape (expected an articles list).",
                reason="bad_upstream_response",
            )
        items: list[dict[str, Any]] = []
        for article in payload["articles"]:
            normalized = _normalize_espn_article(article)
            if normalized:
                items.append(normalized)
            if len(items) >= limit:
                break
        return items, url

    # -- smackdownonyou wrestling --------------------------------------------

    def _smack_get(self, path: str, params: dict[str, Any] | None, *, context: str) -> tuple[Any, str]:
        return self._fetch_json(f"{SMACK_BASE}{path}", params, context=context)

    def _wrestling_events(
        self,
        promotion: str,
        start: date,
        end: date,
        *,
        q: str | None = None,
        per_page: int = 100,
    ) -> tuple[list[dict[str, Any]], str]:
        params: dict[str, Any] = {
            "promotion": promotion,
            "from": start.isoformat(),
            "to": end.isoformat(),
        }
        if q:
            params["q"] = q
        params["per_page"] = per_page
        payload, url = self._smack_get(
            "/events",
            params,
            context=f"smackdownonyou {promotion.upper()} events",
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise FightError(
                "smackdownonyou events: unexpected response shape (expected a data list).",
                reason="bad_upstream_response",
            )
        return [item for item in payload["data"] if isinstance(item, dict)], url

    def _wrestling_event_detail(self, slug: str) -> tuple[dict[str, Any], str]:
        payload, url = self._smack_get(
            f"/events/{slug}", None, context="smackdownonyou event"
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            raise FightError(
                "smackdownonyou event: unexpected response shape (expected a data object).",
                reason="bad_upstream_response",
            )
        return payload["data"], url

    def _wrestling_posts(self, promotion: str, limit: int) -> tuple[list[dict[str, Any]], str]:
        payload, url = self._smack_get(
            "/posts",
            {"category": promotion, "per_page": limit},
            context=f"smackdownonyou {promotion.upper()} posts",
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise FightError(
                "smackdownonyou posts: unexpected response shape (expected a data list).",
                reason="bad_upstream_response",
            )
        items: list[dict[str, Any]] = []
        for post in payload["data"]:
            normalized = _normalize_smack_post(post, promotion)
            if not normalized:
                continue
            if normalized.get("category") and normalized["category"] != promotion:
                continue
            items.append(normalized)
            if len(items) >= limit:
                break
        return items, url

    def _wrestling_wrestler_search(self, promotion: str, query: str) -> tuple[list[dict[str, Any]], str]:
        payload, url = self._smack_get(
            "/wrestlers",
            {"promotion": promotion.upper(), "q": query, "per_page": SEARCH_RESULTS},
            context=f"smackdownonyou {promotion.upper()} wrestler search",
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise FightError(
                "smackdownonyou wrestlers: unexpected response shape (expected a data list).",
                reason="bad_upstream_response",
            )
        return [item for item in payload["data"] if isinstance(item, dict)], url

    def _wrestling_wrestler_detail(self, slug: str, limit: int) -> tuple[dict[str, Any], str]:
        payload, url = self._smack_get(
            f"/wrestlers/{slug}",
            {"per_page": limit},
            context="smackdownonyou wrestler",
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            raise FightError(
                "smackdownonyou wrestler: unexpected response shape (expected a data object).",
                reason="bad_upstream_response",
            )
        return payload["data"], url

    # -- tools ----------------------------------------------------------------

    def events(
        self,
        promotion: str = "all",
        *,
        from_date: Any = None,
        to_date: Any = None,
        days: Any = DEFAULT_DAYS,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        promo = self._validate_promotion(promotion, allow_all=True)
        today = self._now_date()
        start = _parse_iso_date(from_date, "from_date", default=today)
        if isinstance(days, bool):
            raise FightError(f"days must be an integer between 1 and {MAX_DAYS}.", reason="invalid_days")
        try:
            days_num = int(days) if days is not None else DEFAULT_DAYS
        except (TypeError, ValueError):
            raise FightError(f"days must be an integer between 1 and {MAX_DAYS}.", reason="invalid_days")
        if days_num < 1 or days_num > MAX_DAYS:
            raise FightError(f"days must be between 1 and {MAX_DAYS}.", reason="invalid_days")
        if to_date is not None:
            end = _parse_iso_date(to_date, "to_date")
        else:
            end = start + timedelta(days=days_num)
        if end < start:
            raise FightError("to_date must not precede from_date.", reason="invalid_date_range")
        if (end - start).days > MAX_WINDOW_DAYS:
            raise FightError(
                f"Date window is too wide ({(end - start).days} days); maximum is {MAX_WINDOW_DAYS} days.",
                reason="invalid_date_range",
            )
        limit_num = self._validate_limit(limit, DEFAULT_LIMIT, MAX_LIMIT)
        targets = list(PROMOTIONS) if promo == "all" else [promo]
        start_iso, end_iso = start.isoformat(), end.isoformat()
        events: list[dict[str, Any]] = []
        urls: list[str] = []
        queried: list[str] = []
        if "ufc" in targets:
            raw_events, url = self._espn_scoreboard(start, end)
            urls.append(url)
            queried.append("espn_ufc")
            for raw in raw_events:
                item = _normalize_ufc_event(raw)
                if item and item.get("date") and start_iso <= item["date"] <= end_iso:
                    events.append(item)
        for item_promo in targets:
            if item_promo not in WRESTLING_PROMOTIONS:
                continue
            raw_events, url = self._wrestling_events(item_promo, start, end)
            urls.append(url)
            queried.append(f"smackdownonyou_{item_promo}")
            for raw in raw_events:
                item = _normalize_wrestling_event(raw, item_promo)
                if item and item.get("date") and start_iso <= item["date"] <= end_iso:
                    events.append(item)
        events.sort(key=lambda item: (item.get("date") or "9999-12-31", item.get("start_utc") or "", item.get("name") or ""))
        total = len(events)
        shown = events[:limit_num]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "ESPN UFC + smackdownonyou wrestling API",
            "promotion": promo,
            "from_date": start_iso,
            "to_date": end_iso,
            "days": (end - start).days,
            "limit": limit_num,
            "count": len(shown),
            "total": total,
            "events": shown,
            "sources_queried": queried,
            "source_urls": urls,
            "note": (
                "Events are sorted by calendar date (UFC dates are UTC dates from ESPN; wrestling dates are "
                "organizer calendar dates). Wrestling rows are third-party listings; check official_url for "
                "the promotion's own confirmation and card."
            ),
            "caveats": list(CAVEATS),
        }

    def _match_ufc_event(self, events: list[dict[str, Any]], text: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        needle = text.strip().casefold()
        if text.strip().isdigit():
            for event in events:
                if str(event.get("id")) == text.strip():
                    return event, []
            return None, []
        exact: list[dict[str, Any]] = []
        partial: list[dict[str, Any]] = []
        for event in events:
            names = [value.casefold() for value in (_clean(event.get("name")), _clean(event.get("shortName"))) if value]
            if any(name == needle for name in names):
                exact.append(event)
            elif any(needle in name for name in names):
                partial.append(event)
        matches = exact if exact else partial
        if len(matches) == 1:
            return matches[0], []
        return None, matches

    def _ufc_card(self, text: str) -> dict[str, Any]:
        today_year = self._now_date().year
        match: dict[str, Any] | None = None
        candidates: list[dict[str, Any]] = []
        used_years: list[int] = []
        used_url = ""
        for year in (today_year, today_year - 1):
            events, url = self._ufc_events_for_year(year)
            used_years.append(year)
            used_url = url
            match, candidates = self._match_ufc_event(events, text)
            if match is not None or candidates:
                break
        if match is None:
            if candidates:
                names = "; ".join(f"{_clean(item.get('name'))} ({_clean(item.get('date'))})" for item in candidates[:5])
                raise FightError(
                    f"Multiple UFC events match '{text}': {names}. Use a more specific name or the ESPN event id.",
                    reason="ambiguous_event",
                )
            raise FightError(
                f"No UFC event matched '{text}' in {used_years}. Use fight_events to see scheduled UFC events, or pass the ESPN event id.",
                reason="not_found",
            )
        normalized = _normalize_ufc_event(match)
        if normalized is None:
            raise FightError("ESPN UFC scoreboard: event had no usable name.", reason="bad_upstream_response")
        bouts: list[dict[str, Any]] = []
        competitions = match.get("competitions") if isinstance(match.get("competitions"), list) else []
        for index, comp in enumerate(competitions):
            bout = _normalize_ufc_bout(comp, index)
            if bout:
                bouts.append(bout)
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "ESPN UFC",
            "promotion": "ufc",
            "event": normalized,
            "bout_count": len(bouts),
            "bouts": bouts,
            "matches_available": True,
            "source_url": used_url,
            "note": (
                "Bouts follow ESPN's competitions order (main_event marks ESPN's status.featured bout). "
                "Weight class, fighters, records, status and winner are as ESPN lists them; card is subject to change."
            ),
            "caveats": list(CAVEATS),
        }

    def _match_wrestling_listings(
        self, raw_events: list[dict[str, Any]], text: str, *, upcoming: bool
    ) -> tuple[list[dict[str, Any]], str]:
        needle = text.strip().casefold()
        slug_needle = re.sub(r"[^a-z0-9]+", "-", needle).strip("-")
        exact_title: list[dict[str, Any]] = []
        slug_matches: list[dict[str, Any]] = []
        partial_title: list[dict[str, Any]] = []
        for raw in raw_events:
            title = _clean(raw.get("title")) or _clean(raw.get("name")) or ""
            slug = (_clean(raw.get("slug")) or "").casefold()
            folded = title.casefold()
            if folded and folded == needle:
                exact_title.append(raw)
            elif slug_needle and slug and f"-{slug_needle}-" in f"-{slug}-":
                slug_matches.append(raw)
            elif needle and needle in folded:
                partial_title.append(raw)
        for group, kind in ((exact_title, "title"), (slug_matches, "slug"), (partial_title, "title_partial")):
            if group:
                group.sort(key=lambda raw: _date_only(raw.get("event_date")) or "", reverse=not upcoming)
                return group, kind
        return [], ""

    def _wrestling_card(self, promotion: str, text: str) -> dict[str, Any]:
        raw_text = text.strip()
        variant = raw_text.lower()
        detail: dict[str, Any] | None = None
        detail_url = ""
        urls: list[str] = []
        matched_by = "slug"
        candidates: list[dict[str, Any]] = []
        match_note: str | None = None
        if SLUG_RE.fullmatch(variant) and variant.startswith(f"{promotion}-"):
            try:
                detail, detail_url = self._wrestling_event_detail(variant)
                urls.append(detail_url)
            except FightError as exc:
                if exc.reason != "not_found":
                    raise
                detail = None
        if detail is None:
            today = self._now_date()
            raw_events, list_url = self._wrestling_events(
                promotion,
                today,
                today + timedelta(days=365),
                per_page=100,
            )
            urls.append(list_url)
            matches, kind = self._match_wrestling_listings(raw_events, raw_text, upcoming=True)
            window = "upcoming"
            if not matches:
                past_events, past_url = self._wrestling_events(
                    promotion,
                    today - timedelta(days=365),
                    today - timedelta(days=1),
                    per_page=100,
                )
                urls.append(past_url)
                matches, kind = self._match_wrestling_listings(past_events, raw_text, upcoming=False)
                window = "past"
            if not matches:
                raise FightError(
                    f"No {promotion.upper()} event matched '{text}' in the next or previous 365 days. "
                    "Use fight_events for dated listings or pass the event slug.",
                    reason="not_found",
                )
            chosen = matches[0]
            for item in matches[:5]:
                candidates.append(
                    {
                        "name": _clean(item.get("title")) or _clean(item.get("name")),
                        "date": _date_only(item.get("event_date")),
                        "slug": _clean(item.get("slug")),
                        "url": _clean(item.get("url")),
                    }
                )
            if len(matches) > 1:
                matched_by = f"{kind}_{window}"
                match_note = (
                    f"{len(matches)} {promotion.upper()} listings matched '{text}'; matched the "
                    + ("earliest upcoming" if window == "upcoming" else "most recent past")
                    + " one — pass the event slug for a specific date (see candidates)."
                )
            else:
                matched_by = {"title": "title", "slug": "slug_token", "title_partial": "title_partial"}.get(kind, kind)
            slug = _clean(chosen.get("slug"))
            if not slug:
                raise FightError("smackdownonyou events: matched event has no slug.", reason="bad_upstream_response")
            detail, detail_url = self._wrestling_event_detail(slug)
            urls.append(detail_url)
        normalized = _normalize_wrestling_event(detail, promotion)
        if normalized is None:
            raise FightError("smackdownonyou event: unexpected response shape.", reason="bad_upstream_response")
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "smackdownonyou",
            "promotion": promotion,
            "event": normalized,
            "matched_by": matched_by,
            "candidates": candidates,
            "match_note": match_note,
            "bout_count": 0,
            "bouts": [],
            "matches_available": False,
            "source_url": detail_url,
            "source_urls": urls,
            "note": (
                "smackdownonyou's event detail endpoint returns the dated listing and verification state, "
                "not a match card; no bouts are invented. Check the event page or official_url for the "
                "announced card (cards are subject to change)."
            ),
            "caveats": list(CAVEATS),
        }

    def card(self, promotion: Any, event: Any) -> dict[str, Any]:
        promo = self._validate_promotion(promotion)
        text = _clean(event)
        if not text:
            raise FightError("event is required (UFC event id or name substring; wrestling slug or title).", reason="invalid_event")
        if len(text) > MAX_EVENT_QUERY_CHARS:
            raise FightError(f"event must be {MAX_EVENT_QUERY_CHARS} characters or fewer.", reason="invalid_event")
        if promo == "ufc":
            return self._ufc_card(text)
        return self._wrestling_card(promo, text)

    def news(self, promotion: str = "all", *, limit: Any = NEWS_DEFAULT_LIMIT) -> dict[str, Any]:
        promo = self._validate_promotion(promotion, allow_all=True)
        limit_num = self._validate_limit(limit, NEWS_DEFAULT_LIMIT, NEWS_MAX_LIMIT)
        targets = list(PROMOTIONS) if promo == "all" else [promo]
        items: list[dict[str, Any]] = []
        urls: list[str] = []
        queried: list[str] = []
        if "ufc" in targets:
            got, url = self._espn_news(limit_num)
            items.extend(got)
            urls.append(url)
            queried.append("espn_ufc")
        for item_promo in targets:
            if item_promo in WRESTLING_PROMOTIONS:
                got, url = self._wrestling_posts(item_promo, limit_num)
                items.extend(got)
                urls.append(url)
                queried.append(f"smackdownonyou_{item_promo}")
        if len(targets) > 1:
            items.sort(key=lambda item: item.get("date") or "", reverse=True)
        shown = items[:limit_num]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "ESPN UFC + smackdownonyou wrestling API",
            "promotion": promo,
            "limit": limit_num,
            "count": len(shown),
            "total": len(items),
            "news": shown,
            "sources_queried": queried,
            "source_urls": urls,
            "note": (
                "UFC news comes from ESPN's UFC news feed; WWE/AEW/TNA posts come from smackdownonyou's "
                "editorial API filtered by category. Third-party editorial content, not official announcements."
            ),
            "caveats": list(CAVEATS),
        }

    def wrestler(
        self,
        promotion: str = "wwe",
        *,
        query: Any = None,
        slug: Any = None,
        limit: Any = WRESTLER_DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        promo = self._validate_promotion(promotion, wrestling_only=True)
        limit_num = self._validate_limit(limit, WRESTLER_DEFAULT_LIMIT, WRESTLER_MAX_LIMIT)
        q = _clean(query)
        s = _clean(slug)
        if q is not None and len(q) > MAX_WRESTLER_QUERY_CHARS:
            raise FightError(
                f"query must be {MAX_WRESTLER_QUERY_CHARS} characters or fewer.", reason="invalid_query"
            )
        if s is not None and (len(s) > MAX_SLUG_CHARS or not SLUG_RE.fullmatch(s)):
            raise FightError(
                "slug must be lowercase letters, digits and hyphens (3-120 characters).", reason="invalid_slug"
            )
        if not q and not s:
            raise FightError("Provide query (name search) or slug (exact wrestler slug).", reason="invalid_arguments")
        urls: list[str] = []
        candidates: list[dict[str, Any]] = []
        matched_by = "slug"
        if s:
            target_slug = s
        else:
            raw_list, list_url = self._wrestling_wrestler_search(promo, q or "")
            urls.append(list_url)
            candidates = [candidate for candidate in (_normalize_wrestler_candidate(item) for item in raw_list) if candidate]
            if not candidates:
                raise FightError(
                    f"No {promo.upper()} wrestler matched '{q}' in the smackdownonyou reference database.",
                    reason="not_found",
                )
            needle = (q or "").casefold()
            exact = [item for item in candidates if item["name"].casefold() == needle]
            prefix = [item for item in candidates if item["name"].casefold().startswith(needle)]
            if exact:
                chosen = exact[0]
                matched_by = "exact_name"
            elif prefix:
                chosen = prefix[0]
                matched_by = "name_prefix"
            else:
                chosen = candidates[0]
                matched_by = "first_search_result"
            target_slug = chosen["slug"]
        detail, detail_url = self._wrestling_wrestler_detail(target_slug, limit_num)
        urls.append(detail_url)
        profile = _normalize_wrestler_profile(detail, promo, limit_num)
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "smackdownonyou",
            "promotion": promo,
            "query": q,
            "slug": target_slug,
            "matched_by": matched_by,
            "wrestler": profile,
            "count": len(profile["recent_matches"]),
            "candidates": candidates[:MAX_CANDIDATES],
            "source_urls": urls,
            "notes": [
                "promotion scopes the search; smackdownonyou's promotion filter matches a wrestler's legacy label or any recorded historic promotion, so candidates can include wrestlers not currently in that promotion — check current_promotions.",
                "stats cover only smackdownonyou's indexed match sample (scope indexed_matches), not a full career record; recent_matches is capped by limit.",
            ],
            "caveats": list(CAVEATS),
        }

    def promotions(self) -> dict[str, Any]:
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "promotions": [dict(item) for item in PROMOTION_INFO],
            "not_covered": [
                {
                    "name": "Boxing",
                    "note": "Professional boxing is not covered by fight-desk; use the boxing-desk plugin (boxing_status, boxing_schedule, boxing_results, boxing_boxer).",
                }
            ],
            "notes": [
                "UFC data comes from ESPN's keyless UFC scoreboard and news endpoints.",
                "WWE/AEW/TNA listings, profiles and posts come from the unofficial keyless smackdownonyou.com API; official_url / events_url are link-only official promotion pages.",
            ],
            "caveats": list(CAVEATS),
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "fight-desk",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "source": "ESPN UFC (keyless) + smackdownonyou wrestling API (keyless, unofficial third-party)",
            "verified": True,
            "verified_at": VERIFIED_AT,
            "sources": {
                "espn_ufc": {
                    "name": "ESPN UFC scoreboard and news",
                    "base_url": ESPN_BASE,
                    "host": ESPN_HOST,
                    "documented_host": ESPN_DOCUMENTED_HOST,
                    "host_note": (
                        "On 2027-01-02 https://site.api.espn.com/... returned HTTP 403 (Akamai 'Access Denied') "
                        "from this host, while the identical path on https://site.web.api.espn.com returned "
                        "HTTP 200 for both scoreboard and news. The plugin uses site.web.api.espn.com."
                    ),
                    "endpoints": {
                        "scoreboard_range": f"{ESPN_BASE}/scoreboard?dates=YYYYMMDD-YYYYMMDD&limit=1000",
                        "scoreboard_day": f"{ESPN_BASE}/scoreboard?dates=YYYYMMDD",
                        "scoreboard_default": f"{ESPN_BASE}/scoreboard",
                        "news": f"{ESPN_BASE}/news?limit=N",
                    },
                    "auth": "none (keyless)",
                    "verified": True,
                    "coverage": "UFC events (name, UTC date, venue, competitions/bouts, fighters, records, status, winner, featured main event) and UFC news.",
                },
                "smackdownonyou": {
                    "name": "smackdownonyou.com wrestling API",
                    "base_url": SMACK_BASE,
                    "host": SMACK_HOST,
                    "openapi_url": SMACK_OPENAPI,
                    "endpoints": {
                        "events": f"{SMACK_BASE}/events?promotion=wwe|aew|tna&from=YYYY-MM-DD&to=YYYY-MM-DD&q=&per_page=100",
                        "event_detail": f"{SMACK_BASE}/events/{{slug}}",
                        "promotions": f"{SMACK_BASE}/promotions",
                        "wrestlers": f"{SMACK_BASE}/wrestlers?promotion=WWE&q=&per_page=N",
                        "wrestler_detail": f"{SMACK_BASE}/wrestlers/{{slug}}?per_page=N",
                        "posts": f"{SMACK_BASE}/posts?category=wwe|aew|tna&per_page=N",
                        "schedule": f"{SMACK_BASE}/schedule",
                    },
                    "auth": "none (keyless; OpenAPI 3.1.0 at /api/openapi.json)",
                    "verified": True,
                    "unofficial": True,
                    "coverage": "WWE/AEW/TNA dated event listings, wrestler profiles with indexed match history and stats, editorial posts, recurring broadcast schedule.",
                    "disclosure": (
                        "Third-party magazine/fan API, not an official WWE, AEW or TNA API; endpoints, fields "
                        "and availability may change without notice. No official public WWE/AEW/TNA API was "
                        "verified; official promotion pages are link-only."
                    ),
                },
            },
            "coverage": {
                "promotions": list(PROMOTIONS),
                "wrestling_promotions": list(WRESTLING_PROMOTIONS),
                "boxing": "not covered — use the boxing-desk plugin (boxing_status, boxing_schedule, boxing_results, boxing_boxer)",
            },
            "host_note": "ESPN is queried on site.web.api.espn.com because site.api.espn.com returned HTTP 403 from this host on 2027-01-02.",
            "limits": {
                "events": {
                    "days_default": DEFAULT_DAYS,
                    "days_max": MAX_DAYS,
                    "limit_default": DEFAULT_LIMIT,
                    "limit_max": MAX_LIMIT,
                    "window_days_max": MAX_WINDOW_DAYS,
                },
                "news": {"limit_default": NEWS_DEFAULT_LIMIT, "limit_max": NEWS_MAX_LIMIT},
                "wrestler": {
                    "limit_default": WRESTLER_DEFAULT_LIMIT,
                    "limit_max": WRESTLER_MAX_LIMIT,
                    "query_max_chars": MAX_WRESTLER_QUERY_CHARS,
                },
                "card": {"event_query_max_chars": MAX_EVENT_QUERY_CHARS},
                "return_caps": "Wrestler recent_matches is capped by limit (max 25); events return at most limit rows.",
            },
            "verification": list(VERIFICATION),
            "unverified": list(UNVERIFIED),
            "timeout_seconds": self._timeout(),
            "settings": {"request_timeout_seconds": self._timeout()},
            "caveats": list(CAVEATS),
            "notes": [
                "No network request is made by fight_status or fight_promotions; fight_events, fight_card, fight_news and fight_wrestler fetch live from site.web.api.espn.com and smackdownonyou.com only.",
                "Read-only HTTPS GET with stdlib urllib, timeout, urlencode and a descriptive User-Agent; tool arguments never carry URLs.",
                "ESPN host note: https://site.api.espn.com returned HTTP 403 (Akamai Access Denied) from this host on 2027-01-02; https://site.web.api.espn.com returned HTTP 200 for the identical paths, so the plugin targets site.web.api.espn.com.",
                "No cache, database, telemetry, subprocesses, retries or background polling. No API keys are needed.",
                "Boxing is not covered here; use boxing-desk.",
            ],
        }
