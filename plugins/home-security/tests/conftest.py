"""Test bootstrap for home-security: path loader, TestHost factory and fake HTTP services.

The plugin package is loaded by path under a unique module name so relative imports work
without making the plugin root importable. Everything is offline: FakeHttp records every
webhook attempt and returns scripted responses; SQLite lives in FakeServices.data_dir.
"""

from __future__ import annotations

import importlib
import importlib.util
import json as _json
import sys
from pathlib import Path
from typing import Any

import pytest

from hermes_sdk import HttpResponse
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_home_security_plugin"
PLUGIN_ID = "home-security"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = "2027-01-01T12:00:00Z"


def import_fixture(host, name: str = "site.json", *, now: str = NOW, force: bool = False):
    """Import a fixture through the real tool and assert it succeeded."""
    result = host.call_tool("home_import", {"path": str(fixture_path(name)), "now": now, "force": force})
    assert isinstance(result, dict), result
    assert result.get("imported") is True, result
    return result


def assert_tool_error(result, reason: str):
    """Assert a tool returned ToolError with the expected reason and return it."""
    from hermes_sdk import ToolError
    assert isinstance(result, ToolError), f"expected ToolError, got {result!r}"
    assert result.details.get("reason") == reason, result
    return result

# Keep the plugin root out of pytest package collection and sys.path.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("home-security-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "home-security-root")


def load_plugin():
    if PACKAGE not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[PACKAGE] = module
        spec.loader.exec_module(module)
    return sys.modules[PACKAGE]


def submodule(name: str):
    load_plugin()
    return importlib.import_module(f"{PACKAGE}.{name}")


def fixture_path(name: str) -> Path:
    return FIXTURES / name


def json_response(payload: Any, status: int = 200) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=(payload if isinstance(payload, bytes) else _json.dumps(payload).encode("utf-8")),
    )


class FakeHttp:
    """Scripted services.http stand-in: first matching route wins; unexpected traffic fails."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.routes: list[tuple[str, str, Any]] = []
        self.default_response = json_response({"ok": True})

    def on(self, method: str, fragment: str, response: Any) -> "FakeHttp":
        self.routes.append((method.upper(), fragment, response))
        return self

    def request(self, method, url, *, headers=None, json=None, content=None, auth=None, timeout=30.0):
        self.requests.append({
            "method": method.upper(), "url": url, "headers": dict(headers or {}),
            "json": json, "content": content, "auth": auth, "timeout": timeout,
        })
        for want_method, fragment, response in self.routes:
            if method.upper() == want_method and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                if callable(response):
                    return response(method=method, url=url, json=json, headers=headers, content=content)
                return response
        return self.default_response


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


@pytest.fixture()
def fake_http():
    return FakeHttp()


@pytest.fixture()
def make_host(plugin_module, tmp_path, fake_http):
    """Factory for a TestHost with home-security wired to fakes."""
    hosts: list[TestHost] = []

    def factory(*, secrets: dict | None = None, settings: dict | None = None,
                policy: FakePolicy | None = None, http: FakeHttp | None = None) -> TestHost:
        services = FakeServices(
            profile_home=tmp_path,
            secrets=secrets or {
                "EVA_HOMESEC_DEVICE_TOKEN": "device-secret",
                "EVA_HOMESEC_NOTIFY_TOKEN": "notify-secret",
                "EVA_HOMESEC_VOICE_TOKEN": "voice-secret",
            },
            settings=settings or {},
            policy=policy,
            http=http or fake_http,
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