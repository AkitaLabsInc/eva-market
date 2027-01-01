"""Test bootstrap: the plugin root has an ``__init__.py`` and the directory name has a
hyphen, so pytest would collect the root as a test package and try to import it
standalone during setup.  Collect the root as a plain directory instead."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class _RootIsNotATestPackage:
    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("tailscale-repo-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "tailscale-repo-root")
