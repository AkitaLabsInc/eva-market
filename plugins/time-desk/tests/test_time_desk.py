"""Time Desk: timezone lookup, conversion, overlap, tool and CLI tests (offline)."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from time_desk_test_support import load_package, submodule

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
USER_AGENT = "Eva Time Desk/0.1 (contact@example.invalid)"

GEO_PAYLOAD = {
    "results": [
        {
            "id": 6167865,
            "name": "Toronto",
            "latitude": 43.65333,
            "longitude": -79.38389,
            "elevation": 92.0,
            "feature_code": "PPLA",
            "country_code": "CA",
            "admin1_id": 6093943,
            "timezone": "America/Toronto",
            "population": 2794356,
            "country_id": 6251999,
            "country": "Canada",
            "admin1": "Ontario",
        },
        {
            "id": 5174095,
            "name": "Toronto",
            "latitude": 40.46423,
            "longitude": -80.60091,
            "timezone": "America/New_York",
            "country_code": "US",
            "country": "United States",
            "admin1": "Ohio",
        },
    ],
    "generationtime_ms": 0.159235,
}

PLACE_KEYS = {
    "name",
    "admin1",
    "country",
    "country_code",
    "lat",
    "lon",
    "timezone",
    "population",
}


class FakeFetcher:
    """Records requested URLs and returns canned decoded JSON."""

    def __init__(self, handler):
        self.handler = handler
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []

    def __call__(self, url, headers):
        self.urls.append(url)
        self.headers.append(dict(headers))
        return self.handler(url)


class FakeResponse:
    def __init__(self, payload=None, *, body: bytes | None = None, status: int = 200):
        self._body = body if body is not None else json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self, amt: int = -1) -> bytes:
        if amt is None or amt < 0:
            return self._body
        return self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings or None)


def _fixed_now():
    return datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)


# -- status ------------------------------------------------------------------


def test_status_reports_tzdb_geocoding_limits_and_caveats(tmp_path):
    store = submodule("store")
    result = store.TimeDesk(_services(tmp_path)).status()
    assert result["ok"] is True
    assert result["plugin"] == "time-desk"
    assert result["keyless"] is True
    geo = result["sources"]["geocoding"]
    assert geo["endpoint"] == GEO_URL
    assert geo["docs"].startswith("https://open-meteo.com/")
    tz = result["sources"]["timezones"]
    assert tz["available"] is True
    assert tz["zone_count"] >= 300
    assert "UTC" in tz["tzpath"] or tz["tzpath"]
    assert tz["conversions"].startswith("local")
    limits = result["limits"]
    assert limits["lookup_max_limit"] == 10
    assert limits["convert_max_zones"] == 8
    assert limits["overlap_min_zones"] == 2
    assert limits["overlap_max_zones"] == 6
    assert limits["business_hours_local"] == "09:00-17:00"
    assert result["timeout_seconds"] == 15
    assert result["response_bytes_max"] == 2 * 1024 * 1024
    assert "Open-Meteo" in result["attribution"]
    assert "zoneinfo" in result["attribution"]
    assert result["live_verified"] == "2027-01-02"
    joined = " ".join(result["caveats"]).lower()
    assert "does not invent dst rules" in joined
    assert "boundaries" in joined
    assert "holidays" in joined
    assert "geocoding-live" not in joined  # probe text lives in its own field
    assert "HTTP 400" in result["geocoding_live_probe"]


def test_status_settings_override_and_clamp(tmp_path):
    store = submodule("store")
    custom = store.TimeDesk(
        _services(
            tmp_path,
            request_timeout_seconds=45,
            default_lookup_limit=8,
            language="fr",
        )
    ).status()
    assert custom["settings"] == {
        "request_timeout_seconds": 45,
        "default_lookup_limit": 8,
        "language": "fr",
    }
    assert custom["timeout_seconds"] == 45
    clamped = store.TimeDesk(
        _services(
            tmp_path,
            request_timeout_seconds=999,
            default_lookup_limit=99,
            language="not a lang!",
        )
    ).status()
    assert clamped["timeout_seconds"] == 120
    assert clamped["settings"]["default_lookup_limit"] == 10
    assert clamped["settings"]["language"] == "en"


# -- now ---------------------------------------------------------------------


def test_now_winter_summer_utc_and_fractional_offsets(tmp_path):
    store = submodule("store")
    desk = store.TimeDesk(_services(tmp_path))

    winter = desk.now("America/Toronto", now=_fixed_now())
    assert winter["ok"] is True
    assert winter["zone"] == "America/Toronto"
    assert winter["local_time"] == "2027-01-02T07:00:00-05:00"
    assert winter["utc_time"] == "2027-01-02T12:00:00+00:00"
    assert winter["utc_offset"] == "-05:00"
    assert winter["offset_minutes"] == -300
    assert winter["abbreviation"] == "EST"
    assert winter["date"] == "2027-01-02"
    assert winter["weekday"] == "Saturday"

    summer_now = datetime(2027, 7, 2, 12, 0, 0, tzinfo=timezone.utc)
    summer = desk.now("America/Toronto", now=summer_now)
    assert summer["local_time"] == "2027-07-02T08:00:00-04:00"
    assert summer["utc_offset"] == "-04:00"
    assert summer["abbreviation"] == "EDT"
    assert summer["weekday"] == "Friday"

    utc = desk.now("UTC", now=_fixed_now())
    assert utc["local_time"] == "2027-01-02T12:00:00+00:00"
    assert utc["utc_offset"] == "+00:00"
    assert utc["abbreviation"] == "UTC"

    nepal = desk.now("Asia/Kathmandu", now=_fixed_now())
    assert nepal["utc_offset"] == "+05:45"
    assert nepal["offset_minutes"] == 345
    assert nepal["local_time"] == "2027-01-02T17:45:00+05:45"


def test_now_real_clock_shape(tmp_path):
    store = submodule("store")
    result = store.TimeDesk(_services(tmp_path)).now("America/Toronto")
    assert result["ok"] is True
    assert result["zone"] == "America/Toronto"
    parsed = datetime.fromisoformat(result["local_time"])
    assert parsed.utcoffset() is not None
    assert result["date"] == parsed.date().isoformat()
    assert result["weekday"] == store.WEEKDAYS[parsed.weekday()]


@pytest.mark.parametrize(
    "zone",
    ["Nowhere/Mars", "", "   ", "/etc/passwd", "../../etc/passwd", "EST5EDT/../UTC", None, 7],
)
def test_now_rejects_invalid_zones(tmp_path, zone):
    store = submodule("store")
    with pytest.raises(store.TimeError) as info:
        store.TimeDesk(_services(tmp_path)).now(zone)
    assert info.value.reason == "invalid_zone"


# -- convert -----------------------------------------------------------------


def test_convert_naive_local_with_day_shift_and_offsets(tmp_path):
    store = submodule("store")
    desk = store.TimeDesk(_services(tmp_path))
    result = desk.convert(
        "2027-01-04T09:00",
        "America/Toronto",
        to_zones=["Europe/London", "Asia/Tokyo", "UTC"],
    )
    assert result["ok"] is True
    src = result["from"]
    assert src["zone"] == "America/Toronto"
    assert src["local_time"] == "2027-01-04T09:00:00-05:00"
    assert src["utc"] == "2027-01-04T14:00:00+00:00"
    assert src["utc_offset"] == "-05:00"
    assert src["weekday"] == "Monday"
    assert src["ambiguous"] is False
    assert result["count"] == 3
    by_zone = {row["zone"]: row for row in result["to"]}

    london = by_zone["Europe/London"]
    assert london["local_time"] == "2027-01-04T14:00:00+00:00"
    assert london["utc_offset"] == "+00:00"
    assert london["weekday"] == "Monday"
    assert london["day_shift"] == 0
    assert london["utc"] == "2027-01-04T14:00:00+00:00"

    tokyo = by_zone["Asia/Tokyo"]
    assert tokyo["local_time"] == "2027-01-04T23:00:00+09:00"
    assert tokyo["utc_offset"] == "+09:00"
    assert tokyo["weekday"] == "Monday"
    assert tokyo["day_shift"] == 0
    assert tokyo["abbreviation"] == "JST"

    crossing = desk.convert(
        "2027-01-04T23:30", "America/Toronto", to_zones=["Europe/London", "Asia/Tokyo"]
    )
    crossing_by_zone = {row["zone"]: row for row in crossing["to"]}
    assert crossing_by_zone["Asia/Tokyo"]["local_time"] == "2027-01-05T13:30:00+09:00"
    assert crossing_by_zone["Asia/Tokyo"]["day_shift"] == 1
    assert crossing_by_zone["Europe/London"]["local_time"] == "2027-01-05T04:30:00+00:00"
    assert crossing_by_zone["Europe/London"]["day_shift"] == 1

    # Single to_zone option and DST-aware summer offsets.
    summer = desk.convert(
        "2027-07-04T09:00", "America/Toronto", to_zone="Europe/London"
    )
    assert summer["from"]["local_time"] == "2027-07-04T09:00:00-04:00"
    assert summer["from"]["utc"] == "2027-07-04T13:00:00+00:00"
    assert summer["to"][0]["local_time"] == "2027-07-04T14:00:00+01:00"
    assert summer["to"][0]["utc_offset"] == "+01:00"
    assert summer["to"][0]["abbreviation"] == "BST"


def test_convert_aware_when_is_absolute_instant(tmp_path):
    store = submodule("store")
    desk = store.TimeDesk(_services(tmp_path))
    from_z = desk.convert(
        "2027-01-04T14:00:00Z", "America/Toronto", to_zones=["Europe/London"]
    )
    assert from_z["from"]["local_time"] == "2027-01-04T09:00:00-05:00"
    assert from_z["from"]["utc"] == "2027-01-04T14:00:00+00:00"
    assert from_z["to"][0]["local_time"] == "2027-01-04T14:00:00+00:00"
    assert any("absolute instant" in note for note in from_z["notes"])

    offset_given = desk.convert(
        "2027-01-04T09:00:00-05:00", "America/Toronto", to_zone="UTC"
    )
    assert offset_given["from"]["local_time"] == "2027-01-04T09:00:00-05:00"
    assert offset_given["to"][0]["local_time"] == "2027-01-04T14:00:00+00:00"

    # An aware instant whose wall clock falls in a DST gap in the from zone is
    # still a valid absolute instant.
    gap_instant = desk.convert(
        "2027-03-14T02:30:00-05:00", "America/Toronto", to_zone="UTC"
    )
    assert gap_instant["from"]["local_time"] == "2027-03-14T03:30:00-04:00"
    assert gap_instant["to"][0]["local_time"] == "2027-03-14T07:30:00+00:00"


def test_convert_dst_gap_rejected_and_ambiguous_flagged(tmp_path):
    store = submodule("store")
    desk = store.TimeDesk(_services(tmp_path))

    with pytest.raises(store.TimeError) as info:
        desk.convert("2027-03-14T02:30", "America/Toronto", to_zone="UTC")
    assert info.value.reason == "nonexistent_local_time"
    assert "does not exist" in str(info.value)

    ambiguous = desk.convert("2027-11-07T01:30", "America/Toronto", to_zone="UTC")
    assert ambiguous["ok"] is True
    assert ambiguous["from"]["ambiguous"] is True
    assert ambiguous["from"]["utc_offset"] == "-04:00"  # earlier occurrence (fold=0)
    assert ambiguous["from"]["utc"] == "2027-11-07T05:30:00+00:00"
    assert ambiguous["to"][0]["local_time"] == "2027-11-07T05:30:00+00:00"
    assert any("ambiguous" in note for note in ambiguous["notes"])

    unambiguous = desk.convert("2027-11-07T03:00", "America/Toronto", to_zone="UTC")
    assert unambiguous["from"]["ambiguous"] is False
    assert unambiguous["from"]["utc_offset"] == "-05:00"
    assert unambiguous["notes"] == []


def test_convert_validation_and_limits(tmp_path):
    store = submodule("store")
    desk = store.TimeDesk(_services(tmp_path))

    with pytest.raises(store.TimeError) as info:
        desk.convert("2027-01-04T09:00", "America/Toronto")
    assert info.value.reason == "invalid_zones"

    with pytest.raises(store.TimeError) as info:
        desk.convert("2027-01-04T09:00", "America/Toronto", to_zones=[])
    assert info.value.reason == "invalid_zones"

    eight = [f"Etc/GMT+{n}" for n in range(1, 9)]
    result = desk.convert("2027-01-04T12:00", "UTC", to_zones=eight)
    assert result["count"] == 8

    with pytest.raises(store.TimeError) as info:
        desk.convert("2027-01-04T12:00", "UTC", to_zones=eight + ["Etc/GMT-1"])
    assert info.value.reason == "invalid_zones"

    deduped = desk.convert(
        "2027-01-04T12:00",
        "UTC",
        to_zone="Europe/London",
        to_zones=["Europe/London", "UTC"],
    )
    assert [row["zone"] for row in deduped["to"]] == ["Europe/London", "UTC"]
    assert deduped["count"] == 2

    for bad_when in ("", "not a date", "2027-01-04", "2027-13-01T09:00", None, 42):
        with pytest.raises(store.TimeError) as info:
            desk.convert(bad_when, "UTC", to_zone="America/Toronto")
        assert info.value.reason == "invalid_datetime"

    with pytest.raises(store.TimeError) as info:
        desk.convert("2027-01-04T12:00", "Mars/Olympus", to_zone="UTC")
    assert info.value.reason == "invalid_zone"

    with pytest.raises(store.TimeError) as info:
        desk.convert("2027-01-04T12:00", "UTC", to_zone="Nowhere/Zone")
    assert info.value.reason == "invalid_zone"


# -- lookup ------------------------------------------------------------------


def test_lookup_normalizes_results_and_builds_url(tmp_path):
    store = submodule("store")
    fetched = FakeFetcher(lambda url: GEO_PAYLOAD)
    result = store.TimeDesk(_services(tmp_path), fetcher=fetched).lookup(
        "Toronto", limit=2
    )
    assert len(fetched.urls) == 1
    parsed = urllib.parse.urlparse(fetched.urls[0])
    assert parsed.scheme == "https"
    assert parsed.netloc == "geocoding-api.open-meteo.com"
    assert parsed.path == "/v1/search"
    query = urllib.parse.parse_qs(parsed.query)
    assert query["name"] == ["Toronto"]
    assert query["count"] == ["2"]
    assert query["language"] == ["en"]
    assert query["format"] == ["json"]
    assert fetched.headers[0]["User-Agent"] == USER_AGENT
    assert fetched.headers[0]["Accept"] == "application/json"

    assert result["ok"] is True
    assert result["provider"] == "Open-Meteo Geocoding API"
    assert result["place"] == "Toronto"
    assert result["limit"] == 2
    assert result["count"] == 2
    assert result["source_url"] == fetched.urls[0]
    assert "Open-Meteo" in result["attribution"]
    assert "GeoNames" in result["attribution"]
    first, second = result["results"]
    assert set(first) == PLACE_KEYS
    assert first == {
        "name": "Toronto",
        "admin1": "Ontario",
        "country": "Canada",
        "country_code": "CA",
        "lat": 43.65333,
        "lon": -79.38389,
        "timezone": "America/Toronto",
        "population": 2794356,
    }
    assert second["country_code"] == "US"
    assert second["timezone"] == "America/New_York"
    assert second["population"] is None


def test_lookup_empty_results_and_settings(tmp_path):
    store = submodule("store")
    fetched = FakeFetcher(lambda url: {"generationtime_ms": 0.05})
    result = store.TimeDesk(
        _services(tmp_path, default_lookup_limit=8, language="fr"), fetcher=fetched
    ).lookup("Zzzzzqqqxyz")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(fetched.urls[0]).query)
    assert query["count"] == ["8"]
    assert query["language"] == ["fr"]
    assert result["ok"] is True
    assert result["count"] == 0
    assert result["results"] == []
    assert result["limit"] == 8


def test_lookup_validates_place_and_limit_without_network(tmp_path):
    store = submodule("store")
    fetched = FakeFetcher(lambda url: GEO_PAYLOAD)
    desk = store.TimeDesk(_services(tmp_path), fetcher=fetched)

    for bad_place in ("", "   ", "T", "x" * 121, None, 42):
        with pytest.raises(store.TimeError) as info:
            desk.lookup(bad_place)
        assert info.value.reason == "invalid_place", bad_place

    for bad_limit in (0, 11, -1, "two", True):
        with pytest.raises(store.TimeError) as info:
            desk.lookup("Toronto", limit=bad_limit)
        assert info.value.reason == "invalid_limit", bad_limit

    assert fetched.urls == []


def test_lookup_error_paths(tmp_path):
    store = submodule("store")

    def boom(url):
        raise RuntimeError("nope")

    with pytest.raises(store.TimeError) as info:
        store.TimeDesk(_services(tmp_path), fetcher=FakeFetcher(boom)).lookup("Toronto")
    assert info.value.reason == "network_error"

    rejected = store.TimeDesk(
        _services(tmp_path),
        fetcher=FakeFetcher(
            lambda url: {"error": True, "reason": "Parameter count must be between 1 and 100."}
        ),
    )
    with pytest.raises(store.TimeError) as info:
        rejected.lookup("Toronto")
    assert info.value.reason == "upstream_error"
    assert "Parameter count" in str(info.value)

    bad_results = store.TimeDesk(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: {"results": "nope"})
    )
    with pytest.raises(store.TimeError) as info:
        bad_results.lookup("Toronto")
    assert info.value.reason == "bad_upstream_response"

    bad_item = store.TimeDesk(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: {"results": ["nope"]})
    )
    with pytest.raises(store.TimeError) as info:
        bad_item.lookup("Toronto")
    assert info.value.reason == "bad_upstream_response"

    not_dict = store.TimeDesk(
        _services(tmp_path), fetcher=FakeFetcher(lambda url: [])
    )
    with pytest.raises(store.TimeError) as info:
        not_dict.lookup("Toronto")
    assert info.value.reason == "bad_upstream_response"


# -- geocoding transport (monkeypatched urlopen) -----------------------------


def test_lookup_urlopen_success_sets_request_details(tmp_path, monkeypatch):
    store = submodule("store")
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = dict(request.headers)
        captured["timeout"] = timeout
        return FakeResponse(GEO_PAYLOAD)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = store.TimeDesk(_services(tmp_path)).lookup("Toronto")
    assert captured["timeout"] == 15.0
    assert USER_AGENT in str(captured["headers"].values())
    assert captured["url"].startswith(f"{GEO_URL}?")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(captured["url"]).query)
    assert query["name"] == ["Toronto"]
    assert query["count"] == ["5"]  # default_lookup_limit
    assert result["count"] == 2


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (429, "rate_limited"),
        (503, "upstream_unavailable"),
        (404, "not_found"),
        (418, "http_error"),
    ],
)
def test_lookup_http_errors_map_to_reasons(tmp_path, monkeypatch, code, reason):
    store = submodule("store")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, code, "err", {}, io.BytesIO(b""))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.TimeError) as info:
        store.TimeDesk(_services(tmp_path)).lookup("Toronto")
    assert info.value.reason == reason


def test_lookup_http_400_includes_upstream_reason(tmp_path, monkeypatch):
    store = submodule("store")

    def fake_urlopen(request, timeout=None):
        body = json.dumps(
            {"error": True, "reason": "Parameter count must be between 1 and 100."}
        ).encode()
        raise urllib.error.HTTPError(
            request.full_url, 400, "Bad Request", {}, io.BytesIO(body)
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.TimeError) as info:
        store.TimeDesk(_services(tmp_path)).lookup("Toronto")
    assert info.value.reason == "invalid_request"
    assert "Parameter count" in str(info.value)

    def fake_urlopen_plain(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 400, "Bad Request", {}, io.BytesIO(b"bad request")
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen_plain)
    with pytest.raises(store.TimeError) as info:
        store.TimeDesk(_services(tmp_path)).lookup("Toronto")
    assert info.value.reason == "invalid_request"


def test_lookup_urlopen_network_invalid_json_and_too_large(tmp_path, monkeypatch):
    store = submodule("store")

    def raiser(exc):
        def fake(request, timeout=None):
            raise exc
        return fake

    monkeypatch.setattr(
        urllib.request, "urlopen", raiser(urllib.error.URLError("offline"))
    )
    with pytest.raises(store.TimeError) as info:
        store.TimeDesk(_services(tmp_path)).lookup("Toronto")
    assert info.value.reason == "network_error"

    monkeypatch.setattr(urllib.request, "urlopen", raiser(TimeoutError("slow")))
    with pytest.raises(store.TimeError) as info:
        store.TimeDesk(_services(tmp_path)).lookup("Toronto")
    assert info.value.reason == "network_error"

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(body=b"not json"),
    )
    with pytest.raises(store.TimeError) as info:
        store.TimeDesk(_services(tmp_path)).lookup("Toronto")
    assert info.value.reason == "bad_upstream_response"

    monkeypatch.setattr(store, "MAX_BODY_BYTES", 32)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda request, timeout=None: FakeResponse(body=b"x" * 64),
    )
    with pytest.raises(store.TimeError) as info:
        store.TimeDesk(_services(tmp_path)).lookup("Toronto")
    assert info.value.reason == "response_too_large"


# -- overlap -----------------------------------------------------------------


def test_overlap_toronto_london_monday(tmp_path):
    store = submodule("store")
    result = store.TimeDesk(_services(tmp_path)).overlap(
        ["America/Toronto", "Europe/London"], date="2027-01-04"
    )
    assert result["ok"] is True
    assert result["date"] == "2027-01-04"
    assert result["date_basis"] == "UTC calendar date"
    assert result["date_defaulted"] is False
    assert result["zones"] == [
        {"zone": "America/Toronto", "local_9_17": "09:00-17:00", "offset": "-05:00"},
        {"zone": "Europe/London", "local_9_17": "09:00-17:00", "offset": "+00:00"},
    ]
    assert result["none"] is False
    assert result["overlap_hours"] == [
        {
            "start_utc": "2027-01-04T14:00:00+00:00",
            "end_utc": "2027-01-04T17:00:00+00:00",
            "duration_minutes": 180,
            "local_times": {
                "America/Toronto": "09:00",
                "Europe/London": "14:00",
            },
        }
    ]
    assert result["business_hours"] == {
        "local_start": "09:00",
        "local_end": "17:00",
        "days": "Mon-Fri",
    }


def test_overlap_three_zones_with_utc(tmp_path):
    store = submodule("store")
    result = store.TimeDesk(_services(tmp_path)).overlap(
        ["America/Toronto", "Europe/London", "UTC"], date="2027-01-04"
    )
    assert result["none"] is False
    assert len(result["overlap_hours"]) == 1
    window = result["overlap_hours"][0]
    assert window["start_utc"] == "2027-01-04T14:00:00+00:00"
    assert window["end_utc"] == "2027-01-04T17:00:00+00:00"
    assert window["local_times"] == {
        "America/Toronto": "09:00",
        "Europe/London": "14:00",
        "UTC": "14:00",
    }


def test_overlap_weekend_and_no_common_window(tmp_path):
    store = submodule("store")
    desk = store.TimeDesk(_services(tmp_path))

    weekend = desk.overlap(["America/Toronto", "Europe/London"], date="2027-01-02")
    assert weekend["ok"] is True
    assert weekend["none"] is True
    assert weekend["overlap_hours"] == []
    assert "No common weekday" in weekend["note"]

    far = desk.overlap(["America/Toronto", "Asia/Tokyo"], date="2027-01-04")
    assert far["none"] is True
    assert far["overlap_hours"] == []


def test_overlap_fractional_offsets_kolkata_london(tmp_path):
    store = submodule("store")
    result = store.TimeDesk(_services(tmp_path)).overlap(
        ["Asia/Kolkata", "Europe/London"], date="2027-01-04"
    )
    assert result["none"] is False
    assert result["zones"][0] == {
        "zone": "Asia/Kolkata",
        "local_9_17": "09:00-17:00",
        "offset": "+05:30",
    }
    window = result["overlap_hours"][0]
    assert window["start_utc"] == "2027-01-04T09:00:00+00:00"
    assert window["end_utc"] == "2027-01-04T11:30:00+00:00"
    assert window["duration_minutes"] == 150
    assert window["local_times"] == {
        "Asia/Kolkata": "14:30",
        "Europe/London": "09:00",
    }


def test_overlap_uses_utc_calendar_date_and_local_weekdays(tmp_path):
    store = submodule("store")
    result = store.TimeDesk(_services(tmp_path)).overlap(
        ["America/Los_Angeles", "Asia/Tokyo"], date="2027-01-05"
    )
    assert result["none"] is False
    window = result["overlap_hours"][0]
    # 2027-01-05 00:00Z is still Monday 16:00 in Los Angeles, Tuesday 09:00 in Tokyo.
    assert window["start_utc"] == "2027-01-05T00:00:00+00:00"
    assert window["end_utc"] == "2027-01-05T01:00:00+00:00"
    assert window["duration_minutes"] == 60
    assert window["local_times"] == {
        "America/Los_Angeles": "16:00",
        "Asia/Tokyo": "09:00",
    }


def test_overlap_validation_and_default_date(tmp_path):
    store = submodule("store")
    desk = store.TimeDesk(_services(tmp_path))

    for bad_zones in (
        [],
        ["America/Toronto"],
        ["America/Toronto"] * 2,
        ["A", "B", "C", "D", "E", "F", "G"],
        "America/Toronto",
        None,
        42,
    ):
        with pytest.raises(store.TimeError) as info:
            desk.overlap(bad_zones, date="2027-01-04")
        assert info.value.reason == "invalid_zones", bad_zones

    with pytest.raises(store.TimeError) as info:
        desk.overlap(["America/Toronto", "Nowhere/Zone"], date="2027-01-04")
    assert info.value.reason == "invalid_zone"

    for bad_date in ("2027-1-4", "20270104", "2027-02-30", "", "not-a-date", 20270104):
        with pytest.raises(store.TimeError) as info:
            desk.overlap(["America/Toronto", "Europe/London"], date=bad_date)
        assert info.value.reason == "invalid_date", bad_date

    defaulted = desk.overlap(
        ["America/Toronto", "Europe/London"],
        now=datetime(2027, 1, 5, 2, 0, 0, tzinfo=timezone.utc),
    )
    assert defaulted["date"] == "2027-01-05"
    assert defaulted["date_defaulted"] is True

    # A string with comma-separated zones is accepted by the store helper.
    from_string = desk.overlap(
        "America/Toronto, Europe/London", date="2027-01-04"
    )
    assert from_string["none"] is False
    assert len(from_string["zones"]) == 2


# -- tool handlers -----------------------------------------------------------


def test_tool_handlers_return_dict_or_toolerror(tmp_path, monkeypatch):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)

    status = tools.status(services)
    assert isinstance(status, dict) and status["plugin"] == "time-desk"

    now = tools.now(services, tools.NowParams(zone="UTC"))
    assert isinstance(now, dict) and now["zone"] == "UTC"

    err = tools.now(services, tools.NowParams(zone="Nowhere/Zone"))
    assert isinstance(err, ToolError) and err.details["reason"] == "invalid_zone"

    err = tools.convert(
        services,
        tools.ConvertParams(
            when="2027-01-04T09:00", from_zone="America/Toronto", to_zone="UTC"
        ),
    )
    assert isinstance(err, dict) and err["count"] == 1

    err = tools.convert(
        services,
        tools.ConvertParams(
            when="2027-01-04", from_zone="America/Toronto", to_zone="UTC"
        ),
    )
    assert isinstance(err, ToolError) and err.details["reason"] == "invalid_datetime"

    err = tools.overlap(
        services,
        tools.OverlapParams(zones=["America/Toronto"], date="2027-01-04"),
    )
    assert isinstance(err, ToolError) and err.details["reason"] == "invalid_zones"

    err = tools.lookup(services, tools.LookupParams(place="T"))
    assert isinstance(err, ToolError) and err.details["reason"] == "invalid_place"

    # Unexpected failure inside the boundary still returns ToolError, never raises.
    original = tools.TimeDesk

    class Exploding:
        def __init__(self, *_args, **_kwargs):
            raise RuntimeError("kaboom")

    tools.TimeDesk = Exploding
    try:
        err = tools.status(services)
        assert isinstance(err, ToolError)
        assert err.details["reason"] == "internal_error"
    finally:
        tools.TimeDesk = original

    monkeypatch.setattr(
        store, "tzdb_info", lambda: {"backend": "zoneinfo.ZoneInfo", "available": True,
                                     "zone_count": 1, "tzpath": [], "tzdb_version": None}
    )
    status_after = tools.status(services)
    assert isinstance(status_after, dict) and status_after["sources"]["timezones"]["zone_count"] == 1


def test_tools_and_cli_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")

    def fake_urlopen(request, timeout=None):
        return FakeResponse(GEO_PAYLOAD)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    services = FakeServices(
        profile_home=tmp_path, settings={"default_lookup_limit": 4}
    )
    with TestHost(module.plugin, services=services, plugin_id="time-desk") as host:
        status = host.call_tool("time_status", {})
        assert isinstance(status, dict) and status["ok"] is True
        assert status["plugin"] == "time-desk"

        lookup = host.call_tool("time_lookup", {"place": "Toronto"})
        assert lookup["ok"] is True and lookup["limit"] == 4
        assert lookup["results"][0]["timezone"] == "America/Toronto"

        now = host.call_tool("time_now", {"zone": "America/Toronto"})
        assert isinstance(now, dict) and now["zone"] == "America/Toronto"
        assert now["utc_offset"] in ("-05:00", "-04:00")  # current host date

        converted = host.call_tool(
            "time_convert",
            {
                "when": "2027-01-04T09:00",
                "from_zone": "America/Toronto",
                "to_zones": ["Europe/London", "Asia/Tokyo"],
            },
        )
        assert converted["count"] == 2
        assert converted["to"][0]["local_time"] == "2027-01-04T14:00:00+00:00"

        single = host.call_tool(
            "time_convert",
            {"when": "2027-01-04T09:00", "from_zone": "America/Toronto", "to_zone": "UTC"},
        )
        assert single["count"] == 1

        overlap = host.call_tool(
            "time_overlap",
            {"zones": ["America/Toronto", "Europe/London"], "date": "2027-01-04"},
        )
        assert overlap["none"] is False and overlap["overlap_hours"][0]["duration_minutes"] == 180

        # Handler returns ToolError rather than raising for domain errors.
        for tool_name, args, reason in (
            ("time_now", {"zone": "Nowhere/Zone"}, "invalid_zone"),
            ("time_lookup", {"place": "T"}, "invalid_place"),
            (
                "time_convert",
                {"when": "2027-01-04", "from_zone": "UTC", "to_zone": "Asia/Tokyo"},
                "invalid_datetime",
            ),
            (
                "time_convert",
                {
                    "when": "2027-03-14T02:30",
                    "from_zone": "America/Toronto",
                    "to_zone": "UTC",
                },
                "nonexistent_local_time",
            ),
            ("time_overlap", {"zones": ["America/Toronto"]}, "invalid_zones"),
            (
                "time_overlap",
                {"zones": ["America/Toronto", "Europe/London"], "date": "2027-02-30"},
                "invalid_date",
            ),
        ):
            result = host.call_tool(tool_name, args)
            assert isinstance(result, ToolError), (tool_name, args)
            assert result.details["reason"] == reason

        # Schema rejection happens before the handler (ArgumentError).
        for tool_name, bad_args in (
            ("time_now", {"bogus": 1}),
            ("time_now", {}),
            ("time_now", {"zone": 5}),
            ("time_lookup", {"place": "Toronto", "limit": "many"}),
            ("time_convert", {"when": "2027-01-04T09:00", "from_zone": "UTC", "to_zones": "Europe/London"}),
            ("time_overlap", {"zones": "America/Toronto,Europe/London"}),
        ):
            with pytest.raises(ArgumentError):
                host.call_tool(tool_name, bad_args)

        # CLI — root help and offline commands.
        root = host.run_command("time", {})
        assert root.status == 0 and "Usage:" in root.text

        status_json = host.run_command("time status", {"json": True})
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "time-desk"
        status_text = host.run_command("time status", {})
        assert status_text.status == 0
        assert "Time Desk" in status_text.text
        assert "zoneinfo" in status_text.text

        now_json = host.run_command("time now", ["--zone", "America/Toronto", "--json"])
        assert now_json.status == 0
        assert json.loads(now_json.text)["zone"] == "America/Toronto"
        now_text = host.run_command("time now", ["--zone", "UTC"])
        assert now_text.status == 0 and "UTC" in now_text.text

        convert_json = host.run_command(
            "time convert",
            [
                "--when", "2027-01-04T09:00",
                "--from", "America/Toronto",
                "--to", "Europe/London,Asia/Tokyo",
                "--json",
            ],
        )
        assert convert_json.status == 0
        payload = json.loads(convert_json.text)
        assert payload["count"] == 2 and payload["to"][1]["zone"] == "Asia/Tokyo"
        convert_text = host.run_command(
            "time convert",
            [
                "--when", "2027-01-04T09:00",
                "--from", "America/Toronto",
                "--to", "Europe/London,Asia/Tokyo",
            ],
        )
        assert convert_text.status == 0
        assert "Europe/London" in convert_text.text and "Asia/Tokyo" in convert_text.text

        overlap_json = host.run_command(
            "time overlap",
            ["--zones", "America/Toronto,Europe/London", "--date", "2027-01-04", "--json"],
        )
        assert overlap_json.status == 0
        payload = json.loads(overlap_json.text)
        assert payload["none"] is False
        overlap_text = host.run_command(
            "time overlap",
            ["--zones", "America/Toronto,Europe/London", "--date", "2027-01-04"],
        )
        assert overlap_text.status == 0
        assert "2027-01-04T14:00:00+00:00" in overlap_text.text
        none_text = host.run_command(
            "time overlap",
            ["--zones", "America/Toronto,Europe/London", "--date", "2027-01-02"],
        )
        assert none_text.status == 0 and "no common window" in none_text.text.lower()

        # CLI lookup uses monkeypatched urlopen.
        lookup_json = host.run_command(
            "time lookup", ["--place", "Toronto", "--limit", "2", "--json"]
        )
        assert lookup_json.status == 0
        payload = json.loads(lookup_json.text)
        assert payload["count"] == 2 and payload["results"][0]["country_code"] == "CA"
        lookup_text = host.run_command("time lookup", ["--place", "Toronto"])
        assert lookup_text.status == 0
        assert "America/Toronto" in lookup_text.text

        # CLI error paths: ✗ prefix, exit 1.
        for command, cli_args in (
            ("time now", ["--zone", "Nowhere/Zone"]),
            ("time lookup", ["--place", "T"]),
            ("time lookup", ["--place", "Toronto", "--limit", "11"]),
            (
                "time convert",
                ["--when", "2027-01-04T09:00", "--from", "America/Toronto"],
            ),
            (
                "time convert",
                [
                    "--when", "2027-01-04T09:00",
                    "--from", "America/Toronto",
                    "--to", ",".join(f"Etc/GMT+{n}" for n in range(1, 10)),
                ],
            ),
            ("time overlap", ["--zones", "America/Toronto", "--date", "2027-01-04"]),
            ("time overlap", ["--zones", "America/Toronto,Europe/London", "--date", "bad"]),
        ):
            failed = host.run_command(command, cli_args)
            assert failed.status == 1 and failed.text.startswith("✗"), (command, cli_args)


def test_cli_and_tool_lookup_network_failure(tmp_path, monkeypatch):
    module = load_package()
    tools = submodule("tools")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with TestHost(
        module.plugin, services=FakeServices(profile_home=tmp_path), plugin_id="time-desk"
    ) as host:
        failed = host.run_command("time lookup", ["--place", "Toronto", "--json"])
        assert failed.status == 1 and failed.text.startswith("✗")
        assert "network" in failed.text.lower()

        result = tools.lookup(
            host.services.to_services(), tools.LookupParams(place="Toronto")
        )
        assert isinstance(result, ToolError)
        assert result.details["reason"] == "network_error"
