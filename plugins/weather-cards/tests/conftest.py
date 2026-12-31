"""Test bootstrap: load the plugin directory as an importable package.

The plugin directory name has a hyphen, so tests load ``__init__.py`` by path as the package
``eva_weather_cards_plugin`` (relative imports need it in ``sys.modules`` before exec).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "eva_weather_cards_plugin"

# ``python -m pytest`` from the plugin root puts that root on sys.path; keep it off.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


def load_plugin():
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


class _RepoRootIsNotATestPackage:
    """The plugin root has an ``__init__.py``, so pytest would otherwise collect it as a test
    ``Package`` and import it standalone during setup. Collect the root as a plain directory."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("weather-cards-repo-root"):
        config.pluginmanager.register(_RepoRootIsNotATestPackage(), "weather-cards-repo-root")
