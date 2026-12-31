"""Test bootstrap: load the plugin package by path and keep the plugin root out of package collection.

The plugin directory is a Python package (``__init__.py`` with relative imports); pytest would try
to collect it as a Package when pointed at it from elsewhere. Collect it as a plain directory
instead, and make ``zotcore`` importable for the core unit tests.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_zotero_plugin"

if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("zotero-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "zotero-root")


def load_plugin():
    """Import the plugin package from its checkout path (a plugin dir is not an importable name)."""
    if PACKAGE in sys.modules:
        return sys.modules[PACKAGE]
    spec = importlib.util.spec_from_file_location(
        PACKAGE, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[PACKAGE] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def plugin_module():
    return load_plugin()
