"""Shared test bootstrap for the calendar-agenda suite.

The plugin directory is a package whose folder name contains a hyphen, so it
is loaded by file path under a synthetic module name. A collection hook keeps
pytest from treating the plugin root as a test package (which would import
``__init__.py`` standalone and break its relative imports); the plugin root is
also stripped from ``sys.path`` so running from inside the plugin dir cannot
shadow core modules.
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
    "google": OAuthStatus(
        client="google", state="signed_in", scopes=(AGENDA_SCOPE,), refreshable=True
    )
}

sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootStaysADirectory:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("calendar-agenda-root"):
        config.pluginmanager.register(_RootStaysADirectory(), "calendar-agenda-root")


def load_plugin():
    """Import the plugin package from its checkout location."""
    name = "eva_calendar_agenda_under_test"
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


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()


@pytest.fixture(scope="session")
def agenda_module(plugin_module):
    return sys.modules[plugin_module.__name__ + ".agenda"]


@pytest.fixture(scope="session")
def handlers_module(plugin_module):
    return sys.modules[plugin_module.__name__ + ".handlers"]
