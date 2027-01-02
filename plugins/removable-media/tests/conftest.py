"""Pytest root guard: the hyphenated plugin root must not be collected as a package."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from removable_media_test_support import ROOT  # noqa: E402


class _RootIsNotATestPackage:
    def pytest_collect_directory(self, path, parent):
        if Path(path).resolve() == ROOT:
            import pytest
            return pytest.Dir.from_parent(parent, path=path)
        return None


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("removable-media-root"):
        config.pluginmanager.register(_RootIsNotATestPackage(), "removable-media-root")
