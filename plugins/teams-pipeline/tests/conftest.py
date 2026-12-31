"""Offline test bootstrap for the Teams pipeline plugin (SDK TestHost, no network, no subprocesses)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

PACKAGE = "eva_teams_pipeline_plugin"
ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent

if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))


def load_plugin():
    """Import the plugin package by path (a plugin repo root is not an importable distribution)."""
    module = sys.modules.get(PACKAGE)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(
        PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
    return module


load_plugin()


class _PluginRootIsNotATestPackage:
    """The plugin root has an ``__init__.py``, so pytest would treat it as the tests' package and import it
    standalone. Collect that directory as a plain directory instead.

    Registered as a global plugin (not a conftest hook) because the root directory's collector is created
    through its *parent's* hook proxy, which never sees a conftest inside the root.
    """

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("teams-pipeline-repo-root"):
        config.pluginmanager.register(_PluginRootIsNotATestPackage(), "teams-pipeline-repo-root")


@pytest.fixture
def plugin():
    """The loaded plugin module (`plugin.plugin` is the SDK declaration object)."""
    return load_plugin()
