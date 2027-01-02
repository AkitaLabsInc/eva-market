"""NOAA/NHC tropical cyclone data for the storm-belt plugin.

Keyless public HTTPS sources (verified live on 2027-01-02, off-season):

- NHC CurrentStorms JSON: https://www.nhc.noaa.gov/CurrentStorms.json
  (shape verified against NHC's official JSON reference and NHC's archived
  CurrentStorms snapshots, e.g. EP222026 Vance on 2026-10-23).
- NHC GIS RSS feeds: https://www.nhc.noaa.gov/gis-at.xml (Atlantic),
  gis-ep.xml (Eastern Pacific), gis-cp.xml (Central Pacific). The channel
  ``pubDate`` is used as feed freshness.
- NHC Tropical Weather Outlook text products, published inside a ``<pre>``
  block on documented text-product pages:
  MIATWOAT (Atlantic), MIATWOEP (Eastern Pacific), HFOTWOCP (Central Pacific).
- NHC 5-day forecast track KMZ linked from CurrentStorms.json
  ``forecastTrack.kmzFile``: a ZIP archive containing KML whose Point
  placemarks carry the forecast hour, valid-time label, coordinates and
  maximum wind. URLs from CurrentStorms are accepted only on the NHC HTTPS
  host allowlist before they are fetched.
- NWS active alerts API filtered to tropical cyclone watches/warnings:
  https://api.weather.gov/alerts/active (queried by ``area`` or ``point``).

The store accepts an injected ``fetcher(url, headers)`` returning decoded JSON
(dict), text (str) or raw bytes; tests never touch the network. Production uses
stdlib ``urllib`` with a timeout and a descriptive User-Agent. No API keys,
files, cache, subprocesses or telemetry are used.
"""
from __future__ import annotations

import html
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Callable

USER_AGENT = "EvaStormBelt/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_KML_BYTES = 1024 * 1024
MAX_KMZ_ENTRIES = 256

CURRENT_STORMS_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"
NHC_HOSTS = frozenset(
    {"www.nhc.noaa.gov", "nhc.noaa.gov", "www.hurricanes.gov", "hurricanes.gov"}
)

BASINS = ("atlantic", "east_pacific", "central_pacific")
BASIN_ORDER = {"atlantic": 0, "east_pacific": 1, "central_pacific": 2, "unknown": 3}

GIS_FEED_URLS = {
    "atlantic": "https://www.nhc.noaa.gov/gis-at.xml",
    "east_pacific": "https://www.nhc.noaa.gov/gis-ep.xml",
    "central_pacific": "https://www.nhc.noaa.gov/gis-cp.xml",
}
OUTLOOK_URLS = {
    "atlantic": "https://www.nhc.noaa.gov/text/MIATWOAT.shtml",
    "east_pacific": "https://www.nhc.noaa.gov/text/MIATWOEP.shtml",
    "central_pacific": "https://www.nhc.noaa.gov/text/HFOTWOCP.shtml",
}
OUTLOOK_PRODUCTS = {
    "atlantic": "MIATWOAT",
    "east_pacific": "MIATWOEP",
    "central_pacific": "HFOTWOCP",
}
SEASON_WINDOWS = {
    "atlantic": ((6, 1), (11, 30)),
    "east_pacific": ((5, 15), (11, 30)),
    "central_pacific": ((6, 1), (11, 30)),
}
SEASON_LABELS = {
    "atlantic": "Atlantic",
    "east_pacific": "Eastern Pacific",
    "central_pacific": "Central Pacific",
}
SEASON_RANGES = {
    "atlantic": "Jun 1-Nov 30",
    "east_pacific": "May 15-Nov 30",
    "central_pacific": "Jun 1-Nov 30",
}

NWS_ALERTS_URL = "https://api.weather.gov/alerts/active"
TROPICAL_EVENTS = (
    "Hurricane Warning",
    "Hurricane Watch",
    "Tropical Storm Warning",
    "Tropical Storm Watch",
    "Storm Surge Warning",
    "Storm Surge Watch",
)
_TROPICAL_EVENTS_LOWER = frozenset(event.lower() for event in TROPICAL_EVENTS)

CLASSIFICATION_NAMES = {
    "TD": "Tropical Depression",
    "STD": "Subtropical Depression",
    "TS": "Tropical Storm",
    "HU": "Hurricane",
    "STS": "Subtropical Storm",
    "PTC": "Post-Tropical Cyclone",
    "TY": "Typhoon",
    "PC": "Potential Tropical Cyclone",
}
SEVERITY_ORDER = {"extreme": 0, "severe": 1, "moderate": 2, "minor": 3, "unknown": 4}
SEVERITY_ALIASES = {
    "extreme": "extreme",
    "severe": "severe",
    "moderate": "moderate",
    "minor": "minor",
    "unknown": "unknown",
}
COMPASS_POINTS = (
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
)
MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}
WMO_HEADER_RE = re.compile(r"^[A-Z]{4}\d{2}\s+[A-Z]{4}\s+\d{6}$")
OUTLOOK_DATE_RE = re.compile(
    r"\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+"
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+"
    r"(\d{1,2})\s+(\d{4})\b"
)
STATE_RE = re.compile(r"^[A-Z]{2}$")

DEFAULTS: dict[str, Any] = {
    "request_timeout_seconds": 15,
    "max_results": 50,
}

Fetcher = Callable[[str, dict[str, str]], Any]


class StormError(RuntimeError):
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


def _int_or_none(value: Any) -> int | None:
    number = _num(value)
    return int(number) if number is not None and float(number).is_integer() else None


def _iso_z(value: Any) -> str | None:
    """Normalize an ISO8601 timestamp to UTC ``YYYY-MM-DDTHH:MM:SSZ`` when possible."""
    text = _clean(value)
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def compass_point(degrees: Any) -> str | None:
    value = _num(degrees)
    if value is None:
        return None
    index = int((float(value) % 360.0) / 22.5 + 0.5) % 16
    return COMPASS_POINTS[index]


def normalize_severity(value: Any) -> str:
    text = _clean(value)
    if not text:
        return "unknown"
    return SEVERITY_ALIASES.get(text.lower(), "unknown")


def _allowed_nhc_url(value: Any) -> str | None:
    """Return the URL only when it is HTTPS on an official NHC host."""
    text = _clean(value)
    if not text:
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname not in NHC_HOSTS:
        return None
    if parts.username or parts.password or parts.port:
        return None
    return text


def _coord_label(lat: float, lon: float) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"{abs(lat):.1f}{ns}, {abs(lon):.1f}{ew}"


def _coords_from_text(lat_text: str | None, lon_text: str | None) -> tuple[float, float] | None:
    if not lat_text or not lon_text:
        return None
    lat_m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([NS])\s*$", lat_text, re.I)
    lon_m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([EW])\s*$", lon_text, re.I)
    if not lat_m or not lon_m:
        return None
    lat = float(lat_m.group(1)) * (1 if lat_m.group(2).upper() == "N" else -1)
    lon = float(lon_m.group(1)) * (1 if lon_m.group(2).upper() == "E" else -1)
    return lat, lon


def _basin_of(storm_id: str, bin_number: str | None) -> str:
    prefix = storm_id.lower()
    if prefix.startswith("al"):
        return "atlantic"
    if prefix.startswith("ep"):
        return "east_pacific"
    if prefix.startswith("cp"):
        return "central_pacific"
    bin_prefix = (bin_number or "").lower()
    if bin_prefix.startswith("at"):
        return "atlantic"
    if bin_prefix.startswith("ep"):
        return "east_pacific"
    if bin_prefix.startswith("cp"):
        return "central_pacific"
    return "unknown"


def _movement(direction_deg: Any, speed_mph: Any) -> dict[str, Any] | None:
    direction = _num(direction_deg)
    speed = _num(speed_mph)
    if direction is None and speed is None:
        return None
    compass = compass_point(direction) if direction is not None else None
    parts: list[str] = []
    if compass:
        parts.append(compass)
    if speed is not None:
        parts.append(f"at {float(speed):g} mph")
    text = " ".join(parts) if parts else None
    if speed == 0 and not compass:
        text = "stationary"
    return {
        "direction_deg": direction,
        "direction": compass,
        "speed_mph": speed,
        "text": text,
    }


def _track_block(raw_block: Any) -> dict[str, Any] | None:
    if not isinstance(raw_block, dict):
        return None
    raw_kmz = raw_block.get("kmzFile")
    kmz = _allowed_nhc_url(raw_kmz)
    raw_zip = raw_block.get("zipFile")
    zip_url = _allowed_nhc_url(raw_zip)
    block: dict[str, Any] = {
        "adv_num": _clean(raw_block.get("advNum")),
        "issuance": _iso_z(raw_block.get("issuance")),
        "zip_url": zip_url,
        "kmz_url": kmz,
    }
    if _clean(raw_kmz) and kmz is None:
        block["kmz_rejected"] = True
    if _clean(raw_zip) and zip_url is None:
        block["zip_rejected"] = True
    if not any(value for key, value in block.items() if key != "kmz_rejected"):
        if not block.get("kmz_rejected"):
            return None
    return block


def normalize_storm(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize one entry from NHC CurrentStorms.json."""
    public = raw.get("publicAdvisory") if isinstance(raw.get("publicAdvisory"), dict) else {}
    forecast_adv = (
        raw.get("forecastAdvisory") if isinstance(raw.get("forecastAdvisory"), dict) else {}
    )
    discussion = (
        raw.get("forecastDiscussion") if isinstance(raw.get("forecastDiscussion"), dict) else {}
    )
    graphics = (
        raw.get("forecastGraphics") if isinstance(raw.get("forecastGraphics"), dict) else {}
    )
    windprob = (
        raw.get("windSpeedProbabilities")
        if isinstance(raw.get("windSpeedProbabilities"), dict)
        else {}
    )

    storm_id = _clean(raw.get("id")) or _clean(raw.get("binNumber")) or "unknown"
    name = _clean(raw.get("name")) or storm_id
    bin_number = _clean(raw.get("binNumber"))
    classification = _clean(raw.get("classification"))

    lat = _num(raw.get("latitudeNumeric"))
    if lat is None:
        lat = _num(raw.get("latitude_numeric"))
    lon = _num(raw.get("longitudeNumeric"))
    if lon is None:
        lon = _num(raw.get("longitude_numeric"))
    if lat is None or lon is None:
        parsed = _coords_from_text(_clean(raw.get("latitude")), _clean(raw.get("longitude")))
        if parsed is not None:
            lat, lon = parsed
    position = None
    if (
        lat is not None
        and lon is not None
        and -90.0 <= float(lat) <= 90.0
        and -180.0 <= float(lon) <= 180.0
    ):
        position = {"lat": lat, "lon": lon, "label": _coord_label(float(lat), float(lon))}

    return {
        "id": storm_id,
        "name": name,
        "basin": _basin_of(storm_id, bin_number),
        "bin_number": bin_number,
        "classification": classification,
        "classification_name": CLASSIFICATION_NAMES.get((classification or "").upper()),
        "intensity_kt": _int_or_none(raw.get("intensity")),
        "pressure_mb": _int_or_none(raw.get("pressure")),
        "movement": _movement(raw.get("movementDir"), raw.get("movementSpeed")),
        "position": position,
        "advisory_time": _iso_z(public.get("issuance")) or _iso_z(raw.get("lastUpdate")),
        "last_update": _iso_z(raw.get("lastUpdate")),
        "public_advisory_url": _allowed_nhc_url(public.get("url")),
        "forecast_advisory_url": _allowed_nhc_url(forecast_adv.get("url")),
        "discussion_url": _allowed_nhc_url(discussion.get("url")),
        "wind_probabilities_url": _allowed_nhc_url(windprob.get("url")),
        "graphics_url": _allowed_nhc_url(graphics.get("url")),
        "forecast_track": _track_block(raw.get("forecastTrack")),
        "track_cone": _track_block(raw.get("trackCone")),
    }


def season_info(now: datetime) -> dict[str, dict[str, Any]]:
    """Official NHC season windows evaluated for the given UTC moment."""
    month_day = (now.month, now.day)
    out: dict[str, dict[str, Any]] = {}
    for basin in BASINS:
        start, end = SEASON_WINDOWS[basin]
        out[basin] = {
            "in_season": start <= month_day <= end,
            "start": f"{start[0]:02d}-{start[1]:02d}",
            "end": f"{end[0]:02d}-{end[1]:02d}",
            "label": SEASON_LABELS[basin],
            "range": SEASON_RANGES[basin],
        }
    return out


def season_note(now: datetime, active_count: int) -> str:
    season = season_info(now)
    in_season = [basin for basin in BASINS if season[basin]["in_season"]]
    if in_season:
        bits = "; ".join(
            f"{SEASON_LABELS[basin]} ({SEASON_RANGES[basin]})" for basin in in_season
        )
        note = (
            f"In season: {bits}. NHC lists active cyclones in CurrentStorms.json "
            "while it is issuing advisories."
        )
    else:
        note = (
            "Off-season for all three NHC basins (Atlantic Jun 1-Nov 30; "
            "Eastern Pacific May 15-Nov 30; Central Pacific Jun 1-Nov 30). "
            "An empty CurrentStorms list is normal; NHC may still issue "
            "Special Tropical Weather Outlooks and off-season cyclones can occur."
        )
    if active_count == 0:
        note += " No active tropical cyclones are currently listed."
    return note


class _PreExtractor(HTMLParser):
    """Collect the text inside the first ``<pre>`` block of an NHC text page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.found = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "pre":
            self.found = True
            self.depth += 1
        elif self.depth and tag == "br":
            self.parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: Any) -> None:
        if self.depth and tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "pre" and self.depth:
            self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.depth:
            self.parts.append(data)


def extract_pre_text(page: str) -> str | None:
    parser = _PreExtractor()
    try:
        parser.feed(page)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed upstream HTML
        return None
    if not parser.found:
        return None
    text = "".join(parser.parts)
    return text if text.strip() else None


def clean_outlook_text(pre_text: str) -> str:
    """Drop the page's language link and keep the product text from its WMO header."""
    text = pre_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    start = None
    for index, line in enumerate(lines):
        if WMO_HEADER_RE.match(line.strip()):
            start = index
            break
    if start is not None:
        if start > 0 and lines[start - 1].strip() in ("000", "444"):
            start -= 1
        lines = lines[start:]
    else:
        while lines and lines[0].strip().lower() in ("en español", "in english", "en espanol"):
            lines.pop(0)
    return "\n".join(lines).strip()


def parse_outlook_meta(text: str, basin: str, product: str) -> dict[str, Any]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    wmo_header = None
    for line in lines[:5]:
        if WMO_HEADER_RE.match(line):
            wmo_header = line
            break
    awips_id = None
    for line in lines[:8]:
        if line in ("TWOAT", "TWOEP", "TWOCP", "TWOSAT", "TWOSEP", "TWOSCP"):
            awips_id = line
            break
    headline = None
    for line in lines[:12]:
        if line in ("Tropical Weather Outlook", "Special Tropical Weather Outlook") or line.startswith(
            "Special Tropical Weather Outlook issued"
        ):
            headline = line
            break
    issued_text = None
    issued_date = None
    for line in lines[:12]:
        match = OUTLOOK_DATE_RE.search(line)
        if match:
            issued_text = line
            month = MONTHS[match.group(1)]
            issued_date = f"{match.group(3)}-{month:02d}-{int(match.group(2)):02d}"
            break
    scope = None
    for line in lines[:14]:
        if line.startswith("For the "):
            scope = line
            break
    office = None
    for line in lines[:12]:
        if ("Hurricane Center" in line) and (line.startswith("NWS ") or line.startswith("Issued by NWS ")):
            office = line
            break
    lower = text.lower()
    off_season = any(
        marker in lower
        for marker in (
            "off-season",
            "will resume on",
            "last regularly scheduled tropical weather outlook",
            "issuance will resume",
        )
    )
    return {
        "wmo_header": wmo_header,
        "awips_id": awips_id or product,
        "headline": headline or "Tropical Weather Outlook",
        "office": office,
        "scope": scope,
        "issued_text": issued_text,
        "issued_date": issued_date,
        "off_season": off_season,
    }


def _local_name(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _first_child(element: ET.Element, name: str) -> ET.Element | None:
    for child in list(element):
        if _local_name(child.tag) == name:
            return child
    return None


def _strip_html_text(value: str) -> str:
    text = re.sub(r"<[^>]+>", " ", value or "")
    return " ".join(html.unescape(text).split())


def _parse_kml_coords(value: str | None) -> tuple[float, float] | None:
    text = (value or "").strip()
    if not text:
        return None
    first = text.split()[0]
    parts = first.split(",")
    if len(parts) < 2:
        return None
    try:
        lon = float(parts[0])
        lat = float(parts[1])
    except ValueError:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lon, lat


def _extended_data(placemark: ET.Element) -> dict[str, str]:
    ext_el = _first_child(placemark, "ExtendedData")
    if ext_el is None:
        return {}
    out: dict[str, str] = {}
    for data in ext_el.iter():
        if _local_name(data.tag) != "Data":
            continue
        name = data.attrib.get("name")
        value_el = _first_child(data, "value")
        if name and value_el is not None and value_el.text:
            cleaned = _clean(value_el.text)
            if cleaned:
                out[name] = cleaned
    return out


def parse_forecast_track_kmz(data: bytes) -> dict[str, Any]:
    """Parse NHC forecast-track KMZ bytes into normalized forecast points."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise StormError("forecast-track: KMZ response was empty", reason="bad_upstream_response")
    try:
        archive = zipfile.ZipFile(io.BytesIO(bytes(data)))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise StormError(
            "forecast-track: response was not a valid KMZ/ZIP archive",
            reason="bad_upstream_response",
        ) from exc
    try:
        with archive:
            entries = archive.infolist()
            if len(entries) > MAX_KMZ_ENTRIES:
                raise StormError(
                    "forecast-track: KMZ archive has too many entries", reason="too_large"
                )
            kmls = [
                entry
                for entry in entries
                if not entry.is_dir() and entry.filename.lower().endswith(".kml")
            ]
            if not kmls:
                raise StormError(
                    "forecast-track: KMZ contained no KML document",
                    reason="bad_upstream_response",
                )
            chosen = sorted(
                kmls,
                key=lambda entry: (
                    0 if entry.filename.lower().endswith("doc.kml") else 1,
                    entry.file_size,
                ),
            )[0]
            if chosen.file_size > MAX_KML_BYTES:
                raise StormError("forecast-track: KML document is too large", reason="too_large")
            raw_kml = archive.read(chosen)
    except StormError:
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
        raise StormError(
            "forecast-track: could not read KMZ archive", reason="bad_upstream_response"
        ) from exc
    try:
        root = ET.fromstring(raw_kml)
    except ET.ParseError as exc:
        raise StormError(
            "forecast-track: KML was not valid XML", reason="bad_upstream_response"
        ) from exc

    points: dict[int, dict[str, Any]] = {}
    meta: dict[str, Any] = {}
    for placemark in root.iter():
        if _local_name(placemark.tag) != "Placemark":
            continue
        description_el = _first_child(placemark, "description")
        description = _strip_html_text(description_el.text if description_el is not None else "")
        extended = _extended_data(placemark)
        if extended and not meta:
            meta = {
                "atcfid": extended.get("atcfid"),
                "advisory_num": extended.get("advisoryNum"),
                "public_advisory_time_text": extended.get("pubAdvTime"),
                "storm_type": extended.get("stormType"),
                "storm_name": extended.get("stormName"),
                "storm_label": extended.get("storm"),
                "basin_code": extended.get("basin"),
                "initial_location": extended.get("TCInitLocation"),
                "initial_max_wind_kt": _int_or_none(extended.get("maxWindKnots")),
            }
            meta = {key: value for key, value in meta.items() if value is not None}
        point_el = _first_child(placemark, "Point")
        if point_el is None:
            continue
        coords_el = _first_child(point_el, "coordinates")
        coords = _parse_kml_coords(coords_el.text if coords_el is not None else None)
        if coords is None:
            continue
        hour_match = re.search(r"(\d+)\s*hr\s+Forecast", description, re.I)
        if not hour_match:
            continue
        hour = int(hour_match.group(1))
        if hour <= 0:
            continue
        valid_match = re.search(
            r"Valid at:\s*(.*?)\s*(?:Location:|Maximum Wind:|$)", description, re.I
        )
        wind_match = re.search(r"Maximum Wind:\s*(\d+)\s*knots", description, re.I)
        gust_match = re.search(r"Wind Gusts:\s*(\d+)\s*knots", description, re.I)
        lon, lat = coords
        points.setdefault(
            hour,
            {
                "hour": hour,
                "valid_at": _clean(valid_match.group(1)) if valid_match else None,
                "lat": lat,
                "lon": lon,
                "max_wind_kt": int(wind_match.group(1)) if wind_match else None,
                "wind_gust_kt": int(gust_match.group(1)) if gust_match else None,
            },
        )
    ordered = [points[hour] for hour in sorted(points)]
    return {"points": ordered, "meta": meta}


def _rss_pubdate(xml_text: str) -> str | None:
    match = re.search(r"<pubDate>\s*(.*?)\s*</pubDate>", xml_text, re.S)
    if not match:
        return None
    raw = _clean(match.group(1))
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return raw
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class StormStore:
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

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        value = _int_or_none(self._settings.get(key, DEFAULTS[key]))
        if value is None:
            value = default
        return max(low, min(high, value))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 15, 1, 120))

    def _max_results(self) -> int:
        return self._int_setting("max_results", 50, 1, 200)

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), tz=UTC)

    # -- HTTP -----------------------------------------------------------------

    def _request(
        self,
        source: str,
        url: str,
        *,
        accept: str,
        max_bytes: int | None = None,
    ) -> bytes:
        limit = MAX_BODY_BYTES if max_bytes is None else max_bytes
        headers = {"User-Agent": USER_AGENT, "Accept": accept}
        if self._fetcher is not None:
            try:
                result = self._fetcher(url, headers)
            except StormError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                raise StormError(
                    f"{source}: request failed ({type(exc).__name__})", reason="network"
                ) from exc
            if isinstance(result, bytes):
                body = result
            elif isinstance(result, bytearray):
                body = bytes(result)
            elif isinstance(result, str):
                body = result.encode("utf-8")
            elif result is None:
                body = b""
            else:
                body = json.dumps(result).encode("utf-8")
            if len(body) > limit:
                raise StormError(f"{source}: response too large", reason="too_large")
            return body
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                body = response.read(limit + 1)
                if len(body) > limit:
                    raise StormError(f"{source}: response too large", reason="too_large")
                return body
        except StormError:
            raise
        except urllib.error.HTTPError as exc:
            raise StormError(f"{source}: HTTP {int(exc.code)}", reason="http") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise StormError(
                f"{source}: network error ({type(exc).__name__})", reason="network"
            ) from exc

    def _fetch_json(self, source: str, url: str, *, accept: str = "application/json") -> Any:
        body = self._request(source, url, accept=accept)
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise StormError(
                f"{source}: response was not valid JSON", reason="bad_upstream_response"
            ) from exc

    def _fetch_text(self, source: str, url: str, *, accept: str) -> str:
        return self._request(source, url, accept=accept).decode("utf-8", "replace")

    def _fetch_bytes(self, source: str, url: str, *, accept: str) -> bytes:
        return self._request(source, url, accept=accept)

    # -- source readers -------------------------------------------------------

    def current_storms(self) -> list[dict[str, Any]]:
        payload = self._fetch_json("current-storms", CURRENT_STORMS_URL)
        if not isinstance(payload, dict) or not isinstance(payload.get("activeStorms"), list):
            raise StormError(
                "current-storms: unexpected response format", reason="bad_upstream_response"
            )
        storms: list[dict[str, Any]] = []
        for raw in payload["activeStorms"]:
            if not isinstance(raw, dict):
                continue
            if not any(_clean(raw.get(key)) for key in ("id", "name", "binNumber")):
                continue
            storms.append(normalize_storm(raw))
        return storms

    # -- public operations ----------------------------------------------------

    def active(self, *, basin: str | None = None) -> dict[str, Any]:
        if basin is not None and basin not in BASINS:
            raise StormError(
                f"unsupported basin '{basin}'; use atlantic, east_pacific or central_pacific",
                reason="invalid_arguments",
            )
        all_storms = self.current_storms()
        storms = all_storms
        if basin is not None:
            storms = [storm for storm in all_storms if storm["basin"] == basin]
        storms = sorted(
            storms,
            key=lambda storm: (
                BASIN_ORDER.get(storm["basin"], 3),
                (storm["name"] or "").lower(),
                storm["id"],
            ),
        )
        now = self._now()
        season = season_info(now)
        note = season_note(now, len(all_storms))
        if basin is not None:
            if storms:
                note += f" Showing {len(storms)} active storm(s) in the {SEASON_LABELS[basin]} basin."
            elif all_storms:
                note += f" No active storms are listed in the {SEASON_LABELS[basin]} basin."
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "basin": basin or "all",
            "count": len(storms),
            "total_active": len(all_storms),
            "storms": storms,
            "season": season,
            "source": CURRENT_STORMS_URL,
            "note": note,
        }

    def status(self) -> dict[str, Any]:
        now = self._now()
        storms = self.current_storms()
        storms.sort(
            key=lambda storm: (
                BASIN_ORDER.get(storm["basin"], 3),
                (storm["name"] or "").lower(),
                storm["id"],
            )
        )
        errors: list[dict[str, str]] = []
        gis_published: str | None = None
        try:
            gis_xml = self._fetch_text(
                "gis-feed",
                GIS_FEED_URLS["atlantic"],
                accept="application/rss+xml, application/xml, text/xml",
            )
            gis_published = _rss_pubdate(gis_xml)
            if gis_published is None:
                errors.append(
                    {"source": "gis-feed", "error": "NHC GIS RSS feed had no pubDate"}
                )
        except StormError as exc:
            errors.append({"source": "gis-feed", "error": str(exc)})

        active_by_basin = {basin: 0 for basin in BASINS}
        for storm in storms:
            if storm["basin"] in active_by_basin:
                active_by_basin[storm["basin"]] += 1
        updates = [
            storm["last_update"] or storm["advisory_time"]
            for storm in storms
            if storm["last_update"] or storm["advisory_time"]
        ]
        latest_update = max(updates) if updates else None
        season = season_info(now)
        return {
            "ok": True,
            "plugin": "storm-belt",
            "version": "0.1.0",
            "fetched_at": iso_utc(self._clock()),
            "active_count": len(storms),
            "active_by_basin": active_by_basin,
            "active_storms": [
                {
                    "id": storm["id"],
                    "name": storm["name"],
                    "basin": storm["basin"],
                    "classification": storm["classification"],
                    "intensity_kt": storm["intensity_kt"],
                }
                for storm in storms
            ],
            "data_freshness": {
                "checked_at": iso_utc(self._clock()),
                "latest_storm_update": latest_update,
                "gis_feed_published": gis_published,
            },
            "season": season,
            "season_note": season_note(now, len(storms)),
            "feeds": {
                "current_storms": {
                    "url": CURRENT_STORMS_URL,
                    "format": "json",
                    "requires_key": False,
                    "coverage": "Active NHC/CPHC tropical cyclones (Atlantic, Eastern and Central North Pacific)",
                },
                "gis_rss": {
                    basin: {
                        "url": GIS_FEED_URLS[basin],
                        "format": "rss",
                        "requires_key": False,
                    }
                    for basin in BASINS
                },
                "outlooks": {
                    basin: {
                        "url": OUTLOOK_URLS[basin],
                        "product": OUTLOOK_PRODUCTS[basin],
                        "format": "text (inside <pre> on the NHC text page)",
                        "requires_key": False,
                    }
                    for basin in BASINS
                },
                "forecast_track": {
                    "format": "kmz (KML placemarks)",
                    "source": "CurrentStorms.json forecastTrack.kmzFile",
                    "requires_key": False,
                    "url_allowlist": sorted(NHC_HOSTS),
                },
                "nws_tropical_alerts": {
                    "url": NWS_ALERTS_URL,
                    "format": "geojson",
                    "events": list(TROPICAL_EVENTS),
                    "requires_key": False,
                    "coverage": "United States states, territories and coastal waters",
                },
            },
            "settings": {
                "request_timeout_seconds": self._int_setting(
                    "request_timeout_seconds", 15, 1, 120
                ),
                "max_results": self._max_results(),
            },
            "errors": errors,
            "notes": [
                "All feeds are keyless public HTTPS endpoints; no files, cache, telemetry or background polling.",
                "Off-season empty CurrentStorms results are normal; NHC still issues Special Tropical Weather Outlooks as conditions warrant.",
                "NHC text products are informational only; follow NHC advisories and local emergency officials for decisions.",
                "Forecast track points are parsed from NHC's public KMZ, not from the GIS shapefiles.",
            ],
        }

    def outlook(self, *, basin: str = "atlantic") -> dict[str, Any]:
        if basin not in BASINS:
            raise StormError(
                f"unsupported basin '{basin}'; use atlantic, east_pacific or central_pacific",
                reason="invalid_arguments",
            )
        url = OUTLOOK_URLS[basin]
        product = OUTLOOK_PRODUCTS[basin]
        page = self._fetch_text(
            f"outlook-{basin}", url, accept="text/html, text/plain;q=0.9, */*;q=0.1"
        )
        pre_text = extract_pre_text(page)
        if pre_text is None:
            raise StormError(
                f"outlook-{basin}: NHC page did not contain the expected <pre> text product",
                reason="bad_upstream_response",
            )
        text = clean_outlook_text(pre_text)
        if not text:
            raise StormError(
                f"outlook-{basin}: NHC text product was empty", reason="bad_upstream_response"
            )
        meta = parse_outlook_meta(text, basin, product)
        return {
            "ok": True,
            "basin": basin,
            "product": product,
            "source_url": url,
            "fetched_at": iso_utc(self._clock()),
            "wmo_header": meta["wmo_header"],
            "awips_id": meta["awips_id"],
            "headline": meta["headline"],
            "office": meta["office"],
            "scope": meta["scope"],
            "issued_text": meta["issued_text"],
            "issued_date": meta["issued_date"],
            "off_season": meta["off_season"],
            "text": text,
            "note": (
                "Official NHC Tropical Weather Outlook text reproduced as published "
                "(the page language link is removed). Off-season pages may show the last "
                "scheduled outlook or a Special Tropical Weather Outlook; always check "
                "issued_text. Informational only; follow NHC and local emergency officials."
            ),
        }

    def track(self, *, storm: str) -> dict[str, Any]:
        query = _clean(storm)
        if not query or len(query) > 64:
            raise StormError("storm id or name is required (1-64 characters)", reason="invalid_arguments")
        all_storms = self.current_storms()
        if not all_storms:
            raise StormError(
                "no active tropical cyclones in NHC CurrentStorms.json; no track is "
                "available (an empty list is normal off-season)",
                reason="no_active_storms",
            )
        needle = query.lower()
        matched = [
            item
            for item in all_storms
            if needle in (item["id"].lower(), (item["name"] or "").lower())
        ]
        if not matched:
            available = ", ".join(f"{item['name']} ({item['id']})" for item in all_storms)
            raise StormError(
                f"storm '{query}' is not active in NHC CurrentStorms.json (active: {available})",
                reason="not_found",
            )
        selected = matched[0]
        links = {
            "public_advisory_url": selected["public_advisory_url"],
            "forecast_advisory_url": selected["forecast_advisory_url"],
            "discussion_url": selected["discussion_url"],
            "wind_probabilities_url": selected["wind_probabilities_url"],
            "graphics_url": selected["graphics_url"],
        }
        disclosure = (
            "Forecast points are parsed from NHC's public forecast-track KMZ (KML "
            "Point placemarks) linked from CurrentStorms.json. valid_at is the "
            "local-time label printed by NHC, not converted to UTC. NHC advisory "
            "text, the forecast advisory and GIS shapefiles remain the authoritative "
            "products; this is informational only."
        )
        base: dict[str, Any] = {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "query": query,
            "storm": selected,
            "links": links,
            "disclosure": disclosure,
        }
        forecast_meta = selected.get("forecast_track") or {}
        if forecast_meta.get("kmz_rejected"):
            raise StormError(
                "current-storms: forecast track KMZ URL is not an allowed NHC HTTPS URL",
                reason="bad_upstream_response",
            )
        kmz_url = forecast_meta.get("kmz_url")
        if not kmz_url:
            base.update(
                {
                    "track_available": False,
                    "point_count": 0,
                    "forecast_points": [],
                    "kmz_url": None,
                    "zip_url": forecast_meta.get("zip_url"),
                    "advisory": {
                        "adv_num": forecast_meta.get("adv_num"),
                        "issuance": forecast_meta.get("issuance"),
                    },
                    "track_cone": selected.get("track_cone"),
                    "meta": {},
                    "message": (
                        "NHC CurrentStorms.json does not list a forecast-track KMZ for "
                        "this storm; no track coordinates were invented."
                    ),
                }
            )
            return base

        data = self._fetch_bytes(
            "forecast-track",
            kmz_url,
            accept="application/vnd.google-earth.kmz, application/octet-stream;q=0.9, */*;q=0.1",
        )
        parsed = parse_forecast_track_kmz(data)
        points = parsed["points"]
        base.update(
            {
                "track_available": bool(points),
                "point_count": len(points),
                "forecast_points": points,
                "kmz_url": kmz_url,
                "zip_url": forecast_meta.get("zip_url"),
                "advisory": {
                    "adv_num": forecast_meta.get("adv_num"),
                    "issuance": forecast_meta.get("issuance"),
                },
                "track_cone": selected.get("track_cone"),
                "meta": parsed["meta"],
            }
        )
        if not points:
            base["message"] = (
                "KMZ was fetched but contained no forecast Point placemarks (the "
                "upstream format may have changed); no coordinates were invented."
            )
        return base

    def alerts(
        self,
        *,
        state: str | None = None,
        lat: float | None = None,
        lon: float | None = None,
    ) -> dict[str, Any]:
        state_code = _clean(state).upper() if state is not None else None
        if state_code is not None and not STATE_RE.match(state_code):
            raise StormError(
                "state must be a two-letter US state/territory code (e.g. FL)",
                reason="invalid_arguments",
            )
        if (lat is None) != (lon is None):
            raise StormError("provide both lat and lon for a point query", reason="invalid_arguments")
        lat_value: float | None = None
        lon_value: float | None = None
        if lat is not None and lon is not None:
            try:
                lat_value = float(lat)
                lon_value = float(lon)
            except (TypeError, ValueError) as exc:
                raise StormError("lat and lon must be numbers", reason="invalid_arguments") from exc
            if not (-90.0 <= lat_value <= 90.0) or not (-180.0 <= lon_value <= 180.0):
                raise StormError(
                    "lat must be -90..90 and lon must be -180..180", reason="invalid_arguments"
                )
        if state_code and lat_value is not None:
            raise StormError("provide either state or lat/lon, not both", reason="invalid_arguments")
        if not state_code and lat_value is None:
            raise StormError(
                "provide a two-letter state code (state) or both lat and lon",
                reason="invalid_arguments",
            )

        if state_code:
            params = [("area", state_code)]
            query_repr: dict[str, Any] = {"state": state_code}
        else:
            assert lat_value is not None and lon_value is not None
            params = [("point", f"{lat_value:.4f},{lon_value:.4f}")]
            query_repr = {"lat": lat_value, "lon": lon_value}
        url = f"{NWS_ALERTS_URL}?{urllib.parse.urlencode(params, safe=',')}"
        payload = self._fetch_json(
            "nws-alerts", url, accept="application/geo+json, application/json"
        )
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list):
            raise StormError("nws-alerts: unexpected response format", reason="bad_upstream_response")

        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        ignored = 0
        excluded = 0
        for index, feature in enumerate(features, start=1):
            if not isinstance(feature, dict):
                continue
            props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
            event = _clean(props.get("event")) or ""
            if event.lower() not in _TROPICAL_EVENTS_LOWER:
                ignored += 1
                continue
            status = str(props.get("status") or "").strip().lower()
            message_type = str(props.get("messageType") or "").strip().lower()
            if (status and status != "actual") or message_type == "cancel":
                excluded += 1
                continue
            fid = _clean(props.get("id")) or _clean(feature.get("id")) or f"nws-{index}"
            if fid in seen:
                continue
            seen.add(fid)
            api_id = _clean(props.get("@id"))
            if api_id:
                item_url = api_id
            elif fid.startswith("http"):
                item_url = fid
            else:
                item_url = f"https://api.weather.gov/alerts/{urllib.parse.quote(fid, safe='')}"
            items.append(
                {
                    "id": fid,
                    "event": event,
                    "severity": normalize_severity(props.get("severity")),
                    "headline": _clean(props.get("headline")) or event,
                    "area": _clean(props.get("areaDesc")),
                    "issued": _iso_z(props.get("onset"))
                    or _iso_z(props.get("effective"))
                    or _iso_z(props.get("sent")),
                    "expires": _iso_z(props.get("expires")) or _iso_z(props.get("ends")),
                    "url": item_url,
                }
            )
        items.sort(
            key=lambda item: (
                SEVERITY_ORDER.get(item["severity"], 4),
                item["event"],
                (item["headline"] or "").lower(),
            )
        )
        items = items[: self._max_results()]
        return {
            "ok": True,
            "fetched_at": iso_utc(self._clock()),
            "count": len(items),
            "alerts": items,
            "sources": ["nws"],
            "errors": [],
            "excluded_inactive": excluded,
            "ignored_non_tropical": ignored,
            "query": {**query_repr, "events": list(TROPICAL_EVENTS)},
            "note": (
                "NWS active alerts filtered client-side to tropical cyclone "
                "watches/warnings. Covers US states, territories and coastal waters; "
                "NHC advisories remain authoritative. General hazards are covered "
                "by hazard-watch."
            ),
        }
