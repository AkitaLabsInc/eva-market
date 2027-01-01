"""Shared fixtures and helpers for the border-waits tests (offline; stubbed HTTP)."""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PACKAGE = "eva_border_waits_plugin"
PLUGIN_ID = "border-waits"

# Fixed epoch for the injected clock (2027-01-01T22:30:00Z).
CLOCK = 1798842600.0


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
    if not config.pluginmanager.has_plugin("border-waits-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "border-waits-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (sources, service, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


# ── fixture files ─────────────────────────────────────────────────────────────


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_json(name: str) -> Any:
    return json.loads(fixture_bytes(name).decode("utf-8-sig"))


def cbp_body() -> bytes:
    return fixture_bytes("cbp_waittimes.json")


def cbsa_body() -> bytes:
    return fixture_bytes("cbsa_bwt.csv")


# ── fakes ─────────────────────────────────────────────────────────────────────


class FakeHttp:
    """Stub ``HttpService``: canned ``(status, body)`` per URL fragment.

    Routes are matched by the LONGEST fragment that fits, so ``bwt.cbp.gov`` never shadows a
    longer, more specific route. An unmatched URL raises ``AssertionError`` so unexpected
    traffic fails loud.
    """

    def __init__(self, routes: list[tuple[str, Any]] | None = None) -> None:
        self.routes = sorted(routes or [], key=lambda item: -len(item[0]))
        self.requests: list[tuple[str, str]] = []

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
                headers = {"content-type": "text/plain", **dict(extra_headers or {})}
                return HttpResponse(status=status, headers=headers, body=body)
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


def default_routes() -> list[tuple[str, Any]]:
    return [
        ("bwt.cbp.gov", (200, cbp_body())),
        ("cbsa-asfc.gc.ca", (200, cbsa_body())),
    ]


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
    """Factory: BorderService + FakeHttp with an injectable clock."""

    def _build(routes: list[tuple[str, Any]] | None = None, *, settings: dict[str, Any] | None = None):
        service_mod = submodule("service")
        services, fake = make_services(tmp_path, routes=routes, settings=settings)
        clock = FakeClock()
        return service_mod.BorderService(services, clock=clock), fake, clock, services

    return _build


@pytest.fixture()
def host(plugin_module, tmp_path):
    """A TestHost with default routes; yields (host, fake)."""
    instance, fake = make_host(plugin_module, tmp_path=tmp_path)
    instance.__enter__()
    yield instance, fake
    instance.__exit__(None, None, None)
