"""Shared fixtures for the transit plugin tests (100% offline; fake HTTP).

The plugin package is loaded by path under a unique package name, the plugin root is kept
out of pytest package collection, all network calls are served by an in-memory
``FakeHttp`` wired into ``FakeServices(http=...)``, and the service clock is frozen at
CLOCK (2027-01-01 23:20:00 UTC).
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
from functools import partial
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_transit_plugin"
PLUGIN_ID = "transit"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2027, 1, 1, 23, 20, 0, tzinfo=timezone.utc).timestamp()

MDB_TREE = "api.github.com/repos/MobilityData/mobility-database-catalogs/git/trees/main"
MDB_RAW = "raw.githubusercontent.com/MobilityData/mobility-database-catalogs/main/"
MDB_CSV = "files.mobilitydatabase.org/feeds_v2.csv"
TTC_VEHICLES = "gtfsrt.ttc.ca/vehicles/position"
TTC_TRIPS = "gtfsrt.ttc.ca/trips/subway"
TTC_ALERTS = "gtfsrt.ttc.ca/alerts/all"
TTC_BUS_TRIPS = "bustime.ttc.ca/gtfsrt/trips"
TTC_BUS_ALERTS = "bustime.ttc.ca/gtfsrt/alerts"
NOMINATIM = "nominatim.openstreetmap.org/search"
TL = "transit.land/api/v2/rest"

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
    if not config.pluginmanager.has_plugin("transit-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "transit-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (service, catalog, transport...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str) -> Any:
    return json.loads(fixture_text(name))


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def bytes_response(
    body: bytes, *, status: int = 200, content_type: str = "application/octet-stream"
) -> HttpResponse:
    return HttpResponse(status=status, headers={"Content-Type": content_type}, body=body)


class FakeHttp:
    """A ``services.http`` stand-in: longest matching (method, url fragment) route wins.

    A route payload may be an ``HttpResponse``, an exception instance (raised), a dict or
    list (JSON), bytes (raw body), or a callable given ``(url, json_body)``. Unmatched
    URLs raise AssertionError so unexpected network traffic fails loudly.
    """

    def __init__(self, routes: list[tuple[str, str, Any]] | None = None) -> None:
        self.routes = sorted(routes or [], key=lambda item: -len(item[1]))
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
                "host": parsed.netloc,
                "path": parsed.path,
                "query": parsed.query,
                "params": {k: v[-1] for k, v in parse_qs(parsed.query).items()},
                "headers": dict(headers or {}),
                "json": json,
                "content": content,
                "auth": auth,
                "timeout": timeout,
            }
        )
        for want_method, fragment, response in self.routes:
            if (not want_method or method == want_method) and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                if callable(response):
                    response = response(url, json)
                if isinstance(response, HttpResponse):
                    return response
                if isinstance(response, (dict, list)):
                    return json_response(response)
                if isinstance(response, (bytes, bytearray)):
                    return bytes_response(bytes(response))
                if isinstance(response, str):
                    return bytes_response(
                        response.encode("utf-8"), content_type="text/plain; charset=utf-8"
                    )
                raise AssertionError(
                    f"FakeHttp: unsupported route payload {type(response)!r}"
                )
        if os.environ.get("TRANSIT_DEBUG_HTTP"):
            sys.stderr.write(f"FakeHttp unmatched: {method} {url}\n")
            sys.stderr.write(f"  routes: {[r[1] for r in self.routes]}\n")
        raise AssertionError(f"unexpected request: {method} {url}")

    def urls(self) -> list[str]:
        return [item["url"] for item in self.requests]

    def count(self, method: str = "", fragment: str = "") -> int:
        return sum(
            1
            for item in self.requests
            if (not method or item["method"] == method)
            and (not fragment or fragment in item["url"])
        )


class FakeClock:
    """Controllable clock for cache tests."""

    def __init__(self, now: float = CLOCK) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


@pytest.fixture
def build_service(plugin_module, tmp_path):
    """Factory: ``(service, fake_http, services[, clock])`` with a frozen clock."""
    service_mod = submodule("service")
    created: list[FakeServices] = []

    def _build(*, routes=None, settings=None, secrets=None, clock=None):
        fake_http = FakeHttp(routes if routes is not None else [])
        fake_services = FakeServices(
            profile_home=tmp_path,
            http=fake_http,
            settings=settings if settings is not None else {"catalog_detail_fetch_limit": 100},
            secrets=secrets or {},
        )
        created.append(fake_services)
        clock_fn = clock if clock is not None else FakeClock()
        services = fake_services.to_services()
        service = service_mod.TransitService(
            services, clock=clock_fn, sleep=lambda _seconds: None
        )
        return service, fake_http, services

    yield _build
    for fake_services in created:
        try:
            fake_services.dispose()
        except Exception:
            pass


@pytest.fixture
def make_host(plugin_module, tmp_path, monkeypatch):
    """Factory: ``(TestHost, FakeHttp)`` with the real plugin and fake HTTP."""
    # The recorded alerts expire. The real tool and CLI entry points each construct
    # their own service, so freeze both at the feed capture time just like build_service.
    service = partial(submodule("service").TransitService, clock=FakeClock())
    for module in ("cli", "tools"):
        monkeypatch.setattr(submodule(module), "TransitService", service)
    hosts: list[TestHost] = []

    def factory(*, routes=None, settings=None, secrets=None):
        fake_http = FakeHttp(routes if routes is not None else [])
        fake_services = FakeServices(
            profile_home=tmp_path,
            http=fake_http,
            settings=settings if settings is not None else {"catalog_detail_fetch_limit": 100},
            secrets=secrets or {},
        )
        host = TestHost(plugin_module.plugin, services=fake_services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host, fake_http

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass
