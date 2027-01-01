"""Shared fixtures and helpers for the flightradar plugin tests (offline; stubbed HTTP).

Every request the plugin would make goes to ``FakeHttp`` passed as ``services.http``.
Fixtures under ``tests/fixtures`` follow the documented response shapes of the
adsb.lol v2 API and OpenSky's ``/api/states/all``.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_flightradar_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2027, 1, 1, 22, 30, 0, tzinfo=timezone.utc).timestamp()
CLOCK_ISO = "2027-01-01T22:30:00Z"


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
    if not config.pluginmanager.has_plugin("flightradar-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "flightradar-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (service, geo, transport, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str):
    return json.loads(fixture_text(name))


def json_response(
    payload: Any,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> HttpResponse:
    merged = {"Content-Type": "application/json"}
    if headers:
        merged.update(headers)
    return HttpResponse(
        status=status,
        headers=merged,
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def text_response(text: str, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "text/plain"},
        body=text.encode("utf-8"),
    )


class FakeHttp:
    """``services.http`` stand-in: first matching route wins, every request recorded."""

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
        record = {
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
        self.requests.append(record)
        for want_method, fragment, response in self.routes:
            if method == want_method and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                if callable(response):
                    response = response(record)
                return response
        raise AssertionError(f"unexpected request: {method} {url}")

    def urls(self) -> list[str]:
        return [row["url"] for row in self.requests]

    def calls(self, fragment: str = "") -> list[dict[str, Any]]:
        return [row for row in self.requests if fragment in row["url"]]


def route(
    fragment: str,
    payload: Any,
    *,
    method: str = "GET",
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> tuple[str, str, HttpResponse]:
    return (method, fragment, json_response(payload, status=status, headers=headers))


def adsb_point_route(payload: Any | None = None) -> tuple[str, str, HttpResponse]:
    return route("api.adsb.lol/v2/point", fixture_json("adsb_point.json") if payload is None else payload)


def opensky_route(
    payload: Any | None = None,
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> tuple[str, str, HttpResponse]:
    return route(
        "opensky-network.org/api/states/all",
        fixture_json("opensky_box.json") if payload is None else payload,
        status=status,
        headers=headers,
    )


def token_route(payload: Any | None = None) -> tuple[str, str, HttpResponse]:
    return route(
        "auth.opensky-network.org",
        fixture_json("opensky_token.json") if payload is None else payload,
        method="POST",
    )


@pytest.fixture(autouse=True)
def _clear_open_sky_tokens(plugin_module):
    service_mod = submodule("service")
    service_mod.clear_token_cache()
    yield
    service_mod.clear_token_cache()


@pytest.fixture
def build_service(plugin_module, tmp_path):
    """Factory: a FlightService with FakeHttp, FakeServices and an injected clock."""

    def _build(routes=(), *, secrets=None, settings=None, clock=CLOCK, http=None):
        fake = http if http is not None else FakeHttp(routes)
        services = FakeServices(
            profile_home=tmp_path,
            secrets=secrets or {},
            settings={
                "min_request_interval_ms": 0,
                "cache_ttl_seconds": 0,
                **dict(settings or {}),
            },
            http=fake,
        ).to_services()
        sleeps: list[float] = []
        clock_fn = clock if callable(clock) else (lambda: clock)
        service = submodule("service").FlightService(
            services, clock=clock_fn, sleep=sleeps.append
        )
        return SimpleNamespace(
            service=service, http=fake, services=services, sleeps=sleeps
        )

    return _build


@pytest.fixture
def make_host(plugin_module, tmp_path):
    """Factory: (TestHost, FakeHttp) wired to the real plugin declaration."""

    def _make(routes=(), *, secrets=None, settings=None, plugin_id="flightradar"):
        fake = FakeHttp(routes)
        services = FakeServices(
            profile_home=tmp_path,
            secrets=secrets or {},
            settings={
                "min_request_interval_ms": 0,
                "cache_ttl_seconds": 0,
                **dict(settings or {}),
            },
            http=fake,
        )
        host = TestHost(plugin_module.plugin, services=services, plugin_id=plugin_id)
        return host, fake

    return _make
