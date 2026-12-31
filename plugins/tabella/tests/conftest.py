"""Test bootstrap for the hyphenated plugin directory.

The plugin root has an ``__init__.py`` with relative imports, so pytest would
try to collect it as a test ``Package``. Collect the root as a plain directory
instead; tests load the package by path under a valid, stable module name.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "tabella"
MODULE_NAME = "eva_tabella_plugin"


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("tabella-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "tabella-root")


def load_plugin():
    """Import the plugin package by path (once per interpreter)."""
    if MODULE_NAME in sys.modules:
        return sys.modules[MODULE_NAME]
    spec = importlib.util.spec_from_file_location(
        MODULE_NAME,
        ROOT / "__init__.py",
        submodule_search_locations=[str(ROOT)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_NAME] = module
    spec.loader.exec_module(module)
    return module


def make_host(tmp_path, *, policy=None, redaction=None, settings=None):
    """Build (module, services, TestHost) for an offline plugin invocation."""
    from hermes_sdk.testing import FakeServices, TestHost

    module = load_plugin()
    services = FakeServices(
        profile_home=tmp_path,
        profile="default",
        policy=policy,
        redaction=redaction,
        settings=settings,
    )
    host = TestHost(module.plugin, services=services, plugin_id=PLUGIN_ID)
    return module, services, host
