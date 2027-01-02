"""Avalanche Watch: Avalanche Canada regions/forecasts, Open-Meteo weather and CLI (offline)."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from avalanche_watch_test_support import ROOT, load_package, submodule

USER_AGENT = "Eva Avalanche Watch/0.1 (contact@example.invalid)"
ID = "afe9ffd14c0637d10e2530857f8e7a8cba0277f33351d3b31c8f37f4111c6ecf"
SLUG = "b69d275f-e1d9-46f4-a260-b6178711ed8d_" + ID
URL = "https://avalanche.ca/forecasts/" + SLUG


# -- helpers --------------------------------------------------------------------


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _host(tmp_path, **settings):
    return TestHost(
        load_package().plugin,
        services=FakeServices(profile_home=tmp_path, settings=settings),
        plugin_id="avalanche-watch",
    )


def _bytes(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return json.dumps(value).encode("utf-8")


def _as_result(value, store_mod):
    if isinstance(value, store_mod.HttpResult):
        return value
    if isinstance(value, tuple) and len(value) == 3:
        status, headers, payload = value
        return store_mod.HttpResult(status, headers, _bytes(payload))
    return store_mod.HttpResult(200, {}, _bytes(value))


def _fetcher(routes):
    calls = []
    store_mod = submodule("store")

    def fetch(method, url, headers, data):
        calls.append({"method": method, "url": url, "headers": dict(headers), "data": data})
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if callable(value):
                    return _as_result(value(method, url, headers, data), store_mod)
                return _as_result(value, store_mod)
        raise AssertionError(f"unexpected request: {method} {url}")

    return fetch, calls


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None, headers=None, status=200):
        self._body = raw if raw is not None else _bytes(payload)
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_urlopen(monkeypatch, routes):
    store_mod = submodule("store")
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(
            {
                "url": url,
                "method": request.get_method(),
                "headers": {k: v for k, v in request.header_items()},
                "timeout": timeout,
            }
        )
        for marker, value in routes.items():
            if marker in url:
                if isinstance(value, Exception):
                    raise value
                if isinstance(value, tuple) and len(value) == 3:
                    status, headers, payload = value
                    if status >= 400:
                        raise urllib.error.HTTPError(url, status, "error", headers, None)
                    return _FakeResponse(payload, headers=headers, status=status)
                return _FakeResponse(value)
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    return captured


def _meta_item(
    name,
    *,
    slug=None,
    area_id=None,
    agency="Avalanche Canada",
    owner="avalanche-canada",
    highest="moderate",
    display="2 - Moderate",
    ratings=("moderate", "moderate", "low"),
    url=None,
    centroid=(-115.2, 50.8),
    bbox=(-116.0, 50.0, -114.0, 51.5),
):
    slug = slug or f"{name[:8].lower()}-slug"
    area_id = area_id or f"{name[:8].lower()}-id"
    return {
        "product": {
            "slug": slug,
            "type": "avalancheforecast",
            "title": name,
            "id": slug,
            "reportId": slug,
        },
        "area": {"id": area_id, "name": name, "bbox": list(bbox) if bbox else None},
        "icons": (
            [
                {
                    "type": "ratings",
                    "ratings": {
                        "alp": ratings[0],
                        "tln": ratings[1],
                        "btl": ratings[2],
                    },
                    "gfx": None,
                }
            ]
            if ratings
            else []
        ),
        "centroid": (
            {"longitude": centroid[0], "latitude": centroid[1]} if centroid else None
        ),
        "url": url or f"https://avalanche.ca/en/forecasts/{slug}",
        "owner": {"value": owner, "display": agency, "isExternal": False, "url": agency},
        "highestDanger": {"value": highest, "display": display, "colour": "yellow"},
    }


def _metadata():
    return [
        _meta_item(
            "Chic-Chocs",
            slug="chic-slug",
            area_id="chic-id",
            agency="Avalanche Québec",
            owner="avalanche-quebec",
        ),
        _meta_item(
            "Banff-East Side 93N-Field-Kootenay-Lake Louise-Little Yoho-LLSA-Sunshine-West Side 93N",
            slug=SLUG,
            area_id=ID,
            agency="Parks Canada",
            owner="parks-byk",
            highest="considerable",
            display="3 - Considerable",
            ratings=("considerable", "moderate", "low"),
            url=URL,
            centroid=(-115.56, 51.17),
        ),
        _meta_item(
            "Waterton", slug="waterton-slug", area_id="waterton-id", agency="Parks Canada", owner="parks-waterton"
        ),
        _meta_item(
            "Glacier",
            slug="glacier-slug",
            area_id="glacier-id",
            agency="Parks Canada",
            owner="parks-glacier",
            highest="considerable",
        ),
        _meta_item(
            "East Island-North Island-South Island-West Island",
            slug="island-slug",
            area_id="island-id",
        ),
    ]


def _danger_day(date, day, alpine, treeline, below):
    return {
        "date": {"value": date, "display": day},
        "ratings": {
            "alp": {"display": "Alpine", "rating": {"value": alpine, "display": alpine}},
            "tln": {"display": "Treeline", "rating": {"value": treeline, "display": treeline}},
            "btl": {"display": "Below Treeline", "rating": {"value": below, "display": below}},
        },
    }


def _problem():
    return {
        "type": {"value": "deeppersistentslab", "display": "Deep Persistent Slab"},
        "comment": "<p>Slopes may fail near the ground; whumpfing is a sign.</p>",
        "factors": [
            {"type": {"value": "elevation"}, "graphic": {"alt": " belowTreeline, Treeline, Alpine"}},
            {
                "type": {"value": "aspect"},
                "graphic": {
                    "alt": " North, Northeast, East, Southeast, south, Southwest, West, Northwest"
                },
            },
            {"type": {"value": "likelihood"}, "graphic": {"alt": " Possible"}},
            {"type": {"value": "size"}, "graphic": {"alt": " Small - Large"}},
        ],
    }


def _product():
    return {
        "id": SLUG,
        "slug": SLUG,
        "url": URL,
        "type": "avalancheforecast",
        "area": {"id": ID, "name": ID, "bbox": None},
        "report": {
            "id": SLUG,
            "forecaster": "Parks Canada",
            "dateIssued": "2027-01-01T23:00:00.000Z",
            "validUntil": "2027-01-02T23:00:00.000Z",
            "timezone": "America/Edmonton",
            "title": "Banff-East Side 93N-Field-Kootenay-Lake Louise-Little Yoho-LLSA-Sunshine-West Side 93N",
            "highlights": "<p>Travel is <b>improving</b> &amp; watch the snowpack.</p>",
            "confidence": {
                "rating": {"value": "moderate", "display": "Moderate"},
                "statements": ["Uncertain about slabs."],
            },
            "summaries": [
                {
                    "type": {"value": "avalanche-summary", "display": "Avalanche Summary"},
                    "content": "<p>No new avalanches.</p>",
                },
                {
                    "type": {"value": "snowpack-summary", "display": "Snowpack Summary"},
                    "content": "<p>Snowpack is weak.</p>",
                },
            ],
            "dangerRatings": [
                _danger_day("2027-01-02T23:00:00Z", "Saturday", "considerable", "moderate", "low"),
                _danger_day("2027-01-03T23:00:00Z", "Sunday", "high", "moderate", "low"),
            ],
            "problems": [_problem()],
            "terrainAndTravelAdvice": [
                "Conservative terrain selection is critical.",
                "<p>Choose low consequence lines.</p>",
            ],
        },
        "version": 1,
        "owner": {"value": "parks-byk", "display": "Parks Canada"},
        "notifications": None,
        "media": {"images": []},
    }


def _meteo():
    return {
        "latitude": 51.171303,
        "longitude": -115.56085,
        "generationtime_ms": 0.18,
        "utc_offset_seconds": -21600,
        "timezone": "America/Edmonton",
        "timezone_abbreviation": "GMT-7",
        "elevation": 1386.0,
        "hourly_units": {"time": "iso8601", "freezing_level_height": "m"},
        "hourly": {
            "time": [
                "2027-01-02T00:00",
                "2027-01-02T12:00",
                "2027-01-02T23:00",
                "2027-01-03T00:00",
                "2027-01-03T12:00",
                "2027-01-04T00:00",
            ],
            "freezing_level_height": [200, 870, 400, 720, None, 660],
        },
        "daily_units": {
            "time": "iso8601",
            "temperature_2m_max": "°C",
            "temperature_2m_min": "°C",
            "snowfall_sum": "cm",
            "wind_speed_10m_max": "km/h",
        },
        "daily": {
            "time": ["2027-01-02", "2027-01-03", "2027-01-04"],
            "temperature_2m_max": [-3.4, -4.3, -4.0],
            "temperature_2m_min": [-13.0, -11.0, -15.5],
            "snowfall_sum": [1.12, 0, 0],
            "wind_speed_10m_max": [14.4, 10.3, 11.8],
        },
    }


# -- tests ----------------------------------------------------------------------


def test_manifest_tools_cli_and_config():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == [
        "avalanche_forecast",
        "avalanche_regions",
        "avalanche_status",
        "avalanche_weather",
    ]
    assert all(tool.toolset == "avalanche-watch" for tool in module.plugin.tools)

    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: avalanche-watch" in text
    assert "label: Avalanche Watch" in text
    assert "kind: standalone" in text
    assert "manifest_version: 2" in text
    assert "author: Akita Labs" in text
    assert "license: MIT" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    assert "provides_hooks: []" in text and "provides_middleware: []" in text
    assert "  request_timeout_seconds:" in text
    assert "api.avalanche.ca" in text
    assert "api.open-meteo.com" in text
    assert "avalanche.ca" in text
    assert "transceiver" in text.lower()
    assert "training" in text.lower()
    assert "guidance only" in text.lower()
    assert "no telemetry" in text.lower()
    assert "docs.avalanche.ca" in text  # records the DNS caveat
    assert "2027-01-02" in text

    cli_names = sorted(
        item.name
        for item in module.plugin.extensions
        if item.__class__.__name__ == "CliCommand"
    )
    assert cli_names == [
        "avalanche",
        "avalanche forecast",
        "avalanche regions",
        "avalanche status",
        "avalanche weather",
    ]
    assert not any(name.startswith("avalanche-watch") for name in cli_names)


def test_status_is_offline_with_sources_and_safety(tmp_path):
    store_mod = submodule("store")
    called = []

    def fetch(*args, **kwargs):
        called.append(args)
        raise AssertionError("status must not use the network")

    services = _services(tmp_path, request_timeout_seconds=8)
    result = store_mod.AvalancheStore(services, fetcher=fetch).status()
    assert called == []
    assert result["ok"] is True
    assert result["plugin"] == "avalanche-watch"
    assert result["version"] == "0.1.0"
    assert result["keyless"] is True
    assert result["timeout_seconds"] == 8.0
    ac = result["sources"]["avalanche_canada"]
    assert ac["base_url"] == "https://api.avalanche.ca/forecasts/en"
    assert ac["endpoints"]["areas"].endswith("/forecasts/en/areas")
    assert ac["endpoints"]["metadata"].endswith("/forecasts/en/metadata")
    assert ac["endpoints"]["products"].endswith("/forecasts/en/products")
    assert ac["endpoints"]["product"].endswith("/forecasts/en/products/{slug}")
    assert "point?lat={lat}&long={lon}" in ac["endpoints"]["point"]
    assert ac["auth"].startswith("none")
    assert result["sources"]["open_meteo"]["endpoint"] == (
        "https://api.open-meteo.com/v1/forecast"
    )
    assert "Open-Meteo" in result["sources"]["open_meteo"]["attribution"]
    assert "CC BY 4.0" in result["sources"]["open_meteo"]["attribution"]
    assert "transceiver" in result["safety"].lower()
    assert "avalanche.ca" in result["safety"]
    assert any("guidance only" in line.lower() for line in result["disclaimers"])
    assert any("not an avalanche forecast" in line.lower() for line in result["disclaimers"])
    assert any("province" in caveat.lower() for caveat in result["caveats"])
    assert any("2027-01-02" in note for note in result["notes"])
    assert any("docs.avalanche.ca" in note for note in result["notes"])
    assert any("open-meteo.com" in note for note in result["notes"])


def test_regions_lists_normalizes_sorts_and_filters(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"metadata": _metadata()})
    store = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch)

    result = store.regions()
    assert result["ok"] is True
    assert result["count"] == 5
    assert calls[0]["url"] == "https://api.avalanche.ca/forecasts/en/metadata"
    names = [row["name"] for row in result["regions"]]
    assert names == sorted(names, key=str.casefold)
    banff = next(row for row in result["regions"] if row["slug"] == SLUG)
    assert banff["id"] == ID
    assert banff["agency"] == "Parks Canada"
    assert banff["owner"] == "parks-byk"
    assert banff["province"] is None
    assert banff["highest_danger"] == "considerable"
    assert banff["highest_danger_display"] == "3 - Considerable"
    assert banff["ratings"] == {
        "alpine": "considerable",
        "treeline": "moderate",
        "below_treeline": "low",
    }
    assert banff["centroid"] == {"latitude": 51.17, "longitude": -115.56}
    assert banff["bbox"] == [-116.0, 50.0, -114.0, 51.5]
    assert banff["url"] == URL
    assert banff["source"] == "Avalanche Canada"
    assert "province" in result["note"].lower()
    assert "Avalanche Canada" in result["attribution"]

    # Substring filter on name, agency and exact slug/id.
    assert [r["name"] for r in store.regions("chic")["regions"]] == ["Chic-Chocs"]
    parks = store.regions("parks canada")
    assert parks["count"] == 3
    assert {r["agency"] for r in parks["regions"]} == {"Parks Canada"}
    assert store.regions(SLUG)["regions"][0]["name"].startswith("Banff")
    assert store.regions(ID)["regions"][0]["slug"] == SLUG
    assert store.regions("island")["count"] == 1

    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store.regions("zzzz")
    assert excinfo.value.reason == "not_found"
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store.regions("x" * 129)
    assert excinfo.value.reason == "invalid_query"


def test_forecast_resolves_name_and_normalizes_all_fields(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher(
        {
            "metadata": _metadata(),
            f"/products/{SLUG}": _product(),
        }
    )
    store = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch)
    result = store.forecast("banff")
    assert result["ok"] is True
    assert "ambiguous" not in result
    assert calls[0]["url"].endswith("/metadata")
    assert calls[1]["url"].endswith(f"/products/{SLUG}")

    assert result["region"] == {
        "id": ID,
        "slug": SLUG,
        "name": "Banff-East Side 93N-Field-Kootenay-Lake Louise-Little Yoho-LLSA-Sunshine-West Side 93N",
        "agency": "Parks Canada",
        "url": URL,
    }
    assert result["issued"] == "2027-01-01T23:00:00.000Z"
    assert result["valid_until"] == "2027-01-02T23:00:00.000Z"
    assert result["timezone"] == "America/Edmonton"
    assert result["forecaster"] == "Parks Canada"
    assert result["danger"] == {
        "alpine": "considerable",
        "treeline": "moderate",
        "below_treeline": "low",
    }
    assert len(result["danger_days"]) == 2
    assert result["danger_days"][1] == {
        "date": "2027-01-03T23:00:00Z",
        "day": "Sunday",
        "alpine": "high",
        "treeline": "moderate",
        "below_treeline": "low",
    }
    assert len(result["problems"]) == 1
    problem = result["problems"][0]
    assert problem["type"] == "Deep Persistent Slab"
    assert problem["type_value"] == "deeppersistentslab"
    assert problem["likelihood"] == "Possible"
    assert problem["size"] == "Small - Large"
    assert problem["elevation"] == ["belowTreeline", "Treeline", "Alpine"]
    assert problem["aspects"] == [
        "North",
        "Northeast",
        "East",
        "Southeast",
        "south",
        "Southwest",
        "West",
        "Northwest",
    ]
    assert problem["description"] == (
        "Slopes may fail near the ground; whumpfing is a sign."
    )
    assert result["confidence"] == {
        "rating": "moderate",
        "display": "Moderate",
        "statements": ["Uncertain about slabs."],
    }
    assert result["highlights"] == "Travel is improving & watch the snowpack."
    assert result["summaries"] == [
        {
            "type": "avalanche-summary",
            "title": "Avalanche Summary",
            "content": "No new avalanches.",
        },
        {
            "type": "snowpack-summary",
            "title": "Snowpack Summary",
            "content": "Snowpack is weak.",
        },
    ]
    assert result["terrain_advice"] == [
        "Conservative terrain selection is critical.",
        "Choose low consequence lines.",
    ]
    assert result["url"] == URL
    assert result["source"] == "Avalanche Canada"
    assert "Avalanche Canada" in result["attribution"]
    assert "transceiver" in result["safety"].lower()

    # Exact slug and exact area id resolve without consulting name matching.
    store.forecast(SLUG)
    assert calls[-1]["url"].endswith(f"/products/{SLUG}")
    store.forecast(ID)
    assert calls[-1]["url"].endswith(f"/products/{SLUG}")


def test_forecast_ambiguous_returns_choices_without_product_fetch(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"metadata": _metadata()})
    result = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch).forecast(
        "parks canada"
    )
    assert result["ok"] is True
    assert result["ambiguous"] is True
    assert result["query"] == "parks canada"
    assert result["count"] == 3
    assert {choice["name"] for choice in result["choices"]} == {
        "Banff-East Side 93N-Field-Kootenay-Lake Louise-Little Yoho-LLSA-Sunshine-West Side 93N",
        "Waterton",
        "Glacier",
    }
    assert all(set(choice) == {"id", "slug", "name", "agency", "url"} for choice in result["choices"])
    assert "3 forecast regions" in result["note"]
    assert "transceiver" in result["safety"].lower()
    assert len(calls) == 1  # metadata only; no product requested


def test_forecast_not_found_and_missing_product(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"metadata": _metadata()})
    store = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch)
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store.forecast("zzzznotaregion")
    assert excinfo.value.reason == "not_found"
    assert "avalanche_regions" in str(excinfo.value)
    assert len(calls) == 1

    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store.forecast("   ")
    assert excinfo.value.reason == "invalid_region"
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store.forecast("x" * 129)
    assert excinfo.value.reason == "invalid_region"

    # Region exists in metadata but its product answers 404 (out of season / withdrawn).
    fetch2, calls2 = _fetcher(
        {"metadata": _metadata(), f"/products/{SLUG}": (404, {}, b"404 page not found")}
    )
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch2).forecast("banff")
    assert excinfo.value.reason == "not_found"
    assert "no current forecast product" in str(excinfo.value).lower()

    # Network failure on metadata propagates as network.
    fetch3, _ = _fetcher(
        {"metadata": store_mod.AvalancheError("Avalanche Canada: network error", reason="network")}
    )
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch3).forecast("banff")
    assert excinfo.value.reason == "network"


def test_forecast_sparse_payload_is_tolerated(tmp_path):
    store_mod = submodule("store")
    sparse = {
        "slug": SLUG,
        "area": {"id": ID, "name": ID},
        "report": {"title": "Sparse Region", "highlights": None, "dangerRatings": [], "problems": None},
        "owner": {"display": "Avalanche Canada"},
    }
    meta = [_meta_item("Sparse Region", slug=SLUG, area_id=ID, ratings=None)]
    fetch, _ = _fetcher({"metadata": meta, f"/products/{SLUG}": sparse})
    result = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch).forecast(
        "sparse"
    )
    assert result["region"]["name"] == "Sparse Region"
    assert result["region"]["agency"] == "Avalanche Canada"
    assert result["issued"] is None and result["valid_until"] is None
    assert result["danger"] == {"alpine": None, "treeline": None, "below_treeline": None}
    assert result["danger_days"] == []
    assert result["problems"] == []
    assert result["confidence"] == {"rating": None, "display": None, "statements": []}
    assert result["highlights"] is None
    assert result["summaries"] == []


def test_weather_normalizes_daily_and_freezing_levels(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({"api.open-meteo.com": _meteo()})
    result = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch).weather(
        51.178, -115.568
    )
    url = calls[0]["url"]
    assert url.startswith("https://api.open-meteo.com/v1/forecast?")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert query["latitude"] == ["51.178"]
    assert query["longitude"] == ["-115.568"]
    assert query["forecast_days"] == ["3"]
    assert query["timezone"] == ["auto"]
    assert query["daily"] == [
        "temperature_2m_max,temperature_2m_min,snowfall_sum,wind_speed_10m_max"
    ]
    assert query["hourly"] == ["freezing_level_height"]

    assert result["ok"] is True
    assert result["requested"] == {"latitude": 51.178, "longitude": -115.568}
    assert result["latitude"] == 51.171303
    assert result["longitude"] == -115.56085
    assert result["elevation_m"] == 1386
    assert result["timezone"] == "America/Edmonton"
    assert result["daily"] == [
        {
            "date": "2027-01-02",
            "tmax_c": -3.4,
            "tmin_c": -13,
            "snowfall_cm": 1.12,
            "wind_max_kmh": 14.4,
            "freezing_level_max_m": 870,
        },
        {
            "date": "2027-01-03",
            "tmax_c": -4.3,
            "tmin_c": -11,
            "snowfall_cm": 0,
            "wind_max_kmh": 10.3,
            "freezing_level_max_m": 720,
        },
        {
            "date": "2027-01-04",
            "tmax_c": -4,
            "tmin_c": -15.5,
            "snowfall_cm": 0,
            "wind_max_kmh": 11.8,
            "freezing_level_max_m": 660,
        },
    ]
    assert result["freezing_level_max_m"] == 870
    assert result["freezing_level_by_day"] == {
        "2027-01-02": 870,
        "2027-01-03": 720,
        "2027-01-04": 660,
    }
    assert result["source"] == "Open-Meteo"
    assert result["attribution"] == "Weather data by Open-Meteo.com (CC BY 4.0)"
    assert "not an avalanche forecast" in result["note"].lower()
    assert "transceiver" in result["safety"].lower()


def test_weather_validates_coordinates_and_payload(tmp_path):
    store_mod = submodule("store")
    fetch, calls = _fetcher({})
    store = store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch)
    for lat, lon in ((91, 0), (-91, 0), (0, 181), (0, -181), ("abc", 0), (0, None)):
        with pytest.raises(store_mod.AvalancheError) as excinfo:
            store.weather(lat, lon)
        assert excinfo.value.reason == "invalid_coordinates"
    assert calls == []

    # String numbers and zeros are fine; trailing zeros are trimmed from the URL.
    fetch2, calls2 = _fetcher({"api.open-meteo.com": _meteo()})
    store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch2).weather("0", "0.0")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(calls2[0]["url"]).query)
    assert query["latitude"] == ["0"] and query["longitude"] == ["0"]

    fetch3, _ = _fetcher({"api.open-meteo.com": {"daily": "nope"}})
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch3).weather(51.0, -115.0)
    assert excinfo.value.reason == "bad_upstream_response"

    fetch4, _ = _fetcher({"api.open-meteo.com": {"daily": {"time": []}}})
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch4).weather(51.0, -115.0)
    assert excinfo.value.reason == "bad_upstream_response"

    fetch5, _ = _fetcher({"api.open-meteo.com": ["not", "a", "dict"]})
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store_mod.AvalancheStore(_services(tmp_path), fetcher=fetch5).weather(51.0, -115.0)
    assert excinfo.value.reason == "bad_upstream_response"


def test_tool_handlers_return_toolerror_instead_of_raising(tmp_path, monkeypatch):
    tools_mod = submodule("tools")
    store_mod = submodule("store")
    services = _services(tmp_path)

    # Region not found through the default transport path.
    _patch_urlopen(monkeypatch, {"metadata": _metadata()})
    missing = tools_mod.forecast(
        services, tools_mod.AvalancheForecastParams(region="nowhere")
    )
    assert isinstance(missing, ToolError)
    assert missing.details["reason"] == "not_found"

    # Network failure in weather.
    _patch_urlopen(monkeypatch, {"api.open-meteo.com": urllib.error.URLError("offline")})
    down = tools_mod.weather(services, tools_mod.AvalancheWeatherParams(lat=51.0, lon=-115.0))
    assert isinstance(down, ToolError)
    assert down.details["reason"] == "network"

    # A constructed params object bypassing pydantic still lands on a ToolError.
    bypass = tools_mod.AvalancheWeatherParams.model_construct(lat=999.0, lon=0.0)
    bad_coords = tools_mod.weather(services, bypass)
    assert isinstance(bad_coords, ToolError)
    assert bad_coords.details["reason"] == "invalid_coordinates"

    bad_region = tools_mod.forecast(
        services, tools_mod.AvalancheForecastParams(region="   ")
    )
    assert isinstance(bad_region, ToolError)
    assert bad_region.details["reason"] == "invalid_region"

    err = tools_mod.status(services)
    assert isinstance(err, dict) and err["ok"] is True

    # Network failure on the metadata lookup surfaces as a ToolError with reason network.
    _patch_urlopen(monkeypatch, {"metadata": urllib.error.URLError("offline")})
    host = _host(tmp_path)
    with host:
        with pytest.raises(ArgumentError):
            host.call_tool("avalanche_weather", {"lat": 91, "lon": 0})
        with pytest.raises(ArgumentError):
            host.call_tool("avalanche_weather", {"lat": 51.0, "lon": -181})
        with pytest.raises(ArgumentError):
            host.call_tool("avalanche_weather", {"lat": 51.0})
        with pytest.raises(ArgumentError):
            host.call_tool("avalanche_forecast", {"region": "banff", "extra": 1})
        out = host.call_tool("avalanche_forecast", {"region": "banff"})
        assert isinstance(out, ToolError)
        assert out.details["reason"] == "network"


def test_cli_offline_surface(tmp_path, monkeypatch):
    store_mod = submodule("store")
    routes = {}
    captured = []

    def fake_urlopen(request, timeout=None):
        url = request.full_url
        captured.append(url)
        if "/forecasts/en/metadata" in url:
            return _FakeResponse(_metadata())
        if f"/forecasts/en/products/{SLUG}" in url:
            return _FakeResponse(_product())
        if "api.open-meteo.com" in url:
            return _FakeResponse(_meteo())
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(store_mod.urllib.request, "urlopen", fake_urlopen)
    host = _host(tmp_path)
    with host:
        root = host.run_command("avalanche")
        assert root.status == 0
        assert "eva avalanche forecast REGION" in root.text
        assert "transceiver" in root.text.lower()

        status_text = host.run_command("avalanche status")
        assert status_text.status == 0
        assert "Avalanche Watch" in status_text.text
        assert "api.avalanche.ca/forecasts/en" in status_text.text
        assert "Open-Meteo" in status_text.text
        assert "transceiver" in status_text.text.lower()

        status_json = host.run_command("avalanche status", ["--json"])
        assert status_json.status == 0
        payload = json.loads(status_json.text)
        assert payload["plugin"] == "avalanche-watch"
        assert payload["keyless"] is True
        assert payload["timeout_seconds"] == 15.0

        regions_json = host.run_command("avalanche regions", ["--json"])
        assert regions_json.status == 0
        regions = json.loads(regions_json.text)
        assert regions["count"] == 5
        assert regions["regions"][0]["name"].startswith("Banff")

        regions_text = host.run_command("avalanche regions", ["chic"])
        assert regions_text.status == 0
        assert "Chic-Chocs" in regions_text.text
        assert "1 Avalanche Canada forecast region(s)" in regions_text.text

        forecast_json = host.run_command("avalanche forecast", ["banff", "--json"])
        assert forecast_json.status == 0
        forecast = json.loads(forecast_json.text)
        assert forecast["region"]["slug"] == SLUG
        assert forecast["danger"]["alpine"] == "considerable"
        assert forecast["problems"][0]["likelihood"] == "Possible"

        forecast_text = host.run_command("avalanche forecast", ["banff"])
        assert forecast_text.status == 0
        assert "Banff-East Side" in forecast_text.text
        assert "danger: alpine considerable" in forecast_text.text
        assert "problem: Deep Persistent Slab" in forecast_text.text
        assert "SAFETY:" in forecast_text.text

        ambiguous_text = host.run_command("avalanche forecast", ["parks canada"])
        assert ambiguous_text.status == 0
        assert "3 regions match" in ambiguous_text.text
        assert "Waterton" in ambiguous_text.text

        weather_json = host.run_command(
            "avalanche weather", ["51.178", "-115.568", "--json"]
        )
        assert weather_json.status == 0
        weather = json.loads(weather_json.text)
        assert weather["freezing_level_max_m"] == 870
        assert len(weather["daily"]) == 3

        weather_text = host.run_command("avalanche weather", ["51.178", "-115.568"])
        assert weather_text.status == 0
        assert "Mountain weather at 51.178, -115.568" in weather_text.text
        assert "elevation 1386 m" in weather_text.text
        assert "2027-01-02" in weather_text.text
        assert "Open-Meteo" in weather_text.text

        unknown = host.run_command("avalanche forecast", ["zzz"])
        assert unknown.status == 1
        assert unknown.text.startswith("✗")
        assert "No forecast region" in unknown.text

        bad_regions = host.run_command("avalanche regions", ["zzz"])
        assert bad_regions.status == 1 and bad_regions.text.startswith("✗")

        bad_weather = host.run_command("avalanche weather", ["999", "0"])
        assert bad_weather.status == 1 and bad_weather.text.startswith("✗")


def test_transport_uses_https_timeout_user_agent_and_caps(tmp_path, monkeypatch):
    store_mod = submodule("store")
    captured = _patch_urlopen(monkeypatch, {"metadata": _metadata()})
    services = _services(tmp_path, request_timeout_seconds=11)
    store = store_mod.AvalancheStore(services)
    store.regions()

    call = captured[0]
    assert call["url"] == "https://api.avalanche.ca/forecasts/en/metadata"
    assert call["method"] == "GET"
    assert call["timeout"] == 11.0
    headers = {k.lower(): v for k, v in call["headers"].items()}
    assert headers["user-agent"] == USER_AGENT
    assert headers["accept"] == "application/json"

    import gzip

    raw = gzip.compress(json.dumps(_metadata()).encode("utf-8"))
    assert len(store_mod._decode_json("test", raw)) == 5

    _patch_urlopen(monkeypatch, {"oversize": (200, {}, b"x" * 64)})
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store._fetch("GET", "https://example.invalid/oversize", max_bytes=16, source="test")
    assert excinfo.value.reason == "too_large"

    for status, reason in ((404, "not_found"), (403, "auth_failed"), (429, "rate_limited")):
        _patch_urlopen(monkeypatch, {"err": (status, {}, {})})
        with pytest.raises(store_mod.AvalancheError) as excinfo:
            store._fetch("GET", "https://example.invalid/err", source="test")
        assert excinfo.value.reason == reason
        assert excinfo.value.status == status

    _patch_urlopen(monkeypatch, {"down": urllib.error.URLError("offline")})
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store._fetch("GET", "https://example.invalid/down", source="test")
    assert excinfo.value.reason == "network"

    _patch_urlopen(monkeypatch, {"badjson": "<html>nope</html>"})
    with pytest.raises(store_mod.AvalancheError) as excinfo:
        store._get_json("test", "https://example.invalid/badjson")
    assert excinfo.value.reason == "bad_upstream_response"
