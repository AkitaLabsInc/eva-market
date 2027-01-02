"""NASA Sky tests: APOD, NeoWs, Mars photos, key handling and CLI (offline)."""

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

from nasa_sky_test_support import ROOT, load_package, submodule

APOD_FIXTURE = {
    "date": "2026-12-25",
    "explanation": "A star field above a quiet horizon.",
    "hdurl": "https://apod.example.invalid/image_hd.jpg",
    "media_type": "image",
    "service_version": "v1",
    "title": "Stars Over the Ridge",
    "url": "https://apod.example.invalid/image.jpg",
    "copyright": "Example Observer",
}


def _neo_fixture():
    return {
        "element_count": 2,
        "near_earth_objects": {
            "2026-12-31": [
                {
                    "id": "2460001",
                    "name": " (2026 AB1)",
                    "nasa_jpl_url": "https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html#/?sstr=2460001",
                    "absolute_magnitude_h": 22.1,
                    "estimated_diameter": {
                        "kilometers": {
                            "estimated_diameter_min": 0.05,
                            "estimated_diameter_max": 0.12,
                        }
                    },
                    "is_potentially_hazardous_asteroid": False,
                    "close_approach_data": [
                        {
                            "close_approach_date": "2026-12-31",
                            "close_approach_date_full": "2026-Dec-31 12:00",
                            "epoch_date_close_approach": 1798728000000,
                            "relative_velocity": {
                                "kilometers_per_second": "5.5",
                                "kilometers_per_hour": "19800.0",
                            },
                            "miss_distance": {
                                "astronomical": "0.1",
                                "lunar": "38.9",
                                "kilometers": "14960000",
                            },
                            "orbiting_body": "Earth",
                        }
                    ],
                    "is_sentry_object": False,
                }
            ],
            "2026-12-30": [
                {
                    "id": "2460002",
                    "name": "(2026 CD2)",
                    "nasa_jpl_url": "https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html#/?sstr=2460002",
                    "estimated_diameter": {
                        "kilometers": {
                            "estimated_diameter_min": 0.2,
                            "estimated_diameter_max": 0.5,
                        }
                    },
                    "is_potentially_hazardous_asteroid": True,
                    "close_approach_data": [
                        {
                            "close_approach_date": "2026-12-30",
                            "epoch_date_close_approach": 1798641600000,
                            "relative_velocity": {"kilometers_per_hour": "72000"},
                            "miss_distance": {"kilometers": "5000000", "lunar": "13.0"},
                            "orbiting_body": "Earth",
                        }
                    ],
                }
            ],
        },
    }


def _mars_fixture(count=3):
    return {
        "photos": [
            {
                "id": 1000 + i,
                "sol": 1000,
                "earth_date": "2015-05-30",
                "camera": {"name": "NAVCAM", "full_name": "Navigation Camera"},
                "img_src": f"https://mars.example.invalid/photo-{i}.jpg",
                "rover": {"name": "Curiosity"},
            }
            for i in range(count)
        ]
    }


def _services(tmp_path, *, settings=None, secrets=None):
    return FakeServices(
        profile_home=tmp_path, settings=settings or {}, secrets=secrets or {}
    ).to_services()


class FakeFetcher:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, method, url, *, headers=None, body=None, timeout=20, redact=()):
        self.calls.append(
            {"method": method, "url": url, "headers": dict(headers or {}),
             "body": body, "timeout": timeout, "redact": tuple(redact)}
        )
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                return payload
        raise AssertionError(f"unexpected request: {method} {url}")


def _query(url: str) -> dict[str, list[str]]:
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


# ── manifest and declarations ─────────────────────────────────────────────────


def test_manifest_declares_tools_and_manifest_version():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == ["nasa_apod", "nasa_mars", "nasa_neos", "nasa_status"]
    for tool in module.plugin.tools:
        assert tool.toolset == "nasa-sky"
        assert tool.summary and tool.description.strip()
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: nasa-sky" in text
    assert "manifest_version: 2" in text
    assert 'requires_hermes: ">=1.1.0"' in text
    block = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    declared = [line.strip()[2:].strip() for line in block.splitlines() if line.strip().startswith("- ")]
    assert sorted(declared) == names
    assert "api_key:" in text and 'default: "DEMO_KEY"' in text


def test_cli_commands_are_registered():
    module = load_package()
    cli_names = {
        ext.name for ext in module.plugin.extensions
        if type(ext).__name__ == "CliCommand"
    }
    assert {"nasa", "nasa status", "nasa apod", "nasa neos", "nasa mars"} <= cli_names


# ── status / key resolution ───────────────────────────────────────────────────


def test_status_key_sources_never_expose_key(tmp_path, monkeypatch):
    store = submodule("store")
    monkeypatch.delenv("NASA_API_KEY", raising=False)
    default = store.status(_services(tmp_path))
    assert default["api_key_source"] == "default:DEMO_KEY"
    assert default["demo_key"] is True
    assert default["rovers"] == ["curiosity", "opportunity", "spirit", "perseverance"]

    monkeypatch.setenv("NASA_API_KEY", "env-nasa-secret")
    env_result = store.status(_services(tmp_path))
    assert env_result["api_key_source"] == "env:NASA_API_KEY"
    assert env_result["demo_key"] is False
    assert "env-nasa-secret" not in json.dumps(env_result)

    setting_result = store.status(_services(tmp_path, settings={"api_key": "setting-nasa-secret"}))
    assert setting_result["api_key_source"] == "settings.api_key"
    assert "setting-nasa-secret" not in json.dumps(setting_result)

    monkeypatch.delenv("NASA_API_KEY", raising=False)
    secret_result = store.status(
        _services(tmp_path, secrets={"NASA_API_KEY": "secret-nasa-value"})
    )
    assert secret_result["api_key_source"] == "secrets:NASA_API_KEY"
    assert "secret-nasa-value" not in json.dumps(secret_result)


# ── APOD ──────────────────────────────────────────────────────────────────────


def test_apod_default_and_dated_requests(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("planetary/apod", APOD_FIXTURE)])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    result = store.apod(services, "2026-12-25")
    assert result["ok"] is True
    assert result["service"] == "apod"
    assert result["date"] == "2026-12-25"
    assert result["title"] == "Stars Over the Ridge"
    assert result["media_type"] == "image"
    assert result["url"] == "https://apod.example.invalid/image.jpg"
    assert result["hdurl"] == "https://apod.example.invalid/image_hd.jpg"
    assert result["explanation"] == "A star field above a quiet horizon."
    assert result["explanation_truncated"] is False
    assert result["copyright"] == "Example Observer"
    assert result["provider"] == "NASA APOD"
    first_url = fake.calls[0]["url"]
    assert first_url.startswith("https://api.nasa.gov/planetary/apod?")
    assert _query(first_url) == {
        "api_key": ["DEMO_KEY"], "date": ["2026-12-25"]
    }
    assert fake.calls[0]["timeout"] == 20

    undated = store.apod(services)
    undated_url = fake.calls[1]["url"]
    assert _query(undated_url) == {"api_key": ["DEMO_KEY"]}


def test_apod_clips_long_explanation(tmp_path, monkeypatch):
    store = submodule("store")
    fixture = dict(APOD_FIXTURE, explanation="word " * 1200)
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("planetary/apod", fixture)]))
    result = store.apod(_services(tmp_path), "2026-12-25")
    assert len(result["explanation"]) == 4000
    assert result["explanation"].endswith("…")
    assert result["explanation_truncated"] is True


def test_apod_date_validation_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("planetary/apod", APOD_FIXTURE)]))
    services = _services(tmp_path)
    for bad in ("2026-12-25T00:00", "2026-02-30", "1995-06-15", "2999-01-01", "not-a-date"):
        result = tools.handle_apod(services, tools.ApodParams(date=bad))
        assert isinstance(result, ToolError), bad
        assert result.details["reason"] == "invalid_date", bad

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("planetary/apod", {"code": 404, "msg": "No data available"})]),
    )
    provider = tools.handle_apod(services, tools.ApodParams(date="2026-12-25"))
    assert isinstance(provider, ToolError)
    assert provider.details["reason"] == "provider_error"
    assert "No data available" in provider.message


# ── NeoWs ─────────────────────────────────────────────────────────────────────


def test_neos_normalizes_objects_and_counts(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("neo/rest/v1/feed", _neo_fixture())])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.neos(_services(tmp_path), "2026-12-30", "2026-12-31")
    assert result["ok"] is True
    assert result["service"] == "neos"
    assert result["start_date"] == "2026-12-30"
    assert result["end_date"] == "2026-12-31"
    assert result["element_count"] == 2
    assert result["returned"] == 2
    assert result["truncated"] is False
    assert result["dates"] == {"2026-12-30": 1, "2026-12-31": 1}
    assert [item["id"] for item in result["objects"]] == ["2460002", "2460001"]
    first = result["objects"][0]
    assert first["name"] == "(2026 CD2)"
    assert first["hazardous"] is True
    assert first["diameter_min_km"] == 0.2
    assert first["diameter_max_km"] == 0.5
    assert first["miss_distance_km"] == 5000000.0
    assert first["relative_velocity_kph"] == 72000.0
    assert first["orbiting_body"] == "Earth"
    second = result["objects"][1]
    assert second["hazardous"] is False
    assert second["close_approach_epoch"] == 1798728000000
    assert second["nasa_url"].startswith("https://ssd.jpl.nasa.gov/")
    params = _query(fake.calls[0]["url"])
    assert params == {
        "start_date": ["2026-12-30"],
        "end_date": ["2026-12-31"],
        "api_key": ["DEMO_KEY"],
    }


def test_neos_date_defaults_and_validation(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    fake = FakeFetcher([("neo/rest/v1/feed", _neo_fixture())])
    monkeypatch.setattr(store, "fetch_json", fake)
    services = _services(tmp_path)
    store.neos(services)
    today = _today()
    assert _query(fake.calls[-1]["url"])["start_date"] == [today]
    assert _query(fake.calls[-1]["url"])["end_date"] == [today]
    store.neos(services, start_date="2026-12-30")
    assert _query(fake.calls[-1]["url"])["end_date"] == ["2026-12-30"]
    store.neos(services, end_date="2026-12-31")
    assert _query(fake.calls[-1]["url"])["start_date"] == ["2026-12-31"]
    store.neos(services, start_date="2026-12-25", end_date="2027-01-01")
    assert _query(fake.calls[-1]["url"])["end_date"] == ["2027-01-01"]

    for start, end in [
        ("2026-12-25", "2027-01-02"),  # 8 days difference
        ("2026-12-31", "2026-12-30"),  # reversed
        ("2026-13-01", "2026-12-31"),
        ("bad", None),
    ]:
        result = tools.handle_neos(services, tools.NeosParams(start_date=start, end_date=end))
        assert isinstance(result, ToolError), (start, end)
        assert result.details["reason"] == "invalid_date", (start, end)


def test_neos_caps_payload_at_50(tmp_path, monkeypatch):
    store = submodule("store")
    objects = []
    for index in range(60):
        objects.append({
            "id": str(3000000 + index),
            "name": f"(2026 X{index:02d})",
            "estimated_diameter": {"kilometers": {"estimated_diameter_min": 0.01,
                                                   "estimated_diameter_max": 0.02}},
            "is_potentially_hazardous_asteroid": False,
            "close_approach_data": [{
                "close_approach_date": "2026-12-31",
                "epoch_date_close_approach": 1798728000000 + index,
                "relative_velocity": {"kilometers_per_hour": "1000"},
                "miss_distance": {"kilometers": "1000000"},
                "orbiting_body": "Earth",
            }],
        })
    fixture = {"element_count": 60, "near_earth_objects": {"2026-12-31": objects}}
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("neo/rest/v1/feed", fixture)]))
    result = store.neos(_services(tmp_path), "2026-12-31", "2026-12-31")
    assert result["element_count"] == 60
    assert result["returned"] == 50
    assert result["truncated"] is True
    assert len(result["objects"]) == 50
    assert result["objects"][0]["id"] == "3000000"
    assert result["dates"] == {"2026-12-31": 60}


# ── Mars rover photos ──────────────────────────────────────────────────────────


def test_mars_fetches_and_slices(tmp_path, monkeypatch):
    store = submodule("store")
    fake = FakeFetcher([("mars-photos/api/v1/rovers", _mars_fixture(30))])
    monkeypatch.setattr(store, "fetch_json", fake)
    result = store.mars(_services(tmp_path), "curiosity", 1000, 2)
    assert result["ok"] is True
    assert result["service"] == "mars"
    assert result["rover"] == "curiosity"
    assert result["sol"] == 1000
    assert result["limit"] == 2
    assert result["count"] == 2
    assert result["photos"][0] == {
        "id": 1000,
        "sol": 1000,
        "earth_date": "2015-05-30",
        "camera": "NAVCAM",
        "camera_full_name": "Navigation Camera",
        "img_src": "https://mars.example.invalid/photo-0.jpg",
        "rover": "Curiosity",
    }
    url = fake.calls[0]["url"]
    assert url.startswith("https://api.nasa.gov/mars-photos/api/v1/rovers/curiosity/photos?")
    assert _query(url) == {"sol": ["1000"], "api_key": ["DEMO_KEY"]}

    no_sol = store.mars(_services(tmp_path), "perseverance", None, 1)
    assert "sol" not in _query(fake.calls[-1]["url"])
    assert "/perseverance/photos?" in fake.calls[-1]["url"]
    assert no_sol["sol"] is None


def test_mars_validation_and_errors(tmp_path, monkeypatch):
    store = submodule("store")
    tools = submodule("tools")
    services = _services(tmp_path)
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([("mars-photos", _mars_fixture(1))]))
    bad_limit = tools.handle_mars(services, tools.MarsParams(limit=26))
    assert isinstance(bad_limit, ToolError) and bad_limit.details["reason"] == "invalid_limit"
    bad_limit_zero = tools.handle_mars(services, tools.MarsParams(limit=0))
    assert isinstance(bad_limit_zero, ToolError)
    bad_sol = tools.handle_mars(services, tools.MarsParams(sol=-1))
    assert isinstance(bad_sol, ToolError) and bad_sol.details["reason"] == "invalid_sol"
    with pytest.raises(store.NasaError) as info:
        store.mars(services, "curiosity", 1, True)
    assert info.value.reason == "invalid_limit"

    monkeypatch.setattr(
        store, "fetch_json",
        FakeFetcher([("mars-photos", {"error": "Invalid API key"})]),
    )
    provider = tools.handle_mars(services, tools.MarsParams())
    assert isinstance(provider, ToolError)
    assert provider.details["reason"] == "provider_error"
    assert "Invalid API key" in provider.message


# ── fetch_json, tools and CLI ─────────────────────────────────────────────────


class _FakeUrlResponse:
    def __init__(self, body: bytes):
        self._buffer = io.BytesIO(body)

    def read(self, size=-1):
        return self._buffer.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_json_maps_429_and_redacts_key(monkeypatch):
    store = submodule("store")
    with pytest.raises(store.NasaError) as info:
        store.fetch_json("GET", "http://api.nasa.gov/planetary/apod")
    assert info.value.reason == "invalid_url"

    def fake_urlopen(request, timeout=0):
        body = json.dumps({"error": {"code": "OVER_RATE_LIMIT",
                                     "message": "limit exceeded for key secret-nasa-key"}}).encode()
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, io.BytesIO(body))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(store.NasaError) as info:
        store.fetch_json(
            "GET", "https://api.nasa.gov/planetary/apod?api_key=secret-nasa-key",
            redact=("secret-nasa-key",),
        )
    assert info.value.reason == "rate_limited"
    assert info.value.status == 429
    assert "secret-nasa-key" not in str(info.value)
    assert "limit exceeded" in str(info.value)

    def ok_urlopen(request, timeout=0):
        return _FakeUrlResponse(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", ok_urlopen)
    assert store.fetch_json("GET", "https://api.nasa.gov/planetary/apod") == {"ok": True}


def test_tools_through_testhost(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([
        ("planetary/apod", APOD_FIXTURE),
        ("neo/rest/v1/feed", _neo_fixture()),
        ("mars-photos", _mars_fixture(3)),
    ]))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="nasa-sky") as host:
        status = host.call_tool("nasa_status", {})
        assert status["demo_key"] is True
        apod = host.call_tool("nasa_apod", {"date": "2026-12-25"})
        assert apod["title"] == "Stars Over the Ridge"
        neos = host.call_tool(
            "nasa_neos", {"start_date": "2026-12-30", "end_date": "2026-12-31"}
        )
        assert neos["returned"] == 2
        mars = host.call_tool("nasa_mars", {"rover": "curiosity", "sol": 1000, "limit": 2})
        assert mars["count"] == 2
        with pytest.raises(ArgumentError):
            host.call_tool("nasa_mars", {"rover": "voyager"})
        with pytest.raises(ArgumentError):
            host.call_tool("nasa_apod", {"date": 20261225})


def test_cli_commands_and_errors(tmp_path, monkeypatch):
    module = load_package()
    store = submodule("store")
    monkeypatch.setattr(store, "fetch_json", FakeFetcher([
        ("planetary/apod", APOD_FIXTURE),
        ("neo/rest/v1/feed", _neo_fixture()),
        ("mars-photos", _mars_fixture(3)),
    ]))
    services = FakeServices(profile_home=tmp_path, settings={})
    with TestHost(module.plugin, services=services, plugin_id="nasa-sky") as host:
        root = host.run_command("nasa", {})
        assert root.status == 0 and "Usage:" in root.text
        status_result = host.run_command("nasa status", {"json": True})
        assert status_result.status == 0
        assert json.loads(status_result.text)["api_key_source"] == "default:DEMO_KEY"
        status_text = host.run_command("nasa status", {})
        assert "demo key" in status_text.text
        apod_result = host.run_command(
            "nasa apod", {"date": "2026-12-25", "json": True}
        )
        assert apod_result.status == 0
        assert json.loads(apod_result.text)["title"] == "Stars Over the Ridge"
        apod_text = host.run_command("nasa apod", {"date": "2026-12-25"})
        assert "APOD 2026-12-25" in apod_text.text
        neos_result = host.run_command(
            "nasa neos",
            {"start_date": "2026-12-30", "end_date": "2026-12-31", "json": True},
        )
        assert neos_result.status == 0
        assert json.loads(neos_result.text)["returned"] == 2
        neos_text = host.run_command(
            "nasa neos", {"start_date": "2026-12-30", "end_date": "2026-12-31"}
        )
        assert "2026 CD2" in neos_text.text
        mars_result = host.run_command(
            "nasa mars",
            {"rover": "perseverance", "sol": 100, "limit": 2, "json": True},
        )
        assert mars_result.status == 0
        assert json.loads(mars_result.text)["rover"] == "perseverance"
        mars_text = host.run_command("nasa mars", {"rover": "curiosity", "sol": 1000})
        assert "Mars curiosity" in mars_text.text
        failed = host.run_command("nasa apod", {"date": "2999-01-01"})
        assert failed.status == 1 and failed.text.startswith("✗")
        failed_range = host.run_command(
            "nasa neos", {"start_date": "2026-12-01", "end_date": "2026-12-31"}
        )
        assert failed_range.status == 1
