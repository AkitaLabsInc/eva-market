"""Feed URLs, parsers and normalisation for the border-waits plugin.

Two keyless official feeds are normalised into one crossing shape:

- **US CBP** ``GET https://bwt.cbp.gov/api/waittimes`` — a JSON array of US ports of entry
  (Canadian and Mexican borders), each with three lane groups holding per-lane
  ``operational_status``, ``delay_minutes``, ``lanes_open`` and ``update_time`` strings.
  This feed describes travel **into the United States**.
- **CBSA** ``GET https://www.cbsa-asfc.gc.ca/bwt-taf/bwt-eng.csv`` — a BOM-prefixed,
  semicolon-delimited CSV with a doubled empty field after every column, holding Canadian
  customs offices with traveller and commercial wait times for the Canada-bound flow (plus
  U.S.-bound columns that are usually ``--``). This feed describes travel **into Canada**.

All timestamps are the agencies' local port times. A UTC instant is derived only when the
feed itself publishes a zone abbreviation (``EST``, ``PST``, ``AST`` ...); otherwise it is
``None`` rather than guessed.
"""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Mapping

CBP_URL = "https://bwt.cbp.gov/api/waittimes"
CBSA_URL = "https://www.cbsa-asfc.gc.ca/bwt-taf/bwt-eng.csv"

CBP_HOSTS = frozenset({"bwt.cbp.gov"})
CBSA_HOSTS = frozenset({"www.cbsa-asfc.gc.ca", "cbsa-asfc.gc.ca"})

DIRECTION_SOURCES = {
    "into-us": {"source": "cbp", "url": CBP_URL, "hosts": CBP_HOSTS,
                "label": "US CBP Border Wait Times"},
    "into-canada": {"source": "cbsa", "url": CBSA_URL, "hosts": CBSA_HOSTS,
                    "label": "CBSA Border Wait Times"},
}

# Zone abbreviations the feeds print next to their local times (all standard offsets; the
# feeds do not emit daylight-saving variants today, but they are accepted if they appear).
ZONE_OFFSETS: dict[str, float] = {
    "UTC": 0.0, "GMT": 0.0,
    "EST": -5.0, "EDT": -4.0,
    "CST": -6.0, "CDT": -5.0,
    "MST": -7.0, "MDT": -6.0,
    "PST": -8.0, "PDT": -7.0,
    "AST": -4.0, "ADT": -3.0,
    "NST": -3.5, "NDT": -2.5,
    "AKST": -9.0, "AKDT": -8.0, "HST": -10.0,
}
_ZONE_RE = re.compile(
    r"\b(" + "|".join(sorted(ZONE_OFFSETS, key=len, reverse=True)) + r")\b"
)

CBP_LANE_GROUPS: tuple[tuple[str, str], ...] = (
    ("passenger_vehicle_lanes", "passenger"),
    ("commercial_vehicle_lanes", "commercial"),
    ("pedestrian_lanes", "pedestrian"),
)

CBP_LANE_KEYS: dict[str, str] = {
    "standard_lanes": "standard",
    "FAST_lanes": "fast",
    "NEXUS_SENTRI_lanes": "nexus",
    "ready_lanes": "ready",
}

VEHICLE_ORDER: tuple[str, ...] = ("passenger", "commercial", "pedestrian")
LANE_ORDER: tuple[str, ...] = ("standard", "fast", "nexus", "ready")

CBSA_COLUMNS: dict[str, str] = {
    "office": "customs office",
    "location": "location",
    "updated": "last updated",
    "commercial_canada": "commercial flow - canada bound",
    "travellers_canada": "travellers flow - canada bound",
}


class SourceError(ValueError):
    """A feed body could not be parsed into crossings."""


# ── text helpers ───────────────────────────────────────────────────────────────


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("\xa0", " ").strip()


def normalize_name(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace.

    ``&`` becomes ``and`` so "B&M Bridge" matches "B and M Bridge"; ``saint``/``sainte``
    collapse to ``st`` so "Saint-Bernard-de-Lacolle" matches "St-Bernard-de-Lacolle".
    """
    raw = unicodedata.normalize("NFKD", str(text or ""))
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch)).lower()
    raw = raw.replace("&", " and ")
    raw = re.sub(r"[^a-z0-9]+", " ", raw).strip()
    raw = re.sub(r"\bsainte?\b", "st", raw)
    return re.sub(r"\s+", " ", raw).strip()


def slugify(text: str) -> str:
    return normalize_name(text).replace(" ", "-") or "x"


def crossing_name(port: str, crossing: str) -> str:
    """Display name: ``Port — Crossing`` when the feed names both, otherwise just the port."""
    port = _clean(port)
    crossing = _clean(crossing)
    if port and crossing and normalize_name(port) != normalize_name(crossing):
        return f"{port} — {crossing}"
    return crossing or port


def format_delay(minutes: int | None) -> str:
    """Human delay text from a minute count (``None`` → "No data")."""
    if minutes is None:
        return "No data"
    if minutes <= 0:
        return "No delay"
    if minutes < 60:
        return "1 minute" if minutes == 1 else f"{minutes} minutes"
    hours, rest = divmod(minutes, 60)
    hours_text = "1 hour" if hours == 1 else f"{hours} hours"
    if rest == 0:
        return hours_text
    rest_text = "1 minute" if rest == 1 else f"{rest} minutes"
    return f"{hours_text} {rest_text}"


def _int_or_none(value: Any) -> int | None:
    text = _clean(value)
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


def find_zone(text: str) -> str | None:
    """Return the first recognised zone abbreviation in *text*, or ``None``."""
    match = _ZONE_RE.search(str(text or ""))
    return match.group(1) if match else None


def _utc_from_local(naive: datetime, zone: str | None) -> str | None:
    if zone not in ZONE_OFFSETS:
        return None
    utc = naive - timedelta(hours=ZONE_OFFSETS[zone])
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


# ── delay text (CBSA) ──────────────────────────────────────────────────────────

_DELAY_RE = re.compile(
    r"^(?:(?P<hours>\d+)\s*(?:hours?|hrs?))?\s*,?\s*"
    r"(?:(?P<minutes>\d+)\s*(?:minutes?|mins?))?$"
)


def parse_delay_text(text: Any) -> tuple[str, int | None]:
    """Map a CBSA delay cell to ``(status, delay_minutes)``.

    ``No Delay`` → ``("no_delay", 0)``; ``1 hour 10 minutes`` → ``("delay", 70)``;
    ``Not Applicable`` → ``("not_applicable", None)``; ``--`` / blank → ``("no_data", None)``.
    """
    raw = " ".join(_clean(text).split())
    low = raw.lower().strip(" .")
    if not low or low in {"--", "-", "–", "—"}:
        return "no_data", None
    if low in {"no delay", "no delays", "none"}:
        return "no_delay", 0
    if low in {"not applicable", "n/a", "na"}:
        return "not_applicable", None
    match = _DELAY_RE.match(low)
    if match and (match.group("hours") or match.group("minutes")):
        minutes = int(match.group("hours") or 0) * 60 + int(match.group("minutes") or 0)
        return ("delay", minutes) if minutes > 0 else ("no_delay", 0)
    return "no_data", None


# ── CBP (US inbound) ───────────────────────────────────────────────────────────


def _cbp_lane_reading(vehicle: str, lane: str, raw: Mapping[str, Any],
                      maximum_lanes: int | None) -> dict[str, Any]:
    raw_status = _clean(raw.get("operational_status"))
    key = raw_status.lower()
    reported = _int_or_none(raw.get("delay_minutes"))
    lanes_open = _int_or_none(raw.get("lanes_open"))
    if key == "no delay":
        status = "no_delay"
        minutes = reported if reported is not None else 0
        delay_text = format_delay(minutes)
    elif key == "delay":
        status = "delay"
        minutes = reported
        delay_text = format_delay(minutes) if minutes is not None else "Delay (minutes not reported)"
    elif key == "lanes closed":
        status, minutes, delay_text = "closed", None, "Lanes closed"
    elif key in {"n/a", "na", "not applicable"}:
        status, minutes, delay_text = "not_applicable", None, "Not applicable"
    elif key == "update pending":
        status, minutes, delay_text = "no_data", None, "Update pending"
    else:
        status, minutes, delay_text = "no_data", None, "No data"
    return {
        "vehicle": vehicle,
        "lane": lane,
        "status": status,
        "raw_status": raw_status,
        "delay_minutes": minutes,
        "delay_text": delay_text,
        "lanes_open": lanes_open,
        "maximum_lanes": maximum_lanes,
        "update_time": _clean(raw.get("update_time")),
    }


def _cbp_border(raw: str) -> str:
    low = _clean(raw).lower()
    if "canadian" in low:
        return "canada"
    if "mexican" in low:
        return "mexico"
    return slugify(low) if low else "other"


def _cbp_port_status(raw: str) -> str | None:
    low = _clean(raw).lower()
    if not low:
        return None
    if low == "open":
        return "open"
    if low in {"closed", "close"}:
        return "closed"
    return slugify(low)


def parse_cbp(raw: bytes | str) -> list[dict[str, Any]]:
    """Parse the CBP ``/api/waittimes`` JSON body into crossing dicts."""
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8-sig", "replace")
    else:
        text = str(raw).lstrip("\ufeff")
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise SourceError("cbp: response is not valid JSON") from exc
    if not isinstance(payload, list):
        raise SourceError("cbp: expected a JSON array of ports")

    crossings: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        port = _clean(item.get("port_name"))
        crossing = _clean(item.get("crossing_name"))
        if not port and not crossing:
            continue
        lanes: list[dict[str, Any]] = []
        for group_key, vehicle in CBP_LANE_GROUPS:
            group = item.get(group_key)
            if not isinstance(group, dict):
                continue
            maximum_lanes = _int_or_none(group.get("maximum_lanes"))
            for lane_key, lane_raw in group.items():
                lane = CBP_LANE_KEYS.get(lane_key)
                if lane is None or not isinstance(lane_raw, dict):
                    continue
                lanes.append(_cbp_lane_reading(vehicle, lane, lane_raw, maximum_lanes))

        zone = next((z for z in (find_zone(lane["update_time"]) for lane in lanes) if z), None)
        naive: datetime | None = None
        try:
            naive = datetime.strptime(
                f"{_clean(item.get('date'))} {_clean(item.get('time'))}",
                "%m/%d/%Y %H:%M:%S",
            )
        except ValueError:
            naive = None
        if naive is not None:
            updated_local: str | None = naive.strftime("%Y-%m-%dT%H:%M:%S")
            updated_text = f"{naive.strftime('%Y-%m-%d %H:%M:%S')} {zone or 'local time'}"
        else:
            updated_local = None
            updated_text = " ".join(
                part for part in (_clean(item.get("date")), _clean(item.get("time"))) if part
            ) or None

        port_number = _clean(item.get("port_number"))
        if port_number:
            identifier = f"cbp:{port_number}"
        else:
            identifier = f"cbp:{slugify(port)}-{slugify(crossing)}".strip("-")
        crossings.append({
            "id": identifier,
            "source": "cbp",
            "direction": "into-us",
            "border": _cbp_border(item.get("border")),
            "port": port,
            "crossing": crossing,
            "name": crossing_name(port, crossing),
            "location": "",
            "hours": _clean(item.get("hours")) or None,
            "port_status": _cbp_port_status(item.get("port_status")),
            "updated_local": updated_local,
            "updated_utc": _utc_from_local(naive, zone) if naive is not None else None,
            "updated_text": updated_text,
            "lanes": lanes,
        })
    return crossings


# ── CBSA (Canada inbound) ──────────────────────────────────────────────────────


def _cbsa_lane_reading(vehicle: str, raw_text: str) -> dict[str, Any]:
    status, minutes = parse_delay_text(raw_text)
    raw_status = _clean(raw_text)
    if status in {"no_delay", "delay"}:
        delay_text = format_delay(minutes)
    elif status == "not_applicable":
        delay_text = "Not applicable"
    else:
        delay_text = "No data"
    return {
        "vehicle": vehicle,
        "lane": "standard",
        "status": status,
        "raw_status": raw_status,
        "delay_minutes": minutes,
        "delay_text": delay_text,
        "lanes_open": None,
        "maximum_lanes": None,
        "update_time": "",
    }


def _parse_cbsa_updated(raw: str) -> tuple[str | None, str | None, str | None]:
    text = " ".join(_clean(raw).split())
    if not text:
        return None, None, None
    zone = find_zone(text)
    body = text
    if zone:
        body = text[: text.rfind(zone)].strip()
    naive: datetime | None = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            naive = datetime.strptime(body, fmt)
            break
        except ValueError:
            naive = None
    if naive is None:
        return None, None, text
    local = naive.strftime("%Y-%m-%dT%H:%M:%S")
    return local, _utc_from_local(naive, zone), f"{naive.strftime('%Y-%m-%d %H:%M:%S')} {zone or 'local time'}"


def parse_cbsa(raw: bytes | str) -> list[dict[str, Any]]:
    """Parse the CBSA ``bwt-eng.csv`` BOM-prefixed semicolon CSV into crossing dicts.

    The published CSV doubles every column with an empty filler field (``a;; b;; ...``), so
    columns are located by header label rather than by fixed index.
    """
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8-sig", "replace")
    else:
        text = str(raw).lstrip("\ufeff")
    rows = [
        row for row in csv.reader(io.StringIO(text), delimiter=";")
        if any(_clean(cell) for cell in row)
    ]
    if not rows:
        raise SourceError("cbsa: empty CSV")
    header: dict[str, int] = {}
    for index, label in enumerate(rows[0]):
        key = _clean(label).lower()
        if key and key not in header:
            header[key] = index
    missing = [label for label in CBSA_COLUMNS.values() if label not in header]
    if missing:
        raise SourceError(f"cbsa: unexpected CSV header (missing column: {missing[0]})")

    def cell(row: list[str], key: str) -> str:
        index = header[CBSA_COLUMNS[key]]
        return _clean(row[index]) if index < len(row) else ""

    crossings: list[dict[str, Any]] = []
    for row in rows[1:]:
        office = cell(row, "office")
        if not office:
            continue
        location = cell(row, "location")
        updated_local, updated_utc, updated_text = _parse_cbsa_updated(cell(row, "updated"))
        crossings.append({
            "id": f"cbsa:{slugify(office)}",
            "source": "cbsa",
            "direction": "into-canada",
            "border": "canada",
            "port": office,
            "crossing": "",
            "name": office,
            "location": location,
            "hours": None,
            "port_status": None,
            "updated_local": updated_local,
            "updated_utc": updated_utc,
            "updated_text": updated_text,
            "lanes": [
                _cbsa_lane_reading("passenger", cell(row, "travellers_canada")),
                _cbsa_lane_reading("commercial", cell(row, "commercial_canada")),
            ],
        })
    return crossings


def vehicle_available(crossing: Mapping[str, Any], vehicle: str) -> bool:
    return any(lane["vehicle"] == vehicle for lane in crossing.get("lanes") or ())


def lanes_for(crossing: Mapping[str, Any], vehicle: str) -> list[dict[str, Any]]:
    return [lane for lane in crossing.get("lanes") or () if lane["vehicle"] == vehicle]


def describe_lane(lane: Mapping[str, Any]) -> str:
    """Short one-line description of a lane reading (used by the CLI and tests)."""
    text = f"{lane['vehicle']} {lane['lane']}: {lane['delay_text']}"
    if lane.get("lanes_open") is not None:
        text += f" ({lane['lanes_open']} lanes open)"
    return text
