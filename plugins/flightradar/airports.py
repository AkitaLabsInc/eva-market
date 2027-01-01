"""Bundled airport lookup table derived from OurAirports (public domain).

The gzip JSON file in ``data/airports.json.gz`` holds every large airport plus every
medium airport with scheduled service and an IATA code (3,264 entries, OurAirports
snapshot of 2027-01-01). Each record has icao, iata, name, city, country, lat, lon and
elevation_ft. No network request is made to resolve an airport code.
"""

from __future__ import annotations

import gzip
import json
from functools import lru_cache
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / "data" / "airports.json.gz"


@lru_cache(maxsize=1)
def _tables() -> tuple[dict[str, dict], dict[str, dict]]:
    with gzip.open(DATA_FILE, "rt", encoding="utf-8") as handle:
        rows = json.load(handle)
    by_icao: dict[str, dict] = {}
    by_iata: dict[str, dict] = {}
    for row in rows:
        entry = {
            "icao": row["icao"],
            "iata": row["iata"],
            "name": row["name"],
            "city": row["city"] or None,
            "country": row["country"] or None,
            "lat": float(row["lat"]),
            "lon": float(row["lon"]),
            "elevation_ft": row.get("elevation_ft"),
        }
        by_icao[entry["icao"]] = entry
        by_iata[entry["iata"]] = entry
    return by_icao, by_iata


def airport_count() -> int:
    """Number of airports in the bundled table."""
    by_icao, _ = _tables()
    return len(by_icao)


def normalize_code(code: object) -> str:
    """Upper-case an airport code and strip whitespace."""
    return "".join(str(code or "").split()).upper()


def lookup_airport(code: object) -> dict | None:
    """Resolve an ICAO (4 letters) or IATA (3 letters) code; None when unknown."""
    text = normalize_code(code)
    if not text:
        return None
    by_icao, by_iata = _tables()
    if text in by_icao:
        return {**by_icao[text], "matched_code": text, "code_kind": "icao"}
    if text in by_iata:
        return {**by_iata[text], "matched_code": text, "code_kind": "iata"}
    return None
