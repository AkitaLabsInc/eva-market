"""Shared fixtures and helpers for the seaway-bridges tests (offline; stubbed HTTP)."""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PACKAGE = "eva_seaway_bridges_plugin"
PLUGIN_ID = "seaway-bridges"

# Fixed epoch for the injected clock (2027-01-01T22:30:00Z).
CLOCK = 1798842600.0

FIXTURE_FILES: dict[str, str] = {
    "st-catharines-thorold": "st_catharines_thorold.html",
    "port-colborne": "port_colborne.html",
    "salaberry-beauharnois-suroit": "salaberry_beauharnois_suroit.html",
    "montreal-south-shore": "montreal_south_shore.html",
    "kahnawake": "kahnawake.html",
}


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
    if not config.pluginmanager.has_plugin("seaway-bridges-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "seaway-bridges-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (sources, service, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


# ── fixture files ─────────────────────────────────────────────────────────────


def fixture_path(name: str) -> Path:
    return FIXTURES / name


def group_html(group_id: str) -> bytes:
    return fixture_path(FIXTURE_FILES[group_id]).read_bytes()


def default_routes() -> list[tuple[str, Any]]:
    """One FakeHttp route per group, keyed on the page's unique ``key=`` query value."""
    groups = submodule("sources").GROUPS
    return [
        (f"key={groups[group_id]['key']}", (200, group_html(group_id)))
        for group_id in FIXTURE_FILES
    ]


# ── fakes ─────────────────────────────────────────────────────────────────────


class FakeHttp:
    """Stub ``HttpService``: canned ``(status, body)`` per URL fragment.

    Routes are matched by the LONGEST fragment that fits. An unmatched URL raises
    ``AssertionError`` so unexpected traffic fails loud.
    """

    def __init__(self, routes: list[tuple[str, Any]] | None = None) -> None:
        self.routes = sorted(routes or [], key=lambda item: -len(item[0]))
        self.requests: list[tuple[str, str]] = []
        self.request_headers: list[Any] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Any = None,
        json: Any = None,
        content: Any = None,
        auth: Any = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        self.requests.append((method, url))
        self.request_headers.append(headers)
        for fragment, payload in self.routes:
            if fragment in url:
                if isinstance(payload, BaseException):
                    raise payload
                if callable(payload):
                    payload = payload(url)
                if len(payload) == 3:
                    status, body, extra_headers = payload
                else:
                    status, body = payload
                    extra_headers = {}
                if isinstance(body, str):
                    body = body.encode()
                resp_headers = {"content-type": "text/html; charset=utf-8", **dict(extra_headers or {})}
                return HttpResponse(status=status, headers=resp_headers, body=body)
        raise AssertionError(f"unexpected HTTP request: {method} {url}")


class FakeClock:
    """Controllable clock for cache tests."""

    def __init__(self, now: float = CLOCK) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


def make_services(
    tmp_path: Path | None = None,
    *,
    routes: list[tuple[str, Any]] | None = None,
    settings: dict[str, Any] | None = None,
) -> tuple[Any, FakeHttp]:
    """Build real Services bound to a FakeHttp stub."""
    fake = FakeHttp(default_routes() if routes is None else routes)
    services = FakeServices(
        profile_home=tmp_path, settings=settings or {}, http=fake
    ).to_services()
    return services, fake


def make_host(
    plugin_module: Any,
    *,
    routes: list[tuple[str, Any]] | None = None,
    settings: dict[str, Any] | None = None,
    tmp_path: Path | None = None,
) -> tuple[TestHost, FakeHttp]:
    """TestHost wired to a FakeHttp stub, plus the stub for request assertions."""
    fake = FakeHttp(default_routes() if routes is None else routes)
    services = FakeServices(profile_home=tmp_path, settings=settings or {}, http=fake)
    host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
    return host, fake


@pytest.fixture()
def service(tmp_path):
    """Factory: SeawayService + FakeHttp with an injectable clock."""

    def _build(routes: list[tuple[str, Any]] | None = None, *, settings: dict[str, Any] | None = None):
        service_mod = submodule("service")
        services, fake = make_services(tmp_path, routes=routes, settings=settings)
        clock = FakeClock()
        return service_mod.SeawayService(services, clock=clock), fake, clock, services

    return _build


@pytest.fixture()
def host(plugin_module, tmp_path):
    """A TestHost with default routes; yields (host, fake)."""
    instance, fake = make_host(plugin_module, tmp_path=tmp_path)
    instance.__enter__()
    yield instance, fake
    instance.__exit__(None, None, None)
