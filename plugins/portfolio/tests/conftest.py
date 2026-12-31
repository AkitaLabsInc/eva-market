"""Test bootstrap: load the plugin package by path, keep the plugin root out of package
collection, and provide an offline ``services.http`` responder stub.

The plugin directory is a Python package whose folder name ``portfolio`` is generic and
whose relative imports cannot resolve when pytest collects the root as a standalone
package.  Collect the root as a plain directory and load the package under a unique name.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "portfolio"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("portfolio-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "portfolio-root")


def load_plugin():
    """Import the plugin package from its checkout path (a plugin dir is not an importable name)."""
    name = "eva_portfolio_plugin"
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


def submodule(name: str):
    """Import one of the plugin's submodules under the loaded package name."""
    load_plugin()
    import importlib

    return importlib.import_module(f"eva_portfolio_plugin.{name}")


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def add_account(host, name: str = "Brokerage", kind: str = "brokerage", currency: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"action": "add", "name": name, "kind": kind}
    if currency:
        payload["currency"] = currency
    return host.call_tool("portfolio_accounts", payload)["account"]


def add_tx(host, **fields: Any) -> dict[str, Any]:
    return host.call_tool("portfolio_transactions", {"action": "add", **fields})


def fx_latest(currency: str, base: str, rate: str, effective: str = "2026-12-30") -> tuple[str, str, Any]:
    url = f"api.frankfurter.dev/v1/latest?base={currency}&symbols={base}"
    return (
        "GET",
        url,
        json_response({"amount": 1.0, "base": currency, "date": effective, "rates": {base: float(rate)}}),
    )


def fx_historic(currency: str, base: str, day: str, rate: str) -> tuple[str, str, Any]:
    url = f"api.frankfurter.dev/v1/{day}?base={currency}&symbols={base}"
    return (
        "GET",
        url,
        json_response({"amount": 1.0, "base": currency, "date": day, "rates": {base: float(rate)}}),
    )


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

    def urls(self) -> list[str]:
        return [r["url"] for r in self.requests]


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


@pytest.fixture()
def make_host(plugin_module):
    """Factory for a TestHost with the portfolio plugin and caller-supplied fakes."""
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
