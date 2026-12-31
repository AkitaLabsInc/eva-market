"""Shared test helpers: load the plugin by path, and a fake Home Assistant HTTP service."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from hermes_sdk import HttpResponse

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "homeassistant"
HA_URL = "http://ha.test:8123"
TOKEN = "test-token"


def _load_plugin():
    """Import the plugin package from its checkout path (a plugin dir is not an importable name)."""
    name = "eva_homeassistant_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def ha_plugin():
    return _load_plugin()


@pytest.fixture()
def tools(ha_plugin):
    return ha_plugin._tools


@pytest.fixture(autouse=True)
def _reset_module_caches(ha_plugin):
    """Registry and timezone caches are module state; start every test cold."""
    t = ha_plugin._tools
    t._REGISTRY_CACHE.clear()
    t._REGISTRY_CACHE.update({"ts": 0.0, "entity_area": {}, "entity_device": {}})
    t._TZ_CACHE.update({"ts": 0.0, "name": "", "url": "", "failed_at": 0.0})
    yield


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload).encode("utf-8"),
    )


def text_response(text: str, status: int = 200) -> HttpResponse:
    return HttpResponse(status=status, headers={"Content-Type": "text/plain"}, body=text.encode("utf-8"))


class FakeHttp:
    """A ``services.http`` stand-in: first matching route wins, every request is recorded."""

    def __init__(self, routes: list[tuple[str, str, Any]] | None = None) -> None:
        self.routes = list(routes or [])
        self.requests: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Any = None,
        json: Any = None,
        content: Any = None,
        auth: str | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        parsed = urlparse(url)
        self.requests.append(
            {
                "method": method,
                "url": url,
                "path": parsed.path,
                "query": parsed.query,
                "headers": dict(headers or {}),
                "json": json,
                "content": content,
                "auth": auth,
                "timeout": timeout,
            }
        )
        for want_method, fragment, response in self.routes:
            if method == want_method and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                if callable(response):
                    return response()
                return response
        raise AssertionError(f"unexpected request: {method} {url}")

    def paths(self) -> list[str]:
        return [f"{r['method']} {r['path']}" for r in self.requests]


SAMPLE_STATES: list[dict[str, Any]] = [
    {"entity_id": "light.bedroom", "state": "on",
     "attributes": {"friendly_name": "Bedroom Light", "brightness": 200}},
    {"entity_id": "light.kitchen", "state": "off",
     "attributes": {"friendly_name": "Kitchen Light"}},
    {"entity_id": "switch.fan", "state": "on",
     "attributes": {"friendly_name": "Living Room Fan"}},
    {"entity_id": "sensor.temperature", "state": "22.5",
     "attributes": {"friendly_name": "Kitchen Temperature", "unit_of_measurement": "C"}},
    {"entity_id": "climate.thermostat", "state": "heat",
     "attributes": {"friendly_name": "Main Thermostat", "current_temperature": 21}},
    {"entity_id": "binary_sensor.motion", "state": "off",
     "attributes": {"friendly_name": "Hallway Motion"}},
    {"entity_id": "sensor.humidity", "state": "55",
     "attributes": {"friendly_name": "Bedroom Humidity", "area": "bedroom"}},
]
