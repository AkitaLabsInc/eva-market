"""Pytest bootstrap for this hyphenated plugin directory.

Pytest must not treat the plugin root (which contains an ``__init__.py`` with
relative imports) as a test package, and the plugin is loaded by file path
under a stable module name that is registered before execution so its
relative imports resolve.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ID = "calibre-library"

# ``python -m pytest`` run inside the plugin dir would put that dir first on
# sys.path, where plugin modules could shadow host modules.
sys.path[:] = [entry for entry in sys.path if Path(entry or ".").resolve() != ROOT]


class _PlainDirectory:
    """Collect the plugin root as a plain directory, not a package."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("calibre-library-root"):
        config.pluginmanager.register(_PlainDirectory(), "calibre-library-root")


def load_plugin():
    """Load the plugin package from its checkout location."""
    module_name = "eva_calibre_library_plugin"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(
        module_name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def plugin():
    return load_plugin()
