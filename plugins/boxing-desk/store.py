"""Professional boxing schedule, results and boxer profiles via Boxerbook (boxing-desk).

Live-verified on 2027-01-02 against https://boxerbook.com/v1 (OpenAPI 3.1 at
``/v1/openapi.json``; docs at https://boxerbook.com/developers and
https://boxerbook.ai/developers/boxing-api):

- ``GET /v1/status`` -> HTTP 200 with ``{api_version, version, rating_run, bouts,
  boxers, url, attribution, as_of}`` (keyless).
- ``GET /v1/schedule?when=weekend`` -> HTTP 200 with ``{when, from, to, truncated,
  events: [{id, date, start_utc, main_card_utc, venue, city, country, promoter,
  broadcasts: [{platform, region, url, partner, segment, included}], url, bouts:
  [{id, date, start_utc, status, a: {name, record, country, ...}, b: {...}, display:
  ["b","a"], division, scheduled_rounds, title_text, main_event, url, forecast,
  market}]}]}``. ``when`` is one of today, tonight, weekend, 30d; ``?when=30d``
  returned 15 events.
- ``GET /v1/results?days=14`` -> HTTP 200 with ``{days, from, to, truncated, bouts:
  [{id, date, a, b, display, winner: a|b|draw|nc, method, round, time, confirmation,
  division, title_text, event_id, url, sources: [{name, url}]}]}`` (69 bouts).
- ``GET /v1/boxers/search?q=inoue`` -> HTTP 200 with ``{query, results: [{id, slug,
  name, country, division, record, url}]}`` (keyless, at most 20).
- ``GET /v1/boxers/1218`` without a key -> HTTP 401 application/problem+json
  ``{title: "API key required", limit: "nokey", ...}``. The OpenAPI marks
  /v1/boxers/{id}, /v1/boxers/{id}/bouts, /v1/bouts/{id}, /v1/events/{id} and
  /v1/bouts/{id}/model-data as needing an API key (free key at
  https://boxerbook.com/developers/account; Authorization: Bearer <key> or X-Api-Key).
- ``GET /v1/rankings/hea`` -> HTTP 200 keyless (not exposed as a tool).

Keyless limits per the API description: 60 requests per minute and 50 requests per day
(UTC) per IP for schedule, results, rankings and search; lists hold at most 50 rows and
go at most 1,000 rows deep; schedule/results cover a 400-bout underlying list flagged by
``truncated``. Optional plugin key: ``boxerbook_api_key`` setting or
``BOXERBOOK_API_KEY`` env/secret (sent only as an Authorization header, never echoed).

Only HTTPS GETs with stdlib ``urllib``, timeouts, ``urlencode`` and a descriptive
User-Agent to boxerbook.com. No cache, database, telemetry, subprocesses, retries or
background polling. Not betting advice.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

VERSION = "0.1.0"
VERIFIED_AT = "2027-01-02"
BOXERBOOK_BASE = "https://boxerbook.com/v1"
BOXERBOOK_HOST = "boxerbook.com"
BOXERBOOK_SITE = "https://boxerbook.com"
BOXERBOOK_DOCS = "https://boxerbook.com/developers"
BOXERBOOK_AI_DOCS = "https://boxerbook.ai/developers/boxing-api"
BOXERBOOK_OPENAPI = "https://boxerbook.com/v1/openapi.json"
BOXERBOOK_ACCOUNT = "https://boxerbook.com/developers/account"
BOXERBOOK_PRICING = "https://boxerbook.com/developers/pricing"
BOXERBOOK_TERMS = "https://boxerbook.com/terms#data"
USER_AGENT = "EvaBoxingDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_ERROR_CHARS = 300
DEFAULT_TIMEOUT = 20
MIN_TIMEOUT = 1
MAX_TIMEOUT = 120
DEFAULT_LIMIT = 10
MAX_LIMIT = 25
DEFAULT_DAYS = 2
MAX_DAYS = 14
MIN_DAYS = 1
DEFAULT_WHEN = "30d"
WHEN_VALUES = ("today", "tonight", "weekend", "30d")
MIN_QUERY_CHARS = 2
MAX_QUERY_CHARS = 80
MAX_ID_CHARS = 120
MAX_SOURCES = 5
ENV_NAMES = ("BOXERBOOK_API_KEY",)
DEFAULT_SETTINGS: dict[str, Any] = {"boxerbook_api_key": "", "request_timeout_seconds": DEFAULT_TIMEOUT}
DEFAULT_ATTRIBUTION = {
    "source": "Boxerbook",
    "license": "Boxerbook data terms",
    "terms": BOXERBOOK_TERMS,
    "url": "https://boxerbook.com/",
}

# Convenience labels for Boxerbook division codes. Boxerbook's OpenAPI does not publish
# the full code list; codes observed live or in its docs: hea, lig, ban, smid, lfly, wel,
# w_fea. Unknown codes are returned unchanged as `division`.
DIVISION_NAMES = {
    "fly": "Flyweight",
    "lfly": "Light flyweight",
    "sfly": "Super flyweight",
    "ban": "Bantamweight",
    "sban": "Super bantamweight",
    "fea": "Featherweight",
    "sfea": "Super featherweight",
    "lig": "Lightweight",
    "lwel": "Light welterweight",
    "wel": "Welterweight",
    "lmid": "Light middleweight",
    "mid": "Middleweight",
    "smid": "Super middleweight",
    "lhea": "Light heavyweight",
    "cru": "Cruiserweight",
    "hea": "Heavyweight",
}

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,119}$")
DIVISION_RE = re.compile(r"^[a-z0-9_]{1,16}$")
COUNTRY_RE = re.compile(r"^[A-Za-z]{2}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CAVEATS = [
    "Sanctioning bodies vary: WBC, WBA, IBF, WBO, The Ring and regional bodies recognise different champions and mandatories; a `title` string is the promoter/source's wording, not an independent confirmation of a title bout.",
    "Records may lag or be incomplete: Boxerbook builds records from its bout catalogue (record_source bouts) or Wikidata; a boxer can have bouts without a known result (bouts_without_result), and records shown for a scheduled bout are going-in records.",
    "Results carry a confirmation status (e.g. single_source vs reciprocal) and a list of sources; single-source results can be corrected later. Treat results as provisional until confirmed by the commission or a second source.",
    "Schedule start times are UTC (`start_utc`); `date` is the card's local calendar date. Some events have no listed start time or broadcaster (start_utc or broadcaster is null); unclassified bouts use division 'other' and weight_class null. Broadcasters and broadcast links can change or be regional; partner links marked partner=true are affiliate links (Boxerbook may earn a commission).",
    "Boxerbook's schedule endpoint supports only when=today|tonight|weekend|30d and results only days=1..14; this plugin does not fake arbitrary date ranges.",
    "Keyless access is limited to 60 requests per minute and 50 per day (UTC) per IP, shared by everyone behind that IP; lists are capped at 50 rows and the schedule/results window at 400 bouts (flagged by truncated=true). Boxerbook forecasts and market consensus are not returned by this plugin, and nothing here is betting advice.",
    "Weight-class names in `weight_class` are a convenience mapping of Boxerbook division codes; the `division` code is authoritative. Unknown codes are returned as-is.",
    "Boxerbook data is used under the Boxerbook data terms (https://boxerbook.com/terms#data); attribution is included in every response. No telemetry, cache, database, subprocesses, retries or background polling.",
]

VERIFICATION = [
    "2027-01-02: GET https://boxerbook.com/v1/openapi.json -> HTTP 200, OpenAPI 3.1.0 (schedule, results, boxers/search, boxers/{id}, boxers/{id}/bouts, bouts/{id}, events/{id}, rankings/{division}, gyms, status).",
    "2027-01-02: GET /v1/status -> HTTP 200 (bouts 207536, boxers 37255, rating_run as_of 2026-12-28).",
    "2027-01-02: GET /v1/schedule?when=weekend -> HTTP 200; GET /v1/schedule?when=30d -> HTTP 200, 15 events / 65 bouts (2027-01-02..2027-01-31), broadcasts with platform/region/url, bouts with a/b records, display order, division, title_text, main_event, forecast; start_utc and broadcasts are absent on some events (the plugin returns null).",
    "2027-01-02: GET /v1/results?days=14 -> HTTP 200, 69 bouts (from 2026-12-20 to 2027-01-02); GET /v1/results?days=2 -> HTTP 200, 0 bouts (2027-01-01..2027-01-02); rows carry winner a|b|draw|nc, method, round, time, confirmation, sources.",
    "2027-01-02: GET /v1/boxers/search?q=inoue -> HTTP 200, 7 results with id, slug, name, country, division, record, url.",
    "2027-01-02: GET /v1/boxers/1218 (no key) -> HTTP 401 application/problem+json, title 'API key required', limit 'nokey', account/pricing links.",
    "2027-01-02: GET /v1/rankings/hea -> HTTP 200 keyless.",
    "2027-01-02: docs pages https://boxerbook.com/developers (HTTP 429 that moment) and https://boxerbook.ai/developers/boxing-api (HTTP 200) describe schedule/results/search/rankings/status as keyless and boxer/bout/event id lookups as needing a free key.",
]

UNVERIFIED = [
    "Boxerbook endpoints that require a key were not called with a valid key on 2027-01-02: GET /v1/boxers/{id} success response, /v1/boxers/{id}/bouts, /v1/bouts/{id}, /v1/events/{id}. Their fields are taken from the live OpenAPI 3.1 schemas.",
    "Boxerbook /v1/boxers/1218 401 behavior was verified without a key; an invalid-key 401 was not separately observed.",
    "Weight-class labels outside the codes noted above are inferred from common boxing division abbreviations and were not each checked against Boxerbook.",
    "No keyless boxing news feed was verified, so no boxing_news tool is provided.",
]


class BoxingError(RuntimeError):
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


def _num_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _date_only(value: Any) -> str | None:
    text = _clean(value)
    if not text or len(text) < 10:
        return None
    head = text[:10]
    return head if DATE_RE.fullmatch(head) else None


def _division_name(code: Any) -> str | None:
    text = _clean(code)
    if not text:
        return None
    if text in DIVISION_NAMES:
        return DIVISION_NAMES[text]
    if text.startswith("w_") and text[2:] in DIVISION_NAMES:
        return "Women's " + DIVISION_NAMES[text[2:]].lower()
    return None


def _cm(value: Any) -> str | None:
    number = _num_or_none(value)
    if number is None:
        return None
    if number == int(number):
        return f"{int(number)} cm"
    return f"{number:.1f} cm"


def _redact(text: Any, key: str) -> str:
    value = str(text or "")
    if key:
        value = value.replace(key, "***")
        quoted = urllib.parse.quote(key, safe="")
        if quoted != key:
            value = value.replace(quoted, "***")
    return value


def _with_params(url: str, params: dict[str, Any] | None) -> str:
    if not params:
        return url
    clean = {key: str(value) for key, value in params.items() if value is not None and str(value) != ""}
    if not clean:
        return url
    return f"{url}?{urllib.parse.urlencode(clean)}"


def _decode_problem(raw: Any) -> tuple[str, str, str]:
    """Return ``(title, detail, limit)`` from an error body (problem+json or text)."""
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
        detail = _clean(data.get("detail")) or _clean(data.get("message")) or ""
        if not detail and isinstance(data.get("error"), dict):
            detail = _clean(data["error"].get("message")) or ""
        limit = _clean(data.get("limit")) or ""
        return _short(title, 120) or "", _short(detail, 420) or "", limit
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


def _side(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {"name": "(unknown)", "record": None, "country": None}
    return {
        "name": _clean(raw.get("name")) or "(unknown)",
        "record": _clean(raw.get("record")),
        "country": _clean(raw.get("country")),
    }


def _ordered_fighters(bout: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    sides = {"a": _side(bout.get("a")), "b": _side(bout.get("b"))}
    display = bout.get("display")
    order: list[str] = []
    if isinstance(display, list):
        for item in display:
            if item in ("a", "b") and item not in order:
                order.append(item)
    if set(order) != {"a", "b"}:
        order = ["a", "b"]
    return sides["a"], sides["b"], [sides[key] for key in order]


def _broadcasts(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        platform = _clean(item.get("platform"))
        if not platform:
            continue
        entry: dict[str, Any] = {"platform": platform}
        for key in ("region", "url", "partner", "segment", "included"):
            if key in item and item.get(key) is not None:
                entry[key] = _clean(item[key]) if isinstance(item[key], str) else item[key]
        out.append(entry)
    return out


def _broadcaster_label(broadcasts: list[dict[str, Any]]) -> str | None:
    names: list[str] = []
    for item in broadcasts:
        platform = item.get("platform")
        if platform and platform not in names:
            names.append(platform)
    return ", ".join(names) if names else None


def _normalize_schedule_bout(event: dict[str, Any], bout: Any) -> dict[str, Any] | None:
    if not isinstance(bout, dict):
        return None
    _a, _b, fighters = _ordered_fighters(bout)
    broadcasts = _broadcasts(event.get("broadcasts"))
    division = _clean(bout.get("division"))
    main_event = bout.get("main_event") if isinstance(bout.get("main_event"), bool) else None
    start_utc = _clean(bout.get("start_utc") or event.get("start_utc") or event.get("main_card_utc"))
    return {
        "date": _date_only(bout.get("date") or event.get("date")),
        "start_utc": start_utc,
        "fighters": fighters,
        "title": _clean(bout.get("title_text")),
        "division": division,
        "weight_class": _division_name(division),
        "scheduled_rounds": _int_or_none(bout.get("scheduled_rounds")),
        "main_event": main_event,
        "status": _clean(bout.get("status")),
        "venue": _clean(event.get("venue")),
        "city": _clean(event.get("city")),
        "country": _clean(event.get("country")),
        "promoter": _clean(event.get("promoter")),
        "broadcaster": _broadcaster_label(broadcasts),
        "broadcasts": broadcasts,
        "url": _clean(bout.get("url")),
        "event_id": event.get("id"),
        "event_url": _clean(event.get("url")),
    }


def _result_text(method: str | None, round_number: int | None, time_text: str | None) -> str | None:
    if not method:
        return None
    text = method
    if round_number is not None:
        text += f" (round {round_number}"
        if time_text:
            text += f", {time_text}"
        text += ")"
    elif time_text:
        text += f" ({time_text})"
    return text


def _normalize_result_bout(bout: Any) -> dict[str, Any] | None:
    if not isinstance(bout, dict):
        return None
    side_a, side_b, fighters = _ordered_fighters(bout)
    winner_code = _clean(bout.get("winner"))
    if winner_code == "a":
        winner = side_a["name"]
    elif winner_code == "b":
        winner = side_b["name"]
    elif winner_code == "draw":
        winner = "Draw"
    elif winner_code == "nc":
        winner = "No contest"
    else:
        winner = None
    method = _clean(bout.get("method"))
    round_number = _int_or_none(bout.get("round"))
    time_text = _clean(bout.get("time"))
    sources: list[dict[str, Any]] = []
    raw_sources = bout.get("sources") if isinstance(bout.get("sources"), list) else []
    for source in raw_sources:
        if isinstance(source, dict) and _clean(source.get("name")):
            entry: dict[str, Any] = {"name": _clean(source.get("name"))}
            url = _clean(source.get("url"))
            if url:
                entry["url"] = url
            sources.append(entry)
    division = _clean(bout.get("division"))
    return {
        "date": _date_only(bout.get("date")),
        "fighters": fighters,
        "winner": winner,
        "outcome": winner_code,
        "result": _result_text(method, round_number, time_text),
        "method": method,
        "round": round_number,
        "time": time_text,
        "title": _clean(bout.get("title_text")),
        "division": division,
        "weight_class": _division_name(division),
        "confirmation": _clean(bout.get("confirmation")),
        "sources": sources[:MAX_SOURCES],
        "sources_total": len(sources),
        "url": _clean(bout.get("url")),
        "event_id": bout.get("event_id"),
    }


def _normalize_search_result(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = _clean(raw.get("name"))
    if not name:
        return None
    slug = _clean(raw.get("slug"))
    division = _clean(raw.get("division"))
    profile_url = _clean(raw.get("url")) or (f"{BOXERBOOK_SITE}/boxers/{slug}" if slug else None)
    return {
        "id": raw.get("id"),
        "slug": slug,
        "name": name,
        "nickname": None,
        "record": _clean(raw.get("record")),
        "record_detail": None,
        "division": division,
        "weight_class": _division_name(division),
        "country": _clean(raw.get("country")),
        "stance": None,
        "height": None,
        "reach": None,
        "profile_url": profile_url,
    }


def _normalize_record(raw: Any) -> tuple[str | None, dict[str, Any] | None]:
    if not isinstance(raw, dict):
        return None, None
    wins = _int_or_none(raw.get("w"))
    losses = _int_or_none(raw.get("l"))
    draws = _int_or_none(raw.get("d"))
    if wins is None or losses is None or draws is None:
        return None, None
    detail: dict[str, Any] = {"w": wins, "l": losses, "d": draws}
    ko = _int_or_none(raw.get("ko"))
    if ko is not None:
        detail["ko"] = ko
    return f"{wins}-{losses}-{draws}", detail


def _normalize_boxer_card(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise BoxingError("Boxerbook boxer: unexpected response shape.", reason="bad_upstream_response")
    name = _clean(raw.get("name"))
    if not name:
        raise BoxingError("Boxerbook boxer: response has no name.", reason="bad_upstream_response")
    record_str, record_detail = _normalize_record(raw.get("record"))
    division = _clean(raw.get("division"))
    height_cm = _num_or_none(raw.get("height_cm"))
    reach_cm = _num_or_none(raw.get("reach_cm"))
    slug = _clean(raw.get("slug"))
    next_fight = None
    raw_next = raw.get("next_fight")
    if isinstance(raw_next, dict):
        opponent = raw_next.get("opponent") if isinstance(raw_next.get("opponent"), dict) else {}
        next_fight = {
            "bout_id": raw_next.get("bout_id"),
            "date": _date_only(raw_next.get("date")),
            "start_utc": _clean(raw_next.get("start_utc")),
            "opponent": _clean(opponent.get("name")),
            "url": _clean(raw_next.get("url")),
        }
    last_result = None
    raw_last = raw.get("last_result")
    if isinstance(raw_last, dict):
        opponent = raw_last.get("opponent") if isinstance(raw_last.get("opponent"), dict) else {}
        last_result = {
            "bout_id": raw_last.get("bout_id"),
            "date": _date_only(raw_last.get("date")),
            "opponent": _clean(opponent.get("name")),
            "result": _clean(raw_last.get("result")),
            "method": _clean(raw_last.get("method")),
            "round": _int_or_none(raw_last.get("round")),
            "url": _clean(raw_last.get("url")),
        }
    rating = None
    raw_rating = raw.get("rating")
    if isinstance(raw_rating, dict):
        rating = {
            "mu": _num_or_none(raw_rating.get("mu")),
            "rd": _num_or_none(raw_rating.get("rd")),
            "division_rank": _int_or_none(raw_rating.get("division_rank")),
            "confidence": _num_or_none(raw_rating.get("confidence")),
        }
    return {
        "id": raw.get("id"),
        "slug": slug,
        "name": name,
        "nickname": _clean(raw.get("nickname")),
        "record": record_str,
        "record_detail": record_detail,
        "record_source": _clean(raw.get("record_source")),
        "bouts_without_result": _int_or_none(raw.get("bouts_without_result")),
        "division": division,
        "weight_class": _division_name(division),
        "country": _clean(raw.get("country")),
        "sex": _clean(raw.get("sex")),
        "stance": _clean(raw.get("stance")),
        "height_cm": height_cm,
        "reach_cm": reach_cm,
        "height": _cm(height_cm),
        "reach": _cm(reach_cm),
        "birth_date": _date_only(raw.get("birth_date")),
        "profile_url": _clean(raw.get("url")) or (f"{BOXERBOOK_SITE}/boxers/{slug}" if slug else None),
        "next_fight": next_fight,
        "last_result": last_result,
        "rating": rating,
        "attribution": raw.get("attribution") if isinstance(raw.get("attribution"), dict) else dict(DEFAULT_ATTRIBUTION),
        "as_of": _clean(raw.get("as_of")),
    }


class BoxingStore:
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

    # -- settings and key -----------------------------------------------------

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

    def _resolve_key(self) -> tuple[str, str | None]:
        setting = str(self._setting("boxerbook_api_key") or "").strip()
        if setting:
            return setting, "settings"
        secrets = getattr(self._services, "secrets", None)
        for name in ENV_NAMES:
            value = None
            if secrets is not None:
                try:
                    value = secrets.get(name)
                except Exception:  # noqa: BLE001 - undeclared/unavailable secret store
                    value = None
            if not value:
                value = os.environ.get(name)
            text = str(value or "").strip()
            if text:
                return text, "env"
        return "", None

    def _require_key(self, purpose: str) -> tuple[str, str]:
        key, source = self._resolve_key()
        if not key or source is None:
            raise BoxingError(
                f"{purpose} needs a Boxerbook API key. Get a free key at {BOXERBOOK_ACCOUNT} "
                "(personal, non-commercial and testing use), then set the boxerbook_api_key plugin "
                f"setting or BOXERBOOK_API_KEY in the profile .env. Keyless boxing_boxer with a "
                "name query still returns basic search fields.",
                reason="key_required",
            )
        return key, source

    # -- HTTP -----------------------------------------------------------------

    def _map_http_error(self, exc: BaseException, *, context: str, key: str = "") -> BoxingError:
        code = _int_or_none(getattr(exc, "code", 0)) or 0
        title, detail, limit = _http_error_detail(exc)
        detail = _redact(detail, key)
        title = _redact(title, key)
        if code == 401:
            if key:
                reason = "auth_failed"
                message = f"{context}: Boxerbook rejected the API key (HTTP 401)."
            else:
                reason = "key_required"
                message = f"{context}: Boxerbook requires an API key for this lookup (HTTP 401)."
            if limit:
                message += f" limit={limit}."
        elif code == 403:
            reason = "forbidden"
            message = f"{context}: Boxerbook refused access (HTTP 403)."
            if limit:
                message += f" limit={limit}."
        elif code == 429:
            reason = "rate_limited"
            message = f"{context}: Boxerbook rate limit reached (HTTP 429)."
            if limit:
                message += f" limit={limit}."
            retry = _retry_after(exc)
            if retry is not None:
                message += f" Retry-After: {retry} seconds."
            message += (
                " Keyless access is 60 requests/minute and 50/day (UTC) per IP; a configured key has "
                "higher limits."
            )
        elif code == 404:
            reason = "not_found"
            message = f"{context}: not found (HTTP 404)."
        elif code == 400:
            reason = "bad_request"
            message = f"{context}: Boxerbook rejected the parameters (HTTP 400)."
        elif code >= 500:
            reason = "upstream_error"
            message = f"{context}: Boxerbook upstream error (HTTP {code})."
        elif code:
            reason = "http"
            message = f"{context}: HTTP {code}."
        else:
            reason = "network"
            message = f"{context}: network error."
        extras: list[str] = []
        if title:
            extras.append(title)
        if detail and detail != title:
            extras.append(detail)
        if extras:
            message += " " + " ".join(extras)
        return BoxingError(message, reason=reason, status=code or None)

    def _fetch_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        context: str,
        key: str = "",
    ) -> tuple[Any, str]:
        full_url = _with_params(f"{BOXERBOOK_BASE}{path}", params)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if self._fetcher is not None:
            try:
                payload = self._fetcher(full_url, headers)
            except BoxingError:
                raise
            except urllib.error.HTTPError as exc:
                raise self._map_http_error(exc, context=context, key=key) from None
            except Exception as exc:  # noqa: BLE001 - normalize transport failures
                raise BoxingError(
                    f"{context}: network error ({type(exc).__name__}).", reason="network"
                ) from None
        else:
            request = urllib.request.Request(full_url, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                    raw = response.read(MAX_BODY_BYTES + 1)
            except urllib.error.HTTPError as exc:
                raise self._map_http_error(exc, context=context, key=key) from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                reason_text = getattr(exc, "reason", None) or exc
                raise BoxingError(
                    f"{context}: network error ({type(exc).__name__}: {_short(str(reason_text), 120)}).",
                    reason="network",
                ) from None
            if len(raw) > MAX_BODY_BYTES:
                raise BoxingError(f"{context}: response exceeded {MAX_BODY_BYTES} bytes.", reason="too_large")
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise BoxingError(
                    f"{context}: Boxerbook returned invalid JSON.", reason="bad_upstream_response"
                ) from None
        if not isinstance(payload, dict):
            raise BoxingError(
                f"{context}: unexpected response shape (expected a JSON object).",
                reason="bad_upstream_response",
            )
        return payload, full_url

    # -- validation -----------------------------------------------------------

    def _validate_limit(self, value: Any) -> int:
        if value is None:
            return DEFAULT_LIMIT
        if isinstance(value, bool):
            raise BoxingError(f"limit must be an integer between 1 and {MAX_LIMIT}.", reason="invalid_limit")
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise BoxingError(f"limit must be an integer between 1 and {MAX_LIMIT}.", reason="invalid_limit")
        if number < 1 or number > MAX_LIMIT:
            raise BoxingError(f"limit must be between 1 and {MAX_LIMIT}.", reason="invalid_limit")
        return number

    def _validate_when(self, value: Any) -> str:
        text = str(value or "").strip().lower()
        if text in WHEN_VALUES:
            return text
        raise BoxingError(f"when must be one of: {', '.join(WHEN_VALUES)}.", reason="invalid_when")

    def _validate_country(self, value: Any) -> str | None:
        text = _clean(value)
        if text is None:
            return None
        if not COUNTRY_RE.fullmatch(text):
            raise BoxingError("country must be a 2-letter ISO 3166-1 alpha-2 code (e.g. US, GB).", reason="invalid_country")
        return text.upper()

    def _validate_division(self, value: Any) -> str | None:
        text = _clean(value)
        if text is None:
            return None
        lowered = text.lower()
        if not DIVISION_RE.fullmatch(lowered):
            raise BoxingError(
                "division must be a Boxerbook division code (lowercase letters, digits, underscore; e.g. hea, wel, w_fea).",
                reason="invalid_division",
            )
        return lowered

    def _validate_days(self, value: Any) -> int:
        if isinstance(value, bool):
            raise BoxingError(f"days must be an integer between {MIN_DAYS} and {MAX_DAYS}.", reason="invalid_days")
        try:
            number = int(value) if value is not None else DEFAULT_DAYS
        except (TypeError, ValueError):
            raise BoxingError(f"days must be an integer between {MIN_DAYS} and {MAX_DAYS}.", reason="invalid_days")
        if number < MIN_DAYS or number > MAX_DAYS:
            raise BoxingError(f"days must be between {MIN_DAYS} and {MAX_DAYS}.", reason="invalid_days")
        return number

    def _validate_query(self, value: Any) -> str:
        text = _clean(value)
        if text is None or len(text) < MIN_QUERY_CHARS:
            raise BoxingError(
                f"query must be {MIN_QUERY_CHARS}-{MAX_QUERY_CHARS} characters of a boxer's name.",
                reason="invalid_query",
            )
        if len(text) > MAX_QUERY_CHARS:
            raise BoxingError(f"query must be {MAX_QUERY_CHARS} characters or fewer.", reason="invalid_query")
        return text

    def _validate_id(self, value: Any) -> str:
        text = _clean(value)
        if text is None or not ID_RE.fullmatch(text):
            raise BoxingError(
                "id must be a Boxerbook numeric id or slug (letters, digits, hyphens or underscores).",
                reason="invalid_id",
            )
        return text

    # -- tools ----------------------------------------------------------------

    def schedule(
        self,
        when: Any = DEFAULT_WHEN,
        *,
        country: Any = None,
        division: Any = None,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        when_value = self._validate_when(when)
        country_value = self._validate_country(country)
        division_value = self._validate_division(division)
        limit_num = self._validate_limit(limit)
        params: dict[str, Any] = {"when": when_value}
        if country_value:
            params["country"] = country_value
        if division_value:
            params["division"] = division_value
        payload, url = self._fetch_json("/schedule", params, context="Boxerbook schedule")
        raw_events = payload.get("events")
        if not isinstance(raw_events, list):
            raise BoxingError(
                "Boxerbook schedule: unexpected response shape (expected an events list).",
                reason="bad_upstream_response",
            )
        bouts: list[dict[str, Any]] = []
        for event in raw_events:
            if not isinstance(event, dict):
                continue
            event_bouts = event.get("bouts")
            if not isinstance(event_bouts, list):
                continue
            for bout in event_bouts:
                item = _normalize_schedule_bout(event, bout)
                if item:
                    bouts.append(item)
        total = len(bouts)
        shown = bouts[:limit_num]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "Boxerbook",
            "base_url": BOXERBOOK_BASE,
            "when": payload.get("when") or when_value,
            "from": _clean(payload.get("from")),
            "to": _clean(payload.get("to")),
            "country": _clean(payload.get("country")),
            "division": _clean(payload.get("division")),
            "truncated": bool(payload.get("truncated")),
            "limit": limit_num,
            "count": len(shown),
            "total_bouts": total,
            "events_total": len([event for event in raw_events if isinstance(event, dict)]),
            "bouts": shown,
            "source_url": url,
            "attribution": payload.get("attribution") if isinstance(payload.get("attribution"), dict) else dict(DEFAULT_ATTRIBUTION),
            "as_of": _clean(payload.get("as_of")),
            "note": (
                "Upcoming boxing cards from Boxerbook /v1/schedule (when is today, tonight, weekend or 30d; "
                "start_utc is UTC, date is the local card date). Broadcasters and times can change; "
                "truncated=true means the 400-bout underlying cap may have dropped bouts — narrow with "
                "country or division."
            ),
            "caveats": list(CAVEATS),
        }

    def results(
        self,
        days: Any = DEFAULT_DAYS,
        *,
        country: Any = None,
        division: Any = None,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        days_num = self._validate_days(days)
        country_value = self._validate_country(country)
        division_value = self._validate_division(division)
        limit_num = self._validate_limit(limit)
        params: dict[str, Any] = {"days": days_num}
        if country_value:
            params["country"] = country_value
        if division_value:
            params["division"] = division_value
        payload, url = self._fetch_json("/results", params, context="Boxerbook results")
        raw_bouts = payload.get("bouts")
        if not isinstance(raw_bouts, list):
            raise BoxingError(
                "Boxerbook results: unexpected response shape (expected a bouts list).",
                reason="bad_upstream_response",
            )
        items: list[dict[str, Any]] = []
        for bout in raw_bouts:
            item = _normalize_result_bout(bout)
            if item:
                items.append(item)
        total = len(items)
        shown = items[:limit_num]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "Boxerbook",
            "base_url": BOXERBOOK_BASE,
            "days": _int_or_none(payload.get("days")) or days_num,
            "from": _clean(payload.get("from")),
            "to": _clean(payload.get("to")),
            "country": _clean(payload.get("country")),
            "division": _clean(payload.get("division")),
            "truncated": bool(payload.get("truncated")),
            "limit": limit_num,
            "count": len(shown),
            "total_results": total,
            "bouts": shown,
            "source_url": url,
            "attribution": payload.get("attribution") if isinstance(payload.get("attribution"), dict) else dict(DEFAULT_ATTRIBUTION),
            "as_of": _clean(payload.get("as_of")),
            "note": (
                "Completed bouts from Boxerbook /v1/results (days=1..14 UTC calendar days ending today). "
                "Each result includes its sources (first 5 shown, sources_total counts all) and Boxerbook's "
                "confirmation status (e.g. single_source vs reciprocal); results can be corrected later. "
                "truncated=true means the 400-bout cap may have dropped bouts — narrow with days, country or division."
            ),
            "caveats": list(CAVEATS),
        }

    def boxer(
        self,
        *,
        query: Any = None,
        id: Any = None,
        limit: Any = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        limit_num = self._validate_limit(limit)
        has_query = _clean(query) is not None
        has_id = _clean(id) is not None
        if not has_query and not has_id:
            raise BoxingError("Provide query (boxer name search) or id (Boxerbook id or slug).", reason="invalid_arguments")
        if has_query and has_id:
            raise BoxingError("Provide either query or id, not both.", reason="invalid_arguments")
        key, key_source = self._resolve_key()
        if has_id:
            ident = self._validate_id(id)
            if not key:
                raise BoxingError(
                    "Boxerbook lookup of one boxer by id/slug needs an API key (GET /v1/boxers/{id} "
                    "returns HTTP 401 limit nokey without one). Get a free key at "
                    f"{BOXERBOOK_ACCOUNT}, then set the boxerbook_api_key plugin setting or "
                    "BOXERBOOK_API_KEY in the profile .env — or pass a name as `query` to use the "
                    "keyless search (basic name, record, division and country only).",
                    reason="key_required",
                )
            payload, url = self._fetch_json(
                f"/boxers/{urllib.parse.quote(ident, safe='')}",
                None,
                context="Boxerbook boxer",
                key=key,
            )
            card = _normalize_boxer_card(payload)
            return {
                "ok": True,
                "fetched_at": iso_utc(self._clock()),
                "source": "Boxerbook",
                "base_url": BOXERBOOK_BASE,
                "query": None,
                "id": ident,
                "key_configured": True,
                "key_source": key_source,
                "detail_limited": False,
                "matched_by": "id",
                "count": 1,
                "boxer": card,
                "candidates": [],
                "source_url": url,
                "note": "Boxer card from Boxerbook GET /v1/boxers/{id} using your API key (sent only as an Authorization header and redacted from errors).",
                "caveats": list(CAVEATS),
            }
        query_text = self._validate_query(query)
        payload, search_url = self._fetch_json(
            "/boxers/search", {"q": query_text}, context="Boxerbook boxer search"
        )
        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raise BoxingError(
                "Boxerbook boxer search: unexpected response shape (expected a results list).",
                reason="bad_upstream_response",
            )
        candidates = [
            item for item in (_normalize_search_result(raw) for raw in raw_results if isinstance(raw, dict)) if item
        ]
        if not candidates:
            raise BoxingError(
                f"No boxer matched '{query_text}' in Boxerbook search.", reason="not_found"
            )
        needle = query_text.casefold()
        exact = [item for item in candidates if item["name"].casefold() == needle]
        if exact:
            best = exact[0]
            matched_by = "exact_name"
        else:
            prefix = [item for item in candidates if item["name"].casefold().startswith(needle)]
            best = prefix[0] if prefix else candidates[0]
            matched_by = "name_prefix" if prefix else "first_search_result"
        if key:
            best_id = best.get("id")
            if best_id is None:
                raise BoxingError(
                    "Boxerbook boxer search: matched result has no id.", reason="bad_upstream_response"
                )
            card_payload, card_url = self._fetch_json(
                f"/boxers/{best_id}", None, context="Boxerbook boxer", key=key
            )
            card = _normalize_boxer_card(card_payload)
            return {
                "ok": True,
                "fetched_at": iso_utc(self._clock()),
                "source": "Boxerbook",
                "base_url": BOXERBOOK_BASE,
                "query": query_text,
                "id": None,
                "key_configured": True,
                "key_source": key_source,
                "detail_limited": False,
                "matched_by": matched_by,
                "count": len(candidates),
                "boxer": card,
                "candidates": candidates[:limit_num],
                "source_urls": [search_url, card_url],
                "note": "Boxer card fetched with your Boxerbook API key after a keyless name search; details are from GET /v1/boxers/{id}.",
                "caveats": list(CAVEATS),
            }
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "Boxerbook",
            "base_url": BOXERBOOK_BASE,
            "query": query_text,
            "id": None,
            "key_configured": False,
            "key_source": None,
            "detail_limited": True,
            "matched_by": matched_by,
            "count": len(candidates),
            "boxer": best,
            "candidates": candidates[:limit_num],
            "source_url": search_url,
            "note": (
                "No Boxerbook API key configured: keyless /v1/boxers/search returns basic fields (name, "
                "record, division, country, profile_url only); nickname, stance, height and reach need "
                "GET /v1/boxers/{id}, which requires a free API key — set boxerbook_api_key or "
                f"BOXERBOOK_API_KEY (free key: {BOXERBOOK_ACCOUNT})."
            ),
            "caveats": list(CAVEATS),
        }

    def status(self) -> dict[str, Any]:
        key, source = self._resolve_key()
        configured = bool(key)
        return {
            "ok": True,
            "plugin": "boxing-desk",
            "version": VERSION,
            "checked_at": iso_utc(self._clock()),
            "source": "Boxerbook API (boxerbook.com/v1)",
            "verified": True,
            "verified_at": VERIFIED_AT,
            "base_url": BOXERBOOK_BASE,
            "host": BOXERBOOK_HOST,
            "docs": {
                "developers": BOXERBOOK_DOCS,
                "boxing_api": BOXERBOOK_AI_DOCS,
                "openapi": BOXERBOOK_OPENAPI,
                "terms": BOXERBOOK_TERMS,
            },
            "auth": {
                "key_configured": configured,
                "source": source,
                "setting": "boxerbook_api_key",
                "env_names": list(ENV_NAMES),
                "key_header": "Authorization: Bearer <key> (X-Api-Key also accepted by Boxerbook)",
                "key_optional_for": [
                    "/v1/schedule",
                    "/v1/results",
                    "/v1/boxers/search",
                    "/v1/status",
                    "/v1/rankings/{division}",
                ],
                "key_required_for": [
                    "/v1/boxers/{id}",
                    "/v1/boxers/{id}/bouts",
                    "/v1/bouts/{id}",
                    "/v1/events/{id}",
                    "/v1/bouts/{id}/model-data",
                ],
                "free_key_url": BOXERBOOK_ACCOUNT,
                "pricing_url": BOXERBOOK_PRICING,
                "keyless_behavior": (
                    "boxing_schedule, boxing_results, boxing_status and boxing_boxer with a name query work "
                    "without a key; boxing_boxer with id/slug (and the full boxer card fields) requires a "
                    "key and returns ToolError reason key_required. Keys are sent only in the Authorization "
                    "header and redacted from errors."
                ),
            },
            "rate_limits": {
                "keyless": (
                    "60 requests per minute and 50 requests per day (UTC) per IP for schedule, results, "
                    "rankings and search (Boxerbook API description and OpenAPI, checked 2027-01-02). "
                    "Shared by all users behind the same IP."
                ),
                "lists": (
                    "At most 50 rows per list and 1,000 rows deep; the schedule/results underlying window is "
                    "capped at 400 bouts and sets truncated=true when bouts may have been dropped."
                ),
                "keyed": (
                    "A free key is for personal, non-commercial and testing use; apps and websites need a "
                    "paid plan (the live 401 body on 2027-01-02 quoted an App plan at $19/month, 10,000 "
                    f"requests a day, 3-day trial — see {BOXERBOOK_PRICING})."
                ),
                "behavior": (
                    "HTTP 429 becomes ToolError reason rate_limited (with Retry-After when present) and the "
                    "plugin never retries or sleeps. HTTP 401 without a key becomes key_required; with a key "
                    "it becomes auth_failed."
                ),
            },
            "endpoints": {
                "verified_keyless": [
                    "GET /v1/status -> 200",
                    "GET /v1/schedule?when=weekend -> 200; ?when=30d -> 200 (15 events)",
                    "GET /v1/results?days=2 -> 200 (0 bouts); ?days=14 -> 200 (69 bouts)",
                    "GET /v1/boxers/search?q=inoue -> 200 (7 results)",
                    "GET /v1/rankings/hea -> 200",
                    "GET /v1/openapi.json -> 200 (OpenAPI 3.1.0)",
                ],
                "verified_key_required": [
                    "GET /v1/boxers/1218 without a key -> HTTP 401 application/problem+json, title 'API key required', limit 'nokey' (2027-01-02)",
                ],
                "documented_not_live_tested_with_key": [
                    "GET /v1/boxers/{id} success response",
                    "GET /v1/boxers/{id}/bouts",
                    "GET /v1/bouts/{id}",
                    "GET /v1/events/{id}",
                    "GET /v1/bouts/{id}/model-data",
                ],
            },
            "limits": {
                "schedule": {
                    "when": list(WHEN_VALUES),
                    "when_default": DEFAULT_WHEN,
                    "limit_default": DEFAULT_LIMIT,
                    "limit_max": MAX_LIMIT,
                    "country": "ISO 3166-1 alpha-2 (e.g. US, GB)",
                    "division_examples": ["hea", "wel", "w_fea"],
                },
                "results": {
                    "days_min": MIN_DAYS,
                    "days_max": MAX_DAYS,
                    "days_default": DEFAULT_DAYS,
                    "limit_default": DEFAULT_LIMIT,
                    "limit_max": MAX_LIMIT,
                },
                "boxer": {
                    "query_min_chars": MIN_QUERY_CHARS,
                    "query_max_chars": MAX_QUERY_CHARS,
                    "limit_default": DEFAULT_LIMIT,
                    "limit_max": MAX_LIMIT,
                },
                "no_arbitrary_date_range": (
                    "Boxerbook schedule only supports when=today|tonight|weekend|30d and results only "
                    "days=1..14 (UTC calendar days ending today); arbitrary date ranges are not supported."
                ),
            },
            "coverage": {
                "sport": "professional boxing worldwide, men and women",
                "schedule": "upcoming cards with UTC start times (start_utc), local card date, venue, city, country, broadcaster and per-bout title/division/rounds/main_event",
                "results": "completed bouts of the last N UTC calendar days with winner, method/round/time, confirmation status and sources",
                "boxer": "keyless name search; full boxer card (nickname, stance, height, reach, rating, next fight, last result) via keyed /v1/boxers/{id}",
                "news": "no boxing_news tool: Boxerbook has no news endpoint and no keyless boxing news feed was verified",
            },
            "division_names": {
                "note": "Convenience mapping of Boxerbook division codes to weight-class names; the division code is authoritative. Boxerbook does not publish the full code list in its OpenAPI; only some codes were observed live.",
                "map": dict(DIVISION_NAMES),
                "unknown_codes": "returned unchanged in `division` with weight_class=null",
            },
            "verification": list(VERIFICATION),
            "unverified": list(UNVERIFIED),
            "timeout_seconds": self._timeout(),
            "settings": {
                "boxerbook_api_key": "configured" if configured else "",
                "request_timeout_seconds": self._timeout(),
            },
            "caveats": list(CAVEATS),
            "notes": [
                "No network request is made by boxing_status; boxing_schedule, boxing_results and boxing_boxer fetch live from https://boxerbook.com/v1 only.",
                "Read-only HTTPS GET with stdlib urllib, timeout, urlencode and a descriptive User-Agent; tool arguments never carry URLs.",
                "The API key comes from the boxerbook_api_key setting first, then the profile environment/secrets store (BOXERBOOK_API_KEY), and is sent only as an Authorization: Bearer header; it is redacted from every error message.",
                "No cache, database, telemetry, subprocesses, retries or background polling. Nothing here is betting advice.",
            ],
        }
