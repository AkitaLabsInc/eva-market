"""One-shot Open-Meteo fetching for the weather-cards skill script.

Only two HTTPS endpoints are ever contacted. Redirects are refused, the
response body is size-capped, and provider error payloads raise instead of
being handed back as if they were forecasts. The opener is injectable so
tests can exercise the whole path offline.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from forecast_model import CURRENT_FIELDS, DAILY_FIELDS, HOURLY_FIELDS, is_finite_number

GEOCODE_ENDPOINT = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_ENDPOINT = "https://api.open-meteo.com/v1/forecast"
_ALLOWED_ENDPOINTS = frozenset(
    {
        ("geocoding-api.open-meteo.com", "/v1/search"),
        ("api.open-meteo.com", "/v1/forecast"),
    }
)
_ALLOWED_HOSTS = frozenset(host for host, _path in _ALLOWED_ENDPOINTS)
MAX_RESPONSE_BYTES = 4_000_000
REQUEST_TIMEOUT_SECONDS = 30
USER_AGENT = "eva-weather-cards/1.1.1 (personal forecast card)"


def ensure_allowed_url(url):
    """Return ``url`` if it is an allowlisted Open-Meteo API URL, else raise."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in _ALLOWED_HOSTS
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.fragment
    ):
        raise ValueError("Only HTTPS Open-Meteo API URLs are allowed")
    if (parsed.hostname, parsed.path) not in _ALLOWED_ENDPOINTS:
        raise ValueError("Unsupported API path")
    return url


class RedirectRefuser(HTTPRedirectHandler):
    """An opener handler that turns every redirect into an error."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("API redirect refused")


class OpenMeteoClient:
    """Minimal JSON client for the Open-Meteo geocoding and forecast APIs."""

    def __init__(self, opener=None):
        self._opener = opener

    def get_json(self, url):
        ensure_allowed_url(url)
        request = Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        opener = self._opener if self._opener is not None else build_opener(RedirectRefuser)
        with opener.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ValueError("API response too large")
        parsed = json.loads(body)
        if not isinstance(parsed, dict):
            raise ValueError("Invalid API response")
        if parsed.get("error"):
            raise ValueError("Open-Meteo error: " + str(parsed.get("reason", "invalid response")))
        return parsed

    def search_place(self, city):
        """Geocode ``city`` and return the first match."""
        query = urlencode({"name": city, "count": 5, "language": "en", "format": "json"})
        payload = self.get_json(GEOCODE_ENDPOINT + "?" + query)
        matches = payload.get("results")
        if not isinstance(matches, list) or not matches:
            raise ValueError("Location not found. Supply explicit coordinates.")
        place = matches[0]
        if (
            not isinstance(place, dict)
            or not is_finite_number(place.get("latitude"))
            or not is_finite_number(place.get("longitude"))
        ):
            raise ValueError("Invalid coordinates")
        return place

    def fetch_envelope(self, city, latitude=None, longitude=None, days=10, *, moment=None):
        """Fetch one forecast and wrap it in the plugin's saved envelope."""
        try:
            days_valid = not isinstance(days, bool) and int(days) == days and 1 <= days <= 14
        except (TypeError, ValueError, OverflowError):
            days_valid = False
        if not days_valid:
            raise ValueError("Forecast days must be 1 through 14")
        if (latitude is None) != (longitude is None):
            raise ValueError("Provide both latitude and longitude")

        place = None
        if latitude is None:
            place = self.search_place(city)
            latitude = place["latitude"]
            longitude = place["longitude"]

        if (
            not is_finite_number(latitude)
            or not is_finite_number(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            raise ValueError("Invalid coordinates")

        query = urlencode(
            {
                "latitude": latitude,
                "longitude": longitude,
                "current": ",".join(CURRENT_FIELDS),
                "daily": ",".join(DAILY_FIELDS),
                "hourly": ",".join(HOURLY_FIELDS),
                "timezone": "auto",
                "timeformat": "unixtime",
                "forecast_days": int(days),
                "temperature_unit": "celsius",
                "wind_speed_unit": "kmh",
            }
        )
        forecast = self.get_json(FORECAST_ENDPOINT + "?" + query)
        stamp = (moment or datetime.now(timezone.utc)).isoformat()
        return {
            "city": city,
            "resolved_location": place,
            "retrieved_at": stamp,
            "forecast": forecast,
        }


def fetch_envelope(city, latitude=None, longitude=None, days=10, *, moment=None):
    """Convenience wrapper using a fresh :class:`OpenMeteoClient`."""
    return OpenMeteoClient().fetch_envelope(
        city, latitude, longitude, days, moment=moment
    )
