"""Shared fixtures and helpers for the macro-data plugin tests (offline; stubbed HTTP).

The plugin directory is loaded by path under a unique package name, the plugin root is kept
out of pytest package collection, and every network call is served by an in-memory
``FakeHttp`` responder wired into ``FakeServices(http=...)``.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_macro_data_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2026, 12, 31, 21, 0, 0, tzinfo=timezone.utc).timestamp()
FRED_KEY = "EVA_FINANCE_FRED_API_KEY"
PLUGIN_ID = "macro-data"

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
    if not config.pluginmanager.has_plugin("macro-data-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "macro-data-root")


@pytest.fixture(autouse=True)
def _no_ambient_fred_key(monkeypatch):
    """Keep a host-level FRED key from leaking into the offline tests."""
    monkeypatch.delenv(FRED_KEY, raising=False)


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (treasury, fred, analysis, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


def fixture_json(name: str):
    return json.loads((FIXTURES / name).read_text())


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def text_response(text: str, status: int = 200, content_type: str = "text/plain") -> HttpResponse:
    return HttpResponse(
        status=status, headers={"Content-Type": content_type}, body=text.encode("utf-8")
    )


class FakeHttp:
    """A ``services.http`` stand-in: first matching (method, url fragment) route wins."""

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

    def urls(self) -> list[str]:
        return [item["url"] for item in self.requests]

    def count(self, fragment: str = "") -> int:
        return sum(1 for item in self.requests if fragment in item["url"])


@pytest.fixture
def make_host(plugin_module):
    """Factory for a TestHost with the macro-data plugin and caller-supplied fakes."""
    hosts = []

    def factory(*, services: FakeServices | None = None, **kwargs: Any) -> TestHost:
        host = TestHost(
            plugin_module.plugin,
            services=services or FakeServices(**kwargs),
            plugin_id=PLUGIN_ID,
        )
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass


@pytest.fixture
def build_service(plugin_module, tmp_path):
    """Factory: build a MacroService with a FakeHttp responder and FakeServices."""
    service_mod = submodule("macro_service")
    created: list[FakeServices] = []

    def _build(
        routes=(),
        *,
        secrets=None,
        settings=None,
        clock=CLOCK,
        policy: FakePolicy | None = None,
        http: FakeHttp | None = None,
    ):
        fake_http = http if http is not None else FakeHttp(routes)
        fake_services = FakeServices(
            profile_home=tmp_path,
            secrets=secrets or {},
            settings=settings or {},
            http=fake_http,
            policy=policy,
        )
        created.append(fake_services)
        services = fake_services.to_services()
        clock_fn = clock if callable(clock) else (lambda: clock)
        service = service_mod.MacroService(services, clock=clock_fn)
        return service, fake_http, fake_services

    yield _build
    for fake_services in created:
        try:
            fake_services.dispose()
        except Exception:
            pass


# Common route builders -------------------------------------------------------


def treasury_xml_route(payload: str | None = None, fragment: str = "interest-rates/pages/xml"):
    return ("GET", fragment, text_response(payload if payload is not None else fixture_text("treasury_curve_202612.xml"), 200, "application/xml"))


def treasury_csv_route(payload: str | None = None, fragment: str = "daily-treasury-rates.csv/2026"):
    return ("GET", fragment, text_response(payload if payload is not None else fixture_text("treasury_curve_2026.csv"), 200, "text/csv"))


def fred_route(series_id: str, fixture_name: str | None = None):
    name = fixture_name or f"fred_observations_{series_id.lower()}.json"
    return ("GET", f"series_id={series_id}", json_response(fixture_json(name)))


def dashboard_routes(include_treasury: bool = True) -> list[tuple[str, str, Any]]:
    routes: list[tuple[str, str, Any]] = []
    if include_treasury:
        routes.append(treasury_xml_route())
    for series_id in ("UNRATE", "ICSA", "CPIAUCSL", "PCEPILFE", "PAYEMS", "DFF"):
        routes.append(fred_route(series_id))
    return routes
