"""Offline tests for the weather-cards renderer modules. No network is used."""

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "skills" / "weather-cards" / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import card_renderer  # noqa: E402
import forecast_model  # noqa: E402
import open_meteo_client  # noqa: E402
import weather_card as cli  # noqa: E402

TEMPLATE = SCRIPT_DIR / "card.html"


def sample_payload():
    """Synthetic 1-10 Nov 2025 data spanning the US DST fall-back."""
    stamp = 1761998400  # 2025-11-01 12:00 UTC
    daily_times = [1761969600, 1762056000] + [1762146000 + i * 86400 for i in range(8)]
    hourly_times = list(range(stamp - 3600, stamp + 48 * 3600, 3600))
    return {
        "city": "Synthetic test city",
        "forecast": {
            "timezone": "America/New_York",
            "current": {
                "time": stamp,
                "temperature_2m": 10,
                "apparent_temperature": 8,
                "relative_humidity_2m": 50,
                "weather_code": 2,
                "wind_speed_10m": 16.09344,
                "is_day": 1,
            },
            "current_units": {
                "temperature_2m": "°C",
                "apparent_temperature": "°C",
                "wind_speed_10m": "km/h",
                "relative_humidity_2m": "%",
            },
            "daily": {
                "time": daily_times,
                "weather_code": [3, 61, 2, 0, 45, 71, 95, 63, 1, 80],
                "temperature_2m_min": [5 + i for i in range(10)],
                "temperature_2m_max": [12 + i for i in range(10)],
                "precipitation_probability_max": [10] * 10,
                "sunrise": [t + 7 * 3600 for t in daily_times],
                "sunset": [t + 17 * 3600 for t in daily_times],
            },
            "daily_units": {
                "temperature_2m_min": "°C",
                "temperature_2m_max": "°C",
                "precipitation_probability_max": "%",
            },
            "hourly": {
                "time": hourly_times,
                "temperature_2m": [10] * len(hourly_times),
                "weather_code": [0] * len(hourly_times),
                "is_day": [1] * len(hourly_times),
                "precipitation_probability": [20] * len(hourly_times),
            },
            "hourly_units": {
                "temperature_2m": "°C",
                "precipitation_probability": "%",
            },
        },
    }


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class _RecordingOpener:
    """Opener stand-in recording requests and answering by host."""

    def __init__(self, forecast=None, place=None):
        self.forecast = sample_payload()["forecast"] if forecast is None else forecast
        self.place = place
        self.calls = []

    def open(self, request, timeout=None):
        self.calls.append(
            {
                "url": request.full_url,
                "user_agent": request.get_header("User-agent"),
                "timeout": timeout,
            }
        )
        if "geocoding-api" in request.full_url:
            body = {"results": [self.place] if self.place else []}
        else:
            body = self.forecast
        return _FakeResponse(json.dumps(body).encode("utf-8"))


class _StaticOpener:
    def __init__(self, payload):
        self.payload = payload

    def open(self, request, timeout=None):
        return _FakeResponse(self.payload)


class WeatherCardTests(unittest.TestCase):
    def test_parse_saved_forecast(self):
        snapshot = forecast_model.parse_saved_forecast(sample_payload())
        self.assertEqual(len(snapshot["daily"]), 10)
        self.assertEqual(snapshot["current"]["temperature_2m"], 10)
        self.assertEqual(snapshot["source_time"], sample_payload()["forecast"]["current"]["time"])

    def test_printing_press_envelope(self):
        raw = sample_payload()
        snapshot = forecast_model.parse_saved_forecast(
            {"meta": {}, "results": raw["forecast"]}, "City"
        )
        self.assertEqual(snapshot["city"], "City")

    def test_iso_rejected_not_guessed(self):
        payload = sample_payload()
        payload["forecast"]["current"]["time"] = "2025-11-02T01:00"
        with self.assertRaisesRegex(ValueError, "DST"):
            forecast_model.parse_saved_forecast(payload)

    def test_unit_conversion(self):
        self.assertEqual(forecast_model.to_display_temperature(10, "F"), 50)
        self.assertEqual(forecast_model.to_display_temperature(-40, "F"), -40)
        self.assertAlmostEqual(forecast_model.to_display_wind(16.09344, "F"), 10)
        self.assertEqual(forecast_model.to_display_wind(10, "C"), 10)
        self.assertIsNone(forecast_model.to_display_temperature(None, "F"))
        self.assertIsNone(forecast_model.to_display_wind(None, "F"))

    def test_wrong_units(self):
        payload = sample_payload()
        payload["forecast"]["current_units"]["temperature_2m"] = "°F"
        with self.assertRaises(ValueError):
            forecast_model.parse_saved_forecast(payload)

    def test_codes(self):
        for code in (0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77, 80, 81, 82, 85, 86, 95, 96, 99):
            self.assertNotEqual(forecast_model.describe_code(code), "Unknown conditions")
        self.assertEqual(forecast_model.describe_code(None), "Unknown conditions")
        self.assertEqual(forecast_model.describe_code(999), "Unknown conditions")

    def test_range_common_scale(self):
        self.assertEqual(forecast_model.common_scale_range(5, 15, 0, 20), (25, 50))
        self.assertEqual(forecast_model.common_scale_range(10, 10, 10, 10), (0, 100))
        self.assertIsNone(forecast_model.common_scale_range(None, 15, 0, 20))
        with self.assertRaises(ValueError):
            forecast_model.common_scale_range(15, 5, 0, 20)

    def test_missing_is_not_zero(self):
        payload = sample_payload()
        del payload["forecast"]["current"]["wind_speed_10m"]
        del payload["forecast"]["hourly"]["precipitation_probability"]
        payload["forecast"]["daily"]["temperature_2m_min"][0] = None
        snapshot = forecast_model.parse_saved_forecast(payload)
        self.assertIsNone(snapshot["current"]["wind_speed_10m"])
        self.assertIsNone(snapshot["hourly"][0]["precipitation_probability"])
        self.assertIsNone(snapshot["daily"][0]["temperature_2m_min"])

    def test_missing_sections(self):
        payload = sample_payload()
        del payload["forecast"]["hourly"]
        del payload["forecast"]["daily"]
        snapshot = forecast_model.parse_saved_forecast(payload)
        self.assertEqual(snapshot["daily"], [])
        self.assertEqual(len(forecast_model.build_hour_timeline(snapshot)), 1)

    def test_lengths(self):
        payload = sample_payload()
        payload["forecast"]["hourly"]["weather_code"].pop()
        with self.assertRaisesRegex(ValueError, "length"):
            forecast_model.parse_saved_forecast(payload)

    def test_chronology(self):
        snapshot = forecast_model.parse_saved_forecast(sample_payload())
        events = forecast_model.build_hour_timeline(snapshot)
        self.assertEqual(events, sorted(events, key=lambda e: (e["time"], e["kind"])))
        self.assertEqual(events[0]["kind"], "now")
        self.assertIn("sunset", [row["kind"] for row in events])
        self.assertIn("sunrise", [row["kind"] for row in events])
        self.assertEqual(events[0]["precipitation_probability"], 20)
        self.assertEqual(len([row for row in events if row["kind"] == "hour"]), 24)

    def test_dst_hours_remain_distinct(self):
        snapshot = forecast_model.parse_saved_forecast(sample_payload())
        events = forecast_model.build_hour_timeline(snapshot, 48)
        # 05:00 and 06:00 UTC are distinct instances of 01:00 in New York.
        times = [row["time"] for row in events if row["kind"] == "hour"]
        for stamp in (1762059600, 1762063200):
            self.assertIn(stamp, times)

    def test_escape_city_and_payload(self):
        snapshot = forecast_model.parse_saved_forecast(
            sample_payload(), '</script><img src=x onerror=alert(1)> & "city"'
        )
        page = card_renderer.render_card(snapshot)
        self.assertNotIn("<img src=x", page)
        self.assertIn("\\u003c/script\\u003e", page)
        self.assertIn("&lt;/script&gt;", page)

    def test_urls(self):
        self.assertTrue(
            open_meteo_client.ensure_allowed_url(
                "https://api.open-meteo.com/v1/forecast?latitude=1"
            )
        )
        for url in (
            "http://api.open-meteo.com/v1/forecast",
            "file:///etc/passwd",
            "https://api.open-meteo.com.evil.test/v1/forecast",
            "https://***@evil.test/v1/forecast",
            "https://api.open-meteo.com:8080/v1/forecast",
            "https://api.open-meteo.com/other",
            "https://api.open-meteo.com/v1/forecast#bad",
            "javascript:alert(1)",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                open_meteo_client.ensure_allowed_url(url)

    def test_error_response(self):
        for data in ({"error": True, "reason": "bad"}, {"forecast": {"error": True}}, [], {}):
            with self.assertRaises(ValueError):
                forecast_model.parse_saved_forecast(data)
        self.assertIn("&lt;bad&gt;", card_renderer.error_card("<bad>"))

    def test_validation(self):
        for field, value in (
            ("relative_humidity_2m", 200),
            ("temperature_2m", float("nan")),
            ("temperature_2m", "10"),
            ("is_day", 2),
            ("wind_speed_10m", -1),
            ("weather_code", 1.5),
        ):
            payload = sample_payload()
            payload["forecast"]["current"][field] = value
            with self.assertRaises(ValueError):
                forecast_model.parse_saved_forecast(payload)
        payload = sample_payload()
        payload["forecast"]["hourly"]["time"][1] = payload["forecast"]["hourly"]["time"][0]
        with self.assertRaises(ValueError):
            forecast_model.parse_saved_forecast(payload)
        payload = sample_payload()
        payload["forecast"]["daily"]["precipitation_probability_max"][0] = 101
        with self.assertRaises(ValueError):
            forecast_model.parse_saved_forecast(payload)
        payload = sample_payload()
        payload["forecast"]["daily"]["temperature_2m_min"][0] = 100
        with self.assertRaises(ValueError):
            forecast_model.parse_saved_forecast(payload)

    def test_cli_offline_and_visible_failure(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get("EVA_TEST_TMPDIR")) as tmp:
            folder = Path(tmp)
            source = folder / "fixture.json"
            out = folder / "card.html"
            source.write_text(json.dumps(sample_payload()), encoding="utf-8")
            with patch.object(
                cli.open_meteo_client, "fetch_envelope", side_effect=AssertionError("No network")
            ):
                self.assertEqual(cli.main(["--input", str(source), "-o", str(out)]), 0)
            self.assertIn("Synthetic test city", out.read_text(encoding="utf-8"))
            source.write_text('{"error":true}', encoding="utf-8")
            self.assertEqual(cli.main(["--input", str(source), "-o", str(out)]), 1)
            rendered = out.read_text(encoding="utf-8")
            self.assertIn("Weather unavailable", rendered)
            self.assertNotIn("Synthetic test city", rendered)

    def test_fetch_builds_explicit_request(self):
        place = {"latitude": 39.95, "longitude": -75.16, "name": "Philadelphia"}
        opener = _RecordingOpener(place=place)
        client = open_meteo_client.OpenMeteoClient(opener=opener)
        envelope = client.fetch_envelope("Display", 39.97, -75.13)
        url = opener.calls[-1]["url"]
        for token in (
            "timeformat=unixtime",
            "temperature_unit=celsius",
            "forecast_days=10",
            "wind_speed_unit=kmh",
            "timezone=auto",
        ):
            self.assertIn(token, url)
        self.assertIn("retrieved_at", envelope)
        self.assertIsNone(envelope["resolved_location"])
        # Without coordinates the first geocoding match supplies them.
        envelope = client.fetch_envelope("Philadelphia")
        self.assertEqual(envelope["resolved_location"], place)
        self.assertIn("latitude=39.95", opener.calls[-1]["url"])
        for args in (("X", 91, 0), ("X", 0, 181), ("X", 1, None), ("X", 0, 0, 15)):
            with self.assertRaises(ValueError):
                client.fetch_envelope(*args)

    def test_client_uses_stubbed_opener(self):
        opener = _RecordingOpener(place={"latitude": 39.95, "longitude": -75.16})
        client = open_meteo_client.OpenMeteoClient(opener=opener)
        result = client.get_json(
            "https://api.open-meteo.com/v1/forecast?latitude=39.97&longitude=-75.13"
        )
        client.get_json("https://geocoding-api.open-meteo.com/v1/search?name=Philadelphia")
        self.assertEqual(result, sample_payload()["forecast"])
        self.assertTrue(
            opener.calls[-1]["url"].startswith(
                "https://geocoding-api.open-meteo.com/v1/search?"
            )
        )
        self.assertTrue(opener.calls[-1]["user_agent"].startswith("eva-weather-cards/1.1.1"))
        self.assertEqual(opener.calls[-1]["timeout"], 30)
        self.assertEqual(len(opener.calls), 2)

    def test_invalid_url_never_opens_connection(self):
        class ExplodingOpener:
            def open(self, request, timeout=None):
                raise AssertionError("network used")

        client = open_meteo_client.OpenMeteoClient(opener=ExplodingOpener())
        with self.assertRaises(ValueError):
            client.get_json("https://evil.test/v1/forecast")

    def test_render_options(self):
        snapshot = forecast_model.parse_saved_forecast(sample_payload())
        with self.assertRaises(ValueError):
            card_renderer.render_card(snapshot, theme='dark"><img>')
        with self.assertRaises(ValueError):
            card_renderer.render_card(snapshot, unit="K")

    def test_fetch_errors_are_not_forecasts(self):
        for payload in (
            b'{"error":true,"reason":"bad request"}',
            b"[]",
            b"not JSON",
            b"x" * 4_000_001,
        ):
            client = open_meteo_client.OpenMeteoClient(opener=_StaticOpener(payload))
            with self.assertRaises((ValueError, json.JSONDecodeError)):
                client.get_json("https://api.open-meteo.com/v1/forecast")

        class FailingOpener:
            def open(self, request, timeout=None):
                raise URLError("offline")

        client = open_meteo_client.OpenMeteoClient(opener=FailingOpener())
        with self.assertRaises(URLError):
            client.get_json("https://api.open-meteo.com/v1/forecast")

    def test_redirect_refused(self):
        with self.assertRaisesRegex(ValueError, "redirect"):
            open_meteo_client.RedirectRefuser().redirect_request(
                None, None, 302, "found", {}, "https://evil.test/"
            )

    def test_no_private_api_or_browser_network(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        for token in (
            "fetch(",
            "XMLHttpRequest",
            "window.hermes",
            "hermesDesktop",
            "setInterval(",
            "https://cdn",
        ):
            self.assertNotIn(token, text)
        self.assertIn("connect-src 'none'", text)
        # The only message is the documented inline-preview size report.
        self.assertEqual(text.count("postMessage"), 1)
        self.assertIn("parent.postMessage({type: 'hermes-inline-preview-size'", text)

    def test_card_blends_into_host_theme(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("html,body{background:transparent}", text)
        self.assertNotIn("background:var(--background", text)

    def test_footer_uses_fetch_time(self):
        payload = dict(sample_payload(), retrieved_at="2026-11-02T15:20:00+00:00")
        page = card_renderer.render_card(forecast_model.parse_saved_forecast(payload))
        self.assertIn("Updated ", page)
        self.assertIn('"retrieved_at": "2026-11-02T15:20:00+00:00"', page)


if __name__ == "__main__":
    unittest.main()
