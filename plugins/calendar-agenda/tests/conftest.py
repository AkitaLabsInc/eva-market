"""Test bootstrap: load the plugin package by path and keep the plugin root out of package collection.

The plugin directory is a Python package (``__init__.py`` with relative imports) whose folder name,
``calendar-agenda``, is not an importable module name. When pytest's rootdir is the plugin directory
it collects that folder as a Package and imports ``__init__.py`` standalone, where the relative
imports cannot resolve; collect it as a plain directory instead (registered globally, because the
root's collector is created through its parent's hook proxy, which never sees a conftest inside the
root).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from hermes_sdk import OAuthResponse, OAuthStatus

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "calendar-agenda"
AGENDA_SCOPE = "https://www.googleapis.com/auth/calendar.events"
SIGNED_IN = {
    "google": OAuthStatus(client="google", state="signed_in", scopes=(AGENDA_SCOPE,), refreshable=True)
}

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("calendar-agenda-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "calendar-agenda-root")


def load_plugin():
    """Import the plugin package from its checkout path (a plugin dir is not an importable name)."""
    name = "eva_calendar_agenda_plugin"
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


def json_response(payload: Any, status: int = 200) -> OAuthResponse:
    return OAuthResponse(
        status=status,
        headers={"Content-Type": "application/json"},
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def route_responder(routes: list[tuple[str, str, Any]]):
    """First (method, url_fragment) match wins; a BaseException value is raised."""

    def responder(client, method, url, json=None, content=None, headers=None, timeout=30.0):
        for want_method, fragment, response in routes:
            if method == want_method and fragment in url:
                if isinstance(response, BaseException):
                    raise response
                return response() if callable(response) else response
        raise AssertionError(f"unexpected request: {method} {url}")

    return responder


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


@pytest.fixture(scope="session")
def service_module(plugin_module):
    return sys.modules[plugin_module.__name__ + ".calendar_agenda_service"]


@pytest.fixture(scope="session")
def tools_module(plugin_module):
    return sys.modules[plugin_module.__name__ + ".tools"]
