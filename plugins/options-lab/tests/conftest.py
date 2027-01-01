"""Shared fixtures and helpers for the options-lab plugin tests (offline; stubbed HTTP).

The plugin directory is loaded by path under a unique package name, the plugin root is kept
out of pytest package collection, and every network call is served by an in-memory
``FakeHttp`` responder wired into ``FakeServices(http=...)``. Time is frozen at the
fixtures' quote date (2026-12-31 21:55 UTC) so DTE and IV-history assertions are stable.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_options_lab_plugin"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CLOCK = datetime(2026, 12, 31, 21, 55, 0, tzinfo=timezone.utc).timestamp()
MARKETDATA_KEY = "EVA_FINANCE_MARKETDATA_API_KEY"
PLUGIN_ID = "options-lab"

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
    if not config.pluginmanager.has_plugin("options-lab-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "options-lab-root")


@pytest.fixture(autouse=True)
def _no_ambient_marketdata_key(monkeypatch):
    """Keep a host-level marketdata.app key from leaking into the offline tests."""
    monkeypatch.delenv(MARKETDATA_KEY, raising=False)


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch):
    """Freeze time.time so services constructed by tool handlers use the fixture date."""
    monkeypatch.setattr(time, "time", lambda: CLOCK)


@pytest.fixture(scope="session")
def plugin_module():
    return _load_package()


def submodule(name: str):
    """Import a submodule of the loaded plugin package (bs, chains, service, cache, ...)."""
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


class _PolicyBase:
    """Minimal policy double compatible with FakeServices' guard binding."""

    def _bind_guard(self, check) -> None:  # noqa: D401 - test double
        self._check = check


class DenyWritePolicy(_PolicyBase):
    def check_read(self, path):
        return None

    def check_write(self, path):
        return f"Write denied: {path}"


class DenyReadPolicy(_PolicyBase):
    def check_read(self, path):
        return f"Read denied: {path}"

    def check_write(self, path):
        return f"Write denied: {path}"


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
    """Factory for a TestHost with the options-lab plugin and caller-supplied fakes."""
    hosts = []

    def factory(
        *, services: FakeServices | None = None, secrets: dict[str, str] | None = None,
        settings: dict[str, object] | None = None, http: FakeHttp | None = None,
    ) -> TestHost:
        if services is None:
            services = FakeServices(
                secrets=secrets or {}, settings=settings or {}, http=http or FakeHttp([])
            )
        host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:  # noqa: BLE001
            pass


@pytest.fixture
def build_service(plugin_module, tmp_path):
    """Factory: build an OptionsService with a FakeHttp responder and FakeServices."""
    service_mod = submodule("service")
    created: list[FakeServices] = []

    def _build(
        routes=(),
        *,
        secrets=None,
        settings=None,
        clock=CLOCK,
        policy=None,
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
        service = service_mod.OptionsService(services, clock=clock)
        return service, fake_http, fake_services

    yield _build
    for fake_services in created:
        try:
            fake_services.dispose()
        except Exception:  # noqa: BLE001
            pass


# ── Common route builders ─────────────────────────────────────────────────────


def cboe_route(
    symbol: str = "AAPL",
    fixture_name: str | None = "cboe_aapl_20261231.json",
    *,
    status: int = 200,
):
    if fixture_name is None:
        response = text_response(fixture_text("cboe_error_403.xml"), status, "application/xml")
    else:
        response = json_response(fixture_json(fixture_name), status)
    return ("GET", f"/options/{symbol}.json", response)


def deribit_book_route(
    currency: str = "BTC", fixture_name: str = "deribit_book_btc_20261231.json"
):
    return (
        "GET",
        f"get_book_summary_by_currency?currency={currency}",
        json_response(fixture_json(fixture_name)),
    )


def deribit_instruments_route(
    currency: str = "BTC", fixture_name: str = "deribit_instruments_btc_20261231.json"
):
    return (
        "GET",
        f"get_instruments?currency={currency}",
        json_response(fixture_json(fixture_name)),
    )


def deribit_routes(currency: str = "BTC") -> list[tuple[str, str, Any]]:
    return [deribit_book_route(currency), deribit_instruments_route(currency)]


def marketdata_route(
    symbol: str = "AAPL", fixture_name: str = "marketdata_aapl_chain_20261231.json"
):
    return (
        "GET",
        f"/v1/options/chain/{symbol}/",
        json_response(fixture_json(fixture_name)),
    )


def edge_route():
    return cboe_route("TEST", "synthetic_edge_cboe.json")
