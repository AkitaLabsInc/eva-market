"""Collect the installed plugin and the source checkout as plain test directories."""
from pathlib import Path

from sentinel_test_support import ROOT


class _RootGuard:
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            import pytest
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    name = f"{ROOT.name}-root"
    if not config.pluginmanager.has_plugin(name):
        config.pluginmanager.register(_RootGuard(), name)
