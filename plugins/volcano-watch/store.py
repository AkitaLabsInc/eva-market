"""USGS Volcano Hazards Program alert status for the volcano-watch plugin.

Keyless public HANS API endpoints verified live on 2027-01-02:

- ``getUSVolcanoes`` (https://volcanoes.usgs.gov/hans-public/api/volcano/getUSVolcanoes)
  returned 170 US volcanoes / territories entries with fields ``obs_abbr``,
  ``obs_fullname``, ``obs_email``, ``volcano_cd``, ``vnum``, ``volcano_name``,
  ``region``, ``latitude``, ``longitude``, ``elevation_meters``, ``boilerplate``,
  ``volcano_url``, ``volcano_image_url``, ``nvews_threat`` and
  ``icao_coordinates``. One list entry has ``vnum`` "0" (an unnumbered USGS
  volcano); all others are six-digit Smithsonian volcano numbers.
- ``getMonitoredVolcanoes`` returned 69 status rows: 67 with a ``vnum`` plus two
  observatory-wide rows with a null ``vnum`` ("Alaskan Volcanoes", "Cascade
  Range"). Fields: ``volcano_name``, ``vnum``, ``sent_utc``, ``sent_unixtime``,
  ``alert_level``, ``color_code``, ``volcano_cd``, ``obs_fullname``, ``obs_abbr``,
  ``notice_type_cd``, ``notice_identifier``, ``notice_url``, ``notice_data``.
- ``getElevatedVolcanoes`` returned 3 rows (Great Sitkin 311120 WATCH/ORANGE,
  Kilauea 332010 ADVISORY/YELLOW, Ahyi Seamount 284141 ADVISORY/YELLOW) using
  snake_case keys ``obs_fullname``, ``obs_abbr``, ``volcano_name``, ``vnum``,
  ``notice_type_cd``, ``notice_identifier``, ``sent_utc``, ``sent_unixtime``,
  ``color_code``, ``alert_level``, ``notice_url``, ``notice_data``.
- ``getVolcano/{vnumOrVolcanoCd}`` accepts a Smithsonian ``vnum`` or a USGS
  ``volcano_cd`` (e.g. ``311120`` or ``ak277``) and returns volcano details
  including ``boilerplate`` (HTML), ``volcano_url``, ``hans_url``,
  ``hans_data_url`` and ``newest_notice_url``. An unknown vnum returns HTTP 200
  with an empty body — not an error object.
- ``newestForVolcano/{vnumOrVolcanoCd}`` returns the newest notice that includes
  the volcano using camelCase keys (``noticeHtml``, ``noticeTitle``,
  ``noticeType``, ``sentUtc``, ``sent_unixtime``, ``noticeId``, ``noticeUrl``,
  ``noticeTypeCd``, ``noticeHighestAlertLevel``, ``noticeHighestColorCode``,
  ``noticeSections``, ``volcanoCdsCsv``). An unknown vnum or a volcano with no
  notice returns HTTP 200 with an empty body. ``noticeHighestAlertLevel`` /
  ``noticeHighestColorCode`` are the maximum for the whole notice, which may
  cover several volcanoes.
- ``getVolcanoes`` and ``getVolcanoAlertLevel/{vnum}`` are NOT HANS routes:
  probed 2027-01-02 both answered HTTP 200 with JSON
  ``{"error": "Did not find volcano/..."}``. Alert status therefore comes from
  ``getMonitoredVolcanoes`` / ``getElevatedVolcanoes`` joined by ``vnum``.

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON
(or JSON bytes/str) so offline tests never touch the network. Production uses
stdlib ``urllib`` only: HTTPS, a timeout, a descriptive User-Agent and fixed
base URLs. No cache, files, telemetry, subprocesses or extra dependencies.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable

PLUGIN_NAME = "volcano-watch"
PLUGIN_VERSION = "0.1.0"
TOOLSET = "volcano-watch"
USER_AGENT = "EvaVolcanoWatch/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
CHECKED_ON = "2027-01-02"

HANS_PUBLIC_BASE = "https://volcanoes.usgs.gov/hans-public"
BASE_URL = f"{HANS_PUBLIC_BASE}/api/volcano"
DOCS_URL = f"{BASE_URL}/"
HANS_SITE_URL = f"{HANS_PUBLIC_BASE}/"
ELEVATED_URL = f"{BASE_URL}/getElevatedVolcanoes"
MONITORED_URL = f"{BASE_URL}/getMonitoredVolcanoes"
US_VOLCANOES_URL = f"{BASE_URL}/getUSVolcanoes"
VOLCANO_URL = f"{BASE_URL}/getVolcano"
NEWEST_NOTICE_URL = f"{BASE_URL}/newestForVolcano"
GVP_URL = "https://volcano.si.edu/"

MAX_BODY_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 25
MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120
LIST_LIMIT_DEFAULT = 50
LIST_LIMIT_MAX = 100
DESCRIPTION_MAX_CHARS = 1200
NOTICE_SUMMARY_MAX_CHARS = 700

ALERT_LEVELS = ("NORMAL", "ADVISORY", "WATCH", "WARNING")
COLOR_CODES = ("GREEN", "YELLOW", "ORANGE", "RED")
UNASSIGNED = "UNASSIGNED"

DEFAULTS: dict[str, Any] = {"request_timeout_seconds": DEFAULT_TIMEOUT_SECONDS}

ATTRIBUTION = (
    "USGS Volcano Hazards Program (HANS public API) and the USGS volcano "
    "observatories (AVO, HVO, CVO, CalVO, YVO, NMI)."
)

CAVEATS = [
    (
        "Alert levels and aviation color codes are official USGS values, but "
        "interim updates may lag behind observatory activity; for eruptions and "
        "life-safety decisions follow the official observatory and USGS Volcano "
        "Hazards Program."
    ),
    (
        "Not for aviation decisions: aviation color codes are informational "
        "context only. Pilots and dispatchers must use official NOTAMs, "
        "SIGMETs, volcanic ash advisories and observatory advisories."
    ),
    (
        "USGS HANS covers USGS-monitored US volcanoes and US territories; it is "
        "not a global catalogue. Smithsonian GVP (https://volcano.si.edu/) is "
        "link-only context and is not integrated."
    ),
]

NOTE = (
    "USGS HANS alert status is informational. Normalized alert_level "
    "(NORMAL/ADVISORY/WATCH/WARNING) and color_code (GREEN/YELLOW/ORANGE/RED) "
    "are uppercased from USGS fields; UNASSIGNED is preserved and missing "
    "values stay null — nothing is invented."
)

Fetcher = Callable[[str, dict[str, str]], Any]


class VolcanoError(RuntimeError):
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


def normalize_alert_level(value: Any) -> str | None:
    """Uppercase a USGS volcano alert level; missing stays None."""
    text = _clean(value)
    return text.upper() if text is not None else None


def normalize_color_code(value: Any) -> str | None:
    """Uppercase a USGS aviation color code; missing stays None."""
    text = _clean(value)
    return text.upper() if text is not None else None


def _safe_url(value: Any) -> str | None:
    text = _clean(value)
    if not text or len(text) > 2048:
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return text


def _hans_volcano_url(vnum: str) -> str:
    return f"{HANS_PUBLIC_BASE}/volcano/{urllib.parse.quote(vnum, safe='')}"


def _hans_notice_url(notice_id: str | None) -> str | None:
    if not notice_id:
        return None
    return f"{HANS_PUBLIC_BASE}/notice/{urllib.parse.quote(notice_id, safe=':+')}"


def _sent_iso(row: dict[str, Any]) -> str | None:
    ts = _num(row.get("sent_unixtime"))
    if ts is not None:
        try:
            return iso_utc(ts)
        except (OverflowError, OSError, ValueError):
            pass
    raw = _clean(row.get("sentUtc")) or _clean(row.get("sent_utc"))
    if not raw:
        return None
    match = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})", raw)
    if match:
        return f"{match.group(1)}T{match.group(2)}Z"
    return raw


def _html_to_text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    if not text.strip():
        return ""
    text = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", " ", text)
    text = re.sub(
        r"(?i)<br\s*/?>|</p\s*>|</div\s*>|</li\s*>|</tr\s*>|</h[1-6]\s*>", " ", text
    )
    text = re.sub(r"(?s)<[^>]*>", " ", text)
    text = html.unescape(text).replace("\xa0", " ")
    return " ".join(text.split())


def _excerpt(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[: max(0, limit - 1)].rstrip() + "…", True


def _base_record(row: dict[str, Any]) -> dict[str, Any] | None:
    vnum = _clean(row.get("vnum"))
    name = _clean(row.get("volcano_name")) or _clean(row.get("volcanoName"))
    if vnum is None or name is None:
        return None
    hans_url = _safe_url(row.get("hans_url")) or _hans_volcano_url(vnum)
    volcano_url = _safe_url(row.get("volcano_url"))
    return {
        "vnum": vnum,
        "name": name,
        "observatory": _clean(row.get("obs_fullname"))
        or _clean(row.get("obsFullname")),
        "observatory_abbr": _clean(row.get("obs_abbr")) or _clean(row.get("obs")),
        "volcano_cd": _clean(row.get("volcano_cd")),
        "region": _clean(row.get("region")),
        "lat": _num(row.get("latitude")),
        "lon": _num(row.get("longitude")),
        "elevation_m": _num(row.get("elevation_meters")),
        "nvews_threat": _clean(row.get("nvews_threat")),
        "icao_coordinates": _clean(row.get("icao_coordinates")),
        "url": volcano_url or hans_url,
        "volcano_url": volcano_url,
        "hans_url": hans_url,
    }


def _status_record(row: dict[str, Any]) -> dict[str, Any] | None:
    vnum = _clean(row.get("vnum"))
    name = _clean(row.get("volcano_name")) or _clean(row.get("volcanoName"))
    if vnum is None or name is None:
        return None
    notice_id = _clean(row.get("notice_identifier")) or _clean(row.get("noticeId"))
    notice_url = (
        _safe_url(row.get("notice_url"))
        or _hans_notice_url(notice_id)
        or _safe_url(row.get("noticeUrl"))
    )
    notice_data = _safe_url(row.get("notice_data")) or _safe_url(row.get("noticeData"))
    hans_url = _hans_volcano_url(vnum)
    return {
        "vnum": vnum,
        "name": name,
        "observatory": _clean(row.get("obs_fullname"))
        or _clean(row.get("obsFullname")),
        "observatory_abbr": _clean(row.get("obs_abbr")) or _clean(row.get("obs")),
        "alert_level": normalize_alert_level(
            row.get("alert_level") if row.get("alert_level") is not None else row.get("alertLevel")
        ),
        "color_code": normalize_color_code(
            row.get("color_code") if row.get("color_code") is not None else row.get("colorCode")
        ),
        "updated": _sent_iso(row),
        "notice_type": _clean(row.get("notice_type_cd"))
        or _clean(row.get("noticeTypeCd")),
        "notice_id": notice_id,
        "notice_url": notice_url,
        "notice_data_url": notice_data,
        "url": hans_url,
        "hans_url": hans_url,
    }


def _normalize_notice(
    row: dict[str, Any], status: dict[str, Any] | None
) -> dict[str, Any] | None:
    notice_id = _clean(row.get("noticeId")) or _clean(row.get("notice_identifier"))
    notice_url = None
    if status and notice_id and status.get("notice_id") == notice_id:
        notice_url = status.get("notice_url")
    notice_url = (
        notice_url
        or _hans_notice_url(notice_id)
        or _safe_url(row.get("noticeUrl"))
    )
    notice_text = _html_to_text(row.get("noticeHtml"))
    if not notice_text and isinstance(row.get("noticeSections"), list):
        for section in row["noticeSections"]:
            if isinstance(section, dict):
                notice_text = _html_to_text(section.get("sectionHtml"))
                if notice_text:
                    break
    summary, truncated = _excerpt(notice_text, NOTICE_SUMMARY_MAX_CHARS)
    title = _clean(row.get("noticeTitle"))
    if not notice_id and not title and not summary:
        return None
    return {
        "notice_id": notice_id,
        "title": title,
        "type": _clean(row.get("noticeType")),
        "type_code": _clean(row.get("noticeTypeCd")),
        "sent_utc": _sent_iso(row),
        "url": notice_url,
        "highest_alert_level": normalize_alert_level(
            row.get("noticeHighestAlertLevel")
        ),
        "highest_color_code": normalize_color_code(
            row.get("noticeHighestColorCode")
        ),
        "highest_note": (
            "Highest alert level/color published for the whole notice; for "
            "multi-volcano notices this may belong to another volcano."
        ),
        "volcano_codes": _clean(row.get("volcanoCdsCsv")),
        "summary": summary or None,
        "summary_truncated": truncated,
    }


class VolcanoStore:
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
        self._settings = self._read_settings()

    # -- settings -------------------------------------------------------------

    def _read_settings(self) -> dict[str, Any]:
        out = dict(DEFAULTS)
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return out
        for key, default in DEFAULTS.items():
            try:
                value = settings.get(key, default)
            except Exception:
                continue
            if value is not None:
                out[key] = value
        return out

    def _timeout(self) -> float:
        raw = self._settings.get("request_timeout_seconds")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_TIMEOUT_SECONDS
        return float(max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value)))

    # -- HTTP -----------------------------------------------------------------

    def _fetch_json(
        self, source: str, url: str, *, empty_ok: bool = False
    ) -> Any:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self._fetcher is not None:
            try:
                payload = self._fetcher(url, headers)
            except VolcanoError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise VolcanoError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
            if payload is None:
                if empty_ok:
                    return None
                raise VolcanoError(
                    f"{source}: response was empty", reason="bad_upstream_response"
                )
            if isinstance(payload, (bytes, bytearray)):
                if not payload.strip():
                    if empty_ok:
                        return None
                    raise VolcanoError(
                        f"{source}: response was empty",
                        reason="bad_upstream_response",
                    )
                try:
                    return json.loads(payload.decode("utf-8", "replace"))
                except (ValueError, TypeError) as exc:
                    raise VolcanoError(
                        f"{source}: response was not valid JSON",
                        reason="bad_upstream_response",
                    ) from exc
            if isinstance(payload, str):
                if not payload.strip():
                    if empty_ok:
                        return None
                    raise VolcanoError(
                        f"{source}: response was empty",
                        reason="bad_upstream_response",
                    )
                try:
                    return json.loads(payload)
                except (ValueError, TypeError) as exc:
                    raise VolcanoError(
                        f"{source}: response was not valid JSON",
                        reason="bad_upstream_response",
                    ) from exc
            return payload

        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise VolcanoError(
                f"{source}: HTTP {int(exc.code)}", reason="http"
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise VolcanoError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc
        if len(body) > MAX_BODY_BYTES:
            raise VolcanoError(f"{source}: response too large", reason="too_large")
        if not body.strip():
            if empty_ok:
                return None
            raise VolcanoError(
                f"{source}: response was empty", reason="bad_upstream_response"
            )
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise VolcanoError(
                f"{source}: response was not valid JSON",
                reason="bad_upstream_response",
            ) from exc

    # -- data calls -----------------------------------------------------------

    def _load_monitored_map(self) -> dict[str, dict[str, Any]]:
        payload = self._fetch_json("getMonitoredVolcanoes", MONITORED_URL)
        if not isinstance(payload, list):
            raise VolcanoError(
                "getMonitoredVolcanoes: unexpected response format "
                "(expected a JSON list)",
                reason="bad_upstream_response",
            )
        statuses: dict[str, dict[str, Any]] = {}
        for row in payload:
            if not isinstance(row, dict):
                continue
            record = _status_record(row)
            if record is None:
                continue
            vnum = record["vnum"]
            existing = statuses.get(vnum)
            if existing is None or (record.get("updated") or "") >= (
                existing.get("updated") or ""
            ):
                statuses[vnum] = record
        return statuses

    def elevated(self) -> dict[str, Any]:
        payload = self._fetch_json("getElevatedVolcanoes", ELEVATED_URL)
        if not isinstance(payload, list):
            raise VolcanoError(
                "getElevatedVolcanoes: unexpected response format "
                "(expected a JSON list)",
                reason="bad_upstream_response",
            )
        records: list[dict[str, Any]] = []
        for row in payload:
            if not isinstance(row, dict):
                continue
            record = _status_record(row)
            if record is not None:
                records.append(record)
        if payload and not records:
            raise VolcanoError(
                "getElevatedVolcanoes: unexpected response format "
                "(no valid volcano rows)",
                reason="bad_upstream_response",
            )
        if records:
            note = (
                "USGS HANS elevated list: volcanoes with color code "
                "YELLOW/ORANGE/RED and/or alert level ADVISORY/WATCH/WARNING. "
                "Alert levels and color codes are official USGS values; interim "
                "updates may lag. Follow the official observatory for eruptions; "
                "not for aviation decisions."
            )
        else:
            note = (
                "No volcanoes are currently listed as elevated "
                "(ADVISORY/WATCH/WARNING or YELLOW/ORANGE/RED) by USGS HANS."
            )
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": "USGS HANS getElevatedVolcanoes",
            "count": len(records),
            "volcanoes": records,
            "source_url": ELEVATED_URL,
            "attribution": ATTRIBUTION,
            "caveats": list(CAVEATS),
            "note": note,
        }

    def list_volcanoes(
        self,
        *,
        query: Any = None,
        region: Any = None,
        limit: Any = LIST_LIMIT_DEFAULT,
    ) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise VolcanoError(
                f"limit must be an integer between 1 and {LIST_LIMIT_MAX}.",
                reason="invalid_arguments",
            )
        if limit < 1 or limit > LIST_LIMIT_MAX:
            raise VolcanoError(
                f"limit must be between 1 and {LIST_LIMIT_MAX}.",
                reason="invalid_arguments",
            )
        q = _clean(query)
        r = _clean(region)
        payload = self._fetch_json("getUSVolcanoes", US_VOLCANOES_URL)
        if not isinstance(payload, list):
            raise VolcanoError(
                "getUSVolcanoes: unexpected response format (expected a JSON list)",
                reason="bad_upstream_response",
            )
        errors: list[dict[str, str]] = []
        statuses: dict[str, dict[str, Any]] = {}
        try:
            statuses = self._load_monitored_map()
        except VolcanoError as exc:
            errors.append({"source": "getMonitoredVolcanoes", "error": str(exc)})
        records: list[dict[str, Any]] = []
        for row in payload:
            if not isinstance(row, dict):
                continue
            record = _base_record(row)
            if record is None:
                continue
            status = statuses.get(record["vnum"])
            record["alert_level"] = status.get("alert_level") if status else None
            record["color_code"] = status.get("color_code") if status else None
            record["updated"] = status.get("updated") if status else None
            records.append(record)
        if payload and not records:
            raise VolcanoError(
                "getUSVolcanoes: unexpected response format (no valid volcano rows)",
                reason="bad_upstream_response",
            )
        if q:
            needle = q.casefold()
            records = [item for item in records if needle in item["name"].casefold()]
        if r:
            needle = r.casefold()
            records = [
                item for item in records if needle in (item.get("region") or "").casefold()
            ]
        records.sort(key=lambda item: (item["name"].casefold(), item["vnum"]))
        total = len(records)
        page = records[:limit]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": (
                "USGS HANS getUSVolcanoes; alert status joined from "
                "getMonitoredVolcanoes when available"
            ),
            "count": len(page),
            "total": total,
            "limit": limit,
            "truncated": total > len(page),
            "filters": {"query": q, "region": r},
            "volcanoes": page,
            "errors": errors,
            "source_urls": [US_VOLCANOES_URL, MONITORED_URL],
            "attribution": ATTRIBUTION,
            "caveats": list(CAVEATS),
            "note": (
                "Coverage is USGS-monitored US volcanoes and US territories. "
                "alert_level/color_code come from USGS HANS "
                "getMonitoredVolcanoes joined by vnum; null means no current "
                "status row was published for that volcano (not necessarily "
                "NORMAL/GREEN). `region` filters the USGS region string (e.g. "
                "'Alaska - Aleutians', 'Hawaii', 'Washington', 'Oregon', "
                "'California', 'Northern Mariana Islands'); the API has no "
                "state field."
            ),
        }

    def detail(self, vnum: Any) -> dict[str, Any]:
        raw = _clean(vnum)
        if raw is None:
            raise VolcanoError(
                "vnum is required (Smithsonian volcano number, e.g. '311120').",
                reason="invalid_arguments",
            )
        if not re.fullmatch(r"[0-9]{1,6}", raw):
            raise VolcanoError(
                "vnum must be 1-6 digits (for example '311120').",
                reason="invalid_arguments",
            )
        quoted = urllib.parse.quote(raw, safe="")
        detail_url = f"{VOLCANO_URL}/{quoted}"
        payload = self._fetch_json("getVolcano", detail_url, empty_ok=True)
        if payload is None:
            raise VolcanoError(
                f"USGS HANS has no volcano with vnum {raw}.", reason="not_found"
            )
        if not isinstance(payload, dict):
            raise VolcanoError(
                "getVolcano: unexpected response format (expected a JSON object)",
                reason="bad_upstream_response",
            )
        if "error" in payload:
            message = str(payload.get("error") or "").lower()
            if "not find" in message or "did not find" in message:
                raise VolcanoError(
                    f"USGS HANS has no volcano with vnum {raw}.",
                    reason="not_found",
                )
            raise VolcanoError(
                "getVolcano: USGS HANS returned an error response",
                reason="bad_upstream_response",
            )
        record = _base_record(payload)
        if record is None:
            raise VolcanoError(
                "getVolcano: unexpected response format (volcano without vnum or name)",
                reason="bad_upstream_response",
            )
        warnings: list[dict[str, str]] = []
        status: dict[str, Any] | None = None
        try:
            statuses = self._load_monitored_map()
            status = statuses.get(record["vnum"]) or statuses.get(raw)
        except VolcanoError as exc:
            warnings.append({"source": "getMonitoredVolcanoes", "error": str(exc)})
        record["alert_level"] = status.get("alert_level") if status else None
        record["color_code"] = status.get("color_code") if status else None
        record["updated"] = status.get("updated") if status else None
        record["status_available"] = status is not None
        record["status_source"] = "getMonitoredVolcanoes" if status else None
        record["status_notice_url"] = status.get("notice_url") if status else None

        notice_url = f"{NEWEST_NOTICE_URL}/{quoted}"
        latest_notice: dict[str, Any] | None = None
        try:
            notice_payload = self._fetch_json(
                "newestForVolcano", notice_url, empty_ok=True
            )
            if isinstance(notice_payload, dict) and "error" in notice_payload:
                warnings.append(
                    {
                        "source": "newestForVolcano",
                        "error": "USGS HANS returned an error response",
                    }
                )
            elif notice_payload is None:
                pass
            elif isinstance(notice_payload, dict):
                latest_notice = _normalize_notice(notice_payload, status)
                if latest_notice is None:
                    warnings.append(
                        {
                            "source": "newestForVolcano",
                            "error": "unexpected notice response (no id, title or body)",
                        }
                    )
            else:
                warnings.append(
                    {
                        "source": "newestForVolcano",
                        "error": (
                            "unexpected response format (expected a JSON object)"
                        ),
                    }
                )
        except VolcanoError as exc:
            warnings.append({"source": "newestForVolcano", "error": str(exc)})

        description = _html_to_text(payload.get("boilerplate"))
        described, description_truncated = _excerpt(
            description, DESCRIPTION_MAX_CHARS
        )
        record["description"] = described or None
        record["description_truncated"] = description_truncated
        record["volcano_image_url"] = _safe_url(payload.get("volcano_image_url"))
        record["hans_data_url"] = _safe_url(payload.get("hans_data_url")) or detail_url
        record["newest_notice_url"] = (
            _safe_url(payload.get("newest_notice_url")) or notice_url
        )
        record["latest_notice"] = latest_notice
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "source": (
                "USGS HANS getVolcano + getMonitoredVolcanoes + "
                "newestForVolcano"
            ),
            "volcano": record,
            "warnings": warnings,
            "source_urls": {
                "volcano": detail_url,
                "alert_status": MONITORED_URL,
                "latest_notice": notice_url,
                "docs": DOCS_URL,
            },
            "attribution": ATTRIBUTION,
            "caveats": list(CAVEATS),
            "note": (
                "alert_level/color_code come from getMonitoredVolcanoes when a "
                "row exists for this vnum; null with status_available=false "
                "means no current USGS status row was published, not "
                "NORMAL/GREEN. latest_notice is the newest HANS notice that "
                "includes this volcano; for multi-volcano notices its "
                "highest_alert_level/highest_color_code are the notice-wide "
                "maximum and may belong to another volcano."
            ),
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": PLUGIN_NAME,
            "version": PLUGIN_VERSION,
            "source": {
                "name": "USGS Volcano Hazards Program — HANS public API",
                "base_url": BASE_URL,
                "docs_url": DOCS_URL,
                "hans_site_url": HANS_SITE_URL,
                "keyless": True,
                "requires_key": False,
                "verified_live": CHECKED_ON,
                "endpoints": {
                    "elevated": ELEVATED_URL,
                    "monitored": MONITORED_URL,
                    "us_volcanoes": US_VOLCANOES_URL,
                    "volcano": f"{VOLCANO_URL}/{{vnumOrVolcanoCd}}",
                    "newest_notice": f"{NEWEST_NOTICE_URL}/{{vnumOrVolcanoCd}}",
                },
                "unavailable_probed": {
                    "getVolcanoes": (
                        "probed 2027-01-02: HTTP 200 JSON error "
                        "'Did not find volcano/getVolcanoes' (not a HANS route)"
                    ),
                    "getVolcanoAlertLevel/{vnum}": (
                        "probed 2027-01-02: HTTP 200 JSON error "
                        "'Did not find volcano/getVolcanoAlertLevel/311120' "
                        "(not a HANS route)"
                    ),
                },
                "live_probe_2027_01_02": {
                    "getUSVolcanoes": 170,
                    "getMonitoredVolcanoes": 69,
                    "getMonitoredVolcanoes_null_vnum_rows": 2,
                    "getElevatedVolcanoes": 3,
                    "example_elevated": [
                        "Great Sitkin 311120 WATCH/ORANGE",
                        "Kilauea 332010 ADVISORY/YELLOW",
                        "Ahyi Seamount 284141 ADVISORY/YELLOW",
                    ],
                },
                "note": (
                    "Alert status comes from getMonitoredVolcanoes (and its "
                    "elevated subset getElevatedVolcanoes); there is no "
                    "per-volcano alert-level endpoint. getVolcano/{vnum} accepts "
                    "a Smithsonian vnum or USGS volcano code and returns an "
                    "empty body (HTTP 200) when unknown; newestForVolcano "
                    "similarly returns an empty body when the volcano has no "
                    "notice."
                ),
            },
            "coverage": (
                "USGS-monitored US volcanoes and US territories: Alaska (AVO), "
                "Hawaii (HVO), Cascades (CVO), California (CalVO), Yellowstone "
                "(YVO), Northern Mariana Islands (NMI) and American Samoa. "
                "getUSVolcanoes returned 170 entries on 2027-01-02, including "
                "19 Northern Mariana Islands and 3 American Samoa entries; "
                "these are US volcanoes/territories, not a global catalogue."
            ),
            "alert_levels": list(ALERT_LEVELS),
            "alert_levels_note": (
                "NORMAL, ADVISORY, WATCH and WARNING are the expected USGS "
                "alert levels; UNASSIGNED is also published during monitoring "
                "outages and is preserved. Missing values stay null."
            ),
            "color_codes": list(COLOR_CODES),
            "color_codes_note": (
                "GREEN, YELLOW, ORANGE and RED are the expected aviation color "
                "codes; UNASSIGNED is preserved. Missing values stay null."
            ),
            "limits": {
                "list_limit_max": LIST_LIMIT_MAX,
                "list_limit_default": LIST_LIMIT_DEFAULT,
                "vnum_format": (
                    "1-6 digits (Smithsonian volcano number; normally six "
                    "digits, e.g. 311120)"
                ),
                "request_timeout_seconds": int(self._timeout()),
                "max_body_bytes": MAX_BODY_BYTES,
            },
            "global_context": {
                "name": "Smithsonian Institution Global Volcanism Program (GVP)",
                "url": GVP_URL,
                "integrated": False,
                "note": (
                    "Link-only context for volcanoes outside USGS HANS "
                    "coverage; this plugin does not call a GVP API and does "
                    "not fabricate global alert levels."
                ),
            },
            "caveats": list(CAVEATS),
            "notes": [
                "Offline metadata: no network request is made by volcano_status.",
                (
                    "No files, cache, telemetry, subprocesses or background "
                    "polling; each data call fetches live over HTTPS."
                ),
                (
                    "Normalized fields: alert_level uppercase, color_code "
                    "uppercase; null means not published (not NORMAL/GREEN)."
                ),
            ],
        }
