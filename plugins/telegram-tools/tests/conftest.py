"""Test bootstrap for telegram-tools: package loader, TestHost factory, fake Bot API."""

from __future__ import annotations

import importlib
import importlib.util
import json
import json as _json
import sys
from pathlib import Path
from typing import Any

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "telegram-tools"
TOKEN = "123456:TEST-TOKEN"

sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("telegram-tools-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "telegram-tools-root")


def load_plugin():
    name = "eva_telegram_tools_plugin"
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
    return importlib.import_module(f"eva_telegram_tools_plugin.{name}")


class FakeHttp:
    """Bot API stub: responses keyed by API method name."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.responses: dict[str, Any] = {}

    def on(self, method: str, result: Any) -> None:
        self.responses[method] = result

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        api_method = url.rsplit("/", 1)[-1]
        self.requests.append({"url": url, "api_method": api_method, "json": json or {}})
        value = self.responses.get(api_method)
        if callable(value):
            value = value(json or {})
        if value is None:
            payload, status = {"ok": False, "error_code": 404, "description": "Not Found"}, 404
        elif isinstance(value, dict) and "ok" in value:
            payload, status = value, 200
        else:
            payload, status = {"ok": True, "result": value}, 200
        return HttpResponse(status=status, headers={"Content-Type": "application/json"},
                            body=_json.dumps(payload).encode())


@pytest.fixture()
def plugin_module():
    return load_plugin()


@pytest.fixture()
def fake_http():
    return FakeHttp()


@pytest.fixture()
def make_host(plugin_module, tmp_path, fake_http):
    hosts: list[TestHost] = []

    def factory(*, secrets: dict | None = None, settings: dict | None = None) -> TestHost:
        services = FakeServices(
            profile_home=tmp_path,
            secrets={"EVA_TELEGRAM_BOT_TOKEN": TOKEN} if secrets is None else secrets,
            settings=settings or {},
            http=fake_http,
        )
        host = TestHost(plugin_module.plugin, services=services, plugin_id=PLUGIN_ID)
        hosts.append(host)
        return host

    yield factory
    for host in hosts:
        try:
            host.dispose()
        except Exception:
            pass
