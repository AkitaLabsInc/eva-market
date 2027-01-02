"""OpenParliament.ca, UK Hansard and OpenStates v3 store for parliament-desk.

Sources verified live on 2027-01-02:
- OpenParliament.ca (keyless, JSON via ``?format=json``; ``API-Version: v1`` header
  supported; list endpoints: /politicians/, /bills/, /debates/, /votes/, /speeches/;
  bill detail: /bills/{session}/{number}/; HTTP 429 under bursts).
- UK Hansard API (keyless, JSON via ``.json`` suffix; /search/debates.json,
  /search/divisions.json, /search/members.json and /debates/debate/{id}.json verified;
  response shapes are PascalCase Results arrays).
- OpenStates v3 (requires a free API key; keyless probe returns HTTP 403 "Must provide
  API Key as ?apikey or X-API-KEY"; request/response schema read from
  https://v3.openstates.org/openapi.json — authenticated bill search was not exercised
  from this host).

Production HTTP uses ``urllib_fetch`` only (fixed HTTPS bases, timeout, 4 MB body cap,
no redirects). Tests inject a fake fetcher or monkeypatch ``urllib_fetch``.
"""

from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Mapping

USER_AGENT = (
    "EvaParliamentDesk/0.1 (+https://github.com/AkitaLabsInc/eva-market; "
    "Akita Labs; contact@example.invalid)"
)
OPENPARLIAMENT_BASE = "https://api.openparliament.ca"
OPENPARLIAMENT_SITE = "https://openparliament.ca"
HANSARD_BASE = "https://hansard-api.parliament.uk"
OPENSTATES_BASE = "https://v3.openstates.org"

DEFAULT_TIMEOUT = 20.0
MAX_BODY_BYTES = 4 * 1024 * 1024
DEFAULT_LIMIT = 10
MAX_LIMIT = 25
MAX_VOTES_LIMIT = 20
MAX_QUERY_LEN = 120
EXCERPT_CHARS = 240
BILL_WINDOW_DAYS = 730
BILL_SCAN_LIMIT = 500
POLITICIANS_SCAN_LIMIT = 500
MAX_SITTINGS_SCAN = 5
MAX_SPEECHES_PER_SITTING = 100
MAX_VOTES_SCAN = 200
MIN_EXCERPT_CHARS = 20  # shorter remarks (e.g. "Hear, hear!") are treated as interjections and skipped

_SESSION_RE = re.compile(r"^[0-9]{1,3}-[0-9]{1,2}$")
_BILL_NUMBER_RE = re.compile(r"^[A-Za-z0-9-]{1,16}$")
_HANSARD_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_JURISDICTION_RE = re.compile(r"^[a-z]{2}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_TAG_RE = re.compile(r"<[^>]+>")
_JSONP_RE = re.compile(r"^\s*[A-Za-z_$][\w$]*\.[A-Za-z_$][\w$]*\((.*)\)\s*;?\s*$", flags=re.S)

_OPENSTATES_KEY_NAMES = ("openstates_api_key", "OPENSTATES_API_KEY")


class StoreError(RuntimeError):
    """An expected failure surfaced to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "unavailable", status: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def urllib_fetch(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int, dict[str, str], bytes]:
    """Fetch one fixed HTTPS URL. Raises StoreError on any network/HTTP failure."""
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
    except ValueError:
        raise StoreError("invalid request URL", reason="invalid_url") from None
    if parsed.scheme != "https" or parsed.username or parsed.password or port not in (None, 443):
        raise StoreError("refused a non-HTTPS or credentialed URL", reason="invalid_url")
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json, */*;q=0.5"}
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=float(timeout)) as response:
            data = response.read(MAX_BODY_BYTES + 1)
            if len(data) > MAX_BODY_BYTES:
                raise StoreError(
                    "upstream response exceeded the size limit; narrow the query or limit",
                    reason="too_large",
                )
            resp_headers = {str(k).lower(): str(v) for k, v in response.headers.items()}
            return int(response.status), resp_headers, data
    except urllib.error.HTTPError as exc:
        reason = {
            400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
            422: "bad_request", 429: "rate_limit",
        }.get(exc.code, "upstream")
        raise StoreError(f"upstream returned HTTP {exc.code}", reason=reason, status=exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise StoreError(f"network request failed: {type(exc).__name__}", reason="network") from None


# ── helpers ────────────────────────────────────────────────────────────────────


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    number = _int_or_none(value)
    return default if number is None else max(low, min(number, high))


def _clip(value: Any, limit: int = 300) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _text(value: Any, limit: int = 400) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _localized(value: Any) -> str:
    """Pick the English string from an OpenParliament localized value."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        for key in ("en", "fr"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item
        for item in value.values():
            if isinstance(item, str) and item.strip():
                return item
    return ""


def _strip_html(value: Any) -> str:
    text = _localized(value) if isinstance(value, Mapping) else str(value or "")
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = _TAG_RE.sub(" ", text)
    return " ".join(text.split())


def _clean_query(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > MAX_QUERY_LEN:
        raise StoreError(f"query is too long (max {MAX_QUERY_LEN} characters)", reason="invalid_arguments")
    if _CONTROL_RE.search(text):
        raise StoreError("query contains control characters", reason="invalid_arguments")
    return text


def _country(value: Any) -> str:
    code = str(value or "").strip().lower()
    if code not in ("ca", "uk", "us"):
        raise StoreError("country must be one of: ca, uk, us", reason="invalid_arguments")
    return code


def _uk_house(value: Any, default: str = "Commons") -> str:
    if value is None or not str(value).strip():
        return default
    text = str(value).strip().casefold()
    if text == "commons":
        return "Commons"
    if text == "lords":
        return "Lords"
    raise StoreError("house must be 'Commons' or 'Lords'", reason="invalid_arguments")


def _safe_hansard_id(value: Any) -> str | None:
    if isinstance(value, str) and _HANSARD_ID_RE.fullmatch(value):
        return value
    return None


def _humanize_slug(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    if not slug:
        return None
    words = [part for part in re.split(r"-+", slug) if part]
    return " ".join(word[:1].upper() + word[1:] for word in words) or None


class ParliamentStore:
    """OpenParliament, UK Hansard and OpenStates v3 client."""

    def __init__(
        self,
        services: Any = None,
        *,
        fetcher: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock or time.time
        self._timeout = self._read_timeout()
        self._openstates_key, self._openstates_source = self._read_openstates_key()

    # ── settings & credentials ────────────────────────────────────────────────

    def _setting(self, key: str, default: Any = None) -> Any:
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key)
        except Exception:  # noqa: BLE001
            return default
        return default if value is None else value

    def _read_timeout(self) -> float:
        raw = self._setting("timeout_seconds", DEFAULT_TIMEOUT)
        if isinstance(raw, bool):
            return DEFAULT_TIMEOUT
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT
        if value != value:
            return DEFAULT_TIMEOUT
        return max(1.0, min(value, 60.0))

    def _read_openstates_key(self) -> tuple[str | None, str | None]:
        """Read the optional OpenStates key from settings, env or secrets (never logged)."""
        candidates: list[tuple[str, Any]] = [
            ("settings", lambda: self._setting("openstates_api_key", "")),
            ("env", lambda: os.environ.get("OPENSTATES_API_KEY", "")),
        ]
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            candidates.append(("secrets", lambda: secrets.get("OPENSTATES_API_KEY")))
        for source, getter in candidates:
            try:
                value = getter()
            except Exception:  # noqa: BLE001
                continue
            if isinstance(value, str) and value.strip():
                return value.strip(), source
        return None, None

    # ── transport ──────────────────────────────────────────────────────────────

    def _request(self, url: str, headers: Mapping[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
        fetch = self._fetcher or urllib_fetch
        try:
            result = fetch(url, method="GET", headers=dict(headers or {}), body=None, timeout=self._timeout)
        except StoreError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise StoreError(f"network request failed: {type(exc).__name__}", reason="network") from None
        try:
            status, resp_headers, raw = result
        except (TypeError, ValueError):
            raise StoreError("fetcher returned an invalid response", reason="bad_response") from None
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            raise StoreError("fetcher returned an invalid body", reason="bad_response")
        return int(status), dict(resp_headers or {}), bytes(raw)

    def _get_json(self, url: str, headers: Mapping[str, str] | None = None) -> Any:
        status, _headers, raw = self._request(url, headers=headers)
        if status >= 300:
            reason = {
                400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
                422: "bad_request", 429: "rate_limit",
            }.get(status, "upstream")
            raise StoreError(f"upstream returned HTTP {status}", reason=reason, status=status)
        if len(raw) > MAX_BODY_BYTES:
            raise StoreError(
                "upstream response exceeded the size limit; narrow the query or limit",
                reason="too_large",
            )
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise StoreError("upstream returned invalid JSON", reason="bad_response") from None

    def _now_iso(self) -> str:
        return datetime.fromtimestamp(float(self._clock()), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _bill_cutoff(self) -> str:
        when = datetime.fromtimestamp(float(self._clock()), tz=UTC) - timedelta(days=BILL_WINDOW_DAYS)
        return when.strftime("%Y-%m-%d")

    # ── status ─────────────────────────────────────────────────────────────────

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "parliament-desk",
            "version": "0.1.0",
            "sources": {
                "openparliament": {
                    "base_url": OPENPARLIAMENT_BASE,
                    "verified": True,
                    "key_required": False,
                    "coverage": "Canadian federal politics: MPs, bills, debates/speeches, votes",
                    "note": (
                        "Verified live 2027-01-02 (keyless): /politicians/, /bills/, /debates/, /votes/ "
                        "and /speeches/ returned JSON with format=json; API-Version: v1 is accepted. "
                        "The docs warn that bursts get HTTP 429; requests are sequential and capped."
                    ),
                },
                "hansard": {
                    "base_url": HANSARD_BASE,
                    "verified": True,
                    "key_required": False,
                    "coverage": "UK Parliament: Commons/Lords debates, divisions (votes), members; bills not covered",
                    "note": (
                        "Verified live 2027-01-02 (keyless): /search/debates.json, /search/divisions.json, "
                        "/search/members.json and /debates/debate/{id}.json returned JSON. Bills are not "
                        "part of the Hansard API (bills.parliament.uk is link-only)."
                    ),
                },
                "openstates": {
                    "base_url": OPENSTATES_BASE,
                    "verified": False,
                    "key_required": True,
                    "configured": bool(self._openstates_key),
                    "key_source": self._openstates_source,
                    "coverage": "US state legislature bills (optional, needs a free API key)",
                    "note": (
                        "Keyless probe returned HTTP 403 ('Must provide API Key as ?apikey or X-API-KEY'). "
                        "Request parameters and response fields were read from the live "
                        "https://v3.openstates.org/openapi.json; authenticated searches were not "
                        "exercised from this host. The key is sent in the X-API-Key header and redacted "
                        "from status/errors."
                    ),
                },
            },
            "coverage": {
                "ca": {"members": True, "bills": True, "debates": True, "votes": True},
                "uk": {
                    "members": True, "bills": False, "debates": True, "votes": True,
                    "note": "UK bills are not covered by the Hansard API; bills.parliament.uk is link-only.",
                },
                "us": {
                    "members": False,
                    "bills": "openstates (API key required)",
                    "debates": False,
                    "votes": False,
                },
            },
            "tools": ["parliament_status", "parliament_members", "parliament_bills",
                      "parliament_debates", "parliament_votes"],
            "settings": {
                "timeout_seconds": self._timeout,
                "openstates_configured": bool(self._openstates_key),
                "openstates_key_source": self._openstates_source,
            },
            "limits": {
                "max_limit": MAX_LIMIT,
                "max_votes_limit": MAX_VOTES_LIMIT,
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "notes": [
                "OpenParliament has no keyword search on bills or speeches; query matching is local over a bounded recent window.",
                "OpenParliament /politicians/ lists current MPs; query/riding filtering scans the current list locally.",
                "Hansard search results carry titles/date/house; speaker and excerpt require the debate detail URL.",
                "US support covers OpenStates state bills only and is skipped gracefully when no key is configured.",
            ],
        }

    # ── members ───────────────────────────────────────────────────────────────

    def members(self, country: Any = "ca", query: Any = None, riding: Any = None,
                house: Any = None, limit: Any = None) -> dict[str, Any]:
        code = _country(country)
        lim = _clamp(limit, DEFAULT_LIMIT, 1, MAX_LIMIT)
        if code == "ca":
            return self._members_ca(query, riding, lim)
        if code == "uk":
            return self._members_uk(query, house, lim)
        raise StoreError(
            "Members are only available for country='ca' (OpenParliament) and country='uk' (Hansard).",
            reason="unsupported_country",
        )

    def _norm_member_ca(self, item: Mapping[str, Any]) -> dict[str, Any]:
        party = item.get("current_party") if isinstance(item.get("current_party"), Mapping) else {}
        party_name = _localized(party.get("short_name") or party.get("name")) or None
        riding = item.get("current_riding") if isinstance(item.get("current_riding"), Mapping) else {}
        riding_name = _localized(riding.get("name")) or None
        province = riding.get("province") if isinstance(riding.get("province"), str) else None
        path = item.get("url") if isinstance(item.get("url"), str) else ""
        url = (OPENPARLIAMENT_SITE + path) if path.startswith("/") else (path or None)
        image = item.get("image") if isinstance(item.get("image"), str) else ""
        return {
            "name": _text(item.get("name"), 120),
            "party": _text(party_name, 80) if party_name else None,
            "riding": _text(riding_name, 120) if riding_name else None,
            "province": province,
            "email": None,
            "url": url,
            "image_url": (OPENPARLIAMENT_BASE + image) if image.startswith("/") else (image or None),
            "source": "openparliament",
        }

    def _members_ca(self, query: Any, riding: Any, lim: int) -> dict[str, Any]:
        q = _clean_query(query)
        r = _clean_query(riding)
        filtered = bool(q or r)
        params: dict[str, str] = {
            "format": "json",
            "limit": str(POLITICIANS_SCAN_LIMIT if filtered else lim),
        }
        url = f"{OPENPARLIAMENT_BASE}/politicians/?" + urllib.parse.urlencode(params)
        data = self._get_json(url, headers={"API-Version": "v1"})
        if not isinstance(data, dict) or not isinstance(data.get("objects"), list):
            raise StoreError("OpenParliament returned an unexpected politicians response", reason="bad_response")
        rows = [self._norm_member_ca(item) for item in data["objects"] if isinstance(item, Mapping)]
        scanned = len(rows)
        if q:
            needle = q.casefold()
            rows = [row for row in rows if needle in str(row.get("name") or "").casefold()]
        if r:
            needle = r.casefold()
            rows = [
                row for row in rows
                if needle in (f"{row.get('riding') or ''} {row.get('province') or ''}").casefold()
            ]
        selected = rows[:lim]
        notes = [
            "OpenParliament /politicians/ lists current MPs of the House of Commons (former members are not included).",
        ]
        if filtered:
            notes.append(
                f"query/riding filtering is local over all {scanned} current MPs returned by the list endpoint "
                "(limit=500); it is a case-insensitive substring match."
            )
        if not rows:
            notes.append("No current MPs matched; check the spelling or try a family name only.")
        return {
            "country": "ca",
            "source": "openparliament",
            "query": q,
            "riding": r,
            "count": len(selected),
            "matched": len(rows),
            "truncated": len(rows) > len(selected),
            "members": selected,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    def _norm_member_uk(self, item: Mapping[str, Any]) -> dict[str, Any]:
        member_id = _int_or_none(item.get("MemberId"))
        end_date = item.get("HouseEndDate") if isinstance(item.get("HouseEndDate"), str) else None
        current = not end_date or end_date.startswith("0001")
        return {
            "name": _text(item.get("DisplayAs") or item.get("ListAs"), 120),
            "party": _text(item.get("Party"), 80) or None,
            "riding": _text(item.get("MemberFrom"), 120) or None,
            "province": None,
            "email": None,
            "url": (
                f"{HANSARD_BASE}/search/members.json?queryParameters.memberId={member_id}"
                if member_id is not None else None
            ),
            "house": item.get("House") if isinstance(item.get("House"), str) else None,
            "member_id": member_id,
            "constituency_country": (
                item.get("ConstituencyCountry") if isinstance(item.get("ConstituencyCountry"), str) else None
            ),
            "current": current,
            "house_end_date": end_date,
            "source": "hansard",
        }

    def _members_uk(self, query: Any, house: Any, lim: int) -> dict[str, Any]:
        q = _clean_query(query)
        h = _uk_house(house)
        params: dict[str, str] = {
            "queryParameters.take": str(lim),
            "queryParameters.house": h,
            "queryParameters.includeCurrent": "true",
        }
        if q:
            params["queryParameters.searchTerm"] = q
        url = f"{HANSARD_BASE}/search/members.json?" + urllib.parse.urlencode(params)
        data = self._get_json(url)
        if not isinstance(data, dict) or not isinstance(data.get("Results"), list):
            raise StoreError("Hansard returned an unexpected members response", reason="bad_response")
        searched_former = False
        if q and not data["Results"]:
            # No current member matched: retry including former members so recent ex-MPs are findable.
            params["queryParameters.includeFormer"] = "true"
            url = f"{HANSARD_BASE}/search/members.json?" + urllib.parse.urlencode(params)
            data = self._get_json(url)
            if not isinstance(data, dict) or not isinstance(data.get("Results"), list):
                raise StoreError("Hansard returned an unexpected members response", reason="bad_response")
            searched_former = True
        rows = [self._norm_member_uk(item) for item in data["Results"] if isinstance(item, Mapping)][:lim]
        total = _int_or_none(data.get("TotalResultCount"))
        notes = [
            "Hansard /search/members.json lists current members of the selected house (Commons or Lords).",
            "UK members have no province field; `riding` is the constituency (MemberFrom) and "
            "`constituency_country` is the Hansard country code (E/S/W/NI).",
        ]
        if searched_former:
            notes.append(
                "No current member matched the query; the search was repeated with former members included "
                "(current=false, house_end_date set)."
            )
        if not rows:
            notes.append("No members matched the search term.")
        return {
            "country": "uk",
            "source": "hansard",
            "house": h,
            "query": q,
            "count": len(rows),
            "matched": total if total is not None else len(rows),
            "truncated": bool(total is not None and total > len(rows)),
            "searched_former": searched_former,
            "members": rows,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    # ── bills ─────────────────────────────────────────────────────────────────

    def bills(self, country: Any = "ca", query: Any = None, session: Any = None,
              jurisdiction: Any = None, limit: Any = None) -> dict[str, Any]:
        code = _country(country)
        lim = _clamp(limit, DEFAULT_LIMIT, 1, MAX_LIMIT)
        if code == "ca":
            return self._bills_ca(query, session, lim)
        if code == "us":
            return self._bills_us(query, session, jurisdiction, lim)
        raise StoreError(
            "UK bills are not covered by the Hansard API (it covers debates, divisions and members). "
            "bills.parliament.uk is link-only and not implemented here.",
            reason="unsupported_country",
        )

    def _norm_bill_ca(self, item: Mapping[str, Any]) -> dict[str, Any]:
        session = str(item.get("session") or "").strip()
        number = str(item.get("number") or "").strip()
        path = item.get("url") if isinstance(item.get("url"), str) else ""
        if not path and session and number:
            path = f"/bills/{session}/{number}/"
        return {
            "id": f"{session}/{number}" if session and number else (path.strip("/") or None),
            "country": "ca",
            "number": number or None,
            "title": _text(_localized(item.get("name")), 400),
            "short_title": None,
            "status": None,
            "status_code": None,
            "sponsor": None,
            "sponsor_url": None,
            "introduced": item.get("introduced") if isinstance(item.get("introduced"), str) else None,
            "session": session or None,
            "legisinfo_id": _int_or_none(item.get("legisinfo_id")),
            "url": (OPENPARLIAMENT_SITE + path) if path.startswith("/") else (path or None),
            "source": "openparliament",
        }

    def _bills_ca(self, query: Any, session: Any, lim: int) -> dict[str, Any]:
        q = _clean_query(query)
        sess = _clean_query(session)
        if sess is not None and not _SESSION_RE.fullmatch(sess):
            raise StoreError("session must look like '45-1' (parliament-session)", reason="invalid_arguments")
        params: dict[str, str] = {"format": "json", "limit": str(BILL_SCAN_LIMIT)}
        if sess:
            params["session"] = sess
        else:
            params["introduced__gt"] = self._bill_cutoff()
        url = f"{OPENPARLIAMENT_BASE}/bills/?" + urllib.parse.urlencode(params)
        data = self._get_json(url, headers={"API-Version": "v1"})
        if not isinstance(data, dict) or not isinstance(data.get("objects"), list):
            raise StoreError("OpenParliament returned an unexpected bills response", reason="bad_response")
        rows = [item for item in data["objects"] if isinstance(item, Mapping)]
        scanned = len(rows)
        if q:
            needle = q.casefold()
            def _bill_haystack(item: Mapping[str, Any]) -> str:
                name = item.get("name")
                french = name.get("fr") if isinstance(name, Mapping) else ""
                return " ".join((
                    _localized(name), str(french or ""),
                    str(item.get("number") or ""), str(item.get("session") or ""),
                ))
            rows = [item for item in rows if needle in _bill_haystack(item).casefold()]
        rows.sort(key=lambda item: str(item.get("introduced") or ""), reverse=True)
        selected = rows[:lim]

        bills: list[dict[str, Any]] = []
        detail_failures = 0
        for item in selected:
            bill = self._norm_bill_ca(item)
            bill_session = str(item.get("session") or "").strip()
            number = str(item.get("number") or "").strip()
            if _SESSION_RE.fullmatch(bill_session) and _BILL_NUMBER_RE.fullmatch(number):
                detail_url = (
                    f"{OPENPARLIAMENT_BASE}/bills/{bill_session}/"
                    f"{urllib.parse.quote(number, safe='-')}/?format=json"
                )
                try:
                    detail = self._get_json(detail_url, headers={"API-Version": "v1"})
                except StoreError:
                    detail = None
                    detail_failures += 1
                if isinstance(detail, Mapping):
                    bill["short_title"] = _text(_localized(detail.get("short_title")), 300) or None
                    bill["status"] = _text(_localized(detail.get("status")), 120) or None
                    bill["status_code"] = (
                        detail.get("status_code") if isinstance(detail.get("status_code"), str) else None
                    )
                    if not bill["status"] and bill["status_code"]:
                        bill["status"] = bill["status_code"]
                    sponsor_path = detail.get("sponsor_politician_url")
                    if isinstance(sponsor_path, str) and sponsor_path:
                        bill["sponsor"] = _humanize_slug(sponsor_path)
                        bill["sponsor_url"] = (
                            OPENPARLIAMENT_SITE + sponsor_path if sponsor_path.startswith("/") else sponsor_path
                        )
                    if isinstance(detail.get("legisinfo_url"), str):
                        bill["legisinfo_url"] = detail.get("legisinfo_url")
                    if isinstance(detail.get("text_url"), str):
                        bill["text_url"] = detail.get("text_url")
            bills.append(bill)

        notes = [
            "OpenParliament bills lists have no keyword filter; results are ordered by introduced date descending.",
            f"Without `session`, CA bills are limited to bills introduced after {self._bill_cutoff()} "
            f"({BILL_WINDOW_DAYS} days); pass `session` (e.g. '45-1') for a full session.",
            "status and sponsor are filled from each selected bill's detail endpoint; sponsor is derived from the "
            "sponsor_politician_url slug.",
        ]
        if q:
            notes.append(f"query was matched locally against title/number over {scanned} bills in the window.")
        if detail_failures:
            notes.append(f"{detail_failures} bill detail lookup(s) failed; those rows leave status/sponsor empty.")
        if not bills:
            notes.append("No bills matched; try a different query or pass the session.")
        return {
            "country": "ca",
            "source": "openparliament",
            "query": q,
            "session": sess,
            "count": len(bills),
            "matched": len(rows),
            "truncated": len(rows) > len(bills),
            "bills": bills,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    def _norm_bill_us(self, item: Mapping[str, Any], jurisdiction: str) -> dict[str, Any]:
        jur = item.get("jurisdiction") if isinstance(item.get("jurisdiction"), Mapping) else {}
        classification = item.get("classification") if isinstance(item.get("classification"), list) else []
        sponsor = None
        sponsorships = item.get("sponsorships") if isinstance(item.get("sponsorships"), list) else []
        if sponsorships and isinstance(sponsorships[0], Mapping):
            first = sponsorships[0]
            person = first.get("person") if isinstance(first.get("person"), Mapping) else {}
            sponsor = _text(first.get("name") or person.get("name"), 120) or None
        status = _text(item.get("latest_action_description"), 200) or None
        if not status and classification:
            status = ", ".join(str(part) for part in classification if part)
        return {
            "id": item.get("id") if isinstance(item.get("id"), str) else None,
            "country": "us",
            "number": _text(item.get("identifier"), 40) or None,
            "title": _text(item.get("title"), 400),
            "short_title": None,
            "status": status or None,
            "sponsor": sponsor,
            "introduced": item.get("first_action_date") or None,
            "session": item.get("session") if isinstance(item.get("session"), str) else None,
            "jurisdiction": _text(jur.get("name"), 80) or jurisdiction.upper(),
            "classification": [str(part) for part in classification if part][:8],
            "url": item.get("openstates_url") if isinstance(item.get("openstates_url"), str) else None,
            "source": "openstates",
        }

    def _bills_us(self, query: Any, session: Any, jurisdiction: Any, lim: int) -> dict[str, Any]:
        q = _clean_query(query)
        sess = _clean_query(session)
        jur = _clean_query(jurisdiction)
        if not jur:
            raise StoreError(
                "jurisdiction is required for country='us' (two-letter state code, e.g. 'ca', 'ny', 'tx')",
                reason="invalid_arguments",
            )
        jur = jur.lower()
        if not _JURISDICTION_RE.fullmatch(jur):
            raise StoreError(
                "jurisdiction must be a two-letter state code such as 'ca' or 'ny'",
                reason="invalid_arguments",
            )
        if not self._openstates_key:
            raise StoreError(
                "OpenStates API key is not configured. Set the openstates_api_key plugin setting or the "
                "OPENSTATES_API_KEY environment variable (free key: https://openstates.org/account/profile/).",
                reason="missing_key",
            )
        params: dict[str, str] = {
            "jurisdiction": jur,
            "per_page": str(lim),
            "page": "1",
            "include": "sponsorships",
        }
        if q:
            params["q"] = q
        if sess:
            params["session"] = sess
        url = f"{OPENSTATES_BASE}/bills?" + urllib.parse.urlencode(params)
        try:
            data = self._get_json(url, headers={"X-API-Key": self._openstates_key})
        except StoreError as exc:
            if exc.status in (401, 403):
                raise StoreError(
                    f"OpenStates rejected the request (HTTP {exc.status}); check the openstates_api_key "
                    "setting or OPENSTATES_API_KEY value.",
                    reason="unauthorized",
                    status=exc.status,
                ) from None
            raise
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise StoreError("OpenStates returned an unexpected bills response", reason="bad_response")
        rows = [
            self._norm_bill_us(item, jur) for item in data["results"] if isinstance(item, Mapping)
        ][:lim]
        pagination = data.get("pagination") if isinstance(data.get("pagination"), Mapping) else {}
        total = _int_or_none(pagination.get("total_items"))
        max_page = _int_or_none(pagination.get("max_page"))
        notes = [
            "OpenStates v3 /bills was called with X-API-Key (never the URL) and include=sponsorships.",
            "OpenStates schema was read from the live openapi.json; authenticated response values are normalized "
            "defensively (identifier->number, first_action_date->introduced, latest_action_description->status).",
        ]
        if not rows:
            notes.append("OpenStates returned no bills for this jurisdiction/query.")
        return {
            "country": "us",
            "source": "openstates",
            "jurisdiction": jur,
            "query": q,
            "session": sess,
            "count": len(rows),
            "matched": total,
            "page": _int_or_none(pagination.get("page")) or 1,
            "max_page": max_page,
            "truncated": bool((max_page is not None and max_page > 1)),
            "bills": rows,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    # ── debates ───────────────────────────────────────────────────────────────

    def debates(self, country: Any = "ca", query: Any = None, house: Any = None,
                limit: Any = None) -> dict[str, Any]:
        code = _country(country)
        lim = _clamp(limit, DEFAULT_LIMIT, 1, MAX_LIMIT)
        if code == "ca":
            return self._debates_ca(query, lim)
        if code == "uk":
            return self._debates_uk(query, house, lim)
        raise StoreError(
            "Debates are only available for country='ca' (OpenParliament) and country='uk' (Hansard).",
            reason="unsupported_country",
        )

    def _debates_ca(self, query: Any, lim: int) -> dict[str, Any]:
        q = _clean_query(query)
        sittings_to_scan = MAX_SITTINGS_SCAN if q else 1
        sittings_url = f"{OPENPARLIAMENT_BASE}/debates/?" + urllib.parse.urlencode(
            {"format": "json", "limit": str(sittings_to_scan)}
        )
        data = self._get_json(sittings_url, headers={"API-Version": "v1"})
        if not isinstance(data, dict) or not isinstance(data.get("objects"), list):
            raise StoreError("OpenParliament returned an unexpected debates response", reason="bad_response")
        sittings = [item for item in data["objects"] if isinstance(item, Mapping)]
        speech_limit = (
            min(MAX_SPEECHES_PER_SITTING, max(lim * 2, 40)) if q else min(lim, MAX_LIMIT)
        )
        rows: list[dict[str, Any]] = []
        scanned = 0
        for sitting in sittings[:sittings_to_scan]:
            doc_url = sitting.get("url")
            if not isinstance(doc_url, str) or not doc_url.startswith("/debates/"):
                continue
            scanned += 1
            speeches_url = f"{OPENPARLIAMENT_BASE}/speeches/?" + urllib.parse.urlencode(
                {"format": "json", "limit": str(speech_limit), "document": doc_url}
            )
            speech_data = self._get_json(speeches_url, headers={"API-Version": "v1"})
            speeches = speech_data.get("objects") if isinstance(speech_data, dict) else None
            if not isinstance(speeches, list):
                raise StoreError("OpenParliament returned an unexpected speeches response", reason="bad_response")
            for speech in speeches:
                if not isinstance(speech, Mapping) or speech.get("procedural") is True:
                    continue
                excerpt = _strip_html(speech.get("content"))
                if len(excerpt) < MIN_EXCERPT_CHARS:
                    continue
                speaker = _text(_localized(speech.get("attribution")), 120) or None
                if q:
                    needle = q.casefold()
                    if needle not in (excerpt + " " + (speaker or "")).casefold():
                        continue
                path = speech.get("url") if isinstance(speech.get("url"), str) else ""
                rows.append({
                    "date": str(speech.get("time") or "")[:10] or sitting.get("date"),
                    "speaker": speaker,
                    "topic": None,
                    "excerpt_short": _clip(excerpt, EXCERPT_CHARS),
                    "url": (OPENPARLIAMENT_SITE + path) if path.startswith("/") else (path or None),
                    "source": "openparliament",
                    "sitting": str(sitting.get("number") or "") or None,
                    "most_frequent_word": _localized(sitting.get("most_frequent_word")) or None,
                    "procedural": False,
                })
                if len(rows) >= lim:
                    break
            if len(rows) >= lim:
                break
        notes = [
            "OpenParliament flow: recent House sitting days from /debates/, then non-procedural speeches from "
            "/speeches/?document=<sitting>; committee speeches are not included.",
            "date, speaker and excerpt_short come from the speech record; the API does not supply a topic for a speech.",
            "Procedural remarks (procedural=true) and very short interjections (under 20 characters) are skipped.",
        ]
        if q:
            notes.append(
                f"OpenParliament has no speech keyword search; query was matched locally (excerpt/speaker) over "
                f"{scanned} recent sitting day(s), {speech_limit} speeches each."
            )
        if not rows:
            notes.append("No matching non-procedural speeches were found in the scanned sitting days.")
        return {
            "country": "ca",
            "source": "openparliament",
            "query": q,
            "count": len(rows),
            "debates": rows,
            "scanned_sittings": scanned,
            "truncated": len(rows) >= lim,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    def _debates_uk(self, query: Any, house: Any, lim: int) -> dict[str, Any]:
        q = _clean_query(query)
        h = _uk_house(house)
        params: dict[str, str] = {
            "queryParameters.house": h,
            "queryParameters.take": str(lim),
            "queryParameters.orderBy": "SittingDateDesc",
        }
        if q:
            params["queryParameters.searchTerm"] = q
        url = f"{HANSARD_BASE}/search/debates.json?" + urllib.parse.urlencode(params)
        data = self._get_json(url)
        if not isinstance(data, dict) or not isinstance(data.get("Results"), list):
            raise StoreError("Hansard returned an unexpected debates response", reason="bad_response")
        rows: list[dict[str, Any]] = []
        for item in data["Results"]:
            if not isinstance(item, Mapping):
                continue
            ext = _safe_hansard_id(item.get("DebateSectionExtId"))
            rows.append({
                "date": str(item.get("SittingDate") or "")[:10] or None,
                "speaker": None,
                "topic": _text(item.get("Title"), 300) or None,
                "excerpt_short": None,
                "url": f"{HANSARD_BASE}/debates/debate/{ext}.json" if ext else None,
                "source": "hansard",
                "house": item.get("House") if isinstance(item.get("House"), str) else h,
                "location": item.get("DebateSection") if isinstance(item.get("DebateSection"), str) else None,
                "debate_id": ext,
            })
            if len(rows) >= lim:
                break
        total = _int_or_none(data.get("TotalResultCount"))
        notes = [
            "Hansard /search/debates.json returns title, date, house and section only; speaker and excerpt_short "
            "are not in the search response. Follow `url` for the debate detail JSON (full text).",
        ]
        if not rows:
            notes.append("No UK debates matched the search term.")
        return {
            "country": "uk",
            "source": "hansard",
            "house": h,
            "query": q,
            "count": len(rows),
            "matched": total if total is not None else len(rows),
            "truncated": bool(total is not None and total > len(rows)),
            "debates": rows,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    # ── votes ─────────────────────────────────────────────────────────────────

    def votes(self, country: Any = "ca", query: Any = None, house: Any = None,
              limit: Any = None) -> dict[str, Any]:
        code = _country(country)
        lim = _clamp(limit, DEFAULT_LIMIT, 1, MAX_VOTES_LIMIT)
        if code == "ca":
            return self._votes_ca(query, lim)
        if code == "uk":
            return self._votes_uk(query, house, lim)
        raise StoreError(
            "Votes are only available for country='ca' (OpenParliament) and country='uk' (Hansard).",
            reason="unsupported_country",
        )

    def _votes_ca(self, query: Any, lim: int) -> dict[str, Any]:
        q = _clean_query(query)
        fetch_limit = min(MAX_VOTES_SCAN, max(lim * 10, 50)) if q else lim
        url = f"{OPENPARLIAMENT_BASE}/votes/?" + urllib.parse.urlencode(
            {"format": "json", "limit": str(fetch_limit)}
        )
        data = self._get_json(url, headers={"API-Version": "v1"})
        if not isinstance(data, dict) or not isinstance(data.get("objects"), list):
            raise StoreError("OpenParliament returned an unexpected votes response", reason="bad_response")
        rows: list[dict[str, Any]] = []
        scanned = 0
        for item in data["objects"]:
            if not isinstance(item, Mapping):
                continue
            scanned += 1
            subject = _text(_localized(item.get("description")), 400)
            if q:
                needle = q.casefold()
                haystack = " ".join((
                    subject, str(item.get("result") or ""), str(item.get("bill_url") or ""),
                )).casefold()
                if needle not in haystack:
                    continue
            path = item.get("url") if isinstance(item.get("url"), str) else ""
            bill_path = item.get("bill_url") if isinstance(item.get("bill_url"), str) else ""
            rows.append({
                "date": item.get("date") if isinstance(item.get("date"), str) else None,
                "subject": subject or None,
                "result": _text(item.get("result"), 60) or None,
                "votes_for": _int_or_none(item.get("yea_total")),
                "votes_against": _int_or_none(item.get("nay_total")),
                "url": (OPENPARLIAMENT_SITE + path) if path.startswith("/") else (path or None),
                "source": "openparliament",
                "session": item.get("session") if isinstance(item.get("session"), str) else None,
                "number": _int_or_none(item.get("number")),
                "paired": _int_or_none(item.get("paired_total")),
                "bill_url": (OPENPARLIAMENT_SITE + bill_path) if bill_path.startswith("/") else (bill_path or None),
            })
            if len(rows) >= lim:
                break
        notes = [
            "OpenParliament /votes/ returns the most recent division results first.",
            "votes_for/votes_against are yea_total/nay_total; `paired` is paired_total.",
        ]
        if q:
            notes.append(f"query was matched locally (description/result/bill) over the latest {scanned} votes.")
        if not rows:
            notes.append("No votes matched the query in the scanned window.")
        return {
            "country": "ca",
            "source": "openparliament",
            "query": q,
            "count": len(rows),
            "votes": rows,
            "truncated": len(rows) >= lim,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }

    def _votes_uk(self, query: Any, house: Any, lim: int) -> dict[str, Any]:
        q = _clean_query(query)
        h = _uk_house(house)
        params: dict[str, str] = {
            "queryParameters.house": h,
            "queryParameters.take": str(lim),
            "queryParameters.orderBy": "SittingDateDesc",
        }
        if q:
            params["queryParameters.searchTerm"] = q
        url = f"{HANSARD_BASE}/search/divisions.json?" + urllib.parse.urlencode(params)
        data = self._get_json(url)
        if not isinstance(data, dict) or not isinstance(data.get("Results"), list):
            raise StoreError("Hansard returned an unexpected divisions response", reason="bad_response")
        rows: list[dict[str, Any]] = []
        for item in data["Results"]:
            if not isinstance(item, Mapping):
                continue
            ayes = _int_or_none(item.get("AyesCount"))
            noes = _int_or_none(item.get("NoesCount"))
            after = _strip_html(item.get("TextAfterVote"))
            derived = "Passed" if (ayes or 0) > (noes or 0) else "Rejected"
            ext = _safe_hansard_id(item.get("ExternalId"))
            rows.append({
                "date": str(item.get("Date") or "")[:10] or None,
                "subject": _text(item.get("DebateSection"), 300) or None,
                "result": _text(after, 160) or derived,
                "votes_for": ayes,
                "votes_against": noes,
                "url": f"{HANSARD_BASE}/debates/division/{ext}.json" if ext else None,
                "source": "hansard",
                "house": item.get("House") if isinstance(item.get("House"), str) else h,
                "number": str(item.get("Number")) if item.get("Number") is not None else None,
                "division_id": ext,
                "passed": bool(ayes is not None and noes is not None and ayes > noes),
                "result_derived": not bool(after),
            })
            if len(rows) >= lim:
                break
        total = _int_or_none(data.get("TotalResultCount"))
        notes = [
            "Hansard /search/divisions.json is the division (vote) search for the Commons or Lords.",
            "result is the plain-text TextAfterVote when the API supplies it; otherwise it is derived from "
            "AyesCount vs NoesCount and result_derived is true.",
            "`passed` is a derived boolean (ayes > noes), not an official field.",
        ]
        if not rows:
            notes.append("No UK divisions matched the search term.")
        return {
            "country": "uk",
            "source": "hansard",
            "house": h,
            "query": q,
            "count": len(rows),
            "matched": total if total is not None else len(rows),
            "truncated": bool(total is not None and total > len(rows)),
            "votes": rows,
            "fetched_at": self._now_iso(),
            "notes": notes,
        }
