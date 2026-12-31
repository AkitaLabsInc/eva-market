"""Test bootstrap.

The plugin directory is a Python package (``__init__.py`` with relative imports) whose folder name,
``mcp-serve``, is not an importable module name. When pytest's rootdir is the plugin directory it
collects that folder as a Package and imports ``__init__.py`` standalone, where the relative
imports cannot resolve; collect it as a plain directory instead (registered globally, because the
root's collector is created through its parent's hook proxy, which never sees a conftest inside the
root).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# ``python -m pytest`` from the plugin dir puts it on sys.path, where its modules could shadow core's.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != ROOT]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("mcp-serve-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "mcp-serve-root")
