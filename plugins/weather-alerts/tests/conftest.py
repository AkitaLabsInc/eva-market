"""Shared fixtures for the weather-alerts plugin tests (100% offline; fake HTTP).

The plugin package is loaded by path under a unique package name, the plugin root is kept
out of pytest package collection, all network calls are served by an in-memory
``FakeHttp`` wired into ``FakeServices(http=...)``, and the service clock is frozen at
CLOCK (2027-01-01 22:45:00 UTC).
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_weather_alerts_plugin"
PLUGIN_ID = "weather-alerts"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2027, 1, 1, 22, 45, 0, tzinfo=timezone.utc).timestamp()

NWS_ACTIVE = "api.weather.gov/alerts/active"
NWS_ALERTS = "api.weather.gov/alerts/"
ECCC_ITEMS = "api.weather.gc.ca/collections/weather-alerts/items"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could
# shadow core's; keep the plugin root out.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


def _load_package():
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = module
        spec.loader.exec_module(module)
    return sys.modules[PACKAGE]


class _RootIsNotATestPackage:
    """Keep pytest from collecting the plugin root (__init__.py) as a Package."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("weather-alerts-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "weather-alerts-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (transport, alerts_service, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str) -> Any:
    return json.loads(fixture_text(name))


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def text_response(text: str, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status, headers={"Content-Type": "text/plain"}, body=text.encode("utf-8")
    )


class FakeHttp:
    """A ``services.http`` stand-in: first matching (method, url fragment) route wins.

    A route payload may be an ``HttpResponse``, an exception instance (raised), a dict or
    list (JSON), a string (text), or a callable given the URL. Unmatched URLs raise
    AssertionError so unexpected network traffic fails loudly.
    """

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
                    return response(url)
                if isinstance(response, HttpResponse):
                    return response
                if isinstance(response, (dict, list)):
                    return json_response(response)
                if isinstance(response, str):
                    return text_response(response)
                raise AssertionError(f"FakeHttp: unsupported route payload {type(response)!r}")
        raise AssertionError(f"unexpected request: {method} {url}")

    def urls(self) -> list[str]:
        return [item["url"] for item in self.requests]

    def count(self, fragment: str = "") -> int:
        return sum(1 for item in self.requests if fragment in item["url"])


@pytest.fixture
def build_service(plugin_module, tmp_path):
    """Factory: ``(service, fake_http, fake_services)`` with a frozen clock."""
    service_mod = submodule("alerts_service")
    created: list[FakeServices] = []

    def _build(routes=()):
        fake_http = FakeHttp(routes)
        fake_services = FakeServices(profile_home=tmp_path, http=fake_http)
        created.append(fake_services)
        service = service_mod.WeatherAlertsService(
            fake_services.to_services(), clock=lambda: CLOCK
        )
        return service, fake_http, fake_services

    yield _build
    for fake_services in created:
        try:
            fake_services.dispose()
        except Exception:
            pass


@pytest.fixture
def make_host(plugin_module, tmp_path):
    """Factory: ``(TestHost, FakeHttp)`` with the real plugin and fake HTTP."""
    hosts: list[TestHost] = []

    def factory(*, routes=()):
        fake_http = FakeHttp(routes)
        fake_services = FakeServices(profile_home=tmp_path, http=fake_http)
        host = TestHost(plugin_module.plugin, services=fake_services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host, fake_http

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass
