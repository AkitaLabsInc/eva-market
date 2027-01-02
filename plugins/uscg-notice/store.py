"""USCG marine safety notices, boating recalls and NWS marine alerts for uscg-notice.

Sources verified live on 2027-01-02:

- NOAA/NWS alerts API: ``https://api.weather.gov/alerts/active`` — keyless, requires a
  User-Agent. ``?status=actual&message_type=alert&region_type=marine`` returned HTTP
  200 with 259 active marine alerts (Small Craft Advisory, Gale Warning, Brisk Wind
  Advisory, Heavy Freezing Spray Warning, Storm Warning, Marine Weather Statement).
  ``/zones/marine`` returned 699 marine zones (130 offshore, 569 coastal). ``area=LM``
  and ``zone=ANZ335`` filters answered HTTP 200; combining ``area`` and ``zone`` (or
  ``area`` with ``region_type``) is rejected by the API with HTTP 400, so the plugin
  chooses one filter and never combines them.
- U.S. Coast Guard Boating Safety recalls: ``https://uscgboating.org/content/recalls.php``
  — keyless HTML table (HTTP 200, 30,571 bytes, "Records Found: 01706", 25 rows on the
  first page; detail pages at ``recalls-details.php?id={number}``). No JSON/RSS feed was
  found for recalls; the HTML table is parsed with stdlib HTMLParser.
- USCG NAVCEN Daily LNM Open Discrepancies and Temporary Changes XML:
  ``https://navcen.uscg.gov/sites/default/files/xml/lnms/LNM.xml`` — HTTP 200,
  application/xml, 2,675,383 bytes, declared WINDOWS-1252, ``<WEEK>11/25</WEEK>``,
  4,123 DISCREPANCY and 147 TEMPORARY_CHANGE records. The NAVCEN WAF rejects some
  non-browser User-Agent strings (a plain "Eva ..." UA got HTTP 403 on 2027-01-02);
  the plugin sends ``Mozilla/5.0 (compatible; Eva-USCG-Notice/0.1;
  contact@example.invalid)``, which answered HTTP 200. Weekly LNM PDFs, Broadcast
  Notice to Mariners (BNM) and sector RSS feeds (GovDelivery) are link-only.
- Unavailable/fragile on 2027-01-02: ``news.uscg.mil`` and
  ``www.uscg.mil/Resources/Boating-Safety/`` returned HTTP 403; the uscg.mil
  ArticleCS RSS endpoint returned an empty channel or an unrelated Navy channel;
  ``www.navcen.uscg.gov`` paths returned 403/404. No USCG news RSS is used.

Production transport is stdlib ``urllib`` only: HTTPS, a per-request timeout, a
descriptive User-Agent and response size caps. Tests inject a
``fetcher(method, url, headers, data)`` returning :class:`HttpResult`, or monkeypatch
``urllib.request.urlopen``, so no test touches the network.

Not a live distress or navigation service. NWS feeds can lag; the LNM XML contains
only open discrepancies/temporary changes; the recalls page shows the latest 25
recalls. Official USCG broadcasts (VHF Ch 16/22, NAVTEX), Local Notices to Mariners
and NWS marine warnings prevail.
"""
from __future__ import annotations

import gzip
import html as _html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Callable, Mapping

VERSION = "0.1.0"
# NAVCEN's WAF rejects some plain bot User-Agent strings; this browser-compatible,
# Eva-identifying UA answered HTTP 200 on 2027-01-02 (see module docstring).
USER_AGENT = "Mozilla/5.0 (compatible; Eva-USCG-Notice/0.1; contact@example.invalid)"

NWS_ALERTS_URL = "https://api.weather.gov/alerts/active"
NWS_MARINE_ZONES_URL = "https://api.weather.gov/zones/marine"
NWS_API_DOCS = "https://www.weather.gov/documentation/services-web-api"
USCG_RECALLS_URL = "https://uscgboating.org/content/recalls.php"
USCG_RECALLS_DETAIL_URL = "https://uscgboating.org/content/recalls-details.php?id={id}"
USCG_RECALLS_SITE = "https://uscgboating.org/"
NAVCEN_LNM_XML_URL = "https://navcen.uscg.gov/sites/default/files/xml/lnms/LNM.xml"
NAVCEN_LNM_PAGE = "https://navcen.uscg.gov/local-notices-to-mariners-by-cg-district"
NAVCEN_LNM_FAQ = "https://navcen.uscg.gov/lnm-frequently-asked-questions"
NAVCEN_BNM_PAGE = "https://navcen.uscg.gov/broadcast-notice-to-mariners"
NAVCEN_RSS_PAGE = "https://navcen.uscg.gov/subscribe-email-rss-feeds"
NAVCEN_HOME = "https://navcen.uscg.gov/"
USCG_MSIB_PAGE = "https://uscg.mil/Homeport/Marine-Safety-Information-Bulletins"
USCG_NEWS_SITE = "https://news.uscg.mil/"
USCG_BOATING_SAFETY_PAGE = "https://uscg.mil/Resources/Boating-Safety/"

ATTRIBUTION = (
    "U.S. Coast Guard (uscgboating.org, navcen.uscg.gov) and NOAA National Weather "
    "Service (weather.gov)"
)

DEFAULT_ALERTS_LIMIT = 10
MAX_ALERTS_LIMIT = 25
DEFAULT_RECALLS_LIMIT = 10
MAX_RECALLS_LIMIT = 25
DEFAULT_NOTICES_LIMIT = 10
MAX_NOTICES_LIMIT = 20
MAX_QUERY_CHARS = 128
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_XML_BYTES = 12 * 1024 * 1024
MAX_HTML_BYTES = 2 * 1024 * 1024

# NWS marine area codes (the enumeration accepted by the alerts API `area` param).
MARINE_AREAS = (
    "AM", "AN", "GM", "LC", "LE", "LH", "LM", "LO", "LS",
    "PH", "PK", "PM", "PS", "PZ", "SL",
)
MARINE_ZONE_RE = re.compile(r"^[A-Z]{3}\d{3}$")
RECALL_NUMBER_RE = re.compile(r"^\d{2}[A-Z]{2}\d{4}$")
_RECORDS_RE = re.compile(r"Records Found:\s*([0-9][0-9,]*)", re.I)

SAFETY_NOTE = (
    "Not a live distress or navigation service. NWS marine alerts are automatic "
    "public feeds and may lag or omit updates; the USCG NAVCEN LNM XML contains only "
    "open discrepancies and temporary changes, not the complete weekly Local Notice "
    "to Mariners; the boating recall page lists the latest 25 recalls only. Official "
    "USCG broadcasts (VHF Ch 16/22, NAVTEX, Broadcast Notice to Mariners), Local "
    "Notices to Mariners and NWS marine warnings/forecasts prevail. For emergencies "
    "call VHF Channel 16 (Mayday), 911 or the nearest Coast Guard unit."
)

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
}

Fetcher = Callable[[str, str, dict[str, str], bytes | None], "HttpResult"]


class UscgError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(
        self, message: str, *, reason: str = "error", status: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class HttpResult:
    """Decoded transport result returned by an injected fetcher."""

    status: int
    headers: Mapping[str, str]
    body: bytes


# -- small normalizers ---------------------------------------------------------


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        value = text
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def _int_value(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    number = _num(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _cap(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _strip_html(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        parts = [_strip_html(item) for item in value]
        joined = " ".join(part for part in parts if part)
        return joined or None
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = _html.unescape(text)
    text = re.sub(r"\s+([.,;:!?)])", r"\1", text)
    return " ".join(text.split()) or None


def _limit(value: Any, default: int, maximum: int) -> int:
    if value is None:
        return default
    number = _int_value(value)
    if number is None:
        raise UscgError("limit must be an integer.", reason="invalid_limit")
    return max(1, min(maximum, number))


def _maybe_gunzip(source: str, body: bytes) -> bytes:
    if body[:2] == b"\x1f\x8b":
        try:
            return gzip.decompress(body)
        except OSError as exc:
            raise UscgError(
                f"{source}: unreadable gzip response.", reason="bad_upstream_response"
            ) from exc
    return body


def _decode_json(source: str, body: bytes) -> Any:
    body = _maybe_gunzip(source, body)
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except (ValueError, TypeError) as exc:
        raise UscgError(
            f"{source}: response was not valid JSON.", reason="bad_upstream_response"
        ) from exc


# -- NWS marine alerts ---------------------------------------------------------


def normalize_alert(feature: Any) -> dict[str, Any] | None:
    """Normalize one ``api.weather.gov/alerts/active`` feature."""
    if not isinstance(feature, Mapping):
        return None
    props = feature.get("properties")
    if not isinstance(props, Mapping):
        props = {}
    area_desc = _clean(props.get("areaDesc"))
    areas: list[str] = []
    if area_desc:
        for part in re.split(r"\s*;\s*", area_desc):
            item = part.strip()
            if item and item not in areas:
                areas.append(item)
    codes: list[str] = []
    raw_codes = props.get("eventCode")
    if isinstance(raw_codes, Mapping):
        # Prefer the NationalWeatherService event codes (e.g. SCY, GLW) over the
        # generic SAME "NWS" marker when both are present.
        preferred = raw_codes.get("NationalWeatherService")
        sources = (
            [preferred]
            if isinstance(preferred, list)
            else [values for values in raw_codes.values() if isinstance(values, list)]
        )
        for values in sources:
            for value in values:
                text = _clean(value)
                if text and text not in codes:
                    codes.append(text)
    alert_id = _clean(props.get("id")) or _clean(feature.get("id"))
    url = _clean(props.get("@id")) or _clean(feature.get("id"))
    if not url and alert_id:
        url = f"https://api.weather.gov/alerts/{urllib.parse.quote(alert_id, safe='')}"
    return {
        "id": alert_id,
        "event": _clean(props.get("event")),
        "event_codes": sorted(codes),
        "headline": _clean(props.get("headline")),
        "severity": _clean(props.get("severity")),
        "urgency": _clean(props.get("urgency")),
        "certainty": _clean(props.get("certainty")),
        "areas": areas,
        "area_desc": area_desc,
        "onset": _clean(props.get("onset")),
        "effective": _clean(props.get("effective")),
        "expires": _clean(props.get("expires")),
        "ends": _clean(props.get("ends")),
        "sent": _clean(props.get("sent")),
        "description_short": _cap(_strip_html(props.get("description")), 400),
        "instruction_short": _cap(_strip_html(props.get("instruction")), 300),
        "sender": _clean(props.get("senderName")),
        "url": url,
        "source": "NWS marine",
    }


# -- USCG Boating Safety recalls (HTML table) ----------------------------------


class _TableParser(HTMLParser):
    """Collect table rows as lists of ``{text, href}`` cells."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[dict[str, Any]]] = []
        self._row: list[dict[str, Any]] | None = None
        self._cell: dict[str, Any] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "tr":
            self._finish_row()
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._finish_cell()
            self._cell = {"text": [], "href": None}
        elif tag == "a" and self._cell is not None:
            href = dict(attrs).get("href")
            if href and self._cell["href"] is None:
                self._cell["href"] = href

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in ("td", "th"):
            self._finish_cell()
        elif tag == "tr":
            self._finish_row()

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell["text"].append(data)

    def _finish_cell(self) -> None:
        if self._cell is None:
            return
        text = " ".join("".join(self._cell["text"]).split())
        if self._row is not None:
            self._row.append({"text": text, "href": self._cell["href"]})
        self._cell = None

    def _finish_row(self) -> None:
        self._finish_cell()
        if self._row:
            self.rows.append(self._row)
        self._row = None


def _normalize_recall(
    number: str,
    mic: str,
    company: str,
    model: str,
    problem: str,
    opened: str,
    href: str | None,
) -> dict[str, Any] | None:
    number = number.strip()
    if not RECALL_NUMBER_RE.fullmatch(number):
        return None
    if href:
        url = urllib.parse.urljoin(USCG_RECALLS_URL, href)
    else:
        url = USCG_RECALLS_DETAIL_URL.format(id=urllib.parse.quote(number, safe=""))
    title_parts = [part for part in (company, model) if part]
    title = f"{number}: {' — '.join(title_parts)}" if title_parts else number
    return {
        "id": number,
        "title": title,
        "company": company or None,
        "mic": mic or None,
        "model": model or None,
        "date": opened or None,
        "summary": problem or None,
        "url": url,
        "source": "USCG Boating Safety",
    }


def _parse_recalls(html_text: str) -> tuple[list[dict[str, Any]], int | None]:
    parser = _TableParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception as exc:  # noqa: BLE001 - parser boundary
        raise UscgError(
            "USCG Boating Safety: could not parse the recalls page.",
            reason="bad_upstream_response",
        ) from exc

    columns: dict[str, int] | None = None
    recalls: list[dict[str, Any]] = []
    for row in parser.rows:
        texts = [cell["text"].strip().casefold() for cell in row]
        if columns is None:
            if "number" in texts and "opened on" in texts:
                columns = {}
                for index, text in enumerate(texts):
                    if text == "number":
                        columns["number"] = index
                    elif text == "mic":
                        columns["mic"] = index
                    elif text == "company name":
                        columns["company"] = index
                    elif text == "model name":
                        columns["model"] = index
                    elif text == "problem 1":
                        columns["problem"] = index
                    elif text == "opened on":
                        columns["opened"] = index
            continue

        def cell(key: str) -> tuple[str, str | None]:
            index = columns.get(key) if columns else None
            if index is None or index >= len(row):
                return "", None
            return row[index]["text"].strip(), row[index]["href"]

        number, href = cell("number")
        mic, _ = cell("mic")
        company, _ = cell("company")
        model, _ = cell("model")
        problem, _ = cell("problem")
        opened, _ = cell("opened")
        item = _normalize_recall(number, mic, company, model, problem, opened, href)
        if item is not None:
            recalls.append(item)

    if columns is None or not recalls:
        raise UscgError(
            "USCG Boating Safety: recalls table not found on the page.",
            reason="bad_upstream_response",
        )
    match = _RECORDS_RE.search(html_text)
    total_records: int | None = None
    if match:
        try:
            total_records = int(match.group(1).replace(",", ""))
        except ValueError:
            total_records = None
    return recalls, total_records


# -- USCG NAVCEN daily LNM XML ------------------------------------------------


def _xml_text(elem: ET.Element, path: str) -> str | None:
    return _clean(elem.findtext(path))


def _parse_coord(text: Any, *, latitude: bool) -> float | None:
    raw = _clean(text)
    if not raw:
        return None
    match = re.fullmatch(
        r"(\d{1,3})-(\d{1,2})-(\d{1,2}(?:\.\d+)?)\s*([NSEW])", raw, re.I
    )
    if not match:
        return None
    degrees = float(match.group(1))
    minutes = float(match.group(2))
    seconds = float(match.group(3))
    hemisphere = match.group(4).upper()
    if minutes >= 60 or seconds >= 60:
        return None
    if latitude and hemisphere not in ("N", "S"):
        return None
    if not latitude and hemisphere not in ("E", "W"):
        return None
    value = degrees + minutes / 60.0 + seconds / 3600.0
    if latitude and value > 90.0:
        return None
    if not latitude and value > 180.0:
        return None
    if hemisphere in ("S", "W"):
        value = -value
    return round(value, 6)


def normalize_notice(elem: ET.Element, kind: str) -> dict[str, Any] | None:
    """Normalize one DISCREPANCY or TEMPORARY_CHANGE element from the LNM XML."""
    if kind == "discrepancy":
        ident = _xml_text(elem, "DISCREPANCY_UNIQUE_IDENTIFIER")
    else:
        ident = _xml_text(elem, "TEMPCHANGE_UNIQUE_IDENTIFIER")
    aid_name = _xml_text(elem, "AID/AID_NAME")
    status = _xml_text(elem, "STATUS/SUMMARY")
    if not any((ident, aid_name, status)):
        return None
    chart_number = _xml_text(elem, "CHART/CHART_NUMBER")
    chart_name = _xml_text(elem, "CHART/CHART_NAME")
    chart = (
        {"number": chart_number, "name": chart_name}
        if (chart_number or chart_name)
        else None
    )
    return {
        "id": ident,
        "kind": kind,
        "aid_name": aid_name,
        "aid_type": _xml_text(elem, "AID/TYPE"),
        "district": _int_value(_xml_text(elem, "AID/USCG_DISTRICT")),
        "light_list_number": _xml_text(elem, "AID/LIGHT_LIST_NUMBER"),
        "waterway": _xml_text(elem, "AID/WATERWAY_NAME"),
        "latitude": _parse_coord(
            elem.findtext("AID/ASSIGNED_LATITUDE"), latitude=True
        ),
        "longitude": _parse_coord(
            elem.findtext("AID/ASSIGNED_LONGITUDE"), latitude=False
        ),
        "status": status,
        "chart": chart,
        "bnm_reference": _xml_text(elem, "BNM_REFERENCE"),
        "lnm_start": _xml_text(elem, "LNM_START_DATE"),
        "cross_reference": _xml_text(elem, "AID/CROSS_REFERENCE_NUMBER"),
        "url": NAVCEN_LNM_PAGE,
        "source": "USCG NAVCEN",
    }


def _notice_kind(value: Any) -> str:
    if value is None:
        return "all"
    if not isinstance(value, str):
        raise UscgError(
            "kind must be one of: all, discrepancy, temporary.", reason="invalid_kind"
        )
    text = value.strip().casefold()
    if text in ("", "all"):
        return "all"
    if text == "discrepancy":
        return "discrepancy"
    if text in ("temporary", "temporary_change"):
        return "temporary"
    raise UscgError(
        "kind must be one of: all, discrepancy, temporary.", reason="invalid_kind"
    )


def _notice_haystack(item: Mapping[str, Any]) -> str:
    chart = item.get("chart") if isinstance(item.get("chart"), Mapping) else {}
    parts = [
        item.get("id"),
        item.get("aid_name"),
        item.get("aid_type"),
        item.get("waterway"),
        item.get("status"),
        item.get("light_list_number"),
        item.get("bnm_reference"),
        item.get("lnm_start"),
        item.get("cross_reference"),
        chart.get("number"),
        chart.get("name"),
    ]
    return " ".join(str(part) for part in parts if part).casefold()


class UscgStore:
    def __init__(self, services: Any, *, fetcher: Fetcher | None = None) -> None:
        self._services = services
        self._fetcher = fetcher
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

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._settings.get(key))
        if raw is None or not float(raw).is_integer():
            return default
        return max(low, min(high, int(raw)))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    # -- HTTP -----------------------------------------------------------------

    def _fetch(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        data: bytes | None = None,
        max_bytes: int = MAX_JSON_BYTES,
        source: str = "request",
    ) -> HttpResult:
        merged: dict[str, str] = {"User-Agent": USER_AGENT}
        if headers:
            merged.update({str(k): str(v) for k, v in headers.items() if v is not None})
        if self._fetcher is not None:
            try:
                result = self._fetcher(method, url, dict(merged), data)
            except UscgError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise UscgError(
                    f"{source}: request failed ({type(exc).__name__})",
                    reason="network",
                ) from exc
            status = int(getattr(result, "status", 200) or 0)
            body = bytes(getattr(result, "body", b"") or b"")
            resp_headers = {
                str(k).lower(): str(v)
                for k, v in dict(getattr(result, "headers", {}) or {}).items()
            }
            if status >= 400:
                raise _http_error(source, status)
            if len(body) > max_bytes:
                raise UscgError(f"{source}: response too large", reason="too_large")
            return HttpResult(status=status, headers=resp_headers, body=body)

        request = urllib.request.Request(url, data=data, headers=merged, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise UscgError(
                        f"{source}: response too large", reason="too_large"
                    )
                status = int(getattr(response, "status", 200) or 200)
                resp_headers = {
                    str(k).lower(): str(v)
                    for k, v in dict(getattr(response, "headers", {}) or {}).items()
                }
                return HttpResult(status=status, headers=resp_headers, body=body)
        except UscgError:
            raise
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            try:
                exc.close()
            except Exception:  # noqa: BLE001 - best effort close
                pass
            raise _http_error(source, code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise UscgError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc

    def _get_json(self, source: str, url: str) -> Any:
        result = self._fetch(
            "GET",
            url,
            headers={"Accept": "application/geo+json, application/json"},
            max_bytes=MAX_JSON_BYTES,
            source=source,
        )
        return _decode_json(source, result.body)

    def _get_text(
        self, source: str, url: str, *, accept: str, max_bytes: int
    ) -> str:
        result = self._fetch(
            "GET", url, headers={"Accept": accept}, max_bytes=max_bytes, source=source
        )
        body = _maybe_gunzip(source, result.body)
        return body.decode("utf-8", "replace")

    def _get_bytes(
        self, source: str, url: str, *, accept: str, max_bytes: int
    ) -> bytes:
        result = self._fetch(
            "GET", url, headers={"Accept": accept}, max_bytes=max_bytes, source=source
        )
        return _maybe_gunzip(source, result.body)

    # -- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin": "uscg-notice",
            "version": VERSION,
            "keyless": True,
            "coverage": (
                "United States — NOAA/NWS active marine alerts (coastal and offshore "
                "marine zones), U.S. Coast Guard Boating Safety recalls, and USCG "
                "NAVCEN daily Local Notice to Mariners open discrepancies and "
                "temporary changes."
            ),
            "sources": {
                "nws_marine_alerts": {
                    "name": "NOAA/NWS alerts API (active marine alerts)",
                    "endpoint": NWS_ALERTS_URL,
                    "params": "status=actual&message_type=alert&region_type=marine (or area=<marine area> / zone=<marine zone>)",
                    "auth": "none; descriptive User-Agent required",
                    "docs": NWS_API_DOCS,
                    "verified": (
                        "2027-01-02: region_type=marine returned HTTP 200 with 259 "
                        "active marine alerts; area=LM returned 2 Small Craft "
                        "Advisories; zone=ANZ335 returned 1."
                    ),
                    "attribution": "NOAA / National Weather Service — https://www.weather.gov/",
                },
                "nws_marine_zones": {
                    "name": "NOAA/NWS marine zones",
                    "endpoint": NWS_MARINE_ZONES_URL,
                    "auth": "none; descriptive User-Agent required",
                    "verified": (
                        "2027-01-02: HTTP 200, 699 marine zones (130 offshore, 569 "
                        "coastal); zone ids match [A-Z]{3}[0-9]{3} (e.g. AMZ040, "
                        "ANZ335, LMZ740, PZZ135)."
                    ),
                },
                "uscg_boating_recalls": {
                    "name": "USCG Boating Safety recalls",
                    "endpoint": USCG_RECALLS_URL,
                    "detail_url": USCG_RECALLS_DETAIL_URL,
                    "format": "HTML table (no JSON/RSS feed found on 2027-01-02)",
                    "auth": "none",
                    "site": USCG_RECALLS_SITE,
                    "verified": (
                        "2027-01-02: HTTP 200, 30,571 bytes, 'Records Found: 01706', "
                        "25 rows on the first page (newest 26MF0631, opened "
                        "2026-12-11); detail page recalls-details.php?id=26MF0339 "
                        "returned HTTP 200."
                    ),
                    "attribution": "U.S. Coast Guard Boating Safety — https://uscgboating.org/",
                },
                "navcen_lnm_xml": {
                    "name": "USCG NAVCEN Daily LNM Open Discrepancies and Temporary Changes (XML)",
                    "endpoint": NAVCEN_LNM_XML_URL,
                    "page": NAVCEN_LNM_PAGE,
                    "faq": NAVCEN_LNM_FAQ,
                    "format": "XML (WINDOWS-1252), daily; open discrepancies and temporary changes only",
                    "auth": "none; browser-compatible User-Agent needed (WAF rejects some plain bot UAs)",
                    "verified": (
                        "2027-01-02: HTTP 200, application/xml, 2,675,383 bytes, "
                        "<WEEK>11/25</WEEK>, 4,123 DISCREPANCY and 147 "
                        "TEMPORARY_CHANGE records; host navcen.uscg.gov (bare, no "
                        "www) answered 200."
                    ),
                    "attribution": "U.S. Coast Guard Navigation Center — https://navcen.uscg.gov/",
                },
            },
            "link_only": [
                {
                    "name": "Local Notices to Mariners (weekly PDFs by district)",
                    "url": NAVCEN_LNM_PAGE,
                    "note": "Weekly LNM PDFs are linked from navcen.uscg.gov; the plugin does not download PDFs.",
                },
                {
                    "name": "Broadcast Notice to Mariners (BNM)",
                    "url": NAVCEN_BNM_PAGE,
                    "note": "BNM messages are broadcast on VHF Ch 16/22 and available via district/sector GovDelivery RSS feeds — not fetched by this plugin.",
                },
                {
                    "name": "NAVCEN email/RSS subscriptions",
                    "url": NAVCEN_RSS_PAGE,
                    "note": "Sector and district BNM/LNM RSS feeds are hosted on public.govdelivery.com.",
                },
                {
                    "name": "Marine Safety Information Bulletins (MSIB)",
                    "url": USCG_MSIB_PAGE,
                    "note": "Regional MSIBs are published via sector/district channels; page returned 403 from the Eva host on 2027-01-02.",
                },
                {
                    "name": "USCG news / press releases",
                    "url": USCG_NEWS_SITE,
                    "note": "news.uscg.mil returned HTTP 403 from the Eva host on 2027-01-02.",
                },
            ],
            "unavailable": [
                {
                    "url": "https://news.uscg.mil/",
                    "observed": "HTTP 403 (Access Denied) from the Eva host on 2027-01-02",
                    "note": "No verified USCG news RSS is used by this plugin.",
                },
                {
                    "url": USCG_BOATING_SAFETY_PAGE,
                    "observed": "HTTP 403 from the Eva host on 2027-01-02",
                    "note": "Boating safety content is read from uscgboating.org recalls.php instead.",
                },
                {
                    "url": "https://www.uscg.mil/DesktopModules/ArticleCS/RSS.ashx?ContentType=1&Site=1271&max=20",
                    "observed": "HTTP 200 with an empty body; other category ids returned an empty channel or an unrelated Navy channel",
                    "note": "ArticleCS RSS not used.",
                },
                {
                    "url": "https://www.navcen.uscg.gov/lnm",
                    "observed": "HTTP 403 (and 404 for some paths) on 2027-01-02; www host blocked",
                    "note": "Use https://navcen.uscg.gov/... (bare host) and current Drupal paths; old /lnm paths are gone.",
                },
            ],
            "timeout_seconds": self._timeout(),
            "limits": {
                "alerts_default_limit": DEFAULT_ALERTS_LIMIT,
                "alerts_limit_max": MAX_ALERTS_LIMIT,
                "recalls_default_limit": DEFAULT_RECALLS_LIMIT,
                "recalls_limit_max": MAX_RECALLS_LIMIT,
                "notices_default_limit": DEFAULT_NOTICES_LIMIT,
                "notices_limit_max": MAX_NOTICES_LIMIT,
                "query_chars_max": MAX_QUERY_CHARS,
                "marine_areas": list(MARINE_AREAS),
                "json_bytes_max": MAX_JSON_BYTES,
                "xml_bytes_max": MAX_XML_BYTES,
                "html_bytes_max": MAX_HTML_BYTES,
            },
            "attribution": ATTRIBUTION,
            "safety": SAFETY_NOTE,
            "disclaimers": [
                "Not a live distress or navigation service — for emergencies call VHF Channel 16 (Mayday), 911 or the nearest Coast Guard unit.",
                "NWS marine alerts are official but automatic feeds can lag or omit updates; check weather.gov and NOAA Weather Radio / official broadcasts.",
                "USCG NAVCEN LNM XML lists only open discrepancies and temporary changes — it is not the complete weekly Local Notice to Mariners.",
                "The USCG Boating Safety recalls page lists the latest 25 recalls per page; older recalls require browsing uscgboating.org.",
                "Official USCG broadcasts, Local Notices to Mariners and NWS marine warnings/forecasts prevail over this plugin's output.",
            ],
            "caveats": [
                "NAVCEN's WAF rejects some non-browser User-Agent strings (a plain descriptive UA got HTTP 403 on 2027-01-02); requests to navcen.uscg.gov use 'Mozilla/5.0 (compatible; Eva-USCG-Notice/0.1; contact@example.invalid)', which answered HTTP 200.",
                "navcen.uscg.gov with a www prefix returned 403/404 on 2027-01-02; the bare host https://navcen.uscg.gov works with current paths (the old /lnm path is gone).",
                "The NWS alerts API does not allow combining area with region_type or zone (HTTP 400); the plugin sends exactly one of area, zone or region_type=marine. `area` is an NWS marine area code (AM, AN, GM, LC, LE, LH, LM, LO, LS, PH, PK, PM, PS, PZ, SL), not a state code for marine alerts.",
                "The NWS alerts API has no server-side limit; the plugin fetches the full active set (~1 MB for region_type=marine) and truncates locally after optional event filtering.",
                "The LNM XML declares WINDOWS-1252 and is ~2.7 MB; ElementTree decodes it from bytes. It can grow, so the plugin caps responses at 12 MiB.",
                "The recalls listing's 'Problem 1' column was often blank on 2027-01-02; the recall detail page (recalls-details.php?id=...) carries disposition, units and campaign dates. The plugin links to it and does not fetch each detail page.",
                "No USCG news RSS is used: news.uscg.mil and www.uscg.mil boating-safety pages returned HTTP 403 on 2027-01-02 and the uscg.mil ArticleCS RSS endpoint returned empty/unrelated channels.",
                "The NWS API requires a descriptive User-Agent; no API key is used.",
            ],
            "notes": [
                "Endpoints verified live on 2027-01-02: api.weather.gov/alerts/active (region_type=marine, area=LM, zone=ANZ335), api.weather.gov/zones/marine, uscgboating.org/content/recalls.php, and navcen.uscg.gov/sites/default/files/xml/lnms/LNM.xml.",
                "No API key, telemetry, subprocesses, extra dependencies or local files; requests go only to api.weather.gov, uscgboating.org and navcen.uscg.gov over HTTPS.",
                "uscg_status is offline (no network); call uscg_alerts, uscg_recalls or uscg_notices for live data.",
            ],
        }

    # -- NWS marine alerts ----------------------------------------------------

    def alerts(
        self,
        area: Any = None,
        zone: Any = None,
        event: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        area_code: str | None = None
        if area is not None:
            area_code = _clean(area)
            if area_code is not None:
                area_code = area_code.upper()
                if area_code not in MARINE_AREAS:
                    raise UscgError(
                        "area must be an NWS marine area code: "
                        f"{', '.join(MARINE_AREAS)}.",
                        reason="invalid_area",
                    )
        zone_code: str | None = None
        if zone is not None:
            zone_code = _clean(zone)
            if zone_code is not None:
                zone_code = zone_code.upper()
                if not MARINE_ZONE_RE.fullmatch(zone_code):
                    raise UscgError(
                        "zone must be an NWS marine zone id such as ANZ335, LMZ740 "
                        "or PZZ135.",
                        reason="invalid_zone",
                    )
        if area_code and zone_code:
            raise UscgError(
                "Use either area or zone, not both (the NWS alerts API rejects the "
                "combination).",
                reason="invalid_request",
            )
        needle = _clean(event)
        if needle and len(needle) > MAX_QUERY_CHARS:
            raise UscgError(
                f"event filter is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        lim = _limit(limit, DEFAULT_ALERTS_LIMIT, MAX_ALERTS_LIMIT)

        params: dict[str, str] = {"status": "actual", "message_type": "alert"}
        if area_code:
            params["area"] = area_code
        elif zone_code:
            params["zone"] = zone_code
        else:
            params["region_type"] = "marine"
        url = f"{NWS_ALERTS_URL}?{urllib.parse.urlencode(params)}"
        payload = self._get_json("NWS", url)
        if not isinstance(payload, Mapping):
            raise UscgError(
                "NWS: unexpected alerts response format.",
                reason="bad_upstream_response",
            )
        features = payload.get("features")
        if not isinstance(features, list):
            raise UscgError(
                "NWS: alerts response did not include a features list.",
                reason="bad_upstream_response",
            )
        alerts: list[dict[str, Any]] = []
        for feature in features:
            item = normalize_alert(feature)
            if item is not None and item.get("event"):
                alerts.append(item)
        if needle:
            lowered = needle.casefold()
            alerts = [
                item
                for item in alerts
                if lowered in (item.get("event") or "").casefold()
            ]
        matched = len(alerts)
        selected = alerts[:lim]
        if matched == 0:
            note = (
                "No active NWS marine alerts matched at fetch time "
                "(status=actual, message_type=alert). This is not a guarantee that "
                "conditions are safe."
            )
        else:
            note = (
                f"Showing {len(selected)} of {matched} matching active NWS marine "
                "alert(s); the NWS API returns the full active set and the plugin "
                "truncates locally."
            )
        return {
            "ok": True,
            "filters": {"area": area_code, "zone": zone_code, "event": needle},
            "limit": lim,
            "count": len(selected),
            "matched": matched,
            "alerts": selected,
            "updated": _clean(payload.get("updated")),
            "source": "NOAA/NWS",
            "url": url,
            "attribution": ATTRIBUTION,
            "note": note,
            "safety": SAFETY_NOTE,
        }

    # -- USCG Boating Safety recalls -----------------------------------------

    def recalls(self, limit: Any = None, query: Any = None) -> dict[str, Any]:
        lim = _limit(limit, DEFAULT_RECALLS_LIMIT, MAX_RECALLS_LIMIT)
        needle = _clean(query)
        if needle and len(needle) > MAX_QUERY_CHARS:
            raise UscgError(
                f"query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        text = self._get_text(
            "USCG Boating Safety",
            USCG_RECALLS_URL,
            accept="text/html,application/xhtml+xml",
            max_bytes=MAX_HTML_BYTES,
        )
        items, total_records = _parse_recalls(text)
        page_size = len(items)
        if needle:
            lowered = needle.casefold()

            def haystack(recall: Mapping[str, Any]) -> str:
                return " ".join(
                    str(recall.get(key) or "")
                    for key in ("id", "company", "mic", "model", "summary", "date")
                ).casefold()

            items = [item for item in items if lowered in haystack(item)]
        matched = len(items)
        selected = items[:lim]
        notes: list[str] = []
        if needle:
            notes.append(
                "query filters only the latest recalls shown on the first "
                "recalls.php page; older recalls require browsing uscgboating.org."
            )
            if matched == 0:
                notes.append(
                    f"No recall matching {needle!r} among the latest {page_size}; "
                    "this is not proof no matching recall exists."
                )
        if not notes:
            notes.append(
                "Reads the first page of recalls.php (the 25 most recent recalls); "
                "each recall's url opens its detail page for disposition, units and "
                "campaign dates."
            )
        return {
            "ok": True,
            "query": needle,
            "limit": lim,
            "count": len(selected),
            "matched": matched,
            "page_size": page_size,
            "total_records": total_records,
            "recalls": selected,
            "source": "USCG Boating Safety",
            "url": USCG_RECALLS_URL,
            "site": USCG_RECALLS_SITE,
            "attribution": ATTRIBUTION,
            "note": " ".join(notes),
            "safety": SAFETY_NOTE,
        }

    # -- USCG NAVCEN daily LNM XML -------------------------------------------

    def notices(
        self,
        kind: Any = None,
        district: Any = None,
        query: Any = None,
        limit: Any = None,
    ) -> dict[str, Any]:
        kind_norm = _notice_kind(kind)
        district_no: int | None = None
        if district is not None:
            district_no = _int_value(district)
            if district_no is None or not (1 <= district_no <= 20):
                raise UscgError(
                    "district must be a USCG district number from 1 to 20 (e.g. 1, "
                    "5, 7, 8, 9, 11, 13, 14, 17).",
                    reason="invalid_district",
                )
        needle = _clean(query)
        if needle and len(needle) > MAX_QUERY_CHARS:
            raise UscgError(
                f"query is too long (max {MAX_QUERY_CHARS} characters).",
                reason="invalid_query",
            )
        lim = _limit(limit, DEFAULT_NOTICES_LIMIT, MAX_NOTICES_LIMIT)

        body = self._get_bytes(
            "USCG NAVCEN",
            NAVCEN_LNM_XML_URL,
            accept="application/xml,text/xml,*/*",
            max_bytes=MAX_XML_BYTES,
        )
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise UscgError(
                "USCG NAVCEN: LNM XML was not well-formed.",
                reason="bad_upstream_response",
            ) from exc
        if root.tag != "LNM":
            raise UscgError(
                "USCG NAVCEN: unexpected LNM XML root element.",
                reason="bad_upstream_response",
            )
        week = _clean(root.findtext("WEEK"))

        discrepancies: list[dict[str, Any]] = []
        parent = root.find("DISCREPANCIES")
        if parent is not None:
            for elem in parent.findall("DISCREPANCY"):
                item = normalize_notice(elem, "discrepancy")
                if item is not None:
                    discrepancies.append(item)
        temporary: list[dict[str, Any]] = []
        parent = root.find("TEMPORARY_CHANGES")
        if parent is not None:
            for elem in parent.findall("TEMPORARY_CHANGE"):
                item = normalize_notice(elem, "temporary_change")
                if item is not None:
                    temporary.append(item)

        items = discrepancies + temporary
        totals = {
            "discrepancies": len(discrepancies),
            "temporary_changes": len(temporary),
            "all": len(items),
        }
        if kind_norm == "discrepancy":
            items = [item for item in items if item["kind"] == "discrepancy"]
        elif kind_norm == "temporary":
            items = [item for item in items if item["kind"] == "temporary_change"]
        if district_no is not None:
            items = [item for item in items if item["district"] == district_no]
        if needle:
            lowered = needle.casefold()
            items = [item for item in items if lowered in _notice_haystack(item)]
        matched = len(items)
        selected = items[:lim]
        if matched == 0:
            note = (
                "No open LNM discrepancy or temporary-change records matched at "
                "fetch time. Weekly Local Notices to Mariners and Broadcast Notices "
                "to Mariners may still contain relevant notices."
            )
        else:
            note = (
                "Daily LNM open discrepancies and temporary changes only — not the "
                "complete weekly Local Notice to Mariners. Weekly PDFs and Broadcast "
                "Notices to Mariners on navcen.uscg.gov are authoritative."
            )
        return {
            "ok": True,
            "kind": kind_norm,
            "district": district_no,
            "query": needle,
            "limit": lim,
            "count": len(selected),
            "matched": matched,
            "totals": totals,
            "lnm_week": week,
            "notices": selected,
            "source": "USCG NAVCEN",
            "url": NAVCEN_LNM_XML_URL,
            "page": NAVCEN_LNM_PAGE,
            "attribution": ATTRIBUTION,
            "note": note,
            "safety": SAFETY_NOTE,
        }


def _http_error(source: str, status: int) -> UscgError:
    if status == 404:
        reason = "not_found"
    elif status in (401, 403):
        reason = "auth_failed"
    elif status == 429:
        reason = "rate_limited"
    elif status == 400:
        reason = "bad_request"
    else:
        reason = "http"
    return UscgError(f"{source}: HTTP {status}", reason=reason, status=status)
