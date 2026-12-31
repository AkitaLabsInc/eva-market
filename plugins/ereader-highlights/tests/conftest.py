"""Test bootstrap for a hyphenated plugin directory.

The plugin root has an ``__init__.py`` with relative imports, so pytest would try to collect it as
a test ``Package`` when it is the rootdir or is passed on the command line. Collect it as a plain
directory instead, and load the package by path under a valid, stable module name (registered in
``sys.modules`` before exec so its relative imports resolve).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "ereader-highlights"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("ereader-highlights-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "ereader-highlights-root")


def load_plugin():
    """Import the plugin package from its checkout path (a plugin dir is not an importable name)."""
    name = "eva_ereader_highlights_plugin"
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


@pytest.fixture(scope="session")
def plugin():
    return load_plugin()
