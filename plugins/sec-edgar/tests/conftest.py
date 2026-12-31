"""Test bootstrap for the sec-edgar plugin: load the package by path, keep the plugin root
out of pytest package collection, and provide a fixture-backed ``services.http`` stub.
"""

from __future__ import annotations

import importlib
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
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PLUGIN_ID = "sec-edgar"
USER_AGENT = "Eva Test test@example.com"

sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("sec-edgar-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "sec-edgar-root")


def load_plugin():
    name = "eva_sec_edgar_plugin"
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
    load_plugin()
    return importlib.import_module(f"eva_sec_edgar_plugin.{name}")


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


class FakeHttp:
    """Offline ``services.http`` serving the saved SEC fixtures by URL pattern."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status_overrides: dict[str, int] = {}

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
        self.requests.append(
            {"method": method, "url": url, "path": urlparse(url).path, "headers": dict(headers or {})}
        )
        for fragment, status in self.status_overrides.items():
            if fragment in url:
                return HttpResponse(status=status, headers={}, body=b"error")
        if "company_tickers.json" in url:
            return _json(fixture_text("company_tickers.json"))
        if "/submissions/CIK" in url:
            return _json(fixture_text("submissions_aapl.json"))
        if "/companyfacts/CIK" in url:
            return _json(fixture_text("companyfacts_aapl.json"))
        if "/companyconcept/CIK" in url:
            return _json(fixture_text("companyconcept_netincome.json"))
        if "efts.sec.gov" in url:
            return _json(fixture_text("efts_search.json"))
        if "Archives" in url:
            if url.endswith("index.json") or "-index.json" in url:
                return _json(fixture_text("tenk_index.json"))
            if ".xml" in url.lower():
                return HttpResponse(
                    status=200,
                    headers={"Content-Type": "application/xml"},
                    body=fixture_text("form4_0001140361-26-049908.xml").encode(),
                )
            return HttpResponse(
                status=200,
                headers={"Content-Type": "text/html"},
                body=fixture_text("tenk_2026_slice.html").encode(),
            )
        return HttpResponse(status=404, headers={}, body=b"not found")


def _json(text: str) -> HttpResponse:
    return HttpResponse(status=200, headers={"Content-Type": "application/json"}, body=text.encode())


@pytest.fixture()
def fake_http():
    return FakeHttp()


@pytest.fixture()
def services(tmp_path, fake_http):
    """Profile services with a fixture-backed HTTP stub and a test user agent."""
    return FakeServices(
        profile_home=tmp_path,
        secrets={"EVA_SEC_USER_AGENT": USER_AGENT},
        settings={"min_request_interval_ms": 0},
        http=fake_http,
    ).to_services()


@pytest.fixture()
def make_client(services, fake_http):
    client_mod = submodule("client")

    def factory(**kwargs: Any):
        kwargs.setdefault("sleep", lambda _seconds: None)
        return client_mod.EdgarClient(services, http=fake_http, **kwargs)

    return factory


@pytest.fixture()
def make_host(plugin_module, tmp_path, fake_http):
    hosts: list[TestHost] = []

    def factory(**kwargs: Any) -> TestHost:
        kwargs.setdefault("profile_home", tmp_path)
        kwargs.setdefault("secrets", {"EVA_SEC_USER_AGENT": USER_AGENT})
        kwargs.setdefault("settings", {"min_request_interval_ms": 0})
        kwargs.setdefault("http", fake_http)
        host = TestHost(plugin_module.plugin, services=FakeServices(**kwargs), plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass
