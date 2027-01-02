"""Shared offline fixtures and helpers for the sky-desk tests."""
from __future__ import annotations

import copy

from hermes_sdk.testing import FakeServices

# 2027-01-02T18:00:00Z
NOW = 1_798_912_800
NOW_ISO = "2027-01-02T18:00:00Z"

# Live USNO rstt/oneday shape for New York (40.7128, -74.0060), 2027-01-02, tz=0.
USNO_SUN_PAYLOAD = {
    "apiversion": "4.0.1",
    "geometry": {"coordinates": [-74.006, 40.7128], "type": "Point"},
    "properties": {
        "data": {
            "closestphase": {
                "day": 30,
                "month": 12,
                "phase": "Last Quarter",
                "time": "18:59",
                "year": 2026,
            },
            "curphase": "Waning Crescent",
            "day": 2,
            "day_of_week": "Saturday",
            "fracillum": "24%",
            "isdst": False,
            "label": None,
            "month": 1,
            "moondata": [
                {"phen": "Rise", "time": "07:51"},
                {"phen": "Upper Transit", "time": "12:47"},
                {"phen": "Set", "time": "17:36"},
            ],
            "sundata": [
                {"phen": "Begin Civil Twilight", "time": "11:49"},
                {"phen": "Rise", "time": "12:20"},
                {"phen": "Upper Transit", "time": "17:00"},
                {"phen": "Set", "time": "21:40"},
                {"phen": "End Civil Twilight", "time": "22:11"},
            ],
            "tz": 0.0,
            "year": 2027,
        }
    },
    "type": "Feature",
}

USNO_POLAR_DAY_PAYLOAD = {
    "apiversion": "4.0.1",
    "geometry": {"coordinates": [15.6267, 78.2232], "type": "Point"},
    "properties": {
        "data": {
            "day": 21,
            "month": 6,
            "year": 2027,
            "tz": 0.0,
            "sundata": [
                {"phen": "Object continuously above the Horizon", "time": None},
                {"phen": "Object continuously above the Twilight Limit", "time": None},
                {"phen": "Upper Transit", "time": "10:59"},
                {"phen": "Lower Transit", "time": "22:59"},
            ],
        }
    },
    "type": "Feature",
}

USNO_POLAR_NIGHT_PAYLOAD = {
    "apiversion": "4.0.1",
    "geometry": {"coordinates": [15.6267, 78.2232], "type": "Point"},
    "properties": {
        "data": {
            "day": 21,
            "month": 12,
            "year": 2027,
            "tz": 0.0,
            "sundata": [
                {"phen": "Object continuously below the Horizon", "time": None},
                {"phen": "Object continuously below the Twilight Limit", "time": None},
            ],
        }
    },
    "type": "Feature",
}

SSS_SUN_PAYLOAD = {
    "results": {
        "sunrise": "2027-01-02T12:20:01+00:00",
        "sunset": "2027-01-02T21:40:03+00:00",
        "solar_noon": "2027-01-02T17:00:02+00:00",
        "day_length": 33602,
        "civil_twilight_begin": "2027-01-02T11:49:22+00:00",
        "civil_twilight_end": "2027-01-02T22:10:42+00:00",
        "nautical_twilight_begin": "2027-01-02T11:15:04+00:00",
        "nautical_twilight_end": "2027-01-02T22:45:00+00:00",
        "astronomical_twilight_begin": "2027-01-02T10:41:51+00:00",
        "astronomical_twilight_end": "2027-01-02T23:18:13+00:00",
    },
    "status": "OK",
    "tzid": "UTC",
}

SSS_POLAR_DAY_PAYLOAD = {
    "results": {
        "sunrise": "1970-01-01T00:00:01+00:00",
        "sunset": "1970-01-01T00:00:01+00:00",
        "solar_noon": "2027-06-21T10:59:15+00:00",
        "day_length": 0,
        "civil_twilight_begin": "1970-01-01T00:00:01+00:00",
        "civil_twilight_end": "1970-01-01T00:00:01+00:00",
        "nautical_twilight_begin": "1970-01-01T00:00:01+00:00",
        "nautical_twilight_end": "1970-01-01T00:00:01+00:00",
        "astronomical_twilight_begin": "1970-01-01T00:00:01+00:00",
        "astronomical_twilight_end": "1970-01-01T00:00:01+00:00",
    },
    "status": "OK",
    "tzid": "UTC",
}

SSS_POLAR_NIGHT_PAYLOAD = {
    "results": {
        "sunrise": "1970-01-01T00:00:00+00:00",
        "sunset": "1970-01-01T00:00:00+00:00",
        "solar_noon": "2027-12-21T10:55:24+00:00",
        "day_length": 0,
        "civil_twilight_begin": "1970-01-01T00:00:00+00:00",
        "civil_twilight_end": "1970-01-01T00:00:00+00:00",
        "nautical_twilight_begin": "2027-12-21T09:57:56+00:00",
        "nautical_twilight_end": "2027-12-21T11:52:52+00:00",
        "astronomical_twilight_begin": "2027-12-21T06:36:59+00:00",
        "astronomical_twilight_end": "2027-12-21T15:13:50+00:00",
    },
    "status": "OK",
    "tzid": "UTC",
}

# Live USNO moon/phases/date?date=2026-11-23&nump=12 payload (the lookback window
# requested for a 2027-01-02 moon lookup).
USNO_MOON_PAYLOAD = {
    "apiversion": "4.0.1",
    "day": 23,
    "month": 11,
    "numphases": 12,
    "phasedata": [
        {"day": 24, "month": 11, "phase": "Full Moon", "time": "14:53", "year": 2026},
        {"day": 1, "month": 12, "phase": "Last Quarter", "time": "06:08", "year": 2026},
        {"day": 9, "month": 12, "phase": "New Moon", "time": "00:52", "year": 2026},
        {"day": 17, "month": 12, "phase": "First Quarter", "time": "05:42", "year": 2026},
        {"day": 24, "month": 12, "phase": "Full Moon", "time": "01:28", "year": 2026},
        {"day": 30, "month": 12, "phase": "Last Quarter", "time": "18:59", "year": 2026},
        {"day": 7, "month": 1, "phase": "New Moon", "time": "20:24", "year": 2027},
        {"day": 15, "month": 1, "phase": "First Quarter", "time": "20:34", "year": 2027},
        {"day": 22, "month": 1, "phase": "Full Moon", "time": "12:17", "year": 2027},
        {"day": 29, "month": 1, "phase": "Last Quarter", "time": "10:55", "year": 2027},
        {"day": 6, "month": 2, "phase": "New Moon", "time": "15:56", "year": 2027},
        {"day": 14, "month": 2, "phase": "First Quarter", "time": "07:58", "year": 2027},
    ],
    "year": 2026,
}

# Live Open Notify iss-now shape.
OPEN_NOTIFY_ISS_PAYLOAD = {
    "iss_position": {"longitude": "-73.9", "latitude": "40.7"},
    "timestamp": 1_798_907_261,
    "message": "success",
}

# Live wheretheiss.at satellite 25544 shape.
WHERETHEISS_PAYLOAD = {
    "name": "iss",
    "id": 25544,
    "latitude": -43.737521180926,
    "longitude": -5.2972649590576,
    "altitude": 431.90861072235,
    "velocity": 27546.288229025,
    "visibility": "daylight",
    "footprint": 4567.559598791,
    "timestamp": 1_798_907_269,
    "daynum": 2461408.1859838,
    "solar_lat": -22.892830988454,
    "solar_lon": 294.04512501632,
    "units": "kilometers",
}


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _fetcher(routes):
    """Build an injected fetcher from ``[(url_fragment, payload_or_callable), ...]``."""
    calls = []

    def fetch(url, headers):
        calls.append({"url": url, "headers": headers})
        for fragment, payload in routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    return payload(url)
                return copy.deepcopy(payload)
        raise AssertionError(f"unexpected URL: {url}")

    return fetch, calls


class FakeResponse:
    def __init__(self, payload):
        if isinstance(payload, (bytes, bytearray)):
            self._body = bytes(payload)
        else:
            import json

            self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _cli_handler(module, name):
    for item in module.plugin.extensions:
        if getattr(item, "name", None) == name and hasattr(item, "callback"):
            return item.callback
    raise AssertionError(f"CLI command not found: {name}")
