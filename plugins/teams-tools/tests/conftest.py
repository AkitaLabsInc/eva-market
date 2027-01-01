"""Test bootstrap for teams-tools: package loader, TestHost factory, fake Graph HTTP."""

from __future__ import annotations

import importlib
import importlib.util
import json
import json as _json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "teams-tools"

sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("teams-tools-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "teams-tools-root")


def load_plugin():
    name = "eva_teams_tools_plugin"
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


class FakeHttp:
    """Route by (method, URL fragment) → payload dict / callable / HttpResponse."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.routes: list[tuple[str, str, Any]] = []

    def on(self, method: str, fragment: str, payload: Any) -> None:
        self.routes.append((method, fragment, payload))

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.requests.append({"method": method, "url": url, "headers": dict(headers or {}),
                              "json": json, "content": content})
        matches = [r for r in self.routes if r[0] == method and r[1] in url]
        if matches:
            _want, _fragment, payload = max(matches, key=lambda r: len(r[1]))
            if callable(payload):
                payload = payload(json, url)
            if isinstance(payload, HttpResponse):
                return payload
            return HttpResponse(status=200, headers={"Content-Type": "application/json"},
                                body=_json.dumps(payload).encode())
        return HttpResponse(status=404, headers={}, body=b'{"error":{"code":"NotFound","message":"no route"}}')


@pytest.fixture()
def plugin_module():
    return load_plugin()


@pytest.fixture()
def fake_http():
    return FakeHttp()


@pytest.fixture()
def make_host(plugin_module, tmp_path, fake_http):
    hosts: list[TestHost] = []

    def factory(*, secrets: dict | None = None) -> TestHost:
        if secrets is None:
            secrets = {"MSGRAPH_TENANT_ID": "tenant-1", "MSGRAPH_CLIENT_ID": "client-1",
                       "MSGRAPH_CLIENT_SECRET": "secret-1"}
        services = FakeServices(profile_home=tmp_path, secrets=secrets, settings={}, http=fake_http)
        host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass
