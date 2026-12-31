"""Shared fixtures and helpers for the markets plugin tests (offline; stubbed transport)."""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from hermes_sdk.testing import FakeServices

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_markets_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2026, 12, 31, 20, 46, 30, tzinfo=timezone.utc).timestamp()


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
    if not config.pluginmanager.has_plugin("markets-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "markets-root")


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (transport, util, ...)."""
    _load_package()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


def fixture_json(name: str):
    return json.loads((FIXTURES / name).read_text())


def make_transport(routes=()):
    """A stub HttpTransport serving canned payloads keyed by (provider, url substring)."""
    transport_mod = submodule("transport")
    fetch_error = transport_mod.FetchError

    class StubTransport:
        def __init__(self):
            self.routes = list(routes)
            self.calls: list[tuple[str, str]] = []

        def _resolve(self, provider: str, url: str):
            self.calls.append((provider, url))
            for prov, needle, payload in self.routes:
                if prov == provider and needle in url:
                    if isinstance(payload, BaseException):
                        raise payload
                    return json.loads(json.dumps(payload)) if isinstance(payload, (dict, list)) else payload
            raise fetch_error(f"{provider}: no stub response for {url}", provider=provider)

        def get_json(self, provider, url, *, headers=None, min_interval=0.0, allowed_hosts=None):
            payload = self._resolve(provider, url)
            if isinstance(payload, str):
                return json.loads(payload)
            return payload

        def get_text(self, provider, url, *, headers=None, min_interval=0.0, allowed_hosts=None):
            payload = self._resolve(provider, url)
            if isinstance(payload, str):
                return payload
            return json.dumps(payload)

        def request(self, provider, url, *, headers=None, min_interval=0.0, allowed_hosts=None):
            payload = self._resolve(provider, url)
            body = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
            return 200, {}, body

    return StubTransport()


def fetch_error(message: str, provider: str = "stub"):
    """Build the plugin's FetchError for a stub route."""
    return submodule("transport").FetchError(message, provider=provider)


@pytest.fixture
def build_service(plugin_module, tmp_path):
    """Factory: build a MarketService with a stub transport and FakeServices."""
    service_mod = submodule("markets_service")

    def _build(routes=(), *, secrets=None, settings=None, clock=CLOCK):
        services = FakeServices(
            profile_home=tmp_path, secrets=secrets or {}, settings=settings or {}
        ).to_services()
        transport = make_transport(routes)
        service = service_mod.MarketService(services, transport=transport, clock=lambda: clock)
        return service, transport, services

    return _build
