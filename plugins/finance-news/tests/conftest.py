"""Test bootstrap: load the plugin package by path and keep the plugin root out of package collection.

The plugin directory is a Python package (``__init__.py`` with relative imports) whose
folder name, ``finance-news``, is not importable; collect it as a plain directory
instead (registered globally, because the root's collector is created through its
parent's hook proxy, which never sees a conftest inside the root).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "finance-news"
FIXTURES = ROOT / "tests" / "fixtures"

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("finance-news-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "finance-news-root")


def load_plugin():
    """Import the plugin package from its checkout path."""
    name = "eva_finance_news_plugin"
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
def plugin_module():
    return load_plugin()


@pytest.fixture(scope="session")
def news_module(plugin_module):
    return sys.modules[f"{plugin_module.__name__}.news"]


@pytest.fixture(scope="session")
def store_module(plugin_module):
    return sys.modules[f"{plugin_module.__name__}.store"]


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()
