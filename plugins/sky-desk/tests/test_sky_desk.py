"""Sky Desk: manifest, status, sun, moon, ISS and CLI (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import CliContext, ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from sky_desk_fixtures import (
    NOW,
    NOW_ISO,
    OPEN_NOTIFY_ISS_PAYLOAD,
    SSS_POLAR_DAY_PAYLOAD,
    SSS_POLAR_NIGHT_PAYLOAD,
    SSS_SUN_PAYLOAD,
    USNO_MOON_PAYLOAD,
    USNO_POLAR_DAY_PAYLOAD,
    USNO_POLAR_NIGHT_PAYLOAD,
    USNO_SUN_PAYLOAD,
    WHERETHEISS_PAYLOAD,
    FakeResponse,
    _cli_handler,
    _fetcher,
    _services,
)
from sky_desk_test_support import ROOT, load_package, submodule


def _query(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _store(tmp_path, routes, **settings):
    store_mod = submodule("store")
    fetch, calls = _fetcher(routes)
    store = store_mod.SkyDeskStore(
        _services(tmp_path, **settings), fetcher=fetch, clock=lambda: NOW
    )
    return store, calls


def _fake_urlopen(routes):
    """urlopen stand-in routing by URL fragment; records requests."""
    calls = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        calls.append(
            {
                "url": url,
                "headers": {
                    "User-Agent": request.get_header("User-agent"),
                    "Accept": request.get_header("Accept"),
                },
                "timeout": timeout,
            }
        )
        for fragment, payload in routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                return FakeResponse(payload)
        raise AssertionError(f"unexpected URL: {url}")

    return fake_urlopen, calls


def test_manifest_tools_cli_and_files():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["sky_iss", "sky_moon", "sky_status", "sky_sun"]
    assert module.TOOLSET == "sky-desk"

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: sky-desk" in text
    assert "label: Sky Desk" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "version: 0.1.0" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    for key in ("request_timeout_seconds", "allow_http_iss"):
        assert f"  {key}:" in text
    assert "USNO" in text and "sunrise-sunset.org" in text and "Open Notify" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "sky",
        "sky iss",
        "sky moon",
        "sky status",
        "sky sun",
    ]
    for filename in (
        "README.md",
        "LICENSE",
        ".gitignore",
        "plugin.yaml",
        "__init__.py",
        "store.py",
        "tools.py",
        "cli.py",
    ):
        assert (ROOT / filename).is_file()
    assert (ROOT / "tests" / "conftest.py").is_file()
    assert (ROOT / "tests" / "sky_desk_test_support.py").is_file()


def test_status_sources_caveats_and_settings(tmp_path):
    store_mod = submodule("store")
    result = store_mod.SkyDeskStore(_services(tmp_path)).status()

    assert result["ok"] is True
    assert result["plugin"] == "sky-desk"
    assert result["version"] == "0.1.0"
    assert result["toolset"] == "sky-desk"
    assert result["tools"] == ["sky_iss", "sky_moon", "sky_status", "sky_sun"]
    assert result["verified_on"] == "2027-01-02"
    assert result["timeout_seconds"] == 15
    assert result["settings"] == {
        "request_timeout_seconds": 15,
        "allow_http_iss": True,
    }
    sources = result["sources"]
    assert sources["sun"]["primary"]["url"].endswith("/api/rstt/oneday")
    assert sources["sun"]["primary"]["verified"] is True
    assert sources["sun"]["fallback"]["url"] == "https://api.sunrise-sunset.org/json"
    assert sources["moon"]["primary"]["url"].endswith("/api/moon/phases/date")
    assert "mean-synodic" in sources["moon"]["fallback"]["name"]
    iss = sources["iss"]
    assert iss["primary"]["url"] == "http://api.open-notify.org/iss-now.json"
    assert iss["primary"]["protocol"] == "http"
    assert iss["primary"]["explicit_http_allowlist"] is True
    assert iss["primary"]["https_available"] is False
    assert iss["fallback"]["url"] == "https://api.wheretheiss.at/v1/satellites/25544"
    assert iss["not_used"]["url"] == "http://api.open-notify.org/astros.json"
    caveats = " ".join(result["caveats"])
    assert "upper edge" in caveats
    assert "polar" in caveats.lower()
    assert "12:00 UTC" in caveats
    assert "sub-satellite" in caveats
    assert "allowlist" in caveats.lower()
    notes = " ".join(result["notes"])
    assert "2027-01-02" in notes
    assert "connection refused" in notes
    assert "stale" in notes
    assert "properties.data" in notes
    assert "urllib" in notes
    assert result["limits"]["timezone_min"] == -12
    assert result["limits"]["timezone_max"] == 14
    assert result["limits"]["date_min"] == "1700-01-01"
    assert result["limits"]["date_max"] == "2100-12-31"
    assert "date={date}" in result["endpoints"]["sun_usno"]


def test_status_timeout_and_allow_http_settings(tmp_path):
    store_mod = submodule("store")
    for raw, expected in (
        (30, 30),
        (999, 60),
        (0, 1),
        (-5, 1),
        ("x", 15),
        (True, 15),
        (15.5, 15),
    ):
        result = store_mod.SkyDeskStore(
            _services(tmp_path, request_timeout_seconds=raw)
        ).status()
        assert result["timeout_seconds"] == expected

    for raw, expected in (
        (False, False),
        ("false", False),
        ("0", False),
        ("no", False),
        (True, True),
        ("true", True),
        ("yes", True),
        ("1", True),
        (None, True),
        ("bogus", True),
        (0, True),
    ):
        result = store_mod.SkyDeskStore(_services(tmp_path, allow_http_iss=raw)).status()
        assert result["settings"]["allow_http_iss"] is expected, raw


def test_sun_usno_normalizes_and_uses_expected_url(tmp_path):
    store, calls = _store(tmp_path, [("/api/rstt/oneday", USNO_SUN_PAYLOAD)])
    result = store.sun(lat=40.7128, lon=-74.006, date="2027-01-02")

    assert len(calls) == 1
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "aa.usno.navy.mil"
    assert parsed.path == "/api/rstt/oneday"
    assert _query(calls[0]["url"]) == {
        "date": ["2027-01-02"],
        "coords": ["40.7128,-74.006"],
        "tz": ["0"],
    }
    assert "EvaSkyDesk" in calls[0]["headers"]["User-Agent"]
    assert calls[0]["headers"]["Accept"] == "application/json"

    assert result["ok"] is True
    assert result["source"] == "usno"
    assert result["fallback_from"] is None
    assert result["date"] == "2027-01-02"
    assert result["lat"] == 40.7128 and result["lon"] == -74.006
    assert result["timezone_offset_hours"] == 0.0
    assert result["sunrise_utc"] == "2027-01-02T12:20:00Z"
    assert result["sunset_utc"] == "2027-01-02T21:40:00Z"
    assert result["solar_noon_utc"] == "2027-01-02T17:00:00Z"
    assert result["day_length_minutes"] == 560.0
    assert result["civil_twilight_begin"] == "2027-01-02T11:49:00Z"
    assert result["civil_twilight_end"] == "2027-01-02T22:11:00Z"
    assert result["civil_twilight_begin_utc"] == result["civil_twilight_begin"]
    assert result["civil_twilight_end_utc"] == result["civil_twilight_end"]
    assert result["sunrise_local"] == "2027-01-02T12:20:00Z"
    assert result["polar_day"] is False and result["polar_night"] is False
    assert result["precision"] == "minute"
    assert result["fetched_at"] == NOW_ISO
    assert "upper edge" in result["note"]
    assert any("upper edge" in note for note in result["notes"])


def test_sun_timezone_offset_and_default_date(tmp_path):
    store, calls = _store(tmp_path, [("/api/rstt/oneday", USNO_SUN_PAYLOAD)])
    result = store.sun(lat=40.7128, lon=-74.006, timezone=-5)

    # No date -> today UTC from the injected clock (NOW = 2027-01-02T18:00Z).
    assert _query(calls[0]["url"])["date"] == ["2027-01-02"]
    assert result["date"] == "2027-01-02"
    assert result["timezone_offset_hours"] == -5.0
    assert result["sunrise_utc"] == "2027-01-02T12:20:00Z"
    assert result["sunrise_local"] == "2027-01-02T07:20:00-05:00"
    assert result["sunset_local"] == "2027-01-02T16:40:00-05:00"
    assert result["solar_noon_local"] == "2027-01-02T12:00:00-05:00"
    assert result["civil_twilight_begin_local"] == "2027-01-02T06:49:00-05:00"

    # Half-hour offsets render with minutes.
    half, half_calls = _store(tmp_path, [("/api/rstt/oneday", USNO_SUN_PAYLOAD)])
    half_result = half.sun(lat=40.7128, lon=-74.006, date="2027-01-02", timezone=5.5)
    assert _query(half_calls[0]["url"])["tz"] == ["0"]
    assert half_result["sunrise_local"] == "2027-01-02T17:50:00+05:30"


def test_sun_polar_day_and_night_usno(tmp_path):
    store, _ = _store(tmp_path, [("/api/rstt/oneday", USNO_POLAR_DAY_PAYLOAD)])
    day = store.sun(lat=78.2232, lon=15.6267, date="2027-06-21")
    assert day["source"] == "usno"
    assert day["sunrise_utc"] is None and day["sunset_utc"] is None
    assert day["solar_noon_utc"] == "2027-06-21T10:59:00Z"
    assert day["day_length_minutes"] == 1440.0
    assert day["polar_day"] is True and day["polar_night"] is False
    assert any("continuously above" in note for note in day["notes"])

    store_night, _ = _store(tmp_path, [("/api/rstt/oneday", USNO_POLAR_NIGHT_PAYLOAD)])
    night = store_night.sun(lat=78.2232, lon=15.6267, date="2027-12-21")
    assert night["sunrise_utc"] is None and night["sunset_utc"] is None
    assert night["solar_noon_utc"] is None
    assert night["day_length_minutes"] == 0.0
    assert night["polar_night"] is True and night["polar_day"] is False
    assert any("continuously below" in note for note in night["notes"])


def test_sun_falls_back_to_sunrise_sunset_org(tmp_path):
    store, calls = _store(
        tmp_path,
        [
            ("/api/rstt/oneday", RuntimeError("usno down")),
            ("/json", SSS_SUN_PAYLOAD),
        ],
    )
    result = store.sun(lat=40.7128, lon=-74.006, date="2027-01-02")

    assert len(calls) == 2
    assert "date=2027-01-02" in calls[1]["url"]
    assert "lat=40.7128" in calls[1]["url"]
    assert "lng=-74.006" in calls[1]["url"]
    assert "formatted=0" in calls[1]["url"]
    assert result["source"] == "sunrise-sunset.org"
    assert result["fallback_from"].startswith("usno: ")
    assert "RuntimeError" in result["fallback_from"]
    assert result["sunrise_utc"] == "2027-01-02T12:20:01Z"
    assert result["sunset_utc"] == "2027-01-02T21:40:03Z"
    assert result["solar_noon_utc"] == "2027-01-02T17:00:02Z"
    assert result["day_length_minutes"] == 560.0
    assert result["civil_twilight_begin"] == "2027-01-02T11:49:22Z"
    assert result["civil_twilight_end"] == "2027-01-02T22:10:42Z"
    assert result["polar_day"] is False and result["polar_night"] is False
    assert result["precision"] == "second"
    assert any("sunrise-sunset.org" in note for note in result["notes"])


def test_sun_falls_back_when_usno_shape_is_unexpected(tmp_path):
    store, calls = _store(
        tmp_path,
        [
            ("/api/rstt/oneday", {"properties": {"data": "old text table"}}),
            ("/json", SSS_SUN_PAYLOAD),
        ],
    )
    result = store.sun(lat=40.7128, lon=-74.006, date="2027-01-02")
    assert len(calls) == 2
    assert result["source"] == "sunrise-sunset.org"
    assert "properties.data" in result["fallback_from"]
    assert result["sunrise_utc"] == "2027-01-02T12:20:01Z"


def test_sun_fallback_polar_placeholders(tmp_path):
    store, _ = _store(
        tmp_path,
        [
            ("/api/rstt/oneday", RuntimeError("down")),
            ("/json", SSS_POLAR_DAY_PAYLOAD),
        ],
    )
    day = store.sun(lat=78.2232, lon=15.6267, date="2027-06-21")
    assert day["source"] == "sunrise-sunset.org"
    assert day["sunrise_utc"] is None and day["sunset_utc"] is None
    assert day["civil_twilight_begin"] is None and day["civil_twilight_end"] is None
    assert day["solar_noon_utc"] == "2027-06-21T10:59:15Z"
    assert day["polar_day"] is True and day["polar_night"] is False
    assert day["day_length_minutes"] == 1440.0

    store_night, _ = _store(
        tmp_path,
        [
            ("/api/rstt/oneday", RuntimeError("down")),
            ("/json", SSS_POLAR_NIGHT_PAYLOAD),
        ],
    )
    night = store_night.sun(lat=78.2232, lon=15.6267, date="2027-12-21")
    assert night["sunrise_utc"] is None and night["sunset_utc"] is None
    assert night["solar_noon_utc"] == "2027-12-21T10:55:24Z"
    assert night["polar_night"] is True and night["polar_day"] is False
    assert night["day_length_minutes"] == 0.0


def test_sun_validation_at_store_level(tmp_path):
    store_mod = submodule("store")
    store = store_mod.SkyDeskStore(_services(tmp_path), fetcher=_fetcher([])[0])
    for kwargs in (
        {"lat": 91, "lon": 0},
        {"lat": 0, "lon": 181},
        {"lat": float("nan"), "lon": 0},
        {"lat": "x", "lon": 0},
        {"lat": 0, "lon": 0, "timezone": 15},
        {"lat": 0, "lon": 0, "timezone": "x"},
        {"lat": 0, "lon": 0, "date": "2027-1-2"},
        {"lat": 0, "lon": 0, "date": "2027-02-30"},
        {"lat": 0, "lon": 0, "date": "1699-12-31"},
        {"lat": 0, "lon": 0, "date": "2101-01-01"},
        {"lat": 0, "lon": 0, "date": 20270102},
    ):
        with pytest.raises(store_mod.SkyDeskError) as info:
            store.sun(**kwargs)
        assert info.value.reason == "invalid_arguments", kwargs


def test_moon_usno_normalizes(tmp_path):
    store, calls = _store(tmp_path, [("/api/moon/phases/date", USNO_MOON_PAYLOAD)])
    result = store.moon(date="2027-01-02")

    assert len(calls) == 1
    parsed = urllib.parse.urlsplit(calls[0]["url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "aa.usno.navy.mil"
    assert parsed.path == "/api/moon/phases/date"
    # 40-day lookback from 2027-01-02 -> 2026-11-23, 12 phases requested.
    assert _query(calls[0]["url"]) == {"date": ["2026-11-23"], "nump": ["12"]}

    assert result["ok"] is True
    assert result["source"] == "usno+local"
    assert result["fallback_from"] is None
    assert result["date"] == "2027-01-02"
    assert result["phase_name"] == "Waning Crescent"
    assert result["illumination_percent"] == 24.8
    assert result["age_days"] == 24.5
    assert result["next_new"] == "2027-01-07T20:24:00Z"
    assert result["next_full"] == "2027-01-22T12:17:00Z"
    assert result["previous_new"] == "2026-12-09T00:52:00Z"
    assert result["calculated_for"] == "2027-01-02T12:00:00Z"
    assert result["fetched_at"] == NOW_ISO
    assert "12:00 UTC" in result["note"]
    assert any("cosine" in note for note in result["notes"])


def test_moon_default_date_and_phase_boundaries(tmp_path):
    store, calls = _store(tmp_path, [("/api/moon/phases/date", USNO_MOON_PAYLOAD)])
    default = store.moon()
    assert default["date"] == "2027-01-02"
    assert _query(calls[0]["url"])["date"] == ["2026-11-23"]

    # On the new-moon date before the 20:24 UTC instant: still the dark side of
    # the lunation (within the New Moon label band), and next_new is that same day.
    before_new = store.moon(date="2027-01-07")
    assert before_new["next_new"] == "2027-01-07T20:24:00Z"
    assert before_new["next_full"] == "2027-01-22T12:17:00Z"
    assert before_new["phase_name"] == "New Moon"
    assert before_new["illumination_percent"] < 1.0
    assert before_new["age_days"] == 29.5

    # The day after: still inside the New Moon band (USNO also labels 2027-01-08
    # "New Moon" with fracillum 0%), bracketed by the new moons.
    after_new = store.moon(date="2027-01-08")
    assert after_new["previous_new"] == "2027-01-07T20:24:00Z"
    assert after_new["next_new"] == "2027-02-06T15:56:00Z"
    assert after_new["phase_name"] == "New Moon"
    assert 0.6 <= after_new["age_days"] <= 0.7

    # Two days after: waxing crescent (USNO labels 2027-01-09 at 2% the same).
    waxing = store.moon(date="2027-01-09")
    assert waxing["phase_name"] == "Waxing Crescent"
    assert waxing["illumination_percent"] == 2.6

    # Phase names track USNO curphase-style thresholds:
    # 46.5% just before first quarter is still Waxing Crescent, 98.6% is
    # Waxing Gibbous, and 100% on the full-moon date is Full Moon.
    pre_quarter = store.moon(date="2027-01-15")
    assert pre_quarter["phase_name"] == "Waxing Crescent"
    assert pre_quarter["illumination_percent"] == 46.5
    pre_full = store.moon(date="2027-01-21")
    assert pre_full["phase_name"] == "Waxing Gibbous"
    assert pre_full["illumination_percent"] == 98.6

    # On the full-moon date at noon: next_full is 12:17 UTC that day.
    full_day = store.moon(date="2027-01-22")
    assert full_day["next_full"] == "2027-01-22T12:17:00Z"
    assert full_day["phase_name"] == "Full Moon"


def test_moon_falls_back_to_local_mean_lunation(tmp_path):
    store, calls = _store(tmp_path, [("/api/moon/phases/date", RuntimeError("down"))])
    result = store.moon(date="2027-01-02")
    assert len(calls) == 1
    assert result["source"] == "local_approximation"
    assert result["fallback_from"].startswith("usno: ")
    assert result["phase_name"] == "Waning Crescent"
    assert result["illumination_percent"] == 30.3
    assert result["age_days"] == 24.1
    assert result["next_new"] == "2027-01-07T23:26:00Z"
    assert result["next_full"] == "2027-01-22T17:48:02Z"
    assert result["previous_new"] == "2026-12-09T10:41:58Z"
    assert any("mean synodic month" in note for note in result["notes"])

    # A malformed USNO payload also triggers the local fallback rather than failing.
    bad_store, _ = _store(tmp_path, [("/api/moon/phases/date", {"phasedata": []})])
    bad = bad_store.moon(date="2027-01-02")
    assert bad["source"] == "local_approximation"
    assert "phasedata" in bad["fallback_from"]


def test_moon_validation_and_bad_phase_rows(tmp_path):
    store_mod = submodule("store")
    store, _ = _store(tmp_path, [("/api/moon/phases/date", USNO_MOON_PAYLOAD)])
    for bad in ("2027-1-2", "2027-02-30", "1699-12-31", "not-a-date", 5):
        with pytest.raises(store_mod.SkyDeskError) as info:
            store.moon(date=bad)
        assert info.value.reason == "invalid_arguments", bad

    # Junk rows are ignored; the remaining phases still bracket the date.
    payload = {
        "phasedata": [
            {"phase": "New Moon", "year": 2026, "month": 12, "day": 9, "time": "00:52"},
            {"phase": "Bad", "year": "x", "month": 1, "day": 1, "time": "00:00"},
            {"phase": "New Moon", "year": 2027, "month": 1, "day": 7, "time": "20:24"},
            {"phase": "Full Moon", "year": 2027, "month": 1, "day": 22, "time": "12:17"},
            {"phase": "New Moon", "year": 2027, "month": 2, "day": 6, "time": "15:56"},
        ]
    }
    junk_store, _ = _store(tmp_path, [("/api/moon/phases/date", payload)])
    result = junk_store.moon(date="2027-01-02")
    assert result["phase_name"] == "Waning Crescent"
    # Only new/full rows bracket this date; no principal-phase interpolation
    # points beyond full -> uses the new-moon fraction (cosine: ~28.6%).
    assert result["illumination_percent"] == 28.6


def test_iss_open_notify_is_primary(tmp_path):
    store, calls = _store(tmp_path, [("iss-now.json", OPEN_NOTIFY_ISS_PAYLOAD)])
    result = store.iss()
    assert len(calls) == 1
    assert calls[0]["url"] == "http://api.open-notify.org/iss-now.json"
    assert "EvaSkyDesk" in calls[0]["headers"]["User-Agent"]
    assert result["ok"] is True
    assert result["source"] == "open-notify-http"
    assert result["lat"] == 40.7 and result["lon"] == -73.9
    assert result["timestamp"] == "2027-01-02T16:27:41Z"
    assert result["timestamp_unix"] == 1_798_907_261
    assert result["altitude_km"] is None
    assert result["velocity_kmh"] is None
    assert result["visibility"] is None
    assert result["endpoint"] == "http://api.open-notify.org/iss-now.json"
    assert "sub-satellite" in result["note"]
    notes = " ".join(result["notes"])
    assert "plain HTTP" in notes and "allowlisted" in notes.lower()
    assert "astros.json" not in result["notes"][0]


def test_iss_wheretheiss_fallback_and_https_mode(tmp_path):
    store, calls = _store(
        tmp_path,
        [
            ("iss-now.json", RuntimeError("open notify down")),
            ("/v1/satellites/25544", WHERETHEISS_PAYLOAD),
        ],
    )
    result = store.iss()
    assert len(calls) == 2
    assert calls[0]["url"].startswith("http://api.open-notify.org/")
    assert calls[1]["url"] == "https://api.wheretheiss.at/v1/satellites/25544"
    assert result["source"] == "wheretheiss.at"
    assert result["lat"] == pytest.approx(-43.737521180926)
    assert result["lon"] == pytest.approx(-5.2972649590576)
    assert result["timestamp"] == "2027-01-02T16:27:49Z"
    assert result["altitude_km"] == 431.91
    assert result["velocity_kmh"] == 27546.29
    assert result["visibility"] == "daylight"
    notes = " ".join(result["notes"])
    assert "fallback" in notes
    assert "wheretheiss.at" in notes
    assert "stale" in notes

    # allow_http_iss=false skips Open Notify entirely and uses HTTPS only.
    secure, secure_calls = _store(
        tmp_path, [("/v1/satellites/25544", WHERETHEISS_PAYLOAD)], allow_http_iss=False
    )
    secure_result = secure.iss()
    assert len(secure_calls) == 1
    assert secure_calls[0]["url"].startswith("https://api.wheretheiss.at/")
    assert secure_result["source"] == "wheretheiss.at"
    assert any("allow_http_iss is false" in note for note in secure_result["notes"])


def test_iss_both_sources_fail_and_bad_payloads(tmp_path):
    store_mod = submodule("store")
    store, calls = _store(
        tmp_path,
        [
            ("iss-now.json", RuntimeError("down")),
            ("/v1/satellites/25544", RuntimeError("also down")),
        ],
    )
    with pytest.raises(store_mod.SkyDeskError) as info:
        store.iss()
    assert info.value.reason == "network"
    assert "open-notify" in str(info.value)
    assert "wheretheiss.at" in str(info.value)
    assert len(calls) == 2
    assert "iss-now.json" in calls[0]["url"]
    assert "/v1/satellites/25544" in calls[1]["url"]

    bad_store, _ = _store(
        tmp_path, [("iss-now.json", {"message": "error", "iss_position": {}})]
    )
    with pytest.raises(store_mod.SkyDeskError) as info:
        bad_store.iss()
    assert "open-notify" in str(info.value)
    assert "wheretheiss.at" in str(info.value)  # falls through to fallback, fails


def test_fetch_url_guards_and_error_mapping(tmp_path, monkeypatch):
    store_mod = submodule("store")
    store = store_mod.SkyDeskStore(_services(tmp_path))
    for url, allow_http in (
        ("https://evil.example/iss-now.json", True),
        ("https://api.open-notify.org/iss-now.json", True),
        ("http://api.open-notify.org/iss-now.json", False),
        ("http://aa.usno.navy.mil/api/rstt/oneday?date=2027-01-02", True),
        ("https://aa.usno.navy.mil/api/other", True),
        ("https://api.sunrise-sunset.org/x", True),
        ("https://api.wheretheiss.at/v1/satellites/999999", True),
        ("https://user@aa.usno.navy.mil/api/rstt/oneday", True),
    ):
        with pytest.raises(store_mod.SkyDeskError) as info:
            store._fetch_json("test", url, allow_http_iss=allow_http)
        assert info.value.reason == "invalid_arguments", url

    # The allowlisted HTTP ISS URL is accepted only with allow_http_iss=True.
    class Guardian:
        def __call__(self, url, headers):
            return {"ok": True}

    allowed = store_mod.SkyDeskStore(
        _services(tmp_path),
        fetcher=Guardian(),
        clock=lambda: NOW,
    )
    assert allowed._fetch_json(
        "test", "http://api.open-notify.org/iss-now.json", allow_http_iss=True
    ) == {"ok": True}

    # HTTPError: JSON error body is surfaced; status/reason mapped.
    def raising_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"error": "Latitude Out-of-Bounds"}'),
        )

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", raising_urlopen)
    with pytest.raises(store_mod.SkyDeskError) as info:
        store._fetch_json(
            "USNO", "https://aa.usno.navy.mil/api/rstt/oneday?date=2027-01-02"
        )
    assert info.value.reason == "http"
    assert info.value.status == 400
    assert "Latitude Out-of-Bounds" in str(info.value)

    def rate_limited(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many", {}, io.BytesIO(b""))

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", rate_limited)
    with pytest.raises(store_mod.SkyDeskError) as info:
        store._fetch_json("wheretheiss", "https://api.wheretheiss.at/v1/satellites/25544")
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429

    # Oversized body -> too_large.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"x" * (store_mod.MAX_BODY_BYTES + 1)),
    )
    with pytest.raises(store_mod.SkyDeskError) as info:
        store._fetch_json("wheretheiss", "https://api.wheretheiss.at/v1/satellites/25544")
    assert info.value.reason == "too_large"

    # Non-JSON body -> bad_upstream_response.
    monkeypatch.setattr(
        store_mod.urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(b"<html>nope</html>"),
    )
    with pytest.raises(store_mod.SkyDeskError) as info:
        store._fetch_json("wheretheiss", "https://api.wheretheiss.at/v1/satellites/25544")
    assert info.value.reason == "bad_upstream_response"


def test_urlopen_path_and_tool_boundaries_end_to_end(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")

    fake_urlopen, calls = _fake_urlopen(
        [
            ("/api/rstt/oneday", USNO_SUN_PAYLOAD),
            ("/api/moon/phases/date", USNO_MOON_PAYLOAD),
            ("iss-now.json", OPEN_NOTIFY_ISS_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    fake_services = FakeServices(
        profile_home=tmp_path,
        settings={"request_timeout_seconds": 9, "allow_http_iss": True},
    )
    with TestHost(module.plugin, services=fake_services, plugin_id="sky-desk") as host:
        status = host.call_tool("sky_status", {})
        assert status["timeout_seconds"] == 9
        assert status["settings"]["request_timeout_seconds"] == 9

        sun = host.call_tool(
            "sky_sun", {"lat": 40.7128, "lon": -74.006, "date": "2027-01-02"}
        )
        assert sun["source"] == "usno"
        assert sun["sunrise_utc"] == "2027-01-02T12:20:00Z"

        moon = host.call_tool("sky_moon", {"date": "2027-01-02"})
        assert moon["phase_name"] == "Waning Crescent"

        iss = host.call_tool("sky_iss", {})
        assert iss["source"] == "open-notify-http"
        assert iss["lat"] == 40.7

        # Production transport: descriptive UA, JSON accept and configured timeout.
        assert len(calls) == 3
        for call in calls:
            assert "EvaSkyDesk/0.1" in call["headers"]["User-Agent"]
            assert call["headers"]["Accept"] == "application/json"
            assert call["timeout"] == 9.0

        # ToolParams schema rejections (pydantic strict, bounds).
        for tool_name, payload in (
            ("sky_sun", {"lat": 91, "lon": 0}),
            ("sky_sun", {"lat": 0, "lon": -181}),
            ("sky_sun", {"lat": 0, "lon": 0, "timezone": 15}),
            ("sky_sun", {"lat": 0, "lon": 0, "timezone": -13}),
            ("sky_sun", {"lat": 0, "lon": 0, "date": "x" * 17}),
            ("sky_moon", {"date": "x" * 17}),
        ):
            with pytest.raises(ArgumentError):
                host.call_tool(tool_name, payload)

        # Handler-level validation returns ToolError, never raises.
        for tool_name, payload in (
            ("sky_sun", {"lat": 0, "lon": 0, "date": "2027-02-30"}),
            ("sky_sun", {"lat": 0, "lon": 0, "date": "1699-01-01"}),
            ("sky_sun", {"lat": 0, "lon": 0, "date": "2027-1-2"}),
            ("sky_moon", {"date": "2101-01-01"}),
            ("sky_moon", {"date": "not-a-date"}),
        ):
            error = host.call_tool(tool_name, payload)
            assert isinstance(error, ToolError), (tool_name, payload)
            assert error.details["reason"] == "invalid_arguments"

        # CLI surfaces.
        root = host.run_command("sky", {})
        assert root.status == 0 and "Usage: eva sky" in root.text

        status_json = host.run_command("sky status", {"json": True})
        assert status_json.status == 0
        assert json.loads(status_json.text)["timeout_seconds"] == 9

        sun_json = host.run_command(
            "sky sun",
            {"lat": "40.7128", "lon": "-74.006", "date": "2027-01-02", "json": True},
        )
        assert sun_json.status == 0
        payload = json.loads(sun_json.text)
        assert payload["sunrise_utc"] == "2027-01-02T12:20:00Z"
        assert payload["day_length_minutes"] == 560.0

        moon_json = host.run_command("sky moon", {"date": "2027-01-02", "json": True})
        assert moon_json.status == 0
        assert json.loads(moon_json.text)["phase_name"] == "Waning Crescent"

        iss_json = host.run_command("sky iss", {"json": True})
        assert iss_json.status == 0
        assert json.loads(iss_json.text)["source"] == "open-notify-http"

        # CLI errors exit 1 with a leading ✗.
        missing = host.run_command("sky sun", {})
        assert missing.status == 1 and missing.text.startswith("✗")
        assert "lat and lon" in missing.text

        bad_lat = host.run_command(
            "sky sun", {"lat": "north", "lon": "0"}
        )
        assert bad_lat.status == 1 and bad_lat.text.startswith("✗")

        bad_date = host.run_command("sky moon", {"date": "2027-13-40"})
        assert bad_date.status == 1 and bad_date.text.startswith("✗")
        assert "date" in bad_date.text

        bad_tz = host.run_command(
            "sky sun",
            {"lat": "0", "lon": "0", "timezone": 99},
        )
        assert bad_tz.status == 1 and bad_tz.text.startswith("✗")
        assert "timezone" in bad_tz.text


def test_unexpected_exceptions_become_tool_errors(tmp_path):
    module = load_package()
    store_mod = submodule("store")
    tools_mod = submodule("tools")
    cli_mod = submodule("cli")

    class Boom(dict):
        def get(self, *args, **kwargs):
            raise RuntimeError("kaboom")

    original = store_mod.SkyDeskStore

    class ExplodingStore(original):
        def __init__(self, services, **kwargs):
            super().__init__(
                services, fetcher=lambda url, headers: Boom(), clock=lambda: NOW
            )

    with TestHost(
        module.plugin,
        services=FakeServices(profile_home=tmp_path),
        plugin_id="sky-desk",
    ) as host:
        # Swap in a store whose fetcher returns an object that explodes when parsed.
        tools_mod.SkyDeskStore = ExplodingStore
        cli_mod.SkyDeskStore = ExplodingStore
        try:
            sun = host.call_tool("sky_sun", {"lat": 0, "lon": 0, "date": "2027-01-02"})
            assert isinstance(sun, ToolError)
            assert sun.details["reason"] == "error"
            assert "Sky Desk sun failed" in sun.message

            moon = host.call_tool("sky_moon", {"date": "2027-01-02"})
            assert isinstance(moon, ToolError)
            assert moon.details["reason"] == "error"

            iss = host.call_tool("sky_iss", {})
            assert isinstance(iss, ToolError)
            assert iss.details["reason"] == "error"

            cli_res = host.run_command(
                "sky sun", {"lat": "0", "lon": "0", "date": "2027-01-02"}
            )
            assert cli_res.status == 1 and cli_res.text.startswith("✗")
        finally:
            tools_mod.SkyDeskStore = original
            cli_mod.SkyDeskStore = original


def test_cli_text_formatting_and_fallback_message(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fake_urlopen, calls = _fake_urlopen(
        [
            ("/api/rstt/oneday", urllib.error.URLError("usno down")),
            ("/json", SSS_SUN_PAYLOAD),
            ("/api/moon/phases/date", urllib.error.URLError("usno down")),
            ("iss-now.json", urllib.error.URLError("open notify down")),
            ("/v1/satellites/25544", WHERETHEISS_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    services = _services(tmp_path)
    ctx = CliContext(plugin_id="sky-desk", services=services)

    status = _cli_handler(module, "sky status")(ctx, {})
    assert status.status == 0
    assert "Sky Desk" in status.text
    assert "USNO" in status.text
    assert "Open Notify" in status.text
    assert "allow_http_iss=True" in status.text

    sun = _cli_handler(module, "sky sun")(
        ctx, {"lat": "40.7128", "lon": "-74.006", "date": "2027-01-02"}
    )
    assert sun.status == 0
    assert "sunrise-sunset.org" in sun.text
    assert "2027-01-02T12:20:01Z" in sun.text
    assert "day length: 560.0 min" in sun.text

    moon = _cli_handler(module, "sky moon")(ctx, {"date": "2027-01-02"})
    assert moon.status == 0
    assert "Waning Crescent" in moon.text
    assert "local_approximation" in moon.text
    assert "next new moon:  2027-01-07T23:26:00Z" in moon.text

    iss = _cli_handler(module, "sky iss")(ctx, {})
    assert iss.status == 0
    assert "wheretheiss.at" in iss.text
    assert "431.91 km" in iss.text
    assert "daylight" in iss.text
    assert any(call["url"].endswith("/v1/satellites/25544") for call in calls)


def test_cli_polar_and_json_outputs(tmp_path, monkeypatch):
    module = load_package()
    store_mod = submodule("store")
    fake_urlopen, _ = _fake_urlopen(
        [
            ("/api/rstt/oneday", USNO_POLAR_DAY_PAYLOAD),
            ("/api/moon/phases/date", USNO_MOON_PAYLOAD),
        ]
    )
    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    ctx = CliContext(plugin_id="sky-desk", services=_services(tmp_path))

    sun = _cli_handler(module, "sky sun")(
        ctx, {"lat": "78.2232", "lon": "15.6267", "date": "2027-06-21"}
    )
    assert sun.status == 0
    assert "polar day" in sun.text
    assert "1440.0 min" in sun.text

    sun_json = _cli_handler(module, "sky sun")(
        ctx,
        {
            "lat": "78.2232",
            "lon": "15.6267",
            "date": "2027-06-21",
            "timezone": 1.0,
            "json": True,
        },
    )
    assert sun_json.status == 0
    payload = json.loads(sun_json.text)
    assert payload["polar_day"] is True
    assert payload["day_length_minutes"] == 1440.0
    assert payload["timezone_offset_hours"] == 1.0
