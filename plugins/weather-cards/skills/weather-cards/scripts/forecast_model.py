"""Validation and shaping of Open-Meteo payloads into a card snapshot.

The public entry point is :func:`parse_saved_forecast`, which accepts the
three envelope shapes a saved forecast may arrive in (a direct Open-Meteo
response, this plugin's own ``{city, retrieved_at, forecast}`` envelope, or
a ``{meta, results}`` wrapper) and returns one plain ``dict`` snapshot.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math

CURRENT_FIELDS = (
    "temperature_2m",
    "apparent_temperature",
    "relative_humidity_2m",
    "is_day",
    "weather_code",
    "wind_speed_10m",
)
HOURLY_FIELDS = (
    "temperature_2m",
    "weather_code",
    "is_day",
    "precipitation_probability",
)
DAILY_FIELDS = (
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_probability_max",
    "sunrise",
    "sunset",
)

# WMO weather interpretation codes, as documented by Open-Meteo.
WMO_LABELS = {
    0: "Clear",
    1: "Mostly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Rime fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Heavy drizzle",
    56: "Freezing drizzle",
    57: "Freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Freezing rain",
    67: "Freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Rain showers",
    81: "Rain showers",
    82: "Heavy showers",
    85: "Snow showers",
    86: "Snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with hail",
    99: "Thunderstorm with hail",
}
UNKNOWN_CONDITION = "Unknown conditions"

MAX_DAILY_POINTS = 14
# Largest Unix-second value Python's datetime can represent (9999-12-31).
EPOCH_MAX = 253402214400

_EXPECTED_UNITS = {
    "temperature_2m": "°C",
    "apparent_temperature": "°C",
    "temperature_2m_max": "°C",
    "temperature_2m_min": "°C",
    "relative_humidity_2m": "%",
    "precipitation_probability": "%",
    "precipitation_probability_max": "%",
    "wind_speed_10m": "km/h",
}
_SECTION_FIELDS = {
    "current": CURRENT_FIELDS,
    "hourly": HOURLY_FIELDS,
    "daily": DAILY_FIELDS,
}
_PERCENT_FIELDS = frozenset(
    {"relative_humidity_2m", "precipitation_probability", "precipitation_probability_max"}
)


def is_finite_number(value) -> bool:
    """True for real JSON numbers; booleans and NaN/infinity do not qualify."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def describe_code(code) -> str:
    try:
        return WMO_LABELS.get(code, UNKNOWN_CONDITION)
    except TypeError:  # unhashable code such as a list
        return UNKNOWN_CONDITION


def to_display_temperature(celsius, unit="C"):
    """Convert a canonical °C value for display; ``None`` stays ``None``."""
    if celsius is None:
        return None
    return celsius * 9 / 5 + 32 if unit == "F" else celsius


def to_display_wind(kmh, unit="C"):
    """Convert a canonical km/h wind value for display; ``None`` stays ``None``."""
    if kmh is None:
        return None
    return kmh / 1.609344 if unit == "F" else kmh


def common_scale_range(low, high, scale_low, scale_high):
    """Position ``(left %, width %)`` of a day's range on a shared scale."""
    if low is None or high is None or scale_low is None or scale_high is None:
        return None
    if low > high or scale_low > low or scale_high < high:
        raise ValueError("Temperature range falls outside the common scale")
    span = scale_high - scale_low
    if span == 0:
        return (0, 100)
    return ((low - scale_low) / span * 100, (high - low) / span * 100)


@dataclass
class CurrentReading:
    temperature_2m: object = None
    apparent_temperature: object = None
    relative_humidity_2m: object = None
    is_day: object = None
    weather_code: object = None
    wind_speed_10m: object = None


@dataclass
class HourPoint:
    time: object
    temperature_2m: object = None
    weather_code: object = None
    is_day: object = None
    precipitation_probability: object = None


@dataclass
class DayPoint:
    time: object
    weather_code: object = None
    temperature_2m_max: object = None
    temperature_2m_min: object = None
    precipitation_probability_max: object = None
    sunrise: object = None
    sunset: object = None


@dataclass
class ForecastSnapshot:
    city: str
    timezone: str
    source_time: object
    retrieved_at: object
    current: CurrentReading
    daily: list
    hourly: list

    def as_dict(self) -> dict:
        return {
            "city": self.city,
            "timezone": self.timezone,
            "source_time": self.source_time,
            "retrieved_at": self.retrieved_at,
            "current": asdict(self.current),
            "daily": [asdict(point) for point in self.daily],
            "hourly": [asdict(point) for point in self.hourly],
        }


def _validate_value(field_name, value) -> None:
    if value is None:
        return
    if not is_finite_number(value):
        raise ValueError(f"Non-numeric value: {field_name}")
    if field_name == "is_day" and value not in (0, 1):
        raise ValueError("is_day must be 0 or 1")
    if field_name == "weather_code" and int(value) != value:
        raise ValueError("Weather code must be an integer")
    if field_name == "wind_speed_10m" and value < 0:
        raise ValueError("Wind speed cannot be negative")
    if field_name in _PERCENT_FIELDS and not 0 <= value <= 100:
        raise ValueError(f"{field_name} outside 0 to 100")


def _check_units(payload) -> None:
    for section, fields in _SECTION_FIELDS.items():
        values = payload.get(section) or {}
        units = payload.get(section + "_units") or {}
        if not isinstance(values, dict) or not isinstance(units, dict):
            raise ValueError(f"Invalid section: {section}")
        for field_name in fields:
            expected = _EXPECTED_UNITS.get(field_name)
            if expected is not None and field_name in values and units.get(field_name) != expected:
                raise ValueError(f"Expected canonical units for {field_name}")


def _build_points(section, group, fields, factory):
    times = group.get("time", [])
    if not isinstance(times, list) or any(not is_finite_number(t) for t in times):
        raise ValueError(f"Expected Unix timestamp array: {section}")
    if any(later <= earlier for earlier, later in zip(times, times[1:])):
        raise ValueError("Timestamps must be strictly chronological")

    columns = {}
    for field_name in fields:
        if field_name not in group:
            columns[field_name] = [None] * len(times)
            continue
        column = group[field_name]
        if not isinstance(column, list) or len(column) != len(times):
            raise ValueError(f"Mismatched array length: {section}.{field_name}")
        columns[field_name] = column

    points = []
    for index, stamp in enumerate(times):
        row = {"time": stamp}
        for field_name in fields:
            value = columns[field_name][index]
            _validate_value(field_name, value)
            row[field_name] = value
        if (
            section == "daily"
            and row["temperature_2m_min"] is not None
            and row["temperature_2m_max"] is not None
            and row["temperature_2m_min"] > row["temperature_2m_max"]
        ):
            raise ValueError("Daily low exceeds daily high")
        points.append(factory(**row))
    return points


def parse_saved_forecast(raw, display_name=None) -> dict:
    """Validate a saved/direct Open-Meteo payload and return a snapshot dict."""
    if not isinstance(raw, dict):
        raise ValueError("Expected JSON object")

    if "forecast" in raw:
        payload = raw["forecast"]
    elif "results" in raw:
        payload = raw["results"]
    else:
        payload = raw
    if raw.get("error") or not isinstance(payload, dict) or payload.get("error"):
        raise ValueError("Provider returned an error")

    timezone_name = payload.get("timezone")
    if not isinstance(timezone_name, str) or not timezone_name or len(timezone_name) > 100:
        raise ValueError("Missing location timezone")

    current_raw = payload.get("current") or {}
    if not isinstance(current_raw, dict):
        raise ValueError("Invalid section: current")
    origin = current_raw.get("time")
    if not is_finite_number(origin):
        raise ValueError(
            "Source current.time must be Unix seconds. Request timeformat=unixtime; "
            "ISO wall times are ambiguous at DST."
        )
    if not 0 <= origin <= EPOCH_MAX:
        raise ValueError("Source timestamp out of range")

    _check_units(payload)

    current_values = {}
    for field_name in CURRENT_FIELDS:
        value = current_raw.get(field_name)
        _validate_value(field_name, value)
        current_values[field_name] = value

    daily = _build_points("daily", payload.get("daily") or {}, DAILY_FIELDS, DayPoint)
    hourly = _build_points("hourly", payload.get("hourly") or {}, HOURLY_FIELDS, HourPoint)

    city = display_name if display_name is not None else raw.get("city", "Forecast")
    if not isinstance(city, str) or not city.strip() or len(city) > 200:
        raise ValueError("City must be 1 to 200 characters")

    return ForecastSnapshot(
        city=city,
        timezone=timezone_name,
        source_time=origin,
        retrieved_at=raw.get("retrieved_at"),
        current=CurrentReading(**current_values),
        daily=daily[:MAX_DAILY_POINTS],
        hourly=hourly,
    ).as_dict()


def build_hour_timeline(snapshot, limit=24) -> list:
    """'Now' plus the next ``limit`` hours, with sunrise/sunset interleaved."""
    origin = snapshot["source_time"]

    upcoming = []
    for row in snapshot["hourly"]:
        if row["time"] > origin:
            upcoming.append(dict(row, kind="hour"))
            if len(upcoming) >= limit:
                break

    now = dict(snapshot["current"])
    now["time"] = origin
    now["kind"] = "now"
    now["precipitation_probability"] = None
    # Precipitation probability belongs to the hourly interval containing
    # "now", not to the instantaneous current observation.
    containing = None
    for row in snapshot["hourly"]:
        if row["time"] <= origin < row["time"] + 3600:
            containing = row
    if containing is not None:
        now["precipitation_probability"] = containing["precipitation_probability"]

    horizon = upcoming[-1]["time"] if upcoming else origin
    events = [now, *upcoming]
    for day in snapshot["daily"]:
        for kind in ("sunrise", "sunset"):
            stamp = day[kind]
            if stamp is not None and origin < stamp <= horizon:
                events.append({"time": stamp, "kind": kind})
    return sorted(events, key=lambda event: (event["time"], event["kind"]))
