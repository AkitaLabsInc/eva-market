"""Shared fixtures for the traffic plugin tests (100% offline; fake HTTP).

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
PACKAGE = "eva_traffic_plugin"
PLUGIN_ID = "traffic"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2027, 1, 1, 22, 45, 0, tzinfo=timezone.utc).timestamp()

LIST_TRAFFIC = "List/GetData/traffic"
LIST_ROADWORK = "List/GetData/Roadwork"
LIST_PROJECTS = "List/GetData/ConstructionProjects"
LIST_CONDITIONS = "List/GetData/RoadConditions"

API_EVENT = "api/v2/get/event"
API_PROJECTS = "api/v2/get/constructionprojects"
API_CONDITIONS = "api/v3/get/roadconditions"
API_ALERTS = "api/v2/get/alerts"

ALERTS_PUBLIC = "Alert/GetUpdatedAlerts"
EMERGENCY_PUBLIC = "Alert/GetEmergencyAlert"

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
    if not config.pluginmanager.has_plugin("traffic-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "traffic-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (service, sources, transport...)."""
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


def text_response(body: bytes, status: int = 200, content_type: str = "text/plain") -> HttpResponse:
    return HttpResponse(
        status=status, headers={"Content-Type": content_type}, body=body
    )


def paged_fixture(pattern: str, *, empty_total: int = 0):
    """Answer one ``List/GetData/<Layer>`` POST from start-indexed fixture pages.

    *pattern* is a ``str.format`` template taking ``start``; a missing page answers an
    empty DataTables page (``recordsTotal`` *empty_total*).
    """

    def route(url: str, body: Any) -> Any:
        payload = body if isinstance(body, dict) else {}
        try:
            start = int(payload.get("start", 0))
        except (TypeError, ValueError):
            start = 0
        page = FIXTURES / pattern.format(start=start)
        if not page.exists():
            return {
                "draw": 1,
                "recordsTotal": empty_total,
                "recordsFiltered": empty_total,
                "data": [],
            }
        return json.loads(page.read_text(encoding="utf-8"))

    return route


def default_routes() -> list[tuple[str, str, Any]]:
    """Keyless public routes: the four list layers plus the alert endpoints."""
    return [
        ("POST", LIST_TRAFFIC, paged_fixture("traffic_page_{start}.json")),
        ("POST", LIST_ROADWORK, paged_fixture("roadwork_page_{start}.json", empty_total=143)),
        ("POST", LIST_PROJECTS, paged_fixture("projects_page_{start}.json", empty_total=76)),
        (
            "POST",
            LIST_CONDITIONS,
            paged_fixture("conditions_page_{start}.json", empty_total=569),
        ),
        ("GET", ALERTS_PUBLIC, fixture_json("alerts_updated_empty.json")),
        ("GET", EMERGENCY_PUBLIC, fixture_json("emergency_alert_empty.json")),
    ]


def api_routes() -> list[tuple[str, str, Any]]:
    """Add the keyed developer-API routes on top of :func:`default_routes`."""
    return default_routes() + [
        ("GET", API_EVENT, fixture_json("api_v2_event.json")),
        ("GET", API_PROJECTS, fixture_json("api_v2_constructionprojects.json")),
        ("GET", API_CONDITIONS, fixture_json("api_v3_roadconditions.json")),
        ("GET", API_ALERTS, fixture_json("api_v2_alerts.json")),
    ]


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
                    response = response(url, json)
                if isinstance(response, HttpResponse):
                    return response
                if isinstance(response, (dict, list)):
                    return json_response(response)
                if isinstance(response, (bytes, bytearray)):
                    return text_response(bytes(response))
                raise AssertionError(
                    f"FakeHttp: unsupported route payload {type(response)!r}"
                )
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
    """Factory: ``(service, fake_http, fake_services[, clock])`` with a frozen clock."""
    service_mod = submodule("service")
    created: list[FakeServices] = []

    def _build(*, routes=None, settings=None, secrets=None, clock=None):
        fake_http = FakeHttp(default_routes() if routes is None else routes)
        fake_services = FakeServices(
            profile_home=tmp_path,
            http=fake_http,
            settings=settings or {},
            secrets=secrets or {},
        )
        created.append(fake_services)
        clock_fn = clock if clock is not None else FakeClock()
        service = service_mod.TrafficService(
            fake_services.to_services(), clock=clock_fn, sleep=lambda _seconds: None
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

    def factory(*, routes=None, settings=None, secrets=None):
        fake_http = FakeHttp(default_routes() if routes is None else routes)
        fake_services = FakeServices(
            profile_home=tmp_path,
            http=fake_http,
            settings=settings or {},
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
